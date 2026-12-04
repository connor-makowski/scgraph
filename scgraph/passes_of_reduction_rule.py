"""
This module is the pure-Python version of the C++ function
`mark_nodes_to_reduce`. It runs the passes of a reduction rule, one of the
reduction rules that `Graph.reduce` marks the nodes with. This module is
internal. `scgraph/cpp/src/passes_of_reduction_rule.hpp` explains the passes,
their data, their two stages and their values, with examples. Read it first.

A reduction rule gives one test. The test reads the in-neighbors and the
out-neighbors of a node in the reduced graph, and tells whether the rule can
reduce the node. The passes run the test on the nodes, mark the nodes that pass
it, and update the reduced graph after each mark. They limit every chain of
marked nodes to `max_node_count_of_chain` nodes or fewer
(`scgraph/helpers/node_counts_of_chains.py`).

Both versions run the same two stages with the same tests in the same order, so
they give the same marks. This version differs in two ways. It runs the windows
of stage 1 one after the other, on one thread. And a node gets its own
`in_neighbor_ids` and `out_neighbor_ids` when a neighbor is reduced. Before
that, the test reads the keys of its rows of `graph` and `inverse_graph`.
"""

from collections.abc import Callable, Container, Set

from scgraph.helpers.node_counts_of_chains import NodeCountsOfChains

# The node count of a window of stage 1. The two builds give the same marks only
# with the same window, so this value is the one of
# scgraph/cpp/src/passes_of_reduction_rule.hpp. The section WHY THESE VALUES of
# that file says why the window is a constant and why it has this value.
NODE_COUNT_OF_WINDOW_OF_PASSES = 4096


def mark_nodes_to_reduce(
    graph: list[dict[int, int | float]],
    inverse_graph: list[dict[int, int | float]],
    iterations: int,
    max_node_count_of_chain: int | None,
    can_reduce_node: Callable[
        [Set[int], Set[int], Callable[[int], Container[int]]], bool
    ],
) -> list[bool]:
    """
    Mark the nodes that pass the test of a reduction rule.

    Args:
        graph: For each node, the nodes that its edges go to, with their weights.
        inverse_graph: For each node, the nodes that its edges come from, with
            their weights.
        iterations: The largest count of passes of each stage, 1 or more, or -1
            to run passes until one marks no node.
        max_node_count_of_chain: The largest node count of a chain, 1 or more,
            or None for no limit.
        can_reduce_node: The test of the reduction rule. It gets the
            in-neighbors and the out-neighbors of a node in the reduced graph,
            and a function that gives the out-neighbors of another node.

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
    node_counts_of_chains = (
        None
        if max_node_count_of_chain is None
        else NodeCountsOfChains(node_count, max_node_count_of_chain)
    )

    def get_out_neighbor_ids(node_id: int) -> Container[int]:
        # Until a neighbor of the node is reduced, its row of `graph` gives
        # its out-neighbors. The row can hold the node itself, but a test
        # never searches a node in its own out-neighbors.
        out_neighbor_ids = out_neighbor_ids_in_the_reduced_graph[node_id]
        return graph[node_id] if out_neighbor_ids is None else out_neighbor_ids

    def mark(
        node_id: int, in_neighbor_ids: Set[int], out_neighbor_ids: Set[int]
    ) -> None:
        # Each in-neighbor loses the node and gets its out-neighbors. Each
        # out-neighbor loses it and gets its in-neighbors. They get
        # has_changed_neighbors set. A neighbor gets its own neighbor ids
        # first, from the keys of its rows.
        is_reduced[node_id] = True
        in_neighbor_ids_in_the_reduced_graph[node_id] = (
            out_neighbor_ids_in_the_reduced_graph[node_id]
        ) = None
        for in_id in in_neighbor_ids:
            out_neighbor_ids_of_in_id = out_neighbor_ids_in_the_reduced_graph[
                in_id
            ]
            if out_neighbor_ids_of_in_id is None:
                in_neighbor_ids_in_the_reduced_graph[in_id] = inverse_graph[
                    in_id
                ].keys() - {in_id}
                out_neighbor_ids_of_in_id = (
                    out_neighbor_ids_in_the_reduced_graph[in_id]
                ) = graph[
                    in_id
                ].keys() - {
                    in_id
                }
            out_neighbor_ids_of_in_id.discard(node_id)
            out_neighbor_ids_of_in_id.update(out_neighbor_ids)
            out_neighbor_ids_of_in_id.discard(in_id)
            has_changed_neighbors[in_id] = 1
        for out_id in out_neighbor_ids:
            in_neighbor_ids_of_out_id = in_neighbor_ids_in_the_reduced_graph[
                out_id
            ]
            if in_neighbor_ids_of_out_id is None:
                out_neighbor_ids_in_the_reduced_graph[out_id] = graph[
                    out_id
                ].keys() - {out_id}
                in_neighbor_ids_of_out_id = (
                    in_neighbor_ids_in_the_reduced_graph[out_id]
                ) = inverse_graph[
                    out_id
                ].keys() - {
                    out_id
                }
            in_neighbor_ids_of_out_id.discard(node_id)
            in_neighbor_ids_of_out_id.update(in_neighbor_ids)
            in_neighbor_ids_of_out_id.discard(out_id)
            has_changed_neighbors[out_id] = 1

    def run_passes(first_node_id: int, end_node_id: int) -> None:
        # Test the nodes of the range with has_changed_neighbors set, in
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
                        # The keys of a row hold the neighbors of the node,
                        # and the node itself when it has an edge to itself.
                        in_row = inverse_graph[node_id]
                        out_row = graph[node_id]
                        in_neighbor_ids = (
                            in_row.keys() - {node_id}
                            if node_id in in_row
                            else in_row.keys()
                        )
                        out_neighbor_ids = (
                            out_row.keys() - {node_id}
                            if node_id in out_row
                            else out_row.keys()
                        )
                    if can_reduce_node(
                        in_neighbor_ids, out_neighbor_ids, get_out_neighbor_ids
                    ) and (
                        node_counts_of_chains is None
                        or node_counts_of_chains.join_node_to_chains_of_its_neighbors(
                            node_id,
                            graph[node_id],
                            inverse_graph[node_id],
                            is_reduced,
                        )
                    ):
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
    for first_node_id in range(0, node_count, NODE_COUNT_OF_WINDOW_OF_PASSES):
        # `end_node_id` is the first node id after the window.
        end_node_id = min(
            node_count, first_node_id + NODE_COUNT_OF_WINDOW_OF_PASSES
        )
        for node_id in range(first_node_id, end_node_id):
            row = graph[node_id]
            inverse_row = inverse_graph[node_id]
            has_neighbor_outside_its_window[node_id] = (
                bool(row)
                and (min(row) < first_node_id or max(row) >= end_node_id)
                or bool(inverse_row)
                and (
                    min(inverse_row) < first_node_id
                    or max(inverse_row) >= end_node_id
                )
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
