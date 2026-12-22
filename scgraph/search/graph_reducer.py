"""Graph reduction: hide some nodes of a graph and search what is left.

WHAT IT ANSWERS

`create_reduction()` builds a smaller graph whose shortest routes have the same weights. A reduction rule
marks the nodes to hide. Each reduction rule gives one or more tests of one node.
`scgraph/search/reduction_rules.py` holds the tests:

| `reduction_rule` | Its test | The nodes that it marks |
|---|---|---|
| `"star_mesh"`, the default | `has_no_more_missing_edges_than_edges` | A node whose hiding adds no more edges than it removes. An edge that already joins two of its neighbors is not a new edge |
| `"star_triangle"` | `has_no_more_new_edges_than_edges` | A node whose neighbors can be joined by no more edges than the node has |
| `"pass_through"` | `is_pass_through_node` | A node that offers no choice: a shortest route that enters it has one way to leave it |

`scgraph/search/node_marking.py` runs the passes that mark the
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
of node a in the first one stands for one route from a to a kept node b. The inner
nodes of this route are all reduced, and they are the hidden nodes of the edge. An
edge of the row of node b in the second one stands for such a route from a kept node
a to b. An edge has one weight for each metric
of the reduction. The reduction of `create_reduction()` has one metric, and this
metric holds the weights of the graph.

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
stands for the rest of the route. A reduction of one metric has no such array. In it,
the next edge is the edge of that row to the same kept node. A binary search finds
this edge, because a row is sorted by its kept nodes.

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

A query uses the routes to the boundary of two nodes at most, its origin and its
destination. But these routes are most of the edges of a reduction. So the C++ extension
can omit them. The setting `routes_to_the_boundary` of `create_reduction()` chooses for
each level, and the docstring of `create_reduction()` gives the rule of `"auto"`. A query
on a level without these routes finds them with a search in the chain. Its results have
the same weights. `reduced_graph` and `reduced_inverse_graph` always give the routes. On
a level without them, the C++ extension finds the routes of a reduced node at the read of
its row. A hierarchy builds on the kept graph of the level chosen by the rule in the
docstring of `create_reduction()`. It needs no stored routes, except on a reduction that
keeps no node. A first read of `reduced_graph_connections` or
`reduced_inverse_graph_connections` builds a reduction with stored routes. The graph
keeps it until `reset_cache()`, so it then uses more memory. The pure-Python version
always stores the routes. `scgraph/cpp/src/graph_reduction.hpp` explains a reduction
without them.

HOW A RUN GOES

1. The reduction rule marks the nodes, in passes. With `iterations=-1`, the default,
   the passes go on until one marks no new node. The passes run in two stages, and
   `iterations=1` runs one pass of each stage
   (`scgraph/cpp/src/node_marking.hpp`). The
   reduction rule keeps a node whose mark would make a chain of more than
   `max_node_count_of_chain` nodes (`scgraph/search/node_counts_of_chains.py`).
2. The kernel builds the reduction: it numbers the chains, then runs one search from
   each kept node on the reversed edges for the first reduced graph, and one on the
   edges for the second. A search goes through reduced nodes and stops at kept nodes.
3. The graph reads the reduction (`_reduce_with`).

`run_with_reduced` handles four cases.
- An origin node and a destination node are in the same chain. The pure-Python build
  runs `dijkstra_on_graph` on the original graph, whatever the algorithm asked. The C++
  build runs the asked algorithm on the original graph. It runs Dijkstra for a
  hierarchy (`contraction_hierarchy`, `tnr`) and for a cached tree.
- The origin is reduced. A custom one-directional search starts at it and reads its row
  of `reduced_graph`. A bidirectional search or a built-in search on the kept graph
  starts instead from the boundary nodes in this row, with their distances as start
  distances.
- The destination is reduced. It is replaced by the boundary nodes of its row of
  `reduced_inverse_graph`, with their distances as exit distances.
- Both ends are kept. The search runs on the reduced graph or on the kept graph.
`contraction_hierarchy` and `tnr` route a pair of one chain with `dijkstra_on_graph`.
They send the other pairs through `run_with_reduced`, which searches their hierarchy.
`expand_path` then puts the hidden nodes back between each pair of nodes of the path.
When the destination is reduced, the nodes from the last boundary node to the
destination are added.

Example: `dijkstra(origin_id=4, destination_id=1)` reads `reduced_graph[4]` and finds
the path `[4, 1]`, a route of weight 7. The nearest hidden node of the edge from 4 to 1
is 5, so the result is `[4, 5, 1]`. From node 2 to node 5, the destination becomes
`{0: 5, 1: 4}`. The search reaches node 1 at 6, for a total of 10, and the result is
`[2, 1, 5]`.

WHY THE RESULT IS RIGHT

A route between two kept nodes splits at its kept nodes into pieces whose inner nodes
are reduced. For the metric of the graph, the reduced graph holds a shortest such piece
between each pair of nodes. So a search on it finds the smallest weight. One search of
the kernel gives an edge its weight and its hidden nodes together, so the expanded path
describes a route of this weight. A start or an end inside a chain adds the exact weight
of a piece to a boundary node. Two nodes of one chain may be joined by a route that
never leaves the chain, so this case searches the original graph. Example: the edge from 0 to 1 has the
weight 9 = 4 + 3 + 2 of the route 0, 4, 5, 1, added from node 1.

A search by one metric can read a reduction of several metrics. The reason is that no
other piece dominates the shortest piece of a metric. So the kernel keeps this piece, or
a piece with the same weight in this metric.

HIGHER LEVELS (THE SECOND LEVEL AND ABOVE)

What it answers. On a large network, a reduction rule keeps the nodes of the dense
areas, and a search still visits many nodes. With `level_count` from 2 to 16, or
`level_count="auto"`, `create_reduction()` first reduces the graph with its reduction
rule. This reduction is the first level. Each higher level builds a graph from the kept
nodes of the level below it, with the reduced edges between them. `create_reduction()`
then reduces this graph: most of these kept nodes go into chains of
`max_node_count_of_chain` nodes or fewer. A search descends through the levels and visits
only the nodes that the highest reached level keeps. The tests of every higher level do
not depend on the reduction rule of the first level.

The tests of a higher level accept more new edges than the star-mesh test. A node passes
`has_no_more_extra_edges_than` when its missing edges are not more than its own edges
plus a bound. The passes run this test with the bound 1, then 2, then 4, up to 1,024.
They then run `has_neighbor`, which every node with a neighbor passes. So the nodes that
add the fewest edges are reduced first, and only the chain limit ends the marks.
`scgraph/cpp/src/reduction_rules.hpp` explains these bounds and when automatic levels stop.

How the data is stored. The graph of the second level is a `Graph`, kept in
`_second_level_graph`. It holds only the K kept nodes of the first level, with the ids 0
to K-1. Its node k is the node `_kept_node_ids[k]` of the first level, and
`_node_to_kept_id` gives the id at the second level of a kept node. This graph reads its
own reduction, as any graph does after `create_reduction()`. The attributes of release
3.6, such as `reduced_graph` and `is_reduced`, describe the first level. The pure-Python
build also copies the edges between the kept nodes of each level into `_kept_graph`, a
list of K rows, and its built-in searches read this copy. A bidirectional search adds a
third copy, the inverse of `_kept_graph`. The C++ `Graph` builds the list `_kept_graph`
at each read, for `bmssp`, which searches with bmsspy in both builds.

A graph gets a second level when it has more kept nodes than one chain can contain. With
the default limit, it has more than 256 kept nodes. When one chain can contain all the
kept nodes, the second level reduces them all. Every query then has its two ends in one
chain of the second level, and no search reads the reduced graph of the second level.
Without a chain limit, one chain can always contain them all. So two levels need a chain
limit, and `level_count=2` with `max_node_count_of_chain=None` raises a ValueError. With
`level_count=3` or more, the graph of the second level gets its own second level by the
same rule, and so on. The docstring of `create_reduction()` gives the rule of each
`"auto"` value, and of `level_count="auto"`.

Example: a grid has 4 rows of 4 nodes, with the ids 0 to 3 in the first row and 12 to 15
in the last. An edge of weight 1 joins each node to each of its neighbors, both ways.
`create_reduction(level_count=2, max_node_count_of_chain=2)` keeps 8 nodes at the
first level: 2, 4, 5, 7, 9, 10, 13 and 15. One chain of 2 nodes cannot contain them, so
the grid gets a second level. Its graph numbers these 8 nodes from 0 to 7, in this order.
This example gives the ids of the grid: the row of node 4 is `{2: 3, 5: 1, 9: 2, 13: 3}`,
and node 0 has no row. At the second level, node 2
has 4 missing edges for 8 edges of its own, so it is marked first (chain 0). Node 4
joins chain 0, which reaches the chain limit of 2 nodes. Node 15 starts chain 1. Every
other kept node (5, 7, 9, 10 and 13) touches chain 0, so the chain limit keeps all five.

How a run goes. `run_with_reduced` replaces a reduced origin and a reduced destination
by the kept nodes of their rows, with their distances. It gives these nodes their ids at
the second level, and calls itself on the graph of the second level, with the same
algorithm. This call handles the same four cases on the reduction of the second level,
and it goes down to the next level in the same way. Each level then gives the path the
ids of the level below, and expands it with its own hidden nodes. The algorithm gets the
graph of the deepest level as its argument `self`. `contraction_hierarchy` and `tnr` stop
at the level of their hierarchy: the deepest level that keeps 32 nodes or more.

Example: `dijkstra(0, 15)` on the grid. Node 0 is reduced at the first level, so the
origin becomes its row `{2: 2, 4: 1, 5: 2}`. Node 15 is kept at the first level and
reduced at the second level, where it becomes `{7: 2, 10: 2, 13: 2}`. The graph of the
second level returns the path `[4, 13, 15]`. The first level adds node 0, the hidden nodes
8 and 12 of the edge from 4 to 13, and the hidden node 14 of the edge from 13 to 15. The
result is `[0, 4, 8, 12, 13, 14, 15]`.

Why the result is right. Between two kept nodes of the first level, the graph of the
second level gives the weights of the shortest routes of the graph. The section WHY THE RESULT IS RIGHT
shows it.
The second level is a reduction of this graph, so the same reasons hold once more. The
kernel also removes the beaten edges of the second level, and keeps the weight of every shortest route
(`scgraph/cpp/src/graph_reduction.hpp`, BEATEN EDGES). The distances of the replaced
origin and destination are the exact weights of the routes to the boundary. Example: the path `[4, 13, 15]` has the weight 3 + 2 = 5 in the graph of
the second level. With the distance 1 from node 0 to node 4, the result has the weight 6,
the smallest weight from node 0 to node 15 in the grid.
"""

