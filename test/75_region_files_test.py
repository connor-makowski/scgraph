"""A network built region by region, then merged, has the routes of one build.

The map has three regions, one beside the other: `west` (longitude below 0), `east` (from 0 to
0.1) and `island` (above 0.1). The ground rises to the east, by 1 m for each 0.001 degree.
"""

import itertools
import json
import math
import sqlite3
import struct

import pytest
from helpers import write_elevation_tile

from scgraph import GeoGraph, PathNotFoundError
from scgraph.pipelines import osm_region_multimodal
from scgraph.pipelines.network_builder import write_network
from scgraph.pipelines.osm_world_streets import read_boxes
from scgraph.pipelines.region_files import build_region_file, merge_region_files
from scgraph.sources.osm.region_cut import RegionCut, RegionPolygon

pytest.importorskip("osmium")

PROFILES = ["car", "truck", "bike", "foot"]
# (latitude, longitude) of each node of OpenStreetMap, in 0.001 degree (about 111 m)
_NODES = {
    # The loop: 1 and 2 are in the west, 3 and 4 in the east
    1: (0, -20), 2: (0, -6), 3: (0, 7), 4: (0, 20), 5: (9, 20), 6: (9, -20),
    # A street that crosses the border three times, and a path from its middle
    11: (2, -1), 12: (3, 1), 13: (4, -1), 14: (5, 1), 15: (3, 3),
    # A bridge along the border
    21: (-3, -0.5), 22: (-5, 0.5), 23: (-7, -0.5),
    # A street in the east where no car may turn left from the east. A car goes on, and must
    # not turn back at the border
    31: (-9, 7), 32: (-9, 20),
    # A railway with two branches in the west
    41: (12, -15), 42: (12, -2), 43: (12, 15), 44: (15, -20), 45: (12, -20),
    # The roads of the island
    51: (0, 120), 52: (9, 120), 53: (9, 130),
    # A ferry from the west to the east, and one from the west to the island
    61: (0.1, -20.1), 62: (-20, 0.3), 63: (0.1, 20.1),
    71: (9.1, -20.1), 72: (30, 50), 73: (9.1, 120.1),
    # A road that nothing joins to the others
    81: (20, 15), 82: (20, 20),
    # A second street between two places of the west, and between two places of the east. The
    # build adds a node in the middle of each one
    101: (4, -23), 102: (4, 17),
    # A car from 111 may not turn to 115, nor go on at 113. So it turns back at 113, across the
    # border, then takes the street to 115
    111: (-12, -10), 112: (-12, -4), 113: (-12, 4), 114: (-12, 10), 115: (-18, -4),
}  # fmt: skip
_CYCLEWAY = {"highway": "cycleway", "foot": "yes"}
_ROAD_WITH_SPEED_LIMITS = {
    "highway": "primary",
    "maxspeed:forward": "50",
    "maxspeed:backward": "20",
}
_FERRY = {"route": "ferry", "motor_vehicle": "yes"}
_WAYS = [
    ([5, 4, 3], {"highway": "primary"}),
    ([3, 2, 1, 6], _ROAD_WITH_SPEED_LIMITS),
    ([3, 31], {"highway": "residential"}),
    ([6, 5], {"highway": "motorway", "bridge": "yes"}),
    ([2, 11, 12, 13, 14, 3], {"highway": "residential"}),
    ([12, 15], _CYCLEWAY),
    ([2, 21, 22, 23, 31], {**_CYCLEWAY, "bridge": "yes"}),
    ([31, 32, 4], _CYCLEWAY),
    ([41, 42, 43], {"railway": "rail"}),
    ([44, 41], {"railway": "rail"}),
    ([45, 41], {"railway": "rail"}),
    ([51, 52, 53, 51], {"highway": "primary"}),
    ([61, 62, 63], _FERRY),
    ([71, 72, 73], _FERRY),
    ([81, 82], {"highway": "primary"}),
    ([1, 101, 6], {"highway": "residential"}),
    ([4, 102, 5], {"highway": "residential"}),
    ([111, 112], {"highway": "residential"}),
    ([112, 113], {"highway": "residential"}),
    ([113, 114], {"highway": "residential"}),
    ([112, 115], {"highway": "residential"}),
    ([111, 1, 115], {"highway": "residential"}),
]
# The way before the turn, the node of the turn, and the way after it. The ways count from 1
_RESTRICTIONS = [
    (1, 3, 3, "no_left_turn"),
    (18, 112, 21, "no_right_turn"),
    (19, 113, 20, "no_straight_on"),
]
# The west and the east limit of the longitudes of each region
_REGIONS = {"west": (-1, 0), "east": (0, 0.1), "island": (0.1, 1)}
_CLASSES = "motorway primary residential cycleway ferry".split()
_METADATA = {"sources": osm_region_multimodal.SOURCE_TABLE}


