from scgraph import GeoGraph

_SMALL_GRAPH = [
    {1: 5, 2: 1},
    {0: 5, 2: 2, 3: 1},
    {0: 1, 1: 2, 3: 4, 4: 8},
    {1: 1, 2: 4, 4: 3, 5: 6},
    {2: 8, 3: 3},
    {3: 6},
]


def test_tnr_basic(tnr_class):
    tnr = tnr_class(graph=_SMALL_GRAPH, num_transit_nodes=2)
    res = tnr.get_shortest_path(0, 5)
    assert res["weight"] == 10
    assert res["path"] == [0, 2, 1, 3, 5]
    # A ring with edges both ways: 0-1: 7, 0-3: 4, 1-2: 2, 2-3: 7. With one
    # transit node, the shortest route from 2 to 0 is 2, 1, 0, of length 9.
    ring = [{1: 7, 3: 4}, {0: 7, 2: 2}, {1: 2, 3: 7}, {0: 4, 2: 7}]
    ring_tnr = tnr_class(graph=ring, num_transit_nodes=1)
    assert ring_tnr.search(2, 0, weight_only=True)["weight"] == 9
    assert ring_tnr.search(0, 2, weight_only=True)["weight"] == 9


def test_tnr_geograph(graph_class):
    geo = GeoGraph.load_geograph("us_freeway")
    geo.graph_object = graph_class(graph=geo.graph)
    geo.graph_object.create_tnr_hierarchy(num_transit_nodes=100)
    geo.graph_object.create_contraction_hierarchy()
    # Boston to NYC
    origin = {"latitude": 42.36, "longitude": -71.06}
    destination = {"latitude": 40.71, "longitude": -74.01}
    dijkstra = geo.get_shortest_path(
        origin, destination, algorithm_fn="dijkstra"
    )
    ch = geo.get_shortest_path(
        origin, destination, algorithm_fn="contraction_hierarchy"
    )
    tnr = geo.get_shortest_path(origin, destination, algorithm_fn="tnr")
    tnr_len = geo.get_shortest_path(
        origin, destination, algorithm_fn="tnr", weight_only=True
    )
    assert abs(dijkstra["length"] - tnr["length"]) < 1e-3
    assert abs(dijkstra["length"] - ch["length"]) < 1e-3
    assert abs(dijkstra["length"] - tnr_len["metric_weights"]["length"]) < 1e-3


def _test_save_load(tnr_class, tmp_path):
    tnr = tnr_class(graph=_SMALL_GRAPH, num_transit_nodes=2)
    path = str(tmp_path / "test.tnrjson")
    tnr.save_as_tnrjson(path)
    loaded = tnr_class.load_from_tnrjson(path)
    assert loaded.get_shortest_path(0, 5)["weight"] == 10


def test_tnr_save_load(tnr_class, tmp_path):
    _test_save_load(tnr_class, tmp_path)


def test_a_tnr_file_is_saved_and_loaded_with_a_path_object(tnr_class, tmp_path):
    tnr = tnr_class(graph=_SMALL_GRAPH, num_transit_nodes=2)
    tnr.save_as_tnrjson(tmp_path / "test.tnrjson")
    loaded = tnr_class.load_from_tnrjson(tmp_path / "test.tnrjson")
    assert loaded.get_shortest_path(0, 5)["weight"] == 10


def test_a_loaded_tnr_graph_is_read_only(tnr_class, tmp_path):
    path = str(tmp_path / "test.tnrjson")
    tnr_class(graph=_SMALL_GRAPH, num_transit_nodes=2).save_as_tnrjson(path)
    loaded = tnr_class.load_from_tnrjson(path)

    for method in ("add_node", "add_edge", "remove_node", "remove_edge"):
        assert not hasattr(loaded, method)


# A saved hierarchy is loaded with the class that the package exports, whatever
# the build
def test_tnr_save_load_with_the_exported_class(tmp_path):
    from scgraph import TNRGraph

    _test_save_load(TNRGraph, tmp_path)
