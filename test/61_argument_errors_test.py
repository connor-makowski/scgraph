"""A call with a wrong argument raises a `ValueError` that names the argument, or a
`TypeError` for a value of the wrong type. Both builds raise the same type."""

import json
import numbers
import re
import warnings
from array import array
from decimal import Decimal

import pytest

from scgraph import GeoGraph, Graph, GridGraph
from scgraph.search.graph import Graph as PyGraph
from scgraph.sources.geojson import simplify_geojson
from scgraph.utils import cheap_ruler, haversine

from helpers import (
    CppGraph,
    needs_the_cpp_extension,
    write_network_of_two_nodes,
)

# Three nodes on a line, linked both ways.
_GRAPH = [{1: 1.0}, {0: 1.0, 2: 1.0}, {1: 1.0}]
_NODES = [[0, 0], [0, 1], [0, 2]]
_LIMIT = "max_edge_count_of_node_to_remove_beaten_edges"
# The message of every refused value of level_count, before the value.
_LEVEL_COUNT_MESSAGE = "level_count must be 'auto' or an int from 1 to 16, not "


# An integer that is not an `int`, as a numpy integer is. The tests do not import numpy.
class _NodeId:
    def __init__(self, value):
        self.value = value

    def __index__(self):
        return self.value


numbers.Integral.register(_NodeId)


@pytest.fixture
def geograph():
    return GeoGraph(graph=_GRAPH, nodes=_NODES)


@pytest.mark.parametrize(
    "method, filename",
    [
        ("save_as_graphjson", "network.json"),
        ("load_from_graphjson", "network.json"),
        ("save_as_scgraph", "network.bin"),
        ("load_from_scgraph", "network.bin"),
    ],
)
def test_a_geograph_file_with_another_suffix_raises(
    geograph, tmp_path, method, filename
):
    with pytest.raises(ValueError, match="Filename must end with"):
        getattr(geograph, method)(str(tmp_path / filename))


# A geograph built in memory has no file: its scgraph_file is None.
@pytest.mark.parametrize(
    "read", [GeoGraph.get_scgraph_info, GeoGraph.load_from_scgraph]
)
def test_reading_the_file_of_a_geograph_without_a_file_raises(geograph, read):
    with pytest.raises(TypeError, match="has no file"):
        read(geograph.scgraph_file)


def test_a_ch_file_with_another_suffix_raises(ch_class, tmp_path):
    hierarchy = ch_class(_GRAPH)

    with pytest.raises(ValueError, match=".chjson"):
        hierarchy.save_as_chjson(str(tmp_path / "hierarchy.json"))
    with pytest.raises(ValueError, match=".chjson"):
        ch_class.load_from_chjson(str(tmp_path / "hierarchy.json"))


def test_a_tnr_file_with_another_suffix_raises(tnr_class, tmp_path):
    hierarchy = tnr_class(_GRAPH)

    with pytest.raises(ValueError, match=".tnrjson"):
        hierarchy.save_as_tnrjson(str(tmp_path / "hierarchy.json"))
    with pytest.raises(ValueError, match=".tnrjson"):
        tnr_class.load_from_tnrjson(str(tmp_path / "hierarchy.json"))


@pytest.mark.parametrize(
    "option",
    [
        {"origin_snap_type": "nearest"},
        {"algorithm_fn": "no_such_algorithm"},
        {"algorithm_fn": 5},
        {"output_coordinate_path": "no_such_format"},
        # The result has no point, and the wrong format still raises
        {"output_coordinate_path": "no_such_format", "weight_only": True},
    ],
)
def test_an_unknown_option_of_get_route_raises(geograph, option):
    with pytest.raises(ValueError):
        geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            **option,
        )


# The optional arguments of a hierarchy are passed by keyword, so that a call means
# the same with the C++ extension and in pure Python.
def test_a_hierarchy_class_refuses_an_option_passed_by_position(
    ch_class, tnr_class
):
    with pytest.raises(TypeError):
        ch_class(_GRAPH, 50)
    with pytest.raises(TypeError):
        tnr_class(_GRAPH, 2)


def test_a_graph_refuses_a_hierarchy_option_passed_by_position(graph_class):
    graph = graph_class(_GRAPH)

    with pytest.raises(TypeError):
        graph.create_contraction_hierarchy(None)
    with pytest.raises(TypeError):
        graph.create_tnr_hierarchy(2)


def test_tnr_class_takes_the_same_options_in_both_builds(tnr_class):
    hierarchy = tnr_class(
        _GRAPH,
        num_transit_nodes=2,
        settled_limit=10,
        heuristic_fn=lambda hierarchy, node_id: node_id,
    )

    assert hierarchy.get_shortest_path(0, 2)["weight"] == 2.0


def test_remove_node_removes_the_edges_that_have_no_edge_back(graph_class):
    # The node 2 has an edge to the node 0. The edge 1 -> 2 has no edge back.
    graph = graph_class([{1: 1.0, 2: 1.0}, {0: 1.0, 2: 1.0}, {0: 1.0}])

    graph.remove_node()

    assert graph.graph == [{1: 1.0}, {0: 1.0}]


def test_get_route_refuses_an_option_passed_by_position(geograph):
    with pytest.raises(TypeError):
        geograph.get_route(
            {"latitude": 0, "longitude": 0},
            {"latitude": 0, "longitude": 2},
            "km",
        )


def test_get_route_warns_for_a_keyword_that_it_does_not_take(geograph):
    # `metrics` is a parameter of get_pareto_routes, not of get_route
    with pytest.warns(DeprecationWarning, match="`metrics`"):
        geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            metrics=["length"],
        )


def test_the_warning_of_a_misspelled_keyword_names_the_parameter(geograph):
    with pytest.warns(
        DeprecationWarning, match="Did you mean 'output_length_units'"
    ):
        geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            output_unit="mi",
        )


