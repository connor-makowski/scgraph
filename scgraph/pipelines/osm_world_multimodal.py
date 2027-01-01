"""Roads, railways, sea lanes and flights of the world, joined at ports, airports and
rail terminals: `osm_region_multimodal` for the OpenStreetMap planet.

- Distances, node modes, classes, travel profiles, hubs and connectors are
  as in `osm_region_multimodal`.
- The options are those of `osm_region_multimodal`, except two. `load_speed_limits` and
  `add_elevations` are no options here, because the network always has the speed limits
  of its roads, and the elevations of its nodes and of its edges. A road whose limit is
  not in OpenStreetMap stays in the network, with no known speed limit.
- The defaults differ for two options: `max_km_between_nodes` is 10, and
  `min_node_count_of_component` is 1,000.
- A shortest route in km takes any edge mode. Between two distant places it takes a
  flight, because a flight is a straight line. To compare the edge modes, derive a
  cost per edge mode from the km, or select the nodes of some node modes only
  (`GeoGraph.select(node_modes=...)`).
- The flights inside mainland China, and between China and the rest of Asia, are
  missing: no open source counts them.
- The network keeps each strongly connected component of at least 1,000 nodes, so an
  island with roads of its own is a separate network. A road or a railway is cut every
  10 km, and a contracted edge ends at the first node where it reaches 10 km. Two nodes
  along a road or a railway are then at most about 20 km apart.
- Sources: the OpenStreetMap planet of the date in its URL, and the other sources of
  `osm_region_multimodal`. The planet is read by HTTP byte ranges and never stored. The
  build needs the C++ extension of scgraph.
- Not for navigation, timetables, the capacity of a terminal, or inland navigation
  between two points of a river.
"""

from collections.abc import Sequence
import os

from scgraph.pipelines import osm_region_multimodal as regional
from scgraph.pipelines.steps import step1_osm_sources
from scgraph.search.graph_backend import has_cpp

PIPELINE_VERSION = 9

# The sources of the regional pipeline, with the planet in place of the extract
SOURCE_TABLE = [
    {**row, **step1_osm_sources.PLANET} if row["name"] == "osm" else row
    for row in regional.SOURCE_TABLE
]
# The length in km at which a way is cut, and at which a chain is cut. A larger
# value gives fewer nodes: with 10, the world network has about 3.3 million nodes.
MAX_KM_BETWEEN_NODES = 10
# The network keeps each component of at least 1,000 nodes. The roads of an island
# then stay in the file, and a small fragment does not.
MIN_NODE_COUNT_OF_COMPONENT = 1000

# For the sources without a download function of their own: it checks osmium first
download = regional.download

# The options that a caller may give: keyword parameters of `build`
OPTIONS = tuple(
    option
    for option in regional.OPTIONS
    if option not in ("load_speed_limits", "add_elevations")
)
resolve_options = regional.resolve_options


def build(
    files: dict[str, str],
    *,
    travel_profiles: Sequence[
        str
    ] = regional.TRAVEL_PROFILES_OF_RELEASED_NETWORKS,
    travel_profile_rules: dict | None = None,
    classes: list[str] = regional.CLASSES_OF_RELEASED_NETWORKS,
    max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
    min_node_count_of_component: int | None = MIN_NODE_COUNT_OF_COMPONENT,
    work_dir: str | os.PathLike | None = None,
    cache_dir: str | os.PathLike | None = None,
    offline: bool | None = None,
) -> tuple[dict, list[dict], list[dict], list[dict]]:
    """Build the multimodal network of the world: `osm_region_multimodal.build`, with
    the defaults of this module, and with `load_speed_limits` and `add_elevations` always
    true. The other released networks, such as `europe`, are parts of this one. So all of
    them have the speed limits of the roads and the elevations. The disk holds one
    elevation tile at a time. Raise a RuntimeError without the C++ extension.
    """
    if not has_cpp():
        raise RuntimeError(
            "The build of the world network needs the C++ extension of scgraph: "
            "the pure-Python code is too slow for the planet"
        )
    return regional.build(
        files,
        travel_profiles=travel_profiles,
        travel_profile_rules=travel_profile_rules,
        classes=classes,
        max_km_between_nodes=max_km_between_nodes,
        min_node_count_of_component=min_node_count_of_component,
        work_dir=work_dir,
        cache_dir=cache_dir,
        load_speed_limits=True,
        add_elevations=True,
        keep_tiles=False,
        offline=offline,
    )


VALIDATION = {
    "cases": [
        "road_distances",
        "crossings",
        "coverage",
        # There is no "coverage:bike". This network holds the main and the secondary
        # roads only, and a bike may not take most trunk roads. So many cities have
        # no route for a bike, and this is not a fault of the network.
        "coverage:truck",
        "rail_corridors",
        "sea_distances",
        "passages",
        "every_sea_lane",
        "river_ports",
        "hubs",
        "every_hub",
        "every_hub:truck",
    ]
}
