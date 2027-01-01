"""The sea lanes that cross land, and their corrections.

THE PROBLEM

A lane of Eurostat SeaRoute is a chain of straight segments. Some segments go straight
across an island or a peninsula. A ship goes around it, so the distance of a sea route on
such a lane is too short.

Example: the segment from (41.2, 139.4) to (41.9, 141.25) is 172.5 km long. It crosses the
Oshima peninsula of Japan, up to 9 km from water. Ships go south of the peninsula, through
the Tsugaru Strait.

WHAT IT ANSWERS

- `find_land_between` finds the part of a segment that crosses land.
- `correct_sea_lane` adds points to a lane, so that it goes around this land. In the
  example, 17 points lead the lane through the strait. The lane then has 182.2 km: 9.7 km
  more.

WHEN A SEGMENT CROSSES LAND

The function tests a point every KM_BETWEEN_SAMPLES along the segment. A "land mask", a
map of cells of land and cells of water (`step2_land_mask.LandMask`), tells whether the
point is on land. The segment crosses land when one of its points meets two conditions:

1. The point is on land, more than MAX_KM_FROM_WATER from water. A segment along a coast
   often touches land, because the map and the lanes have errors of a few km. But its
   points stay close to water, so this segment does not count.
2. The segment has a point on water before this point, and another one after it. A
   segment that ends on land does not count. It can be a canal or a river of Europe, or
   the way to a port that the map shows on land.

The second condition has a limit. When a lane has a point on an island, each of its two
segments there ends on land. The function does not find this lane.

HOW A LANE IS CORRECTED

The table `sea_lane_corrections.csv` has one row for each segment that crosses land. A row
gives the two ends of the segment, and `water_points`: the points to add between these
ends, which follow a path over water.

Some crossings are right, such as the Cape Cod Canal, which the maps do not show. They
have a row in `sea_lane_accepted_crossings.csv`, with a source, and no correction.

`utils/build_sea_lane_corrections.py` computes the table of the corrections, and a person
runs it by hand. The build of a network only reads the table. So a build needs neither a
land mask of the world nor a search for paths.

The table comes from the lanes of Eurostat SeaRoute (EUPL-1.2) and from the maps of
Natural Earth (public domain). `step2_land_mask.NATURAL_EARTH_SOURCE_TABLE` names these
maps and gives their version.
"""

import csv
import math
from collections.abc import Sequence, Set
from pathlib import Path
from typing import TYPE_CHECKING

from scgraph.geometry.distances import earth_radius, haversine

if TYPE_CHECKING:
    from scgraph.pipelines.steps.step2_land_mask import LandMask

CORRECTIONS_FILE = Path(__file__).parent / "sea_lane_corrections.csv"
ACCEPTED_CROSSINGS_FILE = (
    Path(__file__).parent / "sea_lane_accepted_crossings.csv"
)
# In km. A point of a segment that is on land, but not farther than this from water, can
# be an error of the map along a coast. The value comes from 17 segments that a person
# compared with maps. In 14 of them, a point is more than 3 km from water, and the segment
# crosses an island or a peninsula. In the 3 others, no point is more than 3 km from water,
# and the segment can follow a coast.
MAX_KM_FROM_WATER = 3
# In km, between two points of a segment that `find_land_between` tests. This is about the
# size of a cell of the land mask at the equator: 0.46 km.
KM_BETWEEN_SAMPLES = 0.5


def _read_segments(filename):
    """Yield `(start, end, row)` for each row of a table of segments. `start` and `end`
    are the two ends, as `(latitude, longitude)`."""
    with open(filename, newline="", encoding="utf-8") as file:
        for row in csv.DictReader(file):
            start, end = (
                (float(row[f"{name}_lat"]), float(row[f"{name}_lon"]))
                for name in ("start", "end")
            )
            yield start, end, row


def read_accepted_crossings() -> set[tuple]:
    """Return the segments that may cross land, such as a canal, from the table
    `sea_lane_accepted_crossings.csv`. A segment is its two ends, `((latitude, longitude),
    (latitude, longitude))`, in ascending order."""
    return {
        tuple(sorted((start, end)))
        for start, end, _ in _read_segments(ACCEPTED_CROSSINGS_FILE)
    }


def read_sea_lane_corrections() -> dict[tuple, list[list[float]]]:
    """Read the table of the corrections.

    Returns:
        For each corrected segment, the points to add between its two ends. The key is
        the two ends: `((41.2, 139.4), (41.9, 141.25))`. Each segment is there twice,
        because a lane can have it in the two directions.
    """
    corrections = {}
    for start, end, row in _read_segments(CORRECTIONS_FILE):
        points = [
            [float(x) for x in point.split()]
            for point in row["water_points"].split(";")
        ]
        corrections[start, end] = points
        corrections[end, start] = points[::-1]
    return corrections


