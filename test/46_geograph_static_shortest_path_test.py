import json
import random
from array import array

import pytest
from copy import deepcopy
from scgraph import GeoGraph
from scgraph.utils import haversine


@pytest.fixture
def sample_graph():
    return [
        {1: 2.0},  # 0
        {2: 3.0},  # 1
        {3: 4.0, 5: 2.0},  # 2
        {},  # 3
        {1: 1.0},  # 4
        {},  # 5
    ]


def test_a_shortest_path_tree_holds_its_values_in_arrays(graph_class):
    # Two lists take three to six times more memory
    tree = graph_class([{1: 2.0}, {2: 3.0}, {}, {}]).get_shortest_path_tree(0)

    assert tree == {
        "origin_id": 0,
        "predecessors": array("i", [-1, 0, 1, -1]),
        "weights": array("d", [0.0, 2.0, 5.0, float("inf")]),
    }


def test_get_tree_path_takes_a_tree_of_a_json_file(sample_graph, graph_class):
    g = graph_class(sample_graph)
    tree = g.get_shortest_path_tree(0)
    text = json.dumps(
        {key: list(tree[key]) for key in ("predecessors", "weights")}
    )

    path = g.get_tree_path(0, 3, {"origin_id": 0, **json.loads(text)})

    assert path == {"path": [0, 1, 2, 3], "weight": 9.0}


def test_get_tree_path_dict_inputs(sample_graph, graph_class):
    """Test get_tree_path with dict origins (with start offsets) and dict destinations (with exit penalties)."""
    g = graph_class(sample_graph)
    tree = g.get_shortest_path_tree(origin_id=0)

    # 0 -> 1(2) -> 2(3) -> 3(4) = 9.0; with start_dist=5.0 and exit_dist=1.0 -> 15.0
    # 0 -> 1(2) -> 2(3) -> 5(2) = 7.0; with start_dist=5.0 and exit_dist=10.0 -> 22.0
    res = g.get_tree_path(
        origin_id={0: 5.0},
        destination_id={3: 1.0, 5: 10.0},
        tree_data=tree,
    )
    assert res["path"] == [0, 1, 2, 3]
    assert abs(res["weight"] - 15.0) < 1e-6

    # weight_only mode
    res_len = g.get_tree_path(
        origin_id={0: 5.0},
        destination_id={3: 1.0, 5: 10.0},
        tree_data=tree,
        weight_only=True,
    )
    assert res_len["path"] == []
    assert abs(res_len["weight"] - 15.0) < 1e-6

    # Single int origin with set destinations -> node 5 is closer (7.0 < 9.0)
    res_set = g.get_tree_path(
        origin_id=0,
        destination_id={3, 5},
        tree_data=tree,
    )
    assert res_set["path"] == [0, 1, 2, 5]
    assert abs(res_set["weight"] - 7.0) < 1e-6

    # The tree was built from another origin
    with pytest.raises(RuntimeError, match="spanning node"):
        g.get_tree_path(
            origin_id=1,
            destination_id=3,
            tree_data=tree,
        )


def test_all_graph_algorithms_dict_origins_and_destinations(
    sample_graph, graph_class
):
    """Test all graph algorithms with dictionary origins and destinations."""
    g = graph_class(sample_graph)
    g.create_contraction_hierarchy()
    g.create_tnr_hierarchy(num_transit_nodes=3)

    algorithms = [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "dijkstra_negative",
        "bellman_ford",
        "a_star",
        "bmssp",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
    ]

    # Scenario 1:
    # 0 with start 10.0, 4 with start 2.0 -> destinations: 3 with exit 5.0, 5 with exit 1.0
    # From 4 to 5: 2 + 6 + 1 = 9.0 (path [4, 1, 2, 5])
    origin_dict_1 = {0: 10.0, 4: 2.0}
    dest_dict_1 = {3: 5.0, 5: 1.0}

    for algo in algorithms:
        fn = getattr(g, algo)
        res = fn(origin_id=origin_dict_1, destination_id=dest_dict_1)
        assert res["path"] == [4, 1, 2, 5], f"{algo} failed path check"
        assert abs(res["weight"] - 9.0) < 1e-6, f"{algo} failed length check"

    # Scenario 2:
    # 0 with start 10.0, 4 with start 2.0 -> destinations: 3 with exit 1.0, 5 with exit 10.0
    # From 4 to 3: 2 + 8 + 1 = 11.0 (path [4, 1, 2, 3])
    dest_dict_2 = {3: 1.0, 5: 10.0}

    for algo in algorithms:
        fn = getattr(g, algo)
        res = fn(origin_id=origin_dict_1, destination_id=dest_dict_2)
        assert res["path"] == [4, 1, 2, 3], f"{algo} failed path check"
        assert abs(res["weight"] - 11.0) < 1e-6, f"{algo} failed length check"

    # Scenario 3:
    # 0 with start 0.0, 4 with start 20.0 -> destinations: 3 with exit 1.0, 5 with exit 10.0
    # From 0 to 3: 0 + 9 + 1 = 10.0 (path [0, 1, 2, 3])
    origin_dict_3 = {0: 0.0, 4: 20.0}

    for algo in algorithms:
        fn = getattr(g, algo)
        res = fn(origin_id=origin_dict_3, destination_id=dest_dict_2)
        assert res["path"] == [0, 1, 2, 3], f"{algo} failed path check"
        assert abs(res["weight"] - 10.0) < 1e-6, f"{algo} failed length check"


