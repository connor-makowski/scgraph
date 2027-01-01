"""The metrics of a `GeoGraph`.

This module is internal. `GeoGraphMetrics` is the mixin of `GeoGraph` that creates, reads and
removes the metrics, and builds the graph that a search by a metric runs on. It also adds
the elevations of the network (`add_elevations`), which the function of a metric reads. It reads the
arrays of the edges with the methods of `GeoGraphEdges`: a mixin calls a method of another
mixin through `self`. `scgraph/geographs/geograph_reduction.py` explains the reduction that the graph
of each metric reads.
"""

from dataclasses import replace
from scgraph.infrastructure.argument_checks import check_is_bool
from scgraph.infrastructure.build_lock import run_under_build_lock
from scgraph.infrastructure.read_only_values import (
    ReadOnlyList,
    build_read_only_table,
)
from scgraph.geometry.distances import get_units_per_km
from scgraph.metrics.metric import (
    Metric,
    ARGUMENTS_OF_DEFINITION_IN_FILE,
    MetricDefinition,
    copy_weights,
    decode_definition,
    parse_off_graph_weight_per_km,
    compute_weights_from_weighted_sum,
    compute_weights_from_function,
    compute_weights_from_weights_per_km,
    build_default_description,
    resolve_definition_for_travel_profile,
    resolve_weighted_sum_off_graph_weight,
    resolve_weights_per_km,
    copy_with_edge_weights,
    check_speed_or_share,
    check_weights,
    compute_hours_per_km,
)
from scgraph.network_model import network_file
from scgraph.search.graph_utils import check_node_id
from scgraph.sources import elevation_tiles
from scgraph.metrics.metric import ELEVATION_KEYS
from scgraph.network_model.elevations import (
    VOID,
    remove_credit_of_elevation_tiles,
)
import os
import warnings
import re
from array import array
from math import inf
from collections.abc import Callable, Iterable, Mapping
from scgraph.search.graph_backend import Graph

try:
    from scgraph.cpp import compute_weighted_sum
