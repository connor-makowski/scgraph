"""The ways of some classes of one OpenStreetMap extract: roads with their ferries, or
railway lines. The caller gives the extract, the classes and the travel profile as
options.

    GeoGraph.build_geograph(
        "osm_extract_ways",
        options={
            "url": "https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
            "classes": ["primary", "secondary", "residential"],
            "travel_profile": "bike",
        },
    )

An **extract** is an OpenStreetMap file of one area. A **way** is a line of a road, of
a railway or of another feature.

THE OPTIONS

- `url`, required: the address (URL) of the extract. The address ends with
  `.osm.pbf`, `.osm` or `.osm.bz2`. Any server works: Geofabrik
  (https://download.geofabrik.de) publishes an extract for each country and for many
  regions, and BBBike (https://download.bbbike.org/osm/bbbike/) for many cities.
- `travel_profile`, `travel_profile_rules`, `classes`, `max_km_between_nodes`,
  `min_node_count_of_component` and `load_shapes`: the arguments of
  `GeoGraph.load_from_osm`, with the same meanings and the same defaults. The
  classes may come in any order. On the command line a value is JSON, so a rule is
  `--option 'travel_profile_rules={"follows_turn_restrictions": false}'`.
- `add_elevations`: whether the build adds the elevation of each node, and the gain,
  the loss and the steepest grade of each edge, as `GeoGraph.add_elevations` does.
  False by default. With true, the build reads the elevation tiles of the area. The
  geograph of the file then has them (`has_elevations`).

WHAT THE NETWORK HOLDS

- The network is the one that `GeoGraph.load_from_osm` loads from the same file with
  the same arguments. The docstring of that method describes it: the classes, the
  travel profile, the ferries, the turn restrictions and the nodes.
- The pipeline adds what `build_geograph` gives to every network: the download, the
  cache, and the record of the source in the header of the network file.
- The network has no port, no airport and no rail terminal:
  `osm_region_multimodal` builds those.

SOURCES AND LIMITS

- The source is the extract of the caller. Its data is © OpenStreetMap contributors,
  under the ODbL 1.0, whatever the server that publishes it. scgraph records this
  credit for any file. A file that is not OpenStreetMap data needs a pipeline of its
  own.
- A server may replace the file at an address: Geofabrik does it for its `-latest`
  files, and BBBike for each city. The cache keeps the network of the first build,
  and `rebuild=True` downloads the extract and builds it again.
- The build takes the memory of `GeoGraph.load_from_osm`: its docstring gives the
  figure. A later call loads the network from the cache.
- An address with another ending, a name that is not a class, an unknown travel
  profile or rule, or a `load_shapes` or an `add_elevations` that is not true or false raises an error
  before any download.
"""

from scgraph.infrastructure.argument_checks import check_is_bool
from scgraph.network_assembly import assembly
from scgraph.network_assembly.polylines import MAX_KM_BETWEEN_NODES
from scgraph.network_model.node_modes import get_default_node_mode_table
from scgraph.sources.osm.reader import (
    build_way_pieces,
    list_forbidden_turns,
    read_turn_restrictions,
)
from scgraph.sources.osm.travel_profiles import (
    DEFAULT_TRAVEL_PROFILE,
    read_travel_profile,
)
from scgraph.sources.osm.way_filter import (
    build_class_table,
    build_way_filter,
    resolve_classes,
)
from scgraph.pipelines.steps import step1_osm_sources, step3_elevation

PIPELINE_VERSION = 3

# The credit and the licence are those of every OpenStreetMap extract
SOURCE_TABLE = [
    {"name": "extract", **step1_osm_sources.GEOFABRIK, "url": "{url}"}
]
download = step1_osm_sources.download

# The options that a caller may give: keyword parameters of `build`
OPTIONS = (
    "travel_profile",
    "travel_profile_rules",
    "classes",
    "max_km_between_nodes",
    "min_node_count_of_component",
    "load_shapes",
    "add_elevations",
)

_EXTRACT_SUFFIXES = (".osm.pbf", ".osm", ".osm.bz2")


