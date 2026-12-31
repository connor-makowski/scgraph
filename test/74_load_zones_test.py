"""`GeoGraph.load_geograph` with a `bbox`, for a network release with zones files.

A zones file is a network cut by place (`scgraph.network_model.network_zones`). The load of
an area downloads its zones by byte ranges. The tests replace the download: the
fixture `server` holds a network release with one network, `world_sea`. This network is
the one of the pinned network release, and its zones file is made here.
"""

import gzip
import io
import types

import pytest
import requests

from scgraph import GeoGraph
from scgraph.network_model.network_zones import write_zones_file

# A tag that is not the pinned network release
TAG = "networks-2000.01.01"
RELEASE_URL = (
    f"https://github.com/connor-makowski/scgraph/releases/download/{TAG}/"
)
# The bboxes of three areas: (south, west, north, east). `world_sea` has five zones. The
# first two areas need some of them. A zone ends at longitude 0, so sea lanes go from the
# western hemisphere to zones that its load does not download.
WESTERN_HEMISPHERE = (-90, -180, 90, -0.1)
FIJI = (-25, 170, -10, -170)  # it crosses longitude 180
WORLD = (-90, -180, 90, 180)


@pytest.fixture(scope="module")
def world_sea_files(tmp_path_factory):
    """The files of `world_sea` in a network release, by name."""
    folder = tmp_path_factory.mktemp("release")
    # A real download of 2.5 MB from the pinned network release.
    world_sea = GeoGraph.load_geograph("world_sea")
    file = folder / "world_sea.scgraph"
    file_without_shapes = folder / "world_sea.no_shapes.scgraph"
    world_sea.save_as_scgraph(str(file))
    world_sea.save_as_scgraph(str(file_without_shapes), save_shapes=False)
    write_zones_file(file, folder / "world_sea.zones")
    return {
        "world_sea.scgraph.gz": gzip.compress(file.read_bytes()),
        "world_sea.no_shapes.scgraph.gz": gzip.compress(
            file_without_shapes.read_bytes()
        ),
        "world_sea.zones": (folder / "world_sea.zones").read_bytes(),
    }


@pytest.fixture
def server(world_sea_files, monkeypatch):
    """The network release. `server.files` maps the name of a file to its bytes.
    `server.requested` lists the name of each requested file. `server.sent` counts the
    bytes sent. When `server.bytes_before_a_stop` is a number, the server stops once it has
    sent this many bytes. It ignores the byte ranges when `server.answers_byte_ranges` is False.
    """
    server = types.SimpleNamespace(
        files=dict(world_sea_files),
        requested=[],
        sent=0,
        bytes_before_a_stop=None,
        answers_byte_ranges=True,
    )

    def get(url, headers=None, **kwargs):
        name = url.removeprefix(RELEASE_URL)
        server.requested.append(name)
        response = requests.Response()
        response.status_code = 200 if name in server.files else 404
        content = server.files.get(name, b"")
        if headers and content and server.answers_byte_ranges:
            first, last = headers["Range"].removeprefix("bytes=").split("-")
            response.status_code = 206
            content = content[int(first) : int(last) + 1]
        if server.bytes_before_a_stop is not None:
            content = content[: server.bytes_before_a_stop - server.sent]
        server.sent += len(content)
        response.raw = io.BytesIO(content)
        return response

    monkeypatch.setattr(requests, "get", get)
    monkeypatch.delenv("SCGRAPH_OFFLINE", raising=False)
    return server


@pytest.fixture
def load_area(tmp_path):
    """Load an area of `world_sea` into the cache of the test."""

    def load_area(bbox=WESTERN_HEMISPHERE, **arguments):
        arguments = {"cache_dir": tmp_path / "cache", **arguments}
        return GeoGraph.load_geograph(
            "world_sea", bbox=bbox, network_release=TAG, **arguments
        )

    return load_area


def _read_digest(geograph, folder):
    """The digest of the nodes, the edges and the header of a geograph."""
    file = str(folder / "geograph.scgraph")
    geograph.save_as_scgraph(file)
    return GeoGraph.get_scgraph_info(file)["content_sha256"]


