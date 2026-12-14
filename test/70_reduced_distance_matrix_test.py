from copy import deepcopy
import pytest
from scgraph import GeoGraph
from scgraph.errors import PathNotFoundError


def _geograph_from_directed_graph(
    graph: list[dict[int, int | float]],
) -> tuple[GeoGraph, list[dict[str, float]]]:
    nodes = [[0.0, 0.01 * node_id] for node_id in range(len(graph))]
    geograph = GeoGraph(graph=graph, nodes=nodes)
    points = [{"latitude": point[0], "longitude": point[1]} for point in nodes]
    return geograph, points


@pytest.mark.parametrize("routes_to_the_boundary", ["stored", "searched"])
def test_reduced_distance_matrix_on_one_way_chain(routes_to_the_boundary):
    # Directed cycle: 0 -> 1 -> 2 -> 3 with weights 2, 3, 4 and return 3 -> 0 (100).
    # Nodes 1 and 2 are reduced into one chain between kept nodes 0 and 3.
    graph = [{1: 2.0}, {2: 3.0}, {3: 4.0}, {0: 100.0}]
    geograph, points = _geograph_from_directed_graph(graph)
    expected = geograph.distance_matrix(points, off_graph_circuity=0)

    geograph.create_reduction(
        max_node_count_of_chain=4,
        routes_to_the_boundary=routes_to_the_boundary,
    )
    actual = geograph.distance_matrix(points, off_graph_circuity=0)

    assert actual == [pytest.approx(row) for row in expected]
    # Forward inside the chain vs reverse around the cycle
    assert actual[1][2] == pytest.approx(3.0)
    assert actual[2][1] == pytest.approx(106.0)


@pytest.mark.parametrize("routes_to_the_boundary", ["stored", "searched"])
def test_reduced_distance_matrix_marks_unreachable_reverse_one_way_as_none(
    routes_to_the_boundary,
):
    # Pure one-way street 0 -> 1 -> 2 -> 3 with no return path.
    graph = [{1: 2.0}, {2: 3.0}, {3: 4.0}, {}]
    geograph, points = _geograph_from_directed_graph(graph)
    geograph.create_reduction(
        max_node_count_of_chain=4,
        routes_to_the_boundary=routes_to_the_boundary,
    )

    with pytest.warns(UserWarning, match=r"6 pair\(s\) of nodes have no path"):
        actual = geograph.distance_matrix(points, off_graph_circuity=0)

    assert actual == [
        [0.0, pytest.approx(2.0), pytest.approx(5.0), pytest.approx(9.0)],
        [None, 0.0, pytest.approx(3.0), pytest.approx(7.0)],
        [None, None, 0.0, pytest.approx(4.0)],
        [None, None, None, 0.0],
    ]


@pytest.mark.parametrize("routes_to_the_boundary", ["stored", "searched"])
def test_reduced_distance_matrix_matches_unreduced_on_multilevel_directed_graph(
    routes_to_the_boundary,
):
    # 5x5 directed grid with alternating one-way rows and columns and asymmetric weights.
    size = 5
    graph: list[dict[int, float]] = [{} for _ in range(size * size)]
    for row in range(size):
        for col in range(size):
            u = row * size + col
            if col + 1 < size:
                v = row * size + (col + 1)
                if row % 2 == 0:
                    graph[u][v] = 1.0 + 0.1 * row
                else:
                    graph[v][u] = 1.5 + 0.1 * col
            if row + 1 < size:
                v = (row + 1) * size + col
                if col % 2 == 0:
                    graph[u][v] = 2.0 + 0.2 * col
                else:
                    graph[v][u] = 1.2 + 0.2 * row

    geograph, points = _geograph_from_directed_graph(graph)
    expected = geograph.distance_matrix(points, off_graph_circuity=0)

    geograph.create_reduction(
        level_count="auto",
        max_node_count_of_chain=4,
        routes_to_the_boundary=routes_to_the_boundary,
    )
    actual = geograph.distance_matrix(points, off_graph_circuity=0)

    for i in range(len(points)):
        for j in range(len(points)):
            if expected[i][j] is None:
                assert actual[i][j] is None
            else:
                assert actual[i][j] == pytest.approx(expected[i][j])


def test_reduced_distance_matrix_when_every_node_is_reduced():
    # Directed path 0 -> 1 -> 2 where all nodes can be reduced into a single chain.
    graph = [{1: 2.0}, {2: 3.0}, {}]
    geograph, points = _geograph_from_directed_graph(graph)
    geograph.create_reduction(max_node_count_of_chain=10)

    with pytest.warns(UserWarning, match=r"3 pair\(s\) of nodes have no path"):
        actual = geograph.distance_matrix(points, off_graph_circuity=0)

    assert actual == [
        [0.0, pytest.approx(2.0), pytest.approx(5.0)],
        [None, 0.0, pytest.approx(3.0)],
        [None, None, 0.0],
    ]


