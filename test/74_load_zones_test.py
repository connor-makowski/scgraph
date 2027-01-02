"""`GeoGraph.load_geograph` with a `bbox` or with `load_zones_when_needed`, for a network
release with zones files.

A zones file holds a network cut into small pieces, the "zones"
(`scgraph.network_model.network_zones`). A user who loads one area downloads only the zones
of this area. With `load_zones_when_needed`, each route downloads the zones that it needs.
The tests replace the download: the fixture `server` stands for a network release. It holds
one small network, which this file builds, under the name `world_sea`.
"""

import gzip
import hashlib
import io
import random
import types
import zlib
from array import array

import pytest
import requests
from helpers import great_circle_km

from scgraph import GeoGraph
from scgraph.network_model import network_file
from scgraph.network_model.network_zones import write_zones_file

# A tag that is not the pinned network release
TAG = "networks-2000.01.01"
RELEASE_URL = (
    f"https://github.com/connor-makowski/scgraph/releases/download/{TAG}/"
)
# The bboxes of three areas: (south, west, north, east). The first two areas need only some
# of the zones. Some sea lanes leave these areas, to zones that the load does not download.
WESTERN_HEMISPHERE = (-90, -180, 90, -0.1)
PACIFIC = (
    -40,
    160,
    10,
    -150,
)  # its west is larger than its east: it crosses longitude 180
WORLD = (-90, -180, 90, 180)
SOURCE = {"name": "lanes", "credit": "The sea office", "license": "CC0-1.0"}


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
        (6 * row - 57, 9 * column - 174.5)
        for row in range(20)
        for column in range(40)
    ]
    # The neighbor to the east, then the neighbor to the north. The neighbor to the east of
    # the last column, 39, is the column 0 of the same row
    pairs = [
        (sea_id, sea_id + 1 if sea_id % 40 < 39 else sea_id - 39)
        for sea_id in range(800)
    ]
    pairs += [(sea_id, sea_id + 40) for sea_id in range(760)]
    classes = [
        random_numbers.choice(["lane", "canal", "closed_lane"]) for _ in pairs
    ]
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
            for name in ("lane", "canal", "closed_lane", "port_connector")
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
    network.metadata = {"sources": [SOURCE]}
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


def test_the_error_for_a_missing_network_file_gives_the_two_loads_by_zones(
    server, tmp_path
):
    del server.files["world_sea.scgraph.gz"]

    with pytest.raises(FileNotFoundError) as error:
        GeoGraph.load_geograph(
            "world_sea", cache_dir=tmp_path, network_release=TAG
        )

    assert "load_zones_when_needed=True" in str(error.value)
    assert "bbox=(south, west, north, east)" in str(error.value)


def test_the_error_of_an_offline_load_does_not_give_the_loads_by_zones(
    server, tmp_path
):
    with pytest.raises(FileNotFoundError, match="offline") as error:
        GeoGraph.load_geograph(
            "world_sea", cache_dir=tmp_path, network_release=TAG, offline=True
        )

    assert "load_zones_when_needed" not in str(error.value)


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


# The test changes one byte of the zones file. The byte 100 is in the index, and the last
# byte (-1) is in the last block.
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


def _replace_in_index(content, old, new):
    """Return the zones file `content`, with the text `new` in its index in place of
    `old`. The length and the digest of the index are right, so scgraph accepts the
    file. This makes a file of a later version of scgraph."""
    # The file starts with 8 magic bytes, 32 bytes for the digest of the index and 8 bytes
    # for its length. The index comes next
    end_of_index = 48 + int.from_bytes(content[40:48], "little")
    index = zlib.decompress(content[48:end_of_index])
    assert old in index
    length_and_index = zlib.compress(index.replace(old, new))
    length_and_index = (
        len(length_and_index).to_bytes(8, "little") + length_and_index
    )
    return (
        content[:8]
        + hashlib.sha256(length_and_index).digest()
        + length_and_index
        + content[end_of_index:]
    )


def _use_a_later_format_version(server):
    server.files["world_sea.zones"] = _replace_in_index(
        server.files["world_sea.zones"],
        b'"format_version": 1',
        b'"format_version": 2',
    )