# Each case is a keyword of release 3.6.0, and the name that release 4.0 gave it.
@pytest.mark.parametrize(
    "keyword_of_3_6, parameter",
    [
        ("origin_node", "origin"),
        ("destination_node", "destination"),
        ("output_units", "output_length_units"),
        ("length_only", "weight_only"),
        ("node_addition_type", "origin_snap_type"),
        ("destination_node_addition_type", "destination_snap_type"),
        ("node_addition_circuity", "snap_circuity"),
        ("node_addition_lat_lon_bound", "snap_lat_lon_bound"),
        ("auto_lat_lon_bound_max", "max_auto_snap_lat_lon_bound"),
    ],
)
def test_a_keyword_that_release_4_renamed_raises_and_names_the_parameter(
    geograph, keyword_of_3_6, parameter
):
    with pytest.raises(TypeError, match=f"write {parameter}"):
        geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            **{keyword_of_3_6: True},
        )


def test_a_write_of_the_snap_circuity_of_release_3_6_raises(geograph):
    with pytest.raises(
        AttributeError, match="renamed it 'default_snap_circuity'"
    ):
        geograph.default_node_addition_circuity = 10


def test_unreduced_graph_is_deprecated(graph_class):
    graph = graph_class(_GRAPH)

    with pytest.warns(DeprecationWarning, match="Read `graph`"):
        assert graph.unreduced_graph == graph.graph


def test_an_alias_of_a_snap_type_is_deprecated(geograph):
    with pytest.warns(DeprecationWarning, match="Use 'closest'"):
        geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            origin_snap_type="kdclosest",
        )


@pytest.mark.parametrize(
    "call",
    [
        lambda geograph: geograph.add_coord_node(coord_dict={"latitude": 91}),
        lambda geograph: geograph.add_coord_node(coord_dict={"latitude": 0}),
        lambda geograph: geograph.add_coord_node(coord_dict=(0, 0, 0)),
        lambda geograph: geograph.add_haversine_edge(
            origin_id=0, destination_id=9
        ),
        # The south of this bounding box is above its north
        lambda geograph: geograph.get_nodes(bbox=(1, 0, 0, 1)),
        lambda geograph: geograph.get_nodes(bbox=(float("nan"), 0, 1, 1)),
        lambda geograph: geograph.get_nodes(bbox=(0, 0, 1, float("nan"))),
        lambda geograph: geograph.select(
            bbox=(1, 0, 0, 1), min_node_count_of_component=0
        ),
        # The node modes that a bbox cuts, without a bbox
        lambda geograph: geograph.select(
            node_modes_cut_by_bbox=[None], min_node_count_of_component=0
        ),
        # A geograph without travel profiles has no travel profile `foot`
        lambda geograph: geograph.select(
            travel_profiles=["foot"], min_node_count_of_component=0
        ),
        lambda geograph: geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            travel_profile="foot",
        ),
        lambda geograph: geograph.create_contraction_hierarchy(
            travel_profile="foot", lazy=True
        ),
        lambda geograph: geograph.create_reduction(max_node_count_of_chain=0),
        lambda geograph: geograph.create_reduction(level_count=0),
        lambda geograph: geograph.create_reduction(
            level_count=2, max_node_count_of_chain=[256, 32, 16]
        ),
        lambda geograph: geograph.create_reduction(
            routes_to_the_boundary="sometimes"
        ),
        # Two values for a reduction of one level
        lambda geograph: geograph.create_reduction(
            routes_to_the_boundary=["searched", "stored"]
        ),
        # An empty string names no node mode. The loader checks node_mode
        # before it reads the file, so the file "missing" need not exist.
        lambda geograph: GeoGraph.load_from_geojson("missing", node_mode=""),
        lambda geograph: GeoGraph.load_from_osm(
            "missing", travel_profiles=["car", "car"]
        ),
        # Rules for a travel profile that the load does not read
        lambda geograph: GeoGraph.load_from_osm(
            "missing",
            travel_profiles=["car"],
            travel_profile_rules={"foot": {"follows_one_way": False}},
        ),
        # A way filter gives one direction for every travel profile
        lambda geograph: GeoGraph.load_from_osm(
            "missing",
            travel_profiles=["car", "foot"],
            way_filter_fn=lambda tags: 0,
            way_filter_tag_keys=("highway",),
        ),
    ],
)
def test_a_wrong_argument_of_a_change_raises_a_value_error(geograph, call):
    with pytest.raises(ValueError):
        call(geograph)


