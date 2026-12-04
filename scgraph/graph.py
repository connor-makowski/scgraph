"""Shortest path searches on a graph held in memory.

WHAT IT ANSWERS

A search of `Graph` finds the shortest route from an origin to a destination. The
origin is one node id, a set of node ids, or a dict that gives each origin node a start
distance. The destination takes the same forms, with an exit distance for each node.
A search returns `{"path": [...], "length": ...}`. The path lists the node ids from an
origin node to a destination node. The length is the start distance, plus the weights
of the edges of the path, plus the exit distance. A search raises `PathNotFoundError`
when no route exists. This text explains `dijkstra`, `dijkstra_buckets`, the two
bidirectional searches and `a_star`.

Example: in the graph `[{1: 4, 2: 1}, {3: 1}, {1: 2, 3: 5}, {}]`, node 0 has an edge of
weight 4 to node 1 and an edge of weight 1 to node 2. `dijkstra(origin_id=0,
destination_id=3)` returns the path `[0, 2, 1, 3]` and the length 4. With
`origin_id={0: 0, 2: 0.5}` and `destination_id={3: 0, 1: 2}`, it returns `[2, 1, 3]`
and 3.5.

HOW THE DATA IS STORED

`graph` is a list of dicts. `graph[u][v]` is the weight of the edge from node `u` to
node `v`. Every node from 0 to n - 1 has a dict, even a node without edges.
`inverse_graph[v][u]` is the weight of the same edge, read from its head. It is built
at its first read. The searches read `search_graph` and `search_inverse_graph`. These
are `graph` and `inverse_graph`, or the reduced graph after `reduce()`
(`graph_reducer.py`). Example: the graph above has the `inverse_graph`
`[{}, {0: 4, 2: 2}, {0: 1}, {1: 1, 2: 5}]`.

HOW A RUN GOES

Dijkstra (`dijkstra`). A priority queue holds nodes by their distance from the origin.
The search takes the closest node from the queue and scans it. A scan reads the edges
of the node, and lowers the distance of each head that the edge reaches by a shorter
route. When a destination node gets a lower distance, the search updates the best
length. The search stops when the node taken from the queue is not nearer than the
best length. Example: the search scans node 0, node 2 at distance 1, and node 1 at
distance 3. Node 1 gives node 3 the distance 4, the best length. The next entry of the
queue is at distance 4, so the search stops before it scans node 3.

Buckets (`dijkstra_buckets`). The queue is a ring of buckets. A bucket holds the nodes
whose distance falls in one range of width `bucket_width`. By default, the width is 8
times the median edge weight. The search takes the buckets in order of distance, and
scans the nodes of one bucket as one batch. These nodes are not sorted, so the search
can scan a node twice. It stops when the best length is below the lowest distance of
the current bucket. Example: with `bucket_width=2`, nodes 0 and 2 (distances 0 and 1)
are in bucket 0, node 1 (distance 3) is in bucket 1, and node 3 (distance 4) is in
bucket 2. The search stops at bucket 3, whose distances start at 6.

Bidirectional (`bidirectional_dijkstra`). A forward search runs from the origin on
`search_graph`. A backward search runs from the destination on `search_inverse_graph`.
The side whose queue head is nearer scans the next node. When one side lowers the
distance of a node that the other side has reached, the sum of the two distances is a
candidate length. The search stops when the two queue heads add up to at least the
best length. `bidirectional_buckets` applies this rule to its two current buckets.
Example: the forward search scans nodes 0 and 2, and the backward search scans node 3.
Node 1 is at 3 from the origin and at 1 from the destination, so the best length is 4.
The queue heads are then at 4 and 1, and 4 + 1 is at least 4, so the search stops.

A* (`a_star`). The key of a node is its distance from the origin plus
`heuristic_fn(node, destination)`, an estimate of the distance that is left. The queue
orders the nodes by their key. The search stops when the key taken from the queue is
not below the best length. With more than
`_MAX_DESTINATION_NODES_WITH_HEURISTIC` (4) destination nodes, the search calls no
heuristic, and it scans the nodes in the order of Dijkstra. Example: the estimates of
nodes 0 to 3 are 3, 1, 2 and 0. The search scans node 0 (key 3), node 2 (key 3) and
node 1 (key 4). The best length is then 4, and the next key is 5, so the search stops.

WHY THE RESULT IS RIGHT

These searches need weights that are not negative. A route then never gets shorter
when it goes on. So no route through a node in the queue is shorter than the queue
head, and the search can stop once the head reaches the best length. In a
bidirectional search, every route that the search has not found is at least as long
as the sum of the two queue heads. A* gives the shortest path when the heuristic never
exceeds the real distance that is left. Example: the estimate 2 of node 2 is below its
real distance 3 to node 3.

An edge whose weight is infinite is closed: no search takes it. A distance through a
closed edge is infinite, and a search keeps a new distance only when it is lower than
the present one. The bucket searches read the maximum and the median of the finite
weights only. Example: with the weight `inf` on the edge from node 2 to node 1,
`dijkstra` returns `[0, 1, 3]` and the length 5.

`bellman_ford` and `dijkstra_negative` accept negative weights. They raise
`NegativeCycleError` when they find a cycle of negative length. Example: with the
weight -2 on the edge from node 2 to node 1, both return `[0, 2, 1, 3]` and the length 0.
"""

