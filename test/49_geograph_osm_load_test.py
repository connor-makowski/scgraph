import logging
import math
import subprocess
import sys

import pytest
import requests
from helpers import build_main_roads, great_circle_km

from scgraph import GeoGraph
from scgraph.pipelines import osm_world_multimodal
from scgraph.sources.osm import reader as osm
from scgraph.pipelines.steps import step1_osm_sources
from scgraph.geometry.hilbert import get_hilbert_order
from scgraph.sources.osm import (
    ALL_ROADS,
    BIKE_AND_FOOT_WAYS,
    FERRIES,
    MAIN_ROADS,
    MOTORWAYS,
    RAILWAY_LINES,
    ROADS_BETWEEN_TOWNS,
)
from scgraph.sources.osm.reader import TurnRestriction, read_turn_restrictions
from scgraph.sources.osm.travel_profiles import read_travel_profile_table
from scgraph.sources.osm.way_filter import build_way_filter
from scgraph.utils import has_cpp

osmium = pytest.importorskip("osmium")

# OSM ids -> (latitude, longitude)
_NODES = {
    1: (0.0, 0.0),
    2: (0.0, 0.01),
    3: (0.0, 0.02),
    4: (0.01, 0.01),
    5: (-0.005, 0.015),  # bridge over way 1, no shared node
    6: (0.005, 0.015),
    7: (0.01, 0.02),
    10: (1.0, 0.0),  # a long way without junctions
    11: (1.005, 0.01),
    12: (1.0, 0.02),
    13: (1.0, 0.03),
    20: (2.0, 0.0),  # way 7 runs through node 99, missing from the file
    21: (2.0, 0.02),
    30: (3.0, 0.0),  # one way, drawn against the traffic
    31: (3.0, 0.01),
    40: (4.0, 0.0),  # roundabout piece, one way without a oneway tag
    41: (4.0, 0.01),
    42: (
        4.0001,
        0.005,
    ),  # a shape point of way 9, 11 m north of its straight line
    50: (5.0, 0.0),  # motorway, one way without a oneway tag
    51: (5.0, 0.01),
    60: (6.0, 0.0),  # ferry route, without a highway tag
    61: (6.0, 0.01),
    70: (7.0, 0.0),  # a trunk road through node 72, and a shorter primary road
    71: (7.0, 0.01),
    72: (7.005, 0.005),
}
_WAYS = [
    (1, [1, 2, 3], {"highway": "primary"}),
    (2, [2, 4], {"highway": "primary"}),
    (3, [5, 6], {"highway": "primary", "bridge": "yes"}),
    (4, [3, 7], {"highway": "residential"}),
    (5, [4, 7], {"highway": "primary", "oneway": "yes"}),
    (6, [10, 11, 12, 13], {"highway": "trunk"}),
    (7, [20, 99, 21], {"highway": "primary"}),
    (8, [30, 31], {"highway": "primary", "oneway": "-1"}),
    (9, [40, 42, 41], {"highway": "primary", "junction": "roundabout"}),
    (10, [50, 51], {"highway": "motorway"}),
    (11, [60, 61], {"route": "ferry"}),
    (12, [70, 72, 71], {"highway": "trunk"}),
    (13, [70, 71], {"highway": "primary"}),
]


def _write_osm(path, nodes=_NODES, ways=_WAYS):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6">']
    for ref, (lat, lon) in nodes.items():
        lines.append(f'<node id="{ref}" version="1" lat="{lat}" lon="{lon}"/>')
    for ref, refs, tags in ways:
        lines.append(f'<way id="{ref}" version="1">')
        lines += [f'<nd ref="{r}"/>' for r in refs]
        lines += [f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()]
        lines.append("</way>")
    lines.append("</osm>")
    path.write_text("\n".join(lines))


def _km(a, b):
    return great_circle_km(_NODES[a], _NODES[b])


def _edges(geo):
    """Edges as {(osm id, osm id): length}, through the node coordinates."""

    def key(c):
        return (round(c[0], 7), round(c[1], 7))  # OSM stores 1e-7 degrees

    osm_id = {key(c): ref for ref, c in _NODES.items()}
    return {
        (osm_id[key(geo.nodes[u])], osm_id[key(geo.nodes[v])]): w
        for u, row in enumerate(geo.graph_object.graph)
        for v, w in row.items()
    }


def _select_main_roads(tags):
    """Keep the main roads, both ways and without a class."""
    return 0 if tags.get("highway") in MAIN_ROADS else None


@pytest.fixture(scope="module")
def osm_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("osm") / "small.osm"
    _write_osm(path)
    return str(path)


@pytest.fixture(scope="module")
def whole_network(osm_file):
    """The network of every part of the small file, not only of its largest
    connected part."""
    return GeoGraph.load_from_osm(osm_file, min_node_count_of_component=0)


@pytest.fixture(scope="module")
def edges(whole_network):
    return _edges(whole_network)


def test_load_from_osm_joins_ways_only_at_shared_nodes(edges):
    # Ways 1 and 2 share node 2; the bridge (5-6) crosses way 1 without a shared node
    assert {(1, 2), (2, 3), (2, 4), (5, 6)} <= set(edges)
    assert {edge for edge in edges if 5 in edge} == {(5, 6), (6, 5)}


def test_load_from_osm_keeps_every_road_of_the_travel_profile_by_default(edges):
    # The residential way 4 (3-7) goes both ways, and the one-way primary way 5
    # (4-7) reaches node 7
    assert {edge for edge in edges if 7 in edge} == {(3, 7), (7, 3), (4, 7)}


def test_load_from_osm_does_not_join_across_a_missing_node(edges):
    # Way 7 runs 20 -> 99 -> 21, node 99 is missing from the file
    assert not any(20 in edge or 21 in edge for edge in edges)


def test_an_edge_has_the_length_of_its_drawing(edges):
    # The edge from node 10 to node 12 passes node 11, which lies north of
    # the straight line between them.
    assert edges[(10, 12)] == pytest.approx(_km(10, 11) + _km(11, 12))


def test_a_route_passes_each_shape_point_of_its_ways(whole_network):
    # Node 42 is 11 m away from the straight line between the nodes 40 and 41.
    route = whole_network.get_route(
        origin={"latitude": 4.0, "longitude": 0.0},
        destination={"latitude": 4.0, "longitude": 0.01},
    )

    assert (4.0001, 0.005) in route["coordinate_path"]


def test_a_long_way_is_cut_at_the_first_point_2_km_from_its_start(edges):
    # Way 6 runs 10, 11, 12, 13. Along the way, node 11 is 1.2 km from node
    # 10 and node 12 is 2.5 km from it: the way is cut at node 12.
    assert {edge for edge in edges if 12 in edge} == {
        (10, 12),
        (12, 10),
        (12, 13),
        (13, 12),
    }


def test_a_way_is_not_cut_by_length_with_an_infinite_max_km_between_nodes(
    osm_file,
):
    # Way 6 runs 10, 11, 12, 13 and meets no other way: one edge in each
    # direction joins its two ends.
    network = GeoGraph.load_from_osm(
        osm_file, max_km_between_nodes=math.inf, min_node_count_of_component=0
    )

    edges = _edges(network)
    assert {edge for edge in edges if 10 in edge or 13 in edge} == {
        (10, 13),
        (13, 10),
    }


def test_default_select_follows_one_way_streets_in_their_legal_direction(edges):
    # Way 5 (4-7) has oneway=yes. Way 8 (30-31) has oneway=-1: traffic runs
    # against its drawing. Way 9 (40-41) is a piece of a roundabout and way
    # 10 (50-51) is a motorway: both are one way without a oneway tag.
    ends_of_one_way_streets = {4, 7, 30, 31, 40, 41, 50, 51}

    assert {edge for edge in edges if set(edge) <= ends_of_one_way_streets} == {
        (4, 7),
        (31, 30),
        (40, 41),
        (50, 51),
    }


def test_way_filter_fn_decides_which_ways_are_kept_and_in_which_directions(
    osm_file,
):
    # For a way, `way_filter_fn` returns 0 for both directions, or None to leave
    # the way out.
    def select_primary_roads_as_two_way(tags):
        return 0 if tags.get("highway") == "primary" else None

    network = GeoGraph.load_from_osm(
        osm_file,
        way_filter_fn=select_primary_roads_as_two_way,
        min_node_count_of_component=0,
    )

    edges = _edges(network)
    # Way 8 joins nodes 30 and 31. It is a primary road with oneway=-1.
    assert {edge for edge in edges if 30 in edge} == {(30, 31), (31, 30)}
    # Way 10, from node 50 to node 51, is the only motorway of the file.
    assert not any(50 in edge or 51 in edge for edge in edges)


def test_an_edge_has_the_class_that_the_default_select_gives_to_its_way(
    whole_network,
):
    osm_id = list(whole_network.external_node_ids)
    classes = {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): (
            edge["edge_class"]
        )
        for edge in whole_network.get_edges()
    }

    # The class of a road is its `highway` value. Way 6 is a trunk road, cut
    # at node 12. Way 10 is the motorway, and way 4 the residential street.
    # Every other edge is a primary road, but one road: between nodes 70 and
    # 71, the primary road is the shortest, and the trunk road is kept too.
    # The trunk road gets one more node at its middle, with the id -1, so that
    # one edge at most joins two nodes.
    trunk_road = [(10, 12), (12, 10), (12, 13), (13, 12)]
    second_road_between_70_and_71 = [(70, -1), (-1, 70), (-1, 71), (71, -1)]
    assert classes == {
        **dict.fromkeys(classes, "primary"),
        **dict.fromkeys(trunk_road + second_road_between_70_and_71, "trunk"),
        (50, 51): "motorway",
        (3, 7): "residential",
        (7, 3): "residential",
    }


