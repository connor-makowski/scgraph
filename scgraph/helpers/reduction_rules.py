"""
This module defines every reduction rule that `Graph.create_reduction` accepts.
A node test tells whether a reduction rule marks one node. A reduction rule gives
one node test or more. The dict `REDUCTION_RULES` gives each reduction rule by
its name. `scgraph/graph_reducer.py` (THE SECOND LEVEL) explains the second level.
`SECOND_LEVEL_TESTS` holds the node tests of a second level, and
`should_add_second_level` tells whether a graph gets a second level. This module is
the pure-Python version of `scgraph/cpp/src/reduction_rules.hpp`, which explains
each test and rule with examples. Read it first. This module is internal.
`scgraph/helpers/node_marking.py` runs the tests.
"""

from collections.abc import Callable
from functools import partial

from scgraph.helpers.node_marking import NeighborsInTheReducedGraph

# This value is the same as in scgraph/cpp/src/reduction_rules.hpp, which gives
# its reason.
STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES = 16


def is_pass_through_node(
    node_id: int, neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph
) -> bool:
    """
    Tell whether a node is a pass-through node in the reduced graph. A
    pass-through node offers no choice: a shortest route that enters it has one
    way to leave it. It has one out-neighbor, and one in-neighbor or more. Or
    it has two out-neighbors, and every in-neighbor is one of them.

    Args:
        node_id: The id of the node.
        neighbors_in_the_reduced_graph: The neighbors of every node in the
            reduced graph.

    Returns:
        True when the node passes the test.
    """
    in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id)
    out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(
        node_id
    )
    out_count = len(out_neighbor_ids)
    return bool(in_neighbor_ids) and (
        out_count == 1
        or (out_count == 2 and in_neighbor_ids <= out_neighbor_ids)
    )


def has_no_more_new_edges_than_edges(
    node_id: int, neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph
) -> bool:
    """
    Tell whether the new edges between the neighbors of a node are not more
    than its own edges. This function is the test of the star-triangle
    reduction rule. Example:
    a node with edges both ways to three other nodes gets 3 * 3 - 3 = 6 new
    edges for 6 edges of its own, so it passes. A node with edges both ways to
    four other nodes gets 12 new edges for 8, so it stays.

    Args:
        node_id: The id of the node.
        neighbors_in_the_reduced_graph: The neighbors of every node in the
            reduced graph.

    Returns:
        True when the node passes the test.
    """
    in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id)
    out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(
        node_id
    )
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


def has_no_more_missing_edges_than_edges(
    node_id: int, neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph
) -> bool:
    """
    Tell whether the missing edges between the neighbors of a node are not
    more than its own edges. This function is the test of the star-mesh
    reduction rule. A
    missing edge is a pair of an in-neighbor and an out-neighbor of the node,
    two different nodes, with no edge yet. Example: a node has edges both ways
    with four other nodes, and two pairs of these nodes are joined both ways.
    Its neighbors make 12 pairs, and 4 of them have an edge, so 8 edges are
    missing for the 8 edges of the node. The node passes.

    Args:
        node_id: The id of the node.
        neighbors_in_the_reduced_graph: The neighbors of every node in the
            reduced graph.

    Returns:
        True when the node passes the test.
    """
    if has_no_more_new_edges_than_edges(
        node_id, neighbors_in_the_reduced_graph
    ):
        return True
    in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id)
    out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(
        node_id
    )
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
    for in_neighbor_id in in_neighbor_ids:
        out_neighbor_ids_of_in_neighbor = (
            neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_neighbor_id)
        )
        for out_neighbor_id in out_neighbor_ids:
            if (
                out_neighbor_id != in_neighbor_id
                and out_neighbor_id not in out_neighbor_ids_of_in_neighbor
            ):
                missing += 1
                if missing > removed:
                    return False
    return True


