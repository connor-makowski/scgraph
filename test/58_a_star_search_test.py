import pytest

from helpers import CppGraph, needs_the_cpp_extension

# A square lattice of 12 x 12 nodes; each node is linked to its neighbors in
# its row and in its column by edges of length 1. The node at (row, column) has
# the id `row * 12 + column`.
SIDE = 12
LATTICE = [
    {
        neighbor_row * SIDE + neighbor_column: 1.0
        for neighbor_row, neighbor_column in (
            (row - 1, column),
            (row + 1, column),
            (row, column - 1),
            (row, column + 1),
        )
        if 0 <= neighbor_row < SIDE and 0 <= neighbor_column < SIDE
    }
    for row in range(SIDE)
    for column in range(SIDE)
]
corner = 0
center = 6 * SIDE + 6

# Nodes 0, 1, 2, 3, 6 and 7 have degree 4 or more, so create_reduction() keeps
# them. Nodes 4 and 5 form a tail that create_reduction() hides. Two routes go
# from node 0 to node 3: 0 -> 1 -> 3 (length 2) and 0 -> 2 -> 3 (length 3). Then
# the tail 3 -> 4 -> 5 has length 2.
GRAPH_WITH_A_TAIL = [
    {1: 1.0, 2: 1.5, 6: 9.0, 7: 9.0},
    {0: 1.0, 3: 1.0, 6: 9.0, 7: 9.0, 2: 9.0},
    {0: 1.5, 3: 1.5, 6: 9.0, 7: 9.0, 1: 9.0},
    {1: 1.0, 2: 1.5, 4: 1.0, 6: 9.0, 7: 9.0},
    {3: 1.0, 5: 1.0},
    {4: 1.0},
    {0: 9.0, 1: 9.0, 2: 9.0, 3: 9.0, 7: 9.0},
    {0: 9.0, 1: 9.0, 2: 9.0, 3: 9.0, 6: 9.0},
]


def _count_heuristic_calls(graph_class, destination_id):
    """Number of calls of the heuristic by one A* search from the corner."""
    calls = []

    def straight_line(node, destination):
        calls.append(node)
        rows = node // SIDE - destination // SIDE
        columns = node % SIDE - destination % SIDE
        return (rows**2 + columns**2) ** 0.5

    graph_class(LATTICE).a_star(
        corner, destination_id, heuristic_fn=straight_line
    )
    return len(calls)


def test_a_star_searches_no_wider_when_the_destination_is_off_the_graph(
    graph_class,
):
    # An exit distance joins the destination node to a point off the graph
    on_the_graph = _count_heuristic_calls(graph_class, {center: 0.0})
    off_the_graph = _count_heuristic_calls(graph_class, {center: 5.0})
    assert off_the_graph == on_the_graph


def test_a_star_with_more_than_four_destinations_does_not_call_the_heuristic(
    graph_class,
):
    five_nodes_around_the_center = {
        center: 0.0,
        center - 1: 0.0,
        center + 1: 0.0,
        center - SIDE: 0.0,
        center + SIDE: 0.0,
    }
    calls = _count_heuristic_calls(graph_class, five_nodes_around_the_center)
    assert calls == 0


def test_a_star_returns_the_shortest_path_when_the_heuristic_is_not_consistent(
    graph_class,
):
    # Two routes from node 0 to node 3, then one way to node 5:
    # 0 -> 1 -> 3 has length 2, and 0 -> 2 -> 3 has length 3.
    two_routes = graph_class(
        [{1: 1.0, 2: 1.5}, {3: 1.0}, {3: 1.5}, {4: 1.0}, {5: 1.0}, {}]
    )

    # The distance left from node 1 to node 5 is 3.0: a heuristic of 2.9 never
    # exceeds the distance left. The heuristic drops by 2.9 along the edge
    # 1 -> 3, which is 1 long: it is not consistent, and the search first
    # reaches node 3 by the long route.
    def high_at_node_1(node, destination):
        return 2.9 if node == 1 else 0.0

    assert two_routes.a_star(0, 5, heuristic_fn=high_at_node_1) == {
        "path": [0, 1, 3, 4, 5],
        "weight": 4.0,
    }


def test_a_star_on_a_reduced_graph_returns_the_shortest_path_with_a_heuristic_to_the_destination(
    graph_class,
):
    graph_with_reduced_tail = graph_class(GRAPH_WITH_A_TAIL)
    graph_with_reduced_tail.create_reduction()

    # The distance left from node 1 to the destination 5 is 3.0, so 2.9 is a
    # lower bound. With the boundary node 3 in place of node 5, the heuristic
    # of node 1 would be 2.9 + 2.0 = 4.9, above the distance left. The search
    # would then return the route 0 -> 2 -> 3 -> 4 -> 5, of length 5.0.
    def high_at_node_1(node, destination):
        return 2.9 if node == 1 else 0.0

    assert graph_with_reduced_tail.a_star(
        0, 5, heuristic_fn=high_at_node_1
    ) == {
        "path": [0, 1, 3, 4, 5],
        "weight": 4.0,
    }


# On a reduced graph of three levels, the heuristic gets the node ids of the
# lattice, so the straight line stays a lower bound. Node 78 is at (6, 6) and
# node 70 at (5, 10): the shortest route has 1 + 4 = 5 edges.
def test_a_star_gives_the_heuristic_the_node_ids_of_a_graph_of_three_levels(
    graph_class,
):
    lattice = graph_class(LATTICE)
    lattice.create_reduction(level_count=3, max_node_count_of_chain=4)

    def straight_line(node, destination):
        rows = node // SIDE - destination // SIDE
        columns = node % SIDE - destination % SIDE
        return (rows**2 + columns**2) ** 0.5

    assert lattice.a_star(78, 70, heuristic_fn=straight_line)["weight"] == 5.0


def test_a_star_returns_the_shortest_path_when_its_heuristic_calls_a_star(
    graph_class,
):
    graph = graph_class(GRAPH_WITH_A_TAIL)
    # A chain of 64 nodes, larger than the graph of the outer search. The
    # inner search starts at node 40, which the outer graph does not have.
    chain = graph_class([{node + 1: 1.0} for node in range(63)] + [{}])

    def heuristic_that_searches_the_chain(node, destination):
        chain.a_star(40, 63, heuristic_fn=lambda node, destination: 0.0)
        return 0.0

    assert graph.a_star(
        0, 5, heuristic_fn=heuristic_that_searches_the_chain
    ) == {
        "path": [0, 1, 3, 4, 5],
        "weight": 4.0,
    }


@needs_the_cpp_extension
def test_a_star_raises_when_its_heuristic_changes_the_graph():
    # A line of 9 nodes. The edit drops the reduction that the search reads.
    line = CppGraph(
        [{1: 1.0}]
        + [{node - 1: 1.0, node + 1: 1.0} for node in range(1, 8)]
        + [{7: 1.0}]
    )
    line.create_reduction(max_node_count_of_chain=2)

    def heuristic_that_adds_an_edge(node, destination):
        line.add_edge(0, 8, 1.0)
        return 0.0

    with pytest.raises(RuntimeError, match="changed during the search"):
        line.a_star(0, 8, heuristic_fn=heuristic_that_adds_an_edge)
    assert line.a_star(0, 8)["path"] == [0, 8]
