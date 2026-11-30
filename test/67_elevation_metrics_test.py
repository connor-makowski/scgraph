"""Tests of the metrics `elevation_gain` and `elevation_loss` of a GeoGraph.

Each test writes small elevation tiles into the cache folder `tmp_path`, so no
test downloads a tile. A test tile has 11 x 11 grid points, 0.1 degree apart, in
place of the 3,601 x 3,601 grid points of a real tile. Row 0 of a tile is its
north edge, and column 0 its west edge. A point at 0.5 N and 0.2 E is in row 5
and column 2 of the tile `N00E000`.
"""

import gzip
import struct
from pathlib import Path

import pytest

from scgraph import GeoGraph

VOID = -32768


def _write_tile(
    cache_dir: Path, name: str, elevations: list[list[int]]
) -> None:
    # A tile is gzip of signed 16-bit integers, big-endian, row after row
    grid = [elevation for row in elevations for elevation in row]
    folder = cache_dir / "elevation" / "skadi"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.hgt.gz").write_bytes(
        gzip.compress(struct.pack(f">{len(grid)}h", *grid))
    )


def _two_way_road(start, end, shape=None):
    # A geograph of one road between two nodes, one edge each way. `shape`
    # gives the shape points of the edge from `start` to `end`.
    return GeoGraph(
        graph=[{1: 100}, {0: 100}],
        nodes=[start, end],
        intermediate_nodes=(
            None if shape is None else [{1: shape}, {0: shape[::-1]}]
        ),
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
    _write_tile(tmp_path, "N00E000", rising_to_the_east)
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
    _write_tile(tmp_path, "N00E000", ridge)
    # Both nodes are west of the ridge, at 0 m. The shape point is east of it,
    # so the line crosses the ridge twice.
    road = _two_way_road([0.5, 0.1], [0.5, 0.3], shape=[[0.5, 0.8]])
    road.create_elevation_metrics(cache_dir=tmp_path)
    # Each crossing climbs 100 m and falls 100 m
    assert _metric_weights(road)[0, 1] == (
        pytest.approx(200),
        pytest.approx(200),
    )


def test_an_edge_across_a_tile_border_gets_the_climb_of_both_tiles(tmp_path):
    # The ground rises 10 m for each grid point to the east in `N00E000`, from
    # 0 to 100 m, then 20 m for each grid point in `N00E001`, from 100 m
    _write_tile(
        tmp_path, "N00E000", [[10 * column for column in range(11)]] * 11
    )
    _write_tile(
        tmp_path, "N00E001", [[100 + 20 * column for column in range(11)]] * 11
    )
    road = _two_way_road([0.5, 0.8], [0.5, 1.2])
    road.create_elevation_metrics(cache_dir=tmp_path)
    # From 80 m at 0.8 E to 100 m at the border, then to 140 m at 1.2 E
    assert _metric_weights(road)[0, 1] == (pytest.approx(60), pytest.approx(0))


def test_create_elevation_metrics_offline_without_the_tile_raises(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    with pytest.raises(FileNotFoundError, match="N00E000"):
        road.create_elevation_metrics(cache_dir=tmp_path)
    assert [metric["name"] for metric in road.metrics] == ["length"]


def test_a_void_grid_point_adds_no_climb(tmp_path):
    # Flat ground at 50 m, with a void at row 5 and column 3, on the road
    flat_with_a_void = [[50] * 11 for _ in range(11)]
    flat_with_a_void[5][3] = VOID
    _write_tile(tmp_path, "N00E000", flat_with_a_void)
    road = _two_way_road([0.5, 0.2], [0.5, 0.5])
    road.create_elevation_metrics(cache_dir=tmp_path)
    assert _metric_weights(road)[0, 1] == (0, 0)


def test_a_ferry_climbs_nothing(tmp_path):
    # Sea floor from -4,550 m in the west to -4,450 m in the east
    sea_floor = [[-4550 + 10 * column for column in range(11)]] * 11
    _write_tile(tmp_path, "N00E000", sea_floor)
    ferry = GeoGraph(
        graph=[{1: 100}, {0: 100}],
        nodes=[[0.5, 0.2], [0.5, 0.5]],
        classes=[{"name": "ferry", "edge_mode": "road"}],
        edge_classes=[{1: "ferry"}, {0: "ferry"}],
    )
    ferry.create_elevation_metrics(cache_dir=tmp_path)
    assert _metric_weights(ferry) == {(0, 1): (0, 0), (1, 0): (0, 0)}
