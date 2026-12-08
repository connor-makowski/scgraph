"""Graph reduction: hide some nodes of a graph and search what is left.

WHAT IT ANSWERS

`create_reduction()` builds a smaller graph that gives the same shortest lengths. A reduction rule
marks the nodes to hide. Each reduction rule gives one or more tests of one node.
`scgraph/helpers/reduction_rules.py` holds the tests:

| `reduction_rule` | Its test | The nodes that it marks |
|---|---|---|
| `"star_mesh"`, the default | `has_no_more_missing_edges_than_edges` | A node whose hiding adds no more edges than it removes. An edge that already joins two of its neighbors is not a new edge |
| `"star_triangle"` | `has_no_more_new_edges_than_edges` | A node whose neighbors can be joined by no more edges than the node has |
| `"pass_through"` | `is_pass_through_node` | A node that offers no choice: a shortest route that enters it has one way to leave it |

`scgraph/helpers/node_marking.py` runs the passes that mark the
nodes with the tests of the reduction rule.

This module holds what comes after the marks: the reduction that a graph reads, and
the queries. After `create_reduction()`, the decorator `algorithm` answers each query on the
reduced graph and returns the path in the original graph.

Example, used in every part: this graph has six nodes, with edges both ways. It is
reduced with `create_reduction(reduction_rule="pass_through")`.
    0-4: 2, 4-5: 3, 5-1: 4, 0-2: 6, 0-3: 6, 1-2: 6, 1-3: 6, 2-3: 6
The reduction rule marks nodes 4 and 5, which have two neighbors each. Nodes 0 to 3
have three neighbors each, so they stay.

HOW THE DATA IS STORED

A marked node is a "reduced" node, and the other nodes are "kept". A chain is a group
of reduced nodes joined by edges. A boundary node of a chain is a kept node with an
edge to or from the chain. The original `graph` does not change.

A reduction is one object of flat arrays, built by the kernel `build_graph_reduction`.
`scgraph/cpp/src/graph_reduction.hpp` explains its arrays and how they are built. It
holds two reduced graphs with a row for each node, kept or reduced. An edge of the row
of node a in the first one stands for one route from a to a kept node b whose inner
nodes are all reduced: its hidden nodes. An edge of the row of node b in the second one
stands for such a route from a kept node a to b. An edge has one weight for each metric
of the reduction. The reduction of `create_reduction()` has one metric: the weights of the graph.

A reduction can serve several graphs, one for each metric: `_reduce_with(reduction,
metric_id)` makes a graph read a reduction with the weights of one metric. A row can
then hold several edges to one kept node, because a route that is longer in one metric
can be shorter in another. "The edge from a to b" is the one with the smallest weight
of the metric of the graph, and the first one of two equal weights.

A graph gives its reduction in the form of release 3.6:
- `is_reduced[u]` is True for a reduced node, and `reduced_node_chain_ids[u]` is the
  number of its chain, or None for a kept node.
- `reduced_graph[a][b]` is the weight of the edge from a to b, and
  `reduced_inverse_graph[b][a]` the weight of the edge from a kept node a to b. The
  searches of this build read these two lists of dictionaries, so `_reduce_with`
  builds them from the arrays.
- `reduced_graph_connections[a][b]` lists the hidden nodes of the edge from a to b. It
  is built at its first read.

The hidden nodes of an edge are read from two arrays of the reduction, by edge id.
`edge_nearest_hidden_node_ids` gives the hidden node next to the node of the row, or
-1. `edge_next_expanded_edge_ids` gives the edge of the row of this hidden node that
stands for the rest of the route. A reduction of one metric has no such array: the
next edge is the edge of that row to the same kept node, found by a binary search,
because a row is sorted by its kept nodes.

Example: `is_reduced` is True for nodes 4 and 5 only, and they form chain 0.
`reduced_graph[0]` is `{1: 9, 2: 6, 3: 6}`, and the edge from 0 to 1 hides `[4, 5]`:
its nearest hidden node is 4, the edge from 4 to 1 has the nearest hidden node 5, and
the edge from 5 to 1 has none. `reduced_graph[4]` is `{0: 2, 1: 7}`.
`reduced_inverse_graph[5]` is `{0: 5, 1: 4}`.

A search visits kept nodes only. So a query that starts or ends at a reduced node must
first reach the kept nodes around its chain. A route to the boundary joins a reduced
node to a boundary node of its chain, through reduced nodes only. The row of a reduced
node in `reduced_graph` contains its routes to the boundary. Example: `reduced_graph[4]`
is `{0: 2, 1: 7}`.

A query uses the routes to the boundary of two nodes at most: its origin and its
destination. But these routes are most of the edges of a reduction. For this reason, the
C++ extension can omit them: the setting `routes_to_the_boundary` of `create_reduction()`
chooses, for each level. A query then finds them with a search in the chain, and its
results are the same. The attributes above always give them. On a reduction without
them, their first read makes a second reduction that contains them. The graph keeps the
second reduction until `reset_cache()`, so it then uses more memory. A hierarchy is built
on the second reduction too. The pure-Python version always stores them.
`scgraph/cpp/src/graph_reduction.hpp` explains a reduction without these routes, and the
rule of `"auto"`.

HOW A RUN GOES

1. The reduction rule marks the nodes, in passes. With `iterations=-1`, the default,
   the passes go on until one marks no new node. The passes run in two stages, and
   `iterations=1` runs one pass of each stage
   (`scgraph/cpp/src/node_marking.hpp`). The
   reduction rule keeps a node whose mark would make a chain of more than
   `max_node_count_of_chain` nodes (`scgraph/helpers/node_counts_of_chains.py`).
2. The kernel builds the reduction: it numbers the chains, then runs one search from
   each kept node on the reversed edges for the first reduced graph, and one on the
   edges for the second. A search goes through reduced nodes and stops at kept nodes.
3. The graph reads the reduction (`_reduce_with`).

`run_with_reduced` handles four cases.
- An origin node and a destination node are in the same chain. The pure-Python build
  runs `dijkstra_on_graph` on the original graph, whatever the algorithm asked. The C++
  build runs the asked algorithm on the original graph. It runs Dijkstra for a
  hierarchy (`contraction_hierarchy`, `tnr`) and for a cached tree.
- The origin is reduced. A search in one direction starts at it and reads its row of
  `reduced_graph`. A bidirectional search starts instead from the boundary nodes in this
  row, with their distances as start distances.
- The destination is reduced. It is replaced by the boundary nodes of its row of
  `reduced_inverse_graph`, with their distances as exit distances.
- Both ends are kept. The search runs on the reduced graph as it is.
`contraction_hierarchy` and `tnr` do not go through `run_with_reduced`. Each method
routes a pair of one chain with `dijkstra_on_graph`, or searches its own hierarchy.
`expand_path` then puts the hidden nodes back between each pair of nodes of the path.
When the destination is reduced, the nodes from the last boundary node to the
destination are added.

Example: `dijkstra(origin_id=4, destination_id=1)` reads `reduced_graph[4]` and finds
the path `[4, 1]`, a route of length 7. The nearest hidden node of the edge from 4 to 1
is 5, so the result is `[4, 5, 1]`. From node 2 to node 5, the destination becomes
`{0: 5, 1: 4}`. The search reaches node 1 at 6, for a total of 10, and the result is
`[2, 1, 5]`.

WHY THE RESULT IS RIGHT

A route between two kept nodes splits at its kept nodes into pieces whose inner nodes
are reduced. The reduced graph holds a shortest such piece between each pair of nodes,
for the metric of the graph, so a search on it finds the shortest length. One search of
the kernel gives an edge its weight and its hidden nodes together, so the expanded path
describes a route of this length. A start or an end inside a chain adds the exact length
of a piece to a boundary node. Two nodes of one chain may be joined by a route that
never leaves the chain, so this case searches the original graph. Example: the edge from 0 to 1 has the
length 9 = 4 + 3 + 2 of the route 0, 4, 5, 1, added from node 1.

A search by one metric can read a reduction of several metrics, because the shortest
piece of a metric is never dominated by another piece: the kernel keeps it, or a piece
with the same weight in this metric.

THE NEXT LEVEL

What it answers. On a large network, a reduction rule keeps the nodes of the dense
areas, and a search still visits many nodes. With `level_count=2`, `create_reduction()`
first reduces the graph with its reduction rule. This reduction is the first level. The
graph of the next level holds the kept nodes of the first level, with the edges of
`reduced_graph` between them. `create_reduction()` then reduces this graph: most of
these kept nodes go into chains of `max_node_count_of_chain` nodes or fewer. A search
then visits only the nodes that both levels keep. The tests of the next level do not
depend on the reduction rule of the first level.

The tests of the next level accept more new edges than the star-mesh test. A node passes
`has_no_more_extra_edges_than` when its missing edges are not more than its own edges
plus a bound. The passes run this test with the bound 1, then 2, then 4, up to 1,024.
They then run `has_neighbor`, which every node with a neighbor passes. So the nodes that
add the fewest edges are reduced first, and only the chain limit ends the marks.
`scgraph/cpp/src/reduction_rules.hpp` explains these bounds.

How the data is stored. The graph of the next level is a `Graph`, kept in
`_next_level_graph`. It keeps the node ids of the original graph: it has a row for each
node, and the row of a reduced node of the first level is empty. Keeping the same node
ids lets searches, A* heuristics and path expansion work across levels without
renumbering nodes. This graph reads its own reduction, as any graph does after
`create_reduction()`. The attributes of release 3.6, such as `reduced_graph` and `is_reduced`,
describe the first level.

A graph gets a next level when it has more kept nodes than one chain can contain. With
the default limit, it has more than 256 kept nodes. When one chain can contain all the
kept nodes, the next level reduces them all. Every query then has its two ends in one
chain of the next level, and no search reads the reduced graph of the next level.
Without a chain limit, one chain can always contain them all. So two levels need a chain
limit, and `level_count=2` with `max_node_count_of_chain=None` raises a ValueError. The
graph of the next level gets no next level. With `routes_to_the_boundary="auto"`, the
first level of two levels stores its routes to the boundary, because a search runs on the
kept nodes of the next level, and the next level follows the rule of one level. With
`"stored"` or `"searched"`, both levels follow the setting. A list gives one value for each
level, in the order of the levels.

Example: a grid has 4 rows of 4 nodes, with the ids 0 to 3 in the first row and 12 to 15
in the last. An edge of weight 1 joins each node to each of its neighbors, both ways.
`create_reduction(level_count=2, max_node_count_of_chain=2)` keeps 8 nodes at the
first level: 2, 4, 5, 7, 9, 10, 13 and 15. One chain of 2 nodes cannot contain them, so
the grid gets a next level. In the graph of the next level, the row of node 4 is
`{2: 3, 5: 1, 9: 2, 13: 3}`, and the row of node 0 is empty. At the next level, node 2
has 4 missing edges for 8 edges of its own, so it is marked first (chain 0). Node 4
joins chain 0, which reaches the chain limit of 2 nodes. Node 15 starts chain 1. Every
other kept node (5, 7, 9, 10 and 13) touches chain 0, so the chain limit keeps all five.

How a run goes. `run_with_reduced` replaces a reduced origin and a reduced destination
by the kept nodes of their rows, with their distances. It then calls itself on the graph
of the next level, with the same algorithm. This call handles the same four cases on the
reduction of the next level, and its search reads the reduced graph of the next level.
Each level then expands the path with its own hidden nodes. The algorithm gets the graph
of the next level as its argument `self`. `cached_shortest_path` reads the trees that
the graph of the caller keeps, so it sets `uses_caller_graph=True` and searches the
reduced graph of the first level. The hierarchies do too.

Example: `dijkstra(0, 15)` on the grid. Node 0 is reduced at the first level, so the
origin becomes its row `{2: 2, 4: 1, 5: 2}`. Node 15 is kept at the first level and
reduced at the next level, where it becomes `{7: 2, 10: 2, 13: 2}`. The graph of the
next level returns the path `[4, 13, 15]`. The first level adds node 0, the hidden nodes
8 and 12 of the edge from 4 to 13, and the hidden node 14 of the edge from 13 to 15. The
result is `[0, 4, 8, 12, 13, 14, 15]`.

Why the result is right. Between two kept nodes of the first level, the graph of the
next level gives the shortest lengths of the graph: WHY THE RESULT IS RIGHT shows it.
The next level is a reduction of this graph, so the same reasons hold once more. The
distances of the replaced origin and destination are the exact lengths of the routes to
the boundary. Example: the path `[4, 13, 15]` has the length 3 + 2 = 5 in the graph of
the next level. With the distance 1 from node 0 to node 4, the result has the length 6,
the shortest length from node 0 to node 15 in the grid.
"""