@pytest.mark.parametrize(
    "call",
    [
        lambda geograph: geograph.get_path_edges([0, 1.0]),
        # A bool is not a count of nodes
        lambda geograph: geograph.create_reduction(
            max_node_count_of_chain=True
        ),
        lambda geograph: geograph.create_reduction(routes_to_the_boundary=5),
        lambda geograph: geograph.create_reduction(level_count="2"),
        # A loader checks its arguments before it reads its file, which does
        # not exist here
        lambda geograph: geograph.load_from_scgraph(
            "missing.scgraph", lazy="yes"
        ),
        # A point is a pair or a dict, and a coordinate is a number
        lambda geograph: geograph.add_coord_node(coord_dict="00"),
        lambda geograph: geograph.add_coord_node(coord_dict=("0", 0)),
        lambda geograph: geograph.add_coord_node(
            coord_dict={"latitude": "0", "longitude": 0}
        ),
        lambda geograph: geograph.add_coord_edge(
            {"latitude": 0, "longitude": "0"}, {"latitude": 0, "longitude": 1}
        ),
        # A set has no order: it is not a path
        lambda geograph: geograph.get_path_edges({0, 1}),
        lambda geograph: geograph.get_path_edges(bytearray([0, 1])),
        lambda geograph: geograph.save_as_scgraph(
            "network.scgraph", metadata=5
        ),
        # A list of names is not a string
        lambda geograph: geograph.get_route(
            {"latitude": 0, "longitude": 0},
            {"latitude": 0, "longitude": 2},
            snap_to_node_modes="road",
        ),
        # A search algorithm returns the weight of the route, not its length
        lambda geograph: geograph.get_route(
            {"latitude": 0, "longitude": 0},
            {"latitude": 0, "longitude": 2},
            algorithm_fn=lambda origin_id, destination_id, graph: {
                "path": [0, 1, 2],
                "length": 2.0,
            },
        ),
        lambda geograph: geograph.save_as_geojson(
            "a.geojson", metrics="length"
        ),
        lambda geograph: geograph.select(node_modes="road"),
        lambda geograph: geograph.select(classes="motorway"),
        lambda geograph: geograph.get_pareto_routes(
            {"latitude": 0, "longitude": 0},
            {"latitude": 0, "longitude": 2},
            "length",
        ),
        lambda geograph: GeoGraph.load_from_osm("a.osm.pbf", classes="primary"),
        # The name of a node mode is a string, in a loader and in an edit
        lambda geograph: GeoGraph.load_from_osmnx_graph(None, node_mode=1),
        lambda geograph: geograph.add_coord_node(
            coord_dict={"latitude": 0, "longitude": 0}, node_mode=1
        ),
        lambda geograph: GeoGraph.build_geograph(
            "osm_region_multimodal", regions="europe/monaco"
        ),
        # A rule of a travel profile has the type of its field in
        # TRAVEL_PROFILE_TABLE
        lambda geograph: GeoGraph.load_from_osm(
            "a.osm.pbf",
            travel_profile_rules={"car": {"follows_one_way": "yes"}},
        ),
        lambda geograph: GeoGraph.load_from_osm(
            "a.osm.pbf", travel_profiles="car"
        ),
        # math.inf is the value for no cut by length
        lambda geograph: GeoGraph.load_from_osm(
            "a.osm.pbf", max_km_between_nodes=None
        ),
        # The algorithm of a simplification is passed by keyword
        lambda geograph: simplify_geojson(
            "a.geojson", None, 4, 100, 3, None, "douglas_peucker"
        ),
    ],
)
def test_a_value_of_the_wrong_type_raises_a_type_error(geograph, call):
    with pytest.raises(TypeError):
        call(geograph)


# A network without the profile `car` has no default travel profile
@pytest.mark.parametrize("travel_profile", [None, "car"])
def test_a_route_on_a_geograph_of_two_travel_profiles_needs_one_of_them_and_lists_them(
    tmp_path, travel_profile
):
    geograph = GeoGraph.load_from_scgraph(
        write_network_of_two_nodes(
            tmp_path / "street.scgraph",
            [{"name": "bike"}, {"name": "foot"}],
            [0b11, 0b11],
        )
    )

    with pytest.raises(ValueError, match=re.escape("['bike', 'foot']")):
        geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 0.01},
            travel_profile=travel_profile,
        )


def test_a_reduction_rule_is_passed_by_keyword(graph_class):
    with pytest.raises(TypeError):
        graph_class(_GRAPH).create_reduction(-1, "pass_through")


def test_add_coord_edge_names_the_wrong_point(geograph):
    with pytest.raises(ValueError, match="destination_coord_dict latitude"):
        geograph.add_coord_edge(
            {"latitude": 0, "longitude": 0}, {"latitude": 91, "longitude": 0}
        )


def test_a_geograph_refuses_an_unknown_unit():
    # "yd" (yard) is not one of the units km, m, mi and ft
    with pytest.raises(ValueError, match="geograph_units"):
        GeoGraph(graph=_GRAPH, nodes=_NODES, geograph_units="yd")


# The unit of a mile is "mi". Release 3.6 returned kilometers for "miles".
@pytest.mark.parametrize("distance_fn", [haversine, cheap_ruler])
def test_a_distance_function_refuses_an_unknown_unit(distance_fn):
    with pytest.raises(ValueError, match="units must be one of"):
        distance_fn((40.7, -74.0), (34.0, -118.2), units="miles")


@pytest.mark.parametrize("graph", [_GRAPH, Graph(_GRAPH)])
def test_a_geograph_refuses_a_graph_without_one_row_for_each_node(graph):
    with pytest.raises(ValueError, match="one row for each node"):
        GeoGraph(graph=graph, nodes=_NODES[:2])


def test_a_geograph_refuses_a_node_beyond_a_pole():
    with pytest.raises(ValueError, match="latitude must be .* 400 .node 1."):
        GeoGraph(graph=_GRAPH, nodes=[[0, 0], [400, 1], [0, 2]])


# 190 degrees is -170 degrees
def test_a_geograph_accepts_a_node_with_a_longitude_above_180():
    geograph = GeoGraph(graph=_GRAPH, nodes=[[0, 189], [0, 190], [0, 191]])
    route = geograph.get_route((0, -171), (0, -170), output_path=True)

    assert route["path"] == [0, 1]


@pytest.mark.parametrize(
    "wrong_part, message",
    [
        # An altitude after the longitude
        ({"nodes": [[0, 0, 7], [0, 1, 7], [0, 2, 7]]}, "two values"),
        ({"nodes": _NODES[:2]}, "one row for each node"),
        ({"nodes": [[0, 0], [400, 1], [0, 2]]}, "node latitude"),
        # The table of a file without node modes has one row, of id 0
        ({"node_mode_ids": [0, 0, 9]}, "node_mode_ids"),
        ({"node_mode_ids": [0]}, "node_mode_ids"),
    ],
)
def test_load_from_graphjson_refuses_nodes_that_do_not_fit_the_graph(
    tmp_path, wrong_part, message
):
    file = tmp_path / "network.graphjson"
    network = {"type": "GeoGraph", "graph": _GRAPH, "nodes": _NODES}
    file.write_text(json.dumps(network | wrong_part))

    with pytest.raises(ValueError, match=message):
        GeoGraph.load_from_graphjson(file)


_OFF_GRAPH_ORIGIN, _OFF_GRAPH_DESTINATION = (0.5, 0), (0.5, 2)