def test_class_weight_per_km_may_name_a_class_that_the_loaded_roads_do_not_have(
    osm_file,
):
    network = GeoGraph.load_from_osm(osm_file)
    # Minutes for 1 km. `class_weight_per_km` may name any class that the
    # geograph lists: these roads have no motorway.
    network.create_metric(
        "minutes",
        weight_per_km={"road": 2.0},
        off_graph_weight_per_km=4.0,
        class_weight_per_km={"motorway": 0.5},
    )

    # From the point of node 1 to the point of node 4, without an off-graph leg
    route = network.get_route(
        dict(zip(("latitude", "longitude"), _NODES[1])),
        dict(zip(("latitude", "longitude"), _NODES[4])),
        metric="minutes",
    )

    # The route goes through node 2.
    assert route["metric_weights"]["minutes"] == pytest.approx(
        2.0 * (_km(1, 2) + _km(2, 4))
    )


def test_a_way_filter_fn_that_gives_no_class_gives_a_network_without_classes(
    osm_file,
):
    def select_primary_roads(tags):
        return 0 if tags.get("highway") == "primary" else None

    network = GeoGraph.load_from_osm(
        osm_file, way_filter_fn=select_primary_roads
    )

    assert network.classes == []


# `way_filter_fn` serves the ways that the classes of scgraph cannot name, so
# it may give a class of its own. A class that is not a `highway` value, a
# ferry or a railway line has no edge mode.
def test_a_way_filter_fn_may_give_a_class_that_scgraph_does_not_know(
    osm_file,
):
    def select_primary_roads_as_canals(tags):
        return (0, "canal") if tags.get("highway") == "primary" else None

    network = GeoGraph.load_from_osm(
        osm_file, way_filter_fn=select_primary_roads_as_canals
    )

    assert network.class_table == [{"name": "canal", "edge_mode": None}]


# The read meets the class `street` first, in way 1, then `avenue`, in way 6.
def test_the_classes_of_a_way_filter_fn_are_in_alphabetical_order(osm_file):
    def select_primary_as_street_and_trunk_as_avenue(tags):
        classes = {"primary": "street", "trunk": "avenue"}
        highway = tags.get("highway")
        return (0, classes[highway]) if highway in classes else None

    network = GeoGraph.load_from_osm(
        osm_file,
        way_filter_fn=select_primary_as_street_and_trunk_as_avenue,
        min_node_count_of_component=0,
    )

    assert network.classes == ["avenue", "street"]
    assert {
        edge["edge_class"]
        for edge in network.get_edges()
        if network.nodes[edge["origin_id"]] == (0.0, 0.0)
    } == {"street"}


def test_a_way_filter_fn_that_gives_a_class_to_some_ways_only_is_refused(
    osm_file,
):
    def select_roads_with_a_class_for_trunk_roads(tags):
        return (0, "trunk") if tags.get("highway") == "trunk" else 0

    with pytest.raises(ValueError, match="class"):
        GeoGraph.load_from_osm(
            osm_file, way_filter_fn=select_roads_with_a_class_for_trunk_roads
        )


def test_way_filter_tag_keys_name_the_keys_of_the_ways_that_reach_way_filter_fn(
    osm_file,
):
    def select_primary_roads_and_ferries(tags):
        is_kept = (
            tags.get("highway") == "primary" or tags.get("route") == "ferry"
        )
        return 0 if is_kept else None

    network = GeoGraph.load_from_osm(
        osm_file,
        way_filter_fn=select_primary_roads_and_ferries,
        way_filter_tag_keys=("highway", "route"),
        min_node_count_of_component=0,
    )

    # Way 1 (1-2-3) has the key highway only. The ferry way 11 (60-61) has
    # the key route only: the default way_filter_tag_keys would leave it out.
    edges = _edges(network)
    assert (1, 2) in edges
    assert (60, 61) in edges


def test_classes_keep_the_roads_of_these_highway_values_with_the_value_as_their_class(
    osm_file,
):
    network = GeoGraph.load_from_osm(
        osm_file,
        classes=["motorway", "residential"],
        min_node_count_of_component=0,
    )

    osm_id = list(network.external_node_ids)
    classes = {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): (
            edge["edge_class"]
        )
        for edge in network.get_edges()
    }
    # Way 10 (50-51) is the motorway of the file, one way without a oneway
    # tag. Way 4 (3-7) is its residential street, in both directions:
    # `scgraph.network_model.edge_classes.CLASS_TABLE` has no class of this name. Every other way
    # has another `highway` value, or none.
    assert classes == {
        (50, 51): "motorway",
        (3, 7): "residential",
        (7, 3): "residential",
    }


# A lazy load checks the names of `classes` at the call, and reads no file. A load
# of `FERRIES` alone is refused, so the last case joins it to roads. Some lists
# serve another travel profile than the default car: the warning of that case has
# its own test.
@pytest.mark.filterwarnings("ignore:The classes .* are closed by default")
@pytest.mark.parametrize(
    "named_list",
    [
        MOTORWAYS,
        MAIN_ROADS,
        ROADS_BETWEEN_TOWNS,
        ALL_ROADS,
        BIKE_AND_FOOT_WAYS,
        RAILWAY_LINES,
        MAIN_ROADS + FERRIES,
    ],
)
def test_each_named_list_of_classes_is_accepted_as_classes(
    osm_file, named_list
):
    GeoGraph.load_from_osm(osm_file, classes=named_list, lazy=True)


# An iterator can be read once only.
@pytest.mark.parametrize("classes", [["rail_main"], iter(["rail_main"])])
def test_classes_of_railway_lines_keep_these_lines_in_both_directions(
    tmp_path, classes
):
    # A main line from node 1 to node 2, and a branch line from node 2 to node 3
    railway_file = tmp_path / "railway_lines.osm"
    _write_osm(
        railway_file,
        {1: (0.0, 0.0), 2: (0.0, 0.01), 3: (0.0, 0.02)},
        [
            (1, [1, 2], {"railway": "rail", "usage": "main"}),
            (2, [2, 3], {"railway": "rail", "usage": "branch"}),
        ],
    )

    network = GeoGraph.load_from_osm(railway_file, classes=classes)

    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): (
            edge["edge_class"],
            edge["edge_mode"],
        )
        for edge in network.get_edges()
    } == {(1, 2): ("rail_main", "rail"), (2, 1): ("rail_main", "rail")}


# The default load keeps every road and the ferries. So it gives the same network
# as a call that names the two classes of the file.
@pytest.mark.parametrize("classes", [None, ["primary", "ferry"]])
def test_a_vehicle_ferry_joins_the_two_roads_at_its_ends(tmp_path, classes):
    # A road on each bank, from node 1 to node 2 and from node 3 to node 4, and
    # a ferry of 2.2 km between nodes 2 and 3
    crossing_file = tmp_path / "ferry_crossing.osm"
    _write_osm(
        crossing_file,
        {1: (0.0, 0.0), 2: (0.0, 0.01), 3: (0.0, 0.03), 4: (0.0, 0.04)},
        [
            (1, [1, 2], {"highway": "primary"}),
            (2, [2, 3], {"route": "ferry"}),
            (3, [3, 4], {"highway": "primary"}),
        ],
    )

    network = GeoGraph.load_from_osm(crossing_file, classes=classes)

    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): (
            edge["edge_class"]
        )
        for edge in network.get_edges()
    } == {
        **dict.fromkeys([(1, 2), (2, 1), (3, 4), (4, 3)], "primary"),
        **dict.fromkeys([(2, 3), (3, 2)], "ferry"),
    }


def test_the_edge_of_a_ferry_is_as_long_as_its_drawing_between_two_road_nodes(
    tmp_path,
):
    # A road on each bank, from node 1 to node 2 and from node 5 to node 6. The
    # ferry runs from node 3 to node 4, each 1.1 km from its road. All the
    # nodes are on one line.
    crossing_file = tmp_path / "ferry_off_the_roads.osm"
    _write_osm(
        crossing_file,
        {
            1: (0.0, 0.0),
            2: (0.0, 0.01),
            3: (0.0, 0.02),
            4: (0.0, 0.03),
            5: (0.0, 0.04),
            6: (0.0, 0.05),
        },
        [
            (1, [1, 2], {"highway": "primary"}),
            (2, [3, 4], {"route": "ferry"}),
            (3, [5, 6], {"highway": "primary"}),
        ],
    )

    network = GeoGraph.load_from_osm(crossing_file)

    osm_id = list(network.external_node_ids)
    ferry_km = {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): edge[
            "length"
        ]
        for edge in network.get_edges(edge_class="ferry")
    }
    # The ferry joins nodes 2 and 5. Its drawing goes 2, 3, 4, 5 on one line, so
    # it is as long as the straight line from node 2 to node 5. A search that
    # trusts straight lines, such as A*, then stays exact.
    from_2_to_5 = pytest.approx(great_circle_km((0.0, 0.01), (0.0, 0.04)))
    assert ferry_km == {(2, 5): from_2_to_5, (5, 2): from_2_to_5}


def _edges_of_streets(tmp_path, street_tags, **load_arguments):
    """Load a row of streets on the equator, and return the edges as pairs of OSM
    ids. Street 1 goes from node 1 to node 2, street 2 from node 2 to node 3, and
    so on. `street_tags` gives the tags of each street."""
    street_file = tmp_path / "streets.osm"
    _write_osm(
        street_file,
        {node: (0.0, 0.01 * node) for node in range(1, len(street_tags) + 2)},
        [
            (street, [street, street + 1], tags)
            for street, tags in enumerate(street_tags, start=1)
        ],
    )
    network = GeoGraph.load_from_osm(
        street_file, min_node_count_of_component=0, **load_arguments
    )
    osm_id = list(network.external_node_ids)
    return {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]])
        for edge in network.get_edges()
    }


