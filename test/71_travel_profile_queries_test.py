"""A query on a geograph of several travel profiles names one travel profile, or
takes the default one. It takes only the edges that this profile may take. Each of its
points snaps to a node with an edge that leaves it and is open to the travel profile.
"""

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


def test_a_route_without_travel_profile_is_a_route_by_car(square):
    route = square.get_route(_CORNER_0, _CORNER_1)

    assert route["travel_profile"] == "car"
    assert route["length"] == pytest.approx(_AROUND_KM)


def test_a_route_without_travel_profile_follows_the_default_of_the_user(square):
    square.default_travel_profile = "foot"

    route = square.get_route(_CORNER_0, _CORNER_1)

    assert route["travel_profile"] == "foot"
    assert route["length"] == pytest.approx(_STRAIGHT_KM)


def test_a_part_keeps_the_default_travel_profile_of_the_user(square):
    square.default_travel_profile = "foot"

    part = square.select(min_node_count_of_component=0)

    assert part.default_travel_profile == "foot"


def test_a_weight_matrix_of_a_travel_profile_holds_the_weights_of_its_routes(
    square,
):
    matrix = square.get_weight_matrix(
        [_CORNER_0], [_CORNER_1], travel_profile="car"
    )

    # The car goes around the square, as its route does
    assert matrix == [[pytest.approx(_AROUND_KM)]]


def test_weight_matrices_of_a_travel_profile_use_its_routes_and_weights(
    square_with_hours,
):
    matrices = square_with_hours.get_weight_matrices(
        [_CORNER_0], [_CORNER_1], metric="hours", travel_profile="car"
    )

    # The car goes around the square at 60 km/h and 20 euros per hour
    assert matrices == {
        "length": [[pytest.approx(_AROUND_KM)]],
        "hours": [[pytest.approx(_AROUND_KM / 60)]],
        "euros": [[pytest.approx(_AROUND_KM / 60 * 20)]],
    }


def test_the_pareto_routes_of_a_travel_profile_take_only_the_edges_that_it_may_take(
    square,
):
    # One hour for 30 km: the hours of a route grow with its length, so the
    # front holds one route
    square.create_metric("hours", weight_per_km=1 / 30)

    routes = square.get_pareto_routes(
        _CORNER_0, _CORNER_1, ["length", "hours"], travel_profiles=["car"]
    )

    assert [route["length"] for route in routes] == [pytest.approx(_AROUND_KM)]


def _pareto_routes_by_length_and_hours(square, **options):
    square.create_metric("hours", weight_per_km=1 / 30)
    return square.get_pareto_routes(
        _CORNER_0, _CORNER_1, ["length", "hours"], **options
    )


def test_a_pareto_route_names_its_travel_profile(square):
    routes = _pareto_routes_by_length_and_hours(
        square, travel_profiles=["foot"]
    )

    assert [route["travel_profiles"] for route in routes] == [["foot"]]


def test_the_pareto_routes_of_two_travel_profiles_are_refused(square):
    with pytest.raises(ValueError, match="one travel profile"):
        _pareto_routes_by_length_and_hours(
            square, travel_profiles=["car", "foot"]
        )


@pytest.mark.filterwarnings("ignore:.*pure-Python.*:UserWarning")
def test_the_pareto_routes_of_a_car_take_no_footway_between_two_reduced_nodes(
    tmp_path,
):
    # A street goes through the points 0 to 4, and a footway joins the points 0
    # and 2. With one node in each chain, the points 0 and 2 are two chains.
    points = [(0.0, 0.0), (0.0, 0.01), (0.01, 0.01), (0.01, 0.02), (0.0, 0.02)]
    street = [(i, j, CAR_AND_FOOT) for i in range(5) for j in (i - 1, i + 1)]
    network = GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            tmp_path / "street.scgraph",
            CAR_AND_FOOT_TABLE,
            points,
            sorted(
                [edge for edge in street if 0 <= edge[1] < 5]
                + [(0, 2, FOOT), (2, 0, FOOT)]
            ),
        )
    )
    network.create_metric("hours", weight_per_km=1 / 30)
    network.create_reduction(
        max_node_count_of_chain=1, routes_to_the_boundary="searched"
    )

    routes = network.get_pareto_routes(
        _point(*points[0]),
        _point(*points[4]),
        ["length", "hours"],
        output_path=True,
    )

    assert [route["path"] for route in routes] == [[0, 1, 2, 3, 4]]


