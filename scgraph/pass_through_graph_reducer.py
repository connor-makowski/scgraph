"""
This module gives the test of the pass-through reduction rule, one of the
reduction rules that `Graph.reduce` marks the nodes with. It is the pure-Python
version of the C++ function `is_pass_through_node`. This module is internal.
`scgraph/cpp/src/pass_through_graph_reducer.hpp` explains the test, with an
example, and `scgraph/passes_of_reduction_rule.py` runs it.

A pass-through node offers no choice: a shortest route that enters it has one
way to leave it. A node is a pass-through node in the reduced graph in two
cases. In the first case, it has one out-neighbor, and one in-neighbor or more.
In the second case, it has two out-neighbors, and every in-neighbor is one of
them.
"""

from collections.abc import Callable, Container, Set


def is_pass_through_node(
    in_neighbor_ids: Set[int],
    out_neighbor_ids: Set[int],
    get_out_neighbor_ids: Callable[[int], Container[int]],
) -> bool:
    """
    Tell whether a node is a pass-through node in the reduced graph.

    Args:
        in_neighbor_ids: The in-neighbors of the node in the reduced graph.
        out_neighbor_ids: The out-neighbors of the node in the reduced graph.
        get_out_neighbor_ids: A function that gives the out-neighbors of
            another node. This test does not call it.

    Returns:
        True when the node is a pass-through node.
    """
    out_count = len(out_neighbor_ids)
    return bool(in_neighbor_ids) and (
        out_count == 1
        or (out_count == 2 and in_neighbor_ids <= out_neighbor_ids)
    )
