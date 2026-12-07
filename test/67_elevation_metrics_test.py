"""Tests of the metrics `elevation_gain` and `elevation_loss` of a GeoGraph.

Each test writes small elevation tiles into the cache folder `tmp_path`, so no
test downloads a tile. A test tile has 11 x 11 grid points, 0.1 degree apart, in
place of the 3,601 x 3,601 grid points of a real tile. Row 0 of a tile is its
north edge, and column 0 its west edge. A point at 0.5 N and 0.2 E is in row 5
and column 2 of the tile `N00E000`.
"""

import io
import shutil

import pytest
import requests
from helpers import write_elevation_tile

from scgraph import GeoGraph
from scgraph.helpers import elevation_tiles

VOID = -32768
# A valley at 0 m in the columns 4 to 6, and ground at 100 m elsewhere
VALLEY = [[0 if 4 <= column <= 6 else 100 for column in range(11)]] * 11


def _two_way_road(start, end, shape=None, edge_class=None, edge_mode="road"):
    # A geograph of one road between two nodes, one edge each way. `shape`
    # gives the shape points of the edge from `start` to `end`, and
    # `edge_class` the name of the class of both edges, of the edge mode
    # `edge_mode`.
    return GeoGraph(
        graph=[{1: 100}, {0: 100}],
        nodes=[start, end],
        intermediate_nodes=(
            None if shape is None else [{1: shape}, {0: shape[::-1]}]
        ),
        class_table=edge_class
        and [{"name": edge_class, "edge_mode": edge_mode}],
        edge_classes=edge_class and [{1: edge_class}, {0: edge_class}],
    )


def _metric_weights(geograph):
    # {(origin_id, destination_id): (elevation gain, elevation loss)}
    return {
        (edge["origin_id"], edge["destination_id"]): (
            edge["metric_weights"]["elevation_gain"],
            edge["metric_weights"]["elevation_loss"],
        )
        for edge in geograph.get_edges()
    }


def test_elevation_gain_and_loss_are_the_climb_and_fall_of_the_line(tmp_path):
    # The ground rises 10 m for each grid point to the east
    rising_to_the_east = [[10 * column for column in range(11)]] * 11
    write_elevation_tile(tmp_path, "N00E000", rising_to_the_east)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    road.create_elevation_metrics(cache_dir=tmp_path)
    # From column 2 (20 m) to column 5 (50 m): a climb of 30 m. The reverse
    # edge falls the same 30 m.
    assert _metric_weights(road) == {
        (0, 1): (pytest.approx(30), pytest.approx(0)),
        (1, 0): (pytest.approx(0), pytest.approx(30)),
    }


def test_elevation_gain_counts_a_hill_between_two_nodes(tmp_path):
    # A ridge of 100 m in the columns 4 to 6, flat ground at 0 m elsewhere
    ridge = [[100 if 4 <= column <= 6 else 0 for column in range(11)]] * 11
    write_elevation_tile(tmp_path, "N00E000", ridge)
    # Both nodes are west of the ridge, at 0 m. The shape point is east of it,
    # so the line crosses the ridge twice.
    road = _two_way_road([0.5, 0.1], [0.5, 0.3], shape=[[0.5, 0.8]])
    road.create_elevation_metrics(cache_dir=tmp_path)
    # Each crossing climbs 100 m and falls 100 m
    assert _metric_weights(road)[0, 1] == (
        pytest.approx(200),
        pytest.approx(200),
    )


@pytest.mark.parametrize(
    "west_tile, east_tile, start, end",
    [
        ("N00E000", "N00E001", [0.5, 0.8], [0.5, 1.2]),
        # The border is the meridian 180: the road goes east from 179.8 E to
        # 179.8 W, 0.4 degree long
        ("N00E179", "N00W180", [0.5, 179.8], [0.5, -179.8]),
    ],
)
def test_an_edge_across_a_tile_border_gets_the_climb_of_both_tiles(
    tmp_path, west_tile, east_tile, start, end
):
    # The ground rises 10 m for each grid point to the east in the west tile,
    # from 0 to 100 m, then 20 m for each grid point in the east tile
    write_elevation_tile(
        tmp_path, west_tile, [[10 * column for column in range(11)]] * 11
    )
    write_elevation_tile(
        tmp_path, east_tile, [[100 + 20 * column for column in range(11)]] * 11
    )
    road = _two_way_road(start, end)
    road.create_elevation_metrics(cache_dir=tmp_path)
    # From 80 m at the start to 100 m at the border, then to 140 m at the end
    assert _metric_weights(road)[0, 1] == (pytest.approx(60), pytest.approx(0))