def test_a_person_on_foot_goes_both_ways_on_a_one_way_street(tmp_path):
    one_way_street = {"highway": "primary", "oneway": "yes"}
    edges = _edges_of_streets(
        tmp_path, [one_way_street], travel_profiles=["foot"]
    )
    assert edges == {(1, 2), (2, 1)}


def test_one_load_gives_each_edge_the_travel_profiles_that_may_take_it(
    tmp_path,
):
    street_file = tmp_path / "one_way_street.osm"
    _write_osm(
        street_file,
        {1: (0.0, 0.0), 2: (0.0, 0.01)},
        [(1, [1, 2], {"highway": "residential", "oneway": "yes"})],
    )

    network = GeoGraph.load_from_osm(
        street_file,
        travel_profiles=["foot", "car"],
        min_node_count_of_component=0,
    )

    # The rows follow the order of TRAVEL_PROFILE_TABLE: car, then foot
    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): edge[
            "travel_profiles"
        ]
        for edge in network.get_edges()
    } == {(1, 2): ["car", "foot"], (2, 1): ["foot"]}


# A loop of residential streets 1-2-3, and a spur from 3 to 4 that is one way for
# a car. The spur is a dead end for a car, so only foot keeps it.
def test_a_travel_profile_loses_a_way_outside_its_largest_component(tmp_path):
    street_file = tmp_path / "loop_and_spur.osm"
    _write_osm(
        street_file,
        {1: (0.0, 0.0), 2: (0.0, 0.01), 3: (0.01, 0.005), 4: (0.02, 0.005)},
        [
            (1, [1, 2, 3, 1], {"highway": "residential"}),
            (2, [3, 4], {"highway": "residential", "oneway": "yes"}),
        ],
    )

    network = GeoGraph.load_from_osm(
        street_file, travel_profiles=["car", "foot"]
    )

    osm_id = list(network.external_node_ids)
    travel_profiles_of_spur = {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): edge[
            "travel_profiles"
        ]
        for edge in network.get_edges()
        if 4 in (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]])
    }
    assert travel_profiles_of_spur == {(3, 4): ["foot"], (4, 3): ["foot"]}


# A loop of motorways for a car, and a loop of footways for foot, with no node in
# common. The largest component of each travel profile stays.
def test_the_largest_components_of_two_travel_profiles_stay_apart(tmp_path):
    loops_file = tmp_path / "two_loops.osm"
    _write_osm(
        loops_file,
        {
            **{node: (0.0, 0.01 * node) for node in (1, 2)},
            3: (0.01, 0.015),
            **{node: (0.1, 0.01 * node) for node in (4, 5)},
            6: (0.11, 0.05),
        },
        [
            (1, [1, 2, 3, 1], {"highway": "motorway"}),
            (2, [4, 5, 6, 4], {"highway": "footway"}),
        ],
    )

    network = GeoGraph.load_from_osm(
        loops_file,
        classes=["motorway", "footway"],
        travel_profiles=["car", "foot"],
    )

    assert {
        (edge["edge_class"], tuple(edge["travel_profiles"]))
        for edge in network.get_edges()
    } == {("motorway", ("car",)), ("footway", ("foot",))}


# Streets 1 and 2 are residential streets, open to car and foot. Street 3 is a
# footway, open to foot only.
def test_the_network_of_one_travel_profile_is_the_network_that_its_own_load_gives(
    tmp_path,
):
    street_file = tmp_path / "streets.osm"
    _write_osm(
        street_file,
        {node: (0.0, 0.01 * node) for node in range(1, 5)},
        [
            (1, [1, 2], {"highway": "residential"}),
            (2, [2, 3], {"highway": "residential"}),
            (3, [3, 4], {"highway": "footway"}),
        ],
    )

    def edges(network):
        osm_id = list(network.external_node_ids)
        return sorted(
            (
                osm_id[edge["origin_id"]],
                osm_id[edge["destination_id"]],
                edge["length"],
                edge["edge_class"],
            )
            for edge in network.get_edges()
        )

    both = GeoGraph.load_from_osm(street_file, travel_profiles=["car", "foot"])
    car = GeoGraph.load_from_osm(street_file, travel_profiles=["car"])

    # As the load, the selection keeps the largest component
    car_of_both = both.select(
        travel_profiles=["car"], min_node_count_of_component=None
    )
    assert edges(car_of_both) == edges(car)


def test_a_person_on_foot_follows_a_one_way_footway_for_persons_on_foot(
    tmp_path,
):
    one_way_footway = {"highway": "footway", "oneway:foot": "yes"}
    edges = _edges_of_streets(
        tmp_path, [one_way_footway], travel_profiles=["foot"]
    )
    assert edges == {(1, 2)}


# Two tags open a one-way street to bikes in both directions: `oneway:bicycle=no`,
# and the deprecated `cycleway=opposite...` that older data still holds.
@pytest.mark.parametrize(
    "two_way_tag_for_bikes",
    [{"oneway:bicycle": "no"}, {"cycleway": "opposite_lane"}],
)
def test_a_bike_goes_both_ways_where_a_one_way_street_is_open_to_bikes(
    tmp_path, two_way_tag_for_bikes
):
    one_way_street_open_to_bikes = {
        "highway": "primary",
        "oneway": "yes",
        **two_way_tag_for_bikes,
    }
    edges = _edges_of_streets(
        tmp_path, [one_way_street_open_to_bikes], travel_profiles=["bike"]
    )
    assert edges == {(1, 2), (2, 1)}


# Each travel profile has an access tag key of its own. Street 2 is open to every
# profile, so that the load keeps a way.
@pytest.mark.parametrize(
    "travel_profile, closing_tag",
    [
        ("car", {"motorcar": "no"}),
        ("truck", {"hgv": "no"}),
        ("bike", {"bicycle": "no"}),
        ("foot", {"foot": "no"}),
    ],
)
def test_a_way_closed_to_the_travel_profile_is_left_out(
    tmp_path, travel_profile, closing_tag
):
    closed_street = {"highway": "primary", **closing_tag}
    open_street = {"highway": "primary"}
    edges = _edges_of_streets(
        tmp_path, [closed_street, open_street], travel_profiles=[travel_profile]
    )
    assert edges == {(2, 3), (3, 2)}


# A path runs beside the first road, and the traffic of `tag_key` must take it. A read
# without one of the classes of such a path keeps the road in place of its path.
@pytest.mark.parametrize(
    "travel_profile, tag_key, classes, open_roads",
    [
        ("bike", "bicycle", ["cycleway", "path", "footway"], {(2, 3), (3, 2)}),
        ("foot", "foot", ["cycleway", "path", "footway"], {(2, 3), (3, 2)}),
        ("bike", "bicycle", ["cycleway"], {(1, 2), (2, 1), (2, 3), (3, 2)}),
        ("foot", "foot", ["footway"], {(1, 2), (2, 1), (2, 3), (3, 2)}),
    ],
)
def test_a_road_beside_a_path_is_closed_only_with_every_class_of_such_a_path(
    tmp_path, travel_profile, tag_key, classes, open_roads
):
    road_beside_a_path = {"highway": "primary", tag_key: "use_sidepath"}
    edges = _edges_of_streets(
        tmp_path,
        [road_beside_a_path, {"highway": "primary"}],
        travel_profiles=[travel_profile],
        classes=["primary", *classes],
    )
    assert edges == open_roads


def test_the_most_specific_access_tag_key_decides(tmp_path):
    # `foot` is more specific than `access`: the street is open to a person on foot
    private_street_open_to_persons_on_foot = {
        "highway": "residential",
        "access": "private",
        "foot": "yes",
    }
    edges = _edges_of_streets(
        tmp_path,
        [private_street_open_to_persons_on_foot],
        travel_profiles=["foot"],
    )
    assert edges == {(1, 2), (2, 1)}


# `access` names every traffic. So `access=yes` does not open a footway to a
# car, which takes no footway by default. `motorcar=yes` names cars, and opens it.
def test_a_general_access_tag_does_not_open_a_class_closed_by_default(tmp_path):
    footway_open_to_every_traffic = {"highway": "footway", "access": "yes"}
    footway_open_to_cars = {"highway": "footway", "motorcar": "yes"}
    edges = _edges_of_streets(
        tmp_path, [footway_open_to_every_traffic, footway_open_to_cars]
    )
    assert edges == {(2, 3), (3, 2)}


# A reversible way is open in one direction in the morning and in the other one in the
# evening. A route has no time of day, so the network of a car leaves this way out.
# An alternating way has one lane for the two directions, such as a bridge with traffic
# lights. The cars of each direction pass in turn, so a car takes it in both directions.
# In the test, this street goes from node 1 to node 2. An open street follows it, from
# node 2 to node 3.
@pytest.mark.parametrize(
    "oneway, edges_of_the_changing_street",
    [("reversible", set()), ("alternating", {(1, 2), (2, 1)})],
)
def test_a_car_takes_an_alternating_way_and_no_reversible_way(
    tmp_path, oneway, edges_of_the_changing_street
):
    changing_street = {"highway": "primary", "oneway": oneway}
    open_street = {"highway": "primary"}
    edges = _edges_of_streets(tmp_path, [changing_street, open_street])
    assert edges == edges_of_the_changing_street | {(2, 3), (3, 2)}


