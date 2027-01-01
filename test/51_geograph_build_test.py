import contextlib
import hashlib
import importlib.metadata
import importlib.util
import json
import logging
import os
import platform
import random
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import sysconfig
import tempfile
import threading
import types
import typing
from array import array
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from helpers import (
    needs_a_user_other_than_root,
    build_main_roads,
    find_source,
    great_circle_km,
    write_elevation_tile,
)

from scgraph import GeoGraph, pipelines
from scgraph.infrastructure.files import download_file
from scgraph.network_assembly import assembly
from scgraph.network_model import network_file
from scgraph.network_model.edge_classes import CLASS_TABLE
from scgraph.pipelines.network_builder import (
    build_network_file,
    validate_built_network,
)
from scgraph.sources.osm import FERRIES, MAIN_ROADS
from scgraph.sources.osm import reader as osm
from scgraph.sources.osm.travel_profiles import read_travel_profile_table
from scgraph.sources.osm.way_filter import (
    build_way_filter,
    select_rail_with_class,
)
from scgraph.geometry.hilbert import get_hilbert_order
from scgraph.network_model.node_modes import build_node_mode_ids
from scgraph.pipelines import (
    eurostat_sea_lanes,
    osm_region_multimodal,
    validate_network,
)
from scgraph.pipelines import __main__ as command_line
from scgraph.pipelines.steps import step1_osm_sources
from scgraph.utils import get_line_path, has_cpp


def _sea_gpkg(lanes):
    """A GeoPackage of sea lanes as Eurostat stores them, as bytes. A lane is
    `(coordinates, passage)`. The coordinates are a flat list: longitude,
    latitude, longitude, latitude... The passage is the name of the Arctic
    passage that the lane belongs to, or None."""
    database = sqlite3.connect(":memory:")
    database.execute('create table "type" (geometry blob, pass text)')
    for xy, passage in lanes:
        # GeoPackage header with an envelope (left empty), then big-endian WKB
        wkb = struct.pack(f">BII{len(xy)}d", 0, 2, len(xy) // 2, *xy)
        database.execute('insert into "type" values (?, ?)', (b"GP\x00\x02" + bytes(36) + wkb, passage))  # fmt: skip
    return database.serialize()


# Two lines meeting at (0.01, 0) (lon, lat): 4 nodes, not read in Hilbert order
_LINES = [([0.02, 0, 0.01, 0, 0, 0], None), ([0.01, 0, 0.01, 0.01], None)]
_LINES_GPKG = _sea_gpkg(_LINES)
# The same lines, with the end of the first one moved from 0.02 to 0.03
_LINES_GPKG_WITH_A_MOVED_END = _sea_gpkg(
    [([0.03, 0, 0.01, 0, 0, 0], None), _LINES[1]]
)


def _polygons(*rings):
    return json.dumps(
        {"type": "FeatureCollection", "features": [
            {"type": "Feature", "geometry": {"type": "Polygon", "coordinates": [ring]}}
            for ring in rings
        ]}
    ).encode()  # fmt: skip


# Railways (read by the multimodal pipeline only): a line along longitude 0.012, tagged
# `oneway=yes`; a branch that crosses the road at its node at (0, 0); a siding, left out;
# a second track along longitude 0.011, joined to the line by a crossover only. The two
# nodes of the second track have ids of the size of the planet's, 32,768 apart.
# Hubs of the multimodal pipeline: the ports below, "Near" served by rail; two airfields
# near the road, with a flight each way; "Far field", 28 km from the road, with a flight to
# "North field"; "Lone field", near the road, without a flight; a rail terminal between
# the road and the railway.
# Roads: from (-0.01, 0) to (0.01, 0) through (-0.004, 0.001), its nodes not read in
# Hilbert order, and a 2-node fragment at (0.005, 0.024) (lat, lon). Land west of
# longitude 0.03, an island at longitude 0.08 to 0.12, a sea lane from (0, 0.2) to
# (0, 0.3). Ports: "Near" (2.2 km from the road, 0.7 km from the fragment) and the open
# roadstead "Anchorage" (3.3 km of water to the road) are joined to the road; "Island"
# (5.5 km of water to any road), "Inland" (14 km from water) and "Far" (on the coast,
# 27 km from the road) are not
_FILES = {
    "/lines.gpkg": _LINES_GPKG,
    "/roads.osm": b"""<osm version="0.6">
<node id="1" version="1" lat="0" lon="0"/>
<node id="2" version="1" lat="-0.01" lon="0"/>
<node id="3" version="1" lat="-0.004" lon="0.001"/>
<node id="4" version="1" lat="0.01" lon="0"/>
<node id="5" version="1" lat="0.004" lon="0.024"/>
<node id="6" version="1" lat="0.006" lon="0.024"/>
<way id="1" version="1"><nd ref="1"/><nd ref="3"/><nd ref="2"/><tag k="highway" v="primary"/></way>
<way id="2" version="1"><nd ref="1"/><nd ref="4"/><tag k="highway" v="primary"/></way>
<way id="3" version="1"><nd ref="5"/><nd ref="6"/><tag k="highway" v="primary"/></way>
<node id="11" version="1" lat="-0.008" lon="0.012"/>
<node id="12" version="1" lat="0" lon="0.012"/>
<node id="13" version="1" lat="0.008" lon="0.012"/>
<node id="14" version="1" lat="0.01" lon="0.015"/>
<way id="11" version="1"><nd ref="11"/><nd ref="12"/><nd ref="13"/><tag k="railway" v="rail"/><tag k="oneway" v="yes"/></way>
<way id="12" version="1"><nd ref="1"/><nd ref="12"/><tag k="railway" v="rail"/></way>
<way id="13" version="1"><nd ref="13"/><nd ref="14"/><tag k="railway" v="rail"/><tag k="service" v="siding"/></way>
<node id="12000000000" version="1" lat="-0.008" lon="0.011"/>
<node id="12000032768" version="1" lat="-0.004" lon="0.011"/>
<way id="14" version="1"><nd ref="12000000000"/><nd ref="12000032768"/><tag k="railway" v="rail"/></way>
<way id="15" version="1"><nd ref="11"/><nd ref="12000000000"/><tag k="railway" v="rail"/><tag k="service" v="crossover"/></way>
</osm>""",
    "/sea.gpkg": _sea_gpkg([([0.2, 0, 0.3, 0], None)]),
    "/land.geojson": _polygons(
        [[-1, -1], [0.03, -1], [0.03, 1], [-1, 1], [-1, -1]],
        [
            [0.08, -0.02],
            [0.12, -0.02],
            [0.12, 0.02],
            [0.08, 0.02],
            [0.08, -0.02],
        ],
    ),
    "/lakes.geojson": _polygons(),
    "/rivers.geojson": _polygons(),
    "/ports.csv": b"""id,name,latitude,longitude,harbor_type,rail
1,Near,0,0.02,Coastal (Natural),1
2,Anchorage,0.01,0.06,Open Roadstead,0
3,Island,0,0.1,Coastal (Natural),0
4,Inland,0,-0.1,River (Natural),0
5,Far,0.25,0.02,Coastal (Natural),0
""",
    "/airports.csv": b"""id,code,name,type,latitude,longitude,country
100,XXNF,North field,medium_airport,0.012,-0.004,XX
101,XXSF,South field,medium_airport,-0.012,0.004,XX
102,XXFF,Far field,medium_airport,0.25,-0.004,XX
103,XXLF,Lone field,medium_airport,0.012,0.004,XX
""",
    "/flights.csv": b"""airport_a,airport_b,flights
100,101,120
100,102,150
""",
    "/rail_terminals.csv": b"""id,name,kind,latitude,longitude
200,Yard,freight terminal,0.008,0.006
""",
}


def _build_tangled_lines_gpkg():
    """80 lines through 60 points, drawn at random with a fixed seed, as the
    bytes of a GeoPackage of sea lanes. The lines share points, so a node has
    several edges: the order in which a build writes them shows in the file."""
    rng = random.Random(3)
    points = [[rng.uniform(0, 0.3), rng.uniform(0, 0.3)] for _ in range(60)]
    lines = [rng.sample(points, rng.randint(2, 6)) for _ in range(80)]
    return _sea_gpkg(
        [([x for point in line for x in point], None) for line in lines]
    )


_FILES["/tangled_lines.gpkg"] = _build_tangled_lines_gpkg()


# Where the local server has each source of `osm_region_multimodal`
_LOCAL_SOURCES = {
    "osm": "/{region}.osm",
    "land": "/land.geojson",
    "lakes": "/lakes.geojson",
    "rivers": "/rivers.geojson",
    "sea": "/sea.gpkg",
    "ports": "/ports.csv",
    "airports": "/airports.csv",
    "flights": "/flights.csv",
    "rail_terminals": "/rail_terminals.csv",
}


class _Source(BaseHTTPRequestHandler):
    """The files of _FILES at their paths, and 404 for any other path."""

    served = []

    def do_GET(self):
        self.served.append(self.path)
        if self.path not in _FILES:
            self.send_error(404)
            return
        data = _FILES[self.path]
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def _local_server(handler=_Source):
    """Serve the sources from a local server, and give its base URL."""
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    ).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def source(monkeypatch):
    """The base URL of a local server for the sources. `_Source.served` lists
    the paths that the test has requested."""
    monkeypatch.setattr(_Source, "served", [])
    with _local_server() as url:
        yield url


@pytest.fixture
def sea_lanes_are_the_local_lines(source, monkeypatch):
    """The `eurostat_sea_lanes` pipeline downloads /lines.gpkg of the local server
    in place of its online source. The fixture gives the URL of that file. The
    network of these two lines has 4 nodes."""
    url = f"{source}/lines.gpkg"
    monkeypatch.setitem(
        find_source(eurostat_sea_lanes, "sea_lanes"), "url", url
    )
    return url


def test_build_geograph_downloads_and_builds_a_network_once(
    tmp_path, sea_lanes_are_the_local_lines
):
    first = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)
    second = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    assert len(first.nodes) == 4
    assert second.graph_object.graph == first.graph_object.graph
    assert _Source.served == ["/lines.gpkg"]  # the second call is local


def test_build_geograph_numbers_the_nodes_along_the_hilbert_curve(
    tmp_path, sea_lanes_are_the_local_lines
):
    # The lines of /lines.gpkg list their points in another order.
    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    assert get_hilbert_order(geo.nodes) == list(range(len(geo.nodes)))


def _build_file(*arguments, **keywords):
    """Build a network with `GeoGraph.build_geograph`, or find it in the cache, and
    return the path of its network file."""
    return GeoGraph.build_geograph(*arguments, **keywords).scgraph_file


# The header of a network file says what built the network. The tests below
# read the header of the network built from the local lines.
@pytest.fixture
def network_file_info(tmp_path, sea_lanes_are_the_local_lines):
    built_file = _build_file("eurostat_sea_lanes", cache_dir=tmp_path)
    return GeoGraph.get_scgraph_info(built_file)


def test_a_network_file_records_what_built_it_and_from_which_sources(
    network_file_info, sea_lanes_are_the_local_lines
):
    source = find_source(eurostat_sea_lanes, "sea_lanes")
    first_line_of_pipeline_docstring = eurostat_sea_lanes.__doc__.split("\n")[0]

    assert network_file_info["pipeline"] == {
        "name": "eurostat_sea_lanes",
        "regions": None,
        "version": eurostat_sea_lanes.PIPELINE_VERSION,
    }
    assert first_line_of_pipeline_docstring in network_file_info["description"]
    assert network_file_info["node_order"] == "hilbert"
    software = network_file_info["software"]
    assert software["backend"] == ("cpp" if has_cpp() else "python")
    assert software["platform"].startswith(sysconfig.get_platform())
    assert software["scgraph"] == importlib.metadata.version("scgraph")
    # The record has no version: this file does not date its data.
    assert network_file_info["sources"] == [
        {
            "name": "sea_lanes",
            "url": sea_lanes_are_the_local_lines,
            "sha256": hashlib.sha256(_LINES_GPKG).hexdigest(),
            "bytes": len(_LINES_GPKG),
            "credit": source["credit"],
            "license": "EUPL-1.2",
            "license_url": source["license_url"],
        }
    ]
    assert network_file_info["data_up_to"] is None  # no source has a version
    # The credit line to cite
    assert network_file_info["attribution"] == f"{source['credit']} (EUPL-1.2)"


# A build writes the row of `length` as every reader and `save_as_scgraph` do
def test_a_built_file_describes_its_lengths_as_a_saved_file_does(
    network_file_info,
):
    assert network_file_info["metrics"] == [{"name": "length", "units": "km"}]