def _write_osm():
    lines = ['<osm version="0.6">']
    for node_id, (lat, lon) in _NODES.items():
        point = f'lat="{lat / 1000}" lon="{lon / 1000}"'
        lines.append(f'<node id="{node_id}" version="1" {point}/>')
    for way_id, (node_ids, tags) in enumerate(_WAYS, 1):
        lines.append(f'<way id="{way_id}" version="1">')
        lines += [f'<nd ref="{node_id}"/>' for node_id in node_ids]
        lines += [f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()]
        lines.append("</way>")
    for relation_id, (*members, kind) in enumerate(_RESTRICTIONS, 1):
        lines.append(f'<relation id="{relation_id}" version="1">')
        for member_id, (member, role) in zip(
            members, [("way", "from"), ("node", "via"), ("way", "to")]
        ):
            lines.append(
                f'<member type="{member}" ref="{member_id}" role="{role}"/>'
            )
        lines.append('<tag k="type" v="restriction"/>')
        lines.append(f'<tag k="restriction" v="{kind}"/></relation>')
    return "\n".join([*lines, "</osm>"])


def _list_corners(west, east):
    # The node 72 of a ferry is north of every region, as a node at sea
    south, north = -0.025, 0.025
    return [
        (west, south),
        (east, south),
        (east, north),
        (west, north),
        (west, south),
    ]


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    """The sources of the pipeline, the `.poly` file of each region, and the elevations."""
    folder = tmp_path_factory.mktemp("sources")
    # The sea is from the longitude 0.03 to the longitude 0.11
    land = [
        {"geometry": {"type": "Polygon", "coordinates": [_list_corners(*ends)]}}
        for ends in [(-1, 0.03), (0.11, 1)]
    ]
    texts = {
        "osm.osm": _write_osm(),
        "land": json.dumps({"features": land}),
        "lakes": '{"features": []}',
        "rivers": '{"features": []}',
        # The table has the port 1 twice, as the World Port Index has the port 400. It has two
        # ports 2, as the two ports 46135, and the first one reaches the sea only. The port 3 is
        # near a border, and its closest road is in the west
        "ports": "id,latitude,longitude,harbor_type,rail\n1,0,0.029,,1\n"
        "1,0,0.029,,0\n2,0,0.075,,0\n2,0,0.112,,0\n3,0.001,-0.005,,1",
        # The closest road of the airport 100 is beyond the border of its region. The airport
        # 102 has no flight
        "airports": "id,latitude,longitude\n100,0.0025,-0.0005\n101,0.01,0.125\n102,0.001,0.02",
        "flights": "airport_a,airport_b\n100,101",
        "rail_terminals": "id,latitude,longitude\n200,0.011,0.0005",
    }
    for region, ends in _REGIONS.items():
        points = "\n".join(f"{x} {y}" for x, y in _list_corners(*ends))
        texts[f"{region}.poly"] = f"region\n1\n{points}\nEND\nEND\n"
    for name, text in texts.items():
        (folder / name).write_text(text)
    lane = (0.04, 0, 0.07, 0, 0.1, 0)
    wkb = struct.pack(">BII6d", 0, 2, 3, *lane)
    with sqlite3.connect(folder / "sea") as database:
        database.execute('create table "type" (geometry blob, pass text)')
        row = (b"GP\x00\x02" + bytes(36) + wkb,)
        database.execute('insert into "type" values (?, null)', row)
    for name, west_m in (("E000", 1000), ("W001", 0)):
        rows = [[west_m + 100 * column for column in range(11)]] * 11
        write_elevation_tile(folder, f"N00{name}", rows)
        write_elevation_tile(folder, f"S01{name}", rows)
    return folder


