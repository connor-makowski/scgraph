import json
import logging
import tempfile
import pytest
from scgraph import GeoGraph


class MockOSMNxGraph:
    class MockNodes:
        def __iter__(self):
            return iter([1, 2, 3])

        def __call__(self, data=False):
            if data:
                return [
                    (1, {"y": 42.0, "x": -71.0}),
                    (2, {"y": 42.1, "x": -71.1}),
                    (3, {"y": 42.2, "x": -71.2}),
                ]
            return [1, 2, 3]

    def __init__(self):
        self.nodes = self.MockNodes()

    def edges(self, data=False):
        if data:
            return [(1, 2, {"length": 5000}), (2, 3, {"length": 5000})]
        return [(1, 2), (2, 3)]


def test_a_loader_reduces_its_network_by_default():
    loaded = GeoGraph.load_geograph("marnet")

    reference = GeoGraph.load_geograph("marnet", reduce_iterations=0)
    reference.reduce()
    # `get_graph_object` gives the graph of a query, which reads the reduction
    assert (
        loaded.get_graph_object().reduced_graph
        == reference.get_graph_object().reduced_graph
    )


# A query from Shanghai to Savannah by sea. Its two ends are in two different
# chains of the reduction of `marnet`, so the search reads the edges of the
# reduction.
SHANGHAI = {"latitude": 31.23, "longitude": 121.47}
SAVANNAH = {"latitude": 32.08, "longitude": -81.09}


def _read_builds_of_the_reduction(caplog):
    """The step and the count of metrics of each build of the reduction that
    the log gave, in their order."""
    return [
        (record.scgraph["step"], record.scgraph["metrics"])
        for record in caplog.records
        if getattr(record, "scgraph", {}).get("step")
        in ("reduce the graph", "build the reduction again")
    ]


def test_the_first_query_after_a_load_builds_the_reduction_once_for_every_metric(
    caplog,
):
    with caplog.at_level(logging.INFO, logger="scgraph"):
        marnet = GeoGraph.load_geograph("marnet")
        marnet.create_metric("hours", weight_per_km=1 / 30)
        marnet.create_metric("euros", weight_per_km=0.02)
        marnet.get_shortest_path(SHANGHAI, SAVANNAH, metric="hours")

    # The load builds nothing. The query builds one reduction, for `length`,
    # `hours` and `euros`.
    assert _read_builds_of_the_reduction(caplog) == [("reduce the graph", 3)]


def test_reduce_builds_the_reduction_at_the_call_by_default(caplog):
    marnet = GeoGraph.load_geograph("marnet")
    marnet.create_metric("hours", weight_per_km=1 / 30)
    with caplog.at_level(logging.INFO, logger="scgraph"):
        marnet.reduce()
        builds_of_the_call = _read_builds_of_the_reduction(caplog)
        marnet.get_shortest_path(SHANGHAI, SAVANNAH, metric="hours")

    # The query builds nothing more
    assert (
        _read_builds_of_the_reduction(caplog)
        == builds_of_the_call
        == [("reduce the graph", 2)]
    )


def test_a_query_after_a_failed_build_runs_on_the_graph_that_is_not_reduced():
    # Nodes 0 to 7 form a line of edges of 11.1 km, from (0, 0) to (0, 0.7).
    # Node 8 hangs on node 3, and its edge to node 9 has a negative length.
    nodes = [[0.0, 0.1 * i] for i in range(8)] + [[0.1, 0.35], [0.2, 0.35]]
    graph = [{1: 11.1}]
    graph += [{i - 1: 11.1, i + 1: 11.1} for i in range(1, 7)]
    graph += [{6: 11.1}, {3: 11.0, 9: -2.0}, {8: 11.0}]
    graph[3][8] = 11.0
    geo = GeoGraph(graph=graph, nodes=nodes)
    start = {"latitude": 0, "longitude": 0}
    end = {"latitude": 0, "longitude": 0.7}
    geo.reduce()
    geo.get_shortest_path(start, end)
    geo.create_metric(
        "hours",
        edge_weight_fn=lambda edge: abs(edge["length"]),
        off_graph_weight_per_km=1,
    )
    # A reduction for several metrics refuses a negative length
    with pytest.raises(ValueError):
        geo.get_shortest_path(start, end, metric="hours")

    assert geo.get_shortest_path(start, end)["length"] == pytest.approx(77.7)


def test_reduce_load_geograph_default_false():
    with tempfile.TemporaryDirectory() as tmp:
        geo = GeoGraph.load_geograph(
            "marnet", cache_dir=tmp, reduce_iterations=0
        )
        assert getattr(geo.graph_object, "reduced_graph", None) is None


def test_geograph_reduce_default_runs_until_convergence():
    # One pass reduces 1 and 3; only a second pass reduces 0 or 2
    geo = GeoGraph(
        nodes=[[10.0, 20.0], [10.0, 21.0], [11.0, 21.0], [11.0, 20.0]],
        graph=[
            {1: 1, 2: 1, 3: 1},
            {0: 1, 2: 1},
            {0: 1, 1: 1, 3: 1},
            {0: 1, 2: 1},
        ],
    )
    geo.reduce()
    reference = GeoGraph(nodes=geo.nodes, graph=geo.graph_object.graph)
    reference.reduce(iterations=-1)
    assert list(geo.get_graph_object().is_reduced) == list(
        reference.get_graph_object().is_reduced
    )


def test_reduce_load_geograph_true():
    with tempfile.TemporaryDirectory() as tmp:
        geo = GeoGraph.load_geograph(
            "marnet", cache_dir=tmp, reduce_iterations=1
        )
        assert (
            getattr(geo.get_graph_object(), "reduced_graph", None) is not None
        )


