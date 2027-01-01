"""The reduction of a `GeoGraph`, which the graph of each of its metrics reads.

This module is internal. `GeoGraphReduction` is the mixin of `GeoGraph` that holds
`create_reduction()` and `remove_reduction()`, and builds, keeps and drops the
reduction of the geograph. `GeoGraphMetrics` reads it when it builds the graph of a
metric.

What it answers. A geograph has one `Graph` for each metric. After `create_reduction()`, each of these
graphs searches a reduced graph. One reduction serves all of them. The kernel
`build_graph_reduction` builds it once for a list of metrics, and the graph of each metric
reads it with the weights of its metric (`Graph._reduce_with`).
`scgraph/cpp/src/graph_reduction.hpp` explains the reduction: a row of a reduced graph holds,
for a node and a kept node, every route that no other route dominates.

The words. A "plain sum" is a metric that `create_metric` made with `weighted_sum_of` and
without `edge_weights`. It stays a plain sum while each metric that it names keeps the weights
that it had when the sum was created. The record of a metric is its `Metric` object
(`scgraph/metrics/metric.py`). The record of a plain sum holds its coefficients in `plain_sum_of`. The
other metrics are the "metrics of the reduction": the kernel gets their weights.

How the data is stored. The geograph owns the settings, and each `TravelProfileNetwork`
(`scgraph/geographs/travel_profile_network.py`) owns the three other attributes. A geograph
of one travel profile or none has one such object, and steps 1 to 8 describe it.
- `_reduction_settings`: the `ReductionSettings` of the last `create_reduction()`. They hold
  the iterations, the reduction rule, the count of levels, the chain limit, the routes to
  the boundary of each level, and the limit for removing beaten edges of each level. The next
  build follows these settings.
  It is None before the first `create_reduction()`, and after `remove_reduction()` or
  `create_reduction(iterations=0)`.
- `reduction`: the reduction that the kernel built, or None. Its metrics are `length` first,
  then the metrics of the reduction, in the order of `metrics`. The id of a metric in the
  reduction is its position in this list. A mark is one byte for each node, 1 for a node that
  the reduction rule reduces. Its array `node_is_reduced` holds the marks of the
  reduction rule: a build after a change of the metrics reads them, so the reduction rule
  runs once.
- `reduction_metrics`: the records of the metrics of `reduction` after `length`. The record
  `reduction_metrics[k]` has the metric id k + 1.
- `kept_node_graph`: the graph of the kept nodes of `reduction`, or None. The search for
  several metrics (`get_pareto_routes`) reads it, and `scgraph/cpp/src/kept_node_graph.hpp`
  explains it. The first search after a build of the reduction builds it, and
  `_drop_reduction` drops it with the reduction. Its arrays hold node ids and edge ids only.
`graph_object` reads `reduction` with the metric id 0. The graph of a metric of the reduction
reads it with the id of its metric. The graph of a plain sum reads a reduction of its own.
This reduction reads the arrays of `reduction` in place, and adds one array of weights for
each reduced graph. The weight of an edge in it is the same sum of the weights of the edge
in the metrics that the sum names.

Example, with the routes of `scgraph/cpp/src/graph_reduction.hpp`. A geograph has the metrics
`hours`, `kg` and `score`, a plain sum with `weighted_sum_of={"hours": 1, "kg": 1}`. The
metrics of the reduction are `length`, `hours` and `kg`, with the ids 0, 1 and 2. Three routes
join node 0 to the kept node 1: (10 km, 1 hour, 5 kg), (12 km, 2 hours, 3 kg) and (14 km,
3 hours, 4 kg). The row of node 0 holds the first two routes. The second route dominates the
third in the three metrics. Neither of the first two routes dominates the other. Their scores
are 6 and 5, so a search by the score takes the second edge.

How a run goes.
1. `create_reduction()` checks its arguments and records them. With `lazy=True`, as the loaders
   call it, it builds nothing: a user who loads a network and then creates three metrics pays one
   build. With the default `lazy=False`, `create_reduction()` builds the reduction and prepares
   the graph of each metric at once, which runs the steps below.
2. Every query gets its graph from `get_graph_object`, which first calls `_read_reduction`.
   The reduction fits while `graph_object` reads `reduction` and the metrics of the
   reduction are the records of `reduction_metrics`. Otherwise `_read_reduction` builds it.
   The reduction rule runs first when the geograph has no marks. The kernel then runs once,
   with the weights of `length` and of each metric of the reduction. With `length` alone, it
   runs with one metric, as in `Graph.create_reduction`. It then reads the edges and the
   inverse edges that `graph_object` holds, and copies no edge. `graph_object` reads the
   result with the metric id 0.
3. A metric that is created, created again or removed changes the list of the metrics of the
   reduction. The next query then builds the reduction again, with the marks of
   `reduction`: no reduction rule runs. The routes of a query then depend on the
   metrics that the geograph has, not on the order of the calls that made them.
4. A build drops the graph of each metric, so that no graph keeps the replaced reduction
   alive. `get_graph_object` builds the graph of a metric again at its next query, and this
   graph reads the new reduction. A build also empties the caches of `graph_object`
   (`reset_cache`): its trees and its hierarchies were built on the replaced reduction.
5. A plain sum changes nothing in this list. Creating one replaces its record, and the graph
   of the new record reads the arrays of `reduction` with the weights of the sum. No search
   runs: the weights of the sum take one pass over the arrays of the reduction.
6. An edit of the network, or `reset_cache()`, drops the reduction of
   `graph_object`. The geograph then drops `reduction` and its marks, because the edges may
   have changed, and keeps `_reduction_settings`. The next query or `prepare()` that needs the
   reduction runs the reduction rule again, then the kernel. When `graph_object` reads a
   reduction that is not `reduction` (after `graph_object.create_reduction()`), the geograph
   takes the marks of that reduction, and builds its own reduction from them.
7. A build that fails leaves the geograph not reduced, because the replaced reduction was
   released before the kernel ran: the two reductions are never in memory together. The
   geograph forgets its reduction rule, and the error gets a note that says so. The next query
   runs on the graph that is not reduced.
8. A reduction with multiple levels (`level_count` from 2 to 16, or `level_count="auto"`)
   adds higher levels to `graph_object` (`scgraph/search/graph_reducer.py`, HIGHER LEVELS). A
   build that runs the reduction rule runs the tests of the second level too. These tests
   read the edges and not the weights, so they run once. A build with the marks of
   `reduction`, or with the marks of `graph_object.create_reduction()`, reads the
   second-level marks of `graph_object`. It gives `graph_object` the same second level
   again. Each other metric reuses those second-level marks to build its own second level
   with its weights. Each metric builds its own levels above the second, because
   beaten-edge removal at the second level depends on the weights. Each level follows the setting
   `routes_to_the_boundary` of the geograph. A level that the settings do not describe
   stores its routes to the boundary.
9. On a geograph of two travel profiles or more, each travel profile has its own reduction.
   The first query of a travel profile builds it, with the records of the metrics for this
   travel profile. The graph of `length` for this travel profile then has the role of
   `graph_object` in the steps above. `graph_object` holds the edges of every travel
   profile, and the geograph gives it no reduction, because no query reads it.
   The reduction rule and the kernel read the open edges alone (`_select_open_edges`), and
   the graphs keep every edge, with infinity on the closed ones. The nodes keep their ids,
   so the graphs read this reduction as any other. Example: a footway joins the middles of
   two streets. With the footway, the two middles have three edges, and the reduction rule
   would keep more nodes than in the network of the car alone.

Example. `load_geograph("europe")` calls `create_reduction(lazy=True)`, which records -1,
"star_mesh" and 256.
The user creates `hours`, `euros`, and `score`, a plain sum of the two. The first query by
`hours` runs the reduction rule, then the kernel once with `length`, `hours` and `euros`. The
log gives one line, `reduce the graph`, with 3 metrics. A query by `score` then reads the same
arrays, and builds nothing.

Why the result is right. The kernel keeps every route that no other route dominates in the
metrics of the reduction. A shortest route of one of these metrics is such a route, or has the
weight of such a route in this metric. So the graph of each metric finds the lengths of the
graph that is not reduced. A route that dominates another one is not above it in any metric,
so its weighted sum with coefficients above zero is not above either. So a route with the
smallest weighted sum is an edge of the reduction, or has the weights of an edge of the
reduction. So the arrays of the reduction are enough for a plain sum.
A sum that is not plain has weights that are no sum of the weights of the reduction: the kernel
gets its weights, as for any other metric.
"""

