"""The elevation gain, the elevation loss and the steepest grade of each edge of a
network, and the elevation of each node, from elevation tiles.

This module is internal. `compute_edge_elevations` gives the elevation arrays of a
network. `GeoGraph.add_elevations` and the step `step3_elevation` of the pipelines call
it. `GeoGraph.get_node_elevations` calls `compute_node_elevations`. Both functions
apply the rules of `scgraph.network_model.elevations` to the elevations that they read
in the tiles.

WORDS

- The "elevation" of a point is the height of the ground above sea level, in metres.
- An "elevation tile" holds the elevations of a square of 1 x 1 degree, on a grid.
  scgraph reads the tiles of the AWS Terrain Tiles in the format `skadi`.
- The "line" of an edge is its origin node, its shape points, then its destination node.
  An edge with an empty line gets 0 and 0. `compute_edge_elevations` gives an empty
  line to an edge that climbs nothing, such as a ferry, by the rules of
  `scgraph.network_model.elevations`.
- The "elevation gain" of an edge is the sum of the rises along its line. Its
  "elevation loss" is the sum of the falls. Both are in metres, and both are zero or
  more.
- The "steepest grade" of an edge is the largest rise over run between two samples
  that follow each other on its line, in percent. A "sample" is a point of the line
  where the call reads the elevation (HOW A CALL RUNS). The run is the metres along
  the line between the two samples. The steepest grade of an edge that never climbs
  is 0.

WHAT IT ANSWERS

For each edge, three numbers: its elevation gain, its elevation loss and its steepest
grade. In the same reads of the tiles, each node gets its elevation. The reverse
edge of an edge has the same line in the other direction. So its gain is the loss of
the edge.

Example: a residential street in the west of Mexico City goes from the OSM node
2335902133 to the OSM node 2335914457. It is 151 m long. Its line rises from 2,366.5 m
to 2,394.0 m and never falls: elevation gain 27.5 m, elevation loss 0 m.

Example of a grade: three samples 30 m apart read 100 m, 103 m and 104.5 m. The two
rises are 3 m and 1.5 m over 30 m: grades of 10 % and 5 %. The steepest grade is 10 %.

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

Each grid point has an error of a few metres, because the tiles often give the top of a
building or of a tree. On a flat street, the samples then go up and down. The elevation
gain adds up every rise, so it adds up these errors. Without a correction, the streets
on the flat bed of an old lake in Mexico City climb 14.8 m for each km.

To lower this false climb, the reader never uses a grid point alone. It uses the "mean" of
a grid point: the mean of the 25 grid points in the square of 5 x 5 around it.

Example: nine grid points of this lake bed follow each other to the east, from 19.40 N,
99.02 W. They cover 233 m:

| | Elevations in metres | Sum of the rises |
|---|---|---|
| Grid points | 2233, 2232, 2232, 2234, 2233, 2231, 2230, 2234, 2236 | 2 + 4 + 2 = 8 m |
| Their means | 2232.9, 2233.2, 2233.2, 2233.1, 2233.2, 2233.5, 2233.9, 2234.5, 2235.2 | 2.4 m |

The mean does not change a regular slope. On a slope of 10 m for each row, the rows of a
square are at 10, 20, 30, 40 and 50 m. Their mean is 30 m, the elevation of the centre.

The elevation of a point comes from the means of the four grid points around it, by
bilinear interpolation: first along each of the two rows, then between the two rows.

Example: the Zocalo, the central plaza of Mexico City, is at 19.4326 N, 99.1332 W, in the
tile `N19W100`.

1. Its row is (20 - 19.4326) x 3,600 = 2,042.64. So it lies between the rows 2,042 and
   2,043, at 0.64 of the way down. In the same way, it lies between the columns 3,120
   and 3,121, at 0.48 of the way across.
2. The four grid points around it have these values. The means are higher, because
   higher grid points are near, up to 2,247 m:

   | | Column 3,120 | Column 3,121 |
   |---|---|---|
   | Row 2,042 | 2,226 m, mean 2,233.60 m | 2,228 m, mean 2,232.76 m |
   | Row 2,043 | 2,227 m, mean 2,234.16 m | 2,230 m, mean 2,233.08 m |

3. Along the upper row: 2,233.60 - 0.48 x 0.84 = 2,233.20 m. Along the lower row:
   2,234.16 - 0.48 x 1.08 = 2,233.64 m.
4. Between the two rows: 2,233.20 + 0.64 x 0.44 = 2,233.5 m, the elevation of the Zocalo.

Three cases have their own rule:

| Case | Rule |
|---|---|
| A void | It has no mean. A point with a void among its four grid points gets no elevation. The mean of another grid point leaves the void out |
| A grid point below 0 m | It counts as 0 m. Under water, the tiles give the bed of the sea or of a fjord: in the tiles of the Sognefjord, two grid points 30 m apart hold 1 m and -679 m. A road beside the water must not dive to that bed. The few roads below sea level, such as at the Dead Sea, then read 0 m |
| A grid point near an edge of the tile | The square must stay inside the tile, so that a mean reads one tile only. When it loses rows on one side, it also loses them on the other side. It has 3 rows when the grid point is 1 row from the edge, and 1 row on the edge. The columns follow the same rule |

Example of the last case: a slope rises 10 m for each row, from 0 m at the edge of the
tile. The next row is at 10 m. Its square has the rows at 0, 10 and 20 m, and their mean
is 10 m. With a fourth row, at 30 m, the mean would be 15 m: 5 m too high.

Two tiles share the grid points of their common edge. The rule gives the same mean in the
two tiles, because the square there has one row (or one column), which both tiles hold.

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
   elevation gain, and each fall to the elevation loss. Keep the steepest grade of
   these pairs of samples. A sample without an elevation is skipped. Each node of the
   group gets the elevation of its point.
4. A border edge keeps the elevations of its samples until its last tile is read.
   Step 3 then sums its rises and falls.
5. Return the gains, the losses and the steepest grades by edge id, and the
   elevations by node id.

Example: the street above has no shape point and is 151 m long. With a spacing of
30 m, its line has 6 parts and 7 samples, all in `N19W100`. In Mexico City, the
meridian 99 W is the border between `N19W100` and `N19W099`.

When all the points of an edge are in one tile, step 1 does not compute its samples.
The samples are then in the same tile, because a tile is a square of latitudes and
longitudes.

MEMORY

A call holds one decompressed tile (25.9 MB), up to `MAX_COUNT_OF_KEPT_MEANS` means of
its grid points (up to 26 MB), and the groups: 4 bytes for each pair of an edge and a
tile. The streets of Mexico City (the classes primary, secondary,
tertiary and residential of the BBBike extract `MexicoCity`) have 278,928 edges, so
their groups take 1.1 MB. A call also holds the elevations of the border edges that
wait for a tile, three float64 arrays of 8 bytes per edge, and 4 bytes of group and 8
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
  a bridge, and the ground above a tunnel. So `compute_edge_elevations` gives a
  bridge, a tunnel and a connector an empty line here, and computes their gain, loss
  and grade from the elevations of their two end nodes
  (`scgraph.network_model.elevations.compute_elevation_changes_between_ends`).
"""