import gc
import inspect
import warnings
from collections.abc import Callable
from functools import wraps
from heapq import heappop, heappush
from itertools import islice
from operator import sub
from typing import TYPE_CHECKING

from scgraph.deprecations import warn_deprecated
from scgraph.errors import NOT_CONNECTED_MESSAGE, PathNotFoundError
from scgraph.graph_utils import (
    SEARCHED_ROUTES_ARE_STORED_IN_PURE_PYTHON,
    ReductionSettings,
    check_node_input,
    normalize_node_input,
    read_reduction_settings,
    _last_search_in_thread,
)
from scgraph.helpers.graph_reduction import (
    GraphReduction,
    RoutesToTheBoundary,
    build_graph_reduction_from_rows,
    find_reduced_edge,
    list_hidden_nodes,
)
from scgraph.helpers.node_counts_of_chains import (
    DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
)
from scgraph.helpers.node_marking import mark_reduced_nodes
from scgraph.helpers.reduction_rules import (
    NEXT_LEVEL_TESTS,
    REDUCTION_RULES,
    should_add_next_level,
)

if TYPE_CHECKING:  # annotations only
    from scgraph.contraction_hierarchies import CHGraph


def algorithm(
    func: Callable | None = None,
    *,
    bidirectional: bool = False,
    name: str | None = None,
    uses_caller_graph: bool = False,
) -> Callable:
    """
    Function:

    - Decorator and registration helper for graph shortest path algorithms.
    - Transparently enables graph reduction support (same-chain handling, boundary entry solving, path expansion).
    - A decorated algorithm reads `self.search_graph` (and `self.search_inverse_graph` if bidirectional): the reduced graph after `create_reduction()`, else the original graph.
    - Can be used as a method decorator `@Graph.algorithm` or `@Graph.algorithm(bidirectional=True)`.
    - Can register external algorithms onto Graph via `@Graph.algorithm(name="custom_algo")`.
    - Reads the origin and the destination from the parameters `origin_id` and `destination_id`, or from the first two positions. Other names skip the handling of the reduced graph.
    - After `create_reduction(level_count=2)`, a decorated algorithm can get another `Graph` as `self`: the graph of the next level of the reduction. An algorithm that reads data owned by the caller's graph, such as cached trees or a custom attribute, sets `uses_caller_graph=True`. It then always receives the caller's graph as `self` and searches the first reduction level.
    """

    def decorator(fn):
        @wraps(fn)
        def wrapper(self, *args, **kwargs):
            ensure_reduction = getattr(self, "_ensure_reduction", None)
            if ensure_reduction is not None:
                ensure_reduction()
            if getattr(self, "reduced_graph", None) is None:
                return fn(self, *args, **kwargs)
            return GraphReducer.run_with_reduced(
                self,
                fn,
                *args,
                is_bidirectional=bidirectional,
                uses_caller_graph=uses_caller_graph,
                **kwargs,
            )

        wrapper._is_graph_algorithm = True

        if name is not None:
            import scgraph
            import scgraph.graph

            # With the C++ extension, `scgraph.Graph` is the C++ class, and the
            # pure-Python class stays in `scgraph.graph`: both get the method.
            for graph_class in {scgraph.graph.Graph, scgraph.Graph}:
                setattr(graph_class, name, wrapper)

        return wrapper

    if func is not None and callable(func):
        return decorator(func)
    return decorator