def test_all_graph_algorithms_dict_inputs_on_reduced_graph(
    sample_graph, graph_class
):
    """Test graph algorithms with dictionary origins and destinations on a reduced graph."""
    g = graph_class(sample_graph)
    g.create_reduction(iterations=1)

    algorithms = [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "dijkstra_negative",
        "bellman_ford",
        "a_star",
        "cached_shortest_path",
    ]

    origin_dict = {0: 10.0, 4: 2.0}
    dest_dict = {3: 5.0, 5: 1.0}

    for algo in algorithms:
        fn = getattr(g, algo)
        res = fn(origin_id=origin_dict, destination_id=dest_dict)
        assert res["path"] == [
            4,
            1,
            2,
            5,
        ], f"{algo} on reduced graph failed path"
        assert (
            abs(res["weight"] - 9.0) < 1e-6
        ), f"{algo} on reduced graph failed length"


def test_cached_shortest_path_dict_inputs(sample_graph, graph_class):
    """Test cached_shortest_path multi-origin fallback to Dijkstra."""
    g = graph_class(sample_graph)
    origin_dict = {0: 10.0, 4: 5.0}
    destination_dict = {3: 0.0}

    res = g.cached_shortest_path(
        origin_id=origin_dict, destination_id=destination_dict
    )
    assert res["path"] == [4, 1, 2, 3]
    assert abs(res["weight"] - 13.0) < 1e-6

    # Test with weight_only
    res_len = g.cached_shortest_path(
        origin_id=origin_dict, destination_id=destination_dict, weight_only=True
    )
    assert res_len["path"] == []
    assert abs(res_len["weight"] - 13.0) < 1e-6


def test_cached_shortest_path_single_key_dict_and_set(
    sample_graph, graph_class
):
    """Test cached_shortest_path with 1-key dict, 1-element set, and cache reuse."""
    g = graph_class(sample_graph)

    # 1-key dict with starting distance 10.0 from node 0 to destination 3
    # 0 -> 1(2) -> 2(3) -> 3(4) = 9.0 + 10.0 = 19.0
    res_dict = g.cached_shortest_path(origin_id={0: 10.0}, destination_id=3)
    assert res_dict["path"] == [0, 1, 2, 3]
    assert abs(res_dict["weight"] - 19.0) < 1e-6

    # 1-key dict with weight_only
    res_dict_len = g.cached_shortest_path(
        origin_id={0: 10.0}, destination_id=3, weight_only=True
    )
    assert res_dict_len["path"] == []
    assert abs(res_dict_len["weight"] - 19.0) < 1e-6

    # 1-element set from node 0 to destination 3 -> length 9.0
    res_set = g.cached_shortest_path(origin_id={0}, destination_id=3)
    assert res_set["path"] == [0, 1, 2, 3]
    assert abs(res_set["weight"] - 9.0) < 1e-6

    # 1-element set with weight_only
    res_set_len = g.cached_shortest_path(
        origin_id={0}, destination_id=3, weight_only=True
    )
    assert res_set_len["path"] == []
    assert abs(res_set_len["weight"] - 9.0) < 1e-6

    # Verify cache reuse: different starting distance on the same cached node 0
    res_dict2 = g.cached_shortest_path(origin_id={0: 50.0}, destination_id=3)
    assert res_dict2["path"] == [0, 1, 2, 3]
    assert abs(res_dict2["weight"] - 59.0) < 1e-6

    # Plain int query also reuses the same cached tree
    res_int = g.cached_shortest_path(origin_id=0, destination_id=3)
    assert res_int["path"] == [0, 1, 2, 3]
    assert abs(res_int["weight"] - 9.0) < 1e-6