# The math functions of the C library decide the last bit of a length. Two
# builds give the same file only with the same C library.
@pytest.mark.skipif(
    not platform.libc_ver()[0],
    reason="Python does not know the C library of this platform",
)
def test_network_file_names_the_c_library_of_the_platform(network_file_info):
    library, version = platform.libc_ver()

    assert network_file_info["software"]["platform"].endswith(
        f" {library} {version}"
    )


# The time of the download is the only clock time of a build. It stays out of
# the network file, so that the same sources give the same file.
def test_download_time_is_in_cache_json_and_not_in_the_network_file(
    tmp_path, network_file_info
):
    cache_json = tmp_path / "networks" / "eurostat_sea_lanes" / "cache.json"
    download_time = json.loads(cache_json.read_text())["downloaded"]

    assert download_time not in json.dumps(network_file_info)


def test_a_built_network_is_a_folder_with_cache_json_and_the_file_it_names(
    tmp_path, sea_lanes_are_the_local_lines
):
    built_file = Path(_build_file("eurostat_sea_lanes", cache_dir=tmp_path))

    folder = tmp_path / "networks" / "eurostat_sea_lanes"
    cache_json = json.loads((folder / "cache.json").read_text())
    assert cache_json["file"] == built_file.name
    assert {p.name for p in folder.iterdir()} == {"cache.json", built_file.name}
    # The file is named by the SHA-256 of its content. A network file starts
    # with 8 bytes that mark its format and 32 bytes of digest. The digest
    # covers the rest of the file.
    content = built_file.read_bytes()[40:]
    assert built_file.name == hashlib.sha256(content).hexdigest() + ".scgraph"
    # Backup tools skip a folder with this file. The signature comes from
    # the Cache Directory Tagging Specification.
    tag = (tmp_path / "networks" / "CACHEDIR.TAG").read_text()
    assert tag.startswith("Signature: 8a477f597d28d172789f06886806bc55")


def test_list_geograph_cache_does_not_count_a_network_without_its_file(
    tmp_path, sea_lanes_are_the_local_lines
):
    built_file = Path(_build_file("eurostat_sea_lanes", cache_dir=tmp_path))
    built_file.unlink()

    assert GeoGraph.list_geograph_cache(cache_dir=tmp_path) == []


def _cut_short(file):
    file.write_bytes(file.read_bytes()[:100])


# A file cut short stands for every file that scgraph cannot read: a damaged
# file, or a file in the format of another version of scgraph.
@pytest.mark.parametrize(
    "damage",
    [Path.unlink, _cut_short],
    ids=["its file is missing", "its file cannot be read"],
)
def test_build_geograph_builds_again_a_network_without_a_readable_file(
    tmp_path, sea_lanes_are_the_local_lines, damage
):
    built_file = Path(_build_file("eurostat_sea_lanes", cache_dir=tmp_path))
    damage(built_file)

    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    assert len(geo.nodes) == 4
    assert _Source.served == ["/lines.gpkg"] * 2


# The tests below state when `build_geograph` may download. The argument
# `offline=True` forbids it, and so does SCGRAPH_OFFLINE=1 in the
# environment when the argument is not given. Another value of the variable
# leaves the choice to the argument.
@pytest.mark.parametrize(
    "scgraph_offline, offline",
    [("0", True), ("1", None)],
    ids=["offline=True", "SCGRAPH_OFFLINE=1"],
)
def test_a_network_that_is_not_in_the_cache_is_refused_without_a_download(
    tmp_path,
    sea_lanes_are_the_local_lines,
    monkeypatch,
    scgraph_offline,
    offline,
):
    monkeypatch.setenv("SCGRAPH_OFFLINE", scgraph_offline)

    # The message names the two ways to forbid the download.
    with pytest.raises(
        FileNotFoundError,
        match=r"offline=True \(or SCGRAPH_OFFLINE=1\)",
    ):
        GeoGraph.build_geograph(
            "eurostat_sea_lanes",
            cache_dir=tmp_path,
            offline=offline,
        )

    assert _Source.served == []


