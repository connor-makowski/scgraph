"""Tests of `scgraph.pipelines.validate_network`: a network checked against known routes."""

import importlib
import io
import json

import pytest
import requests

from helpers import (
    great_circle_km,
    write_network_of_points_and_edges,
    write_network_of_two_nodes,
)
from scgraph import GeoGraph, pipelines
from scgraph.pipelines import ValidationResult, validate_network
from scgraph.pipelines.steps.step4_validation_cases import (
    find_validation_cases_of_metadata,
    load_validation_cases,
)

# A pipeline with fixed sources lists its validation cases in `VALIDATION`. A
# case that a pipeline lists by its id must be a row of the files of cases. The
# extract of `osm_extract_ways` is an option of the caller, so this network has
# no known route to check.
NETWORKS_WITH_FIXED_SOURCES = [
    name for name in pipelines.BUILDABLE_NETWORKS if name != "osm_extract_ways"
]


@pytest.mark.parametrize("name", NETWORKS_WITH_FIXED_SOURCES)
def test_every_case_that_a_pipeline_lists_exists(name):
    pipeline = importlib.import_module(f"scgraph.pipelines.{name}")

    assert load_validation_cases(pipeline.VALIDATION)


# A regional pipeline lists its cases by region. `aarhus_to_copenhagen_intermodal`
# is a row of `cases/route_lengths.csv`.
CASES_BY_REGION = {
    "cases": {"europe/denmark": ["aarhus_to_copenhagen_intermodal"]}
}


@pytest.mark.parametrize(
    "regions, case_ids",
    [
        pytest.param(
            ["europe/denmark"],
            ["aarhus_to_copenhagen_intermodal"],
            id="a region that has cases",
        ),
        pytest.param(["europe/spain"], [], id="a region without cases"),
        pytest.param(
            ["europe/denmark", "europe/spain"],
            ["aarhus_to_copenhagen_intermodal"],
            id="two regions, one with cases",
        ),
    ],
)
def test_a_regional_pipeline_gets_the_cases_of_the_regions_asked(
    regions, case_ids
):
    cases = load_validation_cases(CASES_BY_REGION, regions=regions)

    assert [case["id"] for case in cases] == case_ids


def test_a_case_that_is_in_no_file_of_cases_is_refused():
    with pytest.raises(ValueError, match="no_such_case"):
        load_validation_cases({"cases": ["no_such_case"]})


# The tests below use a network of two towns on the equator, one degree of
# longitude apart: 111.19 km on a sphere of radius 6371 km. One road joins them.
WEST_TOWN, EAST_TOWN = (0, 0), (0, 1)
ROAD_KM = great_circle_km(WEST_TOWN, EAST_TOWN)


@pytest.fixture
def two_towns():
    """The geograph of the two towns."""
    return GeoGraph(
        graph=[{1: ROAD_KM}, {0: ROAD_KM}],
        nodes=[list(WEST_TOWN), list(EAST_TOWN)],
    )


def a_case(kind, **fields):
    """A case between the two towns, with the fields of a row of `cases/<kind>.csv`."""
    return {
        "id": "west_town_east_town",
        "kind": kind,
        "origin": WEST_TOWN,
        "destination": EAST_TOWN,
        "tolerance": None,
        "reference_back": None,
        **fields,
    }


def test_a_route_of_the_reference_length_passes(two_towns):
    result = validate_network(
        two_towns, [a_case("route_lengths", reference=ROAD_KM)]
    )

    assert result.is_success


def test_a_route_much_longer_than_its_reference_fails(two_towns):
    # The reference says 50 km and the road is 111 km long
    result = validate_network(
        two_towns, [a_case("route_lengths", reference=50)]
    )

    assert not result.is_success
    assert result.failures[0]["id"] == "west_town_east_town"