# A bike takes neither class without an access tag
@pytest.mark.parametrize("class_name", ["footway", "trunk"])
def test_a_bike_takes_a_way_closed_by_default_only_where_a_tag_opens_it(
    tmp_path, class_name
):
    way_open_to_bikes = {"highway": class_name, "bicycle": "yes"}
    way = {"highway": class_name}
    edges = _edges_of_streets(
        tmp_path, [way_open_to_bikes, way], travel_profiles=["bike"]
    )
    assert edges == {(1, 2), (2, 1)}


def test_a_person_on_foot_without_classes_keeps_a_footway(tmp_path):
    # A car takes no footway without an access tag
    edges = _edges_of_streets(
        tmp_path, [{"highway": "footway"}], travel_profiles=["foot"]
    )
    assert edges == {(1, 2), (2, 1)}


# 3.8 m and 4,0 m are lower than 4.2 m. 13 feet and 9 inches are 13 * 0.3048 +
# 9 * 0.0254 = 4.19 m. The file writes the inch mark `"` as `&quot;`.
@pytest.mark.parametrize(
    "max_height", ["3.8", "3.8 m", "4,0", "13'9&quot;", "13' 9&quot;"]
)
def test_a_way_lower_than_the_vehicle_is_left_out(tmp_path, max_height):
    low_bridge = {"highway": "primary", "maxheight": max_height}
    open_street = {"highway": "primary"}
    edges = _edges_of_streets(
        tmp_path,
        [low_bridge, open_street],
        travel_profile_rules={"car": {"vehicle": {"height_in_meters": 4.2}}},
    )
    assert edges == {(2, 3), (3, 2)}


# 13 feet and 9 inches are 4.19 m: higher than 4 m. A way as high as the vehicle
# stays open. `default` is not a height.
@pytest.mark.parametrize("max_height", ["13'9&quot;", "4", "default"])
def test_a_way_as_high_as_the_vehicle_or_higher_is_kept(tmp_path, max_height):
    bridge = {"highway": "primary", "maxheight": max_height}
    edges = _edges_of_streets(
        tmp_path,
        [bridge],
        travel_profile_rules={"car": {"vehicle": {"height_in_meters": 4.0}}},
    )
    assert edges == {(1, 2), (2, 1)}


# Each limit is lower than 19 t: 20 short tons are 20 * 0.90718474 = 18.1 t, and
# 41,000 pounds are 41000 * 0.00045359237 = 18.6 t. `maxweight:hgv` holds for a
# truck.
@pytest.mark.parametrize(
    "weight_tag",
    [
        {"maxweight": "18"},
        {"maxweight": "18 t"},
        {"maxweight": "20 st"},
        {"maxweight": "41000 lbs"},
        {"maxweight:hgv": "18"},
    ],
)
def test_a_way_too_weak_for_the_truck_is_left_out(tmp_path, weight_tag):
    weak_bridge = {"highway": "primary", **weight_tag}
    open_street = {"highway": "primary"}
    edges = _edges_of_streets(
        tmp_path,
        [weak_bridge, open_street],
        travel_profiles=["truck"],
        travel_profile_rules={"truck": {"vehicle": {"weight_in_tonnes": 19}}},
    )
    assert edges == {(2, 3), (3, 2)}


# Each limit is not lower than 19 t: 45,000 pounds are 45000 * 0.00045359237 =
# 20.4 t, written with a comma that separates the thousands.
@pytest.mark.parametrize(
    "weight_tag", [{"maxweight": "19"}, {"maxweight": "45,000 lbs"}]
)
def test_a_way_as_strong_as_the_truck_stays_open(tmp_path, weight_tag):
    strong_bridge = {"highway": "primary", **weight_tag}
    edges = _edges_of_streets(
        tmp_path,
        [strong_bridge],
        travel_profiles=["truck"],
        travel_profile_rules={"truck": {"vehicle": {"weight_in_tonnes": 19}}},
    )
    assert edges == {(1, 2), (2, 1)}


def test_a_way_narrower_than_the_truck_is_left_out(tmp_path):
    narrow_street = {"highway": "primary", "maxwidth": "2.3"}
    open_street = {"highway": "primary"}
    edges = _edges_of_streets(
        tmp_path,
        [narrow_street, open_street],
        travel_profiles=["truck"],
        travel_profile_rules={"truck": {"vehicle": {"width_in_meters": 2.5}}},
    )
    assert edges == {(2, 3), (3, 2)}


def _load_with_speed_limits(tmp_path, ways, **load_arguments):
    """Load the roads `ways` and their speed limits. A way is `(id, ids of its nodes,
    tags)`, and `_NODES` gives the place of each node."""
    osm_file = tmp_path / "ways.osm"
    _write_osm(osm_file, ways=ways)
    return GeoGraph.load_from_osm(
        osm_file,
        load_speed_limits=True,
        min_node_count_of_component=0,
        **load_arguments,
    )


def _speed_limit_of_each_edge(network):
    """`{(OSM id of the origin, OSM id of the destination): speed limit in km/h}`."""
    osm_id = list(network.external_node_ids)
    return {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): (
            edge["speed_limit_in_km_per_hour"]
        )
        for edge in network.get_edges()
    }


@pytest.mark.parametrize(
    "tags, limit_forward, limit_backward",
    [
        ({"maxspeed": "50"}, 50, 50),
        ({"maxspeed": "30 mph"}, 48.28, 48.28),
        ({"maxspeed": "50", "maxspeed:backward": "30"}, 50, 30),
        ({"maxspeed": "100", "maxspeed:forward": "none"}, None, 100),
        ({"maxspeed": "FR:urban"}, None, None),
        # A wrong tag. A network file holds limits up to 655.35 km/h only
        ({"maxspeed": "700"}, None, None),
        ({"maxspeed": "9" * 400}, None, None),
    ],
)
def test_an_edge_has_the_speed_limit_of_its_road_in_its_direction(
    tmp_path, tags, limit_forward, limit_backward
):
    road = _load_with_speed_limits(
        tmp_path, [(1, [1, 2], {"highway": "primary", **tags})]
    )

    assert _speed_limit_of_each_edge(road) == {
        (1, 2): limit_forward,
        (2, 1): limit_backward,
    }


# The limit of 160 km/h is for the trains. The second case is a railway line inside a
# street: its way has the tags of both, and nothing tells whose limit it is.
@pytest.mark.parametrize("tags_of_the_street", [{}, {"highway": "service"}])
def test_a_railway_line_has_no_speed_limit(tmp_path, tags_of_the_street):
    railway = _load_with_speed_limits(
        tmp_path,
        [
            (
                1,
                [1, 2],
                {"railway": "rail", "maxspeed": "160", **tags_of_the_street},
            )
        ],
        classes=RAILWAY_LINES,
    )

    assert _speed_limit_of_each_edge(railway) == {(1, 2): None, (2, 1): None}


# A trunk road and a shorter primary road join the nodes 70 and 71. The graph has one edge
# at most from a node to another. So the read cuts the longer road in two halves, at a new
# node with the id -1.
#
# The nodes of the trunk road are written from 70 to 71, and `oneway=-1` says that the
# traffic goes the other way, from 71 to 70. So its limit is `maxspeed:backward`: 90.
def test_the_two_halves_of_a_split_road_have_the_limit_of_its_direction(
    tmp_path,
):
    tags_of_the_trunk_road = {
        "highway": "trunk",
        "maxspeed": "110",
        "maxspeed:backward": "90",
    }
    network = _load_with_speed_limits(
        tmp_path,
        [
            (12, [70, 72, 71], {**tags_of_the_trunk_road, "oneway": "-1"}),
            (13, [70, 71], {"highway": "primary", "maxspeed": "30"}),
        ],
    )

    limits_of_the_trunk_road = {(71, -1): 90, (-1, 70): 90}
    limits_of_the_primary_road = {(70, 71): 30, (71, 70): 30}
    assert (
        _speed_limit_of_each_edge(network)
        == limits_of_the_trunk_road | limits_of_the_primary_road
    )


# Two primary roads join the nodes 70 and 71. Without the speed limits, the read keeps only
# the shorter one. But the longer one, through node 72, has a limit of 110 km/h in place of
# 30. A car can be faster on it, so a metric of hours needs both.
def test_the_longer_of_two_roads_of_one_class_stays_when_its_limit_differs(
    tmp_path,
):
    network = _load_with_speed_limits(
        tmp_path,
        [
            (12, [70, 72, 71], {"highway": "primary", "maxspeed": "110"}),
            (13, [70, 71], {"highway": "primary", "maxspeed": "30"}),
        ],
    )

    assert set(_speed_limit_of_each_edge(network).values()) == {30, 110}


@pytest.fixture
def road_ferry_road(tmp_path):
    """The line 1 - 2 - 3 - 7: a road with a limit of 50 km/h, a ferry with the tag
    `maxspeed=30`, and a road with a limit of 90 km/h."""
    return _load_with_speed_limits(
        tmp_path,
        [
            (1, [1, 2], {"highway": "primary", "maxspeed": "50"}),
            (2, [2, 3], {"route": "ferry", "maxspeed": "30"}),
            (3, [3, 7], {"highway": "primary", "maxspeed": "90"}),
        ],
    )


LIMITS_OF_THE_ROADS = {(1, 2): 50, (2, 1): 50, (3, 7): 90, (7, 3): 90}
LIMITS_OF_ROAD_FERRY_ROAD = LIMITS_OF_THE_ROADS | {(2, 3): None, (3, 2): None}


# The tag `maxspeed` of a ferry is for the ship, not for the vehicles on board
def test_a_ferry_has_no_speed_limit(road_ferry_road):
    assert (
        _speed_limit_of_each_edge(road_ferry_road) == LIMITS_OF_ROAD_FERRY_ROAD
    )


