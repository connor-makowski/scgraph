"""Contraction Hierarchies (CH): shortest paths on a graph prepared once.

WHAT IT ANSWERS

`CHGraph.search` returns the shortest route between an origin and a destination, as
`{"path": [...], "weight": ...}`. The origin and the destination have the forms that the
searches of `Graph` accept. Each one is a node id, a set of node ids, or a dict of start
or exit distances. The search raises `PathNotFoundError` when no route exists.
`Graph.contraction_hierarchy` builds a `CHGraph` at its first query and keeps it. On an
unreduced graph, it builds from `graph`. On a reduced graph, it builds from the kept
graph of the level chosen by the rule in the docstring of `Graph.create_reduction`.

Example: four nodes form a ring, with edges both ways: 0-1: 2, 0-3: 3, 1-2: 6, 2-3: 7.
The shortest route from node 1 to node 3 is `[1, 0, 3]`, of weight 5.

HOW THE DATA IS STORED

The preprocessing contracts the nodes one at a time. To contract a node v is to remove
it from the graph that is left. For two neighbors u and w of v, the contraction adds a
shortcut when the route u, v, w may be the only shortest route from u to w. A shortcut
is an edge from u to w with the weight of this route. `ranks[v]` is the position of v in
the order of contraction, from 0. `shortcuts[(u, w)]` is the node v that the shortcut
from u to w skips. `forward_graph[u]` holds the edges from u to the nodes of higher rank,
shortcuts included. `backward_graph[w]` holds the edges into w from the nodes of higher
rank, and `backward_graph[w][u]` is the weight of the edge from u to w.

Example: the order is 2, 3, 0, 1, so `ranks` is `[2, 3, 0, 1]`. The contraction of node 2
adds no shortcut. The route 1, 0, 3, of weight 5, is shorter than the route 1, 2, 3, of
weight 13. The later contractions add no shortcut either, so `shortcuts` is `{}`.
`forward_graph[2]` is `{1: 6, 3: 7}`, and `backward_graph[0]` is `{1: 2}`.

HOW A RUN GOES

Rows. The preprocessing works on a copy of the graph, `contracting_graph`, and on its
inverse, `contracting_inverse_graph`. The row of a node is its dict of edges in one of
them. Its out row is in `contracting_graph`. Its in row is in
`contracting_inverse_graph`.

Order. The importance of a node is a number that gives its place in the order of
contraction. The node of lowest importance is contracted first. A priority queue holds
the nodes that are not contracted, by importance. The head of the queue is the node of
lowest importance in the queue. The starting importance of a node is 0.05 times its
number of edges in and out. The node at the head of the queue gets a new importance,
`heuristic_fn(self, node)`, unless its importance is up to date. If the new importance
is above the importance of the next node in the queue, the node goes back into the
queue. Otherwise, the node is contracted and gets the next rank. A contraction removes
the node from the rows of its neighbors. It also marks each neighbor for a new
importance. By default, `default_heuristic` gives the importance. Its docstring gives
the formula, with an example.

Witness search. For a node v and a route u, v, w, a witness is another route from u to w
that is not longer. An edge from u to w that is not longer is a witness. Otherwise a
hop-limited Dijkstra search from u, which avoids v and the contracted nodes, looks for
one. It goes no further than the longest route through v that it checks, and at most 6
edges of the contracting graph. It also stops after it has scanned `settled_limit` nodes
(default 500). A shortcut is added when this search finds no witness.

Query. `search` runs two Dijkstra searches that only go up in rank. The forward search
starts at the origin and reads `forward_graph`. The backward search starts at the
destination and reads `backward_graph`. Each side has a queue of nodes by distance. The
head of the queue of a side is its entry of smallest distance. At each step, the side
whose queue head has the smaller distance scans its next node. Stall-on-Demand skips
relaxing the upward edges of a node when a higher-rank neighbor already gives a
distance that is not longer through a downward edge. To relax an edge, the side adds
the weight of the edge to the distance of the node. It keeps this sum for the neighbor
when the sum is below the distance that it holds for the neighbor. When one side lowers
the distance of a node that the other side has reached, the sum of the two distances is
a candidate weight. The smallest candidate is the best weight. A side skips an entry of
its queue whose distance is above the distance that it holds for the node. Such an entry
is old. The side reached the node again later, at a shorter distance. A side queues a
node only when its distance is below the best weight. The search stops when the head of
each queue is at or above the best weight. `_unpack_shortcut` then replaces each
shortcut from u to w by the edges from u to v and from v to w, with v =
`shortcuts[(u, w)]`, iteratively until only original edges remain.

Example: every node has the starting importance 0.2, and node 0 comes first by its id.
Without node 0, the shortest route from 1 to 3 is 1, 2, 3, of weight 13. So node 0 needs
the shortcuts from 1 to 3 and from 3 to 1, of weight 5. Its importance is
0 + 2 / 5 + 4 / 5 = 1.2, so node 0 goes back into the queue. Node 1 also gets 1.2 and
goes back into the queue. Node 2 needs no shortcut, because the witness search from node
1 finds the route 1, 0, 3, of weight 5. Its importance is -1 / (1 + 0) = -1, and node 2
gets rank 0. Node 3 now has node 0 as its only neighbor. Its importance is
-1 / (1 + 1) = -0.5, and node 3 gets rank 1. Node 0 then gets rank 2, and node 1 rank 3.
From 1 to 3, the forward search holds node 1 only, because node 1 has the highest rank.
The backward search reaches node 0 at 3, then node 1 at 3 + 2 = 5. The result is
`[1, 0, 3]`, of weight 5.
From 0 to 2, the forward search reaches node 1 at 2. The backward search reaches node 1
at 6 and node 3 at 7. The two searches meet at node 1, and the result is `[0, 1, 2]`, of
weight 2 + 6 = 8.

WHY THE RESULT IS RIGHT

A shortcut has the weight of a route through a contracted node. So every edge of the
hierarchy stands for a route of the original graph. The contractions keep the shortest
distances between the nodes that are left. A witness search that stops early only adds
shortcuts that are not needed. So for each pair of nodes, a shortest route exists that
goes up in rank, then down. The forward search finds its upward part, and the backward
search finds its downward part. The two meet at its highest node. Example: the route
1, 0, 3 starts at node 1, of rank 3. It goes down to node 0, of rank 2, and to node 3, of
rank 1. So it needs no shortcut, and the two searches meet at node 1.

The upward edges of a node are its edges to and from the nodes of higher rank. The
preprocessing reads them in the rows of the node after the last contraction. A
contraction removes the contracted node from the rows of its neighbors. So no row of a
node that is not contracted names a contracted node. A later contraction changes only
the rows of nodes that are not contracted. It also adds shortcuts only between such
nodes. So the rows of a contracted node never change after its contraction. Example:
node 2 of the ring is contracted first. Its rows name nodes 1 and 3, so
`forward_graph[2]` is `{1: 6, 3: 7}`.

The weights are not negative, so each side takes its distances from its queue in
increasing order. A route through a node that a side holds at the distance d weighs d
or more. So a node at the best weight or more cannot give a shorter route, and the side
does not queue it. For the same reason, the search can stop when both queue heads are at
or above the best weight. A skipped entry loses no route, because the side holds its
node at a shorter distance. Either the node is in the queue at that distance, or that
distance is not below the best weight and the node needs no scan. Example: from 0 to
2, the best weight becomes 8 when the two searches meet at node 1. The backward search
then scans node 3, at 7, and reaches node 0 at 7 + 3 = 10. Node 0 is not queued, because
10 is not below 8. These two searches skip no entry.
"""