import gc
import inspect
import operator
import warnings
from collections.abc import Callable
from functools import wraps
from heapq import heappop, heappush
from itertools import islice
from operator import sub
from typing import TYPE_CHECKING

from scgraph.infrastructure.build_lock import run_under_build_lock
from scgraph.search.errors import NOT_CONNECTED_MESSAGE, PathNotFoundError
from scgraph.search.graph_utils import (
    SEARCHED_ROUTES_ARE_STORED_IN_PURE_PYTHON,
    ReductionSettings,
    check_node_id,
    check_node_input,
    normalize_node_input,
    read_reduction_settings,
    _active_kept_search,
    _get_level_name,
    _last_search_in_thread,
)
from scgraph.search.graph_reduction import (
    GraphReduction,
    RoutesToTheBoundary,
    build_graph_reduction_from_rows,
    find_reduced_edge,
    list_hidden_nodes,
)
from scgraph.search.node_counts_of_chains import (
    DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
)
from scgraph.search.node_marking import mark_reduced_nodes
from scgraph.search.reduction_rules import (
    MAX_LEVEL_COUNT,
    MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL,
    SECOND_LEVEL_TESTS,
    REDUCTION_RULES,
    should_add_auto_level,
    should_add_second_level,
)

if TYPE_CHECKING:  # annotations only
    from scgraph.search.contraction_hierarchies import CHGraph

