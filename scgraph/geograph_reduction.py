"""The reduction of a `GeoGraph`, which the graph of each of its metrics reads.

This module is internal. `GeoGraphReduction` is the mixin of `GeoGraph` that holds
`create_reduction()` and `remove_reduction()` (plus the deprecated alias `reduce()`),
and builds, keeps and drops the reduction of the geograph. `GeoGraphMetrics` reads it when it
builds the graph of a metric.

What it answers. A geograph has one `Graph` for each metric. After `create_reduction()`, each of these
graphs searches a reduced graph. One reduction serves all of them. The kernel
`build_graph_reduction` builds it once for a list of metrics, and the graph of each metric
reads it with the weights of its metric (`Graph._reduce_with`).
`scgraph/cpp/src/graph_reduction.hpp` explains the reduction: a row of a reduced graph holds,
for a node and a kept node, every route that no other route dominates.

The words. A "plain sum" is a metric that `create_metric` made with `weighted_sum_of` and
without `edge_weights`, while each metric that it names keeps the weights that it had when the
sum was created. The record of a plain sum holds its coefficients in `plain_sum_of`. The
other metrics are the "metrics of the reduction": the kernel gets their weights.

How the data is stored. The geograph owns four attributes:
- `_reduction_settings`: the `ReductionSettings` (iterations, reduction rule, count of levels,
  chain limit, and routes to the boundary of each level) of the last `create_reduction()`. The next build
  follows these settings.
  It is None before the first `create_reduction()`, and after `remove_reduction()` or
  `create_reduction(iterations=0)`.
- `_reduction`: the reduction that the kernel built, or None. Its metrics are `length` first,
  then the metrics of the reduction, in the order of `metrics`. The id of a metric in the
  reduction is its position in this list. Its array `node_is_reduced` holds the marks of the
  reduction rule: a build after a change of the metrics reads them, so the reduction rule
  runs once.
- `_reduction_metrics`: the records of the metrics of `_reduction` after `length`. The record
  `_reduction_metrics[k]` has the metric id k + 1.
- `_kept_node_graph`: the graph of the kept nodes of `_reduction`, or None. The search for
  several metrics (`get_pareto_paths`) reads it, and `scgraph/cpp/src/kept_node_graph.hpp`
  explains it. The first search after a build of the reduction builds it, and
  `_drop_reduction` drops it with the reduction. Its arrays hold node ids and edge ids only.
`graph_object` reads `_reduction` with the metric id 0. The graph of a metric of the reduction
reads it with the id of its metric. The graph of a plain sum reads a reduction of its own.
This reduction reads the arrays of `_reduction` in place, and adds one array of weights for
each reduced graph. The weight of an edge in it is the same sum of the weights of the edge
in the metrics that the sum names.

Example, with the routes of `scgraph/cpp/src/graph_reduction.hpp`. A geograph has the metrics
`hours`, `kg` and `score`, a plain sum with `weighted_sum_of={"hours": 1, "kg": 1}`. The
metrics of the reduction are `length`, `hours` and `kg`, with the ids 0, 1 and 2. Three routes
join node 0 to the kept node 1: (10 km, 1 hour, 5 kg), (12 km, 2 hours, 3 kg) and (14 km,
3 hours, 4 kg). The row of node 0 holds the first two, because the second one dominates the
third in the three metrics, and neither of the first two dominates the other. Their scores are
6 and 5, so a search by the score takes the second edge.

How a run goes.
1. `create_reduction()` checks its arguments and records them. With `lazy=True`, as the loaders
   call it, it builds nothing: a user who loads a network and then creates three metrics pays one
   build. With the default `lazy=False`, `create_reduction()` builds the reduction and prepares
   the graph of each metric at once, which runs the steps below.
2. Every query gets its graph from `get_graph_object`, which first calls `_read_reduction`.
   The reduction fits while `graph_object` reads `_reduction` and the metrics of the
   reduction are the records of `_reduction_metrics`. Otherwise `_read_reduction` builds it.
   The reduction rule runs first when the geograph has no marks. The kernel then runs once,
   with the weights of `length` and of each metric of the reduction. With `length` alone, it
   runs with one metric, as `Graph.create_reduction` does: it reads the edges and the inverse
   edges that `graph_object` holds, and copies no edge. `graph_object` reads the result with
   the metric id 0.
3. A metric that is created, created again or removed changes the list of the metrics of the
   reduction. The next query then builds the reduction again, with the marks of
   `_reduction`: no reduction rule runs. The routes of a query then depend on the
   metrics that the geograph has, not on the order of the calls that made them.
4. A build drops the graph of each metric, so that no graph keeps the replaced reduction
   alive. `get_graph_object` builds the graph of a metric again at its next query, and this
   graph reads the new reduction. A build also empties the caches of `graph_object`
   (`reset_cache`): its trees and its hierarchies were built on the replaced reduction.
5. A plain sum changes nothing in this list. Creating one replaces its record, and the graph
   of the new record reads the arrays of `_reduction` with the weights of the sum. No search
   runs: the weights of the sum take one pass over the arrays of the reduction.
6. An edit of the network, or `reset_cache()`, drops the reduction of
   `graph_object`. The geograph then drops `_reduction` and its marks, because the edges may
   have changed, and keeps `_reduction_settings`. The next query or `prepare()` that needs the
   reduction runs the reduction rule again, then the kernel. When `graph_object` reads a
   reduction that is not `_reduction` (after `graph_object.create_reduction()`), the geograph
   takes the marks of that reduction, and builds its own reduction from them.
7. A build that fails leaves the geograph not reduced, because the replaced reduction was
   released before the kernel ran: the two reductions are never in memory together. The
   geograph forgets its reduction rule, and the error gets a note that says so. The next query
   runs on the graph that is not reduced.
8. A reduction of two levels (`level_count=2`) adds a next level to `graph_object`
   (`scgraph/graph_reducer.py`, THE NEXT LEVEL). A build that runs the reduction rule runs
   the tests of the next level too. These tests read the edges and not the weights, so they
   run once. A build with the marks of `_reduction`, or with the marks of
   `graph_object.create_reduction()`, gives `graph_object` its next level again, from the marks
   that this level had. The graph of each metric takes the marks of the next level of
   `graph_object`, and builds its own next level with its weights.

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
reduction: the arrays of the reduction are enough for a plain sum.
A sum that is not plain has weights that are no sum of the weights of the reduction: the kernel
gets its weights, as for any other metric.
"""

