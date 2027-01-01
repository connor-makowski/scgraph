"""Tests of the elevations of a GeoGraph: `add_elevations`, `has_elevations`, the
elevation changes in the dictionary of an edge, and `get_node_elevations`.

Each test writes small elevation tiles into the cache folder `tmp_path`, so no
test downloads a tile. A test tile has 11 x 11 grid points, 0.1 degree apart, in
place of the 3,601 x 3,601 grid points of a real tile. Row 0 of a tile is its
north edge, and column 0 its west edge. A point at 0.5 N and 0.2 E is in row 5
and column 2 of the tile `N00E000`.

`add_elevations` reads each grid point as the mean of the 5 x 5 grid points around it.
Beside the wall of a valley, this square holds grid points of the valley and grid points
of the ground above it. Their mean is neither of the two elevations. So a test with a
valley or a ridge has a finer tile, and its nodes are 3 grid points or more from a wall.
"""

import io
import shutil

import pytest
import requests
from helpers import write_elevation_tile

from scgraph import GeoGraph
from scgraph.sources import elevation_tiles
from scgraph.utils import haversine

VOID = -32768
# 41 x 41 grid points, 0.025 degree apart. A valley at 0 m from 0.4 E to 0.6 E, and
# ground at 100 m elsewhere
VALLEY = [[0 if 16 <= column <= 24 else 100 for column in range(41)]] * 41
# The same grid. A ridge of 100 m from 0.4 E to 0.6 E, and flat ground at 0 m elsewhere
RIDGE = [[100 if 16 <= column <= 24 else 0 for column in range(41)]] * 41


def _two_way_road(start, end, shape=None, edge_class=None, edge_mode="road"):
    # A geograph of one road between two nodes, one edge each way. `shape`
    # gives the shape points of the edge from `start` to `end`, and
    # `edge_class` the name of the class of both edges, of the edge mode
    # `edge_mode`.
    return GeoGraph(
        graph=[{1: 100}, {0: 100}],
        nodes=[start, end],
        shapes=(None if shape is None else [{1: shape}, {0: shape[::-1]}]),
        class_table=edge_class
        and [{"name": edge_class, "edge_mode": edge_mode}],
        edge_classes=edge_class and [{1: edge_class}, {0: edge_class}],
    )


def _elevation_changes(geograph):
    # {(origin_id, destination_id): (elevation gain, elevation loss)}
    return {
        (edge["origin_id"], edge["destination_id"]): (
            edge["elevation_gain"],
            edge["elevation_loss"],
        )
        for edge in geograph.get_edges()
    }


def test_add_elevations_gives_the_gain_the_loss_and_the_steepest_grade(
    tmp_path,
):
    # The ground rises 100 m for each grid point to the east up to column 5, at
    # 500 m, then 1,000 m for each grid point
    gentle_then_steep = [
        [
            100 * column if column <= 5 else 1000 * column - 4500
            for column in range(11)
        ]
    ] * 11
    write_elevation_tile(tmp_path, "N00E000", gentle_then_steep)
    road = _two_way_road([0.5, 0.2], [0.5, 0.8])

    road.add_elevations(cache_dir=tmp_path)

    # From column 2 (200 m) to column 8 (3,500 m). The steepest grade is 1,000 m
    # over a grid step, 0.1 degree of longitude, and the file keeps 0.1 %.
    steep_grade = 100 * 1000 / haversine([0.5, 0.5], [0.5, 0.6], "m")
    changes = {
        (edge["origin_id"], edge["destination_id"]): (
            edge["elevation_gain"],
            edge["elevation_loss"],
            edge["steepest_grade_percent"],
        )
        for edge in road.get_edges()
    }
    assert changes == {
        (0, 1): (
            pytest.approx(3300),
            pytest.approx(0),
            pytest.approx(steep_grade, abs=0.05),
        ),
        # The reverse edge only descends: it climbs no grade
        (1, 0): (pytest.approx(0), pytest.approx(3300), 0),
    }


def _write_noisy_plain_beside_a_slope(tmp_path):
    # 41 x 41 grid points, 0.025 degree apart:
    # - West of 0.5 E, a flat plain at 100 m. Every second grid point reads 110 m, as
    #   the tiles do on the roof of a building.
    # - East of 0.5 E, a slope that rises 10 m at each column.
    write_elevation_tile(
        tmp_path,
        "N00E000",
        [
            [
                100 + 10 * (column - 20 if column > 20 else (row + column) % 2)
                for column in range(41)
            ]
            for row in range(41)
        ],
    )


