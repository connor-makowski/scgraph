"""The network files of the regions of a map.

The map has three regions, one beside the other: `west` (longitude below 0), `east` (from 0 to
0.1) and `island` (above 0.1). The ground rises to the east, by 1 m for each 0.001 degree.
"""

import json
import sqlite3
import struct
from collections import Counter

import pytest
from helpers import write_elevation_tile

from scgraph.network_model import network_file
from scgraph.pipelines import osm_region_multimodal
from scgraph.pipelines.region_files import build_region_file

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
}  # fmt: skip
_CYCLEWAY = {"highway": "cycleway", "foot": "yes"}
_FERRY = {"route": "ferry", "motor_vehicle": "yes"}
_WAYS = [
    ([5, 4, 3], {"highway": "primary"}),
    ([3, 2, 1, 6], {"highway": "primary"}),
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
]
_NO_LEFT_TURN = """<relation id="1" version="1">
<member type="way" ref="1" role="from"/><member type="node" ref="3" role="via"/>
<member type="way" ref="3" role="to"/>
<tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/></relation>"""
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
    return "\n".join([*lines, _NO_LEFT_TURN, "</osm>"])


def _list_corners(west, east):
    return [(west, -1), (east, -1), (east, 1), (west, 1), (west, -1)]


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
        "ports": "id,latitude,longitude,harbor_type,rail\n1,0,0.029,,1\n2,0,0.112,,0",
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


def test_two_region_files_hold_each_border_node(region_files):
    node_ids = Counter()
    for filename in region_files:
        arrays, _ = network_file.read(filename)
        node_ids.update(set(arrays["external_node_ids"]))

    assert {n for node_id, n in node_ids.items() if node_id > 2**50} == {2}
