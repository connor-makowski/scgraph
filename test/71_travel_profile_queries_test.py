"""A query on a geograph of several travel profiles names one travel profile. It
takes only the edges that this profile may take. Each of its points snaps to a node
with an edge that leaves it and is open to the travel profile."""

import math

import pytest
from helpers import great_circle_km, write_network_of_points_and_edges

from scgraph import GeoGraph

# The access of an edge: bit 0 is car, bit 1 is foot
CAR_AND_FOOT_TABLE = [{"name": "car"}, {"name": "foot"}]
CAR_AND_FOOT, FOOT = 0b11, 0b10

# The corners 0 to 3 of a square of streets: (latitude, longitude)
_CORNERS = [(0.0, 0.0), (0.0, 0.01), (0.01, 0.01), (0.01, 0.0)]
# The street from corner 1 to corner 0 is one way for a car, and two way for a
# person on foot. The three other streets of the square are two way.
_STREETS = [
    (0, 1, FOOT),
    (0, 3, CAR_AND_FOOT),
    (1, 0, CAR_AND_FOOT),
    (1, 2, CAR_AND_FOOT),
    (2, 1, CAR_AND_FOOT),
    (2, 3, CAR_AND_FOOT),
    (3, 0, CAR_AND_FOOT),
    (3, 2, 255),  # no access data: every travel profile may take it
]
# From corner 0 to corner 1, a person on foot takes the one-way street, and a car
# goes around the square.
_STRAIGHT_KM = great_circle_km(_CORNERS[0], _CORNERS[1])
_AROUND_KM = (
    great_circle_km(_CORNERS[0], _CORNERS[3])
    + great_circle_km(_CORNERS[3], _CORNERS[2])
    + great_circle_km(_CORNERS[2], _CORNERS[1])
)


def _point(latitude, longitude):
    return {"latitude": latitude, "longitude": longitude}


_CORNER_0 = _point(*_CORNERS[0])
_CORNER_1 = _point(*_CORNERS[1])


@pytest.fixture
def square(tmp_path):
    """The square of streets, for a car and for a person on foot."""
    return GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            tmp_path / "square.scgraph", CAR_AND_FOOT_TABLE, _CORNERS, _STREETS
        )
    )


@pytest.mark.parametrize(
    "travel_profile, expected_km", [("car", _AROUND_KM), ("foot", _STRAIGHT_KM)]
)
def test_a_route_takes_only_the_edges_that_its_travel_profile_may_take(
    square, travel_profile, expected_km
):
    route = square.get_route(
        _CORNER_0, _CORNER_1, travel_profile=travel_profile
    )

    assert route["length"] == pytest.approx(expected_km)


def test_a_weight_matrix_of_a_travel_profile_holds_the_weights_of_its_routes(
    square,
):
    matrix = square.get_weight_matrix(
        [_CORNER_0], destinations=[_CORNER_1], travel_profile="car"
    )

    # The car goes around the square, as its route does
    assert matrix == [[pytest.approx(_AROUND_KM)]]


def test_the_pareto_routes_of_a_travel_profile_take_only_the_edges_that_it_may_take(
    square,
):
    # One hour for 30 km: the hours of a route grow with its length, so the
    # front holds one route
    square.create_metric("hours", weight_per_km=1 / 30)

    routes = square.get_pareto_routes(
        _CORNER_0, _CORNER_1, ["length", "hours"], travel_profile="car"
    )

    assert [route["length"] for route in routes] == [pytest.approx(_AROUND_KM)]


def test_the_weight_of_a_path_for_a_travel_profile_is_infinite_on_an_edge_closed_to_it(
    square,
):
    walk = square.get_route(
        _CORNER_0, _CORNER_1, travel_profile="foot", output_path=True
    )

    # The walk takes the one-way street against its direction
    assert square.get_path_weight(walk, travel_profile="car") == math.inf


def test_a_route_of_a_travel_profile_takes_an_edge_added_to_graph_object(
    square,
):
    square.remove_reduction()
    square.get_route(_CORNER_0, _CORNER_1, travel_profile="car")
    # An edge that an edit adds is open to every travel profile
    square.graph_object.add_edge(origin_id=0, destination_id=2, weight=0.1)

    route = square.get_route(_CORNER_0, _CORNER_1, travel_profile="car")

    assert route["length"] == pytest.approx(
        0.1 + great_circle_km(_CORNERS[2], _CORNERS[1])
    )


def test_the_settings_of_a_hierarchy_serve_every_travel_profile(square):
    square.remove_reduction()
    square.get_route(_CORNER_0, _CORNER_1, travel_profile="foot")
    contracted_node_ids = []

    def record_node(ch_graph, node_id):
        contracted_node_ids.append(node_id)
        return 0

    square.create_contraction_hierarchy(
        travel_profile="car", heuristic_fn=record_node
    )
    contracted_node_ids.clear()

    route = square.get_route(
        _CORNER_0,
        _CORNER_1,
        travel_profile="foot",
        algorithm_fn="contraction_hierarchy",
    )

    assert route["length"] == pytest.approx(_STRAIGHT_KM)
    # The hierarchy of foot was built with the heuristic of the settings
    assert contracted_node_ids


def test_a_point_snaps_to_a_node_with_an_edge_that_leaves_it_and_is_open_to_the_travel_profile(
    tmp_path,
):
    # A footway runs 222 m north of a road. The origin is 56 m from the start of
    # the footway, and 167 m from the start of the road.
    road_and_footway = GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            tmp_path / "road_and_footway.scgraph",
            CAR_AND_FOOT_TABLE,
            [(0.0, 0.0), (0.0, 0.01), (0.002, 0.0), (0.002, 0.01)],
            [
                (0, 1, CAR_AND_FOOT),
                (1, 0, CAR_AND_FOOT),
                (2, 3, FOOT),
                (3, 2, FOOT),
            ],
        )
    )

    route = road_and_footway.get_route(
        _point(0.0015, 0.0), _point(0.0015, 0.01), travel_profile="car"
    )

    # The first point of the route on the network is the start of the road
    assert route["coordinate_path"][1] == [0.0, 0.0]


def test_get_multi_path_geojson_draws_the_route_of_the_travel_profile(square):
    route = {"geograph": square, "origin": _CORNER_0, "properties": {}}
    route |= {"destination": _CORNER_1, "travel_profile": "car"}

    geojson = GeoGraph.get_multi_path_geojson([route])

    # The car goes around the square, through the corner 2
    line = geojson["features"][0]["geometry"]["coordinates"]
    assert [0.01, 0.01] in line
