"""The elevation gain and the elevation loss of each edge of a geograph, from elevation
tiles.

This module is internal. `GeoGraph.create_elevation_metrics` calls it.

WORDS

- The "elevation" of a point is the height of the ground above sea level, in metres.
- An "elevation tile" holds the elevations of a square of 1 x 1 degree, on a grid.
  scgraph reads the tiles of the AWS Terrain Tiles in the format `skadi`.
- The "line" of an edge is its origin node, its shape points, then its destination node.
  `create_elevation_metrics` gives an empty line to an edge of the edge mode `sea`
  or `air`, or of the class `ferry`. The tiles hold the sea floor under a ship, and
  an edge with an empty line gets 0 and 0.
- The "elevation gain" of an edge is the sum of the rises along its line. Its
  "elevation loss" is the sum of the falls. Both are in metres, and both are zero or
  more.

WHAT IT ANSWERS

For each edge, two numbers: its elevation gain and its elevation loss. In the same
reads of the tiles, each node gets its elevation, rounded to the metre. The reverse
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
-32768 marks a "void": a grid point without an elevation. An "arc-second" is 1/3,600
of a degree. The grid points are 1 arc-second apart: 30.9 m from north to south, and
29.2 m from west to east at 19 N.
The reader takes the count of grid points from the length of the file, as GDAL does.

HOW THE TILES ARE STORED

A tile is downloaded once into the folder `elevation/skadi/` of the cache directory
(`scgraph.geograph_cache`): 13.2 MB for `N19W100`. A read decompresses it into an
`array("h")` of 25.9 MB.

Before it downloads, a call counts the tiles that the cache does not hold. Their size
may pass `scgraph.files.LARGE_DOWNLOAD_BYTES` (100 MB). The call then logs one warning
with their count and their size, at `LARGEST_TILE_BYTES` for each tile. Example: the
roads of Brazil touch at most 821 tiles, so the warning says "821 elevation tiles, up
to 10.8 GB".

HOW AN ELEVATION IS READ

The elevation of a point is the bilinear interpolation of the four grid points around
it: first along each of the two rows, then between the two rows. A point next to a
void gets no elevation.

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
   `SAMPLE_SPACING_M` metres between two of them. An edge that the caller marks,
   such as a bridge, a tunnel or a connector, takes the two ends of its line only.
   Put the edge in the group of the tile of each sample.
2. Warn if the missing tiles are large, then download them.
3. Read the tiles one after the other. For each edge of the group of a tile, read the
   elevation of each sample in this tile. Add each rise between two samples to the
   elevation gain, and each fall to the elevation loss. A sample without an
   elevation is skipped.
4. A border edge keeps the elevations of its samples until its last tile is read.
   Step 3 then sums its rises and falls.
5. Return the two arrays, by edge id.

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
wait for a tile, and two float64 arrays of 8 bytes per edge.

WHY THE RESULT IS RIGHT

- Each pair of consecutive samples adds its rise to the gain or its fall to the loss,
  never to both. So the gain minus the loss is the elevation of the last sample minus
  the elevation of the first one.
- The samples follow the line of the edge, not the straight line between its two
  nodes. So a climb between two nodes at the same elevation counts.
- A border edge sums its samples in their order along the line, after every tile is
  read. So it gets the same values as an edge in one tile.
- The tiles are a model of the ground with a grid of 30 m. They give the ground under
  a bridge, and the ground above a tunnel. So an edge on a bridge or in a tunnel
  reads its two ends only: its gain is the rise from its first end to its last end.

WHAT A METRIC DOES WITH THEM

A metric of fuel reads the length, the elevation gain and the elevation loss of an
edge. Example: the fuel model of Bektas and Laporte (2011) and Demir et al. (2012),
with no fuel given back downhill (Moradi, Arts and Velazquez-Martinez, 2025, Eq. 5),
gives a truck of 6,000 kg at 30 km/h 0.260 L on the street above uphill, 0.019 L
downhill, and 0.037 L on flat ground. scgraph ships no fuel model: the guide shows one.
"""

import gzip
import logging
import math
import os
import sys
from array import array
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from scgraph import files
from scgraph.edge_classes import (
    CLASSES_READ_AT_TWO_ENDS,
    CLASSES_WITHOUT_ELEVATION,
)
from scgraph.geograph_cache import ELEVATION_FOLDER
from scgraph.utils import haversine, resolve_cache_dir

logger = logging.getLogger(__name__)

# The subfolder of the cache folder `elevation/`: the format of the tiles
TILE_FORMAT = "skadi"
# In bytes: a tile of mountains, the largest kind, such as `N19W100`. A tile of
# sea is about 1.2 MB. So the warning before a download gives an upper bound.
LARGEST_TILE_BYTES = 13.2e6
VOID = -32768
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
# The largest value of a network file, in decimetres: a uint16
_MAX_DECIMETRES = 65535