def test_a_road_to_the_meridian_180_climbs_what_its_reverse_descends(tmp_path):
    # The ground rises 10 m for each grid point to the east, to 100 m on the
    # meridian 180. The road goes from 179.8 E to 180 E, in the tile N00E179.
    write_elevation_tile(
        tmp_path, "N00E179", [[10 * column for column in range(11)]] * 11
    )
    road = _two_way_road([0.5, 179.8], [0.5, 180.0])
    road.create_elevation_metrics(cache_dir=tmp_path)
    assert _metric_weights(road) == {
        (0, 1): (pytest.approx(20), pytest.approx(0)),
        (1, 0): (pytest.approx(0), pytest.approx(20)),
    }


def test_create_elevation_metrics_offline_without_the_tile_raises(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    with pytest.raises(FileNotFoundError, match="N00E000"):
        road.create_elevation_metrics(cache_dir=tmp_path)
    assert road.metrics == ["length"]


# The tiles mark a void with -32768, and the tiles of the United States also with
# 32767
@pytest.mark.parametrize("void", [VOID, 32767])
def test_a_void_grid_point_adds_no_climb(tmp_path, void):
    # Flat ground at 50 m, with a void at row 5 and column 3, on the road
    flat_with_a_void = [[50] * 11 for _ in range(11)]
    flat_with_a_void[5][3] = void
    write_elevation_tile(tmp_path, "N00E000", flat_with_a_void)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    road.create_elevation_metrics(cache_dir=tmp_path)
    assert _metric_weights(road)[0, 1] == (0, 0)


def test_a_road_beside_the_water_does_not_dive_to_the_sea_floor(tmp_path):
    # Land at 10 m, and the bed of a fjord at -600 m in column 4, under the road
    fjord = [[-600 if column == 4 else 10 for column in range(11)]] * 11
    write_elevation_tile(tmp_path, "N00E000", fjord)
    road = _two_way_road([0.5, 0.2], [0.5, 0.6])
    road.create_elevation_metrics(cache_dir=tmp_path)
    # The water reads sea level: the road dips from 10 m to 0 m and climbs back
    assert _metric_weights(road)[0, 1] == (pytest.approx(10), pytest.approx(10))


def test_a_sea_node_is_at_0_m_and_a_node_on_a_void_has_no_elevation(tmp_path):
    # Ground at 50 m, with a void at row 5 and column 3, under the first node
    ground_with_a_void = [[50] * 11 for _ in range(11)]
    ground_with_a_void[5][3] = VOID
    write_elevation_tile(tmp_path, "N00E000", ground_with_a_void)
    road_and_sea = GeoGraph(
        graph=[{1: 100}, {0: 100}],
        nodes=[[0.5, 0.3], [0.5, 0.6]],
        node_mode_table=[{"name": "road"}, {"name": "sea"}],
        node_mode_ids=[0, 1],
    )

    elevations = road_and_sea.get_node_elevations(cache_dir=tmp_path)

    assert elevations == [None, 0]


def test_the_elevation_of_a_node_reads_the_tile_of_this_node_only(
    tmp_path, monkeypatch
):
    # The cache holds the tile of node 0 only. Offline, a read of the tile of
    # node 1, at 1.5 E, would raise. The ground rises 10 m for each grid point
    # to the south, from 0 m at the north edge of the tile.
    rising_to_the_south = [[10 * row] * 11 for row in range(11)]
    write_elevation_tile(tmp_path, "N00E000", rising_to_the_south)
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")
    road = _two_way_road([0.732, 0.2], [0.5, 1.5])

    # Node 0 is 2.68 grid points south of the north edge, at 26.8 m: its
    # elevation is rounded to the nearest metre
    assert road.get_node_elevations([0], cache_dir=tmp_path) == [27]


@pytest.mark.parametrize(
    "edge_class, edge_mode", [("ferry", "road"), ("sea_lane", "sea")]
)
def test_a_ferry_or_a_sea_lane_climbs_nothing(tmp_path, edge_class, edge_mode):
    # Sea floor from -4,550 m in the west to -4,450 m in the east
    sea_floor = [[-4550 + 10 * column for column in range(11)]] * 11
    write_elevation_tile(tmp_path, "N00E000", sea_floor)
    route = _two_way_road(
        [0.5, 0.2], [0.5, 0.5], edge_class=edge_class, edge_mode=edge_mode
    )
    route.create_elevation_metrics(cache_dir=tmp_path)
    assert _metric_weights(route) == {(0, 1): (0, 0), (1, 0): (0, 0)}


# A bridge from node 1 to node 2 with a point over the valley, node 5: one
# way, or two ways that meet over the valley. The east half keeps the id 1,
# which the turn restriction of the test names.
BRIDGE = '<tag k="highway" v="primary"/><tag k="bridge" v="yes"/>'
ONE_WAY = (
    '<way id="1" version="1"><nd ref="1"/><nd ref="5"/><nd ref="2"/>'
    f"{BRIDGE}</way>"
)
TWO_WAYS = (
    f'<way id="4" version="1"><nd ref="1"/><nd ref="5"/>{BRIDGE}</way>'
    f'<way id="1" version="1"><nd ref="5"/><nd ref="2"/>{BRIDGE}</way>'
)


@pytest.mark.parametrize(
    "bridge_ways", [ONE_WAY, TWO_WAYS], ids=["one way", "two ways"]
)
def test_a_bridge_climbs_only_from_one_end_to_the_other(tmp_path, bridge_ways):
    pytest.importorskip("osmium")
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    # A primary road on a bridge, from 0.2 E to 0.8 E, with a point over the
    # valley at 0.5 E. In one way, the load does not cut the bridge there,
    # although the bridge is longer than 2 km. In two ways, the node where they
    # meet takes its elevation from the ends of the bridge. At its east end, a
    # road goes north and a road goes south, on flat ground, and a driver from
    # the bridge may not turn left. The load adds nodes at that junction, and
    # edges from the bridge to these nodes.
    osm_file = tmp_path / "bridge.osm"
    osm_file.write_text(
        '<osm version="0.6">'
        '<node id="1" version="1" lat="0.5" lon="0.2"/>'
        '<node id="2" version="1" lat="0.5" lon="0.8"/>'
        '<node id="3" version="1" lat="0.8" lon="0.8"/>'
        '<node id="4" version="1" lat="0.2" lon="0.8"/>'
        '<node id="5" version="1" lat="0.5" lon="0.5"/>'
        f"{bridge_ways}"
        '<way id="2" version="1"><nd ref="2"/><nd ref="3"/>'
        '<tag k="highway" v="primary"/></way>'
        '<way id="3" version="1"><nd ref="2"/><nd ref="4"/>'
        '<tag k="highway" v="primary"/></way>'
        '<relation id="1" version="1">'
        '<member type="way" ref="1" role="from"/>'
        '<member type="node" ref="2" role="via"/>'
        '<member type="way" ref="2" role="to"/>'
        '<tag k="type" v="restriction"/>'
        '<tag k="restriction" v="no_left_turn"/></relation>'
        "</osm>"
    )
    bridge = GeoGraph.load_from_osm(osm_file, classes=["primary"])
    bridge.create_elevation_metrics(cache_dir=tmp_path)
    # Every node is at 100 m. The ground under the bridge falls 100 m and
    # climbs 100 m, but no edge of the bridge follows it.
    assert set(_metric_weights(bridge).values()) == {(0, 0)}


def test_a_node_inside_a_tunnel_lies_on_the_line_between_its_ends(tmp_path):
    pytest.importorskip("osmium")
    # Ground that rises 10 m in each column to the east, and a ridge of 1,000 m
    # in column 4
    write_elevation_tile(
        tmp_path,
        "N00E000",
        [[1000 if column == 4 else 10 * column for column in range(11)]] * 11,
    )
    # A one-way tunnel, as each tube of a motorway tunnel is, from 0.2 E at
    # 20 m to 0.8 E at 80 m. It is mapped as two ways that meet under the ridge
    # at 0.4 E. One-way roads on the ground lead to it, and from it back to
    # the start, so that the load keeps the loop.
    osm_file = tmp_path / "tunnel.osm"
    road_tags = '<tag k="highway" v="primary"/><tag k="oneway" v="yes"/>'
    tunnel_tags = f'{road_tags}<tag k="tunnel" v="yes"/>'
    osm_file.write_text(
        '<osm version="0.6">'
        '<node id="1" version="1" lat="0.5" lon="0.1"/>'
        '<node id="2" version="1" lat="0.5" lon="0.2"/>'
        '<node id="3" version="1" lat="0.5" lon="0.4"/>'
        '<node id="4" version="1" lat="0.5" lon="0.8"/>'
        '<node id="5" version="1" lat="0.5" lon="0.9"/>'
        f'<way id="1" version="1"><nd ref="1"/><nd ref="2"/>{road_tags}</way>'
        f'<way id="2" version="1"><nd ref="2"/><nd ref="3"/>{tunnel_tags}</way>'
        f'<way id="3" version="1"><nd ref="3"/><nd ref="4"/>{tunnel_tags}</way>'
        f'<way id="4" version="1"><nd ref="4"/><nd ref="5"/>{road_tags}</way>'
        f'<way id="5" version="1"><nd ref="5"/><nd ref="1"/>{road_tags}</way>'
        "</osm>"
    )
    tunnel = GeoGraph.load_from_osm(osm_file, classes=["primary"])
    node_id = [list(node) for node in tunnel.nodes].index([0.5, 0.4])
    elevations = tunnel.get_node_elevations([node_id], cache_dir=tmp_path)
    # The node under the ridge is a third of the way from the end at 20 m to
    # the end at 80 m
    assert elevations == [40]


def test_a_road_and_a_connector_climb_the_difference_of_their_ends(tmp_path):
    write_elevation_tile(
        tmp_path, "N00E000", [[10 * column for column in range(11)]] * 11
    )
    # A road from 0.2 E, at 20 m, to 0.444 E, at 44.4 m, then a connector to
    # 0.5 E, at 50 m. A connector takes its climb from its two nodes, and the
    # node at 44.4 m stores 44 m.
    route = GeoGraph(
        graph=[{1: 26}, {0: 26, 2: 6}, {1: 6}],
        nodes=[[0.5, 0.2], [0.5, 0.444], [0.5, 0.5]],
        class_table=[
            {"name": "primary", "edge_mode": "road"},
            {"name": "road_connector", "edge_mode": "road"},
        ],
        edge_classes=[
            {1: "primary"},
            {0: "primary", 2: "road_connector"},
            {1: "road_connector"},
        ],
    )
    route.create_elevation_metrics(cache_dir=tmp_path)
    weights = _metric_weights(route)
    # Together they climb from 20 m to 50 m, whatever the rounding of the node
    # between them
    assert weights[0, 1][0] + weights[1, 2][0] == pytest.approx(30)


def test_a_connector_climbs_only_from_one_end_to_the_other(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    # A connector that a pipeline drew over the valley, from 0.2 E to 0.8 E
    connector = _two_way_road(
        [0.5, 0.2], [0.5, 0.8], edge_class="road_connector"
    )
    connector.create_elevation_metrics(cache_dir=tmp_path)
    # Both ends are at 100 m: the connector does not follow the valley
    assert _metric_weights(connector) == {(0, 1): (0, 0), (1, 0): (0, 0)}


class _TileAnswer:
    # The answer of the server to the request of a tile, with what
    # `scgraph.files.download_file` reads of it
    def __init__(self, data):
        self.data, self.headers = data, {"Content-Length": str(len(data))}
        self.raw = io.BytesIO(data)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size):
        yield self.raw.read()


def _serve_the_tile_rising_to_the_east(tmp_path, monkeypatch):
    # The server has one tile, `N00E000`, where the ground rises 10 m for each
    # grid point to the east
    server = tmp_path / "server"
    rising_to_the_east = [[10 * column for column in range(11)]] * 11
    write_elevation_tile(server, "N00E000", rising_to_the_east)
    tile = (server / "elevation" / "skadi" / "N00E000.hgt.gz").read_bytes()
    monkeypatch.setattr(
        requests.Session, "get", lambda self, url, **_: _TileAnswer(tile)
    )


def test_the_first_call_downloads_the_missing_tiles(tmp_path, monkeypatch):
    _serve_the_tile_rising_to_the_east(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])

    road.create_elevation_metrics(cache_dir=cache_dir)

    # From column 2 (20 m) to column 5 (50 m), and the tile stays in the cache
    assert _metric_weights(road)[0, 1] == (pytest.approx(30), pytest.approx(0))
    assert (cache_dir / "elevation" / "skadi" / "N00E000.hgt.gz").is_file()