def _build_row_dictionaries(
    node_first_edge_ids: memoryview,
    edge_destination_node_ids: memoryview,
    weights: memoryview,
) -> list[dict[int, float]]:
    # One reduced graph of a reduction as a list of dictionaries, the form that
    # the searches read. Of several edges to one kept node, a dictionary keeps
    # the smallest weight.
    edges = zip(edge_destination_node_ids.tolist(), weights.tolist())
    rows = []
    for edge_count in map(
        sub, node_first_edge_ids[1:], node_first_edge_ids[:-1]
    ):
        row = {}
        for kept_node_id, weight in islice(edges, edge_count):
            if kept_node_id not in row or weight < row[kept_node_id]:
                row[kept_node_id] = weight
        rows.append(row)
    return rows


def _replace_reduced_nodes(
    node_distances: dict[int, float],
    is_reduced: list[bool],
    reduced_rows: list[dict[int, float]],
) -> tuple[dict[int, float], dict[int, int]]:
    # Replace each reduced node of an origin or a destination of a search,
    # given as {node id: distance}, by the kept nodes of its row of
    # `reduced_rows`: `reduced_graph` for an origin, `reduced_inverse_graph`
    # for a destination. A kept node gets the distance of the node plus the
    # weight of the edge, the smallest one when two nodes reach it. Return the
    # new distances, and the node that each kept node stands for. Raise
    # PathNotFoundError when no kept node is left.
    kept_node_distances, replaced_node_ids = {}, {}
    for node_id, distance in node_distances.items():
        row = reduced_rows[node_id] if is_reduced[node_id] else {node_id: 0.0}
        for kept_node_id, weight in row.items():
            total = distance + weight
            if (
                kept_node_id not in kept_node_distances
                or total < kept_node_distances[kept_node_id]
            ):
                kept_node_distances[kept_node_id] = total
                replaced_node_ids[kept_node_id] = node_id
    if not kept_node_distances:
        raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
    return kept_node_distances, replaced_node_ids


def _without_gc(fn):
    # reduce() allocates one dict per node and per direction; the cyclic garbage
    # collector, triggered by these allocations, has nothing to collect there and
    # costs a fifth of the call on large networks. Collection is paused for the
    # call and the previous state restored; the skipped collection runs at the
    # caller's next allocation.
    @wraps(fn)
    def wrapper(self, *args, **kwargs):
        was_enabled = gc.isenabled()
        gc.disable()
        try:
            return fn(self, *args, **kwargs)
        finally:
            if was_enabled:
                gc.enable()

    return wrapper


def build_reduction_level_table(graph: "GraphReducer") -> list[dict]:
    """
    Return the attribute `reduction_level_table` of a graph of either build.
    The C++ binding of `Graph` calls this function too, so the two builds give
    the same rows. The function builds no reduction.

    Args:
        graph: A pure-Python or a C++ `Graph`.

    Returns:
        One row for each level that the graph has built, in the order of the
        levels. `Graph.reduction_level_table` describes the rows.
    """
    reduction = graph._reduction
    if reduction is None:
        return []
    rows = [
        _describe_level("first level", reduction, reduction.kept_node_count)
    ]
    next_level_kept_node_count = graph._next_level_kept_node_count
    if next_level_kept_node_count is not None:
        rows.append(
            _describe_level(
                "next level",
                graph._next_level_graph._reduction,
                next_level_kept_node_count,
            )
        )
    return rows


def _describe_level(
    name: str, reduction: GraphReduction, kept_node_count: int
) -> dict:
    # One row of `reduction_level_table`, from the reduction of the level
    form = (
        RoutesToTheBoundary.STORED
        if reduction.has_routes_to_the_boundary
        else RoutesToTheBoundary.SEARCHED
    )
    return {
        "name": name,
        "kept_node_count": kept_node_count,
        "edge_count": len(reduction.edge_destination_node_ids)
        + len(reduction.inverse_edge_destination_node_ids),
        "routes_to_the_boundary": form.value,
    }


