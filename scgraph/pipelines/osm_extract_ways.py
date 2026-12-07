"""The ways of some classes of one OpenStreetMap extract: roads with their vehicle
ferries, or railway lines. The caller gives the extract and the classes as options.

    GeoGraph.build_geograph(
        "osm_extract_ways",
        options={
            "url": "https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
            "classes": ["primary", "secondary", "residential"],
        },
    )

An **extract** is an OpenStreetMap file of one area. A **way** is a line of a road, of
a railway or of another feature. A vehicle ferry is a ferry that carries cars.

THE OPTIONS

- `url`, required: the address (URL) of the extract. The address ends with
  `.osm.pbf`, `.osm` or `.osm.bz2`. Any server works: Geofabrik
  (https://download.geofabrik.de) publishes an extract for each country and for many
  regions, and BBBike (https://download.bbbike.org/osm/bbbike/) for many cities.
- `classes`: the names of the classes of the ways to keep, as the argument `classes`
  of `GeoGraph.load_from_osm`, in any order. The default, None, keeps the main roads
  and the vehicle ferries.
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
  directions, the ferries, the turn restrictions and the nodes.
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
- An address with another ending, a name that is not a class, or a
  `load_turn_restrictions` or an `elevation` that is not true or false raises a
  `ValueError` before any download.
"""

from scgraph.geograph import GeoGraph
from scgraph.helpers.osm import resolve_classes
from scgraph.pipelines.steps import step1_osm_sources

PIPELINE_VERSION = 1

# The credit and the licence are those of every OpenStreetMap extract
SOURCE_TABLE = [
    {"name": "extract", **step1_osm_sources.GEOFABRIK, "url": "{url}"}
]
download = step1_osm_sources.download

# The options that a caller may give: keyword parameters of `build`
OPTIONS = ("classes", "load_turn_restrictions", "elevation")

_EXTRACT_SUFFIXES = (".osm.pbf", ".osm", ".osm.bz2")


def resolve_options(options: dict) -> dict:
    """Return the options of a caller in one form, after the checks that need no
    download.

    - The address must end with `.osm.pbf`, `.osm` or `.osm.bz2`, because scgraph
      reads the format of the file from this ending.
    - The classes are those of `GeoGraph.load_from_osm`. Their names come back
      sorted, each one once. So the same classes in another order are the same
      options, and the cache keeps one network for them.

    Example: `{"url": "https://example.org/monaco.osm.pbf", "classes": ("trunk",
    "primary")}` gives the same dict with `"classes": ["primary", "trunk"]`.

    Args:
        options: The options that the caller gave, with `url` among them.

    Raises:
        TypeError: `classes` is a string: a list of names is expected.
        ValueError: The address has another ending. `classes` holds a name that is
            not a class, or names that `GeoGraph.load_from_osm` does not load
            together, such as roads with railway lines. `load_turn_restrictions` or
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
    if options.get("classes") is None:
        return options
    class_names, _ = resolve_classes(options["classes"])
    return {**options, "classes": class_names}


def build(
    files: dict[str, str],
    *,
    classes: list[str] | None = None,
    load_turn_restrictions: bool = True,
    elevation: bool = False,
    cache_dir: str | None = None,
) -> GeoGraph:
    """Load the ways of the extract, as `GeoGraph.load_from_osm` does.

    Args:
        files: The path of the downloaded extract, under the name `extract`.
        classes: The names of the classes of the ways to keep, as `resolve_options`
            returns them. None keeps the main roads and the vehicle ferries.
        load_turn_restrictions: Whether a route follows the turn restrictions of the
            extract.
        elevation: Whether the file keeps the elevation gain and loss of each edge.
        cache_dir: The cache directory, which keeps the elevation tiles.

    Returns:
        The geograph of these ways.
    """
    geograph = GeoGraph.load_from_osm(
        files["extract"],
        classes=classes,
        load_turn_restrictions=load_turn_restrictions,
        # The network file does not keep a reduction, and `build_geograph` reduces
        # when it loads the file.
        reduce_iterations=0,
    )
    if elevation:
        geograph.create_elevation_metrics(cache_dir=cache_dir)
    return geograph
