"""
This module defines every reduction rule that `Graph.reduce` accepts: the node
tests, the registry `REDUCTION_RULES`, argument validation
(`find_reduction_rule`), and the condition for adding a next level
(`should_add_next_level`). It is the pure-Python version of
`scgraph/cpp/src/reduction_rules.hpp`, which explains each test and rule with
examples. Read it first. This module is internal.
`scgraph/helpers/node_marking.py` runs the tests.
"""

from collections.abc import Callable
from functools import partial
from typing import NamedTuple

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


def has_no_more_extra_edges_than(
    node_id: int,
    neighbors_in_the_reduced_graph: NeighborsInTheReducedGraph,
    max_extra_edge_count: int,
) -> bool:
    """
    Tell whether a node has no more than `max_extra_edge_count` extra edges:
    its missing edges between neighbors minus its own edges. It is a test of
    the next level of the star-cluster reduction rule. Unlike the star-mesh
    test, this test has no limit on the count of neighbors. Example: a node has
    edges both ways with four other nodes, and no edge joins two of them. Its 8
    edges leave 12 missing edges, so the node passes with
    `max_extra_edge_count` 4, and stays with 2.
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


ReductionTest = Callable[[int, NeighborsInTheReducedGraph], bool]


class ReductionRule(NamedTuple):
    """The node tests of one reduction rule, for its first level and its next
    level. `next_level_tests` is empty for a reduction rule with one level."""

    name: str
    first_level_tests: tuple[ReductionTest, ...]
    next_level_tests: tuple[ReductionTest, ...] = ()


# Every reduction rule that `Graph.reduce` accepts.
# `scgraph/cpp/src/reduction_rules.hpp` explains the progression of bounds
# for `"star_cluster"`.
REDUCTION_RULES: dict[str, ReductionRule] = {
    rule.name: rule
    for rule in (
        ReductionRule(
            "star_triangle",
            (has_no_more_new_edges_than_edges,),
        ),
        ReductionRule(
            "star_mesh",
            (has_no_more_missing_edges_than_edges,),
        ),
        ReductionRule(
            "star_cluster",
            (has_no_more_missing_edges_than_edges,),
            (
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
            ),
        ),
        ReductionRule(
            "pass_through",
            (is_pass_through_node,),
        ),
    )
}


def find_reduction_rule(
    iterations: int,
    reduction_rule: str,
    max_node_count_of_chain: int | None,
) -> ReductionRule:
    """
    Validate the arguments of `reduce()` and return the matching
    `ReductionRule`.

    The C++ binding raises the same errors for `max_node_count_of_chain`
    (`read_max_node_count_of_chain` in `graph_bindings.cpp`), and
    `find_reduction_rule` in `reduction_rules.hpp` raises the same errors for
    `iterations`, `reduction_rule` and a missing chain limit.

    Args:
        iterations: Largest count of passes of each stage and of each later
            test, -1 or more.
        reduction_rule: Name of a reduction rule in `REDUCTION_RULES`.
        max_node_count_of_chain: Largest node count of a chain, 1 or more, or
            None for no limit.

    Returns:
        The `ReductionRule` named by `reduction_rule`.

    Raises:
        TypeError: An argument has the wrong type.
        ValueError: An argument is out of range, `reduction_rule` is unknown,
            or `max_node_count_of_chain` is None for a two-level rule.
    """
    if not isinstance(iterations, int):
        raise TypeError(f"iterations must be an int, not {iterations!r}")
    if iterations < -1:
        raise ValueError(f"iterations must be -1 or more, not {iterations}")
    if not isinstance(reduction_rule, str):
        raise TypeError(f"reduction_rule must be a str, not {reduction_rule!r}")
    rule = REDUCTION_RULES.get(reduction_rule)
    if rule is None:
        raise ValueError(
            "reduction_rule must be 'star_triangle', 'star_mesh',"
            f" 'star_cluster' or 'pass_through', not '{reduction_rule}'"
        )
    # Without a chain limit, one chain can contain all the kept nodes, and no
    # search would read the reduced graph of the next level
    # (`should_add_next_level`).
    if max_node_count_of_chain is None and rule.next_level_tests:
        raise ValueError(
            "max_node_count_of_chain must be an int with the reduction rule"
            f" '{reduction_rule}', not None"
        )
    if max_node_count_of_chain is not None:
        # A bool is an int in Python, but not a count of nodes.
        if not isinstance(max_node_count_of_chain, int) or isinstance(
            max_node_count_of_chain, bool
        ):
            raise TypeError(
                "max_node_count_of_chain must be an int or None, not"
                f" {max_node_count_of_chain!r}"
            )
        if max_node_count_of_chain < 1:
            raise ValueError(
                "max_node_count_of_chain must be 1 or more, not"
                f" {max_node_count_of_chain!r}"
            )
    return rule


def should_add_next_level(
    kept_node_count: int, max_node_count_of_chain: int
) -> bool:
    """
    Tell whether a reduced graph gets a next level.

    A graph gets a next level only when it has more kept nodes than one chain
    can contain. `should_add_next_level` in `reduction_rules.hpp` explains why.

    Args:
        kept_node_count: Count of kept nodes of the first level.
        max_node_count_of_chain: Largest node count of a chain.

    Returns:
        True when `kept_node_count` is greater than `max_node_count_of_chain`.
    """
    return kept_node_count > max_node_count_of_chain
