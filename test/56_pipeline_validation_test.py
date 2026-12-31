"""Tests of `scgraph.pipelines.validate_network`: a network checked against known routes."""

import importlib

import pytest

from helpers import great_circle_km, write_network_of_two_nodes
from scgraph import GeoGraph, pipelines
from scgraph.pipelines import ValidationResult, validate_network
from scgraph.pipelines.steps.step4_validation_cases import load_validation_cases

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
