import pytest
from copy import deepcopy
from helpers import needs_the_cpp_extension
from scgraph import GeoGraph, PathNotFoundError
from scgraph.graph import Graph as PyGraph

try:
    from scgraph.cpp import Graph as CppGraph
except ImportError:
    CppGraph = None


# Directed asymmetric graph with one-way shortcuts, dead-end sink (node 5),
# source (node 6), zero-weight edge (2 -> 3), and closed edge (0 -> 4).
def _directed_graph():
    return [
        {1: 2.0, 2: 5.0, 4: float("inf")},
        {2: 1.0, 4: 8.0},
        {3: 0.0, 4: 2.0},
        {0: 4.0, 4: 1.0, 5: 3.0},
        {1: 6.0, 5: 1.0},
        {},
        {0: 1.0, 2: 10.0},
    ]


# Disconnected graph with two components: {0, 1, 2, 3} and {4, 5, 6, 7}.
def _disconnected_graph():
    return [
        {1: 2.0},
        {0: 2.0, 2: 3.0},
        {1: 3.0, 3: 4.0},
        {2: 4.0},
        {5: 1.0},
        {4: 1.0, 6: 5.0},
        {5: 5.0, 7: 2.0},
        {6: 2.0},
    ]


@pytest.mark.parametrize("algorithm", ["alt", "bidirectional_alt"])
def test_alt_matches_dijkstra_on_directed_asymmetric_graph(
    graph_class, algorithm
):
    raw = _directed_graph()
    ref = graph_class(deepcopy(raw))
    g = graph_class(deepcopy(raw))
    g.create_alt_landmarks(num_landmarks=3)

    for origin in range(len(raw)):
        for dest in range(len(raw)):
            try:
                expected = ref.dijkstra(origin, dest)
            except PathNotFoundError:
                with pytest.raises(PathNotFoundError):
                    getattr(g, algorithm)(origin, dest)
                continue
            result = getattr(g, algorithm)(origin, dest)
            assert result["length"] == pytest.approx(expected["length"])
            assert result["path"][0] == origin
            assert result["path"][-1] == dest
            path_weight = sum(
                raw[u][v] for u, v in zip(result["path"], result["path"][1:])
            )
            assert path_weight == pytest.approx(expected["length"])


@pytest.mark.parametrize("algorithm", ["alt", "bidirectional_alt"])
def test_alt_handles_multi_origin_and_multi_destination_dicts(
    graph_class, algorithm
):
    raw = _directed_graph()
    ref = graph_class(deepcopy(raw))
    g = graph_class(deepcopy(raw))
    g.create_alt_landmarks(num_landmarks=4)

    origin = {6: 0.5, 1: 4.0}
    dest = {5: 1.25, 4: 0.5}
    expected = ref.dijkstra(origin, dest)
    result = getattr(g, algorithm)(origin, dest)
    assert result["length"] == pytest.approx(expected["length"])


@pytest.mark.parametrize("algorithm", ["alt", "bidirectional_alt"])
def test_alt_allocates_landmarks_across_disconnected_components(
    graph_class, algorithm
):
    g = graph_class(_disconnected_graph())
    landmarks = g.create_alt_landmarks(num_landmarks=4)

    assert len(landmarks) == 4
    assert any(node_id < 4 for node_id in landmarks)
    assert any(node_id >= 4 for node_id in landmarks)
    assert getattr(g, algorithm)(0, 3)["length"] == pytest.approx(9.0)
    assert getattr(g, algorithm)(4, 7)["length"] == pytest.approx(8.0)
    with pytest.raises(PathNotFoundError):
        getattr(g, algorithm)(0, 7)


@pytest.mark.parametrize("algorithm", ["alt", "bidirectional_alt"])
@pytest.mark.parametrize(
    "reduction_rule", [None, "star_triangle", "star_mesh", "star_mesh_fill"]
)
def test_alt_matches_dijkstra_on_marnet(marnet, algorithm, reduction_rule):
    g = type(marnet.graph_object)([dict(row) for row in marnet.graph])
    ref = type(marnet.graph_object)([dict(row) for row in marnet.graph])
    if reduction_rule is not None:
        g.reduce(reduction_rule=reduction_rule)

    for origin, dest in [(0, 500), (100, 7999), (4022, 8342), (10, 20)]:
        expected = ref.dijkstra(origin, dest)
        result = getattr(g, algorithm)(origin, dest)
        assert result["length"] == pytest.approx(expected["length"])
        assert ref.get_path_weight(result["path"]) == pytest.approx(
            expected["length"]
        )


