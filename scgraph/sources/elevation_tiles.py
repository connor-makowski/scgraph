"""The elevation gain and the elevation loss of each edge of a geograph, and the
elevation of each node, from elevation tiles.

This module is internal. `GeoGraph.create_elevation_metrics` and
`GeoGraph.get_node_elevations` call it.

WORDS

- The "elevation" of a point is the height of the ground above sea level, in metres.
- An "elevation tile" holds the elevations of a square of 1 x 1 degree, on a grid.
  scgraph reads the tiles of the AWS Terrain Tiles in the format `skadi`.
- The "line" of an edge is its origin node, its shape points, then its destination node.
  An edge with an empty line gets 0 and 0. `create_elevation_metrics` gives an empty
  line to the edges of the classes of
  `find_class_ids_without_elevation`, such as a ferry: the tiles hold
  the sea floor under a ship.
- The "elevation gain" of an edge is the sum of the rises along its line. Its
  "elevation loss" is the sum of the falls. Both are in metres, and both are zero or
  more.

WHAT IT ANSWERS

For each edge, two numbers: its elevation gain and its elevation loss. In the same
reads of the tiles, each node gets its elevation. The reverse
edge of an edge has the same line in the other direction. So its gain is the loss of
the edge.

Example: a residential street in the west of Mexico City goes from the OSM node
2335902133 to the OSM node 2335914457. It is 151 m long. Its line rises from 2,369.6 m
to 2,394.4 m and never falls: elevation gain 24.8 m, elevation loss 0 m.

WHAT IT READS

The tile `N19W100` covers the latitudes 19 to 20 N and the longitudes 100 to 99 W. A
tile is named by its south-west corner. The file is gzip. It holds 3,601 x 3,601
signed 16-bit integers, big-endian, row after row. The first row is the north edge,
and a row goes from west to east. Each integer is an elevation in metres. The value
-32768 marks a "void": a grid point without an elevation. The tiles of the United
States also mark a void with 32767, so a value above 9,000 m is a void too. An
"arc-second" is 1/3,600
of a degree. The grid points are 1 arc-second apart: 30.9 m from north to south, and
29.2 m from west to east at 19 N.
The reader takes the count of grid points from the length of the file, as GDAL does.

HOW THE TILES ARE STORED

A tile is downloaded once into the folder `elevation/skadi/` of the cache directory
(`scgraph.network_distribution.cache_directory`): 13.2 MB for `N19W100`. A read decompresses it into an
`array("h")` of 25.9 MB.

Before it downloads, a call counts the tiles that the cache does not hold. Their size
may pass `scgraph.infrastructure.files.LARGE_DOWNLOAD_BYTES` (100 MB). The call then logs one warning
with their count and their size, at `LARGEST_TILE_BYTES` (19 MB) for each tile: an
upper bound.

HOW AN ELEVATION IS READ

The elevation of a point is the bilinear interpolation of the four grid points around
it: first along each of the two rows, then between the two rows. A point next to a
void gets no elevation. A grid point below 0 m reads 0 m. Under water, the tiles give
the bed of the sea or of a fjord: in the tiles of the Sognefjord, two grid points 30 m
apart hold 1 m and -679 m. A road beside the water must not dive to that bed. The few
roads below sea level, such as at the Dead Sea, then read 0 m.

Example: the Zocalo, at 19.4326 N, 99.1332 W, is in the tile `N19W100`. It lies
between the rows 2,042 and 2,043, at 0.64 of the way down, because (20 - 19.4326) x
3,600 = 2,042.64. It lies between the columns 3,120 and 3,121, at 0.48 of the way
across. The upper row holds 2,226 and 2,228 m, and the lower row 2,227 and 2,230 m.
The upper row gives 2,226 + 0.48 x 2 = 2,226.96 m, and the lower row 2,228.44 m. The
point gets 2,226.96 + 0.64 x 1.48 = 2,227.9 m.

HOW A CALL RUNS

The time of a call must not depend on the order of the edges, so each tile is read
once. A "group" holds the ids of the edges whose samples fall in one tile. A "border
edge" has samples in two tiles or more.

1. For each edge, take "samples" along its line: its points, and one point every
   `SAMPLE_SPACING_M` metres between two of them.
   Put the edge in the group of the tile of each sample, and each node in the group
   of the tile of its point.
2. Warn if the missing tiles are large. Threads then download the missing tiles,
   `DOWNLOAD_THREADS` at a time, in the order of the reads of step 3.
3. Read the tiles one after the other, each once it is on the disk. For each edge of the group of a tile, read the
   elevation of each sample in this tile. Add each rise between two samples to the
   elevation gain, and each fall to the elevation loss. A sample without an
   elevation is skipped. Each node of the group gets the elevation of its point.
4. A border edge keeps the elevations of its samples until its last tile is read.
   Step 3 then sums its rises and falls.
5. Return the gains and the losses by edge id, and the elevations by node id.

Example: the street above has no shape point and is 151 m long. With a spacing of
30 m, its line has 6 parts and 7 samples, all in `N19W100`. In Mexico City, the
meridian 99 W is the border between `N19W100` and `N19W099`.

When all the points of an edge are in one tile, step 1 does not compute its samples.
The samples are then in the same tile, because a tile is a square of latitudes and
longitudes.

MEMORY

A call holds one decompressed tile (25.9 MB) and the groups: 4 bytes for each pair of
an edge and a tile. The streets of Mexico City (the classes primary, secondary,
tertiary and residential of the BBBike extract `MexicoCity`) have 278,928 edges, so
their groups take 1.1 MB. A call also holds the elevations of the border edges that
wait for a tile, two float64 arrays of 8 bytes per edge, and 4 bytes of group and 8
bytes of elevation for each node.

WHY THE RESULT IS RIGHT

- Each pair of consecutive samples adds its rise to the gain or its fall to the loss,
  never to both. So the gain minus the loss is the elevation of the last sample minus
  the elevation of the first one: the difference of the elevations of the two nodes.
  The elevations of the nodes are rounded to the metre only at the end of a call
  (`round_elevations`), as a file stores them. A bridge takes its gain and loss from
  the same unrounded elevations of its nodes. So along a chain of edges and bridges,
  the gains minus the losses add up to the difference of the two end nodes. Only the
  decimetres in which each gain and loss is stored add up to 0.1 m for each edge.
- The samples follow the line of the edge, not the straight line between its two
  nodes. So a climb between two nodes at the same elevation counts.
- A border edge sums its samples in their order along the line, after every tile is
  read. So it gets the same values as an edge in one tile.
- The tiles are a model of the ground with a grid of 30 m. They give the ground under
  a bridge, and the ground above a tunnel. So `create_elevation_metrics` gives a
  bridge, a tunnel and a connector an empty line here, and computes their gain and
  loss from the elevations of their two end nodes.
"""

