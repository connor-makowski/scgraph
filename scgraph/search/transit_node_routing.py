"""Transit Node Routing (TNR): a contraction hierarchy with a table of distances.

WHAT IT ANSWERS

`TNRGraph.search` returns the shortest route between an origin and a destination, as
`{"path": [...], "weight": ...}`, with the same inputs as `CHGraph.search`. `TNRGraph`
extends `CHGraph`. Its preprocessing first builds the hierarchy of
`contraction_hierarchies.py`, then adds the data of this module. `Graph.tnr` builds a
`TNRGraph` at its first query (`create_tnr_hierarchy`) and keeps it.

Example: take the ring of `contraction_hierarchies.py`, with edges both ways: 0-1: 2,
0-3: 3, 1-2: 6, 2-3: 7. The ranks of nodes 0 to 3 are 2, 3, 0 and 1. With
`num_transit_nodes=2`, the route from node 0 to node 2 is `[0, 1, 2]`, of length 8.

HOW THE DATA IS STORED

`transit_nodes` is the set of the `num_transit_nodes` nodes of highest rank.
`forward_access_nodes[u]` gives the access nodes of u. They are the undominated transit
nodes that an upward search from u reaches first, with their distances. This search
reads `forward_graph`, applies Stall-on-Demand, and does not go past a transit node.
`backward_access_nodes[u]` does the same on `backward_graph`, for the routes that end
at u. `distance_table[(s, t)]` is the shortest distance from the transit node s to the
transit node t, computed inside the transit subgraph of the hierarchy. Each node also
stores its upward search-space cone so queries can tell when no local path can exist.

Example: the transit nodes are 1 and 0. `distance_table[(1, 0)]` is 2.
`forward_access_nodes[2]` is `{1: 6}`. The upward search from node 2 also reaches node 0
through node 3, at 7 + 3 = 10. But node 1 dominates node 0, because 6 + 2 is below 10.
`forward_access_nodes[0]` is `{0: 0}`, because node 0 is a transit node itself.

HOW A RUN GOES

1. The search adds the start distance of each origin node to the distances of its
   forward access nodes. It adds the exit distance of each destination node to the
   distances of its backward access nodes.
2. Each pair of a forward access node s and a backward access node t gives a candidate
   length, the distance to s, plus `distance_table[(s, t)]`, plus the distance from t.
   The smallest candidate is the table length.
3. If the forward and backward search-space cones intersect, the local search runs the
   bidirectional upward search of `CHGraph`, with the table length as its first best
   length. It does not scan the edges of a transit node. It gives a path only when it
   finds a route shorter than the table length. When the cones are disjoint, no local
   route can exist and the local search is skipped.
4. The search returns the path of the local search if there is one. Otherwise the
   table length is the answer. If this length is infinite, no route exists, and the
   search raises `PathNotFoundError`. With `weight_only=True`, the search returns the
   length. Otherwise it reconstructs the global path through the winning transit pair
   (using `CHGraph.search` when needed).

Example: from 0 to 2, the forward access node is node 0, at 0. The backward access node
is node 1, at 6. The only candidate is 0 + `distance_table[(0, 1)]` + 6 = 0 + 2 + 6 = 8.
The forward cone of node 0 is empty, because node 0 is a transit node. So the cones are
disjoint, and the local search is skipped. The length is 8, and path reconstruction
gives `[0, 1, 2]`.

WHY THE RESULT IS RIGHT

Every candidate is the length of a real route, so the answer is never too short. The
hierarchy has a shortest route that goes up in rank, then down. The transit nodes have
the highest ranks, so two cases cover every such route. If its highest node is not a
transit node, every node of the route ranks below the transit nodes and belongs to both
search-space cones. The cones then intersect, and the local search finds the route,
because it never needs to scan the edges of a transit node. If its highest node is a
transit node, its upward part meets a first transit node s. Its downward part meets a
last transit node t. The access nodes give at most the length of the route up to s, and
of the route from t. The table gives the exact distance from s to t. So the table length
is not above the shortest length. Example: the shortest route 0, 1, 2 goes up from node
0 to node 1, then down to node 2. Here s is node 0 and t is node 1, and the candidate
0 + 2 + 6 is the shortest length.
"""

