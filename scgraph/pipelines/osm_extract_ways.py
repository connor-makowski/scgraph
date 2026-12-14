"""The ways of some classes of one OpenStreetMap extract: roads with their ferries, or
railway lines. The caller gives the extract, the classes and the traveler as options.

    GeoGraph.build_geograph(
        "osm_extract_ways",
        options={
            "url": "https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
            "classes": ["primary", "secondary", "residential"],
            "traveler": "bike",
        },
    )

An **extract** is an OpenStreetMap file of one area. A **way** is a line of a road, of
a railway or of another feature.

THE OPTIONS

- `url`, required: the address (URL) of the extract. The address ends with
  `.osm.pbf`, `.osm` or `.osm.bz2`. Any server works: Geofabrik
  (https://download.geofabrik.de) publishes an extract for each country and for many
  regions, and BBBike (https://download.bbbike.org/osm/bbbike/) for many cities.
- `classes`: the names of the classes of the ways to keep, as the argument `classes`
  of `GeoGraph.load_from_osm`, in any order. The default, None, keeps the default
  classes of the traveler.
- `traveler`: `car` (the default), `truck`, `bike` or `walker`, as the argument
  `traveler` of `GeoGraph.load_from_osm`. The network keeps the ways that are open to
  the traveler, in the directions of the traveler.
- `vehicle_height_meters` and `vehicle_weight_tonnes`: the limits of a car or of a
  truck, as the arguments of `GeoGraph.load_from_osm`. None by default: the build
  reads no limit.
- `load_turn_restrictions`: whether a route follows the turn restrictions of the
  extract. True by default. On the command line the value is JSON, so it is
  `--option load_turn_restrictions=false`.
- `elevation`: whether the network file keeps the elevation gain and loss of each
  edge. False by default. With true, the build reads the elevation tiles of the
  area, and `GeoGraph.build_geograph` loads the metrics `elevation_gain` and
  `elevation_loss` automatically (pass `load_elevation_metrics=False` to skip them).

WHAT THE NETWORK HOLDS

- The network is the one that `GeoGraph.load_from_osm` loads from the same file with
  the same arguments. The docstring of that method describes it: the classes, the
  traveler, the ferries, the turn restrictions and the nodes.
- The pipeline adds what `build_geograph` gives to every network: the download, the
  cache, and the record of the source in the header of the network file.
- The build keeps every point of each way. The network has no port, no airport and no
  rail terminal: `osm_region_multimodal` builds those.

SOURCES AND LIMITS

- The source is the extract of the caller. Its data is © OpenStreetMap contributors,
  under the ODbL 1.0, whatever the server that publishes it. scgraph records this
  credit for any file. A file that is not OpenStreetMap data needs a pipeline of its
  own.
- A server may replace the file at an address: Geofabrik does it for its `-latest`
  files, and BBBike for each city. The cache keeps the network of the first build,
  and `refresh=True` downloads the extract and builds it again.
- The build takes the memory of `GeoGraph.load_from_osm`: its docstring gives the
  figure. A later call loads the network from the cache.
- An address with another ending, a name that is not a class, an unknown traveler, a
  limit that is not a number above 0, or a `load_turn_restrictions` or an
  `elevation` that is not true or false raises a `ValueError` before any download.
"""

from scgraph.geographs.geograph import GeoGraph
from scgraph.sources.osm.reader import resolve_classes
from scgraph.sources.osm.traveler_rules import (
    check_traveler,
    resolve_vehicle_limits,
)
from scgraph.pipelines.steps import step1_osm_sources

PIPELINE_VERSION = 2

# The credit and the licence are those of every OpenStreetMap extract
SOURCE_TABLE = [
    {"name": "extract", **step1_osm_sources.GEOFABRIK, "url": "{url}"}
]
download = step1_osm_sources.download

# The options that a caller may give: keyword parameters of `build`
OPTIONS = (
    "classes",
    "load_turn_restrictions",
    "elevation",
    "traveler",
    "vehicle_height_meters",
    "vehicle_weight_tonnes",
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
    - The limits of the vehicle come back as floats. A limit of a bike or of a
      walker comes back as None, with a warning, because it has no effect.

    Example: `{"url": "https://example.org/monaco.osm.pbf", "classes": ("trunk",
    "primary")}` gives the same dict with `"classes": ["primary", "trunk"]`.

    Args:
        options: The options that the caller gave, with `url` among them.

    Raises:
        TypeError: `classes` is a string: a list of names is expected.
        ValueError: The address has another ending. `classes` holds a name that is
            not a class, or names that `GeoGraph.load_from_osm` does not load
            together, such as roads with railway lines. The traveler is unknown, or
            a limit is not a number above 0. `load_turn_restrictions` or
            `elevation` is not true or false.
    """
    if not options["url"].endswith(_EXTRACT_SUFFIXES):
        raise ValueError(
            f"The address of an extract ends with one of {_EXTRACT_SUFFIXES}: "
            f"got {options['url']}"
        )
    for name in ("load_turn_restrictions", "elevation"):
        if not isinstance(options.get(name, True), bool):
            raise ValueError(f"{name} is true or false: got {options[name]!r}")
    traveler = options.get("traveler", "car")
    check_traveler(traveler)
    height, weight = resolve_vehicle_limits(
        traveler,
        options.get("vehicle_height_meters"),
        options.get("vehicle_weight_tonnes"),
    )
    options = {
        **options,
        "vehicle_height_meters": height,
        "vehicle_weight_tonnes": weight,
    }
    if options.get("classes") is None:
        return options
    class_names, _ = resolve_classes(options["classes"], traveler)
    return {**options, "classes": class_names}


def build(
    files: dict[str, str],
    *,
    classes: list[str] | None = None,
    load_turn_restrictions: bool = True,
    elevation: bool = False,
    traveler: str = "car",
    vehicle_height_meters: float | None = None,
    vehicle_weight_tonnes: float | None = None,
    cache_dir: str | None = None,
) -> GeoGraph:
    """Load the ways of the extract, as `GeoGraph.load_from_osm` does.

    Args:
        files: The path of the downloaded extract, under the name `extract`.
        classes: The names of the classes of the ways to keep, as `resolve_options`
            returns them. None keeps the default classes of the traveler.
        load_turn_restrictions: Whether a route follows the turn restrictions of the
            extract.
        elevation: Whether the file keeps the elevation gain and loss of each edge.
        traveler: Who follows the routes of the network.
        vehicle_height_meters: The height of the vehicle in meters, or None.
        vehicle_weight_tonnes: The weight of the vehicle in tonnes, or None.
        cache_dir: The cache directory, which keeps the elevation tiles.

    Returns:
        The geograph of these ways.
    """
    geograph = GeoGraph.load_from_osm(
        files["extract"],
        classes=classes,
        load_turn_restrictions=load_turn_restrictions,
        traveler=traveler,
        vehicle_height_meters=vehicle_height_meters,
        vehicle_weight_tonnes=vehicle_weight_tonnes,
        # The network file does not keep a reduction, and `build_geograph` reduces
        # when it loads the file.
        reduce_iterations=0,
    )
    if elevation:
        geograph.create_elevation_metrics(cache_dir=cache_dir)
    return geograph
