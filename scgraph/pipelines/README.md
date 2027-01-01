# Network Pipelines

This guide shows how scgraph makes the networks that it publishes, such as `europe` or
`world_multimodal`. It follows one network through four parts: build, derive, publish and
load. Each part gives the numbers of a real run.

A **network release** is a set of network files that scgraph publishes together on GitHub.
The seven networks of scgraph 3.6.0, such as `marnet`, were made in another way.
[MIGRATING.md](https://github.com/connor-makowski/scgraph/blob/main/MIGRATING.md) lists them.

## Pipeline Overview

```mermaid
flowchart TD
    S["Open data<br/>OpenStreetMap, sea lanes,<br/>tables of ports, airports and flights"]
    subgraph RUN["A run on GitHub, started by a tag"]
        B["Part 1: build<br/>one pipeline builds world_multimodal,<br/>the network of the world"]
        D["Part 2: derive<br/>ten smaller networks are derived from it"]
        F["A draft of the network release"]
        B --> D --> F
    end
    P["Part 3: publish<br/>a maintainer publishes the network release,<br/>and a version of scgraph loads it"]
    subgraph USER["On the machine of a user, at a call of load_geograph"]
        L["Part 4: load<br/>one file is downloaded once,<br/>then read from the cache"]
        G["A GeoGraph, then a route"]
        L --> G
    end
    S --> B
    F --> P
    P --> L
```

You can also run Parts 1 and 2 on your own machine. Part 1 gives the command of a build.
The section [Custom Networks](#custom-networks) gives the call of a derivation.

## Part 1. Building a Network

A **pipeline** is a Python module that builds a network from its sources. This part follows
one build of the pipeline `osm_region_multimodal` on the region `europe/denmark`. A region is
the path of an extract on Geofabrik, a server of OpenStreetMap files. An **extract** is the
OpenStreetMap file of one region.

The build ran on 2026-11-20 on Linux, with the C++ extension, from the extract of 2026-11-18.
All the numbers of Part 1 come from the log of this build, which read the roads for `car` alone.
A later build gives other numbers, because the extract and the code change.

### Build Command

```
pip install "scgraph[osm]"
python -m scgraph.pipelines osm_region_multimodal --region europe/denmark --validate
```

The command prints the path of the **network file**: the file `<name>.scgraph` that stores one
network. The command logs each download. To see each step with its counts, call
`GeoGraph.build_geograph` from Python with the logging level DEBUG. It calls the **runner**,
the module `network_builder.py`. The command line is `__main__.py`:

```py
import logging
from scgraph import GeoGraph
from scgraph.pipelines import validate_network

logging.basicConfig(level=logging.DEBUG)
denmark = GeoGraph.build_geograph("osm_region_multimodal", regions=["europe/denmark"])
print(validate_network(denmark).summary())
```

The runner downloads `https://download.geofabrik.de/{region}-latest.osm.pbf`: `--region europe`
names the file of the whole of Europe. Such a build needs much more memory and time than the
build of Denmark. The released network `europe` is not built this way: it is a part of
`world_multimodal` (see Part 2 below). The runner keeps
the sources in a work folder inside the cache directory, and removes it after a build that
succeeds. The environment variable `SCGRAPH_CACHE_DIR`, or the option `--cache-dir`, gives
another cache directory. The option `--work-dir` gives the work folder and keeps it.

Several regions give one network. The command takes `--region` once for each region, and
`build_geograph` takes a list: `regions=["europe/denmark", "europe/sweden"]`. The runner
downloads the extract of each region, and merges the extracts into one file before the read.
So a road that crosses the border of two regions stays one road.

### Options of the Pipelines

An **option** is a choice of the caller that changes the network. The command takes
`--option NAME=VALUE` once for each option, with a JSON value. `build_geograph` takes
`pipeline_options={name: value}`. The cache keeps one network for each set of options.

| Pipeline | Regions | Options |
|---|---|---|
| `eurostat_sea_lanes` | None | None |
| `osm_extract_ways` | None | `url` (required), `travel_profiles`, `travel_profile_rules`, `classes`, `max_km_between_nodes`, `min_node_count_of_component`, `load_shapes`, `load_speed_limits`, `add_elevations` |
| `osm_region_multimodal` | One or more | `travel_profiles`, `travel_profile_rules`, `classes`, `max_km_between_nodes`, `min_node_count_of_component`, `load_speed_limits`, `add_elevations` |
| `osm_world_multimodal` | None | The options of `osm_region_multimodal`, except `load_speed_limits` and `add_elevations`: this pipeline always reads the speed limits, and always adds the elevations |

A **travel profile** is the rules of one kind of traffic on the roads. `osm_extract_ways` reads
the ways of `car` by default. The two multimodal pipelines read the main and secondary roads for `car`, `truck`
and `bike`. The guide [Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#the-travel-profiles)
gives the rules of each travel profile, and the limits of these networks for a bike and for a truck.

The docstring of each pipeline module gives the meaning and the default of each option.
`GeoGraph.list_buildable_geographs()` gives the same names and defaults.

### Build Steps

The build below has eight steps. The modules of `scgraph/pipelines/steps` group them in four:
read the sources (`step1_…`), join the networks (`step2_…`), assemble the network
(`scgraph/network_assembly/assembly.py`, which `load_from_osm` uses too) and validate (`step4_…`). A
module name gives the group of a step, not its number:
`step2_land_mask` does step 4.

```mermaid
flowchart TD
    A["Step 1: get the nine sources"]
    A --> B["Step 2: read and cut the ways<br/>26,457 pieces of road and of railway"]
    A --> C["Step 3: read the sea lanes"]
    B --> D["Step 4: tell land from water<br/>around the roads"]
    A --> D
    B --> E["Step 5: join the networks at the hubs<br/>66,146 nodes, 195,274 edges"]
    C --> E
    D --> E
    E --> F["Step 6: assemble the graph<br/>50,320 nodes, 171,999 edges"]
    F --> G["Step 7: write the network file<br/>4.2 MB"]
    G --> H["Step 8: validate the network, 3 cases<br/>then move the file into the cache"]
```

#### 1. Downloading the Sources

A **source** is a file that a pipeline reads. `SOURCE_TABLE` of the pipeline lists nine sources, one row for each.
The runner downloads each source into its work folder, calls the pipeline and keeps the network
file in the cache. Four of the sources are the hub tables: the ports, the airports, the rail
terminals and the flights. They are CSV files of the folder `hub_tables/` of the scgraph repository.

| Source | What it is | Size |
|---|---|---|
| `sea` | the sea lanes of Eurostat SeaRoute | 7.0 MB |
| `land`, `lakes`, `rivers` | Natural Earth, to tell land from water | 3.6, 1.6 and 2.3 MB |
| `ports`, `airports`, `flights`, `rail_terminals` | the hub tables | under 1 MB each |
| `osm` | the Geofabrik extract of Denmark | 498.2 MB |

The runner downloads the extract last. When a small source fails, the large download has not
started.

Where to read more: `network_builder.py`, function `build_network_file`.

#### 2. Reading and Cutting the Ways

`scgraph.sources.osm.reader.build_way_pieces` reads the extract and keeps the ways that the pipeline
selects. A **way** is a line of OpenStreetMap: a part of a road, of a railway or of a ferry
route. A **piece** is the part of a way between two nodes of the network.

The function cuts each way at its junctions. It also cuts a way where a piece would be longer
than `max_km_between_nodes` (2 km). A route starts at the road node closest to its origin, so
a long road needs nodes along it.

The function simplifies the **shape** of each piece to within 50 m. The shape of an edge is the
list of points that draw the edge on a map between its two nodes.

The **node mode** of a node is the kind of place where the node is: `road`, `rail`, `sea`,
`port`, `airport` or `rail_terminal`. The pipeline reads the extract once, for its two node
modes `rail` and `road`. The log line of this step gives the sum of the two counts: 26,457
pieces.

| Node mode | Which ways it keeps | Pieces |
|---|---|---|
| `rail` | railway lines | 5,680 |
| `road` | main roads | 20,777 |

The build follows these rules:

- Each node mode has its own select function. The function chooses the ways to keep.
- The function gives the class of each way. The **class** of an edge is its category, for
  example `motorway`, `ferry`, `rail_main` or `flight`. A piece has the class of its way.
- Each node mode has its own junctions and its own pieces. A road and a railway can share a
  node of OpenStreetMap at a level crossing. The build makes one node for each node mode
  there, so no route goes from a road to a railway at a level crossing.
- `scgraph.sources.osm.reader.build_ferry_edges` keeps a vehicle ferry when each end is within 2 km of a
  road node. The edge of a ferry has the length of its route, and of the straight line from each
  end to its road node. The ferries give 12 edges in this build, one for each direction.
- `scgraph.network_assembly.assembly.build_graph_from_pieces` stores the pieces of each node mode as a
  graph. Between two nodes, it keeps the shortest edge of each class. Two ferry routes of this
  build join the same two road nodes, so the file has 10 edges of the class `ferry`.
- A graph holds one edge at most from a node to another. So the function keeps the shortest
  edge as it is, and splits each other kept edge at its middle, with a new node there.
- For example, a primary road and a shorter motorway join the same two junctions. The function
  splits the primary road. A query by time can then choose between the two roads.

Where to read more: the docstrings at the top of `scgraph/sources/osm/reader.py` and of
`scgraph/network_assembly/assembly.py`.

#### 3. Reading the Sea Lanes

The sea lanes are 72,444 lines. The pipeline makes a graph from them. These are
the sea lanes of the whole world, not only those around Denmark: a route by sea may leave the
region and come back.

In the data of Eurostat, some lanes go straight across an island or a peninsula. A sea
distance would then be too short. The pipeline leads each of these lanes around the land. The
table `steps/sea_lane_corrections.csv` gives the points to add to the lane.

Where to read more: the docstring at the top of `steps/step2_sea_lane_corrections.py`.

#### 4. Telling Land from Water

`LandMask.from_natural_earth` computes a raster of the land around the roads of the region.
Each cell is land or water. The next step uses the raster for two checks: a connector to a
road or to a railway crosses little water, and a connector to a sea lane stays on water.

Where to read more: the docstring at the top of `steps/step2_land_mask.py`.

#### 5. Joining the Networks at the Hubs

At this point the build has three graphs with no edge between them: roads, railways and sea
lanes. `step2_hub_connectors.join_networks_at_hubs` adds the hubs and their connectors.

- A **hub** is a port, an airport or a rail terminal. A hub is one node. A route goes from one
  network to another at a hub.
- A **connector** is the pair of edges that joins a hub to the roads, to the railways or to the
  sea lanes.

The tables give 242 hubs inside the raster, which is wider than Denmark. The function joins a
hub that reaches at least two networks:

- a port can reach a road, a sea lane, and a railway when the column `rail` of the ports table is 1;
- an airport can reach a road, and its flights count as a second network;
- a rail terminal can reach a road and a railway.

A hub reaches a network within a limit: 20 km in a straight line to a road, 10 km to a
railway, and a water path of 2,500 km to a sea lane. Each travel profile has its own road
connector, to the closest node of the largest connected part of the roads that it can use.
Two travel profiles with the same node share the connector. This build joins 63 ports, 10 airports and
1 rail terminal. The other hubs stay out.

For example, the port of Aarhus gets three connectors: 0.91 km to a rail node, 4.89 km to a road
node and 0.99 km over water to a sea node.

The step also joins each pair of airports that has regular flights, by one edge each way. The
length of this edge is the great-circle distance. The result is one graph of 66,146 nodes and
195,274 edges.

Where to read more: the docstring at the top of `steps/step2_hub_connectors.py`.

#### 6. Assembling the Graph

`scgraph.network_assembly.assembly.assemble_network` keeps the connected part, contracts the chains and
orders the nodes.

| Step | Nodes | Edges |
|---|---|---|
| the joined graph | 66,146 | 195,274 |
| keep the largest strongly connected component | 63,784 | 192,735 |
| contract the chains | 50,320 | 171,999 |

- **Keep the connected part.** In a strongly connected component, a route exists from every
  node to every other node. The step removes the rest, for example a road on a small island
  with no ferry.
- **Contract the chains.** A **chain** is a row of nodes that each have only two neighbors, as
  along a road with no junction. A chain becomes one edge with the length and the shape of the
  chain. The route lengths do not change.
- **Keep some nodes of a chain.** A chain is never contracted across two node modes or two
  classes. A chain longer than `max_km_between_nodes` keeps nodes along it. In this build, 151
  nodes stay because the class changes there.
- **Keep the node of a split.** The new node in the middle of a split road (step 2) stays.
- **Keep a junction with a turn restriction.** A turn restriction is an OpenStreetMap rule that
  forbids one turn at a junction, such as no left turn. Before this step, the pipeline applies the
  turn restrictions between two kept roads. A junction with a turn
  restriction then has more than one road node, at the same point
  (`scgraph/network_model/turn_restrictions.py` explains why). Such a junction keeps all its nodes or loses
  them all, and no chain is contracted through it. The table above comes from the extract of
  2026-11-18, built without the turn restrictions. The numbers of this item come from another
  build, on the extract of 2026-11-16. There, the turn restrictions forbid 1,091 turns and
  add 1,028 nodes to the graph of the roads, before the join of step 5. The network file has 876
  junctions with more than one node.
- **Order the nodes.** The nodes are sorted by node mode, then along a Hilbert curve (a line that visits every cell of a square grid, so that close nodes get close ids). Nodes
  that are near on the map are then near in the file, so a search reads nearby memory.
- **Add the elevations.** With the option `add_elevations`, `step3_elevation` gives each node
  its elevation, and each edge its elevation gain, its elevation loss and its steepest grade,
  from the [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/). The step runs
  before the contraction, while each edge knows whether it is on a bridge or in a tunnel. The
  contraction then adds up the gains and the losses of each chain, and keeps its steepest grade. The header credits the tiles with the lines of their
  [attribution page](https://github.com/tilezen/joerd/blob/master/docs/attribution.md).

Where to read more: the docstring at the top of `scgraph/network_assembly/assembly.py`.

#### 7. Writing the Network File

The runner writes the arrays to one file of 4.2 MB, in its work folder. The **header** is the
first part of the file, and it describes the network. The header records the pipeline, each
source with its version and its license, and the software of the build. It also records two
things that a query uses:

- `metrics`: the metrics of the file. A built file has one metric, `length`, in km. A user
  adds other metrics on the loaded network (`GeoGraph.create_metric`).
- `classes`: one row for each class, with its name and its edge mode, such as
  `{"name": "motorway", "edge_mode": "road"}`. The **edge mode** of a class is the kind of
  transport of its edges: `road`, `rail`, `sea` or `air`.

A **query point** is the origin or the destination of a query. A query point snaps to its
closest road node by default, because this network has nodes of the node mode `road`. So a
route starts and ends on a road.

`GeoGraph.get_scgraph_info(file)` reads the header back.

Where to read more: the docstring of `scgraph.pipelines`, part *What the network file
records*, and `ARCHITECTURE.md`, section 7.

#### 8. Validating the Network

With `--validate`, the command opens the file, and `validate_network` checks its geograph against the cases of the pipeline. A case
describes one known fact of the real world. Most cases give two points and a reference value
for the route between them. This build has three cases, and all three pass.

For example, one case checks that the port of Aarhus has a connector to a road, to a railway and
to a sea lane. Each kind of case has its node modes, and the two points of a case snap to nodes
of these node modes. A road distance uses road nodes, and a hub uses any node. The default rule
of a query does not apply here.

Then the runner moves the file into the cache. A network that fails a case does not enter the
cache.

A case checks one **travel profile**, the rules of one kind of traffic such as `car` or `truck`.
A road can be open to cars and closed to trucks. So a network whose cases pass for a car can
still have no route for a truck. The cases of Denmark check `car`. The cases of
`world_multimodal` also check `truck` and `bike`:

| What the cases check | Travel profiles |
|---|---|
| The large cities of a landmass are joined by road | `car`, `truck` |
| A trip by road can leave each port, airport and rail terminal, reach the main roads around it, and come back. A place that no edge joins to a road is not checked | `car`, `truck` |
| Some known routes have the length that a published source or another routing engine gives | `car`, `truck`, `bike` |

On the way to a few hubs, a short piece of road is missing in the network, and the cause is known.
One such hub would stop each network release. So the validation accepts the hubs of the table
`scgraph/pipelines/steps/accepted_exceptions.csv`, which gives the cause of each fault. The guide
[Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#the-travel-profiles)
names these hubs to the users (*Known faults*).

The case `every_sea_lane` of `eurostat_sea_lanes` and of `world_multimodal` checks that no sea
lane crosses land. It downloads three maps of Natural Earth (7.5 MB). It also needs the shapes of
the lanes, which are their points between two nodes. So `validate_network` leaves this case out,
with a warning, when it is offline or when the network has no shapes.

Where to read more: the docstring of `validate_network` in `scgraph.pipelines`.

### Output of a Build

The file holds 50,320 nodes and 171,999 edges.

| Node mode | Nodes |
|---|---|
| `sea` | 42,157 |
| `road` | 6,162 |
| `rail` | 1,927 |
| `port` | 63 |
| `airport` | 10 |
| `rail_terminal` | 1 |

`GeoGraph.build_geograph` calls the runner, then loads the file. It builds nothing when the
cache holds the file. The guide
[Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#building-networks-from-their-sources)
gives this call. With the roads alone (`select(node_modes=["road"])`), the route from the center of
Aarhus (56.1629, 10.2039) to the center of Copenhagen (55.6761, 12.5683) is 302.2 km.

Each edge has a class. A two-way road gives two edges, and the table counts the km of both.

| Classes | Edges | km |
|---|---|---|
| `motorway`, `motorway_link` | 2,198 | 2,845 |
| `trunk`, `trunk_link` | 1,040 | 787 |
| `primary`, `primary_link` | 6,799 | 5,061 |
| `ferry` | 10 | 153 |
| `rail_highspeed`, `rail_main`, `rail_branch`, `rail_other` | 4,540 | 6,770 |
| `open_sea` and the ten passages, such as `suez` | 157,022 | 6,540,886 |
| `flight` | 28 | 5,050 |
| `road_connector`, `rail_connector`, `sea_connector` | 362 | 1,238 |

### World Network

The pipeline `osm_world_multimodal` runs the same steps on the whole planet. It builds the
network `world_multimodal`. The pipeline differs from `osm_region_multimodal` in four points:

- It reads the **planet file**, the OpenStreetMap file of the whole world, by HTTP byte ranges.
  It never stores this file.
- It cuts a road or a railway every 10 km, not every 2 km. This gives about 7.7 million nodes.
- It keeps each strongly connected component of at least 1,000 nodes, not only the largest.
  The roads of an island then stay in the file.
- It always adds the elevations, so the released networks keep them. It downloads each
  elevation tile just before its read and deletes it just after, so the disk holds one tile
  at a time.

The pipeline `osm_world_streets` builds `world_streets`: the same network with every street
that a car, a truck or a bike may take. This network does not fit in the memory of one computer
that GitHub lends for a workflow. So the pipeline cuts the world into regions, builds one region
at a time, and merges them. The docstring of `scgraph/pipelines/osm_world_streets.py` gives the
commands, and says what the network leaves out.

A shortest route counts km only, on every network. A long route therefore often takes a
flight. The guide [Routes by Time, Cost and CO2](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md)
gives each edge mode a speed or a cost, and finds the fastest or the cheapest route.

## Part 2. Deriving a Network from a Network File

`derive_network_file` in `scgraph.pipelines` reads one network file, the parent file, and
writes a smaller one, the derived file. It downloads nothing. The docstring of
`derived_networks/__init__.py` gives the rules.

A derivation takes the arguments of `GeoGraph.select`, such as a list of node modes and a
bbox: a rectangle `(south, west, north, east)` in degrees. Both call the same function,
`scgraph.network_assembly.network_selection.select_part`. The table `DERIVED_NETWORKS` of the same module lists the ten derived networks of a
network release, each with its node modes or its bbox. Two examples are `world_sea` and
`oceania`.

```
mkdir derived
python -m scgraph.pipelines.derived_networks world_multimodal.scgraph derived oceania
```

The arguments are the world file, the output folder and the name of a derived network. The
output folder must exist. The command writes two files and prints their paths:

- `derived/oceania.scgraph`;
- `derived/oceania.no_shapes.scgraph`, the same network without the shapes of its edges.

Without a name, the command writes the files of the ten derived networks, and the world file
without shapes. The workflow of Part 3 runs the command in this way.

The numbers below come from one derivation of `oceania` on 2026-12-22, on Linux, with the C++
extension. The parent file is the `world_multimodal` of the network release
`networks-2026.12.22` (678.8 MB).

| Step | Nodes | Edges |
|---|---|---|
| the parent file | 7,748,576 | 14,233,639 |
| select the nodes and the edges of the part | 250,892 | 555,645 |

- **Select the nodes.** The bbox of `oceania` is `(-50, 110, 0, -134)`, which crosses
  longitude 180. It selects the roads, the railways and the rail terminals inside it. The sea
  lanes, the ports and the airports of the world all stay, so a route may leave the bbox by sea
  or by air.
- **Keep the components.** In the same step, the selection finds 44 nodes apart from the
  rest, in strongly connected components of fewer than 10 nodes, and removes them. A
  junction that lost a road at the border of the bbox stays as a node. A derivation with
  `classes` or `travel_profiles` has one more step. It can remove the streets that cross a kept
  road, so it also removes the junctions where a route can only go straight on.

The derivation of the two files took 9 s, without the validation. The derived file is 27.3 MB,
and 16.6 MB without the shapes. Each file has the `content_sha256` of the same file in the
network release. Its header records the arguments of the selection, and the `content_sha256` and
the name of the parent file, under the key `selection`.

The **`content_sha256`** of a network file is the SHA-256 digest of its bytes from byte 40 to
the end. The first 40 bytes hold `SCGRAPH1` (8 bytes) and this digest (32 bytes).

A derived file keeps the length, the class and the travel profiles of each edge. `world_sea` and
`world_rail` hold no road, so they have no travel profile. `oceania` has roads, so a query
point snaps to its closest road node by default. `world_sea` holds no road, and a query point
snaps to its closest node.

The command checks the derived network against some cases of `world_multimodal`
(`--no-validate` skips this check). It takes the cases whose two points are inside the bbox,
on node modes that the file holds. There are 16 such cases here, and the file fails none.

A **coverage case** checks that a road route joins a city to the main city of its landmass.
The world passes when at most 1 % of its coverage cases fail. A derived network has fewer
coverage cases, so the same failed case can be more than 1 % of them. So a derived file
passes when it fails no case that the parent file passes.

## Part 3. Publishing a Network Release

The workflow `.github/workflows/build_networks.yml` makes a network release. A **workflow** is
a script that GitHub runs on its own machines. This workflow does the work of Parts 1 and 2 for
the world. Then it prepares a **GitHub release**: a page of the repository that offers files
for download.

### Before the Tag

The date of the data is in the code, not in the tag. The constant `PLANET` of
`steps/step1_osm_sources.py` holds the URL of one planet file of OpenStreetMap, and this URL
holds the date of the file. To take newer data, a PR changes this URL. The network release
`networks-2026.12.22` holds the planet of 2026-11-02.

### Run Triggers

A maintainer pushes a **tag** `networks-YYYY.MM.DD`, by convention on a commit of the branch
`dev`. The tag names the GitHub release, and the date is the day of the tag. Only a person
with write access to the repository can push a tag. Nothing else starts the workflow: no
schedule, and no merge.

```
git tag networks-2026.11.20 <commit of dev>
git push origin networks-2026.11.20
```

A tag that ends with `-dev.N` makes a development network release, to try the networks before a
new version of scgraph. GitHub shows it as a pre-release. By convention, a version of scgraph
on PyPI loads a network release without `-dev`.

Push a tag only for networks that scgraph will pin. A tag stays in the repository when its
draft is deleted. A tag whose run failed can be pushed again (*Troubleshooting* below). To
check a change of a pipeline, build a small region before and after the change, and compare
the `content_sha256` of the two files.

### Run Steps

A **run** is one execution of a workflow. Each **job** of a run has a machine of its own.

- Job 1 checks the tag.
- Job 2 builds `world_multimodal`, and gives its file to job 3 as a file of the run.
- The jobs `streets-*` build `world_streets` beside job 2. One job copies its ways out of the
  planet. One job for each region builds this region. One job merges the regions, writes the
  zones file, and checks known routes on it.
- Job 3 starts when job 2 and the jobs `streets-*` have passed. It derives the other networks,
  adds the zones file of `world_streets`, and creates the draft.

```mermaid
flowchart TD
    T["A maintainer pushes the tag networks-YYYY.MM.DD"]
    T --> C{"Job 1: is the tag well formed,<br/>and its network release not yet published?"}
    C -- "no" --> X1["The run stops"]
    C -- "yes" --> B["Job 2: build world_multimodal (Part 1)"]
    B --> V{"Does it pass its validation cases?"}
    V -- "no" --> X2["The run stops"]
    C -- "yes" --> S["Jobs streets-*: build world_streets region by region,<br/>and write its zones file"]
    S --> R{"Do its known routes pass?"}
    R -- "no" --> X4["The run stops"]
    R -- "yes" --> D
    V -- "yes" --> D["Job 3: derive the two files of each derived network (Part 2),<br/>with and without shapes,<br/>and the world file without shapes"]
    D --> W{"Does each derived network pass its validation?<br/>Does each source have a license?"}
    W -- "no" --> X3["The run stops"]
    W -- "yes" --> F["Compress the 22 network files,<br/>write the zones files of these 11 networks,<br/>add the one of world_streets,<br/>write networks.json and the notes,<br/>create the draft of the network release"]
```

| Job | Time |
|---|---|
| 1. Check the tag | 7 s |
| 2. `world_multimodal` | 2 h 27 min |
| 3. Derive and draft | 13 min 35 s |

The times come from the run of the network release `networks-2026.12.22`.

- **Job 2 and the job `streets-ways` read the planet from another server.** The workflow first replaces the planet URL
  of the code by a mirror that is faster from a machine of GitHub. The header of the world
  file records the URL that was read.
- **Job 2 always builds the world.** A tag is the choice of a maintainer to build the
  networks, and the tag names the network release. No run takes a file of a network release
  before it.
- **Job 2 has 5 h 55 min.** GitHub stops a job at 6 hours. A job that is run again starts from
  nothing.

`PIPELINE_VERSION` is a number in a pipeline. A change of the code that changes the built
network raises it. The number has two uses:

- `build_geograph` builds again a network of the cache that another `PIPELINE_VERSION`
  built, or that it cannot read. With `offline=True`, it warns and loads the file.
- A build resumes only from the work of a build with the same `PIPELINE_VERSION`
  (*Troubleshooting* below).

### Contents of a Network Release

The network release `networks-2026.12.22` holds 23 files.

- 22 network files, compressed with gzip: `world_multimodal` and the ten derived networks, each
  with and without the shapes of its edges.
  - For example `oceania.scgraph.gz` (13.0 MB) and `oceania.no_shapes.scgraph.gz` (7.6 MB).
  - The shapes are a large part of a file. With `load_shapes=False`,
    `load_geograph` loads the file without shapes, for a user who needs only the route lengths.
- `networks.json`, the index of the network release. It gives for each file its size, its
  `content_sha256`, its number of nodes and of edges, its sources and its credit line. The
  **credit line** of a network names its sources and their licenses, and a user cites it with
  a result.

A network release after `networks-2026.12.22` also holds one **zones file** for each network,
such as `oceania.zones`. It holds the network cut into small pieces, the zones. A user who calls
`load_geograph("oceania", bbox=...)` downloads only the zones of this area. With
`load_geograph("oceania", load_zones_when_needed=True)`, each route downloads only the zones
that it needs. One zones file serves the loads with the shapes and the loads without them.
The network `world_streets` is too large to load whole, so a network release holds its zones file
only.

`utils/draft_network_release.py` compresses the files, and writes the zones files, the index and
the notes of the network release. The notes give the classes of roads and railways that the networks hold, with
their OpenStreetMap tags. A table of the files and the credit line of each file follow. The
script stops when a class has no known tag.

### Publishing the Draft

The run ends with a **draft**: a GitHub release before its publication, which only the
maintainers see.

1. **Read the draft.** The maintainer checks four things:
   - When job 2 built the world, its log has the line `Validation PASSED`, with the number of
     cases.
   - The log of job 3 has the line `0 failed in this file only` for each derived network.
   - The summary of the run has a table of the known routes of `world_streets`, and its column
     *Fault* is empty.
   - The table of the notes has 23 rows: 22 network files, and `world_streets.zones`. Their
     numbers of nodes are close to those of the last network release. The draft also holds the
     zones files of the 11 other networks, and the other parts of the one of `world_streets`
     (`world_streets.zones.1` and so on).
2. **Publish.** The maintainer publishes the draft on its GitHub page. The publication of a
   GitHub release also starts the workflow that publishes scgraph on PyPI. That workflow skips
   a tag that starts with `networks-`.
3. **Pin the network release.** Each version of scgraph **pins** one network release: it
   records the tag of this network release, and loads its networks. The maintainer runs
   `python utils/pin_network_release.py TAG`, and a PR adds the new module to `dev`.
   - The script writes the tag, the `content_sha256` of each file, the digest of the index of
     each zones file and the counts of each network into
     `scgraph/network_distribution/network_release.py`.
   - The script formats the module as `utils/prettify.py` does, so this formatter changes no
     line.
4. **Update the documents.** The README and the guides of `guides/` hold no number of a
   network release. In the same PR, the maintainer runs their examples again, and updates the
   numbers of Parts 2 to 4 of this guide.
5. **Reach the users.** An install from `dev` loads the new network release immediately. A user
   of PyPI gets it with the next version of scgraph.

Two checks protect a published file. Job 1 stops a run whose tag is already published. And
scgraph refuses a downloaded file whose `content_sha256` is not the one in
`scgraph/network_distribution/network_release.py` (Part 4).

### Troubleshooting

- **A download fails.** A server refused a request. The maintainer runs the failed job again.
- **The world build fails.** A step or a validation fails, or a source has no license. The run
  stops, and no draft appears. The run keeps the work folder of the build as the artifact
  `world-work`, for 7 days. The maintainer corrects the code in a PR. Then the maintainer
  deletes the tag (`git push origin :refs/tags/TAG`) and pushes it again on the new commit of
  `dev`. Job 2 of the new run starts from the work of the failed run, so it does not read the
  planet again. A change of `PIPELINE_VERSION` or of the version of scgraph makes the build start
  again from the planet. A correction that changes the built network raises
  `PIPELINE_VERSION`, because the work holds what the old code built.
- **A job of `world_streets` fails.** The maintainer runs the failed jobs again. The run keeps
  the copy of the ways and the finished regions for 7 days, so they are not built again. After a
  correction of the code, the maintainer pushes the tag again, as above. The new run then builds
  `world_streets` from the planet: it uses no work of the failed run.
- **The draft is wrong.** The maintainer deletes it (`gh release delete TAG`), and nothing was
  published. A run that is started again also replaces its own draft.
- **A published network release is wrong.** It stays as it is. The correction is a new network
  release.

Where to read more: the comment at the top of `build_networks.yml`, and the docstring of
`utils/draft_network_release.py`.

## Part 4. Loading a Released Network

A **released network** is a network of a network release. `GeoGraph.load_geograph("oceania")`
loads a released network. The guide
[Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#released-networks)
lists the released networks, and gives the arguments of the call, the cache and the errors of a
load.

With `offline=True`, or with `SCGRAPH_OFFLINE=1`, a load downloads nothing. It raises
`FileNotFoundError` when the cache does not hold the network.

This part follows one load of `oceania` without its edge shapes. The **cache** is the folder
where scgraph keeps network files on the machine of a user.

1. **Download.** The first call downloads
   `https://github.com/connor-makowski/scgraph/releases/download/networks-2026.12.22/oceania.no_shapes.scgraph.gz`
   (7.6 MB), and decompresses it (16.6 MB).
2. **Check the content.** `network_file.check_content` computes the `content_sha256` of the
   decompressed file, and compares it with the one in the header of the file. Two files with
   the same `content_sha256` hold the same network. This check finds a download that was cut
   or damaged.
3. **Check the pin.** For the pinned network release, the `content_sha256` must also be the one
   that `scgraph/network_distribution/network_release.py` records. This check finds a file that was replaced on the
   server. A file of another network release has the first check only.
4. **Keep.** The cache keeps the decompressed file as
   `releases/networks-2026.12.22/oceania.no_shapes.scgraph`. A later load makes no
   request, and does not check the file again.
   - The cache is not compressed. With the C++ extension, scgraph maps the file and does not
     copy it into memory.
5. **Read.** The load reads 250,892 nodes and 555,645 edges. When the caller passes a
   `content_sha256`, the load fails if the file of the cache has another one.

scgraph deletes a download that fails step 2 or 3. The file does not enter the cache, and the
load raises a `ValueError`. A file of the cache that has another `content_sha256` than the one
of the caller (step 5) stays: it is a whole file of the network release.

The numbers come from one first load and one later load on 2026-12-22, on Linux, with the C++
extension. The first load took 0.9 s, download included, and the later load 0.01 s. The
shortest route from Sydney (-33.8688, 151.2093) to Perth (-31.9523, 115.8613) is 3304.4 km,
with a flight. With `select(node_modes=["road"])`, the route is 3805.8 km.

Where to read more: the docstring of `fetch_released_file`, in `scgraph/network_distribution/released_files.py`.

## Custom Networks

- **A part of a released network.** `GeoGraph.select` takes any node modes, classes and bbox,
  and `derive_network_file` writes this part as a network file. With `classes` or
  `travel_profiles`, a kept road can lose the streets that cross it. The file does not hold most
  of these junctions, so it is smaller. The guide
  [Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#selecting-a-part-of-a-network) gives the call.
- **Another pipeline.** Copy the pipeline that is closest to your need, and change its sources,
  its select functions or its constants. The docstring of `scgraph.pipelines` gives a short
  pipeline to start from, and the steps to add a network to scgraph.
- **The ways of one extract.** `GeoGraph.build_geograph("osm_extract_ways", pipeline_options=...)` builds
  the ways of the classes that you name, from the extract at the address that you give.
- **The options of your pipeline.** A pipeline module can define `OPTIONS`: the names of the
  keyword parameters of `build` that a caller gives to `build_geograph` in `pipeline_options`. The
  cache keeps one network for each set of options. A function `resolve_options` checks them
  before any download. The docstring of `scgraph.pipelines` gives the rule.
- **What `build` returns.** `build` returns `(arrays, node_mode_table, class_table,
  travel_profile_table)`. `arrays` holds the arrays of the network file. The last value is
  None for a network without travel profiles. The docstring of `scgraph.pipelines` gives the
  contract.
- **The node modes of your pipeline.** `node_mode_table` has one dict for each node mode, with
  its `name` and its `source`. A pipeline module that keeps this table in a constant names it
  `NODE_MODE_TABLE`, as `osm_region_multimodal` does.
- **The classes of your pipeline.** `class_table` has one row `{"name": ..., "edge_mode": ...}`
  for each class, or is None for a network without classes.
  `scgraph.network_model.edge_classes.build_class_table` builds it from the names of the
  classes, in alphabetical order.
- **The road nodes.** A query point snaps to a road node by default when your pipeline names
  the node mode of its road nodes `road`.

## Glossary

Each term is defined at its first use.

| Term | Meaning |
|---|---|
| network file | The file `<name>.scgraph` that stores one network |
| header | The first part of a network file, which describes the network |
| node mode | The kind of place where a node is, such as `road`, `sea` or `port` |
| class | The category of an edge, such as `motorway` or `ferry` |
| edge mode | The kind of transport of the edges of a class: `road`, `rail`, `sea` or `air` |
| hub | A port, an airport or a rail terminal, where a route goes from one network to another |
| query point | The origin or the destination of a query |
| `content_sha256` | The SHA-256 digest of the bytes of a network file after its first 40 bytes |
| network release | A set of network files that scgraph publishes together on GitHub, under a tag `networks-YYYY.MM.DD` |
| released network | A network of a network release |
| pin | To record the tag of one network release in a version of scgraph, which then loads its networks |
| cache | The folder where scgraph keeps network files on the machine of a user |
