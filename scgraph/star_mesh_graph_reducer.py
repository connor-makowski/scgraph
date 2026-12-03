"""
This module is the pure-Python version of the C++ function
`mark_star_mesh_nodes`. It gives the star-mesh reduction rule, one of the
reduction rules that `Graph.reduce` marks the nodes with. This module is
internal. `scgraph/cpp/src/star_mesh_graph_reducer.hpp` explains this reduction
rule, its data, its two stages and its values, with examples. Read it first.

This reduction rule marks a node when the missing edges between its neighbors
are not more than its own edges. A missing edge is a pair of an in-neighbor and
an out-neighbor of the node, two different nodes, with no edge yet. The rule
limits every chain of marked nodes to `STAR_MESH_MAX_NODE_COUNT_OF_CHAIN`
nodes or fewer. Example: a node has edges both ways with four other nodes, and
two pairs of these nodes are joined both ways. Its neighbors make 12 pairs, and
4 of them have an edge, so 8 edges are missing for the 8 edges of the node. The
rule marks the node.

Both versions run the same two stages with the same tests in the same order, so
they give the same marks. This version differs in two ways. It runs the windows
of stage 1 one after the other, on one thread. And a node gets its own
`in_neighbor_ids` and `out_neighbor_ids` when a neighbor is reduced. They hold
its neighbors in the reduced graph. Before that, it reads its rows of `graph`
and `inverse_graph`.
"""

# These values are the same as in
# scgraph/cpp/src/star_mesh_graph_reducer.hpp, which gives their reasons.
STAR_MESH_MAX_NODE_COUNT_OF_CHAIN = 256
STAR_MESH_NODE_COUNT_OF_WINDOW = 4096
STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES = 16