def test_an_area_of_zones_of_a_later_format_version_comes_from_the_whole_file(
    server, load_area, caplog
):
    _use_a_later_format_version(server)

    load_area()

    assert server.requested[-1] == "world_sea.scgraph.gz"
    assert "has format version 2" in caplog.text  # a warning, not an info


def test_a_route_by_zones_refuses_a_later_format_version(server, load_by_zones):
    _use_a_later_format_version(server)

    with pytest.raises(ValueError, match="format version 2; .* version 1"):
        load_by_zones()


def test_a_zones_file_in_several_parts_gives_the_whole_network(
    server, load_area, tmp_path
):
    whole_network = _load_whole_network(server, tmp_path)
    write_zones_file(
        tmp_path / "world_sea.scgraph",
        tmp_path / "world_sea.zones",
        max_bytes_of_blocks_in_part=20_000,
    )
    parts = {file.name: file for file in tmp_path.glob("world_sea.zones*")}
    server.files |= {name: file.read_bytes() for name, file in parts.items()}

    area = load_area(WORLD)

    part = whole_network.select(bbox=WORLD)
    assert _read_digest(area, tmp_path) == _read_digest(part, tmp_path)
    assert set(server.requested) == set(parts) > {"world_sea.zones"}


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


# The places between which the tests below find routes. The closest node of Suva is on the
# other side of longitude 180
SUVA = (-16.9, -179.9)
SANTOS = (-24.0, -46.3)
ROTTERDAM = (51.9, 4.5)
MUMBAI = (18.9, 72.8)
MADRID = (40.4, -3.7)
# The arguments of a metric in hours. A ship goes at 30 km/h, and at 10 km/h in a canal. It
# cannot use the closed lanes, and it takes 12 hours to go from a port to the sea
HOURS = {
    "weight_per_km": 1 / 30,
    "class_weight_per_km": {"closed_lane": None, "canal": 1 / 10},
    "weight_at_hub": {"port": {"sea": 12}},
}


@pytest.fixture
def load_by_zones(tmp_path):
    """A function that loads the network with `load_zones_when_needed`. Each route then
    loads the zones that it needs, and keeps them in the cache of the test."""

    def load_by_zones(**arguments):
        return GeoGraph.load_geograph(
            "world_sea",
            load_zones_when_needed=True,
            network_release=TAG,
            cache_dir=tmp_path / "cache",
            **arguments,
        )

    return load_by_zones


@pytest.mark.parametrize("metric", ["length", "hours", "cost"])
@pytest.mark.parametrize(
    "origin, destination, snap_to_node_modes",
    [
        (SUVA, SANTOS, None),
        (ROTTERDAM, MUMBAI, None),
        # The points snap to ports, whose zones are always loaded. So no zone of the sea
        # lanes is loaded when the search starts
        (SUVA, SANTOS, ["port"]),
    ],
)
def test_a_route_by_zones_is_the_route_of_the_whole_network(
    server,
    load_by_zones,
    tmp_path,
    origin,
    destination,
    snap_to_node_modes,
    metric,
):
    whole_network = _load_whole_network(server, tmp_path)
    by_zones = load_by_zones()
    for geograph in (whole_network, by_zones):
        geograph.create_metric("hours", **HOURS)
        geograph.create_metric(
            "cost", weighted_sum_of={"hours": 100, "length": 1}
        )

    route, expected = (
        geograph.get_route(
            origin,
            destination,
            metric=metric,
            snap_to_node_modes=snap_to_node_modes,
            output_path=True,
            output_legs=True,
        )
        for geograph in (by_zones, whole_network)
    )

    # The two searches add the same weights in another order, so the last digits can differ
    weights = {
        "length": expected.pop("length"),
        **expected.pop("metric_weights"),
    }
    assert {
        "length": route.pop("length"),
        **route.pop("metric_weights"),
    } == pytest.approx(weights, rel=1e-12)
    assert route == expected


def test_a_route_by_zones_gives_its_weight_only(
    server, load_by_zones, tmp_path
):
    route, expected = (
        geograph.get_route(SUVA, SANTOS, weight_only=True)
        for geograph in (
            load_by_zones(),
            _load_whole_network(server, tmp_path),
        )
    )

    weights = pytest.approx(expected["metric_weights"], rel=1e-12)
    assert route == {"metric_weights": weights}


