"""
A pipeline builds one network from its online sources.

A pipeline is a module. `GeoGraph.build_geograph` runs it: the runner
(`scgraph.pipelines.network_builder`) downloads the sources, calls `build`, writes the network
file and keeps it in the cache. Each pipeline of this package is also an example to
copy and adapt. The guide `scgraph/pipelines/README.md` of the repository follows a
network from its sources to its use: the build step by step, the derivation, the network
release and the load.

WHAT IS STABLE

scgraph keeps these names working from one release to the next: the names in
`__all__` of this package (`validate_network`, `ValidationResult` and
`derive_network_file`), the command `python -m scgraph.pipelines`, and the
pipeline contract below. The modules of `steps` are internal. A copy of a
pipeline of scgraph that calls them follows one version of scgraph.

WHAT A PIPELINE MODULE HOLDS

- Its docstring. The first paragraph describes the network, and
  `GeoGraph.list_buildable_geographs` shows it. The network file stores the whole
  docstring.
- `SOURCE_TABLE`: a list with one row for each source. A row is a dict, which starts with
  the `name` of the source, as the rows of `sources` in the header of a network file do:
    - `name`: the name of the source, such as `ways`. `build` finds the file of the
      source under this name.
    - `url`: where the source is. The runner replaces `{region}` in it by each region
      of the argument `regions` of `build_geograph`, so a URL with `{region}` gives
      one URL for each region. A pipeline needs regions when one of its URLs holds
      `{region}`, and takes none otherwise: the runner refuses another call. Another
      name between braces, such as `{url}`, is an option that the caller must give
      (see *The options*).
    - `credit`: the credit line that a user cites with results.
    - `license`: an SPDX identifier. Write `LicenseRef-…` when SPDX has no identifier,
      and `NOASSERTION` when the license could not be established.
    - `license_url`: the page that states the license.
    - `version`, optional: a tag or a date, for a source that does not change.
    - `download`, optional: a download function for this source only (see below).
- `PIPELINE_VERSION`: an integer, with one use: the runner builds again a network
  of the cache that another `PIPELINE_VERSION` built, or that it cannot read (with
  `offline`, it warns and loads the file). Raise it when the same
  sources would give another graph, in the release of scgraph that brings the
  change. Do not raise it for a change that leaves the graph the same. Never lower it
  after a release. A network release does not read it: its tag names it.
- `build(files)`: the function that builds the network. `files` gives the path of the
  downloaded file of each source, by the name of the source. `build` also takes the
  options of `OPTIONS`, as keyword arguments (see *The options*). `build` returns
  `(arrays, node_mode_table, class_table, travel_profile_table)`:
    - `arrays` holds the arrays of the network file, as `network_file.write` takes
      them. The nodes are already in the order of the file: by node mode, then along
      a Hilbert curve (`scgraph.network_assembly.assembly.order_nodes` gives this
      order). `metric_length` holds km. `arrays` also holds `node_mode_ids`, the node
      mode id of each node, when the network has several node modes. The runner
      writes the count of the nodes of each node mode in its place.
    - `node_mode_table` lists the node modes (see *The node modes*).
    - `class_table` lists the classes that `edge_class_ids` of `arrays` gives (see
      *The classes*), or is None for a network without classes. The runner writes
      it into the header of the network file.
    - `travel_profile_table` lists the travel profiles that
      `edge_travel_profile_access` of `arrays` names, or is None for a network
      without travel profiles (see *The travel profiles*). The runner writes it into
      the header of the network file.
  `build` may take a keyword `work_dir`. The runner then passes its work folder. A
  long build keeps files there between its steps, and a later build resumes from
  them. `build` may also take a keyword `cache_dir`. The runner then passes the
  cache directory, where `osm_extract_ways` keeps the elevation tiles. `build` may
  also take a keyword `offline`. The runner then passes whether the call is offline,
  which the elevation step reads. `build` may also take a keyword `regions`. The
  runner then passes the regions of the call, sorted, or None for a pipeline without
  regions.
- `VALIDATION`, optional: `{"cases": [...]}`, the cases that the built network must
  pass. A case describes a known route of the real world. The docstring of
  `validate_network` describes the kinds of cases and their rules, and
  `steps/step4_validation_cases` describes the entries of this list. A pipeline
  with regions gives `{"cases": {region: [...]}}`. A build then checks the cases
  of each of its regions.
- `download`, optional: a download function for the sources that have none of their
  own. The default is `scgraph.infrastructure.files.download_file`.
- `OPTIONS`, optional: the names of the options that a caller may give (see *The
  options*).
- `resolve_options(options)`, optional: the function that checks the options of a
  caller before any download, and returns them in one form (see *The options*).

The runner reads no other name. Names such as `NODE_MODE_TABLE`, `MARGIN_DEGREES` or
`MAX_KM_BETWEEN_NODES` are choices of one pipeline.

THE DOWNLOAD FUNCTIONS

A download function is `download(url, filename)`. It writes to `filename` what `build`
reads. This is the source itself, or a small file that says how to read the source in
place (the download function of `step1_osm_sources.PLANET` does this for the planet, which is never stored).

The function may return a dict. The runner adds it to the record of the source: the
entry of the source in the header of the network file.

The runner also puts the `sha256` and the `bytes` of the downloaded file in the
record. There is one exception. A source can have its own `download` in `SOURCE_TABLE`.
When that function returns a dict, the dict must identify the source, and the runner
does not compute `sha256` and `bytes`. The download function of
`step1_osm_sources.PLANET` gives the `bytes` and the `md5` that the server publishes.

A download function whose first parameter is `urls` takes a list of URLs:
`download(urls, filename)`. It writes to `filename` one file for all of them, and
returns one dict for each URL, in the same order. Each dict identifies its file, so
the runner computes nothing. The header of the network file holds one record for
each URL. Only such a function serves a build of several regions: the runner refuses
several regions before any download otherwise. Example: `step1_osm_sources.download`
downloads the OpenStreetMap extract of each region and merges them into one file. Its
dict of each extract holds `sha256`, `bytes` and `version`, the time that the data of
the extract is up to.

THE NODE MODES

The node mode of a node is the kind of place where the node is: on a network (`road`,
`rail`, `sea`) or at a hub (`port`, `airport`, `rail_terminal`). `node_mode_table`,
the second value of `build`, lists the node modes: one dict for each node mode, with its
`name` and the `source` that gives the ids of its nodes. A module that keeps this table in
a constant names it `NODE_MODE_TABLE`, as `osm_region_multimodal` does. A network with one node mode gives `[{"name": None}]`.

A row may also have `edge_source`: the source of the edges of the node mode, when it is
not the source of its node ids. Example: the nodes of the node mode `airport` come from
the source `airports`, and its edges, the flights, from the source `flights`. Its row is
`{"name": "airport", "source": "airports", "edge_source": "flights"}`.
A selection of a part reads `edge_source` (`scgraph.network_assembly.network_selection`):
a part with no airport does not cite the source `flights`.

THE CLASSES

The class of an edge is its category in the source: a motorway, a vehicle ferry, a
main railway line, a sea passage. `scgraph.network_model.edge_classes.CLASS_TABLE` gives the edge mode
of each class, in one row `{"name": ..., "edge_mode": ...}`. The edge mode of a class is the kind of transport of its edges: `road`,
`rail`, `sea` or `air`:

- `road`: `motorway`, `motorway_link`, `trunk`, `trunk_link`, `primary`,
  `primary_link`, `secondary`, `secondary_link`, `ferry`, `shuttle_train`,
  `road_connector`;
- `rail`: `rail_highspeed`, `rail_main`, `rail_branch`, `rail_other`,
  `rail_connector`;
- `sea`: `open_sea` for a lane outside a passage, the passages `babelmandeb`,
  `bering`, `corinth`, `dover`, `gibraltar`, `kiel`, `magellan`, `malacca`, `panama`
  and `suez`, and `sea_connector`;
- `air`: `flight`.

The purpose of a class is one speed for all its edges. So the connectors of a hub have
classes of their own: a sea connector can be 2,500 km long. No class has the name of
an edge mode.

A pipeline records classes when its select functions give them. A select function
returns the direction of a way: 1, -1 or 0. It may return a pair in its place: the
direction and the name of a class, for example `(1, "motorway")`. The read gives each
class the id of its row in the class table of the pipeline
(`scgraph.sources.osm.reader.build_way_pieces`, argument `class_ids`).

The class table of a network is the third value of `build`. A value of
`edge_class_ids` is the id of a row of this table.
The pipelines that read OpenStreetMap build their class table with
`scgraph.network_model.edge_classes.build_class_table`. It lists the classes in
alphabetical order, and gives the edge mode of each class.

A network file holds the class of each edge and one row `{"name", "edge_mode"}` for each
class (`ARCHITECTURE.md`, section 7), and `network_file.read` returns them. A GeoGraph
loaded from the file holds them: `GeoGraph.class_table` and `GeoGraph.get_edges`.

THE TRAVEL PROFILES

`travel_profile_table`, the fourth value of `build`, has one row for each travel
profile: a dict that starts with its `name`. For each edge,
`edge_travel_profile_access` of `arrays` holds one byte, the access of the edge.
`scgraph.network_model.travel_profile_access` defines a travel profile and the access,
and gives the rules. A GeoGraph loaded from the file holds them:
`GeoGraph.travel_profile_table`, `GeoGraph.get_edges` and
`GeoGraph.select(travel_profiles=...)`.

HOW TO RUN A PIPELINE

    GeoGraph.build_geograph("osm_region_multimodal", regions=["europe/denmark"])
    python -m scgraph.pipelines osm_region_multimodal --region europe/denmark --validate

The first line builds the network, or loads it from the cache. The command builds the
network without loading it, and prints the path of its file. With `--validate`, the
network enters the cache only if it passes its cases.

THE STEPS OF A BUILD

A build runs steps, such as "read and cut the ways" or "contract the chains". Each
step logs one line at DEBUG, with its counts and its duration (`step_logs.log_step`).
The functions of steps 2 and 4 are in `scgraph.pipelines.steps`, with the downloads of
step 1. `GeoGraph.load_from_osm` calls the other functions too, so they are in
`scgraph.sources.osm.reader` and in `scgraph.network_assembly.assembly`:

1. Read the sources. `scgraph.sources.osm.reader.build_way_pieces` reads the ways of an
   OpenStreetMap file that the select functions keep. It takes the select functions of
   each network, such as the road network. One read of the file serves every network.
   Each network gets its own junctions and its own pieces, so a road never joins a
   railway. The function cuts each way at the junctions of its network, and where a
   piece reaches `max_km_between_nodes`. It simplifies the shape of each piece to within
   50 m. It attaches the ferries to road nodes (`build_ferry_edges`).
2. Join the networks. `step2_hub_connectors.join_networks_at_hubs` joins the road, rail
   and sea networks at hubs: ports, airports and rail terminals.
   `step2_land_mask.LandMask` tells land from water for the connectors of a hub.
   Before the join, `step2_sea_lane_corrections` corrects the sea lanes that go
   straight across an island or a peninsula: it leads them around the land.
3. Assemble the graph. `scgraph.network_assembly.assembly.build_graph_from_pieces` stores the
   pieces as a graph. `scgraph.sources.osm.reader.read_turn_restrictions` reads the turn
   restrictions of the file, and `scgraph.sources.osm.reader.list_forbidden_turns` gives them as forbidden turns
   of the road graph. `forbid_turns` adds the nodes that make the graph follow them
   (`scgraph/network_model/turn_restrictions.py`). It runs before the join of step 2. A forbidden
   turn can leave a junction without a way out, and the join then sees it: it joins the hub to
   another junction.
   `assemble_network` keeps the strongly connected components, contracts the chains
   of nodes and puts the nodes in the order of the file. No chain is contracted
   across two node modes or two classes, or through a junction with several nodes.
4. Validate the network. `step4_validation_cases.validate_network` checks the geograph
   of the built file against the cases of `VALIDATION`.

From `build_graph_from_pieces` on, a graph is a dict of the
arrays of the network file. `GeoGraph.load_from_osm` runs steps 1 and 3 on one node
mode, without the contraction of the chains, and keeps the arrays in memory. So a
network of `load_from_osm` and a network of a pipeline follow the turn restrictions
by the same code.

WHAT THE NETWORK FILE RECORDS

The runner writes the metadata of the build into the header of the network file
(`build_metadata`). `GeoGraph.get_scgraph_info` reads it back:

- `pipeline`: its `name`, its `regions` (a sorted list, or None for a pipeline
  without regions) and its `version`, and the `options` of the build when it has
  some;
- `sources`: the record of each source, with `name`, `url`, `credit`, `license`,
  `license_url`, `sha256` and `bytes` (or what the own `download` of the source
  returns), and `version` if the data has one;
- `software`: the version of `scgraph`, its `backend` (`cpp` or `python`) and the
  `platform`, with its C library or its macOS version;
- `description`: the docstring of the pipeline. `python -OO` drops docstrings, so it
  gives another file.

The header holds no clock time. The time of the download is in `cache.json`, in the
cache.

`scgraph.pipelines.derived_networks` derives a network file from another network file, with no
download. The derived file holds the nodes of some node modes of its parent file, and
its land networks inside a bbox. Its header has no `description`. It also records
`selection`: the `parent_content_sha256` and the `parent_file_name` of the parent
file, and the arguments of the selection.

Two builds give the same file, byte for byte, when they have the same pipeline, the
same options, the same sources, the same version of scgraph, the same backend, and
the same platform with the same C library or macOS version. A test checks this. The
C++ build and the pure-Python build give the same nodes, the same edges and the same
lengths. Two things may differ: the order of the edges of a node, and the choice
between two routes of the same length. A test checks this with `eurostat_sea_lanes` and
`osm_region_multimodal`, on small inputs. Between two platforms, a few lengths or
shape points may differ in the last bit, because the math libraries differ.

A PIPELINE OF YOUR OWN

This pipeline builds the cycleways of an OpenStreetMap extract, both ways:

```py
from scgraph.network_assembly import assembly
from scgraph.network_assembly.polylines import MAX_KM_BETWEEN_NODES
from scgraph.sources.osm.reader import build_way_pieces
from scgraph.pipelines.steps import step1_osm_sources

PIPELINE_VERSION = 1
SOURCE_TABLE = [{"name": "ways", **step1_osm_sources.GEOFABRIK}]
download = step1_osm_sources.download  # checks osmium before downloading the extract

def way_filter(tags):
    return 0 if tags.get("highway") == "cycleway" else None

def build(files):
    pieces = build_way_pieces(
        files["ways"], {"ways": way_filter}, ("highway",), MAX_KM_BETWEEN_NODES
    )
    graph = assembly.build_graph_from_pieces(pieces["ways"])
    arrays = assembly.assemble_network(
        graph,
        max_km_between_nodes=MAX_KM_BETWEEN_NODES,
        min_node_count_of_component=None,  # the largest component only
    )
    return arrays, [{"name": None}], None, None
```

The build reads the ways, stores them as a graph, keeps the largest strongly
connected component, contracts the chains and orders the nodes. Its network has one
node mode and no class.

Save it as `cycleways.py`. Then `import cycleways` and
`GeoGraph.build_geograph(pipeline=cycleways, regions=["europe/luxembourg"])` build
the network.
The cache keeps it under the last part of the name of the module, in
`networks/cycleways/europe/luxembourg/`. To adapt a pipeline of scgraph, copy its
module under another name: scgraph refuses a module that has the name of one of its
pipelines. Two modules with the same last name share one cache entry.

THE OPTIONS

An option is a choice of the caller that changes the network, such as the classes of
the ways to keep. The caller gives the options to `build_geograph` as
`pipeline_options={name: value}`. A pipeline declares its options in two places:

- a name between braces in a source URL, other than `{region}`. The caller must
  give this option, as a string. Example: the source URL `{url}` of
  `osm_extract_ways`;
- `OPTIONS`, optional: the names of the options that the caller may give. Each name
  is a keyword parameter of `build` with a default, which is the default of the
  option. The default is a JSON value: a list, not a tuple. Example:
  `OPTIONS = ("classes", "add_elevations")`.

`build_geograph` refuses a name that the pipeline does not declare, before any
download. A pipeline checks the values in one of two places:

- `resolve_options(options)`, when the module defines it. The runner calls it before
  any download, with the options that the caller gave. An option that the caller did
  not give is absent from the dict. The function raises a `ValueError` for a wrong
  value. It returns a dict with the same names, in the form that `build` and the
  cache use.
  Example: the function of `osm_extract_ways` refuses a misspelt class, and returns
  the names of the classes sorted. So the same classes in another order are the
  same options;
- `build`, as any function checks its arguments. This check comes after the
  download.

The cache keeps one network for each set of options, in a folder of its own
(`scgraph.network_distribution.cache_directory.get_build_folder`). An option with its default value counts
as an option that is not given. The header of the network file records the options.
`GeoGraph.list_buildable_geographs` gives the options of each network, and
`GeoGraph.list_geograph_cache` gives the options of each build in the cache.

A value is a JSON value: a string, a number, a boolean, None, a list or a dict. A
tuple counts as a list. Two lists with the same values in another order are two sets
of options, unless `resolve_options` gives them one order.

HOW TO ADD A NETWORK TO SCGRAPH

1. Add the module to this package, with the names above.
2. Add its name to `BUILDABLE_NETWORKS` of this module and to the
   `Literal` of `GeoGraph.build_geograph`, in alphabetical order. A test checks that the
   two lists are the same.
3. Add its row to the table of *Building Networks from Their Sources*, in
   `guides/networks.md`.
4. Add its cases to `steps/step4_validation_cases/cases/` and list them in `VALIDATION`.
   A network whose sources are an option of the caller has no cases.
5. Build and validate the network with the command above.

The four pipeline modules and the runner are imported only when a call needs
them: `build_geograph`, `list_buildable_geographs`, `clear_geograph_cache`, and
`load_geograph` for a network of a network release.
"""