def test_a_saved_network_keeps_its_speed_limits(road_ferry_road, tmp_path):
    road_ferry_road.save_as_scgraph(tmp_path / "road.scgraph")

    loaded = GeoGraph.load_from_scgraph(tmp_path / "road.scgraph")

    assert loaded.has_speed_limits
    assert _speed_limit_of_each_edge(loaded) == LIMITS_OF_ROAD_FERRY_ROAD


def test_an_edge_joined_from_a_network_without_speed_limits_has_none(
    road_ferry_road,
):
    street = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[8, 0], [8, 0.01]])

    with pytest.warns(UserWarning, match="The join adds no connector"):
        joined = GeoGraph.join([road_ferry_road, street])

    speed_limits = [
        edge["speed_limit_in_km_per_hour"] for edge in joined.get_edges()
    ]
    assert sorted(speed_limits, key=str) == [50, 50, 90, 90] + [None] * 4


def test_an_added_edge_has_no_speed_limit_and_the_others_keep_theirs(
    road_ferry_road,
):
    osm_id = list(road_ferry_road.external_node_ids)

    road_ferry_road.add_edge(osm_id.index(1), osm_id.index(3), 2.5)

    expected_limits = LIMITS_OF_ROAD_FERRY_ROAD | {(1, 3): None}
    assert _speed_limit_of_each_edge(road_ferry_road) == expected_limits


def test_the_removal_of_a_node_keeps_the_speed_limits_of_the_other_edges(
    road_ferry_road,
):
    removed_id = list(road_ferry_road.external_node_ids)[-1]

    road_ferry_road.remove_node()

    assert _speed_limit_of_each_edge(road_ferry_road) == {
        edge: limit
        for edge, limit in LIMITS_OF_ROAD_FERRY_ROAD.items()
        if removed_id not in edge
    }


# Two ways go from node 1 to node 2: a direct road with a limit of 30 km/h, and a longer way
# through node 4 with a limit of 110 km/h. The tests also need two edges with no known speed
# limit: the road from node 2 to node 3, and the ferry from node 3 to node 4.
ROADS_WITH_AND_WITHOUT_LIMIT = [
    (1, [1, 2], {"highway": "primary", "maxspeed": "30"}),
    (2, [1, 4], {"highway": "primary", "maxspeed": "110"}),
    (3, [4, 2], {"highway": "primary", "maxspeed": "110"}),
    (4, [2, 3], {"highway": "secondary"}),
    (5, [3, 4], {"route": "ferry"}),
]


@pytest.fixture
def roads(tmp_path):
    return _load_with_speed_limits(tmp_path, ROADS_WITH_AND_WITHOUT_LIMIT)


def _speed_of_each_edge(network):
    """`{(OSM id of the origin, OSM id of the destination): speed in km/h}`. The speed is
    the length of the edge divided by its weight in the metric `hours`. A closed edge has
    an infinite weight, so its speed is 0."""
    osm_id = list(network.external_node_ids)
    return {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): (
            edge["length"] / edge["metric_weights"]["hours"]
        )
        for edge in network.get_edges()
    }


def test_a_road_has_a_share_of_its_speed_limit_or_the_speed_of_the_roads(roads):
    roads.create_hours_metric(
        "hours", speed_in_km_per_hour=40, share_of_speed_limit=0.8
    )

    speeds = _speed_of_each_edge(roads)
    assert speeds[1, 2] == pytest.approx(0.8 * 30)
    assert speeds[1, 4] == pytest.approx(0.8 * 110)
    assert speeds[2, 3] == pytest.approx(40)  # no known speed limit


def test_the_highest_speed_of_a_vehicle_holds_on_every_road_and_not_on_a_ferry(
    roads,
):
    roads.create_hours_metric(
        "hours",
        speed_in_km_per_hour=90,
        share_of_speed_limit=0.8,
        max_vehicle_speed_in_km_per_hour=70,
    )

    speeds = _speed_of_each_edge(roads)
    assert speeds[1, 4] == pytest.approx(70)  # and not 0.8 * 110 = 88
    assert speeds[2, 3] == pytest.approx(70)  # no known speed limit: and not 90
    assert speeds[3, 4] == pytest.approx(90)  # the ferry carries the vehicle


def test_a_metric_without_a_share_ignores_the_speed_limits(roads):
    roads.create_hours_metric(
        "hours", speed_in_km_per_hour=90, max_vehicle_speed_in_km_per_hour=70
    )

    # This road has a limit of 30 km/h
    assert _speed_of_each_edge(roads)[1, 2] == pytest.approx(70)


def test_the_fastest_route_takes_the_longer_road_with_the_higher_limit(roads):
    roads.create_hours_metric(
        "hours", speed_in_km_per_hour=40, share_of_speed_limit=0.8
    )

    route = roads.get_route(_NODES[1], _NODES[2], metric="hours")

    assert route["length"] == pytest.approx(_km(1, 4) + _km(4, 2))


def test_the_legs_of_a_route_give_their_length_with_a_known_speed_limit(roads):
    # The ferry is closed, so the route goes from node 1 to node 3 through nodes 4 and 2.
    # The roads 1-4 and 4-2 have a known speed limit, and the road 2-3 has none
    roads.create_hours_metric(
        "hours",
        speed_in_km_per_hour=40,
        class_speed_in_km_per_hour={"ferry": None},
        share_of_speed_limit=0.8,
    )

    route = roads.get_route(
        _NODES[1],
        _NODES[3],
        metric="hours",
        output_legs=True,
        output_length_units="m",
    )

    # The call asks for metres
    assert sum(
        leg["length_with_known_speed_limit"] for leg in route["legs"]
    ) == pytest.approx(1000 * (_km(1, 4) + _km(4, 2)))
    assert route["length"] == pytest.approx(
        1000 * (_km(1, 4) + _km(4, 2) + _km(2, 3))
    )


def test_a_road_with_a_speed_limit_stays_closed_when_its_class_is_closed(roads):
    roads.create_hours_metric(
        "hours",
        speed_in_km_per_hour=40,
        class_speed_in_km_per_hour={"primary": None},
        share_of_speed_limit=0.8,
    )

    assert _speed_of_each_edge(roads)[1, 4] == 0


# The speed between a point and its node is that of the roads, 90, or the one of the call, 80
@pytest.mark.parametrize(
    "off_graph_speed", [{}, {"off_graph_speed_in_km_per_hour": 80}]
)
def test_the_highest_speed_of_a_vehicle_holds_between_a_point_and_its_node(
    roads, off_graph_speed
):
    roads.create_hours_metric(
        "hours",
        speed_in_km_per_hour=90,
        max_vehicle_speed_in_km_per_hour=70,
        **off_graph_speed,
    )

    hours_per_km = roads.metric_table[1]["off_graph_weight_per_km"]
    assert hours_per_km == pytest.approx(1 / 70)


@pytest.mark.parametrize(
    "argument, value, name_in_message",
    [
        ("speed_in_km_per_hour", 0, "speed_in_km_per_hour"),
        (
            "speed_in_km_per_hour",
            {"road": -50},
            r"speed_in_km_per_hour\['road'\]",
        ),
        (
            "class_speed_in_km_per_hour",
            {"primary": 0},
            r"class_speed_in_km_per_hour\['primary'\]",
        ),
        ("off_graph_speed_in_km_per_hour", 0, "off_graph_speed_in_km_per_hour"),
        (
            "max_vehicle_speed_in_km_per_hour",
            0,
            "max_vehicle_speed_in_km_per_hour",
        ),
        ("share_of_speed_limit", 80, "share_of_speed_limit"),
    ],
)
def test_a_speed_or_a_share_that_breaks_its_rule_is_refused(
    roads, argument, value, name_in_message
):
    speeds = {
        "speed_in_km_per_hour": 50,
        "off_graph_speed_in_km_per_hour": 20,
        argument: value,
    }

    with pytest.raises(ValueError, match=f"^{name_in_message} must be .* 0"):
        roads.create_hours_metric("hours", **speeds)


@pytest.mark.parametrize("speed_in_km_per_hour", [{None: 50}, {"road": None}])
def test_speeds_without_a_speed_on_the_roads_need_an_off_graph_speed(
    roads, speed_in_km_per_hour
):
    with pytest.raises(
        ValueError, match="'road': give off_graph_speed_in_km_per_hour"
    ):
        roads.create_hours_metric(
            "hours", speed_in_km_per_hour=speed_in_km_per_hour
        )


def test_a_wrong_edge_mode_in_the_speeds_is_refused_and_keeps_the_metric(roads):
    roads.create_hours_metric("hours", speed_in_km_per_hour=40)

    with pytest.raises(
        ValueError, match="^speed_in_km_per_hour has the key 'rod'"
    ):
        roads.create_hours_metric(
            "hours", speed_in_km_per_hour={"road": 50, "rod": 50}
        )

    assert _speed_of_each_edge(roads)[1, 2] == pytest.approx(40)


# `speed_in_km_per_hour` has no speed for the roads. With `lazy=True`, scgraph reads the
# classes of the edges at the first query, and finds the error only then. The message must
# still name `speed_in_km_per_hour`, and not `weight_per_km`, the argument of
# `create_metric`
def test_an_error_found_at_the_query_names_the_argument_of_the_speeds(roads):
    roads.create_hours_metric(
        "hours",
        speed_in_km_per_hour={None: 30},
        off_graph_speed_in_km_per_hour=40,
        lazy=True,
    )

    with pytest.raises(
        ValueError, match="^speed_in_km_per_hour gives no speed for"
    ):
        roads.get_route(_NODES[1], _NODES[3], metric="hours")