import logging
import warnings
from array import array
from collections.abc import Sequence
from operator import is_
from typing import TYPE_CHECKING

from scgraph.deprecations import warn_deprecated
from scgraph.graph_utils import ReductionSettings
from scgraph.helpers.node_counts_of_chains import (
    DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
)
from scgraph.helpers.reduction_rules import (
    find_reduction_rule,
    should_add_next_level,
)
from scgraph.metrics import Metric
from scgraph.step_logs import log_step

try:
    from scgraph.cpp import (
        GraphReduction,
        build_graph_reduction,
        build_kept_node_graph,
        compute_weighted_sum,
        read_routes_to_the_boundary_of_each_level,
    )
except ImportError:
    from scgraph.helpers.graph_reduction import (
        GraphReduction,
        build_graph_reduction,
        read_routes_to_the_boundary_of_each_level,
    )
    from scgraph.helpers.kept_node_graph import build_kept_node_graph
    from scgraph.helpers.metric_weights import compute_weighted_sum

if TYPE_CHECKING:  # annotations only
    from scgraph import Graph

# The records keep the logger name of the other records of a geograph: the
# documents show this name, and a user filters on it.
logger = logging.getLogger("scgraph.geograph")


class GeoGraphReduction:
    """The reduction of a `GeoGraph`."""

    # The four attributes that the module docstring describes, with their
    # values before the first `create_reduction()`
    _reduction_settings: ReductionSettings | None = None
    _reduction: "GraphReduction | None" = None
    _reduction_metrics: Sequence[Metric] = ()
    _kept_node_graph: tuple | None = None

    def create_reduction(
        self,
        iterations: int = -1,
        *,
        reduction_rule: str = "star_mesh",
        level_count: int = 1,
        max_node_count_of_chain: int | None = DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
        routes_to_the_boundary: str | Sequence[str] = "auto",
        lazy: bool = False,
    ) -> None:
        """
        Function:

        - Configure and optionally build the shared reduction of this geograph. A reduction hides the nodes that `reduction_rule` marks. A reduced node is a node that the reduction hides, and a kept node is every other node. The reduction joins the kept nodes by contracted edges. A contracted edge is an edge between two kept nodes that stands for the shortest route between them through reduced nodes.
        - By default (`lazy=False`), builds the reduction now and prepares the graph of each metric (see `get_graph_object`).
        - With `lazy=True`, records the settings and builds nothing until `prepare()` or the first query that needs the reduction (`get_shortest_path`, `distance_matrix`, `get_path_weight`, `get_pareto_paths`, or `get_graph_object`). Every loader calls `create_reduction(lazy=True)` by default (`reduce_iterations=-1`).
        - Calling `create_reduction()` again with the same settings keeps an existing reduction.
        - One reduction serves `length` and every other metric: the graph of each metric reads it. With other metrics, the reduction keeps every route between two nodes that no other route dominates.
        - On a loaded geograph, create metrics before the first query. Creating, replacing, or removing a metric other than a plain weighted sum makes the next query or `prepare()` build the reduction again, with the same reduced nodes.
        - The geograph keeps these reduction settings across edits and `reset_cache()`. After an edit, the built reduction is dropped in O(1) and rebuilt lazily on the next query or `prepare()`. Before a loop that alternates edits and queries on a large network, call `remove_reduction()`, and call `create_reduction()` after it.
        - After a call to `graph_object.create_reduction()`, the next query builds the reduction of the geograph from the reduced nodes of that call. This reduction stores its routes to the boundary at each level. Call `create_reduction()` on the geograph to choose `routes_to_the_boundary`.
        - With metrics other than `length`, a negative length raises a `ValueError`: a reduction for several metrics needs weights that are not negative. After a build that fails, the geograph is no longer reduced and its reduction settings are cleared.
        - A build of the reduction empties the built caches of `graph_object` and of each metric graph; saved hierarchy settings stay intact and rebuild lazily.

        Optional Arguments:

        - `iterations`:
            - Type: int
            - What: Number of reduction iterations to perform. `-1` reduces until convergence; `0` removes the reduction, as `remove_reduction()` does.
            - Default: -1
        - `reduction_rule`:
            - Type: str
            - What: The reduction rule that marks the nodes to hide: `"star_mesh"`, `"star_triangle"`, or `"pass_through"`. `Graph.create_reduction` describes them.
            - Default: "star_mesh"
        - `level_count`:
            - Type: int
            - What: The count of levels of the reduction: 1 or 2. With 2, the graph of the kept nodes is reduced a second time. Choose 2 when the searches between two edits save more time than `create_reduction()` adds. `Graph.create_reduction` gives an example and the costs. The graph of each metric gets its own next level.
            - Default: 1
        - `max_node_count_of_chain`:
            - Type: int | None
            - What: The largest node count of a chain of hidden nodes, or None for no limit. `Graph.create_reduction` describes it.
            - Default: 256
        - `routes_to_the_boundary`:
            - Type: str | Sequence[str]
            - What: A search needs the routes between a reduced node and the kept nodes around its chain. With `"stored"`, the reduction stores these routes, which takes memory and build time. With `"searched"`, a search finds them again when it needs them, which takes time in each search. `"auto"` chooses for each level. Give one value, which every level follows, or a list with one value for each level, in the order of the levels: `["searched", "stored"]`. `Graph.create_reduction` says when to choose each value, with a table for two levels, and gives the rule of `"auto"`. With metrics other than `length`, the first level stores its routes with every value, and `"searched"` at the first level then gives a `UserWarning` when the reduction is built. The pure-Python build always stores them, and `"searched"` then gives a `UserWarning` at the call.
            - Default: "auto"
        - `lazy`:
            - Type: bool
            - What: If True, defer building until `prepare()` or the first query that needs the reduction. If False, build it now.
            - Default: False

        Returns:

        - None

        Raises:

        - `TypeError`: `iterations` or `level_count` is not an integer, `reduction_rule` is not a string, `routes_to_the_boundary` is not a string or a list or a tuple of strings, `max_node_count_of_chain` is not an integer or None, or `lazy` is not a bool
        - `ValueError`: An argument is invalid (see `Graph.create_reduction`), or a length is negative when other metrics exist (when `lazy=False`)
        - `NegativeCycleError`: A search of the reduction met a cycle of negative length (when `lazy=False`)
        """
        # Validate arguments before changing any state on the geograph.
        if not isinstance(lazy, bool):
            raise TypeError("lazy must be a bool.")
        find_reduction_rule(
            iterations, reduction_rule, max_node_count_of_chain, level_count
        )
        routes_to_the_boundary_of_each_level = (
            read_routes_to_the_boundary_of_each_level(
                routes_to_the_boundary, level_count
            )
        )
        if iterations == 0:
            self.remove_reduction()
            return
        new_settings = ReductionSettings(
            iterations=iterations,
            reduction_rule=reduction_rule,
            level_count=level_count,
            max_node_count_of_chain=max_node_count_of_chain,
            routes_to_the_boundary_of_each_level=tuple(
                routes_to_the_boundary_of_each_level
            ),
        )
        # GeoGraph owns the reduction policy of `graph_object`.
        self.graph_object._clear_reduction_settings()
        if (
            new_settings != self._reduction_settings
            or self.graph_object._reduction is not self._reduction
        ):
            # The reduction no longer matches the settings, so release it now.
            # The next query or `prepare()` builds it.
            self._reduction_settings = new_settings
            self._drop_reduction()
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
        had_reduction = (
            self._reduction is not None
            or self.graph_object._reduction is not None
        )
        self._reduction_settings = None
        self.graph_object._clear_reduction_settings()
        if had_reduction:
            self._drop_reduction()
            self.graph_object.reset_cache()

    def reduce(
        self,
        iterations: int = -1,
        *,
        reduction_rule: str = "star_mesh",
        max_node_count_of_chain: int | None = DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
        lazy: bool = False,
    ) -> None:
        """
        Function:

        - Deprecated alias for `create_reduction()` and `remove_reduction()`.
        - Release 5.0 removes this method. Call `create_reduction()` to reduce a geograph, or `remove_reduction()` in place of `reduce(iterations=0)`.
        """
        replacement = (
            "Call `remove_reduction()` instead. Release 5.0 removes `reduce`."
            if iterations == 0
            else "Call `create_reduction()` instead. Release 5.0 removes `reduce`."
        )
        warn_deprecated("`GeoGraph.reduce`", instead=replacement)
        self.create_reduction(
            iterations,
            reduction_rule=reduction_rule,
            max_node_count_of_chain=max_node_count_of_chain,
            lazy=lazy,
        )

    def _list_reduction_metrics(self) -> list[Metric]:
        # The records of the metrics of the reduction after `length`: the
        # metrics that are not plain sums, in the order of `metrics`
        return [
            metric_record
            for metric_record in self._read_metrics().values()
            if metric_record.plain_sum_of is None
        ]

    def _find_reduction_metric_id(self, metric_record: Metric) -> int:
        # The id of a metric of the reduction: 0 for `length`, then 1 for the
        # first record of `_reduction_metrics`, and so on
        if metric_record.name == "length":
            return 0
        for metric_id, reduction_metric in enumerate(
            self._reduction_metrics, start=1
        ):
            if reduction_metric is metric_record:
                return metric_id
        raise ValueError(
            f"{metric_record.name!r} is no metric of the reduction"
        )

    def _drop_reduction(self) -> None:
        # Drop the reduction of the geograph, its graph of the kept nodes, and the
        # graph of each metric, which may read it. `get_graph_object` builds a
        # graph again at its next call.
        self._reduction = None
        self._reduction_metrics = ()
        self._kept_node_graph = None
        self._drop_metric_graphs()

    def _read_reduction(self) -> "GraphReduction | None":
        # Return the reduction of the geograph, or None when the geograph is
        # not reduced. The reduction is built when it does not fit the metrics
        # of the geograph (steps 2 to 6 of the module docstring).
        metric_records = self._list_reduction_metrics()
        if (
            self.graph_object._reduction is None
            and self.graph_object._has_reduction_settings
        ):
            # The caller configured a lazy reduction on `graph_object` directly.
            self.graph_object._ensure_reduction()
        graph_reduction = self.graph_object._reduction
        if graph_reduction is not self._reduction:
            # An edit or `graph_object.reset_cache()` dropped the reduction of
            # `graph_object`, and its marks may not fit the edges now. Or
            # `graph_object.create_reduction()` built a reduction: its marks
            # replace the marks of the geograph.
            node_is_reduced = (
                None
                if graph_reduction is None
                else bytes(graph_reduction.node_is_reduced)
            )
            self._drop_reduction()
        elif self._reduction is None:
            node_is_reduced = None
        elif len(metric_records) == len(self._reduction_metrics) and all(
            map(is_, metric_records, self._reduction_metrics)
        ):
            return self._reduction
        else:
            # A copy of the marks, so that the replaced reduction is released
            # before the build
            node_is_reduced = bytes(self._reduction.node_is_reduced)
        del graph_reduction
        if node_is_reduced is None and self._reduction_settings is None:
            return None
        return self._build_reduction(metric_records, node_is_reduced)

    def _build_reduction(
        self, metric_records: list[Metric], node_is_reduced: bytes | None
    ) -> GraphReduction:
        # Build the reduction for `length` and the metrics of `metric_records`,
        # and make `graph_object` read it. The reduction rule runs first when
        # `node_is_reduced`, the marks of a reduction rule, is None. The
        # reduction that `graph_object` read is released before the kernel
        # runs, so that the two reductions are never in memory together. The
        # step is logged at INFO: every loader reduces its network by default,
        # so the first query after a load pays this build.
        if node_is_reduced is None:
            settings = self._reduction_settings
            step = "reduce the graph"
            values = {
                "iterations": settings.iterations,
                "reduction_rule": settings.reduction_rule,
                "level_count": settings.level_count,
                "max_node_count_of_chain": settings.max_node_count_of_chain,
                "routes_to_the_boundary": list(
                    settings.routes_to_the_boundary_of_each_level
                ),
            }
        else:
            step = "build the reduction again"
            values = {}
        values["metrics"] = 1 + len(metric_records)
        with log_step(logger, step, values, logging.INFO) as values:
            runs_reduction_rule = node_is_reduced is None
            if runs_reduction_rule:
                settings = self._reduction_settings
                # The reduction rule reads the edges and not the weights, so
                # its marks serve every metric
                node_is_reduced = self.graph_object._mark_reduced_nodes(
                    settings.iterations,
                    settings.reduction_rule,
                    settings.max_node_count_of_chain,
                )
            # With the same marks of the first level, the marks of the next
            # level of `graph_object` fit the new reduction. They are copied
            # before `reset_cache()` releases the graph of the next level.
            next_level_marks = (
                None
                if runs_reduction_rule
                else self.graph_object._get_next_level_marks()
            )
            self._drop_reduction()
            # `reset_cache()` releases the reduction that `graph_object` reads,
            # so that two reductions are never in memory together. It also
            # frees the inverse graph that the reduction rule built. A kernel
            # of one metric reads that inverse graph, so it stays when
            # `graph_object` reads no reduction.
            if metric_records or self.graph_object._reduction is not None:
                self.graph_object.reset_cache()
            # The marks give the count of the kept nodes of the first level.
            # So the geograph knows whether a next level follows before the
            # kernel builds the first level.
            if runs_reduction_rule:
                gets_next_level = settings.level_count == 2 and (
                    should_add_next_level(
                        node_is_reduced.count(0),
                        settings.max_node_count_of_chain,
                    )
                )
            else:
                gets_next_level = next_level_marks is not None
            # With "auto", the first level of two levels stores its routes to
            # the boundary (`should_store_routes_to_the_boundary` in
            # `scgraph/cpp/src/graph_reduction.hpp` gives the reason).
            routes_of_the_first_level = (
                self._get_routes_to_the_boundary_of_level(0)
            )
            if gets_next_level and routes_of_the_first_level == "auto":
                routes_of_the_first_level = "stored"
            try:
                # With one metric, the graph already holds the edges and their
                # weights in the form that the kernel reads, so no copy is made
                if not metric_records:
                    reduction = self.graph_object._build_reduction_from_marks(
                        node_is_reduced, routes_of_the_first_level
                    )
                else:
                    if routes_of_the_first_level == "searched":
                        warnings.warn(
                            "With metrics other than `length`, the first level"
                            " of a reduction stores its routes to the"
                            " boundary: routes_to_the_boundary='searched'"
                            " changes nothing there.",
                            stacklevel=2,
                        )
                    node_first_edge_ids, edge_destination_node_ids, lengths = (
                        self._read_edge_arrays()
                    )
                    reduction = build_graph_reduction(
                        node_first_edge_ids,
                        edge_destination_node_ids,
                        [
                            lengths,
                            *(
                                metric_record.weights
                                for metric_record in metric_records
                            ),
                        ],
                        node_is_reduced,
                        routes_of_the_first_level,
                    )
                if self._reduction_settings is not None:
                    self.graph_object._clear_reduction_settings()
                self.graph_object._reduce_with(reduction, 0)
                if runs_reduction_rule:
                    if gets_next_level:
                        self.graph_object._add_next_level_if_needed(
                            settings.iterations,
                            settings.max_node_count_of_chain,
                            self._get_routes_to_the_boundary_of_level(1),
                        )
                elif next_level_marks is not None:
                    self.graph_object._add_next_level_from_marks(
                        next_level_marks,
                        self._get_routes_to_the_boundary_of_level(1),
                    )
            except Exception as error:
                # The geograph and `graph_object` read no reduction now. The
                # geograph forgets its reduction rule, so that the next query
                # runs on the graph that is not reduced.
                self._reduction_settings = None
                error.add_note(
                    "The reduction could not be built for the metrics of the "
                    "geograph, so the geograph is no longer reduced."
                )
                raise
            self._reduction = reduction
            self._reduction_metrics = metric_records
            values["nodes"] = reduction.node_count
            values["kept_nodes"] = reduction.kept_node_count
            next_level_kept_node_count = (
                self.graph_object._next_level_kept_node_count
            )
            if next_level_kept_node_count is not None:
                values["kept_nodes_of_the_next_level"] = (
                    next_level_kept_node_count
                )
            values["edges"] = len(reduction.edge_destination_node_ids) + len(
                reduction.inverse_edge_destination_node_ids
            )
        return reduction

    def _get_routes_to_the_boundary_of_level(self, level_id: int) -> str:
        # The setting `routes_to_the_boundary` of the geograph for one level:
        # 0 for the first level, 1 for the next level. A geograph that took
        # its marks from `graph_object.create_reduction()` has no settings of
        # its own: its reductions then store these routes, at each level. Such
        # marks can also give a next level to a geograph whose settings have
        # one level: this next level follows the value of the first level.
        if self._reduction_settings is None:
            return "stored"
        values = self._reduction_settings.routes_to_the_boundary_of_each_level
        return values[min(level_id, len(values) - 1)]

    def _reduce_graph_of_metric(
        self, graph: "Graph", reduction: "GraphReduction", metric_id: int
    ) -> None:
        # Make the graph of a metric read a reduction with the weights of this
        # metric. When `graph_object` has a next level, the graph gets its own
        # next level from the same marks (step 8 of the module docstring).
        graph._reduce_with(reduction, metric_id)
        next_level_marks = self.graph_object._get_next_level_marks()
        if next_level_marks is not None:
            graph._add_next_level_from_marks(
                next_level_marks, self._get_routes_to_the_boundary_of_level(1)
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
                reduction, self._read_metric(name)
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

    def _get_reduction_with_weights(
        self, metric_names: list[str]
    ) -> "tuple[GraphReduction, tuple, list, list] | None":
        """Return what a search by several metrics reads on a reduced geograph,
        as four items, in this order:
        1. the reduction that fits the metrics of the geograph;
        2. its graph of the kept nodes, the four arrays of
           `build_kept_node_graph`;
        3. the weights of each metric of `metric_names` in `reduced_graph`, by
           edge id;
        4. the same weights in `reduced_inverse_graph`.
        Return None when the geograph is not reduced. A metric of the reduction
        gives its arrays of the reduction, and a plain sum gives new arrays.
        Like a query, the call builds the reduction again when the metrics
        changed. The first call after a build of the reduction builds the graph
        of the kept nodes, and logs this step.

        Raises:
            ValueError: A name is not a metric of the geograph.
        """
        metric_records = [self._read_metric(name) for name in metric_names]
        reduction = self._read_reduction()
        if reduction is None:
            return None
        if self._kept_node_graph is None:
            with log_step(
                logger,
                "build the graph of the kept nodes",
                {
                    "nodes": reduction.node_count,
                    "kept_nodes": reduction.kept_node_count,
                },
            ) as values:
                self._kept_node_graph = build_kept_node_graph(reduction)
                values["kept_node_graph_edges"] = len(self._kept_node_graph[2])
        weights_of_metrics = [
            self._get_reduction_weights_of_metric(reduction, metric_record)
            for metric_record in metric_records
        ]
        return (
            reduction,
            self._kept_node_graph,
            [weights for weights, _ in weights_of_metrics],
            [weights for _, weights in weights_of_metrics],
        )
