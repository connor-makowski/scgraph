"""
This module gives the test of the star-triangle reduction rule, one of the
reduction rules that `Graph.reduce` marks the nodes with. It is the pure-Python
version of the C++ function `has_no_more_new_edges_than_edges`. This module is
internal. `scgraph/cpp/src/star_triangle_graph_reducer.hpp` explains the test,
with an example, and `scgraph/passes_of_reduction_rule.py` runs it.

The test passes when the new edges between the neighbors of a node are not more
than its own edges. On a two-way network, the star of edges of a marked node
becomes at most a triangle of edges between its neighbors: hence its name.
Example: a node with edges both ways to three other nodes gets 3 * 3 - 3 = 6
new edges for 6 edges of its own, so it passes. A node with edges both ways to
four other nodes gets 12 new edges for 8, so it stays.
"""

from collections.abc import Callable, Container, Set


def has_no_more_new_edges_than_edges(
    in_neighbor_ids: Set[int],
    out_neighbor_ids: Set[int],
    get_out_neighbor_ids: Callable[[int], Container[int]],
) -> bool:
    """
    Tell whether the new edges between the neighbors of a node are not more
    than its own edges.

    Args:
        in_neighbor_ids: The in-neighbors of the node in the reduced graph.
        out_neighbor_ids: The out-neighbors of the node in the reduced graph.
        get_out_neighbor_ids: A function that gives the out-neighbors of
            another node. This test does not call it.

    Returns:
        True when the node passes the test.
    """
    in_count, out_count = len(in_neighbor_ids), len(out_neighbor_ids)
    removed = in_count + out_count
    pair_count = in_count * out_count
    # The nodes in both are not more than the smaller count. So most nodes
    # that stay are known before the count of these nodes.
    return (
        removed != 0
        and pair_count <= removed + min(in_count, out_count)
        and pair_count - len(in_neighbor_ids & out_neighbor_ids) <= removed
    )