def test_scgraph_offline_loads_a_cached_network_without_a_request(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    assert len(geo.nodes) == 4
    assert _Source.served == ["/lines.gpkg"]  # the first build only


def test_offline_false_builds_despite_scgraph_offline(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    geo = GeoGraph.build_geograph(
        "eurostat_sea_lanes", cache_dir=tmp_path, offline=False
    )

    assert len(geo.nodes) == 4
    assert _Source.served == ["/lines.gpkg"]


def test_rebuild_is_refused_when_scgraph_offline_forbids_the_download(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    with pytest.raises(ValueError, match="SCGRAPH_OFFLINE"):
        GeoGraph.build_geograph(
            "eurostat_sea_lanes", cache_dir=tmp_path, rebuild=True
        )

    assert _Source.served == ["/lines.gpkg"]  # the first build only


def test_offline_refuses_a_cached_network_that_cannot_be_read(
    tmp_path, sea_lanes_are_the_local_lines
):
    built_file = Path(_build_file("eurostat_sea_lanes", cache_dir=tmp_path))
    _cut_short(built_file)

    with pytest.raises(ValueError, match="can't be read"):
        GeoGraph.build_geograph(
            "eurostat_sea_lanes", cache_dir=tmp_path, offline=True
        )

    assert _Source.served == ["/lines.gpkg"]  # the first build only


def test_a_failed_download_leaves_the_cached_network_and_says_how_to_load_it(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)
    # The server now answers 404 for the source.
    monkeypatch.delitem(_FILES, "/lines.gpkg")

    with pytest.raises(requests.HTTPError, match="offline=True"):
        GeoGraph.build_geograph(
            "eurostat_sea_lanes", cache_dir=tmp_path, rebuild=True
        )

    cached = GeoGraph.build_geograph(
        "eurostat_sea_lanes", cache_dir=tmp_path, offline=True
    )
    assert len(cached.nodes) == 4


def test_a_download_that_stops_leaves_no_file_at_its_name(tmp_path):
    class StoppedDownload(BaseHTTPRequestHandler):
        """A server that announces 100 bytes, sends 10 and closes the connection."""

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "100")
            self.end_headers()
            self.wfile.write(b"0123456789")

        def log_message(self, *args):
            pass

    with (
        _local_server(StoppedDownload) as url,
        pytest.raises(requests.RequestException),
    ):
        download_file(f"{url}/roads.osm", tmp_path / "roads.osm")

    # A later run that finds `roads.osm` would read the start of a file
    assert list(tmp_path.iterdir()) == []


def _lines_pipeline(source, build=eurostat_sea_lanes.build, expected_km=2.22):
    """A pipeline module of one's own, cached as "lines". It builds the network of
    /lines.gpkg. Its validation case is the route between the ends of the first
    line, (0, 0) and (0, 0.02) (lat, lon): 0.02 degree of the equator, 2.22 km. The
    validation fails for another `expected_km`."""
    module = types.ModuleType("my_pipelines.lines")
    module.SOURCE_TABLE = [
        {
            **eurostat_sea_lanes.SOURCE_TABLE[0],
            "url": f"{source}/lines.gpkg",
        }
    ]
    module.PIPELINE_VERSION, module.build = 1, build
    module.VALIDATION = {
        "cases": [
            {
                "id": "end_to_end",
                "kind": "route_lengths",
                "origin": (0, 0),
                "destination": (0, 0.02),
                "reference": expected_km,
                "tolerance": None,
            }
        ]
    }
    return module


def _build_and_validate_file(pipeline, cache_dir, **keywords):
    """Build a network file and check its validation cases before caching it."""

    def check(file):
        validate_built_network(
            GeoGraph.load_from_scgraph(file), pipeline=pipeline
        )

    return build_network_file(
        None,
        None,
        cache_dir,
        pipeline=pipeline,
        check_built_file_fn=check,
        **keywords,
    )


def test_build_file_caches_a_network_that_passes_its_validation(
    tmp_path, source
):
    pipeline = _lines_pipeline(source)

    built_file = _build_and_validate_file(pipeline=pipeline, cache_dir=tmp_path)

    cached = GeoGraph.build_geograph(
        pipeline=pipeline, cache_dir=tmp_path, offline=True
    )
    assert len(cached.nodes) == 4
    assert built_file.startswith(str(tmp_path / "networks" / "lines"))


def test_build_file_does_not_cache_a_network_that_fails_its_validation(
    tmp_path, source
):
    # No route of this network is 100 km long
    pipeline = _lines_pipeline(source, expected_km=100)

    with pytest.raises(RuntimeError, match="validation failed for lines"):
        _build_and_validate_file(pipeline=pipeline, cache_dir=tmp_path)

    assert not (tmp_path / "networks" / "lines").exists()


def test_a_failed_validation_leaves_the_network_of_an_earlier_build_cached(
    tmp_path, source, monkeypatch
):
    earlier_file = _build_file(
        pipeline=_lines_pipeline(source), cache_dir=tmp_path
    )
    earlier_bytes = Path(earlier_file).read_bytes()
    # The source has changed since, and the network it gives fails its validation
    monkeypatch.setitem(_FILES, "/lines.gpkg", _LINES_GPKG_WITH_A_MOVED_END)
    failing = _lines_pipeline(source, expected_km=100)

    with pytest.raises(RuntimeError, match="validation failed for lines"):
        _build_and_validate_file(
            pipeline=failing, cache_dir=tmp_path, rebuild=True
        )

    cached_file = _build_file(
        pipeline=failing, cache_dir=tmp_path, offline=True
    )
    assert cached_file == earlier_file
    assert Path(cached_file).read_bytes() == earlier_bytes


def test_validate_checks_a_cached_network_without_building_it_again(
    tmp_path, source
):
    _build_file(pipeline=_lines_pipeline(source), cache_dir=tmp_path)
    # The same pipeline, with a case that its network fails
    failing = _lines_pipeline(source, expected_km=100)

    with pytest.raises(RuntimeError, match="validation failed for lines"):
        _build_and_validate_file(
            pipeline=failing, cache_dir=tmp_path, offline=True
        )

    assert _Source.served == ["/lines.gpkg"]  # the first build only


def _fail_to_build(files):
    raise RuntimeError("build failed")


def test_a_failed_build_keeps_its_sources_for_the_next_build(tmp_path, source):
    broken = _lines_pipeline(source, build=_fail_to_build)
    with pytest.raises(RuntimeError, match="build failed"):
        GeoGraph.build_geograph(pipeline=broken, cache_dir=tmp_path)

    repaired = _lines_pipeline(source)
    geo = GeoGraph.build_geograph(pipeline=repaired, cache_dir=tmp_path)

    assert len(geo.nodes) == 4
    assert _Source.served == ["/lines.gpkg"]  # downloaded once


def test_rebuild_downloads_the_sources_again_after_a_failed_build(
    tmp_path, source
):
    broken = _lines_pipeline(source, build=_fail_to_build)
    with pytest.raises(RuntimeError, match="build failed"):
        GeoGraph.build_geograph(pipeline=broken, cache_dir=tmp_path)

    repaired = _lines_pipeline(source)
    GeoGraph.build_geograph(pipeline=repaired, cache_dir=tmp_path, rebuild=True)

    assert _Source.served == ["/lines.gpkg"] * 2


# After an upgrade, the files of a failed build may follow the old rules. The
# next build starts from an empty work folder and downloads the sources again.
def test_a_build_of_the_next_pipeline_version_does_not_resume_a_failed_build(
    tmp_path, source
):
    broken = _lines_pipeline(source, build=_fail_to_build)
    with pytest.raises(RuntimeError, match="build failed"):
        GeoGraph.build_geograph(pipeline=broken, cache_dir=tmp_path)

    next_version = _lines_pipeline(source)
    next_version.PIPELINE_VERSION = 2
    GeoGraph.build_geograph(pipeline=next_version, cache_dir=tmp_path)

    assert _Source.served == ["/lines.gpkg"] * 2


def test_a_build_refuses_a_work_folder_of_the_caller_that_another_version_left(
    tmp_path, source
):
    broken = _lines_pipeline(source, build=_fail_to_build)
    work_dir = tmp_path / "work"
    with pytest.raises(RuntimeError, match="build failed"):
        _build_file(
            pipeline=broken, cache_dir=tmp_path / "cache", work_dir=work_dir
        )

    next_version = _lines_pipeline(source)
    next_version.PIPELINE_VERSION = 2
    with pytest.raises(RuntimeError, match="rebuild=True"):
        _build_file(
            pipeline=next_version,
            cache_dir=tmp_path / "cache",
            work_dir=work_dir,
        )


def test_a_build_refuses_a_work_folder_that_holds_files_of_the_caller(
    tmp_path, source
):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "thesis.txt").touch()

    with pytest.raises(RuntimeError, match="but no scgraph_work.json"):
        _build_file(
            pipeline=_lines_pipeline(source),
            cache_dir=tmp_path / "cache",
            work_dir=work_dir,
            rebuild=True,
        )

    assert (work_dir / "thesis.txt").is_file()


# A caller may link the work folder to a folder on a larger disk.
@pytest.mark.skipif(
    sys.platform == "win32", reason="a link needs a privilege on Windows"
)
def test_rebuild_downloads_again_when_the_work_folder_is_a_link(
    tmp_path, source
):
    pipeline = _lines_pipeline(source)
    (tmp_path / "disk").mkdir()
    work_dir = tmp_path / "work"
    work_dir.symlink_to(tmp_path / "disk")
    _build_file(pipeline=pipeline, cache_dir=tmp_path, work_dir=work_dir)

    _build_file(
        pipeline=pipeline, cache_dir=tmp_path, work_dir=work_dir, rebuild=True
    )

    assert _Source.served == ["/lines.gpkg"] * 2


# The work folder of a build with options is inside the one of the build without
# options.
def test_a_build_keeps_the_sources_of_a_failed_build_with_other_options(
    tmp_path, source
):
    def build(files, *, fails=False):
        return (
            _fail_to_build(files) if fails else eurostat_sea_lanes.build(files)
        )

    pipeline = _lines_pipeline(source, build=build)
    pipeline.OPTIONS = ("fails",)
    failing = {"pipeline": pipeline, "pipeline_options": {"fails": True}}
    with pytest.raises(RuntimeError, match="build failed"):
        _build_file(**failing, cache_dir=tmp_path)

    _build_file(pipeline=pipeline, cache_dir=tmp_path)

    with pytest.raises(RuntimeError, match="build failed"):
        _build_file(**failing, cache_dir=tmp_path)
    assert _Source.served == ["/lines.gpkg"] * 2  # once for each set of options


def test_a_build_refuses_a_second_build_of_the_same_network_meanwhile(
    tmp_path, source
):
    messages = []

    def build_during_the_first_build(files):
        with pytest.raises(RuntimeError) as refusal:
            _build_file(pipeline=_lines_pipeline(source), cache_dir=tmp_path)
        messages.append(str(refusal.value))
        return eurostat_sea_lanes.build(files)

    _build_file(
        pipeline=_lines_pipeline(source, build=build_during_the_first_build),
        cache_dir=tmp_path,
    )

    assert messages[0].startswith("Another call builds this network now")


# Without this refusal, the first network is built from the sources of the second.
def test_a_build_refuses_the_work_folder_that_another_build_uses_now(
    tmp_path, source
):
    work_dir = tmp_path / "work"
    messages = []

    def build_another_network_during_the_first_build(files):
        with pytest.raises(RuntimeError) as refusal:
            _build_file(
                "eurostat_sea_lanes",
                cache_dir=tmp_path / "cache",
                work_dir=work_dir,
                rebuild=True,
            )
        messages.append(str(refusal.value))
        return eurostat_sea_lanes.build(files)

    _build_file(
        pipeline=_lines_pipeline(
            source, build=build_another_network_during_the_first_build
        ),
        cache_dir=tmp_path / "cache",
        work_dir=work_dir,
    )

    assert messages[0].startswith("Another build uses this work_dir now")


# rebuild=True empties the work folder, and the built networks with it.
def test_a_build_refuses_a_work_folder_that_holds_the_cache(tmp_path, source):
    with pytest.raises(ValueError, match="holds the cache directory"):
        _build_file(
            pipeline=_lines_pipeline(source),
            cache_dir=tmp_path / "work" / "cache",
            work_dir=tmp_path / "work",
        )


# A mounted disk behaves so: the build can empty its folder, but not remove it.
@needs_a_user_other_than_root
def test_rebuild_empties_a_work_folder_that_it_cannot_remove(tmp_path, source):
    pipeline = _lines_pipeline(source)
    work_dir = tmp_path / "disk" / "work"
    _build_file(
        pipeline=pipeline, cache_dir=tmp_path / "cache", work_dir=work_dir
    )
    (tmp_path / "disk").chmod(0o555)

    try:
        _build_file(
            pipeline=pipeline,
            cache_dir=tmp_path / "cache",
            work_dir=work_dir,
            rebuild=True,
        )
    finally:
        (tmp_path / "disk").chmod(0o755)

    assert _Source.served == ["/lines.gpkg"] * 2


def test_a_build_keeps_its_files_in_the_work_folder_that_the_caller_gives(
    tmp_path, source
):
    def build_with_a_step_file(files, *, work_dir=None):
        Path(work_dir, "step_file").touch()
        return eurostat_sea_lanes.build(files)

    pipeline = _lines_pipeline(source, build=build_with_a_step_file)
    work_dir = tmp_path / "work"

    _build_file(
        pipeline=pipeline, cache_dir=tmp_path / "cache", work_dir=work_dir
    )

    # The runner removes its own work folder after a build, not the caller's
    assert (work_dir / "step_file").is_file()


# /dev/shm is a disk in memory on Linux. A file cannot be renamed from one disk
# to another: it must be copied.
@pytest.mark.skipif(
    not Path("/dev/shm").is_dir()
    or Path("/dev/shm").stat().st_dev
    == Path(tempfile.gettempdir()).stat().st_dev,
    reason="needs a second disk at /dev/shm",
)
def test_a_build_works_in_a_folder_on_another_disk_than_the_cache(
    tmp_path, source
):
    with tempfile.TemporaryDirectory(dir="/dev/shm") as work_dir:
        _build_file(
            pipeline=_lines_pipeline(source),
            cache_dir=tmp_path,
            work_dir=work_dir,
        )

    cached = GeoGraph.build_geograph(
        pipeline=_lines_pipeline(source),
        cache_dir=tmp_path,
        offline=True,
    )
    assert len(cached.nodes) == 4


# A cached network is built again when its pipeline has another
# PIPELINE_VERSION. The module of the next version has the same name and the
# same source: only its version differs.
def test_build_geograph_builds_again_for_another_pipeline_version(
    tmp_path, source
):
    GeoGraph.build_geograph(
        pipeline=_lines_pipeline(source), cache_dir=tmp_path
    )
    next_version = _lines_pipeline(source)
    next_version.PIPELINE_VERSION = 2

    GeoGraph.build_geograph(pipeline=next_version, cache_dir=tmp_path)
    GeoGraph.build_geograph(pipeline=next_version, cache_dir=tmp_path)

    assert _Source.served == ["/lines.gpkg"] * 2  # once for each version


def test_offline_loads_a_network_of_another_pipeline_version(tmp_path, source):
    GeoGraph.build_geograph(
        pipeline=_lines_pipeline(source), cache_dir=tmp_path
    )
    next_version = _lines_pipeline(source)
    next_version.PIPELINE_VERSION = 2

    # The warning names the two versions, and points at the line of the caller.
    with pytest.warns(
        UserWarning, match="pipeline version 1, now 2;"
    ) as caught:
        geo = GeoGraph.build_geograph(
            pipeline=next_version, cache_dir=tmp_path, offline=True
        )

    (warning,) = [w for w in caught if "pipeline version" in str(w.message)]
    assert warning.filename == __file__
    assert len(geo.nodes) == 4
    assert _Source.served == ["/lines.gpkg"]  # the first build only


def test_a_new_build_replaces_the_network_file_of_the_earlier_build(
    tmp_path, source, monkeypatch
):
    pipeline = _lines_pipeline(source)
    earlier_file = Path(_build_file(pipeline=pipeline, cache_dir=tmp_path))
    # The source has changed since. The new network has another content,
    # so its file has another name.
    monkeypatch.setitem(_FILES, "/lines.gpkg", _LINES_GPKG_WITH_A_MOVED_END)

    new_file = Path(
        _build_file(pipeline=pipeline, cache_dir=tmp_path, rebuild=True)
    )

    folder = tmp_path / "networks" / "lines"
    assert new_file != earlier_file
    assert {p.name for p in folder.iterdir()} == {"cache.json", new_file.name}


def test_a_pipeline_module_gives_the_last_part_of_its_name_to_its_network(
    tmp_path, source
):
    pipeline = _lines_pipeline(source)  # the module my_pipelines.lines

    geo = GeoGraph.build_geograph(pipeline=pipeline, cache_dir=tmp_path)

    assert geo.metadata["pipeline"]["name"] == "lines"


# A pipeline of one's own may have classes that scgraph does not know. Here the
# two lines of /lines.gpkg are canals: every edge has row 0 of the table of the
# pipeline.
def test_the_file_of_a_pipeline_with_its_own_classes_table_names_those_classes(
    tmp_path, source
):
    def build_canals(files):
        arrays = eurostat_sea_lanes.build_sea_lane_arrays(files)
        arrays["edge_class_ids"] = array(
            "B", bytes(len(arrays["edge_destination_node_ids"]))
        )
        return arrays, [{"name": None}], [canal], None

    canal = {"name": "canal", "edge_mode": "inland_water"}
    pipeline = _lines_pipeline(source, build=build_canals)

    file = _build_file(pipeline=pipeline, cache_dir=tmp_path)

    assert GeoGraph.get_scgraph_info(file)["classes"] == [canal]


def test_a_pipeline_module_named_like_a_built_in_network_is_refused(tmp_path):
    # Its network would take the place of the network of scgraph in the cache.
    namesake = types.ModuleType("my_pipelines.eurostat_sea_lanes")

    with pytest.raises(ValueError, match="Invalid pipeline module name"):
        GeoGraph.build_geograph(pipeline=namesake, cache_dir=tmp_path)


# The same sources must give the same network file in every process, so
# that a file can be checked against another build. The tests below build in
# child processes, as separate users do. A child takes the URL of the local
# server, its cache folder, the name of the network, its region or "", the
# backend ("pure python" hides the C++ extension from the child), and where
# the local server has each source of `osm_region_multimodal`.
_BUILD_IN_A_CHILD_PROCESS = """
import sys
import json
server, cache_dir, name, region, backend, local_sources = sys.argv[1:]
if backend == "pure python":
    sys.modules["scgraph.cpp"] = None  # importing the extension now fails
from scgraph import GeoGraph
from scgraph.pipelines import eurostat_sea_lanes, osm_region_multimodal
eurostat_sea_lanes.SOURCE_TABLE[0]["url"] = server + "/tangled_lines.gpkg"
paths = json.loads(local_sources)
for row in osm_region_multimodal.SOURCE_TABLE:
    if row["name"] in paths:
        row["url"] = server + paths[row["name"]]
GeoGraph.build_geograph(
    name, regions=[region] if region else None, cache_dir=cache_dir
)
"""


def _build_in_a_child_process(
    source, cache_dir, name, region, hash_seed, backend="installed"
):
    """Build the network into `cache_dir` in a new Python process, and return
    the path of its network file. `hash_seed` sets the order in which the
    child iterates over its sets."""
    cache_dir.mkdir()
    subprocess.run(
        [
            sys.executable,
            "-c",
            _BUILD_IN_A_CHILD_PROCESS,
            source,
            str(cache_dir),
            name,
            region or "",
            backend,
            json.dumps(_LOCAL_SOURCES),
        ],
        env={**os.environ, "PYTHONHASHSEED": hash_seed},
        check=True,
        timeout=120,
        cwd=cache_dir,  # so that the child imports the installed scgraph
    )
    folder = cache_dir / "networks" / name / (region or "")
    return folder / json.loads((folder / "cache.json").read_text())["file"]


# The two kinds of pipeline. eurostat_sea_lanes returns a GeoGraph, which scgraph
# then writes to a network file. osm_region_multimodal returns the arrays of the
# network file: its region "roads" is the file /roads.osm of the local server.
_NETWORKS_OF_BOTH_KINDS = [
    pytest.param("eurostat_sea_lanes", None, id="eurostat_sea_lanes"),
    pytest.param(
        "osm_region_multimodal",
        "roads",
        id="osm_region_multimodal",
        marks=pytest.mark.skipif(
            importlib.util.find_spec("osmium") is None,
            reason="osmium is not installed",
        ),
    ),
]


@pytest.mark.parametrize("name, region", _NETWORKS_OF_BOTH_KINDS)
def test_a_network_built_twice_from_the_same_sources_is_the_same_file(
    tmp_path, source, name, region
):
    first = _build_in_a_child_process(
        source, tmp_path / "first", name, region, hash_seed="1"
    )
    second = _build_in_a_child_process(
        source, tmp_path / "second", name, region, hash_seed="2"
    )

    assert first.read_bytes() == second.read_bytes()


# The pure-Python build and the C++ build give the same nodes, and the same
# edges with the same lengths. The order of the edges of a node may differ.
@pytest.mark.parametrize("name, region", _NETWORKS_OF_BOTH_KINDS)
def test_a_network_built_in_pure_python_is_the_same_graph(
    tmp_path, source, name, region
):
    installed_file = _build_in_a_child_process(
        source, tmp_path / "installed", name, region, hash_seed="1"
    )
    pure_python_file = _build_in_a_child_process(
        source,
        tmp_path / "pure_python",
        name,
        region,
        hash_seed="2",
        backend="pure python",
    )

    info = GeoGraph.get_scgraph_info(str(pure_python_file))
    assert info["software"]["backend"] == "python"
    installed = GeoGraph.load_from_scgraph(str(installed_file))
    pure_python = GeoGraph.load_from_scgraph(str(pure_python_file))
    assert pure_python.nodes == installed.nodes
    assert list(pure_python.external_node_ids) == list(
        installed.external_node_ids
    )
    assert pure_python.graph_object.graph == installed.graph_object.graph


def test_build_geograph_names_a_region_geofabrik_does_not_have(
    tmp_path, source, monkeypatch
):
    pytest.importorskip("osmium")  # checked before the download
    for name, path in _LOCAL_SOURCES.items():
        monkeypatch.setitem(
            find_source(osm_region_multimodal, name), "url", source + path
        )
    # The local server has the file /west.osm, and no file /nowhere.osm
    with pytest.raises(ValueError, match="The region 'nowhere' has no source"):
        GeoGraph.build_geograph(
            "osm_region_multimodal",
            regions=["west", "nowhere"],
            cache_dir=str(tmp_path),
        )
    # The small sources were downloaded before the extract. No network is built.
    kinds = {
        entry["kind"] for entry in GeoGraph.list_geograph_cache(str(tmp_path))
    }
    assert "built" not in kinds


# The strait has roads and ferries, and no railway.
def test_a_region_without_a_railway_builds_without_rail_nodes(
    tmp_path, source, monkeypatch
):
    pytest.importorskip("osmium")
    for name, path in _LOCAL_SOURCES.items():
        monkeypatch.setitem(
            find_source(osm_region_multimodal, name), "url", source + path
        )

    # With the option `add_elevations`, the build reads the tiles of the strait: the
    # tiles around (0, 0), so that no build downloads a tile. Their ground is at
    # 40 m on the meridian 0, and rises 100 m for each tenth of a degree away
    # from it, so that a port and the road node of its connector differ.
    for name in ("N00E000", "S01E000"):
        rising_east = [[40 + 100 * column for column in range(11)]] * 11
        write_elevation_tile(tmp_path, name, rising_east)
    for name in ("N00W001", "S01W001"):
        rising_west = [[40 + 100 * (10 - column) for column in range(11)]] * 11
        write_elevation_tile(tmp_path, name, rising_west)
    strait = GeoGraph.build_geograph(
        "osm_region_multimodal",
        regions=["strait"],
        pipeline_options={"travel_profiles": ["car"], "add_elevations": True},
        cache_dir=tmp_path,
    )

    assert _points_of(strait, "rail") == []
    # The road nodes 1, 2, 3, 5 and 4 of the strait. Node 2 stays a node: it
    # joins a road to a ferry, which are two classes. Ferry 6 joins the nodes 1
    # and 2, as road 1 does. Each of its two directions is split at node 41.
    assert _points_of(strait, "road") == [
        [0, 0],
        [0, 0.01],
        [0, 0.06],
        [0, 0.065],
        [0, 0.07],
        [0.01, 0.005],
        [0.01, 0.005],
    ]
    # The file holds the elevations. The road node at longitude 0.06 has the
    # elevation of its ground, a node of a sea lane is at sea level, and a port
    # has the elevation of the road node that its connector joins.
    arrays, _ = network_file.read(strait.scgraph_file)
    assert set(network_file.ELEVATION_ARRAYS) <= set(arrays)
    modes = _get_node_mode_names(strait)
    elevations = strait.get_node_elevations()
    assert elevations[strait.nodes.index((0, 0.06))] == 100
    assert {elevations[i] for i, mode in enumerate(modes) if mode == "sea"} == {
        0
    }
    assert {
        elevations[port] - elevations[road]
        for port, mode in enumerate(modes)
        if mode == "port"
        for road in strait.graph[port]
        if modes[road] == "road"
    } == {0}


# From the command line, a network is built into the cache without being loaded, and
# the path of its file is printed; build_geograph then loads that file
def test_build_command_builds_the_file_build_geograph_loads(
    tmp_path, source, monkeypatch, capsys
):
    monkeypatch.setitem(
        find_source(eurostat_sea_lanes, "sea_lanes"),
        "url",
        f"{source}/lines.gpkg",
    )
    command_line.main(["eurostat_sea_lanes", "--cache-dir", str(tmp_path)])
    path = capsys.readouterr().out.strip()
    folder = tmp_path / "networks" / "eurostat_sea_lanes"
    assert path == str(
        folder / json.loads((folder / "cache.json").read_text())["file"]
    )
    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=str(tmp_path))
    assert _Source.served == ["/lines.gpkg"]  # loaded, not built again
    assert len(geo.nodes) == 4