class GraphReducer:
    # Saved settings of `create_reduction`, kept across edits and `reset_cache()`.
    # None when no reduction is configured, or after `remove_reduction()`.
    _reduction_settings: ReductionSettings | None = None

    @property
    def reduction_level_table(self) -> list[dict]:
        """
        Function:

        - What the reduction of this graph has built: one row for each level, in the order of the levels.
        - The list is empty when no reduction is built, also after `create_reduction(lazy=True)`.
        - A read builds nothing.

        Returns:

        - A new list of rows. Each row is a dict with these keys:
            - `name`: `"first level"` or `"next level"`
            - `kept_node_count`: the count of the nodes that the level keeps. For the next level, it is the count of the nodes that both levels keep.
            - `edge_count`: the count of edges that the level stores, in its two reduced graphs
            - `routes_to_the_boundary`: `"stored"` when the level stores its routes to the boundary, `"searched"` when a search finds them. It shows the value that `"auto"` chose.
        """
        return build_reduction_level_table(self)

    @property
    def _has_reduction_settings(self) -> bool:
        """Whether `create_reduction()` configured a reduction on this graph."""
        return self._reduction_settings is not None

    def _clear_reduction_settings(self) -> None:
        """Forget saved reduction settings without touching the built reduction.
        `GeoGraph` calls this when it owns the reduction of `graph_object`."""
        self._reduction_settings = None

    def _drop_reduction(self) -> None:
        """Forget the built reduction and what the graph built from it.
        `reset_cache` calls this method and keeps `_reduction_settings`."""
        self._reduction = None
        self._reduced_edge_arrays = None
        self._reduced_inverse_edge_arrays = None
        self.reduced_graph = None
        self.reduced_inverse_graph = None
        self._reduced_graph_connections = None
        self._reduced_inverse_graph_connections = None
        self.is_reduced = None
        self.reduced_node_chain_ids = None
        self._next_level_graph = None

    def _find_hidden_nodes(
        self, node_id: int, kept_node_id: int, inverse: bool
    ) -> list[int]:
        """Hidden nodes of the edge from `node_id` to the kept node
        `kept_node_id` (from the kept node to `node_id` if `inverse`), in the
        order of the route, or no node without this edge. Of several edges, the
        one with the smallest weight is read."""
        arrays = (
            self._reduced_inverse_edge_arrays
            if inverse
            else self._reduced_edge_arrays
        )
        edge_id = find_reduced_edge(*arrays[:3], node_id, kept_node_id)
        if edge_id == -1:
            return []
        hidden_node_ids = list_hidden_nodes(*arrays[:2], *arrays[3:], edge_id)
        if inverse:
            hidden_node_ids.reverse()
        return hidden_node_ids

    def _build_reduced_graph_connections(
        self, inverse: bool
    ) -> list[dict[int, list[int]] | None]:
        """reduced_graph_connections (reduced_inverse_graph_connections if
        `inverse`) as a list: each node's entry is None or
        {kept node: [hidden nodes]}, for each edge of its row with a hidden
        node."""
        rows = self.reduced_inverse_graph if inverse else self.reduced_graph
        connections = []
        for node_id, row in enumerate(rows):
            hidden_nodes_of_kept_nodes = {}
            for kept_node_id in row:
                hidden_node_ids = self._find_hidden_nodes(
                    node_id, kept_node_id, inverse
                )
                if hidden_node_ids:
                    hidden_nodes_of_kept_nodes[kept_node_id] = hidden_node_ids
            connections.append(hidden_nodes_of_kept_nodes or None)
        return connections

    # The two connection lists are built on first read and kept until the next
    # reduce(): scgraph itself reads the arrays of the reduction
    @property
    def reduced_graph_connections(
        self,
    ) -> list[dict[int, list[int]] | None] | None:
        if self._reduced_graph_connections is None:
            if self._reduction is None:
                return None
            self._reduced_graph_connections = (
                self._build_reduced_graph_connections(False)
            )
        return self._reduced_graph_connections

    @property
    def reduced_inverse_graph_connections(
        self,
    ) -> list[dict[int, list[int]] | None] | None:
        if self._reduced_inverse_graph_connections is None:
            if self._reduction is None:
                return None
            self._reduced_inverse_graph_connections = (
                self._build_reduced_graph_connections(True)
            )
        return self._reduced_inverse_graph_connections

    @_without_gc
    def _reduce_with(self, reduction: GraphReduction, metric_id: int) -> None:
        """
        Read a reduction with the weights of its metric `metric_id`, in place of
        a reduction that `reduce()` builds. `GeoGraph` calls this method.

        The graph keeps the reduction. It builds `reduced_graph` and
        `reduced_inverse_graph` as lists of dictionaries, the form that the
        searches of this build read.

        Raises:
            ValueError: The reduction is not one of a graph of this size, or it
                has no such metric.
        """
        if reduction.node_count != len(self._graph):
            raise ValueError(
                "the reduction must be the reduction of a graph with the same"
                " count of nodes"
            )
        if not 0 <= metric_id < len(reduction.largest_finite_weights):
            raise ValueError(f"the reduction has no metric {metric_id}")
        self.reset_cache()
        self._reduction = reduction
        self._reduction_metric_id = metric_id
        self.is_reduced = list(map(bool, reduction.node_is_reduced))
        self.reduced_node_chain_ids = [
            None if chain_id == -1 else chain_id
            for chain_id in reduction.node_chain_ids
        ]
        self._reduced_edge_arrays = (
            reduction.node_first_edge_ids,
            reduction.edge_destination_node_ids,
            reduction.weights_of_metrics[metric_id],
            reduction.edge_nearest_hidden_node_ids,
            reduction.edge_next_expanded_edge_ids,
        )
        self._reduced_inverse_edge_arrays = (
            reduction.inverse_node_first_edge_ids,
            reduction.inverse_edge_destination_node_ids,
            reduction.inverse_weights_of_metrics[metric_id],
            reduction.inverse_edge_nearest_hidden_node_ids,
            reduction.inverse_edge_next_expanded_edge_ids,
        )
        self.reduced_graph = _build_row_dictionaries(
            *self._reduced_edge_arrays[:3]
        )
        self.reduced_inverse_graph = _build_row_dictionaries(
            *self._reduced_inverse_edge_arrays[:3]
        )

    @_without_gc
    def _ensure_reduction(self) -> None:
        """Build the configured reduction if it is missing.

        A search or `prepare()` calls this method. If the build fails, the
        graph forgets its reduction settings and stays unreduced.
        """
        if self._reduction is not None or self._reduction_settings is None:
            return
        settings = self._reduction_settings
        try:
            node_is_reduced = self._mark_reduced_nodes(
                settings.iterations,
                settings.reduction_rule,
                settings.max_node_count_of_chain,
            )
            has_two_levels = settings.level_count == 2
            self._reduce_with(
                self._build_reduction_from_marks(
                    node_is_reduced,
                    settings.routes_to_the_boundary_of_each_level[0],
                    has_two_levels,
                ),
                0,
            )
            if has_two_levels:
                self._add_next_level(
                    settings.iterations,
                    settings.max_node_count_of_chain,
                    settings.routes_to_the_boundary_of_each_level[1],
                )
        except Exception:
            self._reduction_settings = None
            self.reset_cache()
            raise

    def create_reduction(
        self,
        iterations: int = -1,
        *,
        reduction_rule: str = "star_mesh",
        level_count: int = 1,
        max_node_count_of_chain: int | None = DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
        routes_to_the_boundary: str | list[str] | tuple[str, ...] = "auto",
        lazy: bool = False,
    ) -> None:
        """
        Function:

        - Configure and optionally build a reduction of this graph. A reduction hides the nodes that `reduction_rule` marks. A reduced node is a node that the reduction hides, and a kept node is every other node. The reduction joins the kept nodes by contracted edges. A contracted edge is an edge between two kept nodes that stands for the shortest route between them through reduced nodes.
        - Supports iterative reduction passes.
        - Keeps these reduction settings across edits and `reset_cache()`. After an edit, the next search or `prepare()` builds the reduction again. Call `remove_reduction()` to disable the reduction.
        - Calling `create_reduction()` again with the same settings keeps an existing reduction.
        - Sets `self.reduced_graph`, `self.reduced_graph_connections`, `self.reduced_inverse_graph`, `self.reduced_inverse_graph_connections`, `self.reduced_node_chain_ids`, and `self.is_reduced` once built.
        - With the C++ extension, a weight can be negative. `bellman_ford` and `dijkstra_negative` then return a shortest path, as before `create_reduction()`.
        - In pure Python, the weights must not be negative. With a negative weight, a search after `create_reduction()` can raise an error or return a wrong length.
        - `create_reduction()` raises `NegativeCycleError` when one of its searches meets a cycle of negative length, in both builds. The nodes of such a cycle are all hidden, or all hidden but one. A failed build leaves the graph unreduced and clears its reduction settings.
        - `create_reduction()` does not look for every cycle of negative length. A cycle through two kept nodes or more stays in the reduced graph, and `bellman_ford` raises `NegativeCycleError` on it, as before `create_reduction()`.
        - The other searches need weights that are not negative, with or without `create_reduction()`.
        - With `level_count=2`, the attributes that `create_reduction()` sets describe the first level.

        Optional Arguments:

        - `iterations`:
            - Type: int
            - What: Number of reduction iterations to perform.
              - `0`: Remove the reduction, as `remove_reduction()` does.
              - `-1`: Reduce iteratively until convergence (no new nodes can be reduced).
              - `> 0`: Reduce iteratively up to the minimum of convergence and the specified count.
              - The passes run in two stages, and `iterations` counts the passes of each stage. With the C++ extension, the first stage runs on one thread for each processor, and the environment variable `SCGRAPH_MAX_THREADS` limits their count.
              - With `level_count=2`, `iterations` also limits the passes of the next level.
            - Default: -1
        - `reduction_rule`:
            - Type: str
            - What: The reduction rule that marks the nodes to hide. Route lengths are the same with every reduction rule, up to rounding in their last digits.
              - `"star_mesh"`: Hide a node when the new edges that it needs are not more than its own edges. An edge that already joins two neighbors is not counted, so this rule usually hides more nodes than `"star_triangle"`.
              - `"star_triangle"`: Hide a node when the edges that join its neighbors are not more than its own edges. On a two-way network, it hides a node with three neighbors or fewer: the star of its edges becomes at most a triangle between its neighbors. It hides more nodes than `"pass_through"`. On a small network, on one or two processors and in pure Python, its `create_reduction()` takes less time than with `"star_mesh"`. Each search then visits more nodes.
              - `"pass_through"`: Hide a node that a route can only pass through, with one way to leave it. It hides the pass-through nodes of release 3.6 in another order, so the hidden nodes can differ.
            - Default: "star_mesh"
        - `level_count`:
            - Type: int
            - What: The count of levels of the reduction: 1 or 2. A level is one reduction of a graph. With 2, the graph of the kept nodes is reduced a second time, and most of the kept nodes become reduced nodes. This second reduction is the next level. A search then visits fewer nodes.
              - When to choose 2: two levels pay back when the searches save more time than `create_reduction()` adds. Example: `create_reduction()` takes 3 s more and each search takes 1 ms less. Two levels then pay back after 3,000 searches between two edits. On a network of about 10,000 nodes, `create_reduction()` takes about 7 times longer, the reduction uses about twice the memory, and a search by `dijkstra`, `bidirectional_dijkstra`, `a_star` or a bucket search takes about half the time. On a network of about 600,000 nodes, `create_reduction()` takes about 13 times longer, the reduction uses about 7 times the memory, and a search takes one fifth to two fifths of the time. A part of this memory is the routes to the boundary of the first level, which two levels store by default: `routes_to_the_boundary` gives the choices that use less memory.
              - When to keep 1: a few searches, or a graph that changes often. Two levels also change nothing for `cached_shortest_path`, `distance_matrix`, `get_pareto_paths` and the hierarchies: they read the first level.
              - A graph gets its next level only when the first level keeps more nodes than `max_node_count_of_chain`. Otherwise the reduction has one level, and `create_reduction()` gives no warning. When the first level keeps about `max_node_count_of_chain` nodes, two levels make no search faster.
            - Default: 1
        - `max_node_count_of_chain`:
            - Type: int | None
            - What: The largest node count of a chain, a group of hidden nodes joined by edges. Each reduction rule keeps a node that would make a longer chain. A larger limit hides more nodes, so each search visits fewer nodes. It also makes `create_reduction()` take more time, because `create_reduction()` searches each chain once from each of its boundary nodes. `None` sets no limit. Two levels need a limit.
            - Default: 256
        - `routes_to_the_boundary`:
            - Type: str | list[str] | tuple[str, ...]
            - What: A search visits kept nodes only. So it needs the routes between a reduced node and the kept nodes around its chain: at a reduced origin, at a reduced destination, and for the reduced nodes of each contracted edge of its path. These routes are the routes to the boundary. The reduction either stores them, or a search finds them again when it needs them. A stored route takes memory and build time. A searched route takes time in each search. Give one value, which every level follows, or a list with one value for each level, in the order of the levels: `["searched", "stored"]` searches the routes of the first level and stores the routes of the next level.
              - `"stored"`: The reduction stores the routes of every reduced node, and a search reads them. These routes are most of the edges of a reduction. Choose it when the time of a search matters more than the memory.
              - `"searched"`: The reduction stores no such route. A search runs one small search inside a chain each time it needs one. With one level, the reduction then uses 2 to 10 times less memory, and its build takes 2 to 5 times less time. A search takes up to 10 % more time on a level that keeps 500 nodes or more for each node of its largest chain, and up to six times longer on a level that keeps about as many nodes as its largest chain. Choose it when the memory matters more than the time of a search.
              - `"auto"`: scgraph chooses for each level, when it builds the level. It follows one principle: a level stores its routes when its largest chain is large beside the search that a query runs. With one level, that search runs on the kept nodes of the level. So scgraph stores the routes when the level keeps fewer nodes than 140 times the node count of its largest chain. Otherwise it searches them. Example: a level keeps 2,448 nodes and its largest chain has 228 nodes. 140 x 228 = 31,920, and 2,448 is below it, so the routes are stored. A level that keeps 52,330 nodes with a largest chain of 256 nodes searches them. Only the kept nodes that have an edge are counted. With two levels, a search runs on the few nodes that the next level keeps. So the first level stores its routes, and the rule of one level chooses for the next level. In a list, `"auto"` is the rule of its level.
              - With two levels, this table gives the choices. It compares each value with the default, on a network of about 10,000 nodes and on a network of about 600,000 nodes.

                | `routes_to_the_boundary` | Memory of the reduction | Time of a search | Choose it when |
                |---|---|---|---|
                | `"auto"`, the default | The most | The shortest | The time of a search matters most |
                | `["searched", "stored"]` | 55 to 75 % | 1.2 to 1.9 times longer | The memory matters, and a search must stay fast |
                | `"searched"` | 30 to 40 % | 2 to 7 times longer | The memory matters most |
                | `["stored", "searched"]` | 65 to 70 % | 1.7 to 6 times longer | Rarely: on the larger network, `["searched", "stored"]` uses less memory and its searches are faster |

              - No value changes a length. The pure-Python build always stores the routes: `"searched"` at a level then gives a `UserWarning` and changes nothing.
              - On a level that searches its routes, the first read of `reduced_graph`, of `reduced_inverse_graph` or of their connections builds a second reduction with stored routes, and so does a hierarchy. The graph keeps this second reduction until `reset_cache()`, so it then uses more memory.
              - A search inside a chain needs weights that are not negative. With a negative weight, `"auto"` stores the routes, and `"searched"` raises a `ValueError` when the reduction is built.
            - Default: "auto"
        - `lazy`:
            - Type: bool
            - What: If True, record the settings and defer building the reduction until `prepare()` or the next search. If False, build it now.
            - Default: False

        Returns:

        - None

        Raises:

        - `TypeError`: `iterations` or `level_count` is not an integer, `reduction_rule` is not a string, `routes_to_the_boundary` is not a string or a list or a tuple of strings, `max_node_count_of_chain` is not an integer or None, or `lazy` is not a bool
        - `ValueError`: `iterations` is below -1, `reduction_rule` is not one of the reduction rules, `level_count` is not 1 or 2, `max_node_count_of_chain` is below 1, or it is None with two levels, `routes_to_the_boundary` has a value that is not one of the three, or a count of values that is not `level_count`. A weight is negative with `"searched"` (when `lazy=False`). With the C++ extension, `SCGRAPH_MAX_THREADS` is not a whole number of 1 or more
        - `NegativeCycleError`: A search of `create_reduction()` met a cycle of negative length (when `lazy=False`)
        """
        # Check the arguments before any change of the graph.
        new_settings = read_reduction_settings(
            iterations,
            reduction_rule,
            level_count,
            max_node_count_of_chain,
            routes_to_the_boundary,
            lazy,
        )
        if (
            RoutesToTheBoundary.SEARCHED
            in new_settings.routes_to_the_boundary_of_each_level
        ):
            warnings.warn(
                SEARCHED_ROUTES_ARE_STORED_IN_PURE_PYTHON, stacklevel=2
            )
        if new_settings.iterations == 0:
            self.remove_reduction()
            return
        if self._reduction_settings != new_settings:
            self._reduction_settings = new_settings
            self.reset_cache()
        if not lazy:
            self._ensure_reduction()

    def remove_reduction(self) -> None:
        """
        Function:

        - Disable the reduction of this graph and clear its reduced data.
        - Later searches run on the original graph until `create_reduction()` is called again.
        - Cached trees and hierarchies built on the removed reduction are cleared; saved hierarchy settings stay intact.
        """
        had_reduction = self._reduction is not None
        self._reduction_settings = None
        if had_reduction:
            self.reset_cache()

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
        - Release 5.0 removes this method. Call `create_reduction()` to reduce a graph, or `remove_reduction()` in place of `reduce(iterations=0)`.
        """
        replacement = (
            "Call `remove_reduction()` instead. Release 5.0 removes `reduce`."
            if iterations == 0
            else "Call `create_reduction()` instead. Release 5.0 removes `reduce`."
        )
        warn_deprecated("`Graph.reduce`", instead=replacement)
        self.create_reduction(
            iterations,
            reduction_rule=reduction_rule,
            max_node_count_of_chain=max_node_count_of_chain,
            lazy=lazy,
        )

    @_without_gc
    def _add_next_level(
        self,
        iterations: int,
        max_node_count_of_chain: int,
        routes_to_the_boundary: str,
    ) -> None:
        """
        Add the next level of a reduction with `level_count=2`. Do nothing
        when one chain can contain every kept node of the graph: the section
        THE NEXT LEVEL of this module gives the reason. `create_reduction()`
        and `GeoGraph` call this method.

        An error leaves the graph not reduced, as an error of the first level
        does.

        Args:
            iterations: The largest count of passes of each stage.
            max_node_count_of_chain: The largest node count of a chain of the
                next level.
            routes_to_the_boundary: The setting of the next level. Only the C++
                build reads it.

        Raises:
            NegativeCycleError: A search of the reduction of the next level met
                a cycle of negative length.
        """
        if self._reduction is None or not should_add_next_level(
            self._reduction.kept_node_count, max_node_count_of_chain
        ):
            return
        self._add_next_level_marked_by(
            lambda next_level_graph: mark_reduced_nodes(
                next_level_graph.graph,
                next_level_graph.inverse_graph,
                iterations,
                max_node_count_of_chain,
                NEXT_LEVEL_TESTS,
            ),
            routes_to_the_boundary,
        )

    def _add_next_level_from_marks(
        self,
        node_is_reduced: bytes,
        routes_to_the_boundary: str,
    ) -> None:
        """
        Add a next level from marks, and run no test. The tests of a next level
        read the edges and not the weights. So the marks of one graph fit
        every graph with the same kept nodes and the same edges between them.
        `GeoGraph` calls this method for the graph of each metric.

        Args:
            node_is_reduced: The marks of the next level, one for each node of
                the graph: 1 for a node that the next level reduces.
            routes_to_the_boundary: The setting of the next level. Only the C++
                build reads it.

        Raises:
            ValueError: `node_is_reduced` does not have one mark per node.
            NegativeCycleError: A search of the reduction of the next level met
                a cycle of negative length.
        """
        if len(node_is_reduced) != len(self._graph):
            raise ValueError("expected one mark per node")
        if self._reduction is None:
            return
        self._add_next_level_marked_by(
            lambda next_level_graph: node_is_reduced, routes_to_the_boundary
        )

    def _get_next_level_marks(self) -> bytes | None:
        """Return the marks of the next level as bytes (one byte per node, 1
        for a node that the next level reduces), or None when this graph has no
        next level."""
        next_level_graph = self._next_level_graph
        if next_level_graph is None or next_level_graph._reduction is None:
            return None
        return bytes(next_level_graph._reduction.node_is_reduced)

    @property
    def _next_level_kept_node_count(self) -> int | None:
        """The count of the nodes that both levels keep, or None when this
        graph has no next level."""
        next_level_graph = self._next_level_graph
        if (
            self._reduction is None
            or next_level_graph is None
            or next_level_graph._reduction is None
        ):
            return None
        # The graph of the next level has a row for every node of this graph.
        # No test marks a node without an edge, so its reduction counts the
        # reduced nodes of the first level as kept nodes.
        return next_level_graph._reduction.kept_node_count - (
            self._reduction.node_count - self._reduction.kept_node_count
        )

    @_without_gc
    def _add_next_level_marked_by(
        self,
        mark_nodes: Callable,
        routes_to_the_boundary: str,
    ) -> None:
        # Build the graph of the next level, and keep it in `_next_level_graph`.
        # `mark_nodes(next_level_graph)` returns the marks of the next level, and
        # the graph of the next level reads the reduction of these marks.
        # `scgraph.graph` imports this module, so this module imports
        # `scgraph.graph` only when the method runs.
        import scgraph.graph

        try:
            # The graph of the next level shares the outgoing edges of each
            # kept node with `reduced_graph`, and one empty dict for every
            # reduced node of the first level. Nothing edits this graph, so
            # nothing is copied.
            no_outgoing_edges = {}
            next_level_graph = scgraph.graph.Graph(
                [
                    no_outgoing_edges if node_is_reduced else edges_of_node
                    for node_is_reduced, edges_of_node in zip(
                        self.is_reduced, self.reduced_graph
                    )
                ]
            )
            next_level_graph._reduce_with(
                next_level_graph._build_reduction_from_marks(
                    mark_nodes(next_level_graph), routes_to_the_boundary, False
                ),
                0,
            )
        except Exception:
            self.reset_cache()
            raise
        self._next_level_graph = next_level_graph

    @_without_gc
    def _build_reduction_from_marks(
        self,
        node_is_reduced: bytes | list[bool],
        routes_to_the_boundary: str,
        is_first_of_two_levels: bool,
    ) -> GraphReduction:
        """
        Return the reduction of the graph, with its weights as the one metric,
        from the marks of a reduction rule: one mark for each node, true for a
        node to reduce. The kernel reads the dictionaries of the graph in
        place. The graph does not read the reduction. `GeoGraph` calls this
        method.

        The C++ kernel chooses with `routes_to_the_boundary` and
        `is_first_of_two_levels` whether the reduction has routes to the
        boundary. The pure-Python kernel builds the routes to the boundary of
        every reduced node, because its searches read them.
        """
        self._ensure_inverse_graph()
        return build_graph_reduction_from_rows(
            [row.items() for row in self._graph],
            [row.items() for row in self._inverse_graph],
            node_is_reduced,
            1,
        )

    @_without_gc
    def _mark_reduced_nodes(
        self,
        iterations: int,
        reduction_rule: str,
        max_node_count_of_chain: int | None = DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
    ) -> bytes:
        """
        Return the marks of the reduction rule `reduction_rule`, one byte for
        each node: 1 for a node to reduce. The graph builds no reduction:
        `GeoGraph` builds one from the marks. The arguments are settings of
        `create_reduction()` that `read_reduction_settings` accepted.
        """
        rule = REDUCTION_RULES[reduction_rule]
        self._ensure_inverse_graph()
        return bytes(
            mark_reduced_nodes(
                self._graph,
                self._inverse_graph,
                iterations,
                max_node_count_of_chain,
                rule.first_level_tests,
            )
        )

    def wrap_heuristic(
        self,
        heuristic_fn: Callable[["CHGraph", int], int | float] | None = None,
    ) -> Callable[["CHGraph", int], int | float] | None:
        """
        Function:

        - Wrap a CH/TNR heuristic function to contract reduced nodes before non-reduced nodes.
        """
        if not getattr(self, "is_reduced", None):
            return heuristic_fn
        is_reduced = self.is_reduced
        return lambda ch, n: (0 if is_reduced[n] else 1000000) + (
            ch.default_heuristic(n)
            if heuristic_fn is None
            else heuristic_fn(ch, n)
        )

    def _limit_transit_nodes(self, num_transit_nodes: int) -> int:
        """Return the number of transit nodes of the TNR graph of this graph:
        `num_transit_nodes`, or at most the number of nodes left after
        `reduce()`. Same rule as GraphReducer::create_tnr_graph (C++)."""
        is_reduced = getattr(self, "is_reduced", None)
        if is_reduced is None:
            return num_transit_nodes
        # Transit nodes are the last contracted, and reduced nodes are
        # contracted first: no more transit nodes than nodes left
        return min(num_transit_nodes, max(1, is_reduced.count(False)))

    def run_with_reduced(
        self,
        func: Callable,
        *args,
        is_bidirectional: bool = False,
        uses_caller_graph: bool = False,
        **kwargs,
    ) -> object:
        """
        Function:

        - Run a graph routing function on the reduced graph.
        - Same-chain queries route directly on the unreduced graph.
        - Other algorithms: reduced destinations are replaced by their boundary entry nodes (reduced_inverse_graph); for bidirectional algorithms, reduced origins are also replaced by the boundary nodes they reach (reduced_graph).
        - With a next level, reduced origins are also replaced, and the search runs on the reduced graph of the next level, unless `uses_caller_graph` is True.

        Required Arguments:

        - `func`
            - Type: function
            - What: The routing algorithm function to execute

        Returns:

        - The return value of the wrapped routing algorithm (typically a dict with 'path' and 'length')
        """
        origin_id = kwargs.get("origin_id")
        if origin_id is None and len(args) > 0:
            origin_id = args[0]

        destination_id = kwargs.get("destination_id")
        if destination_id is None and len(args) > 1:
            destination_id = args[1]

        # The steps below read `is_reduced` at each origin and destination node.
        # The search checks its arguments only later, so this method checks
        # them first. A user algorithm may take no origin or no destination.
        is_reduced = self.is_reduced
        if origin_id is not None:
            check_node_input(origin_id, len(is_reduced), "Origin")
        if destination_id is not None:
            check_node_input(destination_id, len(is_reduced), "Destination")

        # 1. Same-chain check: solve on unreduced graph with dijkstra
        if destination_id is not None and self.is_same_chain(
            origin_id, destination_id
        ):
            length_only = kwargs.get("length_only", False)
            if len(args) > 2:  # length_only may also be passed by position
                length_only = (
                    inspect.signature(func)
                    .bind(self, *args, **kwargs)
                    .arguments.get("length_only", length_only)
                )
            # A decorated algorithm may get a C++ Graph as `self`: call this
            # method from its class.
            return GraphReducer._dijkstra_on_same_chain(
                self, origin_id, destination_id, length_only
            )

        dest_dict = (
            None
            if destination_id is None
            else normalize_node_input(destination_id)
        )

        # Bidirectional searches must start and end on non-reduced nodes: only
        # there is reduced_inverse_graph exactly the reverse of reduced_graph.
        # Their reduced origins are replaced by the boundary nodes they reach
        # (rows of reduced_graph); reduced destinations are replaced by their
        # boundary entry nodes for every search (step 3). One-sided searches
        # keep a reduced origin: they only read reduced_graph. A search on the
        # next level also replaces a reduced origin, because the graph of the
        # next level has no row for a reduced node of this level.
        next_level_graph = (
            None
            if uses_caller_graph
            else getattr(self, "_next_level_graph", None)
        )
        origin_dict = (
            None if origin_id is None else normalize_node_input(origin_id)
        )
        origin_map = {}
        if (
            (is_bidirectional or next_level_graph is not None)
            and origin_dict is not None
            and any(is_reduced[oid] for oid in origin_dict)
        ):
            effective_origin_dict, origin_map = _replace_reduced_nodes(
                origin_dict, is_reduced, self.reduced_graph
            )
            args = list(args)
            if "origin_id" in kwargs or not args:
                kwargs = dict(kwargs)
                kwargs["origin_id"] = effective_origin_dict
            else:
                args[0] = effective_origin_dict

        def search(*search_args, **search_kwargs):
            # A search visits kept nodes only, so with a next level it runs on
            # the reduced graph of the next level. Its path holds the node ids
            # of this graph.
            if next_level_graph is None:
                return func(self, *search_args, **search_kwargs)
            return GraphReducer.run_with_reduced(
                next_level_graph,
                func,
                *search_args,
                is_bidirectional=is_bidirectional,
                **search_kwargs,
            )

        def restore_origin(path):
            if (
                path
                and path[0] in origin_map
                and origin_map[path[0]] != path[0]
            ):
                return [origin_map[path[0]]] + path
            return path

        # 2. Unreduced destinations (or None)
        if dest_dict is None or all(
            not is_reduced[did] for did in dest_dict.keys()
        ):
            res = search(*args, **kwargs)
            if isinstance(res, dict) and "path" in res:
                res["path"] = self.expand_path(restore_origin(res["path"]))
            return res

        # 3. Reduced destination(s), replaced by their boundary entry nodes
        effective_dest_dict, destination_map = _replace_reduced_nodes(
            dest_dict, is_reduced, self.reduced_inverse_graph
        )

        call_kwargs = dict(kwargs)
        call_args = list(args)
        if "destination_id" in call_kwargs:
            call_kwargs["destination_id"] = effective_dest_dict
        elif len(call_args) > 1:
            call_args[1] = effective_dest_dict
        else:
            call_kwargs["destination_id"] = effective_dest_dict

        res = search(*call_args, **call_kwargs)
        if not isinstance(res, dict):
            return res

        if "path" in res and res["path"]:
            expanded_path = self.expand_path(restore_origin(res["path"]))
            reached_boundary = expanded_path[-1]
            destination = destination_map.get(
                reached_boundary, reached_boundary
            )
            if destination != reached_boundary:
                # The hidden nodes of the reduced edge from the reached
                # boundary node to the reduced destination
                expanded_path += self.expand_path(
                    [reached_boundary, destination]
                )[1:]
            res["path"] = expanded_path

        return res

    def _dijkstra_on_same_chain(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        length_only: bool,
    ) -> dict:
        """Route between nodes of one chain on the unreduced graph. The reduced
        graph has no route inside a chain. `contraction_hierarchy`, `tnr` and
        `run_with_reduced` call this method."""
        res = GraphReducer.dijkstra_on_graph(
            self.graph, origin_id, destination_id
        )
        if length_only:
            res["path"] = []
        return res

    @staticmethod
    def dijkstra_on_graph(
        graph: list[dict[int, int | float]],
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
    ) -> dict:
        """
        Function:

        - Internal Dijkstra solver on a specified graph dictionary list (used for same-chain routing on unreduced graph).
        """
        origin_dict = (
            {origin_id: 0.0}
            if isinstance(origin_id, int)
            else (
                {oid: 0.0 for oid in origin_id}
                if isinstance(origin_id, (set, list))
                else origin_id
            )
        )
        dest_dict = (
            {destination_id: 0.0}
            if isinstance(destination_id, int)
            else (
                {did: 0.0 for did in destination_id}
                if isinstance(destination_id, (set, list))
                else destination_id
            )
        )

        distance_matrix = [float("inf")] * len(graph)
        predecessor = [-1] * len(graph)
        open_leaves = []

        for oid, odist in origin_dict.items():
            distance_matrix[oid] = odist
            heappush(open_leaves, (odist, oid))

        best_dist = float("inf")
        best_dest_node = -1
        for did, ddist in dest_dict.items():
            if did in origin_dict:
                cand = origin_dict[did] + ddist
                if cand < best_dist:
                    best_dist = cand
                    best_dest_node = did

        node_scans = 0
        while open_leaves:
            current_distance, current_id = heappop(open_leaves)
            if current_distance >= best_dist:
                break
            if current_distance == distance_matrix[current_id]:
                if current_id in dest_dict:
                    cand = current_distance + dest_dict[current_id]
                    if cand < best_dist:
                        best_dist = cand
                        best_dest_node = current_id
                node_scans += 1
                for (
                    connected_id,
                    connected_distance,
                ) in graph[current_id].items():
                    possible_distance = current_distance + connected_distance
                    if possible_distance < distance_matrix[connected_id]:
                        distance_matrix[connected_id] = possible_distance
                        predecessor[connected_id] = current_id
                        if connected_id in dest_dict:
                            cand = possible_distance + dest_dict[connected_id]
                            if cand < best_dist:
                                best_dist = cand
                                best_dest_node = connected_id
                        if possible_distance < best_dist:
                            heappush(
                                open_leaves, (possible_distance, connected_id)
                            )
        _last_search_in_thread.node_scans = node_scans
        if best_dest_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)

        path = []
        curr = best_dest_node
        while curr != -1:
            path.append(curr)
            curr = predecessor[curr]
        path.reverse()

        return {
            "path": path,
            "length": best_dist,
        }

    def expand_path(self, path: list[int]) -> list[int]:
        """
        Function:

        - Expand a path of reduced graph nodes to restore the hidden nodes between two kept nodes.

        Required Arguments:

        - `path`
            - Type: list[int]
            - What: The path in the reduced graph

        Returns:

        - The fully expanded path matching the original graph
        """
        if getattr(self, "reduced_graph", None) is None:
            return path
        new_path = []
        append = new_path.append
        extend = new_path.extend
        for i in range(len(path) - 1):
            u = path[i]
            v = path[i + 1]
            append(u)
            expanded = False
            hidden_ids = self._find_hidden_nodes(u, v, False)
            if hidden_ids:
                extend(hidden_ids)
                expanded = True
            if not expanded:
                hidden_ids = self._find_hidden_nodes(v, u, True)
                if hidden_ids:
                    extend(hidden_ids)
        if path:
            append(path[-1])
        return new_path

    def is_same_chain(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float] | None,
    ) -> bool:
        """
        Function:

        - Check whether any origin node and any destination node belong to the same reduced chain.

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s)
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float] | None
            - What: The id(s) of the destination node(s)

        Returns:

        - True if both origin and destination are reduced nodes and share the same chain_id, False otherwise. A node id that is not in the graph is in no chain.

        Raises:

        - `TypeError`: An origin or a destination is not an int, a set or a dict
        """
        reduced_node_chain_ids = getattr(self, "reduced_node_chain_ids", None)
        if reduced_node_chain_ids is None or destination_id is None:
            return False
        node_count = len(reduced_node_chain_ids)
        origin_chain_ids = {
            reduced_node_chain_ids[node_id]
            for node_id in normalize_node_input(origin_id)
            if 0 <= node_id < node_count
        } - {None}
        return any(
            0 <= node_id < node_count
            and reduced_node_chain_ids[node_id] in origin_chain_ids
            for node_id in normalize_node_input(destination_id)
        )