@pytest.mark.parametrize("circuity", [-1, float("nan"), float("inf")])
@pytest.mark.parametrize(
    "query",
    [
        lambda geograph, circuity: geograph.get_route(
            _OFF_GRAPH_ORIGIN,
            _OFF_GRAPH_DESTINATION,
            off_graph_circuity=circuity,
        ),
        lambda geograph, circuity: geograph.get_weight_matrix(
            [_OFF_GRAPH_ORIGIN, _OFF_GRAPH_DESTINATION],
            off_graph_circuity=circuity,
        ),
        lambda geograph, circuity: geograph.get_path_weight(
            geograph.get_route(_OFF_GRAPH_ORIGIN, _OFF_GRAPH_DESTINATION),
            off_graph_circuity=circuity,
        ),
        lambda geograph, circuity: geograph.get_pareto_routes(
            _OFF_GRAPH_ORIGIN,
            _OFF_GRAPH_DESTINATION,
            metrics=["length", "cost"],
            off_graph_circuity=circuity,
        ),
        lambda geograph, circuity: geograph.get_route(
            _OFF_GRAPH_ORIGIN, _OFF_GRAPH_DESTINATION, snap_circuity=circuity
        ),
    ],
)
def test_a_query_refuses_a_circuity_that_gives_no_length(
    geograph, query, circuity
):
    geograph.create_metric("cost", weight_per_km=2)

    with pytest.raises(ValueError, match="circuity must be"):
        query(geograph, circuity)


def test_a_query_refuses_a_negative_default_circuity_of_the_geograph():
    geograph = GeoGraph(
        graph=_GRAPH, nodes=_NODES, default_off_graph_circuity=-3
    )

    with pytest.raises(ValueError, match="off_graph_circuity must be"):
        geograph.get_route(_OFF_GRAPH_ORIGIN, _OFF_GRAPH_DESTINATION)


def test_join_refuses_a_connection_point_outside_the_globe(geograph):
    with pytest.raises(ValueError, match="connection_points longitude"):
        GeoGraph.join([geograph, geograph], connection_points=[(0, 400)])


def test_a_unit_that_is_not_a_unit_of_length_names_output_length_units(
    geograph,
):
    with pytest.raises(ValueError, match="output_length_units must be one of"):
        geograph.get_route(
            {"latitude": 0, "longitude": 0},
            {"latitude": 0, "longitude": 2},
            output_length_units="yd",
        )


# A path may be any sequence of integer node ids, such as a range or a numpy array.
@pytest.mark.parametrize(
    "path", [range(3), (0, 1, 2), [_NodeId(0), _NodeId(1), _NodeId(2)]]
)
def test_get_path_edges_takes_a_sequence_of_integers(geograph, path):
    assert geograph.get_path_edges(path) == geograph.get_path_edges([0, 1, 2])


# A search checks its origin and its destination before it reads the graph.
@pytest.mark.parametrize(
    "algorithm", ["dijkstra", "contraction_hierarchy", "tnr"]
)
@pytest.mark.parametrize("origin_id, destination_id", [(0, 99), (-1, 2)])
def test_a_search_refuses_a_node_that_is_not_in_the_graph(
    graph_class, algorithm, origin_id, destination_id
):
    graph = graph_class(_GRAPH)

    with pytest.raises(ValueError, match="is not in this graph"):
        getattr(graph, algorithm)(origin_id, destination_id)


@pytest.mark.parametrize("path", [[3, 1], [-1, 1], [1, 3]])
@pytest.mark.parametrize("method", ["get_path_weight", "expand_path"])
def test_a_method_refuses_a_path_with_a_node_that_is_not_in_the_graph(
    graph_class, method, path
):
    graph = graph_class(_GRAPH)
    graph.create_reduction()

    with pytest.raises(ValueError, match="is not in this graph"):
        getattr(graph, method)(path)


def test_get_tree_path_refuses_a_node_that_is_not_in_the_graph(graph_class):
    graph = graph_class(_GRAPH)
    tree = graph.get_shortest_path_tree(0)

    with pytest.raises(ValueError, match="is not in this graph"):
        graph.get_tree_path(0, 3, tree)


def test_get_tree_path_refuses_a_tree_that_is_older_than_a_node(graph_class):
    graph = graph_class([{1: 1.0}, {0: 1.0}])
    tree_of_two_nodes = graph.get_shortest_path_tree(0)
    graph.add_node({0: 1.0}, symmetric=True)

    with pytest.raises(ValueError, match="one weight for each node"):
        graph.get_tree_path(0, 2, tree_of_two_nodes)


def test_a_ch_query_refuses_a_node_that_is_not_in_the_graph(ch_class):
    with pytest.raises(ValueError, match="is not in this graph"):
        ch_class(_GRAPH).get_shortest_path(0, 99)


def test_a_tnr_query_refuses_a_node_that_is_not_in_the_graph(tnr_class):
    with pytest.raises(ValueError, match="is not in this graph"):
        tnr_class(_GRAPH).get_shortest_path(-1, 2)


def test_a_tnr_search_refuses_a_keyword_that_it_does_not_take(tnr_class):
    with pytest.raises(TypeError):
        tnr_class(_GRAPH).get_shortest_path(0, 2, lenght_only=True)


def test_graph_tnr_refuses_a_keyword_that_it_does_not_take(graph_class):
    with pytest.raises(TypeError):
        graph_class(_GRAPH).tnr(0, 2, lenght_only=True)


def test_a_search_in_one_chain_refuses_a_keyword_that_it_does_not_take(
    graph_class,
):
    graph = graph_class(_GRAPH)
    # The reduction hides nodes 0 and 1 of the line, in one chain
    graph.create_reduction()

    with pytest.raises(TypeError):
        graph.dijkstra(origin_id=0, destination_id=1, unknown=1)