import gzip
import itertools
import logging
import math
import threading
import os
import sys
from array import array
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scgraph.infrastructure import files
from scgraph.network_distribution.cache_directory import ELEVATION_FOLDER
from scgraph.geometry.distances import haversine
from scgraph.network_distribution.cache_directory import resolve_cache_dir

logger = logging.getLogger(__name__)

# The subfolder of the cache folder `elevation/`: the format of the tiles
TILE_FORMAT = "skadi"
# In bytes: the largest tiles, of high mountains, such as `N27E086` (18.9 MB). A tile
# of sea is about 1.2 MB. So the warning before a download gives an upper bound.
LARGEST_TILE_BYTES = 19e6
# The count of tiles downloaded at once. One download from S3 runs at a few MB/s, so
# 8 fill the link of a GitHub runner. With keep_tiles=False, the disk then holds at
# most 8 tiles that wait for their read: about 150 MB.
DOWNLOAD_THREADS = 8
# The value that a node without an elevation stores
VOID = -32768
# In metres: above this value, a grid point is a void too. The tiles of the United
# States mark a void with 32767 (13,551 grid points of `N41W072`), and no point of
# the Earth is above 9,000 m.
HIGHEST_GROUND_M = 9000
# In metres: the step of the grid of the tiles, 1 arc-second
SAMPLE_SPACING_M = 30
# The record of the tiles, in the form of a row of the `SOURCE_TABLE` of a pipeline.
# `network_file.write` puts it in the header of a file with elevations.
SOURCE = {
    "name": "elevation",
    "url": "https://s3.amazonaws.com/elevation-tiles-prod/skadi/",
    "credit": (
        "AWS Terrain Tiles. ArcticDEM terrain data DEM(s) were created from "
        "DigitalGlobe, Inc., imagery and funded under National Science "
        "Foundation awards 1043681, 1559691, and 1542736; Australia terrain "
        "data © Commonwealth of Australia (Geoscience Australia) 2017; Austria "
        "terrain data © offene Daten Österreichs – Digitales Geländemodell "
        "(DGM) Österreich; Canada terrain data contains information licensed "
        "under the Open Government Licence – Canada; Europe terrain data "
        "produced using Copernicus data and information funded by the European "
        "Union - EU-DEM layers; Global ETOPO1 terrain data U.S. National "
        "Oceanic and Atmospheric Administration; Mexico terrain data source: "
        "INEGI, Continental relief, 2016; New Zealand terrain data Copyright "
        "2011 Crown copyright (c) Land Information New Zealand and the New "
        "Zealand Government (All rights reserved); Norway terrain data © "
        "Kartverket; United Kingdom terrain data © Environment Agency copyright"
        " and/or database right 2015. All rights reserved; United States 3DEP "
        "(formerly NED) and global GMTED2010 and SRTM terrain data courtesy of "
        "the U.S. Geological Survey."
    ),
    "license": "LicenseRef-Terrain-Tiles",
    "license_url": "https://github.com/tilezen/joerd/blob/master/docs/attribution.md",
}
TILE_URL = SOURCE["url"] + "{}/{}.hgt.gz"
# The classes whose edges climb nothing, as the edge modes `sea` and `air`: a
# vehicle ferry floats above the sea floor that the elevation tiles give
CLASSES_WITHOUT_ELEVATION = frozenset({"ferry"})
# The classes whose edges take the elevations of their two ends only. A connector is
# a straight line that a pipeline draws between a hub and a road or a railway.
CLASSES_READ_AT_TWO_ENDS = frozenset({"road_connector", "rail_connector"})