# The names that `algorithm(name=...)` put on `Graph`. A name in this set can be
# registered again; another name that `Graph` has is a built-in attribute.
_REGISTERED_ALGORITHM_NAMES: set[str] = set()


def algorithm(
    func: Callable | None = None,
    *,
    bidirectional: bool = False,
    name: str | None = None,
    uses_caller_graph: bool = False,
    _use_kept_graph: bool = False,
    _accepts_negative_weights: bool = False,
) -> Callable:
    """
    Function:

    - Decorator and registration helper for graph shortest path algorithms.
    - Transparently enables graph reduction support (same-chain handling, boundary entry solving, path expansion).
    - A decorated algorithm reads `self.search_graph`. It is the reduced graph after `create_reduction()`, and the original graph otherwise.
      A bidirectional algorithm also reads `self.search_inverse_graph`, the inverse of `self.search_graph`.
    - Can be used as a method decorator `@Graph.algorithm` or `@Graph.algorithm(bidirectional=True)`.
    - Can register external algorithms onto Graph via `@Graph.algorithm(name="custom_algo")`.
      A `name` that is a built-in attribute of `Graph`, such as `dijkstra`, raises a ValueError.
      A name registered again gets the new function, so a notebook cell can run twice.
    - Reads the origin and the destination from the parameters `origin_id` and `destination_id`, or from the first two positions. Other names skip the handling of the reduced graph.
    - After `create_reduction()` with two levels or more, a decorated algorithm can get another `Graph` as `self`: the graph of a higher level.
      This graph numbers its nodes from 0 to K-1, where K is the count of the nodes that the level below keeps.
      The decorator gives the origin and the destination in these ids, and returns the path in the node ids of the graph of the user.
    - An algorithm that reads data of the graph on which the user called it, such as a custom attribute, sets `uses_caller_graph=True`.
      It then always gets this graph as `self`, and searches the first level.
    - An algorithm that reads node ids from another argument sets `uses_caller_graph=True`. An example is a list of distances to the destination, indexed by node id.
    - An algorithm that needs extra state takes it as keyword arguments, or keeps it on a subclass of `Graph` and sets `uses_caller_graph=True`.
      The C++ `Graph` accepts no new attribute on an instance, and the graph of a higher level is a plain `Graph`.
    """

    def decorator(fn):
        signature = inspect.signature(fn)

        @wraps(fn)
        def wrapper(self, *args, **kwargs):
            ensure_reduction = getattr(self, "_ensure_reduction", None)
            if ensure_reduction is not None:
                ensure_reduction()
            # `_reduction` is None exactly when `reduced_graph` is None, and
            # its read builds no view of the C++ graph.
            if getattr(self, "_reduction", None) is None:
                return fn(self, *args, **kwargs)
            return GraphReducer.run_with_reduced(
                self,
                fn,
                *args,
                is_bidirectional=bidirectional,
                uses_caller_graph=uses_caller_graph,
                _use_kept_graph=_use_kept_graph,
                _accepts_negative_weights=_accepts_negative_weights,
                _signature_of_func=signature,
                **kwargs,
            )

        wrapper._is_graph_algorithm = True

        if name is not None:
            import scgraph.search.graph
            from scgraph.search import graph_backend

            # With the C++ extension, `graph_backend.Graph` is the C++ class, and the
            # pure-Python class stays in `scgraph.search.graph`: both get the method.
            graph_classes = {scgraph.search.graph.Graph, graph_backend.Graph}
            if name not in _REGISTERED_ALGORITHM_NAMES and any(
                hasattr(graph_class, name) for graph_class in graph_classes
            ):
                raise ValueError(
                    "name must not be the name of a built-in attribute of "
                    f"Graph, not {name!r}"
                )
            _REGISTERED_ALGORITHM_NAMES.add(name)
            for graph_class in graph_classes:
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
    is_reduced: bytes | memoryview,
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


def _map_node_input(
    node_input: int | set[int] | dict[int, int | float],
    node_to_kept_id: list[int],
) -> int | set[int] | dict[int, int | float]:
    # Remap an origin or destination from 0..N-1 to dense kept node ids 0..K-1.
    if isinstance(node_input, set):
        return {node_to_kept_id[operator.index(u)] for u in node_input}
    if isinstance(node_input, dict):
        return {
            node_to_kept_id[operator.index(u)]: d for u, d in node_input.items()
        }
    return node_to_kept_id[operator.index(node_input)]


def _get_or_build_to_orig_or_none(
    graph: object, kept_node_ids: list[int], parent_to_orig: list[int] | None
) -> list[int] | None:
    # Return the list that gives each kept node of `graph` its node id in the
    # graph of the user. Only the pure-Python A* reads this list. The C++ `Graph`
    # has no `_get_or_build_to_orig`, so a level above the first one gets None:
    # `bmssp` is the one search that runs on its kept graph from Python.
    if parent_to_orig is None:
        return kept_node_ids
    get_or_build_to_orig = getattr(graph, "_get_or_build_to_orig", None)
    return (
        None
        if get_or_build_to_orig is None
        else get_or_build_to_orig(parent_to_orig)
    )


def _replace_call_arg(
    args: list,
    kwargs: dict,
    name: str,
    position: int,
    value: object,
) -> None:
    if name in kwargs or len(args) <= position:
        kwargs[name] = value
    else:
        args[position] = value


def _without_gc(fn):
    # create_reduction() allocates one dict per node and per direction. The cyclic
    # garbage collector runs because of these allocations, finds nothing to collect,
    # and takes time on a large network. So the decorator pauses collection for the
    # call, then restores the previous state. The skipped collection runs at the next
    # allocation of the caller.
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