def test_set_cache_loads_what_get_cache_returned(sample_graph, graph_class):
    """A cache taken from a graph with get_cache loads into another graph of the same size."""
    g = graph_class(sample_graph)
    g.cached_shortest_path(origin_id=4, destination_id=3)
    cache = g.get_cache()
    fresh = graph_class(sample_graph)
    fresh.set_cache(cache)
    assert fresh.get_cache() == cache


def test_a_change_of_a_tree_of_get_cache_changes_no_later_route(
    sample_graph, graph_class
):
    g = graph_class(sample_graph)
    route = g.cached_shortest_path(origin_id=4, destination_id=3)

    g.get_cache()[4]["weights"][3] = 99.0

    assert g.cached_shortest_path(origin_id=4, destination_id=3) == route


def test_set_cache_refuses_a_cache_of_another_length(sample_graph, graph_class):
    """A cache has one entry per node: a longer cache belongs to another graph."""
    g = graph_class(sample_graph)
    with pytest.raises(ValueError):
        g.set_cache(g.get_cache() + [0])


def test_set_cache_takes_none_for_a_node_without_a_tree(
    sample_graph, graph_class
):
    g = graph_class(sample_graph)

    g.set_cache([None] * 6)

    assert g.cached_shortest_path(0, 3)["path"] == [0, 1, 2, 3]


# The tree of the node 0 of the graph 0 -> 1 -> 2 has the predecessors
# [-1, 0, 1]. Each list below is not a tree of a graph of three nodes.
@pytest.mark.parametrize(
    "predecessors",
    [
        pytest.param([-1, 0], id="a node without a predecessor"),
        pytest.param([-1, 0, 3], id="a predecessor that is not in the graph"),
        pytest.param([-1, 2, 1], id="a cycle"),
    ],
)
def test_a_tree_that_does_not_fit_the_graph_is_refused(
    graph_class, predecessors
):
    g = graph_class([{1: 1.0}, {2: 1.0}, {}])
    tree = {
        "origin_id": 0,
        "predecessors": predecessors,
        "weights": [0.0, 1.0, 2.0],
    }

    with pytest.raises(ValueError):
        g.set_cache([tree, 0, 0])
    with pytest.raises(ValueError):
        g.get_tree_path(0, 2, tree)


def test_a_tree_with_a_predecessor_that_is_not_an_integer_is_refused(
    graph_class,
):
    g = graph_class([{1: 1.0}, {2: 1.0}, {}])
    tree = {
        "origin_id": 0,
        "predecessors": [-1, "0", 1],
        "weights": [0.0, 1.0, 2.0],
    }

    with pytest.raises(TypeError):
        g.set_cache([tree, 0, 0])
    with pytest.raises(TypeError):
        g.get_tree_path(0, 2, tree)


def test_set_cache_refuses_a_cache_that_is_not_a_list(
    sample_graph, graph_class
):
    cache_in_a_tuple = tuple(graph_class(sample_graph).get_cache())

    with pytest.raises(TypeError):
        graph_class(sample_graph).set_cache(cache_in_a_tuple)