from array import array
from collections.abc import Callable
from heapq import heappop, heappush
from math import asin, ceil, cos, isfinite, sin
from scgraph.array_checks import is_sorted_from_zero
from scgraph.deprecations import warn_deprecated
from scgraph.errors import (
    NOT_CONNECTED_MESSAGE,
    NegativeCycleError,
    PathNotFoundError,
)
from scgraph.graph_utils import (
    _last_search_in_thread,
    GraphUtils,
    GraphModifiers,
    normalize_node_input,
)
from scgraph.contraction_hierarchies import CHGraph
from scgraph.transit_node_routing import TNRGraph
from scgraph.alt_landmarks import AltLandmarks
from bmsspy import Bmssp
from scgraph.graph_reducer import GraphReducer, algorithm
from scgraph.helpers.graph_reduction import (
    find_largest_and_median_finite_weight,
)

# A* computes the heuristic of a node with one call of heuristic_fn per
# destination node. Above this number of destination nodes, A* is slower than
# Dijkstra on the built-in networks. The heuristic is then the smallest exit
# distance, and the search scans the nodes in the order of Dijkstra.
_MAX_DESTINATION_NODES_WITH_HEURISTIC = 4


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
            - `predecessors`: A list of node ids referring to the predecessor of each node given the shortest path tree
                - Note: For disconnected graphs, nodes that are not connected to the origin node will have a predecessor of None
            - `distance_matrix`: A list of distances from the origin node to each node in the graph
                - Note: For disconnected graphs, nodes that are not connected to the origin node will have a distance of float("inf")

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

        return {
            "origin_id": origin_id,
            "predecessors": predecessor,
            "distance_matrix": distance_matrix,
        }

    def get_tree_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int,
        tree_data: dict,
        length_only: bool = False,
    ) -> dict:
        """
        Function:

        - Get the path from the origin node to the destination node using the provided tree_data
        - Return a list of node ids in the order they are visited as well as the length of the path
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
            - What: The output from a tree function

        Optional Arguments:

        - `length_only`
            - Type: bool
            - What: If True, only returns the length of the path
            - Default: False

        Returns:

        - A dictionary with the following keys:
            - `path`: A list of node ids in the order they are visited from the origin node to the destination node
            - `length`: The length of the path from the origin node to the destination node
        """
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
            if tree_data["distance_matrix"][did] < float("inf"):
                tot = start_dist + tree_data["distance_matrix"][did] + ddist
                if tot < best_dist:
                    best_dist = tot
                    best_dest_node = did

        if best_dest_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        if length_only:
            return {"path": [], "length": best_dist}
        current_id = best_dest_node
        current_path = [best_dest_node]
        while current_id != -1 and tree_data["predecessors"][current_id] != -1:
            current_id = tree_data["predecessors"][current_id]
            current_path.append(current_id)
        current_path.reverse()
        return {
            "path": current_path,
            "length": best_dist,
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
    ) -> dict:
        """The path and the length that a search gives. Raises
        `PathNotFoundError` when no destination was reached."""
        if best_dest_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        return {
            "path": self._reconstruct_path(best_dest_node, predecessor),
            "length": best_dist,
        }

    @algorithm(_use_compact=True)
    def dijkstra(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using a modified Dijkstra algorithm

        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `length`: The length of the path from the origin node to the destination node

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - None
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }
        if not origin_dict or not dest_dict:
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)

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
        return self._get_search_result(best_dest_node, best_dist, predecessor)

    @algorithm(bidirectional=True, _use_compact=True)
    def bidirectional_dijkstra(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using a bidirectional Dijkstra algorithm

        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `length`: The length of the path from the origin node to the destination node

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - None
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

        forward_path = self._reconstruct_path(meeting_node, forward_pred)
        # The backward predecessors lead from the meeting node to the destination
        backward_path = self._reconstruct_path(meeting_node, backward_pred)[
            -2::-1
        ]

        return {
            "path": forward_path + backward_path,
            "length": best_dist,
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

    def _get_max_edge_weight(
        self,
        max_edge_weight: float | None,
    ) -> int:
        """Round up the maximum edge weight for bucket allocation: the given
        weight, else the largest finite weight of the searched graph."""
        if max_edge_weight is None:
            max_edge_weight = self._get_largest_and_median_finite_weight()[0]
        return ceil(max_edge_weight)

    def _get_bucket_width(
        self,
        bucket_width: float | None,
        max_edge_weight: int,
    ) -> float:
        """Width of the buckets of the bucket algorithms: the given width, else 8 times the
        median finite edge weight of the graph (1 if that median is 0), never so small that a
        bucket ring would exceed 2^16 + 1 buckets. Same rule as Graph::resolve_bucket_width
        (C++).
        """
        if bucket_width is not None:
            if not (isfinite(bucket_width) and bucket_width > 0):
                raise ValueError(
                    "bucket_width must be a finite number greater than 0."
                )
            width = float(bucket_width)
        else:
            median = self._get_largest_and_median_finite_weight()[1]
            width = 8.0 * median if median > 0 else 1.0
        return max(width, max_edge_weight / 65536)

    @algorithm(_use_compact=True)
    def dijkstra_buckets(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        max_edge_weight: float | None = None,
        *,
        bucket_width: float | None = None,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using Dijkstra's algorithm with buckets (Dial's algorithm)
        - This is particularly efficient for graphs where most edge weights are >= 1 and the maximum edge weight is small
        - This implementation safely supports non-integer weights
        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `length`: The length of the path from the origin node to the destination node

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
            - What: The maximum edge weight in the graph. If None, it will be calculated.
            - Default: None
        - `bucket_width`
            - Type: int | float | None
            - What: The range of distances held by one bucket. If None, 8 times the median finite edge weight of the graph (1 if that median is 0). The width is raised when needed, so that the ring (the list of buckets that the search reuses in turn) holds at most 65,537 buckets. Must be a finite number greater than 0, else a ValueError is raised.
            - Default: None
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }
        if not origin_dict or not dest_dict:
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        graph = self.search_graph

        max_edge_weight = self._get_max_edge_weight(max_edge_weight)
        width = self._get_bucket_width(bucket_width, max_edge_weight)

        # Variable Initialization
        distance_matrix = [float("inf")] * len(graph)
        predecessor = [-1] * len(graph)
        num_buckets = ceil(max_edge_weight / width) + 1
        buckets = [[] for _ in range(num_buckets)]

        for oid, odist in origin_dict.items():
            distance_matrix[oid] = odist
            buckets[int(odist / width) % num_buckets].append(oid)

        current_dist = (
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
            bucket_idx = current_dist % num_buckets
            while not buckets[bucket_idx]:
                current_dist += 1
                bucket_idx = current_dist % num_buckets
                if nodes_in_buckets == 0:
                    break
                # If we've already found a path shorter than the current bucket minimum, we can exit
                if best_dist < current_dist * width:
                    break

            if nodes_in_buckets == 0 or best_dist < current_dist * width:
                break

            # The current bucket is relaxed as one batch; nodes re-inserted into it wait
            # for the next batch
            batch = buckets[bucket_idx]
            buckets[bucket_idx] = []
            nodes_in_buckets -= len(batch)

            for current_id in batch:
                # Skip if we found a better path already (lazy removal)
                if int(distance_matrix[current_id] / width) < current_dist:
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
                        buckets[
                            int(possible_distance / width) % num_buckets
                        ].append(connected_id)
                        nodes_in_buckets += 1

        _last_search_in_thread.node_scans = node_scans
        return self._get_search_result(best_dest_node, best_dist, predecessor)

    @algorithm(bidirectional=True, _use_compact=True)
    def bidirectional_buckets(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        max_edge_weight: float | None = None,
        *,
        bucket_width: float | None = None,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using a bidirectional Dijkstra algorithm with buckets (Dial's algorithm)
        - This is particularly efficient for graphs where most edge weights are >= 1 and the maximum edge weight is small
        - This implementation safely supports non-integer weights
        - Return a dictionary of various path information including:
            - `path`: A list of node ids in the order they are visited
            - `length`: The length of the path from the origin node to the destination node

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
            - What: The maximum edge weight in the graph. If None, it will be calculated.
            - Default: None
        - `bucket_width`
            - Type: int | float | None
            - What: The range of distances held by one bucket. If None, 8 times the median finite edge weight of the graph (1 if that median is 0). The width is raised when needed, so that the ring (the list of buckets that the search reuses in turn) holds at most 65,537 buckets. Must be a finite number greater than 0, else a ValueError is raised.
            - Default: None
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        # A node at an infinite distance has no bucket. On a reduced graph, a
        # boundary node gets this distance when its path to the node of the query
        # takes an edge whose weight is infinite.
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }

        graph = self.search_graph
        inverse_graph = self.search_inverse_graph
        num_nodes = len(graph)

        max_edge_weight = self._get_max_edge_weight(max_edge_weight)
        width = self._get_bucket_width(bucket_width, max_edge_weight)

        num_buckets = ceil(max_edge_weight / width) + 1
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
            forward_buckets[int(odist / width) % num_buckets].append(oid)

        for did, ddist in dest_dict.items():
            backward_dist[did] = ddist
            backward_buckets[int(ddist / width) % num_buckets].append(did)
            if did in origin_dict:
                cand = origin_dict[did] + ddist
                if cand < best_dist:
                    best_dist = cand
                    meeting_node = did

        fwd_current_dist = (
            min(int(odist / width) for odist in origin_dict.values())
            if origin_dict
            else 0
        )
        bwd_current_dist = (
            min(int(ddist / width) for ddist in dest_dict.values())
            if dest_dict
            else 0
        )
        fwd_nodes_in_buckets = len(origin_dict)
        bwd_nodes_in_buckets = len(dest_dict)

        node_scans = 0
        while fwd_nodes_in_buckets > 0 and bwd_nodes_in_buckets > 0:
            fwd_bucket_idx = fwd_current_dist % num_buckets
            while not forward_buckets[fwd_bucket_idx]:
                fwd_current_dist += 1
                fwd_bucket_idx = fwd_current_dist % num_buckets
                if fwd_nodes_in_buckets == 0:
                    break
                if (fwd_current_dist + bwd_current_dist) * width >= best_dist:
                    break

            bwd_bucket_idx = bwd_current_dist % num_buckets
            while not backward_buckets[bwd_bucket_idx]:
                bwd_current_dist += 1
                bwd_bucket_idx = bwd_current_dist % num_buckets
                if bwd_nodes_in_buckets == 0:
                    break
                if (fwd_current_dist + bwd_current_dist) * width >= best_dist:
                    break

            if (
                fwd_nodes_in_buckets == 0
                or bwd_nodes_in_buckets == 0
                or (fwd_current_dist + bwd_current_dist) * width >= best_dist
            ):
                break

            # The current bucket of the side with the lower cursor is relaxed as one
            # batch; nodes re-inserted into it wait for the next batch
            if fwd_current_dist <= bwd_current_dist:
                batch = forward_buckets[fwd_bucket_idx]
                forward_buckets[fwd_bucket_idx] = []
                fwd_nodes_in_buckets -= len(batch)

                for u in batch:
                    if int(forward_dist[u] / width) < fwd_current_dist:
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
                            if new_d + bwd_current_dist * width < best_dist:
                                forward_buckets[
                                    int(new_d / width) % num_buckets
                                ].append(v)
                                fwd_nodes_in_buckets += 1
            else:
                batch = backward_buckets[bwd_bucket_idx]
                backward_buckets[bwd_bucket_idx] = []
                bwd_nodes_in_buckets -= len(batch)

                for v in batch:
                    if int(backward_dist[v] / width) < bwd_current_dist:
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
                            if new_d + fwd_current_dist * width < best_dist:
                                backward_buckets[
                                    int(new_d / width) % num_buckets
                                ].append(u)
                                bwd_nodes_in_buckets += 1

        _last_search_in_thread.node_scans = node_scans
        if meeting_node == -1 or best_dist == float("inf"):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)

        forward_path = self._reconstruct_path(meeting_node, forward_pred)
        # The backward predecessors lead from the meeting node to the destination
        backward_path = self._reconstruct_path(meeting_node, backward_pred)[
            -2::-1
        ]

        return {
            "path": forward_path + backward_path,
            "length": best_dist,
        }

    @algorithm(_use_compact=True, _allow_negative=True)
    def dijkstra_negative(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        cycle_check_iterations: int | None = None,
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
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }
        if not origin_dict or not dest_dict:
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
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
        return self._get_search_result(best_dest_node, best_dist, predecessor)

    @algorithm(_use_compact=True)
    def a_star(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        heuristic_fn: Callable[[int, int], int | float] | None = None,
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
            - Note: The path is the shortest one if the heuristic never exceeds the real distance between the two nodes
            - Note: With more than 4 destination nodes, the heuristic is not called and the search scans the nodes as Dijkstra's algorithm does
            - Default: None

        Optional Arguments:

        - None
        """
        if heuristic_fn is None:
            return self.dijkstra(
                origin_id=origin_id,
                destination_id=destination_id,
            )
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        if getattr(self, "_active_search_graph", None) is not None:
            kept_ids = self._kept_node_ids
            assert kept_ids is not None
            orig_heuristic = heuristic_fn

            def _mapped_heuristic(u: int, v: int) -> int | float:
                return orig_heuristic(kept_ids[u], kept_ids[v])

            heuristic_fn = _mapped_heuristic
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }
        if not origin_dict or not dest_dict:
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)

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

        # The heuristic of a node estimates its distance to the destination
        # point. It is the smallest sum of the estimate to a destination node
        # and the exit distance of that node.
        smallest_exit_distance = min(dest_dict.values())

        def _h(node):
            if isinstance(destination_id, int):
                return heuristic_fn(node, destination_id)
            if len(dest_dict) > _MAX_DESTINATION_NODES_WITH_HEURISTIC:
                return smallest_exit_distance
            return min(
                heuristic_fn(node, did) + ddist
                for did, ddist in dest_dict.items()
            )

        # A queue entry holds the key of a node (its distance from the origin
        # plus its heuristic), this distance, and the node.
        for oid, odist in origin_dict.items():
            distance_matrix[oid] = odist
            heappush(open_leaves, (odist + _h(oid), odist, oid))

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
                if possible_distance < distance_matrix[connected_id]:
                    distance_matrix[connected_id] = possible_distance
                    predecessor[connected_id] = current_id
                    if connected_id in dest_dict:
                        cand = possible_distance + dest_dict[connected_id]
                        if cand < best_dist:
                            best_dist = cand
                            best_dest_node = connected_id
                    connected_key = possible_distance + _h(connected_id)
                    if connected_key < best_dist:
                        heappush(
                            open_leaves,
                            (connected_key, possible_distance, connected_id),
                        )
        _last_search_in_thread.node_scans = node_scans
        return self._get_search_result(best_dest_node, best_dist, predecessor)

    def _a_star_great_circle(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        latitudes: array | memoryview,
        longitudes: array | memoryview,
        radius: float,
    ) -> dict:
        """
        Function:

        - A* with the great-circle (haversine) distance between nodes as its heuristic
        - Same result as `a_star` with `GeoGraph.haversine`; the C++ build computes the heuristic natively
        - Called by `GeoGraph.get_shortest_path` when `heuristic_fn` is `GeoGraph.haversine`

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
            - Note: For the metric `length` it is the earth radius. For another metric, `get_shortest_path` passes the earth radius times `min_weight_per_length_unit`

        Optional Arguments:

        - None
        """
        if len(latitudes) < len(self.graph) or len(longitudes) < len(
            self.graph
        ):
            raise ValueError(
                "latitudes and longitudes must have an entry for every graph node"
            )

        def heuristic_fn(origin, destination):
            a = (
                sin((latitudes[destination] - latitudes[origin]) / 2) ** 2
                + cos(latitudes[origin])
                * cos(latitudes[destination])
                * sin((longitudes[destination] - longitudes[origin]) / 2) ** 2
            )
            return 2 * asin(a**0.5) * radius

        return self.a_star(
            origin_id=origin_id,
            destination_id=destination_id,
            heuristic_fn=heuristic_fn,
        )

    @algorithm(_use_compact=True, _allow_negative=True)
    def bellman_ford(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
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

        - None
        """
        # Input Validation
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)
        origin_dict = {
            oid: odist for oid, odist in origin_dict.items() if isfinite(odist)
        }
        dest_dict = {
            did: ddist for did, ddist in dest_dict.items() if isfinite(ddist)
        }
        if not origin_dict or not dest_dict:
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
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
        return self._get_search_result(best_dest_node, best_dist, predecessor)

    @algorithm
    def bmssp(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        use_constant_degree_graph: bool = True,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph using the BMSSPy package

        - This is now a wrapper for the BMSSPy package
            - https://github.com/connor-makowski/bmsspy
            - For backwards compatibility, this function wraps around the dijkstra function if BMSSPy is not installed

        - Return a dictionary of various path information including:
            - `id_path`: A list of node ids in the order they are visited
            - `path`: A list of node dictionaries (lat + long) in the order they are visited

        Required Arguments:

        - `origin_id`
            - Type: int | set[int]
            - What: The id(s) of the origin node(s) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int
            - What: The id of the destination node from the graph dictionary to end the shortest path at
        - `use_constant_degree_graph`
            - Type: bool
            - What: Whether to convert the graph to a constant degree 2 graph prior to running the BMSSPy algorithm
            - Note: The C++ build ignores this parameter
            - Default: True

        Optional Arguments:

        - None
        """
        if isinstance(origin_id, (set, dict)) or isinstance(
            destination_id, (set, dict)
        ):
            return self.dijkstra(
                origin_id=origin_id, destination_id=destination_id
            )
        if self._bmssp_graph is None:
            self._bmssp_graph = Bmssp(
                # BMSSPy cannot round an infinite weight: it gets the rows without
                # the edges that such a weight closes.
                graph=[
                    {
                        connected_id: weight
                        for connected_id, weight in edges.items()
                        if isfinite(weight)
                    }
                    for edges in self.search_graph
                ],
                use_constant_degree_graph=use_constant_degree_graph,
            )
        try:
            output = self._bmssp_graph.solve(
                origin_id=origin_id, destination_id=destination_id
            )
        # BMSSPy raises a bare Exception when no path joins the two nodes.
        except Exception as error:  # noqa: BLE001
            if "not connected" not in str(error):
                raise
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE) from error
        return {
            "path": output["path"],
            "length": output["length"],
        }

    @algorithm
    def cached_shortest_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        length_only: bool = False,
    ) -> dict:
        """
        Function:

        - Get the shortest path between two nodes in the graph attempting to use a cached shortest path tree if available
        - If a cached shortest path tree is not available, it will compute the shortest path tree and cache it for future use if specified by `cache`
        - Builds each tree with Dijkstra on the searched graph and reads it with get_tree_path: after `reduce()`, the cached trees are those of the reduced graph (`inf` on reduced nodes), in both builds
        - Stores cached shortest path trees in a list (self._cache) where the index corresponds to the origin node id
        - Note: If you modify this graph after caching shortest path trees, the cached trees may become invalid

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Optional Arguments:

        - `length_only`
            - Type: bool
            - What: If True, only returns the length of the path
            - Default: False

        Returns:

        - A dictionary with the following keys:
            - `path`: A list of node ids in the order they are visited from the origin node to the destination node
            - `length`: The length of the path from the origin node to the destination node
        """
        # Input Validation
        self._input_check(origin_id=origin_id, destination_id=destination_id)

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
            if self._cache[orig_node] == 0:
                self._cache[orig_node] = self._get_shortest_path_tree(
                    self.search_graph, orig_node
                )
            return self.get_tree_path(
                origin_id=origin_id,
                destination_id=destination_id,
                tree_data=self._cache[orig_node],
                length_only=length_only,
            )

        res = self.dijkstra(
            origin_id=origin_id,
            destination_id=destination_id,
        )
        if length_only:
            res["path"] = []
        return res

    def create_contraction_hierarchy(
        self,
        *,
        heuristic_fn: Callable[[CHGraph, int], int | float] | None = None,
        ch_graph_kwargs: dict | None = None,
        settled_limit: int = 100,
    ) -> CHGraph:
        """
        Function:

        - Create a Contraction Hierarchies (CH) graph from the current Graph object
        - The CH graph is stored as an instance variable `self._ch_graph`

        Optional Arguments:

        - `heuristic_fn`:
            - Type: function or None
            - What: A heuristic function for CH preprocessing
            - Default: None (uses default heuristic)

        - `ch_graph_kwargs`:
            - Type: dict or None
            - What: Deprecated, with no effect. Pass `settled_limit` and `heuristic_fn`

        - `settled_limit`:
            - Type: int
            - What: The settled count limit for witness search
            - Default: 50
        """
        if ch_graph_kwargs is not None:
            warn_deprecated(
                "`ch_graph_kwargs`",
                instead="It has no effect. Pass `settled_limit` and "
                "`heuristic_fn`.",
            )
        if self._ch_graph is None:
            if self._ensure_compact_core():
                assert self._compact_reduced_graph is not None
                assert self._compact_reduced_inverse_graph is not None
                assert self._kept_node_ids is not None
                kept_ids = self._kept_node_ids
                core_heuristic = (
                    None
                    if heuristic_fn is None
                    else lambda ch, cid: heuristic_fn(ch, kept_ids[cid])
                )
                self._ch_graph = CHGraph(
                    graph=self._compact_reduced_graph,
                    inverse_graph=self._compact_reduced_inverse_graph,
                    settled_limit=settled_limit,
                    heuristic_fn=core_heuristic,
                )
                self._ch_uses_compact_core = True
            else:
                self._ch_graph = CHGraph(
                    graph=self.search_graph,
                    inverse_graph=self.search_inverse_graph,
                    settled_limit=settled_limit,
                    heuristic_fn=self.wrap_heuristic(heuristic_fn),
                )
                self._ch_uses_compact_core = False
        return self._ch_graph

    def create_tnr_hierarchy(
        self,
        *,
        num_transit_nodes: int = 100,
        tnr_graph_kwargs: dict | None = None,
        settled_limit: int = 100,
        heuristic_fn: Callable[[CHGraph, int], int | float] | None = None,
    ) -> TNRGraph:
        """
        Function:

        - Create a Transit Node Routing (TNR) graph from the current Graph object
        - The TNR graph is stored as an instance variable `self._tnr_graph`

        Optional Arguments:

        - `num_transit_nodes`:
            - Type: int
            - What: The number of transit nodes to use
                - On a reduced graph, at most the number of nodes left
            - Default: 100

        - `tnr_graph_kwargs`:
            - Type: dict or None
            - What: Deprecated, with no effect. Pass `settled_limit` and `heuristic_fn`

        - `settled_limit`:
            - Type: int
            - What: The settled count limit for witness search
            - Default: 50

        - `heuristic_fn`:
            - Type: function or None
            - What: A heuristic function for TNR/CH preprocessing
            - Default: None
        """
        if tnr_graph_kwargs is not None:
            warn_deprecated(
                "`tnr_graph_kwargs`",
                instead="It has no effect. Pass `settled_limit` and "
                "`heuristic_fn`.",
            )
        if self._tnr_graph is None:
            if self._ensure_compact_core():
                assert self._compact_reduced_graph is not None
                assert self._compact_reduced_inverse_graph is not None
                assert self._kept_node_ids is not None
                kept_ids = self._kept_node_ids
                core_heuristic = (
                    None
                    if heuristic_fn is None
                    else lambda ch, cid: heuristic_fn(ch, kept_ids[cid])
                )
                self._tnr_graph = TNRGraph(
                    graph=self._compact_reduced_graph,
                    inverse_graph=self._compact_reduced_inverse_graph,
                    settled_limit=settled_limit,
                    num_transit_nodes=self._limit_transit_nodes(
                        num_transit_nodes
                    ),
                    heuristic_fn=core_heuristic,
                )
                self._tnr_uses_compact_core = True
            else:
                self._tnr_graph = TNRGraph(
                    graph=self.search_graph,
                    inverse_graph=self.search_inverse_graph,
                    settled_limit=settled_limit,
                    num_transit_nodes=self._limit_transit_nodes(
                        num_transit_nodes
                    ),
                    heuristic_fn=self.wrap_heuristic(heuristic_fn),
                )
                self._tnr_uses_compact_core = False
        return self._tnr_graph

    def tnr(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        length_only: bool = False,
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

        - `length_only`
            - Type: bool
            - What: If True, only returns the length of the path
            - Default: False
        """
        self._input_check(origin_id=origin_id, destination_id=destination_id)

        def _run_tnr_core() -> dict:
            self.create_tnr_hierarchy()
            assert self._tnr_graph is not None
            if self._tnr_uses_compact_core:
                tnr_graph = self._tnr_graph
                return self._run_on_compact_core(
                    origin_id,
                    destination_id,
                    lambda o, d: tnr_graph.search(
                        o, d, length_only=length_only
                    ),
                    length_only=length_only,
                )
            res = self._tnr_graph.search(
                origin_id, destination_id, length_only=length_only
            )
            res["path"] = self.expand_path(res["path"])
            return res

        if self.is_same_chain(origin_id, destination_id):
            return self._resolve_same_chain(
                origin_id,
                destination_id,
                _run_tnr_core,
                lambda: self._dijkstra_on_same_chain(
                    origin_id, destination_id, length_only
                ),
                length_only=length_only,
            )
        return _run_tnr_core()

    def contraction_hierarchy(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        length_only: bool = False,
    ) -> dict:
        """
        Function:

        - Get the shortest path between two nodes using the Contraction Hierarchies (CH) graph
        - Creates the CH graph if it doesn't exist

        Requires:

        - origin_id: The id(s) of the origin node(s) (with optional starting distances)
        - destination_id: The id(s) of the destination node(s) (with optional exit distances)

        Optional:

        - length_only: If True, only returns the length of the path

        Returns:

        - A dictionary with 'path' and 'length' keys containing the shortest path and its length
        """
        self._input_check(origin_id=origin_id, destination_id=destination_id)

        def _run_ch_core() -> dict:
            self.create_contraction_hierarchy()
            assert self._ch_graph is not None
            if self._ch_uses_compact_core:
                ch_graph = self._ch_graph
                return self._run_on_compact_core(
                    origin_id,
                    destination_id,
                    lambda o, d: ch_graph.search(o, d, length_only=length_only),
                    length_only=length_only,
                )
            res = self._ch_graph.search(
                origin_id, destination_id, length_only=length_only
            )
            res["path"] = self.expand_path(res["path"])
            return res

        if self.is_same_chain(origin_id, destination_id):
            return self._resolve_same_chain(
                origin_id,
                destination_id,
                _run_ch_core,
                lambda: self._dijkstra_on_same_chain(
                    origin_id, destination_id, length_only
                ),
                length_only=length_only,
            )
        return _run_ch_core()

    def create_alt_landmarks(self, num_landmarks: int = 16) -> list[int]:
        """
        Function:

        - Precompute ALT (A*, Landmarks, and Triangle inequality) landmark distance tables on `search_graph`
        - Landmarks are allocated across weakly connected components of kept nodes using farthest-point sampling
        - Both `alt` and `bidirectional_alt` share this table and build it lazily on first use with 16 landmarks if not created beforehand

        Optional Arguments:

        - `num_landmarks`:
            - Type: int
            - What: Number of landmarks to precompute (1 or more, capped at the number of kept nodes)
            - Default: 16

        Returns:

        - A list of the chosen landmark node ids, in selection order

        Raises:

        - `TypeError`: `num_landmarks` is not an integer
        - `ValueError`: `num_landmarks` is below 1, or `search_graph` has a negative edge weight
        """
        if self._ensure_compact_core():
            assert self._compact_reduced_graph is not None
            assert self._compact_reduced_inverse_graph is not None
            assert self._kept_node_ids is not None
            self._alt_landmarks = AltLandmarks.build(
                self._compact_reduced_graph,
                self._compact_reduced_inverse_graph,
                None,
                num_landmarks,
            )
            self._alt_uses_compact_core = True
            return [
                self._kept_node_ids[cid]
                for cid in self._alt_landmarks.landmark_ids
            ]
        self._alt_landmarks = AltLandmarks.build(
            self.search_graph,
            self.search_inverse_graph,
            self.is_reduced,
            num_landmarks,
        )
        self._alt_uses_compact_core = False
        return list(self._alt_landmarks.landmark_ids)

    def alt(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes using unidirectional ALT (A*, Landmarks, and Triangle inequality)
        - Automatically creates 16 ALT landmarks on first use if `create_alt_landmarks` has not been called
        - Works on any graph with non-negative edge weights, including directed graphs, maritime detours, and multimodal metrics

        Required Arguments:

        - `origin_id`:
            - Type: int | set[int] | dict[int, int | float]
            - What: Origin node id, set of node ids, or dict of start distances
        - `destination_id`:
            - Type: int | set[int] | dict[int, int | float]
            - What: Destination node id, set of node ids, or dict of exit distances

        Returns:

        - A dictionary with `path` (list of node ids) and `length` (total path weight)
        """
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)

        def _run_alt_core() -> dict:
            if self._alt_landmarks is None:
                self.create_alt_landmarks()
            assert self._alt_landmarks is not None
            if self._alt_uses_compact_core:
                alt_landmarks = self._alt_landmarks
                compact_graph = self._compact_reduced_graph
                assert compact_graph is not None
                return self._run_on_compact_core(
                    origin_id,
                    destination_id,
                    lambda o, d: alt_landmarks.search(
                        compact_graph,
                        normalize_node_input(o),
                        normalize_node_input(d),
                    ),
                )
            return self._alt_landmarks.search(
                self.search_graph, origin_dict, dest_dict
            )

        if self.is_same_chain(origin_id, destination_id):
            return self._resolve_same_chain(
                origin_id,
                destination_id,
                _run_alt_core,
                lambda: self._dijkstra_on_same_chain(
                    origin_id, destination_id, False
                ),
                length_only=False,
            )
        return _run_alt_core()

    def bidirectional_alt(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes using bidirectional ALT with Goldberg-Harrelson average potentials
        - Automatically creates 16 ALT landmarks on first use if `create_alt_landmarks` has not been called
        - Works on any graph with non-negative edge weights, including directed graphs, maritime detours, and multimodal metrics

        Required Arguments:

        - `origin_id`:
            - Type: int | set[int] | dict[int, int | float]
            - What: Origin node id, set of node ids, or dict of start distances
        - `destination_id`:
            - Type: int | set[int] | dict[int, int | float]
            - What: Destination node id, set of node ids, or dict of exit distances

        Returns:

        - A dictionary with `path` (list of node ids) and `length` (total path weight)
        """
        origin_dict, dest_dict = self._input_check(origin_id, destination_id)

        def _run_bidir_alt_core() -> dict:
            if self._alt_landmarks is None:
                self.create_alt_landmarks()
            assert self._alt_landmarks is not None
            if self._alt_uses_compact_core:
                alt_landmarks = self._alt_landmarks
                compact_graph = self._compact_reduced_graph
                compact_inv = self._compact_reduced_inverse_graph
                assert compact_graph is not None
                assert compact_inv is not None
                return self._run_on_compact_core(
                    origin_id,
                    destination_id,
                    lambda o, d: alt_landmarks.bidirectional_search(
                        compact_graph,
                        compact_inv,
                        normalize_node_input(o),
                        normalize_node_input(d),
                    ),
                )
            return self._alt_landmarks.bidirectional_search(
                self.search_graph,
                self.search_inverse_graph,
                origin_dict,
                dest_dict,
            )

        if self.is_same_chain(origin_id, destination_id):
            return self._resolve_same_chain(
                origin_id,
                destination_id,
                _run_bidir_alt_core,
                lambda: self._dijkstra_on_same_chain(
                    origin_id, destination_id, False
                ),
                length_only=False,
            )
        return _run_bidir_alt_core()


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

    def reset_cache(self) -> None:
        super().reset_cache()
        # The hierarchies, ALT landmarks, the graph of `bmssp` and the largest
        # and the median finite weights: each one is built again at its first use
        self._ch_graph = self._tnr_graph = self._alt_landmarks = (
            self._bmssp_graph
        ) = None
        self._ch_uses_compact_core = False
        self._tnr_uses_compact_core = False
        self._alt_uses_compact_core = False
        self._finite_weights = None
        # A search on a reduced graph does not read the inverse graph, and a
        # search that needs it builds it again, as in the C++ build. Its
        # memory is free when the kernel of a reduction of several metrics runs.
        self._inverse_graph = None
        self._drop_reduction()