import logging
import warnings
from array import array
from itertools import compress
from operator import is_, ne

from scgraph.search.graph_utils import (
    SEARCHED_ROUTES_ARE_STORED_IN_PURE_PYTHON,
    ReductionSettings,
    _get_auto_max_edge_count_of_node_to_remove_beaten_edges,
    read_reduction_settings,
)
from scgraph.search.graph_reduction import RoutesToTheBoundary
from scgraph.search.reduction_rules import (
    MAX_LEVEL_COUNT,
    MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL,
    should_add_auto_level,
)
from scgraph.geographs.travel_profile_network import TravelProfileNetwork
from scgraph.metrics.metric import Metric
from scgraph.infrastructure.build_lock import run_under_build_lock
from scgraph.infrastructure.step_logs import log_step
from scgraph.search.graph_backend import Graph, has_cpp

try:
    from scgraph.cpp import (
        GraphReduction,
        build_graph_reduction,
        build_kept_node_graph,
        compute_weighted_sum,
        select_edges,
    )
except ImportError:
    from scgraph.search.graph_reduction import (
        GraphReduction,
        build_graph_reduction,
    )
    from scgraph.search.kept_node_graph import build_kept_node_graph
    from scgraph.metrics.metric_weights import compute_weighted_sum
    from scgraph.network_assembly.edge_selection import select_edges

