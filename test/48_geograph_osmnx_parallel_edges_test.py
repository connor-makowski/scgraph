import pytest
from collections import Counter
from types import SimpleNamespace
from scgraph import GeoGraph


class _OSMnxGraph:
    """A stand-in for the graph that OSMnx returns: osmnx is not a dependency.

    `places` maps the id of a node to its (longitude, latitude), which OSMnx
    names x and y. `edges` lists (origin id, destination id, edge data).
    """

    def __init__(self, places, edges):
        self._places, self._edges = places, edges
        # scgraph reads both `graph.nodes` and `graph.nodes(data=True)`.
        self.nodes = self

    def __iter__(self):
        return iter(self._places)

    def __call__(self, data=False):
        return [
            (node, {"x": x, "y": y}) for node, (x, y) in self._places.items()
        ]

    def edges(self, data=False):
        return self._edges


def _drawn_through(*points):
    """The geometry of an OSMnx edge: an object whose `coords` are the
    (longitude, latitude) points of the edge, its two nodes included."""
    return SimpleNamespace(coords=list(points))


# Two nodes on the equator, 0.01 degree of longitude apart: 1.112 km. OSMnx
# gives the length of an edge in meters, and scgraph stores kilometers. A graph
# of one-way edges from WEST to EAST has no component of two nodes, so the
# tests of such a graph keep every component.
WEST, EAST = 1, 2
PLACES = {WEST: (0.0, 0.0), EAST: (0.01, 0.0)}
# Two edges from WEST to EAST. The straight edge passes the point half way.
# The detour passes a point 0.01 degree north of it, and is longer.
STRAIGHT_EDGE = {
    "length": 1112,
    "geometry": _drawn_through((0.0, 0.0), (0.005, 0.0), (0.01, 0.0)),
}
DETOUR_EDGE = {
    "length": 3000,
    "geometry": _drawn_through((0.0, 0.0), (0.005, 0.01), (0.01, 0.0)),
}


# OSMnx gives no geometry to an edge that is a straight line.
SHORT_EDGE_WITHOUT_GEOMETRY = {"length": 1112}


# OSMnx lists parallel edges in any order. The same edge must be kept
# whether it is listed first or last. A shape is a list of (latitude,
# longitude) points.
@pytest.mark.parametrize(
    "parallel_edges, shapes_kept",
    [
        ([STRAIGHT_EDGE, DETOUR_EDGE], {1: [(0.0, 0.005)]}),
        ([DETOUR_EDGE, STRAIGHT_EDGE], {1: [(0.0, 0.005)]}),
        ([DETOUR_EDGE, SHORT_EDGE_WITHOUT_GEOMETRY], {}),
    ],
    ids=[
        "shortest listed first",
        "shortest listed last",
        "shortest has no geometry",
    ],
)
def test_the_shortest_of_parallel_edges_is_kept_with_its_own_shape(
    parallel_edges, shapes_kept
):
    osmnx_graph = _OSMnxGraph(
        PLACES, [(WEST, EAST, edge) for edge in parallel_edges]
    )

    geograph = GeoGraph.load_from_osmnx_graph(
        osmnx_graph, min_node_count_of_component=0
    )

    assert geograph.graph_object.graph[0] == {1: 1.112}
    assert geograph.intermediate_nodes[0] == shapes_kept


def test_an_edge_drawn_from_node_to_node_without_a_point_between_has_no_shape():
    edge = {
        "length": 1112,
        "geometry": _drawn_through((0.0, 0.0), (0.01, 0.0)),
    }
    osmnx_graph = _OSMnxGraph(PLACES, [(WEST, EAST, edge)])

    geograph = GeoGraph.load_from_osmnx_graph(
        osmnx_graph, min_node_count_of_component=0
    )

    assert geograph.intermediate_nodes[0] == {}


def test_a_geometry_listed_from_destination_to_origin_is_reversed():
    # The edge goes from WEST to EAST. Its geometry starts at EAST.
    edge = {
        "length": 1112,
        "geometry": _drawn_through(
            (0.01, 0.0), (0.007, 0.001), (0.003, 0.002), (0.0, 0.0)
        ),
    }
    osmnx_graph = _OSMnxGraph(PLACES, [(WEST, EAST, edge)])

    geograph = GeoGraph.load_from_osmnx_graph(
        osmnx_graph, min_node_count_of_component=0
    )

    assert geograph.intermediate_nodes[0] == {
        1: [(0.002, 0.003), (0.001, 0.007)]
    }


