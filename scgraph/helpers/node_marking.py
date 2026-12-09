"""
This module is the pure-Python version of the C++ function
`mark_reduced_nodes`. It marks the nodes that a reduction rule reduces, in
passes. `Graph.create_reduction` calls it. This module is internal.
`scgraph/cpp/src/node_marking.hpp` explains the passes, their data, their two
stages and their values, with examples. Read it first.

A reduction rule gives one test or more. A test reads the in-neighbors and the
out-neighbors of a node in the reduced graph, and tells whether the reduction
rule can reduce the node. The passes run a test on the nodes, mark the nodes
that pass it, and update the reduced graph after each mark. They limit every
chain of marked nodes to `max_node_count_of_chain` nodes or fewer
(`scgraph/helpers/node_counts_of_chains.py`). The first test runs in the two
stages. Each later test then runs in passes over all the nodes, on the same
reduced graph.

Both versions run the same stages with the same tests in the same order, so
they give the same marks. This version differs in two ways. It runs the windows
of stage 1 one after the other, on one thread. And a node gets its own
`in_neighbor_ids` and `out_neighbor_ids` when a neighbor is reduced. Before
that, `NeighborsInTheReducedGraph` reads the keys of its rows of `graph` and
`inverse_graph`.
"""

from collections.abc import Callable, Sequence, Set

from scgraph.helpers.node_counts_of_chains import NodeCountsOfChains

# The node count of a window of stage 1. The two builds give the same marks only
# with the same window, so this value is the one of
# scgraph/cpp/src/node_marking.hpp. The section WHY THESE VALUES of
# that file says why the window is a constant and why it has this value.
NODE_COUNT_OF_WINDOW = 4096


class NeighborsInTheReducedGraph:
    """
    The in-neighbors and the out-neighbors of every node in the reduced graph.
    `scgraph/cpp/src/neighbors_in_the_reduced_graph.hpp` explains them.
    """

    def __init__(
        self,
        graph: list[dict[int, int | float]],
        inverse_graph: list[dict[int, int | float]],
    ):
        self._graph = graph
        self._inverse_graph = inverse_graph
        # Each entry is None until a neighbor of the node is reduced.
        self._in_neighbor_ids: list[set[int] | None] = [None] * len(graph)
        self._out_neighbor_ids: list[set[int] | None] = [None] * len(graph)

    def in_neighbor_ids_of(self, node_id: int) -> Set[int]:
        """Return the in-neighbors of a node in the reduced graph."""
        in_neighbor_ids = self._in_neighbor_ids[node_id]
        if in_neighbor_ids is not None:
            return in_neighbor_ids
        # The keys of a row hold the neighbors of the node, and the node itself
        # when it has an edge to itself.
        row = self._inverse_graph[node_id]
        return row.keys() - {node_id} if node_id in row else row.keys()

    def out_neighbor_ids_of(self, node_id: int) -> Set[int]:
        """Return the out-neighbors of a node in the reduced graph."""
        out_neighbor_ids = self._out_neighbor_ids[node_id]
        if out_neighbor_ids is not None:
            return out_neighbor_ids
        row = self._graph[node_id]
        return row.keys() - {node_id} if node_id in row else row.keys()

    def replace_marked_node_by_its_neighbors(
        self, marked_node_id: int, on_changed_neighbors: Callable[[int], None]
    ) -> None:
        """
        Remove a marked node from the neighbor ids of its neighbors, and add
        its neighbors to them. Call `on_changed_neighbors` for each neighbor.
        """
        in_neighbor_ids = self.in_neighbor_ids_of(marked_node_id)
        out_neighbor_ids = self.out_neighbor_ids_of(marked_node_id)
        # No test reads the neighbor ids of a marked node again.
        self._in_neighbor_ids[marked_node_id] = None
        self._out_neighbor_ids[marked_node_id] = None
        # The loops read the sets of a neighbor without a call when it has
        # them, because a call for each neighbor takes more time.
        for in_neighbor_id in in_neighbor_ids:
            out_neighbor_ids_of_in_neighbor = self._out_neighbor_ids[
                in_neighbor_id
            ]
            if out_neighbor_ids_of_in_neighbor is None:
                out_neighbor_ids_of_in_neighbor = self._make_own_neighbor_ids(
                    in_neighbor_id
                )[1]
            out_neighbor_ids_of_in_neighbor.discard(marked_node_id)
            out_neighbor_ids_of_in_neighbor.update(out_neighbor_ids)
            out_neighbor_ids_of_in_neighbor.discard(in_neighbor_id)
            on_changed_neighbors(in_neighbor_id)
        for out_neighbor_id in out_neighbor_ids:
            in_neighbor_ids_of_out_neighbor = self._in_neighbor_ids[
                out_neighbor_id
            ]
            if in_neighbor_ids_of_out_neighbor is None:
                in_neighbor_ids_of_out_neighbor = self._make_own_neighbor_ids(
                    out_neighbor_id
                )[0]
            in_neighbor_ids_of_out_neighbor.discard(marked_node_id)
            in_neighbor_ids_of_out_neighbor.update(in_neighbor_ids)
            in_neighbor_ids_of_out_neighbor.discard(out_neighbor_id)
            on_changed_neighbors(out_neighbor_id)

    def _make_own_neighbor_ids(self, node_id: int) -> tuple[set[int], set[int]]:
        # A node gets its own sets when a neighbor of the node is reduced.
        in_neighbor_ids = set(self.in_neighbor_ids_of(node_id))
        out_neighbor_ids = set(self.out_neighbor_ids_of(node_id))
        self._in_neighbor_ids[node_id] = in_neighbor_ids
        self._out_neighbor_ids[node_id] = out_neighbor_ids
        return in_neighbor_ids, out_neighbor_ids