def test_a_network_of_several_travel_profiles_is_checked_on_the_edges_of_car(
    tmp_path,
):
    # The street of 1 km is open to car (bit 1) only, and foot is the first
    # travel profile
    street = GeoGraph.load_from_scgraph(
        write_network_of_two_nodes(
            tmp_path / "street.scgraph",
            [{"name": "foot"}, {"name": "car"}],
            [0b10, 0b10],
        )
    )

    result = validate_network(
        street, [a_case("route_lengths", destination=(0, 0.01), reference=1.0)]
    )

    assert result.is_success


def network_with_an_airport(
    tmp_path, access_to_node_1, access_to_node_0, access_of_the_connector
):
    """A road joins the nodes 0 and 1, and a connector joins node 1 to an airport.

    An argument says who may take an edge, with one bit for each travel profile: 0b01 is a
    car only, and 0b11 is a car and a truck. The road has one argument for its direction
    to node 1, and one for its direction to node 0."""
    return GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            tmp_path / "airport.scgraph",
            [{"name": "car"}, {"name": "truck"}],
            [(0, 0), (0, 0.01), (0, 0.02)],
            [
                (0, 1, access_to_node_1),
                (1, 0, access_to_node_0),
                (1, 2, access_of_the_connector),
                (2, 1, access_of_the_connector),
            ],
            lengths=[1.0, 1.0, 1.0, 1.0],
            header={
                "classes": [{"name": "primary", "edge_mode": "road"}],
                "node_modes": [
                    {"name": "road", "node_count": 2},
                    {"name": "airport", "node_count": 1},
                ],
            },
        )
    )


@pytest.mark.parametrize(
    "access_to_node_0",
    [
        pytest.param(0b01, id="closed in both directions"),
        pytest.param(0b11, id="closed in one direction"),
    ],
)
@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            a_case("road_distances", destination=(0, 0.01), reference=1.0),
            id="a road distance",
        ),
        pytest.param(
            a_case(
                "hubs", origin=(0, 0.02), hub_kind="airport", reference="road"
            ),
            id="an airport",
        ),
    ],
)
def test_a_case_of_a_truck_fails_when_the_road_is_closed_to_trucks(
    tmp_path, case, access_to_node_0
):
    network = network_with_an_airport(tmp_path, 0b01, access_to_node_0, 0b11)
    cases = [
        {**case, "id": travel_profile, "travel_profile": travel_profile}
        for travel_profile in ("car", "truck")
    ]

    result = validate_network(network, cases)

    assert [failure["id"] for failure in result.failures] == ["truck"]


@pytest.mark.parametrize("kind", ["crossings", "coverage"])
def test_a_town_fails_for_a_truck_when_the_roads_around_it_are_closed_to_trucks(
    tmp_path, kind
):
    # The town is at longitude 2, and a road joins it to longitude 0. Trucks may drive
    # from longitude 0 to 1 only. So the closest road for a truck is 111 km from the town,
    # and a case accepts 5 km at most.
    network = GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            tmp_path / "town.scgraph",
            [{"name": "car"}, {"name": "truck"}],
            [(0, 0), (0, 1), (0, 2)],
            [(0, 1, 0b11), (1, 0, 0b11), (1, 2, 0b01), (2, 1, 0b01)],
            lengths=[ROAD_KM] * 4,
        )
    )
    town = a_case(kind, origin=(0, 2), destination=(0, 0), reference="road")
    cases = [
        {**town, "id": travel_profile, "travel_profile": travel_profile}
        for travel_profile in ("car", "truck")
    ]

    result = validate_network(network, cases)

    assert [failure["id"] for failure in result.failures] == ["truck"]


def test_every_hub_fails_for_a_truck_when_a_connector_is_closed_to_trucks(
    tmp_path,
):
    network = network_with_an_airport(tmp_path, 0b11, 0b11, 0b01)

    result = validate_network(
        network, [{**EVERY_HUB, "travel_profile": "truck"}]
    )

    assert result.failures[0]["error"].splitlines() == [
        "1 of 1 hubs have no round trip by road to the largest component of "
        "roads around them",
        "- no connector open in both directions: airport at (0.0000, 0.0200)",
    ]