logger = logging.getLogger(__name__)


class GeoGraphReduction:
    """The reduction of a `GeoGraph`."""

    # The settings that the module docstring describes, before the first
    # `create_reduction()`
    _reduction_settings: ReductionSettings | None = None

    def create_reduction(
        self,
        iterations: int = -1,
        *,
        reduction_rule: str = "star_mesh",
        level_count: int | str = 1,
        max_node_count_of_chain: (
            int
            | None
            | str
            | list[int | None | str]
            | tuple[int | None | str, ...]
        ) = "auto",
        routes_to_the_boundary: str | list[str] | tuple[str, ...] = "auto",
        max_edge_count_of_node_to_remove_beaten_edges: (
            int | None | str | list | tuple
        ) = "auto",
        lazy: bool = False,
    ) -> None:
        """
        Function:

        - Configure the reduction of this geograph, and build it unless `lazy` is True. One reduction serves `length` and every other metric.
        - On a geograph of two travel profiles or more, each travel profile has its own reduction, with the same settings. The call builds those of the travel profiles that a query takes when its call names none: the travel profile of each metric that has one, and `default_travel_profile`. `prepare(["reduction"], travel_profiles=[...])` or the first query of another travel profile builds the others.
        - `Graph.create_reduction` defines the words of a reduction, and describes each setting.
        - With `lazy=True`, the reduction is built at `prepare()` or at the first query that needs it. Every loader and the constructor of `GeoGraph` call `create_reduction(lazy=True)`.
        - A call with the same settings keeps the built reduction.
        - With other metrics, the first level keeps every route between two nodes that no other route dominates. `ARCHITECTURE.md` (section 4) defines "dominates".
        - Create the metrics before the first query. A new metric, other than a plain weighted sum, makes the next query or `prepare()` build the reduction again.
        - The geograph keeps the settings across edits and `reset_cache()`. After an edit, the next query or `prepare()` builds the reduction again.
        - Before a loop that alternates edits and queries on a large network, call `remove_reduction()`, and call `create_reduction()` after the loop.
        - After `graph_object.create_reduction()`, the next query builds the reduction of the geograph from the reduced nodes of that call.
          This reduction follows the reduction settings of the geograph. A geograph without settings stores its routes to the boundary at each level.
        - With metrics other than `length`, a negative length raises a `ValueError`. A failed build removes the settings.
        - A build of the reduction empties the caches of `graph_object` and of the graph of each metric. The hierarchy settings stay.

        Optional Arguments:

        - `iterations`:
            - Type: int
            - What: The largest count of passes of the reduction rule. `-1` runs passes until a pass marks no new node. `0` removes the reduction.
            - Default: -1
        - `reduction_rule`:
            - Type: str
            - What: The test that marks a node to reduce. `Graph.create_reduction` describes each reduction rule.
            - Default: "star_mesh"
        - `level_count`:
            - Type: int | str
            - What: The count of levels: an int from 1 to 16, or `"auto"`. `Graph.create_reduction` gives the rule of `"auto"`. Choose 2 or more, or `"auto"`, for many searches between edits. The graph of each metric builds its own higher levels.
            - Default: 1
        - `max_node_count_of_chain`:
            - Type: int | None | str | list[int | None | str] | tuple[int | None | str, ...]
            - What: The largest node count of a chain: an int of 1 or more, None for no limit (level 1 only), `"auto"`, or a list with one value per level. `Graph.create_reduction` gives the rule of `"auto"`.
            - Default: "auto"
        - `routes_to_the_boundary`:
            - Type: str | list[str] | tuple[str, ...]
            - What: The form of the routes to the boundary: `"stored"`, `"searched"` or `"auto"`. Give one value for every level, or a list with one value for each level.
              - `Graph.create_reduction` gives the rule of `"auto"`, and when to choose each value.
              - The pure-Python build stores the routes of every level. So `"searched"` gives a `UserWarning` at the call.
            - Default: "auto"
        - `max_edge_count_of_node_to_remove_beaten_edges`:
            - Type: int | None | str | list | tuple
            - What: The limit of the step that removes the beaten edges of a level. `Graph.create_reduction` describes it, and gives the rule of `"auto"`.
              - With metrics other than `length`, the step does not run at the first level.
            - Default: "auto"
        - `lazy`:
            - Type: bool
            - What: If True, build the reduction at `prepare()` or at the first query that needs it. If False, build it now.
            - Default: False

        Returns:

        - None

        Raises:

        - `TypeError`: An argument has the wrong type. The message names the argument and the value.
        - `ValueError`: An argument has a value that it does not accept, or a length is negative with other metrics (when `lazy=False`). Or `lazy` is False, and the geograph has two travel profiles or more and no `default_travel_profile`.
        - `NegativeCycleError`: A search of the reduction met a cycle of negative weight (when `lazy=False`).
        """
        # Check the arguments before any change of the geograph.
        new_settings = read_reduction_settings(
            iterations,
            reduction_rule,
            level_count,
            max_node_count_of_chain,
            routes_to_the_boundary,
            lazy,
            max_edge_count_of_node_to_remove_beaten_edges,
        )
        # The pure-Python kernel stores the routes to the boundary of every
        # level.
        routes = new_settings.routes_to_the_boundary_of_each_level
        if not has_cpp() and RoutesToTheBoundary.SEARCHED in routes:
            warnings.warn(
                SEARCHED_ROUTES_ARE_STORED_IN_PURE_PYTHON, stacklevel=2
            )
        if new_settings.iterations == 0:
            self.remove_reduction()
            return
        if not lazy:
            # Without a default travel profile, the build raises. This call
            # raises the same error before any change of the geograph.
            self._find_travel_profile_id_of_query(None)
        # GeoGraph owns the reduction policy of `graph_object`.
        self.graph_object._clear_reduction_settings()
        if (
            new_settings != self._reduction_settings
            or self.graph_object._reduction
            is not self._travel_profile_networks[None].reduction
        ):
            # The reduction no longer matches the settings, so release it now.
            # The next query or `prepare()` builds it.
            self._reduction_settings = new_settings
            self._drop_reductions()
            self.graph_object.reset_cache()
        if not lazy:
            self.prepare(["reduction"])

    def remove_reduction(self) -> None:
        """
        Function:

        - Disable the reduction of this geograph and clear its reduced data.
        - Later queries run on the unreduced graph until `create_reduction()` is called again.
        - Saved metric definitions and hierarchy settings stay intact.
        """
        had_reduction = self.graph_object._reduction is not None or any(
            network.reduction is not None
            for network in self._travel_profile_networks.values()
        )
        self._reduction_settings = None
        self.graph_object._clear_reduction_settings()
        if had_reduction:
            self._drop_reductions()
            self.graph_object.reset_cache()

    @property
    def reduction_level_statistics(self) -> list[dict]:
        """
        Function:

        - Gives one row for each level that the reduction of this geograph has built, in the order of the levels.
        - The rows describe the levels that the graph of `length` reads: `get_graph_object("length")`. The first level serves every metric.
        - On a geograph of two travel profiles or more, they are the levels of the travel profile of the `default_metric`, else of `default_travel_profile`.
        - The graph of each other metric builds its own second level with the same kept nodes, and builds any higher levels from its own weights.
        - The list is empty when no reduction is built, also after `create_reduction(lazy=True)`, and when a query needs a `default_travel_profile` that the geograph does not have. A read builds nothing.
        - `Graph.reduction_level_statistics` describes the rows.

        Returns:

        - A new list of rows, each a dict that starts with `name`
        """
        try:
            travel_profile_id = self._find_travel_profile_id_of_query(None)
        except ValueError:
            # A property that raises breaks `inspect.getmembers`
            return []
        if travel_profile_id is None:
            return self.graph_object.reduction_level_statistics
        length = self._get_or_create_travel_profile_network(
            travel_profile_id
        ).metrics.get("length")
        if length is None or length.graph_object is None:
            return []
        return length.graph_object.reduction_level_statistics

    def _list_reduction_metrics(
        self, travel_profile_id: int | None
    ) -> list[Metric]:
        # The records of the metrics of the reduction after `length`: the
        # metrics that are not plain sums, in the order of `metrics`
        return [
            metric_record
            for name, metric_record in self._read_metrics_for_travel_profile(
                travel_profile_id
            ).items()
            if name != "length" and metric_record.plain_sum_of is None
        ]

    def _find_reduction_metric_id(self, metric_record: Metric) -> int:
        # The id of a metric of the reduction: 0 for `length`, then 1 for the
        # first record of `reduction_metrics`, and so on
        if metric_record.name == "length":
            return 0
        for metric_id, reduction_metric in enumerate(
            self._get_or_create_travel_profile_network(
                metric_record.travel_profile_id
            ).reduction_metrics,
            start=1,
        ):
            if reduction_metric is metric_record:
                return metric_id
        raise ValueError(
            f"{metric_record.name!r} is no metric of the reduction"
        )

    def _drop_reduction(self, network: TravelProfileNetwork) -> None:
        # Drop the reduction of a travel profile, its graph of the kept nodes,
        # and the graph of each metric, which may read it. `get_graph_object`
        # builds a graph again at its next call. `graph_object` stays.
        network.reduction = None
        network.reduction_metrics = ()
        network.kept_node_graph = None
        for metric_record in (
            self._metrics
            if network.travel_profile_id is None
            else network.metrics
        ).values():
            metric_record.graph_object = None

    def _drop_reductions(self) -> None:
        # Drop the reduction of every travel profile
        for network in self._travel_profile_networks.values():
            self._drop_reduction(network)

    @run_under_build_lock
    def _read_reduction(
        self, travel_profile_id: int | None
    ) -> "GraphReduction | None":
        # Return the reduction of a travel profile, or None when the geograph is
        # not reduced. The reduction is built when it does not fit the metrics
        # of the geograph (steps 2 to 6 of the module docstring).
        metric_records = self._list_reduction_metrics(travel_profile_id)
        network = self._get_or_create_travel_profile_network(travel_profile_id)
        length_graph = self._get_or_build_graph_of_lengths(travel_profile_id)
        if (
            length_graph._reduction is None
            and length_graph._has_reduction_settings
        ):
            # The caller configured a lazy reduction on `graph_object` directly.
            length_graph._ensure_reduction()
        graph_reduction = length_graph._reduction
        if graph_reduction is not network.reduction:
            # An edit or `graph_object.reset_cache()` dropped the reduction of
            # `graph_object`, and its marks may not fit the edges now. Or
            # `graph_object.create_reduction()` built a reduction: its marks
            # replace the marks of the geograph.
            node_is_reduced = (
                None
                if graph_reduction is None
                else bytes(graph_reduction.node_is_reduced)
            )
            self._drop_reduction(network)
        elif network.reduction is None:
            node_is_reduced = None
        elif len(metric_records) == len(network.reduction_metrics) and all(
            map(is_, metric_records, network.reduction_metrics)
        ):
            return network.reduction
        else:
            # A copy of the marks, so that the replaced reduction is released
            # before the build
            node_is_reduced = bytes(network.reduction.node_is_reduced)
        del graph_reduction, length_graph
        if node_is_reduced is None and self._reduction_settings is None:
            return None
        return self._build_reduction(network, metric_records, node_is_reduced)

    def _select_open_edges(
        self, travel_profile_id: int, metric_records: list[Metric]
    ) -> tuple:
        # The edges that are open to a travel profile, as `(node_first_edge_ids,
        # edge_destination_node_ids, the weights of these edges in length and in
        # each metric)`. The nodes keep their ids. With the closed edges, the
        # reduction rule would keep more nodes, and a query would take longer.
        node_first_edge_ids, edge_destination_node_ids, lengths = (
            self._read_edge_arrays()
        )
        edge_is_open = self._read_edge_is_open_to_travel_profile(
            travel_profile_id
        )
        open_node_first_edge_ids, open_edge_destination_node_ids, *_ = (
            select_edges(
                node_first_edge_ids,
                edge_destination_node_ids,
                b"\1" * len(self.nodes),
                edge_is_open,
            )
        )
        return (
            open_node_first_edge_ids,
            open_edge_destination_node_ids,
            [
                array("d", compress(weights, edge_is_open))
                for weights in (
                    lengths,
                    *(record.weights for record in metric_records),
                )
            ],
        )

    def _build_reduction(
        self,
        network: TravelProfileNetwork,
        metric_records: list[Metric],
        node_is_reduced: bytes | None,
    ) -> GraphReduction:
        # Build the reduction for `length` and the metrics of `metric_records`,
        # and make the graph of `length` read it. The reduction rule runs first
        # when `node_is_reduced`, the marks of a reduction rule, is None. The
        # reduction that this graph read is released before the kernel
        # runs, so that the two reductions are never in memory together. The
        # step is logged at INFO: every loader reduces its network by default,
        # so the first query after a load pays this build.
        travel_profile_id = network.travel_profile_id
        settings = self._reduction_settings
        if node_is_reduced is None:
            step = "reduce the graph"
            values = {
                "iterations": settings.iterations,
                "reduction_rule": settings.reduction_rule,
                "level_count": (
                    "auto"
                    if settings.level_count == -1
                    else settings.level_count
                ),
                "max_node_count_of_chain": settings.max_node_count_of_chain,
            }
        else:
            step = "build the reduction again"
            values = {}
        if travel_profile_id is not None:
            values["travel_profile"] = self.travel_profiles[travel_profile_id]
        values["metrics"] = 1 + len(metric_records)
        with log_step(logger, step, values, logging.INFO) as values:
            runs_reduction_rule = node_is_reduced is None
            length_graph = self._get_or_build_graph_of_lengths(
                travel_profile_id
            )
            # The graph that the reduction rule reads. It holds the open edges
            # only: a closed edge changes no route.
            open_graph = length_graph
            if travel_profile_id is not None:
                open_edges = self._select_open_edges(
                    travel_profile_id, metric_records
                )
                open_graph = Graph._from_edge_arrays(
                    *open_edges[:2], open_edges[2][0]
                )
            if runs_reduction_rule:
                # The reduction rule reads the edges and not the weights, so
                # its marks serve every metric
                node_is_reduced = open_graph._mark_reduced_nodes(
                    settings.iterations,
                    settings.reduction_rule,
                    settings.max_node_count_of_chain,
                )
                if travel_profile_id is not None:
                    node_is_reduced = _mark_nodes_without_edge(
                        node_is_reduced, *open_edges[:2]
                    )
            # With the same marks of the first level, the marks of the second
            # level of `length_graph` fit the new reduction. They are copied
            # before `reset_cache()` releases the graph of the second level.
            second_level_marks = (
                None
                if runs_reduction_rule
                else length_graph._get_second_level_marks()
            )
            self._drop_reduction(network)
            # `reset_cache()` releases the reduction that `length_graph` reads,
            # so that two reductions are never in memory together. It also
            # frees the inverse graph that the reduction rule built. A kernel
            # of one metric reads that inverse graph, so it stays when
            # `length_graph` reads no reduction.
            if metric_records or length_graph._reduction is not None:
                length_graph.reset_cache()
            # `graph_object`, or a new graph of `length` for a travel profile
            length_graph = self._get_or_build_graph_of_lengths(
                travel_profile_id
            )
            routes_of_the_first_level, limit_of_the_first_level = (
                self._get_settings_of_level(0)
            )
            has_higher_levels = settings is not None and (
                settings.level_count == -1 or settings.level_count > 1
            )
            try:
                # With one metric, the graph already holds the edges and their
                # weights in the form that the kernel reads, so no copy is made
                if not metric_records:
                    reduction = open_graph._build_reduction_from_marks(
                        node_is_reduced,
                        routes_of_the_first_level,
                        False,
                        limit_of_the_first_level,
                    )
                else:
                    if travel_profile_id is None:
                        *edges, lengths = self._read_edge_arrays()
                        open_edges = (
                            *edges,
                            [
                                lengths,
                                *(record.weights for record in metric_records),
                            ],
                        )
                    reduction = build_graph_reduction(
                        *open_edges,
                        node_is_reduced,
                        routes_of_the_first_level,
                        False,
                    )
                if self._reduction_settings is not None:
                    length_graph._clear_reduction_settings()
                length_graph._reduce_with(reduction, 0)
                if runs_reduction_rule and has_higher_levels:
                    self._add_higher_levels(length_graph, settings)
                elif second_level_marks is not None:
                    has_more = settings is not None and (
                        settings.level_count == -1 or settings.level_count > 2
                    )
                    length_graph._add_second_level_from_marks(
                        second_level_marks,
                        *self._get_settings_of_level(1),
                    )
                    if (
                        has_more
                        and length_graph._second_level_graph is not None
                    ):
                        self._add_higher_levels(
                            length_graph._second_level_graph,
                            settings,
                            start_level=2,
                        )
            except Exception as error:
                # The travel profile reads no reduction now. The
                # geograph forgets its reduction rule, so that the next query
                # runs on the graph that is not reduced.
                self._reduction_settings = None
                error.add_note(
                    "The reduction could not be built for the metrics of the "
                    "geograph, so the geograph is no longer reduced."
                )
                raise
            network.reduction = reduction
            network.reduction_metrics = metric_records
            values["nodes"] = reduction.node_count
            values["levels"] = length_graph.reduction_level_statistics
        return reduction

    def _add_higher_levels(
        self,
        start_graph: Graph,
        settings: ReductionSettings,
        start_level: int = 1,
    ) -> None:
        auto_levels = settings.level_count == -1
        max_levels = MAX_LEVEL_COUNT if auto_levels else settings.level_count
        min_pct = MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL if auto_levels else 0
        current = start_graph
        for level_id in range(start_level, max_levels):
            slot = 1 if auto_levels else level_id
            chain_limit = settings.max_node_count_of_chain_of_each_level[slot]
            assert chain_limit is not None
            if auto_levels and (
                current._reduction is None
                or not should_add_auto_level(
                    current._reduction.kept_node_count, chain_limit
                )
            ):
                break
            current._add_second_level(
                settings.iterations,
                chain_limit,
                *self._get_settings_of_level(level_id),
                min_pct,
            )
            if current._second_level_graph is None:
                break
            current = current._second_level_graph

    def _get_settings_of_level(
        self, level_id: int
    ) -> tuple[RoutesToTheBoundary, int | None]:
        # This method returns the values of the settings
        # `routes_to_the_boundary` and
        # `max_edge_count_of_node_to_remove_beaten_edges` for one level.
        # `level_id` is 0 for the first level, 1 for the second level, etc. When
        # the settings of the geograph have no value for the level, the level
        # stores its routes and takes the limit of "auto".
        settings = self._reduction_settings
        if settings is None or (
            settings.level_count != -1 and level_id >= settings.level_count
        ):
            return (
                RoutesToTheBoundary.STORED,
                _get_auto_max_edge_count_of_node_to_remove_beaten_edges(
                    level_id
                ),
            )
        slot = (
            (0 if level_id == 0 else 1)
            if settings.level_count == -1
            else level_id
        )
        return (
            settings.routes_to_the_boundary_of_each_level[slot],
            settings.max_edge_count_of_node_to_remove_beaten_edges_of_each_level[
                slot
            ],
        )

    def _reduce_graph_of_metric(
        self,
        graph: Graph,
        reduction: "GraphReduction",
        metric_id: int,
        travel_profile_id: int | None,
    ) -> None:
        # Make the graph of a metric read a reduction with its weights. When
        # the graph of `length` has higher levels, reuse the second-level marks
        # (the first level shares one GraphReduction across metrics) and build
        # the third and higher levels per metric, because beaten-edge removal at
        # the second level depends on the weights.
        graph._reduce_with(reduction, metric_id)
        second_level_marks = self._get_or_build_graph_of_lengths(
            travel_profile_id
        )._get_second_level_marks()
        if second_level_marks is not None:
            settings = self._reduction_settings
            has_more = settings is not None and (
                settings.level_count == -1 or settings.level_count > 2
            )
            graph._add_second_level_from_marks(
                second_level_marks,
                *self._get_settings_of_level(1),
            )
            if (
                has_more
                and settings is not None
                and graph._second_level_graph is not None
            ):
                self._add_higher_levels(
                    graph._second_level_graph, settings, start_level=2
                )

    def _get_reduction_weights_of_metric(
        self, reduction: "GraphReduction", metric_record: Metric
    ) -> tuple[array | memoryview, array | memoryview]:
        # The weight of each edge of the two reduced graphs of `reduction` in a
        # metric: `reduced_graph` first, then `reduced_inverse_graph`. A plain
        # sum adds the weights of the metrics that it names, with the
        # coefficients of its creation, in the order of the kernel of
        # `create_metric`.
        if metric_record.plain_sum_of is None:
            metric_id = self._find_reduction_metric_id(metric_record)
            return (
                reduction.weights_of_metrics[metric_id],
                reduction.inverse_weights_of_metrics[metric_id],
            )
        summed_weights = [
            self._get_reduction_weights_of_metric(
                reduction,
                self._read_metric(
                    name, travel_profile_id=metric_record.travel_profile_id
                ),
            )
            for name in metric_record.plain_sum_of
        ]
        coefficients = array("d", metric_record.plain_sum_of.values())
        return (
            compute_weighted_sum(
                [weights for weights, _ in summed_weights], coefficients
            ),
            compute_weighted_sum(
                [weights for _, weights in summed_weights], coefficients
            ),
        )

    @run_under_build_lock
    def _get_reduction_with_weights(
        self, metric_names: list[str], travel_profile_id: int | None = None
    ) -> "tuple[GraphReduction, tuple, list, list] | None":
        """Return what a search by several metrics reads on a reduced geograph,
        as four items, in this order:
        1. the reduction that fits the metrics of the geograph;
        2. its graph of the kept nodes, the four arrays of
           `build_kept_node_graph`;
        3. the weights of each metric of `metric_names` in `reduced_graph`, by
           edge id;
        4. the same weights in `reduced_inverse_graph`.
        The weights are those of the travel profile of `travel_profile_id`
        when it is not None.
        Return None when the geograph is not reduced. A metric of the reduction
        gives its arrays of the reduction, and a plain sum gives new arrays.
        Like a query, the call builds the reduction again when the metrics
        changed. The first call after a build of the reduction builds the graph
        of the kept nodes, and logs this step.

        Raises:
            ValueError: A name is not a metric of the geograph.
        """
        metric_records = [
            self._read_metric(name, travel_profile_id=travel_profile_id)
            for name in metric_names
        ]
        reduction = self._read_reduction(travel_profile_id)
        if reduction is None:
            return None
        network = self._get_or_create_travel_profile_network(travel_profile_id)
        if network.kept_node_graph is None:
            with log_step(
                logger,
                "build the graph of the kept nodes",
                {
                    "nodes": reduction.node_count,
                    "kept_nodes": reduction.kept_node_count,
                },
            ) as values:
                network.kept_node_graph = build_kept_node_graph(reduction)
                values["kept_node_graph_edges"] = len(
                    network.kept_node_graph[2]
                )
        weights_of_metrics = [
            self._get_reduction_weights_of_metric(reduction, metric_record)
            for metric_record in metric_records
        ]
        return (
            reduction,
            network.kept_node_graph,
            [weights for weights, _ in weights_of_metrics],
            [weights for _, weights in weights_of_metrics],
        )


def _mark_nodes_without_edge(
    node_is_reduced: bytes,
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
) -> bytes:
    # The marks, with each node that no edge leaves or enters marked too. No
    # route goes through such a node. So the kept nodes, which a hierarchy
    # contracts, are close to those of the network of the travel profile alone.
    node_has_edge = bytearray(
        map(ne, node_first_edge_ids, memoryview(node_first_edge_ids)[1:])
    )
    for node_id in edge_destination_node_ids:
        node_has_edge[node_id] = 1
    return bytes(
        is_reduced or not has_edge
        for is_reduced, has_edge in zip(node_is_reduced, node_has_edge)
    )
