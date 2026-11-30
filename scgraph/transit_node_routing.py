"""Transit Node Routing (TNR): a contraction hierarchy with a table of distances.

WHAT IT ANSWERS

`TNRGraph.search` returns the shortest route between an origin and a destination, as
`{"path": [...], "length": ...}`, with the same inputs as `CHGraph.search`. `TNRGraph`
extends `CHGraph`. Its preprocessing first builds the hierarchy of
`contraction_hierarchies.py`, then adds the data of this module. `Graph.tnr` builds a
`TNRGraph` at its first query (`create_tnr_hierarchy`) and keeps it.

Example: take the ring of `contraction_hierarchies.py`, with edges both ways: 0-1: 2,
0-3: 3, 1-2: 6, 2-3: 7. The ranks of nodes 0 to 3 are 0, 1, 2 and 3. With
`num_transit_nodes=2`, the route from node 0 to node 2 is `[0, 1, 2]`, of length 8.

HOW THE DATA IS STORED

`transit_nodes` is the set of the `num_transit_nodes` nodes of highest rank.
`forward_access_nodes[u]` gives the access nodes of u. They are the transit nodes that
an upward search from u reaches first, with their distances. This search reads
`forward_graph` and does not go past a transit node. `backward_access_nodes[u]` does
the same on `backward_graph`, for the routes that end at u. `distance_table[(s, t)]` is
the shortest distance from the transit node s to the transit node t. A Dijkstra search
on `original_graph` from each transit node fills the table.

Example: the transit nodes are 3 and 2. `forward_access_nodes[0]` is `{3: 3, 2: 8}`,
because the upward search reaches node 2 through node 1, at 2 + 6.
`backward_access_nodes[1]` is `{3: 5, 2: 6}`. `backward_access_nodes[2]` is `{2: 0}`,
because node 2 is a transit node itself. `distance_table[(3, 2)]` is 7.

HOW A RUN GOES

1. The search adds the start distance of each origin node to the distances of its
   forward access nodes. It adds the exit distance of each destination node to the
   distances of its backward access nodes.
2. Each pair of a forward access node s and a backward access node t gives a candidate
   length, the distance to s, plus `distance_table[(s, t)]`, plus the distance from t.
   The smallest candidate is the table length.
3. The local search is the bidirectional upward search of `CHGraph`, with the table
   length as its first best length. It does not scan the edges of a transit node. It
   gives a path only when it finds a route shorter than the table length.
4. The search returns the path of the local search if there is one. Otherwise the
   table length is the answer. The table holds lengths only, so the path then comes
   from a full search of `CHGraph.search`. With `length_only=True`, the search returns
   the length and runs no full search.

Example: from 0 to 1, the best candidate is 3 + 0 + 5 = 8, through node 3 on both
sides. The local search finds the edge from 0 to 1, of length 2, and returns `[0, 1]`.
From 0 to 2, the candidates are 8 + 0 + 0 = 8 through node 2, and 3 + 7 + 0 = 10
through nodes 3 and 2. The local search reaches node 2 at 8 too, which is not shorter.
So the length is 8, and `CHGraph.search` gives the path `[0, 1, 2]`.

WHY THE RESULT IS RIGHT

Every candidate is the length of a real route, so the answer is never too short. The
hierarchy has a shortest route that goes up in rank, then down. The transit nodes have
the highest ranks, so two cases cover every such route. If its highest node is not a
transit node, every node of the route ranks below the transit nodes. The local search
then finds the route, because it never needs to scan the edges of a transit node. If its
highest node is a transit node, its upward part meets a first transit node s. Its
downward part meets a last transit node t. The access nodes give at most the length of
the route up to s, and of the route from t. The table gives the exact distance from s
to t. So the table length is not above the shortest length. Example: the shortest
route 0, 1, 2 goes up to node 2, a transit node. Here s and t are both node 2, and the
candidate 8 + 0 + 0 is the shortest length.
"""

import json
from heapq import heappush, heappop, heapify
from collections.abc import Callable
from scgraph.contraction_hierarchies import CHGraph
from scgraph.graph_utils import normalize_node_input