def test_a_road_distance_fails_when_the_road_goes_one_way_only():
    one_way_road = GeoGraph(
        graph=[{1: ROAD_KM}, {}], nodes=[list(WEST_TOWN), list(EAST_TOWN)]
    )

    result = validate_network(
        one_way_road, [a_case("road_distances", reference=ROAD_KM)]
    )

    assert result.failures[0]["error"] == "no road route"


def test_a_crossing_fails_when_one_end_is_far_from_any_road(two_towns):
    # One degree of latitude north of the road: 111 km away, the limit is 5 km
    island = (1, 0.5)

    result = validate_network(
        two_towns, [a_case("crossings", destination=island, reference="ferry")]
    )

    assert "km from a road" in result.failures[0]["error"]


# A passage case gives a box. Here the box lies across the road, half way.
BOX_ACROSS_THE_ROAD = {
    "box_south": -0.1,
    "box_north": 0.1,
    "box_west": 0.4,
    "box_east": 0.6,
    "passage": "the middle of the road",
}


def test_a_passage_case_passes_when_the_route_enters_its_box(two_towns):
    result = validate_network(
        two_towns,
        [a_case("passages", reference="enters", **BOX_ACROSS_THE_ROAD)],
    )

    assert result.is_success


def test_a_passage_case_fails_when_the_route_should_stay_out_of_its_box(
    two_towns,
):
    result = validate_network(
        two_towns,
        [a_case("passages", reference="avoids", **BOX_ACROSS_THE_ROAD)],
    )

    assert not result.is_success


def test_coverage_passes_when_one_city_in_a_hundred_has_no_road(two_towns):
    # 99 cities at the west town, whose main city is the east town, and one city
    # 111 km north of the road
    cities = [a_case("coverage", id=f"city_{n}") for n in range(99)]
    far_city = a_case("coverage", id="far_city", origin=(1, 0))

    assert validate_network(two_towns, cities + [far_city]).is_success


def test_coverage_fails_when_two_cities_in_a_hundred_have_no_road(two_towns):
    cities = [a_case("coverage", id=f"city_{n}") for n in range(98)]
    far_cities = [
        a_case("coverage", id=f"far_city_{n}", origin=(1, 0)) for n in range(2)
    ]

    result = validate_network(two_towns, cities + far_cities)

    assert [failure["id"] for failure in result.failures] == [
        "far_city_0",
        "far_city_1",
    ]


def test_a_pipeline_lists_the_cities_of_a_kind_for_a_travel_profile():
    cities = load_validation_cases({"cases": ["coverage"]})
    cities_of_a_truck = load_validation_cases({"cases": ["coverage:truck"]})

    assert [case["id"] for case in cities_of_a_truck] == [
        f"{city['id']}:truck" for city in cities
    ]
    assert {case["travel_profile"] for case in cities_of_a_truck} == {"truck"}


def test_a_pipeline_cannot_list_a_kind_for_an_unknown_travel_profile():
    with pytest.raises(ValueError, match="one of car, truck, bike, foot"):
        load_validation_cases({"cases": ["coverage:trucks"]})


def test_a_road_distance_is_not_met_by_a_sea_route():
    # The two towns have no road between them. A sea node near each town and a
    # sea link join them. The case searches its route on the road mode only.
    towns_joined_by_sea = GeoGraph(
        graph=[{2: 1.0}, {3: 1.0}, {0: 1.0, 3: ROAD_KM}, {1: 1.0, 2: ROAD_KM}],
        nodes=[list(WEST_TOWN), list(EAST_TOWN), [0.01, 0], [0.01, 1]],
        node_mode_ids=[0, 0, 1, 1],
        node_mode_table=[{"name": "road"}, {"name": "sea"}],
    )

    result = validate_network(
        towns_joined_by_sea, [a_case("road_distances", reference=ROAD_KM)]
    )

    assert result.failures[0]["error"] == "no road route"