def test_prepare_builds_what_the_queries_of_two_travel_profiles_read(
    square, caplog
):
    square.prepare(travel_profiles=["car", "foot"])

    with caplog.at_level("DEBUG", logger="scgraph"):
        square.get_route(_CORNER_0, _CORNER_1, travel_profile="car")
        square.get_route(_CORNER_0, _CORNER_1, travel_profile="foot")

    assert "reduce the graph" not in caplog.text
    assert "build the snapping index" not in caplog.text


def test_the_weight_of_a_route_is_the_weight_for_its_travel_profile(square):
    walk = square.get_route(
        _CORNER_0, _CORNER_1, travel_profile="foot", output_path=True
    )

    assert square.get_path_weight(walk) == pytest.approx(_STRAIGHT_KM)


def test_the_weight_of_a_pareto_route_is_the_weight_for_its_travel_profile(
    square,
):
    (walk,) = _pareto_routes_by_length_and_hours(
        square, travel_profiles=["foot"], output_path=True
    )

    assert square.get_path_weight(walk) == pytest.approx(_STRAIGHT_KM)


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


@pytest.fixture
def road_and_footway(tmp_path):
    """A footway runs 222 m north of a road."""
    return GeoGraph.load_from_scgraph(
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


def test_a_point_snaps_to_a_node_with_an_edge_that_leaves_it_and_is_open_to_the_travel_profile(
    road_and_footway,
):
    # The origin is 56 m from the start of the footway, and 167 m from the start
    # of the road
    route = road_and_footway.get_route(
        _point(0.0015, 0.0), _point(0.0015, 0.01), travel_profile="car"
    )

    # The first point of the route on the network is the start of the road
    assert route["coordinate_path"][1] == (0.0, 0.0)


def test_the_closest_node_is_the_node_where_a_query_by_car_starts(
    road_and_footway,
):
    # The start of the footway, the node 2, is closer to the point
    assert road_and_footway.get_closest_node_id(_point(0.0015, 0.0)) == 0


_CLASSES = [
    {"name": n, "edge_mode": "road"} for n in ("street", "ferry", "null")
]
_HOURS = {
    "weight_per_km": {"road": {"car": 1 / 60, "foot": 1 / 5}, None: 1},
    "class_weight_per_km": {"ferry": 1 / 35, "null": 1},
    "off_graph_weight_per_km": {"car": 1 / 30, "foot": 1 / 4},
}
_WEST_OF_CORNER_0 = _point(0.0, -0.001)
_OFF_GRAPH_KM = great_circle_km((0.0, -0.001), _CORNERS[0])


@pytest.fixture
def square_with_hours(tmp_path):
    """The square of streets, with one class and a metric by travel profile."""
    square = GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            tmp_path / "classes.scgraph",
            CAR_AND_FOOT_TABLE,
            _CORNERS,
            _STREETS,
            header={
                "classes": _CLASSES,
                "node_modes": [{"name": "road", "node_count": 4}],
            },
        )
    )
    square.create_metric("hours", **_HOURS)
    square.create_metric("euros", weighted_sum_of={"hours": 20})
    return square


def _keep(geograph, path):
    return geograph


def _save_and_load(geograph, path):
    geograph.save_as_scgraph(str(path))
    return GeoGraph.load_from_scgraph(str(path))


def _select(geograph, path):
    return geograph.select(min_node_count_of_component=0)


def _join_to_itself(geograph, path):
    return GeoGraph.join([geograph, geograph], connection_points=[_CORNERS[2]])


@pytest.mark.parametrize(
    "change", [_keep, _save_and_load, _select, _join_to_itself]
)
def test_a_route_has_the_hours_and_the_euros_of_its_travel_profile(
    square_with_hours, tmp_path, change
):
    changed = change(square_with_hours, tmp_path / "hours.scgraph")
    route = changed.get_route(
        _WEST_OF_CORNER_0, _CORNER_1, metric="hours", travel_profile="foot"
    )

    hours = _OFF_GRAPH_KM / 4 + _STRAIGHT_KM / 5
    assert route["metric_weights"]["hours"] == pytest.approx(hours)
    assert route["metric_weights"]["euros"] == pytest.approx(20 * hours)
    assert changed.metric_table[1]["definition"] == _HOURS