def test_a_call_that_deletes_its_tiles_deletes_the_tiles_it_downloaded(
    tmp_path, monkeypatch
):
    _serve_the_tile_rising_to_the_east(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])

    road.create_elevation_metrics(cache_dir=cache_dir, keep_tiles=False)

    assert _metric_weights(road)[0, 1] == (pytest.approx(30), pytest.approx(0))
    assert not (cache_dir / "elevation" / "skadi" / "N00E000.hgt.gz").exists()


def test_a_call_that_deletes_its_tiles_holds_few_tiles_on_the_disk(
    tmp_path, monkeypatch
):
    # 20 roads, one in each tile from `N00E000` to `N00E019`. The server answers
    # with the tile rising to the east, and counts the tiles on the disk.
    server = tmp_path / "server"
    rising_to_the_east = [[10 * column for column in range(11)]] * 11
    write_elevation_tile(server, "N00E000", rising_to_the_east)
    tile = (server / "elevation" / "skadi" / "N00E000.hgt.gz").read_bytes()
    folder = tmp_path / "cache" / "elevation" / "skadi"
    tiles_on_the_disk = []

    def answer(self, url, **_):
        tiles_on_the_disk.append(len(list(folder.glob("*.hgt.gz"))))
        return _TileAnswer(tile)

    monkeypatch.setattr(requests.Session, "get", answer)
    roads = GeoGraph(
        graph=[{j + 1: 30} if j % 2 == 0 else {j - 1: 30} for j in range(40)],
        nodes=[
            [0.5, east + 0.2 + 0.3 * end]
            for east in range(20)
            for end in (0, 1)
        ],
    )

    roads.create_elevation_metrics(
        cache_dir=tmp_path / "cache", keep_tiles=False
    )

    # Each road climbs 30 m. The disk never held more than the tiles that wait
    # for their read and the tile being read, and it holds none at the end.
    weights = _metric_weights(roads).values()
    assert {(round(gain), round(loss)) for gain, loss in weights} == {
        (30, 0),
        (0, 30),
    }
    assert max(tiles_on_the_disk) <= elevation_tiles.DOWNLOAD_THREADS + 1
    assert list(folder.glob("*.hgt.gz")) == []


