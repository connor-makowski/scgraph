from copy import deepcopy
import pytest
from scgraph import GeoGraph
from scgraph.errors import PathNotFoundError


def _directed_grid(size: int) -> list[dict[int, float]]:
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
    return graph


@pytest.mark.parametrize("routes_to_the_boundary", ["stored", "searched"])
@pytest.mark.parametrize("length_only", [False, True])
def test_cached_shortest_path_matches_dijkstra_across_multilevel_reduction(
    graph_class, routes_to_the_boundary, length_only
):
    raw_graph = _directed_grid(5)
    reference = graph_class(deepcopy(raw_graph))
    reduced = graph_class(deepcopy(raw_graph))
    reduced.create_reduction(
        level_count="auto",
        max_node_count_of_chain=4,
        routes_to_the_boundary=routes_to_the_boundary,
    )

    # Query every pair from several origins (kept and reduced) twice to test both
    # tree build (cache miss) and tree reuse (cache hit).
    for origin_id in (0, 6, 12, 18, 24):
        for destination_id in range(len(raw_graph)):
            try:
                expected = reference.dijkstra(
                    origin_id, destination_id, length_only=length_only
                )
            except PathNotFoundError:
                with pytest.raises(PathNotFoundError):
                    reduced.cached_shortest_path(
                        origin_id, destination_id, length_only=length_only
                    )
                continue

            actual = reduced.cached_shortest_path(
                origin_id, destination_id, length_only=length_only
            )
            assert actual["length"] == pytest.approx(expected["length"])
            if length_only:
                assert actual["path"] == []
            else:
                path = actual["path"]
                assert path[0] == origin_id
                assert path[-1] == destination_id
                path_weight = sum(
                    raw_graph[path[i]][path[i + 1]]
                    for i in range(len(path) - 1)
                )
                assert path_weight == pytest.approx(expected["length"])


def test_cached_shortest_path_get_cache_on_multilevel_reduction(graph_class):
    raw_graph = _directed_grid(5)
    reference = graph_class(deepcopy(raw_graph))
    reduced = graph_class(deepcopy(raw_graph))
    reduced.create_reduction(level_count="auto", max_node_count_of_chain=4)

    # Trigger a top-level tree build from origin 0.
    reduced.cached_shortest_path(0, 24)
    cache = reduced.get_cache()
    tree = cache[0]
    assert tree != 0
    assert tree["origin_id"] == 0

    full_dists = reference.get_shortest_path_tree(0)["distance_matrix"]
    cached_dists = tree["distance_matrix"]
    assert len(cached_dists) == len(raw_graph)
    assert cached_dists[0] == 0.0
    for node_id, dist in enumerate(cached_dists):
        if dist < float("inf"):
            assert dist == pytest.approx(full_dists[node_id])


def test_cached_shortest_path_with_start_and_exit_distances_on_multilevel_reduction(
    graph_class,
):
    raw_graph = _directed_grid(5)
    reference = graph_class(deepcopy(raw_graph))
    reduced = graph_class(deepcopy(raw_graph))
    reduced.create_reduction(level_count="auto", max_node_count_of_chain=4)

    origin = {6: 2.5}
    destination = {18: 1.5, 24: 0.5}
    expected = reference.dijkstra(origin, destination)
    first = reduced.cached_shortest_path(origin, destination)
    second = reduced.cached_shortest_path({6: 4.0}, destination)

    assert first["length"] == pytest.approx(expected["length"])
    assert second["length"] == pytest.approx(expected["length"] + 1.5)


def test_geograph_cached_shortest_path_on_multilevel_us_freeway(us_freeway):
    orig = {"latitude": 34.0522, "longitude": -118.2437}
    dest_a = {"latitude": 40.7128, "longitude": -74.0060}
    dest_b = {"latitude": 41.8781, "longitude": -87.6298}

    unreduced = GeoGraph(graph=us_freeway.graph, nodes=us_freeway.nodes)
    reduced = GeoGraph(graph=us_freeway.graph, nodes=us_freeway.nodes)
    reduced.create_reduction(level_count="auto")

    for dest in (dest_a, dest_b):
        expected = unreduced.get_shortest_path(
            orig, dest, algorithm_fn="dijkstra"
        )
        actual = reduced.get_shortest_path(
            orig, dest, algorithm_fn="cached_shortest_path"
        )
        assert actual["length"] == pytest.approx(expected["length"], abs=1e-6)
