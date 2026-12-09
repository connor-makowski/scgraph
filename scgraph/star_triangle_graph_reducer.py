"""
Pure-Python version of the C++ function `mark_star_triangle_nodes`: the reduction rule
of the star-triangle rule, one of the reduction rules that `Graph.reduce` marks the nodes
with. This module is internal. `scgraph/cpp/src/star_triangle_graph_reducer.hpp`
explains this reduction rule, its data and its passes, with an example. Read it first.

This reduction rule marks a node when the new edges between its neighbors are not more
than its own edges. On a two-way network, the star of edges of a marked node becomes at
most a triangle of edges between its neighbors: hence its name. Example: a node with edges both ways to three other nodes gets
3 * 3 - 3 = 6 new edges for 6 edges of its own, so it is marked. A node with edges both
ways to four other nodes gets 12 new edges for 8, so it stays.

Both versions look at the nodes in the same order, and the test of a node reads only
the sizes of its two sets and the count of the nodes in both. Both versions then join
the node to the chains of its neighbors in the same way
(`scgraph/helpers/node_counts_of_chains.py`). So they give the same marks.

This version differs in one way: a node gets its two sets when a neighbor is reduced,
and reads its rows of `graph` and `inverse_graph` before that. So the run does not
copy the rows of a node whose neighbors all stay.
"""

from scgraph.helpers.node_counts_of_chains import NodeCountsOfChains


def mark_star_triangle_nodes(
    graph: list[dict[int, int | float]],
    inverse_graph: list[dict[int, int | float]],
    iterations: int,
    max_node_count_of_chain: int | None,
) -> list[bool]:
    """
    Mark the nodes that the star-triangle reduction rule reduces.

    Args:
        graph: For each node, the nodes that its edges go to, with their weights.
        inverse_graph: For each node, the nodes that its edges come from, with
            their weights.
        iterations: The largest count of passes, 1 or more, or -1 to run passes
            until one marks no node.
        max_node_count_of_chain: The largest node count of a chain, 1 or more,
            or None for no limit.

    Returns:
        One mark for each node: True for a reduced node.
    """
    node_count = len(graph)
    is_reduced = [False] * node_count
    # None until a neighbor of the node is reduced
    in_sets: list[set[int] | None] = [None] * node_count
    out_sets: list[set[int] | None] = [None] * node_count
    is_dirty = bytearray(b"\x01") * node_count
    node_counts_of_chains = (
        None
        if max_node_count_of_chain is None
        else NodeCountsOfChains(node_count, max_node_count_of_chain)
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
            pair_count = in_count * out_count
            # The nodes in both sets are not more than the smaller set: most
            # nodes that stay are known here, before the count of these nodes
            if removed and pair_count <= removed + min(in_count, out_count):
                if in_ids is None:
                    in_ids = set(in_row)
                    in_ids.discard(node_id)
                    out_ids = set(out_row)
                    out_ids.discard(node_id)
                if pair_count - len(in_ids & out_ids) <= removed and (
                    node_counts_of_chains is None
                    or node_counts_of_chains.join_node_to_chains_of_its_neighbors(
                        node_id,
                        graph[node_id],
                        inverse_graph[node_id],
                        is_reduced,
                    )
                ):
                    is_reduced[node_id] = True
                    marked_count += 1
                    in_sets[node_id] = out_sets[node_id] = None
                    for in_id in in_ids:
                        out_ids_of_in_id = out_sets[in_id]
                        if out_ids_of_in_id is None:
                            in_sets[in_id] = set(inverse_graph[in_id])
                            in_sets[in_id].discard(in_id)
                            out_ids_of_in_id = out_sets[in_id] = set(
                                graph[in_id]
                            )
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