import json
import os
from heapq import heappush, heappop, heapify
from math import isfinite
from collections.abc import Callable
from scgraph.search.errors import PathNotFoundError
from scgraph.search.graph_utils import (
    DEFAULT_SETTLED_LIMIT,
    check_hierarchy_options,
    check_node_id,
    check_node_input,
    check_number,
)

# A witness search stops after 6 edges of the contracting graph because longer
# bypasses are rare. A higher limit slows contraction, and quick trials showed
# little gain.
_WITNESS_HOP_LIMIT = 6
# Two sums of the same weights in another order can differ in their last
# digits. The contraction and the TNR build count a route that is longer by
# this ratio or less as equally long, whatever the scale of the weights.
_MAX_RATIO_OF_EQUAL_LENGTHS = 1.0 + 1e-12


def _check_hierarchy_weight(
    origin_id: int, destination_id: int, weight: float
) -> None:
    """Check that a hierarchy can use an edge weight.

    The query does not queue a node at the best weight or more, and it stops
    when both queue heads reach the best weight. This is right only when no
    weight is negative: a route never gets shorter as it goes on. An infinite
    weight is accepted: no route uses its edge.

    Args:
        origin_id: The id of the node where the edge starts.
        destination_id: The id of the node where the edge ends.
        weight: The weight of the edge.

    Raises:
        ValueError: `weight` is negative or NaN. The message names the edge.
    """
    if not weight >= 0:
        raise ValueError(
            "CHGraph and TNRGraph need edge weights of 0 or more: the edge from"
            f" node {origin_id} to node {destination_id} has the weight"
            f" {weight:g}. For a graph with a negative weight, use"
            " Graph.bellman_ford or Graph.dijkstra_negative."
        )


