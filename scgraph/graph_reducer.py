"""Graph reduction: hide some nodes of a graph and search what is left.

WHAT IT ANSWERS

`reduce()` builds a smaller graph that gives the same shortest lengths. A reduction rule
marks the nodes to hide. Each reduction rule has its module, which explains it:

| `reduction_rule` | Module | The nodes that it marks |
|---|---|---|
| `"edge_difference"`, the default | `scgraph/edge_difference_graph_reducer.py` | A node whose neighbors can be joined by no more edges than the node has |
| `"pass_through"` | `scgraph/pass_through_graph_reducer.py` | A node that offers no choice: a shortest route that enters it has one way to leave it |

This module holds what comes after the marks: the reduction that a graph reads, and
the queries. After `reduce()`, the decorator `algorithm` answers each query on the
reduced graph and returns the path in the original graph.

Example, used in every part: this graph has six nodes, with edges both ways. It is
reduced with `reduce(reduction_rule="pass_through")`.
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
of the reduction. The reduction of `reduce()` has one metric: the weights of the graph.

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

HOW A RUN GOES

1. The reduction rule marks the nodes, in passes. With `iterations=-1`, the default,
   the passes go on until one marks no new node. `iterations=1` runs one pass.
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
the path `[4, 1]` of length 7. The nearest hidden node of the edge from 4 to 1 is 5, so
the result is `[4, 5, 1]`. From node 2 to node 5, the destination becomes
`{0: 5, 1: 4}`. The search reaches node 1 at 6, for a total of 10, and the result is
`[2, 1, 5]`.

WHY THE RESULT IS RIGHT

A route between two kept nodes splits at its kept nodes into pieces whose inner nodes
are reduced. The reduced graph holds a shortest such piece between each pair of nodes,
for the metric of the graph, so a search on it finds the shortest length. One search of
the kernel gives an edge its weight and its hidden nodes together, so the expanded path
has this length. A start or an end inside a chain adds the exact length of a piece to a
boundary node. Two nodes of one chain may be joined by a route that never leaves the
chain, so this case searches the original graph. Example: the edge from 0 to 1 has the
length 9 = 4 + 3 + 2 of the route 0, 4, 5, 1, added from node 1.

A search by one metric can read a reduction of several metrics, because the shortest
piece of a metric is never dominated by another piece: the kernel keeps it, or a piece
with the same weight in this metric.
"""

import gc
import inspect
from collections.abc import Callable
from functools import wraps
from heapq import heappop, heappush
from itertools import islice
from operator import sub
from typing import TYPE_CHECKING

from scgraph.edge_difference_graph_reducer import mark_edge_difference_nodes
from scgraph.errors import PathNotFoundError
from scgraph.graph_utils import (
    check_node_input,
    normalize_node_input,
    _last_search_in_thread,
)
from scgraph.helpers.graph_reduction import (
    GraphReduction,
    build_graph_reduction_from_rows,
    find_reduced_edge,
)
from scgraph.pass_through_graph_reducer import mark_pass_through_nodes

if TYPE_CHECKING:  # annotations only
    from scgraph.contraction_hierarchies import CHGraph


# The function that marks the nodes to reduce, for each value of `reduction_rule`
_MARK_NODES_OF_REDUCTION_RULE = {
    "edge_difference": mark_edge_difference_nodes,
    "pass_through": mark_pass_through_nodes,
}


def _find_mark_nodes_function(iterations: int, reduction_rule: str) -> Callable:
    # Return the function of the reduction rule `reduction_rule`, which marks
    # the nodes to reduce. Raise the errors of the arguments of `reduce()`.
    if not isinstance(iterations, int):
        raise TypeError(f"iterations must be an int, not {iterations!r}")
    if iterations < -1:
        raise ValueError(f"iterations must be -1 or more, not {iterations}")
    if not isinstance(reduction_rule, str):
        raise TypeError(f"reduction_rule must be a str, not {reduction_rule!r}")
    if reduction_rule not in _MARK_NODES_OF_REDUCTION_RULE:
        raise ValueError(
            "reduction_rule must be 'edge_difference' or 'pass_through',"
            f" not '{reduction_rule}'"
        )
    return _MARK_NODES_OF_REDUCTION_RULE[reduction_rule]