def test_cached_shortest_path_multiple_exit_nodes(sample_graph, graph_class):
    """Test cached_shortest_path with multiple exit nodes (set and dict with exit distances)."""
    g = graph_class(sample_graph)

    # 1. Multiple exit nodes as a set {3, 5} -> destination 5 is closer (7.0 vs 9.0)
    res_set = g.cached_shortest_path(origin_id=0, destination_id={3, 5})
    assert res_set["path"] == [0, 1, 2, 5]
    assert abs(res_set["weight"] - 7.0) < 1e-6

    # With weight_only
    res_set_len = g.cached_shortest_path(
        origin_id=0, destination_id={3, 5}, weight_only=True
    )
    assert res_set_len["path"] == []
    assert abs(res_set_len["weight"] - 7.0) < 1e-6

    # 2. Multiple exit nodes as a dict with exit penalties:
    # 3 with exit cost 1.0 (9 + 1 = 10.0), 5 with exit cost 10.0 (7 + 10 = 17.0) -> 3 is better
    res_dict = g.cached_shortest_path(
        origin_id=0, destination_id={3: 1.0, 5: 10.0}
    )
    assert res_dict["path"] == [0, 1, 2, 3]
    assert abs(res_dict["weight"] - 10.0) < 1e-6

    # 3. Multiple exit nodes combined with single-key dict origin {0: 5.0}:
    # 3: 5.0 (origin) + 9 (path) + 1.0 (exit) = 15.0
    # 5: 5.0 (origin) + 7 (path) + 10.0 (exit) = 22.0 -> 3 is chosen
    res_both = g.cached_shortest_path(
        origin_id={0: 5.0}, destination_id={3: 1.0, 5: 10.0}
    )
    assert res_both["path"] == [0, 1, 2, 3]
    assert abs(res_both["weight"] - 15.0) < 1e-6


def test_cached_shortest_path_multiple_exit_nodes_all_origin_types(
    sample_graph, graph_class
):
    """Test multiple exit destinations paired with int, 1-element set, 1-key dict, and multi-key dict origins."""
    g = graph_class(sample_graph)
    destinations = {
        3: 5.0,
        5: 1.0,
    }  # to 3: path cost 9 + 5 = 14; to 5: path cost 7 + 1 = 8

    # Int origin 0
    res_int = g.cached_shortest_path(origin_id=0, destination_id=destinations)
    assert res_int["path"] == [0, 1, 2, 5]
    assert abs(res_int["weight"] - 8.0) < 1e-6

    # 1-element set origin {0}
    res_set = g.cached_shortest_path(origin_id={0}, destination_id=destinations)
    assert res_set["path"] == [0, 1, 2, 5]
    assert abs(res_set["weight"] - 8.0) < 1e-6

    # 1-key dict origin {0: 10.0}
    res_1dict = g.cached_shortest_path(
        origin_id={0: 10.0}, destination_id=destinations
    )
    assert res_1dict["path"] == [0, 1, 2, 5]
    assert abs(res_1dict["weight"] - 18.0) < 1e-6

    # Multi-key dict origin {0: 10.0, 4: 2.0} (from 4: 4->1(1)->2(3)->5(2)=6 + 2 = 8 + 1 = 9)
    res_mdict = g.cached_shortest_path(
        origin_id={0: 10.0, 4: 2.0}, destination_id=destinations
    )
    assert res_mdict["path"] == [4, 1, 2, 5]
    assert abs(res_mdict["weight"] - 9.0) < 1e-6


def test_cached_shortest_path_same_node_overlap(sample_graph, graph_class):
    """Test cached_shortest_path when origin and destination contain overlapping nodes."""
    g = graph_class(sample_graph)
    res = g.cached_shortest_path(
        origin_id={1: 5.0}, destination_id={1: 2.0, 3: 10.0}
    )
    assert res["path"] == [1]
    assert abs(res["weight"] - 7.0) < 1e-6


def test_geograph_immutability_all_snap_types(marnet):
    """Test that all snap_types do not mutate the underlying graph or nodes."""
    orig_graph_len = len(marnet.graph_object.graph)
    orig_nodes_len = len(marnet.nodes)
    origin = {"latitude": 30.0, "longitude": 160.0}
    dest = {"latitude": 30.0, "longitude": -160.0}

    addition_types = ["all", "kdquadrant", "quadrant", "kdclosest", "closest"]

    for add_type in addition_types:
        res = marnet.get_route(
            origin,
            dest,
            origin_snap_type=add_type,
            destination_snap_type=add_type,
            output_path=True,
        )
        assert (
            len(marnet.graph_object.graph) == orig_graph_len
        ), f"Graph mutated with {add_type}!"
        assert (
            len(marnet.nodes) == orig_nodes_len
        ), f"Nodes mutated with {add_type}!"
        assert "path" in res
        assert "coordinate_path" in res
        assert res["length"] > 0