def test_a_call_that_deletes_its_tiles_keeps_the_tiles_of_the_cache(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])

    road.create_elevation_metrics(cache_dir=tmp_path, keep_tiles=False)

    # The cache held the tile before the call, so the call does not delete it
    assert (tmp_path / "elevation" / "skadi" / "N00E000.hgt.gz").is_file()


def _weights_by_points(geograph):
    # The weights of `_metric_weights`, keyed by the points of the two nodes
    point = [tuple(node) for node in geograph.nodes]
    return {
        (point[origin_id], point[destination_id]): weights
        for (origin_id, destination_id), weights in _metric_weights(
            geograph
        ).items()
    }


def _node_elevations_by_points(geograph):
    # {point of a node: its elevation}
    return dict(zip(map(tuple, geograph.nodes), geograph.get_node_elevations()))


def test_a_saved_geograph_gives_the_same_elevations_from_its_file(
    tmp_path, monkeypatch
):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    # The node at 0.9 E is first in the file, which sorts the nodes on a
    # Hilbert curve. Its elevation must follow it.
    road = _two_way_road([0.5, 0.5], [0.5, 0.9], shape=[[0.5, 0.2]])
    road.create_elevation_metrics(cache_dir=tmp_path)
    road.save_as_scgraph(tmp_path / "road.scgraph")
    # Offline and without the tile, a read of a tile would raise
    shutil.rmtree(tmp_path / "elevation")
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    loaded = GeoGraph.load_from_scgraph(str(tmp_path / "road.scgraph"))
    metrics_of_the_file = loaded.metrics
    loaded.create_elevation_metrics()

    # The file holds the values in decimetres, 0.1 m apart, as the geograph
    # does. It does not hold the two metrics: only the call creates them.
    assert metrics_of_the_file == ["length"]
    assert _weights_by_points(loaded) == _weights_by_points(road)
    # The node at 0.5 E is in the valley, at 0 m, and the other at 100 m
    assert _node_elevations_by_points(loaded) == {
        (0.5, 0.5): 0,
        (0.5, 0.9): 100,
    }