def find_class_ids_without_elevation(class_rows: list[dict]) -> set[int]:
    """Return the ids of the classes whose edges get 0 gain and 0 loss: a class of
    the edge mode `sea` or `air`, and each class of `CLASSES_WITHOUT_ELEVATION`.

    Args:
        class_rows: The classes, as rows `{"name": ..., "edge_mode": ...}`. The id
            of a class is the position of its row.
    """
    return {
        class_id
        for class_id, row in enumerate(class_rows)
        if row["edge_mode"] in ("sea", "air")
        or row["name"] in CLASSES_WITHOUT_ELEVATION
    }


def find_class_ids_read_at_two_ends(class_rows: list[dict]) -> set[int]:
    """Return the ids of the classes of `CLASSES_READ_AT_TWO_ENDS`: their edges take
    the elevations of their two ends only."""
    names = CLASSES_READ_AT_TWO_ENDS
    return {i for i, row in enumerate(class_rows) if row["name"] in names}


def compute_elevation_changes(
    *,
    get_edge_line: Callable[[int], Sequence[Sequence[float]]],
    edge_count: int,
    get_node_point: Callable[[int], Sequence[float] | None],
    node_count: int,
    cache_dir: str | os.PathLike | None,
    keep_tiles: bool,
) -> tuple[array, array, array]:
    """Return the elevation gain and the elevation loss of each edge, in metres,
    and the elevation of each node, in the same reads of the tiles.

    The module docstring explains the steps of a call.

    Args:
        get_edge_line: A function that returns the line of an edge from its
            id: a list of [latitude, longitude] points. The call reads each line
            twice: in step 1, and when step 3 reads the tile of the edge. A
            border edge is read once more for each other tile. An empty line
            gives 0 and 0, and reads no tile.
        edge_count: The count of the edges. Their ids go from 0 to
            edge_count - 1.
        get_node_point: A function that returns the point of a node from its id,
            or None for a node that gets 0 and reads no tile.
        node_count: The count of the nodes. Their ids go from 0 to
            node_count - 1.
        cache_dir: The cache directory that holds the folder `elevation/`.
            None is the cache directory of scgraph.
        keep_tiles: False downloads each missing tile just before its read and
            deletes it just after, so the disk holds one downloaded tile at a
            time. The tiles that the cache held before the call stay.

    Returns:
        Two float64 arrays by edge id: the elevation gains, then the elevation
        losses. Then a float64 array by node id: the elevation of the node in
        metres, or NaN next to a void. `round_elevations` rounds it as a file
        stores it.

    Raises:
        FileNotFoundError: `SCGRAPH_OFFLINE` is `1`, and the cache does not
            hold a tile.
        requests.RequestException: A download failed.
    """
    # 1. Put each edge in the group of each tile of its samples, and each node in
    # the group of the tile of its point. A "border edge" has samples in two
    # tiles or more: `border_tiles_left` counts its tiles that are not yet read.
    edge_groups: dict[tuple[int, int], array] = {}
    border_tiles_left = {}
    for edge_id in range(edge_count):
        line = get_edge_line(edge_id)
        if not line:
            continue
        tiles = {_find_tile(point) for point in line}
        if len(tiles) > 1:
            tiles = {_find_tile(point) for point in _sample_line(line)}
            border_tiles_left[edge_id] = len(tiles)
        for tile in tiles:
            edge_groups.setdefault(tile, array("i")).append(edge_id)
    node_groups: dict[tuple[int, int], array] = {}
    for node_id in range(node_count):
        point = get_node_point(node_id)
        if point is not None:
            node_groups.setdefault(_find_tile(point), array("i")).append(
                node_id
            )
    # 2. Check the missing tiles, then download them when the call keeps them
    folder = resolve_cache_dir(cache_dir) / ELEVATION_FOLDER / TILE_FORMAT
    paths = {
        tile: folder / f"{_name_tile(tile)}.hgt.gz"
        for tile in {*edge_groups, *node_groups}
    }
    missing = _check_missing_tiles(paths, folder)
    # 3. Read each tile once. Sum the rises and falls of the edges of its group.
    gains = array("d", bytes(8 * edge_count))
    losses = array("d", bytes(8 * edge_count))
    node_elevations = array("d", bytes(8 * node_count))
    # By border edge: the elevation of each sample, or None before its tile
    kept_elevations = {}
    for tile in _wait_for_tiles(sorted(paths), paths, missing, keep_tiles):
        is_downloaded_now = tile in missing and not keep_tiles
        tile_grid = _read_tile(paths[tile])
        if is_downloaded_now:
            paths[tile].unlink()
        for node_id in node_groups.get(tile, ()):
            point = get_node_point(node_id)
            elevation = _get_elevation(tile_grid, tile, point)
            node_elevations[node_id] = (
                math.nan if elevation is None else elevation
            )
        for edge_id in edge_groups.get(tile, ()):
            samples = _sample_line(get_edge_line(edge_id))
            is_border_edge = edge_id in border_tiles_left
            elevations = kept_elevations.pop(edge_id, [None] * len(samples))
            for sample_id, point in enumerate(samples):
                if not is_border_edge or _find_tile(point) == tile:
                    elevations[sample_id] = _get_elevation(
                        tile_grid, tile, point
                    )
            if is_border_edge:
                border_tiles_left[edge_id] -= 1
                if border_tiles_left[edge_id]:
                    # 4. Keep the elevations until the last tile of the edge
                    kept_elevations[edge_id] = elevations
                    continue
            known = [
                elevation for elevation in elevations if elevation is not None
            ]
            rises = [after - before for before, after in zip(known, known[1:])]
            gains[edge_id] = sum(rise for rise in rises if rise > 0)
            losses[edge_id] = -sum(rise for rise in rises if rise < 0)
        # Release this tile before the next read, so that one tile is in memory
        del tile_grid
    return gains, losses, node_elevations