def test_a_network_by_zones_gives_the_sources_to_cite(server, load_by_zones):
    assert load_by_zones().metadata == {"sources": [SOURCE]}


def test_the_share_of_a_speed_limit_needs_zones_with_speed_limits(
    server, load_by_zones
):
    by_zones = load_by_zones()

    with pytest.raises(ValueError, match="a network with speed limits"):
        by_zones.create_hours_metric(
            "hours", speed_in_km_per_hour=50, share_of_speed_limit=0.9
        )

    assert not by_zones.has_speed_limits


def _write_zones_of_two_ways(folder, access_of_direct_road=1):
    """Return the bytes of the zones file of a small network. Two towns, the nodes 0 and 2,
    are joined by three ways:

    | Way | Length | Open to | Speed limits |
    |---|---|---|---|
    | 0 -> 4 -> 6 -> 7 -> 2, by rail | 20 + 30 + 30 + 20 = 100 km | cars only | 10 km/h by rail |
    | 0 -> 2, by road | 100.01 km | `access_of_direct_road`: cars only by default | 44 km/h |
    | 0 -> 4 -> 5 -> 7 -> 2, by rail | 20 + 115 + 5 + 20 = 160 km | cars and bikes | 200 km/h from 4 to 5 |

    So the shortest route of a car and the shortest route of a bike cross the railways by
    two different ways. The longest way has the highest speed limit, so it can be the
    fastest one. The zones have 3 nodes at most:

    - the nodes 0 to 2, on roads. The nodes 1 and 2 are at the same place. They stand for one
      junction, because a junction where a turn is forbidden has several nodes;
    - the node 3, at sea. Its only way out is closed to bikes;
    - the nodes 4 to 6, and the nodes 7 and 8, on railways. These two zones form one group.
      The edges between them have a class of their own, `fast_rail`. In the second zone, the
      highest limit of the class `rail` is 10 km/h. In the first zone, it is 200 km/h.

    The edges 0 -> 4 and 4 -> 0 are the two directions of one road. The file keeps the shape
    of this road once, with the edge 4 -> 0. The edge 0 -> 4 reads it backwards, from another
    zone."""
    points = [(0, 0), (0, 1), (0, 1), (1, 0.5)]
    points += [(0, 0.2), (0.4, 0.5), (0, 0.5), (0, 0.8), (0, 0.9)]
    # The travel profiles that may take an edge: 1 for a car, 2 for a bike, 1 + 2 for both
    car, every_profile = 1, 3
    road, sea, rail, fast_rail = 0, 1, 2, 3
    # Each edge: origin id, destination id, km, access, class id, speed limit in km/h. The
    # limit 0 means that the network has no known limit for this edge
    edges = [
        (0, 4, 20, every_profile, road, 0),
        (0, 2, 100.01, access_of_direct_road, road, 44),
        (1, 7, 20, every_profile, road, 0),
        (2, 7, 20, every_profile, road, 0),
        (3, 4, 90, car, sea, 0),
        (4, 0, 20, every_profile, road, 0),
        (4, 3, 90, every_profile, sea, 0),
        (4, 5, 115, every_profile, rail, 200),
        (4, 6, 30, car, rail, 10),
        (5, 7, 5, every_profile, fast_rail, 0),
        (6, 7, 30, car, fast_rail, 10),
        (7, 2, 20, every_profile, road, 100),
        (7, 8, 10, every_profile, rail, 10),
    ]
    _, destination_ids, lengths, accesses, class_ids, limits = zip(*edges)
    network_file.write(
        str(folder / "network.scgraph"),
        {
            "node_first_edge_ids": array(
                "i", [0, 2, 3, 4, 5, 9, 10, 11, 13, 13]
            ),
            "edge_destination_node_ids": array("i", destination_ids),
            "metric_length": array("d", lengths),
            "node_points": array("d", [x for point in points for x in point]),
            "external_node_ids": array("q", [0, 1, 1, 3, 4, 5, 6, 7, 8]),
            "edge_class_ids": array("B", class_ids),
            "edge_first_shape_point_ids": array("i", [0] * 6 + [1] * 8),
            "shape_points": array("d", [0.1, 0.1]),
            "edge_has_reversed_shape": array("B", [1] + [0] * 12),
            "edge_travel_profile_access": array("B", accesses),
            "edge_speed_limits_in_hundredths_of_km_per_hour": array(
                "H", [100 * limit for limit in limits]
            ),
        },
        {
            "crs": "EPSG:4326",
            "node_order": "hilbert",
            "metrics": [{"name": "length", "units": "km"}],
            "node_modes": [
                {
                    "name": "road",
                    "node_count": 3,
                    "has_turn_restrictions": True,
                },
                {"name": "sea", "node_count": 1},
                {"name": "rail", "node_count": 5},
            ],
            "classes": [
                {"name": "road", "edge_mode": "road"},
                {"name": "sea", "edge_mode": "sea"},
                {"name": "rail", "edge_mode": "rail"},
                {"name": "fast_rail", "edge_mode": "rail"},
            ],
            "travel_profiles": [{"name": "car"}, {"name": "bike"}],
        },
    )
    write_zones_file(
        folder / "network.scgraph",
        folder / "network.zones",
        max_node_count_of_zone=3,
    )
    return (folder / "network.zones").read_bytes()


