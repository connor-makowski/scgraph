"""Shortest path searches on a graph held in memory.

WHAT IT ANSWERS

A search of `Graph` finds the shortest route from an origin to a destination. The
origin is one node id, a set of node ids, or a dict that gives each origin node a start
distance. The destination takes the same forms, with an exit distance for each node.
A search returns `{"path": [...], "weight": ...}`. The path lists the node ids from an
origin node to a destination node. The weight is the start distance, plus the weights
of the edges of the path, plus the exit distance. A search raises `PathNotFoundError`
when no route exists. This text explains `dijkstra`, `dijkstra_buckets`, the two
bidirectional searches and `a_star`.

Example: in the graph `[{1: 4, 2: 1}, {3: 1}, {1: 2, 3: 5}, {}]`, node 0 has an edge of
weight 4 to node 1 and an edge of weight 1 to node 2. `dijkstra(origin_id=0,
destination_id=3)` returns the path `[0, 2, 1, 3]` and the weight 4. With
`origin_id={0: 0, 2: 0.5}` and `destination_id={3: 0, 1: 2}`, it returns `[2, 1, 3]`
and 3.5.

HOW THE DATA IS STORED

`graph` is a list of dicts. `graph[u][v]` is the weight of the edge from node `u` to
node `v`. Every node from 0 to n - 1 has a dict, even a node without edges.
`inverse_graph[v][u]` is the weight of the same edge, read from its head. It is built
at its first read. The searches read `search_graph` and `search_inverse_graph`. These
are `graph` and `inverse_graph`, or the reduced graph after `create_reduction()`
(`graph_reducer.py`). Example: the graph above has the `inverse_graph`
`[{}, {0: 4, 2: 2}, {0: 1}, {1: 1, 2: 5}]`.

HOW A RUN GOES

Dijkstra (`dijkstra`). A priority queue holds nodes by their distance from the origin.
The search takes the closest node from the queue and scans it. A scan reads the edges
of the node, and lowers the distance of each head that the edge reaches by a shorter
route. When a destination node gets a lower distance, the search updates the best
weight, the smallest weight of a route found so far. The search stops when the node
taken from the queue is not nearer than the best weight. Example: the search scans
node 0, node 2 at distance 1, and node 1 at distance 3. Node 1 gives node 3 the
distance 4, the best weight. The next entry of the queue is at distance 4, so the
search stops before it scans node 3.

Buckets (`dijkstra_buckets`). The queue is a ring of buckets. A bucket holds the nodes
whose distance falls in one range of width `bucket_width`. By default, the width is 4
times the median edge weight. The search takes the buckets in order of distance, and
scans the nodes of one bucket as one batch. These nodes are not sorted, so the search
can scan a node twice. It stops when the best weight is below the lowest distance of
the current bucket. Example: with `bucket_width=2`, nodes 0 and 2 (distances 0 and 1)
are in bucket 0, node 1 (distance 3) is in bucket 1, and node 3 (distance 4) is in
bucket 2. The search stops at bucket 3, whose distances start at 6.

Bidirectional (`bidirectional_dijkstra`). A forward search runs from the origin on
`search_graph`. A backward search runs from the destination on `search_inverse_graph`.
The side whose queue head is nearer scans the next node. When one side lowers the
distance of a node that the other side has reached, the sum of the two distances is a
candidate weight. The search stops when the two queue heads add up to at least the
best weight. `bidirectional_buckets` applies this rule to its two current buckets.
Example: the forward search scans nodes 0 and 2, and the backward search scans node 3.
Node 1 is at 3 from the origin and at 1 from the destination, so the best weight is 4.
The queue heads are then at 4 and 1, and 4 + 1 is at least 4, so the search stops.

A* (`a_star`). The key of a node is its distance from the origin plus its
"heuristic", a lower bound of the distance that is left. The queue orders the nodes by
their key. The search stops when the key taken from the queue is not below the best
weight. The heuristic of a node is the larger of two lower bounds:
- the smallest exit distance, because every route ends with an exit distance;
- the smallest `heuristic_fn(node, destination) + exit distance`, over the destination
  nodes of the call.
The search computes the heuristic of a node once, when it first reaches the node. A
node that the search reaches again by a shorter route keeps its heuristic, goes back
into the queue, and can be scanned again. With more than
`_MAX_DESTINATION_NODES_WITH_HEURISTIC` (4) destination nodes, the search calls no
`heuristic_fn`, and it scans the nodes in the order of Dijkstra. Example: the estimates
of nodes 0 to 3 are 3, 1, 2 and 0. The search scans node 0 (key 3), node 2 (key 3) and
node 1 (key 4). The best weight is then 4, and the next key is 5, so the search stops.

On a reduced graph, a reduced destination node is replaced by boundary nodes with exit
distances (`graph_reducer.py`). `heuristic_fn` still receives the destination nodes of
the call: the caller wrote it for these nodes, not for the boundary nodes. Example: a
graph of 8 nodes, where every edge goes both ways. The edges 0 - 1 and 1 - 3 weigh 1,
the edges 0 - 2 and 2 - 3 weigh 1.5, and the tail 3 - 4 - 5 weighs 1 + 1. Nodes 6 and 7
are joined to nodes 0 to 3 by edges of weight 9, so `create_reduction()` hides only nodes 4 and 5.
`heuristic_fn` gives 2.9 at node 1 and 0 elsewhere. The call
`a_star(origin_id=0, destination_id=5)` searches toward `{3: 2}`, so the smallest exit
distance is 2. Node 1 gets the heuristic 2.9, and every other node gets 2.
1. The search scans node 0 (key 2). Node 1 gets the key 1 + 2.9 = 3.9, and node 2 gets
   1.5 + 2 = 3.5. Nodes 6 and 7 get the key 9 + 2 = 11.
2. It scans node 2. Node 3 is at 3, and the best weight is 3 + 2 = 5. The key of
   node 3 is 3 + 2 = 5, which is not below the best weight, so node 3 is not queued.
3. It scans node 1. Node 3 is reached again at 2, and the best weight is 4. Its key
   2 + 2 = 4 is not below 4, so node 3 is not queued.
4. The next key is 11, the key of node 6, so the search stops. The path is
   `[0, 1, 3, 4, 5]`, of weight 4.
If the search called `heuristic_fn` with the boundary node 3, node 1 would get the
heuristic 2.9 + 2 = 4.9 and the key 5.9, and the search would return the weight 5.

WHY THE RESULT IS RIGHT

These searches need weights that are not negative. A route then never gets shorter
when it goes on. So no route through a node in the queue is shorter than the queue
head, and the search can stop once the head reaches the best weight. In a
bidirectional search, every route that the search has not found is at least as long
as the sum of the two queue heads. A* gives the shortest path when the heuristic never
exceeds the real distance that is left. Example: the estimate 2 of node 2 is below its
real distance 3 to node 3. The larger of two lower bounds is a lower bound too. On a
reduced graph, the distance that is left to a destination node of the call is the
smallest sum of a distance to a boundary node and its exit distance. So a lower
bound to the destination node is also a lower bound of the distance that the search
computes. A heuristic is "consistent" when the heuristic of a node never exceeds the
weight of an edge from it plus the heuristic of the next node. The heuristic need not
be consistent: a node is then reached again by a shorter route after its scan, and the
search scans it again.

An edge whose weight is infinite is closed: no search takes it. A distance through a
closed edge is infinite, and a search keeps a new distance only when it is lower than
the present one. The bucket searches read the maximum and the median of the finite
weights only. Example: with the weight `inf` on the edge from node 2 to node 1,
`dijkstra` returns `[0, 1, 3]` and the weight 5.

`bellman_ford` and `dijkstra_negative` accept negative weights. They raise
`NegativeCycleError` when they find a cycle of negative weight. Example: with the
weight -2 on the edge from node 2 to node 1, both return `[0, 2, 1, 3]` and the weight 0.
"""

from array import array
from collections.abc import Callable, Iterable
from functools import partial
from heapq import heappop, heappush
from math import asin, ceil, cos, isfinite, sin, sqrt
from scgraph.infrastructure.array_checks import is_sorted_from_zero
from scgraph.infrastructure.build_lock import BuildLock
from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.search.errors import (
    NOT_CONNECTED_MESSAGE,
    NegativeCycleError,
    PathNotFoundError,
)
from scgraph.search.graph_utils import (
    CHSettings,
    DEFAULT_SETTLED_LIMIT,
    GRAPH_PREPARE_TARGETS,
    GRAPH_RESET_CACHE_TARGETS,
    MIN_HIGHER_LEVEL_KEPT_NODES,
    TNRSettings,
    _active_kept_search,
    _last_search_in_thread,
    GraphUtils,
    GraphModifiers,
    build_tree,
    check_hierarchy_options,
    check_length_of_tree,
    normalize_node_input,
    read_target_names,
)
from scgraph.search.contraction_hierarchies import (
    CHGraph,
    _check_hierarchy_weight,
)
from scgraph.search.transit_node_routing import TNRGraph
from scgraph.search import bmssp_search
from scgraph.search.graph_reducer import GraphReducer, algorithm
from scgraph.search.graph_reduction import (
    find_largest_and_median_finite_weight,
)

# A* computes the heuristic of a node with one call of heuristic_fn per
# destination node. Above this number of destination nodes, A* is slower than
# Dijkstra on the built-in networks. The heuristic is then the smallest exit
# distance, and the search scans the nodes in the order of Dijkstra.
_MAX_DESTINATION_NODES_WITH_HEURISTIC = 4