def _list_build_arguments(folder):
    names = ["land", "lakes", "rivers", "sea", "ports", "airports", "flights"]
    files = {name: str(folder / name) for name in [*names, "rail_terminals"]}
    options = {
        "travel_profiles": PROFILES,
        "classes": _CLASSES,
        "add_elevations": True,
        "load_speed_limits": True,
        "cache_dir": folder,
        "offline": True,
    }
    return {**files, "osm": str(folder / "osm.osm")}, options


@pytest.fixture(scope="module")
def region_files(folder):
    files, options = _list_build_arguments(folder)
    polygon_files = {region: folder / f"{region}.poly" for region in _REGIONS}
    for region in _REGIONS:
        build_region_file(
            files, polygon_files, region, folder / region, _METADATA, **options
        )
    return [folder / region for region in _REGIONS]


def _merge(folder, region_files, name="merged.scgraph", *options):
    files, _ = _list_build_arguments(folder)
    merge_region_files(region_files, files, folder / name, _METADATA, *options)
    return folder / name


@pytest.fixture(scope="module")
def networks(folder, region_files):
    """The network of one build, and the merged network."""
    files, options = _list_build_arguments(folder)
    network = osm_region_multimodal.build(files, **options)
    write_network(network, folder / "one.scgraph", _METADATA)
    networks = [
        GeoGraph.load_from_scgraph(str(filename))
        for filename in (folder / "one.scgraph", _merge(folder, region_files))
    ]
    for network in networks:
        # 10 m of climb or of descent count as 1 km
        network.create_metric(
            "effort",
            edge_weight_fn=lambda e: e["length"]
            + (e["elevation_gain"] + e["elevation_loss"]) / 10,
            off_graph_weight_per_km=1,
        )
        network.create_metric(
            "hours",
            edge_weight_fn=lambda e: e["length"] / (e["speed_limit_kmh"] or 10),
            off_graph_weight_per_km=1,
        )
    return networks


def _find_weights_of_routes(network, travel_profile, metric):
    """Return the weight of the route between each two places of the map."""
    weights = {}
    places = [1, 2, 3, 4, 5, 6, 12, 31, 51, 53, 111, 115]
    for ends in itertools.permutations(places, 2):
        points = [
            {"latitude": _NODES[i][0] / 1000, "longitude": _NODES[i][1] / 1000}
            for i in ends
        ]
        try:
            route = network.get_route(
                *points, travel_profile=travel_profile, metric=metric
            )
            weights[ends] = route["metric_weights"][metric]
        except PathNotFoundError:
            weights[ends] = math.inf
    return weights


@pytest.mark.parametrize(
    "metric, tolerance", [("length", 1e-6), ("effort", 0.15), ("hours", 1e-6)]
)
@pytest.mark.parametrize("travel_profile", PROFILES)
def test_a_merged_network_has_the_routes_of_one_build(
    networks, travel_profile, metric, tolerance
):
    one_build, merged = (
        _find_weights_of_routes(network, travel_profile, metric)
        for network in networks
    )

    assert merged == pytest.approx(one_build, abs=tolerance)


def test_each_hub_has_the_connectors_and_the_climb_of_one_build(networks):
    one_build, merged = (
        {
            (ids[edge["origin_id"]], ids[edge["destination_id"]]): edge[
                "elevation_gain"
            ]
            - edge["elevation_loss"]
            for ids in [network.external_node_ids]
            for edge_class in ("road_connector", "rail_connector")
            for edge in network.get_edges(edge_class=edge_class)
        }
        for network in networks
    )

    assert merged == pytest.approx(one_build, abs=1)


def test_a_port_that_reaches_the_sea_only_is_not_in_the_network(networks):
    # The port 2 in the middle of the sea has the number of a port that reaches a road
    one_build, merged = (
        {
            (node["latitude"], node["longitude"])
            for node in network.get_nodes(node_mode="port")
        }
        for network in networks
    )

    assert one_build == merged == {(0, 0.029), (0, 0.112), (0.001, -0.005)}


def test_each_external_id_of_a_merged_network_is_one_place(networks):
    _, merged = networks
    nodes = zip(merged.node_mode_ids, merged.external_node_ids, merged.nodes)
    places = set(nodes)

    assert len(places) == len({(mode, id_) for mode, id_, _ in places})