@pytest.mark.parametrize(
    "travel_profile, metric, path",
    [
        ("car", "length", [0, 4, 6, 7, 2]),
        ("bike", "length", [0, 4, 5, 7, 2]),
        ("car", "hours", [0, 4, 6, 7, 2]),
    ],
)
def test_a_route_by_zones_is_open_to_its_travel_profile(
    server, load_by_zones, tmp_path, travel_profile, metric, path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)
    by_zones = load_by_zones()
    # In hours, a car takes the railway: 20 + 30 * 1.2 + 30 * 0.1 + 20 = 79, and the road
    # has 100.01. The edges between the two zones of railways make the difference. A search
    # that forgets their class, `fast_rail`, finds 20 + 60 * 1.2 + 20 = 112, and takes the
    # road
    by_zones.create_metric(
        "hours",
        weight_per_km={"road": 1, "sea": 1, "rail": 1.2},
        class_weight_per_km={"fast_rail": 0.1},
        off_graph_weight_per_km=1,
    )

    route = by_zones.get_route(
        (0, 0),
        (0, 1),
        travel_profile=travel_profile,
        metric=metric,
        output_path=True,
        output_legs=True,
    )

    assert route["path"] == path
    # The route changes from the road to the railway at the node 4, and back at the node 7
    assert [row["node_id"] for row in route["transfers"]] == [4, 7]
    # The list starts with the point of the user and the node 0. The next point is the shape
    # of the edge 0 -> 4
    assert route["coordinate_path"][2] == (0.1, 0.1)


@pytest.mark.parametrize(
    "travel_profile, origin, destination, snap_to_node_modes, path",
    [
        # An edge without a known limit has 20 km/h, and the vehicle has 150 km/h at most.
        # By the longest way: 20/20 + 115/150 + 5/20 + 20/100 = 2.22 hours. By the direct
        # road: 100.01/44 = 2.27 hours
        ("car", (0, 0), (0, 1), ["road"], [0, 4, 5, 7, 2]),
        # The closest node, 3, is closed to bikes. The next one, 5, is in another zone
        ("bike", (1, 0.5), (0, 0.8), ["sea", "rail"], [5, 7]),
    ],
)
def test_the_hours_of_a_vehicle_by_zones_are_those_of_the_whole_network(
    server,
    load_by_zones,
    tmp_path,
    travel_profile,
    origin,
    destination,
    snap_to_node_modes,
    path,
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)
    by_zones = load_by_zones()
    whole_network = GeoGraph.load_from_scgraph(tmp_path / "network.scgraph")
    for geograph in (by_zones, whole_network):
        geograph.create_hours_metric(
            "hours",
            travel_profile=travel_profile,
            speed_in_km_per_hour=20,
            share_of_speed_limit=1,
            max_vehicle_speed_in_km_per_hour=150,
        )

    # The metric is for one travel profile, so the query does not need to name it
    route, expected = (
        geograph.get_route(
            origin,
            destination,
            metric="hours",
            snap_to_node_modes=snap_to_node_modes,
            output_path=True,
            output_legs=True,
        )
        for geograph in (by_zones, whole_network)
    )

    assert route["path"] == expected["path"] == path
    # A leg also gives its `length_with_known_speed_limit`
    assert route["legs"] == expected["legs"]


