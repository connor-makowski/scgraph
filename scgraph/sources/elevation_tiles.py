"""The elevation gain, the elevation loss and the steepest grade of each edge of a
network, and the elevation of each node, from elevation tiles.

This module is internal. `compute_edge_elevations` gives the elevation arrays of a
network. `GeoGraph.add_elevations` and the step `step3_elevation` of the pipelines call
it. `GeoGraph.get_node_elevations` calls `compute_node_elevations`.

WORDS

- The "elevation" of a point is the height of the ground above sea level, in metres.
- An "elevation tile" holds the elevations of a square of 1 x 1 degree, on a grid.
  scgraph reads the tiles of the AWS Terrain Tiles in the format `skadi`.
- The "line" of an edge is its origin node, its shape points, then its destination node.
  An edge with an empty line gets 0 and 0. `compute_edge_elevations` gives an empty
  line to the edges of the classes of
  `find_class_ids_without_elevation`, such as a ferry: the tiles hold
  the sea floor under a ship.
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
2335902133 to the OSM node 2335914457. It is 151 m long. Its line rises from 2,369.6 m
to 2,394.4 m and never falls: elevation gain 24.8 m, elevation loss 0 m.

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

A call holds one decompressed tile (25.9 MB) and the groups: 4 bytes for each pair of
an edge and a tile. The streets of Mexico City (the classes primary, secondary,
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
  and grade from the elevations of their two end nodes.
"""