def test_build_command_with_validate_stops_when_a_case_fails(
    tmp_path, sea_lanes_are_the_local_lines, capsys, source, monkeypatch
):
    # The case `every_sea_lane` downloads three maps. The test gives it local files.
    for name in ("land", "lakes", "rivers"):
        monkeypatch.setitem(
            find_source(osm_region_multimodal, name),
            "url",
            source + _LOCAL_SOURCES[name],
        )
    # The two lines of the local source join no port of the cases of the pipeline
    with pytest.raises(SystemExit) as stop:
        command_line.main(
            ["eurostat_sea_lanes", "--cache-dir", str(tmp_path), "--validate"]
        )

    assert stop.value.code == 2
    assert "validation failed for eurostat_sea_lanes" in capsys.readouterr().err


def test_build_command_offline_leaves_out_the_case_that_needs_a_download(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)
    monkeypatch.setattr("requests.get", None)  # any download fails at once

    # The command stops, because the other cases of the pipeline fail: the local source
    # has two lines only
    with (
        pytest.warns(UserWarning, match="every_sea_lane is not checked"),
        pytest.raises(SystemExit),
    ):
        command_line.main(
            ["eurostat_sea_lanes", "--cache-dir", str(tmp_path)]
            + ["--validate", "--offline"]
        )


# A source's own download hook is called for that source only, and its record says
# what identifies the source, in place of the downloaded file's sha256 and size
def test_build_geograph_calls_the_download_hook_of_a_source(tmp_path):
    calls = []

    def stream(url, filename):
        calls.append(url)
        with open(filename, "wb") as file:
            file.write(_LINES_GPKG)
        return {"bytes": 10**11, "md5": "0" * 32}

    module = types.ModuleType("my_pipelines.streamed")
    url = "https://planet.example/lines.gpkg"
    module.SOURCE_TABLE = [
        {
            **eurostat_sea_lanes.SOURCE_TABLE[0],
            "url": url,
            "download": stream,
        }
    ]
    module.PIPELINE_VERSION, module.build = 1, eurostat_sea_lanes.build
    module.download = lambda url, filename: pytest.fail("module's hook called")
    geo = GeoGraph.build_geograph(pipeline=module, cache_dir=str(tmp_path))
    (record,) = geo.metadata["sources"]
    assert calls == [url] and "sha256" not in record
    assert (record["bytes"], record["md5"]) == (10**11, "0" * 32)


def test_list_buildable_geographs_matches_the_names_build_geograph_takes():
    listing = GeoGraph.list_buildable_geographs()
    names = [n["name"] for n in listing]
    annotation = typing.get_type_hints(GeoGraph.build_geograph)["name"]
    literal = typing.get_args(annotation)[0]  # Literal[...] | None
    assert (
        names
        == list(pipelines.BUILDABLE_NETWORKS)
        == list(typing.get_args(literal))
    )


# Two roads on the two sides of a strait, and five ferries. Each node is
# (latitude, longitude). Road 1 joins nodes 1 and 2 on the west side. Road 2
# runs 3, 5, 4 on the east side.
# - Ferry 3 runs 10, 11, 3. Node 10 is 0.6 km from node 2, and node 3 is on
#   road 2. Its route is 6.7 km long.
# - Ferry 4 runs from 0.1 km off node 2 to 0.1 km off node 3 in 5.3 km. It is
#   closed to cars.
# - Ferry 5 ends 0.2 km from node 3 and starts at node 30, 3.6 km from the
#   closest road node. Its route is 4.2 km long.
# - Ferry 6 runs from 0.1 km off node 1 to 0.1 km off node 2 in 2.3 km. Road 1
#   joins the same nodes in 1.1 km.
# - Ferry 7 is a shuttle train for cars (`route=shuttle_train`, as in the
#   Channel Tunnel), read as a ferry. It runs from node 5, in the middle of
#   road 2, to node 50. Node 50 is 0.6 km from node 1.
_STRAIT_NODES = {
    1: (0, 0), 2: (0, 0.01), 3: (0, 0.06), 4: (0, 0.07), 5: (0, 0.065),
    10: (0, 0.015), 11: (0.02, 0.035), 50: (0.005, 0),
    20: (0, 0.011), 21: (0, 0.059),
    30: (0.025, 0.03), 31: (0, 0.058),
    40: (0.001, 0), 41: (0.01, 0.005), 42: (0.001, 0.01),
}  # fmt: skip
_STRAIT_WAYS = {
    1: ([1, 2], 'k="highway" v="primary"'),
    2: ([3, 5, 4], 'k="highway" v="trunk"'),
    3: ([10, 11, 3], 'k="route" v="ferry"'),
    4: ([20, 21], 'k="route" v="ferry"/><tag k="motor_vehicle" v="no"'),
    5: ([30, 31], 'k="route" v="ferry"'),
    6: ([40, 41, 42], 'k="route" v="ferry"'),
    7: ([5, 50], 'k="route" v="shuttle_train"'),
}


def _build_strait_osm():
    """The strait as the bytes of an OSM file, its nodes sorted by id."""
    lines = [
        f'<node id="{node}" version="1" lat="{latitude}" lon="{longitude}"/>'
        for node, (latitude, longitude) in sorted(_STRAIT_NODES.items())
    ]
    for way, (nodes, tags) in _STRAIT_WAYS.items():
        refs = "".join(f'<nd ref="{node}"/>' for node in nodes)
        lines.append(f'<way id="{way}" version="1">{refs}<tag {tags}/></way>')
    return ('<osm version="0.6">' + "\n".join(lines) + "</osm>").encode()


_FILES["/strait.osm"] = _build_strait_osm()


def _main_roads_pipeline(server):
    """A pipeline module of one's own, cached as "main_roads". It builds the main
    roads and the vehicle ferries of the file /{region}.osm of the local server,
    with the steps of `osm_region_multimodal` (`helpers.build_main_roads`). Its
    select functions give no class."""
    module = types.ModuleType("my_pipelines.main_roads")
    module.SOURCE_TABLE = [
        {
            "name": "roads",
            **step1_osm_sources.GEOFABRIK,
            "url": f"{server}/{{region}}.osm",
        }
    ]
    module.PIPELINE_VERSION, module.build = 1, build_main_roads
    module.download = step1_osm_sources.download
    return module


def _strait_km(*nodes):
    """The length of the line through these nodes of the strait."""
    places = [_STRAIT_NODES[node] for node in nodes]
    return sum(great_circle_km(a, b) for a, b in zip(places, places[1:]))


@pytest.fixture(scope="module")
def strait_network(tmp_path_factory):
    """The network that the pipeline of main roads builds from the strait. The
    local server stands for Geofabrik: the region "strait" is its file
    /strait.osm.

    The build keeps the nodes 1, 3, 4 and 5. It contracts node 2, which only
    joins road 1 to ferry 3.
    """
    pytest.importorskip("osmium")
    with _local_server() as server:
        return GeoGraph.build_geograph(
            pipeline=_main_roads_pipeline(server),
            regions=["strait"],
            cache_dir=tmp_path_factory.mktemp("strait"),
        )


def _by_osm_ids(geograph, rows):
    """The values of `rows`, a list of one dict per node, as one dict. Its
    keys are the pairs (OSM id of the origin, OSM id of the destination)."""
    osm_ids = list(geograph.external_node_ids)
    return {
        (osm_ids[u], osm_ids[v]): value
        for u, row in enumerate(rows)
        for v, value in row.items()
    }