def test_a_metric_by_zones_refuses_a_query_for_another_travel_profile(
    server, load_by_zones, tmp_path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)
    by_zones = load_by_zones()
    by_zones.create_metric("co2", weight_per_km=0.8, travel_profile="bike")

    with pytest.raises(ValueError, match="'bike', not for 'car'"):
        by_zones.get_route((0, 0), (0, 1), metric="co2", travel_profile="car")


@pytest.mark.parametrize(
    "arguments",
    [
        {"class_speed_in_km_per_hour": {"contracted_road": 5}},
        {"hours_at_hub": {"reduced": {"road": 1}}},
    ],
)
def test_a_metric_by_zones_refuses_the_names_that_only_the_reduced_graphs_have(
    server, load_by_zones, arguments
):
    with pytest.raises(ValueError, match="contracted_road|reduced"):
        load_by_zones().create_hours_metric(
            "hours", speed_in_km_per_hour=50, **arguments
        )


def test_a_metric_by_zones_needs_a_weight_for_the_edges_not_loaded(
    server, load_by_zones, tmp_path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)
    weight_per_km = {"road": 1, "sea": 1}  # the railways have none

    with pytest.raises(ValueError, match="rail"):
        load_by_zones().create_metric(
            "co2", weight_per_km=weight_per_km, off_graph_weight_per_km=1
        )