class TNRGraphIO:
    def save_as_tnrjson(self, filename: str) -> None:
        """
        Function:
        - Save the current TNRGraph as a JSON file

        Required Arguments:
        - `filename`
            - Type: str
            - What: The filename to save the JSON file as
            - Note: The filename must end with .tnrjson
        """
        if not filename.endswith(".tnrjson"):
            raise ValueError("Filename must end with .tnrjson")

        # Convert tuple keys in distance_table to strings for JSON
        dist_table_str = {
            f"({k[0]},{k[1]})": v for k, v in self.distance_table.items()
        }

        # Convert access node keys to strings
        f_access_str = [
            {str(k): v for k, v in d.items()} for d in self.forward_access_nodes
        ]
        b_access_str = [
            {str(k): v for k, v in d.items()}
            for d in self.backward_access_nodes
        ]

        # Shortcuts also need string keys
        shortcuts_str = {
            str(key): via_node_id for key, via_node_id in self.shortcuts.items()
        }

        with open(filename, "w") as f:
            json.dump(
                {
                    "type": "TNRGraph",
                    "nodes_count": self.nodes_count,
                    "transit_nodes": list(self.transit_nodes),
                    "distance_table": dist_table_str,
                    "forward_access_nodes": f_access_str,
                    "backward_access_nodes": b_access_str,
                    "ch_data": {
                        "ranks": self.ranks,
                        "forward_graph": self.forward_graph,
                        "backward_graph": self.backward_graph,
                        "shortcuts": shortcuts_str,
                        "original_graph": self.original_graph,
                        "nodes_count": self.nodes_count,
                    },
                },
                f,
            )

    @classmethod
    def load_from_tnrjson(cls, filename: str) -> "TNRGraph":
        """
        Function:
        - Load a TNRGraph from a JSON file

        Required Arguments:
        - `filename`
            - Type: str
            - What: The filename of the JSON file to load
        """
        if not filename.endswith(".tnrjson"):
            raise ValueError("Filename must end with .tnrjson")

        with open(filename, "r") as f:
            data = json.load(f)

        if data.get("type") != "TNRGraph":
            raise ValueError("JSON file is not a valid TNRGraph.")

        data.pop("type")
        return cls(**data)


class TNRGraphPreprocessing:
    def _compute_access_nodes(
        self,
        node_id: int,
        forward: bool,
        distances: list[float],
        visited: list[int],
    ) -> dict[int, float]:
        """
        Function:
        - Perform a restricted upward CH search to find the first transit nodes encountered
        """
        access_nodes = {}
        if node_id >= len(distances):
            distances.extend([float("inf")] * (node_id - len(distances) + 1))
        distances[node_id] = 0.0
        visited.append(node_id)
        open_leaves = [(0, node_id)]
        transit_nodes_bool = self.transit_nodes_bool
        graph = self.forward_graph if forward else self.backward_graph
        _inf = float("inf")

        while open_leaves:
            dist, current_id = heappop(open_leaves)
            if dist > distances[current_id]:
                continue

            # If we hit a transit node, we stop searching this branch
            if current_id < self.nodes_count and transit_nodes_bool[current_id]:
                if dist < access_nodes.get(current_id, _inf):
                    access_nodes[current_id] = dist
                continue

            # Check neighbors in the upward graph
            neighbors = (
                self.original_graph[current_id]
                if current_id >= self.nodes_count
                else graph[current_id]
            )
            for neighbor_id, weight in neighbors.items():
                new_dist = dist + weight
                if neighbor_id >= len(distances):
                    distances.extend(
                        [float("inf")] * (neighbor_id - len(distances) + 1)
                    )
                if new_dist < distances[neighbor_id]:
                    if distances[neighbor_id] == _inf:
                        visited.append(neighbor_id)
                    distances[neighbor_id] = new_dist
                    heappush(open_leaves, (new_dist, neighbor_id))
        return access_nodes

    def _preprocess_tnr(self, num_transit_nodes: int):
        """
        Function:
        - Perform TNR preprocessing on top of an existing CH
        """
        # 1. Select Transit Nodes (Top N by rank)
        ranked_nodes = sorted(
            range(self.nodes_count), key=lambda i: self.ranks[i], reverse=True
        )
        self.transit_nodes = set(ranked_nodes[:num_transit_nodes])

        self.transit_nodes_bool = [False] * self.nodes_count
        for tn in self.transit_nodes:
            self.transit_nodes_bool[tn] = True

        # 2. Compute Access Nodes for all nodes
        distances = [float("inf")] * self.nodes_count
        visited = []

        self.forward_access_nodes = []
        for i in range(self.nodes_count):
            self.forward_access_nodes.append(
                self._compute_access_nodes(i, True, distances, visited)
            )
            for v in visited:
                distances[v] = float("inf")
            visited.clear()

        self.backward_access_nodes = []
        for i in range(self.nodes_count):
            self.backward_access_nodes.append(
                self._compute_access_nodes(i, False, distances, visited)
            )
            for v in visited:
                distances[v] = float("inf")
            visited.clear()

        # 3. Compute Distance Table using full Dijkstra on original_graph (one tree per transit origin)
        self.distance_table = {}
        t_nodes_list = list(self.transit_nodes)
        n = len(self.original_graph)

        # Optimization: Allocate dist once outside the loop and use a visited list to reset
        # only the modified entries, bypassing the overhead of full list allocation on every run.
        dist = [float("inf")] * n
        visited = []
        for origin in t_nodes_list:
            dist[origin] = 0
            visited.append(origin)
            open_leaves = [(0, origin)]
            while open_leaves:
                d, u = heappop(open_leaves)
                if d > dist[u]:
                    continue
                for v, w in self.original_graph[u].items():
                    nd = d + w
                    if nd < dist[v]:
                        if dist[v] == float("inf"):
                            visited.append(v)
                        dist[v] = nd
                        heappush(open_leaves, (nd, v))
            for target in t_nodes_list:
                self.distance_table[(origin, target)] = dist[target]
            for v in visited:
                dist[v] = float("inf")
            visited.clear()


