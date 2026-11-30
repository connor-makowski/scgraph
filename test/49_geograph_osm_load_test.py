import logging
import os
import subprocess
import sys

import pytest
import requests
from helpers import build_main_roads, great_circle_km

from scgraph import GeoGraph
from scgraph.pipelines import osm_world_multimodal
from scgraph.helpers import osm
from scgraph.pipelines.steps import step1_osm_sources
from scgraph.helpers.hilbert import get_hilbert_order
from scgraph.helpers.osm import (
    TurnRestriction,
    read_turn_restrictions,
    select_main_roads,
)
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


def _write_osm(path):
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', '<osm version="0.6">']
    for ref, (lat, lon) in _NODES.items():
        lines.append(f'<node id="{ref}" version="1" lat="{lat}" lon="{lon}"/>')
    for ref, refs, tags in _WAYS:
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


@pytest.fixture(scope="module")
def osm_file(tmp_path_factory):
    path = tmp_path_factory.mktemp("osm") / "small.osm"
    _write_osm(path)
    return str(path)


@pytest.fixture(scope="module")
def whole_network(osm_file):
    """The network of every part of the small file, not only of its largest
    connected part."""
    return GeoGraph.load_from_osm(osm_file, min_component_nodes=0)


@pytest.fixture(scope="module")
def edges(whole_network):
    return _edges(whole_network)


def test_load_from_osm_joins_ways_only_at_shared_nodes(edges):
    # Ways 1 and 2 share node 2; the bridge (5-6) crosses way 1 without a shared node
    assert {(1, 2), (2, 3), (2, 4), (5, 6)} <= set(edges)
    assert {edge for edge in edges if 5 in edge} == {(5, 6), (6, 5)}


def test_load_from_osm_keeps_main_roads_by_default(edges):
    # The residential way 4 (3-7) is left out; only the one-way primary way 5 reaches 7
    assert {edge for edge in edges if 7 in edge} == {(4, 7)}


def test_load_from_osm_does_not_join_across_a_missing_node(edges):
    # Way 7 runs 20 -> 99 -> 21, node 99 is missing from the file
    assert not any(20 in edge or 21 in edge for edge in edges)


def test_an_edge_has_the_length_of_its_drawing(edges):
    # The edge from node 10 to node 12 passes node 11, which lies north of
    # the straight line between them.
    assert edges[(10, 12)] == pytest.approx(_km(10, 11) + _km(11, 12))


def test_a_route_passes_each_shape_point_of_its_ways(whole_network):
    # Node 42 is 11 m away from the straight line between the nodes 40 and 41.
    route = whole_network.get_shortest_path(
        origin_node={"latitude": 4.0, "longitude": 0.0},
        destination_node={"latitude": 4.0, "longitude": 0.01},
    )

    assert [4.0001, 0.005] in route["coordinate_path"]


def test_a_long_way_is_cut_at_the_first_point_2_km_from_its_start(edges):
    # Way 6 runs 10, 11, 12, 13. Along the way, node 11 is 1.2 km from node
    # 10 and node 12 is 2.5 km from it: the way is cut at node 12.
    assert {edge for edge in edges if 12 in edge} == {
        (10, 12),
        (12, 10),
        (12, 13),
        (13, 12),
    }