# An origin is a node id, a set of node ids, or a dict of node ids and start
# distances. A dict is never read as the set of its node ids.
@pytest.mark.parametrize("origin_id", [1.5, [0], {"a": 1.0}, {0: "x"}])
def test_a_search_refuses_an_origin_of_the_wrong_type(graph_class, origin_id):
    graph = graph_class(_GRAPH)

    with pytest.raises(TypeError):
        graph.dijkstra(origin_id, 2)


@pytest.mark.parametrize("start_distance", [-5, float("nan")])
def test_a_search_refuses_a_negative_or_nan_start_distance(
    graph_class, start_distance
):
    graph = graph_class(_GRAPH)

    with pytest.raises(ValueError, match="non-negative|NaN"):
        graph.dijkstra({0: start_distance}, 2)


# A bucket search needs a finite max_edge_weight, and a start distance whose
# bucket number is below 2^61: 1e300 / 0.1 is above this limit.
@pytest.mark.parametrize(
    "algorithm, origin_id, destination_id, options",
    [
        ("dijkstra_buckets", 0, 2, {"max_edge_weight": float("inf")}),
        ("dijkstra_buckets", 0, 2, {"max_edge_weight": float("nan")}),
        ("dijkstra_buckets", 0, 2, {"max_edge_weight": -1.0}),
        ("dijkstra_buckets", {0: 1e300}, 2, {"bucket_width": 0.1}),
        ("bidirectional_buckets", 0, 2, {"max_edge_weight": float("inf")}),
        ("bidirectional_buckets", 0, 2, {"max_edge_weight": float("nan")}),
        ("bidirectional_buckets", 0, 2, {"max_edge_weight": -1.0}),
        ("bidirectional_buckets", {0: 1e300}, 2, {"bucket_width": 0.1}),
        ("bidirectional_buckets", 0, {2: 1e300}, {"bucket_width": 0.1}),
    ],
)
def test_a_bucket_search_refuses_a_value_that_it_cannot_place_in_a_bucket(
    graph_class, algorithm, origin_id, destination_id, options
):
    graph = graph_class(_GRAPH)

    with pytest.raises(ValueError, match="max_edge_weight|bucket_width"):
        getattr(graph, algorithm)(origin_id, destination_id, **options)


def test_validate_refuses_a_nan_distance(graph_class):
    graph = graph_class([{1: float("nan")}, {0: 1.0}])

    with pytest.raises(ValueError):
        graph.validate()


def test_a_graph_refuses_node_first_edge_ids_that_decrease(graph_class):
    # Node 0 would own the edges 0 and 1, and node 1 the edges from 2 to 1.
    node_first_edge_ids = array("i", [0, 2, 1, 2])

    with pytest.raises(ValueError):
        graph_class._from_edge_arrays(
            node_first_edge_ids, array("i", [1, 0]), array("d", [1.0, 1.0])
        )


# Both builds give the same message. It names the argument and the value.
@pytest.mark.parametrize(
    "settings, message",
    [
        ({"iterations": 1.5}, "iterations must be an int, not 1.5"),
        ({"iterations": "a"}, "iterations must be an int, not 'a'"),
        ({"iterations": None}, "iterations must be an int, not None"),
        (
            {"iterations": True},
            "iterations must be an int, not True. A bool is not a count.",
        ),
        (
            {"routes_to_the_boundary": None},
            "routes_to_the_boundary must be a str, or a list or a tuple of"
            " str, not None",
        ),
        (
            {"level_count": 2, "routes_to_the_boundary": ["stored", 5]},
            "routes_to_the_boundary must be a str, or a list or a tuple of"
            " str, not ['stored', 5]",
        ),
        ({"lazy": "yes"}, "lazy must be a bool, not 'yes'"),
        ({"level_count": "2"}, _LEVEL_COUNT_MESSAGE + "'2'"),
        ({"level_count": True}, _LEVEL_COUNT_MESSAGE + "True"),
        ({_LIMIT: True}, f"{_LIMIT} must be an int, None or 'auto', not True"),
        ({_LIMIT: 1.5}, f"{_LIMIT} must be an int, None or 'auto', not 1.5"),
        ({_LIMIT: "all"}, "must be an int, None or 'auto', not 'all'"),
        (
            {"max_node_count_of_chain": True},
            "max_node_count_of_chain must be an int, None or 'auto', not True",
        ),
        (
            {"max_node_count_of_chain": 1.5},
            "max_node_count_of_chain must be an int, None or 'auto', not 1.5",
        ),
        (
            {"max_node_count_of_chain": "big"},
            "max_node_count_of_chain must be an int, None or 'auto', not 'big'",
        ),
    ],
)
def test_create_reduction_refuses_a_setting_of_the_wrong_type(
    graph_class, settings, message
):
    graph = graph_class(_GRAPH)

    with pytest.raises(TypeError, match=re.escape(message)):
        graph.create_reduction(**settings)


def _two_nodes():
    return GeoGraph(graph=_GRAPH, nodes=_NODES)