def test_a_road_distance_fails_when_the_route_is_much_shorter_than_driving(
    two_towns,
):
    # The reference says 140 km and the road is 111 km long: 21 % shorter, and
    # the limit is 10 %
    result = validate_network(
        two_towns, [a_case("road_distances", reference=140)]
    )

    assert result.failures[0]["error"] == "111 km against 140 km"


def test_a_rail_corridor_fails_when_the_route_is_much_longer_than_published(
    two_towns,
):
    # The published length is 95 km and the route is 111 km long: 17 % longer,
    # and the limit is 10 %
    result = validate_network(
        two_towns, [a_case("rail_corridors", reference=95)]
    )

    assert result.failures[0]["error"] == "111 km against 95 km"


def test_a_sea_distance_fails_when_it_is_far_from_the_published_distance(
    two_towns,
):
    # The published distance is 160 km and the route is 111 km long. The
    # difference is above both limits: 10 % and 30 km.
    result = validate_network(
        two_towns, [a_case("sea_distances", reference=160)]
    )

    assert result.failures[0]["error"] == "111 km against 160 km"


def test_a_river_port_fails_when_no_node_is_near_the_port(two_towns):
    # 0.06 degree of latitude north of the west town: 6.7 km away, and the
    # limit is 5 km
    port = (0.06, 0)

    result = validate_network(two_towns, [a_case("river_ports", origin=port)])

    assert result.failures[0]["error"] == "the closest port node is 6.7 km away"


# The tests of the hub rule use a network of eight nodes:
#
# - A port, with a connector to a road node, to a rail node and to a sea node.
# - A rail terminal, with a connector to the same road node and to the same rail
#   node. A port without its rail connector then still has a route to the
#   railway: by the road, then the terminal.
# - Three airports. The flight from the west airport to the east airport is
#   219 km long. The two flights through the middle airport add up to 312 km.
#
# A link is an edge in each direction, as long as the great circle between its
# two nodes.
HUB_NODES = {
    "port": ("port", (0, 0)),
    "road node": ("road", (0, 0.01)),
    "rail node": ("rail", (0.01, 0)),
    "sea node": ("sea", (0, -0.01)),
    "rail terminal": ("rail_terminal", (0.01, 0.01)),
    "west airport": ("airport", (10, 0)),
    "middle airport": ("airport", (11, 1)),
    "east airport": ("airport", (10, 2)),
}
HUB_LINKS = [
    ("port", "road node"),
    ("port", "rail node"),
    ("port", "sea node"),
    ("rail terminal", "road node"),
    ("rail terminal", "rail node"),
    ("west airport", "middle airport"),
    ("middle airport", "east airport"),
    ("west airport", "east airport"),
]
PORT = a_case(
    "hubs",
    id="port",
    origin=HUB_NODES["port"][1],
    hub_kind="port",
    reference="road rail sea",
)
FLIGHT = a_case(
    "hubs",
    id="flight",
    origin=HUB_NODES["west airport"][1],
    destination=HUB_NODES["east airport"][1],
    hub_kind="airport",
    reference="air",
)


def hub_network(without=None):
    """The geograph of the hubs above, without the link `without`."""
    links = [link for link in HUB_LINKS if link != without]
    names = list(HUB_NODES)
    node_mode_names = sorted({mode for mode, _ in HUB_NODES.values()})
    graph = [{} for _ in names]
    for origin, destination in links:
        u, v = names.index(origin), names.index(destination)
        graph[u][v] = graph[v][u] = great_circle_km(
            HUB_NODES[origin][1], HUB_NODES[destination][1]
        )
    return GeoGraph(
        graph=graph,
        nodes=[list(point) for _, point in HUB_NODES.values()],
        node_mode_ids=[
            node_mode_names.index(mode) for mode, _ in HUB_NODES.values()
        ],
        node_mode_table=[{"name": name} for name in node_mode_names],
    )


def test_a_hub_with_a_connector_to_each_of_its_modes_passes():
    result = validate_network(hub_network(), [PORT, FLIGHT])

    assert result.is_success, result.failures


