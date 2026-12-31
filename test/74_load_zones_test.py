"""`GeoGraph.load_geograph` with a `bbox` or with `load_zones_when_needed`, for a network
release with zones files.

A zones file is a network cut by place (`scgraph.network_model.network_zones`). The load of
an area downloads its zones by byte ranges, and so does a route with
`load_zones_when_needed`. The tests replace the download: the
fixture `server` holds a network release with one network, `world_sea`. This network is
the one of the pinned network release, and its zones file is made here.
"""

import gzip
import hashlib
import io
import types
import zlib
from array import array

import pytest
import requests

from scgraph import GeoGraph
from scgraph.network_model import network_file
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


def _replace_in_index(content, old, new):
    """The zones file `content`, with another text in its index."""
    # The magic bytes, the digest of the index, the length of the index, then the index
    end = 48 + int.from_bytes(content[40:48], "little")
    index = zlib.decompress(content[48:end])
    assert old in index
    text = zlib.compress(index.replace(old, new))
    text = len(text).to_bytes(8, "little") + text
    return content[:8] + hashlib.sha256(text).digest() + text + content[end:]


def test_a_zones_file_of_a_later_format_version_is_refused(server, load_area):
    server.files["world_sea.zones"] = _replace_in_index(
        server.files["world_sea.zones"],
        b'"format_version": 1',
        b'"format_version": 2',
    )

    with pytest.raises(ValueError, match="format version 2; .* version 1"):
        load_area()


def test_the_cache_lists_and_clears_the_zones_of_a_network(
    server, load_area, tmp_path
):
    load_area()

    (row,) = GeoGraph.list_geograph_cache(tmp_path / "cache")
    GeoGraph.clear_geograph_cache(tmp_path / "cache", name="world_sea")

    assert row["name"] == "world_sea" and row["network_release"] == TAG
    assert row["bytes"] == server.sent
    assert GeoGraph.list_geograph_cache(tmp_path / "cache") == []


SUVA = (-18.1, 178.4)
SANTOS = (-24.0, -46.3)
ROTTERDAM = (51.9, 4.5)
MUMBAI = (18.9, 72.8)
MADRID = (40.4, -3.7)  # 300 km from the sea
# A metric whose weights depend on the class of the edge and on the hubs
HOURS = {
    "weight_per_km": 1 / 30,
    "class_weight_per_km": {"suez": None, "panama": 1 / 10},
    "weight_at_hub": {"port": {"sea": 12}},
}


@pytest.fixture
def load_by_zones(tmp_path):
    """Load `world_sea`, whose zones the routes load, into the cache of the test."""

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
        (SANTOS, MADRID, None),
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


# The last node of the network of `_write_zones_of_two_ways`
LAST = 12_004


def _write_zones_of_two_ways(folder):
    """Return the zones file of a network with ways between two towns, the nodes 0 and 2.

    - The roads are in one zone: the nodes 0 to 2. The nodes 1 and 2 are one junction with
      a turn restriction. The ways arrive at the node 2.
    - The sea is in one zone: the node 3.
    - The railways are in one group of two zones: the nodes 4 to 12,003, and the node
      `LAST`. The short way, through the node 6, is open to cars only, and so is a road of
      10 m more. The long way goes through the node 5. The nodes after 6 have no edge: they
      fill the zone. The edges from one zone to the other have a class of their own.
    - The edge 0 -> 4 reads the shape of the edge 4 -> 0, which is in another zone.
    """
    points = [(0, 0), (0, 1), (0, 1), (1, 0.5)]
    points += [(0, 0.2), (0.4, 0.5)] + [(0, 0.5)] * (LAST - 6) + [(0, 0.8)]
    car, every_profile = 1, 3
    road, sea, rail, fast_rail = 0, 1, 2, 3
    edges = [  # origin id, destination id, km, access, class id
        (0, 4, 20, every_profile, road),
        (0, 2, 100.01, car, road),
        (1, LAST, 20, every_profile, road),
        (2, LAST, 20, every_profile, road),
        (3, 4, 90, every_profile, sea),
        (4, 0, 20, every_profile, road),
        (4, 3, 90, every_profile, sea),
        (4, 5, 60, every_profile, rail),
        (4, 6, 30, car, rail),
        (5, LAST, 60, every_profile, fast_rail),
        (6, LAST, 30, car, fast_rail),
        (LAST, 2, 20, every_profile, road),
    ]
    _, destination_ids, lengths, accesses, class_ids = zip(*edges)
    network_file.write(
        str(folder / "network.scgraph"),
        {
            "node_first_edge_ids": array(
                "i", [0, 2, 3, 4, 5, 9, 10] + [11] * (LAST - 6) + [12]
            ),
            "edge_destination_node_ids": array("i", destination_ids),
            "metric_length": array("d", lengths),
            "node_points": array("d", [x for point in points for x in point]),
            "external_node_ids": array("q", [0, 1, 1, *range(3, LAST + 1)]),
            "edge_class_ids": array("B", class_ids),
            "edge_first_shape_point_ids": array("i", [0] * 6 + [1] * 7),
            "shape_points": array("d", [0.1, 0.1]),
            "edge_has_reversed_shape": array("B", [1] + [0] * 11),
            "edge_travel_profile_access": array("B", accesses),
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
                {"name": "rail", "node_count": LAST - 3},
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
    write_zones_file(folder / "network.scgraph", folder / "network.zones")
    return (folder / "network.zones").read_bytes()


@pytest.mark.parametrize(
    "travel_profile, metric, path",
    [
        ("car", "length", [0, 4, 6, LAST, 2]),
        ("bike", "length", [0, 4, 5, LAST, 2]),
        ("car", "hours", [0, 4, 6, LAST, 2]),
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
    # The route takes the train at the node 4 and leaves it at the node `LAST`
    assert [row["node_id"] for row in route["transfers"]] == [4, LAST]
    # The point (0, 0), its node, then the shape of the edge 0 -> 4
    assert route["coordinate_path"][2] == (0.1, 0.1)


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

    with pytest.raises(FileNotFoundError, match="offline"):
        offline.get_route(ROTTERDAM, SUVA)

    assert offline.get_route(ROTTERDAM, MADRID)["length"] == length


def test_a_route_works_again_after_a_stopped_download(server, load_by_zones):
    by_zones = load_by_zones()
    length = by_zones.get_route(ROTTERDAM, MADRID)["length"]
    server.bytes_before_a_stop = server.sent + 10
    with pytest.raises(requests.ConnectionError):
        by_zones.get_route(ROTTERDAM, SUVA)

    server.bytes_before_a_stop = None

    assert by_zones.get_route(ROTTERDAM, MADRID)["length"] == length
    assert by_zones.get_route(ROTTERDAM, SUVA)["length"] > 10_000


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


def test_without_zones_the_call_returns_the_whole_network(
    server, load_by_zones
):
    _remove_the_zones_file(server)

    assert isinstance(load_by_zones(), GeoGraph)