class CHGraphIO:
    def save_as_chjson(self, filename: str | os.PathLike) -> None:
        """
        Function:

        - Save the current CHGraph as a JSON file

        Required Arguments:

        - `filename`
            - Type: str | os.PathLike
            - What: The filename to save the JSON file as
            - Note: The filename must end with .chjson

        Returns:

        - None
        """
        filename = os.fspath(filename)
        if not filename.endswith(".chjson"):
            raise ValueError("Filename must end with .chjson")

        # JSON doesn't support tuple keys, so convert shortcuts to string keys
        shortcuts_str = {
            str(key): via_node_id for key, via_node_id in self.shortcuts.items()
        }

        with open(filename, "w") as f:
            json.dump(
                {
                    "type": "CHGraph",
                    "nodes_count": self.nodes_count,
                    "ranks": self.ranks,
                    "forward_graph": self.forward_graph,
                    "backward_graph": self.backward_graph,
                    "shortcuts": shortcuts_str,
                    "original_graph": self.original_graph,
                },
                f,
            )

    @classmethod
    def load_from_chjson(cls, filename: str | os.PathLike) -> "CHGraph":
        """
        Function:

        - Load a CHGraph from a JSON file that was saved using the `save_as_chjson` method

        Required Arguments:

        - `filename`
            - Type: str | os.PathLike
            - What: The filename of the JSON file to load
            - Note: The filename must end with .chjson

        Returns:

        - A CHGraph object loaded from the JSON file

        Raises:

        - `ValueError`: The file is not a saved CHGraph, its parts do not have `nodes_count` entries, a destination id is not a node, or a weight is negative or NaN
        - `TypeError`: A destination id or a weight of the file has a wrong type
        """
        filename = os.fspath(filename)
        if not filename.endswith(".chjson"):
            raise ValueError("Filename must end with .chjson")

        with open(filename, "r") as f:
            data = json.load(f)

        if data.get("type") != "CHGraph":
            raise ValueError("JSON file is not a valid CHGraph.")

        data.pop("type")

        # Convert graph keys back to integers
        data["forward_graph"] = [
            {int(k): v for k, v in d.items()} for d in data["forward_graph"]
        ]
        data["backward_graph"] = [
            {int(k): v for k, v in d.items()} for d in data["backward_graph"]
        ]
        if data["original_graph"] is not None:
            data["original_graph"] = [
                {int(k): v for k, v in d.items()}
                for d in data["original_graph"]
            ]

        return cls(**data)