def test_a_port_fails_when_its_route_to_the_railway_leaves_by_road():
    network = hub_network(without=("port", "rail node"))

    result = validate_network(network, [PORT])

    assert result.failures[0]["error"] == "no connector to the rail network"


def test_an_airport_fails_when_its_flight_makes_a_stop():
    network = hub_network(without=("west airport", "east airport"))

    result = validate_network(network, [FLIGHT])

    assert (
        result.failures[0]["error"]
        == "no direct flight to the airport of the case"
    )


# The network of the tests of the kind `every_hub`. Roads join the nodes 0 to 4 of the
# mainland, and the nodes 5 and 6 of the island. No road joins the two lands.
#
#   west airport (7) -------- flight -------- east airport (8)
#        |                                         |
#        0 ------- 1 ------- 2 ------- 3 --------- 4          mainland
#
#   port (9) ----- 5 ------- 6                                island
MAINLAND_AND_ISLAND_ROADS = [(0, 1), (1, 2), (2, 3), (3, 4), (5, 6)]
WEST_AIRPORT, EAST_AIRPORT, PORT_OF_THE_ISLAND = 7, 8, 9
EVERY_HUB = {"id": "every_hub", "kind": "every_hub"}


def mainland_and_island(closed_roads=()):
    """The geograph of the mainland and of the island. `closed_roads` gives the roads that
    are missing, each in one direction: (2, 1) removes the road from node 2 to node 1,
    and keeps the road from node 1 to node 2."""
    links = [
        *MAINLAND_AND_ISLAND_ROADS,
        (WEST_AIRPORT, 0),
        (EAST_AIRPORT, 4),
        (PORT_OF_THE_ISLAND, 5),
        (WEST_AIRPORT, EAST_AIRPORT),  # a flight
    ]
    graph = [{} for _ in range(10)]
    for origin_id, destination_id in links + [(v, u) for u, v in links]:
        if (origin_id, destination_id) not in closed_roads:
            graph[origin_id][destination_id] = 1.0
    return GeoGraph(
        graph=graph,
        nodes=[[0, n] for n in range(5)]
        + [[5, 0], [5, 1], [0.1, 0], [0.1, 4], [5.1, 0]],
        node_mode_ids=[0] * 7 + [1, 1, 2],
        node_mode_table=[{"name": n} for n in ("road", "airport", "port")],
    )


def test_every_hub_passes_when_a_trip_by_road_can_leave_it_and_come_back():
    result = validate_network(mainland_and_island(), [EVERY_HUB])

    assert result.is_success, result.failures


@pytest.mark.parametrize(
    "closed_roads, reported_component",
    [
        # In the first two cases, a trip from the west airport can come back only from
        # the nodes 0 and 1. A one-way road joins them to the nodes 2, 3 and 4.
        pytest.param(
            [(2, 1)], "2 road node(s), joined", id="no road goes to the airport"
        ),
        pytest.param(
            [(1, 2)], "2 road node(s), joined", id="no road leaves the airport"
        ),
        pytest.param(
            [(0, 1), (1, 0)], "1 road node(s)", id="no road at the airport"
        ),
        pytest.param(
            [(2, 1), (4, 3)],
            "2 road node(s), joined one way to a component of 2",
            id="two components of the same size",
        ),
    ],
)
def test_every_hub_fails_when_an_airport_is_cut_from_the_roads(
    closed_roads, reported_component
):
    # A flight still goes from the west airport to the east airport, which has roads. The
    # rule does not count it, because the trip must go by road.
    network = mainland_and_island(closed_roads=closed_roads)

    result = validate_network(network, [EVERY_HUB])

    lines = result.failures[0]["error"].splitlines()
    assert lines[-1].startswith(f"- component of {reported_component}")
    assert lines[-1].endswith(": airport at (0.1000, 0.0000)")