def has_no_more_extra_edges_than(
    node_id: int,
    neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph,
    max_extra_edge_count: int,
) -> bool:
    """
    Tell whether a node has no more than `max_extra_edge_count` extra edges.
    A missing edge goes from an in-neighbor of the node to a different
    out-neighbor, where the graph has no such edge. The extra edges of a node are its
    missing edges minus its own edges. It is a test of the second level
    (`scgraph/graph_reducer.py`, THE SECOND LEVEL). Unlike the star-mesh
    test, this test has no limit on the count of neighbors. Example: a node has
    edges both ways with four other nodes, and no edge joins two of them. The
    node has 8 edges and 12 missing edges, so it has 4 extra edges. It passes
    with `max_extra_edge_count` 4, and stays with 2.
    `scgraph/cpp/src/reduction_rules.hpp` explains the test and its bounds.

    Args:
        node_id: The id of the node.
        neighbors_in_the_reduced_graph: The neighbors of every node in the
            reduced graph.
        max_extra_edge_count: The count of missing edges that the node may
            have above the count of its own edges, 0 or more.

    Returns:
        True when the node passes the test.
    """
    in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id)
    out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(
        node_id
    )
    removed = len(in_neighbor_ids) + len(out_neighbor_ids)
    if removed == 0:
        return False
    max_missing = removed + max_extra_edge_count
    if len(in_neighbor_ids) * len(out_neighbor_ids) <= max_missing:
        return True
    missing = 0
    for in_neighbor_id in in_neighbor_ids:
        out_neighbor_ids_of_in_neighbor = (
            neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_neighbor_id)
        )
        for out_neighbor_id in out_neighbor_ids:
            if (
                out_neighbor_id != in_neighbor_id
                and out_neighbor_id not in out_neighbor_ids_of_in_neighbor
            ):
                missing += 1
                if missing > max_missing:
                    return False
    return True


def has_neighbor(
    node_id: int, neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph
) -> bool:
    """
    Tell whether a node has an in-neighbor or an out-neighbor in the reduced
    graph. It is the last test of the second level.

    Args:
        node_id: The id of the node.
        neighbors_in_the_reduced_graph: The neighbors of every node in the
            reduced graph.

    Returns:
        True when the node passes the test.
    """
    return bool(
        neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id)
        or neighbors_in_the_reduced_graph.out_neighbor_ids_of(node_id)
    )


ReductionTest = Callable[[int, NeighborsInTheReducedGraph], bool]

# Every reduction rule that `Graph.create_reduction` accepts, mapped to its
# node test for the first level.
REDUCTION_RULES: dict[str, ReductionTest] = {
    "star_triangle": has_no_more_new_edges_than_edges,
    "star_mesh": has_no_more_missing_edges_than_edges,
    "pass_through": is_pass_through_node,
}

# The tests of the second level, for `level_count=2`, in the order of their runs.
# They do not depend on the reduction rule of the first level.
# `scgraph/cpp/src/reduction_rules.hpp` explains the progression of bounds.
SECOND_LEVEL_TESTS: tuple[ReductionTest, ...] = (
    *(
        partial(
            has_no_more_extra_edges_than,
            max_extra_edge_count=max_extra_edge_count,
        )
        for max_extra_edge_count in (
            1,
            2,
            4,
            8,
            16,
            32,
            64,
            128,
            256,
            512,
            1024,
        )
    ),
    has_neighbor,
)


def should_add_second_level(
    kept_node_count: int, max_node_count_of_chain: int
) -> bool:
    """
    Tell whether a reduced graph gets a second level.

    A graph gets a second level only when it has more kept nodes than one chain
    can contain. `should_add_second_level` in `reduction_rules.hpp` explains why.

    Args:
        kept_node_count: Count of kept nodes of the first level.
        max_node_count_of_chain: Largest node count of a chain.

    Returns:
        True when `kept_node_count` is greater than `max_node_count_of_chain`.
    """
    return kept_node_count > max_node_count_of_chain


# An automatic level stops when a pass hides fewer than 30 % of nodes because
# the extra boundary scans outweigh the smaller core.
MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL = 30
# An automatic level stops at 3 chain limits of kept nodes or fewer because
# fewer nodes collapse into one or two dense chains.
MIN_CHAINS_FOR_AUTO_LEVEL = 3
# Cap automatic levels at 16 to bound recursion depth on pathological graphs.
MAX_AUTO_LEVEL_COUNT = 16


def should_add_auto_level(
    kept_node_count: int, max_node_count_of_chain: int
) -> bool:
    """Return True when `kept_node_count` is large enough for another automatic level."""
    return kept_node_count > MIN_CHAINS_FOR_AUTO_LEVEL * max_node_count_of_chain