class CHGraphPreprocessing:
    def default_heuristic(self, node_id: int) -> int | float:
        """
        Function:

        - Return the importance of a node. The preprocessing contracts the
          node of lowest importance first.
        - A good order adds few shortcuts and keeps hierarchy levels shallow.
          Then the preprocessing and the queries read few edges.
        - A shortcut is an edge that a contraction adds between two neighbors
          of the contracted node. It has the weight of the route through the
          contracted node.
        - `level` is the hierarchy depth of the node. It is 0 at the start,
          and contracting a neighbor of depth d raises the node's depth to at
          least d + 1.
        - `shortcuts` is the count of shortcuts that the contraction of the
          node needs, and `added_hops` is the sum of original edges represented
          by those shortcuts.
        - `removed_arcs` is `1 + in + out`, and `removed_hops` is 1 plus the
          sum of original edges represented by the incident edges.
        - The importance is `-1 / (1 + level)` when `shortcuts` is 0, so
          zero-shortcut nodes are contracted first (shallowest level first).
          Otherwise it is `level + shortcuts / removed_arcs + added_hops / removed_hops`.
        - Example: node 1 joins nodes 0, 2 and 3, with edges of weight 1 in
          both directions. Nodes 0, 2 and 3 each need 0 shortcuts at level 0,
          giving importance -1.0, so they are contracted before node 1.

        Required Arguments:

        - `node_id`
            - Type: int
            - What: The id of the node to calculate the heuristic for

        Returns:

        - The importance of the node as a float.

        Raises:

        - `RuntimeError`: Called outside the build of the hierarchy.
        - `ValueError`: `node_id` is not in the graph.
        """
        if not getattr(self, "_is_building", False):
            raise RuntimeError(
                "default_heuristic can only be called while building the hierarchy."
            )
        check_node_id(node_id, self.nodes_count, "Node")
        contracting_graph = self.contracting_graph
        contracting_inverse_graph = self.contracting_inverse_graph

        shortcuts_needed, found_shortcuts = self._count_shortcuts(node_id)
        if hasattr(self, "_shortcuts_cache_table") and 0 <= node_id < len(
            self._shortcuts_cache_table
        ):
            self._shortcuts_cache_table[node_id] = found_shortcuts

        in_row = contracting_inverse_graph[node_id]
        out_row = contracting_graph[node_id]
        if shortcuts_needed == 0:
            return -1.0 / (1.0 + self._hierarchy_depth_of_each_node[node_id])
        removed_arcs = 1 + len(in_row) + len(out_row)
        in_hops = self._in_hops[node_id]
        out_hops = self._out_hops[node_id]
        removed_hops = (
            1
            + sum(in_hops.get(nb, 1) for nb in in_row)
            + sum(out_hops.get(nb, 1) for nb in out_row)
        )
        return (
            self._hierarchy_depth_of_each_node[node_id]
            + shortcuts_needed / removed_arcs
            + self._eval_added_hops / removed_hops
        )

    def _count_shortcuts(
        self, node_id: int
    ) -> tuple[int, list[tuple[int, int, int | float, int, int]]]:
        """
        Function:

        - Calculate how many shortcuts are needed if node_id is contracted

        Required Arguments:

        - `node_id`
            - Type: int
            - What: The id of the node to calculate shortcuts for

        Returns:

        - A tuple of (count, list_of_shortcuts) where:
            - count: The number of shortcuts needed
            - list_of_shortcuts: A list of tuples (in_neighbor_id, out_neighbor_id, shortcut_distance, node_id, hops)
        """
        shortcuts: list[tuple[int, int, int | float, int, int]] = []
        self._eval_added_hops = 0
        in_neighbors = self.contracting_inverse_graph[node_id]
        out_neighbors = self.contracting_graph[node_id]
        if not in_neighbors or not out_neighbors:
            return 0, shortcuts

        contracted = self.contracted
        in_hops_row = self._in_hops[node_id]
        out_hops_row = self._out_hops[node_id]
        _inf = float("inf")

        for in_neighbor_id, in_weight in in_neighbors.items():
            if contracted[in_neighbor_id]:
                continue
            in_hop = in_hops_row.get(in_neighbor_id, 1)

            max_dist = 0.0
            witness_targets: dict[int, float] = {}
            witness_target_ids: list[int] = []
            for out_neighbor_id, out_weight in out_neighbors.items():
                if (
                    contracted[out_neighbor_id]
                    or in_neighbor_id == out_neighbor_id
                ):
                    continue
                shortcut_distance = in_weight + out_weight
                witness_targets[out_neighbor_id] = shortcut_distance
                witness_target_ids.append(out_neighbor_id)
                if shortcut_distance > max_dist:
                    max_dist = shortcut_distance

            if not witness_target_ids:
                continue

            distances = self._witness_search(
                in_neighbor_id,
                node_id,
                max_dist,
                witness_targets,
                witness_target_ids,
            )

            for out_neighbor_id in witness_target_ids:
                shortcut_distance = witness_targets[out_neighbor_id]
                if (
                    distances[out_neighbor_id]
                    > shortcut_distance * _MAX_RATIO_OF_EQUAL_LENGTHS
                ):
                    hops = in_hop + out_hops_row.get(out_neighbor_id, 1)
                    self._eval_added_hops += hops
                    shortcuts.append(
                        (
                            in_neighbor_id,
                            out_neighbor_id,
                            shortcut_distance,
                            node_id,
                            hops,
                        )
                    )

            for v in self._witness_visited:
                self._witness_distances[v] = _inf
            self._witness_visited.clear()

            for t in witness_target_ids:
                self._witness_resolved[t] = False

        return len(shortcuts), shortcuts

    def _witness_search(
        self,
        start_node: int,
        avoid_node: int,
        max_dist: float,
        targets: dict[int, float],
        target_ids: list[int],
    ) -> list[float]:
        """
        Function:

        - Perform a hop-limited Dijkstra search to find paths from start_node to other nodes
          without passing through avoid_node, up to a maximum distance
        - Used during contraction to determine if a shortcut is necessary

        Required Arguments:

        - `start_node`
            - Type: int
            - What: The id of the node to start the search from
        - `avoid_node`
            - Type: int
            - What: The id of the node to avoid during the search (the node being contracted)
        - `max_dist`
            - Type: int | float
            - What: The maximum distance to search up to

        Returns:

        - A list of shortest distances from start_node to visited nodes
        """
        witness_distances = self._witness_distances
        witness_resolved = self._witness_resolved
        witness_visited = self._witness_visited
        witness_hops = self._witness_hops
        contracting_graph = self.contracting_graph
        contracted = self.contracted
        settled_limit = self.settled_limit
        _inf = float("inf")

        witness_distances[start_node] = 0.0
        witness_hops[start_node] = 0
        witness_visited.append(start_node)

        open_leaves: list[tuple[float, int]] = []
        resolved_count = 0
        num_targets = len(target_ids)

        # Expand start_node (hop 1) inline so direct 1-hop witnesses resolve
        # without touching the heap.
        limit_tol = max_dist * _MAX_RATIO_OF_EQUAL_LENGTHS
        for neighbor_id, weight in contracting_graph[start_node].items():
            if neighbor_id == avoid_node or contracted[neighbor_id]:
                continue
            if weight > limit_tol:
                continue
            if witness_distances[neighbor_id] == _inf:
                witness_visited.append(neighbor_id)
            witness_distances[neighbor_id] = weight
            witness_hops[neighbor_id] = 1
            target_limit = targets.get(neighbor_id)
            if (
                target_limit is not None
                and not witness_resolved[neighbor_id]
                and weight <= target_limit * _MAX_RATIO_OF_EQUAL_LENGTHS
            ):
                witness_resolved[neighbor_id] = True
                resolved_count += 1
                if resolved_count == num_targets:
                    return witness_distances
            if _WITNESS_HOP_LIMIT > 1 and settled_limit > 1:
                heappush(open_leaves, (weight, neighbor_id))

        # Tighten the search radius to the farthest still-unresolved target so
        # distant already-witnessed neighbors are never expanded.
        if resolved_count > 0 and open_leaves:
            unresolved_max = 0.0
            for tid in target_ids:
                if not witness_resolved[tid]:
                    lim = targets[tid]
                    if lim > unresolved_max:
                        unresolved_max = lim
            limit_tol = unresolved_max * _MAX_RATIO_OF_EQUAL_LENGTHS

        settled_count = 1
        while open_leaves and settled_count < settled_limit:
            current_distance, current_id = heappop(open_leaves)
            if current_distance > limit_tol:
                break
            if current_distance > witness_distances[current_id]:
                continue

            settled_count += 1
            if current_id in targets and not witness_resolved[current_id]:
                witness_resolved[current_id] = True
                resolved_count += 1
                if resolved_count == num_targets:
                    break

            next_hops = witness_hops[current_id] + 1
            if next_hops > _WITNESS_HOP_LIMIT:
                continue

            for neighbor_id, weight in contracting_graph[current_id].items():
                if neighbor_id == avoid_node or contracted[neighbor_id]:
                    continue
                possible_distance = current_distance + weight
                if (
                    possible_distance <= limit_tol
                    and possible_distance < witness_distances[neighbor_id]
                ):
                    if witness_distances[neighbor_id] == _inf:
                        witness_visited.append(neighbor_id)
                    witness_distances[neighbor_id] = possible_distance
                    witness_hops[neighbor_id] = next_hops
                    target_limit = targets.get(neighbor_id)
                    if (
                        target_limit is not None
                        and not witness_resolved[neighbor_id]
                        and possible_distance
                        <= target_limit * _MAX_RATIO_OF_EQUAL_LENGTHS
                    ):
                        witness_resolved[neighbor_id] = True
                        resolved_count += 1
                        if resolved_count == num_targets:
                            return witness_distances
                    if next_hops < _WITNESS_HOP_LIMIT:
                        heappush(open_leaves, (possible_distance, neighbor_id))

        return witness_distances

    def _preprocess(
        self,
        heuristic_fn: Callable[["CHGraph", int], int | float] | None = None,
    ) -> None:
        """
        Function:

        - Perform node contraction to build the Contraction Hierarchy
        - Contracts nodes in order of their heuristic values, adding shortcuts as needed
        - Builds the final forward and backward graphs used during query

        Optional Arguments:

        - `heuristic_fn`
            - Type: callable | None
            - What: A function that takes (graph, node_id) and returns a heuristic value for node ordering. It runs during contraction and must not read `forward_graph`, `backward_graph`, `shortcuts`, or call `search()`
            - Default: None (uses `default_heuristic`)

        Returns:

        - None
        """
        # None: `default_heuristic` has not counted the shortcuts of the node
        self._shortcuts_cache_table: list[
            list[tuple[int, int, int | float, int, int]] | None
        ] = [None] * self.nodes_count
        self._witness_distances = [float("inf")] * self.nodes_count
        self._witness_hops = [0] * self.nodes_count
        self._witness_resolved = [False] * self.nodes_count
        self._witness_visited: list[int] = []
        self._hierarchy_depth_of_each_node = [0] * self.nodes_count
        self._eval_added_hops = 0
        self._out_hops: list[dict[int, int]] = [
            {} for _ in range(self.nodes_count)
        ]
        self._in_hops: list[dict[int, int]] = [
            {} for _ in range(self.nodes_count)
        ]

        contracting_graph = self.contracting_graph
        contracting_inverse_graph = self.contracting_inverse_graph
        ranks = self.ranks
        contracted = self.contracted
        shortcuts = self.shortcuts
        hierarchy_depth_of_each_node = self._hierarchy_depth_of_each_node

        rank = 0
        use_default_heuristic = heuristic_fn is None
        if heuristic_fn is None:

            def heuristic_fn(graph, node):
                return graph.default_heuristic(node)

        up_to_date = [False] * self.nodes_count
        pushed_level = [0] * self.nodes_count

        open_leaves: list[tuple[float, int]] = []
        for node_id in range(self.nodes_count):
            if contracted[node_id]:
                continue
            initial_val = 0.05 * (
                len(contracting_graph[node_id])
                + len(contracting_inverse_graph[node_id])
            )
            heappush(open_leaves, (initial_val, node_id))

        while open_leaves:
            heuristic_value, node_id = heappop(open_leaves)

            if contracted[node_id]:
                continue

            current_heuristic = heuristic_value
            evaluated_now = False
            if not up_to_date[node_id]:
                self._shortcuts_cache_table[node_id] = None
                current_heuristic = heuristic_fn(self, node_id)
                if not isinstance(current_heuristic, (int, float)):
                    if isinstance(
                        current_heuristic, (str, bytes, bytearray, memoryview)
                    ):
                        raise TypeError(
                            "heuristic_fn must return a number, "
                            f"not {current_heuristic!r}"
                        )
                    try:
                        current_heuristic = float(current_heuristic)
                    except TypeError:
                        raise TypeError(
                            "heuristic_fn must return a number, "
                            f"not {current_heuristic!r}"
                        ) from None
                up_to_date[node_id] = True
                evaluated_now = True
                if open_leaves:
                    top_val, top_id = open_leaves[0]
                    top_est = top_val
                    if use_default_heuristic and not up_to_date[top_id]:
                        top_est += (
                            hierarchy_depth_of_each_node[top_id]
                            - pushed_level[top_id]
                        )
                    if current_heuristic > top_est:
                        pushed_level[node_id] = hierarchy_depth_of_each_node[
                            node_id
                        ]
                        heappush(open_leaves, (current_heuristic, node_id))
                        continue

            # Contract node_id
            ranks[node_id] = rank
            rank += 1
            contracted[node_id] = True

            # Reuse the shortcuts that `default_heuristic` counted for this node
            # during the heuristic call above. A list counted earlier can be out of
            # date, as other nodes were contracted since.
            if (
                evaluated_now
                and self._shortcuts_cache_table[node_id] is not None
            ):
                found_shortcuts = self._shortcuts_cache_table[node_id]
            else:
                _, found_shortcuts = self._count_shortcuts(node_id)

            # Add shortcuts to the contracting graph
            for (
                origin_id,
                destination_id,
                distance,
                via_node_id,
                hops,
            ) in found_shortcuts:
                if distance < contracting_graph[origin_id].get(
                    destination_id, float("inf")
                ):
                    contracting_graph[origin_id][destination_id] = distance
                    contracting_inverse_graph[destination_id][
                        origin_id
                    ] = distance
                    self._out_hops[origin_id][destination_id] = hops
                    self._in_hops[destination_id][origin_id] = hops
                    shortcuts[(origin_id, destination_id)] = via_node_id
                    if not contracted[origin_id]:
                        up_to_date[origin_id] = False
                    if not contracted[destination_id]:
                        up_to_date[destination_id] = False

            # The contraction removes node_id from the rows of its neighbors. The
            # rows of node_id stay, because they become its upward edges.
            minimum_depth_of_neighbor = (
                hierarchy_depth_of_each_node[node_id] + 1
            )
            for rows, opposite_rows, opposite_hops in (
                (contracting_graph, contracting_inverse_graph, self._in_hops),
                (contracting_inverse_graph, contracting_graph, self._out_hops),
            ):
                for neighbor_id in rows[node_id]:
                    if (
                        opposite_rows[neighbor_id].pop(node_id, None)
                        is not None
                    ):
                        opposite_hops[neighbor_id].pop(node_id, None)
                        if (
                            minimum_depth_of_neighbor
                            > hierarchy_depth_of_each_node[neighbor_id]
                        ):
                            hierarchy_depth_of_each_node[neighbor_id] = (
                                minimum_depth_of_neighbor
                            )
                    if not contracted[neighbor_id]:
                        up_to_date[neighbor_id] = False

        # Build final forward and backward graphs
        for origin_id in range(self.nodes_count):
            for destination_id, weight in contracting_graph[origin_id].items():
                if ranks[origin_id] < ranks[destination_id]:
                    self.forward_graph[origin_id][destination_id] = weight
            for destination_id, weight in contracting_inverse_graph[
                origin_id
            ].items():
                if ranks[origin_id] < ranks[destination_id]:
                    self.backward_graph[origin_id][destination_id] = weight