import json
import os
from heapq import heappush, heappop, heapify
from math import isfinite
from collections.abc import Callable
from scgraph.search.contraction_hierarchies import (
    CHGraph,
    _MAX_RATIO_OF_EQUAL_LENGTHS,
)
from scgraph.search.graph_utils import (
    DEFAULT_SETTLED_LIMIT,
    check_hierarchy_options,
    check_node_id,
    check_node_input,
    normalize_node_input,
)
from scgraph.search.errors import PathNotFoundError


class TNRGraphIO:
    def save_as_tnrjson(self, filename: str | os.PathLike) -> None:
        """
        Function:
        - Save the current TNRGraph as a JSON file

        Required Arguments:
        - `filename`
            - Type: str | os.PathLike
            - What: The filename to save the JSON file as
            - Note: The filename must end with .tnrjson
        """
        filename = os.fspath(filename)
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
    def load_from_tnrjson(cls, filename: str | os.PathLike) -> "TNRGraph":
        """
        Function:
        - Load a TNRGraph from a JSON file

        Required Arguments:
        - `filename`
            - Type: str | os.PathLike
            - What: The filename of the JSON file to load

        Raises:
        - `ValueError`: The file is not a saved TNRGraph, its parts do not have `nodes_count` entries, a destination id is not a node, or a weight is negative or NaN
        - `TypeError`: A destination id or a weight of the file has a wrong type
        """
        filename = os.fspath(filename)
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
        cone_out: set[int] | None = None,
    ) -> dict[int, float]:
        """
        Function:
        - Perform a restricted upward CH search (with Stall-on-Demand) to find the first transit nodes encountered
        """
        transit_nodes_bool = self.transit_nodes_bool
        if transit_nodes_bool[node_id]:
            return {node_id: 0.0}

        access_nodes: dict[int, float] = {}
        distances[node_id] = 0.0
        visited.append(node_id)
        open_leaves = [(0.0, node_id)]
        graph = self.forward_graph if forward else self.backward_graph
        opp_graph = self.backward_graph if forward else self.forward_graph
        _inf = float("inf")

        while open_leaves:
            dist, current_id = heappop(open_leaves)
            if dist > distances[current_id]:
                continue

            # If we hit a transit node, we stop searching this branch
            if transit_nodes_bool[current_id]:
                if dist < access_nodes.get(current_id, _inf):
                    access_nodes[current_id] = dist
                continue

            stalled = False
            for nb_id, w in opp_graph[current_id].items():
                nb_d = distances[nb_id]
                if nb_d + w <= dist and nb_d < dist:
                    stalled = True
                    break
            if stalled:
                continue
            if cone_out is not None:
                cone_out.add(current_id)

            for neighbor_id, weight in graph[current_id].items():
                new_dist = dist + weight
                if new_dist < distances[neighbor_id]:
                    if distances[neighbor_id] == _inf:
                        visited.append(neighbor_id)
                    distances[neighbor_id] = new_dist
                    heappush(open_leaves, (new_dist, neighbor_id))
        return access_nodes

    def _build_transit_ch_tables(self) -> dict[tuple[int, int], float]:
        """Compute all-pairs transit distances and meeting nodes within the transit subgraph."""
        transit_nodes = self.transit_nodes
        t_list = list(transit_nodes)
        _inf = float("inf")
        up_fwd: dict[int, dict[int, float]] = {}
        up_bwd: dict[int, dict[int, float]] = {}
        self._up_fwd_parent: dict[int, dict[int, int]] = {}
        self._up_bwd_parent: dict[int, dict[int, int]] = {}
        self._transit_meeting: dict[tuple[int, int], int] = {}
        self._transit_ch_dist: dict[tuple[int, int], float] = {}

        for tn in t_list:
            f_dist = {tn: 0.0}
            f_par = {tn: -1}
            pq = [(0.0, tn)]
            while pq:
                d, u = heappop(pq)
                if d > f_dist[u]:
                    continue
                for v, w in self.forward_graph[u].items():
                    if v not in transit_nodes:
                        continue
                    nd = d + w
                    if nd < f_dist.get(v, _inf):
                        f_dist[v] = nd
                        f_par[v] = u
                        heappush(pq, (nd, v))
            up_fwd[tn] = f_dist
            self._up_fwd_parent[tn] = f_par

            b_dist = {tn: 0.0}
            b_par = {tn: -1}
            pq = [(0.0, tn)]
            while pq:
                d, v = heappop(pq)
                if d > b_dist[v]:
                    continue
                for u, w in self.backward_graph[v].items():
                    if u not in transit_nodes:
                        continue
                    nd = d + w
                    if nd < b_dist.get(u, _inf):
                        b_dist[u] = nd
                        b_par[u] = v
                        heappush(pq, (nd, u))
            up_bwd[tn] = b_dist
            self._up_bwd_parent[tn] = b_par

        for ti in t_list:
            f_row = up_fwd[ti]
            for tj in t_list:
                b_row = up_bwd[tj]
                best = _inf
                best_m = -1
                for m, df in f_row.items():
                    db = b_row.get(m)
                    if db is not None:
                        tot = df + db
                        if tot < best:
                            best = tot
                            best_m = m
                self._transit_ch_dist[(ti, tj)] = best
                self._transit_meeting[(ti, tj)] = best_m
        return dict(self._transit_ch_dist)

    def _build_locality_cones(self) -> None:
        distances = [float("inf")] * self.nodes_count
        visited: list[int] = []
        self._fwd_cone_sets: list[set[int]] = []
        self._bwd_cone_sets: list[set[int]] = []
        for i in range(self.nodes_count):
            cone_f: set[int] = set()
            self._compute_access_nodes(i, True, distances, visited, cone_f)
            self._fwd_cone_sets.append(cone_f)
            for v in visited:
                distances[v] = float("inf")
            visited.clear()

            cone_b: set[int] = set()
            self._compute_access_nodes(i, False, distances, visited, cone_b)
            self._bwd_cone_sets.append(cone_b)
            for v in visited:
                distances[v] = float("inf")
            visited.clear()

    def _prune_access(
        self, raw: dict[int, float], forward: bool
    ) -> dict[int, float]:
        dist_table = self.distance_table
        _inf = float("inf")
        pruned: dict[int, float] = {}
        for tj, dj in sorted(raw.items(), key=lambda kv: (kv[1], kv[0])):
            if forward:
                if not any(
                    di + dist_table.get((ti, tj), _inf) <= dj
                    for ti, di in pruned.items()
                ):
                    pruned[tj] = dj
            else:
                if not any(
                    dist_table.get((tj, ti), _inf) + di <= dj
                    for ti, di in pruned.items()
                ):
                    pruned[tj] = dj
        return pruned

    def _preprocess_tnr(self, num_transit_nodes: int) -> None:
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

        # 2. Compute Distance Table within the small transit subgraph
        self.distance_table = self._build_transit_ch_tables()
        _inf = float("inf")

        # 3. Compute pruned Access Nodes and exact search-space locality cones
        distances = [_inf] * self.nodes_count
        visited: list[int] = []

        self.forward_access_nodes: list[dict[int, float]] = [
            {} for _ in range(self.nodes_count)
        ]
        self.backward_access_nodes: list[dict[int, float]] = [
            {} for _ in range(self.nodes_count)
        ]
        self._fwd_cone_sets = [set() for _ in range(self.nodes_count)]
        self._bwd_cone_sets = [set() for _ in range(self.nodes_count)]

        for i in range(self.nodes_count):
            cone_f: set[int] = set()
            raw_f = self._compute_access_nodes(
                i, True, distances, visited, cone_f
            )
            self._fwd_cone_sets[i] = cone_f
            for v in visited:
                distances[v] = _inf
            visited.clear()
            self.forward_access_nodes[i] = self._prune_access(raw_f, True)

            cone_b: set[int] = set()
            raw_b = self._compute_access_nodes(
                i, False, distances, visited, cone_b
            )
            self._bwd_cone_sets[i] = cone_b
            for v in visited:
                distances[v] = _inf
            visited.clear()
            self.backward_access_nodes[i] = self._prune_access(raw_b, False)