def _load_whole_network(server, folder, load_shapes=True):
    name = "world_sea" if load_shapes else "world_sea.no_shapes"
    file = folder / f"{name}.scgraph"
    file.write_bytes(gzip.decompress(server.files[f"{name}.scgraph.gz"]))
    return GeoGraph.load_from_scgraph(str(file))


@pytest.mark.parametrize("load_shapes", [True, False])
@pytest.mark.parametrize("node_modes_cut_by_bbox", [None, ["port"]])
@pytest.mark.parametrize("bbox", [WESTERN_HEMISPHERE, FIJI])
def test_the_zones_give_the_area_that_the_whole_network_gives(
    server, load_area, tmp_path, bbox, node_modes_cut_by_bbox, load_shapes
):
    area = load_area(
        bbox,
        node_modes_cut_by_bbox=node_modes_cut_by_bbox,
        load_shapes=load_shapes,
    )

    part = _load_whole_network(server, tmp_path, load_shapes).select(
        bbox=bbox, node_modes_cut_by_bbox=node_modes_cut_by_bbox
    )
    assert _read_digest(area, tmp_path) == _read_digest(part, tmp_path)
    assert set(server.requested) == {"world_sea.zones"}


def test_the_load_of_an_area_downloads_a_part_of_the_zones_file(
    server, load_area
):
    load_area()

    assert server.sent < len(server.files["world_sea.zones"]) / 2


def test_offline_loads_an_area_whose_zones_are_in_the_cache(server, load_area):
    nodes = load_area().nodes

    assert load_area(offline=True).nodes == nodes


def test_offline_refuses_an_area_whose_zones_are_not_in_the_cache(
    server, load_area
):
    load_area()

    with pytest.raises(FileNotFoundError, match="offline"):
        load_area(FIJI, offline=True)


def test_a_load_uses_the_whole_network_file_of_the_cache(
    server, load_area, tmp_path
):
    GeoGraph.load_geograph(
        "world_sea", cache_dir=tmp_path / "cache", network_release=TAG
    )

    load_area()

    assert server.requested == ["world_sea.scgraph.gz"]


def _remove_the_zones_file(server):
    del server.files["world_sea.zones"]


def _ignore_byte_ranges(server):
    server.answers_byte_ranges = False


@pytest.mark.parametrize(
    "change", [_remove_the_zones_file, _ignore_byte_ranges]
)
def test_a_load_without_zones_downloads_the_whole_network_file(
    server, load_area, change
):
    change(server)

    load_area()

    assert server.requested == ["world_sea.zones", "world_sea.scgraph.gz"]


def test_a_load_after_a_stopped_download_downloads_the_missing_blocks_only(
    server, load_area, tmp_path
):
    # One request downloads the ten blocks of the world
    load_area(WORLD, cache_dir=tmp_path / "other cache")
    bytes_of_the_area = server.sent
    server.bytes_before_a_stop = bytes_of_the_area - 1  # inside the last block
    server.sent = 0
    with pytest.raises(requests.ConnectionError):
        load_area(WORLD)

    server.bytes_before_a_stop = None
    server.sent = 0
    load_area(WORLD)

    assert 0 < server.sent < bytes_of_the_area / 2


# Byte 100 is in the index. The last byte is in the last block.
@pytest.mark.parametrize("position", [100, -1])
def test_a_damaged_download_is_refused_and_does_not_enter_the_cache(
    server, load_area, position
):
    zones_file = server.files["world_sea.zones"]
    damaged_file = bytearray(zones_file)
    damaged_file[position] ^= 1
    server.files["world_sea.zones"] = bytes(damaged_file)
    with pytest.raises(ValueError, match="damaged download"):
        load_area(WORLD)

    server.files["world_sea.zones"] = zones_file

    assert len(load_area(WORLD).nodes) > 0


def test_the_cache_lists_and_clears_the_zones_of_a_network(
    server, load_area, tmp_path
):
    load_area()

    (row,) = GeoGraph.list_geograph_cache(tmp_path / "cache")
    GeoGraph.clear_geograph_cache(tmp_path / "cache", name="world_sea")

    assert row["name"] == "world_sea" and row["network_release"] == TAG
    assert row["bytes"] == server.sent
    assert GeoGraph.list_geograph_cache(tmp_path / "cache") == []