def test_geometry_points_that_round_onto_the_nodes_are_left_out():
    # Coordinates are rounded to 5 decimals. The second point then falls on
    # WEST, and the last but one point falls on EAST.
    edge = {
        "length": 1112,
        "geometry": _drawn_through(
            (0.0, 0.0),
            (0.000001, 0.0),
            (0.005, 0.0),
            (0.009999, 0.0),
            (0.01, 0.0),
        ),
    }
    osmnx_graph = _OSMnxGraph(PLACES, [(WEST, EAST, edge)])

    geograph = GeoGraph.load_from_osmnx_graph(
        osmnx_graph, min_node_count_of_component=0
    )

    assert geograph.intermediate_nodes[0] == {1: [(0.0, 0.005)]}


def test_an_edge_between_two_nodes_at_the_same_place_keeps_its_shape():
    # The edge leaves the first node, makes a loop and ends at the second
    # node. Its ends do not tell in which direction its geometry is listed.
    two_nodes_at_one_place = {WEST: (0.0, 0.0), EAST: (0.0, 0.0)}
    loop = {
        "length": 1112,
        "geometry": _drawn_through(
            (0.0, 0.0), (0.003, 0.002), (0.007, 0.001), (0.0, 0.0)
        ),
    }
    osmnx_graph = _OSMnxGraph(two_nodes_at_one_place, [(WEST, EAST, loop)])

    geograph = GeoGraph.load_from_osmnx_graph(
        osmnx_graph, min_node_count_of_component=0
    )

    assert geograph.intermediate_nodes[0] == {
        1: [(0.002, 0.003), (0.001, 0.007)]
    }


def test_osmnx_nodes_keep_their_osm_ids_in_hilbert_order():
    # OSMnx lists EAST first. The Hilbert curve visits WEST first.
    east_listed_first = {EAST: PLACES[EAST], WEST: PLACES[WEST]}
    osmnx_graph = _OSMnxGraph(east_listed_first, [(WEST, EAST, STRAIGHT_EDGE)])

    geograph = GeoGraph.load_from_osmnx_graph(
        osmnx_graph, min_node_count_of_component=0
    )

    assert list(geograph.external_node_ids) == [WEST, EAST]
    assert geograph.nodes == [(0.0, 0.0), (0.0, 0.01)]


def test_osmnx_coordinates_rounded_to_7_decimals_or_fewer_are_integers():
    # The default is 5 decimals. A network file then stores each coordinate
    # as an int32, in 1e-7 degree.
    osmnx_graph = _OSMnxGraph(PLACES, [(WEST, EAST, STRAIGHT_EDGE)])

    geograph = GeoGraph.load_from_osmnx_graph(
        osmnx_graph, min_node_count_of_component=0
    )

    assert geograph.coordinate_dtype == "int32"


# A town of three nodes, as OSMnx gives it after `add_edge_travel_times`: an
# edge has its length in meters, its travel time in seconds, and the
# `highway` value of its way.
#
#          NORTH
#         /     \        the avenue: 0.8 km + 0.8 km, 60 s + 60 s
#     WEST ----- EAST    the street: 1.112 km, 200 s
#
# The bypass and the alley also go from WEST to EAST. Both are longer than
# the street, and each has a class of its own. So the load keeps the three
# edges: the street as it is, the bypass and the alley each with one more node
# at its middle. From WEST to EAST, the street is the shortest way and the
# bypass is the fastest.
NORTH = 3
BYPASS = {"length": 3000, "travel_time": 100.0, "highway": "trunk"}
STREET = {"length": 1112, "travel_time": 200.0, "highway": "residential"}
ALLEY = {"length": 2000, "travel_time": 400.0, "highway": "service"}
# The loader rounds a travel time to 3 decimals, as a length: 60 s.
AVENUE_FROM_WEST = {"length": 800, "travel_time": 60.0004, "highway": "primary"}
# OSMnx gives a list to an edge that it made from ways of several values.
AVENUE_TO_EAST = {
    "length": 800,
    "travel_time": 60.0,
    "highway": ["primary", "secondary"],
}
STREET_BACK_WITHOUT_HIGHWAY = {"length": 1112, "travel_time": 200.0}
TOWN = _OSMnxGraph(
    {**PLACES, NORTH: (0.005, 0.005)},
    [
        (WEST, EAST, BYPASS),
        (WEST, EAST, STREET),
        (WEST, EAST, ALLEY),
        (WEST, NORTH, AVENUE_FROM_WEST),
        (NORTH, EAST, AVENUE_TO_EAST),
        (EAST, WEST, STREET_BACK_WITHOUT_HIGHWAY),
    ],
)
# The points of a query from WEST to EAST. Each point is at its node: the
# route has no off-graph leg.
POINT_OF_WEST = {"latitude": 0.0, "longitude": 0.0}
POINT_OF_EAST = {"latitude": 0.0, "longitude": 0.01}