# A loader, a pipeline and a call that reads elevation tiles check each flag before
# they read a file or download one, and a flag that is not true or false raises a
# TypeError. The files do not exist here.
@pytest.mark.parametrize(
    "call",
    [
        lambda: GeoGraph.load_geograph("europe", lazy="yes"),
        lambda: GeoGraph.load_geograph("europe", load_shapes="yes"),
        lambda: GeoGraph.load_geograph("europe", offline="yes"),
        lambda: GeoGraph.load_from_scgraph("missing", lazy="yes"),
        lambda: GeoGraph.load_from_graphjson("missing", lazy="yes"),
        lambda: GeoGraph.load_from_geojson("missing", load_shapes="yes"),
        lambda: GeoGraph.load_from_geojson("missing", lazy="yes"),
        lambda: GeoGraph.load_from_osm("missing", load_shapes="yes"),
        lambda: GeoGraph.load_from_osm("missing", lazy="yes"),
        lambda: GeoGraph.load_from_osmnx_graph(None, load_shapes="yes"),
        lambda: GeoGraph.load_from_osmnx_graph(None, lazy="yes"),
        lambda: GeoGraph.build_geograph("osm_region_multimodal", lazy="yes"),
        lambda: GeoGraph.build_geograph("osm_region_multimodal", rebuild=1),
        lambda: GeoGraph.build_geograph("osm_region_multimodal", offline="no"),
        lambda: GeoGraph.build_geograph(
            "osm_region_multimodal",
            regions=["europe/monaco"],
            pipeline_options={"add_elevations": "yes"},
        ),
        lambda: GeoGraph.build_geograph(
            "osm_extract_ways",
            pipeline_options={
                "url": "https://example.org/a.osm.pbf",
                "load_shapes": "yes",
            },
        ),
        lambda: GeoGraph.build_geograph(
            "osm_extract_ways",
            pipeline_options={
                "url": "https://example.org/a.osm.pbf",
                "add_elevations": "yes",
            },
        ),
        lambda: _two_nodes().add_elevations(offline="yes"),
        lambda: _two_nodes().add_elevations(keep_tiles="yes"),
        lambda: _two_nodes().get_node_elevations(offline="yes"),
        lambda: _two_nodes().get_node_elevations(keep_tiles="yes"),
    ],
)
def test_a_flag_that_is_not_a_bool_raises_a_type_error(call):
    with pytest.raises(TypeError, match="must be a bool, not"):
        call()


@pytest.mark.parametrize(
    "save",
    [
        lambda geograph, path: geograph.save_as_scgraph(
            path / "a.scgraph", save_shapes="yes"
        ),
        lambda geograph, path: geograph.save_as_graphjson(
            path / "a.graphjson", save_shapes="yes"
        ),
        lambda geograph, path: geograph.save_as_geojson(
            path / "a.geojson", save_shapes="yes"
        ),
        lambda geograph, path: geograph.save_as_geojson(
            path / "a.geojson", compact=1
        ),
    ],
)
def test_a_writer_refuses_a_flag_that_is_not_a_bool(geograph, tmp_path, save):
    with pytest.raises(TypeError, match="must be a bool, not"):
        save(geograph, tmp_path)


def test_reduce_refuses_iterations_below_minus_one(graph_class):
    graph = graph_class(_GRAPH)

    with pytest.raises(ValueError, match="-5"):
        graph.create_reduction(-5)


# Both builds give the same message. Two levels need a chain limit. Without a
# limit, the second level would reduce every node that the first level keeps,
# and no search would read the second level.
@pytest.mark.parametrize(
    "settings, message",
    [
        ({"reduction_rule": "contraction"}, "not 'contraction'"),
        ({"level_count": 0}, _LEVEL_COUNT_MESSAGE + "0"),
        ({"level_count": -1}, _LEVEL_COUNT_MESSAGE + "-1"),
        ({"level_count": 17}, _LEVEL_COUNT_MESSAGE + "17"),
        (
            {"level_count": "auto", "max_node_count_of_chain": None},
            "max_node_count_of_chain must be an int when level_count is not 1",
        ),
        (
            {"level_count": "auto", "max_node_count_of_chain": [64, 64]},
            "max_node_count_of_chain cannot be a list or tuple with level_count='auto'",
        ),
        (
            {
                "level_count": "auto",
                "routes_to_the_boundary": ["searched", "stored"],
            },
            "routes_to_the_boundary cannot be a list or tuple with level_count='auto'",
        ),
        (
            {"level_count": "auto", _LIMIT: [0, 256]},
            f"{_LIMIT} cannot be a list or tuple with level_count='auto'",
        ),
        (
            {"max_node_count_of_chain": 0},
            "max_node_count_of_chain must be 1 or more, not 0",
        ),
        (
            {"level_count": 2, "max_node_count_of_chain": None},
            "max_node_count_of_chain must be an int when level_count is not 1",
        ),
        (
            {"level_count": 3, "max_node_count_of_chain": [256, 32]},
            "max_node_count_of_chain has 2 values, and level_count is 3",
        ),
        (
            {"level_count": 3, "max_node_count_of_chain": [None, 32, None]},
            "max_node_count_of_chain for the third level must be an int, not None",
        ),
        (
            {"level_count": 3, "max_node_count_of_chain": [256, 0, 16]},
            "max_node_count_of_chain for the second level must be 1 or more, not 0",
        ),
        (
            {"routes_to_the_boundary": "sometimes"},
            "must be 'auto', 'stored' or 'searched', not 'sometimes'",
        ),
        (
            {"routes_to_the_boundary": ["searched", "stored"]},
            "routes_to_the_boundary has 2 values, and level_count is 1",
        ),
        (
            {
                "level_count": 2,
                "routes_to_the_boundary": ["stored", "sometimes"],
            },
            "routes_to_the_boundary for the second level must be 'auto', 'stored'"
            " or 'searched', not 'sometimes'",
        ),
        ({_LIMIT: -1}, f"{_LIMIT} must be 0 or more, not -1"),
        ({_LIMIT: [0, None]}, "has 2 values, and level_count is 1"),
        (
            {"level_count": 2, _LIMIT: [0, -1]},
            "for the second level must be 0 or more, not -1",
        ),
    ],
)
def test_create_reduction_refuses_a_value_that_a_setting_does_not_accept(
    graph_class, settings, message
):
    graph = graph_class(_GRAPH)

    with pytest.raises(ValueError, match=message):
        graph.create_reduction(**settings)


# A search inside a chain needs weights that are not negative. With the C++
# extension, "searched" refuses the negative weight from node 0 to node 1 when
# create_reduction() builds the reduction.
@needs_the_cpp_extension
def test_searched_routes_refuse_a_negative_weight():
    graph = CppGraph([{1: -1.0}, {0: 2.0, 2: 1.0}, {1: 1.0}])

    with pytest.raises(
        ValueError, match="'searched' needs weights that are not negative"
    ):
        graph.create_reduction(routes_to_the_boundary="searched")