def round_elevations(elevations: array) -> array:
    """Return the elevations of the nodes rounded to the metre, as the int16
    array of a network file: NaN, next to a void, becomes `VOID`."""
    return array(
        "h",
        (VOID if math.isnan(value) else round(value) for value in elevations),
    )


def _find_tile(point: Sequence[float]) -> tuple[int, int]:
    """Return the south-west corner of the tile of a point, in degrees. A point
    on the meridian 180 or on the pole is in the last tile."""
    return min(math.floor(point[0]), 89), min(math.floor(point[1]), 179)


def _name_tile(tile: tuple[int, int]) -> str:
    """Return the name of a tile from its south-west corner: (19, -100) is
    `N19W100`."""
    south, west = tile
    return f"{'NS'[south < 0]}{abs(south):02d}{'EW'[west < 0]}{abs(west):03d}"


def _sample_line(line: Sequence[Sequence[float]]) -> list[Sequence[float]]:
    """Return the samples of a line: its points, and one point every
    `SAMPLE_SPACING_M` metres or less between two of them."""
    samples = []
    for start, end in zip(line, line[1:]):
        parts = max(1, math.ceil(haversine(start, end, "m") / SAMPLE_SPACING_M))
        # A part that crosses the meridian 180 goes the short way round, and its
        # samples come back into the longitudes from -180 to 180. The points of
        # the line keep their longitude: a line whose points are all in one tile
        # is read in this tile only, and a point at 180 E moved to 180 W would
        # read a wrong grid point there.
        east = (end[1] - start[1] + 180) % 360 - 180
        samples.append(start)
        samples += (
            [
                start[0] + (end[0] - start[0]) * part / parts,
                (start[1] + east * part / parts + 180) % 360 - 180,
            ]
            for part in range(1, parts)
        )
    samples.append(line[-1])
    return samples


