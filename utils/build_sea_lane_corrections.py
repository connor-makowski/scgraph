"""Build the table that leads the sea lanes around the land that they cross.

A lane of Eurostat SeaRoute is a chain of straight segments, and some segments go straight
across an island or a peninsula. The script finds these segments
(`step2_sea_lane_corrections.find_land_between`). For each one, it searches a path over
water around the land, and writes a row into
`scgraph/pipelines/steps/sea_lane_corrections.csv`:

- `start_lat`, `start_lon`, `end_lat`, `end_lon`: the two ends of the segment;
- `land_lat`, `land_lon`: a point of the segment on land, to find the place on a map;
- `km_added`: the length that the correction adds to the segment;
- `water_points`: the points to add between the two ends, as `latitude longitude`
  separated by `;`.

A path goes from cell to cell on the land mask, a map of cells of land and cells of water.
It leaves the segment KM_BEFORE_LAND before the land, and comes back to it KM_BEFORE_LAND
after the land. The path has one point in each cell, so the script keeps only the points
where the path must turn to stay on water. The mask does not know the depth of the water,
so a path can cross a bank that is too shallow for a ship.

Some segments cross land and are right, such as a segment on a canal. The table
`accepted_exceptions.csv` lists them, and the script does not correct them. When the script
finds no path over water for another segment, it prints this segment. Look at a map: when
the segment is right, add it to that table, with the source in the column `reason`.

Run the script again when the lanes or the maps change, and raise the `PIPELINE_VERSION`
of the pipelines that read the lanes. A reviewer reads the changed rows. The script
downloads 15 MB, takes about one minute and needs 1 GB of memory:

    python utils/build_sea_lane_corrections.py
"""

import csv
import tempfile
from array import array

from scgraph.geometry.distances import haversine
from scgraph.infrastructure.files import download_file
from scgraph.pipelines import eurostat_sea_lanes
from scgraph.pipelines.steps.step2_land_mask import download_land_mask
from scgraph.pipelines.steps.step2_sea_lane_corrections import (
    CORRECTIONS_FILE,
    KM_BETWEEN_SAMPLES,
    find_land_between,
    list_points_along,
)
from scgraph.pipelines.steps.step4_validation_cases.validation import (
    read_accepted_exceptions,
)

# In km, along the segment: where the path leaves it before the land, and where the path
# comes back to it after the land
KM_BEFORE_LAND = 10
# In km. The script gives no correction when the path over water is longer
MAX_KM_OF_WATER_PATH = 1000


def find_water_points(land_mask, start, end) -> list[list[float]] | None:
    """Return the points that lead the segment from `start` to `end` around the land that
    it crosses, or None when no path over water does. The list is empty for a segment
    that crosses no land."""
    points_on_land = find_land_between(land_mask, start, end)
    if not points_on_land:
        return []
    # 1. Find the two points of the segment that the path over water joins. They are on
    # water, KM_BEFORE_LAND before the land and after it. When the segment is too short
    # for this, they are its first point and its last point on water.
    points = list_points_along(start, end)
    samples_before_land = round(KM_BEFORE_LAND / KM_BETWEEN_SAMPLES)
    first_index_on_land = points.index(points_on_land[0])
    last_index_on_land = points.index(points_on_land[-1])
    indexes_on_water = [
        i for i, p in enumerate(points) if not land_mask.is_on_land(*p)
    ]
    index_of_path_start = max(
        (
            i
            for i in indexes_on_water
            if i <= first_index_on_land - samples_before_land
        ),
        default=indexes_on_water[0],
    )
    index_of_path_end = min(
        (
            i
            for i in indexes_on_water
            if i >= last_index_on_land + samples_before_land
        ),
        default=indexes_on_water[-1],
    )
    # 2. Search the shortest path over water between them
    target = array("q", [land_mask.get_cell(*points[index_of_path_end])])
    found = land_mask.find_water_path(
        points[index_of_path_start], target, MAX_KM_OF_WATER_PATH
    )
    if found is None:
        return None
    # 3. Drop a point of the path when the straight line from the last kept point to the
    # next point stays on water. 3 decimals are about 100 m: a rounded point stays in its
    # cell.
    path = [[round(x, 3) for x in point] for point in found[1]]
    kept = path[:1]
    for point, next_point in zip(path[1:], path[2:]):
        if any(
            land_mask.is_on_land(*p)
            for p in list_points_along(kept[-1], next_point)
        ):
            kept.append(point)
    kept.append(path[-1])
    # 4. The lane now goes straight from the last point of the path to `end`. This line is
    # not exactly on the first segment, so it can cross other land, for example beside a
    # river. Correct it in the same way.
    points_to_the_end = find_water_points(land_mask, kept[-1], end)
    return None if points_to_the_end is None else kept + points_to_the_end


def main() -> None:
    with tempfile.NamedTemporaryFile(suffix=".gpkg") as file:
        download_file(eurostat_sea_lanes.SOURCE_TABLE[0]["url"], file.name)
        lines = eurostat_sea_lanes.read_lines({"sea_lanes": file.name})
    land_mask = download_land_mask()
    # Two lines can share a segment, in the same direction or in opposite ones. Sort its two
    # ends, so that the set holds it once.
    segments = {
        tuple(sorted(map(tuple, segment)))
        for line, _ in lines
        for segment in zip(line, line[1:])
    }
    rows = []
    accepted_crossings = read_accepted_exceptions("every_sea_lane").keys()
    for segment in sorted(segments - accepted_crossings):
        points_on_land = find_land_between(land_mask, *segment)
        if not points_on_land:
            continue
        water_points = find_water_points(land_mask, *segment)
        if water_points is None:
            print("No path over water:", segment)
            continue
        lane = [segment[0], *water_points, segment[1]]
        corrected_km = sum(map(haversine, lane, lane[1:]))
        (start_lat, start_lon), (end_lat, end_lon) = segment
        land_lat, land_lon = points_on_land[len(points_on_land) // 2]
        rows.append(
            {
                "start_lat": start_lat,
                "start_lon": start_lon,
                "end_lat": end_lat,
                "end_lon": end_lon,
                "land_lat": round(land_lat, 3),
                "land_lon": round(land_lon, 3),
                "km_added": round(corrected_km - haversine(*segment), 1),
                "water_points": ";".join(f"{a} {b}" for a, b in water_points),
            }
        )
    with open(CORRECTIONS_FILE, "w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(
            file, fieldnames=list(rows[0]), lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows)
    print(f"{len(rows)} segments corrected")


if __name__ == "__main__":
    main()