def test_each_road_leg_and_off_graph_leg_names_its_travel_profile(
    square_with_hours,
):
    route = square_with_hours.get_route(
        _WEST_OF_CORNER_0, _CORNER_1, travel_profile="foot", output_legs=True
    )

    assert [leg["travel_profile"] for leg in route["legs"]] == [
        "foot",
        "foot",
        "foot",
    ]


def test_a_join_at_a_road_needs_no_weight_for_an_edge_without_a_class(
    square_with_hours,
):
    weights = _HOURS | {"weight_per_km": {"road": 1}}
    square_with_hours.create_metric("x", **weights)

    assert "x" in _join_to_itself(square_with_hours, None).metrics


@pytest.mark.parametrize(
    "argument, weights",
    [
        ("weight_per_km", {"road": {"car": 1}}),
        ("class_weight_per_km", {"ferry": {"car": 1}}),
        ("off_graph_weight_per_km", {"car": 1}),
        ("off_graph_weight_per_km", {"car": 1, "foot": None}),
    ],
)
def test_a_metric_without_a_weight_for_a_travel_profile_is_refused(
    square_with_hours, argument, weights
):
    with pytest.raises(ValueError, match=f"profile 'foot' in {argument}"):
        square_with_hours.create_metric("x", **_HOURS | {argument: weights})


def test_a_metric_that_a_sum_by_travel_profile_names_cannot_be_removed(
    square_with_hours,
):
    with pytest.raises(
        ValueError, match=r"Call remove_metric\('euros'\) first"
    ):
        square_with_hours.remove_metric("hours")


def test_a_file_with_a_wrong_definition_of_a_metric_is_refused(tmp_path):
    wrong = {"weight_per_km": {"road": {"car": -1, "foot": 1}}}
    metrics = [
        {"name": "length", "units": "km"},
        {"name": "hours", "definition": wrong},
    ]
    path = write_network_of_points_and_edges(
        tmp_path / "wrong.scgraph",
        CAR_AND_FOOT_TABLE,
        _CORNERS,
        _STREETS,
        header={"classes": _CLASSES, "metrics": metrics},
    )

    with pytest.raises(ValueError, match="definition of the metric 'hours'"):
        GeoGraph.load_from_scgraph(path)


# Release 4.0 writes no `edge_weights` in a definition
@pytest.mark.parametrize("unknown", [{"later": 0.8}, {"edge_weights": {}}])
def test_a_metric_with_an_argument_of_a_later_version_is_left_out(
    tmp_path, unknown
):
    by_travel_profile = {"road": {"car": 1, "foot": 2}}
    hours = {"weight_per_km": by_travel_profile, "off_graph_weight_per_km": 1}
    metrics = [
        {"name": "length", "units": "km"},
        {"name": "hours_at_limit", "definition": hours | unknown},
        {
            "name": "euros",
            "definition": {"weighted_sum_of": {"hours_at_limit": 20}},
        },
        {"name": "hours", "definition": hours},
    ]
    path = write_network_of_points_and_edges(
        tmp_path / "later.scgraph",
        CAR_AND_FOOT_TABLE,
        _CORNERS,
        _STREETS,
        header={"classes": _CLASSES, "metrics": metrics},
    )

    with pytest.warns(UserWarning, match=r"\['hours_at_limit', 'euros'\]"):
        loaded = GeoGraph.load_from_scgraph(path)

    assert list(loaded.metrics) == ["length", "hours"]


def test_get_multi_path_geojson_draws_the_route_of_the_travel_profile(square):
    route = {"geograph": square, "origin": _CORNER_0, "properties": {}}
    route |= {"destination": _CORNER_1, "travel_profile": "car"}

    geojson = GeoGraph.get_multi_path_geojson([route])

    # The car goes around the square, through the corner 2
    line = geojson["features"][0]["geometry"]["coordinates"]
    assert [0.01, 0.01] in line


def test_get_edges_of_a_travel_profile_keeps_only_its_open_edges_and_weights(
    square_with_hours,
):
    edges = square_with_hours.get_edges(travel_profile="car")

    by_pair = {
        (edge["origin_id"], edge["destination_id"]): edge for edge in edges
    }
    # Edge (0, 1) is open to foot only; the other seven edges are open to car
    assert (0, 1) not in by_pair
    assert len(by_pair) == 7
    assert by_pair[(1, 0)]["metric_weights"]["hours"] == pytest.approx(
        _STRAIGHT_KM / 60
    )
    assert by_pair[(1, 0)]["metric_weights"]["euros"] == pytest.approx(
        20 * _STRAIGHT_KM / 60
    )