def test_a_bridge_climbs_nothing_when_the_elevation_of_one_end_is_unknown(
    folder, tmp_path
):
    files, options = _list_build_arguments(folder)
    for tile in ("N00E000", "S01E000"):
        write_elevation_tile(tmp_path, tile, [[5] * 11] * 11)
    for tile in ("N00W001", "S01W001"):
        write_elevation_tile(tmp_path, tile, [[-32768] * 11] * 11)
    options["cache_dir"] = tmp_path
    polygon_files = {region: folder / f"{region}.poly" for region in _REGIONS}
    region_files = [tmp_path / region for region in _REGIONS]
    for file in region_files:
        build_region_file(
            files, polygon_files, file.name, file, _METADATA, **options
        )

    merged = GeoGraph.load_from_scgraph(_merge(folder, region_files, "void.scgraph"))

    bridges = merged.get_edges(edge_class="motorway")
    assert {edge["elevation_gain"] for edge in bridges} == {0}


def test_the_order_of_the_region_files_does_not_change_the_merged_file(
    folder, region_files
):
    first = _merge(folder, region_files)
    second = _merge(folder, region_files[::-1], "second.scgraph")

    assert first.read_bytes() == second.read_bytes()


def test_a_merge_refuses_a_missing_region(folder, region_files):
    with pytest.raises(ValueError, match="one file for each of the regions"):
        _merge(folder, region_files[1:])


@pytest.mark.parametrize(
    "option", [{"add_elevations": False}, {"max_km_between_nodes": 5}]
)
def test_a_merge_refuses_regions_built_with_different_options(
    folder, region_files, option
):
    files, options = _list_build_arguments(folder)
    polygon_files = {region: folder / f"{region}.poly" for region in _REGIONS}
    other = folder / "other_east"
    options |= option
    build_region_file(files, polygon_files, "east", other, _METADATA, **options)

    with pytest.raises(ValueError, match="same build_options: 'east' has"):
        _merge(folder, [region_files[0], other, region_files[2]])


def test_the_regions_of_world_streets_cover_the_world_without_an_overlap():
    boxes = read_boxes().values()

    areas = [
        (north - south) * (east - west) for south, west, north, east in boxes
    ]
    assert sum(areas) == 180 * 360
    for (s1, w1, n1, e1), (s2, w2, n2, e2) in itertools.combinations(boxes, 2):
        assert n1 <= s2 or n2 <= s1 or e1 <= w2 or e2 <= w1


def test_a_merge_refuses_regions_cut_with_different_polygons(
    folder, region_files
):
    files, options = _list_build_arguments(folder)
    polygon_files = {region: folder / f"{region}.poly" for region in _REGIONS}
    larger = folder / "larger_west.poly"
    text = polygon_files["west"].read_text()
    larger.write_text(text.replace("-1 ", "-2 "))
    polygon_files["west"] = larger
    other = folder / "other_polygons"
    build_region_file(files, polygon_files, "east", other, _METADATA, **options)

    with pytest.raises(ValueError, match="same sha256_of_polygons"):
        _merge(folder, [region_files[0], other, region_files[2]])


def test_a_merge_keeps_the_components_of_min_node_count_of_component(
    folder, region_files
):
    merged = _merge(folder, region_files, "components.scgraph", 2)

    assert (0.02, 0.015) in GeoGraph.load_from_scgraph(merged).nodes


def test_a_merge_names_a_file_that_is_not_a_region_file(
    folder, region_files, networks
):
    with pytest.raises(ValueError, match="one.scgraph is not a region file"):
        _merge(folder, [*region_files, folder / "one.scgraph"])


def test_a_road_across_longitude_180_is_cut_at_this_longitude():
    west = RegionPolygon([[(-20, 170), (-20, 180), (-10, 180), (-10, 170)]])
    east = RegionPolygon([[(-20, -180), (-20, -170), (-10, -170), (-10, -180)]])
    road = [(1, (-16.8, 179.9)), (2, (-16.8, -179.9))]

    [part] = RegionCut([west, east], 0).cut_ways(
        [("road", None, None, road, 7)]
    )

    _, (latitude, longitude) = part[3][-1]
    assert latitude == pytest.approx(-16.8, abs=1e-3)
    assert abs(longitude) == pytest.approx(180)