# 1 km of an off-graph leg takes 3600 s / the off-graph speed in km/h.
# Without a speed, it takes 240 s: 15 km/h.
@pytest.mark.parametrize(
    "off_graph_speed_in_km_per_hour, off_graph_seconds_per_km",
    [(None, 240.0), (30, 120.0)],
)
def test_the_travel_times_of_an_osmnx_graph_are_the_metric_travel_time(
    off_graph_speed_in_km_per_hour, off_graph_seconds_per_km
):
    town = GeoGraph.load_from_osmnx_graph(
        TOWN, off_graph_speed_in_km_per_hour=off_graph_speed_in_km_per_hour
    )

    assert town.metric_table == [
        {"name": "length", "units": "km"},
        {
            "name": "travel_time",
            "units": "s",
            "description": "Attribute travel_time of the OSMnx graph.",
            "off_graph_weight_per_km": off_graph_seconds_per_km,
        },
    ]


@pytest.mark.parametrize("length", [-5, float("nan")])
def test_an_osmnx_edge_without_a_valid_length_is_refused(length):
    graph = _OSMnxGraph(PLACES, [(WEST, EAST, {"length": length})])

    with pytest.raises(ValueError, match="edge from 1 to 2"):
        GeoGraph.load_from_osmnx_graph(graph)


def test_a_route_by_travel_time_is_the_fastest_and_has_its_km_as_length():
    town = GeoGraph.load_from_osmnx_graph(TOWN)

    route = town.get_route(POINT_OF_WEST, POINT_OF_EAST, metric="travel_time")

    # The bypass: 3 km in 100 s. The avenue takes 60 s + 60 s.
    assert route["length"] == pytest.approx(3.0)
    assert route["metric_weights"]["travel_time"] == 100.0


def test_an_osmnx_edge_has_the_class_of_its_highway_value():
    town = GeoGraph.load_from_osmnx_graph(TOWN)

    classes_and_modes = Counter(
        (edge["edge_class"], edge["edge_mode"]) for edge in town.get_edges()
    )
    assert classes_and_modes == {
        ("residential", "road"): 1,  # the street
        ("trunk", "road"): 2,  # the bypass, in two halves
        ("service", "road"): 2,  # the alley, in two halves
        ("primary", "road"): 2,  # the avenue: the first value of a list
        (None, None): 1,  # the street back, without highway
    }


# The streets of an OSMnx graph have the node mode `road`, as the roads of a
# released network. So `select`, `snap_to_node_modes` and `GeoGraph.join` can
# name it.
def test_the_streets_of_an_osmnx_graph_have_the_node_mode_road():
    town = GeoGraph.load_from_osmnx_graph(TOWN)

    assert town.node_modes == ["road"]


# The edges of a graph of railway lines have no `highway` value, so the graph
# has no class. `node_mode` gives the name of its node mode.
def test_node_mode_names_the_node_mode_of_an_osmnx_graph_of_railway_lines():
    track = {"length": 1112}
    railway = _OSMnxGraph(PLACES, [(WEST, EAST, track), (EAST, WEST, track)])

    network = GeoGraph.load_from_osmnx_graph(railway, node_mode="rail")

    assert network.node_modes == ["rail"]