class TNRGraphAlgorithms:
    def _local_search(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        upper_bound: float,
        weight_only: bool,
    ) -> dict | None:
        origin_dict = normalize_node_input(origin_id)
        destination_dict = normalize_node_input(destination_id)

        forward_distances = {
            node: dist for node, dist in origin_dict.items() if isfinite(dist)
        }
        backward_distances = {
            node: dist
            for node, dist in destination_dict.items()
            if isfinite(dist)
        }

        best_dist = upper_bound
        meeting_node = -1
        for node, dist_f in forward_distances.items():
            dist_b = backward_distances.get(node)
            if dist_b is not None:
                dist = dist_f + dist_b
                if dist < best_dist:
                    best_dist = dist
                    meeting_node = node

        forward_parent = {node: -1 for node in forward_distances}
        forward_open_leaves = [
            (dist, node)
            for node, dist in forward_distances.items()
            if dist < best_dist
        ]
        heapify(forward_open_leaves)

        backward_parent = {node: -1 for node in backward_distances}
        backward_open_leaves = [
            (dist, node)
            for node, dist in backward_distances.items()
            if dist < best_dist
        ]
        heapify(backward_open_leaves)

        forward_graph = self.forward_graph
        backward_graph = self.backward_graph
        transit_nodes = self.transit_nodes
        inf = float("inf")
        while forward_open_leaves or backward_open_leaves:
            forward_min = (
                forward_open_leaves[0][0] if forward_open_leaves else inf
            )
            backward_min = (
                backward_open_leaves[0][0] if backward_open_leaves else inf
            )
            if forward_min >= best_dist and backward_min >= best_dist:
                break

            if forward_open_leaves and (
                not backward_open_leaves or forward_min <= backward_min
            ):
                current_distance, current_id = heappop(forward_open_leaves)
                if current_distance > forward_distances[current_id]:
                    continue
                if current_id in transit_nodes:
                    continue
                stalled = False
                for nb_id, w in backward_graph[current_id].items():
                    nb_d = forward_distances.get(nb_id)
                    if (
                        nb_d is not None
                        and nb_d + w <= current_distance
                        and nb_d < current_distance
                    ):
                        stalled = True
                        break
                if stalled:
                    continue
                for neighbor_id, weight in forward_graph[current_id].items():
                    new_dist = current_distance + weight
                    if new_dist < forward_distances.get(neighbor_id, inf):
                        forward_distances[neighbor_id] = new_dist
                        if not weight_only:
                            forward_parent[neighbor_id] = current_id
                        b_dist = backward_distances.get(neighbor_id)
                        if b_dist is not None and new_dist + b_dist < best_dist:
                            best_dist = new_dist + b_dist
                            meeting_node = neighbor_id
                        if new_dist < best_dist:
                            heappush(
                                forward_open_leaves,
                                (new_dist, neighbor_id),
                            )
            else:
                current_distance, current_id = heappop(backward_open_leaves)
                if current_distance > backward_distances[current_id]:
                    continue
                if current_id in transit_nodes:
                    continue
                stalled = False
                for nb_id, w in forward_graph[current_id].items():
                    nb_d = backward_distances.get(nb_id)
                    if (
                        nb_d is not None
                        and nb_d + w <= current_distance
                        and nb_d < current_distance
                    ):
                        stalled = True
                        break
                if stalled:
                    continue
                for neighbor_id, weight in backward_graph[current_id].items():
                    new_dist = current_distance + weight
                    if new_dist < backward_distances.get(neighbor_id, inf):
                        backward_distances[neighbor_id] = new_dist
                        if not weight_only:
                            backward_parent[neighbor_id] = current_id
                        f_dist = forward_distances.get(neighbor_id)
                        if f_dist is not None and new_dist + f_dist < best_dist:
                            best_dist = new_dist + f_dist
                            meeting_node = neighbor_id
                        if new_dist < best_dist:
                            heappush(
                                backward_open_leaves,
                                (new_dist, neighbor_id),
                            )

        if meeting_node == -1:
            return None
        if weight_only:
            return {"path": [], "weight": best_dist}
        path = self._reconstruct_ch_path(
            origin_id,
            destination_id,
            meeting_node,
            forward_parent,
            backward_parent,
        )
        return {"path": path, "weight": best_dist}

    def _reconstruct_access_leg(
        self,
        start_node: int,
        target_transit: int,
        target_dist: float,
        forward: bool,
    ) -> list[int] | None:
        if start_node == target_transit:
            return [start_node]
        graph = self.forward_graph if forward else self.backward_graph
        transit_nodes = self.transit_nodes
        limit = target_dist * _MAX_RATIO_OF_EQUAL_LENGTHS
        dist = {start_node: 0.0}
        parent = {start_node: -1}
        pq = [(0.0, start_node)]
        inf = float("inf")
        found = False
        while pq:
            cd, u = heappop(pq)
            if cd > limit:
                break
            if cd > dist[u]:
                continue
            if u == target_transit:
                found = True
                break
            if u in transit_nodes:
                continue
            for v, w in graph[u].items():
                nd = cd + w
                if nd <= limit and nd < dist.get(v, inf):
                    dist[v] = nd
                    parent[v] = u
                    heappush(pq, (nd, v))
        if not found:
            return None
        nodes: list[int] = []
        cur = target_transit
        while cur != -1:
            nodes.append(cur)
            cur = parent[cur]
        if forward:
            nodes.reverse()
        return nodes

    def _reconstruct_transit_path(
        self,
        origin_node: int,
        tf: int,
        df: float,
        tb: int,
        db: float,
        dest_node: int,
    ) -> list[int] | None:
        meeting = self._transit_meeting.get((tf, tb), -1)
        if meeting == -1:
            return None
        ch_d = self._transit_ch_dist.get((tf, tb), float("inf"))
        tab_d = self.distance_table.get((tf, tb), float("inf"))
        if (
            ch_d > tab_d * _MAX_RATIO_OF_EQUAL_LENGTHS
            or tab_d > ch_d * _MAX_RATIO_OF_EQUAL_LENGTHS
        ):
            return None

        leg_fwd = self._reconstruct_access_leg(origin_node, tf, df, True)
        if leg_fwd is None:
            return None
        leg_bwd = self._reconstruct_access_leg(dest_node, tb, db, False)
        if leg_bwd is None:
            return None

        contracted_path = list(leg_fwd)
        if tf != tb:
            mid_fwd: list[int] = []
            cur = meeting
            f_par = self._up_fwd_parent[tf]
            while cur != tf and cur != -1:
                mid_fwd.append(cur)
                cur = f_par.get(cur, -1)
            mid_fwd.reverse()
            contracted_path.extend(mid_fwd)

            b_par = self._up_bwd_parent[tb]
            cur = b_par.get(meeting, -1)
            while cur != -1:
                contracted_path.append(cur)
                if cur == tb:
                    break
                cur = b_par.get(cur, -1)

        contracted_path.extend(leg_bwd[1:])

        path: list[int] = []
        for i in range(len(contracted_path) - 1):
            path.extend(
                self._unpack_shortcut(
                    contracted_path[i], contracted_path[i + 1]
                )
            )
        path.append(contracted_path[-1])
        return path

    def search(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Perform a TNR search with an exact search-space locality filter and a pruned local CH search.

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

        Returns:

        - A dictionary with the following keys:
            - `path`: A list of node ids representing the shortest path (empty if `weight_only=True`)
            - `weight`: The weight of the shortest path: the sum of the weights of its edges

        Raises:

        - `TypeError`: An origin or a destination, a node id or a distance has a wrong type
        - `ValueError`: A node id is not in the graph, a set or a dict is empty, or a distance is negative or NaN
        - `PathNotFoundError`: No path joins the origin to the destination, also with `weight_only=True`
        """
        origin_dict = check_node_input(origin_id, self.nodes_count, "Origin")
        destination_dict = check_node_input(
            destination_id, self.nodes_count, "Destination"
        )

        inf = float("inf")
        # Access Nodes for origin/destination: map transit_node -> (total_dist, endpoint, leg_dist)
        f_access: dict[int, tuple[float, int, float]] = {}
        for s, d_s in origin_dict.items():
            if not isfinite(d_s):
                continue
            for t_f, d_f in self.forward_access_nodes[s].items():
                tot = d_s + d_f
                prev = f_access.get(t_f)
                if prev is None or tot < prev[0]:
                    f_access[t_f] = (tot, s, d_f)

        b_access: dict[int, tuple[float, int, float]] = {}
        for t, d_t in destination_dict.items():
            if not isfinite(d_t):
                continue
            for t_b, d_b in self.backward_access_nodes[t].items():
                tot = d_t + d_b
                prev = b_access.get(t_b)
                if prev is None or tot < prev[0]:
                    b_access[t_b] = (tot, t, d_b)

        best_dist = inf
        direct_node = -1
        for node, d_s in origin_dict.items():
            if not isfinite(d_s):
                continue
            d_t = destination_dict.get(node)
            if d_t is not None and isfinite(d_t):
                dist = d_s + d_t
                if dist < best_dist:
                    best_dist = dist
                    direct_node = node

        best_tf = -1
        best_tb = -1
        distance_table = self.distance_table
        for t_f, (d_f_tot, _, _) in f_access.items():
            for t_b, (d_b_tot, _, _) in b_access.items():
                d_table = distance_table.get((t_f, t_b), inf)
                total = d_f_tot + d_table + d_b_tot
                if total < best_dist:
                    best_dist = total
                    best_tf = t_f
                    best_tb = t_b
                    direct_node = -1

        # Exact search-space locality filter: skip _local_search when cones are disjoint
        local_overlap = False
        fwd_cones = self._fwd_cone_sets
        bwd_cones = self._bwd_cone_sets
        for s, d_s in origin_dict.items():
            if not isfinite(d_s):
                continue
            cone_s = fwd_cones[s]
            if not cone_s:
                continue
            for t, d_t in destination_dict.items():
                if not isfinite(d_t):
                    continue
                if not cone_s.isdisjoint(bwd_cones[t]):
                    local_overlap = True
                    break
            if local_overlap:
                break

        if local_overlap:
            local_res = self._local_search(
                origin_dict, destination_dict, best_dist, weight_only
            )
            if local_res is not None:
                return local_res

        if not isfinite(best_dist):
            raise PathNotFoundError(
                "No path found between origin and destination"
            )
        if weight_only:
            return {"path": [], "weight": best_dist}
        if direct_node != -1:
            return {"path": [direct_node], "weight": best_dist}
        if best_tf != -1 and best_tb != -1:
            _, orig_node, leg_df = f_access[best_tf]
            _, dest_node, leg_db = b_access[best_tb]
            path = self._reconstruct_transit_path(
                orig_node, best_tf, leg_df, best_tb, leg_db, dest_node
            )
            if path is not None:
                return {"path": path, "weight": best_dist}

        return CHGraph.search(self, origin_dict, destination_dict)


class TNRGraph(TNRGraphIO, TNRGraphPreprocessing, TNRGraphAlgorithms, CHGraph):
    def __init__(
        self,
        graph: list[dict[int, int | float]] | None = None,
        *,
        num_transit_nodes: int = 100,
        settled_limit: int = DEFAULT_SETTLED_LIMIT,
        heuristic_fn: Callable[[CHGraph, int], int | float] | None = None,
        inverse_graph: list[dict[int, int | float]] | None = None,
        **kwargs,
    ):
        """
        Function:

        - Create a read-only Transit Node Routing Graph object. Edit a `Graph` or `GeoGraph` instead when the graph changes

        Optional Arguments:

        - `graph`: Original graph adjacency list
        - `num_transit_nodes`: Number of top-ranked nodes to use as transit nodes (0 or more)
        - `settled_limit`: Maximum settled nodes per witness search (0 or more)
        - `heuristic_fn`: A function that takes (graph, node_id) and returns a heuristic value for node ordering. It runs during contraction and must not read `forward_graph`, `backward_graph`, `shortcuts`, `forward_access_nodes`, `backward_access_nodes` or `distance_table`, or call `search()`. Default: None (uses `default_heuristic`)
        - `inverse_graph`: The transpose of `graph`: for each node, its incoming edges with their weights. Another graph gives wrong lengths. When None, the build computes it from `graph`
        - `kwargs`: Used when loading from saved state

        Raises:

        - `TypeError`: An option has a wrong type
        - `ValueError`: `num_transit_nodes` or `settled_limit` is below 0, a weight is negative or NaN, a saved-state array length does not match `nodes_count`, or a transit node id is not in the graph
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
            if (
                len(self.forward_access_nodes) != self.nodes_count
                or len(self.backward_access_nodes) != self.nodes_count
            ):
                raise ValueError(
                    "forward_access_nodes and backward_access_nodes must each"
                    " have nodes_count entries."
                )
            for node_id in self.transit_nodes:
                check_node_id(node_id, self.nodes_count, "Transit node")
            self.transit_nodes_bool = [
                node_id in self.transit_nodes
                for node_id in range(self.nodes_count)
            ]
            self._build_transit_ch_tables()
            self._build_locality_cones()
        else:
            settled_limit, num_transit_nodes = check_hierarchy_options(
                settled_limit=settled_limit,
                heuristic_fn=heuristic_fn,
                num_transit_nodes=num_transit_nodes,
            )
            assert num_transit_nodes is not None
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