def test_a_way_is_not_cut_by_length_without_max_km_between_nodes(osm_file):
    # Way 6 runs 10, 11, 12, 13 and meets no other way: one edge in each
    # direction joins its two ends.
    network = GeoGraph.load_from_osm(
        osm_file, max_km_between_nodes=None, min_component_nodes=0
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


def test_select_decides_which_ways_are_kept_and_in_which_directions(osm_file):
    # For a way, `select` returns 0 for both directions, or None to leave
    # the way out.
    def select_primary_roads_as_two_way(tags):
        return 0 if tags.get("highway") == "primary" else None

    network = GeoGraph.load_from_osm(
        osm_file,
        select=select_primary_roads_as_two_way,
        min_component_nodes=0,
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

    # The class of a main road is its `highway` value. Way 6 is a trunk road,
    # cut at node 12. Way 10 is the motorway. Every other edge is a primary
    # road, but one road: between nodes 70 and 71, the primary road is the
    # shortest, and the trunk road is kept too. The trunk road gets one more
    # node at its middle, with the id -1, so that one edge at most joins
    # two nodes.
    trunk_road = [(10, 12), (12, 10), (12, 13), (13, 12)]
    second_road_between_70_and_71 = [(70, -1), (-1, 70), (-1, 71), (71, -1)]
    assert classes == {
        **dict.fromkeys(classes, "primary"),
        **dict.fromkeys(trunk_road + second_road_between_70_and_71, "trunk"),
        (50, 51): "motorway",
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
    route = network.get_shortest_path(
        dict(zip(("latitude", "longitude"), _NODES[1])),
        dict(zip(("latitude", "longitude"), _NODES[4])),
        metric="minutes",
    )

    # The route goes through node 2.
    assert route["metric_totals"]["minutes"] == pytest.approx(
        2.0 * (_km(1, 2) + _km(2, 4))
    )


def test_a_select_that_gives_no_class_gives_a_network_without_classes(osm_file):
    def select_primary_roads(tags):
        return 0 if tags.get("highway") == "primary" else None

    network = GeoGraph.load_from_osm(osm_file, select=select_primary_roads)

    assert network.classes == []


def test_a_select_that_gives_a_class_to_some_ways_only_is_refused(osm_file):
    def select_roads_with_a_class_for_trunk_roads(tags):
        return (0, "trunk") if tags.get("highway") == "trunk" else 0

    with pytest.raises(ValueError, match="class"):
        GeoGraph.load_from_osm(
            osm_file, select=select_roads_with_a_class_for_trunk_roads
        )


def test_tag_keys_name_the_keys_of_the_ways_that_reach_select(osm_file):
    def select_primary_roads_and_ferries(tags):
        is_kept = (
            tags.get("highway") == "primary" or tags.get("route") == "ferry"
        )
        return 0 if is_kept else None

    network = GeoGraph.load_from_osm(
        osm_file,
        select=select_primary_roads_and_ferries,
        tag_keys=("highway", "route"),
        min_component_nodes=0,
    )

    # Way 1 (1-2-3) has the key highway only. The ferry way 11 (60-61) has
    # the key route only: the default tag_keys would leave it out.
    edges = _edges(network)
    assert (1, 2) in edges
    assert (60, 61) in edges


def test_classes_keep_the_roads_of_these_highway_values_with_the_value_as_their_class(
    osm_file,
):
    network = GeoGraph.load_from_osm(
        osm_file, classes=["motorway", "residential"], min_component_nodes=0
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
    # `scgraph.pipelines.CLASSES` has no class of this name. Every other way
    # has another `highway` value, or none.
    assert classes == {
        (50, 51): "motorway",
        (3, 7): "residential",
        (7, 3): "residential",
    }


# One name may be given as a string. An iterator can be read once only.
@pytest.mark.parametrize(
    "classes", ["rail_main", ["rail_main"], iter(["rail_main"])]
)
def test_classes_of_railway_lines_keep_these_lines_in_both_directions(
    tmp_path, classes
):
    # A main line from node 1 to node 2, and a branch line from node 2 to node 3
    railway_file = tmp_path / "railway_lines.osm"
    railway_file.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
<node id="1" version="1" lat="0.0" lon="0.0"/>
<node id="2" version="1" lat="0.0" lon="0.01"/>
<node id="3" version="1" lat="0.0" lon="0.02"/>
<way id="1" version="1">
<nd ref="1"/><nd ref="2"/><tag k="railway" v="rail"/><tag k="usage" v="main"/>
</way>
<way id="2" version="1">
<nd ref="2"/><nd ref="3"/><tag k="railway" v="rail"/><tag k="usage" v="branch"/>
</way>
</osm>""")

    network = GeoGraph.load_from_osm(railway_file, classes=classes)

    osm_id = list(network.external_node_ids)
    assert {
        (osm_id[edge["origin_id"]], osm_id[edge["destination_id"]]): (
            edge["edge_class"],
            edge["edge_mode"],
        )
        for edge in network.get_edges()
    } == {(1, 2): ("rail_main", "rail"), (2, 1): ("rail_main", "rail")}


# The default load keeps the main roads and the vehicle ferries. So it gives the
# same network as a call that names the two classes of the file.
@pytest.mark.parametrize("classes", [None, ["primary", "ferry"]])
def test_a_vehicle_ferry_joins_the_two_roads_at_its_ends(tmp_path, classes):
    # A road on each bank, from node 1 to node 2 and from node 3 to node 4, and
    # a ferry of 2.2 km between nodes 2 and 3
    crossing_file = tmp_path / "ferry_crossing.osm"
    crossing_file.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
<node id="1" version="1" lat="0.0" lon="0.0"/>
<node id="2" version="1" lat="0.0" lon="0.01"/>
<node id="3" version="1" lat="0.0" lon="0.03"/>
<node id="4" version="1" lat="0.0" lon="0.04"/>
<way id="1" version="1">
<nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/>
</way>
<way id="2" version="1">
<nd ref="2"/><nd ref="3"/><tag k="route" v="ferry"/>
</way>
<way id="3" version="1">
<nd ref="3"/><nd ref="4"/><tag k="highway" v="primary"/>
</way>
</osm>""")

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
    crossing_file.write_text("""<?xml version="1.0" encoding="UTF-8"?>
<osm version="0.6">
<node id="1" version="1" lat="0.0" lon="0.0"/>
<node id="2" version="1" lat="0.0" lon="0.01"/>
<node id="3" version="1" lat="0.0" lon="0.02"/>
<node id="4" version="1" lat="0.0" lon="0.03"/>
<node id="5" version="1" lat="0.0" lon="0.04"/>
<node id="6" version="1" lat="0.0" lon="0.05"/>
<way id="1" version="1">
<nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/>
</way>
<way id="2" version="1">
<nd ref="3"/><nd ref="4"/><tag k="route" v="ferry"/>
</way>
<way id="3" version="1">
<nd ref="5"/><nd ref="6"/><tag k="highway" v="primary"/>
</way>
</osm>""")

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


def test_classes_of_roads_and_of_railway_lines_together_are_refused(osm_file):
    with pytest.raises(ValueError, match="build_geograph"):
        GeoGraph.load_from_osm(osm_file, classes=["primary", "rail_main"])


def test_classes_of_ferries_alone_are_refused(osm_file):
    # A ferry joins two road nodes, so a load of ferries alone keeps no way
    with pytest.raises(ValueError, match="vehicle ferries"):
        GeoGraph.load_from_osm(osm_file, classes=["ferry"])


@pytest.mark.parametrize("lazy", [False, True])
def test_a_misspelt_class_is_refused_at_the_call_with_the_closest_name(
    osm_file, lazy
):
    # `residental` is a typing mistake for `residential`
    with pytest.raises(ValueError, match="did you mean 'residential'"):
        GeoGraph.load_from_osm(
            osm_file, classes=["primary", "residental"], lazy=lazy
        )


def test_an_empty_list_of_classes_is_refused(osm_file):
    with pytest.raises(ValueError, match="classes is empty"):
        GeoGraph.load_from_osm(osm_file, classes=[])


def test_a_class_of_a_sea_lane_is_refused(osm_file):
    # `suez` is a class of the sea lanes of Eurostat: no way of OpenStreetMap
    # has it
    with pytest.raises(ValueError, match="edge modes"):
        GeoGraph.load_from_osm(osm_file, classes=["suez"])


def test_tag_keys_without_select_are_refused(osm_file):
    # The load knows the tag keys of its classes
    with pytest.raises(ValueError, match="tag_keys"):
        GeoGraph.load_from_osm(
            osm_file, classes=["primary"], tag_keys=("highway",)
        )


def test_classes_and_select_together_are_refused(osm_file):
    with pytest.raises(ValueError, match="classes or select"):
        GeoGraph.load_from_osm(
            osm_file, classes=["primary"], select=select_main_roads
        )


def test_the_load_logs_the_classes_that_have_no_edge(osm_file, caplog):
    # The roads of the file are primary roads: it has no cycleway
    with caplog.at_level(logging.INFO, logger="scgraph"):
        GeoGraph.load_from_osm(osm_file, classes=["primary", "cycleway"])

    assert [
        record.levelname
        for record in caplog.records
        if "cycleway" in record.getMessage()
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

    road = GeoGraph.load_from_osm(road_file, classes="primary")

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
            "ways": select_main_roads,
            "ferries": select_primary_roads,
        }
    }

    _, polylines = osm.locate_ways(osm_file, selects, ("highway",))

    assert {kind for _, kind, _, _, _, _, _ in polylines} == {"ways"}


def test_a_way_that_two_modes_keep_goes_to_each_of_them(osm_file):
    def select_primary_roads(tags):
        return 0 if tags.get("highway") == "primary" else None

    selects = {
        "road": {"ways": select_main_roads},
        "primary_road": {"ways": select_primary_roads},
    }

    _, polylines = osm.locate_ways(osm_file, selects, ("highway",))

    # Way 3 is the primary road from node 5 to node 6. Both modes keep it.
    modes_of_way_3 = {
        mode
        for mode, _, _, _, vertices, _, _ in polylines
        if vertices[0][0] == 5
    }
    assert modes_of_way_3 == {"road", "primary_road"}


def test_ways_of_two_kinds_meet_at_a_node_that_both_have(osm_file):
    def select_side_roads(tags):
        return 0 if tags.get("highway") == "residential" else None

    # The side roads stand for ferries here: a kind beside the kind "ways".
    selects = {
        "road": {
            "ferries": select_side_roads,
            "ways": select_main_roads,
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
        "road": {"ways": select_main_roads},
    }

    junctions, _ = osm.locate_ways(osm_file, selects, ("highway",))

    # Node 3 is the end of the main road 1 and of the side road 4: one way of
    # each mode.
    assert 3 not in junctions["road"]
    assert 3 not in junctions["side_road"]


# A select function may give the class of a way with its direction. The class
# is a name of `scgraph.pipelines.CLASSES`.
def test_a_select_that_returns_an_unknown_class_name_is_refused(osm_file):
    def select_roads_as_canals(tags):
        return 0, "canal"

    selects = {"road": {"ways": select_roads_as_canals}}

    with pytest.raises(ValueError, match="canal"):
        osm.locate_ways(osm_file, selects, ("highway",))


def test_load_from_osm_keeps_the_largest_strongly_connected_part(osm_file):
    # Ways 1 and 2 (nodes 1 to 4, two-way) are the largest part where every node
    # reaches every other; node 7 is only reached by a one-way street
    geo = GeoGraph.load_from_osm(osm_file)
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


def test_a_work_folder_is_not_reused_for_another_selection_of_ways(
    osm_file, tmp_path
):
    work_dir = str(tmp_path / "work")
    build_main_roads({"roads": osm_file}, work_dir=work_dir)

    # The file has no railway. A build that took the roads kept in the
    # folder for railways would succeed.
    with pytest.raises(ValueError, match="No way"):
        osm.build_way_pieces(
            osm_file,
            {"rail": {"ways": osm.select_rail}},
            ("railway",),
            step1_osm_sources.MAX_KM_BETWEEN_NODES,
            os.path.join(work_dir, "ways"),  # the folder of `build_main_roads`
        )


# The ferries of a node mode have their own argument, `ferry_selects`. A
# ferry select among the selects of the ways would give no ferry edge.
def test_way_pieces_refuse_ferries_among_the_selects_of_the_ways(osm_file):
    with pytest.raises(ValueError, match="ferry_selects"):
        osm.build_way_pieces(
            osm_file,
            {
                "road": {
                    "ways": osm.select_main_roads,
                    "ferries": osm.select_vehicle_ferries,
                }
            },
            ("highway", "route"),
            step1_osm_sources.MAX_KM_BETWEEN_NODES,
        )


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
    record = step1_osm_sources.write_pbf_layout_file(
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
    step1_osm_sources.StreamedPbf.download(planet_url, layout)

    streamed = build_main_roads({"roads": layout})[0]

    # The PBF holds the ways of the small file, and filler that no select keeps.
    assert streamed == build_main_roads({"roads": osm_file})[0]


def test_a_pbf_read_by_byte_ranges_gives_its_turn_restrictions(
    planet_url, tmp_path
):
    layout = str(tmp_path / "layout.json")
    step1_osm_sources.StreamedPbf.download(planet_url, layout)

    restrictions = read_turn_restrictions(step1_osm_sources.get_source(layout))

    assert restrictions == [
        TurnRestriction(
            is_only=False,
            from_way_id=1,
            via_node_id=2,
            via_way_ids=[],
            to_way_id=2,
        )
    ]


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
    step1_osm_sources.StreamedPbf.download(planet_url, layout)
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
        step1_osm_sources.StreamedPbf.download(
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
        step1_osm_sources.StreamedPbf.download(
            planet_url.replace("planet", "unsorted"),
            str(tmp_path / "layout.json"),
        )


@pytest.mark.skipif(has_cpp(), reason="The C++ extension is built")
def test_the_world_network_is_not_built_without_the_cpp_extension(tmp_path):
    # The refusal comes before the build reads a file: no file is given.
    with pytest.raises(RuntimeError, match="C\\+\\+ extension"):
        osm_world_multimodal.build({}, work_dir=tmp_path)
