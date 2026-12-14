"""The metrics of a `GeoGraph`.

This module is internal. `GeoGraphMetrics` is the mixin of `GeoGraph` that creates, reads and
removes the metrics, and builds the graph that a search by a metric runs on. It reads the
arrays of the edges with the methods of `GeoGraphEdges`: a mixin calls a method of another
mixin through `self`. `scgraph/geographs/geograph_reduction.py` explains the reduction that the graph
of each metric reads.
"""

import functools
from dataclasses import replace
from scgraph.geometry.distances import get_units_per_km
from scgraph.metrics.metric import (
    Metric,
    MetricDefinition,
    parse_off_graph_weight_per_km,
    compute_weights_from_weighted_sum,
    compute_weights_from_function,
    build_default_description,
    resolve_weighted_sum_off_graph_weight,
    resolve_weights_per_km,
    copy_with_edge_weights,
    check_weights,
)
from scgraph.network_model import network_file
from scgraph.network_model import elevations
from scgraph.search.graph_utils import check_node_id
from scgraph.sources import elevation_tiles
from scgraph.sources.elevation_tiles import (
    find_class_ids_read_at_two_ends,
    find_class_ids_without_elevation,
)
from scgraph.network_model.node_modes import (
    NODE_MODES_AT_SEA_LEVEL,
    NODE_MODES_THAT_PORTS_READ,
)
import heapq
import math
import os
import warnings
import re
from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from scgraph.search.graph_backend import Graph

try:
    from scgraph.cpp import compute_weights_from_km
except ImportError:
    from scgraph.metrics.metric_weights import compute_weights_from_km


def _find_nearest_ends(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    lengths: array | memoryview,
    nodes: Sequence[Sequence[float]],
    is_bridge_or_tunnel: bytes,
    is_on_ground: bytes,
) -> dict[int, list[tuple[int, float]]]:
    """Return the two nearest ends of each node inside a bridge or a tunnel.

    WHAT IT ANSWERS

    A bridge or a tunnel takes its elevations from its two ends, because the
    ground under a bridge or above a tunnel means nothing. A long bridge or
    tunnel is often mapped as several ways, for example one way in each
    country. The node where two of these ways meet is inside the bridge or the
    tunnel, and the ground at this node means nothing either. This function
    finds the two nearest ends of each such node, along the edges of the
    bridge or the tunnel. `_place_inside_nodes` then places the node on the
    line between these two ends.

    An edge on the ground is an edge that reads the tiles along its line. An
    end is a node with an edge on a bridge or in a tunnel and an edge on the
    ground. A node inside a bridge or a tunnel has an edge on a bridge or in a
    tunnel, and no edge on the ground. A turn restriction adds copies of a
    junction node at its point (`scgraph.network_model.turn_restrictions`), and a copy may
    lose its edges on the ground. So a node at the point of an end is an end
    too.

    Example: the Cristo Redentor road tunnel, 3.1 km long, joins Chile and
    Argentina. OpenStreetMap maps it as two ways, which meet at the border.
    The tiles give 3,190 m at the Chilean end, about 3,900 m on the ridge above
    the border, and 3,217 m at the Argentine end. The node at the border is
    inside the tunnel. Its two nearest ends are the Argentine end, 1.541 km
    away, and the Chilean end, 1.554 km away.

    HOW THE DATA IS STORED

    A dict gives each node with an edge on a bridge or in a tunnel the list of
    its neighbours along these edges, as pairs (id of the node, km of the
    edge). The list holds the edges in both directions, so that the search can
    also go against a one-way bridge or tunnel. A set holds the ends. A label
    of the search is a tuple (km, id of a node, id of an end) in a heap. A node
    keeps its labels in a list of at most two pairs (id of an end, km). In all,
    the function holds about 650 bytes for each edge on a bridge or in a
    tunnel.

    HOW A RUN GOES

    1. One pass over the edges lists the neighbours of each node along the
       bridges and the tunnels, and finds the ends.
    2. A search starts from every end at once. It follows the edges on a bridge
       or in a tunnel in both directions, by length, as Dijkstra's algorithm
       does. A node keeps the first two labels that reach it from two
       different ends. The search never goes through an end, so it stays
       inside each bridge or tunnel.

    Example: the heap starts with (0, Chilean end, Chilean end) and (0,
    Argentine end, Argentine end). The node at the border keeps (Argentine
    end, 1.541) and then (Chilean end, 1.554).

    WHY THE RESULT IS RIGHT

    The search takes the labels in the order of their lengths. So the two
    labels that a node keeps hold its two nearest ends, with their shortest
    lengths along the bridge or the tunnel. The cases:

    | Node inside a bridge or a tunnel | Labels |
    |---|---|
    | In a chain of ways between two ends | These two ends |
    | At a junction of three tunnels | The two nearest of their three ends |
    | In a bridge with one end | This end |
    | In a bridge without an end, whose roads are not in the geograph | None |

    Args:
        node_first_edge_ids, edge_destination_node_ids, lengths: The arrays of
            the edges, with the lengths in km.
        nodes: The point of each node.
        is_bridge_or_tunnel: 1 for each edge on a bridge or in a tunnel, by edge
            id.
        is_on_ground: 1 for each edge on the ground, by edge id.

    Returns:
        For each node inside a bridge or a tunnel that an end reaches, a list of
        one or two pairs: the id of an end, and the km from this end.
    """
    node_count = len(node_first_edge_ids) - 1
    neighbours = {}  # node id -> [(node id, km)], along bridges and tunnels
    has_ground_edge = bytearray(node_count)
    for origin_id in range(node_count):
        for edge_id in range(
            node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
        ):
            destination_id = edge_destination_node_ids[edge_id]
            if is_bridge_or_tunnel[edge_id]:
                km = lengths[edge_id]
                neighbours.setdefault(origin_id, []).append(
                    (destination_id, km)
                )
                neighbours.setdefault(destination_id, []).append(
                    (origin_id, km)
                )
            elif is_on_ground[edge_id]:
                has_ground_edge[origin_id] = has_ground_edge[destination_id] = 1
    end_points = {tuple(nodes[i]) for i in neighbours if has_ground_edge[i]}
    ends = {i for i in neighbours if tuple(nodes[i]) in end_points}
    labels = {}  # node id -> [(id of an end, km)]
    queue = [(0.0, end_id, end_id) for end_id in ends]
    heapq.heapify(queue)
    while queue:
        km, node_id, end_id = heapq.heappop(queue)
        node_labels = labels.setdefault(node_id, [])
        if len(node_labels) == 2 or end_id in (e for e, _ in node_labels):
            continue
        node_labels.append((end_id, km))
        for neighbour_id, edge_km in neighbours[node_id]:
            if neighbour_id not in ends:
                heapq.heappush(queue, (km + edge_km, neighbour_id, end_id))
    return {
        node_id: node_labels
        for node_id, node_labels in labels.items()
        if node_id not in ends
    }