def test_reduced_distance_matrix_with_zero_weight_edges():
    # Zero-weight path inside chain 1 -> 2, while boundary detour 1 -> 3 -> 0 -> 2 costs 20.
    graph = [{1: 5.0, 3: 10.0}, {2: 0.0, 3: 5.0}, {3: 5.0}, {0: 10.0}]
    geograph, points = _geograph_from_directed_graph(graph)
    expected = geograph.distance_matrix(points, off_graph_circuity=0)

    geograph.create_reduction(max_node_count_of_chain=4)
    actual = geograph.distance_matrix(points, off_graph_circuity=0)

    assert actual == [pytest.approx(row) for row in expected]
    assert actual[1][2] == pytest.approx(0.0)


def test_reduced_distance_matrix_skips_closed_edges():
    # Two paths from 0 to 3: 0 -> 1 -> 2 -> 3 (length 3) and 0 -> 4 -> 3 (length 10).
    # Metric "detour" closes edge 1 -> 2 with infinity.
    graph = [
        {1: 1.0, 4: 5.0},
        {0: 1.0, 2: 1.0},
        {1: 1.0, 3: 1.0},
        {2: 1.0, 4: 5.0},
        {0: 5.0, 3: 5.0},
    ]
    geograph, points = _geograph_from_directed_graph(graph)
    geograph.create_metric(
        "detour",
        weight_per_km=1.0,
        edge_weights={(1, 2): float("inf"), (2, 1): float("inf")},
    )
    expected = geograph.distance_matrix(
        points, metric="detour", off_graph_circuity=0
    )

    geograph.create_reduction(level_count="auto", max_node_count_of_chain=4)
    actual = geograph.distance_matrix(
        points, metric="detour", off_graph_circuity=0
    )

    assert actual == [pytest.approx(row) for row in expected]
    assert actual[0][3] == pytest.approx(10.0)


def test_reduced_distance_matrix_empty_single_and_duplicate_points():
    graph = [{1: 2.0}, {0: 2.0, 2: 3.0}, {1: 3.0}]
    geograph, points = _geograph_from_directed_graph(graph)
    geograph.create_reduction(max_node_count_of_chain=4)

    assert geograph.distance_matrix([]) == []
    assert geograph.distance_matrix([points[1]]) == [[0.0]]

    # Two distinct query points snapping to the same node have 0.0 distance.
    near_node_1 = {"latitude": 0.0001, "longitude": 0.01}
    assert geograph.distance_matrix([points[1], near_node_1]) == [
        [0.0, 0.0],
        [0.0, 0.0],
    ]


def test_reduced_distance_matrix_matches_unreduced_on_us_freeway_auto_levels(
    us_freeway,
):
    # 8x8 = 64 points exceeds us_freeway's top-level kept node count (54),
    # exercising both the top-level table strategy and intra-chain refinement.
    n = 8
    lats = [34.0 + i * 8.0 / n for i in range(n)]
    lons = [-118.0 + i * 33.0 / n for i in range(n)]
    points = [
        {"latitude": lat, "longitude": lon} for lat in lats for lon in lons
    ]

    unreduced = GeoGraph(
        graph=us_freeway.graph,
        nodes=us_freeway.nodes,
    )
    expected = unreduced.distance_matrix(points, off_graph_circuity=1)

    reduced = GeoGraph(
        graph=us_freeway.graph,
        nodes=us_freeway.nodes,
    )
    reduced.create_reduction(level_count="auto")
    actual = reduced.distance_matrix(points, off_graph_circuity=1)

    for i in range(len(points)):
        assert actual[i] == pytest.approx(expected[i], abs=1e-6)


def test_compute_reduced_distance_matrix_matches_dijkstra_in_both_builds(
    graph_class,
):
    # Directed graph with a disconnected node (7) and multi-node destination groups
    # (modeling junctions with turn restrictions). Runs on both PyGraph and CppGraph.
    raw_graph = [
        {1: 2.0, 4: 9.0},
        {2: 3.0},
        {3: 4.0, 5: 1.0},
        {0: 5.0},
        {5: 2.0},
        {6: 2.0},
        {3: 1.0, 0: 8.0},
        {},
    ]
    reference = graph_class(deepcopy(raw_graph))
    reduced = graph_class(deepcopy(raw_graph))
    reduced.create_reduction(level_count="auto", max_node_count_of_chain=3)

    origin_ids = [0, 1, 2, 5, 7]
    destination_groups = [[0], [2, 5], [3, 6], [7]]
    matrix, failed_pairs = reduced._compute_reduced_distance_matrix(
        origin_ids, destination_groups
    )

    expected_failed = 0
    for i, origin_id in enumerate(origin_ids):
        for j, group in enumerate(destination_groups):
            if origin_id == group[0]:
                assert matrix[i][j] == 0.0
                continue
            best = float("inf")
            for dest_id in group:
                try:
                    best = min(
                        best,
                        reference.dijkstra(
                            origin_id, dest_id, length_only=True
                        )["length"],
                    )
                except PathNotFoundError:
                    continue
            if best == float("inf"):
                assert matrix[i][j] is None
                expected_failed += 1
            else:
                assert matrix[i][j] == pytest.approx(best)
    assert failed_pairs == expected_failed