# An edge of infinite length is closed. The road 1-2 has a known speed limit, and the road
# 2-3 has no known speed limit: scgraph computes their hours in two different ways
@pytest.mark.parametrize("closed_edge", [(1, 2), (2, 3)])
def test_a_closed_road_stays_closed_in_the_hours_at_the_speed_limits(
    roads, closed_edge
):
    osm_id = list(roads.external_node_ids)
    origin_id, destination_id = map(osm_id.index, closed_edge)
    roads.add_edge(origin_id, destination_id, math.inf, edge_class="primary")

    roads.create_hours_metric(
        "hours", speed_in_km_per_hour=40, share_of_speed_limit=0.8
    )

    hours = {
        edge["metric_weights"]["hours"]
        for edge in roads.get_edges()
        if edge["origin_id"] == origin_id
        and edge["destination_id"] == destination_id
    }
    assert hours == {math.inf}


def test_a_share_of_the_speed_limit_needs_a_network_with_speed_limits():
    street = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[8, 0], [8, 0.01]])

    with pytest.raises(ValueError, match="needs a network with speed limits"):
        street.create_hours_metric(
            "hours", speed_in_km_per_hour=40, share_of_speed_limit=0.8
        )


def test_a_ferry_closed_to_motor_vehicles_carries_a_person_on_foot(tmp_path):
    # A road on each bank, from node 1 to node 2 and from node 3 to node 4, and
    # a ferry for persons on foot between nodes 2 and 3
    crossing_file = tmp_path / "ferry_for_persons_on_foot.osm"
    _write_osm(
        crossing_file,
        {1: (0.0, 0.0), 2: (0.0, 0.01), 3: (0.0, 0.03), 4: (0.0, 0.04)},
        [
            (1, [1, 2], {"highway": "primary"}),
            (
                2,
                [2, 3],
                {"route": "ferry", "motor_vehicle": "no", "foot": "yes"},
            ),
            (3, [3, 4], {"highway": "primary"}),
        ],
    )

    network = GeoGraph.load_from_osm(crossing_file, travel_profiles=["foot"])

    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]])
        for edge in network.get_edges(edge_class="ferry")
    } == {(2, 3), (3, 2)}


def test_a_ferry_beside_the_start_of_a_one_way_road_carries_cars_both_ways(
    tmp_path,
):
    # On the west bank, a road from node 1 to node 2, and a one-way road from
    # node 3 to node 2. A car can leave node 3 but cannot arrive at it. A person
    # on foot may walk both ways. The ferry runs from node 5 to node 6. Node 3
    # is 0.1 km from node 5, and node 2 is 1.1 km from node 5. On the east bank,
    # a road from node 6 to node 7.
    crossing_file = tmp_path / "ferry_beside_a_one_way_road.osm"
    _write_osm(
        crossing_file,
        {
            1: (0.0, 0.0),
            2: (0.0, 0.01),
            3: (0.0, 0.019),
            5: (0.0, 0.02),
            6: (0.0, 0.05),
            7: (0.0, 0.06),
        },
        [
            (1, [1, 2], {"highway": "primary"}),
            (2, [3, 2], {"highway": "primary", "oneway": "yes"}),
            (3, [5, 6], {"route": "ferry", "foot": "yes"}),
            (4, [6, 7], {"highway": "primary"}),
        ],
    )

    network = GeoGraph.load_from_osm(
        crossing_file, travel_profiles=["car", "foot"]
    )

    # A car boards the ferry at node 2 and leaves it at node 3. A person on
    # foot boards and leaves at node 3, the closest node.
    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): sorted(
            edge["travel_profiles"]
        )
        for edge in network.get_edges(edge_class="ferry")
    } == {(2, 6): ["car"], (3, 6): ["foot"], (6, 3): ["car", "foot"]}


def test_a_ferry_edge_does_not_start_and_end_on_the_same_bank(tmp_path):
    # A ferry of 1.1 km runs from node 3 on the west bank to node 5 on the east
    # bank. A one-way road leaves node 3 for node 4, 3.3 km to the west. A
    # one-way road leaves node 5 for node 6, 0.6 km to the east. Of these nodes,
    # a car can arrive only at node 6. Node 6 is 1.7 km from node 3, but no road
    # joins it to node 3: it is on the east bank.
    crossing_file = tmp_path / "ferry_between_one_way_roads.osm"
    _write_osm(
        crossing_file,
        {3: (0.0, 0.0), 4: (0.0, -0.03), 5: (0.0, 0.01), 6: (0.0, 0.015)},
        [
            (1, [3, 4], {"highway": "primary", "oneway": "yes"}),
            (2, [3, 5], {"route": "ferry"}),
            (3, [5, 6], {"highway": "primary", "oneway": "yes"}),
        ],
    )

    network = GeoGraph.load_from_osm(
        crossing_file, travel_profiles=["car"], min_node_count_of_component=0
    )

    # A car boards at node 6 and leaves at node 3. It cannot board on the west
    # bank, so the ferry has no edge to the east.
    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]])
        for edge in network.get_edges(edge_class="ferry")
    } == {(6, 3)}


def test_a_ferry_whose_two_ends_have_the_same_closest_road_node_is_left_out(
    tmp_path,
):
    # A ferry of 0.1 km runs from node 5 to node 6, both 0.1 km or less from
    # node 3. No road reaches the far bank. A one-way road leaves node 3 for
    # node 4, 0.6 km away: a car can arrive at node 4 only.
    crossing_file = tmp_path / "ferry_beside_one_road_node.osm"
    _write_osm(
        crossing_file,
        {3: (0.0, 0.0), 4: (0.0, -0.005), 5: (0.0, 0.0005), 6: (0.0, 0.001)},
        [
            (1, [3, 4], {"highway": "primary", "oneway": "yes"}),
            (2, [5, 6], {"route": "ferry"}),
        ],
    )

    network = GeoGraph.load_from_osm(
        crossing_file, travel_profiles=["car"], min_node_count_of_component=0
    )

    # The network holds the road alone: no ferry edge from node 4 to node 3
    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): edge[
            "edge_class"
        ]
        for edge in network.get_edges()
    } == {(3, 4): "primary"}


# `trucks` is a typing mistake for the profile `truck`, and `follows_oneway`
# for the field `follows_one_way` of a row of `TRAVEL_PROFILE_TABLE`
@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"travel_profiles": ["trucks"]}, "did you mean 'truck'"),
        (
            {"travel_profile_rules": {"car": {"follows_oneway": False}}},
            "did you mean 'follows_one_way'",
        ),
    ],
    ids=["a misspelt travel profile", "a misspelt field of a rule"],
)
def test_an_unknown_travel_profile_or_rule_is_refused_with_the_closest_name(
    osm_file, arguments, message
):
    with pytest.raises(ValueError, match=message):
        GeoGraph.load_from_osm(osm_file, lazy=True, **arguments)


# A car takes a cycleway only where a tag opens it. So the cycleways, loaded
# without `travel_profiles=["bike"]`, would lose most of their ways without a word.
def test_classes_closed_to_the_travel_profile_warn(tmp_path):
    cycleway_open_to_cars = {"highway": "cycleway", "motorcar": "yes"}
    with pytest.warns(
        UserWarning, match="cycleway.*closed by default to the travel profile"
    ):
        _edges_of_streets(
            tmp_path, [cycleway_open_to_cars], classes=BIKE_AND_FOOT_WAYS
        )


def test_a_height_given_for_a_person_on_foot_warns_that_it_has_no_effect(
    osm_file,
):
    with pytest.warns(UserWarning, match="no effect"):
        GeoGraph.load_from_osm(
            osm_file,
            travel_profiles=["foot"],
            travel_profile_rules={"foot": {"vehicle": {"height_in_meters": 4}}},
            lazy=True,
        )


# `residental` is a typing mistake for `residential`, and `suez` is a class of the
# sea lanes of Eurostat: no way of OpenStreetMap has it. A ferry joins two road
# nodes, so a load of ferries alone keeps no way. The load knows the tag keys of
# its classes. With `way_filter_fn`, the caller decides the open ways, so a
# vehicle has no effect.
@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"classes": ["primary", "rail_main"]}, "build_geograph"),
        ({"classes": ["ferry"]}, "are ferries"),
        ({"classes": ["primary", "residental"]}, "did you mean 'residential'"),
        (
            {"classes": ["primary", "residental"], "lazy": True},
            "did you mean 'residential'",
        ),
        ({"classes": []}, "classes is empty"),
        ({"classes": ["suez"]}, "edge modes"),
        (
            {"classes": ["primary"], "way_filter_tag_keys": ("highway",)},
            "way_filter_tag_keys",
        ),
        (
            {"classes": ["primary"], "way_filter_fn": _select_main_roads},
            "classes or way_filter_fn",
        ),
        (
            {
                "way_filter_fn": _select_main_roads,
                "travel_profile_rules": {
                    "car": {"vehicle": {"height_in_meters": 4}}
                },
            },
            "vehicle",
        ),
    ],
    ids=[
        "roads and railway lines",
        "ferries alone",
        "a misspelt class",
        "a misspelt class, lazy",
        "no class",
        "a class of the sea lanes",
        "tag keys without a way filter",
        "classes and a way filter",
        "a vehicle with a way filter",
    ],
)
def test_a_wrong_classes_or_way_filter_is_refused_at_the_call(
    osm_file, arguments, message
):
    with pytest.raises(ValueError, match=message):
        GeoGraph.load_from_osm(osm_file, **arguments)


def test_the_load_logs_the_classes_that_have_no_edge(osm_file, caplog):
    # The file has primary roads and no secondary road
    with caplog.at_level(logging.INFO, logger="scgraph"):
        GeoGraph.load_from_osm(osm_file, classes=["primary", "secondary"])

    assert [
        record.levelname
        for record in caplog.records
        if "secondary" in record.getMessage()
    ] == ["INFO"]


