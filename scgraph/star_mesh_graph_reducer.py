"""
This module gives the test of the star-mesh reduction rule, one of the
reduction rules that `Graph.reduce` marks the nodes with. It is the pure-Python
version of the C++ function `has_no_more_missing_edges_than_edges`. This module
is internal. `scgraph/cpp/src/star_mesh_graph_reducer.hpp` explains the test,
with an example, and `scgraph/passes_of_reduction_rule.py` runs it.

The test passes when the missing edges between the neighbors of a node are not
more than its own edges. A missing edge is a pair of an in-neighbor and an
out-neighbor of the node, two different nodes, with no edge yet. Example: a
node has edges both ways with four other nodes, and two pairs of these nodes
are joined both ways. Its neighbors make 12 pairs, and 4 of them have an edge,
so 8 edges are missing for the 8 edges of the node. The node passes.
"""

from collections.abc import Callable, Container, Set

from scgraph.star_triangle_graph_reducer import (
    has_no_more_new_edges_than_edges,
)

# This value is the same as in scgraph/cpp/src/star_mesh_graph_reducer.hpp,
# which gives its reason.
STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES = 16


def has_no_more_missing_edges_than_edges(
    in_neighbor_ids: Set[int],
    out_neighbor_ids: Set[int],
    get_out_neighbor_ids: Callable[[int], Container[int]],
) -> bool:
    """
    Tell whether the missing edges between the neighbors of a node are not
    more than its own edges.

    Args:
        in_neighbor_ids: The in-neighbors of the node in the reduced graph.
        out_neighbor_ids: The out-neighbors of the node in the reduced graph.
        get_out_neighbor_ids: A function that gives the out-neighbors of
            another node in the reduced graph.

    Returns:
        True when the node passes the test.
    """
    if has_no_more_new_edges_than_edges(
        in_neighbor_ids, out_neighbor_ids, get_out_neighbor_ids
    ):
        return True
    removed = len(in_neighbor_ids) + len(out_neighbor_ids)
    if (
        removed == 0
        or len(in_neighbor_ids)
        > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES
        or len(out_neighbor_ids)
        > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES
    ):
        return False
    missing = 0
    for in_id in in_neighbor_ids:
        out_neighbor_ids_of_in_id = get_out_neighbor_ids(in_id)
        for out_id in out_neighbor_ids:
            if out_id != in_id and out_id not in out_neighbor_ids_of_in_id:
                missing += 1
                if missing > removed:
                    return False
    return True