class TNRGraphAlgorithms:
    def _local_search(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        upper_bound: float,
        length_only: bool,
    ) -> dict | None:
        origin_dict = normalize_node_input(origin_id)
        destination_dict = normalize_node_input(destination_id)

        overlap = set(origin_dict.keys()) & set(destination_dict.keys())
        best_dist = upper_bound
        meeting_node = -1
        if overlap:
            for node in overlap:
                dist = origin_dict[node] + destination_dict[node]
                if dist < best_dist:
                    best_dist = dist
                    meeting_node = node

        forward_distances = {node: dist for node, dist in origin_dict.items()}
        forward_parent = {node: -1 for node in origin_dict}
        forward_open_leaves = [
            (dist, node) for node, dist in origin_dict.items()
        ]
        heapify(forward_open_leaves)

        backward_distances = {
            node: dist for node, dist in destination_dict.items()
        }
        backward_parent = {node: -1 for node in destination_dict}
        backward_open_leaves = [
            (dist, node) for node, dist in destination_dict.items()
        ]
        heapify(backward_open_leaves)

        while forward_open_leaves or backward_open_leaves:
            if forward_open_leaves:
                current_distance, current_id = heappop(forward_open_leaves)
                if current_distance > best_dist:
                    forward_open_leaves = []
                elif current_id not in self.transit_nodes:
                    # Optimization: Split edge relaxation loops based on node status.
                    # Since forward_graph only contains upward rank edges, we bypass rank checks completely.
                    if current_id < self.nodes_count:
                        for neighbor_id, weight in self.forward_graph[
                            current_id
                        ].items():
                            new_dist = current_distance + weight
                            if new_dist < forward_distances.get(
                                neighbor_id, float("inf")
                            ):
                                forward_distances[neighbor_id] = new_dist
                                if not length_only:
                                    forward_parent[neighbor_id] = current_id
                                heappush(
                                    forward_open_leaves, (new_dist, neighbor_id)
                                )
                                if (
                                    neighbor_id in backward_distances
                                    and new_dist
                                    + backward_distances[neighbor_id]
                                    < best_dist
                                ):
                                    best_dist = (
                                        new_dist
                                        + backward_distances[neighbor_id]
                                    )
                                    meeting_node = neighbor_id
                    else:
                        current_rank = self._get_rank(current_id)
                        for neighbor_id, weight in self.original_graph[
                            current_id
                        ].items():
                            if (
                                self._get_rank(neighbor_id) <= current_rank
                                and neighbor_id < self.nodes_count
                            ):
                                continue
                            new_dist = current_distance + weight
                            if new_dist < forward_distances.get(
                                neighbor_id, float("inf")
                            ):
                                forward_distances[neighbor_id] = new_dist
                                if not length_only:
                                    forward_parent[neighbor_id] = current_id
                                heappush(
                                    forward_open_leaves, (new_dist, neighbor_id)
                                )
                                if (
                                    neighbor_id in backward_distances
                                    and new_dist
                                    + backward_distances[neighbor_id]
                                    < best_dist
                                ):
                                    best_dist = (
                                        new_dist
                                        + backward_distances[neighbor_id]
                                    )
                                    meeting_node = neighbor_id

            if backward_open_leaves:
                current_distance, current_id = heappop(backward_open_leaves)
                if current_distance > best_dist:
                    backward_open_leaves = []
                elif current_id not in self.transit_nodes:
                    # Optimization: Split edge relaxation loops based on node status.
                    # Since backward_graph only contains upward rank edges, we bypass rank checks completely.
                    if current_id < self.nodes_count:
                        for neighbor_id, weight in self.backward_graph[
                            current_id
                        ].items():
                            new_dist = current_distance + weight
                            if new_dist < backward_distances.get(
                                neighbor_id, float("inf")
                            ):
                                backward_distances[neighbor_id] = new_dist
                                if not length_only:
                                    backward_parent[neighbor_id] = current_id
                                heappush(
                                    backward_open_leaves,
                                    (new_dist, neighbor_id),
                                )
                                if (
                                    neighbor_id in forward_distances
                                    and new_dist
                                    + forward_distances[neighbor_id]
                                    < best_dist
                                ):
                                    best_dist = (
                                        new_dist
                                        + forward_distances[neighbor_id]
                                    )
                                    meeting_node = neighbor_id
                    else:
                        current_rank = self._get_rank(current_id)
                        for neighbor_id, weight in self.original_graph[
                            current_id
                        ].items():
                            if (
                                self._get_rank(neighbor_id) <= current_rank
                                and neighbor_id < self.nodes_count
                            ):
                                continue
                            new_dist = current_distance + weight
                            if new_dist < backward_distances.get(
                                neighbor_id, float("inf")
                            ):
                                backward_distances[neighbor_id] = new_dist
                                if not length_only:
                                    backward_parent[neighbor_id] = current_id
                                heappush(
                                    backward_open_leaves,
                                    (new_dist, neighbor_id),
                                )
                                if (
                                    neighbor_id in forward_distances
                                    and new_dist
                                    + forward_distances[neighbor_id]
                                    < best_dist
                                ):
                                    best_dist = (
                                        new_dist
                                        + forward_distances[neighbor_id]
                                    )
                                    meeting_node = neighbor_id

            forward_min = (
                forward_open_leaves[0][0]
                if forward_open_leaves
                else float("inf")
            )
            backward_min = (
                backward_open_leaves[0][0]
                if backward_open_leaves
                else float("inf")
            )
            if forward_min > best_dist and backward_min > best_dist:
                break

        if length_only:
            return {"path": [], "length": best_dist}

        if meeting_node != -1:
            path = self._reconstruct_ch_path(
                origin_id,
                destination_id,
                meeting_node,
                forward_parent,
                backward_parent,
            )
            return {"path": path, "length": best_dist}

        return None

    def search(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        length_only: bool = False,
        **kwargs,
    ) -> dict:
        """
        Function:
        - Perform a TNR search with a highly pruned local CH fallback

        Raises:
        - `TypeError`: An origin or a destination, a node id or a distance has a wrong type
        - `ValueError`: A node id is not in the graph, a set or a dict is empty, or a distance is negative or NaN
        """
        origin_dict, destination_dict = self._input_check(
            origin_id, destination_id
        )

        # Access Nodes for origin/destination
        f_access = {}
        for s, d_s in origin_dict.items():
            if s < self.nodes_count:
                s_access = self.forward_access_nodes[s]
            else:
                s_access = self._compute_access_nodes(
                    s, True, [float("inf")] * self.nodes_count, []
                )
            for t_f, d_f in s_access.items():
                tot = d_s + d_f
                if tot < f_access.get(t_f, float("inf")):
                    f_access[t_f] = tot

        b_access = {}
        for t, d_t in destination_dict.items():
            if t < self.nodes_count:
                t_access = self.backward_access_nodes[t]
            else:
                t_access = self._compute_access_nodes(
                    t, False, [float("inf")] * self.nodes_count, []
                )
            for t_b, d_b in t_access.items():
                tot = d_t + d_b
                if tot < b_access.get(t_b, float("inf")):
                    b_access[t_b] = tot

        best_dist = float("inf")
        overlap = set(origin_dict.keys()) & set(destination_dict.keys())
        if overlap:
            for node in overlap:
                dist = origin_dict[node] + destination_dict[node]
                if dist < best_dist:
                    best_dist = dist

        # Global Query via Distance Table
        for t_f, d_f in f_access.items():
            for t_b, d_b in b_access.items():
                d_table = self.distance_table.get((t_f, t_b), float("inf"))
                total = d_f + d_table + d_b
                if total < best_dist:
                    best_dist = total

        # Locality Filter / Correctness Check
        if length_only:
            return self._local_search(
                origin_dict, destination_dict, best_dist, True
            ) or {"path": [], "length": best_dist}

        local_res = self._local_search(
            origin_dict, destination_dict, best_dist, False
        )
        if local_res is not None:
            return local_res

        # Reconstructing path from transit pairs is complex without unpacking tables.
        # Fall back to a standard CH search if global TNR path is needed.
        return CHGraph.search(self, origin_dict, destination_dict)