def mark_reduced_nodes(
    graph: list[dict[int, int | float]],
    inverse_graph: list[dict[int, int | float]],
    iterations: int,
    max_node_count_of_chain: int | None,
    reduction_tests: Sequence[
        Callable[[int, NeighborsInTheReducedGraph], bool]
    ],
) -> list[bool]:
    """
    Mark the nodes that pass the tests of a reduction rule.

    Args:
        graph: For each node, the nodes that its edges go to, with their weights.
        inverse_graph: For each node, the nodes that its edges come from, with
            their weights.
        iterations: The largest count of passes of each stage and of each later
            test, 1 or more, or -1 to run passes until one marks no node.
        max_node_count_of_chain: The largest node count of a chain, 1 or more,
            or None for no limit.
        reduction_tests: The tests of the reduction rule, one or more, in the
            order in which they run. A test gets the id of a node and the
            neighbors of every node in the reduced graph.

    Returns:
        One mark for each node: True for a reduced node.
    """
    node_count = len(graph)
    is_reduced = [False] * node_count
    neighbors_in_the_reduced_graph = NeighborsInTheReducedGraph(
        graph, inverse_graph
    )
    has_changed_neighbors = bytearray(b"\x01") * node_count
    has_neighbor_outside_its_window = bytearray(node_count)
    node_counts_of_chains = (
        None
        if max_node_count_of_chain is None
        else NodeCountsOfChains(node_count, max_node_count_of_chain)
    )

    def set_has_changed_neighbors(node_id: int) -> None:
        has_changed_neighbors[node_id] = 1

    def run_passes(
        first_node_id: int,
        end_node_id: int,
        can_reduce_node: Callable[[int, NeighborsInTheReducedGraph], bool],
    ) -> None:
        # Test the nodes of the range with has_changed_neighbors set, in
        # ascending id, pass after pass, until a pass marks no node or
        # `iterations` passes are done.
        # `end_node_id` is the first node id after the range.
        pass_count = 0
        while pass_count != iterations:
            has_marked = False
            node_id = has_changed_neighbors.find(1, first_node_id, end_node_id)
            while node_id != -1:
                has_changed_neighbors[node_id] = 0
                if (
                    not has_neighbor_outside_its_window[node_id]
                    and can_reduce_node(node_id, neighbors_in_the_reduced_graph)
                    and (
                        node_counts_of_chains is None
                        or node_counts_of_chains.try_to_join_node_to_chains_of_its_neighbors(
                            node_id,
                            graph[node_id],
                            inverse_graph[node_id],
                            is_reduced,
                        )
                    )
                ):
                    is_reduced[node_id] = True
                    neighbors_in_the_reduced_graph.replace_marked_node_by_its_neighbors(
                        node_id, set_has_changed_neighbors
                    )
                    has_marked = True
                node_id = has_changed_neighbors.find(
                    1, node_id + 1, end_node_id
                )
            if not has_marked:
                return
            pass_count += 1

    # Stage 1 runs inside each window. A node with an edge to or from another
    # window has a neighbor outside its window, and stays for stage 2.
    for first_node_id in range(0, node_count, NODE_COUNT_OF_WINDOW):
        # `end_node_id` is the first node id after the window.
        end_node_id = min(node_count, first_node_id + NODE_COUNT_OF_WINDOW)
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
        run_passes(first_node_id, end_node_id, reduction_tests[0])
    # In stage 2, the nodes with a neighbor outside their window get
    # has_changed_neighbors set, and the passes run over all the nodes.
    for node_id in range(node_count):
        if has_neighbor_outside_its_window[node_id]:
            has_neighbor_outside_its_window[node_id] = 0
            has_changed_neighbors[node_id] = 1
    run_passes(0, node_count, reduction_tests[0])
    # Each later test runs passes over all the nodes. Stage 1 cannot run
    # for it, because stage 1 finds the windows from the rows of `graph` and
    # `inverse_graph`, and these rows no longer give the reduced graph. The
    # test changed, so every node that is not marked must be tested again.
    for can_reduce_node in reduction_tests[1:]:
        for node_id in range(node_count):
            if not is_reduced[node_id]:
                has_changed_neighbors[node_id] = 1
        run_passes(0, node_count, can_reduce_node)
    return is_reduced