def test_a_route_by_zones_takes_the_weights_of_its_travel_profile(
    server, load_by_zones, tmp_path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(
        tmp_path, access_of_direct_road=3
    )
    by_zones = load_by_zones()
    # By rail, a bike has 40 km of road and 120 km of railway: 40 * 1 + 120 * 0.1 = 52. By
    # the direct road, it has 100.01. With the weights of a car, the direct road would be
    # the best way
    by_zones.create_metric(
        "cost",
        weight_per_km={"road": 1, "sea": 1, "rail": {"car": 2, "bike": 0.1}},
        off_graph_weight_per_km=1,
    )

    route = by_zones.get_route(
        (0, 0), (0, 1), travel_profile="bike", metric="cost"
    )

    assert route["metric_weights"]["cost"] == pytest.approx(52)


def _write_zones_of_a_road_and_a_sea_lane(folder, km_by_road):
    """Return the bytes of the zones file of a small network. Two towns, the nodes 0 and 1,
    are joined by two ways:

    - a road of `km_by_road`;
    - a sea lane, with two edges of the class `sea_lane`: 140 km from the node 0 to the node
      2 at sea, then 10 km to the node 1. Each edge has one direction only.

    The towns are in one zone, and the node 2 is in another one. These two zones are in two
    groups, because their node modes are different."""
    network = GeoGraph(
        graph=[{1: km_by_road, 2: 140}, {}, {1: 10}],
        nodes=[(0, 0), (0, 1), (0.1, 0.9)],
        shapes=[{1: [(0, 0.5)], 2: [(0.1, 0.5)]}, {}, {1: [(0.1, 1)]}],
        node_mode_ids=[0, 0, 1],
        node_mode_table=[{"name": "road"}, {"name": "sea"}],
        class_table=[
            {"name": "road", "edge_mode": "road"},
            {"name": "sea_lane", "edge_mode": "sea"},
        ],
        edge_classes=[{1: "road", 2: "sea_lane"}, {}, {1: "sea_lane"}],
        coordinate_dtype="int32",
    )
    network.save_as_scgraph(folder / "network.scgraph")
    write_zones_file(folder / "network.scgraph", folder / "network.zones")
    return (folder / "network.zones").read_bytes()


@pytest.mark.parametrize(
    "km_by_road, metric, output_length_units",
    [
        # The sea lane has 150 km, so it is shorter than the road of 200 km
        (200, "length", "km"),
        (200, "length", "mi"),
        # The sea lane is longer than the road of 100 km, but it costs 15 and the road 100
        (100, "cost", "km"),
    ],
)
def test_a_route_by_zones_takes_a_better_way_through_another_group_of_zones(
    server,
    load_by_zones,
    tmp_path,
    km_by_road,
    metric,
    output_length_units,
):
    server.files["world_sea.zones"] = _write_zones_of_a_road_and_a_sea_lane(
        tmp_path, km_by_road
    )
    by_zones = load_by_zones()
    by_zones.create_metric(
        "cost",
        weight_per_km={"road": 1, "sea": 0.1},
        off_graph_weight_per_km=1,
    )

    # The first search finds the road, because it looks only at the group of the two towns
    route = by_zones.get_route(
        (0, 0),
        (0, 1),
        metric=metric,
        output_length_units=output_length_units,
        output_path=True,
    )

    assert route["path"] == [0, 2, 1]


def test_a_route_by_zones_works_in_a_network_with_one_group_of_zones(
    server, load_by_zones, tmp_path
):
    # Six nodes on one road, with an edge of 10 km between two neighbors. Each zone has two
    # nodes, so the route crosses three zones. Together, they are one group
    road = GeoGraph(
        graph=[{node_id + 1: 10} for node_id in range(5)] + [{}],
        nodes=[(0, 0.1 * node_id) for node_id in range(6)],
        shapes=[{} for _ in range(6)],
        node_mode_ids=[0] * 6,
        node_mode_table=[{"name": "road"}],
        class_table=[{"name": "street", "edge_mode": "road"}],
        edge_classes=[{node_id + 1: "street"} for node_id in range(5)] + [{}],
        coordinate_dtype="int32",
    )
    road.save_as_scgraph(tmp_path / "network.scgraph")
    write_zones_file(
        tmp_path / "network.scgraph",
        tmp_path / "network.zones",
        max_node_count_of_zone=2,
    )
    server.files["world_sea.zones"] = (tmp_path / "network.zones").read_bytes()

    route = load_by_zones().get_route((0, 0), (0, 0.5), output_path=True)

    assert route["path"] == [0, 1, 2, 3, 4, 5]


def test_a_point_snaps_to_its_closest_node_also_in_a_zone_not_loaded(
    server, load_by_zones, tmp_path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)

    route = load_by_zones().get_route(
        (0, 0),
        (1, 0.55),  # 6 km from the node 3, in a zone that is not loaded
        snap_to_node_modes=["road", "sea"],
        travel_profile="car",
        output_path=True,
    )

    assert route["path"] == [0, 4, 3]


def test_a_route_by_zones_ignores_an_array_of_a_later_version(
    server, load_by_zones
):
    server.files["world_sea.zones"] = _replace_in_index(
        server.files["world_sea.zones"],
        b'"external_node_ids"',
        b'"array_of_a_later_version"',
    )

    route = load_by_zones().get_route(ROTTERDAM, MADRID)

    assert route["length"] > 0


def test_a_metric_works_when_the_routes_have_loaded_every_zone(
    server, load_by_zones, tmp_path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)
    by_zones = load_by_zones()
    by_zones.get_route((0, 0), (0, 1))  # the zones of roads and of railways
    by_zones.get_route((0, 0), (1, 0.5), snap_to_node_modes=["road", "sea"])

    by_zones.create_metric("hours", weight_per_km=2)

    route = by_zones.get_route((0, 0), (0, 1), metric="hours")
    assert route["metric_weights"]["hours"] == pytest.approx(
        2 * route["length"]
    )


def test_a_metric_keeps_its_weights_when_the_caller_changes_the_dictionary(
    server, load_by_zones
):
    by_zones = load_by_zones()
    hours_at_hub = {"port": {"sea": 12}}
    by_zones.create_metric(
        "hours", weight_per_km=1 / 30, weight_at_hub=hours_at_hub
    )
    trip = {"metric": "hours", "snap_to_node_modes": ["port"]}
    hours = by_zones.get_route(SUVA, SANTOS, **trip)["metric_weights"]["hours"]

    hours_at_hub["port"]["sea"] = 0
    by_zones.get_route(ROTTERDAM, MUMBAI)  # it loads new zones

    route = by_zones.get_route(SUVA, SANTOS, **trip)
    assert route["metric_weights"]["hours"] == pytest.approx(hours)


def test_a_metric_that_sums_itself_is_refused(server, load_by_zones):
    by_zones = load_by_zones()
    by_zones.create_metric("hours", weight_per_km=1 / 30)

    with pytest.raises(ValueError, match="'hours' sums 'hours'"):
        by_zones.create_metric("hours", weighted_sum_of={"hours": 2})


def test_a_network_keeps_its_cache_after_a_change_of_the_current_folder(
    server, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    by_zones = GeoGraph.load_geograph(
        "world_sea",
        load_zones_when_needed=True,
        network_release=TAG,
        cache_dir="cache",
    )
    other_folder = tmp_path / "other"
    other_folder.mkdir()

    monkeypatch.chdir(other_folder)
    by_zones.get_route(ROTTERDAM, MADRID)

    assert list(other_folder.iterdir()) == []


def test_a_route_downloads_the_zones_that_it_needs_and_only_once(
    server, load_by_zones
):
    by_zones = load_by_zones(load_shapes=False)
    by_zones.get_route(ROTTERDAM, MADRID)
    bytes_of_the_first_route = server.sent
    by_zones.get_route(ROTTERDAM, MADRID)
    load_by_zones(load_shapes=False).get_route(ROTTERDAM, MADRID)

    assert server.sent == bytes_of_the_first_route
    assert server.sent < len(server.files["world_sea.zones"]) / 2


def test_a_route_offline_reads_the_zones_of_the_cache_only(
    server, load_by_zones
):
    length = load_by_zones().get_route(ROTTERDAM, MADRID)["length"]
    offline = load_by_zones(offline=True)

    # The cache does not hold the whole network, so the error does not advise its load
    with pytest.raises(FileNotFoundError, match="load_zones_when_needed=True"):
        offline.get_route(ROTTERDAM, SUVA)

    assert offline.get_route(ROTTERDAM, MADRID)["length"] == length


def test_a_route_by_zones_refuses_an_unknown_option(server, load_by_zones):
    with pytest.raises(TypeError, match="'travel_profil'"):
        load_by_zones().get_route(SUVA, SANTOS, travel_profil="bike")


@pytest.mark.parametrize(
    "call",
    [
        lambda by_zones: by_zones.get_weight_matrix([SUVA], [SANTOS]),
        lambda by_zones: by_zones.get_route(
            SUVA, SANTOS, origin_snap_type="all"
        ),
        lambda by_zones: by_zones.get_route(
            SUVA, SANTOS, algorithm_kwargs={"heuristic_fn": lambda a, b: 0}
        ),
        lambda by_zones: by_zones.create_metric(
            "risk", edge_weight_fn=lambda edge: 1
        ),
    ],
)
def test_a_call_that_needs_more_than_the_zones_of_a_route_names_the_other_loads(
    server, load_by_zones, call
):
    with pytest.raises((AttributeError, ValueError), match="bbox="):
        call(load_by_zones())


@pytest.mark.parametrize(
    "name, arguments",
    [
        ("world_sea", {"bbox": WORLD}),
        ("world_sea", {"lazy": True}),
        ("world_sea", {"content_sha256": "0" * 64}),
        ("marnet", {}),  # a network of scgraph 3.6.0 has no zones
    ],
)
def test_load_zones_when_needed_refuses_other_arguments_and_networks_without_zones(
    server, name, arguments
):
    with pytest.raises(ValueError, match="load_zones_when_needed"):
        GeoGraph.load_geograph(name, load_zones_when_needed=True, **arguments)


def test_a_network_release_without_zones_names_the_other_loads(
    server, load_by_zones
):
    _remove_the_zones_file(server)

    with pytest.raises(FileNotFoundError, match=r"bbox=.*\('world_sea'\)"):
        load_by_zones()


def test_offline_zones_when_needed_does_not_use_the_whole_file_of_the_cache(
    server, load_by_zones, tmp_path
):
    GeoGraph.load_geograph(
        "world_sea", cache_dir=tmp_path / "cache", network_release=TAG
    )

    with pytest.raises(FileNotFoundError, match="'world_sea', offline=True"):
        load_by_zones(offline=True)