except ImportError:
    from scgraph.metrics.metric_weights import compute_weighted_sum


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
        # without a definition (loaded from a file or OSMnx), the metrics whose
        # function read the elevations, which the edit drops, plus any
        # `weighted_sum_of` or `edge_weight_fn` metric that transitively
        # depends on one of them.
        return self._list_metric_names_with_dependents(
            {
                name
                for name, record in self._metrics.items()
                if record.definition is None or record.reads_elevations
            }
        )

    def _list_metric_names_with_dependents(self, names: set[str]) -> list[str]:
        # The metrics of `names`, and each metric that depends on one of them,
        # directly or through other metrics, in the order of `metrics`
        names = set(names)
        changed = True
        while changed:
            changed = False
            for name, record in self._metrics.items():
                if name in names:
                    continue
                if any(
                    dep in names
                    for dep in self._get_metric_dependencies(record)
                ):
                    names.add(name)
                    changed = True
        return [name for name in self._metrics if name in names]

    def _invalidate_metrics_on_edit(self) -> None:
        # Handle a graph edit in O(1):
        # 1. Drop the reduction and cached edge arrays / elevations, because
        #    edge ids and topology changed.
        # 2. Remove raw metrics without a definition (and sums depending on them),
        #    emitting one UserWarning with their names.
        # 3. Clear computed weights of recomputable metrics, keeping their
        #    definitions so the next read or `prepare()` computes them lazily.
        self._drop_reductions()
        # The object of a travel profile reads the edges that are open to it.
        # The object of the id None stays: its snapping indexes read the nodes only.
        self._travel_profile_networks = {
            None: self._travel_profile_networks[None]
        }
        if self._elevations is not None:
            warnings.warn(
                "An edit of the network removed its elevations, because its edges "
                "changed. Call `add_elevations()` to add them again.",
                stacklevel=3,
            )
            self.metadata = remove_credit_of_elevation_tiles(self.metadata)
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
                f"{removed_names}, which have no definition to compute again or "
                "read the elevations of the edges. Create them again with "
                "`create_metric`.",
                stacklevel=3,
            )

    def _drop_metrics_for_travel_profiles(self, names: Iterable[str]) -> None:
        # Forget the records of these metrics for each travel profile, because
        # the weights or the definition of these metrics changed
        for network in self._travel_profile_networks.values():
            for name in names:
                network.metrics.pop(name, None)

    def _compute_weights_from_definition(
        self,
        name: str,
        definition: MetricDefinition,
        computing: frozenset[str] = frozenset(),
        records: dict[str, Metric] | None = None,
    ) -> tuple[array | memoryview, float, frozenset[str] | None, bool]:
        # Compute the edge weights, resolved `off_graph_weight_per_km`, (for
        # `edge_weight_fn`) metric keys read from `edge["metric_weights"]`, and
        # whether the function read the elevations of an edge. A sum reads
        # `records`, the metrics of a travel profile, when they are given.
        node_first_edge_ids, edge_destination_node_ids, lengths = (
            self._read_edge_arrays(check_edge_count=True)
        )
        used_metrics: frozenset[str] | None = None
        accessed_edge_keys: set[str] = set()
        if definition.edge_weight_fn is not None:
            accessed_metrics: set[str] = set()
            weights = compute_weights_from_function(
                definition.edge_weight_fn,
                self._iter_edge_dicts(
                    include_metrics=definition.available_metrics,
                    computing=computing,
                ),
                used_metrics=accessed_metrics,
                used_edge_keys=accessed_edge_keys,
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
                    records or {"length": length, **self._metrics},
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
            speed_limits = None
            if definition.share_of_speed_limit is not None:
                speed_limits = self._read_values_of_edges(
                    "edge_speed_limits_in_hundredths_of_km_per_hour"
                )
            weights, off_graph_weight_per_km = (
                compute_weights_from_weights_per_km(
                    definition,
                    self.class_table,
                    self.node_mode_table,
                    node_first_edge_ids,
                    edge_destination_node_ids,
                    lengths,
                    edge_class_ids,
                    self.node_mode_ids,
                    speed_limits,
                )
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
            not accessed_edge_keys.isdisjoint(ELEVATION_KEYS),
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
            or metric_record.is_by_travel_profile
        ):
            return
        next_computing = computing | {metric_record.name}
        weights, off_graph_weight_per_km, used_metrics, reads_elevations = (
            self._compute_weights_from_definition(
                metric_record.name,
                metric_record.definition,
                computing=next_computing,
            )
        )
        metric_record.weights = weights
        metric_record.reads_elevations = reads_elevations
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
        self,
        metric: str,
        *,
        compute_weights: bool = True,
        travel_profile_id: int | None = None,
    ) -> Metric:
        # Return the record of a metric, as `_read_metrics` reads it. The record
        # of `length` is built without a read of the edges. With
        # `travel_profile_id`, return the record of the metric for this travel
        # profile. An unknown metric raises before any record is built.
        if travel_profile_id is not None:
            self._read_metric(metric, compute_weights=False)
            return self._read_metrics_for_travel_profile(travel_profile_id)[
                metric
            ]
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
                f"{['length', *metrics]}. `create_metric` creates a metric. An "
                "edit of the network removes raw metrics that have no definition, "
                "and a part leaves out a metric for a travel profile that it does "
                "not have"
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

    def _read_metrics_for_travel_profile(
        self, travel_profile_id: int | None
    ) -> dict[str, Metric]:
        # The record of each metric that a search of this travel profile reads,
        # by name, `length` first. With the id None, they are the records of the
        # geograph. A call first syncs the edits of `graph_object`. It then
        # builds every record that is missing: so the routes of a query do not
        # depend on the queries before it. A metric for another travel profile is left
        # out: the hours of a truck have no meaning on the route of a car.
        self._sync_graph_edits()
        metrics = {
            "length": self._read_metric("length"),
            **self._read_metrics(),
        }
        if travel_profile_id is None:
            return metrics
        travel_profile = self.travel_profiles[travel_profile_id]
        metrics = {
            name: record
            for name, record in metrics.items()
            if record.travel_profile in (None, travel_profile)
        }
        records = self._get_or_create_travel_profile_network(
            travel_profile_id
        ).metrics
        missing_names = [name for name in metrics if name not in records]
        if missing_names:
            # The weights of each metric, with infinity on each edge that the
            # travel profile may not take. An open edge keeps its weight bit
            # for bit, because w * 1 + 0 is w.
            closing_weights = array(
                "d",
                map(
                    (inf, 0.0).__getitem__,
                    self._read_edge_is_open_to_travel_profile(
                        travel_profile_id
                    ),
                ),
            )
            for name in missing_names:
                record = metrics[name]
                off_graph_weight_per_km = record.off_graph_weight_per_km
                if record.is_by_travel_profile:
                    definition = resolve_definition_for_travel_profile(
                        name, record.definition, travel_profile
                    )
                    weights, off_graph_weight_per_km, _, _ = (
                        self._compute_weights_from_definition(
                            name, definition, records=records
                        )
                    )
                else:
                    weights = self._read_metric_weights(name)
                records[name] = replace(
                    record,
                    weights=compute_weighted_sum(
                        [weights, closing_weights], array("d", [1.0, 1.0])
                    ),
                    off_graph_weight_per_km=off_graph_weight_per_km,
                    min_weight_per_length_unit=None,
                    graph_object=None,
                    travel_profile_id=travel_profile_id,
                )
        # A metric that was created again comes last in `records`
        return {name: records[name] for name in metrics}

    def _read_metric_weights(
        self, metric: str, travel_profile_id: int | None = None
    ) -> array | memoryview:
        # The weight of each edge in a metric, by edge id, for a travel profile
        # when `travel_profile_id` is not None. The record of `length` has no
        # weights: they are the lengths of the edges.
        weights = self._read_metric(
            metric, travel_profile_id=travel_profile_id
        ).weights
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
        `off_graph_weight_per_km`: the weight of 1 km of an off-graph leg. A metric by
        travel profile has its `definition` in place of this weight. A metric for one
        travel profile also has the name of this profile, `travel_profile`. The list and its
        rows are read-only: `create_metric` takes the arguments of a `definition`.
        """
        length = {"name": "length", "units": self.geograph_units}
        if self._length_description is not None:
            length["description"] = self._length_description
        metric_records = self._read_metrics(compute_weights=False).values()
        return build_read_only_table(
            [length, *(record.get_info() for record in metric_records)]
        )

    @property
    def metrics(self) -> list[str]:
        """
        The name of each metric, in the order of `metric_table`: `length` first, then
        the metrics that `create_metric` made. A search takes one of these names as
        its `metric`.
        """
        return ReadOnlyList(
            ["length", *self._read_metrics(compute_weights=False)]
        )

    def create_metric(
        self,
        name: str,
        *,
        weight_per_km: float | dict | None = None,
        class_weight_per_km: dict | None = None,
        weight_at_hub: dict | None = None,
        weighted_sum_of: dict[str, float] | None = None,
        edge_weight_fn: Callable | None = None,
        off_graph_weight_per_km: float | dict | None = None,
        edge_weights: dict | None = None,
        travel_profile: str | None = None,
        units: str | None = None,
        description: str | None = None,
        lazy: bool = False,
    ) -> None:
        """
        Function:

        - Create a metric: one weight for each edge, under a name. `get_route(metric=name)` then finds the route with the smallest weight in this metric: the sum of the weights of its edges
        - Every optional argument is None by default. A call gives exactly one of `weight_per_km`, `weighted_sum_of` and `edge_weight_fn`. A weight is a number of zero or more. None in place of a weight closes its edges: no route by this metric takes them. An edge mode is the kind of transport of an edge: `road`, `rail`, `sea` or `air`
        - By default (`lazy=False`), the call computes the weights at once. With `lazy=True`, the call checks argument types, metric names, class and mode keys, and `off_graph_weight_per_km`, and defers edge checks and weight computation until `prepare()` or the next read. A metric of the same name is replaced, and no other metric changes
        - The geograph keeps the definition of the metric across edits and `reset_cache()`. After an edit, the geograph drops the weights in O(1) and computes them again lazily at `prepare()` or the next read. If an edge named in `edge_weights` was removed, recomputation raises `ValueError`.
        - A metric made with `weighted_sum_of` or `edge_weight_fn` keeps its previous weights and drops its definition when a metric that it reads is replaced or removed. An edit removes it if it depends on a raw metric without a definition
        - A weight per km may be a dictionary by travel profile, in `weight_per_km`, `class_weight_per_km` and `off_graph_weight_per_km`: `weight_per_km={"road": {"car": 1 / 60, "bike": 1 / 15}}`. The dictionary has a weight for each travel profile of `travel_profiles`, and `math.inf` closes the edges to a travel profile. A name that is no travel profile of the geograph is ignored: a part made by `select` can have fewer travel profiles than the definition. A query then reads the weights of its travel profile
            - On a geograph of two travel profiles or more, such a metric is **by travel profile**, and so is a `weighted_sum_of` that names it. The first query by a travel profile computes its weights. A network file keeps the definition of the metric
            - A metric by travel profile takes no `edge_weight_fn` and no `edge_weights`. The `edge_weight_fn` of another metric does not receive its weights
            - A metric that a sum by travel profile names cannot be created again or removed before the sum is removed. The geograph keeps no weights for this sum, so the sum could not keep its previous weights
        - On a reduced geograph, the next query or `prepare()` builds the reduction again for the new metric, unless it is a weighted sum of metrics (see `create_reduction`)
        - For a metric of hours, `create_hours_metric` takes speeds in km/h in place of weights per km. It can also compute the speed on each road from its speed limit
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
        - `travel_profile`: The travel profile that the metric is for, such as `"truck"` for the hours or the CO2 of a truck. None gives a metric for every travel profile, such as a length
            - A query by this metric then takes the roads of a truck without naming it. A query by this metric with another travel profile raises a ValueError
            - The route of a car leaves this metric out of its `metric_weights`
            - A weighted sum takes the travel profile of the metrics that it names. So a cost computed from the hours of a truck is also for the truck. An `edge_weight_fn` can read the hours of a truck too, but scgraph does not see it: give `travel_profile` in this case
        - `units`: The units of the weights, as free text
        - `description`: Where the weights come from, as free text; the text of this call when None
        - `lazy`: If `True`, defer computing edge weights until `prepare()` or the next read. When replacing an existing metric with `edge_weight_fn` or a self-referencing `weighted_sum_of`, the call computes the weights at once even with `lazy=True`. If `False`, compute them now.

        Raises:

        - `TypeError`: `lazy` is not a bool, `edge_weight_fn` is not callable, or an argument that takes a dict gets a value of another type
        - `ValueError`: An argument breaks a rule above. The message names the argument, or the two nodes of the first edge with a weight below zero or not a number
        """
        definition = MetricDefinition(
            weight_per_km=copy_weights(weight_per_km),
            class_weight_per_km=copy_weights(class_weight_per_km),
            weight_at_hub=copy_weights(weight_at_hub),
            weighted_sum_of=copy_weights(weighted_sum_of),
            edge_weight_fn=edge_weight_fn,
            off_graph_weight_per_km=copy_weights(off_graph_weight_per_km),
            edge_weights=copy_weights(edge_weights),
        )
        self._create_metric_from_definition(
            name, definition, travel_profile, units, description, lazy
        )

    def _create_metric_from_definition(
        self,
        name: str,
        definition: MetricDefinition,
        travel_profile: str | None,
        units: str | None,
        description: str | None,
        lazy: bool,
    ) -> None:
        # `create_metric` and `create_hours_metric` both end here, with their arguments in
        # one `definition`. This method checks the arguments, computes the weights and
        # keeps the metric. The metric is replaced at the end only. So after an error, the
        # geograph still has the previous metric of this name.
        weight_per_km = definition.weight_per_km
        class_weight_per_km = definition.class_weight_per_km
        weight_at_hub = definition.weight_at_hub
        weighted_sum_of = definition.weighted_sum_of
        edge_weight_fn = definition.edge_weight_fn
        off_graph_weight_per_km = definition.off_graph_weight_per_km
        edge_weights = definition.edge_weights
        self._sync_graph_edits()
        check_is_bool(lazy, "lazy")
        self._check_metric_name(name)
        self._check_one_weight_definition(
            weight_per_km, weighted_sum_of, edge_weight_fn
        )
        self._check_weight_per_km_arguments(definition)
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
                raise TypeError(
                    f"{definition.get_argument_name(arg_name)} must be a dict, "
                    f"not {arg_value!r}"
                )
        if weight_at_hub is not None:
            for hub, modes in weight_at_hub.items():
                if not isinstance(modes, Mapping):
                    raise TypeError(
                        f"{definition.get_argument_name('weight_at_hub')}"
                        f"[{hub!r}] must be a dict, "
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
        definition = replace(definition, available_metrics=available_metrics)
        definitions = [
            resolve_definition_for_travel_profile(name, definition, profile)
            for profile in self.travel_profiles or [None]
        ]
        if len(definitions) == 1:
            # One travel profile or none takes every edge: the metric is as any other
            definition = definitions[0]
        summed_names = self._metrics.keys() & (weighted_sum_of or {}).keys()
        self._find_travel_profile_id(travel_profile)  # refuses an unknown name
        travel_profiles_of_metric = {
            travel_profile,
            *(self._metrics[n].travel_profile for n in summed_names),
        } - {None}
        if len(travel_profiles_of_metric) > 1:
            raise ValueError(
                f"A metric is for one travel profile at most: {name!r} would be for "
                f"{sorted(travel_profiles_of_metric)}, the travel profiles of this "
                "call and of the metrics in weighted_sum_of"
            )
        is_by_travel_profile = len(definitions) > 1 and (
            definitions[0] != definition
            or any(self._metrics[n].is_by_travel_profile for n in summed_names)
        )
        used_metrics: frozenset[str] | None = None
        # A lazy metric of a function on a geograph with elevations may read
        # them: an edit removes it until its first computation says otherwise
        reads_elevations = (
            edge_weight_fn is not None and self._elevations is not None
        )
        if is_by_travel_profile:
            if edge_weight_fn or edge_weights or replaces_self_in_sum:
                raise ValueError(
                    f"The metric {name!r} has weights by travel profile: it takes "
                    "no edge_weight_fn and no edge_weights, and it cannot sum "
                    "the metric that it replaces"
                )
            if isinstance(weight_per_km, Mapping) and "null" in weight_per_km:
                raise ValueError(
                    "weight_per_km has the key 'null', the name of None in a file"
                )
            edge_class_ids = None if lazy else self._read_edge_class_ids()
            for resolved in definitions:
                self._validate_lazy_metric_definition(
                    name, resolved, edge_class_ids
                )
            weights, resolved_off_graph_weight_per_km = None, 0.0
        elif lazy and not replaces_self_in_sum and not replaces_self_with_fn:
            resolved_off_graph_weight_per_km = (
                self._validate_lazy_metric_definition(name, definition)
            )
            weights = None
        else:
            (
                weights,
                resolved_off_graph_weight_per_km,
                used_metrics,
                reads_elevations,
            ) = self._compute_weights_from_definition(name, definition)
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
        self._drop_metrics_for_travel_profiles(
            [name, *self._list_metric_names_with_dependents({name})]
        )
        self._detach_dependent_metrics(name)
        if is_by_travel_profile:
            # A metric comes after the metrics that it sums
            self._metrics.pop(name, None)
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
            reads_elevations=reads_elevations,
            is_by_travel_profile=is_by_travel_profile,
            travel_profile=next(iter(travel_profiles_of_metric), None),
        )

    def create_hours_metric(
        self,
        name: str,
        *,
        speed_in_km_per_hour: float | dict,
        class_speed_in_km_per_hour: dict | None = None,
        hours_at_hub: dict | None = None,
        share_of_speed_limit: float | None = None,
        max_vehicle_speed_in_km_per_hour: float | None = None,
        off_graph_speed_in_km_per_hour: float | None = None,
        travel_profile: str | None = None,
        description: str | None = None,
        lazy: bool = False,
    ) -> None:
        """
        Function:

        - Create a metric of hours, from speeds in km/h. `get_route(metric=name)` then finds the fastest route. The hours are those of one vehicle on the roads. With a speed for the sea, the rail or the air too, they are the hours of freight, which this vehicle carries on the road part of the route
        - scgraph has no speed of its own. The speed on a road comes from its speed limit, if the network has it, or from your arguments. It is the first of these that exists:
            1. `share_of_speed_limit` times the speed limit, on a road with a known speed limit. A share of 0.8 and a limit of 50 km/h give 40 km/h. Without `share_of_speed_limit`, the metric ignores the limits
            2. The speed of the class of the road in `class_speed_in_km_per_hour`, such as `{"motorway": 90}`
            3. The speed of the roads in `speed_in_km_per_hour`: the number, or the value of the key `road`
        - `max_vehicle_speed_in_km_per_hour` then lowers a speed that the vehicle cannot reach. With 85 for a truck, a limit of 130 km/h gives 85 km/h, and not 0.8 x 130 = 104 km/h
        - The hours are an estimate. Many roads have no known speed limit, so their hours depend on the speeds that you give. `length_with_known_speed_limit` of each leg of `get_route(output_legs=True)` tells how many km of the route do not depend on them. The hours count no break of the driver and no traffic jam. The only waits are those of `hours_at_hub`
        - The metric has the units `h`, and works like a metric of `create_metric`. A weighted sum makes a cost from it: `geograph.create_metric("euros", weighted_sum_of={"freight_hours": 30, "length": 0.5})` counts 30 euros for each hour and 0.5 euro for each km
        - Example: `geograph.create_hours_metric("freight_hours", travel_profile="truck", speed_in_km_per_hour={"road": 60, "sea": 30}, class_speed_in_km_per_hour={"ferry": 30}, hours_at_hub={"port": {"sea": 12}}, share_of_speed_limit=0.8, max_vehicle_speed_in_km_per_hour=85)`

        Required Arguments:

        - `name`: The name of the metric, as in `create_metric`
        - `speed_in_km_per_hour`: The speed in km/h, above 0. One number is the speed on every edge. A dictionary gives one speed for each edge mode of the geograph: `{"road": 60, "sea": 30}`. None in place of a speed closes an edge mode: no route takes it. `weight_per_km` of `create_metric` has the same keys

        Optional Arguments:

        - `class_speed_in_km_per_hour`: `{name of a class: speed}`, such as `{"motorway": 90, "ferry": 30}`: the speed on the edges of this class, in place of the speed of their edge mode. None in place of a speed closes the class, also on a road with a known speed limit. A ferry that carries vehicles has the edge mode `road`. So give a speed to the class `ferry`: without it, a ferry is as fast as a road
        - `hours_at_hub`: The hours that freight waits at a port, an airport or a rail terminal, such as `{"port": {"sea": 12}}`. The route then waits 12 hours at a port when it takes a ship there, and 12 hours when it leaves a ship there. So a change from one ship to another at a port takes 24 hours. The form is that of `weight_at_hub` in `create_metric`
        - `share_of_speed_limit`: The speed of the vehicle on a road with a known speed limit, as a share of this limit, above 0 and at most 1: `0.8` is 80 %. A share below 1 counts the time that the vehicle loses at the junctions and the traffic lights. None ignores the speed limits. The geograph needs speed limits: `load_from_osm` reads them with `load_speed_limits=True`, and so does the option `load_speed_limits` of `build_geograph`. A network of `load_geograph` has them in a recent network release. `has_speed_limits` is then True
        - `max_vehicle_speed_in_km_per_hour`: The highest speed of the vehicle, on the edges of the edge mode `road` and between a point of a query and its node. It does not apply to the classes `ferry` and `shuttle_train`, which carry the vehicle. On an edge without a class, it applies only when the edge has a known speed limit
        - `off_graph_speed_in_km_per_hour`: The speed between a point of a query and its node, where the network has no road. None takes the speed of the roads in `speed_in_km_per_hour`
        - `travel_profile`: The travel profile that the metric is for, as in `create_metric`. A geograph of two travel profiles or more needs it: create one metric for each vehicle
        - `description`, `lazy`: As in `create_metric`

        Raises:

        - `TypeError`, `ValueError`: An argument breaks a rule above. The message names it
        """
        if travel_profile is None and len(self.travel_profiles) > 1:
            raise ValueError(
                f"Give the travel profile of the metric, one of {self.travel_profiles}: "
                f"create_hours_metric({name!r}, "
                f"travel_profile={self.travel_profiles[0]!r}, speed_in_km_per_hour=...)"
            )
        if share_of_speed_limit is not None:
            check_speed_or_share(
                "share_of_speed_limit", share_of_speed_limit, largest=1
            )
            if not self.has_speed_limits:
                raise ValueError(
                    "share_of_speed_limit needs a network with speed limits, and "
                    "has_speed_limits is False for this one. Read the roads with "
                    "load_from_osm(..., load_speed_limits=True), load a newer "
                    "network release, or leave out share_of_speed_limit"
                )
        if max_vehicle_speed_in_km_per_hour is not None:
            check_speed_or_share(
                "max_vehicle_speed_in_km_per_hour",
                max_vehicle_speed_in_km_per_hour,
            )
        if not isinstance(class_speed_in_km_per_hour or {}, Mapping):
            raise TypeError(
                "class_speed_in_km_per_hour must be a dict, not "
                f"{class_speed_in_km_per_hour!r}"
            )
        description = description or (
            f"create_hours_metric({speed_in_km_per_hour=}, "
            f"{class_speed_in_km_per_hour=}, {hours_at_hub=}, {share_of_speed_limit=}, "
            f"{max_vehicle_speed_in_km_per_hour=}, {off_graph_speed_in_km_per_hour=})"
        )
        if off_graph_speed_in_km_per_hour is None:
            off_graph_speed_in_km_per_hour = speed_in_km_per_hour
            if isinstance(speed_in_km_per_hour, Mapping):
                off_graph_speed_in_km_per_hour = speed_in_km_per_hour.get(
                    "road"
                )
            if off_graph_speed_in_km_per_hour is None:
                raise ValueError(
                    "speed_in_km_per_hour has no speed for the edge mode 'road': "
                    "give off_graph_speed_in_km_per_hour, the speed between a point "
                    "and its node"
                )
        definition = MetricDefinition(
            weight_per_km=compute_hours_per_km(
                "speed_in_km_per_hour", speed_in_km_per_hour
            ),
            class_weight_per_km=compute_hours_per_km(
                "class_speed_in_km_per_hour", class_speed_in_km_per_hour or {}
            ),
            weight_at_hub=copy_weights(hours_at_hub),
            off_graph_weight_per_km=1
            / min(
                check_speed_or_share(
                    "off_graph_speed_in_km_per_hour",
                    off_graph_speed_in_km_per_hour,
                ),
                max_vehicle_speed_in_km_per_hour or inf,
            ),
            share_of_speed_limit=share_of_speed_limit,
            max_vehicle_speed_in_km_per_hour=max_vehicle_speed_in_km_per_hour,
            is_from_create_hours_metric=True,
        )
        self._create_metric_from_definition(
            name, definition, travel_profile, "h", description, lazy
        )

    def _try_to_create_metric_of_header(
        self, metric_row: dict, names_of_metrics_left_out: list[str]
    ) -> bool:
        # The answer is False when a later version of scgraph wrote the definition with
        # an argument that this version does not know, or when the metric is a sum that
        # names a metric left out for this reason
        try:
            definition = metric_row["definition"]
            if definition.keys() - ARGUMENTS_OF_DEFINITION_IN_FILE:
                return False
            summed_metrics = definition.get("weighted_sum_of", {})
            if summed_metrics.keys() & set(names_of_metrics_left_out):
                return False
            arguments = decode_definition(definition)
            # After `select`, the definition may name a hub that the part does not have
            hubs = arguments.get("weight_at_hub", {})
            for hub in hubs.keys() - set(self.node_modes):
                del hubs[hub]
            self.create_metric(
                metric_row["name"],
                **arguments,
                travel_profile=metric_row.get("travel_profile"),
                units=metric_row.get("units"),
                description=metric_row.get("description"),
                lazy=True,
            )
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError(
                "The header of the network has a definition of the metric "
                f"{metric_row['name']!r} that is not valid: {error}"
            ) from error
        return True

    def _validate_lazy_metric_definition(
        self,
        name: str,
        definition: MetricDefinition,
        edge_class_ids: array | memoryview | None = None,
    ) -> float:
        # Validate definition arguments and resolve `off_graph_weight_per_km`
        # without reading edge arrays, so `create_metric(..., lazy=True)` fails
        # fast on invalid settings and keeps `metric_table` accurate. Read them
        # when `edge_class_ids` is given.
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
                edge_class_ids,
                definition.get_argument_name,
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
        self, definition: MetricDefinition
    ) -> None:
        """Raise a ValueError when `class_weight_per_km` or `weight_at_hub` comes
        without `weight_per_km`, or when `weight_per_km` comes on a geograph whose
        lengths are not in km."""
        if definition.weight_per_km is None:
            if definition.class_weight_per_km is not None:
                raise ValueError(
                    "class_weight_per_km needs weight_per_km: it replaces the "
                    "weight per km of the edge mode of a class"
                )
            if definition.weight_at_hub is not None:
                raise ValueError(
                    "weight_at_hub needs weight_per_km: a hub weight is added "
                    "to the weight that a weight per km gives"
                )
        elif self.geograph_units != "km":
            raise ValueError(
                f"{definition.get_argument_name('weight_per_km')} needs lengths "
                "in km: the lengths of this "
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
        self._drop_metrics_for_travel_profiles(
            self._list_metric_names_with_dependents({name})
        )
        self._detach_dependent_metrics(name)
        del self._metrics[name]
        self._remove_metric_hierarchies(name)

    def _detach_dependent_metrics(self, name: str) -> None:
        # A metric that reads `name` (via `weighted_sum_of` or `edge_weight_fn`)
        # keeps its prior weights when `name` is replaced or removed. Compute
        # any lazy dependent first, then drop its `plain_sum_of` and `definition`.
        # A sum by travel profile has no weights to keep: refuse the change.
        for sum_name, record in self._metrics.items():
            if (
                record.is_by_travel_profile
                and name in self._get_metric_dependencies(record)
            ):
                raise ValueError(
                    f"The metric {sum_name!r} sums {name!r} by travel profile. "
                    f"Call remove_metric({sum_name!r}) first"
                )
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

    @property
    def has_elevations(self) -> bool:
        """
        True when the geograph has the elevation of its nodes and the elevation changes of its edges: from a network file that holds them, or from `add_elevations`. An edit of the network removes them.
        """
        self._read_edge_arrays()  # an edit drops the elevations of the geograph
        return self._elevations is not None

    @property
    def has_speed_limits(self) -> bool:
        """
        True when the geograph keeps a speed limit for each edge. `create_hours_metric` can then compute the hours from the limits, with `share_of_speed_limit`. The limits come from `load_speed_limits=True` of `load_from_osm` or of `build_geograph`, or from a network file that holds them.

        True does not say that every road has a known speed limit. `get_edges` gives the limit of each edge in `speed_limit_in_km_per_hour`, and None for an edge with no known speed limit.
        """
        return self._edge_classes.has_array(
            "edge_speed_limits_in_hundredths_of_km_per_hour"
        )

    def add_elevations(
        self,
        *,
        cache_dir: str | os.PathLike | None = None,
        offline: bool | None = None,
        keep_tiles: bool = True,
    ) -> None:
        """
        Function:

        - Add the elevation of each node, and the elevation gain, the elevation loss and the steepest grade of each edge, from the elevation tiles described below. The call creates no metric
        - `get_node_elevations` gives the elevations of the nodes. In the dictionary of an edge (see `get_edges`), `elevation_gain` and `elevation_loss` give the metres that the edge climbs and descends along its line. `steepest_grade_percent` gives its steepest grade. The `edge_weight_fn` of a metric can read these keys (see `create_metric`)
        - Example: `city.add_elevations()`, then `city.create_metric("climb", edge_weight_fn=lambda edge: edge["elevation_gain"], off_graph_weight_per_km=0, units="m")`. `city.get_route(origin, destination, metric="climb")` then finds the route that climbs the fewest metres
        - The line of an edge goes from its origin node through its shape points to its destination node. The call reads the elevation every 30 m along this line, so a climb between two nodes counts. Each edge reads its own line in its own direction. So on a two-way street, the gain of one edge is the loss of the other
        - Take a route without a ferry, a sea lane, a flight or a node on a void. Along it, the gains minus the losses equal the difference of the elevations of its two end nodes. The error is at most 1 m plus 0.1 m for each edge. It comes from two roundings. `get_node_elevations` rounds each elevation to the metre, and the geograph keeps each gain and loss in decimetres
        - The steepest grade of an edge is the largest rise over run between two consecutive points of its line, in the direction of the edge. The points are 30 m apart or less. The grade is 0 for an edge that never climbs. The dictionary of an edge gives the grade in percent. The geograph keeps it, and the file stores it, in permille
        - The mean grade of a long edge hides a steep part. To avoid the edges that are steeper than 8 %, count each of them as 3 times longer: `edge_weight_fn=lambda edge: edge["length"] * (3 if edge["steepest_grade_percent"] > 8 else 1)`. Example: a steep street of 200 m then counts as 600 m. A route takes it only when the way around has more than 600 m
        - The geograph keeps the values until an edit. A save writes them. A geograph loaded from such a file has them at once, without a read of the tiles (see `has_elevations`)
        - A call on a geograph that already has elevations changes nothing, and gives a `UserWarning`. Read `has_elevations` before the call
        - The elevations come from the AWS Terrain Tiles. A tile is a file in the format `skadi`, with one elevation every 30 m or so, on a grid. This is often the elevation of a roof or of a tree, with an error of a few metres. A flat street then seems to go up and down, and each false rise counts in its elevation gain. To lower these false climbs, the call reads each elevation of the grid as the mean of the 5 x 5 elevations around it
        - This mean has two limits:
            - It does not remove every false climb. In the five cities that were measured, the streets on flat ground still climb 5 to 10 m for each km
            - It hides some short steep streets. In five hilly cities, `steepest_grade_percent` finds 64 to 79 % of the km that are steeper than 8 %. It also gives a value above 8 % to some streets that are less steep: 3 to 8 % of all the km. So do not close a street with this value alone. A street that is closed by error can leave a place without a route
        - Each tile covers a square of 1 x 1 degree and has up to 19 MB. The first call downloads the tiles of the area of the geograph into the cache directory. A later call reads them from the cache. `clear_geograph_cache` does not remove them
        - Before it downloads, the call counts the missing tiles. When they exceed 100 MB (`scgraph.infrastructure.files.LARGE_DOWNLOAD_BYTES`), it logs one warning with their count and their size
        - During the call, the memory holds one tile at a time (26 MB) and the means of its grid points (up to 26 MB). It also holds 28 bytes for each edge, 6 bytes for each node, and about 650 bytes for each edge on a bridge or in a tunnel. The call reads each tile once. Its time grows with the total length of the edges. The streets of a large city take about ten seconds. After the call, the geograph keeps 6 bytes for each edge and 2 bytes for each node
        - An edit of the network removes the elevations with a `UserWarning`. It also removes each metric whose `edge_weight_fn` read them (see `add_edge`)
        - A metric whose `edge_weight_fn` read an elevation key before the call, such as `edge.get("elevation_gain", 0)`, computes its weights again with the elevations. A metric that depends on this metric computes its weights again too
        - An edge of the edge mode `sea` or `air`, or of the class `ferry`, climbs nothing: its gain, loss and steepest grade are 0, because the tiles give the sea floor under a ship. A geograph without classes reads the tiles for every edge
        - A vehicle on a bridge or a connector is not on the ground under it. A vehicle in a tunnel is not on the ground above it. So a bridge, a tunnel and a connector take their gain and loss from the elevations of their two end nodes only. Their gain minus their loss is the difference of the elevations of their nodes, within about 1 m of the rounded elevations that `get_node_elevations` gives. Their steepest grade is their gain over the length of their line
        - A connector is a straight line between a hub and a road or a railway. A pipeline or `GeoGraph.join` builds it, with the class `road_connector` or `rail_connector`
        - An edge of the class `shuttle_train` also takes its gain and loss from its two end nodes. A shuttle train carries cars through a long tunnel, such as the Channel Tunnel
        - A long bridge or tunnel is often mapped as several ways. The node where two of these ways meet is inside the bridge or the tunnel, and the ground at this node is not where a vehicle drives. An end of a bridge or a tunnel is a node that has an edge on the bridge or in the tunnel and an edge on the ground
        - A node inside a bridge or a tunnel gets an elevation on the line between its two nearest ends. The elevation is in proportion to the length along the bridge or the tunnel from each end. So the bridge or the tunnel climbs at one grade between its ends
        - Example: a node in a tunnel is 1.541 km from an end at 3,217 m and 1.554 km from an end at 3,190 m. Its elevation is 3,217 + (1.541 / (1.541 + 1.554)) x (3,190 - 3,217) = 3,203.6 m
        - A node with one end gets the elevation of this end. A node without an end keeps the elevation of the ground. The call ignores an end that is on a void
        - The call applies the rules of the bridges and the tunnels to a geograph that knows its bridges and tunnels. A geograph that `load_from_osm` built in this session knows them. The option `add_elevations` of the pipelines applies the same rules. A network file does not store the bridges and the tunnels, and an edit of the network removes them. So on a geograph loaded from a file, a bridge gets the elevations of the ground under it. A tunnel gets the elevations of the ground above it
        - A grid point without an elevation (a void) is skipped. A grid point below 0 m reads 0 m: under water, the tiles give the bed of the sea, and a road beside the water must not dive to it. So the few roads below sea level, such as at the Dead Sea, read 0 m
        - In very steep terrain, such as a gorge of the Himalaya, a slope may rise hundreds of metres above a road. A grid point near the road may read this slope. A few edges then climb more than their road can
        - Credit: the call adds the record of the tiles to the `sources` of `metadata`. A save writes it, and `get_scgraph_info` gives its credit in `attribution`. Give this credit where you show a result. An edit that removes the elevations also removes this record

        Optional Arguments:

        - `cache_dir`: The cache directory that keeps the tiles, in its folder `elevation`. None is the cache directory of scgraph (see `load_geograph`)
        - `offline`: Whether to read only the tiles of the cache, without a download. None is True when the environment variable `SCGRAPH_OFFLINE` is `1`, and False otherwise
        - `keep_tiles`: Whether to keep the tiles in the cache. False deletes each tile that the call downloaded, just after its read. The disk then holds one downloaded tile at a time, and a later call downloads it again. The tiles that the cache held before the call stay. Use `keep_tiles=False` for a large area. The roads of Brazil touch up to 821 tiles, up to 15.6 GB

        Raises:

        - `TypeError`: `offline` is not a bool or None, or `keep_tiles` is not a bool
        - `FileNotFoundError`: The call is offline, and the cache does not hold a tile. The message names the tile
        - `requests.RequestException`: A download failed. The geograph gets no elevations
        - `ValueError`: An edge climbs or descends more than 6,553.5 m, the most that the decimetres of the geograph hold, also without a save
        """
        if offline is not None:
            check_is_bool(offline, "offline")
        check_is_bool(keep_tiles, "keep_tiles")
        if self.has_elevations:
            warnings.warn(
                "The geograph already has elevations: add_elevations() changes "
                "nothing. Read geograph.has_elevations before the call.",
                stacklevel=2,
            )
            return
        self._elevations = elevation_tiles.compute_edge_elevations(
            self._get_arrays_for_elevations(),
            node_mode_table=self.node_mode_table,
            class_table=self.class_table,
            cache_dir=cache_dir,
            offline=offline,
            keep_tiles=keep_tiles,
        )
        self.metadata = elevation_tiles.add_credit_of_elevation_tiles(
            self.metadata
        )
        # A metric whose function read an elevation key before this call
        # computed its weights without the elevations. This metric, and each
        # metric that depends on it, computes its weights again at its next read.
        names_to_compute_again = self._list_metric_names_with_dependents(
            {
                name
                for name, record in self._metrics.items()
                if record.reads_elevations
            }
        )
        for name in names_to_compute_again:
            metric_record = self._metrics[name]
            if metric_record.definition is not None:
                metric_record.weights = None
                metric_record.min_weight_per_length_unit = None
        if names_to_compute_again:
            # The reduction and the graph of each metric hold the old weights
            self._drop_reductions()
            self._drop_metrics_for_travel_profiles(names_to_compute_again)

    def get_node_elevations(
        self,
        node_ids: list[int] | None = None,
        *,
        cache_dir: str | os.PathLike | None = None,
        offline: bool | None = None,
        keep_tiles: bool = True,
    ) -> list[int | None]:
        """
        Function:

        - Get the elevation of each node, in metres above the EGM96 geoid (the mean sea level), as `add_elevations` reads it in the elevation tiles, rounded to the metre
        - A node inside a bridge or a tunnel gets an elevation on the line between its ends, as `add_elevations` says. A node on a void of the tiles gets None. A node of the node mode `sea` gets 0: the tiles give the sea floor under a ship. A port gets the elevation of the road node, or else the rail node, that its connector joins, so the connector climbs nothing: the point of a port is rounded in its table, and its ground may be a hill above the quay or the bed of a lake. A port joined to no road or rail node gets 0
        - A geograph with elevations (see `has_elevations`) reads them. Another geograph reads the tiles of the requested nodes only, and of the two ends of a requested node inside a bridge or a tunnel, with the same reader and rounding, and keeps nothing. Both give the same values
        - The highest point of an edge that reads the tiles may lie between its two nodes. It is at most the smaller of (the elevation of its origin + its elevation gain) and (the elevation of its destination + its elevation loss). The bound does not hold for a ferry, a sea lane or a flight, which climb nothing
        - Example: `geograph.get_node_elevations([0, 1])` gives `[2367, 2394]`

        Optional Arguments:

        - `node_ids`: The ids of the nodes, in the order of the result. None gives every node
        - `cache_dir`, `offline`, `keep_tiles`: As in `add_elevations`. They apply only when the geograph has no elevations and the call reads the tiles

        Raises:

        - `TypeError`, `ValueError`: A node id is not the id of a node of the geograph. The check comes before any tile read
        - `TypeError`: `offline` is not a bool or None, or `keep_tiles` is not a bool
        - `FileNotFoundError`: The call is offline, and the cache does not hold a tile
        - `requests.RequestException`: A download failed
        """
        if offline is not None:
            check_is_bool(offline, "offline")
        check_is_bool(keep_tiles, "keep_tiles")
        node_count = len(self.nodes)
        if node_ids is None:
            node_ids = range(node_count)
        node_ids = [check_node_id(i, node_count, "Node") for i in node_ids]
        if self.has_elevations:
            node_elevations = self._elevations["node_elevations_m"]
        else:
            node_elevations = elevation_tiles.compute_node_elevations(
                self._get_arrays_for_elevations(),
                node_ids,
                node_mode_table=self.node_mode_table,
                class_table=self.class_table,
                cache_dir=cache_dir,
                offline=offline,
                keep_tiles=keep_tiles,
            )
        return [
            (
                None
                if node_elevations[node_id] == VOID
                else node_elevations[node_id]
            )
            for node_id in node_ids
        ]

    def _get_arrays_for_elevations(self) -> dict[str, array | memoryview]:
        # The arrays that `elevation_tiles.compute_edge_elevations` reads, by the
        # node ids and the edge ids of the geograph
        arrays = self._get_arrays_by_node_id(save_shapes=True)
        arrays["node_mode_ids"] = self.node_mode_ids
        return arrays

    def get_graph_object(
        self, metric: str | None = None, travel_profile: str | None = None
    ) -> Graph:
        """
        Function:

        - Get the `Graph` that a search by a metric runs on: the edges of the geograph, with the weights of the metric. A search called on it returns the weight of the route in the metric under the key `weight`
        - For `length`, it is `graph_object` on a geograph of fewer than two travel profiles. For another metric, the graph is built at the first call and kept until the metric is created again or removed
        - On a reduced geograph (see `create_reduction`), the graph reads the reduction of the geograph. The first call after `create_reduction(lazy=True)` builds the reduction for the metrics of the geograph. When a metric was created, created again or removed since the build, the call builds the reduction again. A build takes about the time of `create_reduction()` with these metrics.
        - The graph of a metric is also replaced when the reduction is built again or dropped: at `create_reduction()`, at `remove_reduction()`, at an edit, at `reset_cache()`, at `graph_object.reset_cache()`, and when another metric changes. A graph that the caller kept still reads the replaced reduction and keeps it in memory: call `get_graph_object` again after such a change. A new metric made with `weighted_sum_of` needs no new reduction, unless it has `edge_weights` or a metric that it names was created again or removed
        - On a geograph of two travel profiles or more, the graph holds the weights of the metric for one travel profile: an edge that the profile may not take has the weight infinity, and a search does not take it. The other edges keep the weights of the metric
        - On such a geograph, `graph_object` holds the edges of every travel profile. A search on it can give a route that no travel profile may take. The geograph gives it no reduction: `graph_object.create_reduction()` builds one
        - Example: `geograph.get_graph_object("hours").dijkstra(origin_id=0, destination_id=2)`

        Optional Arguments:

        - `metric`: The name of a metric of `metrics`; an unknown name raises a ValueError. None is the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it
        - `travel_profile`: The name of a travel profile of `travel_profiles`, as in `get_route`

        Raises:

        - `ValueError`: The metric is unknown, or `travel_profile` breaks a rule of `get_route`
        """
        return self._get_graph_object(
            metric,
            self._find_travel_profile_id_of_query(travel_profile, metric),
        )

    def _get_graph_object(
        self, metric: str | None, travel_profile_id: int | None
    ) -> Graph:
        # The graph of `get_graph_object`, for the travel profile of
        # `travel_profile_id` that `_find_travel_profile_id_of_query` found
        if metric is None:
            metric = self.default_metric
        if (
            metric == "length"
            and travel_profile_id is None
            and not self._metrics
            and not self._travel_profile_networks[None].reduction_metrics
        ):
            graph = self.graph_object
            graph_reduction = graph._reduction
            if graph_reduction is self._travel_profile_networks[
                None
            ].reduction and (
                graph_reduction is not None
                or (
                    self._reduction_settings is None
                    and not graph._has_reduction_settings
                )
            ):
                # Nothing is left to build, so the query needs no lock:
                # `_build_reduction` sets the reduction of the geograph last.
                return graph
        return self._get_or_build_graph_object(metric, travel_profile_id)

    @run_under_build_lock
    def _get_or_build_graph_object(
        self, metric: str, travel_profile_id: int | None
    ) -> Graph:
        # `_get_graph_object`, when the graph or its reduction may not be built
        metric_record = self._read_metric(
            metric, travel_profile_id=travel_profile_id
        )
        # The call also builds the graph of `length`
        reduction = self._read_reduction(travel_profile_id)
        if metric_record.graph_object is None:
            graph = self._build_graph_of_metric(metric_record)
            if reduction is not None and metric_record.plain_sum_of is None:
                self._reduce_graph_of_metric(
                    graph,
                    reduction,
                    self._find_reduction_metric_id(metric_record),
                    travel_profile_id,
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
                    travel_profile_id,
                )
            metric_record.graph_object = graph
        return metric_record.graph_object

    def _build_graph_of_metric(self, metric_record: Metric) -> Graph:
        # A graph of the edges of the geograph with the weights of a metric. It
        # reads the three arrays in place and keeps them alive.
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays()
        )
        graph = Graph._from_edge_arrays(
            node_first_edge_ids,
            edge_destination_node_ids,
            metric_record.weights,
        )
        self._apply_hierarchy_settings(metric_record.name, graph)
        return graph

    def _get_or_build_graph_of_lengths(
        self, travel_profile_id: int | None
    ) -> Graph:
        # The graph of `length` for a travel profile. It reads the reduction of
        # the travel profile with the metric id 0.
        if travel_profile_id is None:
            return self.graph_object
        length = self._read_metric(
            "length", travel_profile_id=travel_profile_id
        )
        if length.graph_object is None:
            length.graph_object = self._build_graph_of_metric(length)
        return length.graph_object
