# SCGraph
[![PyPI version](https://badge.fury.io/py/scgraph.svg)](https://badge.fury.io/py/scgraph)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![PyPI Downloads](https://static.pepy.tech/badge/scgraph)](https://pepy.tech/project/scgraph/)

**Shortest routes by road, by rail, by sea and by air, across the world, from Python.**

scgraph is a fast and light library for people who plan transport or study supply chains. It gives route lengths, distance matrices, and routes by time, by cost or by CO2. It loads ready networks of the world, or a network of your own data. It runs inside your Python process, with no server and no API key.

[Quick Start](#quick-start) · [Installation](#installation) · [How To](#how-to) · [Ready-to-Use Networks](#ready-to-use-networks) · [Documentation](#documentation) · [Paper](https://ssrn.com/abstract=5388845) · [2025 MIT Prize for Open Data](https://libraries.mit.edu/opendata/open-data-mit-home/mit-prize/)

## What You Can Do

Each figure below is the output of an example notebook, so you can make it again and change the places. Click a figure to open its notebook in Google Colab. Remove the `#` of the install line in the first code cell, then run the notebook.

### How far is it by road, by rail, by sea and by air?

[![Two maps. Left: the routes from Los Angeles to New York by road, by rail, by air, and by sea through the Panama Canal. Right: the four routes from Hamburg to Barcelona. A legend gives the km and the hours of each route.](https://raw.githubusercontent.com/connor-makowski/scgraph/main/static/readme_modes.png)](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/12_multimodal_routing.ipynb)

One network holds the roads, the railways, the sea lanes and the flights. You choose the modes that a route may take. → [Notebook](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/12_multimodal_routing.ipynb)

### Which modes, which port, which airport?

[![Two maps of two routes from Boston to Munich. The fastest route takes a flight. The cheapest route takes a ship, then a train.](https://raw.githubusercontent.com/connor-makowski/scgraph/main/static/readme_multimodal.png)](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/12_multimodal_routing.ipynb)

You give a speed and a price to each mode, and a wait and a fee to each port, airport and rail terminal. scgraph finds the fastest route or the cheapest route, door to door. → [Notebook](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/12_multimodal_routing.ipynb)

### What are my options between the fastest and the cheapest?

[![Left: a map of the best routes from Paris to Istanbul, by air, by road, by rail and by sea. Right: a chart of the hours and the euros of each route. The same numbers mark the main routes on the map and on the chart.](https://raw.githubusercontent.com/connor-makowski/scgraph/main/static/readme_pareto.png)](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/13_pareto_front_time_cost_co2.ipynb)

`get_pareto_routes` returns every best trade-off between two metrics or more, such as hours, euros and kg of CO2. For each of these routes, no other route is better in one metric and not worse in the others. → [Notebook](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/13_pareto_front_time_cost_co2.ipynb)

### Which delivery round burns the least fuel?

[![Two maps of Mexico City with the same twelve shops. The round with the fewest km climbs more and burns more diesel than the round with the least fuel. The elevation and the load on board are drawn under each map.](https://raw.githubusercontent.com/connor-makowski/scgraph/main/static/readme_slopes.png)](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/22_elevation_and_fuel_routing.ipynb)

scgraph builds the streets of a city with their elevations, for a car, a truck, a bike or a person on foot. It finds the route with the least fuel between two shops, from the slope of each street and the load of the truck. The notebook then searches the order of the shops. → [Notebook](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/22_elevation_and_fuel_routing.ipynb)

## Quick Start

```bash
pip install scgraph
```

The first load of a network downloads it and keeps it in a cache. The blocks below run in order.

### The Road Distance Between Two Places in the United States

```py
from scgraph import GeoGraph

us_roads = GeoGraph.load_geograph("north_america").select(node_modes=["road"])

route = us_roads.get_route(
    origin={"latitude": 34.0522, "longitude": -118.2437},  # Los Angeles
    destination={"latitude": 40.7128, "longitude": -74.0060},  # New York
    output_length_units="mi",
)
route["length"]  # the miles by road
route["coordinate_path"]  # the points of the route, as (latitude, longitude), to draw it on a map
```

The two places do not need to be on a road. Each one **snaps** to its closest node, where the route starts or ends. The route is for a car. `travel_profile="truck"` or `travel_profile="bike"` gives another one.

### The Road Distance Between Two Places in Europe

```py
europe = GeoGraph.load_geograph("europe")
europe_roads = europe.select(node_modes=["road"])

paris = {"latitude": 48.8566, "longitude": 2.3522}
berlin = {"latitude": 52.5200, "longitude": 13.4050}
europe_roads.get_route(origin=paris, destination=berlin)["length"]  # the km by road
```

### A Distance Matrix

```py
madrid = {"latitude": 40.4168, "longitude": -3.7038}
rome = {"latitude": 41.9028, "longitude": 12.4964}
cities = [paris, berlin, madrid, rome]

km = europe_roads.get_weight_matrix(cities)
km[0][2]  # the km by road from Paris to Madrid
```

The notebook [Road distances and hours for a solver](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/11_travelling_salesman.ipynb) computes the hours too. A solver then finds the fastest tour of the cities.

### The Fastest Route, and Every Best Trade-Off Between Time and Cost

A **metric** gives each edge of the network a weight under a name, such as its hours. A **hub** is a port, an airport or a rail terminal. `weight_at_hub` adds a weight to each edge that enters or leaves a hub, so a flight gets it twice. The speeds, the waits and the prices for one tonne are examples: use your own.

```py
# The main roads are enough for a long trip, and the search is faster
main_europe = europe.select(
    classes=[name for name in europe.classes if not name.startswith("secondary")]
)
main_europe.create_metric(
    "hours",
    weight_per_km={"road": 1 / 70, "rail": 1 / 50, "sea": 1 / 30, "air": 1 / 750},
    weight_at_hub={"rail_terminal": {"rail": 4}, "port": {"sea": 12, "rail": 4}, "airport": {"air": 4}},
    off_graph_weight_per_km=1 / 30,  # the straight line from each place to its node, at 30 km/h
)
main_europe.create_metric(
    "euros",
    weight_per_km={"road": 0.10, "rail": 0.04, "sea": 0.01, "air": 0.50},
    weight_at_hub={"rail_terminal": {"rail": 15}, "port": {"sea": 30, "rail": 15}, "airport": {"air": 50}},
    off_graph_weight_per_km=0.10,
)

istanbul = {"latitude": 41.0082, "longitude": 28.9784}
main_europe.get_route(paris, istanbul, metric="hours")["metric_weights"]  # the fastest route

for route in main_europe.get_pareto_routes(paris, istanbul, ["hours", "euros"]):
    print(route["metric_weights"])  # from the fastest route to the cheapest
```

The notebook [Trade-offs between time, cost and CO2](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/13_pareto_front_time_cost_co2.ipynb) adds the CO2.

## Why scgraph?

- **The data is ready.** One call loads the roads, the railways, the sea lanes and the flights of a continent or of the world.
- **A route can change mode.** It changes at a port, at an airport or at a rail terminal. Each one can add a wait or a fee.
- **You define what "best" means.** A route can minimize km, hours, money, CO2, fuel on slopes, or your own function of an edge.
- **It is fast.** A C++ extension runs the searches, and the first query prepares the network for the later ones. The notebook [Comparing scgraph with NetworkX, SciPy and rustworkx](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/40_benchmark_routing_libraries.ipynb) measures it.
- **You can get the same result next year.** One version of scgraph always loads the same data. To keep this data after an upgrade, record the tag of the network release and the checksum of the file, and give them to `load_geograph`. See [Loading the Same Network Again](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#loading-the-same-network-again).
- **It works offline.** After the first load, `load_geograph(name, offline=True)` reads the network from the cache.

## Installation

scgraph needs Python 3.11 or newer.

```bash
pip install scgraph
```

| You also need | Run |
|---|---|
| To build a network from OpenStreetMap, or to load an OpenStreetMap file | `pip install "scgraph[osm]"` |
| The [algorithm `bmssp`](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#choosing-an-algorithm), from the library [bmsspy](https://github.com/connor-makowski/bmsspy) | `pip install "scgraph[bmssp]"` |

pip installs an optional C++ extension, which makes scgraph faster. Without the extension, scgraph uses its pure-Python code, with the same results, and logs one warning at its import. `scgraph.utils.has_cpp()` tells whether the extension is installed. When pip finds no ready build for your platform, it compiles the extension, which needs a C++20 compiler.

To install the pure-Python code only, set `SCGRAPH_NO_BUILD=1` in the environment, then run `pip install --no-binary scgraph scgraph`.

## How To

Each notebook is one complete case. The links open Google Colab: remove the `#` of the install line in the first code cell. The folder [`examples/`](https://github.com/connor-makowski/scgraph/tree/main/examples) shows the same notebooks on GitHub, with their results and their static maps.

**First steps**

| I want to … | Notebook |
|---|---|
| Load a network, compute a first route and draw it | [Getting started with scgraph](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/01_getting_started.ipynb) |

**I have a table of flows, or a solver**

| I want to … | Notebook |
|---|---|
| Add the distance by sea to each row of a table, and close the Suez Canal | [Sea distances for each row of a table](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/10_sea_distances_table.ipynb) |
| Give road distances and hours to a solver, and find the fastest tour | [Road distances and hours for a solver](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/11_travelling_salesman.ipynb) |

**I plan a supply chain on several modes**

| I want to … | Notebook |
|---|---|
| Compare the road, the railway, the sea and the flight for one shipment | [One shipment by air, by road, by rail and by sea](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/12_multimodal_routing.ipynb) |
| Find every best trade-off between time, cost and CO2 | [Trade-offs between time, cost and CO2](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/13_pareto_front_time_cost_co2.ipynb) |
| Build the network of a country from the newest OpenStreetMap data | [Build the network of a region](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/14_build_regional_network.ipynb) |

**I plan transport in a city**

| I want to … | Notebook |
|---|---|
| Compare the routes of a car, a bike and a person on foot | [The streets of a city, for a car, a bike and a walker](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/20_city_routing_car_bike_foot.ipynb) |
| Keep a truck off the roads that are closed to its height or its weight | [The same trip, for four vehicles](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/21_truck_restrictions_and_profiles.ipynb) |
| Plan a delivery round that saves fuel on slopes | [Delivery rounds that save fuel on the slopes of Mexico City](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/22_elevation_and_fuel_routing.ipynb) |
| Route on a graph that I downloaded with OSMnx | [Car routes from an OSMnx graph](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/23_osmnx_integration.ipynb) |

**I write an application**

| I want to … | Notebook |
|---|---|
| Load a network without a download at run time, and answer many queries fast | [Routes in an application](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/02_using_scgraph_in_app.ipynb) |
| Draw routes on a map, or write them in a GeoJSON file | [Routes on a map](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/03_export_and_plot_routes.ipynb) |
| Compare scgraph with other Python libraries | [Comparing scgraph with NetworkX, SciPy and rustworkx](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/40_benchmark_routing_libraries.ipynb) |
| Compare the same libraries on the roads between four cities of Europe | [The same comparison on a dense network](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/41_benchmark_dense_network.ipynb) |

**I bring my own data**

| I want to … | Notebook |
|---|---|
| Search my own graph, my own lines or a grid with obstacles | [Your own graph, your own lines and your own grid](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/30_custom_graphs_and_grids.ipynb) |
| Find the closest of my own points | [The order of the nodes, and `SnapIndex`](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/31_spatial_snapping_and_hilbert.ipynb) |

## Ready-to-Use Networks

The maintainers of scgraph build these networks from open data and publish them. `GeoGraph.load_geograph(name)` loads one by its name.

| Name | What it holds |
|---|---|
| `world_multimodal` | The main and secondary roads, the railways, the sea lanes and the flights of the world, joined at the ports, the airports and the rail terminals |
| `world_sea` | The sea lanes and the ports of the world |
| `world_rail` | The railways and the rail terminals of the world |

Eight networks are parts of `world_multimodal`, for a smaller download. Each one holds the roads and the railways of its area, and the sea lanes, the ports, the airports and the flights of the whole world.

| Name | Area |
|---|---|
| `europe` | Europe to longitude 45, with Turkey and the Mediterranean coasts north of latitude 34 |
| `north_america` | From Panama to Canada and Alaska, with the Caribbean and Hawaii |
| `south_america` | South America |
| `africa` | Africa |
| `west_south_asia` | The Middle East, India, Central Asia and western China |
| `east_southeast_asia` | Eastern and central China, Japan, Korea and Southeast Asia |
| `north_asia` | Siberia, Kazakhstan and Mongolia |
| `oceania` | Australia, New Zealand and the Pacific islands south of the equator |

`GeoGraph.list_geographs()` lists every network, with the size of the download and the date of the data of each released network.

**License of the data.** The code of scgraph is under the MIT license. The data keeps the licenses of its sources, such as the ODbL for OpenStreetMap. A map or a result that you publish cites them: see [Licenses of the data](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#loading-the-same-network-again).

### A Part of a Network

The **node mode** of a node is the kind of place where the node is: `road`, `rail`, `sea`, `port`, `airport` or `rail_terminal`. `select` keeps a part of a network:

| You want | Write |
|---|---|
| The roads only | `europe.select(node_modes=["road"])` |
| The roads and the sea lanes, with the ports that join them | `europe.select(node_modes=["road", "sea", "port"])` |
| The Iberian Peninsula: `bbox` is (south, west, north, east) | `europe.select(bbox=(36.0, -9.5, 43.8, 3.3), node_modes_cut_by_bbox=["road", "rail", "rail_terminal"])` |

### A Network of Your Own

| You want | Write |
|---|---|
| The current data of a region | `GeoGraph.build_geograph("osm_region_multimodal", regions=["europe/denmark"])` |
| All the streets of a city, for a truck: `url` is the address of an OpenStreetMap extract | `GeoGraph.build_geograph("osm_extract_ways", pipeline_options={"url": ..., "travel_profiles": ["truck"]})` |
| The lines of a GeoJSON file, or of an OpenStreetMap file | `GeoGraph.load_from_geojson(file)` or `GeoGraph.load_from_osm(file)` |
| One network from several, such as the streets of two cities and the sea lanes between them | `GeoGraph.join([paris_streets, boston_streets, world_sea])` |

`GeoGraph` also takes your own nodes and edges:

```py
# A point for each node, and for each node the km to its neighbors
nodes = [[51.5074, -0.1278], [48.8566, 2.3522], [40.4168, -3.7038]]  # London, Paris, Madrid
my_geograph = GeoGraph(nodes=nodes, graph=[{1: 344}, {0: 344, 2: 1053}, {1: 1053}])
```

For a graph without coordinates, use `scgraph.Graph`. The guide [Your Own Graphs and Grids](https://github.com/connor-makowski/scgraph/blob/main/guides/custom_graphs.md) explains both, and the guide [Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md) describes every other call of this section.

`load_geograph("marnet")` and the other networks of scgraph 3.6 still work, with a `DeprecationWarning`.

## Documentation

| I want to … | Read |
|---|---|
| Choose the options of a route, read its result, compute a matrix, choose an algorithm, make many queries fast | [Routing on a Network](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md) |
| Route by time, by cost, by CO2 or by the fuel on slopes, find every best trade-off, read the legs of a route, close a canal | [Routes by Time, Cost and CO2](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md) |
| Choose, load, build, cut, join or save a network, route for a truck, a bike or a person on foot, load the same network again | [Networks: Load, Build and Save](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md) |
| Route on my own graph, edit a network, route on a grid | [Your Own Graphs and Grids](https://github.com/connor-makowski/scgraph/blob/main/guides/custom_graphs.md) |
| Know which names stay stable from one release to the next | [Public API](https://github.com/connor-makowski/scgraph/blob/main/guides/public_api.md) |
| Move from scgraph 3.6 to 4.0 | [Migrating from 3.6 to 4.0](https://github.com/connor-makowski/scgraph/blob/main/MIGRATING.md) |
| Find every parameter, default, result key and exception of a method | The [API documentation](https://connor-makowski.github.io/scgraph/scgraph.html) |
| Understand how scgraph works inside | [ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md) |
| Build a network from open data, or publish a network release | [Network Pipelines](https://github.com/connor-makowski/scgraph/blob/main/scgraph/pipelines/README.md) |
| Contribute to scgraph | [DEVELOPMENT.md](https://github.com/connor-makowski/scgraph/blob/dev/DEVELOPMENT.md) |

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

## Contributing

Contributions are welcome. They start from the `dev` branch. The developer guide, [`DEVELOPMENT.md` on `dev`](https://github.com/connor-makowski/scgraph/blob/dev/DEVELOPMENT.md), gives the first steps, the commands and the rules.

## Attributions and Thanks

Originally inspired by [searoute](https://github.com/genthalili/searoute-py), including the use of one of their [datasets](https://github.com/genthalili/searoute-py/blob/main/searoute/data/marnet_densified_v2_old.geojson) that has been modified to work with this package.

The released networks are built from [OpenStreetMap](https://www.openstreetmap.org/copyright) (© OpenStreetMap contributors), Eurostat SeaRoute, Natural Earth, the World Port Index, OurAirports, Wikidata, flight data of OpenSky, the US Bureau of Transportation Statistics and Eurostat, and the [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/), whose [attribution page](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) gives the credit lines of their sources. [hub_tables/README.md](https://github.com/connor-makowski/scgraph/blob/main/hub_tables/README.md) gives the license of each table.