def test_every_hub_accepts_the_known_fault_of_kansai_and_reports_another_hub():
    # A trip can leave the two hubs by road, and no road goes to them. The airport of Kansai
    # is a row of `accepted_exceptions.csv`, and the port is not.
    kansai, other_port = [34.4273, 135.244], [34.5, 135.3]
    network = GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}, {0: 1.0}, {0: 1.0}],
        nodes=[[34.4, 135.4], [34.4, 135.5], kansai, other_port],
        node_mode_ids=[0, 0, 1, 2],
        node_mode_table=[{"name": n} for n in ("road", "airport", "port")],
    )

    result = validate_network(network, [EVERY_HUB])

    assert result.failures[0]["error"].splitlines() == [
        "1 of 2 hubs have no round trip by road to the largest component of "
        "roads around them, and 1 more in accepted_exceptions.csv",
        "- no connector open in both directions: port at (34.5000, 135.3000)",
    ]


def test_a_case_of_every_hub_refuses_a_field_that_its_rule_does_not_read():
    with pytest.raises(ValueError, match="no field .'hub_kind'"):
        validate_network(
            mainland_and_island(), [{**EVERY_HUB, "hub_kind": "port"}]
        )


def test_a_misspelt_field_of_a_case_gives_a_warning(two_towns):
    case = a_case("road_distances", reference=ROAD_KM, tolerence=0.01)

    with pytest.warns(UserWarning, match="tolerence"):
        validate_network(two_towns, [case])


# The map of the tests of the kind `every_sea_lane`. It has three lands, each a rectangle
# `(south, west, north, east)`:
#
# - an island on the equator, 22 km wide;
# - an islet on the equator, 4 km wide. Its middle is 2 km from water, and a lane may
#   cross land that is less than 3 km from water;
# - the land that the Cape Cod Canal cuts. The canal is a row of
#   `accepted_exceptions.csv`, so a lane may use it.
LANDS = [
    (-0.1, 0.4, 0.1, 0.6),
    (-0.1, 1.48, 0.1, 1.52),
    (41.7, -70.6, 41.81, -70.51),
]
CAPE_COD_CANAL = [(41.73225, -70.6305), (41.78125, -70.481)]
EVERY_SEA_LANE = {"id": "every_sea_lane", "kind": "every_sea_lane"}


@pytest.fixture
def map_of_three_lands(monkeypatch):
    """Replace the download of the three maps of Natural Earth. The map of the land holds
    LANDS, and the maps of the lakes and of the rivers are empty."""

    def get(url, **_):
        polygons = [
            [[[w, s], [e, s], [e, n], [w, n], [w, s]]] for s, w, n, e in LANDS
        ]
        land = {"geometry": {"type": "MultiPolygon", "coordinates": polygons}}
        features = [land] if url.endswith("_land.geojson") else []
        response = requests.Response()
        response.status_code = 200
        response.raw = io.BytesIO(json.dumps({"features": features}).encode())
        return response

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.delenv("SCGRAPH_OFFLINE", raising=False)


def a_sea_lane(start, *points_between, end):
    """The geograph of one lane, as an edge from `start` to `end`. The edge goes through
    `points_between`, its shape points."""
    return GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}],
        nodes=[list(start), list(end)],
        shapes=[
            {1: list(points_between)},
            {0: list(points_between[::-1])},
        ],
    )


def test_every_sea_lane_fails_when_a_lane_crosses_an_island(map_of_three_lands):
    lane = a_sea_lane((0, 0), end=(0, 1))

    result = validate_network(lane, [EVERY_SEA_LANE])

    assert result.failures[0]["error"] == (
        "1 of 1 segments cross land: (0, 0) to (0, 1)"
    )


@pytest.mark.parametrize(
    "lane",
    [
        pytest.param(a_sea_lane((0.12, 0), end=(0.12, 1)), id="beside it"),
        pytest.param(
            a_sea_lane((0, 0), (0.2, 0.3), (0.2, 0.7), end=(0, 1)),
            id="around it by its shape points",
        ),
        pytest.param(a_sea_lane((0, 1), end=(0, 2)), id="across an islet"),
        pytest.param(
            a_sea_lane(CAPE_COD_CANAL[1], end=CAPE_COD_CANAL[0]),
            id="along an accepted canal",
        ),
    ],
)
def test_every_sea_lane_passes_when_no_lane_crosses_an_island(
    map_of_three_lands, lane
):
    result = validate_network(lane, [EVERY_SEA_LANE])

    assert result.is_success, result.failures