class TNRGraph(TNRGraphIO, TNRGraphPreprocessing, TNRGraphAlgorithms, CHGraph):
    def __init__(
        self,
        graph: list[dict[int, int | float]] | None = None,
        *,
        num_transit_nodes: int = 100,
        settled_limit: int = 50,
        heuristic_fn: Callable[[CHGraph, int], int | float] | None = None,
        inverse_graph: list[dict[int, int | float]] | None = None,
        **kwargs,
    ):
        """
        Function:
        - Create a Transit Node Routing Graph object

        Optional Arguments:
        - `graph`: Original graph adjacency list
        - `num_transit_nodes`: Number of top-ranked nodes to use as transit nodes
        - `heuristic_fn`: A function that takes (graph, node_id) and returns a heuristic value for node ordering. Default: None (uses `default_heuristic`)
        - `kwargs`: Used when loading from saved state
        """
        if "transit_nodes" in kwargs:
            # Loading from saved state
            self.nodes_count = kwargs.get("nodes_count")
            self.transit_nodes = set(kwargs.get("transit_nodes"))

            # Reconstruct distance_table (keys are strings like "(1,2)")
            self.distance_table = {}
            for k, v in kwargs.get("distance_table").items():
                pair = tuple(map(int, k.strip("()").split(",")))
                self.distance_table[pair] = v

            # Reconstruct access nodes
            self.forward_access_nodes = [
                {int(k): v for k, v in d.items()}
                for d in kwargs.get("forward_access_nodes")
            ]
            self.backward_access_nodes = [
                {int(k): v for k, v in d.items()}
                for d in kwargs.get("backward_access_nodes")
            ]

            # Initialize CH part
            ch_data = kwargs["ch_data"]
            # Convert graph keys to integers
            for key in ["forward_graph", "backward_graph", "original_graph"]:
                if ch_data.get(key) is not None:
                    ch_data[key] = [
                        {int(k): v for k, v in d.items()} for d in ch_data[key]
                    ]
            super().__init__(settled_limit=settled_limit, **ch_data)
            # A search from a node added after the load reads these flags
            self.transit_nodes_bool = [
                node_id in self.transit_nodes
                for node_id in range(self.nodes_count)
            ]
        else:
            # Preprocess from original graph
            super().__init__(
                settled_limit=settled_limit,
                graph=graph,
                heuristic_fn=heuristic_fn,
                inverse_graph=inverse_graph,
                **kwargs,
            )
            self._preprocess_tnr(num_transit_nodes)

    def get_shortest_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        **kwargs,
    ) -> dict:
        return self.search(origin_id, destination_id, **kwargs)