def test_get_edges_and_get_path_edges_without_travel_profile_keep_shared_metrics_only(
    square_with_hours,
):
    square_with_hours.create_metric("toll", weight_per_km=2)

    edges = square_with_hours.get_edges()
    path_edges = square_with_hours.get_path_edges([0, 1])

    pairs = {(edge["origin_id"], edge["destination_id"]) for edge in edges}
    assert (0, 1) in pairs
    assert set(path_edges[0]["metric_weights"]) == {"toll"}
    assert path_edges[0]["metric_weights"]["toll"] == pytest.approx(
        2 * _STRAIGHT_KM
    )


def test_get_path_edges_of_a_travel_profile_gives_its_weights_and_inf_on_closed_edges(
    square_with_hours,
):
    square_with_hours.create_metric("toll", weight_per_km=2)

    # Path 0 -> 1 -> 2 crosses edge (0, 1), which is closed to car, then (1, 2)
    edges = square_with_hours.get_path_edges([0, 1, 2], travel_profile="car")

    assert len(edges) == 2
    assert math.isinf(edges[0]["metric_weights"]["hours"])
    assert math.isinf(edges[0]["metric_weights"]["euros"])
    assert math.isinf(edges[0]["metric_weights"]["toll"])
    second_km = great_circle_km(_CORNERS[1], _CORNERS[2])
    assert edges[1]["metric_weights"]["hours"] == pytest.approx(second_km / 60)
    assert edges[1]["metric_weights"]["toll"] == pytest.approx(2 * second_km)


def test_get_edges_filters_one_origin_by_travel_profile_before_and_after_edit(
    square,
):
    # Without extra metrics, origin 0 has edge (0, 3) open to car and (0, 1) closed
    before = square.get_edges(origin_id=0, travel_profile="car")
    assert [edge["destination_id"] for edge in before] == [3]

    # Adding edge (0, 1) makes it open to every travel profile
    square.add_edge(0, 1, _STRAIGHT_KM)
    after = square.get_edges(origin_id=0, travel_profile="car")
    assert sorted(edge["destination_id"] for edge in after) == [1, 3]


def test_get_edges_and_get_path_edges_accept_the_only_travel_profile(
    square_with_hours,
):
    foot_only = square_with_hours.select(
        travel_profiles=["foot"], min_node_count_of_component=0
    )

    edges = foot_only.get_edges(travel_profile="foot")
    path_edges = foot_only.get_path_edges([0, 1], travel_profile="foot")

    assert len(edges) == 8
    assert path_edges[0]["metric_weights"]["hours"] == pytest.approx(
        _STRAIGHT_KM / 5
    )


@pytest.mark.parametrize(
    "method, arguments",
    [
        ("get_edges", {"travel_profile": "bike"}),
        ("get_path_edges", {"path": [0, 1], "travel_profile": "bike"}),
    ],
)
def test_get_edges_and_get_path_edges_refuse_an_unknown_travel_profile(
    square, method, arguments
):
    with pytest.raises(ValueError, match="Unknown travel profile 'bike'"):
        getattr(square, method)(**arguments)


@pytest.mark.parametrize(
    "method, arguments",
    [
        ("get_edges", {"travel_profile": "car"}),
        ("get_path_edges", {"path": [0, 1], "travel_profile": "car"}),
    ],
)
def test_get_edges_and_get_path_edges_refuse_a_travel_profile_without_profiles(
    method, arguments
):
    geograph = GeoGraph(graph=[{1: 1.0}, {}], nodes=[[0.0, 0.0], [0.0, 1.0]])

    with pytest.raises(ValueError, match="has no travel profiles"):
        getattr(geograph, method)(**arguments)


# The hours of a person on foot from corner 0 to corner 1, at 5 km/h. A car may not take
# this street in this direction. So a result with these hours is a result for a person on
# foot.
_WALK_HOURS = _STRAIGHT_KM / 5


