"""Roads, streets, railways, sea lanes and flights of the world, joined at ports, airports and
rail terminals. It is `world_multimodal` with the streets for a car, a truck and a bike.

- Sources, node modes, hubs, connectors, speed limits, elevations, missing flights and limits
  of use are as in `osm_world_multimodal`. A road is also cut every 10 km, and the network
  keeps each strongly connected component of at least 1,000 nodes.
- Roads. A way of `ALL_ROADS` or `BIKE_AND_FOOT_WAYS` (`scgraph.sources.osm.classes`) is in
  the network when the rules of a car, a truck or a bike open it. A way for persons on foot
  alone is left out.
- Service ways and tracks (`service`, `track`) are left out, except the ways to the ferries. An
  address on a private drive or in a car park joins the closest street: the last metres of a
  delivery are the straight line that a query adds between a point and its node.
- Ways to the ferries. Some ferries land on a quay that only service ways join to the town. So
  the network keeps the service ways around a ferry, up to the first streets. Their class is
  `service`. Example: the ferry from Geelong lands in Devonport on such a quay. Without these
  ways, Tasmania has no route to the rest of Australia.
- Some quays have no route to their town. The search of the service ways stops at the first
  street, and this street can be cut from the other streets.
- Paths. A bike takes a path (`path`) only when a tag such as `bicycle=yes` opens it. By
  default, the travel profile `bike` of scgraph also takes a path without such a tag. This
  network leaves it out, because most paths have no tag that says whether a bike may take
  them.
- `scgraph.pipelines.region_files` says what differs from a build of the whole network at
  once. Near the border of a box, a port, an airport or a rail terminal can join another road
  or railway, and a dead end that crosses the border can disappear. In two windows of Europe,
  67 hubs of 67 had the connectors of such a build, and 23 of them were within 20 km of the
  border of a box.

HOW IT IS BUILT

The whole network does not fit in the memory of one machine of GitHub. So each command below
is one job, and `GeoGraph.build_geograph` does not build this network. The jobs use the same
folder. They need `pip install "scgraph[osm]"`, and `build-region` also needs osmium-tool:

    python -m scgraph.pipelines.osm_world_streets copy-ways FOLDER
    python -m scgraph.pipelines.osm_world_streets build-region FOLDER 18
    python -m scgraph.pipelines.osm_world_streets merge FOLDER

1. `copy-ways` downloads the sources into `FOLDER/sources`. It reads the planet on its server,
   and writes the ways of the network to `FOLDER/sources/streets.osm.pbf`.
2. `build-region` cuts one box out of this file with `osmium extract`, a program of
   osmium-tool, and writes `FOLDER/regions/18.scgraph`. The boxes are in
   `steps/regions_of_world_streets.csv`. They cover the world, each holds about the same count
   of road nodes, and their sides cross few roads.
3. `merge` writes `FOLDER/world_streets.scgraph`.

On a machine of GitHub, one box takes up to 2 hours and 5 GB of memory. The merge takes about
30 minutes, 7 GB of memory and 52 GB of disk.

With `--regions 18,19,20`, the last two commands build the network of these boxes only.
"""

import argparse
import csv
import logging
import subprocess
from pathlib import Path

from scgraph.pipelines import build_metadata, osm_world_multimodal
from scgraph.pipelines.network_builder import download_sources
from scgraph.pipelines.region_files import build_region_file, merge_region_files
from scgraph.pipelines.steps.step1_osm_sources import get_source
from scgraph.sources.osm.classes import (
    ALL_ROADS,
    BIKE_AND_FOOT_WAYS,
    FERRIES,
)
from scgraph.sources.osm.reader import copy_ways_with_their_nodes
from scgraph.sources.osm.travel_profiles import read_travel_profile_table
from scgraph.sources.osm.way_filter import (
    build_way_filter,
    select_rail_with_class,
)

PIPELINE_VERSION = 1

SOURCE_TABLE = osm_world_multimodal.SOURCE_TABLE
# The travel profiles say which of these ways are open
CLASSES = sorted(ALL_ROADS + BIKE_AND_FOOT_WAYS + FERRIES)
# The copy of the ways holds a way of this class only when it leads to a ferry
CLASS_OF_WAYS_TO_FERRIES = "service"
TRAVEL_PROFILES = (
    osm_world_multimodal.regional.TRAVEL_PROFILES_OF_RELEASED_NETWORKS
)
[_BIKE] = read_travel_profile_table(["bike"])
# Most paths have no tag that says whether a bike may take them. They would make the roads
# 16 % larger in Luxembourg and 19 % in Saarland
TRAVEL_PROFILE_RULES = {
    "bike": {
        "classes_closed_by_default": [
            *_BIKE["classes_closed_by_default"],
            "path",
        ]
    }
}
BUILD_OPTIONS = {
    "classes": sorted([*CLASSES, CLASS_OF_WAYS_TO_FERRIES]),
    "travel_profiles": TRAVEL_PROFILES,
    "travel_profile_rules": TRAVEL_PROFILE_RULES,
    "max_km_between_nodes": osm_world_multimodal.MAX_KM_BETWEEN_NODES,
    "load_speed_limits": True,
    "add_elevations": True,
}