def test_a_failed_download_of_a_map_keeps_the_results_of_the_other_cases(
    monkeypatch,
):
    def get(url, **_):
        raise requests.ConnectionError("no network")

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.delenv("SCGRAPH_OFFLINE", raising=False)
    lane = a_sea_lane((0, 0), end=(0, 1))
    # The route between the two towns is not 500 km long, so this case fails too
    wrong_length = a_case("route_lengths", reference=500)

    result = validate_network(lane, [wrong_length, EVERY_SEA_LANE])

    assert [failure["kind"] for failure in result.failures] == [
        "route_lengths",
        "every_sea_lane",
    ]
    assert "no network" in result.failures[1]["error"]


def test_validate_network_without_cases_leaves_out_every_sea_lane_without_shapes(
    two_towns,
):
    two_towns.metadata = {"pipeline": {"name": "eurostat_sea_lanes"}}

    with pytest.warns(UserWarning, match="every_sea_lane is not checked"):
        result = validate_network(two_towns)

    assert "every_sea_lane" not in [case["id"] for case in result.cases]


def test_a_case_accepts_query_point_dicts_and_keeps_cases_on_the_result(
    two_towns,
):
    case = {
        "id": "west_town_east_town",
        "kind": "route_lengths",
        "origin": {"latitude": WEST_TOWN[0], "longitude": WEST_TOWN[1]},
        "destination": {"latitude": EAST_TOWN[0], "longitude": EAST_TOWN[1]},
        "reference": ROAD_KM,
    }

    result = validate_network(two_towns, [case])

    assert isinstance(result, ValidationResult)
    assert result.is_success
    assert result.cases == [case]
    # Caller-provided dicts keep their original coordinate format
    assert isinstance(case["origin"], dict)


def test_validate_network_without_cases_reads_pipeline_from_metadata(
    two_towns,
):
    # A network built by `osm_region_multimodal` for Denmark gets its 3 built-in
    # cases without passing `cases`
    two_towns.metadata = {
        "pipeline": {
            "name": "osm_region_multimodal",
            "regions": ["europe/denmark"],
            "version": 1,
        }
    }

    result = validate_network(two_towns)

    assert [case["id"] for case in result.cases] == [
        "aarhus_to_copenhagen_intermodal",
        "arhus_port",
        "aalborg_airport",
    ]
    assert result.total == 3


def test_validate_network_without_cases_filters_by_derived_selection_in_metadata(
    two_towns,
):
    # A European sea derived file keeps only the sea, passage and river-port
    # cases whose ends lie inside its bbox
    south, west, north, east = 30.0, -10.0, 60.0, 40.0
    two_towns.metadata = {
        "pipeline": {
            "name": "osm_world_multimodal",
            "regions": None,
            "version": 1,
        },
        "selection": {
            "parent_content_sha256": "0" * 64,
            "node_modes": ["sea", "port"],
            "bbox": [south, west, north, east],
        },
    }

    result = validate_network(two_towns)

    all_world_sea_cases = load_validation_cases(
        {"cases": ["sea_distances", "passages", "river_ports"]}
    )
    assert 0 < result.total < len(all_world_sea_cases)
    assert all(
        case["kind"] in ("sea_distances", "passages", "river_ports")
        and south <= case["origin"][0] <= north
        and west <= case["origin"][1] <= east
        and south <= case["destination"][0] <= north
        and west <= case["destination"][1] <= east
        for case in result.cases
    )


