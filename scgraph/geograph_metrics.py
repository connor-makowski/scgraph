"""The metrics of a `GeoGraph`.

This module is internal. `GeoGraphMetrics` is the mixin of `GeoGraph` that creates, reads and
removes the metrics, and builds the graph that a search by a metric runs on. It reads the
arrays of the edges with the methods of `GeoGraphEdges`: a mixin calls a method of another
mixin through `self`. `scgraph/geograph_reduction.py` explains the reduction that the graph
of each metric reads.
"""

import functools
from dataclasses import replace
from scgraph.utils import get_units_per_km
from scgraph.metrics import (
    Metric,
    parse_off_graph_weight_per_km,
    compute_weights_from_weighted_sum,
    compute_weights_from_function,
    build_default_description,
    resolve_weights_per_km,
    copy_with_edge_weights,
    check_weights,
)
from scgraph import network_file
from scgraph.edge_classes import (
    find_class_ids_read_at_two_ends,
    find_class_ids_without_elevation,
)
from scgraph.graph_utils import check_node_id
from scgraph.helpers import elevation_tiles
from scgraph.node_modes import (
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
from collections.abc import Callable, Iterable, Sequence
from scgraph import Graph

try:
    from scgraph.cpp import compute_weights_from_km
except ImportError:
    from scgraph.helpers.metric_weights import compute_weights_from_km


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
    junction node at its point (`scgraph.turn_restrictions`), and a copy may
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

    def _remove_metrics(self) -> None:
        # Remove every metric other than `length`, at an edit of the network, and
        # warn with their names. The edit dropped the reduction of
        # `graph_object`, so the geograph drops its own reduction too, with the
        # marks of the reduction rule, which may not fit the new edges. It
        # keeps the reduction rule for the next build.
        self._drop_reduction()
        if self._metrics:
            warnings.warn(
                "An edit of the network removed its metrics "
                f"{list(self._metrics)}. Create them again with `create_metric`.",
                stacklevel=3,
            )
            self._metrics = {}

    def _drop_metric_graphs(self) -> None:
        # Forget the graph of each metric other than `length`, so that no graph
        # keeps a replaced reduction alive. `get_graph_object` builds it again.
        for metric_record in self._metrics.values():
            metric_record.graph_object = None

    def _read_metrics(self) -> dict[str, Metric]:
        # Return the metrics other than `length`, by name. A geograph with
        # metrics first reads its edges: an edit made on `graph_object` removes
        # the metrics here.
        if self._metrics:
            self._read_edge_arrays()
        return self._metrics

    def _read_metric(self, metric: str) -> Metric:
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
        metrics = self._read_metrics()
        if metric not in metrics:
            raise ValueError(
                f"Unknown metric {metric!r}: the metrics of this geograph are "
                f"{['length', *metrics]}. An edit of the network removes the "
                "metrics other than 'length'"
                + (
                    f". {metric!r} is the `default_metric` of this geograph: "
                    "create this metric again, or set `default_metric`"
                    if metric == self.default_metric
                    else ""
                )
            )
        return metrics[metric]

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
            for metric_record in self._read_metrics().values()
        ]

    @property
    def metrics(self) -> list[str]:
        """
        The name of each metric, in the order of `metric_table`: `length` first, then
        the metrics that `create_metric` made. A search takes one of these names as
        its `metric`.
        """
        return ["length", *self._read_metrics()]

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
    ) -> None:
        """
        Function:

        - Create a metric: one weight for each edge, under a name. `get_shortest_path(metric=name)` then finds the route with the smallest total of these weights
        - Every optional argument is None by default. A call gives exactly one of `weight_per_km`, `weighted_sum_of` and `edge_weight_fn`. A weight is a number of zero or more. None in place of a weight closes its edges: no route by this metric takes them. An edge mode is the kind of transport of an edge: `road`, `rail`, `sea` or `air`
        - The weights are computed at the call. A metric of the same name is replaced, and no other metric changes. An edit of the network removes the metric (see `add_edge`)
        - On a reduced geograph, the next query builds the reduction again for the new metric, unless it is a weighted sum of metrics (see `reduce`)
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

        Raises:

        - `ValueError`: An argument breaks a rule above. The message names the argument, or the two nodes of the first edge with a weight below zero or not a number
        """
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
        description = description or build_default_description(
            weight_per_km=weight_per_km,
            class_weight_per_km=class_weight_per_km,
            weight_at_hub=weight_at_hub,
            weighted_sum_of=weighted_sum_of,
            edge_weight_fn=edge_weight_fn,
            off_graph_weight_per_km=off_graph_weight_per_km,
            edge_weights=edge_weights,
        )
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays(check_edge_count=True)
        )
        if edge_weight_fn is None:
            weights, off_graph_weight_per_km = self._compute_metric_weights(
                weight_per_km,
                class_weight_per_km,
                weight_at_hub,
                weighted_sum_of,
                off_graph_weight_per_km,
            )
        else:
            weights = compute_weights_from_function(
                edge_weight_fn, self._iter_edge_dicts(self._iter_edges())
            )
        if edge_weights:
            weights = copy_with_edge_weights(
                weights,
                edge_weights,
                node_first_edge_ids,
                edge_destination_node_ids,
            )
        if edge_weight_fn is not None or edge_weights:
            # The kernel of the weights per km checked its weights. A sum of
            # checked weights with coefficients above zero needs no check.
            check_weights(
                name, weights, node_first_edge_ids, edge_destination_node_ids
            )
        # The metric is kept when every check has passed
        self._metrics[name] = Metric(
            name,
            units,
            description,
            weights,
            parse_off_graph_weight_per_km(name, off_graph_weight_per_km),
            plain_sum_of=(
                None
                if weighted_sum_of is None or edge_weights
                else dict(weighted_sum_of)
            ),
        )
        self._clear_plain_sum_of(name)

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
        """Raise a ValueError when `edge_weight_fn` comes without
        `off_graph_weight_per_km`."""
        if edge_weight_fn is not None and off_graph_weight_per_km is None:
            raise ValueError(
                "edge_weight_fn needs off_graph_weight_per_km: the weight of 1 km "
                "of an off-graph leg. The function is called for the edges only"
            )

    def _compute_metric_weights(
        self,
        weight_per_km: float | dict | None,
        class_weight_per_km: dict | None,
        weight_at_hub: dict | None,
        weighted_sum_of: dict[str, float] | None,
        off_graph_weight_per_km: float | None,
    ) -> tuple[array, float | None]:
        """Return the weight of each edge, by edge id, and the weight of 1 km of
        an off-graph leg, for a metric by `weight_per_km` (with
        `class_weight_per_km` and `weight_at_hub`) or by `weighted_sum_of`.
        `create_metric` has checked the arguments and the count of the edges."""
        node_first_edge_ids, edge_destination_node_ids, lengths = (
            self._read_edge_arrays()
        )
        if weighted_sum_of is not None:
            length = replace(self._read_metric("length"), weights=lengths)
            weights, summed_off_graph_weight_per_km = (
                compute_weights_from_weighted_sum(
                    weighted_sum_of, {"length": length, **self._metrics}
                )
            )
            if off_graph_weight_per_km is None:
                off_graph_weight_per_km = summed_off_graph_weight_per_km
            return weights, off_graph_weight_per_km
        edge_class_ids = self._read_edge_class_ids()
        if edge_class_ids is None:
            # No edge has a class: `weight_per_km` is one weight per km for
            # every edge
            edge_class_ids = array(
                "B",
                bytes([network_file.NO_CLASS_ID])
                * len(edge_destination_node_ids),
            )
        class_weights_per_km, hub_weights, off_graph_weight_per_km = (
            resolve_weights_per_km(
                weight_per_km,
                class_weight_per_km,
                weight_at_hub,
                off_graph_weight_per_km,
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
        return weights, off_graph_weight_per_km

    def remove_metric(self, name: str) -> None:
        """
        Function:

        - Remove a metric that `create_metric` made, or that a loader read
        - Example: `geograph.remove_metric("hours")`

        Required Arguments:

        - `name`: The name of a metric of `metrics`, other than `length`; an unknown name raises a ValueError
        """
        self._read_metric(name)
        del self._metrics[name]
        self._clear_plain_sum_of(name)

    def _clear_plain_sum_of(self, name: str) -> None:
        # A sum keeps its weights when a metric that it names is created again
        # or removed, so it is no longer a plain sum
        for metric_record in self._metrics.values():
            if (
                metric_record.plain_sum_of
                and name in metric_record.plain_sum_of
            ):
                metric_record.plain_sum_of = None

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
        - Before it downloads, the call counts the missing tiles. When they pass 100 MB (`scgraph.files.LARGE_DOWNLOAD_BYTES`), it logs one warning with their count and their size
        - The call holds one tile at a time in memory (26 MB), 20 bytes for each edge, 6 for each node, and about 650 bytes for each edge on a bridge or in a tunnel. It reads each tile once. Its time grows with the km of the edges: a few seconds for the streets of a large city
        - The two metrics replace the metrics of the same names. An edit of the network removes them, as it removes every metric (see `add_edge`)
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
            weights = elevation_tiles.decode_decimetres(decimetres)
            self._metrics[name] = Metric(
                name,
                "m",
                description,
                weights,
                0.0,
                is_read_from_decimetres=True,
            )
            self._clear_plain_sum_of(name)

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
        # is read, or None for a node at 0 m (`scgraph.node_modes`)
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
                > elevation_tiles.MAX_METRES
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
                f"{elevation_tiles.MAX_METRES} m, the most that a network file "
                f"stores. The largest: {worst}"
            )
        encode = elevation_tiles.encode_decimetres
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
        - On a reduced geograph (see `reduce`), the graph reads the reduction of the geograph. The first call after `reduce(lazy=True)` builds the reduction for the metrics of the geograph. When a metric was created, created again or removed since the build, the call builds the reduction again. A build takes about the time of `reduce()` with these metrics.
        - The graph of a metric is also replaced when the reduction is built again or dropped: at `reduce`, at an edit, at `graph_object.reset_cache()`, and when another metric changes. A graph that the caller kept still reads the replaced reduction and keeps it in memory: call `get_graph_object` again after such a change. A new metric made with `weighted_sum_of` needs no new reduction, unless it has `edge_weights` or a metric that it names was created again or removed
        - Example: `geograph.get_graph_object("hours").dijkstra(origin_id=0, destination_id=2)`

        Optional Arguments:

        - `metric`: The name of a metric of `metrics`; an unknown name raises a ValueError. None is the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it
        """
        if metric is None:
            metric = self.default_metric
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
            metric_record.graph_object = graph
        return metric_record.graph_object
