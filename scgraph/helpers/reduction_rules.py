"""
This module gives the tests of the reduction rules that `Graph.reduce`
marks the nodes with. It is the pure-Python version of
`scgraph/cpp/src/reduction_rules.hpp`, which explains each test with an
example. This module is internal. `scgraph/helpers/node_marking.py`
runs the tests.
"""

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
    than its own edges: the test of the star-triangle reduction rule. Example:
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
    more than its own edges: the test of the star-mesh reduction rule. A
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
    for in_id in in_neighbor_ids:
        out_neighbor_ids_of_in_id = (
            neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_id)
        )
        for out_id in out_neighbor_ids:
            if out_id != in_id and out_id not in out_neighbor_ids_of_in_id:
                missing += 1
                if missing > removed:
                    return False
    return True


def has_no_more_missing_edges_than_edges_plus(
    node_id: int,
    neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph,
    max_extra_edge_count: int,
) -> bool:
    """
    Tell whether the missing edges between the neighbors of a node are not
    more than its own edges plus `max_extra_edge_count`. It is a test of the
    next level of the star-cluster reduction rule. This test has no limit on
    the count of neighbors. Example: a node has edges both ways with four other
    nodes, and no edge joins two of them. Its 8 edges leave 12 missing edges,
    so the node passes with `max_extra_edge_count` 4, and stays with 2.
    `scgraph/cpp/src/reduction_rules.hpp` explains the test.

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
    for in_id in in_neighbor_ids:
        out_neighbor_ids_of_in_id = (
            neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_id)
        )
        for out_id in out_neighbor_ids:
            if out_id != in_id and out_id not in out_neighbor_ids_of_in_id:
                missing += 1
                if missing > max_missing:
                    return False
    return True


def has_neighbor(
    node_id: int, neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph
) -> bool:
    """
    Tell whether a node has an in-neighbor or an out-neighbor in the reduced
    graph. It is the last test of the next level of the star-cluster reduction
    rule.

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