class CHGraphAlgorithms:
    def search(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        weight_only: bool = False,
    ) -> dict:
        """
        Function:

        - Perform a bidirectional Dijkstra search on the Contraction Hierarchy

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
            - `path`: A list of node ids representing the shortest path (empty if weight_only=True)
            - `weight`: The weight of the shortest path: the sum of the weights of its edges

        Raises:

        - `TypeError`: An origin or a destination, a node id or a distance has a wrong type
        - `ValueError`: A node id is not in the graph, a set or a dict is empty, or a distance is negative or NaN
        """
        origin_dict = check_node_input(origin_id, self.nodes_count, "Origin")
        destination_dict = check_node_input(
            destination_id, self.nodes_count, "Destination"
        )

        forward_distances = {
            node: dist for node, dist in origin_dict.items() if isfinite(dist)
        }
        backward_distances = {
            node: dist
            for node, dist in destination_dict.items()
            if isfinite(dist)
        }

        best_dist = float("inf")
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
            (dist, node) for node, dist in forward_distances.items()
        ]
        heapify(forward_open_leaves)

        backward_parent = {node: -1 for node in backward_distances}
        backward_open_leaves = [
            (dist, node) for node, dist in backward_distances.items()
        ]
        heapify(backward_open_leaves)

        forward_graph = self.forward_graph
        backward_graph = self.backward_graph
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
                # Stall-on-Demand: skip relaxing upward edges if a higher-rank
                # neighbor already reaches current_id via a downward edge.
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
                        forward_parent[neighbor_id] = current_id
                        b_dist = backward_distances.get(neighbor_id)
                        if b_dist is not None and new_dist + b_dist < best_dist:
                            best_dist = new_dist + b_dist
                            meeting_node = neighbor_id
                        if new_dist < best_dist:
                            heappush(
                                forward_open_leaves, (new_dist, neighbor_id)
                            )
            else:
                current_distance, current_id = heappop(backward_open_leaves)
                if current_distance > backward_distances[current_id]:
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
                        backward_parent[neighbor_id] = current_id
                        f_dist = forward_distances.get(neighbor_id)
                        if f_dist is not None and new_dist + f_dist < best_dist:
                            best_dist = new_dist + f_dist
                            meeting_node = neighbor_id
                        if new_dist < best_dist:
                            heappush(
                                backward_open_leaves, (new_dist, neighbor_id)
                            )

        if meeting_node == -1:
            raise PathNotFoundError(
                "No path found between origin and destination"
            )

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

    def _reconstruct_ch_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        meeting_node: int,
        forward_parent: dict[int, int],
        backward_parent: dict[int, int],
    ) -> list[int]:
        """
        Function:

        - Reconstruct the full shortest path from the forward and backward parent maps
        - Unpacks any shortcuts into their constituent original edges

        Required Arguments:

        - `origin_id`
            - Type: int
            - What: The id of the origin node
        - `destination_id`
            - Type: int
            - What: The id of the destination node
        - `meeting_node`
            - Type: int
            - What: The node where the forward and backward searches met
        - `forward_parent`
            - Type: dict[int, int]
            - What: A dictionary mapping each node to its parent in the forward search
        - `backward_parent`
            - Type: dict[int, int]
            - What: A dictionary mapping each node to its parent in the backward search

        Returns:

        - A list of node ids representing the full shortest path from origin to destination
        """
        # Forward part: origin -> ... -> meeting_node
        forward_path = []
        current_id = meeting_node
        while current_id != -1:
            forward_path.append(current_id)
            current_id = forward_parent.get(current_id, -1)
        forward_path.reverse()

        # Backward part: meeting_node -> ... -> destination
        backward_path = []
        current_id = backward_parent.get(meeting_node, -1)
        while current_id != -1:
            backward_path.append(current_id)
            current_id = backward_parent.get(current_id, -1)

        contracted_path = forward_path + backward_path

        # Unpack shortcuts
        path = []
        for i in range(len(contracted_path) - 1):
            path.extend(
                self._unpack_shortcut(
                    contracted_path[i], contracted_path[i + 1]
                )
            )
        path.append(contracted_path[-1])
        return path

    def _unpack_shortcut(
        self, origin_id: int, destination_id: int
    ) -> list[int]:
        """
        Function:

        - Iteratively unpack a shortcut edge into its original constituent nodes
        - If no shortcut exists between origin_id and destination_id, returns [origin_id] as a base case

        Required Arguments:

        - `origin_id`
            - Type: int
            - What: The id of the origin node of the (potential) shortcut edge
        - `destination_id`
            - Type: int
            - What: The id of the destination node of the (potential) shortcut edge

        Returns:

        - A list of node ids representing the unpacked path from origin_id (exclusive of destination_id)
        """
        shortcuts = self.shortcuts
        out: list[int] = []
        stack = [(origin_id, destination_id)]
        while stack:
            a, b = stack.pop()
            via = shortcuts.get((a, b))
            if via is not None:
                stack.append((via, b))
                stack.append((a, via))
            else:
                out.append(a)
        return out


