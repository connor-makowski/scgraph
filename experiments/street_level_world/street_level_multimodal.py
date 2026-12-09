"""The multimodal network of one region, or of the planet, with more classes of roads.

It is the network of `scgraph.pipelines.osm_region_multimodal`, built with the cut
length and the component size of the world network. Two environment variables choose
what a build keeps:

- `STREET_LEVEL_CLASSES`: a name of `CLASS_SETS` below. It names the classes of the
  roads. `main` keeps the roads of the released networks.
- `STREET_LEVEL_PLANET`: `1` reads the OpenStreetMap planet by byte ranges, as
  `osm_world_multimodal` does.
- `STREET_LEVEL_REGIONS`: Geofabrik regions separated by commas, for example
  `europe/monaco,europe/andorra`. The build reads the extracts of these regions
  as one extract, and the call gives no region.

Without these two variables, the build reads the Geofabrik extract of the region of
the call.

SEVERAL EXTRACTS

The download of the source `osm` downloads each extract, then merges them into one
file (`merge_extracts`). The build then reads this file as the extract of one
region. The merged file holds once an object that two extracts hold, such as a
way across their border. So the roads of two extracts meet at the nodes that the
extracts share.

The build keeps no elevation. This module is experiment code: it replaces four names
of `osm_region_multimodal` at import.
"""

import functools
import heapq
import operator
import os
import tempfile

from scgraph import pipelines
from scgraph.helpers import osm
from scgraph.pipelines import osm_region_multimodal as regional
from scgraph.pipelines import osm_world_multimodal as world
from scgraph.pipelines.steps import step1_osm_sources

MAIN = ["motorway", "motorway_link", "trunk", "trunk_link", "primary", "primary_link"]
REGIONAL = ["secondary", "secondary_link", "tertiary", "tertiary_link"]
LOCAL = ["unclassified", "residential", "living_street"]
# The ways of bicycles and of people on foot that no car takes
SOFT = ["cycleway", "path", "footway", "pedestrian", "steps"]
# The ferries that a traveller of the class set may take
FERRIES = ["ferry", "shuttle_train"]
CLASS_SETS = {
    "main": MAIN,
    "towns": MAIN + REGIONAL,
    "cars": MAIN + REGIONAL + LOCAL,
    "all": MAIN + REGIONAL + LOCAL + SOFT,
    # The streets where a bike may ride, as scgraph names them
    "bikes": list(osm.STREETS_FOR_BIKES),
}

CLASS_SET = os.environ.get("STREET_LEVEL_CLASSES", "main")
# Who follows the routes: `car`, `truck`, `bike` or `walker`. The traveler chooses
# the open ways, their directions, the open ferries and the turn restrictions.
TRAVELER = os.environ.get("STREET_LEVEL_TRAVELER", "car")
IS_PLANET = os.environ.get("STREET_LEVEL_PLANET") == "1"
REGIONS = [
    region
    for region in os.environ.get("STREET_LEVEL_REGIONS", "").split(",")
    if region
]
if IS_PLANET and REGIONS:
    raise ValueError("Give STREET_LEVEL_PLANET or STREET_LEVEL_REGIONS, not both")
ROAD_CLASSES = CLASS_SETS[CLASS_SET]

PIPELINE_VERSION = 1
# The classes of scgraph keep their ids. The new classes of roads come after them.
CLASS_TABLE = pipelines.CLASS_TABLE + [
    {"name": name, "edge_mode": "road"}
    for name in ROAD_CLASSES
    if name not in MAIN
]
CLASS_IDS = {row["name"]: class_id for class_id, row in enumerate(CLASS_TABLE)}
NODE_MODE_TABLE = regional.NODE_MODE_TABLE
download = regional.download

# `regional.build` reads these four names of its module at each call. The first
# three choose what a traveller may take: the roads, the ferries, and the turns.
(
    regional.select_main_roads_with_class,
    regional.select_vehicle_ferries_with_class,
    _,
) = osm.build_selects_for_classes(
    [*ROAD_CLASSES, *FERRIES], "road", traveler=TRAVELER
)
regional.read_turn_restrictions = functools.partial(
    osm.read_turn_restrictions, traveler=TRAVELER
)
regional.build_way_pieces = functools.partial(
    osm.build_way_pieces, class_ids=CLASS_IDS
)


def merge_extracts(extract_paths: list[str], filename: str) -> None:
    """Write the objects of several OpenStreetMap PBF files into one PBF file.

    Each file must be sorted by kind, then by id, as a Geofabrik extract is. The
    merged file has the same order, and its header declares it: the build reads a
    file by groups of ids only when its header declares this order. An object that
    two files hold, such as a way across their border, is written once. The merge
    holds one object of each file in memory, whatever the size of the files.

    Raises:
        ValueError: A file does not declare the order `Type_then_ID`.
    """
    osmium = osm.require_osmium()
    # The nodes come first, then the ways, then the relations
    kind_ranks = {"n": 0, "w": 1, "r": 2}

    def read_in_order(path):
        objects = osmium.FileProcessor(path)
        if objects.header.get("sorting") != "Type_then_ID":
            raise ValueError(f"{path} does not declare the order Type_then_ID")
        for item in objects:
            yield (kind_ranks[item.type_str()], item.id), item

    header = osmium.io.Header()
    header.set("sorting", "Type_then_ID")
    written_key = None
    with osmium.SimpleWriter(filename, header=header, overwrite=True) as writer:
        # pyosmium keeps an object valid until its file gives the next one.
        # `heapq.merge` takes the next object of a file only after the loop wrote
        # the object before it.
        for key, item in heapq.merge(
            *map(read_in_order, extract_paths), key=operator.itemgetter(0)
        ):
            if key != written_key:
                writer.add(item)
                written_key = key


def download_and_merge_extracts(urls: str, filename: str) -> dict:
    """Download the extracts at `urls`, separated by spaces, and merge them into
    `filename`. Return the time that the data of each extract is up to, and the
    oldest of these times as the version of the merged file: the whole file holds
    the data of that time at least."""
    # The extracts go into a folder beside `filename`, which the merge then removes
    with tempfile.TemporaryDirectory(dir=os.path.dirname(filename)) as folder:
        extract_paths = [
            os.path.join(folder, f"extract_{number}.osm.pbf")
            for number in range(len(urls.split()))
        ]
        versions = [
            step1_osm_sources.download(url, path).get("version")
            for url, path in zip(urls.split(), extract_paths)
        ]
        merge_extracts(extract_paths, filename)
    oldest_version = min(filter(None, versions), default=None)
    return {"version": oldest_version, "versions": versions}


def _build_source_of_merged_extracts(row):
    # The runner names a downloaded file with the suffixes of its URL, so the list
    # of URLs ends with the suffixes `.osm.pbf` of its last URL
    urls = " ".join(row["url"].format(region=region) for region in REGIONS)
    return {**row, "url": urls, "download": download_and_merge_extracts}


if IS_PLANET:
    SOURCE_TABLE = world.SOURCE_TABLE
elif REGIONS:
    SOURCE_TABLE = [
        _build_source_of_merged_extracts(row) if row["name"] == "osm" else row
        for row in regional.SOURCE_TABLE
    ]
else:
    SOURCE_TABLE = regional.SOURCE_TABLE


def build(files, *, work_dir=None, cache_dir=None):
    return regional.build(
        files,
        max_km_between_nodes=world.MAX_KM_BETWEEN_NODES,
        min_component_nodes=world.MIN_COMPONENT_NODES,
        work_dir=work_dir,
        cache_dir=cache_dir,
        elevation=False,
    )