def mark_star_mesh_nodes(
    graph: list[dict[int, int | float]],
    inverse_graph: list[dict[int, int | float]],
    iterations: int,
) -> list[bool]:
    """
    Mark the nodes that the star-mesh reduction rule reduces.

    Args:
        graph: For each node, the nodes that its edges go to, with their weights.
        inverse_graph: For each node, the nodes that its edges come from, with
            their weights.
        iterations: The largest count of passes of each stage, 1 or more, or -1
            to run passes until one marks no node.

    Returns:
        One mark for each node: True for a reduced node.
    """
    node_count = len(graph)
    is_reduced = [False] * node_count
    # Each entry is None until a neighbor of the node is reduced.
    in_neighbor_ids_in_the_reduced_graph: list[set[int] | None] = [
        None
    ] * node_count
    out_neighbor_ids_in_the_reduced_graph: list[set[int] | None] = [
        None
    ] * node_count
    has_changed_neighbors = bytearray(b"\x01") * node_count
    has_neighbor_outside_its_window = bytearray(node_count)
    chain_parent_ids = list(range(node_count))
    chain_node_counts = [1] * node_count

    def has_no_more_missing_edges_than_edges(
        in_neighbor_ids: set[int], out_neighbor_ids: set[int]
    ) -> bool:
        # This function tells whether the missing edges between the neighbors
        # of a node are not more than its edges.
        in_count, out_count = len(in_neighbor_ids), len(out_neighbor_ids)
        removed = in_count + out_count
        if removed == 0:
            return False
        pair_count = in_count * out_count
        # The pairs of a node with itself are not edges. They come from the
        # nodes in both lists.
        if (
            pair_count <= removed + min(in_count, out_count)
            and pair_count - len(in_neighbor_ids & out_neighbor_ids) <= removed
        ):
            return True
        if (
            in_count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES
            or out_count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES
        ):
            return False
        missing = 0
        for in_id in in_neighbor_ids:
            out_neighbor_ids_of_in_id = out_neighbor_ids_in_the_reduced_graph[
                in_id
            ]
            if out_neighbor_ids_of_in_id is None:
                out_neighbor_ids_of_in_id = graph[in_id]
            for out_id in out_neighbor_ids:
                if out_id != in_id and out_id not in out_neighbor_ids_of_in_id:
                    missing += 1
                    if missing > removed:
                        return False
        return True

    def find_chain_root_id(node_id: int) -> int:
        root_id = node_id
        while chain_parent_ids[root_id] != root_id:
            root_id = chain_parent_ids[root_id]
        while chain_parent_ids[node_id] != root_id:
            chain_parent_ids[node_id], node_id = (
                root_id,
                chain_parent_ids[node_id],
            )
        return root_id

    def join_node_to_chains_of_its_neighbors(node_id: int) -> bool:
        # Join the node to the chains of its neighbors in the reduced graph,
        # when the chain that they make stays within the limit. Return False,
        # and change nothing, when it does not.
        root_ids = set()
        chain_node_count = 1
        for neighbors_in_graph in (graph[node_id], inverse_graph[node_id]):
            for neighbor_id in neighbors_in_graph:
                if neighbor_id == node_id or not is_reduced[neighbor_id]:
                    continue
                root_id = find_chain_root_id(neighbor_id)
                if root_id in root_ids:
                    continue
                chain_node_count += chain_node_counts[root_id]
                if chain_node_count > STAR_MESH_MAX_NODE_COUNT_OF_CHAIN:
                    return False
                root_ids.add(root_id)
        for root_id in root_ids:
            chain_parent_ids[root_id] = node_id
        chain_node_counts[node_id] = chain_node_count
        return True

    def ensure_neighbors_in_the_reduced_graph(node_id: int) -> None:
        if out_neighbor_ids_in_the_reduced_graph[node_id] is None:
            in_neighbor_ids_in_the_reduced_graph[node_id] = inverse_graph[
                node_id
            ].keys() - {node_id}
            out_neighbor_ids_in_the_reduced_graph[node_id] = graph[
                node_id
            ].keys() - {node_id}

    def mark(
        node_id: int, in_neighbor_ids: set[int], out_neighbor_ids: set[int]
    ) -> None:
        # Each in-neighbor loses the node and gets its out-neighbors. Each
        # out-neighbor loses it and gets its in-neighbors. They get
        # has_changed_neighbors set.
        is_reduced[node_id] = True
        in_neighbor_ids_in_the_reduced_graph[node_id] = (
            out_neighbor_ids_in_the_reduced_graph[node_id]
        ) = None
        for in_id in in_neighbor_ids:
            ensure_neighbors_in_the_reduced_graph(in_id)
            out_neighbor_ids_of_in_id = out_neighbor_ids_in_the_reduced_graph[
                in_id
            ]
            out_neighbor_ids_of_in_id.discard(node_id)
            out_neighbor_ids_of_in_id |= out_neighbor_ids
            out_neighbor_ids_of_in_id.discard(in_id)
            has_changed_neighbors[in_id] = 1
        for out_id in out_neighbor_ids:
            ensure_neighbors_in_the_reduced_graph(out_id)
            in_neighbor_ids_of_out_id = in_neighbor_ids_in_the_reduced_graph[
                out_id
            ]
            in_neighbor_ids_of_out_id.discard(node_id)
            in_neighbor_ids_of_out_id |= in_neighbor_ids
            in_neighbor_ids_of_out_id.discard(out_id)
            has_changed_neighbors[out_id] = 1

    def run_passes(first_node_id: int, end_node_id: int) -> None:
        # Look at the nodes of the range with has_changed_neighbors set, in
        # ascending id, pass after pass, until a pass marks no node.
        # `end_node_id` is the first node id after the range.
        pass_count = 0
        while pass_count != iterations:
            has_marked = False
            node_id = has_changed_neighbors.find(1, first_node_id, end_node_id)
            while node_id != -1:
                has_changed_neighbors[node_id] = 0
                if not has_neighbor_outside_its_window[node_id]:
                    in_neighbor_ids = in_neighbor_ids_in_the_reduced_graph[
                        node_id
                    ]
                    out_neighbor_ids = out_neighbor_ids_in_the_reduced_graph[
                        node_id
                    ]
                    if out_neighbor_ids is None:
                        in_neighbor_ids = inverse_graph[node_id].keys() - {
                            node_id
                        }
                        out_neighbor_ids = graph[node_id].keys() - {node_id}
                    if has_no_more_missing_edges_than_edges(
                        in_neighbor_ids, out_neighbor_ids
                    ) and join_node_to_chains_of_its_neighbors(node_id):
                        mark(node_id, in_neighbor_ids, out_neighbor_ids)
                        has_marked = True
                node_id = has_changed_neighbors.find(
                    1, node_id + 1, end_node_id
                )
            if not has_marked:
                return
            pass_count += 1

    # Stage 1 runs inside each window. A node with an edge to or from another
    # window has a neighbor outside its window, and stays for stage 2.
    for first_node_id in range(0, node_count, STAR_MESH_NODE_COUNT_OF_WINDOW):
        # `end_node_id` is the first node id after the window.
        end_node_id = min(
            node_count, first_node_id + STAR_MESH_NODE_COUNT_OF_WINDOW
        )
        for node_id in range(first_node_id, end_node_id):
            has_neighbor_outside_its_window[node_id] = any(
                not first_node_id <= neighbor_id < end_node_id
                for neighbors_in_graph in (
                    graph[node_id],
                    inverse_graph[node_id],
                )
                for neighbor_id in neighbors_in_graph
            )
        run_passes(first_node_id, end_node_id)
    # In stage 2, the nodes with a neighbor outside their window get
    # has_changed_neighbors set, and the passes run over all the nodes.
    for node_id in range(node_count):
        if has_neighbor_outside_its_window[node_id]:
            has_neighbor_outside_its_window[node_id] = 0
            has_changed_neighbors[node_id] = 1
    run_passes(0, node_count)
    return is_reduced