def resolve_options(options: dict) -> dict:
    """Return the options of a caller in one form, after the checks that need no
    download.

    - The address must end with `.osm.pbf`, `.osm` or `.osm.bz2`, because scgraph
      reads the format of the file from this ending.
    - The classes are those of `GeoGraph.load_from_osm`. Their names come back
      sorted, each one once. So the same classes in another order are the same
      options, and the cache keeps one network for them.
    - The travel profile and its rules are those of `GeoGraph.load_from_osm`.

    Example: `{"url": "https://example.org/monaco.osm.pbf", "classes": ("trunk",
    "primary")}` gives the same dict with `"classes": ["primary", "trunk"]`.

    Args:
        options: The options that the caller gave, with `url` among them.

    Raises:
        TypeError: `classes` is a string: a list of names is expected. A rule of
            the travel profile has the wrong type. `load_shapes` or `add_elevations`
            is not true or false.
        ValueError: The address has another ending. `classes` holds a name that is
            not a class, or names that `GeoGraph.load_from_osm` does not load
            together, such as roads with railway lines. The travel profile or a
            rule is unknown.
    """
    if not options["url"].endswith(_EXTRACT_SUFFIXES):
        raise ValueError(
            f"The address of an extract ends with one of {_EXTRACT_SUFFIXES}: "
            f"got {options['url']}"
        )
    for flag in ("load_shapes", "add_elevations"):
        if flag in options:
            check_is_bool(options[flag], flag)
    read_travel_profile(
        options.get("travel_profile", DEFAULT_TRAVEL_PROFILE),
        options.get("travel_profile_rules"),
    )
    if options.get("classes") is None:
        return options
    class_names, _ = resolve_classes(options["classes"])
    return {**options, "classes": class_names}


def build(
    files: dict[str, str],
    *,
    travel_profile: str = DEFAULT_TRAVEL_PROFILE,
    travel_profile_rules: dict | None = None,
    classes: list[str] | None = None,
    max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
    min_node_count_of_component: int | None = None,
    load_shapes: bool = True,
    add_elevations: bool = False,
    cache_dir: str | None = None,
    offline: bool | None = None,
) -> tuple[dict, list[dict], list[dict]]:
    """Read the ways of the extract, as `GeoGraph.load_from_osm` reads them.

    Args:
        files: The path of the downloaded extract, under the name `extract`.
        travel_profile, travel_profile_rules, classes, max_km_between_nodes,
            min_node_count_of_component, load_shapes: The arguments of
            `GeoGraph.load_from_osm`, with its defaults. `resolve_options` sorts the
            classes.
        add_elevations: Whether the build adds the elevations of the nodes and of
            the edges.
        cache_dir: The cache directory, which keeps the elevation tiles.
        offline: Whether the elevation step reads only the tiles of the cache. None
            is True when the environment variable `SCGRAPH_OFFLINE` is `1`.

    Returns:
        `(arrays, node_mode_table, class_table)`: the arrays of the network file,
        its node modes and its classes.
    """
    profile = read_travel_profile(travel_profile, travel_profile_rules)
    class_names, _ = resolve_classes(classes)
    select, select_ferries, tag_keys = build_way_filter(class_names, profile)
    # The steps of `GeoGraph.load_from_osm`: the ways are cut, their shapes are
    # kept whole, and no chain is contracted
    pieces = build_way_pieces(
        files["extract"],
        {"ways": select},
        tag_keys,
        max_km_between_nodes,
        shape_tolerance_meters=None,
        ferry_selects={"ways": select_ferries} if select_ferries else None,
        class_ids={name: class_id for class_id, name in enumerate(class_names)},
    )["ways"]
    graph = assembly.build_graph_from_pieces(pieces)
    forbidden_turns = list_forbidden_turns(
        graph, read_turn_restrictions(files["extract"], profile)
    )
    graph = assembly.forbid_turns(graph, forbidden_turns)
    graph = assembly.keep_components(graph, min_node_count_of_component)
    arrays = assembly.order_nodes(graph)
    edge_is_bridge_or_tunnel = arrays.pop("edge_is_bridge_or_tunnel", None)
    # A junction has several nodes only when the read added nodes for a forbidden
    # turn
    node_mode_table = (
        [{"name": None, "has_turn_restrictions": True}]
        if forbidden_turns
        else get_default_node_mode_table()
    )
    class_table = build_class_table(class_names)
    if not load_shapes:
        del arrays["edge_first_shape_point_ids"], arrays["shape_points"]
    if add_elevations:
        step3_elevation.add_elevations(
            arrays,
            edge_is_bridge_or_tunnel,
            node_mode_table,
            class_table,
            cache_dir,
            offline,
            keep_tiles=True,
        )
    return arrays, node_mode_table, class_table