# The pure-Python build always stores the routes to the boundary. So
# "searched" changes nothing there. The caller gets one warning, at the line of
# the call. The negative weight from node 0 to node 1 raises no error, because
# no search runs inside a chain.
def test_the_pure_python_graph_warns_that_searched_routes_change_nothing():
    graph = PyGraph([{1: -1.0}, {0: 2.0, 2: 1.0}, {1: 1.0}])

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        graph.create_reduction(routes_to_the_boundary="searched")

    assert [(item.category, item.filename) for item in caught] == [
        (UserWarning, __file__)
    ]


# SCGRAPH_MAX_THREADS limits the threads of the C++ kernels. A wrong value
# leaves the graph with the reduction that it read before. On a 4-node clique,
# `pass_through` keeps every node while `star_mesh` reduces nodes.
@needs_the_cpp_extension
def test_create_reduction_refuses_scgraph_max_threads_below_one(monkeypatch):
    clique = [{v: 1.0 for v in range(4) if v != u} for u in range(4)]
    graph = CppGraph(clique)
    graph.create_reduction(reduction_rule="pass_through")
    assert list(graph.is_reduced) == [False, False, False, False]
    monkeypatch.setenv("SCGRAPH_MAX_THREADS", "0")

    with pytest.raises(ValueError, match="SCGRAPH_MAX_THREADS"):
        graph.create_reduction(reduction_rule="star_mesh")
    assert list(graph.is_reduced) == [False, False, False, False]


@pytest.mark.parametrize(
    "origin_id, weight", [("a", 1.0), (None, 1.0), (0, "x"), (0, None)]
)
def test_add_edge_refuses_a_value_of_the_wrong_type(
    graph_class, origin_id, weight
):
    graph = graph_class(_GRAPH)

    with pytest.raises(TypeError):
        graph.add_edge(origin_id, 2, weight)


def test_add_edge_takes_a_node_id_from_a_numpy_array(graph_class):
    # A copy: the pure-Python class keeps the rows that it is given
    graph = graph_class([dict(row) for row in _GRAPH])

    graph.add_edge(_NodeId(0), _NodeId(2), 1.0)

    assert graph.dijkstra(0, 2) == {"path": [0, 2], "weight": 1.0}


def test_a_search_takes_a_node_id_from_a_numpy_array(graph_class):
    graph = graph_class(_GRAPH)

    assert graph.dijkstra(_NodeId(0), _NodeId(2)) == graph.dijkstra(0, 2)


def test_add_node_refuses_a_key_that_is_not_an_integer(graph_class):
    graph = graph_class([dict(row) for row in _GRAPH])

    with pytest.raises(TypeError):
        graph.add_node({0.5: 1.0}, symmetric=True)

    # The refusal comes before any change
    assert graph.graph == _GRAPH


def test_add_edge_refuses_a_nan_weight(graph_class):
    graph = graph_class(_GRAPH)

    with pytest.raises(ValueError):
        graph.add_edge(0, 2, weight=float("nan"))


def test_add_node_refuses_a_nan_weight(graph_class):
    graph = graph_class([dict(row) for row in _GRAPH])

    with pytest.raises(ValueError, match="weight must not be NaN"):
        graph.add_node({0: 1.0, 1: float("nan")}, symmetric=True)

    # The refusal comes before any change
    assert graph.graph == _GRAPH


def test_an_edge_added_to_a_node_is_not_an_edge_of_another_node(graph_class):
    graph = graph_class([dict(row) for row in _GRAPH])
    edges_of_each_added_node = {0: 5.0}
    graph.add_node(edges_of_each_added_node)
    graph.add_node(edges_of_each_added_node)

    graph.add_edge(3, 2, weight=1.0)

    assert graph.graph[4] == {0: 5.0}


def test_ch_hierarchy_refuses_settled_limit_above_int32_max(ch_class):
    with pytest.raises(ValueError, match="settled_limit"):
        ch_class(_GRAPH, settled_limit=10**30)


def test_tnr_hierarchy_refuses_num_transit_nodes_above_int32_max(tnr_class):
    with pytest.raises(ValueError, match="num_transit_nodes"):
        tnr_class(_GRAPH, num_transit_nodes=10**30)


def test_hierarchy_options_accept_index_integers(ch_class, tnr_class):
    ch = ch_class(_GRAPH, settled_limit=_NodeId(10))
    tnr = tnr_class(
        _GRAPH, settled_limit=_NodeId(10), num_transit_nodes=_NodeId(2)
    )

    assert ch.get_shortest_path(0, 2)["weight"] == 2.0
    assert tnr.get_shortest_path(0, 2)["weight"] == 2.0


@pytest.mark.parametrize(
    "method, kwargs, error_type, match",
    [
        (
            "create_contraction_hierarchy",
            {"settled_limit": None},
            TypeError,
            "settled_limit",
        ),
        (
            "create_tnr_hierarchy",
            {"num_transit_nodes": None},
            TypeError,
            "num_transit_nodes",
        ),
        (
            "create_contraction_hierarchy",
            {"lazy": 1},
            TypeError,
            "lazy",
        ),
        (
            "create_tnr_hierarchy",
            {"lazy": "yes"},
            TypeError,
            "lazy",
        ),
    ],
)
def test_graph_hierarchy_methods_refuse_wrong_option_types(
    graph_class, method, kwargs, error_type, match
):
    graph = graph_class(_GRAPH)

    with pytest.raises(error_type, match=match):
        getattr(graph, method)(**kwargs)


def test_unknown_algorithm_fn_lists_valid_names(geograph):
    with pytest.raises(ValueError, match="dijkstra"):
        geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            algorithm_fn="no_such_algo",
        )


def test_grid_unknown_algorithm_fn_lists_valid_names():
    grid = GridGraph(x_size=4, y_size=4, blocks=[])

    with pytest.raises(ValueError, match="dijkstra"):
        grid.get_route(
            origin=(1, 1),
            destination=(2, 2),
            algorithm_fn="no_such_algo",
        )