def build_reduction_level_statistics(graph: "GraphReducer") -> list[dict]:
    """
    Return the attribute `reduction_level_statistics` of a graph of either build.
    The C++ binding of `Graph` calls this function too, so the two builds give
    the same rows. The function builds no reduction.

    Args:
        graph: A pure-Python or a C++ `Graph`.

    Returns:
        One row for each level that the graph has built, in the order of the
        levels. `Graph.reduction_level_statistics` describes the rows.
    """
    reduction = graph._reduction
    if reduction is None:
        return []
    rows = [
        _describe_level(
            _get_level_name(0), reduction, reduction.kept_node_count
        )
    ]
    current = graph
    level_index = 1
    while True:
        next_level = getattr(current, "_second_level_graph", None)
        if next_level is None or next_level._reduction is None:
            break
        rows.append(
            _describe_level(
                _get_level_name(level_index),
                next_level._reduction,
                next_level._reduction.kept_node_count,
            )
        )
        current = next_level
        level_index += 1
    return rows


def _describe_level(
    name: str, reduction: GraphReduction, kept_node_count: int
) -> dict:
    # This function returns one row of `reduction_level_statistics`, from the
    # reduction of the level.
    form = (
        RoutesToTheBoundary.STORED
        if reduction.has_routes_to_the_boundary
        else RoutesToTheBoundary.SEARCHED
    )
    return {
        "name": name,
        "kept_node_count": kept_node_count,
        "stored_edge_count": len(reduction.edge_destination_node_ids)
        + len(reduction.inverse_edge_destination_node_ids),
        "routes_to_the_boundary": form.value,
    }