def test_a_car_ferry_joins_the_road_nodes_closest_its_two_ends(strait_network):
    edges = _by_osm_ids(strait_network, strait_network.graph_object.graph)
    shapes = _by_osm_ids(strait_network, strait_network.intermediate_nodes)

    # From node 1: road 1 to node 2, then ferry 3. The ferry counts for the
    # length of its drawing: the straight line from node 2 to node 10, then
    # its route to node 3. A build that kept ferry 4, 5 or 6 by mistake would
    # give another length. Ferry 4 is closed to cars, and ferry 5 starts far
    # from any road: both are shorter than ferry 3. Ferry 6 is longer than
    # road 1, which joins the same nodes.
    assert edges[(1, 3)] == pytest.approx(_strait_km(1, 2, 10, 11, 3))
    # After node 2, the drawing goes to the start of ferry 3, then along it.
    assert shapes[(1, 3)] == [_STRAIT_NODES[node] for node in (2, 10, 11)]


def test_a_ferry_that_starts_inside_a_road_cuts_the_road_at_that_node(
    strait_network,
):
    edges = _by_osm_ids(strait_network, strait_network.graph_object.graph)

    # Node 5 is a middle point of road 2 and the start of ferry 7. The ferry
    # joins it to node 1, the road node closest its other end: its drawing
    # ends with the straight line from node 50 to node 1.
    assert edges[(5, 1)] == pytest.approx(_strait_km(5, 50, 1))
    assert edges[(3, 5)] == pytest.approx(_strait_km(3, 5))


# With a work folder, the build keeps the pieces of the ways in files and
# not in memory.
def test_ferries_are_attached_the_same_way_with_a_work_folder(tmp_path):
    pytest.importorskip("osmium")
    strait_file = tmp_path / "strait.osm"
    strait_file.write_bytes(_FILES["/strait.osm"])

    built_in_memory = build_main_roads({"roads": str(strait_file)})
    built_in_files = build_main_roads(
        {"roads": str(strait_file)}, work_dir=str(tmp_path / "work")
    )

    assert built_in_files == built_in_memory


# The way filters of `osm_region_multimodal` give the class of each way. The
# fixture of that pipeline has no ferry. So this test runs the two steps of a
# build that cut the ways of the strait and store them.
def test_a_ferry_edge_and_a_shuttle_train_edge_have_their_own_classes(tmp_path):
    pytest.importorskip("osmium")
    strait_file = tmp_path / "strait.osm"
    strait_file.write_bytes(_FILES["/strait.osm"])
    select_roads, select_ferries, tag_keys = build_way_filter(
        MAIN_ROADS + FERRIES, read_travel_profile_table(["car"])
    )
    pieces = osm.build_way_pieces(
        str(strait_file),
        {"road": select_roads},
        tag_keys,
        max_km_between_nodes=2,
        ferry_selects={"road": select_ferries},
    )
    graph = assembly.build_graph_from_pieces(pieces["road"])

    ids, node_first_edge_ids = (
        graph["external_node_ids"],
        graph["node_first_edge_ids"],
    )
    class_names = {
        (ids[u], ids[graph["edge_destination_node_ids"][edge]]): (
            CLASS_TABLE[graph["edge_class_ids"][edge]]["name"]
        )
        for u in range(len(ids))
        for edge in range(node_first_edge_ids[u], node_first_edge_ids[u + 1])
    }
    # Road 1 joins the nodes 1 and 2. Ferry 3 joins the nodes 2 and 3. The
    # shuttle train 7 joins the nodes 5 and 1.
    assert class_names[1, 2] == "primary"
    assert class_names[2, 3] == "ferry"
    assert class_names[5, 1] == "shuttle_train"


# `osm_extract_ways` builds the ways of some classes of one extract. The caller
# gives the address of the extract and the classes as options. The local server
# stands for a server of extracts: the strait is its file /strait.osm. Road 1 of
# the strait is a primary road, and road 2 is a trunk road.
def _strait_options(source, classes):
    return {"url": f"{source}/strait.osm", "classes": classes}


def _classes_of_the_strait_network(source, cache_dir, classes):
    """The classes of the edges of the network that `osm_extract_ways` builds
    from the strait for these classes."""
    network = GeoGraph.build_geograph(
        "osm_extract_ways",
        pipeline_options=_strait_options(source, classes),
        cache_dir=cache_dir,
    )
    return {edge["edge_class"] for edge in network.get_edges()}


def test_the_cache_keeps_one_network_for_each_set_of_options(source, tmp_path):
    pytest.importorskip("osmium")
    _classes_of_the_strait_network(source, tmp_path, ["trunk"])

    # A second set of options gets a network of its own, built from a download
    # of its own.
    assert _classes_of_the_strait_network(source, tmp_path, ["primary"]) == {
        "primary"
    }
    downloads_of_the_two_builds = list(_Source.served)
    # A call with the first options loads the first network, without a download.
    assert _classes_of_the_strait_network(source, tmp_path, ["trunk"]) == {
        "trunk"
    }
    assert _Source.served == downloads_of_the_two_builds


# The strait has no secondary road. The pipeline reads the file as
# `GeoGraph.load_from_osm` does, with the same log.
def test_osm_extract_ways_logs_the_classes_that_have_no_edge(
    source, tmp_path, caplog
):
    pytest.importorskip("osmium")
    with caplog.at_level(logging.INFO, logger="scgraph"):
        _classes_of_the_strait_network(
            source, tmp_path, ["primary", "secondary"]
        )

    assert [
        record.levelname
        for record in caplog.records
        if "no edge of the classes ['secondary']" in record.getMessage()
    ] == ["INFO"]


@pytest.mark.parametrize(
    "options_written_another_way",
    [
        # `travel_profiles` is ["car"] by default
        {"classes": ["primary", "trunk"], "travel_profiles": ["car"]},
        # The same classes in another order, in a tuple
        {"classes": ("trunk", "primary")},
    ],
)
def test_the_same_options_written_another_way_find_the_same_build(
    source, tmp_path, options_written_another_way
):
    pytest.importorskip("osmium")
    _classes_of_the_strait_network(source, tmp_path, ["primary", "trunk"])
    downloads_of_the_build = list(_Source.served)

    GeoGraph.build_geograph(
        "osm_extract_ways",
        pipeline_options={
            "url": f"{source}/strait.osm",
            **options_written_another_way,
        },
        cache_dir=tmp_path,
    )

    assert _Source.served == downloads_of_the_build


@pytest.mark.parametrize(
    "wrong_options, message",
    [
        # `clases` is a typing mistake for the name of the option
        pytest.param({"clases": ["trunk"]}, "clases", id="unknown option"),
        # The address is not a string
        pytest.param({"url": 5}, "string", id="address not a string"),
        # The address does not end as an extract. Nothing listens at this
        # address, so a download would raise another error.
        pytest.param(
            {"url": "http://127.0.0.1:9/strait.zip"},
            "osm.pbf",
            id="address with another ending",
        ),
        # A misspelt class: the message gives the closest name
        pytest.param(
            {"classes": ["trunk", "residental"]},
            "residential",
            id="misspelt class",
        ),
        # A misspelt travel profile: the message gives the closest name
        pytest.param(
            {"travel_profiles": ["trucks"]},
            "did you mean 'truck'",
            id="misspelt travel profile",
        ),
    ],
)
def test_a_wrong_option_is_refused_before_any_download(
    source, tmp_path, wrong_options, message
):
    options = {**_strait_options(source, ["trunk"]), **wrong_options}

    with pytest.raises(ValueError, match=message):
        GeoGraph.build_geograph(
            "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
        )

    assert _Source.served == []


def test_an_add_elevations_option_that_is_not_a_bool_is_refused(
    source, tmp_path
):
    # The command line gives this string for `--option add_elevations=yes`. The
    # string is true for Python, so the network would get elevations.
    options = {**_strait_options(source, ["trunk"]), "add_elevations": "yes"}

    with pytest.raises(TypeError, match="add_elevations must be a bool"):
        GeoGraph.build_geograph(
            "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
        )

    assert _Source.served == []


def _build_elevation_network_in_cache(source, tmp_path, monkeypatch):
    pytest.importorskip("osmium")
    # The ground rises 10 m for each 0.1 degree to the east
    rising_to_the_east = [[10 * column for column in range(11)]] * 11
    write_elevation_tile(tmp_path, "N00E000", rising_to_the_east)
    options = {**_strait_options(source, ["primary"]), "add_elevations": True}
    GeoGraph.build_geograph(
        "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
    )
    # Offline and without the tile, a read of a tile would raise.
    shutil.rmtree(tmp_path / "elevation")
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")
    return options


def test_a_network_built_with_add_elevations_keeps_its_elevations(
    source, tmp_path, monkeypatch
):
    options = _build_elevation_network_in_cache(source, tmp_path, monkeypatch)
    road_1 = GeoGraph.build_geograph(
        "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
    )
    # Road 1 climbs 1 m from node 1, at 0 E, to node 2, at 0.01 E
    gains = [edge["elevation_gain"] for edge in road_1.get_edges()]
    assert sorted(gains) == [0, pytest.approx(1)]
    # The file credits the elevation tiles
    sources = GeoGraph.get_scgraph_info(road_1.scgraph_file)["sources"]
    assert "elevation" in [source["name"] for source in sources]


# A primary road climbs from node 1 to node 2, 0.004 degree north, and comes
# back down to node 3. Nodes 1 and 3 are its two ends, on the equator.
_FILES["/hill.osm"] = b"""<osm version="0.6">
<node id="1" version="1" lat="0" lon="0"/>
<node id="2" version="1" lat="0.004" lon="0.0005"/>
<node id="3" version="1" lat="0" lon="0.001"/>
<way id="1" version="1"><nd ref="1"/><nd ref="2"/><nd ref="3"/><tag k="highway" v="primary"/><tag k="maxspeed" v="70"/></way>
</osm>"""


def test_osm_extract_ways_gives_the_speed_limits_that_its_option_asks_for(
    source, tmp_path
):
    pytest.importorskip("osmium")
    options = {"url": f"{source}/hill.osm", "load_speed_limits": True}

    hill = GeoGraph.build_geograph(
        "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
    )

    assert [
        edge["speed_limit_in_km_per_hour"] for edge in hill.get_edges()
    ] == [70, 70]


def test_the_roads_of_a_region_have_the_speed_limits_that_the_option_asks_for(
    source, tmp_path, monkeypatch
):
    pytest.importorskip("osmium")
    for name, path in _LOCAL_SOURCES.items():
        monkeypatch.setitem(
            find_source(osm_region_multimodal, name), "url", source + path
        )

    hill = GeoGraph.build_geograph(
        "osm_region_multimodal",
        regions=["hill"],
        pipeline_options={"load_speed_limits": True},
        cache_dir=tmp_path,
    )

    roads = hill.get_edges(edge_class="primary")
    assert [edge["speed_limit_in_km_per_hour"] for edge in roads] == [70, 70]


def test_a_network_built_without_shapes_has_the_elevations_of_its_shapes(
    source, tmp_path
):
    pytest.importorskip("osmium")
    # The ground rises 1,000 m for each 0.1 degree to the north: 40 m at node 2
    rising_to_the_north = [[1000 * (10 - row)] * 11 for row in range(11)]
    write_elevation_tile(tmp_path, "N00E000", rising_to_the_north)
    options = {
        "url": f"{source}/hill.osm",
        "load_shapes": False,
        "add_elevations": True,
    }

    hill = GeoGraph.build_geograph(
        "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
    )

    # Each way, the road climbs 40 m to node 2, then goes down 40 m
    gains = [edge["elevation_gain"] for edge in hill.get_edges()]
    assert gains == [pytest.approx(40, abs=1)] * 2


def test_build_geograph_lazy_copies_options_dict(source, tmp_path, monkeypatch):
    options = _build_elevation_network_in_cache(source, tmp_path, monkeypatch)
    mutable_options = dict(options)
    lazy_road = GeoGraph.build_geograph(
        "osm_extract_ways",
        pipeline_options=mutable_options,
        cache_dir=tmp_path,
        lazy=True,
    )
    mutable_options["add_elevations"] = False
    assert lazy_road.has_elevations


def test_a_network_is_refused_without_its_required_option(tmp_path):
    # `osm_extract_ways` needs `url`, the address of its extract
    with pytest.raises(ValueError, match="url"):
        GeoGraph.build_geograph(
            "osm_extract_ways",
            pipeline_options={"classes": ["trunk"]},
            cache_dir=tmp_path,
        )