def test_a_load_finds_every_point_of_a_road_whose_node_ids_are_far_apart(
    tmp_path,
):
    # A sorted PBF file, as Geofabrik writes them, of 20,001 nodes 2**18 ids apart.
    # Their ids span 156 ranges of 2**25 ids, so the load gives osmium the ids in
    # several parts. osmium writes 8,000 nodes in a blob: three blobs of nodes. A road
    # goes through every tenth node, 0.01 degree apart along the equator, in ten ways
    # that share their ends.
    header = osmium.io.Header()
    header.set("sorting", "Type_then_ID")
    road_file = tmp_path / "road.osm.pbf"
    with osmium.SimpleWriter(str(road_file), header=header) as writer:
        for i in range(20_001):
            writer.add_node(
                osmium.osm.mutable.Node(
                    id=1 + i * 2**18, location=(i * 0.001, 0)
                )
            )
        for way in range(10):
            nodes = [
                1 + i * 2**18
                for i in range(way * 2_000, way * 2_000 + 2_001, 10)
            ]
            writer.add_way(
                osmium.osm.mutable.Way(
                    id=way + 1, nodes=nodes, tags={"highway": "primary"}
                )
            )

    road = GeoGraph.load_from_osm(road_file, classes=["primary"])

    # Each of the 2,000 segments of the road is an edge each way. A node that the load
    # misses would cut the road, and remove its two segments.
    assert sum(sum(edges.values()) for edges in road.graph) == pytest.approx(
        2 * 2_000 * great_circle_km([0, 0], [0, 0.01])
    )


# A pipeline gives its selects to `locate_ways` by mode, then by kind of way:
# the kinds "ways" and "ferries" of the mode "road", for example.
# `load_from_osm` takes one select, so the tests below call `locate_ways`.
def test_a_way_goes_to_the_first_select_that_keeps_it(osm_file):
    def select_primary_roads(tags):
        return 0 if tags.get("highway") == "primary" else None

    # Both selects keep the primary roads, and "ways" comes first.
    selects = {
        "road": {
            "ways": _select_main_roads,
            "ferries": select_primary_roads,
        }
    }

    _, polylines = osm.locate_ways(osm_file, selects, ("highway",))

    assert {kind for _, kind, *_ in polylines} == {"ways"}


def test_a_way_that_two_modes_keep_goes_to_each_of_them(osm_file):
    def select_primary_roads(tags):
        return 0 if tags.get("highway") == "primary" else None

    selects = {
        "road": {"ways": _select_main_roads},
        "primary_road": {"ways": select_primary_roads},
    }

    _, polylines = osm.locate_ways(osm_file, selects, ("highway",))

    # Way 3 is the primary road from node 5 to node 6. Both modes keep it.
    modes_of_way_3 = {
        mode for mode, _, _, vertices, *_ in polylines if vertices[0][0] == 5
    }
    assert modes_of_way_3 == {"road", "primary_road"}


def test_ways_of_two_kinds_meet_at_a_node_that_both_have(osm_file):
    def select_side_roads(tags):
        return 0 if tags.get("highway") == "residential" else None

    # The side roads stand for ferries here: a kind beside the kind "ways".
    selects = {
        "road": {
            "ferries": select_side_roads,
            "ways": _select_main_roads,
        }
    }

    junctions, _ = osm.locate_ways(osm_file, selects, ("highway",))

    # Node 3 is the end of the main road 1 and of the side road 4.
    # Node 1 is the end of the main road 1 only.
    assert 3 in junctions["road"]
    assert 1 not in junctions["road"]


def test_ways_of_two_modes_do_not_meet_at_a_node_that_both_have(osm_file):
    def select_side_roads(tags):
        return 0 if tags.get("highway") == "residential" else None

    selects = {
        "side_road": {"ways": select_side_roads},
        "road": {"ways": _select_main_roads},
    }

    junctions, _ = osm.locate_ways(osm_file, selects, ("highway",))

    # Node 3 is the end of the main road 1 and of the side road 4: one way of
    # each mode.
    assert 3 not in junctions["road"]
    assert 3 not in junctions["side_road"]


# A select function may give the class of a way with its direction. The class
# is a name of `scgraph.network_model.edge_classes.CLASS_TABLE`.
def test_a_select_that_returns_an_unknown_class_name_is_refused(osm_file):
    def select_roads_as_canals(tags):
        return 0, "canal"

    selects = {"road": {"ways": select_roads_as_canals}}

    with pytest.raises(ValueError, match="canal"):
        osm.locate_ways(osm_file, selects, ("highway",))


# The data of OpenStreetMap is under the ODbL 1.0, which asks a user of the data
# to give its credit. A file of a network of OpenStreetMap gives it.
def test_the_file_of_a_network_of_load_from_osm_gives_the_credit_of_openstreetmap(
    whole_network, tmp_path
):
    path = str(tmp_path / "small.scgraph")

    whole_network.save_as_scgraph(path)

    assert GeoGraph.get_scgraph_info(path)["attribution"] == (
        "© OpenStreetMap contributors (ODbL-1.0)"
    )


def test_load_from_osm_keeps_the_largest_strongly_connected_part(osm_file):
    # Ways 1 and 2 (nodes 1 to 4, two-way) are the largest part where every node
    # reaches every other; of the main roads, only a one-way street reaches node 7
    geo = GeoGraph.load_from_osm(osm_file, classes=MAIN_ROADS)
    assert {node for edge in _edges(geo) for node in edge} == {1, 2, 3, 4}
    assert dict(zip(geo.external_node_ids, map(tuple, geo.nodes))) == {
        ref: _NODES[ref] for ref in (1, 2, 3, 4)
    }


def test_load_from_osm_stores_its_nodes_in_hilbert_order_with_their_osm_ids(
    whole_network,
):
    nodes = whole_network.nodes
    # The node -1 is the one that the load adds at the middle of the trunk road
    # from node 70 to node 71: at node 72, a shape point of this road.
    points = _NODES | {-1: _NODES[72]}
    places_of_external_node_ids = [
        points[osm_id] for osm_id in whole_network.external_node_ids
    ]

    assert get_hilbert_order(nodes) == list(range(len(nodes)))
    assert places_of_external_node_ids == [tuple(node) for node in nodes]
    # OSM stores a coordinate as an integer, in 1e-7 degree. A network file
    # stores it the same way, as an int32.
    assert whole_network.coordinate_dtype == "int32"


# A long build keeps files between its steps in a work folder. The next
# build in the same folder reads these files in place of the OSM file.
def test_a_build_resumed_in_its_work_folder_gives_the_same_network(
    osm_file, tmp_path
):
    work_dir = str(tmp_path / "work")
    built_without_folder = build_main_roads({"roads": osm_file})[0]

    first = build_main_roads({"roads": osm_file}, work_dir=work_dir)[0]
    resumed = build_main_roads({"roads": osm_file}, work_dir=work_dir)[0]

    assert first == built_without_folder
    assert resumed == built_without_folder


# The planet file is too large to download: scgraph reads it in place, by
# HTTP byte ranges (`step1_osm_sources.StreamedPbf`). It first finds where the nodes and
# the ways start in the file. In a file above 8 MB, it finds them by bisection.
@pytest.fixture(scope="module")
def planet_folder(osm_file, tmp_path_factory):
    """A folder with `planet.osm.pbf` and its md5 file, as a mirror has them.

    The PBF holds the nodes and the ways of the small file. Filler nodes and
    filler ways, each with a note of 1 kB, make it 9.7 MB: 3 MB of nodes, then
    6.6 MB of ways. The notes are all different and the file is not compressed,
    so that it keeps this size. A filler way has no highway tag: no road
    pipeline keeps it. The PBF ends with one relation: a turn restriction from
    way 1 to way 2, at node 2.
    """
    folder = tmp_path_factory.mktemp("planet")
    header = osmium.io.Header()
    header.set("osmosis_replication_timestamp", "2026-11-02T00:00:00Z")
    header.set("sorting", "Type_then_ID")
    pbf = osmium.io.File(
        str(folder / "planet.osm.pbf"), "pbf,pbf_compression=none"
    )
    with osmium.SimpleWriter(pbf, header=header) as writer:
        for node in osmium.FileProcessor(osm_file, osmium.osm.NODE):
            writer.add(node)
        for filler in range(3000):
            writer.add_node(
                osmium.osm.mutable.Node(
                    id=1000 + filler,
                    location=(0, 0),
                    tags={"note": f"{filler:08d}" * 125},
                )
            )
        for way in osmium.FileProcessor(osm_file, osmium.osm.WAY):
            writer.add(way)
        for filler in range(6500):
            writer.add_way(
                osmium.osm.mutable.Way(
                    id=1000 + filler,
                    nodes=[1, 2],
                    tags={"note": f"{filler:08d}" * 125},
                )
            )
        writer.add_relation(
            osmium.osm.mutable.Relation(
                id=1,
                members=[("w", 1, "from"), ("n", 2, "via"), ("w", 2, "to")],
                tags={"type": "restriction", "restriction": "no_left_turn"},
            )
        )
    (folder / "planet.osm.pbf.md5").write_text("9a8b  planet.osm.pbf\n")
    return folder