# Bucket ring parameters for `dijkstra_buckets` and `bidirectional_buckets`.
# `scgraph/cpp/src/bucket_ring.hpp` explains the algorithm, the ring size and
# these limits. Here, the ring keeps its exact size `ceil(max_weight / width)
# + 1` with `%` instead of rounding up to a power of two with a bit mask, and
# each query allocates fresh bucket lists instead of reusing thread-local rings.
_MAX_EDGE_WEIGHT_IN_BUCKET_WIDTHS = 65534
_MAX_START_BUCKET_NUMBER = 2**61


def _get_bucket_ring_parameters(
    largest_finite_weight: float,
    median_finite_weight: float,
    max_edge_weight: float | None,
    bucket_width: float | None,
) -> tuple[float, int]:
    """Return `(bucket_width, num_buckets)` for a bucket search.

    Same validation and width rules as `get_bucket_ring_parameters` in
    `scgraph/cpp/src/bucket_ring.hpp`.

    Raises:
        ValueError: `max_edge_weight` is not a finite number of 0 or more, or
            `bucket_width` is not a finite number greater than 0.
    """
    if max_edge_weight is not None and not (
        isfinite(max_edge_weight) and max_edge_weight >= 0
    ):
        raise ValueError(
            "max_edge_weight must be a finite number of 0 or more."
        )
    resolved_max_weight = (
        largest_finite_weight
        if max_edge_weight is None
        else max(max_edge_weight, largest_finite_weight)
    )
    if bucket_width is not None:
        if not (isfinite(bucket_width) and bucket_width > 0):
            raise ValueError(
                "bucket_width must be a finite number greater than 0."
            )
        width = float(bucket_width)
    else:
        width = 4.0 * median_finite_weight if median_finite_weight > 0 else 1.0
    width = max(
        width, ceil(resolved_max_weight) / _MAX_EDGE_WEIGHT_IN_BUCKET_WIDTHS
    )
    num_buckets = ceil(resolved_max_weight / width) + 1
    return width, num_buckets


def _get_start_bucket_number(distance: float, width: float) -> int:
    """Return the number of the bucket of a start or exit distance.

    Args:
        distance: A start distance, or an exit distance of a bidirectional
            search.
        width: The width of a bucket.

    Returns:
        The distance divided by the width, rounded down.

    Raises:
        ValueError: The number is `_MAX_START_BUCKET_NUMBER` or more.
    """
    bucket_number = distance / width
    if bucket_number >= _MAX_START_BUCKET_NUMBER:
        raise ValueError(
            "A start or exit distance of a bucket search must be below 2^61"
            " times bucket_width."
        )
    return int(bucket_number)