def _place_inside_nodes(
    node_elevations: array,
    nearest_ends: dict[int, list[tuple[int, float]]],
    node_ids: Iterable[int],
) -> None:
    # Place each node inside a bridge or a tunnel on the line between its two
    # nearest ends, in proportion to the length from each end, so that the
    # bridge or the tunnel keeps one grade between them. Example: 3,217 m at
    # 1.541 km and 3,190 m at 1.554 km give 3,203.6 m. An end on a void is left
    # out. A node with one known end takes its elevation, and a node with none
    # keeps the elevation of the ground.
    for node_id in node_ids:
        known = [
            (node_elevations[end_id], km)
            for end_id, km in nearest_ends.get(node_id, ())
            if not math.isnan(node_elevations[end_id])
        ]
        if len(known) == 2:
            (first, first_km), (second, second_km) = known
            total_km = first_km + second_km
            share = first_km / total_km if total_km else 0.5
            node_elevations[node_id] = first + share * (second - first)
        elif known:
            node_elevations[node_id] = known[0][0]


class GeoGraphMetrics:
    """The metrics of a `GeoGraph`."""

    def _get_metric_dependencies(self, record: Metric) -> Iterable[str]:
        # Metric names that `record` depends on when recomputing from its definition.
        if record.definition is None:
            return ()
        if record.definition.weighted_sum_of is not None:
            return record.definition.weighted_sum_of
        if record.definition.edge_weight_fn is not None:
            if record.used_metrics is not None:
                return record.used_metrics
            return record.definition.available_metrics or ()
        return ()

    def _find_non_recomputable_metric_names(self) -> list[str]:
        # Metrics that cannot be recomputed after a graph edit: raw metrics
        # without a definition (loaded from a file, OSMnx, or elevation), plus any
        # `weighted_sum_of` or `edge_weight_fn` metric that transitively
        # depends on one of them.
        non_recomputable = {
            name
            for name, record in self._metrics.items()
            if record.definition is None
        }
        changed = True
        while changed:
            changed = False
            for name, record in self._metrics.items():
                if name in non_recomputable:
                    continue
                if any(
                    dep in non_recomputable
                    for dep in self._get_metric_dependencies(record)
                ):
                    non_recomputable.add(name)
                    changed = True
        return [name for name in self._metrics if name in non_recomputable]

    def _invalidate_metrics_on_edit(self) -> None:
        # Handle a graph edit in O(1):
        # 1. Drop the reduction and cached edge arrays / elevations, because
        #    edge ids and topology changed.
        # 2. Remove raw metrics without a definition (and sums depending on them),
        #    emitting one UserWarning with their names.
        # 3. Clear computed weights of recomputable metrics, keeping their
        #    definitions so the next read or `prepare()` computes them lazily.
        self._drop_reduction()
        self._set_edge_arrays(None)
        if not self._metrics:
            return
        removed_names = self._find_non_recomputable_metric_names()
        for name in removed_names:
            del self._metrics[name]
            self._remove_metric_hierarchies(name)
        for metric_record in self._metrics.values():
            metric_record.weights = None
            metric_record.min_weight_per_length_unit = None
        if removed_names:
            warnings.warn(
                "An edit of the network removed its metrics "
                f"{removed_names}, which have no definition to compute again. "
                "Create them again with `create_metric` or "
                "`create_elevation_metrics`.",
                stacklevel=3,
            )

    def _drop_metric_graphs(self) -> None:
        # Forget the graph of each metric other than `length`, so that no graph
        # keeps a replaced reduction alive. `get_graph_object` builds it again.
        for metric_record in self._metrics.values():
            metric_record.graph_object = None

    def _compute_weights_from_definition(
        self,
        name: str,
        definition: MetricDefinition,
        computing: frozenset[str] = frozenset(),
    ) -> tuple[array | memoryview, float, frozenset[str] | None]:
        # Compute the edge weights, resolved `off_graph_weight_per_km`, and
        # (for `edge_weight_fn`) metric keys read from `edge["metric_weights"]`.
        node_first_edge_ids, edge_destination_node_ids, lengths = (
            self._read_edge_arrays(check_edge_count=True)
        )
        used_metrics: frozenset[str] | None = None
        if definition.edge_weight_fn is not None:
            accessed_metrics: set[str] = set()
            weights = compute_weights_from_function(
                definition.edge_weight_fn,
                self._iter_edge_dicts(
                    self._iter_edges(),
                    include_metrics=definition.available_metrics,
                    computing=computing,
                ),
                used_metrics=accessed_metrics,
            )
            if len(weights) > 0:
                used_metrics = frozenset(accessed_metrics)
            off_graph_weight_per_km = definition.off_graph_weight_per_km
        elif definition.weighted_sum_of is not None:
            for summed_name in definition.weighted_sum_of:
                if summed_name != "length" and summed_name in self._metrics:
                    self._ensure_metric_weights(
                        self._metrics[summed_name], computing=computing
                    )
            length = replace(self._read_metric("length"), weights=lengths)
            weights, summed_off_graph_weight_per_km = (
                compute_weights_from_weighted_sum(
                    definition.weighted_sum_of,
                    {"length": length, **self._metrics},
                )
            )
            off_graph_weight_per_km = (
                summed_off_graph_weight_per_km
                if definition.off_graph_weight_per_km is None
                else definition.off_graph_weight_per_km
            )
        else:
            edge_class_ids = self._read_edge_class_ids()
            if edge_class_ids is None:
                # No edge has a class: `weight_per_km` is one weight per km for
                # every edge.
                edge_class_ids = array(
                    "B",
                    bytes([network_file.NO_CLASS_ID])
                    * len(edge_destination_node_ids),
                )
            class_weights_per_km, hub_weights, off_graph_weight_per_km = (
                resolve_weights_per_km(
                    definition.weight_per_km,
                    definition.class_weight_per_km,
                    definition.weight_at_hub,
                    definition.off_graph_weight_per_km,
                    self.class_table,
                    self.node_mode_table,
                    edge_class_ids,
                )
            )
            weights = compute_weights_from_km(
                node_first_edge_ids,
                edge_destination_node_ids,
                lengths,
                edge_class_ids,
                self._read_node_mode_ids(),
                class_weights_per_km,
                hub_weights,
            )
        if definition.edge_weights:
            weights = copy_with_edge_weights(
                weights,
                definition.edge_weights,
                node_first_edge_ids,
                edge_destination_node_ids,
            )
        if definition.edge_weight_fn is not None or definition.edge_weights:
            # The kernel of weights per km checks its weights. A sum of checked
            # weights with positive coefficients needs no check.
            check_weights(
                name, weights, node_first_edge_ids, edge_destination_node_ids
            )
        return (
            weights,
            parse_off_graph_weight_per_km(name, off_graph_weight_per_km),
            used_metrics,
        )

    def _ensure_metric_weights(
        self,
        metric_record: Metric,
        computing: frozenset[str] = frozenset(),
    ) -> None:
        # Ensure `metric_record.weights` is computed from its definition when missing.
        if (
            metric_record.weights is not None
            or metric_record.definition is None
        ):
            return
        next_computing = computing | {metric_record.name}
        weights, off_graph_weight_per_km, used_metrics = (
            self._compute_weights_from_definition(
                metric_record.name,
                metric_record.definition,
                computing=next_computing,
            )
        )
        metric_record.weights = weights
        metric_record.off_graph_weight_per_km = off_graph_weight_per_km
        if used_metrics is not None:
            metric_record.used_metrics = used_metrics
        metric_record.min_weight_per_length_unit = None

    def _read_metrics(
        self, *, compute_weights: bool = True
    ) -> dict[str, Metric]:
        # Return the metrics other than `length`, by name. First sync any edits
        # made directly on `graph_object`. When `compute_weights` is True,
        # compute any lazy or invalidated recomputable metrics.
        if self._metrics:
            self._sync_graph_edits()
            if compute_weights:
                for metric_record in self._metrics.values():
                    self._ensure_metric_weights(metric_record)
        return self._metrics

    def _read_metric(
        self, metric: str, *, compute_weights: bool = True
    ) -> Metric:
        # Return the record of a metric, as `_read_metrics` reads it. The record
        # of `length` is built without a read of the edges.
        if metric == "length":
            record = self._length_metric
            if (
                record is None
                or record.graph_object is not self.graph_object
                or record.units != self.geograph_units
            ):
                # The weight of 1 km of an off-graph leg is 1 km in
                # `geograph_units`
                record = self._length_metric = Metric(
                    "length",
                    self.geograph_units,
                    None,
                    None,
                    get_units_per_km(self.geograph_units),
                    min_weight_per_length_unit=1.0,
                    graph_object=self.graph_object,
                )
            return record
        metrics = self._read_metrics(compute_weights=False)
        if metric not in metrics:
            raise ValueError(
                f"Unknown metric {metric!r}: the metrics of this geograph are "
                f"{['length', *metrics]}. An edit of the network removes raw "
                "metrics that have no definition"
                + (
                    f". {metric!r} is the `default_metric` of this geograph: "
                    "create this metric again, or set `default_metric`"
                    if metric == self.default_metric
                    else ""
                )
            )
        record = metrics[metric]
        if compute_weights:
            self._ensure_metric_weights(record)
        return record

    def _read_metric_weights(self, metric: str) -> array | memoryview:
        # The weight of each edge in a metric, by edge id. The record of
        # `length` has no weights: they are the lengths of the edges.
        weights = self._read_metric(metric).weights
        if weights is None:
            return self._read_edge_arrays()[2]
        return weights

    @property
    def metric_table(self) -> list[dict]:
        """
        The info of each metric (see `create_metric`): what describes the metric,
        without the weights of its edges. The first one is `length`, with its units:
        `geograph_units`. A geograph loaded from a network file also gives the
        `description` of the lengths of its file. The info of another metric has
        its `name`, its `units` and `description` if it has them, and
        `off_graph_weight_per_km`: the weight of 1 km of an off-graph leg. The list is
        new at each call and read only: `create_metric` makes the metrics.
        """
        length = {"name": "length", "units": self.geograph_units}
        if self._length_description is not None:
            length["description"] = self._length_description
        return [length] + [
            metric_record.get_info()
            for metric_record in self._read_metrics(
                compute_weights=False
            ).values()
        ]

    @property
    def metrics(self) -> list[str]:
        """
        The name of each metric, in the order of `metric_table`: `length` first, then
        the metrics that `create_metric` made. A search takes one of these names as
        its `metric`.
        """
        return ["length", *self._read_metrics(compute_weights=False)]

    def create_metric(
        self,
        name: str,
        *,
        weight_per_km: float | dict | None = None,
        class_weight_per_km: dict | None = None,
        weight_at_hub: dict | None = None,
        weighted_sum_of: dict[str, float] | None = None,
        edge_weight_fn: Callable | None = None,
        off_graph_weight_per_km: float | None = None,
        edge_weights: dict | None = None,
        units: str | None = None,
        description: str | None = None,
        lazy: bool = False,
    ) -> None:
        """
        Function:

        - Create a metric: one weight for each edge, under a name. `get_shortest_path(metric=name)` then finds the route with the smallest total of these weights
        - Every optional argument is None by default. A call gives exactly one of `weight_per_km`, `weighted_sum_of` and `edge_weight_fn`. A weight is a number of zero or more. None in place of a weight closes its edges: no route by this metric takes them. An edge mode is the kind of transport of an edge: `road`, `rail`, `sea` or `air`
        - By default (`lazy=False`), the call computes the weights at once. With `lazy=True`, the call checks argument types, metric names, class and mode keys, and `off_graph_weight_per_km`, and defers edge checks and weight computation until `prepare()` or the next read. A metric of the same name is replaced, and no other metric changes
        - The geograph keeps the definition of the metric across edits and `reset_cache()`. After an edit, the geograph drops the weights in O(1) and computes them again lazily at `prepare()` or the next read. If an edge named in `edge_weights` was removed, recomputation raises `ValueError`.
        - A metric made with `weighted_sum_of` or `edge_weight_fn` keeps its previous weights and drops its definition when a metric that it reads is replaced or removed. An edit removes it if it depends on a raw metric without a definition
        - On a reduced geograph, the next query or `prepare()` builds the reduction again for the new metric, unless it is a weighted sum of metrics (see `create_reduction`)
        - Example: `geograph.create_metric("hours", weight_per_km={"road": 1 / 60, "rail": 1 / 40}, off_graph_weight_per_km=1 / 30, class_weight_per_km={"motorway": 1 / 90}, weight_at_hub={"rail_terminal": {"rail": 4}}, units="h")`

        Required Arguments:

        - `name`: The name of the metric: small letters, digits and `_`, starting with a letter; not `length`

        Optional Arguments:

        - `weight_per_km`: The weight of 1 km: the weight of an edge is its weight per km times its km. The lengths of the geograph must be in km
            - A number is the weight per km of every edge
            - A dict is `{edge mode: weight of 1 km}` (see `class_table`). The dict must have the edge mode of each class that has an edge and that `class_weight_per_km` does not name. None closes an edge mode
            - The edge mode of an edge without a class is None. With a dict, the key None gives the weight per km of such an edge, and the dict must have it when the geograph has such an edge. `weight_at_hub` adds nothing to it
        - `class_weight_per_km`: With `weight_per_km`, `{name of a class: weight of 1 km}`: the weight per km of the edges of this class, in place of the weight per km of their edge mode. None closes a class
        - `weight_at_hub`: With `weight_per_km`, `{node mode of a hub: {edge mode: weight}}`. A hub is a port, an airport or a rail terminal. This is the weight that is added to an edge of this edge mode when it leaves a node of this node mode, and when it enters one. `{"port": {"sea": 12}}` adds 12 to each sea edge that enters a port, and to each sea edge that leaves a port. A hub weight is a number of zero or more: it cannot be None
        - `weighted_sum_of`: `{name of a metric: coefficient}`: the weight of an edge is the sum of its weight in each metric times the coefficient, a finite number above zero. `length` may be one of the metrics. An edge that is closed in one of these metrics is closed in the sum. The sum keeps its weights when one of these metrics is created again
        - `edge_weight_fn`: A function that takes the dictionary of an edge (see `get_edges`) and returns its weight. It is called once for each edge, and for the edges only. It needs `off_graph_weight_per_km`
        - `off_graph_weight_per_km`: The weight of 1 km of an off-graph leg, a finite number of zero or more. An off-graph leg is the straight line between a point of a query and its node
            - `edge_weight_fn` and a dict of `weight_per_km` need it
            - When it is None, a number of `weight_per_km` gives this weight, and a sum adds the weights per km of the off-graph legs of its metrics
        - `edge_weights`: `{(origin_id, destination_id): weight}`: the weight of these edges, in place of the weight computed above
        - `units`: The units of the weights, as free text
        - `description`: Where the weights come from, as free text; the text of this call when None
        - `lazy`: If `True`, defer computing edge weights until `prepare()` or the next read. When replacing an existing metric with `edge_weight_fn` or a self-referencing `weighted_sum_of`, the call computes the weights at once even with `lazy=True`. If `False`, compute them now.

        Raises:

        - `TypeError`: `lazy` is not a bool, or `edge_weight_fn` is not callable
        - `ValueError`: An argument breaks a rule above. The message names the argument, or the two nodes of the first edge with a weight below zero or not a number
        """
        self._sync_graph_edits()
        if not isinstance(lazy, bool):
            raise TypeError("lazy must be a bool.")
        self._check_metric_name(name)
        self._check_one_weight_definition(
            weight_per_km, weighted_sum_of, edge_weight_fn
        )
        self._check_weight_per_km_arguments(
            weight_per_km, class_weight_per_km, weight_at_hub
        )
        self._check_edge_weight_fn_arguments(
            edge_weight_fn, off_graph_weight_per_km
        )
        for arg_name, arg_value in (
            ("class_weight_per_km", class_weight_per_km),
            ("weight_at_hub", weight_at_hub),
            ("weighted_sum_of", weighted_sum_of),
            ("edge_weights", edge_weights),
        ):
            if arg_value is not None and not isinstance(arg_value, Mapping):
                raise TypeError(f"{arg_name} must be a dict, not {arg_value!r}")
        if weight_at_hub is not None:
            for hub, modes in weight_at_hub.items():
                if not isinstance(modes, Mapping):
                    raise TypeError(
                        f"weight_at_hub[{hub!r}] must be a dict, "
                        f"not {modes!r}"
                    )
        description = description or build_default_description(
            weight_per_km=weight_per_km,
            class_weight_per_km=class_weight_per_km,
            weight_at_hub=weight_at_hub,
            weighted_sum_of=weighted_sum_of,
            edge_weight_fn=edge_weight_fn,
            off_graph_weight_per_km=off_graph_weight_per_km,
            edge_weights=edge_weights,
        )
        replaces_self_in_sum = (
            weighted_sum_of is not None
            and name in weighted_sum_of
            and name in self._metrics
        )
        replaces_self_with_fn = (
            edge_weight_fn is not None and name in self._metrics
        )
        available_metrics = (
            tuple(self._metrics) if edge_weight_fn is not None else None
        )
        definition = MetricDefinition(
            weight_per_km=(
                dict(weight_per_km)
                if isinstance(weight_per_km, dict)
                else weight_per_km
            ),
            class_weight_per_km=(
                dict(class_weight_per_km)
                if class_weight_per_km is not None
                else None
            ),
            weight_at_hub=(
                {hub: dict(modes) for hub, modes in weight_at_hub.items()}
                if weight_at_hub is not None
                else None
            ),
            weighted_sum_of=(
                dict(weighted_sum_of) if weighted_sum_of is not None else None
            ),
            edge_weight_fn=edge_weight_fn,
            off_graph_weight_per_km=off_graph_weight_per_km,
            edge_weights=(
                dict(edge_weights) if edge_weights is not None else None
            ),
            available_metrics=available_metrics,
        )
        used_metrics: frozenset[str] | None = None
        if lazy and not replaces_self_in_sum and not replaces_self_with_fn:
            resolved_off_graph_weight_per_km = (
                self._validate_lazy_metric_definition(name, definition)
            )
            weights = None
        else:
            weights, resolved_off_graph_weight_per_km, used_metrics = (
                self._compute_weights_from_definition(name, definition)
            )
        # Replacing a metric with a definition that reads its own prior weights
        # detaches the new metric, because the prior version no longer exists.
        if replaces_self_in_sum or (
            used_metrics is not None and name in used_metrics
        ):
            stored_definition = None
            plain_sum_of = None
        else:
            if (
                definition.available_metrics is not None
                and name in definition.available_metrics
            ):
                definition = replace(
                    definition,
                    available_metrics=tuple(
                        m for m in definition.available_metrics if m != name
                    ),
                )
            stored_definition = definition
            plain_sum_of = (
                None
                if weighted_sum_of is None or edge_weights
                else dict(weighted_sum_of)
            )
        # Before replacing `name`, freeze any metric that depended on the
        # previous definition of `name` so it keeps its prior weights.
        self._detach_dependent_metrics(name)
        # The metric is kept when every check has passed
        self._metrics[name] = Metric(
            name,
            units,
            description,
            weights,
            resolved_off_graph_weight_per_km,
            plain_sum_of=plain_sum_of,
            definition=stored_definition,
            used_metrics=(
                used_metrics if stored_definition is not None else None
            ),
        )

    def _validate_lazy_metric_definition(
        self, name: str, definition: MetricDefinition
    ) -> float:
        # Validate definition arguments and resolve `off_graph_weight_per_km`
        # without reading edge arrays, so `create_metric(..., lazy=True)` fails
        # fast on invalid settings and keeps `metric_table` accurate.
        if definition.edge_weights is not None:
            for edge, weight in definition.edge_weights.items():
                if not (isinstance(edge, tuple) and len(edge) == 2):
                    raise ValueError(
                        "edge_weights keys must be (origin_id, destination_id) "
                        f"pairs: got {edge!r}"
                    )
                if weight is not None:
                    parsed = float(weight)
                    if not parsed >= 0:
                        raise ValueError(
                            f"edge_weights weight for {edge!r} must be zero "
                            f"or more: got {weight!r}"
                        )
        if definition.weighted_sum_of is not None:
            summed_off_graph = resolve_weighted_sum_off_graph_weight(
                definition.weighted_sum_of,
                {"length": self._read_metric("length"), **self._metrics},
            )
            off_graph = (
                summed_off_graph
                if definition.off_graph_weight_per_km is None
                else definition.off_graph_weight_per_km
            )
            return parse_off_graph_weight_per_km(name, off_graph)
        if definition.weight_per_km is not None:
            _, _, off_graph = resolve_weights_per_km(
                definition.weight_per_km,
                definition.class_weight_per_km,
                definition.weight_at_hub,
                definition.off_graph_weight_per_km,
                self.class_table,
                self.node_mode_table,
                edge_class_ids=None,
            )
            return parse_off_graph_weight_per_km(name, off_graph)
        return parse_off_graph_weight_per_km(
            name, definition.off_graph_weight_per_km
        )

    def _check_metric_name(self, name: str) -> None:
        """Raise a ValueError when `name` cannot name a metric: small letters,
        digits and `_`, starting with a letter, and not `length`."""
        if (
            not (
                isinstance(name, str) and re.fullmatch("[a-z][a-z0-9_]*", name)
            )
            or name == "length"
        ):
            raise ValueError(
                "The name of a metric has small letters, digits and '_', starts "
                f"with a letter and is not 'length': got {name!r}"
            )

    def _check_one_weight_definition(
        self,
        weight_per_km: float | dict | None,
        weighted_sum_of: dict[str, float] | None,
        edge_weight_fn: Callable | None,
    ) -> None:
        """Raise a ValueError unless the caller defines the weights with exactly
        one of `weight_per_km`, `weighted_sum_of` and `edge_weight_fn`."""
        if [weight_per_km, weighted_sum_of, edge_weight_fn].count(None) != 2:
            raise ValueError(
                "create_metric takes exactly one of weight_per_km, "
                "weighted_sum_of and edge_weight_fn"
            )

    def _check_weight_per_km_arguments(
        self,
        weight_per_km: float | dict | None,
        class_weight_per_km: dict | None,
        weight_at_hub: dict | None,
    ) -> None:
        """Raise a ValueError when `class_weight_per_km` or `weight_at_hub` comes
        without `weight_per_km`, or when `weight_per_km` comes on a geograph whose
        lengths are not in km."""
        if weight_per_km is None:
            if class_weight_per_km is not None:
                raise ValueError(
                    "class_weight_per_km needs weight_per_km: it replaces the "
                    "weight per km of the edge mode of a class"
                )
            if weight_at_hub is not None:
                raise ValueError(
                    "weight_at_hub needs weight_per_km: a hub weight is added "
                    "to the weight that a weight per km gives"
                )
        elif self.geograph_units != "km":
            raise ValueError(
                "weight_per_km needs lengths in km: the lengths of this "
                f"geograph are in {self.geograph_units!r}"
            )

    def _check_edge_weight_fn_arguments(
        self,
        edge_weight_fn: Callable | None,
        off_graph_weight_per_km: float | None,
    ) -> None:
        """Raise a TypeError when `edge_weight_fn` is not callable, or a
        ValueError when it comes without `off_graph_weight_per_km`."""
        if edge_weight_fn is None:
            return
        if not callable(edge_weight_fn):
            raise TypeError("edge_weight_fn must be callable or None")
        if off_graph_weight_per_km is None:
            raise ValueError(
                "edge_weight_fn needs off_graph_weight_per_km: the weight of 1 km "
                "of an off-graph leg. The function is called for the edges only"
            )

    def remove_metric(self, name: str) -> None:
        """
        Function:

        - Remove a metric that `create_metric` made, or that a loader read
        - Example: `geograph.remove_metric("hours")`

        Required Arguments:

        - `name`: The name of a metric of `metrics`, other than `length`; an unknown name raises a ValueError
        """
        if name == "length":
            raise ValueError("The metric 'length' cannot be removed")
        self._read_metric(name, compute_weights=False)
        self._detach_dependent_metrics(name)
        del self._metrics[name]
        self._remove_metric_hierarchies(name)

    def _detach_dependent_metrics(self, name: str) -> None:
        # A metric that reads `name` (via `weighted_sum_of` or `edge_weight_fn`)
        # keeps its prior weights when `name` is replaced or removed. Compute
        # any lazy dependent first, then drop its `plain_sum_of` and `definition`.
        for metric_record in self._metrics.values():
            if metric_record.name == name:
                continue
            if name not in self._get_metric_dependencies(metric_record):
                continue
            if metric_record.weights is None:
                self._ensure_metric_weights(metric_record)
            if name in self._get_metric_dependencies(metric_record):
                metric_record.plain_sum_of = None
                metric_record.definition = None
                metric_record.used_metrics = None

    def create_elevation_metrics(
        self,
        *,
        cache_dir: str | os.PathLike | None = None,
        keep_tiles: bool = True,
    ) -> None:
        """
        Function:

        - Create two metrics from the elevation of the ground: `elevation_gain`, the metres that each edge climbs along its line, and `elevation_loss`, the metres that it descends. Their units are `m`
        - Example: `city.create_elevation_metrics()`, then `city.get_shortest_path(origin_node, destination_node, metric="elevation_gain")` finds the route that climbs the fewest metres. A metric of fuel reads both values of an edge in its function, as `edge["metric_weights"]["elevation_gain"]` (see `create_metric`)
        - The line of an edge is its origin node, its shape points and its destination node. The call reads the elevation every 30 m along this line, so a climb between two nodes counts. Along a route without a ferry, a sea lane, a flight or a node on a void, the gains minus the losses add up to the difference of the elevations of its two end nodes, within 1 m plus 0.1 m for each edge: `get_node_elevations` rounds each elevation to the metre, and the geograph keeps each gain and loss in decimetres. Each edge reads its own line in its own direction. So on a two-way street, the gain of one edge is the loss of the other
        - The geograph keeps the values in decimetres, until an edit. A save writes them, and not the two metrics. A geograph loaded from such a file reads them from the file and reads no tile, so it gets the same values
        - The elevations come from the AWS Terrain Tiles (format `skadi`, a grid of about 30 m). The first call downloads the tiles of the area of the geograph into the cache directory: up to 19 MB for each square of 1 x 1 degree. A later call reads them from the cache. `clear_geograph_cache` does not remove them
        - Before it downloads, the call counts the missing tiles. When they pass 100 MB (`scgraph.infrastructure.files.LARGE_DOWNLOAD_BYTES`), it logs one warning with their count and their size
        - The call holds one tile at a time in memory (26 MB), 20 bytes for each edge, 6 for each node, and about 650 bytes for each edge on a bridge or in a tunnel. It reads each tile once. Its time grows with the km of the edges: a few seconds for the streets of a large city
        - The two metrics replace the metrics of the same names. An edit of the network removes them with a `UserWarning`, because they have no recomputable definition (see `add_edge`)
        - An off-graph leg climbs nothing: its weight is 0 in both metrics
        - An edge of the edge mode `sea` or `air`, or of the class `ferry`, climbs nothing: its weight is 0 in both metrics, because the tiles give the sea floor under a ship. A geograph without classes reads the tiles for every edge
        - A bridge, a tunnel and a connector take their gain and loss from the elevations of their two end nodes only, because the ground under them means nothing. So their gain minus their loss is the difference of the elevations of their nodes, within about 1 m of the rounded elevations that `get_node_elevations` gives. A connector is a straight line that a pipeline draws between a port or a terminal and a road or a railway (the class `road_connector` or `rail_connector`)
        - A long bridge or tunnel is often mapped as several ways, and the ground at the node where two of them meet means nothing. An end of a bridge or a tunnel is a node with an edge on the bridge or in the tunnel and an edge on the ground. A node inside a bridge or a tunnel gets an elevation on the line between its two nearest ends, in proportion to the length along the bridge or the tunnel from each end. So the bridge or the tunnel climbs at one grade between them. A node with one end gets the elevation of this end, and a node without an end keeps the elevation of the ground. An end on a void is left out
        - The call knows the bridges and the tunnels when `load_from_osm` built the geograph in this session. The option `elevation` of `osm_extract_ways` and the pipelines use this rule. A network file does not store the bridges and the tunnels, and an edit removes them too. So when a geograph loaded from a file has no elevations, a bridge gets the elevations of the ground under it, and a tunnel those of the ground above it
        - A grid point without an elevation (a void) is skipped. A grid point below 0 m reads 0 m: under water, the tiles give the bed of the sea, and a road beside the water must not dive to it. So the few roads below sea level, such as at the Dead Sea, read 0 m
        - In very steep terrain, such as a gorge of the Himalaya, a few edges climb more than their road can: a node may read the slope hundreds of metres above its road
        - Credit: the description of each metric (see `metric_table`) gives the credit lines of the tiles. Give them where you show a result

        Optional Arguments:

        - `cache_dir`: The cache directory that keeps the tiles, in its folder `elevation`. None is the cache directory of scgraph (see `load_geograph`)
        - `keep_tiles`: Whether to keep the tiles in the cache. False deletes each tile that the call downloaded, just after its read. The disk then holds one downloaded tile at a time, and a later call downloads it again. The tiles that the cache held before the call stay. Use it for a large area: the roads of Brazil touch up to 821 tiles, up to 15.6 GB

        Raises:

        - `FileNotFoundError`: `SCGRAPH_OFFLINE` is `1`, and the cache does not hold a tile. The message names the tile
        - `requests.RequestException`: A download failed. No metric is created
        - `ValueError`: An edge climbs or descends more than 6,553.5 m, the most that the decimetres of the geograph hold, also without a save
        """
        gains_dm, losses_dm, _ = self._read_elevations(cache_dir, keep_tiles)
        source = elevation_tiles.SOURCE
        for name, verb, decimetres in (
            ("elevation_gain", "climbs", gains_dm),
            ("elevation_loss", "descends", losses_dm),
        ):
            description = (
                f"The metres that each edge {verb} along its line, read every "
                f"{elevation_tiles.SAMPLE_SPACING_M} m from elevation tiles "
                f"that scgraph transformed. Source: {source['credit']} "
                f"License: {source['license']}, {source['license_url']}"
            )
            weights = elevations.decode_decimetres(decimetres)
            self._detach_dependent_metrics(name)
            self._metrics[name] = Metric(
                name,
                "m",
                description,
                weights,
                0.0,
                is_read_from_decimetres=True,
            )

    def get_node_elevations(
        self,
        node_ids: list[int] | None = None,
        *,
        cache_dir: str | os.PathLike | None = None,
        keep_tiles: bool = True,
    ) -> list[int | None]:
        """
        Function:

        - Get the elevation of each node, in metres above the EGM96 geoid (the mean sea level), as the elevation tiles give it, rounded to the metre
        - A node inside a bridge or a tunnel gets an elevation on the line between its ends, as `create_elevation_metrics` says. A node on a void of the tiles gets None. A node of the node mode `sea` gets 0: the tiles give the sea floor under a ship. A port gets the elevation of the road node, or else the rail node, that its connector joins, so the connector climbs nothing: the point of a port is rounded in its table, and its ground may be a hill above the quay or the bed of a lake. A port joined to no road or rail node gets 0
        - A geograph with elevations (from a network file, or from `create_elevation_metrics`) reads them. Another geograph reads the tiles of the requested nodes only, and of the two ends of a requested node inside a bridge or a tunnel, with the same reader and rounding, and keeps nothing. Both give the same values
        - The highest point of an edge that reads the tiles may lie between its two nodes. It is at most the smaller of (the elevation of its origin + its elevation gain) and (the elevation of its destination + its elevation loss). The bound does not hold for a ferry, a sea lane or a flight, which climb nothing
        - Example: `geograph.get_node_elevations([0, 1])` gives `[2370, 2394]`

        Optional Arguments:

        - `node_ids`: The ids of the nodes, in the order of the result. None gives every node
        - `cache_dir`, `keep_tiles`: As in `create_elevation_metrics`

        Raises:

        - `TypeError`, `ValueError`: A node id is not the id of a node of the geograph. The check comes before any tile read
        - `FileNotFoundError`: `SCGRAPH_OFFLINE` is `1`, and the cache does not hold a tile
        - `requests.RequestException`: A download failed
        """
        node_count = len(self.nodes)
        if node_ids is None:
            node_ids = range(node_count)
        node_ids = [check_node_id(i, node_count, "Node") for i in node_ids]
        self._read_edge_arrays()  # an edit drops the elevations of the geograph
        if self._elevations is not None:
            node_elevations = self._elevations[2]
        else:
            nearest_ends = {}
            if self._edge_is_bridge_or_tunnel is not None:
                is_on_ground, _, is_bridge_or_tunnel = (
                    self._classify_edges_for_elevation()
                )
                nearest_ends = _find_nearest_ends(
                    *self._read_edge_arrays(),
                    self.nodes,
                    is_bridge_or_tunnel,
                    is_on_ground,
                )
            # A node inside a bridge or a tunnel needs its two nearest ends
            requested = set(node_ids).union(
                end_id
                for node_id in node_ids
                for end_id, _ in nearest_ends.get(node_id, ())
            )
            get_point = self._make_node_point_reader()
            node_elevations = self._read_node_elevations_from_tiles(
                lambda i: get_point(i) if i in requested else None,
                cache_dir=cache_dir,
                keep_tiles=keep_tiles,
            )
            _place_inside_nodes(node_elevations, nearest_ends, node_ids)
            node_elevations = elevation_tiles.round_elevations(node_elevations)
        return [
            (
                None
                if node_elevations[node_id] == elevation_tiles.VOID
                else node_elevations[node_id]
            )
            for node_id in node_ids
        ]

    def _make_node_point_reader(self) -> Callable:
        # Return the function that gives the point where the elevation of a node
        # is read, or None for a node at 0 m (`scgraph.network_model.node_modes`)
        nodes, node_mode_ids = self.nodes, self._read_node_mode_ids()
        sea_mode_ids = self._find_node_mode_ids(NODE_MODES_AT_SEA_LEVEL)
        land_node_of_port = self._find_land_nodes_of_ports()

        def get_node_point(node_id):
            if node_id in land_node_of_port:
                node_id = land_node_of_port[node_id]
            if node_id is None or node_mode_ids[node_id] in sea_mode_ids:
                return None
            return nodes[node_id]

        return get_node_point

    def _find_land_nodes_of_ports(self) -> dict[int, int | None]:
        # The node that each port joins by an edge, of the first node mode of
        # `NODE_MODES_THAT_PORTS_READ` that it reaches, or None
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays()
        )
        node_mode_ids = self._read_node_mode_ids()
        ranks = {}
        for rank, name in enumerate(NODE_MODES_THAT_PORTS_READ):
            ranks.update(dict.fromkeys(self._find_node_mode_ids({name}), rank))
        port_mode_ids = self._find_node_mode_ids({"port"})
        land_node_of_port = {}
        for port_id in range(len(node_mode_ids)):
            if node_mode_ids[port_id] not in port_mode_ids:
                continue
            neighbours = [
                edge_destination_node_ids[edge_id]
                for edge_id in range(
                    node_first_edge_ids[port_id],
                    node_first_edge_ids[port_id + 1],
                )
                if node_mode_ids[edge_destination_node_ids[edge_id]] in ranks
            ]
            land_node_of_port[port_id] = min(
                neighbours,
                key=lambda node_id: ranks[node_mode_ids[node_id]],
                default=None,
            )
        return land_node_of_port

    def _find_node_mode_ids(self, names: frozenset) -> set[int]:
        # The ids of the node modes of these names
        rows = self.node_mode_table
        return {i for i, row in enumerate(rows) if row["name"] in names}

    def _read_node_elevations_from_tiles(
        self, get_node_point, **tile_options
    ) -> array:
        # The elevation of each node from the tiles, and no edge
        _, _, node_elevations = elevation_tiles.compute_elevation_changes(
            get_edge_line=lambda edge_id: [],
            edge_count=0,
            get_node_point=get_node_point,
            node_count=len(self.nodes),
            **tile_options,
        )
        return node_elevations

    def _classify_edges_for_elevation(self) -> tuple[bytes, bytes, bytes]:
        # Return three flags by edge id. The first marks an edge on the ground,
        # which reads the tiles along its line. The second marks a bridge, a
        # tunnel or a connector. They do not follow the ground, so their gain
        # and loss come from the elevations of their two end nodes. The third
        # marks a bridge or a tunnel. A ferry, a sea lane or a flight has no
        # flag.
        edge_count = len(self._read_edge_arrays()[1])
        # Without classes, the sets below are empty, so no edge is skipped
        edge_class_ids = self._read_edge_class_ids() or bytes(edge_count)
        skipped_ids = find_class_ids_without_elevation(self.class_table)
        two_end_ids = find_class_ids_read_at_two_ends(self.class_table)
        flags = self._edge_is_bridge_or_tunnel or bytes(edge_count)
        is_bridge_or_tunnel = bytes(
            flag and class_id not in skipped_ids
            for flag, class_id in zip(flags, edge_class_ids)
        )
        is_read_at_two_ends = bytes(
            flag or class_id in two_end_ids
            for flag, class_id in zip(is_bridge_or_tunnel, edge_class_ids)
        )
        is_on_ground = bytes(
            not (flag or class_id in skipped_ids)
            for flag, class_id in zip(is_read_at_two_ends, edge_class_ids)
        )
        return is_on_ground, is_read_at_two_ends, is_bridge_or_tunnel

    def _read_elevations(
        self, cache_dir: str | os.PathLike | None, keep_tiles: bool
    ) -> tuple:
        # Return the elevation gain and loss of each edge in decimetres, and the
        # elevation of each node in metres: the arrays of the network file, or
        # the values of the tiles, which the geograph then keeps until an edit
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays(check_edge_count=True)
        )
        if self._elevations is not None:
            return self._elevations
        nodes, shapes = self.nodes, self.intermediate_nodes or []
        edge_count = len(edge_destination_node_ids)
        is_on_ground, is_read_at_two_ends, is_bridge_or_tunnel = (
            self._classify_edges_for_elevation()
        )
        nearest_ends = {}
        if self._edge_is_bridge_or_tunnel is not None:
            nearest_ends = _find_nearest_ends(
                *self._read_edge_arrays(),
                nodes,
                is_bridge_or_tunnel,
                is_on_ground,
            )
        # The edges come in the order of their origins, so the row of shapes of
        # an origin is read once for all its edges
        row_of = functools.lru_cache(maxsize=1)(
            lambda origin_id: (
                shapes[origin_id] if origin_id < len(shapes) else {}
            )
        )

        def find_origin_id(edge_id):
            # The last node whose first edge id is not above the id of the edge
            return bisect_right(node_first_edge_ids, edge_id) - 1

        def get_edge_line(edge_id):
            if not is_on_ground[edge_id]:
                return []
            origin_id = find_origin_id(edge_id)
            destination_id = edge_destination_node_ids[edge_id]
            line = [
                nodes[origin_id],
                *row_of(origin_id).get(destination_id, ()),
            ]
            return line + [nodes[destination_id]]

        gains, losses, node_elevations = (
            elevation_tiles.compute_elevation_changes(
                get_edge_line=get_edge_line,
                edge_count=edge_count,
                get_node_point=self._make_node_point_reader(),
                node_count=len(nodes),
                cache_dir=cache_dir,
                keep_tiles=keep_tiles,
            )
        )
        _place_inside_nodes(node_elevations, nearest_ends, nearest_ends.keys())
        if nearest_ends:
            # A port takes the elevation of its land node, which may now lie
            # inside a bridge. Only a pipeline gives a geograph both ports and
            # the flags of its bridges, and it reads all the nodes here.
            for port_id, land_id in self._find_land_nodes_of_ports().items():
                if land_id in nearest_ends:
                    node_elevations[port_id] = node_elevations[land_id]
        for edge_id in range(edge_count):
            if is_read_at_two_ends[edge_id]:
                start = node_elevations[find_origin_id(edge_id)]
                end = node_elevations[edge_destination_node_ids[edge_id]]
                if not (math.isnan(start) or math.isnan(end)):
                    gains[edge_id], losses[edge_id] = (
                        max(0, end - start),
                        max(0, start - end),
                    )
        # The error names every edge above the limit, and the ten largest with
        # their ends and their length, so that one failed build of a network
        # says where to look
        too_high = sorted(
            (
                edge_id
                for edge_id in range(edge_count)
                if max(gains[edge_id], losses[edge_id])
                > elevations.MAX_METRES
            ),
            key=lambda edge_id: -max(gains[edge_id], losses[edge_id]),
        )
        if too_high:
            lengths = self._read_edge_arrays()[2]
            worst = "; ".join(
                f"edge {edge_id} from {nodes[find_origin_id(edge_id)]} to "
                f"{nodes[edge_destination_node_ids[edge_id]]}, "
                f"length {lengths[edge_id]:.3f}, "
                f"climbs {gains[edge_id]:.1f} m, descends {losses[edge_id]:.1f} m"
                for edge_id in too_high[:10]
            )
            raise ValueError(
                f"{len(too_high)} edges climb or descend more than "
                f"{elevations.MAX_METRES} m, the most that a network file "
                f"stores. The largest: {worst}"
            )
        encode = elevations.encode_decimetres
        self._elevations = (
            encode(gains),
            encode(losses),
            elevation_tiles.round_elevations(node_elevations),
        )
        return self._elevations

    def get_graph_object(self, metric: str | None = None) -> Graph:
        """
        Function:

        - Get the `Graph` that a search by a metric runs on: the edges of the geograph, with the weights of the metric. A search called on it returns the total of the metric under the key `length`
        - For `length`, it is `graph_object`. For another metric, the graph is built at the first call and kept until the metric is created again or removed
        - On a reduced geograph (see `create_reduction`), the graph reads the reduction of the geograph. The first call after `create_reduction(lazy=True)` builds the reduction for the metrics of the geograph. When a metric was created, created again or removed since the build, the call builds the reduction again. A build takes about the time of `create_reduction()` with these metrics.
        - The graph of a metric is also replaced when the reduction is built again or dropped: at `create_reduction()`, at `remove_reduction()`, at an edit, at `reset_cache()`, at `graph_object.reset_cache()`, and when another metric changes. A graph that the caller kept still reads the replaced reduction and keeps it in memory: call `get_graph_object` again after such a change. A new metric made with `weighted_sum_of` needs no new reduction, unless it has `edge_weights` or a metric that it names was created again or removed
        - Example: `geograph.get_graph_object("hours").dijkstra(origin_id=0, destination_id=2)`

        Optional Arguments:

        - `metric`: The name of a metric of `metrics`; an unknown name raises a ValueError. None is the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it
        """
        if metric is None:
            metric = self.default_metric
        if (
            metric == "length"
            and not self._metrics
            and not self._reduction_metrics
        ):
            graph = self.graph_object
            graph_reduction = graph._reduction
            if graph_reduction is self._reduction and (
                graph_reduction is not None
                or (
                    self._reduction_settings is None
                    and not graph._has_reduction_settings
                )
            ):
                return graph
        metric_record = self._read_metric(metric)
        reduction = self._read_reduction()
        if metric_record.graph_object is None:
            node_first_edge_ids, edge_destination_node_ids, _ = (
                self._read_edge_arrays()
            )
            # The graph reads the three arrays in place and keeps them alive
            graph = Graph._from_edge_arrays(
                node_first_edge_ids,
                edge_destination_node_ids,
                metric_record.weights,
            )
            if reduction is not None and metric_record.plain_sum_of is None:
                self._reduce_graph_of_metric(
                    graph,
                    reduction,
                    self._find_reduction_metric_id(metric_record),
                )
            elif reduction is not None:
                # The graph of a plain sum reads the arrays of the reduction,
                # with the weights of the sum as its one metric
                self._reduce_graph_of_metric(
                    graph,
                    reduction.with_metric_weights(
                        *self._get_reduction_weights_of_metric(
                            reduction, metric_record
                        )
                    ),
                    0,
                )
            self._apply_hierarchy_settings(metric, graph)
            metric_record.graph_object = graph
        return metric_record.graph_object
