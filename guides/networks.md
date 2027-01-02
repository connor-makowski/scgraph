# Networks: Load, Build and Save

This guide shows three ways to get a network: load one that scgraph publishes, build one from open data, or load your own data. It also shows how to select a part of a network, join several networks, and save a network to load it again.

- A **released network** is a network that the maintainers of scgraph build and publish, such as `europe`.
- A **geograph** is a `GeoGraph` object: a network in memory.
- A **region** is a part of the world, such as a country, that has its own OpenStreetMap file.

| You have | Call | Section |
|---|---|---|
| The name of a released network | `GeoGraph.load_geograph(name)` | [Released Networks](#released-networks) |
| The name of a released network, and you need one area of it | `GeoGraph.load_geograph(name, bbox=...)` | [Selecting a Part of a Network](#selecting-a-part-of-a-network) |
| One region or several, and you need their current data | `GeoGraph.build_geograph(name, regions=[...])` | [Building Networks from Their Sources](#building-networks-from-their-sources) |
| A network that is too large, and you need a part of it | `geograph.select(bbox=..., node_modes=...)` | [Selecting a Part of a Network](#selecting-a-part-of-a-network) |
| Several geographs, such as the streets of two cities and the sea lanes between them | `GeoGraph.join(geographs)` | [Joining Networks](#joining-networks) |
| An OSMnx graph | `GeoGraph.load_from_osmnx_graph(graph)` | [Loading from OSMnx](#loading-from-osmnx) |
| The streets of a city, or other ways of an OpenStreetMap extract, built once and kept in the cache | `GeoGraph.build_geograph("osm_extract_ways", pipeline_options=...)` | [Building Networks from Their Sources](#building-networks-from-their-sources) |
| An OpenStreetMap file on your disk | `GeoGraph.load_from_osm(file)` | [Loading an OpenStreetMap File](#loading-an-openstreetmap-file) |
| Lines in a GeoJSON file, or a file that scgraph saved | `load_from_geojson`, `load_from_scgraph`, `load_from_graphjson` | [Saving and Loading Files](#saving-and-loading-files) |

The [API documentation](https://connor-makowski.github.io/scgraph/scgraph.html) gives every parameter of these calls.

## Released Networks

The maintainers of scgraph build networks of the whole world from OpenStreetMap and other open sources. A **released network** is one of these networks, such as `europe`. A **network release** is the set of released networks that the maintainers publish together on GitHub under one tag, for example `networks-2026.11.20`. `load_geograph` loads a released network by its name.

| Name | What it holds |
|---|---|
| `world_multimodal` | The main and secondary roads, the railways, the sea lanes and the regular flights of the world. Ports, airports and rail terminals join them |
| `world_streets` | `world_multimodal` with every street that a car, a truck or a bike may take. Load an area of it, or the zones of each route: the whole network is too large to load |
| `world_sea` | The sea lanes and the ports of the world |
| `world_rail` | The railways and the rail terminals of the world |
| `europe` | Latitudes 34 to 72, longitudes -32 to 45 |
| `north_america` | Latitudes 7 to 84, longitudes 172 east to -50, across longitude 180 |
| `south_america` | Latitudes -57 to 13, longitudes -82 to -34 |
| `africa` | Latitudes -35 to 38, longitudes -26 to 58 |
| `west_south_asia` | Latitudes -1 to 45, longitudes 25 to 98 |
| `east_southeast_asia` | Latitudes -11 to 55, longitudes 92 to 150 |
| `north_asia` | Latitudes 40 to 78, longitudes 45 east to -169, across longitude 180 |
| `oceania` | Latitudes -50 to 0, longitudes 110 east to -134, across longitude 180 |

**The streets.** `world_streets` is too large to load whole. `load_geograph("world_streets", bbox=...)` loads an area, and `load_geograph("world_streets", load_zones_when_needed=True)` loads only the pieces of the network that each route needs ([Selecting a Part of a Network](#selecting-a-part-of-a-network)). The network leaves out the tracks through fields, and the service ways, such as a private drive or a lane of a car park. It keeps the service ways that lead to a ferry, with the class `service`. A bike takes a path only when a tag such as `bicycle=yes` opens it. The network releases up to `networks-2026.12.22` do not have `world_streets`.

The pipeline `osm_world_multimodal` builds `world_multimodal`, with the main and secondary roads for three travel profiles: `car`, `truck` and `bike` ([*The Travel Profiles*](#the-travel-profiles) below). The same section gives the limits of these networks for a bike and for a truck, and the hubs with a known fault. `world_sea` and `world_rail` hold no road, so they have no travel profile.

Each of the eight networks from `europe` to `oceania` is a part of `world_multimodal`. It holds the roads, the railways and the rail terminals inside the latitudes and longitudes of its row. It also holds every sea lane, port and airport of the world, so a route can leave this area by sea or by air. Use a sea route for its distance, and not to navigate: scgraph does not know the depth of the water.

Distances are in kilometers. `GeoGraph.list_geographs()` lists every network that `load_geograph` takes. For a released network, it gives the numbers of nodes and of edges. It also gives the sizes of the downloads and the date of the newest source data. For `world_streets`, the size is the one of all its zones, and a load downloads a few of them. The [releases page](https://github.com/connor-makowski/scgraph/releases) of the repository shows the files of each network release.

```py
from scgraph import GeoGraph

europe = GeoGraph.load_geograph("europe")

paris = {"latitude": 48.8566, "longitude": 2.3522}
berlin = {"latitude": 52.52, "longitude": 13.405}
route = europe.get_route(origin=paris, destination=berlin)
route["length"]  # the km of the shortest route

roads = europe.select(node_modes=["road"])
roads.get_route(origin=paris, destination=berlin)["length"]  # the km by road
```

The **node mode** of a node is the kind of place where the node is: `road`, `rail`, `sea`, `port`, `airport` or `rail_terminal`.

- A **hub** is a port, an airport or a rail terminal. A route goes from a road to a sea lane only at a port.
- A **metric** gives each edge a weight, such as its hours. Without a metric, the shortest route between distant places often takes a flight.
- A query point is the origin or the destination of a query. A query point **snaps** to a node of the network: the route starts or ends at this node. By default, each query point snaps to its closest road node.
- The **shape** of an edge is the list of points that draw the edge on a map. Without the shapes, the `coordinate_path` of a route is straight from node to node.
- A released network has the **elevations** of its nodes and of its edges: `europe.has_elevations` is True. [Routes on Slopes](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md#routes-on-slopes) shows how a metric reads them.

| You want | Write |
|---|---|
| The roads only | `europe.select(node_modes=["road"])` |
| The roads and the sea lanes, with the ports that join them | `europe.select(node_modes=["road", "sea", "port"])` |
| The fastest or the cheapest route | A metric: see [Routes by Time, Cost and CO2](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md) |
| A route that starts or ends off the roads | `snap_to_node_modes`: see [Where a Query Point Snaps](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#where-a-query-point-snaps) |
| A smaller download, with the same lengths | `GeoGraph.load_geograph("europe", load_shapes=False)` |

| Case | What `load_geograph` does |
|---|---|
| First load | Downloads the file, decompresses it and checks its content |
| Later load | Reads the file from the cache, without a network request |
| The download is damaged | Raises `ValueError` and keeps no file |
| The server refuses the download | Raises `ConnectionError` |
| The network release does not have the network | Raises `FileNotFoundError` |
| `offline=True`, and the cache does not have the file | Raises `FileNotFoundError` |

After a failed download, you can make the call again. The cache keeps no damaged file.

### Loading the Same Network Again

Each version of scgraph loads one network release, so the same version loads the same network on every machine. A later version of scgraph may load a newer network release. To load exactly the same network with a later version, record the tag of the network release and the `content_sha256` of the file. The `content_sha256` is the SHA-256 digest of the file after its first 40 bytes, a fingerprint of its content.

```py
from scgraph.network_distribution import network_release

tag = network_release.TAG  # the tag of the network release that this scgraph loads
info = GeoGraph.get_scgraph_info(europe.scgraph_file)
digest = info["content_sha256"]
info["attribution"]  # the credit line to cite with your results
info["data_up_to"]   # the time of the newest source data

# Later, on any machine, with the two recorded values: this call loads the same file, or raises a ValueError
europe = GeoGraph.load_geograph("europe", network_release=tag, content_sha256=digest)
```

**Licenses of the data.** The code of scgraph is under the MIT license. The data of a released network keeps the licenses of its sources. The roads and the railways come from OpenStreetMap (ODbL 1.0), and the sea lanes from Eurostat SeaRoute (EUPL 1.2). The table `scgraph/pipelines/steps/sea_lane_corrections.csv` of the package also comes from Eurostat SeaRoute, under the EUPL 1.2 (`sea_lane_corrections_license.txt`, beside it). The flights table is under CC BY 4.0.

A result that uses a released network cites the credit line of the file, `info["attribution"]` above. The header of the file lists each source with its license (`info["sources"]`). An area and a network whose zones load when needed have no file: cite the `credit` and the `license` of each source of `europe.metadata["sources"]`.

A **pipeline** is a Python module that builds one network from its sources. The guide [Network Pipelines](https://github.com/connor-makowski/scgraph/blob/main/scgraph/pipelines/README.md) explains how these networks are built, checked and published.

## The Cache

`load_geograph` and `build_geograph` keep their files in a local cache.

```py
# Never download: use only the cache (FileNotFoundError if the network is not there)
world_sea = GeoGraph.load_geograph("world_sea", offline=True)

# Every network that load_geograph takes, and whether the cache holds it (no network request)
GeoGraph.list_geographs()
# [..., {"name": "europe", "cached": True, "kind": "released", "description": "...", "nodes": ..., ...},
#  {"name": "marnet", "cached": False, "kind": "built-in", "description": "...", "superseded_by": "world_sea"}, ...]

# What the cache holds: one dict per file or folder, with its kind, name, regions, file and bytes
GeoGraph.list_geograph_cache()
```

- **The place.** The cache is in the cache directory of the platform, for example `~/.cache/scgraph/` on Linux.
  - `cache_dir="/path/to/cache"` gives another directory to one call.
  - The environment variable `SCGRAPH_CACHE_DIR` gives another directory to every call. A call with `cache_dir` uses the directory of its argument.
- **Offline.** `SCGRAPH_OFFLINE=1` makes `offline=True` the default of `load_geograph`, `build_geograph` and `add_elevations`. The default stays `False` when `SCGRAPH_OFFLINE` is `0`, is empty, or is not set. Another value, such as `true`, raises a `ValueError`. A call with `offline` uses the value of its argument.
- **Clearing.** The cache keeps the files of each network release until `GeoGraph.clear_geograph_cache()` removes them. `add_elevations` also stores **elevation tiles** in the cache. An elevation tile is a file that gives the elevation of the ground in a square of 1 x 1 degree. `clear_geograph_cache()` keeps the elevation tiles and the other files of the directory. scgraph puts a file `CACHEDIR.TAG` in the folders `networks/` and `releases/` when it creates them. In a folder without this tag, the method removes nothing, and a logging warning names the folder. Do not call the method during a build. With `name`, it removes one network only. With `name` and `regions`, it removes the built network of these regions only.
- **Windows.** The files of a network that is still loaded in the process cannot be deleted. `clear_geograph_cache` does not delete them, and a logging warning names them. A later clear removes them.

## Building Networks from Their Sources

`build_geograph` builds a network on your machine from its online sources, with current data.

A source can be large, such as an OpenStreetMap **extract**: the OpenStreetMap file of one area, for example a country. A warning is logged before a large download.

```py
import logging

logging.basicConfig(level=logging.INFO)  # optional: show the downloads and the credit to cite

# Roads and railways of Denmark, joined to the sea lanes of the world and to flights
# (needs: pip install scgraph[osm])
denmark = GeoGraph.build_geograph("osm_region_multimodal", regions=["europe/denmark"])

# The streets of Monaco for a bike, from the extract at the address that you give. Each street has its class
monaco_streets = GeoGraph.build_geograph(
    "osm_extract_ways",
    pipeline_options={
        "url": "https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
        "travel_profiles": ["bike"],
    },
)

# What can be built, with which options, and who to credit
GeoGraph.list_buildable_geographs()
# [{"name": "eurostat_sea_lanes", "description": "...", "credit": "...", "license": "EUPL-1.2",
#   "needs_regions": False, "required_options": [], "option_defaults": {}}, ...]
```

Each pipeline of scgraph is a module of `scgraph.pipelines`. Its docstring describes the network, its options, its rules and its limits. The **class** of an edge is its category in the source, such as `motorway`, `ferry`, `rail_main`, `suez` or `flight`.

| Pipeline | Network | Source |
|---|---|---|
| `eurostat_sea_lanes` | Sea lanes at 5 km resolution, lanes cut at the antimeridian joined, lanes that crossed an island or a peninsula led around it, Arctic passages removed (the older `marnet` has them) | Eurostat SeaRoute, GeoPackage at a fixed commit of its repository |
| `osm_extract_ways` | The ways of some classes of one extract: roads with their ferries, or railway lines. Each edge has its class and every point of its way, and each edge keeps the travel profiles that may take it, with their turn restrictions. It is the network that `load_from_osm` loads from the same file with the same arguments | The OpenStreetMap extract at the address that you give, for example of [Geofabrik](https://download.geofabrik.de) or of [BBBike](https://download.bbbike.org/osm/bbbike/) |
| `osm_region_multimodal` | Main and secondary roads, railways, sea lanes and regular flights of one region or of several regions, joined at ports, airports and rail terminals; each node has its node mode, and each edge has its class | OpenStreetMap extracts from [Geofabrik](https://download.geofabrik.de), Eurostat SeaRoute, Natural Earth; hubs and flights from the hub tables of the scgraph repository, which a build downloads (NGA World Port Index, OurAirports, flights of 2021 from OpenSky, BTS T-100 and Eurostat, Wikidata) |
| `osm_world_multimodal` | `osm_region_multimodal` for the world, with the elevations (needs the C++ extension). This pipeline builds the released network `world_multimodal` | The sources of `osm_region_multimodal`, with the OpenStreetMap planet in place of the extracts, and the [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/) for the elevations. The planet is read by byte ranges and never stored |
| `osm_world_streets` | `osm_world_multimodal` with the streets for a car, a truck and a bike. The whole network does not fit in the memory of one machine, so several commands build it, and `build_geograph` does not take this name. The docstring of the module gives the commands. Load the released network `world_streets` with `load_zones_when_needed=True` or with `bbox` ([Released Networks](#released-networks)) | The sources of `osm_world_multimodal` |

**The regions.** A region of `osm_region_multimodal` is the path of a [Geofabrik extract](https://download.geofabrik.de) in its download URL: `europe/luxembourg`, `europe/france/bretagne`, `north-america/us/texas`. Geofabrik lists [all its extracts](https://download.geofabrik.de/index-v1-nogeom.json) in a JSON file. A region that Geofabrik does not have raises a `ValueError` when scgraph requests its extract.

Several regions give one network. The build downloads the extract of each region and merges them into one file, so a road that crosses the border of two regions stays joined. The same regions in another order give the same network.

```py
# The roads from Paris to the port of Le Havre: two regions of France, in one network
paris_to_le_havre = GeoGraph.build_geograph(
    "osm_region_multimodal",
    regions=["europe/france/haute-normandie", "europe/france/ile-de-france"],
)
```

**The options.** An **option** is a choice of the caller that changes the network. `pipeline_options={name: value}` gives the options of a build. The OpenStreetMap pipelines take the arguments of `load_from_osm` that apply to them, with the same names and the same meanings:

| Option | `osm_extract_ways` | `osm_region_multimodal` | `osm_world_multimodal` |
|---|---|---|---|
| `url`, the address of the extract | Needed | No | No |
| `travel_profiles`, `travel_profile_rules` | Yes. The default of `load_from_osm`: `car` | Yes, for the roads and the ferries. The default: `car`, `truck` and `bike` | As `osm_region_multimodal` |
| `classes` | Yes. Default: `ALL_ROADS + BIKE_AND_FOOT_WAYS + FERRIES` (every road, street, cycleway, footway and ferry) | Yes, classes of roads and of ferries. Default: `MAIN_ROADS + FERRIES` (`motorway` to `secondary`, their links, and ferries) | As `osm_region_multimodal` |
| `max_km_between_nodes`, `min_node_count_of_component` | Yes | Yes | Yes, with defaults of its own |
| `load_shapes` | Yes | No | No |
| `load_speed_limits` | Yes | Yes. An edge holds one speed limit, so the build then adds a node where the limit of a road changes. The network has more nodes and more edges. A point of a query can then have another nearest node, so the length of a route can change | No: the network always has the speed limits |
| `add_elevations` | Yes | Yes | No: the network always has the elevations |

`eurostat_sea_lanes` has no option. `list_buildable_geographs()` gives the options of each network with their defaults, and `list_geograph_cache()` gives the builds that the cache holds with their options. With `add_elevations: True`, the build reads the elevation tiles once, and the network file in the cache keeps the elevations ([Routes on Slopes](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md#routes-on-slopes)).

- The cache keeps one network for each set of options, so two lists of classes give two networks. The same classes in another order are the same options. An option with its default value counts as an option that is not given.
- The address of any server works. It must end with `.osm.pbf`, `.osm` or `.osm.bz2`.
- A wrong option raises an error before any download. These options are wrong:
  - an option that the network does not have
  - an address that does not end with `.osm.pbf`, `.osm` or `.osm.bz2`
  - a name that is not a class
  - roads together with railway lines
  - an unknown travel profile
  - a flag that is not true or false

**The command line.** `python -m scgraph.pipelines NAME [--region R ...] [--option NAME=VALUE ...] [--cache-dir D] [--validate]` builds a network without loading it, and prints the path of its file. Each region and each option takes its own flag: `--region europe/denmark --region europe/germany`. The command reads a value as JSON, or as a string when it is not JSON: `--option 'classes=["primary", "secondary"]'` gives a list. `--help` lists the other flags.

A build keeps its downloaded sources in a **work folder** of the cache. The file `scgraph_work.json` of this folder records the pipeline, its version, the regions, the options and the version of scgraph. A later build compares these values with its own. When they differ, the files of the folder may come from another build. A build that finds this empties its own folder. It refuses a `work_dir` that you give, unless you pass `rebuild=True`. It always refuses a `work_dir` that holds files but no `scgraph_work.json`, because these files are yours. It also refuses a `work_dir` that holds the cache directory. `rebuild=True` deletes every file of a `work_dir` that an earlier build left. The docstring of `build_geograph` describes this check.

One build of a network runs at a time, and one build uses a `work_dir` at a time. A second call for the same network, or with the same `work_dir`, raises a `RuntimeError`. Call again after the end of the first: the cache then holds the network.

| Case | What `build_geograph` does |
|---|---|
| First call | Downloads the sources, builds the network, and keeps the file in the cache |
| Later call | Loads the file from the cache, without network access |
| An upgrade of scgraph changed the pipeline or the file format | Builds the network again |
| The file is missing or damaged | Builds the network again |
| `rebuild=True` | Empties the work folder, downloads the sources and builds the network again |
| A build fails | Keeps the work folder. The next build uses its sources |
| `offline=True`, and the cache does not have the network | Raises `FileNotFoundError` |
| `offline=True`, and another version of the pipeline built the file | Loads the file, with a warning |
| `offline=True`, and the file has another file format | Raises `ValueError` |

A new build removes the old file. [ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#6-caches-and-invalidation) describes the folders of the cache.

Two versions of scgraph can use one cache. If their pipelines differ, each version builds again the networks of the other. Give each version its own `SCGRAPH_CACHE_DIR`, or pass `offline=True` in the older one.

**What a built network holds.**

- Its sources are newer than the sources of a released network. So its nodes and its results differ.
- A multimodal network has node modes and hubs. Each edge has a class, and `geograph.classes` lists the names of the classes.
- `osm_region_multimodal` adds nodes along a long road or railway, so the origin of a query finds a node close to it. `build_geograph` reduces the network that it loads. A reduction hides the nodes that a search can skip. The guide [Routing on a Network](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#graph-reduction) defines it.
- `osm_region_multimodal` and `osm_world_multimodal` simplify the shape of each road, ferry or railway edge. The length of the edge is the length of its full shape. `osm_extract_ways` keeps every point.
- `select` gives a part of a built network, as of a released network.
- `validate_network` (`from scgraph.pipelines import validate_network`) checks a network against built-in cases or cases of your own. Example: can a truck leave each port, airport and rail terminal by road, and come back? `validate_network(geograph, [{"id": "hubs", "kind": "every_hub", "travel_profile": "truck"}])` checks it. Its docstring gives the exact rule.

**A pipeline of your own.** `build_geograph(pipeline=my_module)` builds the network of your own pipeline module, for example an adapted copy of a pipeline of scgraph. The cache keeps it in `networks/<last part of the module name>/`. A module with the name of a pipeline of scgraph raises a `ValueError`.

The docstring of `scgraph.pipelines` states what a pipeline holds. The guide [Network Pipelines](https://github.com/connor-makowski/scgraph/blob/main/scgraph/pipelines/README.md#part-1-building-a-network) describes each step of one build.

## Selecting a Part of a Network

`select` returns a new geograph of a part of a geograph. The geograph that it is called on does not change. Each route of the part is a route of the whole network, with the same length.

```py
# The roads, the railways and the rail terminals of the Iberian Peninsula,
# with every sea lane, port and airport of the world
iberia = GeoGraph.load_geograph("europe").select(
    bbox=(36.0, -9.5, 43.8, 3.3),
    node_modes_cut_by_bbox=["road", "rail", "rail_terminal"],
)
```

The arguments of `select` combine with AND. The part keeps a node or an edge only when every argument that you give keeps it.

| Argument | What the part keeps |
|---|---|
| `node_modes` | The nodes of these node modes only |
| `classes` | The edges of these classes, and the paths that join the hubs and the ferries to them (below) |
| `bbox` | The nodes inside the bounding box `(south, west, north, east)`, in degrees, for the node modes of `node_modes_cut_by_bbox`. A west larger than the east crosses longitude 180: `(-20, 177, -16, -178)` is Fiji |
| `node_modes_cut_by_bbox` | The node modes whose nodes outside the bbox are dropped. The nodes of the other node modes all stay, so a route can leave the bbox by sea or by air. Without this argument, the bbox drops the nodes of every node mode that are outside it |
| `min_node_count_of_component` | The strongly connected components of at least this number of nodes. A bbox leaves small pieces of roads at its border, and the default drops them. The roads of an island are a separate component, and the default keeps them |
| `travel_profiles` | The edges that one of these travel profiles may take ([*The Travel Profiles*](#the-travel-profiles) below) |

The part keeps the metrics, the classes, the elevations and the shapes of its edges. Two kinds of metrics depend on the travel profiles. The hours of a truck are a [metric for one travel profile](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#a-metric-for-one-travel-profile): a part with the travel profile `car` only leaves them out. A part without roads, such as the sea lanes, has no travel profiles. So it leaves out a [metric by travel profile](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#a-metric-by-travel-profile), which has one weight for each of them, and it keeps the other metrics. The part also keeps the records of the sources that its node modes use. A part without an airport does not cite the source `flights`. Its `metadata` records the arguments of the call under `selection`. The code above does not store the geograph of `europe` in a variable, so only the part stays in memory.

There are three ways to load a released network:

| You need | Call |
|---|---|
| Many routes, anywhere in the network | `GeoGraph.load_geograph("europe")` |
| The routes of one area, such as a city or a country | `GeoGraph.load_geograph("europe", bbox=...)` |
| A few routes, anywhere in the network | `GeoGraph.load_geograph("europe", load_zones_when_needed=True)` |

The first and the last call give the same routes. With `bbox`, a route stays inside the area. So it can be longer, and scgraph gives no warning.

**An area of a released network.** You need the roads around Paris, and not the whole of Europe. Give the box of this area to `load_geograph`. The result is the same geograph as `load_geograph("europe").select(bbox=...)`, but the memory never holds a graph of the whole network:

```py
# The roads, the railways and the hubs around Paris
paris_area = GeoGraph.load_geograph("europe", bbox=(48.6, 1.9, 49.1, 2.8))
```

- You do not download the whole of Europe. scgraph cuts a released network into small pieces, the **zones**. A zone holds some thousands of nodes that are near each other, with their roads. The call downloads only the zones that touch your box:

| Case | What the call downloads |
|---|---|
| The cache holds the whole network file, for the same `load_shapes` | Nothing |
| The network release has a zones file, such as `europe.zones` | The zones of your area that the cache does not hold |
| The network release has no zones file | The whole network file. The cache keeps it for a later call |

- The network releases up to `networks-2026.12.22` have no zones file.
- For a small area of a large network, the call takes less time and less memory than a load and a `select`. For an area that holds most of the network, the difference is small.
- A route stays inside the box. In the whole network, the best road may leave the box for a few kilometers, so the route can be shorter.
- Add a margin of 20 km to your area. Without it, a port or an airport near the border of the box can lose its road, when this road is outside the box. This margin is 0.18 degrees of latitude. In longitude, it is 0.27 degrees at latitude 48, such as in Paris.
- `node_modes_cut_by_bbox` has the same meaning as in `select`.
- To keep one travel profile, call `select` on the result: `paris_area.select(travel_profiles=["car"])`.
- To keep some classes of roads, load the whole network, and give `bbox` and `classes` in one call of `select`. The reason is the ports: `select(classes=...)` keeps a path from each port to the kept roads. But a load with `bbox` has already dropped some small pieces of roads at the border of the box, and the path can need one of them.
- For several areas that hold most of a network together, load the network once, then call `select` for each area.

**A few routes anywhere in a released network.** You need the route of a truck from Lyon to Berlin. The whole network of Europe is a large download for one route, and you do not know which area the route crosses. Use `load_zones_when_needed=True`. `load_geograph` then downloads only an index, which tells where each zone is. `get_route` downloads the zones that the route needs. The route has the same length and the same weights as on the whole network:

```py
europe = GeoGraph.load_geograph("europe", load_zones_when_needed=True)
europe.create_metric(
    "truck_hours",
    weight_per_km={"road": 1 / 60, "rail": None, "sea": None, "air": None},
    class_weight_per_km={"motorway": 1 / 80, "ferry": 1 / 30},
    off_graph_weight_per_km=1 / 30,
    units="h",
)
route = europe.get_route(  # Lyon to Berlin
    (45.76, 4.84), (52.52, 13.40), metric="truck_hours", travel_profile="truck"
)
```

- To find the way between two cities, the search must cross zones that are not loaded. For this, the first call of `create_metric` or of `get_route` downloads small graphs that stand for these zones. They give the length to cross a zone, but not its roads. This first call also downloads the zones of the ports, the airports and the rail terminals.
- The cache keeps the downloaded zones. With `offline=True`, a route works when earlier calls downloaded what it needs.
- The object has three methods, `create_metric`, `create_hours_metric` and `get_route`, with some limits. Each point snaps to its closest node (the snap type `closest`). A metric takes weights per km, weights at the hubs and sums of metrics, but not a function that gives the weight of an edge. For anything else, such as a weight matrix, load an area or the whole network.
- `algorithm_fn` takes the name of any algorithm of `get_route`, and the route is the same. Keep the default algorithm here. `contraction_hierarchy` and `tnr` first prepare the graph, which takes time, and they must prepare it again each time that a route loads a new zone. To give a function of your own, load an area or the whole network.
- `create_hours_metric` gives the hours of a vehicle, with the same arguments as on a whole network ([Hours from the Speed Limits](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md#hours-from-the-speed-limits)). `share_of_speed_limit` needs a network whose `has_speed_limits` is True.
- A route that needs new zones is slower than a route on a loaded network, because the object builds its graph again. The object keeps every zone that it loaded, so its memory only grows. For many routes in one area, choose `bbox`.
- For the fastest route between two distant cities, such as Paris and Berlin, use `world_multimodal`, which has the main and secondary roads. On `world_streets`, such a route loads hundreds of zones, and can take minutes. The reason: for a zone that is not loaded, scgraph supposes the speed of the fastest road of the network. So it loads many zones that only seem good. Keep `world_streets` for shorter routes, or for the metric `length`.
- Give each point as `(latitude, longitude)`. With the two values exchanged, a point can be far from every road, in the middle of an ocean. The object then loads all the zones between this point and its closest node, which can be many.
- Show the INFO messages to see each download and each new graph (`guides/routing.md`, *Logging*).
- The call always returns a `GeoGraphByZones`, also when the cache holds the whole network file. The network releases up to `networks-2026.12.22` have no zones file: with them, it raises `FileNotFoundError`. Load an area or the whole network instead.

**The hubs of a part of some classes.** A "hub" is a port, an airport or a rail terminal. It often joins a small road, and so does the end of a ferry. When `classes` drops the small roads, the part keeps a path from each of these places to the kept roads, and a path back. An island where `classes` keeps no road loses its roads, also those between its port and its airport.

The edge between a hub and a road also has a class: `road_connector`. With `classes=["motorway", "primary"]`, the part has no such edge, so no route can go from a road to a port. `select` then gives a warning. The sea lanes, the flights and the railways have classes too. So start from the list of all the classes, `network.classes`, and leave out the roads that you do not want, as in the example below. If you want the roads only, without the hubs, add `node_modes=["road"]`.

```py
# The motorways, the trunk roads and the primary roads of Europe, with its ports,
# airports, rail terminals, ferries and railways
europe = GeoGraph.load_geograph("europe")
main_europe = europe.select(
    classes=[name for name in europe.classes if not name.startswith("secondary")]
)
```

**`select` or a metric.** `select` decides which nodes and edges the memory holds. A metric decides which edges a route may take. `select(classes=...)` drops the edges of another class, also the connectors between a rail terminal and its line. To route a freight train on the main lines only, close the other classes in a metric:

```py
rail = GeoGraph.load_geograph("world_rail", bbox=(43.0, -2.0, 54.0, 12.0))
rail.create_metric(
    "freight_hours",
    weight_per_km={"rail": 1 / 80},
    class_weight_per_km={"rail_branch": None, "rail_other": None},
    off_graph_weight_per_km=1 / 30,
    units="h",
)
rotterdam = {"latitude": 51.92, "longitude": 4.48}
milan = {"latitude": 45.46, "longitude": 9.19}
route = rail.get_route(origin=rotterdam, destination=milan, metric="freight_hours")
```

**A long trip with less memory.** The first route in a metric prepares a graph of the whole network, and the geograph keeps it. So the memory grows with the size of the network and with the number of metrics. A trip across a continent changes little without the secondary roads: `main_europe` above does not hold them. Give `travel_profiles` too, with the travel profile of your trip only. Keep the secondary roads for a trip inside a region, and for a bike.

`select(travel_profiles=[name])` gives the network of one travel profile. [*The Travel Profiles*](#the-travel-profiles) below gives the rules of a network of several travel profiles.

**Saving a part for the next start of a program.** A selection can take several seconds on a large network, and a program that starts again repeats it. Save the part once, and load the file at each start:

```py
from pathlib import Path

if not Path("france.scgraph").exists():
    france = GeoGraph.load_geograph("europe", bbox=(41.0, -6.0, 52.0, 10.0))
    france.save_as_scgraph("france.scgraph")
france = GeoGraph.load_from_scgraph("france.scgraph")
```

The file keeps the data of the day when you saved it. A new version of scgraph can use newer network data. So delete the file after an upgrade of scgraph, and the next start creates it again with the new data.

**A part of a file on disk.** `derive_network_file` writes a part of a network file as a new network file. It does not create a geograph. It takes the arguments of `select`. It reads the parent file in place, from the disk, so the memory holds only the part. The parent file must come from a pipeline. The header of the derived file records the digest of the parent file, `parent_content_sha256`, and its name, `parent_file_name`. The validation cases of the pipeline then check the derived file.

```py
from scgraph.pipelines import derive_network_file

# Pass the path of a network file on disk, such as a .scgraph file from list_geograph_cache()
derive_network_file(
    "europe.scgraph",
    "iberia.scgraph",
    bbox=(36.0, -9.5, 43.8, 3.3),
    node_modes_cut_by_bbox=["road", "rail", "rail_terminal"],
)
iberia = GeoGraph.load_from_scgraph("iberia.scgraph")
```

**Fewer nodes with `classes` or `travel_profiles`.** These two arguments can remove the streets that cross a kept road. At such a junction, a route can then only go straight on. So `derive_network_file` removes most of these junctions, and the file is smaller. One edge replaces the short edges between two kept nodes.

Example: a main road crosses a street 1 km after its start, and another street 1 km further. The file without the streets has one edge of 2 km in place of two edges of 1 km. This edge ends at the first node where it is 2 km long or more, so that a query point is never far from a node. When the parent file was built with a smaller `max_km_between_nodes`, this value replaces the 2 km.

The table compares this file with the part that `select` gives for the same arguments.

| What | In the derived file |
|---|---|
| The ports, the airports and the rail terminals | They all stay |
| The length of a route between two kept nodes | The same |
| The line of this route | The same. In a file without shapes, the line does not pass through the removed junctions |
| A route from a query point near a removed junction | It starts at another node. Its length can change by some km, and by tens of km in the worst places |

To keep each junction, call `select` with the same arguments, then `save_as_scgraph`.

## Joining Networks

`GeoGraph.join` returns one geograph of several geographs, of any source. It keeps all their nodes and edges, and adds **connectors** between them. A connector joins a hub of one geograph to the closest road or rail node of another geograph.

```py
# From a door in Paris to a door in Boston: the streets of each city for a bike,
# and the sea lanes, the ports and the airports of the world between them
paris = GeoGraph.load_from_osm("ile-de-france-latest.osm.pbf", travel_profiles=["bike"])
boston = GeoGraph.load_from_osm("massachusetts-latest.osm.pbf", travel_profiles=["bike"])
world = GeoGraph.load_geograph("world_multimodal").select(node_modes=["sea", "port", "airport"])

door_to_door = GeoGraph.join([paris, boston, world])
```

- A connector joins a port or an airport to a road node within 20 km. It joins a rail terminal to a road node within 20 km, or to a rail node within 10 km. Its length is the straight line times 1.2. Each travel profile gets the closest node of the largest connected part of the roads that it can use. So a port next to a motorway has a second connector, for the bikes. `hub_node_modes` chooses the node modes of the hubs that get connectors.
- A road node is a node of the node mode `road`, and a rail node is a node of the node mode `rail`. A geograph whose node mode has no name gets no connector, and a warning gives its position, such as `geographs[1]`. The argument `node_mode` of `load_from_geojson`, `load_from_osm` and `load_from_osmnx_graph` gives the name.
- `connection_points` joins two geographs at points that you give. [Joining GeoGraphs](https://github.com/connor-makowski/scgraph/blob/main/guides/custom_graphs.md#joining-geographs) shows it on two graphs of your own.
- A join adds edges at the hubs and at the connection points only. Two geographs of neighbouring regions are not joined at their border: build them together with `build_geograph(..., regions=[...])`.
- The node ids change. The joined geograph keeps the metric `length`, and a [metric by travel profile](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#a-metric-by-travel-profile) that is the same in every geograph. Create the other metrics on it. It keeps the elevations when every geograph has them.
- The geographs that the call joins do not change.

The docstring of `GeoGraph.join` gives what the joined geograph holds, in a table.

## Loading from OSMnx

[OSMnx](https://osmnx.readthedocs.io/) downloads the streets of a place from OpenStreetMap: to drive, to cycle or to walk. `load_from_osmnx_graph` makes a `GeoGraph` from its graph:

```py
import osmnx as ox

# The drivable streets of Ann Arbor, MI, with a speed and a travel time for each edge
osmnx_graph = ox.graph_from_place("Ann Arbor, Michigan, USA", network_type="drive")
osmnx_graph = ox.add_edge_travel_times(ox.add_edge_speeds(osmnx_graph))

ann_arbor = GeoGraph.load_from_osmnx_graph(osmnx_graph, off_graph_speed_in_km_per_hour=30)

origin = {"latitude": 42.2808, "longitude": -83.7430}
destination = {"latitude": 42.2622, "longitude": -83.7482}
shortest = ann_arbor.get_route(origin=origin, destination=destination)
fastest = ann_arbor.get_route(origin=origin, destination=destination, metric="travel_time")
print(fastest["length"], fastest["metric_weights"]["travel_time"])  # its km, then its seconds
```

The `length` of an edge is its distance, in km. When every edge has a `travel_time`, the geograph keeps it as the metric `travel_time`, in seconds. One geograph then gives the shortest route and the fastest route. `off_graph_speed_in_km_per_hour` is the speed from the origin or the destination to its node.

The geograph also keeps the `highway` value of each edge as its class. The **edge mode** of a class is the kind of transport of its edges: here `road`. OSMnx has already chosen the ways and their directions, so `load_from_osmnx_graph` takes no travel profile and no classes.

The node mode of the geograph is `road` when each class has the edge mode `road`. Otherwise, the node mode has no name. The edges of a graph of railway lines have no `highway` value, so the graph has no class. Give `node_mode="rail"` to its load, so that `GeoGraph.join` joins it to a rail terminal.

**The default metric.** The **default metric** of a geograph is the metric of a query that names no metric. `geograph.default_metric` gives its name. It is `length` after the load.

```py
# A query that names no metric now finds the fastest route
ann_arbor.default_metric = "travel_time"
fastest = ann_arbor.get_route(origin=origin, destination=destination)
print(fastest["length"], fastest["metric_weights"]["travel_time"])  # still its km, then its seconds
shortest = ann_arbor.get_route(origin=origin, destination=destination, metric="length")
```

OSMnx can give several edges from one node to another. The geograph keeps the shortest edge, by length, with its class, its travel time and its shape. It also keeps the shortest edge, by length, of each other class, with a new node at its middle. So the metric `travel_time` holds the travel time of the shortest edge of a class, and another edge of this class may be faster.

The [OSMnx notebook](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/23_osmnx_integration.ipynb) compares the fastest and the shortest route on the streets open to cars.

## Loading an OpenStreetMap File

`load_from_osm` builds a geograph from an OpenStreetMap file, for example an extract. It needs an optional dependency: `pip install scgraph[osm]`. An OpenStreetMap **way** is a line of a road, of a railway or of another feature.

Two arguments choose the ways of the network:

- A **travel profile** is the rules of one kind of traffic: which ways are open, in which directions, and which turns are forbidden. The profiles are `"car"`, `"truck"`, `"bike"` and `"foot"`, a person on foot. A profile sets no speed: a metric does. `travel_profiles` names the profiles of the network: `["car"]` by default.
- `classes` says which classes of ways the network may hold, such as the roads between towns, or every street.

A way is kept when its class is in `classes` and one travel profile may take it. Each edge keeps the travel profiles that may take it, in its direction ([*The Travel Profiles*](#the-travel-profiles) below).

The network has one node mode: `road` for roads, paths and ferries, or `rail` for railway lines. So `select(node_modes=["road"])`, `snap_to_node_modes=["road"]` and `GeoGraph.join` work on it as on a released network. The classes of a `way_filter_fn` that scgraph does not know give a node mode without a name. `node_mode` gives the name, such as `node_mode="road"`.

```py
# Every road and street that a car may take, and the ferries; one-way streets are respected
michigan_roads = GeoGraph.load_from_osm("michigan-latest.osm.pbf")
# Minutes: 50 km/h on a road, and 110 km/h on a road of the class motorway
michigan_roads.create_metric("minutes", weight_per_km={"road": 60 / 50}, off_graph_weight_per_km=60 / 30, class_weight_per_km={"motorway": 60 / 110})

from scgraph.sources.osm import MOTORWAYS, RAILWAY_LINES, ROADS_BETWEEN_TOWNS

# The roads between towns that a bike may take: no motorway and no trunk road
michigan_by_bike = GeoGraph.load_from_osm("michigan-latest.osm.pbf", travel_profiles=["bike"], classes=ROADS_BETWEEN_TOWNS)
# The motorways only, with their links
michigan_motorways = GeoGraph.load_from_osm("michigan-latest.osm.pbf", classes=MOTORWAYS)
# The railway lines, without yards, sidings and spurs, in both directions
michigan_rail = GeoGraph.load_from_osm("michigan-latest.osm.pbf", classes=RAILWAY_LINES)
```

`load_from_osm` reads the file at each call. `build_geograph("osm_extract_ways", pipeline_options=...)` downloads the extract, builds the same network once and keeps it in the cache. The notebook [The streets of a city, for a car, a bike and a walker](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/20_city_routing_car_bike_foot.ipynb) shows how.

### The Travel Profiles

| Profile | Closed by default | One-way streets | Turn restrictions |
|---|---|---|---|
| `"car"`, the default | Cycleways, footways, pedestrian streets, paths and steps | Follows them | Follows them |
| `"truck"` | As a car. A truck also reads the limits of width, length and axle load | Follows them | Follows them |
| `"bike"` | Motorways and trunk roads with their links, shuttle trains, footways, pedestrian streets and steps | Follows them, except with a tag such as `oneway:bicycle=no` | Follows them |
| `"foot"` | Motorways and trunk roads with their links, shuttle trains and cycleways | Goes both ways, except with a tag such as `oneway:foot=yes` | Follows only a tag such as `restriction:foot` |

- **Access.** A tag closes a way to the profile that it names: `access=private`, `motor_vehicle=no`, `hgv=no`, `bicycle=no`, `foot=no`. The most specific tag decides, so a way with `access=private` and `foot=yes` is open to a person on foot. A way for local traffic (`destination`, `delivery`, `customers`) stays open, because a trip may start or end there.
- **Closed by default.** A tag of the profile opens a class that is closed by default to it: `bicycle=yes` opens a footway to a bike. The general tags `access=yes` and `vehicle=yes` do not open it.
- **Railway lines.** The travel profiles have no effect on them. A part without roads, such as `select(node_modes=["rail"])`, has no travel profile.
- **Roads beside a path.** The tags `bicycle=use_sidepath` and `foot=use_sidepath` close a road whose traffic must take the path beside it. They close it when `classes` holds `cycleway`, `path` and `footway`. Without one of these classes, the network may not hold the path, so the road stays open. It stays open also when its class is closed by default, such as a trunk road for a bike.
- **Several profiles.** `travel_profiles=["car", "foot"]` gives one network with the ways of both profiles. A footway is open to `foot` only. A one-way street is open to `car` in one direction, and to `foot` in both. The travel profile table of the network follows the order `car`, `truck`, `bike`, `foot`, whatever the order of the names.

**The limits of these networks.** The networks of `osm_region_multimodal` and the released networks, except `world_streets`, hold `MAIN_ROADS` (`motorway`, `trunk`, `primary`, `secondary` and their links) for `car`, `truck` and `bike`.

- **A bike follows the roads between towns.** Except `world_streets`, these networks hold no tertiary road, no street and no cycle path. Many trunk roads are closed to a bike, so its roads form separate parts, and the closest one can be many km away. `load_geograph("world_streets", bbox=...)` loads the streets and the cycle paths of an area. `build_geograph("osm_extract_ways", ...)` builds them from newer data.
- **A bike can take a train, a ship or a flight.** The railways, the sea lanes and the flights are open to every travel profile. So a trip by bike from one part of its roads to another can go by rail, by sea or by air. `europe.select(node_modes=["road"], travel_profiles=["bike"])` keeps the roads of a bike only. A route between two separate parts of these roads then raises `PathNotFoundError`.
- **A truck has no size.** A low bridge or a weight limit closes a road only in a build whose `travel_profile_rules` give the size of the truck.
- **No `foot`.** A person on foot needs the streets. A build with `"travel_profiles": ["foot"]` gives these roads only.

**Known faults.** On the way to three hubs, a short piece of road is missing in the network. So a car and a truck can take the roads in one direction only. The table gives the other direction: there, a route uses a flight or a ship, or it does not exist. scgraph gives no warning. The network release `networks-2026.12.22` has more hubs with such a fault than this table.

| Hub | Direction without a road |
|---|---|
| The airport of Kansai, Japan | To the airport |
| The port of Dili, Timor-Leste | From Indonesia to the port |
| The port of Puerto Cabezas, Nicaragua | From the port to the other towns |

You can add the missing road yourself. The call of `add_coord_edge` below adds the road from the mainland to the airport of Kansai. Like each edit of a network, it removes the elevations.

```py
asia = GeoGraph.load_geograph("east_southeast_asia")
asia.add_coord_edge((34.4150, 135.3009), (34.4428, 135.2533), symmetric=False, edge_class="motorway")

osaka, kansai_airport = (34.6937, 135.5023), (34.4273, 135.2440)
route = asia.get_route(osaka, kansai_airport, travel_profile="truck", snap_to_node_modes=["road", "airport"])
```

A network file can hold several travel profiles. For each edge, it holds the travel profiles that may take the edge, in its direction. `load_from_osm` and the OpenStreetMap pipelines build such a network in one read of the file:

- `travel_profile_table` lists the travel profiles of the geograph, one row `{"name": ...}` for each, and `travel_profiles` gives their names.
- `get_edges` gives the names of the travel profiles that may take each edge, under the key `travel_profiles`.
- A query takes the travel profile `car` by default. It can name another one: `get_route(..., travel_profile="foot")`. The route then takes only the edges that this profile may take. The guide [Routing](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#the-travel-profile-of-a-query) gives the rules.
- `select` keeps the strongly connected components of each travel profile, as `min_node_count_of_component` sets them. So a travel profile keeps no fragment of streets that its routes cannot enter or leave.
- An edge without data on travel profiles is open to every travel profile: a railway, a sea lane, a flight, an edge that `add_edge` adds, and each edge of a joined geograph without travel profiles.

```py
# The streets of a car and the footways, in one read of the file
streets = GeoGraph.load_from_osm("monaco-latest.osm.pbf", travel_profiles=["car", "foot"])
# A route on the streets that a person on foot may take, in each direction
route = streets.get_route(origin=origin, destination=destination, travel_profile="foot")
```

`travel_profile_rules` gives, by the name of a profile, the fields of its rules that change. The docstring of `scgraph/sources/osm/travel_profiles.py` lists every field. The field `vehicle` gives the size of a vehicle. A way with a limit below this size, such as a `maxheight` below the height of the vehicle, is closed to this profile.

```py
# A truck 4.2 m high. A metric makes the residential streets slow, so the route avoids them where it can
boston = GeoGraph.load_from_osm(
    "massachusetts-latest.osm.pbf",
    travel_profiles=["truck"],
    travel_profile_rules={"truck": {"vehicle": {"height_in_meters": 4.2}}},
)
boston.create_metric(
    "truck_hours",
    weight_per_km={"road": 1 / 50},
    off_graph_weight_per_km=1 / 15,
    class_weight_per_km={"residential": 1 / 15, "living_street": 1 / 10},
    units="h",
)
```

The field `vehicle` also takes `width_in_meters`, `length_in_meters`, `weight_in_tonnes` and `axle_load_in_tonnes`. The docstring of `scgraph/sources/osm/travel_profiles.py` gives each rule with its tags and its examples. The notebook [The same trip, for four vehicles](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/21_truck_restrictions_and_profiles.ipynb) compares the routes of a car, a bike and two trucks of two sizes.

### The Classes

The class of a road is its `highway` value in OpenStreetMap, such as `residential`. The class of a ferry is `ferry` or `shuttle_train`. A railway line has a class of its own, such as `rail_main`. `scgraph.sources.osm` holds named lists of these names. Each list is a tuple, and `+` joins two lists, as in `classes=ALL_ROADS + BIKE_AND_FOOT_WAYS`. To add one name, write `classes=[*ALL_ROADS, "service"]`. This load also keeps the service roads.

| The ways | Named list | The classes that it holds |
|---|---|---|
| The motorways | `MOTORWAYS` | `motorway` and its link |
| The main roads between towns | `MAIN_ROADS` | `motorway`, `trunk`, `primary`, `secondary` and their links |
| The roads between towns and villages | `ROADS_BETWEEN_TOWNS` | `MAIN_ROADS`, `tertiary` and its link |
| Every road and street for motor vehicles | `ALL_ROADS` | `ROADS_BETWEEN_TOWNS`, `unclassified`, `residential`, `living_street` |
| The ways for bicycles and persons on foot | `BIKE_AND_FOOT_WAYS` | `cycleway`, `footway`, `pedestrian`, `path`, `steps` |
| The ferries and the shuttle trains | `FERRIES` | `ferry`, `shuttle_train` |
| Every railway line, without yards, sidings and spurs | `RAILWAY_LINES` | `rail_highspeed`, `rail_main`, `rail_branch`, `rail_other` |

Without `classes`, the load keeps `ALL_ROADS`, `BIKE_AND_FOOT_WAYS` and `FERRIES`, so the network holds every road, street, cycleway, footway and ferry that the travel profiles may take. Only `FERRIES` holds the ferries. For a region with islands, `classes=ROADS_BETWEEN_TOWNS + FERRIES` adds them. One call reads roads and ferries, or railway lines, not both. `build_geograph("osm_region_multimodal", regions=[...])` builds a network that holds roads and railway lines, linked at the rail terminals.

A name that is not a class raises a `ValueError` before the file is read, with the closest name. When every class of road that `classes` names is closed by default to every profile of `travel_profiles`, such as `BIKE_AND_FOOT_WAYS` for a car alone, the load warns.

The load keeps the largest strongly connected component. In such a component, every node can reach every other node. With two travel profiles or more, each profile keeps the largest component of its own edges, and the network holds the components of every profile (the docstring of `load_from_osm`, `min_node_count_of_component`). A list such as `["residential", "cycleway"]` leaves out the larger roads that link the districts of a city. The largest component is then a small part of the city. `min_node_count_of_component=0` keeps every component.

**Ways that `classes` cannot name.** `way_filter_fn` takes the tags of a way and gives its direction. The direction is 1 for one way in the order of the nodes of the way, -1 for one way against that order, and 0 for both ways. None leaves the way out. The function may also give a pair of the direction and the name of a class, such as `"river"`. Only the ways with one of the tag keys of `way_filter_tag_keys` reach the function. With `way_filter_fn`, the caller decides the open ways and their directions. `travel_profiles` then names one profile, which chooses the turn restrictions only.

```py
# The rivers and the canals, in both directions, with their kind as their class
def select_waterways(tags):
    kind = tags.get("waterway")
    return (0, kind) if kind in ("river", "canal") else None

michigan_waterways = GeoGraph.load_from_osm(
    "michigan-latest.osm.pbf",
    way_filter_fn=select_waterways,
    way_filter_tag_keys=("waterway",),
)
```

A class that is not a `highway` value, a ferry or a railway class, such as `"river"`, has the edge mode None. A `way_filter_fn` that gives directions alone gives a geograph without classes.

A **weight per km** is the weight of 1 km of an edge in a metric. A metric can give a weight per km to each class of road, as `minutes` above. `load_speed_limits=True` also keeps the speed limit of each road, and a metric can compute the hours of a route from it ([Hours from the Speed Limits](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md#hours-from-the-speed-limits)).

Ways meet only where they share an OSM node, so roads that cross on a bridge or in a tunnel are not connected. Each edge has the length of its piece of way, in kilometers. `max_km_between_nodes` cuts a long way into several edges, so that the nodes are closer together.

### Turn Restrictions

A **turn restriction** of OpenStreetMap forbids a turn at a junction, such as `no_left_turn`. It can also give the only turn that is allowed, such as `only_straight_on`. `load_from_osm` reads the turn restrictions of the file, and a route makes none of the turns that they forbid for its travel profile:

```py
# Every street of a city that a car may take, with nodes about 200 m apart
paris = GeoGraph.load_from_osm("ile-de-france-latest.osm.pbf", max_km_between_nodes=0.2)
# The same streets, where a route may make any turn
paris_any_turn = GeoGraph.load_from_osm(
    "ile-de-france-latest.osm.pbf",
    max_km_between_nodes=0.2,
    travel_profile_rules={"car": {"follows_turn_restrictions": False}},
)
```

**What changes in the geograph.** A junction with a turn restriction has more than one node. These nodes have the same point and the same external id, and their node ids are consecutive. Every search works on this graph without a change. On the streets of Paris, Berlin and Greater London, the turn restrictions add a few percent of nodes.

- The `path` of a result may hold any node of a junction. `geograph.external_node_ids[node_id]` gives the OpenStreetMap id of the junction for each of them.
- A query point that snaps to a junction is connected to each node of the junction. So a route can end there from any street, and a route that starts there can take any street.
- A node mode whose load added nodes for turn restrictions has `"has_turn_restrictions": True` in its row of `node_mode_table`. `save_as_scgraph` and `save_as_graphjson` keep the turn restrictions. `save_as_geojson` writes the lines of the edges only. A geograph loaded from a GeoJSON file has no turn restrictions.
- The turn restrictions are those of each travel profile: a car by default. In a network of several profiles, a forbidden turn closes its last edge to the profiles that it names only. So a turn closed to `car` stays open to `foot`. The restrictions that hold for some hours only are not read. Rule 4 of the docstring of `scgraph/sources/osm/travel_profiles.py` gives the rules.
- The pipelines `osm_extract_ways`, `osm_region_multimodal` and `osm_world_multimodal` follow the turn restrictions too, between the roads that they keep.
- `add_coord_edge` joins two nodes, and not the other nodes of their junctions.
- A route may turn back at any node, unless a restriction forbids it there: `no_u_turn`, or an `only_` restriction. A network that holds the local streets has one more rule. After a junction where a turn is forbidden, a travel profile turns back only at another junction or at a dead end of its own streets. So a car does not turn back where a footway crosses the street. This rule needs the class `residential` in `classes`, and a read without `way_filter_fn`. A car cannot turn back where the `bbox` of `select` cuts a street between two junctions. So the part can lose the piece of this street after a junction where a turn is forbidden.

The module [`scgraph/network_model/turn_restrictions.py`](https://github.com/connor-makowski/scgraph/blob/main/scgraph/network_model/turn_restrictions.py) explains the method, with diagrams.

### The Pipeline of scgraph 3.6.0 for OpenStreetMap

The paper of scgraph, in its Appendix B.1, refers to an earlier pipeline for its OpenStreetMap networks. This pipeline is not a module of scgraph: it uses osmium-tool, a GeoJSON export, Mapshaper and `load_from_geojson`. It still works:

```bash
# 1. Get an OSM PBF file: a regional extract from https://download.geofabrik.de/, or the full planet (needs the AWS CLI)
aws s3 cp s3://osm-pds/planet-latest.osm.pbf .

# 2. Install Osmium: `brew install osmium-tool` on macOS, `sudo apt-get install osmium-tool` on Ubuntu

# 3. Extract your region with its polygon file, keep the main roads, and export them as GeoJSON
curl https://download.geofabrik.de/north-america/us/michigan.poly > michigan.poly
osmium extract -p michigan.poly --overwrite -o michigan.osm.pbf planet-latest.osm.pbf
osmium tags-filter michigan.osm.pbf w/highway=motorway,trunk,primary,motorway_link,trunk_link,primary_link,secondary,secondary_link,tertiary,tertiary_link -t --overwrite -o michigan_roads.osm.pbf
osmium export michigan_roads.osm.pbf -f geojson --overwrite -o michigan_roads.geojson

# 4. Simplify the GeoJSON: first with scgraph, which makes Mapshaper faster, then with Mapshaper.
#    Mapshaper repairs the line intersections, which correct routing needs
npm install -g mapshaper
python -c "from scgraph.sources.geojson import simplify_geojson; simplify_geojson('michigan_roads.geojson', 'michigan_roads_simple.geojson', precision=4, pct_to_keep=100, min_points=3)"
mapshaper michigan_roads_simple.geojson -simplify 10% -filter-fields -o force michigan_roads_simple.geojson
mapshaper michigan_roads_simple.geojson -snap -clean -o force michigan_roads_simple.geojson
```

```py
# 5. Load the GeoJSON as a GeoGraph
michigan_roads_geograph = GeoGraph.load_from_geojson("michigan_roads_simple.geojson")
```

## Saving and Loading Files

Save a geograph to a file to load it faster later, without its sources:

```py
world_sea.save_as_scgraph("my_network.scgraph")      # a binary network file: the fastest to load
world_sea.save_as_graphjson("my_network.graphjson")  # JSON, also readable by older versions of scgraph
world_sea.save_as_geojson("my_network.geojson")      # GeoJSON, for other tools: a larger file

my_network = GeoGraph.load_from_scgraph("my_network.scgraph")
my_network = GeoGraph.load_from_graphjson("my_network.graphjson")
GeoGraph.get_scgraph_info("my_network.scgraph")  # what the file holds, without loading the network
```

| Format | Graph, nodes and shapes | Node modes, classes, metrics, speed limits, elevations | Build metadata and sources |
|---|---|---|---|
| `.scgraph` | Yes, with the external ids of the nodes | Yes | Yes |
| `.graphjson` | Yes | No: `save_as_graphjson` warns when the geograph has them | No |
| GeoJSON | One line for each edge, with its shape and its length | Classes and metrics; no node modes, no speed limits and no elevations | No |

A GeoJSON file holds one feature for each edge. Its properties are `origin_idx`, `destination_idx` and `distance`, the keys of scgraph 3.6. A geograph with classes adds `edge_class` and `edge_mode`. Each metric adds `metric_<name>`, such as `metric_hours`, with `null` for an edge that the metric closes. The argument `metrics` of `save_as_geojson` chooses the metrics to write.

A GeoJSON file is much larger than a network file. To save a part of a large network, select it first, then save it:

```py
rail = GeoGraph.load_geograph("oceania").select(node_modes=["rail", "rail_terminal"])
rail.save_as_geojson("oceania_rail.geojson")
```

**GeoJSON lines of your own.** `load_from_geojson` reads the lines of a GeoJSON file through the same steps as `load_from_osm`. A line is cut every 2 km, the largest strongly connected component stays, and the file name is recorded as the source. `class_property` names the property of a feature that gives its class. The classes then work with `create_metric` and with `select`:

```py
lanes = GeoGraph.load_from_geojson("council_cycle_network.geojson", class_property="type")
lanes.create_metric("hours", weight_per_km=1 / 15, class_weight_per_km={"shared_lane": 1 / 12}, units="h")
lanes.save_as_scgraph("council_cycle_network.scgraph")
```

The node mode of the lines has no name, because scgraph cannot know what the lines are. Give the name with `node_mode`, so that `GeoGraph.join` joins the lines to a hub:

```py
railways = GeoGraph.load_from_geojson("company_railways.geojson", node_mode="rail")
```

**The metadata of a network file.** The header of a `.scgraph` file stores the pipeline, the sources with the date of their data, and the software of the build. `get_scgraph_info` reads the header, with the credit line to cite (`attribution`) and the `content_sha256`.

A geograph loaded from a file keeps this metadata (`geograph.metadata`) and the path of the file (`geograph.scgraph_file`). `save_as_scgraph` writes this metadata again, unless you give other `metadata`. A geograph that comes from `select` or from `join` has no `scgraph_file`. It is a new network, not the content of a file. [ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#7-network-file-format) describes the format.

**A save that fails.** Suppose that you save a network again under the same name, and the disk becomes full before the end of the save. You keep the previous file. scgraph first writes a temporary file in the same folder. Only a complete temporary file takes the place of the previous file. The other saves follow the same rule: a grid, a hierarchy (`CHGraph`, `TNRGraph`) and a route. This rule has three consequences:

- The folder must allow new files, and the disk must have room for both files.
- In a container, such as a Docker container, mount the folder of the file. scgraph cannot replace a file that is mounted alone.
- A process that is killed during a save leaves the temporary file. Its name starts with a dot and ends with `.saving`. You can delete it.

**Where a file may be saved.** `save_as_scgraph` and `save_as_graphjson` raise a `ValueError` for a file under `networks/` of the cache directory. Save an edited network in another folder.

**Coordinates.** A file stores its coordinates as float64, or as int32 in 1e-7 degree (about 1 cm). The `coordinate_dtype` parameter of `save_as_scgraph` chooses the form: `"float64"`, `"int32"` or `"auto"`, the default. With `"auto"`, a geograph keeps its own `coordinate_dtype`:

- `"int32"` for a network read from an int32 file;
- `"int32"` for a network loaded from OSM, OSMnx or GeoJSON, with coordinates rounded to 7 decimals or fewer;
- `"float64"` otherwise.

**Mapped files.** In the C++ build, `load_from_scgraph` maps the file. A mapped file stays on the disk, and the geograph reads it in place, without a copy, as long as the geograph exists. On Windows, you cannot replace or delete a mapped file. `save_as_scgraph` onto it raises `PermissionError`.

Do not write into a mapped file: Python can crash at the next query. A copy over the file (`cp`, `shutil.copyfile`) writes into it. To replace the file on Linux or macOS, write the new file under another name in the same folder, then rename it (`mv`, `os.replace`). The geograph keeps the old content until the next load. `save_as_scgraph` does this for you.

**Damaged files.** `load_from_scgraph` checks the form of the file and the weights, not every byte. A file that a copy or a disk damaged can load and give wrong routes. `check_scgraph_file` reads the whole file and raises a `ValueError` when its content changed since the save:

```python
GeoGraph.check_scgraph_file("my_network.scgraph")
```

**Nodes and edge shapes read from the file.** A geograph read from a network file reads its node coordinates and its edge shapes from the file. This holds for `load_geograph` and `build_geograph` too.

- `nodes` is read as a list: `nodes[i]`, `len(nodes)` and a loop over `nodes` work. `nodes[i]` is the tuple `(latitude, longitude)`. The list is read-only, as in every geograph: `add_coord_node` adds a node, and `remove_node` removes the last one.
  - Five operations need a list: `json.dumps`, `+`, `*`, `copy()` and an ordering comparison. Write `list(nodes)` before each of them.
- `intermediate_nodes[i]` is a new read-only mapping `{destination: shape}` each time. Editing a shape changes nothing, and assigning raises a `TypeError`.
  - `copy.copy` and pickling give a list of dicts. `json.dumps` needs `[dict(row) for row in intermediate_nodes]`.