def test_load_from_scgraph_creates_elevation_metrics_when_requested(
    tmp_path, monkeypatch
):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.5], [0.5, 0.9], shape=[[0.5, 0.2]])
    road.create_elevation_metrics(cache_dir=tmp_path)
    file_path = tmp_path / "road.scgraph"
    road.save_as_scgraph(file_path)
    shutil.rmtree(tmp_path / "elevation")
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    loaded = GeoGraph.load_from_scgraph(
        str(file_path), load_elevation_metrics=True
    )

    assert loaded.metrics == ["length", "elevation_gain", "elevation_loss"]
    assert _weights_by_points(loaded) == _weights_by_points(road)


def test_load_from_scgraph_lazy_forwards_load_elevation_metrics(
    tmp_path, monkeypatch
):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.5], [0.5, 0.9], shape=[[0.5, 0.2]])
    road.create_elevation_metrics(cache_dir=tmp_path)
    file_path = tmp_path / "road.scgraph"
    road.save_as_scgraph(file_path)
    shutil.rmtree(tmp_path / "elevation")
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    loaded = GeoGraph.load_from_scgraph(
        str(file_path), lazy=True, load_elevation_metrics=True
    )

    assert loaded.metrics == ["length", "elevation_gain", "elevation_loss"]


def test_load_from_scgraph_refuses_load_elevation_metrics_without_elevations(
    tmp_path,
):
    road = _two_way_road([0.5, 0.5], [0.5, 0.9])
    file_path = tmp_path / "road_no_elevation.scgraph"
    road.save_as_scgraph(file_path)

    with pytest.raises(ValueError, match="no elevations"):
        GeoGraph.load_from_scgraph(str(file_path), load_elevation_metrics=True)


def test_load_geograph_refuses_load_elevation_metrics_for_built_in_network(
    tmp_path,
):
    with pytest.raises(ValueError, match="network release"):
        GeoGraph.load_geograph(
            "marnet", cache_dir=tmp_path, load_elevation_metrics=True
        )


def test_loaders_refuse_non_bool_load_elevation_metrics(tmp_path):
    with pytest.raises(TypeError, match="bool"):
        GeoGraph.load_from_scgraph(
            str(tmp_path / "x.scgraph"), load_elevation_metrics="yes"
        )
    with pytest.raises(TypeError, match="bool"):
        GeoGraph.load_geograph("marnet", load_elevation_metrics=1)
    with pytest.raises(TypeError, match="bool"):
        GeoGraph.build_geograph("eurostat_sea_lanes", load_elevation_metrics=1)