def test_reduce_load_from_graphjson_default_false():
    with tempfile.TemporaryDirectory() as tmp:
        sample = GeoGraph(
            nodes=[[10.0, 20.0], [10.0, 21.0], [10.0, 22.0]],
            graph=[{1: 100}, {2: 100}, {}],
        )
        filepath = f"{tmp}/sample.graphjson"
        sample.save_as_graphjson(filepath)

        geo = GeoGraph.load_from_graphjson(filepath, reduce_iterations=0)
        assert getattr(geo.graph_object, "reduced_graph", None) is None


def test_reduce_load_from_graphjson_true():
    with tempfile.TemporaryDirectory() as tmp:
        sample = GeoGraph(
            nodes=[[10.0, 20.0], [10.0, 21.0], [10.0, 22.0]],
            graph=[{1: 100}, {2: 100}, {}],
        )
        filepath = f"{tmp}/sample.graphjson"
        sample.save_as_graphjson(filepath)

        geo = GeoGraph.load_from_graphjson(filepath, reduce_iterations=1)
        assert (
            getattr(geo.get_graph_object(), "reduced_graph", None) is not None
        )


def test_reduce_load_from_geojson_default_false():
    geojson_data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-74.0, 40.7],
                        [-73.9, 40.8],
                        [-73.8, 40.9],
                    ],
                },
                "properties": {},
            }
        ],
    }
    with tempfile.TemporaryDirectory() as tmp:
        filepath = f"{tmp}/sample.geojson"
        with open(filepath, "w") as f:
            json.dump(geojson_data, f)

        geo = GeoGraph.load_from_geojson(filepath, reduce_iterations=0)
        assert getattr(geo.graph_object, "reduced_graph", None) is None


def test_reduce_load_from_geojson_true():
    geojson_data = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        [-74.0, 40.7],
                        [-73.9, 40.8],
                        [-73.8, 40.9],
                    ],
                },
                "properties": {},
            }
        ],
    }
    with tempfile.TemporaryDirectory() as tmp:
        filepath = f"{tmp}/sample.geojson"
        with open(filepath, "w") as f:
            json.dump(geojson_data, f)

        geo = GeoGraph.load_from_geojson(filepath, reduce_iterations=1)
        assert (
            getattr(geo.get_graph_object(), "reduced_graph", None) is not None
        )


def test_reduce_load_from_osmnx_default_false():
    mock_g = MockOSMNxGraph()
    geo = GeoGraph.load_from_osmnx_graph(mock_g, reduce_iterations=0)
    assert getattr(geo.graph_object, "reduced_graph", None) is None


def test_reduce_load_from_osmnx_true():
    mock_g = MockOSMNxGraph()
    geo = GeoGraph.load_from_osmnx_graph(mock_g, reduce_iterations=1)
    assert getattr(geo.get_graph_object(), "reduced_graph", None) is not None


def test_geograph_reduce_method():
    with tempfile.TemporaryDirectory() as tmp:
        geo = GeoGraph.load_geograph(
            "marnet", cache_dir=tmp, reduce_iterations=0
        )
        assert getattr(geo.graph_object, "reduced_graph", None) is None
        geo.reduce()
        assert (
            getattr(geo.get_graph_object(), "reduced_graph", None) is not None
        )


def test_load_geograph_forwards_reduction_rule_and_max_chain_size(
    marnet, tmp_path
):
    scgraph_path = tmp_path / "marnet.scgraph"
    marnet.save_as_scgraph(scgraph_path)
    geo = GeoGraph.load_from_scgraph(
        scgraph_path,
        reduction_rule="star_mesh",
        max_chain_size=10,
    )
    g = geo.get_graph_object()
    chain_sizes = {}
    for chain_id in g.reduced_node_chain_ids:
        if chain_id is not None:
            chain_sizes[chain_id] = chain_sizes.get(chain_id, 0) + 1
    assert max(chain_sizes.values()) <= 10


def test_load_from_scgraph_lazy_forwards_reduction_rule_and_max_chain_size(
    marnet, tmp_path
):
    scgraph_path = tmp_path / "marnet.scgraph"
    marnet.save_as_scgraph(scgraph_path)
    lazy_geo = GeoGraph.load_from_scgraph(
        scgraph_path,
        lazy=True,
        reduction_rule="star_mesh",
        max_chain_size=8,
    )
    g = lazy_geo.get_graph_object()
    chain_sizes = {}
    for chain_id in g.reduced_node_chain_ids:
        if chain_id is not None:
            chain_sizes[chain_id] = chain_sizes.get(chain_id, 0) + 1
    assert max(chain_sizes.values()) <= 8


def test_load_from_graphjson_forwards_reduction_rule_and_max_chain_size(
    marnet, tmp_path
):
    json_path = tmp_path / "marnet.graphjson"
    marnet.save_as_graphjson(json_path)
    geo = GeoGraph.load_from_graphjson(
        json_path,
        reduction_rule="star_mesh",
        max_chain_size=10,
    )
    g = geo.get_graph_object()
    chain_sizes = {}
    for chain_id in g.reduced_node_chain_ids:
        if chain_id is not None:
            chain_sizes[chain_id] = chain_sizes.get(chain_id, 0) + 1
    assert max(chain_sizes.values()) <= 10


def test_load_from_osmnx_forwards_reduction_rule_and_max_chain_size():
    mock_g = MockOSMNxGraph()
    geo = GeoGraph.load_from_osmnx_graph(
        mock_g,
        reduction_rule="star_mesh",
        max_chain_size=1,
    )
    g = geo.get_graph_object()
    chain_sizes = {}
    for chain_id in g.reduced_node_chain_ids:
        if chain_id is not None:
            chain_sizes[chain_id] = chain_sizes.get(chain_id, 0) + 1
    assert max(chain_sizes.values(), default=0) <= 1