def algorithm(
    func: Callable | None = None,
    *,
    bidirectional: bool = False,
    name: str | None = None,
) -> Callable:
    """
    Function:

    - Decorator and registration helper for graph shortest path algorithms.
    - Transparently enables graph reduction support (same-chain handling, boundary entry solving, path expansion).
    - A decorated algorithm reads `self.search_graph` (and `self.search_inverse_graph` if bidirectional): the reduced graph after `reduce()`, else the original graph.
    - Can be used as a method decorator `@Graph.algorithm` or `@Graph.algorithm(bidirectional=True)`.
    - Can register external algorithms onto Graph via `@Graph.algorithm(name="custom_algo")`.
    - Reads the origin and the destination from the parameters `origin_id` and `destination_id`, or from the first two positions. Other names skip the handling of the reduced graph.
    """

    def decorator(fn):
        @wraps(fn)
        def wrapper(self, *args, **kwargs):
            if getattr(self, "reduced_graph", None) is None:
                return fn(self, *args, **kwargs)
            return GraphReducer.run_with_reduced(
                self, fn, *args, is_bidirectional=bidirectional, **kwargs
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
    edge_counts = list(
        map(sub, node_first_edge_ids[1:], node_first_edge_ids[:-1])
    )
    rows = [dict(islice(edges, edge_count)) for edge_count in edge_counts]
    if sum(map(len, rows)) != len(edge_destination_node_ids):
        # A dictionary kept the last weight of each kept node
        for node_id, edge_count in enumerate(edge_counts):
            if len(rows[node_id]) != edge_count:
                first_edge_id = node_first_edge_ids[node_id]
                row = {}
                for edge_id in range(first_edge_id, first_edge_id + edge_count):
                    kept_node_id = edge_destination_node_ids[edge_id]
                    row[kept_node_id] = min(
                        weights[edge_id],
                        row.get(kept_node_id, weights[edge_id]),
                    )
                rows[node_id] = row
    return rows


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


class GraphReducer:
    def _list_hidden_nodes(self, edge_id: int, inverse: bool) -> list[int]:
        """Hidden nodes of an edge of `reduced_graph` (of `reduced_inverse_graph`
        if `inverse`), in the order of the route."""
        (
            node_first_edge_ids,
            edge_destination_node_ids,
            weights,
            edge_nearest_hidden_node_ids,
            edge_next_expanded_edge_ids,
        ) = (
            self._reduced_inverse_edge_arrays
            if inverse
            else self._reduced_edge_arrays
        )
        kept_node_id = edge_destination_node_ids[edge_id]
        path = []
        hidden_node_id = edge_nearest_hidden_node_ids[edge_id]
        while hidden_node_id != -1:
            path.append(hidden_node_id)
            # A reduction of one metric has no array of the next edges: the row
            # of the hidden node has one edge to the kept node
            edge_id = (
                edge_next_expanded_edge_ids[edge_id]
                if len(edge_next_expanded_edge_ids)
                else find_reduced_edge(
                    node_first_edge_ids,
                    edge_destination_node_ids,
                    weights,
                    hidden_node_id,
                    kept_node_id,
                )
            )
            hidden_node_id = edge_nearest_hidden_node_ids[edge_id]
        if inverse:
            path.reverse()
        return path

    def _find_hidden_nodes(
        self, node_id: int, kept_node_id: int, inverse: bool
    ) -> list[int]:
        """Hidden nodes of the edge from `node_id` to the kept node
        `kept_node_id` (from the kept node to `node_id` if `inverse`), or no
        node without this edge. Of several edges, the one with the smallest
        weight is read."""
        arrays = (
            self._reduced_inverse_edge_arrays
            if inverse
            else self._reduced_edge_arrays
        )
        edge_id = find_reduced_edge(*arrays[:3], node_id, kept_node_id)
        return (
            [] if edge_id == -1 else self._list_hidden_nodes(edge_id, inverse)
        )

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
        if getattr(self, "_reduced_graph_connections", None) is None:
            if getattr(self, "_reduction", None) is None:
                return None
            self._reduced_graph_connections = (
                self._build_reduced_graph_connections(False)
            )
        return self._reduced_graph_connections

    @property
    def reduced_inverse_graph_connections(
        self,
    ) -> list[dict[int, list[int]] | None] | None:
        if getattr(self, "_reduced_inverse_graph_connections", None) is None:
            if getattr(self, "_reduction", None) is None:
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
    def reduce(
        self, iterations: int = -1, reduction_rule: str = "edge_difference"
    ) -> None:
        """
        Function:

        - Reduce the graph: hide the nodes that `reduction_rule` marks, and join the nodes left by the shortest routes through the reduced nodes.
        - Supports iterative reduction passes.
        - Sets self.reduced_graph, self.reduced_graph_connections, self.reduced_inverse_graph,
          self.reduced_inverse_graph_connections, self.reduced_node_chain_ids, and self.is_reduced.
        - With the C++ extension, a weight can be negative. `bellman_ford` and `dijkstra_negative` then return a shortest path, as before `reduce()`.
        - In pure Python, the weights must not be negative. With a negative weight, a search after `reduce()` can raise an error or return a wrong length.
        - `reduce()` raises `NegativeCycleError` when one of its searches meets a cycle of negative length, in both builds. The nodes of such a cycle are all hidden, or all hidden but one.
        - `reduce()` does not look for every cycle of negative length. A cycle through two kept nodes or more stays in the reduced graph, and `bellman_ford` raises `NegativeCycleError` on it, as before `reduce()`.
        - The other searches need weights that are not negative, with or without `reduce()`.

        Optional Arguments:

        - `iterations`:
            - Type: int
            - What: Number of reduction iterations to perform.
              - `0`: No reduction is done.
              - `-1`: Reduce iteratively until convergence (no new nodes can be reduced).
              - `> 0`: Reduce iteratively up to the minimum of convergence and the specified count.
            - Default: -1
        - `reduction_rule`:
            - Type: str
            - What: The reduction rule that marks the nodes to hide. Route lengths are the same with both reduction rules.
              - `"edge_difference"`: Hide a node when the edges that join its neighbors are not more than its own edges. It usually hides more nodes.
              - `"pass_through"`: Hide a node that a route can only pass through, with one way to leave it. It is the reduction rule of release 3.6.
            - Default: "edge_difference"

        Returns:

        - None

        Raises:

        - `TypeError`: `iterations` is not an integer, or `reduction_rule` is not a string
        - `ValueError`: `iterations` is below -1, or `reduction_rule` is not one of the two reduction rules
        - `NegativeCycleError`: A search of `reduce()` met a cycle of negative length
        """
        mark_nodes = _find_mark_nodes_function(iterations, reduction_rule)
        self.reset_cache()
        if iterations == 0:
            return

        self._ensure_inverse_graph()

        # The reduction rule marks the nodes. The kernel then builds the
        # reduction for the weights of the graph as its one metric, and the
        # graph reads it.
        is_reduced = mark_nodes(self._graph, self._inverse_graph, iterations)
        self._reduce_with(self._build_reduction_from_marks(is_reduced), 0)

    @_without_gc
    def _build_reduction_from_marks(
        self, node_is_reduced: bytes | list[bool]
    ) -> GraphReduction:
        """
        Return the reduction of the graph, with its weights as the one metric,
        from the marks of a reduction rule: one mark for each node, true for a
        node to reduce. The kernel reads the dictionaries of the graph in
        place. The graph does not read the reduction. `GeoGraph` calls this
        method.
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
        self, iterations: int, reduction_rule: str
    ) -> bytes:
        """
        Return the marks of the reduction rule `reduction_rule`, one byte for
        each node: 1 for a node to reduce. The graph builds no reduction:
        `GeoGraph` builds one from the marks. The arguments are those of
        `reduce()`, and raise the same errors.
        """
        mark_nodes = _find_mark_nodes_function(iterations, reduction_rule)
        self._ensure_inverse_graph()
        return bytes(mark_nodes(self._graph, self._inverse_graph, iterations))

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
        if heuristic_fn is None:
            is_reduced = self.is_reduced
            return lambda ch, n: (
                0 if is_reduced[n] else 1000000
            ) + ch.default_heuristic(n)
        is_reduced = self.is_reduced
        return lambda ch, n: (0 if is_reduced[n] else 1000000) + heuristic_fn(
            ch, n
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
        self, func: Callable, *args, is_bidirectional: bool = False, **kwargs
    ) -> object:
        """
        Function:

        - Run a graph routing function on the reduced graph.
        - Same-chain queries route directly on the unreduced graph.
        - Other algorithms: reduced destinations are replaced by their boundary entry nodes (reduced_inverse_graph); for bidirectional algorithms, reduced origins are also replaced by the boundary nodes they reach (reduced_graph).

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
        # keep a reduced origin: they only read reduced_graph.
        origin_dict = (
            None if origin_id is None else normalize_node_input(origin_id)
        )
        origin_map = {}
        if (
            is_bidirectional
            and origin_dict is not None
            and any(is_reduced[oid] for oid in origin_dict)
        ):
            effective_origin_dict = {}
            for oid, odist in origin_dict.items():
                exits = (
                    self.reduced_graph[oid].items()
                    if is_reduced[oid]
                    else [(oid, 0.0)]
                )
                for exit_u, exit_dist in exits:
                    tot = odist + exit_dist
                    if (
                        exit_u not in effective_origin_dict
                        or tot < effective_origin_dict[exit_u]
                    ):
                        effective_origin_dict[exit_u] = tot
                        origin_map[exit_u] = oid
            if not effective_origin_dict:
                raise PathNotFoundError(
                    "Something went wrong, the origin and destination nodes are not connected."
                )
            args = list(args)
            if "origin_id" in kwargs or not args:
                kwargs = dict(kwargs)
                kwargs["origin_id"] = effective_origin_dict
            else:
                args[0] = effective_origin_dict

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
            res = func(self, *args, **kwargs)
            if isinstance(res, dict) and "path" in res:
                res["path"] = self.expand_path(restore_origin(res["path"]))
            return res

        # 3. Reduced destination(s)
        # Build effective destination dict expanding reduced destination nodes into boundary entries
        boundary_entries_map = {}
        effective_dest_dict = {}
        for did, ddist in dest_dict.items():
            if not is_reduced[did]:
                if (
                    did not in effective_dest_dict
                    or ddist < effective_dest_dict[did]
                ):
                    effective_dest_dict[did] = ddist
                    boundary_entries_map[did] = (did, did)
            else:
                entry_nodes = self.reduced_inverse_graph[did]
                if not entry_nodes:
                    continue
                for entry_u, entry_dist in entry_nodes.items():
                    tot = ddist + entry_dist
                    if (
                        entry_u not in effective_dest_dict
                        or tot < effective_dest_dict[entry_u]
                    ):
                        effective_dest_dict[entry_u] = tot
                        boundary_entries_map[entry_u] = (did, entry_u)

        if not effective_dest_dict:
            raise PathNotFoundError(
                "Something went wrong, the origin and destination nodes are not connected."
            )

        call_kwargs = dict(kwargs)
        call_args = list(args)
        if "destination_id" in call_kwargs:
            call_kwargs["destination_id"] = effective_dest_dict
        elif len(call_args) > 1:
            call_args[1] = effective_dest_dict
        else:
            call_kwargs["destination_id"] = effective_dest_dict

        res = func(self, *call_args, **call_kwargs)
        if not isinstance(res, dict):
            return res

        if "path" in res and res["path"]:
            expanded_path = self.expand_path(restore_origin(res["path"]))
            reached_boundary = expanded_path[-1]
            if reached_boundary in boundary_entries_map:
                orig_did, best_entry = boundary_entries_map[reached_boundary]
                if orig_did != reached_boundary:
                    # Hidden nodes of the reduced edge best_entry -> orig_did,
                    # best_entry being the last node of expanded_path
                    tail = self.expand_path([best_entry, orig_did])[1:]
                    expanded_path = expanded_path + tail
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
            self.unreduced_graph, origin_id, destination_id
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
            raise PathNotFoundError(
                "Something went wrong, the origin and destination nodes are not connected."
            )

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
        origin_id: int | set[int] | list[int] | dict[int, int | float],
        destination_id: (
            int | set[int] | list[int] | dict[int, int | float] | None
        ),
    ) -> bool:
        """
        Function:

        - Check whether any origin node and any destination node belong to the same reduced chain.

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | list[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s)
        - `destination_id`
            - Type: int | set[int] | list[int] | dict[int, int | float] | None
            - What: The id(s) of the destination node(s)

        Returns:

        - True if both origin and destination are reduced nodes and share the same chain_id, False otherwise.
        """
        reduced_node_chain_ids = getattr(self, "reduced_node_chain_ids", None)
        if reduced_node_chain_ids is None or destination_id is None:
            return False

        orig_ids = (
            [origin_id]
            if isinstance(origin_id, int)
            else (
                list(origin_id.keys())
                if isinstance(origin_id, dict)
                else list(origin_id)
            )
        )
        dest_ids = (
            [destination_id]
            if isinstance(destination_id, int)
            else (
                list(destination_id.keys())
                if isinstance(destination_id, dict)
                else list(destination_id)
            )
        )

        n = len(reduced_node_chain_ids)
        for s in orig_ids:
            if not (0 <= s < n):
                continue
            s_chain = reduced_node_chain_ids[s]
            if s_chain is None:
                continue
            for t in dest_ids:
                if 0 <= t < n and reduced_node_chain_ids[t] == s_chain:
                    return True
        return False