class GraphReducer:
    # Saved settings of `create_reduction`, kept across edits and `reset_cache()`.
    # None when no reduction is configured, or after `remove_reduction()`.
    _reduction_settings: ReductionSettings | None = None

    @property
    def reduction_level_statistics(self) -> list[dict]:
        """
        Function:

        - Gives one row for each level that the reduction of this graph has built, in the order of the levels.
        - The list is empty when no reduction is built, also after `create_reduction(lazy=True)`.
        - A read builds nothing.

        Returns:

        - A new list of rows. Each row is a dict with these keys:
            - `name`: `"first level"`, `"second level"`, `"third level"`, then `"4th level"` and so on
            - `kept_node_count`: the count of the nodes that the level keeps. For a higher level, it is the count of the nodes that this level and every level below it keep.
            - `stored_edge_count`: the count of edges that the level stores, in `reduced_graph` and in `reduced_inverse_graph` together
            - `routes_to_the_boundary`: `"stored"` when the level stores its routes to the boundary, `"searched"` when a search finds them. It shows the value that `"auto"` chose.
        """
        return build_reduction_level_statistics(self)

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
        self._second_level_graph = None
        self._kept_graph: list[dict[int, int | float]] | None = None
        self._kept_inverse_graph: list[dict[int, int | float]] | None = None
        self._kept_node_ids_list: list[int] | None = None
        self._node_to_kept_id_list: list[int] | None = None
        self._composed_parent_to_orig: list[int] | None = None
        self._composed_to_orig: list[int] | None = None

    def _ensure_kept_graph(self) -> None:
        """Build the dense 0..K-1 kept-node graph lazily from the reduction."""
        if self._kept_graph is not None or self._reduction is None:
            return
        is_reduced = self._reduction.node_is_reduced
        n = len(is_reduced)
        kept_node_ids = [u for u in range(n) if not is_reduced[u]]
        node_to_kept_id = [-1] * n
        for kept_id, orig_id in enumerate(kept_node_ids):
            node_to_kept_id[orig_id] = kept_id
        reduced_graph = self.reduced_graph
        assert reduced_graph is not None
        kept_graph: list[dict[int, int | float]] = [
            {
                node_to_kept_id[v]: w
                for v, w in reduced_graph[u].items()
                if node_to_kept_id[v] >= 0
            }
            for u in kept_node_ids
        ]
        self._kept_node_ids_list = kept_node_ids
        self._node_to_kept_id_list = node_to_kept_id
        self._kept_inverse_graph = None
        # The last line, because the test above reads this attribute: Ctrl+C or
        # another thread can come between two lines.
        self._kept_graph = kept_graph

    def _ensure_kept_inverse_graph(self) -> None:
        """Build the reverse of `_kept_graph` lazily on first bidirectional use."""
        if self._kept_inverse_graph is not None:
            return
        self._ensure_kept_graph()
        assert self._kept_graph is not None
        kept_inverse_graph: list[dict[int, int | float]] = [
            {} for _ in range(len(self._kept_graph))
        ]
        for u, row in enumerate(self._kept_graph):
            for v, w in row.items():
                kept_inverse_graph[v][u] = w
        self._kept_inverse_graph = kept_inverse_graph

    @property
    def _kept_node_ids(self) -> list[int]:
        self._ensure_kept_graph()
        return self._kept_node_ids_list or []

    @property
    def _node_to_kept_id(self) -> list[int]:
        self._ensure_kept_graph()
        return self._node_to_kept_id_list or []

    def _get_or_build_to_orig(self, parent_to_orig: list[int]) -> list[int]:
        if self._composed_parent_to_orig is not parent_to_orig:
            self._composed_to_orig = [
                parent_to_orig[u] for u in self._kept_node_ids
            ]
            self._composed_parent_to_orig = parent_to_orig
        assert self._composed_to_orig is not None
        return self._composed_to_orig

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
    # build of the reduction. scgraph itself reads the arrays of the reduction.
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
        a reduction that `create_reduction()` builds. `GeoGraph` calls this
        method.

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
        reduced_graph = _build_row_dictionaries(*self._reduced_edge_arrays[:3])
        self.reduced_inverse_graph = _build_row_dictionaries(
            *self._reduced_inverse_edge_arrays[:3]
        )
        # A search reads the reduction when these two attributes are set. They
        # come last, so that Ctrl+C leaves no reduction without its rows.
        self.reduced_graph = reduced_graph
        self._reduction = reduction

    @run_under_build_lock
    @_without_gc
    def _ensure_reduction(self) -> None:
        """Build the configured reduction if it is missing.

        A search or `prepare()` calls this method. If the build fails, the
        graph forgets its reduction settings and stays unreduced. If Ctrl+C
        stops the build, the graph keeps its settings, and the next search
        builds the reduction. A second thread waits for the end of the build.
        """
        if self._reduction is not None or self._reduction_settings is None:
            return
        settings = self._reduction_settings
        limits = (
            settings.max_edge_count_of_node_to_remove_beaten_edges_of_each_level
        )
        chain_limits = settings.max_node_count_of_chain_of_each_level
        try:
            node_is_reduced = self._mark_reduced_nodes(
                settings.iterations,
                settings.reduction_rule,
                chain_limits[0],
            )
            self._reduce_with(
                self._build_reduction_from_marks(
                    node_is_reduced,
                    settings.routes_to_the_boundary_of_each_level[0],
                    False,
                    limits[0],
                ),
                0,
            )
            # `settings.level_count` is -1 for `level_count="auto"`.
            auto_levels = settings.level_count == -1
            max_levels = (
                MAX_LEVEL_COUNT if auto_levels else settings.level_count
            )
            min_pct = MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL if auto_levels else 0
            current = self
            for level_idx in range(1, max_levels):
                slot = 1 if auto_levels else level_idx
                chain_limit = chain_limits[slot]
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
                    settings.routes_to_the_boundary_of_each_level[slot],
                    limits[slot],
                    min_reduction_percent=min_pct,
                )
                if current._second_level_graph is None:
                    break
                current = current._second_level_graph
        except BaseException as error:
            if isinstance(error, Exception):
                self._reduction_settings = None
            self.reset_cache()
            raise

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

        - Configure a reduction of this graph, and build it unless `lazy` is True.
        - The reduction rule marks the reduced nodes. A search visits the kept nodes, which are the other nodes.
        - A chain is a group of reduced nodes joined by edges. A contracted edge stands for the shortest route between two kept nodes through a chain.
        - A level is one reduction. Each level after the first reduces the graph of the kept nodes of the level below.
        - The graph keeps the settings across edits and `reset_cache()`, and builds the reduction again at the next search or `prepare()`. `remove_reduction()` removes the settings.
        - `reduced_graph`, `reduced_inverse_graph`, their connections, `reduced_node_chain_ids` and `is_reduced` describe the first level. `reduction_level_statistics` describes each level.
        - Every setting gives the same route weights. With another value of a setting, a search can return another route of the same weight.
        - `bellman_ford` and `dijkstra_negative` accept a negative weight. In pure Python, a reduction with two levels or more does not accept it: a search can then raise a `ValueError` or return a wrong weight.
        - The build raises `NegativeCycleError` when it finds a cycle of negative weight through reduced nodes. A failed build removes the settings.

        Optional Arguments:

        - `iterations`:
            - Type: int
            - What: The largest count of passes of the reduction rule, at each level.
              - `-1` runs passes until a pass marks no new node. `0` removes the reduction, as `remove_reduction()` does.
              - Choose `1` for a shorter build. More nodes then stay kept, so a search visits more nodes.
            - Default: -1
        - `reduction_rule`:
            - Type: str
            - What: The test that marks a node to reduce.
              - `"star_mesh"`: The reduction of the node adds no more edges than it removes. Choose it for the fastest searches, because it reduces the most nodes.
              - `"star_triangle"`: The edges between the neighbors of the node are not more than its own edges.
                Choose it for a shorter build on a small network, on one or two processors, or in pure Python.
              - `"pass_through"`: A route can only pass through the node. It marks the pass-through nodes of release 3.6, in another order.
            - Default: "star_mesh"
        - `level_count`:
            - Type: int | str
            - What: The count of levels: an int from 1 to 16, or `"auto"`.
              - Choose 2 or more, or `"auto"`, for many searches between edits. Each level reduces the kept nodes of the level below, so a search visits fewer nodes.
              - The build adds a level only when the level below keeps more nodes than the chain limit of the new level, and when the new level marks a node. So a graph can get fewer levels than `level_count`.
              - `"auto"` adds levels by the same rule, up to 16 levels. It also stops before a level that reduces fewer than 30 % of the nodes that the level below keeps. It also stops when the level below keeps 3 times the chain limit of the new level, or fewer nodes: these nodes would form 1 or 2 chains only.
              - With `"auto"`, the count of levels is not known before the build. So a list of values for each level raises a `ValueError`.
              - `contraction_hierarchy` and `tnr` build their hierarchy on the kept nodes of the deepest level that keeps 32 nodes or more. When no higher level keeps 32 nodes, they use the first level.
            - Default: 1
        - `max_node_count_of_chain`:
            - Type: int | None | str | list[int | None | str] | tuple[int | None | str, ...]
            - What: The largest node count of a chain: an int of 1 or more, None for no limit, `"auto"`, or a list with one value for each level.
              - A larger limit reduces more nodes per level, so a search visits fewer nodes, and the build takes more time.
              - `"auto"` gives 256 at each level for 1 or 2 levels, and `[64, 128, 128]` for 3 levels.
                It gives 64 at each level for 4 levels or more, and for `level_count="auto"`.
              - Only the first level accepts None. An item `"auto"` of a list takes the value of `"auto"` at its level.
            - Default: "auto"
        - `routes_to_the_boundary`:
            - Type: str | list[str] | tuple[str, ...]
            - What: The form of the routes to the boundary of a level. A route to the boundary joins a reduced node to a kept node next to its chain.
              - Give one value for every level, or a list with one value for each level, such as `["searched", "stored"]`.
              - `"stored"`: The level stores the routes. Choose it when the time of a search matters more than the memory.
              - Choose `"stored"` also for `get_weight_matrix`, `get_weight_matrices` and many calls of `cached_shortest_path` from the same origins. Such a query reads a tree, and it searches only inside the chains that hold both ends. With `"searched"`, the searches inside the chains take most of its time.
              - `"searched"`: A search finds the routes inside the chain. The level uses less memory and builds faster, and each search takes more time.
              - `"auto"`: scgraph chooses, by the rule of `"auto"` below.
              - The rule of `"auto"`. Level 1 stores its routes when it keeps fewer nodes than 140 times the node count of its largest chain, and searches them otherwise. The count includes only the kept nodes with an edge.
                A query at level 1 searches the routes of one origin and one destination. So on a large graph, `"searched"` saves memory and build time for a small cost of each query.
              - A higher level always stores its routes with `"auto"`. A query at a higher level starts from every boundary node of its origin at the level below. Each of these nodes would need a search of its routes.
              - Example: level 1 keeps 2,000 nodes, and its largest chain has 200 nodes. 2,000 is below 140 x 200 = 28,000, so level 1 stores its routes.
              - With `"auto"`, a level with a negative weight stores its routes. With the C++ extension, `"searched"` raises a `ValueError` on such a level.
              - On a level without stored routes, a read of `reduced_graph_connections` builds a second reduction with stored routes. The graph keeps it until `reset_cache()`.
              - The pure-Python build stores the routes of every level, so `"searched"` gives a `UserWarning`.
            - Default: "auto"
        - `max_edge_count_of_node_to_remove_beaten_edges`:
            - Type: int | None | str | list | tuple
            - What: The limit of the step that removes the beaten edges of a level.
              - A beaten edge is an edge between two kept nodes, when a route of two edges through another kept node is shorter.
                Example: the edge from A to B weighs 7, and the route A, K, B weighs 2 + 3 = 5. No search takes the edge from A to B, so the step removes it. A search then reads fewer edges.
              - The step tries the routes through a kept node only when this node has this count of edges out or fewer. The count of routes through one node grows with the square of its edge count, so the limit keeps the build short.
              - `0`: The step does not run. `None`: The step tries every kept node.
              - Give one value for every level, or a list with one value for each level, such as `[0, None]`.
              - `"auto"`: 0 at the first level, and 256 at each higher level. At the first level, the step makes the build longer and no search faster.
              - Choose a larger value, or `None`, when the searches matter more than the build.
              - Read `reduction_level_statistics` first. When `stored_edge_count / (2 * kept_node_count)` of a higher level is above the limit, most kept nodes have more edges than the limit, and the level keeps its beaten edges.
              - The step needs one metric and weights that are not negative.
              - With several metrics or a negative weight, the step does not run, whatever the value. `reduction_level_statistics` then shows the same `stored_edge_count` for every value.
            - Default: "auto"
        - `lazy`:
            - Type: bool
            - What: If True, record the settings, and build the reduction at the next search or `prepare()`. If False, build it now.
            - Default: False

        Returns:

        - None

        Raises:

        - `TypeError`: An argument has the wrong type. The message names the argument and the value.
        - `ValueError`: An argument has a value that it does not accept. The message gives the values accepted.
        - `ValueError`: With the C++ extension, `SCGRAPH_MAX_THREADS` is not a whole number of 1 or more, or `"searched"` is used on a graph with a negative weight.
        - `NegativeCycleError`: The build found a cycle of negative weight through reduced nodes (when `lazy=False`).
        """
        # Check the arguments before any change of the graph.
        new_settings = read_reduction_settings(
            iterations,
            reduction_rule,
            level_count,
            max_node_count_of_chain,
            routes_to_the_boundary,
            lazy,
            max_edge_count_of_node_to_remove_beaten_edges,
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

    def _add_second_level(
        self,
        iterations: int,
        max_node_count_of_chain: int,
        routes_to_the_boundary: str,
        max_edge_count_of_node_to_remove_beaten_edges: int | None,
        min_reduction_percent: int = 0,
    ) -> None:
        """
        Add the next level of a multi-level reduction. Do nothing when one chain
        can contain every kept node of the graph, when no node is marked, or
        when the marked fraction is below `min_reduction_percent`.
        `create_reduction()` and `GeoGraph` call this method.

        An error leaves the graph not reduced, as an error of the first level
        does.
        """
        if self._reduction is None or not should_add_second_level(
            self._reduction.kept_node_count, max_node_count_of_chain
        ):
            return
        self._add_second_level_marked_by(
            lambda second_level_graph: mark_reduced_nodes(
                second_level_graph.graph,
                second_level_graph.inverse_graph,
                iterations,
                max_node_count_of_chain,
                SECOND_LEVEL_TESTS,
            ),
            routes_to_the_boundary,
            max_edge_count_of_node_to_remove_beaten_edges,
            skip_if_empty_marks=True,
            min_reduction_percent=min_reduction_percent,
        )

    def _add_second_level_from_marks(
        self,
        node_is_reduced: bytes,
        routes_to_the_boundary: str,
        max_edge_count_of_node_to_remove_beaten_edges: int | None,
    ) -> None:
        """
        Add a second level from marks, and run no test. The tests of a second level
        read the edges and not the weights. So the marks of one graph fit
        every graph with the same kept nodes and the same edges between them.
        `GeoGraph` calls this method for the graph of each metric.

        Args:
            node_is_reduced: The marks of the second level, one for each node of
                the graph: 1 for a node that the second level reduces.
            routes_to_the_boundary: The setting of the second level. Only the C++
                build reads it.
            max_edge_count_of_node_to_remove_beaten_edges: The limit of the
                removal of the beaten edges of the second level, an int or None.

        Raises:
            ValueError: `node_is_reduced` does not have one mark per node.
            NegativeCycleError: A search of the reduction of the second level
                found a cycle of negative weight.
        """
        if len(node_is_reduced) != len(self._graph):
            raise ValueError("expected one mark per node")
        if self._reduction is None:
            return
        self._ensure_kept_graph()
        kept_node_ids = self._kept_node_ids
        compact_marks = bytes(node_is_reduced[u] for u in kept_node_ids)
        self._add_second_level_marked_by(
            lambda second_level_graph: compact_marks,
            routes_to_the_boundary,
            max_edge_count_of_node_to_remove_beaten_edges,
            skip_if_empty_marks=False,
        )

    def _get_second_level_marks(self) -> bytes | None:
        """Return the marks of the second level as bytes (one byte per node, 1
        for a node that the second level reduces), or None when this graph has no
        second level."""
        second_level_graph = self._second_level_graph
        if (
            self._reduction is None
            or second_level_graph is None
            or second_level_graph._reduction is None
        ):
            return None
        self._ensure_kept_graph()
        l2_marks = second_level_graph._reduction.node_is_reduced
        expanded = bytearray(len(self._graph))
        for kept_id, orig_id in enumerate(self._kept_node_ids):
            expanded[orig_id] = l2_marks[kept_id]
        return bytes(expanded)

    @property
    def _second_level_kept_node_count(self) -> int | None:
        """The count of the nodes that both levels keep, or None when this
        graph has no second level."""
        second_level_graph = self._second_level_graph
        if (
            self._reduction is None
            or second_level_graph is None
            or second_level_graph._reduction is None
        ):
            return None
        return second_level_graph._reduction.kept_node_count

    @_without_gc
    def _add_second_level_marked_by(
        self,
        mark_nodes: Callable,
        routes_to_the_boundary: str,
        max_edge_count_of_node_to_remove_beaten_edges: int | None,
        skip_if_empty_marks: bool = False,
        min_reduction_percent: int = 0,
    ) -> None:
        # Build the dense K-node graph of the next level, and keep it in
        # `_second_level_graph`. `mark_nodes(second_level_graph)` returns the
        # marks of the level, and the child graph reads the reduction of these
        # marks. `scgraph.search.graph` imports this module, so this module imports
        # `scgraph.search.graph` only when the method runs.
        import scgraph.search.graph

        try:
            self._ensure_kept_graph()
            assert self._kept_graph is not None
            second_level_graph = scgraph.search.graph.Graph(self._kept_graph)
            marks = mark_nodes(second_level_graph)
            if skip_if_empty_marks or min_reduction_percent > 0:
                marked_count = sum(1 for m in marks if m)
                if marked_count == 0:
                    return
                if (
                    min_reduction_percent > 0
                    and marked_count * 100 < len(marks) * min_reduction_percent
                ):
                    return
            second_level_graph._reduce_with(
                second_level_graph._build_reduction_from_marks(
                    marks,
                    routes_to_the_boundary,
                    True,
                    max_edge_count_of_node_to_remove_beaten_edges,
                ),
                0,
            )
        except Exception:
            self.reset_cache()
            raise
        self._second_level_graph = second_level_graph

    @_without_gc
    def _build_reduction_from_marks(
        self,
        node_is_reduced: bytes | list[bool],
        routes_to_the_boundary: str,
        is_higher_level: bool,
        max_edge_count_of_node_to_remove_beaten_edges: int | None,
    ) -> GraphReduction:
        """
        Return the reduction of the graph, with its weights as the one metric,
        from the marks of a reduction rule. The marks hold one value for each
        node, true for a node to reduce. The kernel reads the dictionaries of
        edges of the graph (`_graph` and `_inverse_graph`) without a copy.
        The graph does not read the reduction. `GeoGraph` calls this method.

        The C++ kernel chooses with `routes_to_the_boundary` and
        `is_higher_level` whether the reduction has routes to the
        boundary. The pure-Python kernel builds the routes to the boundary of
        every reduced node, because its searches read them.

        `max_edge_count_of_node_to_remove_beaten_edges` is the limit of the
        removal of the beaten edges of the level, an int or None
        (`scgraph/cpp/src/graph_reduction.hpp`, BEATEN EDGES).
        """
        self._ensure_inverse_graph()
        return build_graph_reduction_from_rows(
            [row.items() for row in self._graph],
            [row.items() for row in self._inverse_graph],
            node_is_reduced,
            1,
            max_edge_count_of_node_to_remove_beaten_edges,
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
        node_test = REDUCTION_RULES[reduction_rule]
        self._ensure_inverse_graph()
        return bytes(
            mark_reduced_nodes(
                self._graph,
                self._inverse_graph,
                iterations,
                max_node_count_of_chain,
                (node_test,),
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
        `num_transit_nodes`, or at most the number of nodes that the reduction
        keeps. GraphReducer::create_tnr_graph applies the same rule in C++.
        `scgraph/search/transit_node_routing.py` defines the TNR graph and its transit
        nodes."""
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
        _use_kept_graph: bool = False,
        _accepts_negative_weights: bool = False,
        _max_descent_levels: int = -1,
        _parent_to_orig: list[int] | None = None,
        _signature_of_func: inspect.Signature | None = None,
        **kwargs,
    ) -> object:
        """
        Function:

        - Run a graph routing function on the reduced graph.
        - Same-chain queries route directly on the unreduced graph.
        - A reduced destination is replaced by the boundary nodes of its row of `reduced_inverse_graph`.
        - For a bidirectional algorithm or dense kept-graph execution, a reduced origin is also replaced by the boundary nodes of its row of `reduced_graph`.
        - With higher levels, reduced origins are also replaced, and the search descends to the last level, unless `uses_caller_graph` is True.

        Required Arguments:

        - `func`
            - Type: function
            - What: The routing algorithm function to execute

        Returns:

        - The return value of the wrapped routing algorithm (typically a dict with 'path' and 'weight')
        """
        origin_id = kwargs.get("origin_id")
        if origin_id is None and len(args) > 0:
            origin_id = args[0]

        destination_id = kwargs.get("destination_id")
        if destination_id is None and len(args) > 1:
            destination_id = args[1]

        # The next steps of this method read the mark of each origin node and of
        # each destination node.
        # The search checks its arguments only later, so this method checks
        # them first. A user algorithm may take no origin or no destination.
        # This method reads the marks from the bytes `node_is_reduced` of the
        # reduction. On a C++ graph, each read of an item of `is_reduced` calls
        # a method of the graph.
        is_reduced = self._reduction.node_is_reduced
        if origin_id is not None:
            check_node_input(origin_id, len(is_reduced), "Origin")
        if destination_id is not None:
            check_node_input(destination_id, len(is_reduced), "Destination")

        # 1. Same-chain check: solve on the unreduced graph
        if (
            origin_id is not None
            and destination_id is not None
            and self.is_same_chain(origin_id, destination_id)
        ):
            if _accepts_negative_weights:
                # Dijkstra's algorithm can miss a route of negative weight. As
                # in the C++ build, the search itself runs on the graph without
                # reduction. `scgraph.search.graph` imports this module.
                import scgraph.search.graph

                return func(
                    scgraph.search.graph.Graph(self.graph), *args, **kwargs
                )
            # The binding raises a TypeError for an argument that the algorithm
            # does not take, as the search itself would. The decorator computes
            # the signature once. For the function of `contraction_hierarchy`
            # and of `tnr`, this line computes it. A function with `**kwargs`
            # holds `weight_only` in `kwargs`, not in the bound arguments.
            signature = _signature_of_func or inspect.signature(func)
            weight_only = signature.bind(self, *args, **kwargs).arguments.get(
                "weight_only", kwargs.get("weight_only", False)
            )
            # A decorated algorithm may get a C++ Graph as `self`: call this
            # method from its class.
            return GraphReducer._dijkstra_on_same_chain(
                self, origin_id, destination_id, weight_only
            )

        effective_max_descent = 0 if uses_caller_graph else _max_descent_levels
        second_level_graph = (
            None
            if effective_max_descent == 0 or origin_id is None
            else getattr(self, "_second_level_graph", None)
        )
        needs_kept_endpoints = second_level_graph is not None or _use_kept_graph
        call_args = list(args)
        call_kwargs = dict(kwargs)

        # Bidirectional searches, kept-graph searches, and second-level searches
        # must start and end on kept nodes: replace any reduced origin by the
        # boundary kept nodes of its row of `reduced_graph`.
        origin_map: dict[int, int] = {}
        effective_origin = origin_id
        if origin_id is not None:
            origin_dict = normalize_node_input(origin_id)
            if (is_bidirectional or needs_kept_endpoints) and any(
                is_reduced[oid] for oid in origin_dict
            ):
                effective_origin, origin_map = _replace_reduced_nodes(
                    origin_dict, is_reduced, self.reduced_graph
                )
                _replace_call_arg(
                    call_args, call_kwargs, "origin_id", 0, effective_origin
                )

        # Replace any reduced destination by the boundary kept nodes of its row
        # of `reduced_inverse_graph`.
        destination_map: dict[int, int] = {}
        effective_dest = destination_id
        if destination_id is not None:
            dest_dict = normalize_node_input(destination_id)
            if any(is_reduced[did] for did in dest_dict):
                effective_dest, destination_map = _replace_reduced_nodes(
                    dest_dict, is_reduced, self.reduced_inverse_graph
                )
                _replace_call_arg(
                    call_args, call_kwargs, "destination_id", 1, effective_dest
                )

        if needs_kept_endpoints and origin_id is not None:
            kept_node_ids = self._kept_node_ids
            node_to_kept_id = self._node_to_kept_id
            _replace_call_arg(
                call_args,
                call_kwargs,
                "origin_id",
                0,
                _map_node_input(effective_origin, node_to_kept_id),
            )
            if effective_dest is not None:
                _replace_call_arg(
                    call_args,
                    call_kwargs,
                    "destination_id",
                    1,
                    _map_node_input(effective_dest, node_to_kept_id),
                )
            to_orig = (
                _get_or_build_to_orig_or_none(
                    self, kept_node_ids, _parent_to_orig
                )
                if _use_kept_graph
                else None
            )
            if second_level_graph is not None:
                next_descent = (
                    effective_max_descent - 1
                    if effective_max_descent > 0
                    else -1
                )
                res = GraphReducer.run_with_reduced(
                    second_level_graph,
                    func,
                    *call_args,
                    is_bidirectional=is_bidirectional,
                    _use_kept_graph=_use_kept_graph,
                    _max_descent_levels=next_descent,
                    _parent_to_orig=to_orig,
                    _signature_of_func=_signature_of_func,
                    **call_kwargs,
                )
            else:
                prev_graph = getattr(_active_kept_search, "graph", None)
                prev_to_orig = getattr(_active_kept_search, "to_orig", None)
                _active_kept_search.graph = self
                _active_kept_search.to_orig = to_orig
                try:
                    res = func(self, *call_args, **call_kwargs)
                finally:
                    _active_kept_search.graph = prev_graph
                    _active_kept_search.to_orig = prev_to_orig
            if isinstance(res, dict) and res.get("path"):
                res["path"] = [kept_node_ids[k] for k in res["path"]]
        else:
            res = func(self, *call_args, **call_kwargs)

        if not isinstance(res, dict) or not res.get("path"):
            return res

        path = res["path"]
        if (
            origin_map
            and path[0] in origin_map
            and origin_map[path[0]] != path[0]
        ):
            path = [origin_map[path[0]]] + path
        expanded_path = self.expand_path(path)
        if destination_map:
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
        weight_only: bool,
    ) -> dict:
        """Route between nodes of one chain on the unreduced graph. The reduced
        graph has no route inside a chain. `contraction_hierarchy`, `tnr` and
        `run_with_reduced` call this method."""
        res = GraphReducer.dijkstra_on_graph(
            self.graph, origin_id, destination_id
        )
        if weight_only:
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
            "weight": best_dist,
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

        Raises:

        - `ValueError`: On a reduced graph, a node id of `path` is not in the graph
        """
        if getattr(self, "reduced_graph", None) is None:
            return path
        for node_id in path:
            check_node_id(node_id, len(self._graph), "Path node")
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