@pytest.fixture
def square_with_foot_hours(square):
    """The square of streets, with the metric `foot_hours` for a person on foot. The
    default travel profile is `car`: a query that did not read the travel profile of the
    metric would go around the square."""
    square.create_metric(
        "foot_hours", weight_per_km=1 / 5, travel_profile="foot"
    )
    return square


def test_a_route_by_a_metric_for_one_travel_profile_is_a_route_of_this_travel_profile(
    square_with_foot_hours,
):
    route = square_with_foot_hours.get_route(
        _CORNER_0, _CORNER_1, metric="foot_hours"
    )

    # A person on foot takes the one-way street. A car would go around the square
    assert route["travel_profile"] == "foot"
    assert route["length"] == pytest.approx(_STRAIGHT_KM)


@pytest.mark.parametrize(
    "find_hours",
    [
        lambda g: g.get_weight_matrix(
            [_CORNER_0], [_CORNER_1], metric="foot_hours"
        )[0][0],
        lambda g: g.get_weight_matrices(
            [_CORNER_0], [_CORNER_1], metric="foot_hours"
        )["foot_hours"][0][0],
        lambda g: g.get_weight_matrices(
            [_CORNER_0], [_CORNER_1], output_metrics=["foot_hours"]
        )["foot_hours"][0][0],
        lambda g: g.get_pareto_routes(
            _CORNER_0, _CORNER_1, ["length", "foot_hours"]
        )[0]["metric_weights"]["foot_hours"],
        lambda g: g.get_path_weight(
            {"path": [0, 1], "coordinate_path": _CORNERS[:2]},
            metric="foot_hours",
        ),
        lambda g: g.get_graph_object("foot_hours").dijkstra(0, 1)["weight"],
        lambda g: g.create_contraction_hierarchy(metric="foot_hours").search(
            0, 1
        )["weight"],
        lambda g: g.create_tnr_hierarchy(metric="foot_hours").search(0, 1)[
            "weight"
        ],
    ],
    ids=[
        "get_weight_matrix",
        "get_weight_matrices",
        "output_metrics of get_weight_matrices",
        "get_pareto_routes",
        "get_path_weight",
        "get_graph_object",
        "create_contraction_hierarchy",
        "create_tnr_hierarchy",
    ],
)
def test_a_query_takes_the_travel_profile_of_its_metric(
    square_with_foot_hours, find_hours
):
    square_with_foot_hours.remove_reduction()  # the hierarchies keep the node ids

    assert find_hours(square_with_foot_hours) == pytest.approx(_WALK_HOURS)


def test_a_query_without_metric_takes_the_travel_profile_of_the_default_metric(
    square_with_foot_hours,
):
    square_with_foot_hours.default_metric = "foot_hours"

    route = square_with_foot_hours.get_route(_CORNER_0, _CORNER_1)

    assert route["length"] == pytest.approx(_STRAIGHT_KM)


def test_the_closest_node_is_a_node_of_the_travel_profile_of_the_default_metric(
    road_and_footway,
):
    road_and_footway.create_metric(
        "foot_hours", weight_per_km=1 / 5, travel_profile="foot"
    )
    road_and_footway.default_metric = "foot_hours"

    # The start of the footway, which is closer to the point than the road
    assert road_and_footway.get_closest_node_id(_point(0.0015, 0.0)) == 2


def test_a_query_for_another_travel_profile_than_its_metric_is_refused(
    square_with_foot_hours,
):
    with pytest.raises(ValueError, match="'foot_hours' .* 'foot', not .*'car'"):
        square_with_foot_hours.get_route(
            _CORNER_0, _CORNER_1, metric="foot_hours", travel_profile="car"
        )


def test_the_answers_for_a_car_leave_out_a_metric_for_a_person_on_foot(
    square_with_foot_hours,
):
    route = square_with_foot_hours.get_route(_CORNER_0, _CORNER_1)
    matrices = square_with_foot_hours.get_weight_matrices(
        [_CORNER_0], [_CORNER_1]
    )

    assert list(route["metric_weights"]) == ["length"]
    assert list(matrices) == ["length"]


def test_a_sum_takes_the_travel_profile_of_the_metrics_that_it_names(
    square_with_foot_hours,
):
    square_with_foot_hours.create_metric(
        "euros", weighted_sum_of={"foot_hours": 20, "length": 1}
    )

    route = square_with_foot_hours.get_route(
        _CORNER_0, _CORNER_1, metric="euros"
    )

    assert route["metric_weights"]["euros"] == pytest.approx(
        20 * _WALK_HOURS + _STRAIGHT_KM
    )