def _check_missing_tiles(paths: dict, folder: Path) -> set[tuple[int, int]]:
    """Return the tiles of `paths` that the cache does not hold. Raise offline when
    a tile is missing, and warn when their size passes
    `files.LARGE_DOWNLOAD_BYTES`."""
    missing = {tile for tile, path in paths.items() if not path.is_file()}
    if missing and files.is_offline():
        raise FileNotFoundError(
            f"SCGRAPH_OFFLINE is 1, and {folder} does not hold the elevation "
            f"tile {_name_tile(min(missing))} ({len(missing)} tiles are missing)"
        )
    if len(missing) * LARGEST_TILE_BYTES > files.LARGE_DOWNLOAD_BYTES:
        logger.warning(
            "Downloading %d elevation tiles, up to %.1f GB, into %s/%s of the "
            "cache directory",
            len(missing),
            len(missing) * LARGEST_TILE_BYTES / 1e9,
            ELEVATION_FOLDER,
            TILE_FORMAT,
        )
    return missing


def _wait_for_tiles(
    tiles: list[tuple[int, int]],
    paths: dict,
    missing: set[tuple[int, int]],
    keep_tiles: bool,
) -> Iterator[tuple[int, int]]:
    """Yield the tiles in their order, each once it is on the disk. Threads download
    the missing tiles ahead of the reads. With `keep_tiles` False, at most
    `DOWNLOAD_THREADS` downloaded tiles wait for their read, and a call that stops
    removes them."""
    queue = iter([tile for tile in tiles if tile in missing])
    sessions = threading.local()

    def download(tile):
        # A session is not safe across threads, so each thread has its own
        if not hasattr(sessions, "session"):
            sessions.session = files.create_retry_session()
        _download_tile(tile, paths[tile], sessions.session)

    downloads = {}
    pool = ThreadPoolExecutor(DOWNLOAD_THREADS)

    def start(count):
        for tile in itertools.islice(queue, count):
            downloads[tile] = pool.submit(download, tile)

    try:
        start(len(missing) if keep_tiles else DOWNLOAD_THREADS)
        for tile in tiles:
            if tile in downloads:
                # A failed download raises its error here, before the read
                downloads.pop(tile).result()
                start(0 if keep_tiles else 1)
            yield tile
    finally:
        pool.shutdown(cancel_futures=True)
        for tile, done in downloads.items():
            if not keep_tiles and done.done() and done.exception() is None:
                paths[tile].unlink()


def _download_tile(tile: tuple[int, int], path: Path, session) -> None:
    """Download one tile into its folder of the cache, with the session that tries
    a request again (`files.create_retry_session`)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    name = _name_tile(tile)
    files.download_file(TILE_URL.format(name[:3], name), path, session)


def _read_tile(path: Path) -> tuple[array, int]:
    """Return the elevations of a tile, row after row from the north, and the
    count of grid points in a row."""
    grid = array("h")
    with gzip.open(path) as file:
        # Parts of 1 MiB: the call never holds the bytes and the array together
        while part := file.read(1 << 20):
            grid.frombytes(part)
    if sys.byteorder == "little":
        grid.byteswap()
    side = math.isqrt(len(grid))
    if side * side != len(grid):
        raise ValueError(f"{path} is not a square grid of elevations")
    return grid, side


def _get_elevation(
    tile_grid: tuple[array, int], tile: tuple[int, int], point: Sequence[float]
) -> float | None:
    """Return the elevation of a point of a tile, in metres, or None next to a
    void."""
    grid, side = tile_grid
    south, west = tile
    row = (south + 1 - point[0]) * (side - 1)
    column = (point[1] - west) * (side - 1)
    # A point on the south edge or on the east edge reads the last two rows or
    # the last two columns
    upper_row, left_column = min(int(row), side - 2), min(int(column), side - 2)
    down, across = row - upper_row, column - left_column
    first = upper_row * side + left_column
    upper_left, upper_right = grid[first], grid[first + 1]
    lower_left, lower_right = grid[first + side], grid[first + side + 1]
    corners = (upper_left, upper_right, lower_left, lower_right)
    if VOID in corners or max(corners) > HIGHEST_GROUND_M:
        return None
    # A grid point under water holds the bed of the sea: it reads sea level
    upper_left, upper_right = max(0, upper_left), max(0, upper_right)
    lower_left, lower_right = max(0, lower_left), max(0, lower_right)
    upper = upper_left + across * (upper_right - upper_left)
    lower = lower_left + across * (lower_right - lower_left)
    return upper + down * (lower - upper)