def compute_elevation_changes(
    get_edge_line: Callable[[int], Sequence[Sequence[float]]],
    edge_count: int,
    cache_dir: str | os.PathLike | None = None,
    edge_takes_its_two_ends: Sequence[int] | None = None,
    keep_tiles: bool = True,
    get_node_point: Callable[
        [int], Sequence[float] | None
    ] = lambda node_id: None,
    node_count: int = 0,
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
        cache_dir: The cache directory that holds the folder `elevation/`.
            None is the cache directory of scgraph.
        edge_takes_its_two_ends: 1 for each edge that takes its two ends as
            its only samples, such as a bridge, by edge id, or None.
        keep_tiles: False downloads each missing tile just before its read and
            deletes it just after, so the disk holds one downloaded tile at a
            time. The tiles that the cache held before the call stay.
        get_node_point: A function that returns the point of a node from its id,
            or None for a node at sea level, which gets 0.
        node_count: The count of the nodes. Their ids go from 0 to
            node_count - 1.

    Returns:
        Two float64 arrays by edge id: the elevation gains, then the elevation
        losses. Then an int16 array by node id: the elevation of the node in
        metres, rounded, or `VOID` next to a void.

    Raises:
        FileNotFoundError: `SCGRAPH_OFFLINE` is `1`, and the cache does not
            hold a tile.
        requests.RequestException: A download failed.
    """

    def take_samples(edge_id, line):
        # A bridge or a tunnel does not follow the ground
        if edge_takes_its_two_ends and edge_takes_its_two_ends[edge_id]:
            return [line[0], line[-1]]
        return _sample_line(line)

    # 1. Put each edge in the group of each tile of its samples
    groups: dict[tuple[int, int], array] = {}
    tiles_left = {}  # by border edge: the count of its tiles not yet read
    for edge_id in range(edge_count):
        line = get_edge_line(edge_id)
        if not line:
            continue
        tiles = {_find_tile(point) for point in line}
        if len(tiles) > 1:
            tiles = {_find_tile(point) for point in take_samples(edge_id, line)}
            tiles_left[edge_id] = len(tiles)
        for tile in tiles:
            groups.setdefault(tile, array("i")).append(edge_id)
    node_groups: dict[tuple[int, int], array] = {}  # the nodes of each tile
    for node_id in range(node_count):
        point = get_node_point(node_id)
        if point is not None:
            node_groups.setdefault(_find_tile(point), array("i")).append(
                node_id
            )
    # 2. Download the missing tiles
    folder = resolve_cache_dir(cache_dir) / ELEVATION_FOLDER / TILE_FORMAT
    paths = {
        tile: folder / f"{_name_tile(tile)}.hgt.gz"
        for tile in {*groups, *node_groups}
    }
    missing = _find_missing_tiles(paths, folder)
    for tile in missing if keep_tiles else ():
        _download_tile(tile, paths[tile])
    # 3. Read each tile once. Sum the rises and falls of the edges of its group.
    gains = array("d", bytes(8 * edge_count))
    losses = array("d", bytes(8 * edge_count))
    node_elevations = array("h", bytes(2 * node_count))
    # 4. By border edge: the elevation of each sample, None for a sample of a
    # tile not yet read
    kept_elevations = {}
    for tile in sorted(paths):
        is_downloaded_now = not keep_tiles and tile in missing
        if is_downloaded_now:
            _download_tile(tile, paths[tile])
        grid = _read_tile(paths[tile])
        if is_downloaded_now:
            paths[tile].unlink()
        for node_id in node_groups.get(tile, ()):
            elevation = _get_elevation(grid, tile, get_node_point(node_id))
            node_elevations[node_id] = (
                VOID if elevation is None else round(elevation)
            )
        for edge_id in groups.get(tile, ()):
            samples = take_samples(edge_id, get_edge_line(edge_id))
            elevations = kept_elevations.pop(edge_id, [None] * len(samples))
            for sample_id, point in enumerate(samples):
                if edge_id not in tiles_left or _find_tile(point) == tile:
                    elevations[sample_id] = _get_elevation(grid, tile, point)
            if tiles_left.get(edge_id, 1) > 1:
                tiles_left[edge_id] -= 1
                kept_elevations[edge_id] = elevations
                continue
            known = [
                elevation for elevation in elevations if elevation is not None
            ]
            rises = [after - before for before, after in zip(known, known[1:])]
            gains[edge_id] = sum(rise for rise in rises if rise > 0)
            losses[edge_id] = -sum(rise for rise in rises if rise < 0)
        # Release this tile before the next read, so that one tile is in memory
        del grid
    return gains, losses, node_elevations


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


def encode_decimetres(metres: Iterable[float]) -> array:
    """Return the values in decimetres, as the uint16 array of a network file.

    Raises:
        ValueError: A value is above 6,553.5 m. It is never cut.
    """
    decimetres = array("H")
    for value in metres:
        if round(10 * value) > _MAX_DECIMETRES:
            raise ValueError(
                f"An edge climbs or descends {value:.1f} m: a network file "
                "stores 6,553.5 m at most"
            )
        decimetres.append(round(10 * value))
    return decimetres


def decode_decimetres(decimetres: array | memoryview) -> array:
    """Return the values of a uint16 array of decimetres, in metres."""
    return array("d", (value / 10 for value in decimetres))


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
        samples += (
            [
                start[0] + (end[0] - start[0]) * part / parts,
                start[1] + (end[1] - start[1]) * part / parts,
            ]
            for part in range(parts)
        )
    samples.append(line[-1])
    return samples


def _find_missing_tiles(paths: dict, folder: Path) -> set[tuple[int, int]]:
    """Return the tiles of `paths` that the cache does not hold. Raise offline,
    and warn when their size passes `files.LARGE_DOWNLOAD_BYTES`."""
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


def _download_tile(tile: tuple[int, int], path: Path) -> None:
    """Download one tile into its folder of the cache."""
    path.parent.mkdir(parents=True, exist_ok=True)
    name = _name_tile(tile)
    files.download_file(TILE_URL.format(name[:3], name), path)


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
    if VOID in (upper_left, upper_right, lower_left, lower_right):
        return None
    upper = upper_left + across * (upper_right - upper_left)
    lower = lower_left + across * (lower_right - lower_left)
    return upper + down * (lower - upper)
