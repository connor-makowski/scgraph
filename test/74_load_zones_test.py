"""`GeoGraph.load_geograph` with a `bbox`, for a network release with zones files.

A zones file holds a network cut into small pieces, the "zones"
(`scgraph.network_model.network_zones`). A user who loads one area downloads only the zones of
this area. The tests replace the download: the fixture `server` stands for a network release. It
holds one small network, which this file builds, under the name `world_sea`.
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
# The bboxes of three areas: (south, west, north, east). The first two areas need only some of
# the zones. Some sea lanes leave these areas, to zones that the load does not download.
WESTERN_HEMISPHERE = (-90, -180, 90, -0.1)
PACIFIC = (
    -40,
    160,
    10,
    -150,
)  # its west is larger than its east: it crosses longitude 180
WORLD = (-90, -180, 90, 180)


def _build_sea_and_ports():
    """Build a network of sea lanes and ports over the globe.

    - The nodes 0 to 799 are sea nodes, in a grid of 20 rows and 40 columns. A sea lane
      joins two neighbors of the grid, also across longitude 180.
    - The nodes 800 to 805 are ports. Each port has an edge to two sea nodes.

    The lengths are random, so two routes never have the same length: there is only one
    shortest route between two points. The two directions of an edge have two different
    lengths, and the same shape."""
    random_numbers = random.Random(0)
    nodes = [
        (6 * row - 57, 9 * column - 175.5)
        for row in range(20)
        for column in range(40)
    ]
    # The neighbor to the east, then the neighbor to the north. The neighbor to the east of the
    # last column, 39, is the column 0 of the same row
    pairs = [
        (sea_id, sea_id + 1 if sea_id % 40 < 39 else sea_id - 39)
        for sea_id in range(800)
    ]
    pairs += [(sea_id, sea_id + 40) for sea_id in range(760)]
    classes = [random_numbers.choice(["lane", "canal"]) for _ in pairs]
    for port_id in range(800, 806):
        sea_id = random_numbers.randrange(760)
        nodes.append((nodes[sea_id][0] + 1, nodes[sea_id][1]))
        pairs += [(port_id, sea_id), (port_id, sea_id + 40)]
        classes += ["port_connector"] * 2
    graph, shapes, edge_classes = ([{} for _ in nodes] for _ in range(3))
    for (first_id, second_id), edge_class in zip(pairs, classes):
        for origin_id, destination_id in (
            (first_id, second_id),
            (second_id, first_id),
        ):
            graph[origin_id][destination_id] = great_circle_km(
                nodes[first_id], nodes[second_id]
            ) * random_numbers.uniform(1, 2)
            shapes[origin_id][destination_id] = [
                (nodes[first_id][0] + 0.5, nodes[first_id][1])
            ]
            edge_classes[origin_id][destination_id] = edge_class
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
    """The content of each file of the network release, by name of file: the whole network,
    with the shapes of its edges and without them, and its zones file. A zone has 5 nodes at
    most, so this small network has more than 160 zones."""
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
    """A server that holds the network release. scgraph asks it for files with
    `requests.get`, which this fixture replaces. A test reads or changes these attributes:

    - `files`: the bytes of each file, by name;
    - `requested`: the name of the file of each request, in order;
    - `sent`: the count of the bytes that the server has sent;
    - `bytes_before_a_stop`: when it is a number, the download stops after this count of
      bytes, as with a lost connection;
    - `answers_byte_ranges`: with False, the server sends the whole file when scgraph asks
      for a range of bytes, as some servers do."""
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
    """A function that loads an area of the network, with an empty cache for each test."""

    def load_area(bbox=WESTERN_HEMISPHERE, **arguments):
        arguments = {"cache_dir": tmp_path / "cache", **arguments}
        return GeoGraph.load_geograph(
            "world_sea", bbox=bbox, network_release=TAG, **arguments
        )

    return load_area


def _read_digest(geograph, folder):
    """Return the digest of the nodes, the edges and the header of a geograph. Two
    geographs with the same digest have the same content."""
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
    "change_the_server", [_remove_the_zones_file, _ignore_byte_ranges]
)
def test_a_load_without_zones_downloads_the_whole_network_file(
    server, load_area, change_the_server
):
    change_the_server(server)

    load_area()

    assert server.requested == ["world_sea.zones", "world_sea.scgraph.gz"]


def test_a_load_after_a_stopped_download_downloads_the_missing_blocks_only(
    server, load_area, tmp_path
):
    # A first load, into another cache, gives the count of the bytes of a whole download.
    # The download below stops one byte before its end, inside the last block
    load_area(WORLD, cache_dir=tmp_path / "other cache")
    bytes_of_the_area = server.sent
    server.bytes_before_a_stop = bytes_of_the_area - 1
    server.sent = 0
    with pytest.raises(requests.ConnectionError):
        load_area(WORLD)

    server.bytes_before_a_stop = None
    server.sent = 0
    load_area(WORLD)

    assert 0 < server.sent < bytes_of_the_area / 2


# The test changes one byte of the zones file. The byte 100 is in the index, and the last byte
# (-1) is in the last block.
@pytest.mark.parametrize("position_of_damaged_byte", [100, -1])
def test_a_damaged_download_is_refused_and_does_not_enter_the_cache(
    server, load_area, position_of_damaged_byte
):
    zones_file = server.files["world_sea.zones"]
    damaged_file = bytearray(zones_file)
    damaged_file[position_of_damaged_byte] ^= 1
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
