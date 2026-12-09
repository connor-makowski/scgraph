"""The multimodal network of one region, or of the planet, with more classes of roads.

It is the network of `scgraph.pipelines.osm_region_multimodal`, built with the cut
length and the component size of the world network. Two environment variables choose
what a build keeps:

- `STREET_LEVEL_CLASSES`: a name of `CLASS_SETS` below. It names the classes of the
  roads. `main` keeps the roads of the released networks.
- `STREET_LEVEL_PLANET`: `1` reads the OpenStreetMap planet by byte ranges, as
  `osm_world_multimodal` does. Otherwise the build reads the Geofabrik extract of
  the region of the call.

The build keeps no elevation. This module is experiment code: it replaces two names
of `osm_region_multimodal` at import.
"""

import functools
import os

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
CLASS_SETS = {
    "main": MAIN,
    "towns": MAIN + REGIONAL,
    "cars": MAIN + REGIONAL + LOCAL,
    "all": MAIN + REGIONAL + LOCAL + SOFT,
}

CLASS_SET = os.environ.get("STREET_LEVEL_CLASSES", "main")
IS_PLANET = os.environ.get("STREET_LEVEL_PLANET") == "1"
ROAD_CLASSES = CLASS_SETS[CLASS_SET]

PIPELINE_VERSION = 1
# The classes of scgraph keep their ids. The new classes of roads come after them.
CLASS_TABLE = pipelines.CLASS_TABLE + [
    {"name": name, "edge_mode": "road"}
    for name in ROAD_CLASSES
    if name not in MAIN
]
CLASS_IDS = {row["name"]: class_id for class_id, row in enumerate(CLASS_TABLE)}
SOURCE_TABLE = world.SOURCE_TABLE if IS_PLANET else regional.SOURCE_TABLE
NODE_MODE_TABLE = regional.NODE_MODE_TABLE
download = regional.download

# `regional.build` reads these two names of its module at each call
regional.select_main_roads_with_class = osm.build_selects_for_classes(
    ROAD_CLASSES, "road"
)[0]
regional.build_way_pieces = functools.partial(
    osm.build_way_pieces, class_ids=CLASS_IDS
)


def build(files, *, work_dir=None, cache_dir=None):
    return regional.build(
        files,
        max_km_between_nodes=world.MAX_KM_BETWEEN_NODES,
        min_component_nodes=world.MIN_COMPONENT_NODES,
        work_dir=work_dir,
        cache_dir=cache_dir,
        elevation=False,
    )