class GraphTrees:
    def get_shortest_path_tree(
        self,
        origin_id: int | set[int] | dict[int, int | float],
    ) -> dict:
        """
        Function:

        - Calculate the shortest path tree of a graph using Dijkstra's algorithm

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the node(s) (with optional starting distances) from which to calculate the shortest path tree

        Returns:

        - A dictionary with the following keys:
            - `origin_id`: The id of the node from which the shortest path tree was calculated
            - `predecessors`: An `array.array` of int with the id of the node before each node, on the shortest path from the origin
                - Note: The origin, and a node that no path joins to the origin, have the predecessor -1
            - `weights`: An `array.array` of float with the weight of the shortest path from the origin node to each node in the graph
                - Note: A node that no path joins to the origin has the weight float("inf")
            - Note: An array takes 12 bytes for each node, where two lists take about 70. It reads as a list. `list(tree["weights"])` gives a list, for example for the module `json`, and `numpy.asarray(tree["weights"])` copies nothing

        """
        # Input Validation
        self._input_check(origin_id=origin_id, destination_id=0)
        return self._get_shortest_path_tree(self.graph, origin_id)

    def _get_shortest_path_tree(
        self,
        graph: list[dict[int, int | float]],
        origin_id: int | set[int] | dict[int, int | float],
    ) -> dict:
        """The shortest path tree of `get_shortest_path_tree`, on `graph`."""
        origin_dict = normalize_node_input(origin_id)

        # Variable Initialization
        distance_matrix = [float("inf")] * len(graph)
        open_leaves = []
        predecessor = [-1] * len(graph)

        for oid, odist in origin_dict.items():
            distance_matrix[oid] = odist
            heappush(open_leaves, (odist, oid))

        while open_leaves:
            current_distance, current_id = heappop(open_leaves)
            if current_distance > distance_matrix[current_id]:
                continue
            for connected_id, connected_distance in graph[current_id].items():
                possible_distance = current_distance + connected_distance
                if possible_distance < distance_matrix[connected_id]:
                    distance_matrix[connected_id] = possible_distance
                    predecessor[connected_id] = current_id
                    heappush(open_leaves, (possible_distance, connected_id))

        return build_tree(origin_id, predecessor, distance_matrix)

    def get_tree_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int,
        tree_data: dict,
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Get the path from the origin node to the destination node using the provided tree_data
        - Return a list of node ids in the order they are visited as well as the weight of the path
        - If the destination node is not reachable from the origin node, return None

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id of the origin node from the graph dictionary to start the shortest path from
            - Note: Since multiple origins are possible, if the origin_id is not a predecessor node of the destination node, the closest origin will be used.
        - `destination_id`
            - Type: int
            - What: The id of the destination node from the graph dictionary to end the shortest path at
        - `tree_data`
            - Type: dict
            - What: A tree of `get_shortest_path_tree`. Its `predecessors` and `weights` can also be lists, as a JSON file gives them

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty path.
            - Default: False

        Returns:

        - A dictionary with the following keys:
            - `path`: A list of node ids in the order they are visited from the origin node to the destination node
            - `weight`: The weight of the path from the origin node to the destination node: the sum of the weights of its edges, plus the start and exit distances

        Raises:

        - `ValueError`: The origin or the destination is not in the graph, or `tree_data` is not a tree of a graph with this count of nodes
        """
        self._input_check(origin_id, destination_id)
        check_length_of_tree(tree_data, len(self.graph))
        return self._get_tree_path(
            origin_id, destination_id, tree_data, weight_only
        )

    def _get_tree_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        tree_data: dict,
        weight_only: bool = False,
    ) -> dict:
        """The path of `get_tree_path`, in a tree that has one predecessor and one
        weight for each node. The method reads the nodes of the path only."""
        origin_dict = normalize_node_input(origin_id)
        tree_orig_dict = normalize_node_input(tree_data["origin_id"])

        start_dist = 0.0
        if len(tree_orig_dict) == 1:
            tree_root = next(iter(tree_orig_dict.keys()))
            if tree_root not in origin_dict:
                raise RuntimeError(
                    "The origin node must be the same as the spanning node for this function to work."
                )
            start_dist = origin_dict[tree_root] - tree_orig_dict[tree_root]

        dest_dict = normalize_node_input(destination_id)
        best_dist = float("inf")
        best_dest_node = -1
        for did, ddist in dest_dict.items():
            if tree_data["weights"][did] < float("inf"):
                tot = start_dist + tree_data["weights"][did] + ddist
                if tot < best_dist:
                    best_dist = tot
                    best_dest_node = did

        if best_dest_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        if weight_only:
            return {"path": [], "weight": best_dist}
        predecessors = tree_data["predecessors"]
        node_count = len(predecessors)
        current_path = [best_dest_node]
        current_id = predecessors[best_dest_node]
        while current_id != -1:
            # A path longer than the graph is a cycle
            if (
                not 0 <= current_id < node_count
                or len(current_path) == node_count
            ):
                raise ValueError(
                    "The predecessors of the tree do not lead to its origin"
                )
            current_path.append(current_id)
            current_id = predecessors[current_id]
        current_path.reverse()
        return {
            "path": current_path,
            "weight": best_dist,
        }


class GraphAlgorithms:
    @staticmethod
    def _find_best_destination(
        distance_matrix: list[int | float],
        dest_dict: dict[int, int | float],
    ) -> tuple[int, int | float]:
        """The destination node with the smallest distance plus its exit distance,
        and that total. Returns -1 and infinity when no destination is reached.
        """
        best_dist = float("inf")
        best_dest_node = -1
        for did, ddist in dest_dict.items():
            cand = distance_matrix[did] + ddist
            if cand < best_dist:
                best_dist = cand
                best_dest_node = did
        return best_dest_node, best_dist

    def _get_search_result(
        self,
        best_dest_node: int,
        best_dist: float,
        predecessor: list[int],
        weight_only: bool = False,
    ) -> dict:
        """The path and the weight that a search gives. Raises
        `PathNotFoundError` when no destination was reached."""
        if best_dest_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        if weight_only:
            return {"path": [], "weight": best_dist}
        return {
            "path": self._reconstruct_path(best_dest_node, predecessor),
            "weight": best_dist,
        }

    @algorithm(_use_kept_graph=True)
    def dijkstra(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using a modified Dijkstra algorithm

        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `weight`: The weight of the path from the origin node to the destination node: the sum of the weights of its edges, plus the start and exit distances

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty `path`.
            - Default: False
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)

        # Variable Initialization
        graph = self.search_graph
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
                for connected_id, connected_distance in graph[
                    current_id
                ].items():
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
        return self._get_search_result(
            best_dest_node, best_dist, predecessor, weight_only
        )

    @algorithm(bidirectional=True, _use_kept_graph=True)
    def bidirectional_dijkstra(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using a bidirectional Dijkstra algorithm

        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `weight`: The weight of the path from the origin node to the destination node: the sum of the weights of its edges, plus the start and exit distances

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty `path`.
            - Default: False
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)

        graph = self.search_graph
        inverse_graph = self.search_inverse_graph
        num_nodes = len(graph)

        forward_dist = [float("inf")] * num_nodes
        forward_pred = [-1] * num_nodes
        forward_open = []

        backward_dist = [float("inf")] * num_nodes
        backward_pred = [-1] * num_nodes
        backward_open = []

        best_dist = float("inf")
        meeting_node = -1
        inf = float("inf")

        for oid, odist in origin_dict.items():
            forward_dist[oid] = odist
            heappush(forward_open, (odist, oid))

        for did, ddist in dest_dict.items():
            backward_dist[did] = ddist
            heappush(backward_open, (ddist, did))
            if did in origin_dict:
                cand = origin_dict[did] + ddist
                if cand < best_dist:
                    best_dist = cand
                    meeting_node = did

        node_scans = 0
        while forward_open and backward_open:
            top_fwd = forward_open[0][0]
            top_bwd = backward_open[0][0]
            if top_fwd + top_bwd >= best_dist:
                break

            if top_fwd <= top_bwd:
                cur_d, u = heappop(forward_open)
                if cur_d > forward_dist[u]:
                    continue
                node_scans += 1
                for v, w in graph[u].items():
                    new_d = cur_d + w
                    if new_d < forward_dist[v]:
                        forward_dist[v] = new_d
                        forward_pred[v] = u
                        b_d = backward_dist[v]
                        if b_d < inf:
                            total_d = new_d + b_d
                            if total_d < best_dist:
                                best_dist = total_d
                                meeting_node = v
                        if new_d + top_bwd < best_dist:
                            heappush(forward_open, (new_d, v))
            else:
                cur_d, v = heappop(backward_open)
                if cur_d > backward_dist[v]:
                    continue
                node_scans += 1
                for u, w in inverse_graph[v].items():
                    new_d = cur_d + w
                    if new_d < backward_dist[u]:
                        backward_dist[u] = new_d
                        backward_pred[u] = v
                        f_d = forward_dist[u]
                        if f_d < inf:
                            total_d = f_d + new_d
                            if total_d < best_dist:
                                best_dist = total_d
                                meeting_node = u
                        if new_d + top_fwd < best_dist:
                            heappush(backward_open, (new_d, u))

        _last_search_in_thread.node_scans = node_scans
        if meeting_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        if weight_only:
            return {"path": [], "weight": best_dist}

        forward_path = self._reconstruct_path(meeting_node, forward_pred)
        # The backward predecessors lead from the meeting node to the destination
        backward_path = self._reconstruct_path(meeting_node, backward_pred)[
            -2::-1
        ]

        return {
            "path": forward_path + backward_path,
            "weight": best_dist,
        }

    def _get_largest_and_median_finite_weight(self) -> tuple[float, float]:
        """The largest and the median finite weight of the searched graph, which
        the bucket searches read. An infinite weight closes its edge, so it does
        not count. For a reduced graph, they are numbers of its reduction: a
        search does not read every weight of a reduction. Same rule as
        Graph::get_largest_and_median_finite_weight (C++).
        """
        finite_weights = self._finite_weights
        if finite_weights is None:
            if self._reduction is not None:
                metric_id = self._reduction_metric_id
                finite_weights = (
                    self._reduction.largest_finite_weights[metric_id],
                    self._reduction.median_finite_weights[metric_id],
                )
            else:
                finite_weights = find_largest_and_median_finite_weight(
                    weight
                    for edges in self.search_graph
                    for weight in edges.values()
                )
            self._finite_weights = finite_weights
        return finite_weights

    # Pure-Python bucket searches (Dial's algorithm). See
    # `scgraph/cpp/src/bucket_ring.hpp` for the full explanation.
    @algorithm(_use_kept_graph=True)
    def dijkstra_buckets(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        max_edge_weight: float | None = None,
        *,
        bucket_width: float | None = None,
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using Dijkstra's algorithm with buckets (Dial's algorithm)
        - This is particularly efficient for graphs where most edge weights are >= 1 and the maximum edge weight is small
        - This implementation safely supports non-integer weights
        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `weight`: The weight of the path from the origin node to the destination node: the sum of the weights of its edges, plus the start and exit distances

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `max_edge_weight`
            - Type: int | float | None
            - What: A value at least as large as every edge weight. With a lower value, or None, the search uses the largest finite edge weight of the graph that it searches. The value does not change the result. Must be a finite number of 0 or more, else a ValueError is raised.
            - Default: None
        - `bucket_width`
            - Type: int | float | None
            - What: The range of distances held by one bucket. If None, 4 times the median finite edge weight of the graph (1 if that median is 0). The width is raised when needed, so that the ring (the list of buckets that the search reuses in turn) holds at most 65,536 buckets. Must be a finite number greater than 0, else a ValueError is raised. A start distance must be below 2^61 times the width, else a ValueError is raised.
            - Default: None
        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty `path`.
            - Default: False
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        # A node at an infinite distance has no bucket. On a reduced graph, a
        # boundary node gets this distance when its path to the node of the query
        # takes an edge whose weight is infinite. A caller can also give this
        # distance.
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }
        graph = self.search_graph

        largest_finite_weight, median_finite_weight = (
            self._get_largest_and_median_finite_weight()
        )
        width, num_buckets = _get_bucket_ring_parameters(
            largest_finite_weight,
            median_finite_weight,
            max_edge_weight,
            bucket_width,
        )

        # Variable Initialization
        distance_matrix = [float("inf")] * len(graph)
        predecessor = [-1] * len(graph)
        buckets = [[] for _ in range(num_buckets)]

        for oid, odist in origin_dict.items():
            distance_matrix[oid] = odist
            buckets[
                _get_start_bucket_number(odist, width) % num_buckets
            ].append(oid)

        current_bucket_number = (
            min(int(odist / width) for odist in origin_dict.values())
            if origin_dict
            else 0
        )
        nodes_in_buckets = len(origin_dict)

        best_dist = float("inf")
        best_dest_node = -1
        for did, ddist in dest_dict.items():
            if did in origin_dict:
                cand = origin_dict[did] + ddist
                if cand < best_dist:
                    best_dist = cand
                    best_dest_node = did

        node_scans = 0
        while nodes_in_buckets > 0:
            bucket_idx = current_bucket_number % num_buckets
            while not buckets[bucket_idx]:
                current_bucket_number += 1
                bucket_idx = current_bucket_number % num_buckets
                if nodes_in_buckets == 0:
                    break
                # If we've already found a path shorter than the current bucket minimum, we can exit
                if best_dist < current_bucket_number * width:
                    break

            if (
                nodes_in_buckets == 0
                or best_dist < current_bucket_number * width
            ):
                break

            # The current bucket is relaxed as one batch; nodes re-inserted into it wait
            # for the next batch
            batch = buckets[bucket_idx]
            buckets[bucket_idx] = []
            nodes_in_buckets -= len(batch)

            for current_id in batch:
                # Skip if we found a better path already (lazy removal)
                if (
                    int(distance_matrix[current_id] / width)
                    < current_bucket_number
                ):
                    continue

                if current_id in dest_dict:
                    cand = distance_matrix[current_id] + dest_dict[current_id]
                    if cand < best_dist:
                        best_dist = cand
                        best_dest_node = current_id

                node_scans += 1
                for connected_id, connected_distance in graph[
                    current_id
                ].items():
                    possible_distance = (
                        distance_matrix[current_id] + connected_distance
                    )
                    if possible_distance < distance_matrix[connected_id]:
                        distance_matrix[connected_id] = possible_distance
                        predecessor[connected_id] = current_id
                        if connected_id in dest_dict:
                            cand = possible_distance + dest_dict[connected_id]
                            if cand < best_dist:
                                best_dist = cand
                                best_dest_node = connected_id
                        if possible_distance < best_dist:
                            buckets[
                                int(possible_distance / width) % num_buckets
                            ].append(connected_id)
                            nodes_in_buckets += 1

        _last_search_in_thread.node_scans = node_scans
        return self._get_search_result(
            best_dest_node, best_dist, predecessor, weight_only
        )

    @algorithm(bidirectional=True, _use_kept_graph=True)
    def bidirectional_buckets(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        max_edge_weight: float | None = None,
        *,
        bucket_width: float | None = None,
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using a bidirectional Dijkstra algorithm with buckets (Dial's algorithm)
        - This is particularly efficient for graphs where most edge weights are >= 1 and the maximum edge weight is small
        - This implementation safely supports non-integer weights
        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `weight`: The weight of the path from the origin node to the destination node: the sum of the weights of its edges, plus the start and exit distances

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `max_edge_weight`
            - Type: int | float | None
            - What: A value at least as large as every edge weight. With a lower value, or None, the search uses the largest finite edge weight of the graph that it searches. The value does not change the result. Must be a finite number of 0 or more, else a ValueError is raised.
            - Default: None
        - `bucket_width`
            - Type: int | float | None
            - What: The range of distances held by one bucket. If None, 4 times the median finite edge weight of the graph (1 if that median is 0). The width is raised when needed, so that the ring (the list of buckets that the search reuses in turn) holds at most 65,536 buckets. Must be a finite number greater than 0, else a ValueError is raised. A start or exit distance must be below 2^61 times the width, else a ValueError is raised.
            - Default: None
        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty `path`.
            - Default: False
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        # A node at an infinite distance has no bucket. On a reduced graph, a
        # boundary node gets this distance when its path to the node of the query
        # takes an edge whose weight is infinite. A caller can also give this
        # distance.
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }

        graph = self.search_graph
        inverse_graph = self.search_inverse_graph
        num_nodes = len(graph)

        largest_finite_weight, median_finite_weight = (
            self._get_largest_and_median_finite_weight()
        )
        width, num_buckets = _get_bucket_ring_parameters(
            largest_finite_weight,
            median_finite_weight,
            max_edge_weight,
            bucket_width,
        )

        forward_dist = [float("inf")] * num_nodes
        forward_pred = [-1] * num_nodes
        forward_buckets = [[] for _ in range(num_buckets)]

        backward_dist = [float("inf")] * num_nodes
        backward_pred = [-1] * num_nodes
        backward_buckets = [[] for _ in range(num_buckets)]

        best_dist = float("inf")
        meeting_node = -1
        inf = float("inf")

        for oid, odist in origin_dict.items():
            forward_dist[oid] = odist
            forward_buckets[
                _get_start_bucket_number(odist, width) % num_buckets
            ].append(oid)

        for did, ddist in dest_dict.items():
            backward_dist[did] = ddist
            backward_buckets[
                _get_start_bucket_number(ddist, width) % num_buckets
            ].append(did)
            if did in origin_dict:
                cand = origin_dict[did] + ddist
                if cand < best_dist:
                    best_dist = cand
                    meeting_node = did

        forward_bucket_number = (
            min(int(odist / width) for odist in origin_dict.values())
            if origin_dict
            else 0
        )
        backward_bucket_number = (
            min(int(ddist / width) for ddist in dest_dict.values())
            if dest_dict
            else 0
        )
        fwd_nodes_in_buckets = len(origin_dict)
        bwd_nodes_in_buckets = len(dest_dict)

        node_scans = 0
        while fwd_nodes_in_buckets > 0 and bwd_nodes_in_buckets > 0:
            fwd_bucket_idx = forward_bucket_number % num_buckets
            while not forward_buckets[fwd_bucket_idx]:
                forward_bucket_number += 1
                fwd_bucket_idx = forward_bucket_number % num_buckets
                if fwd_nodes_in_buckets == 0:
                    break
                if (
                    forward_bucket_number + backward_bucket_number
                ) * width >= best_dist:
                    break

            bwd_bucket_idx = backward_bucket_number % num_buckets
            while not backward_buckets[bwd_bucket_idx]:
                backward_bucket_number += 1
                bwd_bucket_idx = backward_bucket_number % num_buckets
                if bwd_nodes_in_buckets == 0:
                    break
                if (
                    forward_bucket_number + backward_bucket_number
                ) * width >= best_dist:
                    break

            if (
                fwd_nodes_in_buckets == 0
                or bwd_nodes_in_buckets == 0
                or (forward_bucket_number + backward_bucket_number) * width
                >= best_dist
            ):
                break

            # The current bucket of the side with the lower cursor is relaxed as one
            # batch; nodes re-inserted into it wait for the next batch
            if forward_bucket_number <= backward_bucket_number:
                batch = forward_buckets[fwd_bucket_idx]
                forward_buckets[fwd_bucket_idx] = []
                fwd_nodes_in_buckets -= len(batch)

                for u in batch:
                    if int(forward_dist[u] / width) < forward_bucket_number:
                        continue

                    cur_d = forward_dist[u]
                    node_scans += 1
                    for v, w in graph[u].items():
                        new_d = cur_d + w
                        if new_d < forward_dist[v]:
                            forward_dist[v] = new_d
                            forward_pred[v] = u
                            b_d = backward_dist[v]
                            if b_d < inf:
                                total_d = new_d + b_d
                                if total_d < best_dist:
                                    best_dist = total_d
                                    meeting_node = v
                            if (
                                new_d + backward_bucket_number * width
                                < best_dist
                            ):
                                forward_buckets[
                                    int(new_d / width) % num_buckets
                                ].append(v)
                                fwd_nodes_in_buckets += 1
            else:
                batch = backward_buckets[bwd_bucket_idx]
                backward_buckets[bwd_bucket_idx] = []
                bwd_nodes_in_buckets -= len(batch)

                for v in batch:
                    if int(backward_dist[v] / width) < backward_bucket_number:
                        continue

                    cur_d = backward_dist[v]
                    node_scans += 1
                    for u, w in inverse_graph[v].items():
                        new_d = cur_d + w
                        if new_d < backward_dist[u]:
                            backward_dist[u] = new_d
                            backward_pred[u] = v
                            f_d = forward_dist[u]
                            if f_d < inf:
                                total_d = f_d + new_d
                                if total_d < best_dist:
                                    best_dist = total_d
                                    meeting_node = u
                            if (
                                new_d + forward_bucket_number * width
                                < best_dist
                            ):
                                backward_buckets[
                                    int(new_d / width) % num_buckets
                                ].append(u)
                                bwd_nodes_in_buckets += 1

        _last_search_in_thread.node_scans = node_scans
        if meeting_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        if weight_only:
            return {"path": [], "weight": best_dist}

        forward_path = self._reconstruct_path(meeting_node, forward_pred)
        # The backward predecessors lead from the meeting node to the destination
        backward_path = self._reconstruct_path(meeting_node, backward_pred)[
            -2::-1
        ]

        return {
            "path": forward_path + backward_path,
            "weight": best_dist,
        }

    @algorithm(_use_kept_graph=True, _accepts_negative_weights=True)
    def dijkstra_negative(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        cycle_check_iterations: int | None = None,
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using a modified Dijkstra algorithm that catches negative cycles
            - Negative cycles raise an exception if they are detected
        - Note: This algorithm is guaranteed to find the shortest path or raise an exception if a negative cycle is detected
        - Note: This algorithm requires computing the entire shortest path tree of the graph and is therefore not able to be terminated early
            - For non negative weighted graphs, it is recommended to use the `dijkstra` algorithm instead
        - Note: This should be fairly performant in general, however it does have a higher worst-case time complexity than Bellman-Ford

        - Return a dictionary of various path information including:
            - `id_path`: A list of node ids in the order they are visited
            - `path`: A list of node dictionaries (lat + long) in the order they are visited

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `cycle_check_iterations`
            - Type: int | None
            - What: The number of iterations to loop over before checking for negative cycles
            - Default: None (Then set to the number of nodes in the graph)
        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty `path`.
            - Default: False
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        graph = self.search_graph

        # Variable Initialization
        distance_matrix = [float("inf")] * len(graph)
        predecessor = [-1] * len(graph)
        open_leaves = []

        for oid, odist in origin_dict.items():
            distance_matrix[oid] = odist
            heappush(open_leaves, (odist, oid))

        # Cycle iteration Variables
        cycle_iteration = 0
        if cycle_check_iterations is None:
            cycle_check_iterations = len(graph)

        while open_leaves:
            current_distance, current_id = heappop(open_leaves)
            if current_distance == distance_matrix[current_id]:
                # Increment the cycle iteration counter and check for negative cycles if the iteration limit is reached
                cycle_iteration += 1
                if cycle_iteration >= cycle_check_iterations:
                    cycle_iteration = 0  # Reset the cycle iteration counter
                    self._check_predecessor_loop(
                        predecessor_matrix=predecessor, node_id=current_id
                    )
                for connected_id, connected_distance in graph[
                    current_id
                ].items():
                    possible_distance = current_distance + connected_distance
                    if possible_distance < distance_matrix[connected_id]:
                        distance_matrix[connected_id] = possible_distance
                        predecessor[connected_id] = current_id
                        heappush(open_leaves, (possible_distance, connected_id))

        best_dest_node, best_dist = self._find_best_destination(
            distance_matrix, dest_dict
        )
        return self._get_search_result(
            best_dest_node, best_dist, predecessor, weight_only
        )

    def a_star(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        heuristic_fn: Callable[[int, int], int | float] | None = None,
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using an A* extension of Makowski's modified Dijkstra algorithm
        - Return a dictionary of various path information including:
            - `id_path`: A list of node ids in the order they are visited
            - `path`: A list of node dictionaries (lat + long) in the order they are visited

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id of the origin node (or nodes with starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id of the destination node (or nodes with exit distances) from the graph dictionary to end the shortest path at
        - `heuristic_fn`
            - Type: function
            - What: A heuristic function that takes two node ids and returns an estimated distance between them
            - Note: If None, returns the shortest path using Dijkstra's algorithm
            - Note: The second node id is always a destination node of `destination_id`, also on a reduced graph
            - Note: The search calls the heuristic once for each pair of a node that it reaches and a destination node
            - Note: The path is the shortest one if the heuristic never exceeds the real distance between the two nodes (it is admissible). The heuristic need not be consistent
            - Note: With more than 4 destination nodes, the heuristic is not called and the search scans the nodes as Dijkstra's algorithm does
            - Default: None

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty `path`.
            - Default: False
        """
        if heuristic_fn is None:
            return self.dijkstra(
                origin_id=origin_id,
                destination_id=destination_id,
                weight_only=weight_only,
            )
        _, dest_dict = self._input_check(origin_id, destination_id)
        # The estimate reads the destination nodes of this call. On a reduced
        # graph, `_run_a_star` gets boundary nodes in their place.
        destination_items = tuple(dest_dict.items())

        def estimate_to_destination(node: int) -> int | float:
            return min(
                heuristic_fn(node, did) + ddist
                for did, ddist in destination_items
            )

        return self._run_a_star(
            origin_id,
            destination_id,
            (
                estimate_to_destination
                if len(dest_dict) <= _MAX_DESTINATION_NODES_WITH_HEURISTIC
                else None
            ),
            weight_only=weight_only,
        )

    @algorithm(_use_kept_graph=True)
    def _run_a_star(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        estimate_to_destination: Callable[[int], int | float] | None,
        weight_only: bool = False,
    ) -> dict:
        """Run the A* search of `a_star` on the search graph.

        Args:
            origin_id: The origin node, or the origin nodes with their start
                distances.
            destination_id: The destination node, or the destination nodes with
                their exit distances. On a reduced graph, `algorithm` replaces a
                reduced destination node by its boundary nodes.
            estimate_to_destination: A lower bound of the distance from a node
                to the destination, exit distance included. None calls no
                heuristic.
            weight_only: If True, the search builds no path. The result holds
                the weight and an empty path.

        Returns:
            The path and its weight, as `a_star` returns them.
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)

        # Variable Initialization
        graph = self.search_graph
        distance_matrix = [float("inf")] * len(graph)
        open_leaves = []
        predecessor = [-1] * len(graph)

        best_dist = float("inf")
        best_dest_node = -1
        for did, ddist in dest_dict.items():
            if did in origin_dict:
                cand = origin_dict[did] + ddist
                if cand < best_dist:
                    best_dist = cand
                    best_dest_node = did

        # Every route ends with an exit distance, so this distance is a lower
        # bound on every graph. The module explanation gives the example.
        smallest_exit_distance = min(dest_dict.values())
        to_orig = (
            getattr(_active_kept_search, "to_orig", None)
            if getattr(_active_kept_search, "graph", None) is self
            else None
        )

        if estimate_to_destination is None:

            def _h(_node):
                return smallest_exit_distance

        elif to_orig is None:

            def _h(node):
                return max(
                    smallest_exit_distance, estimate_to_destination(node)
                )

        else:

            def _h(node):
                prev_graph = _active_kept_search.graph
                _active_kept_search.graph = None
                try:
                    estimate = estimate_to_destination(to_orig[node])
                finally:
                    _active_kept_search.graph = prev_graph
                return max(smallest_exit_distance, estimate)

        # The heuristic of a node, computed when the search first reaches it
        node_heuristics = [0.0] * len(graph)
        inf = float("inf")

        # A queue entry holds the key of a node (its distance from the origin
        # plus its heuristic), this distance, and the node.
        for oid, odist in origin_dict.items():
            node_heuristics[oid] = _h(oid)
            distance_matrix[oid] = odist
            heappush(open_leaves, (odist + node_heuristics[oid], odist, oid))

        node_scans = 0
        while open_leaves:
            key, current_distance, current_id = heappop(open_leaves)
            # No route through a node left in the queue is shorter than its key.
            if key >= best_dist:
                break
            # A shorter distance to this node was found after this entry.
            if current_distance > distance_matrix[current_id]:
                continue
            if current_id in dest_dict:
                cand = current_distance + dest_dict[current_id]
                if cand < best_dist:
                    best_dist = cand
                    best_dest_node = current_id
            node_scans += 1
            for connected_id, connected_distance in graph[current_id].items():
                possible_distance = current_distance + connected_distance
                previous_distance = distance_matrix[connected_id]
                if possible_distance < previous_distance:
                    distance_matrix[connected_id] = possible_distance
                    predecessor[connected_id] = current_id
                    if previous_distance == inf:
                        node_heuristics[connected_id] = _h(connected_id)
                    if connected_id in dest_dict:
                        cand = possible_distance + dest_dict[connected_id]
                        if cand < best_dist:
                            best_dist = cand
                            best_dest_node = connected_id
                    connected_key = (
                        possible_distance + node_heuristics[connected_id]
                    )
                    if connected_key < best_dist:
                        heappush(
                            open_leaves,
                            (connected_key, possible_distance, connected_id),
                        )
        _last_search_in_thread.node_scans = node_scans
        return self._get_search_result(
            best_dest_node, best_dist, predecessor, weight_only
        )

    # Mark search entry points that handle reduction directly instead of
    # using `@algorithm`, so `list_graph_algorithms` finds every algorithm.
    a_star._is_graph_algorithm = True

    def _a_star_great_circle(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        latitudes: array | memoryview,
        longitudes: array | memoryview,
        radius: float,
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - A* with the great-circle (haversine) distance between nodes as its heuristic
        - Same result as `a_star` with `GeoGraph.haversine`; the C++ build computes the heuristic natively
        - Called by `GeoGraph.get_route` when `heuristic_fn` is `GeoGraph.haversine`

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id of the origin node (or nodes with starting distances)
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id of the destination node (or nodes with exit distances)
        - `latitudes`
            - Type: C-contiguous float64 buffer (e.g. `array("d")`)
            - What: The latitude of each node, in radians (at least one entry per graph node)
        - `longitudes`
            - Type: C-contiguous float64 buffer (e.g. `array("d")`)
            - What: The longitude of each node, in radians (at least one entry per graph node)
        - `radius`
            - Type: float
            - What: The bound of one radian of great circle, in the units of the graph weights
            - Note: For the metric `length` it is the earth radius. For another metric, `GeoGraph.get_route` passes the earth radius times `min_weight_per_length_unit`

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty path.
            - Default: False
        """
        if len(latitudes) < len(self.graph) or len(longitudes) < len(
            self.graph
        ):
            raise ValueError(
                "latitudes and longitudes must have an entry for every graph node"
            )

        # The formula of `scgraph.geometry.distances.haversine`. A square is `x * x` and a
        # root is `sqrt`: both are correctly rounded IEEE operations, so the C++ build
        # computes the same values. `x**2` calls `pow` of the C library, which
        # can differ in the last bit.
        def heuristic_fn(origin, destination):
            sin_half_latitude_difference = sin(
                (latitudes[destination] - latitudes[origin]) / 2
            )
            sin_half_longitude_difference = sin(
                (longitudes[destination] - longitudes[origin]) / 2
            )
            a = (
                sin_half_latitude_difference * sin_half_latitude_difference
                + cos(latitudes[origin])
                * cos(latitudes[destination])
                * (
                    sin_half_longitude_difference
                    * sin_half_longitude_difference
                )
            )
            return 2 * asin(sqrt(a)) * radius

        return self.a_star(
            origin_id=origin_id,
            destination_id=destination_id,
            heuristic_fn=heuristic_fn,
            weight_only=weight_only,
        )

    @algorithm(_use_kept_graph=True, _accepts_negative_weights=True)
    def bellman_ford(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using the Bellman-Ford algorithm
        - Return a dictionary of various path information including:
            - `id_path`: A list of node ids in the order they are visited
            - `path`: A list of node dictionaries (lat + long) in the order they are visited

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty `path`.
            - Default: False
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        graph = self.search_graph

        # Variable Initialization
        distance_matrix = [float("inf")] * len(graph)
        predecessor = [-1] * len(graph)

        for oid, odist in origin_dict.items():
            distance_matrix[oid] = odist

        len_graph = len(graph)
        for i in range(len_graph):
            updated = False
            for current_id in range(len(graph)):
                current_distance = distance_matrix[current_id]
                if current_distance == float("inf"):
                    continue
                for connected_id, connected_distance in graph[
                    current_id
                ].items():
                    possible_distance = current_distance + connected_distance
                    if possible_distance < distance_matrix[connected_id]:
                        distance_matrix[connected_id] = possible_distance
                        predecessor[connected_id] = current_id
                        updated = True
                        if i == len_graph - 1:
                            raise NegativeCycleError(
                                "Graph contains a negative weight cycle"
                            )
            if not updated:
                break
        best_dest_node, best_dist = self._find_best_destination(
            distance_matrix, dest_dict
        )
        return self._get_search_result(
            best_dest_node, best_dist, predecessor, weight_only
        )

    # Both builds take this method: `scgraph/search/bmssp_search.py` explains it.
    bmssp = bmssp_search.bmssp

    def cached_shortest_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Get the shortest path between two nodes in the graph, from the shortest path tree of the origin
        - The first query from an origin computes the tree of this origin and keeps it. A later query from this origin reads the tree
        - Use it for many queries from one origin: the first query takes longer than a search of `dijkstra`
        - The graph keeps one tree for each origin searched, until `reset_cache(["shortest_path_trees"])` or an edit of the graph. A geograph has one graph for each metric and each travel profile, and each graph keeps its own trees. No limit bounds the memory of the trees
        - Without a reduction, builds each tree with Dijkstra on the graph and reads it with get_tree_path. A tree holds one weight for each node of the graph
        - After `create_reduction()`, builds each tree on the kept graph of level 1, also when the reduction has several levels. A tree then holds one weight for each node that level 1 keeps. A tree on a higher level is smaller, but each later query then takes longer. `get_cache()` gives `inf` on each node that level 1 reduces, except on the origin. Both builds do the same
        - With several origin nodes, the call runs `dijkstra` and keeps no tree

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty path.
            - Default: False

        Returns:

        - A dictionary with the following keys:
            - `path`: A list of node ids in the order they are visited from the origin node to the destination node
            - `weight`: The weight of the path from the origin node to the destination node: the sum of the weights of its edges, plus the start and exit distances
        """
        # Input Validation
        self._input_check(origin_id=origin_id, destination_id=destination_id)
        self._ensure_reduction()

        # Main function
        if isinstance(origin_id, int):
            orig_node = origin_id
            is_single_origin = True
        elif isinstance(origin_id, set) and len(origin_id) == 1:
            orig_node = next(iter(origin_id))
            is_single_origin = True
        elif isinstance(origin_id, dict) and len(origin_id) == 1:
            orig_node = next(iter(origin_id.keys()))
            is_single_origin = True
        else:
            is_single_origin = False

        if is_single_origin:
            if self._reduction is not None:
                # A tree of the cache is on the kept graph of level 1, so a
                # later query replaces its two ends on one level only. A tree
                # on a higher level is smaller, but a later query then
                # replaces its ends on every level, and this step takes longer
                # than the read of the tree.
                return self._find_route_with_kept_trees(
                    self._kept_cache,
                    orig_node,
                    origin_id,
                    destination_id,
                    weight_only,
                    max_descent_levels=0,
                )
            if self._cache[orig_node] == 0:
                self._cache[orig_node] = self._get_shortest_path_tree(
                    self.search_graph, orig_node
                )
            return self._get_tree_path(
                origin_id=origin_id,
                destination_id=destination_id,
                tree_data=self._cache[orig_node],
                weight_only=weight_only,
            )

        return self.dijkstra(
            origin_id=origin_id,
            destination_id=destination_id,
            weight_only=weight_only,
        )

    # `run_with_reduced` gives the search the kept ids of one level, and the
    # trees belong to the graph of the caller. So the method calls
    # `run_with_reduced` itself, without the decorator `algorithm`, and this
    # mark keeps it in the list of the algorithms.
    cached_shortest_path._is_graph_algorithm = True

    def _find_route_weights(
        self,
        origin_ids: list[int],
        node_ids_of_each_destination: list[list[int]],
    ) -> list[list[float]]:
        """Return the weight of the shortest route from each origin to each
        destination, or infinity where no route joins them.

        A destination is a list of node ids, and a route may end at any of them.
        `GeoGraph.get_weight_matrix` calls this method, with the nodes of a
        junction as one destination. Example: on the graph `[{1: 2}, {2: 3}, {}]`,
        `_find_route_weights([0, 2], [[2], [1, 2]])` gives `[[5, 2], [0, 0]]`.
        The call builds its own trees: it reads no tree of the cache and adds none.
        The C++ `Graph` replaces each end once by its entries on each level
        (`scgraph/cpp/src/route_weights.cpp`). This version reads the tree of
        each origin for each pair, and gives the same weights.
        """
        return [
            [
                float("inf") if route is None else route["weight"]
                for route in self._find_routes_from_origin(
                    origin_id, node_ids_of_each_destination, weight_only=True
                )
            ]
            for origin_id in origin_ids
        ]

    def _find_paths_from_origin(
        self,
        origin_id: int,
        node_ids_of_each_destination: list[list[int]],
    ) -> list[list[int]]:
        """Return the path of the shortest route from the origin to each
        destination, or an empty list where no route joins them.

        A destination is a list of node ids, as in `_find_route_weights`. The
        call builds its own tree: it reads no tree of the cache and adds none.
        """
        return [
            [] if route is None else route["path"]
            for route in self._find_routes_from_origin(
                origin_id, node_ids_of_each_destination, weight_only=False
            )
        ]

    def _find_routes_from_origin(
        self,
        origin_id: int,
        node_ids_of_each_destination: list[list[int]],
        weight_only: bool,
    ) -> list[dict | None]:
        # The shortest route from the origin to each destination, as a
        # dictionary with `path` and `weight`, or None where no route joins them. The call builds its
        # own tree of the origin: it reads no tree of the cache and adds none.
        self._input_check(origin_id=origin_id, destination_id=origin_id)
        self._ensure_reduction()
        if self._reduction is None:
            tree = self._get_shortest_path_tree(self.search_graph, origin_id)
            find_route = partial(self._get_tree_path, tree_data=tree)
        else:
            # The call frees its tree when it returns, so the tree is on the
            # kept graph of the last level, where its build takes the least
            # time.
            find_route = partial(
                self._find_route_with_kept_trees,
                {},
                origin_id,
                max_descent_levels=-1,
            )
        routes = []
        for node_ids in node_ids_of_each_destination:
            destination_id = {node_id: 0 for node_id in node_ids}
            self._input_check(
                origin_id=origin_id, destination_id=destination_id
            )
            try:
                routes.append(
                    find_route(
                        origin_id=origin_id,
                        destination_id=destination_id,
                        weight_only=weight_only,
                    )
                )
            except PathNotFoundError:
                routes.append(None)
        return routes

    def _find_route_with_kept_trees(
        self,
        kept_trees: dict[int, dict],
        origin_node_id: int,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool,
        max_descent_levels: int,
    ) -> dict:
        """The route of `cached_shortest_path` on a reduced graph, with the trees
        of `kept_trees`: the call reads the tree of the origin there, and adds
        it when it is missing. `origin_id` holds the one node `origin_node_id`.
        The trees are on the kept graph of the level that `max_descent_levels`
        gives: 0 gives level 1, and -1 gives the last level
        (`run_with_reduced`). Every call with one `kept_trees` gives the same
        `max_descent_levels`.
        """
        start_distance = normalize_node_input(origin_id)[origin_node_id]

        def find_route_in_the_tree_of_the_origin(
            level, origin_id, destination_id, weight_only=False
        ):
            # `run_with_reduced` gives the ends in the kept ids of one level.
            # The first query from the origin builds its tree on the kept
            # graph of this level. The tree holds the distances without
            # the start distance, so that a later query from this origin can
            # give another start distance.
            tree = kept_trees.get(origin_node_id)
            if tree is None:
                tree = self._get_shortest_path_tree(
                    level.search_graph,
                    {
                        kept_id: distance - start_distance
                        for kept_id, distance in normalize_node_input(
                            origin_id
                        ).items()
                    },
                )
                kept_trees[origin_node_id] = tree
            best_kept_id, best_weight = self._find_best_destination(
                tree["weights"],
                normalize_node_input(destination_id),
            )
            return self._get_search_result(
                best_kept_id,
                start_distance + best_weight,
                tree["predecessors"],
                weight_only,
            )

        return self.run_with_reduced(
            find_route_in_the_tree_of_the_origin,
            origin_id=origin_id,
            destination_id=destination_id,
            weight_only=weight_only,
            _use_kept_graph=True,
            _max_descent_levels=max_descent_levels,
        )

    def _validate_non_negative_weights_for_hierarchy(self) -> None:
        for origin_id, row in enumerate(self.graph):
            for destination_id, weight in row.items():
                _check_hierarchy_weight(origin_id, destination_id, weight)

    def _select_hierarchy_owner(
        self,
    ) -> tuple["Graph | None", int]:
        """Return `(owner, level)` for kept-graph CH/TNR builds."""
        if self._reduction is None:
            return None, 0
        self._validate_non_negative_weights_for_hierarchy()
        self._ensure_kept_graph()
        if not self._kept_node_ids:
            return None, 0
        best_owner: "Graph" = self
        best_level = 1

        cur: "Graph" = self
        cur_level = 1
        while (
            cur._second_level_graph is not None
            and cur._second_level_graph._reduction is not None
        ):
            nxt = cur._second_level_graph
            nxt._ensure_kept_graph()
            cur_level += 1
            nxt_kept = nxt._kept_node_ids
            if len(nxt_kept) < MIN_HIGHER_LEVEL_KEPT_NODES:
                break
            best_owner = nxt
            best_level = cur_level
            cur = nxt
        return best_owner, best_level

    def _build_ch_hierarchy(self) -> CHGraph:
        """Build the CH hierarchy from `_ch_settings`, after ensuring any
        configured reduction is ready."""
        self._ensure_reduction()
        settings = self._ch_settings
        try:
            owner, level = self._select_hierarchy_owner()
            # The level comes before the hierarchy, because another thread can
            # read the hierarchy as soon as it is set
            self._ch_hierarchy_level = level
            if owner is not None:
                self._ch_graph = CHGraph(
                    graph=owner._kept_graph,
                    settled_limit=settings.settled_limit,
                    # The heuristic gets the id of a node in the hierarchy.
                    heuristic_fn=settings.heuristic_fn,
                )
                return self._ch_graph
            self._ch_graph = CHGraph(
                graph=self.search_graph,
                inverse_graph=self.search_inverse_graph,
                settled_limit=settings.settled_limit,
                heuristic_fn=self.wrap_heuristic(settings.heuristic_fn),
            )
        except Exception:
            self._ch_settings = None
            self._ch_graph = None
            self._ch_hierarchy_level = 0
            raise
        return self._ch_graph

    def _build_tnr_hierarchy(self) -> TNRGraph:
        """Build the TNR hierarchy from `_tnr_settings`, after ensuring any
        configured reduction is ready."""
        self._ensure_reduction()
        settings = self._tnr_settings
        try:
            owner, level = self._select_hierarchy_owner()
            self._tnr_hierarchy_level = level
            if owner is not None:
                n_transit = min(
                    settings.num_transit_nodes,
                    max(1, len(owner._kept_node_ids)),
                )
                self._tnr_graph = TNRGraph(
                    graph=owner._kept_graph,
                    settled_limit=settings.settled_limit,
                    num_transit_nodes=n_transit,
                    # The heuristic gets the id of a node in the hierarchy.
                    heuristic_fn=settings.heuristic_fn,
                )
                return self._tnr_graph
            self._tnr_graph = TNRGraph(
                graph=self.search_graph,
                inverse_graph=self.search_inverse_graph,
                settled_limit=settings.settled_limit,
                num_transit_nodes=self._limit_transit_nodes(
                    settings.num_transit_nodes
                ),
                heuristic_fn=self.wrap_heuristic(settings.heuristic_fn),
            )
        except Exception:
            self._tnr_settings = None
            self._tnr_graph = None
            self._tnr_hierarchy_level = 0
            raise
        return self._tnr_graph

    @property
    def _has_ch_settings(self) -> bool:
        return self._ch_settings is not None

    @property
    def _has_tnr_settings(self) -> bool:
        return self._tnr_settings is not None

    def create_contraction_hierarchy(
        self,
        *,
        heuristic_fn: Callable[[CHGraph, int], int | float] | None = None,
        ch_graph_kwargs: dict | None = None,
        settled_limit: int = DEFAULT_SETTLED_LIMIT,
        lazy: bool = False,
    ) -> CHGraph | None:
        """
        Function:

        - Configure and optionally build a Contraction Hierarchies (CH) hierarchy for this graph.
        - The graph keeps these settings across edits and `reset_cache()`. After an edit, the next `contraction_hierarchy()` search or `prepare()` builds the hierarchy again with the same settings.
        - Call `remove_contraction_hierarchy()` to drop the hierarchy and forget its settings.
        - Calling this method again with the same settings keeps an existing hierarchy.
        - On a reduced graph, the returned hierarchy holds the kept nodes only, numbered from 0. Query it through `contraction_hierarchy()` of the graph, which takes the node ids of the graph.

        Optional Arguments:

        - `heuristic_fn`:
            - Type: Callable | None
            - What: Contraction heuristic taking `(ch_graph, node_id)` and returning an importance, or None for the default heuristic. On a reduced graph, `node_id` is the id of the node in the returned hierarchy. It runs during contraction and must not read `forward_graph`, `backward_graph`, `shortcuts`, or call `search()`
            - Default: None
        - `ch_graph_kwargs`:
            - Type: dict | None
            - What: Deprecated and without effect. Pass `settled_limit` and `heuristic_fn`
            - Default: None
        - `settled_limit`:
            - Type: int
            - What: Maximum settled nodes per witness search (0 or more)
            - Default: 500
        - `lazy`:
            - Type: bool
            - What: If True, record the settings without building and return None. If False, build now and return the `CHGraph`
            - Default: False

        Returns:

        - The built `CHGraph`, or None when `lazy=True`.

        Raises:

        - `TypeError`: `settled_limit`, `heuristic_fn`, or `lazy` has a wrong type
        - `ValueError`: `settled_limit` is below 0, or the graph has a negative or NaN weight (when `lazy=False`)
        """
        if ch_graph_kwargs is not None:
            warn_deprecated(
                "`ch_graph_kwargs`",
                instead="It has no effect. Pass `settled_limit` and "
                "`heuristic_fn`.",
            )
        settled_limit, _ = check_hierarchy_options(
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
            lazy=lazy,
        )
        new_settings = CHSettings(
            heuristic_fn=heuristic_fn,
            settled_limit=settled_limit,
        )
        if self._ch_settings != new_settings:
            self._ch_settings = new_settings
            self._ch_graph = None
            self._ch_hierarchy_level = 0
        if lazy:
            return None
        if self._ch_graph is None:
            return self._build_ch_hierarchy()
        return self._ch_graph

    def remove_contraction_hierarchy(self) -> None:
        """
        Function:

        - Drop the CH hierarchy of this graph and forget its settings.
        """
        self._ch_settings = None
        self._ch_graph = None
        self._ch_hierarchy_level = 0

    def create_tnr_hierarchy(
        self,
        *,
        num_transit_nodes: int = 100,
        tnr_graph_kwargs: dict | None = None,
        settled_limit: int = DEFAULT_SETTLED_LIMIT,
        heuristic_fn: Callable[[CHGraph, int], int | float] | None = None,
        lazy: bool = False,
    ) -> TNRGraph | None:
        """
        Function:

        - Configure and optionally build a Transit Node Routing (TNR) hierarchy for this graph.
        - The graph keeps these settings across edits and `reset_cache()`. After an edit, the next `tnr()` search or `prepare()` builds the hierarchy again with the same settings.
        - Call `remove_tnr_hierarchy()` to drop the hierarchy and forget its settings.
        - Calling this method again with the same settings keeps an existing hierarchy.
        - On a reduced graph, the returned hierarchy holds the kept nodes only, numbered from 0. Query it through `tnr()` of the graph, which takes the node ids of the graph.

        Optional Arguments:

        - `num_transit_nodes`:
            - Type: int
            - What: Number of top-ranked transit nodes (0 or more). On a reduced graph, capped at the count of kept nodes
            - Default: 100
        - `tnr_graph_kwargs`:
            - Type: dict | None
            - What: Deprecated and without effect. Pass `settled_limit` and `heuristic_fn`
            - Default: None
        - `settled_limit`:
            - Type: int
            - What: Maximum settled nodes per witness search (0 or more)
            - Default: 500
        - `heuristic_fn`:
            - Type: Callable | None
            - What: Contraction heuristic taking `(ch_graph, node_id)` and returning an importance, or None for the default heuristic. On a reduced graph, `node_id` is the id of the node in the returned hierarchy. It runs during contraction and must not read `forward_graph`, `backward_graph`, `shortcuts`, or call `search()`
            - Default: None
        - `lazy`:
            - Type: bool
            - What: If True, record the settings without building and return None. If False, build now and return the `TNRGraph`
            - Default: False

        Returns:

        - The built `TNRGraph`, or None when `lazy=True`.

        Raises:

        - `TypeError`: `num_transit_nodes`, `settled_limit`, `heuristic_fn`, or `lazy` has a wrong type
        - `ValueError`: `num_transit_nodes` or `settled_limit` is below 0, or the graph has a negative or NaN weight (when `lazy=False`)
        """
        if tnr_graph_kwargs is not None:
            warn_deprecated(
                "`tnr_graph_kwargs`",
                instead="It has no effect. Pass `settled_limit` and "
                "`heuristic_fn`.",
            )
        settled_limit, normalized_transit = check_hierarchy_options(
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
            num_transit_nodes=num_transit_nodes,
            lazy=lazy,
        )
        assert normalized_transit is not None
        num_transit_nodes = normalized_transit
        new_settings = TNRSettings(
            num_transit_nodes=num_transit_nodes,
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
        )
        if self._tnr_settings != new_settings:
            self._tnr_settings = new_settings
            self._tnr_graph = None
            self._tnr_hierarchy_level = 0
        if lazy:
            return None
        if self._tnr_graph is None:
            return self._build_tnr_hierarchy()
        return self._tnr_graph

    def remove_tnr_hierarchy(self) -> None:
        """
        Function:

        - Drop the TNR hierarchy of this graph and forget its settings.
        """
        self._tnr_settings = None
        self._tnr_graph = None
        self._tnr_hierarchy_level = 0

    def tnr(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Perform a Transit Node Routing (TNR) search on the graph
        - Automatically creates the TNR hierarchy if it doesn't exist

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances)
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances)

        Optional Arguments:

        - `weight_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the weight and an empty path.
            - Default: False
        """
        self._input_check(origin_id=origin_id, destination_id=destination_id)
        self._ensure_reduction()
        if self.is_same_chain(origin_id, destination_id):
            return self._dijkstra_on_same_chain(
                origin_id, destination_id, weight_only
            )
        if self._tnr_graph is None:
            if self._tnr_settings is None:
                self._tnr_settings = TNRSettings()
            self._build_tnr_hierarchy()
        tnr_graph = self._tnr_graph
        if self._tnr_hierarchy_level > 0:
            return self.run_with_reduced(
                lambda _g, origin_id, destination_id, weight_only=False: tnr_graph.search(
                    origin_id, destination_id, weight_only=weight_only
                ),
                origin_id=origin_id,
                destination_id=destination_id,
                is_bidirectional=True,
                _max_descent_levels=self._tnr_hierarchy_level - 1,
                _use_kept_graph=True,
                weight_only=weight_only,
            )
        res = tnr_graph.search(
            origin_id, destination_id, weight_only=weight_only
        )
        res["path"] = self.expand_path(res["path"])
        return res

    tnr._is_graph_algorithm = True

    def contraction_hierarchy(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Get the shortest path between two nodes using the Contraction Hierarchies (CH) graph
        - Creates the CH graph if it doesn't exist

        Requires:

        - origin_id: The id(s) of the origin node(s) (with optional starting distances)
        - destination_id: The id(s) of the destination node(s) (with optional exit distances)

        Optional:

        - weight_only: If True, the search builds no path. The result holds the weight and an empty path.

        Returns:

        - A dictionary with 'path' and 'weight' keys containing the shortest path and its weight
        """
        self._input_check(origin_id=origin_id, destination_id=destination_id)
        self._ensure_reduction()
        if self.is_same_chain(origin_id, destination_id):
            return self._dijkstra_on_same_chain(
                origin_id, destination_id, weight_only
            )
        if self._ch_graph is None:
            if self._ch_settings is None:
                self._ch_settings = CHSettings()
            self._build_ch_hierarchy()
        ch_graph = self._ch_graph
        if self._ch_hierarchy_level > 0:
            return self.run_with_reduced(
                lambda _g, origin_id, destination_id, weight_only=False: ch_graph.search(
                    origin_id, destination_id, weight_only=weight_only
                ),
                origin_id=origin_id,
                destination_id=destination_id,
                is_bidirectional=True,
                _max_descent_levels=self._ch_hierarchy_level - 1,
                _use_kept_graph=True,
                weight_only=weight_only,
            )
        res = ch_graph.search(
            origin_id, destination_id, weight_only=weight_only
        )
        res["path"] = self.expand_path(res["path"])
        return res

    contraction_hierarchy._is_graph_algorithm = True


class Graph(
    GraphUtils, GraphModifiers, GraphTrees, GraphAlgorithms, GraphReducer
):
    algorithm = staticmethod(algorithm)

    def __init__(self, graph: list[dict[int, int | float]], validate=False):
        """
        Function:

        - Initialize a Graph object
        - Validate the input graph

        Required Arguments:

        - `graph`:
            - Type: list of dictionaries with integer keys and integer or float values
            - What: A list of dictionaries where the indicies are origin node ids and the values are dictionaries of destination node indices and graph weights
            - Note: All nodes must be included as origins in the graph regardless of if they have any connected destinations
            - Note: The Graph may keep and modify this list instead of copying it; do not modify it afterwards (use methods such as `add_edge` instead)
            - EG:
            ```
                [
                    # From London (index 0)
                    {
                        # To Paris (index 1)
                        1: 311,
                    },
                    # From Paris (index 1)
                    {
                        # To London (index 0)
                        0: 311,
                        # To Berlin (index 2)
                        2: 878,
                        # To Rome (index 3)
                        3: 1439,
                        # To Madrid (index 4)
                        4: 1053
                    },
                    # From Berlin (index 2)
                    {
                        # To Paris (index 1)
                        1: 878,
                        # To Rome (index 3)
                        3: 1181,
                    },
                    # From Rome (index 3)
                    {
                        # To Paris (index 1)
                        1: 1439,
                        # To Berlin (index 2)
                        2: 1181,
                    },
                    # From Madrid (index 4)
                    {
                        # To Paris (index 1)
                        1: 1053,
                        # To Lisbon (index 5)
                        5: 623
                    },
                    # From Lisbon (index 5)
                    {
                        # To Madrid (index 4)
                        4: 623
                    }
                ]
            ```

        Optional Arguments:

        - `validate`:
            - Type: bool
            - What: Whether to validate the input graph upon initialization
            - Default: False
        """
        self.graph = graph
        self._reduction_settings = None
        self._ch_settings = None
        self._tnr_settings = None
        self._build_lock = BuildLock()
        self.reset_cache()
        if validate:
            self.validate()

    @staticmethod
    def _from_edge_arrays(
        node_first_edge_ids: array | memoryview,
        edge_destination_node_ids: array | memoryview,
        weights: array | memoryview,
    ) -> "Graph":
        """
        Function:

        - Create a Graph from its edges stored by origin (compressed sparse rows), as in a `.scgraph` network file
        - The edges of node `u` go to `edge_destination_node_ids[node_first_edge_ids[u]:node_first_edge_ids[u + 1]]`, with the same slice of `weights`
        - `GeoGraph` calls this method: it is not in the public API and may change

        Required Arguments:

        - `node_first_edge_ids`
            - Type: sequence of ints (int32 array in the C++ backend), one per node plus one
        - `edge_destination_node_ids`
            - Type: sequence of ints (int32 array in the C++ backend), one per edge
        - `weights`
            - Type: sequence of floats (float64 array in the C++ backend), one per edge

        Note: The C++ backend reads the three arrays in place and keeps them alive: do not modify them afterwards. The pure-Python backend copies them
        """
        n = len(node_first_edge_ids) - 1
        if (
            n < 0
            or not is_sorted_from_zero(node_first_edge_ids)
            or node_first_edge_ids[-1] != len(edge_destination_node_ids)
            or len(weights) != len(edge_destination_node_ids)
        ):
            raise ValueError(
                "expected non-decreasing node_first_edge_ids from 0 to the number of edges and one weight per edge"
            )
        if len(edge_destination_node_ids) and (
            min(edge_destination_node_ids) < 0
            or max(edge_destination_node_ids) >= n
        ):
            raise ValueError("an edge goes to a node that is not in the graph")
        return Graph(
            [
                dict(
                    zip(
                        edge_destination_node_ids[start:end], weights[start:end]
                    )
                )
                for start, end in zip(
                    node_first_edge_ids, node_first_edge_ids[1:]
                )
            ]
        )

    @staticmethod
    def _reset_node_scans() -> None:
        """
        Forgets the number of node scans of the last search in this thread.
        `GeoGraph` calls this method.
        """
        _last_search_in_thread.node_scans = None

    @staticmethod
    def _get_last_node_scans() -> int | None:
        """
        Returns the number of node scans of the last search in this thread.

        - A node scan is one pass over the edges of one node. A bidirectional or bucket
          search can scan a node more than once
        - Dijkstra, A* and bucket searches count their node scans. Returns None if no
          such search ran since `_reset_node_scans`

        `GeoGraph` calls this method.
        """
        return getattr(_last_search_in_thread, "node_scans", None)

    def prepare(self, targets: Iterable[str] | None = None) -> None:
        """
        Function:

        - Build configured derived structures that are not yet built.
        - Builds only structures configured with `create_reduction()`, `create_contraction_hierarchy()`, or `create_tnr_hierarchy()` (or created implicitly by a prior `contraction_hierarchy()` or `tnr()` search).
        - Leaves already built structures unchanged. Preparing `"hierarchy"` prepares `"reduction"` first when a reduction is configured.

        Optional Arguments:

        - `targets`:
            - Type: Iterable[str] | None
            - What: Names of the structures to prepare, from `{"reduction", "hierarchy"}`. None prepares all configured structures
            - Default: None

        Returns:

        - None

        Raises:

        - `TypeError`: `targets` is a string, bytes, not iterable, or contains a non-string item
        - `ValueError`: `targets` contains an unknown target name
        """
        selected = read_target_names(targets, GRAPH_PREPARE_TARGETS)
        if not selected:
            return
        if "reduction" in selected or "hierarchy" in selected:
            self._ensure_reduction()
        if "hierarchy" in selected:
            if self._ch_settings is not None and self._ch_graph is None:
                self._build_ch_hierarchy()
            if self._tnr_settings is not None and self._tnr_graph is None:
                self._build_tnr_hierarchy()

    def reset_cache(self, targets: Iterable[str] | None = None) -> None:
        """
        Function:

        - Clear built caches in memory while keeping configured settings.
        - With `targets=None`, frees cached shortest path trees, the inverse graph, the built reduction, built hierarchies, the largest edge weight and the bucket width. In the pure-Python build, it also frees the solver that `bmssp` keeps. The C++ build keeps this solver until the next `bmssp` call.
        - With a target subset, clears only the selected caches and any caches that depend on them. Clearing `"reduction"` also clears `"hierarchy"` and `"shortest_path_trees"`.
        - Keeps settings from `create_reduction()`, `create_contraction_hierarchy()`, and `create_tnr_hierarchy()`, so the next search or `prepare()` rebuilds them lazily.

        Optional Arguments:

        - `targets`:
            - Type: Iterable[str] | None
            - What: Names of the caches to clear, from `{"reduction", "hierarchy", "shortest_path_trees"}`. None clears all built caches
            - Default: None

        Returns:

        - None

        Raises:

        - `TypeError`: `targets` is a string, bytes, not iterable, or contains a non-string item
        - `ValueError`: `targets` contains an unknown target name
        """
        selected = read_target_names(targets, GRAPH_RESET_CACHE_TARGETS)
        if not selected:
            return
        if targets is None:
            # A search on a reduced graph does not read the inverse graph, and a
            # search that needs it builds it again, as in the C++ build. Its
            # memory is free when the kernel of a reduction of several metrics runs.
            self._inverse_graph = None
        if "reduction" in selected:
            self._drop_reduction()
            bmssp_search.drop_solver_of(self)
            self._finite_weights = None
        if "hierarchy" in selected or "reduction" in selected:
            self._ch_graph = self._tnr_graph = None
            self._ch_hierarchy_level = 0
            self._tnr_hierarchy_level = 0
        if "shortest_path_trees" in selected or "reduction" in selected:
            self._kept_cache: dict[int, dict] = {}
            super().reset_cache()

    def get_cache(self) -> list[dict | None]:
        """Return the cached shortest path trees. On a reduced graph, the call
        expands each tree of the kept nodes of level 1 to a tree with one entry
        for each node of the graph, without changing the cache."""
        result = super().get_cache()
        if self._kept_cache and self._reduction is not None:
            # The trees hold the kept ids of level 1.
            kept_ids = self._kept_node_ids
            n = len(self._graph)
            for orig_node, kept_tree in self._kept_cache.items():
                full_dist = [float("inf")] * n
                full_pred = [-1] * n
                kept_dists = kept_tree["weights"]
                kept_preds = kept_tree["predecessors"]
                for k, orig in enumerate(kept_ids):
                    d = kept_dists[k]
                    full_dist[orig] = d
                    if d < float("inf"):
                        kp = kept_preds[k]
                        if kp >= 0:
                            full_pred[orig] = kept_ids[kp]
                        elif orig != orig_node:
                            full_pred[orig] = orig_node
                full_dist[orig_node] = 0.0
                result[orig_node] = build_tree(orig_node, full_pred, full_dist)
        return result

    def set_cache(self, new_cache: list[dict | int]) -> None:
        """Set the cached shortest path trees, as `GraphUtils.set_cache` does,
        and forget the trees that `cached_shortest_path` built on the kept
        nodes of a reduced graph."""
        self._kept_cache.clear()
        super().set_cache(new_cache)