def test_geograph_all_snap_type_across_algorithms(marnet):
    """Test GeoGraph with origin_snap_type='all' across all algorithms on marnet."""
    origin = {"latitude": 30.0, "longitude": 160.0}
    dest = {"latitude": 30.0, "longitude": -160.0}

    marnet.graph_object.create_contraction_hierarchy()
    marnet.graph_object.create_tnr_hierarchy(num_transit_nodes=20)

    alg_names = [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "dijkstra_negative",
        "a_star",
        "bellman_ford",
        "bmssp",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
    ]

    results = {}
    for algo in alg_names:
        kwargs = {}
        if algo == "a_star":
            kwargs["heuristic_fn"] = marnet.haversine
        res = marnet.get_route(
            origin,
            dest,
            algorithm_fn=algo,
            algorithm_kwargs=kwargs,
            origin_snap_type="all",
            destination_snap_type="all",
            snap_lat_lon_bound=5,
        )
        results[algo] = res["length"]

    # All shortest path algorithms should agree on the shortest path length
    dijkstra_len = results["dijkstra"]
    for algo, length in results.items():
        assert (
            abs(length - dijkstra_len) < 1e-2
        ), f"{algo} length {length} differs from dijkstra {dijkstra_len}"


# A GeoGraph in miles. Shortest path 0 -> 1 -> 3 (100); 0 -> 2 -> 3 is 105. Node 4, a dead
# end near 3 reached at 106, is popped before node 1 when the bound is too large: without it
# the pure-Python search still settles node 1 in time.
# Every edge is at least the great-circle distance between its ends, in miles.
_MILES_GRAPH = [
    {1: 50, 2: 95, 4: 106},
    {0: 50, 3: 50},
    {0: 95, 3: 10},
    {1: 50, 2: 10},
    {0: 106},
]
_MILES_NODES = [[1.2, 0.0], [0.7, 0.0], [0.14, 0.0], [0.0, 0.0], [0.07, 0.0]]


@pytest.mark.parametrize("heuristic", ["haversine", "cheap_ruler"])
def test_geograph_heuristics_follow_geograph_units(heuristic, graph_class):
    """A* with a GeoGraph heuristic finds the shortest path whatever the GeoGraph units."""
    geograph = GeoGraph(
        graph=deepcopy(_MILES_GRAPH),
        nodes=deepcopy(_MILES_NODES),
        geograph_units="mi",
    )
    result = graph_class(deepcopy(_MILES_GRAPH)).a_star(
        origin_id=0,
        destination_id=3,
        heuristic_fn=getattr(geograph, heuristic),
    )
    assert result == {"path": [0, 1, 3], "weight": 100}


def _build_miles_geograph():
    return GeoGraph(
        graph=deepcopy(_MILES_GRAPH),
        nodes=deepcopy(_MILES_NODES),
        geograph_units="mi",
    )


def _find_miles_route_length(geograph, algorithm_fn, **algorithm_kwargs):
    # The length of the route between the points of nodes 0 and 3.
    return geograph.get_route(
        origin={"latitude": 1.2, "longitude": 0.0},
        destination={"latitude": 0.0, "longitude": 0.0},
        algorithm_fn=algorithm_fn,
        algorithm_kwargs=algorithm_kwargs,
    )["length"]


def test_geograph_a_star_haversine_matches_dijkstra_in_miles():
    """A* with `geo.haversine` finds the shortest path of a GeoGraph in miles."""
    geograph = _build_miles_geograph()
    a_star_length = _find_miles_route_length(
        geograph, "a_star", heuristic_fn=geograph.haversine
    )
    assert a_star_length == pytest.approx(
        _find_miles_route_length(geograph, "dijkstra")
    )


def _add_a_node(geograph):
    geograph.add_coord_node({"latitude": 0.4, "longitude": 0.0})


def _add_a_node_then_remove_it(geograph):
    geograph.add_coord_node({"latitude": 0.4, "longitude": 0.0})
    geograph.remove_coord_node()


def _remove_a_node(geograph):
    # `remove_node` removes the dead end 4.
    geograph.remove_node()


@pytest.mark.parametrize(
    "change",
    [
        _add_a_node,
        _add_a_node_then_remove_it,
        _remove_a_node,
    ],
)
def test_geograph_a_star_haversine_matches_dijkstra_after_a_change_of_nodes(
    change,
):
    """A* with `geo.haversine` knows the positions of the nodes after a change."""
    geograph = _build_miles_geograph()
    change(geograph)
    a_star_length = _find_miles_route_length(
        geograph, "a_star", heuristic_fn=geograph.haversine
    )
    assert a_star_length == pytest.approx(
        _find_miles_route_length(geograph, "dijkstra")
    )