@pytest.fixture
def square_with_foot_and_car_hours(square_with_foot_hours):
    square_with_foot_hours.create_metric(
        "car_hours", weight_per_km=1 / 60, travel_profile="car"
    )
    return square_with_foot_hours


def test_a_sum_of_metrics_for_two_travel_profiles_is_refused(
    square_with_foot_and_car_hours,
):
    with pytest.raises(ValueError, match=r"'x' would be for \['car', 'foot'\]"):
        square_with_foot_and_car_hours.create_metric(
            "x", weighted_sum_of={"foot_hours": 1, "car_hours": 1}
        )


def test_a_pareto_front_of_metrics_for_two_travel_profiles_is_refused(
    square_with_foot_and_car_hours,
):
    with pytest.raises(ValueError, match="'car_hours' .* 'car', not .*'foot'"):
        square_with_foot_and_car_hours.get_pareto_routes(
            _CORNER_0, _CORNER_1, ["foot_hours", "car_hours"]
        )


def test_prepare_builds_what_a_query_by_each_metric_reads(
    square_with_foot_and_car_hours, caplog
):
    for metric in ("foot_hours", "car_hours"):
        square_with_foot_and_car_hours.create_contraction_hierarchy(
            metric=metric, lazy=True
        )
    square_with_foot_and_car_hours.prepare()

    with caplog.at_level("DEBUG", logger="scgraph"):
        square_with_foot_and_car_hours.get_route(
            _CORNER_0, _CORNER_1, metric="foot_hours"
        )

    # The query would log these steps if `prepare` had not done them
    assert "reduce the graph" not in caplog.text
    assert "build the snapping index" not in caplog.text


@pytest.mark.parametrize("change", [_save_and_load, _select])
def test_a_metric_keeps_its_travel_profile_in_a_file_and_in_a_part(
    square_with_foot_hours, tmp_path, change
):
    changed = change(square_with_foot_hours, tmp_path / "foot.scgraph")

    route = changed.get_route(_CORNER_0, _CORNER_1, metric="foot_hours")

    assert route["metric_weights"]["foot_hours"] == pytest.approx(_WALK_HOURS)


def test_a_part_leaves_out_the_metrics_for_a_travel_profile_that_it_does_not_have(
    square_with_foot_and_car_hours,
):
    part = square_with_foot_and_car_hours.select(
        travel_profiles=["car"], min_node_count_of_component=0
    )

    assert part.metrics == ["length", "car_hours"]


def test_a_metric_of_hours_is_for_the_travel_profile_that_it_names(square):
    square.create_hours_metric(
        "foot_hours", travel_profile="foot", speed_in_km_per_hour=5
    )

    route = square.get_route(_CORNER_0, _CORNER_1, metric="foot_hours")

    assert route["metric_weights"]["foot_hours"] == pytest.approx(_WALK_HOURS)


def test_a_metric_of_hours_without_its_travel_profile_is_refused(square):
    with pytest.raises(ValueError, match=r"one of \['car', 'foot'\]"):
        square.create_hours_metric("hours", speed_in_km_per_hour=5)


def test_a_part_without_roads_leaves_out_a_metric_with_a_weight_for_each_travel_profile(
    tmp_path,
):
    # Every edge is a railway, so the part has no travel profiles. `euros` has one weight
    # for every vehicle. `hours` has one for a car and one for a person on foot, and the
    # part cannot choose between them.
    railways = GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            tmp_path / "railways.scgraph",
            CAR_AND_FOOT_TABLE,
            _CORNERS,
            _STREETS,
            header={"classes": [{"name": "rail_main", "edge_mode": "rail"}]},
        )
    )
    railways.create_metric("euros", weight_per_km=2)
    railways.create_metric(
        "hours",
        weight_per_km={"rail": {"car": 1 / 60, "foot": 1 / 5}},
        off_graph_weight_per_km=1 / 5,
    )

    part = railways.select(min_node_count_of_component=0)

    assert part.metrics == ["length", "euros"]


def test_a_metric_for_an_unknown_travel_profile_is_refused(square):
    with pytest.raises(ValueError, match="Unknown travel profile 'truck'"):
        square.create_metric(
            "truck_hours", weight_per_km=1 / 50, travel_profile="truck"
        )