def check_corrections_are_used(corrections: dict, points: Set) -> None:
    """Stop the build when the table of the corrections no longer fits the lanes.

    The table finds a segment by its two exact ends. Suppose that Eurostat moves one end of
    a corrected segment by one metre. The segment is then no longer in the table, and its
    lane crosses land again. This function finds this case: the other end of the segment
    is still a point of a lane, but the points of the correction are in no lane.

    The function has two limits:

    - A source with a few lanes passes, because it has no end of the other segments.
    - It does not find a segment whose two ends both moved. Only the validation case
      `every_sea_lane` finds it.

    Args:
        corrections: The corrections, as `read_sea_lane_corrections` returns them.
        points: The `(latitude, longitude)` points of all the lanes, after their
            correction. So they hold the points that the table added.

    Raises:
        ValueError: The lanes have an end of a corrected segment, and not the segment.
    """
    missing = [
        (start, end)
        for (start, end), water_points in corrections.items()
        if start < end  # `corrections` has each segment in both directions
        and {start, end} & points
        and not points >= set(map(tuple, water_points))
    ]
    if missing:
        raise ValueError(
            f"The source of the sea lanes changed: {len(missing)} segment(s) of "
            f"{CORRECTIONS_FILE.name} are in no lane, such as {missing[0]}. Run "
            "utils/build_sea_lane_corrections.py"
        )


def correct_sea_lane(
    lane: Sequence[Sequence[float]], corrections: dict
) -> list[Sequence[float]]:
    """Return the points of `lane`, with the points of `corrections` between the two
    ends of each corrected segment. `read_sea_lane_corrections` gives `corrections`.

    Example: a lane has the points A, B and C, and `corrections` gives the points P and Q
    for the segment from A to B. The function returns A, P, Q, B, C."""
    corrected = [lane[0]]
    for start, end in zip(lane, lane[1:]):
        corrected += corrections.get((tuple(start), tuple(end)), [])
        corrected.append(end)
    return corrected


def list_points_along(
    start: Sequence[float], end: Sequence[float]
) -> list[tuple[float, float]]:
    """Return points along the segment from `start` to `end`, at most KM_BETWEEN_SAMPLES
    apart, with the two ends. The segment is the shortest line between its ends on the
    sphere, an arc of a great circle. A longitude is never 180: it is -180, because a
    `LandMask` has no cell at 180."""
    km = haversine(start, end)
    part_count = max(1, math.ceil(km / KM_BETWEEN_SAMPLES))
    angle = km / earth_radius["km"]
    # The two ends on a sphere of radius 1, as (x, y, z)
    ends = [
        (
            math.cos(latitude) * math.cos(longitude),
            math.cos(latitude) * math.sin(longitude),
            math.sin(latitude),
        )
        for latitude, longitude in (map(math.radians, p) for p in (start, end))
    ]
    points = []
    for i in range(part_count + 1):
        # A point of the arc is a weighted sum of the two ends. The weight of an end is
        # larger when the point is closer to it. The sum has the right direction from the
        # centre of the sphere, and its length has no effect on the latitude and the
        # longitude.
        weight_of_start, weight_of_end = (
            math.sin((1 - i / part_count) * angle),
            math.sin(i / part_count * angle),
        )
        x, y, z = (
            weight_of_start * u + weight_of_end * v for u, v in zip(*ends)
        )
        longitude = math.degrees(math.atan2(y, x))
        points.append(
            (
                math.degrees(math.atan2(z, math.hypot(x, y))),
                (longitude + 180) % 360 - 180,
            )
        )
    return points


def find_land_between(
    land_mask: "LandMask", start: Sequence[float], end: Sequence[float]
) -> list[tuple[float, float]]:
    """Find where the segment from `start` to `end` crosses land. The module docstring
    gives the two conditions.

    Returns:
        The points of `list_points_along` that are more than MAX_KM_FROM_WATER from water,
        between two points on water. An empty list when the segment crosses no land.
    """
    points = list_points_along(start, end)
    indexes_on_water = [
        i for i, p in enumerate(points) if not land_mask.is_on_land(*p)
    ]
    # The distance of a point to water is slow to compute, and most pieces of land along a
    # segment are too short to need it. A point more than 3 km from water has more than
    # 2.5 km of land on each side of it: 3 km, minus 0.5 km, because the distance to water
    # goes to the centre of a cell. With a point every 0.5 km, the two points on water
    # around it are then more than 2 x 2.5 / 0.5 = 10 indexes apart.
    index_gap_without_search = (
        2 * (MAX_KM_FROM_WATER - KM_BETWEEN_SAMPLES) / KM_BETWEEN_SAMPLES
    )
    return [
        point
        for before, after in zip(indexes_on_water, indexes_on_water[1:])
        if after - before > index_gap_without_search
        for point in points[before + 1 : after]
        if not any(land_mask.find_water_cells_near(point, MAX_KM_FROM_WATER))
    ]