class CHGraph(
    CHGraphIO,
    CHGraphPreprocessing,
    CHGraphAlgorithms,
):
    def __init__(
        self,
        graph: list[dict[int, int | float]] | None = None,
        *,
        heuristic_fn: Callable[["CHGraph", int], int | float] | None = None,
        ranks: list[int] | None = None,
        forward_graph: list[dict[int, int | float]] | None = None,
        backward_graph: list[dict[int, int | float]] | None = None,
        shortcuts: dict[str | tuple[int, int], int] | None = None,
        nodes_count: int | None = None,
        original_graph: list[dict[int, int | float]] | None = None,
        settled_limit: int = DEFAULT_SETTLED_LIMIT,
        inverse_graph: list[dict[int, int | float]] | None = None,
    ):
        """
        Function:

        - Create a read-only Contraction Hierarchies Graph object. Edit a `Graph` or `GeoGraph` instead when the graph changes
        - If `ranks`, `forward_graph`, `backward_graph`, `shortcuts`, and `nodes_count` are all provided,
          the graph will be initialized from these pre-computed values instead of being preprocessed

        Optional Arguments:

        - `graph`
            - Type: list[dict[int, int | float]] | None
            - What: The original graph as a list of adjacency dictionaries
            - Default: None
            - Note: Required if not loading from a saved state
        - `heuristic_fn`
            - Type: callable | None
            - What: A function that takes (graph, node_id) and returns a heuristic value for node ordering. It runs during contraction and must not read `forward_graph`, `backward_graph`, `shortcuts`, or call `search()`
            - Default: None (uses `default_heuristic`)
        - `inverse_graph`
            - Type: list[dict[int, int | float]] | None
                    - What: The transpose of `graph`: for each node, its incoming edges with their weights. Another graph gives wrong weights. When None
        , the build computes it from `graph`
            - Default: None
        - `ranks`
            - Type: list[int] | None
            - What: Pre-calculated contraction ranks for each node
            - Default: None
        - `forward_graph`
            - Type: list[dict[int, int | float]] | None
            - What: Pre-calculated forward graph (upward edges by rank)
            - Default: None
        - `backward_graph`
            - Type: list[dict[int, int | float]] | None
            - What: Pre-calculated backward graph (upward edges by rank in reverse direction)
            - Default: None
        - `shortcuts`
            - Type: dict | None
            - What: Pre-calculated shortcuts mapping (origin_id, destination_id) tuples to via_node_ids
            - Default: None
        - `nodes_count`
            - Type: int | None
            - What: The number of nodes in the original graph
            - Default: None
        - `original_graph`
            - Type: list[dict[int, int | float]] | None
            - What: The original graph, used when loading from a saved state
            - Default: None
        - `settled_limit`
            - Type: int
            - What: Maximum settled nodes per witness search (0 or more)
            - Default: 500

        Raises:

        - `ValueError`: A weight is negative or NaN, `settled_limit` is below 0, or a destination id is not a node. From a saved state, `ranks`, `forward_graph`, `backward_graph` or `original_graph` does not have `nodes_count` entries
        - `TypeError`: An option, a destination id, or a weight has a wrong type. From a saved state, `forward_graph` or `backward_graph` is not a list
        """
        settled_limit, _ = check_hierarchy_options(
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
        )
        # Set original_graph from either 'graph' or 'original_graph'
        self.original_graph = graph if graph is not None else original_graph
        self.settled_limit = settled_limit
        self._is_building = False

        if all(
            x is not None
            for x in [
                ranks,
                forward_graph,
                backward_graph,
                shortcuts,
                nodes_count,
            ]
        ):
            if not isinstance(forward_graph, (list, tuple)) or not isinstance(
                backward_graph, (list, tuple)
            ):
                raise TypeError(
                    "forward_graph and backward_graph must each be a list of"
                    " dicts {destination id: weight}"
                )
            if (
                len(ranks) != nodes_count
                or len(forward_graph) != nodes_count
                or len(backward_graph) != nodes_count
            ):
                raise ValueError(
                    "ranks, forward_graph, and backward_graph must each have"
                    " nodes_count entries."
                )
            self.nodes_count = nodes_count
            if self.original_graph is None:
                # A hierarchy saved without its graph has an empty row for each
                # node, as in the C++ build
                self.original_graph = [{} for _ in range(nodes_count)]
            elif len(self.original_graph) != nodes_count:
                raise ValueError(
                    "original_graph must have nodes_count entries."
                )
            for name, rows in (
                ("forward_graph", forward_graph),
                ("backward_graph", backward_graph),
                ("original_graph", self.original_graph),
            ):
                for origin_id, row in enumerate(rows):
                    for destination_id, weight in row.items():
                        check_node_id(
                            destination_id,
                            nodes_count,
                            f"Destination node of {name}",
                        )
                        check_number(weight, f"Weight of {name}")
                        _check_hierarchy_weight(
                            origin_id, destination_id, weight
                        )
            self.ranks = ranks
            self.forward_graph = forward_graph
            self.backward_graph = backward_graph
            # JSON keys are strings, convert back to tuples for shortcuts
            if len(shortcuts) > 0 and isinstance(
                list(shortcuts.keys())[0], str
            ):
                self.shortcuts = {}
                for key, via_node_id in shortcuts.items():
                    shortcut_origin_id, shortcut_destination_id = map(
                        int, key.strip("()").split(",")
                    )
                    self.shortcuts[
                        (shortcut_origin_id, shortcut_destination_id)
                    ] = via_node_id
            else:
                self.shortcuts = shortcuts
        else:
            if self.original_graph is None:
                raise ValueError(
                    "Original graph must be provided if not loading from saved state."
                )
            original_node_count = len(self.original_graph)
            for origin_id, row in enumerate(self.original_graph):
                for destination_id, weight in row.items():
                    check_node_id(
                        destination_id, original_node_count, "Destination node"
                    )
                    _check_hierarchy_weight(origin_id, destination_id, weight)
            self.nodes_count = original_node_count
            self.ranks = [-1] * self.nodes_count
            self.forward_graph = [{} for _ in range(self.nodes_count)]
            self.backward_graph = [{} for _ in range(self.nodes_count)]
            self.shortcuts = {}  # (origin_id, destination_id): via_node_id

            # Working copy of the graph for contraction (skip self-loops and inf weights)
            self.contracting_graph = [
                {
                    dst: w
                    for dst, w in row.items()
                    if dst != origin_id and isfinite(w)
                }
                for origin_id, row in enumerate(self.original_graph)
            ]
            if inverse_graph is not None:
                self.contracting_inverse_graph = [
                    {
                        src: w
                        for src, w in row.items()
                        if src != dst_id and isfinite(w)
                    }
                    for dst_id, row in enumerate(inverse_graph)
                ]
            else:
                self.contracting_inverse_graph = [
                    {} for _ in range(self.nodes_count)
                ]
                for origin_id, edges in enumerate(self.contracting_graph):
                    for destination_id, weight in edges.items():
                        self.contracting_inverse_graph[destination_id][
                            origin_id
                        ] = weight

            self.contracted = [False] * self.nodes_count

            self._is_building = True
            try:
                self._preprocess(heuristic_fn=heuristic_fn)
            finally:
                self._is_building = False

    @property
    def graph(self) -> list[dict[int, int | float]]:
        return self.original_graph

    def get_shortest_path(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
        **kwargs,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes using the Contraction Hierarchy

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The origin node id(s), optionally with starting distances
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The destination node id(s), optionally with exit distances

        Returns:

        - A dictionary with the following keys:
            - `path`: A list of node ids representing the shortest path
            - `weight`: The weight of the shortest path: the sum of the weights of its edges
        """
        return self.search(origin_id, destination_id, **kwargs)
