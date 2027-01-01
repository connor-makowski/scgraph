"""`GeoGraph.load_geograph` with a `bbox`, for a network release with zones files.

A zones file is a network cut by place (`scgraph.network_model.network_zones`). The load of
an area downloads its zones by byte ranges. The tests replace the download: the
fixture `server` holds a network release with one small network, made here, under the name
`world_sea`.
"""

import gzip
import io
import random
import types

import pytest
import requests
from helpers import great_circle_km

from scgraph import GeoGraph
from scgraph.network_model.network_zones import write_zones_file

# A tag that is not the pinned network release
TAG = "networks-2000.01.01"
RELEASE_URL = (
    f"https://github.com/connor-makowski/scgraph/releases/download/{TAG}/"
)
# The bboxes of three areas: (south, west, north, east). The first two areas need some of
# the zones only. Sea lanes go from them to zones that their load does not download.
WESTERN_HEMISPHERE = (-90, -180, 90, -0.1)
PACIFIC = (-40, 160, 10, -150)  # it crosses longitude 180
WORLD = (-90, -180, 90, 180)


def _build_sea_and_ports():
    """A network of 800 sea nodes, in a grid of 20 rows and 40 columns over the globe, and
    of 6 ports. A sea lane joins two neighbors of the grid, also across longitude 180. A
    port joins two sea nodes. The lengths are random, so each route is the only shortest
    one. The two directions of an edge have two lengths and one shape."""
    rng = random.Random(0)
    nodes = [
        (6 * row - 57, 9 * column - 175.5)
        for row in range(20)
        for column in range(40)
    ]
    pairs = [(u, u + 1 if u % 40 < 39 else u - 39) for u in range(800)]
    pairs += [(u, u + 40) for u in range(760)]
    classes = [rng.choice(["lane", "canal"]) for _ in pairs]
    for port in range(800, 806):
        u = rng.randrange(760)
        nodes.append((nodes[u][0] + 1, nodes[u][1]))
        pairs += [(port, u), (port, u + 40)]
        classes += ["port_connector"] * 2
    graph, shapes, edge_classes = ([{} for _ in nodes] for _ in range(3))
    for (u, v), edge_class in zip(pairs, classes):
        for a, b in ((u, v), (v, u)):
            graph[a][b] = great_circle_km(nodes[u], nodes[v]) * rng.uniform(
                1, 2
            )
            shapes[a][b] = [(nodes[u][0] + 0.5, nodes[u][1])]
            edge_classes[a][b] = edge_class
    return GeoGraph(
        graph=graph,
        nodes=nodes,
        shapes=shapes,
        node_mode_ids=[0] * 800 + [1] * 6,
        node_mode_table=[{"name": "sea"}, {"name": "port"}],
        class_table=[
            {"name": name, "edge_mode": "sea"}
            for name in ("lane", "canal", "port_connector")
        ],
        edge_classes=edge_classes,
        coordinate_dtype="int32",
    )


@pytest.fixture(scope="module")
def files_of_the_release(tmp_path_factory):
    """The files of the network in a network release, by name."""
    folder = tmp_path_factory.mktemp("release")
    network = _build_sea_and_ports()
    file = folder / "world_sea.scgraph"
    file_without_shapes = folder / "world_sea.no_shapes.scgraph"
    network.save_as_scgraph(file)
    network.save_as_scgraph(file_without_shapes, save_shapes=False)
    write_zones_file(file, folder / "world_sea.zones", max_node_count_of_zone=5)
    return {
        "world_sea.scgraph.gz": gzip.compress(file.read_bytes()),
        "world_sea.no_shapes.scgraph.gz": gzip.compress(
            file_without_shapes.read_bytes()
        ),
        "world_sea.zones": (folder / "world_sea.zones").read_bytes(),
    }


@pytest.fixture
def server(files_of_the_release, monkeypatch):
    """The network release. `server.files` maps the name of a file to its bytes.
    `server.requested` lists the name of each requested file. `server.sent` counts the
    bytes sent. When `server.bytes_before_a_stop` is a number, the server stops once it has
    sent this many bytes. It ignores the byte ranges when `server.answers_byte_ranges` is False.
    """
    server = types.SimpleNamespace(
        files=dict(files_of_the_release),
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
    """Load an area of the network into the cache of the test."""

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
@pytest.mark.parametrize("bbox", [WESTERN_HEMISPHERE, PACIFIC])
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
    load_area(PACIFIC)

    assert server.sent < len(server.files["world_sea.zones"]) / 2


def test_offline_loads_an_area_whose_zones_are_in_the_cache(server, load_area):
    nodes = load_area().nodes

    assert load_area(offline=True).nodes == nodes


def test_offline_refuses_an_area_whose_zones_are_not_in_the_cache(
    server, load_area
):
    load_area()

    with pytest.raises(FileNotFoundError, match="offline"):
        load_area(PACIFIC, offline=True)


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
    # One request downloads all the blocks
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


def test_a_damaged_file_of_the_cache_is_downloaded_again(
    server, load_area, tmp_path
):
    nodes = load_area().nodes
    for file in (tmp_path / "cache").glob("releases/*/*.zones/*"):
        file.write_bytes(b"damaged")

    assert load_area().nodes == nodes


def test_content_sha256_is_the_digest_of_the_whole_file_for_an_area(
    server, load_area
):
    with pytest.raises(ValueError, match="content_sha256"):
        load_area(content_sha256="0" * 64)


def test_a_network_without_shapes_has_no_zones_file(tmp_path):
    file = tmp_path / "network.scgraph"
    _build_sea_and_ports().save_as_scgraph(file, save_shapes=False)

    with pytest.raises(ValueError, match="node modes, classes and shapes"):
        write_zones_file(file, tmp_path / "network.zones")


def test_the_cache_lists_and_clears_the_zones_of_a_network(
    server, load_area, tmp_path
):
    load_area()

    (row,) = GeoGraph.list_geograph_cache(tmp_path / "cache")
    GeoGraph.clear_geograph_cache(tmp_path / "cache", name="world_sea")

    assert row["name"] == "world_sea" and row["network_release"] == TAG
    assert row["bytes"] == server.sent
    assert GeoGraph.list_geograph_cache(tmp_path / "cache") == []
