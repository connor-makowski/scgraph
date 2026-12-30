"""The sea lanes that cross land, and their corrections.

WHAT IT ANSWERS

A lane of Eurostat SeaRoute is a chain of straight segments, and some segments cross an
island or a peninsula. `find_land_between` finds the part of a segment that crosses land.
`correct_sea_lane` leads a lane around this land, with the points of a table.

WHEN A SEGMENT CROSSES LAND

A segment crosses land when one of its points is on land, more than MAX_KM_FROM_WATER
from water, and the segment has a point on water before it and another one after it.
`step2_land_mask.LandMask` tells land from water. The function tests a point every
KM_BETWEEN_SAMPLES.

- A segment along a coast crosses no land: its points stay close to water. The coast of
  the mask and the lanes both have errors of a few km.
- A segment that ends on land crosses no land. The canals and the rivers of Europe have
  such segments, and a port can be on land in the mask. For the same reason, the
  function does not find a lane that crosses an island through a point on this island.

Example: the segment from (41.2, 139.4) to (41.9, 141.25) is 172.5 km long. It crosses
the Oshima peninsula of Japan, up to 9 km from water. Ships use the Tsugaru Strait, south
of the peninsula.

HOW A LANE IS CORRECTED

The table `sea_lane_corrections.csv` has one row for each segment that crosses land. A row
gives the two ends of the segment, and `water_points`: the points of a path over water
that go between these two ends. For the segment of the example, 17 points lead the lane
through the strait, and add 9.7 km to it.

A crossing that stays has a row in `sea_lane_accepted_crossings.csv`, with its source. An
example is the Cape Cod Canal, which the maps of Natural Earth do not show.

`utils/build_sea_lane_corrections.py` writes the table of the corrections. The build of a network only reads
it, so a build needs neither a land mask of the world nor a search. The table comes from
the lanes of Eurostat SeaRoute (EUPL-1.2) and the maps of Natural Earth (public domain).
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
# A person looked at maps of the lanes. Each segment with a point more than 3 km from water
# crosses an island or a peninsula (14 maps). Between 2 and 3 km, a segment can follow a
# coast (3 maps).
MAX_KM_FROM_WATER = 3
# About the size of a cell of the land mask at the equator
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
        The points to add between the two ends of each corrected segment, by
        `((latitude, longitude), (latitude, longitude))`. Each segment is there in
        both directions.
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
    """Check that the lanes have the segments that `corrections` correct. A corrected
    segment that no lane has, while one of its two ends is still a point of the lanes,
    shows that the source of the lanes changed. The lane can then cross land again.

    A source with a few lanes passes, because it has no end of the other segments. The
    function does not find a segment whose two ends both moved: only the validation case
    `every_sea_lane` finds it.

    Args:
        corrections: The corrections, as `read_sea_lane_corrections` returns them.
        points: The `(latitude, longitude)` points of all the lanes, after their
            correction. A lane with a corrected segment has its water points.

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
    """
    corrected = [lane[0]]
    for start, end in zip(lane, lane[1:]):
        corrected += corrections.get((tuple(start), tuple(end)), [])
        corrected.append(end)
    return corrected


def list_points_along(
    start: Sequence[float], end: Sequence[float]
) -> list[tuple[float, float]]:
    """Return points of the great circle from `start` to `end`, at most
    KM_BETWEEN_SAMPLES apart, with the two ends. A longitude is never 180: it is -180,
    because a `LandMask` has no cell at 180."""
    km = haversine(start, end)
    count = max(1, math.ceil(km / KM_BETWEEN_SAMPLES))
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
    for i in range(count + 1):
        a, b = math.sin((1 - i / count) * angle), math.sin(i / count * angle)
        x, y, z = (a * u + b * v for u, v in zip(*ends))
        longitude = math.degrees(math.atan2(y, x))
        points.append(
            (
                math.degrees(math.atan2(z, math.hypot(x, y))),
                (longitude + 180) % 360 - 180,
            )
        )
    return points


def _is_far_from_water(land_mask, point):
    """Return True when no water cell has its centre within MAX_KM_FROM_WATER."""
    size, width = land_mask.size, land_mask.width
    row = math.floor((point[0] - land_mask.south) / size)
    column = math.floor((point[1] - land_mask.west) / size)
    rows = 1 + int(MAX_KM_FROM_WATER / land_mask.north_km)
    for r in range(max(0, row - rows), min(land_mask.height, row + rows + 1)):
        columns = 1 + int(MAX_KM_FROM_WATER / land_mask.east_km[r])
        for c in range(column - columns, column + columns + 1):
            if not (land_mask.wrap or 0 <= c < width):
                continue
            centre = land_mask.get_cell_centre(r * width + c % width)
            if haversine(
                point, centre
            ) <= MAX_KM_FROM_WATER and not land_mask.is_on_land(*centre):
                return False
    return True


def find_land_between(
    land_mask: "LandMask", start: Sequence[float], end: Sequence[float]
) -> list[tuple[float, float]]:
    """Find where the segment from `start` to `end` crosses land (see the module
    docstring).

    Returns:
        The points of `list_points_along` that are far from water, between two points on
        water. An empty list when the segment crosses no land.
    """
    points = list_points_along(start, end)
    at_sea = [i for i, p in enumerate(points) if not land_mask.is_on_land(*p)]
    # The land goes on for about MAX_KM_FROM_WATER on each side of a point far from water.
    # A shorter piece of land needs no search. The two ends of a piece are points on
    # water, and the centre of their cell can be a little farther than they are.
    shortest = 2 * (MAX_KM_FROM_WATER - KM_BETWEEN_SAMPLES) / KM_BETWEEN_SAMPLES
    return [
        point
        for before, after in zip(at_sea, at_sea[1:])
        if after - before > shortest
        for point in points[before + 1 : after]
        if _is_far_from_water(land_mask, point)
    ]