def test_a_failed_build_with_options_keeps_its_downloaded_extract(
    source, tmp_path
):
    pytest.importorskip("osmium")
    # The strait has no secondary and no tertiary road: `build` keeps no way and
    # fails, after the download. The classes are a tuple, which the record of a
    # build stores as a list.
    options = _strait_options(source, ("secondary", "tertiary"))
    with pytest.raises(ValueError, match="No way of"):
        GeoGraph.build_geograph(
            "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
        )
    downloads_of_the_first_call = list(_Source.served)

    with pytest.raises(ValueError, match="No way of"):
        GeoGraph.build_geograph(
            "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
        )

    assert _Source.served == downloads_of_the_first_call


def test_a_pipeline_is_refused_when_its_options_are_not_parameters_of_its_build(
    source, tmp_path
):
    pipeline = _lines_pipeline(source)
    # `build` of this pipeline has no parameter `simplify`
    pipeline.OPTIONS = ("simplify",)

    with pytest.raises(ValueError, match="simplify"):
        GeoGraph.build_geograph(pipeline=pipeline, cache_dir=tmp_path)

    assert _Source.served == []


def test_a_built_network_records_its_options(source, tmp_path):
    pytest.importorskip("osmium")
    options = _strait_options(source, ["trunk"])
    trunk_roads = GeoGraph.build_geograph(
        "osm_extract_ways", pipeline_options=options, cache_dir=tmp_path
    )

    header = GeoGraph.get_scgraph_info(trunk_roads.scgraph_file)
    (cached,) = GeoGraph.list_geograph_cache(cache_dir=tmp_path)

    assert header["pipeline"]["options"] == options
    assert cached["options"] == options


def test_list_buildable_geographs_gives_the_options_of_a_network():
    rows = {row["name"]: row for row in GeoGraph.list_buildable_geographs()}
    row = rows["osm_extract_ways"]

    assert row["required_options"] == ["url"]
    # The defaults of `GeoGraph.load_from_osm`, and no elevation
    assert row["option_defaults"] == {
        "travel_profiles": ["car"],
        "travel_profile_rules": None,
        "classes": None,
        "max_km_between_nodes": 2,
        "min_node_count_of_component": None,
        "load_shapes": True,
        "load_speed_limits": False,
        "add_elevations": False,
    }
    # `osm_region_multimodal` reads the main roads and the ferries by default
    assert rows["osm_region_multimodal"]["option_defaults"] == {
        "travel_profiles": ["car", "truck", "bike"],
        "travel_profile_rules": None,
        "classes": sorted(MAIN_ROADS + FERRIES),
        "max_km_between_nodes": 2,
        "min_node_count_of_component": None,
        "load_speed_limits": False,
        "add_elevations": False,
    }


def test_build_command_takes_the_options_of_a_network(source, tmp_path, capsys):
    pytest.importorskip("osmium")

    command_line.main(
        [
            "osm_extract_ways",
            "--option",
            f"url={source}/strait.osm",
            "--option",
            'classes=["trunk"]',
            "--cache-dir",
            str(tmp_path),
        ]
    )

    trunk_roads = GeoGraph.load_from_scgraph(capsys.readouterr().out.strip())
    assert {edge["edge_class"] for edge in trunk_roads.get_edges()} == {"trunk"}


def _build_coast_network(tmp_path, region="roads"):
    """The network that `osm_region_multimodal` builds from the coast that the
    comment above `_FILES` describes: the road, the railways, the sea lane and
    the hubs. The local server stands for every source. The OSM file is served
    as a Geofabrik extract: a PBF whose header gives the time of its data. The
    region "roads" is the file /roads.osm.pbf. Another region has the roads and
    the railways of its own file.
    """
    pipeline = osm_region_multimodal
    paths = {**_LOCAL_SOURCES, "osm": "/{region}.osm.pbf"}
    osmium = pytest.importorskip("osmium")
    xml, pbf = tmp_path / f"{region}.osm", tmp_path / f"{region}.osm.pbf"
    xml.write_bytes(_FILES[f"/{region}.osm"])
    header = osmium.io.Header()
    header.set("osmosis_replication_timestamp", "2026-11-06T20:21:43Z")
    with osmium.SimpleWriter(str(pbf), header=header) as writer:
        for entity in osmium.FileProcessor(str(xml)):
            writer.add(entity)
    with _local_server() as server, pytest.MonkeyPatch.context() as patch:
        patch.setitem(_FILES, f"/{region}.osm.pbf", pbf.read_bytes())
        for name, path in paths.items():
            patch.setitem(find_source(pipeline, name), "url", server + path)
        return GeoGraph.build_geograph(
            "osm_region_multimodal", regions=[region], cache_dir=tmp_path
        )


@pytest.fixture(scope="module")
def coast_cache(tmp_path_factory):
    """The cache folder that holds the network of the coast, for the region
    "roads"."""
    cache_dir = tmp_path_factory.mktemp("coast")
    _build_coast_network(cache_dir)
    return cache_dir


@pytest.fixture(scope="module")
def coast_network(coast_cache):
    return GeoGraph.build_geograph(
        "osm_region_multimodal",
        regions=["roads"],
        cache_dir=coast_cache,
        offline=True,
    )


# A port is beside a road without a way out. The port "Near" of the coast is at (0, 0.02),
# and node 3 is the closest road node.
#
#   node 1 <---- way 4 ---- node 4
#     |                       ^
#     | way 1               way 3
#     | (two ways)            |
#   node 2 ----- way 2 ---> node 3    port Near
#
# At node 4, the turn from way 3 into way 4 is forbidden. So a trip that arrives at node 3
# goes on to node 4 and stops there. The port must join node 1 or node 2.
_FILES["/forbidden-turn.osm"] = b"""<osm version="0.6">
<node id="1" version="1" lat="0.01" lon="0"/>
<node id="2" version="1" lat="-0.01" lon="0"/>
<node id="3" version="1" lat="0" lon="0.015"/>
<node id="4" version="1" lat="0.005" lon="0.01"/>
<way id="1" version="1"><nd ref="1"/><nd ref="2"/><tag k="highway" v="primary"/></way>
<way id="2" version="1"><nd ref="2"/><nd ref="3"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/></way>
<way id="3" version="1"><nd ref="3"/><nd ref="4"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/></way>
<way id="4" version="1"><nd ref="4"/><nd ref="1"/><tag k="highway" v="primary"/><tag k="oneway" v="yes"/></way>
<relation id="1" version="1"><member type="way" ref="3" role="from"/><member type="node" ref="4" role="via"/><member type="way" ref="4" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="no_straight_on"/></relation>
</osm>"""


def test_a_port_beside_a_forbidden_turn_has_a_round_trip_by_road(tmp_path):
    network = _build_coast_network(tmp_path, region="forbidden-turn")

    result = validate_network(
        network,
        [{"id": "every_hub", "kind": "every_hub", "travel_profile": "car"}],
    )

    assert result.is_success, result.failures


# The select functions of the pipeline of main roads give no class.
def test_a_pipeline_whose_selects_give_no_class_builds_no_edge_classes(
    tmp_path, source
):
    pytest.importorskip("osmium")
    path = _build_file(
        pipeline=_main_roads_pipeline(source),
        regions=["strait"],
        cache_dir=tmp_path,
    )

    arrays, metadata = network_file.read(path)

    assert "edge_class_ids" not in arrays
    assert "classes" not in metadata


# Two neighbouring regions, as two Geofabrik extracts. Each node is (latitude,
# longitude). Way 2 crosses the border between the nodes 2 and 3: each extract
# holds it whole, with its two nodes. Way 1 runs 1, 6, 2 in the west, and way 3
# runs 3, 5, 4 in the east. Each has a bend, so that a route that snaps to its
# end without it is shorter.
_BORDER_NODES = {
    1: (0.01, -0.02), 2: (0, -0.01), 3: (0, 0.01), 4: (-0.01, 0.02),
    5: (-0.01, 0.01), 6: (0.01, -0.01),
}  # fmt: skip


def _build_region_osm(node_ids, ways):
    """The OSM file of a region, as bytes: the nodes of `node_ids` of
    `_BORDER_NODES`, then the primary roads of `ways`, each `(way id, node ids)`.
    The nodes, then the ways, come by increasing id, as in a Geofabrik extract.
    """
    lines = [
        f'<node id="{node}" version="1" lat="{latitude}" lon="{longitude}"/>'
        for node, (latitude, longitude) in _BORDER_NODES.items()
        if node in node_ids
    ]
    for way, nodes in ways:
        refs = "".join(f'<nd ref="{node}"/>' for node in nodes)
        lines.append(
            f'<way id="{way}" version="1">{refs}<tag k="highway" v="primary"/></way>'
        )
    return ('<osm version="0.6">' + "\n".join(lines) + "</osm>").encode()


_FILES["/west.osm"] = _build_region_osm(
    {1, 2, 3, 6}, [(1, [1, 6, 2]), (2, [2, 3])]
)
_FILES["/east.osm"] = _build_region_osm(
    {2, 3, 4, 5}, [(2, [2, 3]), (3, [3, 5, 4])]
)


@pytest.fixture(scope="module")
def border_network(tmp_path_factory):
    """The network that the pipeline of main roads builds from the regions "west"
    and "east": the local server has their files /west.osm and /east.osm."""
    pytest.importorskip("osmium")
    with _local_server() as server:
        return GeoGraph.build_geograph(
            pipeline=_main_roads_pipeline(server),
            regions=["west", "east"],
            cache_dir=tmp_path_factory.mktemp("border"),
        )


def test_the_same_regions_in_another_order_load_the_same_build(
    border_network,
):
    cache_dir = Path(border_network.scgraph_file).parents[3]
    # offline: the call loads the cached network, or raises
    reordered = GeoGraph.build_geograph(
        pipeline=_main_roads_pipeline("http://unused"),
        regions=["east", "west", "east"],
        cache_dir=cache_dir,
        offline=True,
    )

    assert reordered.scgraph_file == border_network.scgraph_file


def test_a_build_of_two_regions_records_each_extract_and_its_regions(
    border_network,
):
    info = GeoGraph.get_scgraph_info(border_network.scgraph_file)
    cache_dir = Path(border_network.scgraph_file).parents[3]
    (built,) = [
        entry
        for entry in GeoGraph.list_geograph_cache(cache_dir)
        if entry["kind"] == "built"
    ]

    # The regions are sorted
    assert info["pipeline"]["regions"] == ["east", "west"]
    assert [Path(source["url"]).name for source in info["sources"]] == [
        "east.osm",
        "west.osm",
    ]
    assert (
        info["sources"][0]["sha256"]
        == hashlib.sha256(_FILES["/east.osm"]).hexdigest()
    )
    assert built["regions"] == ["east", "west"]


def test_a_road_across_the_border_of_two_regions_stays_joined(border_network):
    route = border_network.get_route(
        origin={
            "latitude": 0.01,
            "longitude": -0.02,
        },  # node 1, in the west
        destination={"latitude": -0.01, "longitude": 0.02},  # node 4
    )

    assert route["length"] == pytest.approx(
        _border_km(1, 6, 2, 3, 5, 4), rel=1e-6
    )


def _border_km(*nodes):
    """The length of the line through these nodes of `_BORDER_NODES`."""
    places = [_BORDER_NODES[node] for node in nodes]
    return sum(great_circle_km(a, b) for a, b in zip(places, places[1:]))


# The road of the island is 70 km from every hub of the local sources.
_FILES["/island.osm"] = b"""<osm version="0.6">
<node id="21" version="1" lat="0.5" lon="-0.5"/>
<node id="22" version="1" lat="0.5" lon="-0.49"/>
<way id="21" version="1"><nd ref="21"/><nd ref="22"/><tag k="highway" v="primary"/></way>
</osm>"""


def test_a_region_that_no_hub_joins_to_the_others_is_named_in_a_warning(
    tmp_path, source, monkeypatch
):
    pytest.importorskip("osmium")
    for name, path in _LOCAL_SOURCES.items():
        monkeypatch.setitem(
            find_source(osm_region_multimodal, name), "url", source + path
        )

    # The multimodal network keeps its largest component: the west and its hubs
    with pytest.warns(UserWarning, match="keeps no node") as warned:
        GeoGraph.build_geograph(
            "osm_region_multimodal",
            regions=["west", "island"],
            cache_dir=tmp_path,
        )

    assert [
        str(warning.message).split("'")[1]
        for warning in warned
        if "keeps no node" in str(warning.message)
    ] == ["island"]