def test_geograph_subclass_keeps_its_own_haversine():
    """A* calls the `haversine` method that a subclass of GeoGraph defines."""

    class CountingGeoGraph(GeoGraph):
        calls = 0

        def haversine(self, origin_id, destination_id):
            CountingGeoGraph.calls += 1
            return super().haversine(origin_id, destination_id)

    geograph = CountingGeoGraph(
        graph=deepcopy(_MILES_GRAPH),
        nodes=deepcopy(_MILES_NODES),
        geograph_units="mi",
    )
    # A search on the reduced graph may call no heuristic
    geograph.remove_reduction()
    _find_miles_route_length(
        geograph, "a_star", heuristic_fn=geograph.haversine
    )
    assert CountingGeoGraph.calls > 0


def test_geograph_a_star_haversine_matches_dijkstra(marnet):
    """A* with `geo.haversine` returns Dijkstra's lengths on a built-in network."""
    rng = random.Random(46)
    for _ in range(20):
        origin, destination = (
            marnet.nodes[rng.randrange(len(marnet.nodes))] for _ in range(2)
        )
        query = dict(
            origin={"latitude": origin[0], "longitude": origin[1]},
            destination={
                "latitude": destination[0],
                "longitude": destination[1],
            },
        )
        a_star = marnet.get_route(
            **query,
            algorithm_fn="a_star",
            algorithm_kwargs={"heuristic_fn": marnet.haversine},
        )
        dijkstra = marnet.get_route(**query, algorithm_fn="dijkstra")
        assert a_star["length"] == pytest.approx(dijkstra["length"])


def test_geograph_cached_shortest_path_multiple_exit_snapping(marnet):
    """Test GeoGraph with cached_shortest_path and multi-exit snapping (quadrant and all)."""
    origin = {"latitude": 30.0, "longitude": 160.0}
    dest = {"latitude": 30.0, "longitude": -160.0}

    # Closest origin (cached) + quadrant destination (multiple exit nodes)
    res_quad = marnet.get_route(
        origin,
        dest,
        algorithm_fn="cached_shortest_path",
        origin_snap_type="closest",
        destination_snap_type="quadrant",
    )
    res_dijk_quad = marnet.get_route(
        origin,
        dest,
        algorithm_fn="dijkstra",
        origin_snap_type="closest",
        destination_snap_type="quadrant",
    )
    assert abs(res_quad["length"] - res_dijk_quad["length"]) < 1e-3
    assert res_quad["coordinate_path"] == res_dijk_quad["coordinate_path"]

    # Closest origin (cached) + all destination (multiple exit nodes in bounding box)
    res_all = marnet.get_route(
        origin,
        dest,
        algorithm_fn="cached_shortest_path",
        origin_snap_type="closest",
        destination_snap_type="all",
        snap_lat_lon_bound=5,
    )
    res_dijk_all = marnet.get_route(
        origin,
        dest,
        algorithm_fn="dijkstra",
        origin_snap_type="closest",
        destination_snap_type="all",
        snap_lat_lon_bound=5,
    )
    assert abs(res_all["length"] - res_dijk_all["length"]) < 1e-3
    assert res_all["coordinate_path"] == res_dijk_all["coordinate_path"]


def test_geograph_direct_connection(marnet):
    """Test origin and destination snapping to the same node (direct connection)."""
    origin = {"latitude": 30.001, "longitude": 160.001}
    dest = {"latitude": 30.002, "longitude": 160.002}

    res = marnet.get_route(
        origin,
        dest,
        origin_snap_type="closest",
        destination_snap_type="closest",
    )
    assert len(res["coordinate_path"]) == 2
    assert res["coordinate_path"][0] == (30.001, 160.001)
    assert res["coordinate_path"][1] == (30.002, 160.002)
    assert res["length"] > 0


def test_geograph_direct_connection_shorter_than_network(marnet):
    """Test that two off-graph points close to each other take the direct connection

    when direct haversine * snap_circuity is shorter than the network route.
    """
    origin = {"latitude": 30.001, "longitude": 160.001}
    dest = {"latitude": 30.002, "longitude": 160.001}

    # Off graph circuity 1.2, snap_circuity 2.0
    res = marnet.get_route(
        origin,
        dest,
        origin_snap_type="quadrant",
        destination_snap_type="quadrant",
        off_graph_circuity=1.2,
        snap_circuity=2.0,
    )
    assert len(res["coordinate_path"]) == 2
    expected_direct = haversine(
        [origin["latitude"], origin["longitude"]],
        [dest["latitude"], dest["longitude"]],
        circuity=1.2,
        units=marnet.geograph_units,
    )
    assert abs(res["length"] - expected_direct) < 1e-3


