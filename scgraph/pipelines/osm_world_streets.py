"""Every street of the world that a car, a truck or a bike may take, with the railways, the
sea lanes and the flights. Ports, airports and rail terminals join them.

WHAT THE NETWORK HOLDS

The network `world_multimodal` (`scgraph.pipelines.osm_world_multimodal`) has only the main and
secondary roads of the world. The network of this module, `world_streets`, also has the
streets. A route can then go from one street address to another.

| Way of OpenStreetMap | In the network |
|---|---|
| A road, a street or a cycleway that a car, a truck or a bike may take | Yes |
| A path (`path`) with a tag that opens it to bikes, such as `bicycle=yes` | Yes, for bikes |
| A path without such a tag | No: most paths have no tag that says whether a bike may take them |
| A way for persons on foot only | No |
| A track through fields or a forest (`track`) | No |
| A service way (`service`), such as a private drive or a lane of a car park | No, except a way that leads to a ferry |

An address on a private drive joins the closest street. The last metres of a delivery are then
the straight line that a query adds between a point and its node.

The travel profile `bike` of scgraph also takes a path without a tag. This network changes this
rule (`TRAVEL_PROFILE_RULES`).

The rest is as in `osm_world_multimodal`, whose docstring explains it: the sources, the node
modes, the hubs and their connectors, the speed limits, the elevations, the flights and the
limits of use. A long road has a node at least every 10 km, so a place beside it has a close
node. The network leaves out a group of roads that is cut from the others, when it has fewer than
1,000 nodes.

THE WAYS TO THE FERRIES

A quay is the place of a port where a ship stops. Only service ways join some quays to their
town. Example: the ferry from Geelong, near Melbourne, lands in Devonport, in Tasmania. Without
the service ways of this quay, Tasmania has no route to the rest of Australia. So the network
keeps the service ways around a ferry, up to the first streets. They have the class `service`.

Some quays still have no route to their town. The search of the service ways stops at the first
street, and this street can itself be cut from the other streets.

HOW THE NETWORK IS BUILT

The whole network does not fit in the memory of one computer that GitHub lends for a workflow.
So the build cuts the world into 36 regions, and builds one region at a time. Each command below
is one job. The jobs use the same folder. They need `pip install "scgraph[osm]"`, and
`build-region` also needs osmium-tool:

    python -m scgraph.pipelines.osm_world_streets copy-ways FOLDER
    python -m scgraph.pipelines.osm_world_streets build-region FOLDER 18
    python -m scgraph.pipelines.osm_world_streets merge FOLDER

1. `copy-ways` downloads the sources into `FOLDER/sources`. It does not store the planet file of
   OpenStreetMap, which is too large. It reads this file on its server, and writes only the ways
   of the network, to `FOLDER/sources/streets.osm.pbf`.
2. `build-region` builds the region 18. It cuts this region out of `streets.osm.pbf` with
   `osmium extract`, a program of osmium-tool. Then it writes the network of the region to
   `FOLDER/regions/18.scgraph`. Run this command once for each region.
3. `merge` joins the networks of all the regions, and writes `FOLDER/world_streets.scgraph`.

Each region is a box: a range of latitudes and a range of longitudes. The file
`steps/regions_of_world_streets.csv` gives them. The boxes cover the world. Each one holds about
the same count of road nodes, and few roads cross its sides.

On a computer of GitHub, one region takes up to 2 hours and 5 GB of memory. The merge takes about
30 minutes, 7 GB of memory and 52 GB of disk. To try the build on a small part of the world, give
`--regions 18,19,20` to the last two commands: they build the network of these regions only.
`GeoGraph.build_geograph` does not build this network.

WHAT CHANGES NEAR THE BORDER OF A REGION

`scgraph.pipelines.region_files` gives the differences from a build of the whole network at once.
Near the border of a region, a port, an airport or a rail terminal can join another road or
railway, and a dead end that crosses the border can disappear. In a check on two parts of Europe,
all the 67 hubs had the same connectors as in such a build. 23 of them were within 20 km of the
border of a region.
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
# The network can hold the ways of these classes. The rules of the travel profiles then close
# some of them
CLASSES = sorted(ALL_ROADS + BIKE_AND_FOOT_WAYS + FERRIES)
# A way of this class is in the network only when it leads to a ferry (module docstring)
CLASS_OF_WAYS_TO_FERRIES = "service"
TRAVEL_PROFILES = (
    osm_world_multimodal.regional.TRAVEL_PROFILES_OF_RELEASED_NETWORKS
)
[_BIKE] = read_travel_profile_table(["bike"])
# This rule leaves out a path without a tag for bikes (module docstring). Two builds measured
# the size of these paths: they would add 16 % to the roads of Luxembourg, and 19 % to those of
# Saarland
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


def read_box_of_each_region() -> dict[str, tuple[float, float, float, float]]:
    """Return the box `(south, west, north, east)` of each region, by the name of the region.
    Example: `{"18": (43.75, 7.75, 50.25, 14.0), ...}`."""
    path = Path(__file__).parent / "steps" / "regions_of_world_streets.csv"
    with open(path, encoding="utf-8") as file:
        return {
            row.pop("region"): tuple(map(float, row.values()))
            for row in csv.DictReader(file)
        }


def copy_ways(folder: Path) -> None:
    """Download the sources, and copy the ways of the network out of the planet file. The module
    docstring says which ways the network holds."""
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
    """Build the network of one region, and write its file.

    Args:
        folder: The folder of the build.
        region: The name of the region to build, such as "18".
        regions: The names of all the regions that the merge will join. The build cuts a road
            only at the border between two of them.
    """
    files, sources = _get_sources(folder)
    (folder / "regions").mkdir(exist_ok=True)
    boxes, polygon_files = read_box_of_each_region(), {}
    for name in regions:
        south, west, north, east = boxes[name]
        # Two boxes that touch have one side in common, and a point on this side must be in one
        # box only. So a polygon does not contain the points on its west side or on its north
        # side: they are in the next box. At the longitude -180 and at the latitude 90, there
        # is no next box. So draw these two sides one degree further, out of the map. The
        # polygon then contains the points at -180 and at 90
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
    """Join the networks of the regions `regions`, and write the network file."""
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
    """Return the file of each source, and the record of each source for the header of the
    network file. The job `copy-ways` downloads them. The next jobs find them in the folder.
    """
    return download_sources(osm_world_multimodal, None, {}, folder / "sources")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m scgraph.pipelines.osm_world_streets",
        description="Run one job of the build of world_streets.",
    )
    parser.add_argument("job", choices=["copy-ways", "build-region", "merge"])
    parser.add_argument("folder", type=Path, help="the folder of the build")
    parser.add_argument(
        "region",
        nargs="?",
        help="the region that build-region builds, such as 18",
    )
    parser.add_argument(
        "--regions",
        type=lambda names: names.split(","),
        default=list(read_box_of_each_region()),
        help="the regions of the merge, with commas between them (default: all)",
    )
    args = parser.parse_args()
    unknown = {args.region, *args.regions} - {None, *read_box_of_each_region()}
    if unknown:
        parser.error(f"unknown region: {', '.join(sorted(unknown))}")
    # `build-region` needs a region, and the other jobs take none
    if (args.job == "build-region") != (args.region in args.regions):
        parser.error(f"build-region takes one of the regions {args.regions}")
    logging.basicConfig(level=logging.DEBUG)  # the time of each step
    if args.job == "copy-ways":
        copy_ways(args.folder)
    elif args.job == "build-region":
        build_region(args.folder, args.region, args.regions)
    else:
        merge_regions(args.folder, args.regions)


if __name__ == "__main__":
    main()