import functools
import gzip
import heapq
import itertools
import logging
import math
import threading
import os
import sys
from array import array
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from scgraph.infrastructure import files
from scgraph.network_distribution.cache_directory import ELEVATION_FOLDER
from scgraph.geometry.distances import haversine
from scgraph.network_distribution.cache_directory import resolve_cache_dir
from scgraph.network_model.array_views import EdgeShapes, NodePoints
from scgraph.network_model.elevations import (
    MAX_METRES,
    encode_decimetres,
    encode_permille,
)
from scgraph.network_model.node_modes import (
    NODE_MODES_AT_SEA_LEVEL,
    NODE_MODES_THAT_PORTS_READ,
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
# The value that a node without an elevation stores
VOID = -32768
# In metres: above this value, a grid point is a void too. The tiles of the United
# States mark a void with 32767 (13,551 grid points of `N41W072`), and no point of
# the Earth is above 9,000 m.
HIGHEST_GROUND_M = 9000
# In metres: the step of the grid of the tiles, 1 arc-second
SAMPLE_SPACING_M = 30
# The record of the tiles, in the form of a row of the `SOURCE_TABLE` of a pipeline.
# `GeoGraph.add_elevations` and the runner of the pipelines put it in the sources
# of a network with elevations.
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
            samples, distances_m = _sample_line(get_edge_line(edge_id))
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
        del tile_grid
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
    is_on_ground, is_read_at_two_ends, is_bridge_or_tunnel = _classify_edges(
        arrays, class_table
    )
    nearest_ends = (
        _find_nearest_ends(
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
        get_node_point=_make_node_point_reader(arrays, node_mode_table, nodes),
        node_count=len(nodes),
        cache_dir=cache_dir,
        offline=offline,
        keep_tiles=keep_tiles,
    )
    _place_inside_nodes(node_elevations, nearest_ends, nearest_ends.keys())
    if nearest_ends:
        # A port takes the elevation of its land node, which may now lie
        # inside a bridge. Only a pipeline gives a network both ports and
        # the flags of its bridges, and it reads all the nodes here.
        land_node_of_port = _find_land_nodes_of_ports(arrays, node_mode_table)
        for port_id, land_id in land_node_of_port.items():
            if land_id in nearest_ends:
                node_elevations[port_id] = node_elevations[land_id]
    for edge_id in range(edge_count):
        if is_read_at_two_ends[edge_id]:
            start = node_elevations[
                _find_origin_id(node_first_edge_ids, edge_id)
            ]
            end = node_elevations[edge_destination_node_ids[edge_id]]
            if not (math.isnan(start) or math.isnan(end)):
                gains[edge_id], losses[edge_id] = (
                    max(0, end - start),
                    max(0, start - end),
                )
                # The run of a straight connector or of a bridge is its line
                run_m = _measure_line_m(read_line(edge_id))
                steepest_grades[edge_id] = (
                    100 * gains[edge_id] / run_m if run_m else 0.0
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
        is_on_ground, _, is_bridge_or_tunnel = _classify_edges(
            arrays, class_table
        )
        nearest_ends = _find_nearest_ends(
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
    get_point = _make_node_point_reader(arrays, node_mode_table, nodes)
    *_, node_elevations = compute_elevation_changes(
        get_edge_line=lambda edge_id: [],
        edge_count=0,
        get_node_point=lambda i: get_point(i) if i in requested else None,
        node_count=len(nodes),
        cache_dir=cache_dir,
        offline=offline,
        keep_tiles=keep_tiles,
    )
    _place_inside_nodes(node_elevations, nearest_ends, node_ids)
    return round_elevations(node_elevations)


def _classify_edges(
    arrays: dict[str, array | memoryview], class_table: list[dict] | None
) -> tuple[bytes, bytes, bytes]:
    """Return three flags by edge id. The first marks an edge on the ground,
    which reads the tiles along its line. The second marks a bridge, a tunnel or
    a connector. They do not follow the ground, so their gain and loss come from
    the elevations of their two end nodes. The third marks a bridge or a tunnel.
    A ferry, a sea lane or a flight has no flag."""
    edge_count = len(arrays["edge_destination_node_ids"])
    # Without classes, the sets below are empty, so no edge is skipped
    edge_class_ids = arrays.get("edge_class_ids") or bytes(edge_count)
    skipped_ids = find_class_ids_without_elevation(class_table or [])
    two_end_ids = find_class_ids_read_at_two_ends(class_table or [])
    flags = arrays.get("edge_is_bridge_or_tunnel") or bytes(edge_count)
    is_bridge_or_tunnel = bytes(
        flag and class_id not in skipped_ids
        for flag, class_id in zip(flags, edge_class_ids)
    )
    is_read_at_two_ends = bytes(
        flag or class_id in two_end_ids
        for flag, class_id in zip(is_bridge_or_tunnel, edge_class_ids)
    )
    is_on_ground = bytes(
        not (flag or class_id in skipped_ids)
        for flag, class_id in zip(is_read_at_two_ends, edge_class_ids)
    )
    return is_on_ground, is_read_at_two_ends, is_bridge_or_tunnel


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


def _make_node_point_reader(
    arrays: dict[str, array | memoryview],
    node_mode_table: list[dict],
    nodes: NodePoints,
) -> Callable[[int], Sequence[float] | None]:
    """Return the function that gives the point where the elevation of a node
    is read, or None for a node at 0 m (`scgraph.network_model.node_modes`)."""
    node_mode_ids = arrays.get("node_mode_ids") or bytes(len(nodes))
    sea_mode_ids = _find_node_mode_ids(node_mode_table, NODE_MODES_AT_SEA_LEVEL)
    land_node_of_port = _find_land_nodes_of_ports(arrays, node_mode_table)

    def get_node_point(node_id):
        if node_id in land_node_of_port:
            node_id = land_node_of_port[node_id]
        if node_id is None or node_mode_ids[node_id] in sea_mode_ids:
            return None
        return nodes[node_id]

    return get_node_point


def _find_land_nodes_of_ports(
    arrays: dict[str, array | memoryview], node_mode_table: list[dict]
) -> dict[int, int | None]:
    """Return the node that each port joins by an edge, of the first node mode of
    `NODE_MODES_THAT_PORTS_READ` that it reaches, or None."""
    node_first_edge_ids = arrays["node_first_edge_ids"]
    edge_destination_node_ids = arrays["edge_destination_node_ids"]
    node_mode_ids = arrays.get("node_mode_ids") or bytes(
        len(node_first_edge_ids) - 1
    )
    ranks = {}
    for rank, name in enumerate(NODE_MODES_THAT_PORTS_READ):
        ranks.update(
            dict.fromkeys(_find_node_mode_ids(node_mode_table, {name}), rank)
        )
    port_mode_ids = _find_node_mode_ids(node_mode_table, {"port"})
    land_node_of_port = {}
    for port_id in range(len(node_mode_ids)):
        if node_mode_ids[port_id] not in port_mode_ids:
            continue
        neighbours = [
            edge_destination_node_ids[edge_id]
            for edge_id in range(
                node_first_edge_ids[port_id],
                node_first_edge_ids[port_id + 1],
            )
            if node_mode_ids[edge_destination_node_ids[edge_id]] in ranks
        ]
        land_node_of_port[port_id] = min(
            neighbours,
            key=lambda node_id: ranks[node_mode_ids[node_id]],
            default=None,
        )
    return land_node_of_port


def _find_node_mode_ids(
    node_mode_table: list[dict], names: Iterable[str]
) -> set[int]:
    """Return the ids of the node modes of these names."""
    return {i for i, row in enumerate(node_mode_table) if row["name"] in names}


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


def _find_nearest_ends(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    lengths: array | memoryview,
    nodes: Sequence[Sequence[float]],
    is_bridge_or_tunnel: bytes,
    is_on_ground: bytes,
) -> dict[int, list[tuple[int, float]]]:
    """Return the two nearest ends of each node inside a bridge or a tunnel.

    WHAT IT ANSWERS

    A bridge or a tunnel takes its elevations from its two ends, because the
    ground under a bridge or above a tunnel means nothing. A long bridge or
    tunnel is often mapped as several ways, for example one way in each
    country. The node where two of these ways meet is inside the bridge or the
    tunnel, and the ground at this node means nothing either. This function
    finds the two nearest ends of each such node, along the edges of the
    bridge or the tunnel. `_place_inside_nodes` then places the node on the
    line between these two ends.

    An edge on the ground is an edge that reads the tiles along its line. An
    end is a node with an edge on a bridge or in a tunnel and an edge on the
    ground. A node inside a bridge or a tunnel has an edge on a bridge or in a
    tunnel, and no edge on the ground. A turn restriction adds copies of a
    junction node at its point (`scgraph.network_model.turn_restrictions`), and a copy may
    lose its edges on the ground. So a node at the point of an end is an end
    too.

    Example: the Cristo Redentor road tunnel, 3.1 km long, joins Chile and
    Argentina. OpenStreetMap maps it as two ways, which meet at the border.
    The tiles give 3,190 m at the Chilean end, about 3,900 m on the ridge above
    the border, and 3,217 m at the Argentine end. The node at the border is
    inside the tunnel. Its two nearest ends are the Argentine end, 1.541 km
    away, and the Chilean end, 1.554 km away.

    HOW THE DATA IS STORED

    A dict gives each node with an edge on a bridge or in a tunnel the list of
    its neighbours along these edges, as pairs (id of the node, km of the
    edge). The list holds the edges in both directions, so that the search can
    also go against a one-way bridge or tunnel. A set holds the ends. A label
    of the search is a tuple (km, id of a node, id of an end) in a heap. A node
    keeps its labels in a list of at most two pairs (id of an end, km). In all,
    the function holds about 650 bytes for each edge on a bridge or in a
    tunnel.

    HOW A RUN GOES

    1. One pass over the edges lists the neighbours of each node along the
       bridges and the tunnels, and finds the ends.
    2. A search starts from every end at once. It follows the edges on a bridge
       or in a tunnel in both directions, by length, as Dijkstra's algorithm
       does. A node keeps the first two labels that reach it from two
       different ends. The search never goes through an end, so it stays
       inside each bridge or tunnel.

    Example: the heap starts with (0, Chilean end, Chilean end) and (0,
    Argentine end, Argentine end). The node at the border keeps (Argentine
    end, 1.541) and then (Chilean end, 1.554).

    WHY THE RESULT IS RIGHT

    The search takes the labels in the order of their lengths. So the two
    labels that a node keeps hold its two nearest ends, with their shortest
    lengths along the bridge or the tunnel. The cases:

    | Node inside a bridge or a tunnel | Labels |
    |---|---|
    | In a chain of ways between two ends | These two ends |
    | At a junction of three tunnels | The two nearest of their three ends |
    | In a bridge with one end | This end |
    | In a bridge without an end, whose roads are not in the geograph | None |

    Args:
        node_first_edge_ids, edge_destination_node_ids, lengths: The arrays of
            the edges, with the lengths in km.
        nodes: The point of each node.
        is_bridge_or_tunnel: 1 for each edge on a bridge or in a tunnel, by edge
            id.
        is_on_ground: 1 for each edge on the ground, by edge id.

    Returns:
        For each node inside a bridge or a tunnel that an end reaches, a list of
        one or two pairs: the id of an end, and the km from this end.
    """
    node_count = len(node_first_edge_ids) - 1
    neighbours = {}  # node id -> [(node id, km)], along bridges and tunnels
    has_ground_edge = bytearray(node_count)
    for origin_id in range(node_count):
        for edge_id in range(
            node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
        ):
            destination_id = edge_destination_node_ids[edge_id]
            if is_bridge_or_tunnel[edge_id]:
                km = lengths[edge_id]
                neighbours.setdefault(origin_id, []).append(
                    (destination_id, km)
                )
                neighbours.setdefault(destination_id, []).append(
                    (origin_id, km)
                )
            elif is_on_ground[edge_id]:
                has_ground_edge[origin_id] = has_ground_edge[destination_id] = 1
    end_points = {tuple(nodes[i]) for i in neighbours if has_ground_edge[i]}
    ends = {i for i in neighbours if tuple(nodes[i]) in end_points}
    labels = {}  # node id -> [(id of an end, km)]
    queue = [(0.0, end_id, end_id) for end_id in ends]
    heapq.heapify(queue)
    while queue:
        km, node_id, end_id = heapq.heappop(queue)
        node_labels = labels.setdefault(node_id, [])
        if len(node_labels) == 2 or end_id in (e for e, _ in node_labels):
            continue
        node_labels.append((end_id, km))
        for neighbour_id, edge_km in neighbours[node_id]:
            if neighbour_id not in ends:
                heapq.heappush(queue, (km + edge_km, neighbour_id, end_id))
    return {
        node_id: node_labels
        for node_id, node_labels in labels.items()
        if node_id not in ends
    }


def _place_inside_nodes(
    node_elevations: array,
    nearest_ends: dict[int, list[tuple[int, float]]],
    node_ids: Iterable[int],
) -> None:
    # Place each node inside a bridge or a tunnel on the line between its two
    # nearest ends, in proportion to the length from each end, so that the
    # bridge or the tunnel keeps one grade between them. Example: 3,217 m at
    # 1.541 km and 3,190 m at 1.554 km give 3,203.6 m. An end on a void is left
    # out. A node with one known end takes its elevation, and a node with none
    # keeps the elevation of the ground.
    for node_id in node_ids:
        known = [
            (node_elevations[end_id], km)
            for end_id, km in nearest_ends.get(node_id, ())
            if not math.isnan(node_elevations[end_id])
        ]
        if len(known) == 2:
            (first, first_km), (second, second_km) = known
            total_km = first_km + second_km
            share = first_km / total_km if total_km else 0.5
            node_elevations[node_id] = first + share * (second - first)
        elif known:
            node_elevations[node_id] = known[0][0]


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