def test_geograph_kdclosest_circuity_handling(marnet):
    """Test that kdclosest does not undo snap_circuity and applies off_graph_circuity."""
    origin = {"latitude": 30.0, "longitude": 160.0}
    dest = {"latitude": 30.0, "longitude": -160.0}

    # Query with off_graph_circuity=1.5 and snap_circuity=10.0
    res_kd = marnet.get_route(
        origin,
        dest,
        origin_snap_type="kdclosest",
        destination_snap_type="kdclosest",
        off_graph_circuity=1.5,
        snap_circuity=10.0,
        output_path=True,
    )

    # Compute expected length: graph path + entry with 1.5 + exit with 1.5
    snap_orig = marnet.snap_index.closest_idx(point=[30.0, 160.0])
    snap_dest = marnet.snap_index.closest_idx(point=[30.0, -160.0])
    graph_res = marnet.graph_object.dijkstra(snap_orig, snap_dest)
    entry_len = haversine(
        [30.0, 160.0],
        marnet.nodes[snap_orig],
        circuity=1.5,
        units=marnet.geograph_units,
    )
    exit_len = haversine(
        marnet.nodes[snap_dest],
        [30.0, -160.0],
        circuity=1.5,
        units=marnet.geograph_units,
    )
    expected_len = graph_res["weight"] + entry_len + exit_len

    assert abs(res_kd["length"] - expected_len) < 1e-3


def test_get_route_uses_the_default_off_graph_circuity_of_the_geograph():
    # Three nodes on the equator, 1 degree apart, joined by edges of 111.2 km
    geograph = GeoGraph(
        graph=[{1: 111.2}, {0: 111.2, 2: 111.2}, {1: 111.2}],
        nodes=[[0.0, 0.0], [0.0, 1.0], [0.0, 2.0]],
        default_off_graph_circuity=0,
    )

    # The origin is 111.2 km north of node 0, and the destination is on node 2
    route = geograph.get_route(
        {"latitude": 1.0, "longitude": 0.0}, {"latitude": 0.0, "longitude": 2.0}
    )

    # Two edges of 111.2 km. The off-graph leg of the origin counts for 0 km.
    assert route["length"] == pytest.approx(222.4)


def test_geograph_custom_numeric_bounds(marnet):
    """Test custom numeric snap_lat_lon_bound with origin_snap_type='all'."""
    origin = {"latitude": 30.0, "longitude": 160.0}
    dest = {"latitude": 30.0, "longitude": -160.0}

    res = marnet.get_route(
        origin,
        dest,
        origin_snap_type="all",
        destination_snap_type="all",
        snap_lat_lon_bound=5,
    )
    assert res["length"] > 0
    assert len(res["coordinate_path"]) > 2


def test_geograph_cached_shortest_path_repeated_queries_with_multi_exit(
    marnet,
):
    """Test repeated cached_shortest_path queries with varying destination snapping."""
    origin = {"latitude": 30.0, "longitude": 160.0}
    dest1 = {"latitude": 30.0, "longitude": -160.0}
    dest2 = {"latitude": 35.0, "longitude": -150.0}

    # First call: populates cache for origin node
    res1 = marnet.get_route(
        origin,
        dest1,
        algorithm_fn="cached_shortest_path",
        destination_snap_type="quadrant",
    )
    dijk1 = marnet.get_route(
        origin,
        dest1,
        algorithm_fn="dijkstra",
        destination_snap_type="quadrant",
    )
    assert abs(res1["length"] - dijk1["length"]) < 1e-3

    # Second call from same origin to different destination: reuses cached tree
    res2 = marnet.get_route(
        origin,
        dest2,
        algorithm_fn="cached_shortest_path",
        destination_snap_type="quadrant",
    )
    dijk2 = marnet.get_route(
        origin,
        dest2,
        algorithm_fn="dijkstra",
        destination_snap_type="quadrant",
    )
    assert abs(res2["length"] - dijk2["length"]) < 1e-3
