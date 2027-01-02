# scgraph — Architecture

This document explains how `scgraph` works inside.

The [README](README.md), the guides of [`guides/`](guides/) and the [API Documentation](https://connor-makowski.github.io/scgraph/scgraph.html) show how to use scgraph. [DEVELOPMENT.md](DEVELOPMENT.md) gives the rules of a contribution.

**Words of the network.**

* **edge**: it joins one node to another, in one direction, and has a weight.
* **node mode**: the kind of place where a node is: `road`, `rail`, `sea`, `port`, `airport` or `rail_terminal`.
* **hub**: a port, an airport or a rail terminal.
* **class**: the category of an edge in its source, such as `motorway` or `suez`.
* **edge mode**: the kind of transport of the edges of a class: `road`, `rail`, `sea` or `air`. A ferry that carries trucks has the edge mode `road`, because the truck stays the vehicle of the trip.

**Words of a metric.**

* **metric**: one weight for every edge of a network, under a name. `length` is the metric that every network has: the length of each edge.
* **weight per km**: the weight of 1 km of an edge.
* **closed**: an edge is closed in a metric when its weight is infinity. No route by this metric takes it.

**Words of a route.**

* **route**: a way through the network between two nodes or two query points, with its weights. A query answers with one route, and `get_pareto_routes` with several.
* **path**: the list of the node ids of a route, in the order of travel. `coordinate_path` is the list of its points.
* **query point**: the origin or the destination of a query.
* **off-graph leg**: the straight line between a query point and the node that it snaps to.
* **weight of a route**: the weight of a route in a metric is the sum of the weights of its edges and of its two off-graph legs.
* **leg**: a part of a route on one edge mode.
* **transfer**: a node where a route goes from a leg of one edge mode to a leg of another.
* **circuity**: a factor that multiplies a straight-line distance.

---

## Table of Contents

1. [Overview](#1-overview)
2. [Data Model](#2-data-model)
3. [Answering a Geographic Query](#3-answering-a-geographic-query)
4. [Graph Reduction](#4-graph-reduction)
5. [Adding an Algorithm](#5-adding-an-algorithm)
6. [Caches and Invalidation](#6-caches-and-invalidation)
7. [Network File Format](#7-network-file-format)

---

## 1. Overview

```mermaid
flowchart LR
    GEO["GeoGraph / LazyGeoGraph<br/>Coordinates, Snapping, Units,<br/>I/O and Pipelines"] --> G
    GRID["GridGraph<br/>2D Grid with Obstacles"] --> G
    G["Graph<br/>Topology, Shortest Path Algorithms,<br/>Graph Reduction"] --> CH["CHGraph / TNRGraph<br/>Hierarchical Preprocessing"]
```

`scgraph` separates the graph algorithms from the geographic logic and from the grid logic:

* **`Graph`**: A graph of node ids, with no coordinates. It holds the search algorithms (Dijkstra, Bidirectional Dijkstra, A\*, Bellman-Ford, BMSSP) and graph reduction. [guides/routing.md](guides/routing.md#choosing-an-algorithm) lists every algorithm with its use.
* **`GeoGraph`**: A `GeoGraph` holds a `Graph` (attribute `graph_object`) and one point for each node (WGS84 latitude and longitude). It snaps a point to the network with a `OrderedSnapIndex`, computes distances, and handles networks with several node modes. It also holds the class of each edge and the metrics of the network, with one `Graph` for each metric.
* **`LazyGeoGraph`**: A `LazyGeoGraph` downloads and loads its network at the first query.
* **`GridGraph`**: A 2D grid with obstacles, with 4 or 8 directions of movement.
* **`CHGraph` / `TNRGraph`**: Two read-only hierarchies that a `Graph` builds on demand to answer queries faster: Contraction Hierarchies and Transit Node Routing.

### The C++ Extension and the Pure-Python Code

Each graph operation has two implementations that give the same results:
1. **C++ extension (`scgraph/cpp/`)**: compiled with nanobind, in C++20 with `-O3`. It is the faster one.
2. **Pure Python**: used when the C++ extension is not compiled.

`bmssp` is the one exception. Both builds run the same module, `scgraph/search/bmssp_search.py`, with the library bmsspy. bmsspy chooses its own solver: compiled when it has its extension, in pure Python otherwise.

### The Folders of the Domains

The modules of `scgraph/` are in folders, one folder for each domain. A domain is one part of the problem, such as the searches on a graph or the readers of outside data. The docstring of the `__init__.py` of each folder gives its responsibility. A module may import the modules of its own folder, of `infrastructure`, and of the folders in the right column:

| Folder | What it holds | May also import |
|---|---|---|
| `infrastructure` | Files and downloads, the logs of the steps, the deprecation warnings, the locks, the checks of arguments and arrays, the read-only lists and dicts | Nothing else |
| `geometry` | The storage of coordinates, the distances, the Hilbert order, the index of near nodes, the simplification of lines | Nothing else |
| `search` | `Graph`, `CHGraph`, `TNRGraph`, `GridGraph`, the reductions and the Pareto paths. These modules know node ids only, and no point | Nothing else |
| `network_model` | What a network holds: the node modes, the classes, the shapes, the turn restrictions, the elevations and the network file | `geometry`, `search` |
| `network_distribution` | The released networks, the networks of release 3.6.0, and the cache directory | `network_model` |
| `metrics` | The weights of a metric, and the weight of an off-graph leg | `network_model`, `geometry` |
| `snapping` | The indexes that snap a point to its closest nodes | `network_model`, `geometry` |
| `network_assembly` | The production of network arrays: from the pieces of a source, from a part of a network, or from several networks | `network_model`, `geometry`, `search` |
| `sources` | The readers of OpenStreetMap (`sources/osm/`), of GeoJSON, of OSMnx graphs and of elevation tiles | `network_assembly`, `network_model`, `network_distribution`, `geometry` |
| `pipelines` | The networks that scgraph builds from their online sources | `sources`, `network_assembly`, `network_model`, `network_distribution`, `geometry`, `search` |
| `geographs` | `GeoGraph` and its mixins. A method of `GeoGraph` calls the other folders for each task | Every folder above |

The entry points `scgraph/__init__.py`, `scgraph/utils.py` and each `__main__.py` may import every folder. A module of a folder never imports an entry point. `utils/check_domain_imports.py` checks this map in the lint session. The map has no exception: a new module goes into the folder of its domain.

A kernel with a C++ version has its pure-Python version in the folder of its domain, such as `scgraph/search/graph_reduction.py` or `scgraph/network_assembly/edge_selection.py`.

### Pipeline Subsystem (`scgraph.pipelines`)

The package `scgraph.pipelines` builds networks from their online sources. A pipeline is one module of this package. It lists the sources of one network and has a `build` function. The docstring of `scgraph.pipelines` gives the contract of a pipeline, and lists the steps of a build with their modules.

* `network_builder.build_network_file` downloads the sources and calls `build` in a work folder. It writes a `.scgraph` file with the metadata of the build in its header, then moves the file into the cache.
* `scgraph.pipelines.derive_network_file` (in `derived_networks`) writes a part of a network file, the parent file, as a new network file. It downloads nothing. It takes the arguments of `GeoGraph.select`, and calls the same function, `network_selection.select_part` (section 2, *Selecting a Part and Joining Networks*). The arguments `classes` and `travel_profiles` can remove the streets that cross a kept road. With one of them, the function then removes the junctions where a route can only go straight on. It calls `assembly.contract_chains_of_graph`, as a build does.
* [`region_files.py`](scgraph/pipelines/region_files.py) builds a network that is too large for the memory of one build. `build_region_file` builds one region and writes its network to a file. `merge_region_files` then merges the files of all the regions. A **border node** is a node that the build adds where a road crosses the border of a region. The road is cut there, and each region holds one half (`sources/osm/region_cut.py`). Both files give the same id to the border node, so the merge joins the two halves there. The merge keeps its large arrays on the disk. The pipeline `osm_world_streets` uses these functions. The docstring of `region_files.py` follows an example from the sources to the merged network, and the docstring of [`region_merging.py`](scgraph/network_assembly/region_merging.py) gives the steps of the merge.
* The costly functions of `step2_land_mask` and of `scgraph.network_assembly.assembly` have a C++ version in `scgraph/cpp/src/` (`network_assembly.hpp`) and in `scgraph/cpp/src/pipelines/` (`land_mask.hpp`). Their pure-Python version gives the same results.

A build of roads runs these steps in this order. Each line says, on the right, what the step does for the turn restrictions.

```
read the ways -> build the graph -> list the forbidden turns
     -> add the junction nodes   scgraph/network_model/turn_restrictions.py explains the method
     -> join the hubs            after the turns, so that a trip by road can reach a hub and leave it
     -> keep the components      a junction keeps all its nodes or none, for each travel profile
     -> contract the chains      never through a junction with several nodes
     -> order the nodes          the nodes of a junction stay together
```

When the read keeps the local streets, the forbidden turns include some U-turns in the middle of a street. `turn_restrictions.py` gives the rule (*Where a route turns back after a forbidden turn*).

`load_from_osm` runs the same functions, without the hubs and without the contraction of the chains.

One read keeps the ways of several travel profiles. The way filter gives each way its access in each direction, as two bytes: bit $i$ is set when the travel profile of row $i$ may take the way in this direction. A way is kept when one bit is set. Each piece of way carries these two bytes, and each edge gets the byte of its direction, `edge_travel_profile_access`. A read of roads writes this array and the travel profile table, also for one profile. The turn restrictions of every profile give one set of junction nodes. A forbidden turn removes only the bits of the profiles that it names. With two profiles or more, the docstring of `keep_components_of_each_travel_profile` in `scgraph/network_assembly/assembly.py` gives the components that the network keeps.

The guide [Network Pipelines](scgraph/pipelines/README.md) follows one build, one derivation, one network release and one load, with the numbers of real runs.

#### Design Choices

1. **One network is built from the sources, and every other network is derived from it.** A build of the world reads the whole OpenStreetMap planet and takes more than an hour. A derivation downloads nothing and takes seconds, and all the networks of one network release hold the same data.
2. **A network file records where it comes from.** A user can then cite the sources, and name the exact file behind a result.
3. **A published file never changes, and each version of scgraph pins one network release.** So one version of scgraph loads the same network on every machine, today and in a year. A correction is a new network release, with a new tag.
4. **A check follows the build, each derivation and each download.** A network that fails a check goes no further.

---

## 2. Data Model

### How a Graph Is Stored in Memory

`scgraph` stores a graph in two ways: an adjacency list in Python, and Compressed Sparse Row (CSR) arrays in C++.

#### 1. The Python Adjacency List

In Python, a graph is a list of dictionaries. The position of a dictionary in the list is the id of an origin node:

```python
# graph[origin_node] = {destination_node: weight, ...}
graph = [
    {1: 4.5, 2: 7.2},  # Node 0 has an edge to node 1 (weight 4.5) and to node 2 (weight 7.2)
    {2: 2.1},          # Node 1 has an edge to node 2 (weight 2.1)
    {0: 7.2},          # Node 2 has an edge to node 0 (weight 7.2)
    {},                # Node 3 has no outgoing edge
]
```

* **Directed edges**: Every edge has one direction. A two-way road between `A` and `B` is two edges: `graph[A][B] = w` and `graph[B][A] = w`.
* **Node ids**: The nodes are numbered from `0` to `n - 1`. Every node has an entry in `graph`, even a node with no outgoing edge (`graph[u] = {}`).
* **Reverse graph (`inverse_graph`)**: A bidirectional search also explores backward from the destination. It reads `inverse_graph[v] = {u: weight}`. scgraph builds this structure at the first query that needs it.
* **`graph` and `search_graph`**:
  * `graph` is always the original graph.
  * `search_graph` is the graph that the algorithms search. After `graph.create_reduction()`, `search_graph` is the reduced graph, and `graph` does not change.
  * `inverse_graph` and `search_inverse_graph` follow the same rule.
* **Reading the attributes**: Read `graph`, `inverse_graph`, `search_graph`, `reduced_graph` and the other attributes of a graph, and do not write into them.
  * With the C++ extension, each attribute is a read-only view of the CSR arrays (*2. The C++ CSR Arrays*). `graph.graph[u]` builds the dict of node `u` at this read. Two reads of the same node, one after the other, from one view return the same dict, until the graph changes. A view shows the graph as it is now. So a view that a caller keeps shows a later edit.
  * In pure Python, the attributes are the lists of the graph. A write into them changes the next search. A built reduction and a cached tree keep the old weights until `reset_cache()`.
  * A loop over the edges of node `u` reads the dict of `u` once, in both builds: `for v, weight in graph.search_graph[u].items()`.

#### 2. The C++ CSR Arrays

A Python dictionary per node takes much memory on a large network, and its entries are scattered in memory.

In the C++ extension, [`CsrGraph`](scgraph/cpp/src/csr_graph.hpp) stores the same graph in **three arrays**:

```
Node IDs:                      0         1      2   3
First edge ids:  [ 0,        2,     3,  4,  4 ]  (length: n + 1)
                   │         │      │   │   │
                   └──┬───┘  └──┬─┘ └─┬─┘ └─┴─ (Node 3 has 0 edges: 4 - 4 = 0)
                      ▼         ▼     ▼
Destination ids: [ 1,   2,     2,     0   ]      (length: m = total edges)
Weights:         [ 4.5, 7.2,   2.1,   7.2 ]      (length: m = total edges)
```

* **Reading the edges of a node**: The edges of node `u` are at the positions `node_first_edge_ids_[u]` to `node_first_edge_ids_[u + 1] - 1` of `edge_destination_node_ids_` and `weights_`.
* **Order of the edges**: Both builds keep the edges of a node in the order of its dictionary, and a search visits them in this order. `graph`, `search_graph` and `get` return them in this order. `GridGraph` writes the edges of a cell in the reverse order of `conn_data`. Of two paths with the same length, the builds can still return different ones in three cases:
  * a search after `create_reduction()`, from or to a reduced node;
  * an origin or a destination given as a dict of several nodes;
  * `contraction_hierarchy` and `tnr`.
* **Mapped files (`mmap`)**: When scgraph opens a `.scgraph` network file, `CsrGraph` reads the arrays in the mapped file. It makes no copy.
* **Edits**:
  * A CSR array is not edited in place. `add_node`, `add_edge` and `remove_edge` record their changes in a hash map (`RowEdits`).
  * The next search writes the changed rows and the unchanged rows into a new `CsrGraph`, in one pass.

### What a GeoGraph Adds

A `GeoGraph` adds these attributes to its `Graph`:

* **`nodes`**: The point of each node, as the tuple `(latitude, longitude)` in degrees.
* **`external_node_ids`**: The id that each node has outside this network: in its data source (for example its 64-bit OpenStreetMap id), or in the file of release 3.6.0. A node that scgraph adds gets a negative id: a node added after the load, and the node that a build puts where it splits an edge. The node mode of a node and its id together name the node. A junction is one crossing of roads. In a network that follows turn restrictions, the node mode and the id name a junction, and a junction may have several nodes.
* **Turn restrictions**: A network that follows the turn restrictions of its source gives some junctions more than one node. [`turn_restrictions.py`](scgraph/network_model/turn_restrictions.py) explains the method, with diagrams. The nodes of a junction follow each other. They have the same point, the same external id and the same node mode. The row of this node mode in `node_mode_table` has `has_turn_restrictions`.
* **`node_mode_ids`**: A byte array that gives the node mode of each node, such as `road`, `sea` or `port`. Each node has one node mode. The value is the position of that node mode in `node_mode_table`, counted from 0. [`node_modes.py`](scgraph/network_model/node_modes.py) holds the rules of the table `node_mode_table`: the table of one node mode without a name, the names of the node modes, and the node mode ids of a network file. The attribute `node_modes` of a `GeoGraph` lists the names of its node modes, in the order of the table.
* **`intermediate_nodes`**: The shape of each edge: `intermediate_nodes[u][v] = [(latitude, longitude), ...]`. The shape of an edge is the list of points that draw it on a map between its two nodes.
* **Node order**: A `.scgraph` file numbers its nodes along a 2D Hilbert curve. This curve is one line that visits every cell of a square grid, so that cells close on the line are close on the grid. A network with several node modes groups its nodes by node mode first, in the order of `node_modes`, then orders each group along the curve. Two nodes that are close on the globe then have close ids: a search reads nearby parts of memory, and the snapping index is faster.

### Network Arrays: One Form for Every Load and Save

The **network arrays** of a network are its arrays, in a dict by the names of a network file (section 7). `network_file.ARRAYS` gives the format of each name: the entity that has one value in the array (a node, an edge or a shape point), its dtypes, and whether a file holds it. The format of an array of the edges also has two fields:

* `is_equal_along_chain`: the edges of a contracted chain have one value, and the contracted edge gets it. The class of an edge, its travel profile access and its speed limit are such values. The assembly keeps a node where the class changes. It also keeps a node where the access or the speed limit changes along the chain, in one direction or the other. For example, a road has a limit of 50 km/h before a node and 90 km/h after it. Without this node, one edge would need two limits.
* `value_without_data`: the value of an edge that has no data in the array, such as a connector in the array of the bridges. The lengths and the elevations have their own rules. The join, the hub step of the pipelines and a `GeoGraph` carry another array of the edges only when its format has this value. An edit of the edges of a `GeoGraph` drops these arrays, except the classes, the travel profile access and the speed limits (*Classes and Metrics*).

The assembly, the selection and the join read `ARRAYS`, so a new array needs no change in their code. A `GeoGraph` keeps a new array of the edges after an edit only if two modules name it: `geographs/geograph_arrays.py` and `network_model/edge_classes.py`. A source that produces a new array of the edges adds its column to `PieceArrays` (`network_assembly/polylines.py`). Three arrays never enter a file:

* `node_mode_ids`: the node mode id of each node. The header gives the count of the nodes of each node mode in its place.
* `edge_is_bridge_or_tunnel`: 1 for an edge on a bridge or in a tunnel. The elevations read it.
* `edge_way_ids`: the OpenStreetMap way of each edge. The turn restrictions read it.

Every loader produces network arrays and a header, then calls one constructor, `GeoGraph._from_network_arrays` (`scgraph/geographs/geograph_arrays.py`):

| Way to get a geograph | What produces the network arrays |
|---|---|
| `load_from_scgraph`, `load_geograph`, `build_geograph` | `network_file.read` |
| `load_from_osm`, and the pipeline `osm_extract_ways` | `sources/osm/reader.read_network_arrays`, with the steps of `network_assembly/assembly.py` |
| `load_from_geojson`, `load_from_osmnx_graph` | The pieces of `sources/geojson.py` or `sources/osmnx.py`, then `assembly.build_graph_from_pieces`, `keep_components` and `order_nodes` |
| `load_from_graphjson` | The edges of the JSON file |
| `select` | `network_assembly/network_selection.select_part` |
| `join` | `network_assembly/network_joining.join_network_arrays` |

`assembly.order_nodes` is the one function that puts nodes in the order of a network file. `_from_network_arrays` trusts the `node_order` of a header, and orders nothing.

`GeoGraph._get_network_arrays` gives the network arrays and the header of a geograph. `save_as_scgraph` writes them with `network_file.write`, and `select` and `join` start from them. While the geograph has no edit, these arrays are the arrays that it holds, such as views of a mapped file, without a copy. After an edit, the method builds the arrays from the graph and orders the nodes again.

### Selecting a Part and Joining Networks

`GeoGraph.select` returns a new geograph of a part of a geograph: some node modes, some classes, some travel profiles, the nodes inside a bbox, and the strongly connected components of a minimum size. It calls `network_selection.select_part`. The docstring of [`network_selection.py`](scgraph/network_assembly/network_selection.py) gives the steps with an example. Each step sets one byte for each node (`is_node_kept`) or each edge. The kernel `select_edges` then takes the part in one pass (`scgraph/cpp/src/edge_selection.hpp`, pure-Python version `scgraph/network_assembly/edge_selection.py`). When the classes drop roads, [`paths_to_hubs_and_ferries.py`](scgraph/network_assembly/paths_to_hubs_and_ferries.py) also flags the roads that join the hubs and the ferries to the kept roads, by the rule of a land connector. It searches with Dijkstra's algorithm in Python, from these places. No other step loops in Python over the edges of the network. In a mapped file, an array that keeps one range of positions stays a view of the file. `load_geograph` with a `bbox` also calls `select_part`, directly on the file of a released network. The file is mapped: the system reads from the disk only the places that the code uses. So it builds no `Graph` of the whole network.

The header of a part records the arguments of the call under the key `selection`. For a network of a file, `select_part` also records the name of this file there, `parent_file_name`. `derive_network_file` adds its digest, `parent_content_sha256`. A part has no `scgraph_file`, because it is not the file of its parent.

`GeoGraph.join` returns one geograph of several geographs: all their nodes and edges, and connectors at the hubs and at the connection points. It calls `network_joining.join_network_arrays`. The docstring of [`network_joining.py`](scgraph/network_assembly/network_joining.py) gives the rules of a connector. The multimodal pipelines find the nodes of the land connectors with the same class, `LandConnectorSearch`.

### Elevations

The elevations of a geograph are data, not metrics. A geograph has them when `has_elevations` is True: after `add_elevations`, or after a load of a file that holds them. They are four arrays of network arrays: `node_elevations_m`, `edge_elevation_gains_dm`, `edge_elevation_losses_dm` and `edge_steepest_grades_permille` (section 7). The dict of an edge (`get_edges`) gives them as `elevation_gain`, `elevation_loss` and `steepest_grade_percent` (`metric.ELEVATION_KEYS`). So a metric reads them in its `edge_weight_fn`.

* [`scgraph/network_model/elevations.py`](scgraph/network_model/elevations.py) holds the rules of the elevations of a network: the sea, the ports, the ferries, the bridges, the tunnels and the connectors. It also holds the form of the values in a file.
* [`scgraph/sources/elevation_tiles.py`](scgraph/sources/elevation_tiles.py) reads the tiles and applies these rules (`compute_edge_elevations`), in pure Python in both builds.
* `add_elevations` adds the record of the tiles to the `sources` of the header. An edit removes the elevations and this record.

### Classes and Metrics

A `GeoGraph` also holds the class of each edge and the metrics of the network. Its code is in these modules:

* `scgraph/network_model/edge_classes.py` holds the class, the travel profile access and the speed limit of each edge, and finds them by the two nodes of the edge.
* `scgraph/network_model/travel_profile_access.py` holds the rules of the travel profiles: the table, the bit of each travel profile, their join and their selection.
* `scgraph/metrics/metric.py` holds the record of a metric, and computes its weights.
* `scgraph/geographs/geograph.py` holds the constructor, the properties, the list of the nodes and the validation of nodes.
* `scgraph/geographs/geograph_arrays.py` holds the conversion between a geograph and the arrays of a network file, which every loader and every save use.
* `scgraph/geographs/geograph_edges.py` holds the code that reads the edges and their classes.
* `scgraph/geographs/geograph_hierarchies.py` holds the per-metric CH and TNR hierarchy configuration and preparation.
* `scgraph/geographs/geograph_metrics.py` holds the code that creates and reads the metrics.
* `scgraph/geographs/geograph_reduction.py` holds `create_reduction()` and `remove_reduction()`, and manages the shared reduction across metrics.
* `scgraph/geographs/travel_profile_network.py` holds what the searches of one travel profile read: the records of the metrics, the reduction and the snapping indexes.
* `scgraph/geographs/geograph_routing.py` holds the queries, their weights and their legs.
* `scgraph/geographs/geograph_modifiers.py` holds the edits of the network.
* `scgraph/geographs/geograph_io.py` holds the loaders and savers.
* `scgraph/geographs/geograph_networks.py` holds the methods that load, build, list and clear the networks of scgraph.
* `scgraph/geographs/geograph_by_zones.py` holds `GeoGraphByZones`, the object of `load_geograph(name, load_zones_when_needed=True)`. It uses a `GeoGraph` and is not one.

Two docstrings explain this code with an example:

* The docstring of [`edge_classes.py`](scgraph/network_model/edge_classes.py) defines the class id and the edge id. It shows how the geograph finds the class of an edge by its two nodes, before and after an edit.
* The docstring of [`metric.py`](scgraph/metrics/metric.py) defines a metric and an array by edge id. It shows how `create_metric` computes the weights.

* **The edges**: `graph_object._get_edge_arrays()` gives the edges by origin, in three arrays: `node_first_edge_ids`, `edge_destination_node_ids` and the lengths.
* **Where the classes come from**: A loader gives the classes, or the constructor with its arguments `class_table` and `edge_classes`. `class_table` gives the rows `{"name", "edge_mode"}`. `edge_classes` gives, for each node, a dict from the destination of an edge to the name of its class. `intermediate_nodes` has the same structure.
  * Without these arguments, a geograph made from a list of dictionaries has no classes.
* **The array of the class ids**: A network file and the weights per km of `create_metric` need a `uint8` array by edge id: the class id of each edge. The geograph keeps this array beside the arrays of the edges.
* **The metrics**: Each metric is one record, with a `float64` array of weights by edge id and the weight per km of the off-graph legs (`off_graph_weight_per_km`). The record of `length` has no array: its weights are those of `graph_object`. The geograph builds this record without a read of the edges, and builds it again when `graph_object` or `geograph_units` changes. The attribute `metrics` lists the names of the metrics, and `metric_table` gives their rows.
* **The travel profiles**: [guides/networks.md](guides/networks.md#the-travel-profiles) defines a travel profile. `travel_profile_table` gives the rows of the travel profiles, from 1 to 8, each with its `name`. For each edge, the array `edge_travel_profile_access` holds one bit for each row: the bit is set when the travel profile may take the edge, in its direction. Section 7 gives the value 255. On a geograph of two travel profiles or more, a query has one travel profile: the one that it names, else the one of its metric (`create_metric(travel_profile=...)`), else `default_travel_profile` (*One `Graph` for each metric* below). `select(travel_profiles=[name])` gives the network of one travel profile.
* **The speed limits**: A metric can compute the hours on a road from its speed limit. `load_from_osm(..., load_speed_limits=True)` reads the two limits of each way, one for each direction. Each edge keeps the limit of its own direction, in the array `edge_speed_limits_in_hundredths_of_km_per_hour`. For example, a road has a limit of 90 km/h from A to B, and no known speed limit from B to A. Its two edges have the values 9000 and 0. The dict of an edge (`get_edges`) gives them in km/h under the key `speed_limit_in_km_per_hour`: 90 and None. The `edge_weight_fn` of a metric receives this dict. `create_hours_metric(..., share_of_speed_limit=0.8)` computes the hours of an edge from 80 % of its limit, without a function (docstring of [`metric.py`](scgraph/metrics/metric.py)).
* **An edge without a class**: Its class id is 255, its edge mode is `None`, and it has no weight at a hub. In `create_metric`, it takes the weight per km of the edge mode `None`: a number of `weight_per_km` gives it, and a dict by edge mode gives it with the key `None`.
* **The kernels**: The kernels of the weights have a C++ version (`scgraph/cpp/src/metric_weights.hpp`) and a pure-Python version (`scgraph/metrics/metric_weights.py`).
* **The default metric**: `default_metric` names the metric of a query that names no metric. It is `length`, until the caller sets it. For example, after `load_from_osmnx_graph`, `geograph.default_metric = "travel_time"` makes a query find the fastest route, and the `length` of this geograph is still in km.
  * A query raises a `ValueError` while the geograph does not have its default metric, for example after an edit removes a raw default metric.
* **One `Graph` for each metric**: For `length`, `get_graph_object(metric)` returns `graph_object`. For another metric, it builds a `Graph` from `node_first_edge_ids`, `edge_destination_node_ids` and the weights of the metric, at the first query by this metric.
  * In the C++ build, the graphs of all the metrics share `node_first_edge_ids` and `edge_destination_node_ids`.
  * A search on the graph of a metric returns `{"path", "weight"}`, and `weight` holds the weight of the route in the metric.
  * On a reduced geograph, the graph of each metric reads the one reduction of the geograph (section 4).
  * On a geograph of two travel profiles or more, the graph of a query holds the weights of the metric for its travel profile: the weights of the metric, with infinity on each edge that the profile may not take. Every search reads an infinite weight as a closed edge, so no kernel knows the travel profiles. An open edge keeps its weight, bit for bit.
  * A `TravelProfileNetwork` holds what the queries of one travel profile read: one record of weights for each metric, `length` included, the reduction, and the snapping indexes. Each record holds 8 bytes for each edge, beside the weights of the metric itself. The first query of a travel profile builds these records for every metric, and builds nothing for the other travel profiles. So a route does not depend on the order of the queries. The geograph keeps only the definition of a metric by travel profile (docstring of [`metric.py`](scgraph/metrics/metric.py)): the weights of each travel profile are in its records. An edit, `create_metric`, `remove_metric`, `add_elevations` and `reset_cache()` drop the records that they change.
  * Each travel profile has its own reduction, which holds the edges that are open to it (step 9 of the docstring of `scgraph/geographs/geograph_reduction.py`). `graph_object` holds the edges of every travel profile, and the queries do not read it. So the geograph gives it no reduction, and a search on it can give a route that no travel profile may take.

**After an edit.** An edit of the graph changes the ids of the edges, so an array by edge id is out of date. This table gives what scgraph does with each part:

| Part | After an edit | Computed again |
| :--- | :--- | :--- |
| The class and the travel profile access of an edge | Stay the same, because the geograph finds them by the two nodes of the edge. Every travel profile may take an added edge | Not needed |
| The class and the travel profile access of an edge of a removed node | Are forgotten: a node added later with the same id has none of these values | Not needed |
| The edges (`node_first_edge_ids`, `edge_destination_node_ids`, lengths) | Are read again from `graph_object` at the next read of an edge or of a metric | At this next read |
| The array of the class ids | Is dropped with the arrays of the edges | When `create_metric` or `save_as_scgraph` needs it |
| The metrics created by `create_metric()` | Keep their saved definition (`MetricDefinition`). Their weights and metric `Graph` are dropped in O(1) | Lazily at the next read, query, or `prepare()`, in dependency order. Raises `ValueError` if `edge_weights` names a deleted edge |
| Raw metrics without a definition (loaded from a `.scgraph` file or OSMnx), plus `weighted_sum_of` and `edge_weight_fn` metrics depending on them | Removed, with one `UserWarning` that gives their names | Never: the caller creates them again with `create_metric` |
| The elevations, and each metric whose `edge_weight_fn` read them | Removed, with a `UserWarning` | Never: the caller calls `add_elevations` again, then creates the metrics again |

An edit method of a `GeoGraph` invalidates cached weights and removes raw metrics at the call: `add_coord_node` or `remove_edge` (when the edge existed), for example. An edit made on `graph_object` directly is found later:

| Change | How scgraph finds it |
| :--- | :--- |
| A call of `add_node`, `remove_node`, `add_edge` or `remove_edge` on `graph_object` | Each `Graph` counts its edits (`_edit_count`). The geograph compares this count at the next read of the edges or of the metrics |
| A write into `graph_object.graph[u][v]` of a pure-Python graph | `create_metric` and `save_as_scgraph` count the edges, and raise a `ValueError` when the count changed |
| A new weight on an existing edge, written into `graph_object.graph[u][v]` | scgraph does not find it, because the count of the edges stays the same |
| A write into `graph_object.graph[u][v]` in the C++ build | Changes nothing in the graph, because `graph_object.graph` is a read-only view (`NodeEdges`) that builds a dict for node `u` on read |

A query does not count the edges, because the count reads every node.

### What an Algorithm Takes and Returns

An algorithm takes its origin and its destination in one of three forms:
* one node id: `int`;
* a set of candidate node ids: `set[int]`;
* a dictionary of start distances: `dict[int, float]`. A query from a point uses it, with one entry for each node that the point is connected to.

A node id is an `int`, or an integer with `__index__` such as a numpy integer. The C++ extension also takes a `frozenset` as a set. Pure Python refuses it with a `TypeError`.

An algorithm returns a dictionary:
```python
{"path": [node_0, node_1, ...], "weight": total_path_weight}
```

### Trees and Hierarchies

Three algorithms of `Graph` prepare a structure once and then answer queries from it:

* **`cached_shortest_path`**: `get_shortest_path_tree(origin_id)` runs Dijkstra from one origin to every node. `get_tree_path` reads one path from that tree. `cached_shortest_path` keeps the tree of each origin, so a second query from the same origin runs no search. On a reduced graph, it builds the tree on the kept graph of the first level (section 4).
* **`contraction_hierarchy`**: `create_contraction_hierarchy()` configures and optionally builds a read-only `CHGraph` and stores it on the graph. The preprocessing contracts the nodes in order of importance and adds shortcut edges. A query is a bidirectional Dijkstra search that only goes up in that order.
* **`tnr`**: `create_tnr_hierarchy()` configures and optionally builds a read-only `TNRGraph`. A `TNRGraph` is a `CHGraph` with a set of transit nodes (the most important nodes) and a table of the distances between them. A long query reads the table instead of searching. Each node keeps a cone: the nodes below the transit nodes that a search upward from the node reaches. The C++ build stores a distance with each node of a cone, and the pure-Python build gives the same lengths without these distances.

`CHGraph` and `TNRGraph` are read-only and expose no edit methods. Edits belong on `Graph` or `GeoGraph`, which drop built hierarchies in O(1) while keeping their declared settings (`CHSettings` / `TNRSettings`). Passing `lazy=True` records settings without building; `remove_contraction_hierarchy()` and `remove_tnr_hierarchy()` drop the hierarchy and forget its settings. `GeoGraph` exposes the same four methods with a `metric` keyword argument, keeping per-metric settings alive across edits, `reset_cache()`, and reduction rebuilds. `contraction_hierarchy` and `tnr` build their hierarchy at the first query if it does not exist. A hierarchy can be saved and loaded (`save_as_chjson` / `CHGraph.load_from_chjson`, `save_as_tnrjson` / `TNRGraph.load_from_tnrjson`).

On a reduced graph, `Graph` builds a hierarchy on the kept nodes only (section 4). It takes the kept nodes of the deepest level that keeps 32 nodes or more, or those of the first level when no deeper level keeps as many. The hierarchy numbers the kept nodes from 0, in the order of their node ids. Its `search`, its `ranks` and its saved file use these numbers, and `heuristic_fn` receives them. `contraction_hierarchy` and `tnr` translate the node ids of each query, and give the path in the node ids of the graph. The two builds can build different hierarchies that give the same lengths. Only the C++ build removes the upward edges that a route of two edges beats, and only its `TNRGraph` stores a limited count of nodes of the upward search from each node.

---

## 3. Answering a Geographic Query

`GeoGraph.get_route` takes two points and runs five steps:

```mermaid
flowchart TD
    A["1. Input Coordinates<br/>Origin & Destination (lat, lon)"] --> B["2. Network Snapping<br/>Find candidate node(s) of the chosen node modes via OrderedSnapIndex"]
    B --> C["3. Shortest Path Search<br/>Run graph algorithm on the graph of the metric"]
    C --> D["4. Path Expansion<br/>Restore compressed chain nodes if reduced"]
    D --> E["5. Output Assembly<br/>Length, weights in the metrics, legs, geometry and units"]
```

### 1. Input Coordinates
The origin and the destination are points in degrees: a pair `(latitude, longitude)`, or a dictionary with `latitude` and `longitude`. `read_query_point` (`geometry/coordinates.py`) reads and checks them for every query.

### 2. Network Snapping (`OrderedSnapIndex`)
An `OrderedSnapIndex` finds the nodes that are near a point. It is a tree of bounding boxes, with 8 children per box. The public class `scgraph.snapping.node_snapping.SnapIndex` indexes the points of a caller. It also takes points in a scattered order: it sorts a copy of them along a Hilbert curve.

**The node modes.** By default, a query point snaps to its closest road node when the geograph has roads, and to its closest node otherwise. A geograph has roads when one of its nodes has the node mode `road`. With roads, a query point also snaps to a node of the node mode `None`: a node that `add_coord_node` added without `node_mode`. So a default query can start at a node that the user added.

`snap_to_node_modes` lists the node modes that a query point may snap to, in place of this default.

**The travel profile.** A query of a travel profile snaps to a node with an edge that leaves it and is open to the travel profile.

**The indexes.** The geograph has one `OrderedSnapIndex` of all its nodes. It builds one more `OrderedSnapIndex` for each node mode, at the first query that snaps to this node mode. A query point snaps to the closest node among the indexes of its node modes. The nodes of a network file are sorted by node mode, so the index of a node mode reads the points of its nodes in the file.

`scgraph/snapping/node_snapping.py` holds these indexes and gives the index of a query. Its docstring gives an example with real values.

**The nodes.** The options `origin_snap_type` and `destination_snap_type` choose the nodes that each point is connected to, among the nodes of these node modes:
* `'closest'`: the closest node.
* `'quadrant'`: the closest node in each of the four quadrants around the point.
* `'all'`: every node within `snap_lat_lon_bound` degrees of latitude and of longitude of the point. If there is none, the closest node.

**A junction with several nodes.** A query point that is connected to one node of a junction is connected to each of them, at the same distance (`connect_to_nodes_of_junctions` in `scgraph/network_model/turn_restrictions.py`). So a route may end at any node of the junction. The same module says why this is also right for a route that starts there.

**The off-graph legs.** With `'quadrant'` or `'all'`, a point has several candidate nodes. The search multiplies the km of each off-graph leg by `snap_circuity` (by default, the `default_snap_circuity` of the geograph). Without this penalty, a route could reach a distant node in a straight line, for example across land in a sea network, and not enter the network at a nearby node.

The result multiplies the km of each off-graph leg by `off_graph_circuity` (by default, the `default_off_graph_circuity` of the geograph), in place of the penalty. A value of `1.2` models winding streets, and `0` leaves the off-graph legs out.

In each metric, the weight of 1 km of an off-graph leg is `off_graph_weight_per_km` of the metric: 1 km in `geograph_units` for `length`. So in the search, the weight of an off-graph leg is its km times `snap_circuity` times `off_graph_weight_per_km`. The result counts it as its km times `off_graph_circuity` times `off_graph_weight_per_km`.

Example: the metric `hours` gives 1 / 30 hour to 1 km of an off-graph leg. The weight of an off-graph leg of 2 km is then 2 × 4 / 30 hour in the search, and 2 × 1 / 30 hour in the result.

### 3. Shortest Path Search
`scgraph` returns the straight line from origin to destination in two cases:
* **The network is far.** The straight line is not longer than the shortest connection of either point to the network. Both lengths include `snap_circuity`. This test compares lengths for every metric, so a metric whose off-graph legs have a weight of zero does not make every route direct.
* **The path has one node.** Example: one node is 5 km north of the origin and 5 km east of the destination, and both points snap to it. The way through this node takes no edge: it is two off-graph legs, 10 km in all. The straight line has 7.1 km. It is the third side of a triangle, so it is never longer than the two others together.
  * With the snap type `"closest"`, on a network without turn restrictions, `scgraph` knows the node of each point before the search. It compares the two nodes and runs no search.
  * In the other cases, a point has several candidate nodes, and the search chooses between them. `scgraph` then counts the nodes of the path that the search returns.

The selected algorithm (default: `bidirectional_buckets`) runs from the origin candidates to the destination candidates:
* The search runs on the graph of the metric and of the travel profile of the query: `get_graph_object(metric, travel_profile)`. It reads the `search_graph` of this graph: the reduced graph if `create_reduction()` is active, the original graph otherwise.
* No search takes a closed edge. When every route needs one, the search raises `PathNotFoundError`.
* `dijkstra_buckets` and `bidirectional_buckets` group nodes into a ring of distance buckets instead of a priority queue (Dial's algorithm). [`scgraph/cpp/src/bucket_ring.hpp`](scgraph/cpp/src/bucket_ring.hpp) explains the bucket width, the ring size and the search steps; `scgraph/search/graph.py` is the pure-Python version.
* `a_star` uses a distance to the destination as a lower bound. The argument `heuristic_fn` is the function that gives this distance:
  * With `heuristic_fn=geograph.haversine`, the bound is the great-circle distance. The search computes it from the coordinates in radians, which the `GeoGraph` keeps.
  * With `heuristic_fn=geograph.cheap_ruler`, the bound is the distance that `cheap_ruler` returns.
  * For a metric other than `length`, the `GeoGraph` multiplies each of these two bounds by the smallest weight that the metric gives to 1 km of an open edge (`min_weight_per_length_unit`). The weight of a route of `d` km is at least `d` times this value, so the bound stays below the real weight.
  * Another heuristic function is used as it is.
  * The search stops when, for the node taken from the queue, the distance from the origin plus the lower bound reaches the length of the best route found. With more than 4 destination candidates, it computes no lower bound and works as Dijkstra does.
* A search counts its node scans. A node scan is one pass over the edges of one node. When the search ends, it stores the count for its thread (`guides/routing.md`, *Logging*; `_last_search_in_thread` in Python, `tl_node_scans` in C++). `GeoGraph.get_route` reads it for its DEBUG record.

**Pareto routes.** `GeoGraph.get_pareto_routes` runs the steps 1, 2 and 5 with the closest node of each point. Its step 3 is one search for every Pareto route, in the kernel `find_pareto_paths`. [`scgraph/cpp/src/pareto_paths.hpp`](scgraph/cpp/src/pareto_paths.hpp) explains it, and `scgraph/search/pareto_paths.py` is its pure-Python version. On a trip between continents, this search can make more labels than `max_search_labels`, and stop before the slow and cheap routes. The function `find_pareto_paths_gap_by_gap` then goes on, if the query has two metrics, a `dominance_tolerance` above 0 and no `max_routes`. It finds a few routes far from each other, and searches each gap between two of them ([`scgraph/cpp/src/pareto_gaps.hpp`](scgraph/cpp/src/pareto_gaps.hpp) explains it with an example). On a geograph that is not reduced, the kernel reads the arrays of the edges of the geograph and the weights of the metrics. On a reduced geograph, the search runs on the graph of the kept nodes of the reduction (`find_pareto_paths_on_reduction`, explained in [`scgraph/cpp/src/kept_node_graph.hpp`](scgraph/cpp/src/kept_node_graph.hpp)). It returns the same Pareto routes, with fewer labels. When an origin node and a destination node are in one chain, or when the reduction holds the lengths alone (no metric other than `length` and its plain sums), the search runs on the edges of the geograph.

### 4. Path Expansion
If the search ran on a reduced graph, `run_with_reduced` replaces each contracted edge of the path by the nodes of its chain.

### 5. Length, Weights and Coordinates of the Result
* **Length**: `length` is the length of the route in `output_length_units`, for every metric: the lengths of its edges, plus the two off-graph legs times `off_graph_circuity`. For the metric `length`, the search returns this value with the search penalty, and the penalty is removed. For another metric, `get_path_weight` adds the lengths of the edges of the path.
* **Weights**: `metric_weights` gives the weight of the route in each metric, `length` first: the weights of its edges, plus the two off-graph legs. `metric_weights["length"]` is `length`. The weight in the metric of the query is the value that the search returned, without the search penalty.
* **Points**: The `coordinate_path` is built from `nodes` and `intermediate_nodes`. The points of a route are the points of its legs, one leg after the other. A point is a tuple, which no one can change, so the route holds the tuples of its legs. The routes of `get_pareto_routes` hold one tuple for each point, also when many routes take the same road. Another format of `output_coordinate_path` makes new points for each list.
* **Legs**: With `output_legs=True`, the geograph cuts the edges of the path where the edge mode of their class changes. Each part is a leg, with its length, its weights and its length on each class. Its `edge_mode` is the edge mode of its edges.
  * One off-graph leg comes before the first leg, and one after the last leg: their `edge_mode` is `off_graph`. The sum of the lengths of the legs is `length`, and the sum of their weights is `metric_weights`.
  * `edge_modes` lists the edge modes of the route, each one once, in the order in which the route first takes them. The off-graph legs have no edge, so `off_graph` is not in this list.
  * `transfers` lists the transfers of the route, each with its node id and its node mode. The two nodes where an off-graph leg meets the network are not transfers.

---

## 4. Graph Reduction

Graph reduction hides the nodes that a search can skip, and joins the nodes that are left by contracted edges. A contracted edge has the length of the shortest route through the hidden nodes. A search then visits fewer nodes, and every route keeps its exact length. The simplest reduced node is a pass-through node. It offers no choice: a route that enters it can only go on to one other node.

`scgraph` has two reductions, for two moments:

```mermaid
flowchart TD
    subgraph BuildTime["Pipeline Assembly (Static Contraction)"]
        A["Flat CSR Arrays"] --> B["assembly.contract_chains"]
        B --> C["Contracted CSR Graph & Aggregated Polyline Shapes"]
        C --> D["Binary .scgraph Network File"]
    end
    subgraph QueryTime["Interactive Routing (Dynamic Reduction)"]
        E["Loaded GeoGraph / Graph"] --> F["Graph.create_reduction() / GraphReducer"]
        F --> G["Dual-Sided Boundary Connections & O(1) Chain Lookups"]
        G --> H["@Graph.algorithm / run_with_reduced"]
    end
```

### Reduction of a Loaded Graph (`GraphReducer`)

The code, the tests and the documents use these words for a reduction, each with one meaning:

| Word | Meaning |
|---|---|
| Reduced node, kept node | A node that the reduction rule marked, and a node that it did not mark. A search visits kept nodes only |
| Chain | A group of reduced nodes joined by edges |
| Boundary node of a chain | A kept node with an edge to or from the chain. An inbound node has an edge into the chain, and an outbound node has an edge from it |
| Contracted edge | An edge between two kept nodes that stands for the shortest route between them through reduced nodes. In the zones of a network (section 7, *Zones File*), its weight in a metric is at most the weight of this route |
| Hidden nodes of an edge | The reduced nodes of the route that a contracted edge stands for |
| Route to the boundary | A route that joins a reduced node to a boundary node of its chain, through reduced nodes only |
| Extra edges | The edges that the reduction of a node adds to the reduced graph: its missing edges between neighbors minus its own edges |
| Level, higher level | One reduction. The first level reduces the graph. A higher level reduces the kept graph of the level below: the second level reduces the kept graph of the first level, and so on |
| Kept graph, kept id | The graph of the K kept nodes of one level, with the edges of the reduced graph between them. Its node ids, the kept ids, go from 0 to K-1 in the order of the node ids of the level |
| Dominates | A route dominates another route between the same two nodes when it is not above the other route in any metric, and below it in one |

`graph.create_reduction(iterations=-1, *, reduction_rule="star_mesh", level_count=1, max_node_count_of_chain="auto", routes_to_the_boundary="auto", max_edge_count_of_node_to_remove_beaten_edges="auto", lazy=False)` reduces a `Graph` in memory (`remove_reduction()` disables the reduction):

1. **Mark the nodes to hide**: A reduction rule marks them, and `reduction_rule` names it. `scgraph/search/reduction_rules.py` (and `scgraph/cpp/src/reduction_rules.hpp`) defines every reduction rule and its node tests, with examples. Each reduction rule gives one test of one node or more. The passes run the first test in two stages (stage 1 in windows on several threads in C++, stage 2 over all nodes), then run each later test over all unmarked nodes on one thread (`scgraph/search/node_marking.py`).

   | `reduction_rule` | The nodes that it hides | Its test |
   |---|---|---|
   | `"star_mesh"`, the default | A node whose hiding adds no more edges than it removes. An edge that already joins two of its neighbors is not a new edge | `has_no_more_missing_edges_than_edges` |
   | `"star_triangle"` | A node whose neighbors can be joined by no more edges than the node has. A node with edges both ways to three other nodes is reduced: its star of edges becomes a triangle between its neighbors. A node with four is kept | `has_no_more_new_edges_than_edges` |
   | `"pass_through"` | A pass-through node. Release 3.6 hid these nodes, in another order | `is_pass_through_node` |

   A pass-through node passes the star-triangle test, and a node that passes the star-triangle test passes the star-mesh test. So, of these three reduction rules, `"star_mesh"` usually hides the most nodes, and `"pass_through"` the fewest.
2. **Group them into chains**: A chain is a group of reduced nodes joined by edges. `reduced_node_chain_ids` gives the chain of each node. Each reduction rule keeps a node whose mark would make a chain of more than `max_node_count_of_chain` nodes. A union-find counts the nodes of each chain while the reduction rule marks the nodes (`scgraph/cpp/src/node_counts_of_chains.hpp`).
3. **Build the reduction**: The function `build_graph_reduction` computes two kinds of edges for each chain.
   * **Contracted edges**: A boundary node of a chain is a kept node with an edge to or from the chain. The kernel adds one contracted edge between two boundary nodes when a route joins them through the chain. The weight of the edge is the length of the shortest such route.
   * **Routes to the boundary**: A search visits kept nodes only. So a query that starts or ends at a reduced node must first reach the kept nodes around its chain. A route to the boundary joins a reduced node of the chain to one of its boundary nodes, through reduced nodes only.

   Example: the edges 0-4, 4-5 and 5-1 go both ways, with the weights 2, 3 and 4. Nodes 4 and 5 are reduced. They form one chain, and its boundary nodes are 0 and 1. The contracted edge from node 0 to node 1 has the weight 2 + 3 + 4 = 9. Node 4 has two routes to the boundary: one to node 0, of weight 2, and one to node 1, of weight 7.

   The result is a reduction. A reduction is one object that holds these edges in arrays. The graph reads it for its searches. `scgraph/cpp/src/graph_reduction.hpp` explains the arrays and the searches that build them.

   A level can omit its routes to the boundary. They are most of its edges, so the level then uses less memory. A query finds the routes that it needs with a search in the chain (`scgraph/cpp/src/searches_in_chain.hpp`).
   * The setting `routes_to_the_boundary` gives each level `"stored"`, `"searched"` or `"auto"`. The docstring of `Graph.create_reduction` gives the rule of `"auto"`.
   * The kernel `build_graph_reduction` applies the rule. Its caller passes the value of the level, and tells whether the level is a higher level (`is_higher_level`). The kernel knows the count of metrics.
   * The pure-Python kernel always stores the routes.
   * `reduced_graph_connections` reads stored routes. On a level without them, the C++ graph builds a second reduction with stored routes at the first read.
4. **Add higher levels (`level_count` above 1, or `"auto"`)**: Steps 1 to 3 are the first level. The graph of the second level is the kept graph of the first level. Of several edges between two kept nodes, the kept graph keeps the one with the smallest weight. `create_reduction()` reduces this graph in the same way, with tests that accept extra edges: `has_no_more_extra_edges_than` with a bound that doubles from 1 to 1,024, then `has_neighbor`. The third level reduces the kept graph of the second level, and so on. A level is added only when the level below keeps more nodes than one chain of the new level can contain, and when the tests mark at least one node. A level also removes beaten edges through kept nodes that have at most `max_edge_count_of_node_to_remove_beaten_edges` outgoing edges (with `"auto"`, `0` at the first level and `256` at every higher level). A beaten edge joins two of its kept nodes, and a route of two edges through a third kept node is shorter (`scgraph/cpp/src/graph_reduction.hpp`, *BEATEN EDGES*).

   `level_count` is the largest count of levels: an integer from 1 to 16, or `"auto"`. With an integer, `create_reduction()` adds levels until it reaches this count, or until it cannot add a level. With `"auto"`, it also stops when the tests of a new level mark fewer than 30 % of the nodes of its graph, or when this graph has 3 times the chain limit of the new level or fewer nodes. It builds 16 levels at most (`MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL`, `MIN_CHAINS_FOR_AUTO_LEVEL` and `MAX_LEVEL_COUNT` in `scgraph/search/reduction_rules.py`).
   `max_node_count_of_chain="auto"` gives one chain limit to each level (`_get_auto_max_node_count_of_chain` in `scgraph/search/graph_utils.py`): 256 with 1 or 2 levels; 64, then 128 and 128 with 3 levels; 64 at every level with 4 levels or more, and with `level_count="auto"`.
5. **Answer a query (`run_with_reduced`)**:
   * **Both ends outside chains**: a built-in algorithm searches the kept graph. With several levels, it searches the kept graph of the last level.
   * **Origin inside a chain**: the origin becomes a dictionary of distances to the boundary nodes of its chain.
   * **Destination inside a chain**: the destination becomes a dictionary of distances from the boundary nodes of its chain.
   * **Both ends inside the same chain**: the pure-Python build runs Dijkstra on the graph of the level. The C++ build runs Dijkstra on the reduced nodes of the chain and the search on the kept graph, and keeps the shorter route.
   * **Higher levels**: after it replaces the reduced ends, `run_with_reduced` gives the ends in kept ids to the graph of the next level, and calls itself on it with the same algorithm. It goes down to the last level.
   * **Path expansion**: each level gives the node ids of the kept ids of the path, and replaces each contracted edge by its hidden nodes.

   [`scgraph/cpp/src/reduced_query.hpp`](scgraph/cpp/src/reduced_query.hpp) explains these steps, with an example on one level and on two levels.

`iterations=-1`, the default, repeats the passes until a pass marks no new node. `iterations=1` runs one pass.

The kernel `build_graph_reduction` is the function that builds a reduction, in C++ and in pure Python. It builds a reduction for one metric or for several. An edge of a reduction is one route, with one weight for each metric. Two nodes keep every route that no other route dominates (*Dominates* in the table above). Of several routes with the same weights, the kernel keeps one. `Graph.create_reduction` calls the kernel with the weights of the graph as its one metric. The internal method `Graph._reduce_with(reduction, metric_id)` makes a graph read a reduction that was built elsewhere, with the weights of one of its metrics. Several graphs can read one reduction, and the C++ build copies no array. A reduction is never changed. An edit of a graph drops the built reduction. The graph keeps its `ReductionSettings`, the saved arguments of `create_reduction()` (`scgraph/search/graph_utils.py`). The next search or `prepare()` that needs the reduction builds it again.

The constructor of `GeoGraph` calls `GeoGraph.create_reduction(lazy=True)`, so every loader records the default reduction. This call records the reduction rule and the iterations, and builds nothing. `remove_reduction()` after the load drops it. The first query or `prepare()` that needs the reduction builds one reduction for every metric of the geograph (section 2, *Classes and Metrics*). So a user who creates metrics after the load pays one build. The reduction rule runs once, because every reduction rule reads the edges and not the weights. The kernel then runs once, with the weights of `length` and of each metric that is not a plain sum. A plain sum is a metric that `create_metric` made with `weighted_sum_of` and without `edge_weights`, while each metric that it names keeps its weights. `graph_object` and the graph of each metric read this reduction with the weights of their metric. The graph of a plain sum reads the same arrays, with one array of weights for each reduced graph: the same sum of the weights of the metrics that it names. Called without `lazy=True`, `create_reduction()` builds the reduction at the call.

With the C++ extension, the star-mesh rule and the build of its reduction run on several threads. `scgraph/cpp/src/tasks_on_threads.hpp` explains how many threads a kernel uses, and why its result does not depend on their count.

#### Where the Code Is

Each row of the table names a part of the reduction. It gives the functions of this part in the Python build and in the C++ build, and the test to run first after a change. A star (*) marks two functions that do the same work under different names in the two builds.

| Part | Python | C++ | Test to run first |
|---|---|---|---|
| The check of the settings | `graph_utils.read_reduction_settings` | The binding calls the Python function (`read_reduction_settings` in `bindings/graph_bindings.cpp`) | `test/61` |
| The marks | `search/node_marking.mark_reduced_nodes`, with the tests of `search/reduction_rules.py` | `mark_reduced_nodes` in `node_marking.hpp`, with the tests of `reduction_rules.hpp` | `test_dual_sided_reduction_parity_marnet` in `test/41` |
| The build of a level | `GraphReducer._ensure_reduction` (*), `_build_reduction_from_marks`, `search/graph_reduction.build_graph_reduction` | `GraphReducer::build_configured_reduction` (*), `build_reduction_from_marks`, `build_graph_reduction` in `graph_reduction.cpp` | The general test of `test/33` |
| The form of a level (the rule of `"auto"`) | None: the pure-Python kernel stores every route | `should_omit_routes_to_the_boundary` and `should_store_routes_to_the_boundary` in `graph_reduction.cpp` | `test_routes_to_the_boundary_chooses_the_form_of_each_level` in `test/43` |
| The kept graph and the higher levels | `GraphReducer._ensure_kept_graph`, `_add_second_level`, `_add_second_level_marked_by`; `GeoGraphReduction._add_higher_levels` for a geograph | `GraphReducer::ensure_kept_graph`, `build_configured_reduction`, `add_second_level`, `add_second_level_marked_by` | The cases "two levels" of the general test of `test/33` |
| The beaten edges of a higher level | `search/graph_reduction._remove_beaten_edges_from_reduction` | `remove_beaten_edges_from_reduction` in `graph_reduction.cpp` | The case "two levels, stored" of the general test of `test/33` |
| A query at a reduced node | `GraphReducer.run_with_reduced` (*) | `run_reduced_entries` (*) in `reduced_query.hpp`, called by `Graph::run_on_reduced_graph` in `graph.cpp`; `find_routes_to_the_boundary` in `searches_in_chain.cpp` | The general test of `test/33` |
| The expansion of a path | `GraphReducer.expand_path`, `_find_hidden_nodes` (*) | `GraphReducer::expand_path`, `hidden_nodes` (*) | The general test of `test/33` |
| What a reduction has built | `graph_reducer.build_reduction_level_statistics` | The binding calls the Python function | `test/43`, `test/68` |
| The reduction of a geograph | `GeoGraphReduction._build_reduction` in `geograph_reduction.py` | It calls the kernel of the build | `test/62` |

When a metric is created, created again or removed, the reduction no longer fits the metrics of the geograph. The next query builds it again for the new list, with the marks of the reduction rule that the geograph kept: no reduction rule runs. A plain sum needs no new reduction. An edit drops the reduction and the marks, and the next query runs the reduction rule again. The docstring of [`geograph_reduction.py`](scgraph/geographs/geograph_reduction.py) explains the reduction of a geograph, with an example.

---

### Static CSR Contraction (`assembly.contract_chains`)

`contract_chains` works on the CSR arrays of a build:
* It takes `(node_first_edge_ids, edge_destination_node_ids, weights, node_mode_ids, max_km_between_nodes, edge_class_ids, kept_node_flags)` and returns a `ContractedGraph` namedtuple:
  * `kept`: the ids of the kept nodes.
  * `node_first_edge_ids`, `edge_destination_node_ids`, `weights`: the contracted edges, as CSR arrays of the kept nodes.
  * `member_offsets`, `members`: the ids of the input edges that each contracted edge replaces.
* `node_mode_ids` is optional. A chain is never contracted across two node modes.
* `edge_class_ids` is optional: the class of each edge. The header of `scgraph/network_assembly/assembly.py` gives its rule.
* `max_km_between_nodes` cuts a chain into pieces of about that length (default: no cut).
* `kept_node_flags` is optional: one byte for each node. A node with a byte other than 0 is never removed. `contract_chains_of_graph` flags the nodes of each junction that has several nodes, so that no edge is merged through such a junction.
* A piece that would create a self-loop or a duplicate edge is split at its midpoint. So the node that the build put in the middle of a split edge is kept (the guide [Network Pipelines](scgraph/pipelines/README.md#2-reading-and-cutting-the-ways), step 2).
* `build_chain_shapes` gives each contracted edge the shape points of its members.

---

## 5. Adding an Algorithm

The decorator `@Graph.algorithm` wraps an algorithm for graph reduction. With `name="my_search"`, it also adds the function to `Graph` as the method `my_search`:

```python
from scgraph import Graph

@Graph.algorithm(bidirectional=False, name="my_search")
def my_search(graph, origin_id, destination_id, **kwargs):
    # graph.search_graph is the graph to search (reduced or not)
    adjacency = graph.search_graph
    # adjacency[u] gives the edges of node u as a dict {v: weight}. A loop reads it once:
    # for v, weight in adjacency[u].items(): ...

    # origin_id and destination_id take the forms of "What an Algorithm Takes
    # and Returns" (section 2)
    ...
    return {"path": [origin_id, ..., destination_id], "weight": total_weight}
```

### What the Decorator Does
* **On a reduced graph**: It replaces an end inside a chain by a dictionary of distances to the boundary nodes. It runs the function on `search_graph`. It then expands the returned path to the original nodes.
* **With `bidirectional=True`**: The function can also read `graph.search_inverse_graph`.
* **On a graph with higher levels** (section 4, step 4): It runs the function on the graph of the last level. The argument `graph` is then that graph, and `graph.search_graph` is its reduced graph. The nodes of this graph are the kept ids of the level below, from 0 to K-1. The decorator gives the origin and the destination in these ids, and returns the path in the node ids of the caller's graph. A function that reads node ids from another argument, such as a list of distances by node id, sets `uses_caller_graph=True`.
* **The built-in algorithms**: They search the kept graph of the last level, not `search_graph`. `cached_shortest_path` searches the kept graph of the first level. `contraction_hierarchy` and `tnr` search the hierarchy of the deepest level that keeps 32 nodes or more.
* **With `uses_caller_graph=True`**: It runs the function on the caller's graph at the first reduction level, and `graph` is always the caller's graph. A function needs this option when it reads data owned by the caller's graph, such as a custom attribute.
* **On a graph that is not reduced**: It calls the function directly.

---

## 6. Caches and Invalidation

`scgraph` keeps caches in memory, for one process, and on disk.

```mermaid
flowchart TD
    subgraph RAM["In-Memory Caches of a Graph (settings kept)"]
        T["Shortest Path Trees<br/>cached_shortest_path"]
        R["Built Reduction<br/>reduced_graph / reduced_inverse_graph"]
        H["Built Hierarchies<br/>CHGraph / TNRGraph"]
    end
    subgraph GEO["In-Memory Caches of a GeoGraph (settings and raw data kept)"]
        S["OrderedSnapIndex of all nodes and per node mode,<br/>Radian Coordinates"]
        W["Edge arrays, class ids, recomputable metric weights,<br/>shared reduction, one Graph per metric"]
    end
    subgraph Triggers["Invalidation Triggers"]
        M["Graph Edits<br/>add_node, add_edge, remove_node, remove_edge"]
        CG["graph.reset_cache()"]
        CGEO["geograph.reset_cache()"]
    end
    N["Node Edits<br/>add_coord_node, remove_node"]
    M --> CG
    CG --> RAM
    CGEO --> CG
    CGEO --> GEO
    M --> W
    N --> S
```

### Caches in Memory

**Of a `Graph`.** A cache of a graph holds a structure that the graph built from its edges. `reset_cache(targets=None)` clears the caches of the list below. It keeps the settings that `create_reduction()`, `create_contraction_hierarchy()` and `create_tnr_hierarchy()` saved. The classes `ReductionSettings`, `CHSettings` and `TNRSettings` hold these settings. `add_node`, `remove_node`, `add_edge` and `remove_edge` call `reset_cache()`:
* the shortest path trees of `cached_shortest_path`. On a reduced graph, the graph keeps trees of the kept graph of the first level, and `get_cache()` gives them with one entry for each node;
* the reduction that the graph reads, with the reduced graphs, the chains and the connections built from it;
* the kept graph of the reduction, its inverse, and the maps between node ids and kept ids. The first search or the build of a higher level builds the kept graph and the maps. The first bidirectional search builds the inverse. The kept graph holds a copy of the edges of the reduced graph between kept nodes;
* the graph of the next level (`_second_level_graph`), with its own reduction and its own caches, and so on for each higher level;
* in the C++ build, the second reduction with stored routes. A level without stored routes builds it at the first read of `reduced_graph_connections` or `reduced_inverse_graph_connections`;
* in the C++ build, the hidden nodes of the kept edges that the searches found on a level without stored routes;
* the hierarchies (`CHGraph` and `TNRGraph`);
* the solver of bmsspy that `bmssp` builds. It holds its own copy of the searched graph (the kept graph of the deepest level on a reduced graph). The pure-Python `reset_cache()` drops it. The C++ `reset_cache()` does not: the C++ build keeps it until the next call of `bmssp` after a change of the graph, or until the graph is deleted;
* the largest edge weight and the bucket width.

`reset_cache()` drops the kept graph, the higher levels and the second reduction with the reduction. An edit and `reset_cache()` drop `inverse_graph`, and the next read builds it again. The argument `targets` lists the caches to clear, with values from `{"reduction", "hierarchy", "shortest_path_trees"}`. A clear of `"reduction"` also clears `"hierarchy"` and `"shortest_path_trees"`. A configured structure is a reduction or a hierarchy whose settings the graph saved. `graph.prepare(targets=None)` builds at once each configured structure that is not built. Its argument `targets` takes values from `{"reduction", "hierarchy"}`. Preparing `"hierarchy"` prepares `"reduction"` first.

**Of a thread, in the C++ build.** Each thread keeps the rings of `dijkstra_buckets` and `bidirectional_buckets` after a query ([`scgraph/cpp/src/bucket_ring.hpp`](scgraph/cpp/src/bucket_ring.hpp)). A ring is the list of buckets that a search reuses in turn, with up to 65,536 buckets, so that the next bucket search does not allocate them again. They are freed when the thread ends.

**Of a `GeoGraph`.** A `GeoGraph` caches what it builds from its nodes and edges, listed in the table below. `geograph.reset_cache(targets=None)` clears `graph_object` caches and every built cache below when `targets` is `None`. It keeps configured settings (reduction settings, metric definitions, and per-metric hierarchy settings) and raw input data (raw metrics and loaded elevation arrays). Pass `targets` from `{"metrics", "reduction", "hierarchy", "snap_index", "shortest_path_trees"}` to clear only a subset: clearing `"metrics"` cascades to `"reduction"`, `"hierarchy"`, and `"shortest_path_trees"`; clearing `"reduction"` cascades to `"hierarchy"` and `"shortest_path_trees"`. Call `geograph.prepare(targets=None)` to build missing configured structures upfront (`targets` from `{"metrics", "reduction", "hierarchy", "snap_index"}`, in order `metrics -> reduction -> hierarchy`):

| Cache | Built | Dropped |
| :--- | :--- | :--- |
| The snapping index of every node (`snap_index`), and the coordinates in radians | At the first read of `snap_index`, or with the index of a node mode that holds every node | When the nodes change (`add_coord_node`, `remove_node`, `remove_coord_node`), or at `reset_cache()` |
| One snapping index for each node mode. A node mode that holds every node reads `snap_index` | At the first query that snaps to this node mode. The index of a query without `snap_to_node_modes` is built at the load of a network file of fewer than two travel profiles, or at `prepare(["snap_index"])` | With `snap_index` |
| On a geograph of two travel profiles or more, one snapping index for each node mode and each travel profile | At the first query of this travel profile that snaps to this node mode | With `snap_index`, and at an edit of the edges |
| The edges (`node_first_edge_ids`, `edge_destination_node_ids`, lengths) | At the first read of an edge or of a metric | At an edit of the geograph, at the first read after an edit of `graph_object`, or at `reset_cache()` |
| The id of the class of each edge, by edge id | At the load of a network file with classes, or at the first call that needs the array (`create_metric` from weights per km, `save_as_scgraph`) | With the edges |
| The computed weights of a metric created by `create_metric()` | At `create_metric(..., lazy=False)`, at `prepare(["metrics"])`, or at the next read | At an edit of the network or at `reset_cache()`. Its saved definition (`MetricDefinition`) stays so it recomputes lazily |
| The ratio `min_weight_per_length_unit` of a metric: the smallest weight of one unit of length | At the first A* search by this metric | At an edit, at `reset_cache()`, or with the record of the metric |
| The record of `length` | At the first read of `length` | When `graph_object` or `geograph_units` changes |
| On a geograph of two travel profiles or more, the record of each metric for a travel profile, `length` included | At the first query of this travel profile, for every metric, or at `prepare(travel_profiles=[name])` | At an edit, at `reset_cache()`, and when `create_metric`, `remove_metric` or `add_elevations` changes the metric or a metric that it reads. Its `Graph` is dropped with the `Graph` of each metric |
| `geokdtree` (`_geokdtree`) | At the first read of `geokdtree` | With `snap_index`, when its setter gets `None` |
| The `Graph` of each metric other than `length`, with its trees and its hierarchies | At the first query by this metric, at `prepare(["reduction"])` when a reduction is active, or at `prepare(["hierarchy"])` when a hierarchy is configured for that metric | At an edit of the network, at `reset_cache()`, at `remove_metric`, when `create_metric` replaces the metric, or when the shared reduction changes. Per-metric hierarchy settings stay alive across rebuilds until `remove_*_hierarchy()` or `remove_metric()` |
| The graph of the kept nodes of the reduction (`TravelProfileNetwork.kept_node_graph`), which `get_pareto_routes` reads | At the first `get_pareto_routes` on a reduced geograph | With the reduction of the geograph (`_drop_reduction`) |
| The reduction of each travel profile (`TravelProfileNetwork.reduction`), which the graph of each metric reads (section 4). A geograph of fewer than two travel profiles has one, which `graph_object` reads | At `create_reduction()`, at `prepare(["reduction"])`, or at the first query after `create_reduction(lazy=True)`, which every loader calls by default. Again at the first query or `prepare()` after a change of the metrics other than plain sums, after an edit, or after `reset_cache()` | At an edit, at `reset_cache()`, at `graph_object.reset_cache()`, at `remove_reduction()`, or at `create_reduction()` with other settings. A new build replaces it and drops the metric graphs so it leaves memory |

**Of the validation cases.** `_read_all_cases`, in `step4_validation_cases/validation.py`, reads the files `cases/*.csv` once in a process and keeps their cases.

### Persistent Filesystem Cache (`SCGRAPH_CACHE_DIR`)

scgraph keeps the networks that it builds or downloads in a cache directory (default on Linux: `~/.cache/scgraph`). The module `scgraph/geographs/geograph_networks.py` loads, builds, lists and clears the networks of scgraph, and downloads the file of a network of a network release into the cache. The module `scgraph/network_distribution/built_in_geographs.py` downloads the seven networks of release 3.6.0 and warns that they are deprecated. `geograph_networks.py` converts each one. The module `scgraph/network_distribution/cache_directory.py` holds the names of the folders below, the read and the write of `cache.json`, and the guard that refuses a save into `networks/`. The cache directory holds:
* **Built networks**: `networks/<name>/<region>/<content_sha256>.scgraph` next to a `cache.json` that names the file and gives the download time. A build of several regions has the folder `regions_<digest of the regions>` in place of `<region>`. A build with options has one more folder, `options_<digest of the options>`, and the header of its file holds the options. The folder `networks/` holds a `CACHEDIR.TAG` file, so a backup tool can leave it out. A save also reads this tag: `save_as_scgraph` and `save_as_graphjson` refuse a file under a folder `networks/` that holds it.
* **Built-in networks**: `<name>.graphjson` is a built-in network of release 3.6.0 that `load_geograph` downloaded. `<name>.scgraph` is its conversion, which the first load writes and later loads read. A damaged conversion is made again from the `.graphjson`.
* **Network Releases**: `releases/<tag>/<name>.scgraph` is a network file that `load_geograph` downloaded from the network release `<tag>`, and `<name>.no_shapes.scgraph` is the same network without edge shapes. A file gets this name only after its content is checked, so a later load does not check it again. The guide [scgraph/pipelines/README.md](scgraph/pipelines/README.md), Part 4, shows the steps of a load. `releases/<tag>/<name>.zones/` holds the zones that an area or a route needed (section 7, *Zones File*): the file `index`, and one file for each downloaded block.
* **Atomic Writes**: A build writes into its work folder: `.work/<name>.<region>` of the cache directory, or the `work_dir` of the caller. The name of this folder is the path of the network in `networks/`, with a dot between its parts, also for a build with options. It then moves the finished `.scgraph` file into the cache.
  * The file arrives beside its final place and takes its name in one step. `cache.json` is written the same way, after the file. `cache.json` therefore always names a whole file.
  * A build that succeeds removes its work folder. A build that fails keeps its work folder, with the downloaded sources. The next build resumes from it, and `rebuild=True` empties it first.
  * One build of a network runs at a time. The build locks the file `networks/.<name>.<region>.lock`, and a second build of the same network raises a `RuntimeError`. A build in a `work_dir` of the caller also locks the file `scgraph_work.lock` of this folder. The system frees the lock of a process that dies.
  * The work folder holds `scgraph_work.json`: the pipeline, its `PIPELINE_VERSION`, the regions, the options and the version of scgraph. When `scgraph_work.json` gives other values, a build does not reuse the files, which may follow old rules. It empties its own folder first, and it refuses a folder that the caller gave until the caller passes `rebuild=True`. It always refuses a folder of the caller that holds files but no `scgraph_work.json`. The other files of the folder are the downloaded sources (`sources/`) and the files of the steps, such as `ways.done` of the OpenStreetMap pipelines.
* **Elevation tiles**: `elevation/skadi/<tile>.hgt.gz` is an elevation tile that `add_elevations` downloaded, such as `N19W100.hgt.gz`. A later call reads it from there. `clear_geograph_cache()` keeps it.
* **Offline Operation**: With `SCGRAPH_OFFLINE=1` or `offline=True`, scgraph makes no network request. It loads only what the cache holds.
* **Cache Management**: `GeoGraph.clear_geograph_cache()` removes the cached networks and the work folders. scgraph puts a `CACHEDIR.TAG` in the folders `networks/` and `releases/` when it creates them. A folder without this tag belongs to the user, and the method removes nothing in it. Every other file of the directory stays too.

---

## 7. Network File Format

A `.scgraph` file stores the edges, the node points, the metrics and the metadata of one network, in one file that loads fast. For a metric, it stores the weights, not the weights per km or the function that made them. For a metric by travel profile, it stores the weights per km. It does not store the default metric. scgraph reads and writes it with the Python standard library only.

This section specifies `format_version` 1. A file of `build_geograph` records its scgraph version in `metadata.software.scgraph`. For a version of scgraph on PyPI, this section at the git tag of that version specifies the file.

**The example.** The section follows one network near Le Havre, built with `GeoGraph(...)`, `create_metric` and `save_as_scgraph`, and read with `network_file.read`:

| Node id | Node mode | Place |
| :--- | :--- | :--- |
| 0 | road | Honfleur |
| 1 | road | Le Havre |
| 2 | road | Rouen |
| 3 | sea | the Channel |
| 4 | sea | off Le Havre |
| 5 | port | Port of Le Havre |

Five links join them, each as two edges, one each way. A `motorway` joins Rouen to Le Havre, with a shape of two points, and a `primary` road joins Le Havre to Honfleur. A `road_connector` joins Le Havre to the port, a `sea_connector` the port to the sea, and an `open_sea` lane the sea to the Channel. The metric `hours` gives 1/110 hour to a km of motorway, 1/80 to a km of other road, and 1/30 to a km of sea.

### Design Principles

1. **Mapped files**: In the C++ build, the algorithms read the edge arrays in the file mapped into memory (`mmap`), without a copy.
2. **A digest of the content**: Two builds from the same sources, with the same software on the same platform, give the same file, byte for byte. The software includes the C++ extension: a file written with the extension and a file written by the pure-Python code list the edges of a node in another order.

### Binary File Layout

All multi-byte integers are **little-endian**:

| Bytes | Size | Content |
| :--- | :--- | :--- |
| `0 .. 7` | 8 | The magic bytes `SCGRAPH1` (ASCII) |
| `8 .. 39` | 32 | The raw SHA-256 digest of bytes 40 to the end |
| `40 .. 47` | 8 | $L_H$, the length of the JSON header, as a uint64 |
| `48 .. 48 + L_H - 1` | $L_H$ | The header: UTF-8 JSON, keys sorted (`json.dumps(header, sort_keys=True)`) |
| next | 0 to 63 | Zeros, up to a multiple of 64 bytes |
| array section | variable | The arrays, each starting at a multiple of 64 bytes |

In the example, the header of 1,717 bytes ends at byte 1,764, so the arrays start at byte 1,792. `write` stores the arrays in the order of *Stored Binary Arrays*; a reader finds an array by its name and `offset`, so this order is not a rule of the format.

### Header JSON Schema

The header of the example, one line for each row:

```json
{
  "arrays": {
    "node_first_edge_ids": {"dtype": "int32", "offset": 0, "shape": [7]},
    "edge_destination_node_ids": {"dtype": "int32", "offset": 64, "shape": [10]},
    "metric_length": {"dtype": "float64", "offset": 128, "shape": [10]},
    "metric_hours": {"dtype": "float64", "offset": 256, "shape": [10]},
    "edge_class_ids": {"dtype": "uint8", "offset": 384, "shape": [10]},
    "node_points": {"dtype": "int32", "offset": 448, "shape": [6, 2]},
    "external_node_ids": {"dtype": "int32", "offset": 512, "shape": [6]},
    "edge_first_shape_point_ids": {"dtype": "int32", "offset": 576, "shape": [11]},
    "edge_has_reversed_shape": {"dtype": "uint8", "offset": 640, "shape": [10]},
    "shape_points": {"dtype": "int32", "offset": 704, "shape": [2, 2]}
  },
  "format_version": 1,
  "metadata": {
    "classes": [
      {"edge_mode": "road", "name": "motorway"},
      {"edge_mode": "road", "name": "primary"},
      {"edge_mode": "road", "name": "road_connector"},
      {"edge_mode": "sea", "name": "sea_connector"},
      {"edge_mode": "sea", "name": "open_sea"}
    ],
    "crs": "EPSG:4326",
    "metrics": [
      {"name": "length", "units": "km"},
      {"description": "Travel time.", "name": "hours", "off_graph_weight_per_km": 0.03333333333333333, "units": "h"}
    ],
    "node_modes": [
      {"name": "road", "node_count": 3, "source": "osm"},
      {"name": "sea", "node_count": 2, "source": "sea"},
      {"name": "port", "node_count": 1, "source": "ports"}
    ],
    "node_order": "hilbert",
    "pipeline": {"name": "example", "regions": ["normandy"], "version": 1},
    "sources": [
      {"credit": "© OpenStreetMap contributors", "license": "ODbL-1.0", "name": "osm"},
      {"credit": "Eurostat, SeaRoute", "license": "EUPL-1.2", "name": "sea"},
      {"credit": "NGA World Port Index", "license": "LicenseRef-US-Government-Work", "name": "ports"}
    ]
  }
}
```

The file sorts the keys by name; this block lists the arrays in the order of their bytes.

#### Header Fields Specification

| Field | Type | Description |
| :--- | :--- | :--- |
| `format_version` | `int` | `1` (see *Compatibility Between Versions*). |
| `arrays` | `dict` | Each array's `dtype`, `shape`, and byte `offset` in the array section. |
| `metadata.crs` | `str` | `EPSG:4326`. `read` and `write` refuse another value, and a header without this key. |
| `metadata.metrics` | `list[dict]` | One row for each metric, `length` first. |
| `metadata.node_order` | `str` | `"hilbert"`. `read` and `write` refuse another value, and a header without this key. |
| `metadata.node_modes` | `list[dict]` | One row for each node mode: its `name`, the `source` of its node ids, and its `node_count`. A row has `"has_turn_restrictions": true` when the node mode follows turn restrictions: a junction may then have several nodes (`scgraph/network_model/turn_restrictions.py`). A row has `"edge_source"`, a source name, when the edges of the node mode come from another source than its node ids: the row of `airport` has `"edge_source": "flights"`. |
| `metadata.default_off_graph_circuity`, `metadata.default_snap_circuity` | `float` | The two circuity defaults of the `GeoGraph` that `save_as_scgraph` saved. A file without them (a file of a pipeline) loads with the defaults of the constructor, 1 and 4. |
| `metadata.classes` | `list[dict]` | Only with `edge_class_ids`: one row for each class, its `name` and `edge_mode`. 255 rows at most. |
| `metadata.travel_profiles` | `list[dict]` | Only with `edge_travel_profile_access`: one row for each travel profile, its `name`. 1 to 8 rows, with different names. |
| `metadata.pipeline` | `dict` | The pipeline that built the file: `name`, `regions` (a sorted list, or null for a pipeline without regions), `PIPELINE_VERSION` as `version`, and `options` when the build has some. |
| `metadata.software` | `dict` | The `scgraph` version, `backend` (`cpp` or `python`) and `platform` of the build. |
| `metadata.sources` | `list[dict]` | The sources: name, URL, digest, size, license, credit, version. |
| `metadata.description` | `str` | Optional. A text about the network. |
| `metadata.selection` | `dict` | Only in a part of a network (`GeoGraph.select`, `load_geograph` with a `bbox`, `derive_network_file`): the `node_modes`, `classes`, `bbox`, `node_modes_cut_by_bbox` and `min_node_count_of_component` of the selection, and its `travel_profiles` when it has some. A part records `parent_file_name`, the name of the file that it was cut from: the parent file of `derive_network_file`, the file that the geograph of `select` was opened from, or the file of the released network. A file of `derive_network_file` also records `parent_content_sha256`, the digest of its parent file. A part has no `description`. |

**A row of `metadata.metrics`.** It has the `name` of the metric (small letters, digits and `_`, starting with a letter), and may have a free-text `units` and `description`. The row of `length` has its `units`: `km`, `m`, `mi` or `ft`. Each other row has `off_graph_weight_per_km`, zero or more: the weight of 1 km of an off-graph leg. A metric for one travel profile, such as the hours of a truck, gives the name of this travel profile under `travel_profile`: `"truck"`. A query by this metric then takes the roads of a truck.

The row of a metric by travel profile has a `definition` in place of `off_graph_weight_per_km`, and the file has no array for this metric. The definition holds the arguments of `create_metric`: `weight_per_km`, `class_weight_per_km`, `weight_at_hub` and `off_graph_weight_per_km`, or `weighted_sum_of`. The row of a sum comes after the rows of the metrics that it names. JSON has no infinity and no key `None`. So `null` is an infinite weight, and the key `"null"` of `weight_per_km` is the edge mode `None`. An earlier version refuses a file whose definition has a new form of weight, so such a change raises `format_version`. A new argument does not (*Compatibility Between Versions*). For example, the hours of a car and of a bike, with the motorways closed to the bike:

```json
{"name": "hours", "units": "h", "definition": {
    "weight_per_km": {"road": {"car": 0.0167, "bike": 0.0667}},
    "class_weight_per_km": {"motorway": {"car": 0.0091, "bike": null}},
    "off_graph_weight_per_km": {"car": 0.0333, "bike": 0.0667}}}
```

**The node order.** The nodes are sorted by node mode, in the order of the rows of `metadata.node_modes`: this sort is a rule of the format. The nodes of the first row have the ids `0` to `node_count - 1`, and the next rows follow. `"hilbert"` orders the nodes of one node mode along a 2D Hilbert curve. `GeoGraph.select` and `GeoGraph.get_nodes` need this order: they read only the nodes near a bounding box, and not every node of the network (`scgraph.geometry.hilbert`). `read` checks the `node_order` that the header announces. It does not check that the points follow this order, because this check takes time on a large network. So a tool that writes its own file must sort the nodes. If it does not, a selection by bounding box can miss some nodes.

**One node mode.** The file has no `node_modes` only if its one node mode is the row with `name: None` and no other key.

### Stored Binary Arrays

* **point**: one `(latitude, longitude)` tuple, its two coordinates.
* **node**: a vertex of the graph, from `0` to $N - 1$, at a point.
* **edge id**: the position of an edge in `edge_destination_node_ids`, from `0` to $M - 1$.
* **shape points**: the $K$ points of the edges between their two nodes, which the search never visits (`GeoGraph.intermediate_nodes`). The shape of an edge is the list of its shape points.
* **reverse edge**: the reverse edge of an edge $u \to v$ is the edge $v \to u$.
* **edge with a reversed shape**: an edge $v \to u$ with at least one shape point, whose shape is the shape of its reverse edge $u \to v$ in the reverse order. Two more rules apply: $u$ is lower than $v$, and $u$ has no other edge to $v$. The file stores no shape point for an edge with a reversed shape. A reader reads the points of its reverse edge backwards.

The edges are stored by origin node, in Compressed Sparse Row (CSR) arrays. The edges of a node are consecutive, in the order that a search visits them.

The latitude comes first, as in `EPSG:4326`; `save_as_geojson` puts the longitude first, as GeoJSON does. A latitude is from -90 to 90 degrees, a longitude from -180 to 180 (`GeoGraph.validate_nodes`). A load also accepts a longitude above 180. Each array is a raw C-order buffer:

| Array | Dtype | Length | One value for each | A value |
| :--- | :--- | :--- | :--- | :--- |
| `node_first_edge_ids` | `int32` | $N + 1$ | node, and one more | The id of its first edge: the edges of node $u$ are `node_first_edge_ids[u]` to `node_first_edge_ids[u+1] - 1`. |
| `edge_destination_node_ids` | `int32` | $M$ | edge | Its end node. |
| `metric_length` | `float64` | $M$ | edge | Its length, in the `units` of `length`. |
| `metric_<name>` *(opt)* | `float64` | $M$ | edge | Its weight in the metric `<name>`, infinity if closed, never below zero or NaN. A metric with a `definition` in its row has no array. |
| `edge_class_ids` *(opt)* | `uint8` | $M$ | edge | Its class id: a row of `metadata.classes`, or 255 for no class. |
| `edge_travel_profile_access` *(opt)* | `uint8` | $M$ | edge | Its travel profile access: bit $i$ is set when the travel profile of row $i$ of `metadata.travel_profiles` may take the edge, in its direction. 255 opens it to every travel profile. With the rows `car` and `foot`, 2 is an edge open to `foot` only. |
| `edge_speed_limits_in_hundredths_of_km_per_hour` *(opt)* | `uint16` | $M$ | edge | The speed limit of the road in its direction, in hundredths of km/h: 50 km/h is 5000, and 30 mph is 4828. 0 is an edge with no known speed limit. A lower limit for some vehicles only, such as trucks, is not in the array. |
| `edge_elevation_gains_dm` *(opt)* | `uint16` | $M$ | edge | The height that it climbs along its line, in decimetres (`add_elevations`). |
| `edge_elevation_losses_dm` *(opt)* | `uint16` | $M$ | edge | The height that it descends along its line, in decimetres. |
| `edge_steepest_grades_permille` *(opt)* | `uint16` | $M$ | edge | Its steepest grade, in permille, in its direction. A file with the other elevation arrays may lack it. |
| `node_elevations_m` *(opt)* | `int16` | $N$ | node | Its elevation in metres above the EGM96 geoid (mean sea level), -32768 on a void, 0 for a node of the node mode `sea`; a port has the elevation of the closest road node, or else rail node, that its connectors join. A file holds the elevations of the nodes and the gains and losses of the edges, or none of them. |
| `node_points` | `int32` or `float64` | $N \times 2$ | node | Its latitude, then its longitude. |
| `external_node_ids` *(opt)* | `int32` or `int64` | $N$ | node | Its id outside this network, such as a 64-bit OpenStreetMap id. |
| `edge_first_shape_point_ids` *(opt)* | `int32` | $M + 1$ | edge, and one more | The id of its first shape point: edge $e$ has points `edge_first_shape_point_ids[e]` to `edge_first_shape_point_ids[e+1] - 1`. |
| `edge_has_reversed_shape` *(opt)* | `uint8` | $M$ | edge | 1 for an edge with a reversed shape, 0 for any other edge. |
| `shape_points` *(opt)* | as `node_points` | $K \times 2$ | shape point | Its latitude, then its longitude. |

* **Weights**: `read` refuses weights of another dtype than `float64`.
* **`edge_class_ids`**: a program reads the name of a class from the header: a later version may give a class another position.
* **Coordinates**: `float64` is in degrees, exact. `int32` is in $10^{-7}$ degree, as in OpenStreetMap: about 1.1 cm at the equator, in 4 bytes instead of 8. `scgraph/geometry/coordinates.py` converts between the two forms, and `scgraph/cpp/src/coordinates.hpp` is its C++ version.
* **`external_node_ids`**: a node that the build adds has an id below zero. No two nodes of one node mode have the same id, except the nodes of one junction, in a node mode with `has_turn_restrictions`; `read` does not check it.

The arrays of the example, weights rounded (count of values in parentheses):

```
node_first_edge_ids (7): [0, 1, 4, 5, 6, 8, 10]
edge_destination_node_ids (10): [1, 2, 0, 5, 1, 4, 5, 3, 1, 4]
metric_length (10): [12.3, 73.6, 12.3, 1.4, 73.6, 96.9, 17.3, 96.9, 1.4, 17.3]
metric_hours (10): [0.15, 0.67, 0.15, 0.02, 0.67, 3.23, 0.58, 3.23, 0.02, 0.58]
edge_class_ids (10): [1, 0, 1, 2, 0, 4, 3, 4, 2, 3]
node_points (12): [494190000, 2330000, 494944000, 1079000, 494431000, 10993000, 502000000, -10000000, 495500000, -1000000, 494833000, 1167000]
external_node_ids (6): [103, 102, 101, 1, 0, 35840]
edge_first_shape_point_ids (11): [0, 0, 2, 2, 2, 2, 2, 2, 2, 2, 2]
edge_has_reversed_shape (10): [0, 0, 0, 0, 1, 0, 0, 0, 0, 0]
shape_points (4): [495300000, 4500000, 495200000, 8000000]
```

### Lookup Examples

**A node mode.** The counts of `metadata.node_modes` put node 5 after 3 road nodes and 2 sea nodes, in row 2: `port`. Its point is values 10 and 11 of `node_points`: 49.4833 and 0.1167 degrees. Its external id, 35840, is its World Port Index number; the other ids are made up.

**A class.** The edges of node 5 are `node_first_edge_ids[5]` = 8 to `node_first_edge_ids[6] - 1` = 9. Edge 8 goes to `edge_destination_node_ids[8]` = 1, Le Havre. Its class id `edge_class_ids[8]` = 2 is the row `road_connector`, of edge mode `road`. Edge 9 goes to node 4, with class id 3 (`sea_connector`, edge mode `sea`), 17.3 km and 0.58 hour.

**A shape.** Edge 1, the motorway from Le Havre to Rouen, has the shape points `edge_first_shape_point_ids[1]` = 0 to `edge_first_shape_point_ids[2] - 1` = 1: (49.53, 0.45), then (49.52, 0.80). The other edges have no shape point of their own.

**The shape of an edge with a reversed shape.** Edge 4 goes from Rouen, node 2, to Le Havre, node 1. Its value in `edge_has_reversed_shape` is 1, so it has a reversed shape. A reader visits the edges of node 1, edges 1 to 3, and stops at the first edge to node 2: edge 1, its reverse edge. Edge 4 reads the points of edge 1 backwards: (49.52, 0.80), then (49.53, 0.45). `scgraph/cpp/src/reversed_shapes.hpp` explains how `write` finds the edges with a reversed shape.

### How scgraph Reads a File

`network_file.read` copies the arrays into memory, or maps the file with `mapped=True` on a little-endian computer. In the C++ build, `load_from_scgraph` always maps the file.

**A part of the file.** `read` reads the whole network. `GeoGraph.select` then takes a part (section 2, *Selecting a Part and Joining Networks*). The kernel `select_edges` writes new `node_first_edge_ids`, `edge_destination_node_ids` and `edge_first_shape_point_ids`. The other arrays keep their values: a kept edge keeps its class and its weights. In a mapped file, such an array is a view of the file when its kept values are consecutive in the file, and a new array otherwise.

`select(node_modes=["road", "port"], min_node_count_of_component=0)` on the example keeps nodes 0, 1, 2 and 5, which becomes node 3. It keeps six edges, `edge_destination_node_ids` = `[1, 2, 0, 3, 1, 1]`, and drops the four sea edges. The `node_modes` of the header of the part hold two rows, `road` with 3 nodes and `port` with 1 node. `metadata.classes` stays whole.

#### Validation on Read

`read` raises a `ValueError` when one of these checks fails:

1. The file starts with `SCGRAPH1`, and its header is valid JSON inside the file.
2. `format_version` is `1`; otherwise the message gives the version of the file.
3. Each known array, `metric_<name>` included, has a dtype of the table, and lies inside the file from a multiple of 64 bytes.
4. Every array not marked *(opt)* is there, the three shape arrays or none, the elevations of the nodes and the gains and losses of the edges or none, each with its length. `node_first_edge_ids` goes from `0` to $M$, `edge_first_shape_point_ids` from `0` to $K$.
5. The first metric is `length`, with its `units`. Each metric has its array of weights or a `definition`, and each array of weights has its metric. Each other metric has `off_graph_weight_per_km` or a `definition`.
6. The point arrays have one dtype.
7. `metadata.node_modes` has 256 rows at most, whose `node_count` values sum to $N$.
8. `edge_class_ids` and a list `classes` come together. The list has 255 rows at most, each with a `name` and an `edge_mode`.
9. `edge_travel_profile_access` and a list `travel_profiles` come together. The list has 1 to 8 rows, each with a `name`, and no two rows have the same name.
10. A read that copies the whole file checks the values: the node_first_edge_ids do not decrease, each destination id is a node, and each class id is a row of `metadata.classes`, or 255. Each travel profile access is 255, or names at least one row of `metadata.travel_profiles` and no other bit.

A mapped read does not check the values; the C++ graph checks node_first_edge_ids and edge_destination_node_ids when built. The read of a shape checks each edge with a reversed shape: it must have no shape point of its own, and its reverse edge must have some. Otherwise the read raises a `ValueError`.

`read` does not check the weights. `GeoGraph._from_network_arrays` calls `metric.check_weights` for each metric other than `length`, and `load_from_scgraph` calls it for `length`. This function refuses a weight below zero or not a number, with the kernel `check_edge_weights` (`metric_weights.hpp`). It reads each weight once, also in a mapped file. `read` does not check the digest (`content_sha256`), which names a cached file. `network_file.check_content` computes it again, to find a file cut or changed after its writing. `load_geograph` calls it after a download, and a user calls it with `GeoGraph.check_scgraph_file`.

### Zones File

A user needs the roads around Paris. Without a zones file, `load_geograph("europe", bbox=...)` downloads the whole network of Europe, then keeps a small part of it. So a network release may publish a second file for each network, such as `europe.zones`. It holds the values of the network file, cut into small pieces, the **zones**. The call then downloads only the zones of its area. With `load_geograph("europe", load_zones_when_needed=True)`, each route downloads only the zones that it needs.

A zone is a range of consecutive nodes of one node mode, with the edges that leave them and the shape points of these edges. The nodes of a network file follow a Hilbert curve, so the nodes of a zone are near each other on the map. The docstring of [`network_zones.py`](scgraph/network_model/network_zones.py) specifies the file, with a small example. GitHub accepts a file of less than 2 GiB in a release, so a larger zones file has several parts, such as `world_streets.zones` and `world_streets.zones.1`.

A load of an area has four steps:

1. `released_zones.ReleasedZones` reads the index, which says where each zone is on the map and in the file, and checks its digest. For the network release that scgraph loads by default, this digest must be the one of `network_release.ZONES_INDEX_SHA256`.
2. `network_zones.find_zones_of_area` gives the zones that can hold a node of the area. The code downloads the blocks of these zones that the cache does not hold. A block holds some arrays of one zone. One request reads several blocks when they follow each other in the file. The code checks the digest of each block before its decompression.
3. `zone_joining.join_zones` puts the zones one after the other, and gives new ids to their nodes. It drops the edges to a zone that is not loaded.
4. `network_selection.select_part` takes the area, as from a whole network. The result has the same arrays and the same header.

**The version of a zones file.** A user can have an old version of scgraph, and ask it for a new zones file. The index gives a `format_version`, so that the old version can refuse a file that it would read incorrectly. It is `1`, and it has no link with the version of the network file. A change that an old version can ignore keeps the same number: a new key in the index, or a new optional array with a dtype of `network_file.DTYPES`.

**A route by zones.** A user needs the route from Lyon to Berlin, and nobody knows before the search which zones it crosses. `GeoGraphByZones` keeps one `GeoGraph`. It holds the loaded zones. In place of the other zones, it has small **reduced graphs**, which give the length to cross a zone but not its roads. Far from the route, one reduced graph stands for a whole **group** of up to 64 zones. A group that is too far for any good route is left out: the index gives the shortest length between each pair of groups (`km_between_groups`). `get_route` searches this `GeoGraph`. When the route crosses a zone that is not loaded, it loads this zone and searches again. The docstrings of [`geograph_by_zones.py`](scgraph/geographs/geograph_by_zones.py) and of [`zone_reduction.py`](scgraph/network_model/zone_reduction.py) explain the method, and why the route is exact.

### Node Mode Counts and Edge Class Ids

**The nodes.** The header gives the `node_count` of each node mode, whose nodes are one range of ids (*The node order*). The file thus needs no array for the node mode of a node. A selection and a load take the ranges from the counts.

**The edges.** The file stores the edges by origin node, for the search, so it cannot also group them by class. The class of each edge is one byte in `edge_class_ids`.

### Compatibility Between Versions

`format_version` is `1` for the format of release 4.0, the first release that writes a network file. The rules of this section hold from that release on.

A later version can add an optional array or a metadata key and keep `format_version` at `1`. An earlier version still reads such a file:

- `read` ignores an array whose name it does not know. So an earlier reader skips the elevation arrays, and `format_version` stays `1`.
- `read` keeps all the keys of `metadata`, known or not. `GeoGraph.get_scgraph_info` returns them all.
- The load leaves out a metric whose `definition` has an argument that it does not know, and each sum that names this metric. A `UserWarning` gives the names of these metrics. The other metrics stay.
- Release 4.0.0 reads a metric with a `travel_profile`, and ignores this key. So its query by the hours of a truck takes the default travel profile, such as `car`, when the call names none.

`format_version` changes when an earlier version would refuse a file or read it incorrectly. Examples: a new array that the graph needs, or a new meaning for the values of an array.
