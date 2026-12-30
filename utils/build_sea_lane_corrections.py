"""Build the table of the sea lanes that cross land.

The script reads the lanes of Eurostat SeaRoute, and finds each segment that crosses land
(`step2_sea_lane_corrections.find_land_between`). It searches a path over water around the
land, and writes one row for each segment into
`scgraph/pipelines/steps/sea_lane_corrections.csv`:

- `start_lat`, `start_lon`, `end_lat`, `end_lon`: the two ends of the segment;
- `land_lat`, `land_lon`: a point of the segment on land, to find the place on a map;
- `km_added`: the length that the correction adds to the segment;
- `water_points`: the points to add between the two ends, as `latitude longitude`
  separated by `;`;
- `source`: the maps that give the path.

A path follows the cells of the land mask. It leaves the segment KM_BEFORE_LAND before the
land, and comes back to it KM_BEFORE_LAND after the land. The script then keeps only the
points where the path must turn to stay on water. The mask does not know the depth of the
water, so a path can cross a bank that is too shallow for a ship.

The script does not correct the crossings of `accepted_exceptions.csv`, such as a
canal. It prints each crossing without a path over water. Add such a crossing to that file,
with a source.

Run the script again when the lanes or the maps change, and raise the `PIPELINE_VERSION`
of the pipelines that read the lanes. A reviewer reads the changed rows. It downloads
15 MB, takes about one minute and needs 1 GB of memory:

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

KM_BEFORE_LAND = 10
MAX_KM_OF_WATER_PATH = 1000
SOURCE = "path over water on Natural Earth 1:10m 5.1.2 (land, lakes, rivers)"


def find_water_points(land_mask, start, end) -> list[list[float]] | None:
    """Return the points that lead the segment from `start` to `end` around the land that
    it crosses, or None when no path over water does. The list is empty for a segment
    that crosses no land."""
    points_on_land = find_land_between(land_mask, start, end)
    if not points_on_land:
        return []
    points = list_points_along(start, end)
    margin = round(KM_BEFORE_LAND / KM_BETWEEN_SAMPLES)
    first = points.index(points_on_land[0])
    last = points.index(points_on_land[-1])
    at_sea = [i for i, p in enumerate(points) if not land_mask.is_on_land(*p)]
    leaves = max((i for i in at_sea if i <= first - margin), default=at_sea[0])
    returns = min((i for i in at_sea if i >= last + margin), default=at_sea[-1])
    target = array("q", [land_mask.get_cell(*points[returns])])
    found = land_mask.find_water_path(
        points[leaves], target, MAX_KM_OF_WATER_PATH
    )
    if found is None:
        return None
    # 3 decimals are about 100 m: a rounded point stays in its cell
    path = [[round(x, 3) for x in point] for point in found[1]]
    kept = path[:1]
    for point, next_point in zip(path[1:], path[2:]):
        if any(
            land_mask.is_on_land(*p)
            for p in list_points_along(kept[-1], next_point)
        ):
            kept.append(point)
    kept.append(path[-1])
    # The rest of the segment starts at another point than before. It can cross land
    # that the segment did not cross, for example beside a river.
    rest = find_water_points(land_mask, kept[-1], end)
    return None if rest is None else kept + rest


def main() -> None:
    with tempfile.NamedTemporaryFile(suffix=".gpkg") as file:
        download_file(eurostat_sea_lanes.SOURCE_TABLE[0]["url"], file.name)
        lines = eurostat_sea_lanes.read_lines({"sea_lanes": file.name})
    land_mask = download_land_mask()
    # Two lines can share a segment, in one direction or in the two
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
        km = sum(map(haversine, lane, lane[1:]))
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
                "km_added": round(km - haversine(*segment), 1),
                "water_points": ";".join(f"{a} {b}" for a, b in water_points),
                "source": SOURCE,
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