import functools
import gzip
import itertools
import logging
import math
import threading
import os
import sys
from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scgraph.infrastructure import files
from scgraph.network_distribution.cache_directory import ELEVATION_FOLDER
from scgraph.geometry.distances import haversine
from scgraph.network_distribution.cache_directory import resolve_cache_dir
from scgraph.network_model.array_views import EdgeShapes, NodePoints
from scgraph.network_model.elevations import (
    ELEVATION_SOURCE_NAME,
    MAX_METRES,
    VOID,
    classify_edges_for_elevations,
    compute_elevation_changes_between_ends,
    encode_decimetres,
    encode_permille,
    find_land_nodes_of_ports,
    find_nearest_ends,
    make_point_reader_for_node_elevations,
    place_inside_nodes,
)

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
# In metres: above this value, a grid point is a void too. The tiles of the United
# States mark a void with 32767 (13,551 grid points of `N41W072`), and no point of
# the Earth is above 9,000 m.
HIGHEST_GROUND_M = 9000
# In metres: the step of the grid of the tiles, 1 arc-second
SAMPLE_SPACING_M = 30
# The mean of a grid point reads the 2 grid points on each side of it, so a square of 5 x 5.
# This value is a compromise. A wider square lowers the false climb of flat streets more,
# but it also hides more of the short steep streets.
GRID_POINTS_ON_EACH_SIDE_FOR_THE_MEAN = 2
# The highest count of means that a call keeps in memory, to compute each mean once. The
# same mean serves several samples: those that follow each other on a street, and those of
# the two directions of this street. Without the kept means, the step takes about 3 times
# longer on the streets of Mexico City. This count of means takes up to 26 MB.
MAX_COUNT_OF_KEPT_MEANS = 100_000
# The record of the tiles, in the form of a row of the `SOURCE_TABLE` of a pipeline.
# `add_credit_of_elevation_tiles` puts it in the sources of a network with elevations.
SOURCE = {
    "name": ELEVATION_SOURCE_NAME,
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


def add_credit_of_elevation_tiles(metadata: dict) -> dict:
    """Return the metadata of a network, with the record of the elevation tiles
    (`SOURCE`) once in its sources. `GeoGraph.add_elevations` and the runner of the
    pipelines call it. The function does not change `metadata`."""
    sources = metadata.get("sources", [])
    if SOURCE["name"] in {source.get("name") for source in sources}:
        return metadata
    return {**metadata, "sources": [*sources, SOURCE]}


def compute_elevation_changes(
    *,
    get_edge_line: Callable[[int], Sequence[Sequence[float]]],
    edge_count: int,
    get_node_point: Callable[[int], Sequence[float] | None],
    node_count: int,
    cache_dir: str | os.PathLike | None,
    offline: bool | None,
    keep_tiles: bool,
) -> tuple[array, array, array, array]:
    """Return the elevation gain and the elevation loss of each edge, in metres,
    its steepest grade, in percent, and the elevation of each node, in the same
    reads of the tiles.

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
        offline: True reads the tiles of the cache only, and downloads none.
            None reads the environment variable `SCGRAPH_OFFLINE`.
        keep_tiles: False downloads each missing tile just before its read and
            deletes it just after, so the disk holds one downloaded tile at a
            time. The tiles that the cache held before the call stay.

    Returns:
        Three float64 arrays by edge id: the elevation gains, the elevation
        losses and the steepest grades. Then a float64 array by node id: the
        elevation of the node in metres, or NaN next to a void.
        `round_elevations` rounds it as a file stores it.

    Raises:
        FileNotFoundError: The call is offline, and the cache does not hold a
            tile.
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
            samples, _ = _sample_line(line)
            tiles = {_find_tile(point) for point in samples}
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
    missing = _check_missing_tiles(paths, folder, offline)
    # 3. Read each tile once. Sum the rises and falls of the edges of its group.
    gains = array("d", bytes(8 * edge_count))
    losses = array("d", bytes(8 * edge_count))
    steepest_grades = array("d", bytes(8 * edge_count))
    node_elevations = array("d", bytes(8 * node_count))
    # By border edge: the elevation of each sample, or None before its tile
    kept_elevations = {}
    for tile in _wait_for_tiles(sorted(paths), paths, missing, keep_tiles):
        is_downloaded_now = tile in missing and not keep_tiles
        grid, side = _read_tile(paths[tile])
        read_mean = _make_mean_reader(grid, side)
        if is_downloaded_now:
            paths[tile].unlink()
        for node_id in node_groups.get(tile, ()):
            point = get_node_point(node_id)
            elevation = _get_elevation(read_mean, side, tile, point)
            node_elevations[node_id] = (
                math.nan if elevation is None else elevation
            )
        for edge_id in edge_groups.get(tile, ()):
            samples, distances_m = _sample_line(get_edge_line(edge_id))
            is_border_edge = edge_id in border_tiles_left
            elevations = kept_elevations.pop(edge_id, [None] * len(samples))
            for sample_id, point in enumerate(samples):
                if not is_border_edge or _find_tile(point) == tile:
                    elevations[sample_id] = _get_elevation(
                        read_mean, side, tile, point
                    )
            if is_border_edge:
                border_tiles_left[edge_id] -= 1
                if border_tiles_left[edge_id]:
                    # 4. Keep the elevations until the last tile of the edge
                    kept_elevations[edge_id] = elevations
                    continue
            # Each known sample as (metres along the line, elevation)
            known = [
                (distance_m, elevation)
                for distance_m, elevation in zip(distances_m, elevations)
                if elevation is not None
            ]
            pairs = list(zip(known, known[1:]))
            rises = [after - before for (_, before), (_, after) in pairs]
            gains[edge_id] = sum(rise for rise in rises if rise > 0)
            losses[edge_id] = -sum(rise for rise in rises if rise < 0)
            # Two samples at one place have no grade
            steepest_grades[edge_id] = max(
                [
                    0.0,
                    *(
                        100 * rise / (after_m - before_m)
                        for rise, ((before_m, _), (after_m, _)) in zip(
                            rises, pairs
                        )
                        if after_m > before_m
                    ),
                ]
            )
        # Release this tile before the next read, so that one tile is in memory
        del grid, read_mean
    return gains, losses, steepest_grades, node_elevations


def round_elevations(elevations: array) -> array:
    """Return the elevations of the nodes rounded to the metre, as the int16
    array of a network file: NaN, next to a void, becomes `VOID`."""
    return array(
        "h",
        (VOID if math.isnan(value) else round(value) for value in elevations),
    )


def compute_edge_elevations(
    arrays: dict[str, array | memoryview],
    *,
    node_mode_table: list[dict],
    class_table: list[dict] | None,
    cache_dir: str | os.PathLike | None,
    offline: bool | None,
    keep_tiles: bool,
) -> dict[str, array]:
    """Return the elevation arrays of a network: the elevation of each node, and
    the elevation gain, the elevation loss and the steepest grade of each edge.

    `compute_elevation_changes` reads the tiles. This function adds the rules of
    a network, which the docstring of `GeoGraph.add_elevations` gives: the sea and
    the ports, the classes that climb nothing, the bridges, the tunnels and the
    connectors.

    Args:
        arrays: The network arrays, by their names in a network file. The
            function reads the edges, `metric_length`, `node_points`, and the
            shapes and `edge_class_ids` when the arrays hold them. It also reads
            `node_mode_ids`, the node mode id of each node, and
            `edge_is_bridge_or_tunnel`, 1 for each edge on a bridge or in a
            tunnel, when the arrays hold them.
        node_mode_table: The node modes that `node_mode_ids` gives.
        class_table: The classes that `edge_class_ids` gives, or None.
        cache_dir, offline, keep_tiles: As in `compute_elevation_changes`.

    Returns:
        The four arrays, by their names in a network file: `node_elevations_m`
        (int16, in metres), `edge_elevation_gains_dm` and
        `edge_elevation_losses_dm` (uint16, in decimetres), and
        `edge_steepest_grades_permille` (uint16, in permille).

    Raises:
        FileNotFoundError: The call is offline, and the cache does not hold a
            tile.
        requests.RequestException: A download failed.
        ValueError: An edge climbs or descends more than 6,553.5 m, the most that
            a network file stores.
    """
    node_first_edge_ids = arrays["node_first_edge_ids"]
    edge_destination_node_ids = arrays["edge_destination_node_ids"]
    nodes = NodePoints(arrays["node_points"])
    edge_count = len(edge_destination_node_ids)
    is_on_ground, is_read_at_two_ends, is_bridge_or_tunnel = (
        classify_edges_for_elevations(arrays, class_table)
    )
    nearest_ends = (
        find_nearest_ends(
            node_first_edge_ids,
            edge_destination_node_ids,
            arrays["metric_length"],
            nodes,
            is_bridge_or_tunnel,
            is_on_ground,
        )
        if "edge_is_bridge_or_tunnel" in arrays
        else {}
    )
    read_line = _make_line_reader(arrays, nodes)
    gains, losses, steepest_grades, node_elevations = compute_elevation_changes(
        get_edge_line=lambda edge_id: (
            read_line(edge_id) if is_on_ground[edge_id] else []
        ),
        edge_count=edge_count,
        get_node_point=make_point_reader_for_node_elevations(
            arrays, node_mode_table, nodes
        ),
        node_count=len(nodes),
        cache_dir=cache_dir,
        offline=offline,
        keep_tiles=keep_tiles,
    )
    place_inside_nodes(node_elevations, nearest_ends, nearest_ends.keys())
    if nearest_ends:
        # A port takes the elevation of its land node, which may now lie
        # inside a bridge. Only a pipeline gives a network both ports and
        # the flags of its bridges, and it reads all the nodes here.
        land_node_of_port = find_land_nodes_of_ports(arrays, node_mode_table)
        for port_id, land_id in land_node_of_port.items():
            if land_id in nearest_ends:
                node_elevations[port_id] = node_elevations[land_id]
    for edge_id in range(edge_count):
        if is_read_at_two_ends[edge_id]:
            # The run of a straight connector or of a bridge is its line
            gains[edge_id], losses[edge_id], steepest_grades[edge_id] = (
                compute_elevation_changes_between_ends(
                    node_elevations[
                        _find_origin_id(node_first_edge_ids, edge_id)
                    ],
                    node_elevations[edge_destination_node_ids[edge_id]],
                    _measure_line_m(read_line(edge_id)),
                )
            )
    _check_elevation_changes(gains, losses, arrays, nodes)
    return {
        "node_elevations_m": round_elevations(node_elevations),
        "edge_elevation_gains_dm": encode_decimetres(gains),
        "edge_elevation_losses_dm": encode_decimetres(losses),
        "edge_steepest_grades_permille": encode_permille(steepest_grades),
    }


def compute_node_elevations(
    arrays: dict[str, array | memoryview],
    node_ids: Sequence[int],
    *,
    node_mode_table: list[dict],
    class_table: list[dict] | None,
    cache_dir: str | os.PathLike | None,
    offline: bool | None,
    keep_tiles: bool,
) -> array:
    """Return the elevation of some nodes of a network, as
    `compute_edge_elevations` gives it. The call reads the tiles of these nodes,
    and of the two nearest ends of a node inside a bridge or a tunnel.

    Args:
        arrays, node_mode_table, class_table: As in `compute_edge_elevations`.
        node_ids: The ids of the nodes.
        cache_dir, offline, keep_tiles: As in `compute_elevation_changes`.

    Returns:
        The elevation of each node in metres, by node id, as the int16 array
        `node_elevations_m`. A node that `node_ids` does not hold gets 0.

    Raises:
        FileNotFoundError: The call is offline, and the cache does not hold a
            tile.
        requests.RequestException: A download failed.
    """
    nodes = NodePoints(arrays["node_points"])
    nearest_ends = {}
    if "edge_is_bridge_or_tunnel" in arrays:
        is_on_ground, _, is_bridge_or_tunnel = classify_edges_for_elevations(
            arrays, class_table
        )
        nearest_ends = find_nearest_ends(
            arrays["node_first_edge_ids"],
            arrays["edge_destination_node_ids"],
            arrays["metric_length"],
            nodes,
            is_bridge_or_tunnel,
            is_on_ground,
        )
    # A node inside a bridge or a tunnel needs its two nearest ends
    requested = set(node_ids).union(
        end_id
        for node_id in node_ids
        for end_id, _ in nearest_ends.get(node_id, ())
    )
    get_point = make_point_reader_for_node_elevations(
        arrays, node_mode_table, nodes
    )
    *_, node_elevations = compute_elevation_changes(
        get_edge_line=lambda edge_id: [],
        edge_count=0,
        get_node_point=lambda i: get_point(i) if i in requested else None,
        node_count=len(nodes),
        cache_dir=cache_dir,
        offline=offline,
        keep_tiles=keep_tiles,
    )
    place_inside_nodes(node_elevations, nearest_ends, node_ids)
    return round_elevations(node_elevations)


def _find_origin_id(
    node_first_edge_ids: array | memoryview, edge_id: int
) -> int:
    """Return the origin of an edge: the last node whose first edge id is not
    above the id of the edge."""
    return bisect_right(node_first_edge_ids, edge_id) - 1


def _make_line_reader(
    arrays: dict[str, array | memoryview], nodes: NodePoints
) -> Callable[[int], list]:
    """Return the function that gives the line of an edge from its id."""
    node_first_edge_ids = arrays["node_first_edge_ids"]
    edge_destination_node_ids = arrays["edge_destination_node_ids"]
    shapes = EdgeShapes(arrays) if "shape_points" in arrays else None
    # The edges come in the order of their origins, so the shapes of an origin
    # are read once for all its edges
    shapes_of_origin = functools.lru_cache(maxsize=1)(
        lambda origin_id: {} if shapes is None else shapes[origin_id]
    )

    def read_line(edge_id):
        origin_id = _find_origin_id(node_first_edge_ids, edge_id)
        destination_id = edge_destination_node_ids[edge_id]
        return [
            nodes[origin_id],
            *shapes_of_origin(origin_id).get(destination_id, ()),
            nodes[destination_id],
        ]

    return read_line


def _measure_line_m(line: Sequence[Sequence[float]]) -> float:
    """Return the length of a line in metres, along its points."""
    return sum(haversine(start, end, "m") for start, end in zip(line, line[1:]))


def _check_elevation_changes(
    gains: array,
    losses: array,
    arrays: dict[str, array | memoryview],
    nodes: NodePoints,
) -> None:
    """Raise a ValueError when an edge climbs or descends more than a network
    file stores. The error names every edge above the limit, and the ten
    largest with their ends and their length, so that one failed build of a
    network says where to look."""
    too_high = sorted(
        (
            edge_id
            for edge_id in range(len(gains))
            if max(gains[edge_id], losses[edge_id]) > MAX_METRES
        ),
        key=lambda edge_id: -max(gains[edge_id], losses[edge_id]),
    )
    if not too_high:
        return
    node_first_edge_ids = arrays["node_first_edge_ids"]
    edge_destination_node_ids = arrays["edge_destination_node_ids"]
    lengths = arrays["metric_length"]
    worst = "; ".join(
        f"edge {edge_id} from "
        f"{nodes[_find_origin_id(node_first_edge_ids, edge_id)]} to "
        f"{nodes[edge_destination_node_ids[edge_id]]}, "
        f"length {lengths[edge_id]:.3f}, "
        f"climbs {gains[edge_id]:.1f} m, descends {losses[edge_id]:.1f} m"
        for edge_id in too_high[:10]
    )
    raise ValueError(
        f"{len(too_high)} edges climb or descend more than {MAX_METRES} m, the "
        f"most that a network file stores. The largest: {worst}"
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


def _sample_line(
    line: Sequence[Sequence[float]],
) -> tuple[list[Sequence[float]], list[float]]:
    """Return the samples of a line: its points, and one point every
    `SAMPLE_SPACING_M` metres or less between two of them. Return also the
    metres along the line from its first point to each sample."""
    samples, distances_m, start_m = [], [], 0.0
    for start, end in zip(line, line[1:]):
        part_m = haversine(start, end, "m")
        parts = max(1, math.ceil(part_m / SAMPLE_SPACING_M))
        # The longitudes go from -180 to 180, and both ends are the same meridian.
        # - A part can cross it. From 179.9 to -179.9, the short way goes 0.2 degree to
        #   the east. A sample at 180.05 on this way gets its usual longitude, -179.95.
        # - A part can follow it, at 180. Its samples keep the longitude 180. The tile
        #   that holds them goes from 179 to 180, and -180 would be outside this tile.
        east = (end[1] - start[1] + 180) % 360 - 180
        samples.append(start)
        for part in range(1, parts):
            longitude = start[1] + east * part / parts
            if abs(longitude) > 180:
                longitude -= math.copysign(360, longitude)
            samples.append(
                [start[0] + (end[0] - start[0]) * part / parts, longitude]
            )
        distances_m.append(start_m)
        distances_m += (
            start_m + part_m * part / parts for part in range(1, parts)
        )
        start_m += part_m
    samples.append(line[-1])
    distances_m.append(start_m)
    return samples, distances_m


def _check_missing_tiles(
    paths: dict, folder: Path, offline: bool | None
) -> set[tuple[int, int]]:
    """Return the tiles of `paths` that the cache does not hold. Raise offline when
    a tile is missing, and warn when their size passes
    `files.LARGE_DOWNLOAD_BYTES`. `offline` None reads `SCGRAPH_OFFLINE`."""
    missing = {tile for tile, path in paths.items() if not path.is_file()}
    if missing and (files.is_offline() if offline is None else offline):
        raise FileNotFoundError(
            f"The call is offline, and {folder} does not hold the elevation "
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


def _make_mean_reader(
    grid: array, side: int
) -> Callable[[int, int], float | None]:
    """Return a function that takes the row and the column of a grid point of a tile. It
    returns the mean of the 5 x 5 grid points around it, in metres, or None when the
    grid point is a void. HOW AN ELEVATION IS READ gives the reason and an example.

    Args:
        grid: The elevations of the tile, row after row.
        side: The count of grid points in a row.
    """

    @functools.lru_cache(maxsize=MAX_COUNT_OF_KEPT_MEANS)
    def read_mean(row, column):
        if not VOID < grid[row * side + column] <= HIGHEST_GROUND_M:
            return None
        # Near an edge of the tile, the square loses as many rows or columns on one side
        # of the grid point as on the other. Otherwise, a slope would get a wrong mean.
        rows_on_each_side = min(
            GRID_POINTS_ON_EACH_SIDE_FOR_THE_MEAN, row, side - 1 - row
        )
        columns_on_each_side = min(
            GRID_POINTS_ON_EACH_SIDE_FOR_THE_MEAN, column, side - 1 - column
        )
        elevations_in_square = array("h")
        # The index in `grid` of the first grid point of each row of the square
        for first_index in range(
            (row - rows_on_each_side) * side + column - columns_on_each_side,
            (row + rows_on_each_side + 1) * side,
            side,
        ):
            elevations_in_square += grid[
                first_index : first_index + 2 * columns_on_each_side + 1
            ]
        if (
            min(elevations_in_square) < 0
            or max(elevations_in_square) > HIGHEST_GROUND_M
        ):
            # Leave out the voids. Count 0 m for a grid point under water, which holds
            # the bed of the sea.
            elevations_in_square = [
                max(0, elevation)
                for elevation in elevations_in_square
                if VOID < elevation <= HIGHEST_GROUND_M
            ]
        return sum(elevations_in_square) / len(elevations_in_square)

    return read_mean


def _get_elevation(
    read_mean: Callable[[int, int], float | None],
    side: int,
    tile: tuple[int, int],
    point: Sequence[float],
) -> float | None:
    """Return the elevation of a point of a tile, in metres: the interpolation of the
    means of the four grid points around it. Return None when one of them is a void.

    Args:
        read_mean: The function of `_make_mean_reader` for this tile.
        side: The count of grid points in a row of the tile.
        tile: The south-west corner of the tile, in degrees.
        point: The (latitude, longitude) of the point.
    """
    south, west = tile
    row = (south + 1 - point[0]) * (side - 1)
    column = (point[1] - west) * (side - 1)
    # A point on the south edge or on the east edge reads the last two rows or
    # the last two columns
    upper_row, left_column = min(int(row), side - 2), min(int(column), side - 2)
    down, across = row - upper_row, column - left_column
    upper_left = read_mean(upper_row, left_column)
    upper_right = read_mean(upper_row, left_column + 1)
    lower_left = read_mean(upper_row + 1, left_column)
    lower_right = read_mean(upper_row + 1, left_column + 1)
    if None in (upper_left, upper_right, lower_left, lower_right):
        return None
    upper = upper_left + across * (upper_right - upper_left)
    lower = lower_left + across * (lower_right - lower_left)
    return upper + down * (lower - upper)
