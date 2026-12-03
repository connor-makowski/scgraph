"""
Pure-Python version of the C++ function `mark_star_mesh_nodes`: the star-mesh
reduction rule that `Graph.reduce` marks the nodes with when
`reduction_rule="star_mesh"`. This module is internal.
`scgraph/cpp/src/star_mesh_graph_reducer.hpp` explains this reduction rule, its
data and its passes, with an example. Read it first.

This reduction rule marks a node when the missing edges between its neighbors
(the pairs that do not already have an edge in the graph) are not more than its
own edges. It runs the fast star-triangle test first with no degree limit, and
checks missing edges when the node has at most 16 in-neighbors and at most 16
out-neighbors.

Both versions inspect the nodes in ascending id order with the same tests, so
they return the same marks. Like `star_triangle_graph_reducer.py`, this version
allocates a node's neighbor sets only when a neighbor is reduced, reading
`graph` and `inverse_graph` directly before that.
"""

from scgraph.helpers.chain_sizes import ChainSizeTracker

# Largest in-degree or out-degree checked for missing edges between neighbors.
# Matches NeighborSets::SHORT_SET_MAX_SLOT_COUNT and FILL_PAIR_CHECK_MAX_DEGREE
# in C++.
_MAX_PAIR_CHECK_DEGREE = 16
_FILL_PAIR_CHECK_MAX_DEGREE = 12
_STAR_MESH_FILL_BUDGET = 2


def mark_star_mesh_nodes(
    graph: list[dict[int, int | float]],
    inverse_graph: list[dict[int, int | float]],
    iterations: int,
    max_chain_size: int | None = None,
    fill_budget: int = 0,
) -> list[bool]:
    """
    Mark the nodes that the star-mesh reduction rule reduces.

    Args:
        graph: For each node, the nodes that its edges go to, with their weights.
        inverse_graph: For each node, the nodes that its edges come from, with
            their weights.
        iterations: The largest count of passes, 1 or more, or -1 to run passes
            until one marks no node.
        max_chain_size: Largest node count of one chain of reduced nodes, 1 or
            more, or None for no limit.
        fill_budget: Largest extra directed edges allowed per marked node (0 for
            strict star-mesh, 2 for star_mesh_fill).

    Returns:
        One mark for each node: True for a reduced node.
    """
    node_count = len(graph)
    is_reduced = [False] * node_count
    # None until a neighbor of the node is reduced
    in_sets: list[set[int] | None] = [None] * node_count
    out_sets: list[set[int] | None] = [None] * node_count
    chain_tracker = ChainSizeTracker(node_count, max_chain_size)
    is_dirty = bytearray(b"\x01") * node_count
    max_pair_check_degree = (
        _FILL_PAIR_CHECK_MAX_DEGREE
        if fill_budget > 0
        else _MAX_PAIR_CHECK_DEGREE
    )

    pass_count = 0
    while True:
        marked_count = 0
        node_id = is_dirty.find(1)
        while node_id != -1:
            is_dirty[node_id] = 0
            in_ids = in_sets[node_id]
            out_ids = out_sets[node_id]
            if in_ids is None:
                in_row = inverse_graph[node_id]
                out_row = graph[node_id]
                in_count = len(in_row) - (node_id in in_row)
                out_count = len(out_row) - (node_id in out_row)
            else:
                in_count = len(in_ids)
                out_count = len(out_ids)
            removed = in_count + out_count
            if removed == 0:
                node_id = is_dirty.find(1, node_id + 1)
                continue
            pair_count = in_count * out_count
            passes = False
            if pair_count <= removed + min(in_count, out_count):
                if in_ids is None:
                    in_ids = set(in_row)
                    in_ids.discard(node_id)
                    out_ids = set(out_row)
                    out_ids.discard(node_id)
                if pair_count - len(in_ids & out_ids) <= removed:
                    passes = True
            if not passes and (
                in_count <= max_pair_check_degree
                and out_count <= max_pair_check_degree
            ):
                if in_ids is None:
                    in_ids = set(in_row)
                    in_ids.discard(node_id)
                    out_ids = set(out_row)
                    out_ids.discard(node_id)
                limit = removed + fill_budget
                missing = 0
                for in_id in in_ids:
                    out_of_in = out_sets[in_id]
                    if out_of_in is None:
                        out_of_in = graph[in_id]
                    for out_id in out_ids:
                        if out_id != in_id and out_id not in out_of_in:
                            missing += 1
                            if missing > limit:
                                break
                    if missing > limit:
                        break
                passes = missing <= limit
            if passes and chain_tracker.try_reduce(
                node_id, graph, inverse_graph, is_reduced
            ):
                is_reduced[node_id] = True
                marked_count += 1
                in_sets[node_id] = out_sets[node_id] = None
                for in_id in in_ids:
                    out_ids_of_in_id = out_sets[in_id]
                    if out_ids_of_in_id is None:
                        in_sets[in_id] = set(inverse_graph[in_id])
                        in_sets[in_id].discard(in_id)
                        out_ids_of_in_id = out_sets[in_id] = set(graph[in_id])
                    out_ids_of_in_id.discard(node_id)
                    out_ids_of_in_id |= out_ids
                    out_ids_of_in_id.discard(in_id)
                    is_dirty[in_id] = 1
                for out_id in out_ids:
                    in_ids_of_out_id = in_sets[out_id]
                    if in_ids_of_out_id is None:
                        out_sets[out_id] = set(graph[out_id])
                        out_sets[out_id].discard(out_id)
                        in_ids_of_out_id = in_sets[out_id] = set(
                            inverse_graph[out_id]
                        )
                    in_ids_of_out_id.discard(node_id)
                    in_ids_of_out_id |= in_ids
                    in_ids_of_out_id.discard(out_id)
                    is_dirty[out_id] = 1
            node_id = is_dirty.find(1, node_id + 1)
        pass_count += 1
        if marked_count == 0 or pass_count == iterations:
            break
    return is_reduced


def mark_star_mesh_fill_nodes(
    graph: list[dict[int, int | float]],
    inverse_graph: list[dict[int, int | float]],
    iterations: int,
    max_chain_size: int | None = None,
) -> list[bool]:
    """
    Mark the nodes that the star-mesh reduction rule with a controlled fill
    budget of 2 directed edges reduces (capped at degree 12).
    """
    return mark_star_mesh_nodes(
        graph,
        inverse_graph,
        iterations,
        max_chain_size,
        fill_budget=_STAR_MESH_FILL_BUDGET,
    )