# The merge of the extracts reads each one in order. The file /roads.osm lists
# railway nodes after the ways of the roads.
def test_an_extract_that_is_not_sorted_by_kind_then_id_is_refused(
    tmp_path, source, monkeypatch
):
    pytest.importorskip("osmium")
    for name, path in _LOCAL_SOURCES.items():
        monkeypatch.setitem(
            find_source(osm_region_multimodal, name), "url", source + path
        )

    with pytest.raises(ValueError, match="is not sorted by kind"):
        GeoGraph.build_geograph(
            "osm_region_multimodal",
            regions=["west", "roads"],
            cache_dir=tmp_path,
        )


def test_several_regions_are_refused_when_the_download_takes_one_url(
    tmp_path, monkeypatch
):
    pipeline = _main_roads_pipeline("http://unused")
    pipeline.download = download_file  # its parameter is `url`
    monkeypatch.setattr("requests.get", None)  # any download fails at once

    with pytest.raises(ValueError, match="builds one region at a time"):
        GeoGraph.build_geograph(
            pipeline=pipeline, regions=["west", "east"], cache_dir=tmp_path
        )


def test_nodes_are_stored_by_node_mode_and_each_node_mode_names_its_source(
    coast_network,
):
    # The roads follow turn restrictions: a road junction may have several nodes.
    # The flights, which join two airports, come from another source.
    assert coast_network.node_mode_table == [
        {"name": "road", "source": "osm", "has_turn_restrictions": True},
        {"name": "rail", "source": "osm"},
        {"name": "sea", "source": "sea"},
        {"name": "port", "source": "ports"},
        {"name": "airport", "source": "airports", "edge_source": "flights"},
        {"name": "rail_terminal", "source": "rail_terminals"},
    ]
    # 3 road nodes, 4 rail nodes, the 2 ends of the sea lane, 2 ports, 2 airports
    # and 1 rail terminal
    assert list(coast_network.node_mode_ids) == [0] * 3 + [1] * 4 + [
        2,
        2,
        3,
        3,
        4,
        4,
        5,
    ]


def test_a_road_fragment_apart_from_the_main_road_is_left_out(coast_network):
    # The fragment at (0.005, 0.024) is not among them.
    assert _points_of(coast_network, "road") == [[-0.01, 0], [0, 0], [0.01, 0]]


def test_a_route_from_the_road_to_the_sea_lane_passes_through_a_port(
    coast_network,
):
    # The destination is at sea. Without the modes, a point of a query snaps to
    # a road node, because the network has roads.
    route = coast_network.get_route(
        origin={"latitude": -0.01, "longitude": 0},
        destination={"latitude": 0, "longitude": 0.3},
        snap_to_node_modes=["road", "sea"],
    )

    assert (-0.004, 0.001) in route["coordinate_path"]  # the bend of the road
    assert (0, 0.02) in route["coordinate_path"]  # the port "Near"


def test_a_port_is_joined_to_the_road_by_1_2_times_the_straight_line(
    coast_network,
):
    nodes = list(coast_network.nodes)
    port, road_node = nodes.index((0, 0.02)), nodes.index((0, 0))

    connector_km = coast_network.graph_object.graph[port][road_node]

    assert connector_km == pytest.approx(
        1.2 * great_circle_km([0, 0.02], [0, 0])
    )


def test_a_port_is_joined_to_the_sea_by_the_length_of_its_path_on_water(
    coast_network,
):
    nodes = list(coast_network.nodes)
    port, lane_end = nodes.index((0, 0.02)), nodes.index((0, 0.2))
    shapes = coast_network.intermediate_nodes

    connector_km = coast_network.graph_object.graph[port][lane_end]

    path_on_water = [[0, 0.02], *shapes[port][lane_end], [0, 0.2]]
    drawn_km = sum(
        great_circle_km(a, b) for a, b in zip(path_on_water, path_on_water[1:])
    )
    assert connector_km == pytest.approx(drawn_km, rel=1e-4)
    # The way back from the sea to the port has the reversed shape.
    assert shapes[lane_end][port] == shapes[port][lane_end][::-1]


def test_a_build_logs_the_counts_of_each_step(tmp_path, caplog):
    with caplog.at_level(logging.DEBUG, logger="scgraph"):
        _build_coast_network(tmp_path)

    counts = {
        record.scgraph["step"]: {
            key: value
            for key, value in record.scgraph.items()
            if key not in ("step", "duration_ms")
        }
        for record in caplog.records
        # The modules of a build. The load that follows it logs under others.
        if hasattr(record, "scgraph")
        and record.name.startswith(
            ("scgraph.pipelines", "scgraph.sources", "scgraph.network_assembly")
        )
    }
    assert counts == {
        # Roads: the main road in 2 pieces and the fragment. Railways: the line
        # in 2 pieces, the branch, the second track and the crossover.
        "read and cut the ways": {"pieces": 8},
        "attach the ferries": {"edges": 0},
        # The coast has no turn restriction
        "read the turn restrictions": {
            "turn_restrictions": 0,
            "forbidden_turns": 0,
        },
        # The 2 ends of the sea lane
        "read the sea lanes": {"nodes": 2},
        # 5 ports, 4 airports and 1 rail terminal. 5 of them reach two networks.
        "join at the hubs": {
            "hubs": 10,
            "port": 2,
            "airport": 2,
            "rail_terminal": 1,
        },
        # 5 road nodes, 6 rail nodes, 2 sea nodes and 5 hubs. The road fragment
        # of 2 nodes and 2 edges is left out.
        "keep the strongly connected components": {
            "nodes": 18,
            "edges": 38,
            "kept_nodes": 16,
            "kept_edges": 36,
        },
        # Two rail nodes only join two tracks: the south end of the line and
        # the south end of the second track. Their chains are contracted.
        "contract the chains": {
            "nodes": 16,
            "edges": 36,
            "kept_nodes": 14,
            "kept_edges": 32,
        },
    }


# Three roads of 1.1 km meet at node 1: way 1 comes from node 2 in the south,
# way 2 goes to node 4 in the north, and way 3 goes to node 7 in the west. A
# turn restriction forbids the left turn at node 1, from way 1 into way 3. The
# hubs of the coast are around these roads, and the port "Near" has the id 1 in
# its own table.
_FILES["/t-junction.osm"] = b"""<osm version="0.6">
<node id="1" version="1" lat="0" lon="0"/>
<node id="2" version="1" lat="-0.01" lon="0"/>
<node id="4" version="1" lat="0.01" lon="0"/>
<node id="7" version="1" lat="0" lon="-0.01"/>
<way id="1" version="1"><nd ref="2"/><nd ref="1"/><tag k="highway" v="primary"/></way>
<way id="2" version="1"><nd ref="1"/><nd ref="4"/><tag k="highway" v="primary"/></way>
<way id="3" version="1"><nd ref="1"/><nd ref="7"/><tag k="highway" v="primary"/></way>
<relation id="1" version="1"><member type="way" ref="1" role="from"/><member type="node" ref="1" role="via"/><member type="way" ref="3" role="to"/><tag k="type" v="restriction"/><tag k="restriction" v="no_left_turn"/></relation>
</osm>"""


def test_a_route_can_go_to_a_port_from_a_junction_with_a_forbidden_turn(
    tmp_path,
):
    network = _build_coast_network(tmp_path, "t-junction")

    route = network.get_route(
        (-0.01, 0), (0, 0.02), snap_to_node_modes=["road", "port"]
    )

    # The closest junction to the port "Near" is node 1, which has two nodes because of the
    # turn restriction. A trip from node 2 arrives on the added node. It can go to the port
    # from there: the road of 1.1 km, then the connector, 1.2 times the straight line.
    assert route["length"] == pytest.approx(
        great_circle_km([-0.01, 0], [0, 0])
        + 1.2 * great_circle_km([0, 0], [0, 0.02])
    )


def test_a_route_makes_no_turn_that_a_turn_restriction_forbids(tmp_path):
    network = _build_coast_network(tmp_path, "t-junction")

    route = network.get_route(
        origin={"latitude": -0.01, "longitude": 0},  # node 2
        destination={"latitude": 0, "longitude": -0.01},  # node 7
    )

    # The route goes on to node 4, turns back there and passes node 1 again:
    # 4 roads of 1.1 km. With the forbidden turn, it would be 2 roads long.
    assert route["length"] == pytest.approx(
        4 * great_circle_km([0, 0], [0.01, 0])
    )


def test_each_source_is_recorded_with_the_version_of_its_data(coast_network):
    versions = {
        source["name"]: source.get("version")
        for source in coast_network.metadata["sources"]
    }

    assert versions == {
        "osm": "2026-11-06T20:21:43Z",  # the time in the header of the PBF
        "land": "5.1.2",  # the release of Natural Earth that the pipeline names
        "lakes": "5.1.2",
        "rivers": "5.1.2",
        "sea": None,
        # The version of a hub table names the copy of its source that the script read
        "ports": "UpdatedPub150.csv, SHA-256 315644f1e7796629",
        "airports": "airports.csv at commit 1cdbf9cbed1e47bed8f115ec173b91aeb999e44f",
        "flights": "flights of 2021: OpenSky v21.12; T-100 and Eurostat read on 2026-11-17",
        "rail_terminals": "query of 2026-11-16",
    }


def test_the_url_of_each_hub_table_gives_the_table_of_the_repository():
    # A changed table needs a new HUB_TABLES_COMMIT. The docstring of
    # `utils/build_hub_tables.py` gives the procedure. A checkout may change the
    # line ends of a table, so the test compares lines.
    folder = Path(__file__).parents[1] / "hub_tables"
    names = ("ports", "airports", "flights", "rail_terminals")
    in_repository = {
        name: (folder / f"{name}.csv").read_bytes().splitlines()
        for name in names
    }

    downloaded = {
        name: requests.get(
            find_source(osm_region_multimodal, name)["url"], timeout=60
        ).content.splitlines()
        for name in names
    }

    assert downloaded == in_repository


def _get_node_mode_names(network):
    names = network.node_modes
    return [names[row] for row in network.node_mode_ids]


def _points_of(network, mode):
    return sorted(
        list(point)
        for point, name in zip(network.nodes, _get_node_mode_names(network))
        if name == mode
    )


# (0, 0) is a node of the road and of the railway branch in the OSM file. The two
# networks must stay apart there: a route changes mode only at a hub. So each
# network has its own node at (0, 0), and no edge joins a road node to a rail
# node.
def test_roads_and_railways_stay_apart_at_a_level_crossing(coast_network):
    node_modes = _get_node_mode_names(coast_network)

    assert [0, 0] in _points_of(coast_network, "road")
    assert [0, 0] in _points_of(coast_network, "rail")
    assert not any(
        {node_modes[u], node_modes[v]} == {"road", "rail"}
        for u, edges in enumerate(coast_network.graph_object.graph)
        for v in edges
    )


def test_a_railway_is_read_both_ways_and_without_its_sidings(
    coast_network,
):
    # The line's south end leads, through the crossover, to the end of the
    # second track at (-0.004, 0.011). Without the crossover, the second track
    # would be an island, left out. Read one way, the line tagged `oneway=yes`
    # would lose its two ends and the second track. The siding would add
    # (0.01, 0.015).
    assert _points_of(coast_network, "rail") == [
        [-0.004, 0.011],
        [0, 0],
        [0, 0.012],
        [0.008, 0.012],
    ]


def test_each_hub_joins_the_modes_it_serves(coast_network):
    node_modes = _get_node_mode_names(coast_network)
    ids = list(coast_network.external_node_ids)

    reached = {
        (node_modes[u], ids[u]): sorted({node_modes[v] for v in edges})
        for u, edges in enumerate(coast_network.graph_object.graph)
        if node_modes[u] in ("port", "airport", "rail_terminal")
    }

    # Each hub keeps the id of its table; an airport reaches the other by its
    # flight. The ports Island and Far are too far from the road, and Inland is
    # too far from water: the three stay out. The port Anchorage has no rail
    # flag, so no rail connector. Far field has no road, so its flight is
    # dropped. Lone field has no flight, so it reaches one mode only. Both stay
    # out.
    assert reached == {
        ("port", 1): ["rail", "road", "sea"],
        ("port", 2): ["road", "sea"],
        ("airport", 100): ["airport", "road"],
        ("airport", 101): ["airport", "road"],
        ("rail_terminal", 200): ["rail", "road"],
    }


# A motorway from (0, 0.015) to (0, 0.005), which ends 0.6 km from the port "Near", then
# a primary road to (0, -0.01)
_FILES["/motorway.osm"] = b"""<osm version="0.6">
<node id="1" version="1" lat="0" lon="0.015"/>
<node id="2" version="1" lat="0" lon="0.005"/>
<node id="3" version="1" lat="0" lon="-0.01"/>
<way id="1" version="1"><nd ref="1"/><nd ref="2"/>
<tag k="highway" v="motorway"/><tag k="oneway" v="no"/></way>
<way id="2" version="1"><nd ref="2"/><nd ref="3"/>
<tag k="highway" v="primary"/></way>
</osm>"""