@needs_the_cpp_extension
@pytest.mark.parametrize(
    "reduction_rule", [None, "star_triangle", "star_mesh", "star_mesh_fill"]
)
def test_alt_landmark_selection_parity_between_cpp_and_python(
    marnet, reduction_rule
):
    py_g = PyGraph([dict(row) for row in marnet.graph])
    cpp_g = CppGraph([dict(row) for row in marnet.graph])
    if reduction_rule is not None:
        py_g.reduce(reduction_rule=reduction_rule)
        cpp_g.reduce(reduction_rule=reduction_rule)

    assert py_g.create_alt_landmarks(16) == cpp_g.create_alt_landmarks(16)


@pytest.mark.parametrize("algorithm", ["alt", "bidirectional_alt"])
def test_alt_scans_fewer_nodes_than_dijkstra_on_marnet(marnet, algorithm):
    g = type(marnet.graph_object)([dict(row) for row in marnet.graph])
    g.reduce(reduction_rule="star_mesh")
    g.create_alt_landmarks(16)

    g._reset_node_scans()
    g.dijkstra(100, 7999)
    dijk_scans = g._get_last_node_scans()

    g._reset_node_scans()
    getattr(g, algorithm)(100, 7999)
    alt_scans = g._get_last_node_scans()

    assert dijk_scans is not None and alt_scans is not None
    assert alt_scans < dijk_scans


@pytest.mark.parametrize("algorithm", ["alt", "bidirectional_alt"])
def test_alt_cache_invalidates_after_graph_edits(graph_class, algorithm):
    g = graph_class([{1: 10.0}, {2: 10.0}, {}])
    assert getattr(g, algorithm)(0, 2)["length"] == pytest.approx(20.0)

    g.add_edge(0, 2, 3.0)
    assert getattr(g, algorithm)(0, 2)["length"] == pytest.approx(3.0)

    g.remove_edge(0, 2)
    assert getattr(g, algorithm)(0, 2)["length"] == pytest.approx(20.0)


@pytest.mark.parametrize("algorithm", ["alt", "bidirectional_alt"])
def test_geograph_routes_with_alt_and_custom_metric(marnet, algorithm):
    geo = GeoGraph(
        graph=[dict(row) for row in marnet.graph],
        nodes=[list(pt) for pt in marnet.nodes],
    )
    geo.create_metric("cost", weight_per_km=2.5)
    geo.reduce(reduction_rule="star_mesh")

    origin = {"latitude": 31.23, "longitude": 121.47}
    dest = {"latitude": 32.08, "longitude": -81.09}
    expected = geo.get_shortest_path(
        origin, dest, algorithm_fn="bidirectional_buckets", metric="cost"
    )
    result = geo.get_shortest_path(
        origin, dest, algorithm_fn=algorithm, metric="cost"
    )
    assert result["length"] == pytest.approx(expected["length"])
    assert result["metric_totals"]["cost"] == pytest.approx(
        expected["metric_totals"]["cost"]
    )


@pytest.mark.parametrize("bad_count", [True, False, 1.5, "16", None])
def test_create_alt_landmarks_refuses_non_int(graph_class, bad_count):
    g = graph_class([{1: 1.0}, {0: 1.0}])
    with pytest.raises(TypeError):
        g.create_alt_landmarks(bad_count)


@pytest.mark.parametrize("bad_count", [0, -1, -16])
def test_create_alt_landmarks_refuses_below_one(graph_class, bad_count):
    g = graph_class([{1: 1.0}, {0: 1.0}])
    with pytest.raises(ValueError, match="num_landmarks"):
        g.create_alt_landmarks(bad_count)


def test_create_alt_landmarks_refuses_negative_weights(graph_class):
    g = graph_class([{1: -1.0}, {2: 2.0}, {}])
    with pytest.raises(ValueError, match="non-negative"):
        g.create_alt_landmarks()