@pytest.mark.parametrize(
    "point, error_type",
    [
        ("Paris", TypeError),
        ((0, 0, 0), ValueError),
        ({"lat": 0, "lon": 0}, ValueError),
        ({"latitude": "0", "longitude": 0}, TypeError),
        ({"latitude": float("nan"), "longitude": 0}, ValueError),
        ({"latitude": 91, "longitude": 0}, ValueError),
    ],
)
def test_get_route_refuses_bad_origin(geograph, point, error_type):
    with pytest.raises(error_type, match="origin"):
        geograph.get_route(
            origin=point,
            destination={"latitude": 0, "longitude": 2},
        )


# GeoJSON writes the longitude first. A latitude of -118.2 comes from this order.
def test_a_pair_with_the_longitude_first_raises_an_error_that_gives_the_order(
    geograph,
):
    with pytest.raises(ValueError, match="order of a pair is"):
        geograph.get_route(origin=(-118.2, 34.05), destination=(0, 2))


def test_distance_matrix_names_the_wrong_point(geograph):
    points = [
        {"latitude": 0, "longitude": 0},
        {"latitude": 0, "longitude": 2},
        {"latitude": 91, "longitude": 0},
    ]

    with pytest.raises(ValueError, match=r"origins\[2\]"):
        geograph.get_weight_matrix(points)


def test_get_route_refuses_a_snap_circuity_of_0(geograph):
    with pytest.raises(ValueError, match="snap_circuity must be above 0"):
        geograph.get_route(
            {"latitude": 0, "longitude": 0},
            {"latitude": 0, "longitude": 2},
            snap_circuity=0,
        )


def test_get_route_accepts_custom_mapping_with_get(geograph):
    class _Point:
        def __init__(self, lat, lon):
            self._data = {"latitude": lat, "longitude": lon}

        def get(self, key):
            return self._data.get(key)

    result = geograph.get_route(origin=_Point(0, 0), destination=_Point(0, 2))
    assert result["length"] == pytest.approx(2.0)


def test_get_pareto_routes_refuses_bad_origin(geograph):
    geograph.create_metric("cost", weight_per_km=2.0)

    with pytest.raises(TypeError, match="origin"):
        geograph.get_pareto_routes(
            origin="Paris",
            destination={"latitude": 0, "longitude": 2},
            metrics=["length", "cost"],
        )


@pytest.mark.parametrize(
    "kwargs, error_type, match",
    [
        ({"weight_per_km": "1"}, TypeError, "weight_per_km"),
        ({"weight_per_km": True}, TypeError, "weight_per_km"),
        ({"weight_per_km": -1.0}, ValueError, "weight_per_km"),
        ({"weighted_sum_of": ["length"]}, TypeError, "weighted_sum_of"),
        (
            {"weight_per_km": 1.0, "weight_at_hub": {"port": ["road"]}},
            TypeError,
            "weight_at_hub",
        ),
    ],
)
def test_create_metric_refuses_wrong_weight_and_mapping_arguments(
    geograph, kwargs, error_type, match
):
    with pytest.raises(error_type, match=match):
        geograph.create_metric("hours", **kwargs)


@pytest.mark.parametrize(
    "kwargs, match",
    [
        ({"max_routes": "3"}, "max_routes"),
        ({"max_routes": True}, "max_routes"),
        ({"max_search_labels": "10"}, "max_search_labels"),
        ({"dominance_tolerance": "0.1"}, "dominance_tolerance"),
        ({"dominance_tolerance": True}, "dominance_tolerance"),
    ],
)
def test_get_pareto_routes_refuses_non_numeric_limits(geograph, kwargs, match):
    geograph.create_metric("cost", weight_per_km=2.0)

    with pytest.raises(TypeError, match=match):
        geograph.get_pareto_routes(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 0, "longitude": 2},
            metrics=["length", "cost"],
            **kwargs,
        )


def test_get_pareto_routes_accepts_index_integer_limits(geograph):
    geograph.create_metric("cost", weight_per_km=2.0)

    paths = geograph.get_pareto_routes(
        origin={"latitude": 0, "longitude": 0},
        destination={"latitude": 0, "longitude": 2},
        metrics=["length", "cost"],
        max_routes=_NodeId(2),
        max_search_labels=_NodeId(100),
    )
    assert len(paths) >= 1


@pytest.mark.parametrize(
    "args, error_type, match",
    [
        (("3", 3, []), TypeError, "x_size"),
        ((True, 3, []), TypeError, "x_size"),
        ((3, "3", []), TypeError, "y_size"),
        ((3, 3, [(5, 5)]), ValueError, "blocks"),
        ((3, 3, [(5,)]), ValueError, r"\(x, y\)"),
    ],
)
def test_gridgraph_refuses_bad_size_or_out_of_bounds_blocks(
    args, error_type, match
):
    with pytest.raises(error_type, match=match):
        GridGraph(*args)


def test_gridgraph_accepts_index_integer_sizes():
    grid = GridGraph(x_size=_NodeId(4), y_size=_NodeId(4), blocks=[])

    assert grid.x_size == 4
    assert grid.y_size == 4


def test_ch_hierarchy_refuses_non_numeric_heuristic_return(ch_class):
    with pytest.raises(TypeError, match="heuristic_fn"):
        ch_class([{}], heuristic_fn=lambda g, n: None)


def test_tnr_hierarchy_refuses_non_numeric_heuristic_return(tnr_class):
    with pytest.raises(TypeError, match="heuristic_fn"):
        tnr_class(_GRAPH, heuristic_fn=lambda g, n: "bad")


def test_ch_hierarchy_accepts_decimal_heuristic_return(ch_class):
    ch = ch_class(_GRAPH, heuristic_fn=lambda g, n: Decimal(1))

    assert ch.get_shortest_path(0, 2)["weight"] == 2.0