import importlib.metadata
import inspect
import platform
import sysconfig

from scgraph.search.graph_backend import has_cpp

# The names of the networks that scgraph builds: one module of this package for each.
BUILDABLE_NETWORKS = (
    "eurostat_sea_lanes",
    "osm_extract_ways",
    "osm_region_multimodal",
    "osm_world_multimodal",
)

from scgraph.pipelines.derived_networks import (  # noqa: E402 (after BUILDABLE_NETWORKS)
    derive_network_file as derive_network_file,
)
from scgraph.pipelines.steps.step4_validation_cases.validation import (  # noqa: E402 (after BUILDABLE_NETWORKS)
    ValidationResult as ValidationResult,
    validate_network as validate_network,
)

__all__ = ["ValidationResult", "derive_network_file", "validate_network"]


def build_metadata(
    name: str,
    regions: list[str] | None,
    version: int,
    sources: list[dict],
    description: str | None = None,
    options: dict | None = None,
) -> dict:
    """Return the metadata of a build, which the runner writes into the header of the
    network file. The docstring of this module lists its fields.

    Args:
        name: The name of the pipeline.
        regions: The regions of the build, sorted, or None for a pipeline without
            regions.
        version: The `PIPELINE_VERSION` of the pipeline.
        sources: The record of each downloaded source.
        description: The docstring of the pipeline.
        options: The options of the build, or None for a build without options.

    Returns:
        A dict with `pipeline`, `sources` and `software`, and with `description` when
        one is given. `pipeline` holds `options` when the build has some.
    """
    try:
        scgraph_version = importlib.metadata.version("scgraph")
    except (
        importlib.metadata.PackageNotFoundError
    ):  # run from a source tree that is not installed
        scgraph_version = "unknown"
    libc = " ".join(platform.libc_ver()).strip()
    macos = platform.mac_ver()[0]
    system = f"macOS {macos}" if macos else libc
    return {
        "pipeline": {
            "name": name,
            "regions": regions,
            "version": version,
            **({"options": options} if options else {}),
        },
        "sources": sources,
        "software": {
            "scgraph": scgraph_version,
            # The record names the build that ran: it chooses no kernel.
            "backend": "cpp" if has_cpp() else "python",
            "platform": f"{sysconfig.get_platform()} {system}".strip(),
        },
        **(
            {"description": inspect.cleandoc(description)}
            if description
            else {}
        ),
    }
