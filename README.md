# SCGraph
[![PyPI version](https://badge.fury.io/py/scgraph.svg)](https://badge.fury.io/py/scgraph)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![PyPI Downloads](https://static.pepy.tech/badge/scgraph)](https://pepy.tech/project/scgraph/)

**A high-performance, lightweight Python library for shortest path routing on geographic and supply chain networks.**

![scgraph](https://raw.githubusercontent.com/connor-makowski/scgraph/main/static/scgraph.png)

SCGraph finds the shortest route between two points of the globe, by road, by rail, by sea and by air. It is for people who plan transport or study supply chains. It gives route lengths, distance matrices, and routes by time, by cost or by CO2. It loads ready networks of the world, or a network of your own data.

- **Docs**: https://connor-makowski.github.io/scgraph/scgraph.html
- **Paper**: https://ssrn.com/abstract=5388845
- **Award**: [2025 MIT Prize for Open Data](https://libraries.mit.edu/opendata/open-data-mit-home/mit-prize/)

## Installation

scgraph needs Python 3.11 or newer.

```bash
pip install scgraph
```

pip installs an optional C++ extension, which makes scgraph faster. Without the extension, scgraph uses its pure-Python code, with the same results.

Check the build with `scgraph.utils.has_cpp()`. When the extension is missing, scgraph logs one warning at its import.

To install the pure-Python code only, set `SCGRAPH_NO_BUILD=1` in the environment, then run `pip install --no-binary scgraph scgraph`.

The algorithm `bmssp` uses the library [bmsspy](https://github.com/connor-makowski/bmsspy), which pip does not install by default. To install it with scgraph, run `pip install "scgraph[bmssp]"`.

## A First Route

Get the shortest route by sea between Shanghai and Savannah, GA:

```py
from scgraph import GeoGraph

world_sea = GeoGraph.load_geograph("world_sea")
route = world_sea.get_route(
    origin={"latitude": 31.23, "longitude": 121.47},
    destination={"latitude": 32.08, "longitude": -81.09},
)
print(route["length"])  # the km of the route
```

`world_sea` is a **released network**: the maintainers of scgraph build it and publish it. The first load downloads it and keeps it in a cache. The two points need not be on the network: each one **snaps** to its closest node, where the route starts or ends. The result also holds `coordinate_path`: the points of the route, as `(latitude, longitude)` pairs.

## Which Network?

| Need | Network | Call |
|---|---|---|
| Routes over roads, railways, sea lanes and flights | `world_multimodal`, or a part of the world such as `europe` | `GeoGraph.load_geograph("europe")` |
| Routes by sea | `world_sea` | `GeoGraph.load_geograph("world_sea")` |
| Routes by rail | `world_rail` | `GeoGraph.load_geograph("world_rail")` |
| Routes by road only | a released network, which the maintainers build and publish in a **network release** (a set of networks under one tag), with `node_modes`. The **node mode** of a node is the kind of place where the node is, such as `road`, `sea` or `port` | `GeoGraph.load_geograph("europe").select(node_modes=["road"])` |
| Routes by road and by sea | a released network, with `node_modes` and the ports that join them | `GeoGraph.load_geograph("europe").select(node_modes=["road", "sea", "port"])` |
| Routes by time, by cost or by CO2 | a released network, with a **metric**: a weight for each edge other than its length | `geograph.create_metric("hours", weight_per_km=...)`, then `get_route(..., metric="hours")` |
| Routes that climb less, or burn less fuel on slopes | a released network, or any network after `add_elevations()`. Each edge then has its **elevation gain**: the metres that it climbs | `geograph.create_metric("climb", edge_weight_fn=lambda edge: edge["elevation_gain"], off_graph_weight_per_km=0)`, then `get_route(..., metric="climb")` |
| Every best trade-off between two metrics, such as time and CO2 | a released network, with two metrics or more | `geograph.get_pareto_routes(origin, destination, ["hours", "co2"])` |
| The same result later, on any machine | a released network, with the tag of its network release and the checksum `content_sha256` of its file (see the guide Networks) | `GeoGraph.load_geograph("europe", network_release=..., content_sha256=...)` |
| A part of a large network, such as the Iberian Peninsula | a released network, cut by a bounding box `(south, west, north, east)`. The sea lanes, the ports and the airports stay whole | `GeoGraph.load_geograph("europe").select(bbox=(36.0, -9.5, 43.8, 3.3), node_modes_cut_by_bbox=["road", "rail", "rail_terminal"])` |
| Current data for one region or several | a network built on your machine (needs `pip install scgraph[osm]`) | `GeoGraph.build_geograph("osm_region_multimodal", regions=["europe/denmark"])` |
| The streets of a city, for a car, a truck, a bike or a person on foot | a network built once from an OpenStreetMap extract, with the **travel profiles** of the traffic: the ways that each may take, their directions and the turn restrictions (needs `pip install scgraph[osm]`) | `GeoGraph.build_geograph("osm_extract_ways", pipeline_options={"url": ..., "travel_profiles": ["bike"]})` |
| Your own lines | a GeoJSON or an OpenStreetMap file | `GeoGraph.load_from_geojson(file)` or `GeoGraph.load_from_osm(file)` |
| One network from several networks, such as the streets of two cities and the sea lanes between them | the networks, joined at their ports, airports and rail terminals | `GeoGraph.join([paris, boston, world_sea])` |
| A result of scgraph 3.6.0, unchanged | a deprecated network of 3.6.0 | `GeoGraph.load_geograph("marnet")`, with a `DeprecationWarning` |

`GeoGraph.list_geographs()` lists every network that `load_geograph` takes, with what it holds and the size of its download. The guide [Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md) describes each network, and how to load, build and save one.

## Common Tasks

The code blocks below run in order, after the first route: a block may use a name of an earlier one. The **edge mode** of an edge is its kind of transport: `road`, `rail`, `sea` or `air`. A **leg** is a part of a route on one edge mode.

### A Route on Several Edge Modes, with Its Legs

`europe` has edges of the four edge modes. `output_legs=True` returns the legs of a route.

```py
europe = GeoGraph.load_geograph("europe")
paris = {"latitude": 48.8566, "longitude": 2.3522}
berlin = {"latitude": 52.52, "longitude": 13.405}

route = europe.get_route(origin=paris, destination=berlin, output_legs=True)
for leg in route["legs"]:
    print(leg["edge_mode"], round(leg["length"]), "km")
```

The guide [Routes by Time, Cost and CO2](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md#the-legs-of-a-route) explains the legs.

### A Route by Time, by Cost or by CO2

Here the metric gives each edge a cost in euros.

`weight_per_km` gives the cost of 1 km by road, by rail, by sea and by air. `off_graph_weight_per_km` gives the cost of 1 km of the two **off-graph legs**: the straight lines from each point to its node. `weight_at_hub` adds a fee at each port and at each airport. These numbers are examples.

```py
euros_per_km = {"road": 1.2, "rail": 0.4, "sea": 0.1, "air": 5}
europe.create_metric("euros", weight_per_km=euros_per_km, off_graph_weight_per_km=1.2, weight_at_hub={"port": {"sea": 300}, "airport": {"air": 200}})

route = europe.get_route(origin=paris, destination=berlin, metric="euros", output_legs=True)
print(route["length"], route["metric_weights"]["euros"])  # the km and the euros of the cheapest route
for leg in route["legs"]:
    print(leg["edge_mode"], round(leg["metric_weights"]["euros"]), "euros")
```

The guide [Routes by Time, Cost and CO2](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md) adds weighted sums, functions of an edge and closed canals.

### A Weight Matrix

`get_weight_matrix` returns the weight of the shortest route between every pair of a list of places. The weight is the km of the route, unless the call names another metric. `get_weight_matrices` returns several metrics of the same routes in one call.

```py
roads = GeoGraph.load_geograph("europe").select(node_modes=["road"])
rome = {"latitude": 41.9028, "longitude": 12.4964}
madrid = {"latitude": 40.4168, "longitude": -3.7038}
cities = [paris, berlin, rome, madrid]
matrix = roads.get_weight_matrix(cities)  # matrix[i][j]: the km by road from city i to city j
```

The routing guide gives more detail in [Weight Matrix](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#weight-matrix).

### A Network of a Region, or of Your Own Data

`build_geograph` builds the network of a region from current OpenStreetMap data. `GeoGraph` makes a network from your own nodes and edges.

```py
# Needs `pip install scgraph[osm]`, and downloads the extract of the region
denmark = GeoGraph.build_geograph("osm_region_multimodal", regions=["europe/denmark"])

# Your own data: a point for each node, and for each node the km to its neighbors
nodes = [[51.5074, -0.1278], [48.8566, 2.3522], [40.4168, -3.7038]]  # London, Paris, Madrid
my_geograph = GeoGraph(nodes=nodes, graph=[{1: 344}, {0: 344, 2: 1053}, {1: 1053}])
```

Two guides give more detail: [Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#building-networks-from-their-sources) and [Your Own Graphs and Grids](https://github.com/connor-makowski/scgraph/blob/main/guides/custom_graphs.md).

### Faster Repeated Queries

The first query of a loaded network builds its reduction, and every later query is faster. With `cached_shortest_path`, the first query from an origin stores its shortest paths, and a later query from this origin reads them.

```py
for city in cities[1:]:  # many destinations from one origin
    roads.get_route(origin=cities[0], destination=city, algorithm_fn="cached_shortest_path")
```

The routing guide compares these and other methods in [Making Many Queries Fast](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#making-many-queries-fast).

## Documentation

| I want to … | Read |
|---|---|
| Choose the options of a route, read its result, choose an algorithm, make many queries fast | [Routing on a Network](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md) |
| Route by time, by cost or by CO2, read the legs of a route, close a canal | [Routes by Time, Cost and CO2](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md) |
| Choose, load, build or save a network, or load the same network again | [Networks: Load, Build and Save](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md) |
| Route on my own graph, edit or join networks, route on a grid | [Your Own Graphs and Grids](https://github.com/connor-makowski/scgraph/blob/main/guides/custom_graphs.md) |
| Move from scgraph 3.6 to 4.0 | [Migrating from 3.6 to 4.0](https://github.com/connor-makowski/scgraph/blob/main/MIGRATING.md) |
| Find every parameter, default, result key and exception of a method | The [API documentation](https://connor-makowski.github.io/scgraph/scgraph.html) |
| Understand how scgraph works inside | [ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md) |
| Build a network from open data, or publish a network release | [Network Pipelines](https://github.com/connor-makowski/scgraph/blob/main/scgraph/pipelines/README.md) |
| Contribute to scgraph | [DEVELOPMENT.md](https://github.com/connor-makowski/scgraph/blob/dev/DEVELOPMENT.md) |

## Examples

These notebooks open in Google Colab. On github.com, the folder [`examples/`](https://github.com/connor-makowski/scgraph/tree/main/examples) shows each notebook with its results and its static maps.

**First steps**

- [Getting started with scgraph](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/01_getting_started.ipynb): load a released network, compute a route, draw it on a map, choose a network.
- [Routes in an application](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/02_using_scgraph_in_app.ipynb): load a network with no download at run time, prepare it at the start, choose what a query returns and its algorithm.
- [Routes on a map](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/03_export_and_plot_routes.ipynb): get the points of a route, write several routes in one GeoJSON file, draw them on a static map and on an interactive map.

**Supply chains and global transport**

- [Sea distances for each row of a table](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/10_sea_distances_table.ipynb): compute the km by sea of each row of a table of flows with one call, record which network gave them, close the Suez Canal.
- [Road distances and hours for a solver](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/11_travelling_salesman.ipynb): compute the km and the hours between cities and from warehouses to cities, then solve a travelling salesman problem with PuLP.
- [One shipment by air, by road, by rail and by sea](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/12_multimodal_routing.ipynb): read the legs of a route, give a speed to each edge mode and a wait to each hub, compare four routes.
- [Trade-offs between time, cost and CO2](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/13_pareto_front_time_cost_co2.ipynb): create three metrics, find one compromise with a weighted sum, then every best trade-off with `get_pareto_routes`.
- [Build the network of a region](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/14_build_regional_network.ipynb): build Denmark from the newest OpenStreetMap extract, read its sources, check it against known routes.

**Transport in a city**

- [The streets of a city, for a car, a bike and a walker](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/20_city_routing_car_bike_foot.ipynb): build one network of the streets of Boston and Cambridge for three travellers, compare their routes, see the turn restrictions, join the streets to the sea lanes.
- [The same trip, for four vehicles](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/21_truck_restrictions_and_profiles.ipynb): build the streets of Boston for a car, a bike and two trucks of two sizes, compare their routes and their hours, find the tag of OpenStreetMap that closes a street to a truck.
- [Delivery rounds that save fuel on the slopes of Mexico City](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/22_elevation_and_fuel_routing.ipynb): build the streets of Mexico City for a truck, with their climbs. Plan one delivery round with the fewest km and with the fewest litres, without and with the opening hours of the shops.
- [Car routes from an OSMnx graph](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/23_osmnx_integration.ipynb): load a graph of OSMnx, a library that downloads OpenStreetMap data, and compare the fastest and the shortest route.

**Your own data, and the inside of scgraph**

- [Your own graph, your own lines and your own grid](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/30_custom_graphs_and_grids.ipynb): search a graph without coordinates, a graph of your own points, the lines of a GeoJSON file and a grid with obstacles.
- [The order of the nodes, and `SnapIndex`](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/31_spatial_snapping_and_hilbert.ipynb): see the Hilbert order of the nodes at the scale of the world, of a city and of a district, and index your own points.

**Benchmarks**

- [Comparing scgraph with NetworkX, SciPy and rustworkx](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/40_benchmark_routing_libraries.ipynb): compare the speed and the code of graph loading, shortest routes, distance matrices and Pareto fronts.
- [The same comparison on a dense network](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/41_benchmark_dense_network.ipynb): run the same four tasks on the main and secondary roads between London, Hamburg, Munich and Zurich.

## Public API

The public names of scgraph are the names of the table below. They keep working from one release to the next, and a `DeprecationWarning` announces a change. The [API documentation](https://connor-makowski.github.io/scgraph/scgraph.html) describes each one.

| For | Public names |
|---|---|
| Routes on a network | `scgraph.GeoGraph`, its methods and its attribute `reduction_level_statistics`, `scgraph.network_distribution.network_release.TAG` |
| Parts, joins and elevations of a network | The methods `select`, `join`, `add_elevations` and `get_node_elevations` of `scgraph.GeoGraph`, and its attribute `has_elevations` |
| Metrics, classes, travel profiles, node modes and edge modes of a network | The methods `create_metric`, `remove_metric`, `get_graph_object`, `get_nodes`, `get_edges` and `get_path_edges` of `scgraph.GeoGraph`, and its attributes `metrics`, `metric_table`, `default_metric`, `classes`, `class_table`, `travel_profiles`, `travel_profile_table`, `default_travel_profile`, `node_modes` and `node_mode_table` |
| Your own graph or grid | `scgraph.Graph` and its attribute `reduction_level_statistics`, `scgraph.CHGraph`, `scgraph.TNRGraph`, `scgraph.GridGraph`, `scgraph.PathNotFoundError`, `scgraph.NegativeCycleError` |
| Distances | `scgraph.utils`: `haversine`, `cheap_ruler`, `distance_converter`, `has_cpp` |
| Lines and GeoJSON | `scgraph.sources.geojson`, `scgraph.geometry.visvalingam`, `scgraph.geometry.douglas_peucker` |
| Building a network | `scgraph.pipelines`: `validate_network`, `ValidationResult`, `derive_network_file`, and the command `python -m scgraph.pipelines` |
| Reading OpenStreetMap | `scgraph.sources.osm`: `MOTORWAYS`, `MAIN_ROADS`, `ROADS_BETWEEN_TOWNS`, `ALL_ROADS`, `BIKE_AND_FOOT_WAYS`, `FERRIES` and `RAILWAY_LINES`, for `GeoGraph.load_from_osm` and the OpenStreetMap pipelines |
| Snapping and node order | The method `get_closest_node_id` of `scgraph.GeoGraph`, `scgraph.snapping.SnapIndex`, `scgraph.geometry.get_hilbert_order` |

In these modules, `__all__` lists the public names. Every other module and name is internal: it can change in any release.

## Citation

If you use SCGraph in your research, please cite:

> Makowski, C., Saragih, A., Guter, W., Russell, T., Heinold, A., & Lekkakos, S. (2025). SCGraph: A Dependency-Free Python Package for Road, Rail, and Maritime Shortest Path Routing Generation and Distance Estimation. *MIT Center for Transportation & Logistics Research Paper Series*, (2025-028). https://ssrn.com/abstract=5388845

```bibtex
@article{makowski2025scgraph,
  title={SCGraph: A Dependency-Free Python Package for Road, Rail, and Maritime Shortest Path Routing Generation and Distance Estimation},
  author={Makowski, Connor and Saragih, Austin and Guter, Willem and Russell, Tim and Heinold, Arne and Lekkakos, Spyridon},
  journal={MIT Center for Transportation & Logistics Research Paper Series},
  number={2025-028},
  year={2025},
  url={https://ssrn.com/abstract=5388845}
}
```

## Development

Contributions start from the `dev` branch. You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/connor-makowski/scgraph.git
cd scgraph
git checkout dev
uv sync --extra dev
uv run pytest
```

The developer guide, [`DEVELOPMENT.md` on `dev`](https://github.com/connor-makowski/scgraph/blob/dev/DEVELOPMENT.md), gives the commands and the rules of a contribution. [`ARCHITECTURE.md`](https://github.com/connor-makowski/scgraph/blob/dev/ARCHITECTURE.md) explains how scgraph works inside.

## Attributions and Thanks

Originally inspired by [searoute](https://github.com/genthalili/searoute-py), including the use of one of their [datasets](https://github.com/genthalili/searoute-py/blob/main/searoute/data/marnet_densified_v2_old.geojson) that has been modified to work with this package.

The released networks are built from [OpenStreetMap](https://www.openstreetmap.org/copyright) (© OpenStreetMap contributors), Eurostat SeaRoute, Natural Earth, the World Port Index, OurAirports, Wikidata, flight data of OpenSky, the US Bureau of Transportation Statistics and Eurostat, and the [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/), whose [attribution page](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) gives the credit lines of their sources. [hub_tables/README.md](https://github.com/connor-makowski/scgraph/blob/main/hub_tables/README.md) gives the license of each table.