def test_a_derived_network_that_a_bbox_cuts_is_not_checked_for_every_hub():
    # The bbox can cut the road between a hub and the rest of the network. The hub would
    # then fail, but the data has no fault.
    metadata = {"pipeline": {"name": "osm_world_multimodal"}}
    selection = {"node_modes": None, "bbox": [30.0, -10.0, 60.0, 40.0]}

    def list_ids(metadata):
        cases = find_validation_cases_of_metadata(metadata)
        return [case["id"] for case in cases]

    assert "every_hub" in list_ids(metadata)
    assert "every_hub" not in list_ids({**metadata, "selection": selection})


def test_validate_network_without_cases_omits_the_cases_of_a_truck_for_a_network_of_cars(
    tmp_path, caplog
):
    street = GeoGraph.load_from_scgraph(
        write_network_of_two_nodes(
            tmp_path / "street.scgraph", [{"name": "car"}], [1, 1]
        )
    )
    street.metadata = {"pipeline": {"name": "osm_world_multimodal"}}

    with (
        caplog.at_level("INFO", logger="scgraph.pipelines"),
        pytest.warns(UserWarning, match="every_sea_lane is not checked"),
    ):
        result = validate_network(street)

    assert {case["travel_profile"] for case in result.cases} == {None}
    assert (
        "left out: the network has no travel profile bike, truck" in caplog.text
    )


def test_validate_network_without_cases_refuses_a_part_from_select():
    network = hub_network()
    network.metadata = {
        "pipeline": {
            "name": "osm_world_multimodal",
            "regions": None,
            "version": 1,
        }
    }
    part = network.select(node_modes=["road"], min_node_count_of_component=0)

    with pytest.raises(ValueError, match="part of a network"):
        validate_network(part)


def test_mutating_result_cases_leaves_later_calls_unchanged(two_towns):
    two_towns.metadata = {
        "pipeline": {
            "name": "osm_region_multimodal",
            "regions": ["europe/denmark"],
            "version": 1,
        }
    }
    first = validate_network(two_towns)
    original_reference = first.cases[0]["reference"]
    first.cases[0]["reference"] = "999999"

    second = validate_network(two_towns)

    assert second.cases[0]["reference"] == original_reference


def test_validate_network_refuses_unknown_kind_and_bad_coordinates(two_towns):
    with pytest.raises(ValueError, match="Unknown validation case kind"):
        validate_network(two_towns, [a_case("no_such_kind", reference=1.0)])
    with pytest.raises(ValueError, match="latitude"):
        validate_network(
            two_towns,
            [a_case("route_lengths", origin=(95, 0), reference=1.0)],
        )
    with pytest.raises(TypeError, match="origin"):
        validate_network(
            two_towns,
            [a_case("route_lengths", origin="12", reference=1.0)],
        )


def test_validate_network_without_cases_refuses_a_geograph_without_a_pipeline(
    two_towns,
):
    with pytest.raises(ValueError, match="no pipeline in its metadata"):
        validate_network(two_towns)


def test_validate_network_without_cases_refuses_unknown_pipeline_names(
    two_towns,
):
    for name in ("atlantis_multimodal", "network_builder"):
        two_towns.metadata = {
            "pipeline": {"name": name, "regions": None, "version": 1}
        }
        with pytest.raises(ValueError, match="not a pipeline of scgraph"):
            validate_network(two_towns)


def test_validate_network_without_cases_refuses_a_region_without_built_in_cases(
    two_towns,
):
    two_towns.metadata = {
        "pipeline": {
            "name": "osm_region_multimodal",
            "regions": ["europe/spain"],
            "version": 1,
        }
    }

    with pytest.raises(ValueError, match="no built-in validation cases"):
        validate_network(two_towns)


def test_validate_built_network_logs_a_warning_when_no_cases_apply(
    two_towns, caplog
):
    from scgraph.pipelines.network_builder import validate_built_network

    with caplog.at_level("WARNING", logger="scgraph.pipelines.network_builder"):
        validate_built_network(
            two_towns, "osm_region_multimodal", regions=["europe/spain"]
        )

    assert "no validation cases" in caplog.text
