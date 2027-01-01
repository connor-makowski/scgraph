"""A network built region by region, then merged, has the routes of one build.

A network that is too large for the memory of one build is built region by region. A "border node"
is a node that the build adds where a road crosses the border of a region. The road is cut there,
and each region keeps one half. Then the files of the regions are merged (`scgraph.pipelines.region_files`). These tests build a small map in both ways, and
compare the two networks.

The map has three regions, one beside the other. The sea covers the longitudes from 0.03 to 0.11:

| Region   | Longitudes     | What it has                                          |
|----------|----------------|------------------------------------------------------|
| `west`   | below 0        | the west half of a loop of roads                     |
| `east`   | from 0 to 0.1  | the east half of the loop, and a port on the sea     |
| `island` | above 0.1      | a few roads, a port and an airport                   |

The ground rises to the east, by 1 m for each 0.001 degree. So a wrong elevation at a border
changes the climb of a route.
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
from scgraph.pipelines.osm_world_streets import read_box_of_each_region
from scgraph.pipelines.region_files import build_region_file, merge_region_files
from scgraph.sources.osm.region_cut import RegionCut, RegionPolygon

pytest.importorskip("osmium")

PROFILES = ["car", "truck", "bike", "foot"]
# (latitude, longitude) of each node of OpenStreetMap, in 0.001 degree (about 111 m). A
# longitude below 0 is in `west`. Each group of nodes is one case that the cut could break
_NODES = {
    # The loop 1-2-3-4-5-6 crosses the border twice: between 2 and 3, and between 6 and 5
    1: (0, -20), 2: (0, -6), 3: (0, 7), 4: (0, 20), 5: (9, 20), 6: (9, -20),
    # A street from 2 to 3 that crosses the border three times, and a path from node 12
    11: (2, -1), 12: (3, 1), 13: (4, -1), 14: (5, 1), 15: (3, 3),
    # A bridge for bikes that goes along the border, and crosses it three times
    21: (-3, -0.5), 22: (-5, 0.5), 23: (-7, -0.5),
    # A street that leaves the loop at node 3. A car that arrives at 3 from the east may not
    # turn left into it. The car goes on to the west, and must not turn back at the border to
    # come to 3 from the other side
    31: (-9, 7), 32: (-9, 20),
    # A railway with two branches in the west
    41: (12, -15), 42: (12, -2), 43: (12, 15), 44: (15, -20), 45: (12, -20),
    # The roads of the island
    51: (0, 120), 52: (9, 120), 53: (9, 130),
    # A ferry from `west` to `east`, and one from `west` to `island`. Their ends are near
    # the nodes 1, 4, 6 and 52. The nodes 62 and 72 are at sea
    61: (0.1, -20.1), 62: (-20, 0.3), 63: (0.1, 20.1),
    71: (9.1, -20.1), 72: (30, 50), 73: (9.1, 120.1),
    # A road that nothing joins to the others: a component of two nodes
    81: (20, 15), 82: (20, 20),
    # A second street between 1 and 6, and a second one between 4 and 5. A graph has one edge
    # from a node to another, so the build adds a node in the middle of each street. Both
    # regions give the external id -1 to this node. The merge must not take them for one node
    101: (4, -23), 102: (4, 17),
    # A street from 111 to 114, which crosses the border between 112 and 113, and a side
    # street from 112 to 115. A car from 111 may not turn to 115 at 112, nor go on at 113. So
    # it turns back at 113, in the other region, and takes the side street from there
    111: (-12, -10), 112: (-12, -4), 113: (-12, 4), 114: (-12, 10), 115: (-18, -4),
}  # fmt: skip
_CYCLEWAY = {"highway": "cycleway", "foot": "yes"}
_ROAD_WITH_SPEED_LIMITS = {
    "highway": "primary",
    "maxspeed:forward": "50",
    "maxspeed:backward": "20",
}
_FERRY = {"route": "ferry", "motor_vehicle": "yes"}
# The nodes and the tags of each way. The first way has the id 1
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
# The id of the way before the turn, of the node of the turn, and of the way after it
_TURN_RESTRICTIONS = [
    (1, 3, 3, "no_left_turn"),
    (18, 112, 21, "no_right_turn"),
    (19, 113, 20, "no_straight_on"),
]
# The west and the east limit of each region, as longitudes in degrees
_REGIONS = {"west": (-1, 0), "east": (0, 0.1), "island": (0.1, 1)}
_CLASSES = "motorway primary residential cycleway ferry".split()
_METADATA = {"sources": osm_region_multimodal.SOURCE_TABLE}


def _write_osm():
    """The map as an OpenStreetMap file in XML."""
    lines = ['<osm version="0.6">']
    for node_id, (lat, lon) in _NODES.items():
        point = f'lat="{lat / 1000}" lon="{lon / 1000}"'
        lines.append(f'<node id="{node_id}" version="1" {point}/>')
    for way_id, (node_ids, tags) in enumerate(_WAYS, 1):
        lines.append(f'<way id="{way_id}" version="1">')
        lines += [f'<nd ref="{node_id}"/>' for node_id in node_ids]
        lines += [f'<tag k="{k}" v="{v}"/>' for k, v in tags.items()]
        lines.append("</way>")
    for relation_id, (*members, kind) in enumerate(_TURN_RESTRICTIONS, 1):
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
    """The rectangle of a region, as a closed line of (longitude, latitude) points."""
    # The node 72 of a ferry is at the latitude 0.03, north of every region. So no polygon
    # contains it, as for a node in the middle of the sea
    south, north = -0.025, 0.025
    return [
        (west, south),
        (east, south),
        (east, north),
        (west, north),
        (west, south),
    ]


@pytest.fixture(scope="module")
def source_folder(tmp_path_factory):
    """The sources of the pipeline, the `.poly` file of each region, and the elevations."""
    source_folder = tmp_path_factory.mktemp("sources")
    # The land is two rectangles. The sea is between them, from the longitude 0.03 to 0.11
    land = [
        {"geometry": {"type": "Polygon", "coordinates": [_list_corners(*ends)]}}
        for ends in [(-1, 0.03), (0.11, 1)]
    ]
    texts = {
        "osm.osm": _write_osm(),
        "land": json.dumps({"features": land}),
        "lakes": '{"features": []}',
        "rivers": '{"features": []}',
        # Three cases that come from the real tables:
        # - Two rows are one port. Both have the number 1 and the same place.
        # - Two ports have one number, 2. The first one is in the middle of the sea, far from
        #   any road. The second one is on the island.
        # - The port 3 is near the border of `west` and `east`. Its closest road is in `west`.
        "ports": "id,latitude,longitude,harbor_type,rail\n1,0,0.029,,1\n"
        "1,0,0.029,,0\n2,0,0.075,,0\n2,0,0.112,,0\n3,0.001,-0.005,,1",
        # The closest road of the airport 100 is in another region than the airport. The airport
        # 102 has no flight, so it is not in the network
        "airports": "id,latitude,longitude\n100,0.0025,-0.0005\n101,0.01,0.125\n102,0.001,0.02",
        "flights": "airport_a,airport_b\n100,101",
        "rail_terminals": "id,latitude,longitude\n200,0.011,0.0005",
    }
    for region, ends in _REGIONS.items():
        points = "\n".join(f"{x} {y}" for x, y in _list_corners(*ends))
        texts[f"{region}.poly"] = f"region\n1\n{points}\nEND\nEND\n"
    for name, text in texts.items():
        (source_folder / name).write_text(text)
    # The sea lanes are one line of three (longitude, latitude) points, in the binary format of a
    # GeoPackage file: a database with one row for each line
    sea_lane = (0.04, 0, 0.07, 0, 0.1, 0)
    wkb = struct.pack(">BII6d", 0, 2, 3, *sea_lane)
    with sqlite3.connect(source_folder / "sea") as database:
        database.execute('create table "type" (geometry blob, pass text)')
        row = (b"GP\x00\x02" + bytes(36) + wkb,)
        database.execute('insert into "type" values (?, null)', row)
    # Each tile covers one degree. Its elevations rise by 1,000 m from its west to its east
    for name, elevation_at_west_m in (("E000", 1000), ("W001", 0)):
        rows = [
            [elevation_at_west_m + 100 * column for column in range(11)]
        ] * 11
        write_elevation_tile(source_folder, f"N00{name}", rows)
        write_elevation_tile(source_folder, f"S01{name}", rows)
    return source_folder


def _list_build_arguments(source_folder):
    """The path of each source, and the options of a build. One build and the build of each
    region take the same ones."""
    names = ["land", "lakes", "rivers", "sea", "ports", "airports", "flights"]
    files = {
        name: str(source_folder / name) for name in [*names, "rail_terminals"]
    }
    options = {
        "travel_profiles": PROFILES,
        "classes": _CLASSES,
        "add_elevations": True,
        "load_speed_limits": True,
        "cache_dir": source_folder,
        "offline": True,
    }
    return {**files, "osm": str(source_folder / "osm.osm")}, options


@pytest.fixture(scope="module")
def region_files(source_folder):
    """The file of each region, in the order of `_REGIONS`."""
    files, options = _list_build_arguments(source_folder)
    polygon_files = {
        region: source_folder / f"{region}.poly" for region in _REGIONS
    }
    for region in _REGIONS:
        build_region_file(
            files,
            polygon_files,
            region,
            source_folder / region,
            _METADATA,
            **options,
        )
    return [source_folder / region for region in _REGIONS]


def _merge(source_folder, region_files, name="merged.scgraph", *options):
    """Merge region files into the file `name` of `source_folder`, and return its path."""
    files, _ = _list_build_arguments(source_folder)
    merge_region_files(
        region_files, files, source_folder / name, _METADATA, *options
    )
    return source_folder / name


@pytest.fixture(scope="module")
def one_build_and_merged_network(source_folder, region_files):
    """The network of one build, and the merged network."""
    files, options = _list_build_arguments(source_folder)
    network = osm_region_multimodal.build(files, **options)
    write_network(network, source_folder / "one.scgraph", _METADATA)
    one_build_and_merged_network = [
        GeoGraph.load_from_scgraph(str(filename))
        for filename in (
            source_folder / "one.scgraph",
            _merge(source_folder, region_files),
        )
    ]
    for network in one_build_and_merged_network:
        # A route with the least effort avoids the climbs: 10 m of climb or of descent count as
        # 1 km. So this metric also compares the elevations of the two networks
        network.create_metric(
            "effort",
            edge_weight_fn=lambda e: e["length"]
            + (e["elevation_gain"] + e["elevation_loss"]) / 10,
            off_graph_weight_per_km=1,
        )
        network.create_metric(
            "hours",
            edge_weight_fn=lambda e: e["length"]
            / (e["speed_limit_in_km_per_hour"] or 10),
            off_graph_weight_per_km=1,
        )
    return one_build_and_merged_network


def _find_weights_of_routes(network, travel_profile, metric):
    """Return the weight of the best route between each two places of the map, by pair of node
    ids. The weight is infinite when there is no route."""
    weights = {}
    node_ids_of_places = [1, 2, 3, 4, 5, 6, 12, 31, 51, 53, 111, 115]
    for origin_and_destination in itertools.permutations(node_ids_of_places, 2):
        points = [
            {"latitude": _NODES[i][0] / 1000, "longitude": _NODES[i][1] / 1000}
            for i in origin_and_destination
        ]
        try:
            route = network.get_route(
                *points, travel_profile=travel_profile, metric=metric
            )
            weights[origin_and_destination] = route["metric_weights"][metric]
        except PathNotFoundError:
            weights[origin_and_destination] = math.inf
    return weights


# The lengths are the same to 1 mm. The merged network reads the elevation at one more place, the
# border node, so its climbs can differ a little: 0.15 of effort is 1.5 m of climb
@pytest.mark.parametrize(
    "metric, tolerance", [("length", 1e-6), ("effort", 0.15), ("hours", 1e-6)]
)
@pytest.mark.parametrize("travel_profile", PROFILES)
def test_a_merged_network_has_the_routes_of_one_build(
    one_build_and_merged_network, travel_profile, metric, tolerance
):
    one_build, merged = (
        _find_weights_of_routes(network, travel_profile, metric)
        for network in one_build_and_merged_network
    )

    assert merged == pytest.approx(one_build, abs=tolerance)


def test_each_hub_has_the_connectors_and_the_climb_of_one_build(
    one_build_and_merged_network,
):
    # For each connector, by the external ids of its two ends: its climb minus its descent, in m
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
        for network in one_build_and_merged_network
    )

    assert merged == pytest.approx(one_build, abs=1)


def test_a_port_that_reaches_the_sea_only_is_not_in_the_network(
    one_build_and_merged_network,
):
    # Two ports have the number 2. One is in the middle of the sea, at (0, 0.075), and no road is
    # near it. The other one, at (0, 0.112), is on the island and reaches a road
    one_build, merged = (
        {
            (node["latitude"], node["longitude"])
            for node in network.get_nodes(node_mode="port")
        }
        for network in one_build_and_merged_network
    )

    assert one_build == merged == {(0, 0.029), (0, 0.112), (0.001, -0.005)}


def test_each_external_id_of_a_merged_network_is_one_place(
    one_build_and_merged_network,
):
    _, merged = one_build_and_merged_network
    # Several nodes can have one external id, when they are one junction: they have one place.
    # Each region gives the id -1 to a node that it adds, and these nodes have two places
    nodes = zip(merged.node_mode_ids, merged.external_node_ids, merged.nodes)
    ids_with_places = set(nodes)

    assert len(ids_with_places) == len(
        {(mode, external_id) for mode, external_id, _ in ids_with_places}
    )


def test_a_bridge_climbs_nothing_when_the_elevation_of_one_end_is_unknown(
    source_folder, tmp_path
):
    # The motorway from 6 to 5 is a bridge over the border. Its east end is at 5 m. The tiles of
    # the west have no data (-32768), so the elevation of its west end is unknown
    files, options = _list_build_arguments(source_folder)
    for tile in ("N00E000", "S01E000"):
        write_elevation_tile(tmp_path, tile, [[5] * 11] * 11)
    for tile in ("N00W001", "S01W001"):
        write_elevation_tile(tmp_path, tile, [[-32768] * 11] * 11)
    options["cache_dir"] = tmp_path
    polygon_files = {
        region: source_folder / f"{region}.poly" for region in _REGIONS
    }
    region_files = [tmp_path / region for region in _REGIONS]
    for file in region_files:
        build_region_file(
            files, polygon_files, file.name, file, _METADATA, **options
        )

    merged = GeoGraph.load_from_scgraph(
        _merge(source_folder, region_files, "void.scgraph")
    )

    bridges = merged.get_edges(edge_class="motorway")
    assert {edge["elevation_gain"] for edge in bridges} == {0}


def test_the_order_of_the_region_files_does_not_change_the_merged_file(
    source_folder, region_files
):
    first = _merge(source_folder, region_files)
    second = _merge(source_folder, region_files[::-1], "second.scgraph")

    assert first.read_bytes() == second.read_bytes()


def test_a_merge_refuses_a_missing_region(source_folder, region_files):
    with pytest.raises(ValueError, match="one file for each of the regions"):
        _merge(source_folder, region_files[1:])


@pytest.mark.parametrize(
    "option", [{"add_elevations": False}, {"max_km_between_nodes": 5}]
)
def test_a_merge_refuses_regions_built_with_different_options(
    source_folder, region_files, option
):
    files, options = _list_build_arguments(source_folder)
    polygon_files = {
        region: source_folder / f"{region}.poly" for region in _REGIONS
    }
    east_with_another_option = source_folder / "other_east"
    options |= option
    build_region_file(
        files,
        polygon_files,
        "east",
        east_with_another_option,
        _METADATA,
        **options,
    )

    with pytest.raises(ValueError, match="same build_options: 'east' has"):
        _merge(
            source_folder,
            [region_files[0], east_with_another_option, region_files[2]],
        )


def test_the_regions_of_world_streets_cover_the_world_without_an_overlap():
    boxes = read_box_of_each_region().values()

    areas = [
        (north - south) * (east - west) for south, west, north, east in boxes
    ]
    assert sum(areas) == 180 * 360
    for first_box, second_box in itertools.combinations(boxes, 2):
        first_south, first_west, first_north, first_east = first_box
        second_south, second_west, second_north, second_east = second_box
        assert (
            first_north <= second_south
            or second_north <= first_south
            or first_east <= second_west
            or second_east <= first_west
        )


def test_a_merge_refuses_regions_cut_with_different_polygons(
    source_folder, region_files
):
    # The region `east` is built a second time, beside a region `west` with another border
    files, options = _list_build_arguments(source_folder)
    polygon_files = {
        region: source_folder / f"{region}.poly" for region in _REGIONS
    }
    larger_west_polygon_file = source_folder / "larger_west.poly"
    text = polygon_files["west"].read_text()
    larger_west_polygon_file.write_text(text.replace("-1 ", "-2 "))
    polygon_files["west"] = larger_west_polygon_file
    east_with_another_west = source_folder / "other_polygons"
    build_region_file(
        files,
        polygon_files,
        "east",
        east_with_another_west,
        _METADATA,
        **options,
    )

    with pytest.raises(ValueError, match="same sha256_of_polygons"):
        _merge(
            source_folder,
            [region_files[0], east_with_another_west, region_files[2]],
        )


def test_a_merge_keeps_the_components_of_min_node_count_of_component(
    source_folder, region_files
):
    # The road 81-82 is a component of two nodes, and the merge keeps those of two nodes or more
    merged = _merge(source_folder, region_files, "components.scgraph", 2)

    assert (0.02, 0.015) in GeoGraph.load_from_scgraph(merged).nodes


def test_a_merge_names_a_file_that_is_not_a_region_file(
    source_folder, region_files, one_build_and_merged_network
):
    with pytest.raises(ValueError, match="one.scgraph is not a region file"):
        _merge(source_folder, [*region_files, source_folder / "one.scgraph"])


def test_a_road_across_longitude_180_is_cut_at_this_longitude():
    # A road of Fiji: from the longitude 179.9 to -179.9, which is 0.2 degree further east
    west = RegionPolygon([[(-20, 170), (-20, 180), (-10, 180), (-10, 170)]])
    east = RegionPolygon([[(-20, -180), (-20, -170), (-10, -170), (-10, -180)]])
    road = [(1, (-16.8, 179.9)), (2, (-16.8, -179.9))]

    [part] = RegionCut([west, east], 0).cut_ways(
        [("road", None, None, road, 7)]
    )

    # The part in `west` ends at the border node
    _, (latitude, longitude) = part[3][-1]
    assert latitude == pytest.approx(-16.8, abs=1e-3)
    assert abs(longitude) == pytest.approx(180)
