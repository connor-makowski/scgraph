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
        "length": 4.0,
    }


def test_a_star_on_reduced_graph_evaluates_heuristic_against_original_destination(
    graph_class,
):
    # Nodes 0, 1, 2, 3, 6, 7 have degree >= 4 and stay kept; nodes 4 and 5 form
    # a tail that reduce() hides. Two routes go from 0 to 3: 0 -> 1 -> 3 (length 2)
    # and 0 -> 2 -> 3 (length 3), then 3 -> 4 -> 5 (length 2).
    graph_with_reduced_tail = graph_class(
        [
            {1: 1.0, 2: 1.5, 6: 9.0, 7: 9.0},
            {0: 1.0, 3: 1.0, 6: 9.0, 7: 9.0, 2: 9.0},
            {0: 1.5, 3: 1.5, 6: 9.0, 7: 9.0, 1: 9.0},
            {1: 1.0, 2: 1.5, 4: 1.0, 6: 9.0, 7: 9.0},
            {3: 1.0, 5: 1.0},
            {4: 1.0},
            {0: 9.0, 1: 9.0, 2: 9.0, 3: 9.0, 7: 9.0},
            {0: 9.0, 1: 9.0, 2: 9.0, 3: 9.0, 6: 9.0},
        ]
    )
    graph_with_reduced_tail.reduce()

    # The distance left from node 1 to destination 5 is 3.0. If the search
    # added the boundary exit distance 2.0 (from node 3 to node 5) on top of
    # 2.9, node 1 would get key 1.0 + 4.9 = 5.9 and the search would settle the
    # longer route 0 -> 2 -> 3 -> 4 -> 5 of length 5.0 first.
    def high_at_node_1(node, destination):
        return 2.9 if node == 1 else 0.0

    assert graph_with_reduced_tail.a_star(
        0, 5, heuristic_fn=high_at_node_1
    ) == {
        "path": [0, 1, 3, 4, 5],
        "length": 4.0,
    }


def test_a_star_reentrant_heuristic_does_not_leak_reduced_destination(
    graph_class,
):
    outer = graph_class(
        [
            {1: 1.0, 2: 1.5, 6: 9.0, 7: 9.0},
            {0: 1.0, 3: 1.0, 6: 9.0, 7: 9.0, 2: 9.0},
            {0: 1.5, 3: 1.5, 6: 9.0, 7: 9.0, 1: 9.0},
            {1: 1.0, 2: 1.5, 4: 1.0, 6: 9.0, 7: 9.0},
            {3: 1.0, 5: 1.0},
            {4: 1.0},
            {0: 9.0, 1: 9.0, 2: 9.0, 3: 9.0, 7: 9.0},
            {0: 9.0, 1: 9.0, 2: 9.0, 3: 9.0, 6: 9.0},
        ]
    )
    outer.reduce()
    inner = graph_class([{1: 1.0}, {}])

    def inner_heuristic(node, destination):
        return float(destination - node)

    def outer_heuristic(node, destination):
        assert inner.a_star(0, 1, heuristic_fn=inner_heuristic)["length"] == 1.0
        return 0.0

    assert outer.a_star(0, 5, heuristic_fn=outer_heuristic) == {
        "path": [0, 1, 3, 4, 5],
        "length": 4.0,
    }


def test_a_star_reentrant_heuristic_on_larger_graph(graph_class):
    outer = graph_class([{1: 1.0, 2: 4.0}, {2: 1.0}, {}])
    larger = graph_class([{i + 1: 1.0} for i in range(63)] + [{}])

    def outer_heuristic(node, destination):
        res = larger.a_star(0, 63, heuristic_fn=lambda u, d: 0.0)
        assert res["length"] == 63.0
        return 0.0

    assert outer.a_star(0, 2, heuristic_fn=outer_heuristic) == {
        "path": [0, 1, 2],
        "length": 2.0,
    }