def read_boxes() -> dict[str, tuple[float, float, float, float]]:
    """Return the box `(south, west, north, east)` of each region, by the name of the region."""
    path = Path(__file__).parent / "steps" / "regions_of_world_streets.csv"
    with open(path, encoding="utf-8") as file:
        return {
            row.pop("region"): tuple(map(float, row.values()))
            for row in csv.DictReader(file)
        }


def copy_ways(folder: Path) -> None:
    """Download the sources, and copy the ways of the network out of the planet file."""
    files, _ = _get_sources(folder)
    travel_profile_table = read_travel_profile_table(
        TRAVEL_PROFILES, TRAVEL_PROFILE_RULES
    )
    select_roads, select_ferries, tag_keys = build_way_filter(
        CLASSES, travel_profile_table
    )
    select_ways_to_ferries, *_ = build_way_filter(
        [CLASS_OF_WAYS_TO_FERRIES], travel_profile_table
    )
    copy_ways_with_their_nodes(
        get_source(files["osm"]),
        folder / "sources" / "streets.osm.pbf",
        [select_roads, select_rail_with_class],
        select_ferries,
        select_ways_to_ferries,
        ("railway", *tag_keys),
    )


def build_region(folder: Path, region: str, regions: list[str]) -> None:
    """Write the region file of one box.

    Args:
        folder: The folder of the build.
        region: The name of the box.
        regions: The names of the boxes of the merge.
    """
    files, sources = _get_sources(folder)
    (folder / "regions").mkdir(exist_ok=True)
    boxes, polygon_files = read_boxes(), {}
    for name in regions:
        south, west, north, east = boxes[name]
        # A polygon does not contain the points on its west and north sides
        west, north = west - (west == -180), north + (north == 90)
        corners = (
            f"{west} {south}\n{east} {south}\n{east} {north}\n{west} {north}"
        )
        polygon_files[name] = folder / "regions" / f"{name}.poly"
        polygon_files[name].write_text(f"{name}\n1\n{corners}\nEND\nEND\n")
    south, west, north, east = boxes[region]
    files["osm"] = str(folder / "regions" / f"{region}.osm.pbf")
    subprocess.run(
        ["osmium", "extract", "--overwrite", "--strategy=complete_ways"]
        + [f"--bbox={west},{south},{east},{north}", f"--output={files['osm']}"]
        + [str(folder / "sources" / "streets.osm.pbf")],
        check=True,
    )
    build_region_file(
        files,
        polygon_files,
        region,
        folder / "regions" / f"{region}.scgraph",
        {"sources": sources},
        cache_dir=folder / "cache",
        keep_tiles=False,
        **BUILD_OPTIONS,
    )


def merge_regions(folder: Path, regions: list[str]) -> None:
    """Merge the region files of some boxes into the network file."""
    files, sources = _get_sources(folder)
    merge_region_files(
        [folder / "regions" / f"{region}.scgraph" for region in regions],
        files,
        folder / "world_streets.scgraph",
        build_metadata(
            "osm_world_streets",
            None,
            PIPELINE_VERSION,
            sources,
            __doc__,
            BUILD_OPTIONS,
        ),
        osm_world_multimodal.MIN_NODE_COUNT_OF_COMPONENT,
    )


def _get_sources(folder):
    """Return the files and the records of the sources. The first job downloads them, and
    the next jobs find them in the folder."""
    return download_sources(osm_world_multimodal, None, {}, folder / "sources")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m scgraph.pipelines.osm_world_streets",
        description="Run one job of the build of world_streets.",
    )
    parser.add_argument("job", choices=["copy-ways", "build-region", "merge"])
    parser.add_argument("folder", type=Path, help="the folder of the build")
    parser.add_argument("region", nargs="?", help="the box of build-region")
    parser.add_argument(
        "--regions",
        type=lambda names: names.split(","),
        default=list(read_boxes()),
        help="the boxes of the merge, with commas between them (default: all)",
    )
    args = parser.parse_args()
    unknown = {args.region, *args.regions} - {None, *read_boxes()}
    if unknown:
        parser.error(f"unknown box: {', '.join(sorted(unknown))}")
    if (args.job == "build-region") != (args.region in args.regions):
        parser.error(f"build-region takes one of the boxes {args.regions}")
    logging.basicConfig(level=logging.DEBUG)  # the time of each step
    if args.job == "copy-ways":
        copy_ways(args.folder)
    elif args.job == "build-region":
        build_region(args.folder, args.region, args.regions)
    else:
        merge_regions(args.folder, args.regions)


if __name__ == "__main__":
    main()
