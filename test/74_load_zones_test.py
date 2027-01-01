"""`GeoGraph.load_geograph` with a `bbox` or with `load_zones_when_needed`, for a network
release with zones files.

A zones file is a network cut by place (`scgraph.network_model.network_zones`). The load of
an area downloads its zones by byte ranges, and so does a route with
`load_zones_when_needed`. The tests replace the download: the fixture `server` holds a
network release with one small network, made here, under the name `world_sea`.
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
# The bboxes of three areas: (south, west, north, east). The first two areas need some of
# the zones only. Sea lanes go from them to zones that their load does not download.
WESTERN_HEMISPHERE = (-90, -180, 90, -0.1)
PACIFIC = (-40, 160, 10, -150)  # it crosses longitude 180
WORLD = (-90, -180, 90, 180)
SOURCE = {"name": "lanes", "credit": "The sea office", "license": "CC0-1.0"}


def _build_sea_and_ports():
    """A network of 800 sea nodes, in a grid of 20 rows and 40 columns over the globe, and
    of 6 ports. A sea lane joins two neighbors of the grid, also across longitude 180. A
    port joins two sea nodes. The lengths are random, so each route is the only shortest
    one. The two directions of an edge have two lengths and one shape."""
    rng = random.Random(0)
    nodes = [
        (6 * row - 57, 9 * column - 174.5)
        for row in range(20)
        for column in range(40)
    ]
    pairs = [(u, u + 1 if u % 40 < 39 else u - 39) for u in range(800)]
    pairs += [(u, u + 40) for u in range(760)]
    classes = [rng.choice(["lane", "canal", "closed_lane"]) for _ in pairs]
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
            for name in ("lane", "canal", "closed_lane", "port_connector")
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


def test_a_network_release_without_the_whole_file_names_the_loads_by_zones(
    server, tmp_path
):
    del server.files["world_sea.scgraph.gz"]

    with pytest.raises(FileNotFoundError) as error:
        GeoGraph.load_geograph(
            "world_sea", cache_dir=tmp_path, network_release=TAG
        )

    assert "load_zones_when_needed=True" in str(error.value)
    assert "bbox=(south, west, north, east)" in str(error.value)


def test_an_offline_load_from_an_empty_cache_advises_no_load_by_zones(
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


def _replace_in_index(content, old, new):
    """The zones file `content`, with another text in its index."""
    # The magic bytes, the digest of the index, the length of the index, then the index
    end = 48 + int.from_bytes(content[40:48], "little")
    index = zlib.decompress(content[48:end])
    assert old in index
    text = zlib.compress(index.replace(old, new))
    text = len(text).to_bytes(8, "little") + text
    return content[:8] + hashlib.sha256(text).digest() + text + content[end:]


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


# The closest node of this point is on the other side of longitude 180
SUVA = (-16.9, -179.9)
SANTOS = (-24.0, -46.3)
ROTTERDAM = (51.9, 4.5)
MUMBAI = (18.9, 72.8)
MADRID = (40.4, -3.7)
# A metric whose weights depend on the class of the edge and on the hubs
HOURS = {
    "weight_per_km": 1 / 30,
    "class_weight_per_km": {"closed_lane": None, "canal": 1 / 10},
    "weight_at_hub": {"port": {"sea": 12}},
}


@pytest.fixture
def load_by_zones(tmp_path):
    """Load the network, whose zones the routes load, into the cache of the test."""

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
        # No zone of the sea lanes is read when the search starts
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

    # The two searches add the same weights in another order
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
    assert load_by_zones().metadata["sources"] == [SOURCE]


def test_the_share_of_a_speed_limit_needs_zones_with_speed_limits(
    server, load_by_zones
):
    by_zones = load_by_zones()

    with pytest.raises(ValueError, match="a network with speed limits"):
        by_zones.create_hours_metric(
            "hours", speed_kmh=50, share_of_speed_limit=0.9
        )

    assert not by_zones.has_speed_limits


def _write_zones_of_two_ways(folder, access_of_direct_road=1):
    """Return the zones file of a network with ways between two towns, the nodes 0 and 2.

    - The roads are in one zone: the nodes 0 to 2. The nodes 1 and 2 are one junction with
      a turn restriction. The ways arrive at the node 2.
    - The sea is in one zone: the node 3.
    - The railways are in one group of two zones: the nodes 4 to 6, and the nodes 7 and 8.
      The short way, through the node 6, is open to cars only, and so are a road of 10 m
      more and the sea lane from the node 3. The long way goes through the node 5. The
      edges from one zone to the other have a class of their own.
    - The long way has the highest speed limit. An edge without a limit has the limit 0.
    - The edge 0 -> 4 reads the shape of the edge 4 -> 0, which is in another zone.
    """
    points = [(0, 0), (0, 1), (0, 1), (1, 0.5)]
    points += [(0, 0.2), (0.4, 0.5), (0, 0.5), (0, 0.8), (0, 0.9)]
    car, every_profile = 1, 3
    road, sea, rail, fast_rail = 0, 1, 2, 3
    edges = [  # origin id, destination id, km, access, class id, speed limit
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
            "edge_speed_limits_in_hundredths_of_kmh": array(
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
    # The train is faster than the road because of the edges between its two zones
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
    # The route takes the train at the node 4 and leaves it at the node 7
    assert [row["node_id"] for row in route["transfers"]] == [4, 7]
    # The point (0, 0), its node, then the shape of the edge 0 -> 4
    assert route["coordinate_path"][2] == (0.1, 0.1)


@pytest.mark.parametrize(
    "travel_profile, origin, destination, snap_to_node_modes, path",
    [
        # The long way takes 2.22 hours, and the road 2.27 hours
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
            speed_kmh=20,
            share_of_speed_limit=1,
            max_vehicle_speed_kmh=150,
        )

    # The query takes the vehicle of the metric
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
    # A leg also gives its `length_with_speed_limit`
    assert route["legs"] == expected["legs"]


def test_a_metric_by_zones_refuses_a_query_for_another_vehicle(
    server, load_by_zones, tmp_path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)
    by_zones = load_by_zones()
    by_zones.create_metric("co2", weight_per_km=0.8, travel_profile="bike")

    with pytest.raises(ValueError, match="'bike', not for 'car'"):
        by_zones.get_route((0, 0), (0, 1), metric="co2", travel_profile="car")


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
    # A bike by rail weighs 40 + 0.1 * 120 = 52, and by the direct road 100.01
    by_zones.create_metric(
        "cost",
        weight_per_km={"road": 1, "sea": 1, "rail": {"car": 2, "bike": 0.1}},
        off_graph_weight_per_km=1,
    )

    route = by_zones.get_route(
        (0, 0), (0, 1), travel_profile="bike", metric="cost"
    )

    assert route["metric_weights"]["cost"] == pytest.approx(52)


def test_a_point_snaps_to_its_closest_node_also_in_a_zone_not_loaded(
    server, load_by_zones, tmp_path
):
    server.files["world_sea.zones"] = _write_zones_of_two_ways(tmp_path)

    route = load_by_zones().get_route(
        (0, 0),
        (1, 0.55),  # 6 km from the node 3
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


def test_a_metric_works_when_the_routes_have_read_every_zone(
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
    by_zones.get_route(ROTTERDAM, MUMBAI)  # it reads new zones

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
def test_a_call_that_needs_more_than_the_zones_of_a_route_names_the_way_out(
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
def test_zones_when_needed_refuses_what_it_does_not_combine_with(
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