def test_a_port_next_to_a_motorway_joins_the_closest_road_open_to_bikes(
    tmp_path,
):
    network = _build_coast_network(tmp_path, region="motorway")

    port = network.nodes.index((0, 0.02))
    travel_profiles = {
        tuple(network.nodes[edge["destination_id"]]): edge["travel_profiles"]
        for edge in network.get_edges(
            origin_id=port, edge_class="road_connector"
        )
    }
    assert travel_profiles == {
        (0, 0.015): ["car", "truck"],
        (0, 0.005): ["bike"],
    }


# The test reads the classes from the network file. The roads of the coast
# are primary roads. Its railways have no `usage` tag, and its sea lane is
# outside a passage.
def test_each_edge_has_the_class_of_its_way_its_connector_or_its_flight(
    coast_cache,
):
    path = _build_file(
        "osm_region_multimodal",
        regions=["roads"],
        cache_dir=coast_cache,
        offline=True,
    )

    arrays, metadata = network_file.read(path)

    node_modes = [
        metadata["node_modes"][row]["name"]
        for row in build_node_mode_ids(metadata["node_modes"])
    ]
    classes = {}  # the modes of the two ends of an edge -> the classes found
    for u, mode in enumerate(node_modes):
        for edge in range(
            arrays["node_first_edge_ids"][u],
            arrays["node_first_edge_ids"][u + 1],
        ):
            ends = tuple(
                sorted(
                    (
                        mode,
                        node_modes[arrays["edge_destination_node_ids"][edge]],
                    )
                )
            )
            class_row = metadata["classes"][arrays["edge_class_ids"][edge]]
            classes.setdefault(ends, set()).add(class_row["name"])
    assert classes == {
        ("road", "road"): {"primary"},
        ("rail", "rail"): {"rail_other"},
        ("sea", "sea"): {"open_sea"},
        ("airport", "airport"): {"flight"},
        ("airport", "road"): {"road_connector"},
        ("port", "road"): {"road_connector"},
        ("rail_terminal", "road"): {"road_connector"},
        ("port", "rail"): {"rail_connector"},
        ("rail", "rail_terminal"): {"rail_connector"},
        ("port", "sea"): {"sea_connector"},
    }
    # A row of `classes` also gives the mode of the edges of its class. The
    # rows are in alphabetical order.
    assert {"name": "flight", "edge_mode": "air"} in metadata["classes"]
    class_names = [row["name"] for row in metadata["classes"]]
    assert class_names == sorted(class_names)


# `classes=None` is the default of the pipeline: the main and secondary roads and the
# ferries.
# So the call finds the network of the coast in the cache, and builds nothing.
def test_classes_none_finds_the_build_of_the_default_classes(coast_cache):
    coast = GeoGraph.build_geograph(
        "osm_region_multimodal",
        regions=["roads"],
        pipeline_options={"classes": None},
        cache_dir=coast_cache,
        offline=True,
    )

    assert "primary" in coast.classes


def test_a_query_point_at_sea_snaps_to_a_road_node_of_a_multimodal_network(
    coast_network,
):
    # The destination is on the sea lane, 0.3 degree east of the road.
    route = coast_network.get_route(
        origin={"latitude": -0.01, "longitude": 0},
        destination={"latitude": 0, "longitude": 0.3},
        output_path=True,
    )

    assert _get_node_mode_names(coast_network)[route["path"][-1]] == "road"


# A high-speed line is also a main line (`usage=main`): `highspeed` comes
# first. A line without `usage` is `rail_other`.
@pytest.mark.parametrize(
    "tags, class_name",
    [
        ({"highspeed": "yes", "usage": "main"}, "rail_highspeed"),
        ({"usage": "main"}, "rail_main"),
        ({"usage": "branch"}, "rail_branch"),
        ({}, "rail_other"),
    ],
)
def test_a_railway_line_takes_its_class_from_highspeed_then_from_usage(
    tags, class_name
):
    tags = {"railway": "rail", **tags}

    assert select_rail_with_class(tags) == (0, class_name)


def test_the_edges_of_a_lane_of_a_passage_have_the_class_of_the_passage(
    tmp_path,
):
    # Along longitude 32: a lane of the Suez Canal from latitude 30 to 31,
    # then a lane outside a passage from latitude 31 to 32.
    lanes = tmp_path / "lanes.gpkg"
    lanes.write_bytes(
        _sea_gpkg([([32, 30, 32, 31], "suez"), ([32, 31, 32, 32], None)])
    )

    sea = eurostat_sea_lanes.build_sea_lane_arrays({"sea_lanes": str(lanes)})

    latitudes = [round(value * 1e-7) for value in sea["node_points"][0::2]]
    classes = {
        (latitudes[u], latitudes[sea["edge_destination_node_ids"][edge]]): (
            CLASS_TABLE[sea["edge_class_ids"][edge]]["name"]
        )
        for u in range(len(latitudes))
        for edge in range(
            sea["node_first_edge_ids"][u], sea["node_first_edge_ids"][u + 1]
        )
    }
    assert classes == {
        (30, 31): "suez",
        (31, 30): "suez",
        (31, 32): "open_sea",
        (32, 31): "open_sea",
    }


def test_eurostat_sea_lanes_lists_the_classes_of_a_lane_in_alphabetical_order(
    tmp_path, sea_lanes_are_the_local_lines
):
    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    # The open sea and the passages, without the classes of other networks
    assert geo.classes == [
        "babelmandeb",
        "bering",
        "corinth",
        "dover",
        "gibraltar",
        "kiel",
        "magellan",
        "malacca",
        "open_sea",
        "panama",
        "suez",
    ]


# In the file of Eurostat, a lane goes straight across the Oshima peninsula of Japan. Ships
# go around it, through the Tsugaru Strait. The table `sea_lane_corrections.csv` has a row
# for this lane, and the build uses it in the two directions.
@pytest.mark.parametrize(
    "lane",
    [
        pytest.param([139.4, 41.2, 141.25, 41.9], id="drawn to the east"),
        pytest.param([141.25, 41.9, 139.4, 41.2], id="drawn to the west"),
    ],
)
def test_eurostat_sea_lanes_leads_a_lane_around_the_land_that_it_crosses(
    lane, tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    monkeypatch.setitem(_FILES, "/lines.gpkg", _sea_gpkg([(lane, None)]))

    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    route = geo.get_route((41.2, 139.4), (41.9, 141.25))
    # The west entrance of the Tsugaru Strait, south of the peninsula
    assert any(
        41.2 < latitude < 41.42 and 140.1 < longitude < 140.5
        for latitude, longitude in route["coordinate_path"]
    )
    # The straight lane is 172.5 km long
    assert route["length"] == pytest.approx(182.2, abs=1)


def test_eurostat_sea_lanes_refuses_a_source_where_a_corrected_segment_moved(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    # The lane across the Oshima peninsula, with one end moved by 0.00001 degree, or one
    # metre. The table of the corrections does not have this segment, so the lane would
    # cross the peninsula again.
    lane = [139.4, 41.2, 141.25, 41.90001]
    monkeypatch.setitem(_FILES, "/lines.gpkg", _sea_gpkg([(lane, None)]))

    with pytest.raises(ValueError, match="build_sea_lane_corrections.py"):
        GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)


# Eurostat stores a lane that crosses the antimeridian as two lines. One
# ends at longitude 180 and the other starts at longitude -180.
def test_eurostat_sea_lanes_joins_a_lane_cut_at_the_antimeridian(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    lanes = _sea_gpkg([([179, 0, 180, 0], None), ([-180, 0, -179, 0], None)])
    monkeypatch.setitem(_FILES, "/lines.gpkg", lanes)

    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    route = geo.get_route(
        origin={"latitude": 0, "longitude": 179},
        destination={"latitude": 0, "longitude": -179},
    )
    # Two degrees of the equator
    assert route["length"] == pytest.approx(
        great_circle_km([0, 179], [0, -179]), abs=0.01
    )


# Two points of the Arctic are joined by a direct lane of each Arctic
# passage, and by an open-sea lane that goes round by the south.
def test_eurostat_sea_lanes_leaves_out_the_lanes_of_the_arctic_passages(
    tmp_path, sea_lanes_are_the_local_lines, monkeypatch
):
    lanes = _sea_gpkg(
        [
            ([100, 75, 110, 75], "northeast"),
            ([100, 75, 110, 75], "northwest"),
            ([100, 75, 105, 70, 110, 75], None),
        ]
    )
    monkeypatch.setitem(_FILES, "/lines.gpkg", lanes)

    geo = GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)

    route = geo.get_route(
        origin={"latitude": 75, "longitude": 100},
        destination={"latitude": 75, "longitude": 110},
    )
    assert route["length"] == pytest.approx(
        great_circle_km([75, 100], [70, 105])
        + great_circle_km([70, 105], [75, 110]),
        abs=0.01,
    )


@pytest.mark.parametrize(
    "arguments, message",
    [
        ({"name": "nowhere"}, "Unknown network"),
        ({"name": "eurostat_marnett"}, "Did you mean 'eurostat_sea_lanes'"),
        ({"name": eurostat_sea_lanes}, "as pipeline=<module>"),
        ({}, "Give one of name"),
        (
            {"name": "eurostat_sea_lanes", "pipeline": eurostat_sea_lanes},
            "Give one of name",
        ),
        ({"name": "osm_region_multimodal"}, "'osm_region_multimodal' needs"),
        (
            {"name": "eurostat_sea_lanes", "regions": ["europe/luxembourg"]},
            "'eurostat_sea_lanes' takes no region",
        ),
        (
            {"name": "osm_region_multimodal", "regions": ["../europe"]},
            "Invalid region",
        ),
    ],
)
def test_build_geograph_checks_its_arguments_before_downloading(
    tmp_path, monkeypatch, arguments, message
):
    monkeypatch.setattr("requests.get", None)  # any download fails at once
    with pytest.raises(ValueError, match=message):
        GeoGraph.build_geograph(**arguments, cache_dir=str(tmp_path))
    assert list(tmp_path.iterdir()) == []


# A cached network must stay the file that its cache.json names: nothing
# else is saved under `networks/` of the cache.
@pytest.mark.parametrize(
    "save, file_name",
    [
        (GeoGraph.save_as_scgraph, "edited.scgraph"),
        (GeoGraph.save_as_graphjson, "edited.graphjson"),
        (GeoGraph.save_as_geojson, "edited.geojson"),
        (
            lambda geo, target: GeoGraph.get_multi_path_geojson([], target),
            "routes.geojson",
        ),
        (
            lambda geo, target: get_line_path({"coordinate_path": []}, target),
            "line.geojson",
        ),
    ],
    ids=[
        "save_as_scgraph",
        "save_as_graphjson",
        "save_as_geojson",
        "get_multi_path_geojson",
        "get_line_path",
    ],
)
def test_saving_a_file_among_the_built_networks_of_the_cache_is_refused(
    tmp_path, monkeypatch, save, file_name
):
    monkeypatch.setenv("SCGRAPH_CACHE_DIR", str(tmp_path))
    geo = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[0, 0], [0, 0.01]])
    target = tmp_path / "networks" / "eurostat_sea_lanes" / file_name
    target.parent.mkdir(parents=True)

    with pytest.raises(ValueError, match=re.escape(str(target))):
        save(geo, str(target))

    assert not target.exists()


# A save does not know the cache_dir of a build: the CACHEDIR.TAG that the
# build writes in `networks/` marks the folder.
def test_saving_a_file_among_the_built_networks_of_another_cache_directory_is_refused(
    tmp_path, sea_lanes_are_the_local_lines
):
    GeoGraph.build_geograph("eurostat_sea_lanes", cache_dir=tmp_path)
    geo = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[0, 0], [0, 0.01]])
    target = tmp_path / "networks" / "eurostat_sea_lanes" / "edited.scgraph"

    with pytest.raises(ValueError, match=re.escape(str(target))):
        geo.save_as_scgraph(str(target))


def test_saving_into_the_cache_directory_itself_is_allowed(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SCGRAPH_CACHE_DIR", str(tmp_path))
    geo = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[0, 0], [0, 0.01]])

    geo.save_as_scgraph(str(tmp_path / "edited.scgraph"))
    geo.save_as_graphjson(str(tmp_path / "edited.graphjson"))

    assert (tmp_path / "edited.scgraph").is_file()
    assert (tmp_path / "edited.graphjson").is_file()