# The mirror serves the files of a folder by HTTP, with byte ranges. Every
# answer carries an ETag: the text of the file "tag" of the folder, read at
# each request. A test changes that file to make the PBF a new file for scgraph.
# When the folder has the file "forbid_once", the mirror removes it and answers
# the next GET with 403 Forbidden. A HEAD request gets its normal answer.
_MIRROR = r"""
import http.server, pathlib, sys
folder = pathlib.Path(sys.argv[1])
class Mirror(http.server.BaseHTTPRequestHandler):
    def do_GET(self, body=True):
        if body and (folder / "forbid_once").exists():
            (folder / "forbid_once").unlink()
            self.send_error(403)
            return
        data = (folder / self.path[1:]).read_bytes()
        ranged = self.headers.get("Range", "bytes=0-").removeprefix("bytes=")
        first, last = (int(x) if x else len(data) - 1 for x in ranged.split("-"))
        end = min(len(data), last + 1)
        self.send_response(206 if "Range" in self.headers else 200)
        self.send_header("Content-Range", f"bytes {first}-{end - 1}/{len(data)}")
        self.send_header("Content-Length", str(end - first))
        self.send_header("ETag", (folder / "tag").read_text())
        self.end_headers()
        self.wfile.write(data[first:end] if body else b"")
    def do_HEAD(self):
        self.do_GET(body=False)
    def log_message(self, *args):
        pass
server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Mirror)
print(server.server_port, flush=True)
server.serve_forever()
"""


@pytest.fixture
def planet_url(planet_folder):
    """The URL of `planet.osm.pbf` on a mirror that serves `planet_folder`.

    The mirror runs in a child process. A thread of this process could not
    answer: osmium keeps the interpreter locked while it waits for the bytes.
    """
    (planet_folder / "tag").write_text('"first upload"')
    mirror = subprocess.Popen(
        [sys.executable, "-c", _MIRROR, str(planet_folder)],
        stdout=subprocess.PIPE,
    )
    try:
        port = int(mirror.stdout.readline())
        yield f"http://127.0.0.1:{port}/planet.osm.pbf"
    finally:
        mirror.kill()
        mirror.wait()


def test_streamed_pbf_download_records_the_version_size_and_md5_of_the_file(
    planet_url, planet_folder, tmp_path
):
    record = step1_osm_sources.PLANET["download"](
        planet_url, tmp_path / "layout.json"
    )

    # The version is the time in the header of the PBF. The md5 is the one
    # that the mirror publishes beside the file.
    assert record == {
        "version": "2026-11-02T00:00:00Z",
        "bytes": (planet_folder / "planet.osm.pbf").stat().st_size,
        "md5": "9a8b",
    }


def test_a_pbf_read_by_byte_ranges_gives_the_network_of_its_ways(
    planet_url, osm_file, tmp_path
):
    layout = str(tmp_path / "layout.json")
    step1_osm_sources.PLANET["download"](planet_url, layout)

    streamed = build_main_roads({"roads": layout})[0]

    # The PBF holds the ways of the small file, and filler that no select keeps.
    assert streamed == build_main_roads({"roads": osm_file})[0]


def test_a_pbf_read_by_byte_ranges_gives_its_turn_restrictions(
    planet_url, tmp_path
):
    layout = str(tmp_path / "layout.json")
    step1_osm_sources.PLANET["download"](planet_url, layout)

    restrictions = read_turn_restrictions(
        step1_osm_sources.get_source(layout), read_travel_profile_table(["car"])
    )

    assert restrictions == [
        TurnRestriction(
            is_only=False,
            from_way_id=1,
            via_node_id=2,
            via_way_ids=[],
            to_way_id=2,
            closed_access=1,
        )
    ]


def _copy_ferries_primary_roads_and_ways_between_them(source, copy):
    """Copy the ferries, the primary roads, and the service ways that lead from a ferry to one
    of these roads."""
    car = read_travel_profile_table(["car"])
    select_roads, select_ferries, tag_keys = build_way_filter(
        ["primary", "ferry"], car
    )
    select_service_ways, *_ = build_way_filter(["service"], car)
    osm.copy_ways_with_their_nodes(
        source,
        copy,
        [select_roads],
        select_ferries,
        select_service_ways,
        tag_keys,
    )


@pytest.fixture
def copy_of_some_ways(planet_url, tmp_path):
    """A copy of the test file, which has one ferry and no service way. The copy holds this ferry
    and the primary roads, with their nodes."""
    layout = str(tmp_path / "layout.json")
    step1_osm_sources.PLANET["download"](planet_url, layout)
    copy = str(tmp_path / "copy.osm.pbf")
    _copy_ferries_primary_roads_and_ways_between_them(
        step1_osm_sources.get_source(layout), copy
    )
    return copy


def test_the_copy_of_some_ways_gives_the_network_of_these_ways(
    copy_of_some_ways, osm_file
):
    copy, whole = (
        GeoGraph.load_from_osm(file, classes=["primary"])
        for file in (copy_of_some_ways, osm_file)
    )

    assert copy.nodes == whole.nodes
    assert copy.graph == whole.graph


def test_the_copy_of_some_ways_holds_their_turn_restrictions(
    copy_of_some_ways,
):
    restrictions = read_turn_restrictions(
        copy_of_some_ways, read_travel_profile_table(["car"])
    )

    assert [r.via_node_id for r in restrictions] == [2]


def test_the_copy_of_some_ways_holds_no_other_way_and_no_other_node(
    copy_of_some_ways,
):
    ids = {"n": set(), "w": set(), "r": set()}
    for item in osmium.FileProcessor(copy_of_some_ways):
        ids[item.type_str()].add(item.id)

    ways = [
        way
        for way in _WAYS
        if way[2].get("highway") == "primary" or "route" in way[2]
    ]
    assert ids["w"] == {way_id for way_id, _, _ in ways}
    # The node 99 is missing from the file
    assert ids["n"] == {n for _, nodes, _ in ways for n in nodes} - {99}


def test_the_copy_of_some_ways_holds_the_service_ways_from_a_ferry_to_a_road(
    tmp_path,
):
    # The ferry 1-2-3 stops at the quay 2, and ends at the node 3. The cars leave it there by the
    # ramp 3-4-5, and the service ways leave this ramp at the node 4. The road of the town is
    # 6-7. The service way 6-10 starts on this road and leads to no ferry, so the copy must
    # leave it out
    nodes = {node_id: (0.0, node_id / 1000) for node_id in range(1, 11)}
    ferry, ramp, road = (10, [1, 2, 3]), (11, [3, 4, 5]), (12, [6, 7])
    ways_to_the_ferry = [
        (21, [4, 8, 9]),
        (20, [8, 6]),
        (23, [2, 7]),
        (24, [1, 6]),
    ]
    service_ways_of_the_town = [(22, [6, 10])]
    tags_of_ways = [
        ([ferry], {"route": "ferry"}),
        ([ramp, road], {"highway": "primary"}),
        (
            ways_to_the_ferry + service_ways_of_the_town,
            {"highway": "service"},
        ),
    ]
    file_of_the_port = tmp_path / "port.osm"
    _write_osm(
        file_of_the_port,
        nodes,
        sorted((*way, tags) for ways, tags in tags_of_ways for way in ways),
    )

    copy = str(tmp_path / "copy.osm.pbf")
    _copy_ferries_primary_roads_and_ways_between_them(
        str(file_of_the_port), copy
    )

    way_ids = [way.id for way in osmium.FileProcessor(copy, osmium.osm.WAY)]
    node_ids = [node.id for node in osmium.FileProcessor(copy, osmium.osm.NODE)]
    assert way_ids == [10, 11, 12, 20, 21, 23, 24]
    assert node_ids == [1, 2, 3, 4, 5, 6, 7, 8, 9]


# Each case writes a file of the mirror: a new ETag makes the PBF a new file,
# and "forbid_once" makes the next answer 403. A new request cannot correct
# either answer, so the build stops at once.
@pytest.mark.parametrize(
    "file_name, text",
    [("tag", '"second upload"'), ("forbid_once", "")],
    ids=["the file changed", "the server forbids the request"],
)
def test_a_pbf_that_changes_on_the_server_stops_the_build(
    planet_url, planet_folder, tmp_path, file_name, text
):
    layout = str(tmp_path / "layout.json")
    step1_osm_sources.PLANET["download"](planet_url, layout)
    (planet_folder / file_name).write_text(text)

    with pytest.raises(RuntimeError, match="Reading http"):
        build_main_roads({"roads": layout})


# The download of the layout file reads byte ranges too: the mirror forbids
# its first range. A new request cannot correct the answer 403.
def test_a_pbf_that_the_server_forbids_stops_the_download_of_its_layout(
    planet_url, planet_folder, tmp_path
):
    (planet_folder / "forbid_once").write_text("")

    with pytest.raises(requests.HTTPError, match="403"):
        step1_osm_sources.PLANET["download"](
            planet_url, str(tmp_path / "layout.json")
        )


def test_a_pbf_that_does_not_declare_its_order_is_not_read_by_byte_ranges(
    planet_url, planet_folder, tmp_path
):
    # osmium writes the order Type_then_ID in a header only when it is told to
    with osmium.SimpleWriter(str(planet_folder / "unsorted.osm.pbf")) as writer:
        writer.add_node(osmium.osm.mutable.Node(id=1, location=(0, 0)))
    (planet_folder / "unsorted.osm.pbf.md5").write_text(
        "9a8b  unsorted.osm.pbf\n"
    )

    with pytest.raises(ValueError, match="Type_then_ID"):
        step1_osm_sources.PLANET["download"](
            planet_url.replace("planet", "unsorted"),
            str(tmp_path / "layout.json"),
        )


@pytest.mark.skipif(has_cpp(), reason="The C++ extension is built")
def test_the_world_network_is_not_built_without_the_cpp_extension(tmp_path):
    # The refusal comes before the build reads a file: no file is given.
    with pytest.raises(RuntimeError, match="C\\+\\+ extension"):
        osm_world_multimodal.build({}, work_dir=tmp_path)
