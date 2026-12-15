from copy import deepcopy
import pytest

from scgraph import GeoGraph, Graph, GridGraph, PathNotFoundError


def _weighted_grid(side: int = 8) -> list[dict[int, float]]:
    rows: list[dict[int, float]] = []
    for r in range(side):
        for c in range(side):
            edges: dict[int, float] = {}
            for nr, nc in ((r - 1, c), (r + 1, c), (r, c - 1), (r, c + 1)):
                if 0 <= nr < side and 0 <= nc < side:
                    edges[nr * side + nc] = 1.0 + ((r + c + nr + nc) % 3) * 0.1
            rows.append(edges)
    return rows


def _manhattan(side: int):
    def heuristic(u: int, v: int) -> float:
        return abs(u // side - v // side) + abs(u % side - v % side)

    return heuristic


_ALL_NON_NEGATIVE_ALGORITHMS = [
    ("dijkstra", {}),
    ("bidirectional_dijkstra", {}),
    ("dijkstra_buckets", {}),
    ("bidirectional_buckets", {}),
    ("a_star", {"heuristic_fn": _manhattan(8)}),
    ("dijkstra_negative", {}),
    ("bellman_ford", {}),
    ("bmssp", {}),
    ("cached_shortest_path", {}),
    ("contraction_hierarchy", {}),
    ("tnr", {}),
]
_ALL_NON_NEGATIVE_ALGORITHM_NAMES = [
    name for name, _ in _ALL_NON_NEGATIVE_ALGORITHMS
]
# The tests give "tnr" 4 transit nodes. With a transit node at every node,
# the TNR table alone would give each weight.


@pytest.mark.parametrize(
    "algorithm, kwargs",
    _ALL_NON_NEGATIVE_ALGORITHMS,
    ids=[name for name, _ in _ALL_NON_NEGATIVE_ALGORITHMS],
)
def test_unreduced_graph_weight_only_matches_full_search(
    graph_class, algorithm, kwargs
):
    graph = graph_class(_weighted_grid(8))
    graph.create_tnr_hierarchy(num_transit_nodes=4, lazy=True)
    method = getattr(graph, algorithm)

    full = method(0, 63, **kwargs)
    short = method(0, 63, weight_only=True, **kwargs)

    assert short == {"path": [], "weight": pytest.approx(full["weight"])}


@pytest.mark.parametrize(
    "algorithm, kwargs",
    _ALL_NON_NEGATIVE_ALGORITHMS,
    ids=[name for name, _ in _ALL_NON_NEGATIVE_ALGORITHMS],
)
@pytest.mark.parametrize(
    "reduction_kwargs",
    [
        pytest.param(
            {"level_count": 1, "max_node_count_of_chain": 4},
            id="l1_stored",
        ),
        pytest.param(
            {
                "level_count": 1,
                "max_node_count_of_chain": 4,
                "routes_to_the_boundary": "searched",
            },
            id="l1_searched",
            marks=pytest.mark.filterwarnings("ignore:The pure-Python build"),
        ),
        pytest.param(
            {"level_count": "auto", "max_node_count_of_chain": 4},
            id="multi_level_auto",
        ),
    ],
)
def test_reduced_graph_weight_only_matches_full_search(
    graph_class, algorithm, kwargs, reduction_kwargs
):
    graph = graph_class(_weighted_grid(8))
    graph.create_reduction(**reduction_kwargs)
    graph.create_tnr_hierarchy(num_transit_nodes=4, lazy=True)
    method = getattr(graph, algorithm)

    full = method(0, 63, **kwargs)
    short = method(0, 63, weight_only=True, **kwargs)

    assert short == {"path": [], "weight": pytest.approx(full["weight"])}


@pytest.mark.parametrize(
    "algorithm, kwargs",
    _ALL_NON_NEGATIVE_ALGORITHMS,
    ids=[name for name, _ in _ALL_NON_NEGATIVE_ALGORITHMS],
)
def test_multi_terminal_weight_only_matches_full_search(
    graph_class, algorithm, kwargs
):
    graph = graph_class(_weighted_grid(8))
    graph.create_reduction(level_count="auto", max_node_count_of_chain=4)
    graph.create_tnr_hierarchy(num_transit_nodes=4, lazy=True)
    method = getattr(graph, algorithm)
    origin = {0: 0.5, 1: 1.2, 8: 0.8}
    destination = {63: 0.3, 62: 0.9, 55: 0.4}

    full = method(origin, destination, **kwargs)
    short = method(origin, destination, weight_only=True, **kwargs)

    assert short == {"path": [], "weight": pytest.approx(full["weight"])}


@pytest.mark.parametrize("algorithm", _ALL_NON_NEGATIVE_ALGORITHM_NAMES)
def test_same_chain_weight_only_matches_full_search(graph_class, algorithm):
    # Under star_mesh with max_node_count_of_chain=4, nodes 0, 1, 2, and 3
    # form one reduced chain and node 4 stays kept.
    rows = [
        {1: 2.0},
        {0: 2.0, 2: 3.0},
        {1: 3.0, 3: 4.0},
        {2: 4.0, 4: 5.0},
        {3: 5.0},
    ]
    graph = graph_class(rows)
    graph.create_reduction(max_node_count_of_chain=4)
    method = getattr(graph, algorithm)

    full = method(1, 3)
    short = method(1, 3, weight_only=True)

    assert short == {"path": [], "weight": pytest.approx(full["weight"])}


@pytest.mark.parametrize("algorithm", _ALL_NON_NEGATIVE_ALGORITHM_NAMES)
def test_disconnected_graph_weight_only_raises_path_not_found(
    graph_class, algorithm
):
    graph = graph_class([{1: 1.0}, {0: 1.0}, {3: 1.0}, {2: 1.0}])
    method = getattr(graph, algorithm)

    with pytest.raises(PathNotFoundError):
        method(0, 3, weight_only=True)


@pytest.mark.parametrize("algorithm", ["dijkstra_negative", "bellman_ford"])
def test_negative_weight_graph_weight_only_matches_full_search(
    graph_class, algorithm
):
    rows = [
        {1: 4.0, 2: 5.0},
        {3: -2.0},
        {1: -2.0, 3: 3.0},
        {4: 1.0},
        {},
    ]
    graph = graph_class(rows)
    method = getattr(graph, algorithm)

    full = method(0, 4)
    short = method(0, 4, weight_only=True)

    assert short == {"path": [], "weight": pytest.approx(full["weight"])}


def test_a_star_without_heuristic_weight_only(graph_class):
    graph = graph_class(_weighted_grid(6))

    full = graph.a_star(0, 35)
    short = graph.a_star(0, 35, weight_only=True)

    assert short == {"path": [], "weight": pytest.approx(full["weight"])}


@pytest.fixture(scope="module")
def _reduced_marnet(marnet):
    geo = GeoGraph(
        graph=deepcopy(marnet.graph), nodes=[list(p) for p in marnet.nodes]
    )
    geo.create_reduction(level_count="auto")
    return geo


@pytest.mark.parametrize(
    "algorithm",
    [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "bmssp",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
    ],
)
def test_geograph_weight_only_matches_full_query(_reduced_marnet, algorithm):
    origin = {"latitude": 31.23, "longitude": 121.47}
    destination = {"latitude": 32.08, "longitude": -81.09}

    full = _reduced_marnet.get_shortest_path(
        origin,
        destination,
        algorithm_fn=algorithm,
    )
    weights = _reduced_marnet.get_shortest_path(
        origin,
        destination,
        algorithm_fn=algorithm,
        weight_only=True,
    )

    assert weights == {
        "metric_weights": {"length": pytest.approx(full["length"])}
    }


def test_geograph_weight_only_a_star_matches_full_query(_reduced_marnet):
    origin = {"latitude": 31.23, "longitude": 121.47}
    destination = {"latitude": 32.08, "longitude": -81.09}
    algo_kwargs = {"heuristic_fn": _reduced_marnet.haversine}

    full = _reduced_marnet.get_shortest_path(
        origin,
        destination,
        algorithm_fn="a_star",
        algorithm_kwargs=algo_kwargs,
    )
    weights = _reduced_marnet.get_shortest_path(
        origin,
        destination,
        algorithm_fn="a_star",
        algorithm_kwargs=algo_kwargs,
        weight_only=True,
    )

    assert weights == {
        "metric_weights": {"length": pytest.approx(full["length"])}
    }


def test_geograph_weight_only_with_different_circuity_and_quadrant_snapping(
    marnet,
):
    origin = {"latitude": 31.23, "longitude": 121.47}
    destination = {"latitude": 32.08, "longitude": -81.09}

    full = marnet.get_shortest_path(
        origin,
        destination,
        node_addition_type="quadrant",
        destination_node_addition_type="quadrant",
        node_addition_circuity=1.2,
        off_graph_circuity=1.5,
    )
    weights = marnet.get_shortest_path(
        origin,
        destination,
        node_addition_type="quadrant",
        destination_node_addition_type="quadrant",
        node_addition_circuity=1.2,
        off_graph_circuity=1.5,
        weight_only=True,
    )

    assert weights == {
        "metric_weights": {"length": pytest.approx(full["length"])}
    }


def test_gridgraph_length_only_matches_full_search():
    grid = GridGraph(
        x_size=20,
        y_size=20,
        blocks=[(10, y) for y in range(2, 18)],
        add_exterior_walls=True,
    )

    full = grid.get_shortest_path(
        origin_node=(0.5, 1),
        destination_node=(18, 18),
        algorithm_fn="bidirectional_buckets",
    )
    short = grid.get_shortest_path(
        origin_node=(0.5, 1),
        destination_node=(18, 18),
        algorithm_fn="bidirectional_buckets",
        length_only=True,
    )

    assert short == {"length": pytest.approx(full["length"])}


def test_gridgraph_length_only_refuses_output_path():
    grid = GridGraph(x_size=5, y_size=5, blocks=[], add_exterior_walls=True)

    with pytest.raises(ValueError, match="output_path"):
        grid.get_shortest_path(
            (1, 1), (3, 3), output_path=True, length_only=True
        )


def test_custom_graph_algorithm_without_weight_only_still_works_with_weight_only():
    nodes = [[0.0, 0.0], [0.0, 1.0], [0.0, 2.0]]
    graph = [{1: 111.0}, {0: 111.0, 2: 111.0}, {1: 111.0}]
    geo = GeoGraph(graph=graph, nodes=nodes)

    @Graph.algorithm
    def custom_dijkstra(self, origin_id, destination_id):
        return self.dijkstra(origin_id, destination_id)

    full = geo.get_shortest_path(
        {"latitude": 0.0, "longitude": 0.0},
        {"latitude": 0.0, "longitude": 2.0},
        algorithm_fn=custom_dijkstra,
    )
    weights = geo.get_shortest_path(
        {"latitude": 0.0, "longitude": 0.0},
        {"latitude": 0.0, "longitude": 2.0},
        algorithm_fn=custom_dijkstra,
        weight_only=True,
    )

    assert weights == {
        "metric_weights": {"length": pytest.approx(full["length"])}
    }


def test_geograph_weight_only_converts_output_length_units_to_miles(
    _reduced_marnet,
):
    origin = {"latitude": 31.23, "longitude": 121.47}
    destination = {"latitude": 32.08, "longitude": -81.09}

    full = _reduced_marnet.get_shortest_path(
        origin,
        destination,
        output_length_units="mi",
    )
    weights = _reduced_marnet.get_shortest_path(
        origin,
        destination,
        output_length_units="mi",
        weight_only=True,
    )

    assert weights == {
        "metric_weights": {"length": pytest.approx(full["length"])}
    }


def test_geograph_weight_only_direct_route_matches_full_query():
    geo = GeoGraph(
        graph=[{1: 1500.0}, {0: 1500.0}],
        nodes=[[0.0, 0.0], [10.0, 10.0]],
    )
    origin = {"latitude": 5.0, "longitude": 5.0}
    destination = {"latitude": 5.01, "longitude": 5.01}

    full = geo.get_shortest_path(origin, destination)
    weights = geo.get_shortest_path(origin, destination, weight_only=True)

    assert weights == {
        "metric_weights": {"length": pytest.approx(full["length"])}
    }