def test_a_street_on_a_noisy_plain_climbs_little(tmp_path):
    _write_noisy_plain_beside_a_slope(tmp_path)
    street = _two_way_road([0.5, 0.05], [0.5, 0.4])

    street.add_elevations(cache_dir=tmp_path)

    # The street crosses 14 steps of the grid, at 100 m and 110 m in turn. Without the
    # mean, it climbs 10 m at every second step: 7 x 10 = 70 m. With the mean, it must
    # climb less than a tenth of this.
    assert _elevation_changes(street)[0, 1][0] < 70 / 10


def test_a_street_on_a_slope_beside_a_noisy_plain_keeps_its_climb(tmp_path):
    _write_noisy_plain_beside_a_slope(tmp_path)
    street = _two_way_road([0.5, 0.6], [0.5, 0.9])

    street.add_elevations(cache_dir=tmp_path)

    # The mean keeps the climb of a real slope. The street goes from column 24 to column
    # 36, and climbs 10 m at each column: 12 x 10 = 120 m.
    assert _elevation_changes(street)[0, 1] == (pytest.approx(120), 0)


def test_a_metric_of_the_caller_reads_the_elevations_of_an_edge(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", RIDGE)
    # From node 0 to node 1, both west of the ridge: a short road whose shape
    # crosses the ridge twice, and a longer road on the flat ground by node 2
    roads = GeoGraph(
        graph=[{1: 30, 2: 20}, {0: 30, 2: 20}, {0: 20, 1: 20}],
        nodes=[[0.5, 0.1], [0.5, 0.3], [0.8, 0.2]],
        shapes=[{1: [[0.5, 0.8]]}, {0: [[0.5, 0.8]]}, {}],
    )
    roads.add_elevations(cache_dir=tmp_path)

    roads.create_metric(
        "climb",
        edge_weight_fn=lambda edge: edge["elevation_gain"],
        off_graph_weight_per_km=0,
        units="m",
    )

    # The shortest route climbs 200 m over the ridge, and the route that climbs
    # the least goes by node 2
    route = roads.get_route(
        {"latitude": 0.5, "longitude": 0.1},
        {"latitude": 0.5, "longitude": 0.3},
        metric="climb",
        output_path=True,
    )
    assert route["path"] == [0, 2, 1]


def test_a_metric_created_before_add_elevations_reads_them_after(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", RIDGE)
    # The roads of the test above. The short road from node 0 to node 1 crosses
    # the ridge, and the longer road by node 2 stays on the flat ground.
    roads = GeoGraph(
        graph=[{1: 30, 2: 20}, {0: 30, 2: 20}, {0: 20, 1: 20}],
        nodes=[[0.5, 0.1], [0.5, 0.3], [0.8, 0.2]],
        shapes=[{1: [[0.5, 0.8]]}, {0: [[0.5, 0.8]]}, {}],
    )
    # Without elevations, the function gives 0 to every edge. The first query
    # builds the graph of the metric with these weights.
    roads.create_metric(
        "climb",
        edge_weight_fn=lambda edge: edge.get("elevation_gain", 0),
        off_graph_weight_per_km=0,
        units="m",
    )
    origin = {"latitude": 0.5, "longitude": 0.1}
    destination = {"latitude": 0.5, "longitude": 0.3}
    roads.get_route(origin, destination, metric="climb")

    roads.add_elevations(cache_dir=tmp_path)

    route = roads.get_route(
        origin, destination, metric="climb", output_path=True
    )
    assert route["path"] == [0, 2, 1]


# A function that reads an elevation on a network without elevations fails.
# The message says how to add the elevations.
def test_a_metric_that_reads_a_missing_elevation_names_add_elevations():
    roads = GeoGraph(graph=[{1: 30}, {0: 30}], nodes=[[0.5, 0.1], [0.5, 0.3]])

    with pytest.raises(KeyError, match="add_elevations"):
        roads.create_metric(
            "climb",
            edge_weight_fn=lambda edge: edge["elevation_gain"],
            off_graph_weight_per_km=0,
        )


def test_has_elevations_is_true_after_add_elevations(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    had_elevations = road.has_elevations

    road.add_elevations(cache_dir=tmp_path)

    assert (had_elevations, road.has_elevations) == (False, True)


def test_a_second_add_elevations_warns_and_changes_nothing(
    tmp_path, monkeypatch
):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    road.add_elevations(cache_dir=tmp_path)
    first_changes = _elevation_changes(road)
    # Offline and without the tile, a read of a tile would raise
    shutil.rmtree(tmp_path / "elevation")

    with pytest.warns(UserWarning, match="already has elevations"):
        road.add_elevations(cache_dir=tmp_path, offline=True)

    assert _elevation_changes(road) == first_changes


def test_elevation_gain_counts_a_hill_between_two_nodes(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", RIDGE)
    # Both nodes are west of the ridge, at 0 m. The shape point is east of it,
    # so the line crosses the ridge twice.
    road = _two_way_road([0.5, 0.1], [0.5, 0.3], shape=[[0.5, 0.8]])
    road.add_elevations(cache_dir=tmp_path)
    # Each crossing climbs 100 m and falls 100 m
    assert _elevation_changes(road)[0, 1] == (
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
    road.add_elevations(cache_dir=tmp_path)
    # From 80 m at the start to 100 m at the border, then to 140 m at the end
    assert _elevation_changes(road)[0, 1] == (
        pytest.approx(60),
        pytest.approx(0),
    )


def test_a_road_to_the_meridian_180_climbs_what_its_reverse_descends(tmp_path):
    # The ground rises 10 m for each grid point to the east, to 100 m on the
    # meridian 180. The road goes from 179.8 E to 180 E, in the tile N00E179.
    write_elevation_tile(
        tmp_path, "N00E179", [[10 * column for column in range(11)]] * 11
    )
    road = _two_way_road([0.5, 179.8], [0.5, 180.0])
    road.add_elevations(cache_dir=tmp_path)
    assert _elevation_changes(road) == {
        (0, 1): (pytest.approx(20), pytest.approx(0)),
        (1, 0): (pytest.approx(0), pytest.approx(20)),
    }


def test_a_road_along_the_meridian_180_has_the_elevations_of_its_tile(tmp_path):
    # Every point of the road is at 180 E, the east side of the tile N00E179. The
    # ground rises 10 m for each grid point to the north.
    write_elevation_tile(
        tmp_path, "N00E179", [[100 - 10 * row] * 11 for row in range(11)]
    )
    road = _two_way_road([0.3, 180.0], [0.5, 180.0])
    road.add_elevations(cache_dir=tmp_path)
    assert _elevation_changes(road) == {
        (0, 1): (pytest.approx(20), pytest.approx(0)),
        (1, 0): (pytest.approx(0), pytest.approx(20)),
    }


def test_add_elevations_offline_without_the_tile_raises(tmp_path):
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    with pytest.raises(FileNotFoundError, match="N00E000"):
        road.add_elevations(cache_dir=tmp_path, offline=True)
    assert not road.has_elevations


def test_get_node_elevations_offline_without_the_tile_raises(tmp_path):
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    with pytest.raises(FileNotFoundError, match="N00E000"):
        road.get_node_elevations(cache_dir=tmp_path, offline=True)


# The tiles mark a void with -32768, and the tiles of the United States also with
# 32767
@pytest.mark.parametrize("void", [VOID, 32767])
def test_a_void_grid_point_adds_no_climb(tmp_path, void):
    # Flat ground at 50 m, with a void at row 5 and column 3, on the road
    flat_with_a_void = [[50] * 11 for _ in range(11)]
    flat_with_a_void[5][3] = void
    write_elevation_tile(tmp_path, "N00E000", flat_with_a_void)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    road.add_elevations(cache_dir=tmp_path)
    assert _elevation_changes(road)[0, 1] == (0, 0)


def test_a_road_beside_the_water_does_not_dive_to_the_sea_floor(tmp_path):
    # Land at 10 m, and the bed of a fjord at -600 m from 0.3 E to 0.5 E, under
    # the road
    fjord = [[-600 if 12 <= column <= 20 else 10 for column in range(41)]] * 41
    write_elevation_tile(tmp_path, "N00E000", fjord)
    road = _two_way_road([0.5, 0.2], [0.5, 0.6])
    road.add_elevations(cache_dir=tmp_path)
    # The water reads sea level: the road dips from 10 m to 0 m and climbs back
    assert _elevation_changes(road)[0, 1] == (
        pytest.approx(10),
        pytest.approx(10),
    )


def test_a_sea_node_is_at_0_m_and_a_node_on_a_void_has_no_elevation(tmp_path):
    # Ground at 50 m, with a void at row 5 and column 3, under the first node.
    # The third node is 2 grid points from the void, so the void is among the 5 x 5
    # grid points of its mean. The mean leaves the void out.
    ground_with_a_void = [[50] * 11 for _ in range(11)]
    ground_with_a_void[5][3] = VOID
    write_elevation_tile(tmp_path, "N00E000", ground_with_a_void)
    road_and_sea = GeoGraph(
        graph=[{1: 100}, {0: 100}, {}],
        nodes=[[0.5, 0.3], [0.5, 0.6], [0.5, 0.5]],
        node_mode_table=[{"name": "road"}, {"name": "sea"}],
        node_mode_ids=[0, 1, 0],
    )

    elevations = road_and_sea.get_node_elevations(cache_dir=tmp_path)

    assert elevations == [None, 0, 50]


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
    route.add_elevations(cache_dir=tmp_path)
    assert _elevation_changes(route) == {(0, 1): (0, 0), (1, 0): (0, 0)}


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


def _load_bridge_over_the_valley(tmp_path, bridge_ways):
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
    return GeoGraph.load_from_osm(osm_file, classes=["primary"])


@pytest.mark.parametrize(
    "bridge_ways", [ONE_WAY, TWO_WAYS], ids=["one way", "two ways"]
)
def test_a_bridge_climbs_only_from_one_end_to_the_other(tmp_path, bridge_ways):
    pytest.importorskip("osmium")
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    bridge = _load_bridge_over_the_valley(tmp_path, bridge_ways)

    bridge.add_elevations(cache_dir=tmp_path)

    # Every node is at 100 m. The ground under the bridge falls 100 m and
    # climbs 100 m, but no edge of the bridge follows it.
    assert set(_elevation_changes(bridge).values()) == {(0, 0)}


def test_a_part_of_a_geograph_keeps_its_bridges(tmp_path):
    pytest.importorskip("osmium")
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    part = _load_bridge_over_the_valley(tmp_path, ONE_WAY).select(
        min_node_count_of_component=0
    )

    part.add_elevations(cache_dir=tmp_path)

    # As on the whole geograph: no edge of the bridge follows the valley
    assert set(_elevation_changes(part).values()) == {(0, 0)}


def test_a_node_inside_a_tunnel_lies_on_the_line_between_its_ends(tmp_path):
    pytest.importorskip("osmium")
    # Ground that rises 5 m in each column to the east, 0.05 degree wide, and a
    # ridge of 1,000 m at 0.4 E
    write_elevation_tile(
        tmp_path,
        "N00E000",
        [[1000 if column == 8 else 5 * column for column in range(21)]] * 21,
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
    route.add_elevations(cache_dir=tmp_path)
    weights = _elevation_changes(route)
    # Together they climb from 20 m to 50 m, whatever the rounding of the node
    # between them
    assert weights[0, 1][0] + weights[1, 2][0] == pytest.approx(30)
    # The steepest grade of the connector is its gain over its straight line,
    # and the file keeps 0.1 %
    connector = route.get_path_edges([1, 2])[0]
    connector_m = haversine([0.5, 0.444], [0.5, 0.5], "m")
    assert connector["steepest_grade_percent"] == pytest.approx(
        100 * connector["elevation_gain"] / connector_m, abs=0.05
    )


# A connector is a straight line that a pipeline draws. A shuttle train carries
# cars through a tunnel.
@pytest.mark.parametrize("edge_class", ["road_connector", "shuttle_train"])
def test_a_connector_or_a_shuttle_train_climbs_only_from_one_end_to_the_other(
    tmp_path, edge_class
):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    # An edge over the valley, from 0.2 E to 0.8 E
    edge = _two_way_road([0.5, 0.2], [0.5, 0.8], edge_class=edge_class)
    edge.add_elevations(cache_dir=tmp_path)
    # Both ends are at 100 m: the edge does not follow the valley
    assert _elevation_changes(edge) == {(0, 1): (0, 0), (1, 0): (0, 0)}


class _TileAnswer:
    # The answer of the server to the request of a tile, with what
    # `scgraph.infrastructure.files.download_file` reads of it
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

    road.add_elevations(cache_dir=cache_dir)

    # From column 2 (20 m) to column 5 (50 m), and the tile stays in the cache
    assert _elevation_changes(road)[0, 1] == (
        pytest.approx(30),
        pytest.approx(0),
    )
    assert (cache_dir / "elevation" / "skadi" / "N00E000.hgt.gz").is_file()


def test_a_call_that_deletes_its_tiles_deletes_the_tiles_it_downloaded(
    tmp_path, monkeypatch
):
    _serve_the_tile_rising_to_the_east(tmp_path, monkeypatch)
    cache_dir = tmp_path / "cache"
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])

    road.add_elevations(cache_dir=cache_dir, keep_tiles=False)

    assert _elevation_changes(road)[0, 1] == (
        pytest.approx(30),
        pytest.approx(0),
    )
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

    roads.add_elevations(cache_dir=tmp_path / "cache", keep_tiles=False)

    # Each road climbs 30 m. The disk never held more than the tiles that wait
    # for their read and the tile being read, and it holds none at the end.
    weights = _elevation_changes(roads).values()
    assert {(round(gain), round(loss)) for gain, loss in weights} == {
        (30, 0),
        (0, 30),
    }
    assert max(tiles_on_the_disk) <= elevation_tiles.DOWNLOAD_THREADS + 1
    assert list(folder.glob("*.hgt.gz")) == []


def test_a_call_that_deletes_its_tiles_keeps_the_tiles_of_the_cache(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])

    road.add_elevations(cache_dir=tmp_path, keep_tiles=False)

    # The cache held the tile before the call, so the call does not delete it
    assert (tmp_path / "elevation" / "skadi" / "N00E000.hgt.gz").is_file()


def _changes_by_points(geograph):
    # {(point of the origin, point of the destination): the elevation gain,
    # loss and steepest grade of the edge}
    point = [tuple(node) for node in geograph.nodes]
    return {
        (point[edge["origin_id"]], point[edge["destination_id"]]): (
            edge["elevation_gain"],
            edge["elevation_loss"],
            edge["steepest_grade_percent"],
        )
        for edge in geograph.get_edges()
    }


def test_a_saved_geograph_gives_the_same_elevations_from_its_file(
    tmp_path, monkeypatch
):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    # The node at 0.9 E is first in the file, which sorts the nodes on a
    # Hilbert curve. Its elevation must follow it.
    road = _two_way_road([0.5, 0.5], [0.5, 0.9], shape=[[0.5, 0.2]])
    road.add_elevations(cache_dir=tmp_path)
    road.save_as_scgraph(tmp_path / "road.scgraph")
    # Offline and without the tile, a read of a tile would raise
    shutil.rmtree(tmp_path / "elevation")
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    loaded = GeoGraph.load_from_scgraph(str(tmp_path / "road.scgraph"))

    # The file holds the values in decimetres and in permille, as the geograph
    # does. It holds no metric.
    assert loaded.metrics == ["length"]
    assert _changes_by_points(loaded) == _changes_by_points(road)
    # The node at 0.5 E is in the valley, at 0 m, and the other at 100 m
    elevations = dict(
        zip(map(tuple, loaded.nodes), loaded.get_node_elevations())
    )
    assert elevations == {(0.5, 0.5): 0, (0.5, 0.9): 100}


def test_a_saved_geograph_with_elevations_credits_the_tiles(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    road.add_elevations(cache_dir=tmp_path)
    road.save_as_scgraph(tmp_path / "road.scgraph")

    info = GeoGraph.get_scgraph_info(tmp_path / "road.scgraph")

    assert info["has_elevations"]
    assert "elevation" in [source["name"] for source in info["sources"]]


def test_an_edit_removes_the_elevations_their_credit_and_the_metrics_that_read_them(
    tmp_path,
):
    write_elevation_tile(tmp_path, "N00E000", VALLEY)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    road.add_elevations(cache_dir=tmp_path)
    road.create_metric(
        "climb",
        edge_weight_fn=lambda edge: edge["elevation_gain"],
        off_graph_weight_per_km=0,
    )
    # A function that reads no elevation computes its weights again
    road.create_metric(
        "double_length",
        edge_weight_fn=lambda edge: 2 * edge["length"],
        off_graph_weight_per_km=2,
    )

    with pytest.warns(UserWarning) as warnings_of_the_edit:
        road.remove_edge(1, 0)

    messages = " ".join(
        str(warning.message) for warning in warnings_of_the_edit
    )
    assert "removed its elevations" in messages
    assert "['climb']" in messages
    assert not road.has_elevations
    assert road.metrics == ["length", "double_length"]
    assert "elevation_gain" not in road.get_edges()[0]
    assert "elevation" not in [
        source["name"] for source in road.metadata["sources"]
    ]