# A custom filter of OSMnx may keep a way whose `highway` value is not a road,
# such as a platform. Its class has no edge mode, as in every reader.
def test_an_osmnx_class_that_is_not_a_highway_value_has_no_edge_mode():
    platform = {"length": 1112, "highway": "platform"}
    station = _OSMnxGraph(
        PLACES, [(WEST, EAST, platform), (EAST, WEST, platform)]
    )

    network = GeoGraph.load_from_osmnx_graph(station)

    assert network.class_table == [{"name": "platform", "edge_mode": None}]


def test_an_osmnx_edge_is_cut_and_its_parts_share_its_length_and_travel_time():
    # A street on the equator, both ways, with points at the longitudes 0,
    # 0.01, 0.02, 0.03 and 0.035: 3.892 km. Both edges are walked from WEST,
    # the lower id, and cut at 0.02, where the part reaches 2.224 km. The
    # parts share 3.892 km and 350 s as 2.224 km to 1.668 km: 200 s and 150 s.
    far_east = 4
    points = [(0.0, 0.0), (0.01, 0.0), (0.02, 0.0), (0.03, 0.0), (0.035, 0.0)]
    street = {"length": 3892, "travel_time": 350.0}
    osmnx_graph = _OSMnxGraph(
        {WEST: points[0], far_east: points[-1]},
        [
            (WEST, far_east, street | {"geometry": _drawn_through(*points)}),
            (
                far_east,
                WEST,
                street | {"geometry": _drawn_through(*points[::-1])},
            ),
        ],
    )

    geograph = GeoGraph.load_from_osmnx_graph(osmnx_graph)

    assert sorted(map(tuple, geograph.nodes)) == [
        (0, 0),
        (0, 0.02),
        (0, 0.035),
    ]
    lengths_and_travel_times = Counter(
        (edge["length"], edge["metric_weights"]["travel_time"])
        for edge in geograph.get_edges()
    )
    assert lengths_and_travel_times == {(2.224, 200.0): 2, (1.668, 150.0): 2}


def test_an_osmnx_read_records_the_credit_of_openstreetmap():
    town = GeoGraph.load_from_osmnx_graph(TOWN)

    assert town.metadata["sources"][0]["credit"] == (
        "© OpenStreetMap contributors"
    )


# A search needs weights of zero or more.
def test_an_osmnx_graph_with_a_travel_time_below_zero_is_refused():
    street_with_a_wrong_time = STREET | {"travel_time": -200.0}
    town = _OSMnxGraph(PLACES, [(WEST, EAST, street_with_a_wrong_time)])

    with pytest.raises(ValueError, match="in the metric 'travel_time'"):
        GeoGraph.load_from_osmnx_graph(town, min_node_count_of_component=0)


# With the default metric `travel_time`, a query without `metric` minimises
# the travel time. From WEST to EAST, the fastest edge is the bypass: 3 km in
# 100 s.
@pytest.fixture
def town_by_travel_time():
    town = GeoGraph.load_from_osmnx_graph(
        TOWN, off_graph_speed_in_km_per_hour=30
    )
    town.default_metric = "travel_time"
    return town


def test_a_load_by_travel_time_gives_the_fastest_route_with_its_km_as_length(
    town_by_travel_time,
):
    route = town_by_travel_time.get_route(POINT_OF_WEST, POINT_OF_EAST)

    # The bypass takes 100 s, and the avenue 60 s + 60 s.
    assert route["length"] == pytest.approx(3.0)
    assert route["metric_weights"]["travel_time"] == 100.0


def test_a_file_keeps_the_metrics_and_not_the_default_metric(
    town_by_travel_time, tmp_path
):
    path = str(tmp_path / "town.scgraph")
    with pytest.warns(UserWarning, match="metric='travel_time'"):
        town_by_travel_time.save_as_scgraph(path)

    loaded = GeoGraph.load_from_scgraph(path)

    assert loaded.default_metric == "length"
    route = loaded.get_route(POINT_OF_WEST, POINT_OF_EAST, metric="travel_time")
    assert route["metric_weights"]["travel_time"] == 100.0
