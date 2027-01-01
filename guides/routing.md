# Routing on a Network

This guide shows how to query a network that you already have. It covers the options of a query, the keys of its result, and ways to make many queries fast.

The guide [Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md) explains how to get a network. The [API documentation](https://connor-makowski.github.io/scgraph/scgraph.html) gives every parameter of each method.

## Routing Options and Result Keys

A **geograph** is a `GeoGraph` object: a graph with a point for each node. `get_route` takes two points and returns the shortest route between them:

```py
from scgraph import GeoGraph

world_sea = GeoGraph.load_geograph("world_sea")

route = world_sea.get_route(
    origin={"latitude": 31.23, "longitude": 121.47},       # Shanghai
    destination={"latitude": 32.08, "longitude": -81.09},  # Savannah, GA
    output_length_units="mi",  # km (the default), m, mi or ft
    output_path=True,
)
route["length"]           # the miles of the route
route["coordinate_path"]  # [(31.23, 121.47), ..., (32.08, -81.09)]
route["path"]             # the node ids of the route
```

The result is a dictionary. It always has three keys:

- `length`: the length of the route, in `output_length_units`.
- `coordinate_path`: the points of the route, as `(latitude, longitude)` tuples. `output_coordinate_path` chooses another form, such as `"list_of_lists"` for points that you can change.
- `metric_weights`: the **weight** of the route in each metric, `length` among them. A **metric** gives each edge a weight under a name, such as its hours. The weight of the route is the sum of these weights along the route.

`weight_only=True` returns only `{"metric_weights": {metric: weight}}`. The searches of `Graph` have a `weight_only` too ([Choosing an Algorithm](#choosing-an-algorithm)).

A query can add these keys:

- `path`, with `output_path=True`: the node ids of the route.
- `legs`, `edge_modes` and `transfers`, with `output_legs=True`. An edge is a link between two nodes of the network, such as a piece of motorway. Its **edge mode** is its kind of transport: `road`, `rail`, `sea` or `air`. A **leg** is a part of a route on one edge mode. `edge_modes` lists the edge modes of the route, each one once: `["road", "sea"]` for a truck, then a ship, then a truck. A **transfer** is a node where the route goes from one edge mode to another, such as a port.

The guide [Routes by Time, Cost and CO2](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md) shows metrics, legs and transfers. Pass `metric=name` with any option to route by a metric.

## Where a Query Point Snaps

A **query point** is the origin or the destination of a query. Write it as `{"latitude": 48.85, "longitude": 2.35}`, or as the pair `(48.85, 2.35)` with the latitude first. So a point of `nodes`, or of a `coordinate_path` in its default format, can start a query. Each query point **snaps** to a node of the network: the route starts or ends at this node. An **off-graph leg** is the straight line from a query point to its node. Two points can snap to the same node. Their route is then the straight line between them, because the way through the node is never shorter. Its `path` is empty. This line does not follow the land or the water. Example: two ports are on the two sides of a peninsula, and their closest node is off the cape. The route between them then crosses the peninsula.

The **node mode** of a node is the kind of place where the node is: `road`, `rail`, `sea`, `port`, `airport` or `rail_terminal`. `geograph.node_modes` lists the names of the node modes of a geograph. The rule is the same for every metric:

| Geograph | `snap_to_node_modes` | A query point snaps to |
|---|---|---|
| Has road nodes | Not given | The closest road node at any distance, or a node that `add_coord_node` added without `node_mode` |
| Has no road node | Not given | The closest node |
| Any | A list of node modes, for example `["sea", "port"]` | The closest node of these node modes |
| Any | An empty list, or a node mode that no node has | No node: the query raises `ValueError` |

```py
oceania = GeoGraph.load_geograph("oceania")

# Two points at sea: each one snaps to its closest sea node or port
route = oceania.get_route(
    origin={"latitude": -34.0, "longitude": 152.0},       # off Sydney
    destination={"latitude": -41.5, "longitude": 174.5},  # in Cook Strait
    snap_to_node_modes=["sea", "port"],
)
```

`snap_to_node_modes` chooses only the two nodes where the route starts and ends. Between them, the route can take any edge: here it takes a flight.

**A trip that leaves the region of a network.** A regional network, such as `oceania`, holds the roads of its region, and the ports, the airports and the sea lanes of the whole world. A point outside the region still snaps to a road of the region, at any distance. Name the node modes of such a trip:

```py
# Rotterdam is far from the roads of oceania, and close to a port
route = oceania.get_route(
    origin={"latitude": -33.87, "longitude": 151.21},     # Sydney
    destination={"latitude": 51.95, "longitude": 4.05},  # Rotterdam
    snap_to_node_modes=["road", "port"],
)
```

Without `snap_to_node_modes`, `get_route` gives a `UserWarning` when a port, an airport or a rail terminal is closer to a point than the closest road, by more than 20 km. The warning gives the list to write. A built network joins each of these places to a road within 20 km, if there is one. So the network has no road near this place. `get_route` with `weight_only=True`, `get_weight_matrix`, `get_weight_matrices` and `get_pareto_routes` do not give it.

`origin_snap_type` chooses the candidate nodes of the origin, among the nodes of these node modes. The search links the origin to each candidate by an off-graph leg, and the route starts at one of them. `destination_snap_type` does the same for the destination:

- `'closest'`, the default: the closest node.
- `'quadrant'`: the closest node in each of the four quadrants around the point (NE, NW, SE, SW).
- `'all'`: every node within `snap_lat_lon_bound` degrees of the point. The default, `'auto'`, is about the distance between the two query points in degrees, and at most `max_auto_snap_lat_lon_bound` (2).

[ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#3-answering-a-geographic-query) explains the weight of the off-graph legs in a search, when a point has several nodes.

`get_closest_node_id` gives the id of the node that a point snaps to with the default `origin_snap_type`, `'closest'`. It takes the same node modes as `snap_to_node_modes`. With this id, you can read the data of the node, or search `get_graph_object()` from it.

```py
# The road node closest to the port of Wellington, and its elevation in metres
node_id = oceania.get_closest_node_id({"latitude": -41.28, "longitude": 174.78}, node_modes=["road"])
elevation_m = oceania.get_node_elevations([node_id])[0]
```

On a network of two travel profiles or more, both calls use the default travel profile. To use another one, give the same `travel_profile` to both calls.

## The Travel Profile of a Query

[Networks](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#the-travel-profiles) defines a travel profile. A network of several travel profiles holds the ways of each one. A query on such a network takes `car` by default, or the travel profile that it names:

```py
streets = GeoGraph.load_from_osm("monaco-latest.osm.pbf", travel_profiles=["car", "foot"])
by_car = streets.get_route(origin=origin, destination=destination)
on_foot = streets.get_route(origin=origin, destination=destination, travel_profile="foot")
```

- The route takes only the edges that its travel profile may take, in their direction.
- Each query point snaps to a node with an edge that leaves it and is open to the travel profile. So a query of a car snaps to a road, also when a footway is closer to the point.
- `get_route`, `get_weight_matrix`, `get_weight_matrices`, `get_path_weight`, `get_graph_object` and `get_closest_node_id` take `travel_profile`. Without it, they use the travel profile of the metric ([A Metric for One Travel Profile](#a-metric-for-one-travel-profile) below). When the metric has none, they use `default_travel_profile`. `create_contraction_hierarchy` and `create_tnr_hierarchy` take it too: the settings of a hierarchy serve every travel profile, and each travel profile has its own hierarchy.
- `get_edges` and `get_path_edges` also take `travel_profile`. Without it, they keep every edge and leave metrics by travel profile out. With `travel_profile="bike"`, `get_edges` returns only the edges open to a bike. `get_path_edges` keeps every edge of the path, with infinity on edges closed to a bike. Both methods include the bike weights of every metric in `metric_weights`. They leave out a metric for another travel profile, such as the hours of a truck.
- `get_pareto_routes` takes a list with the name of one travel profile: `get_pareto_routes(origin, destination, ["hours", "length"], travel_profiles=["bike"])`.
- `geograph.default_travel_profile` is the travel profile of a query when neither the call nor the metric names one. After a load, it is `car` when the network has it. Otherwise, it is the only travel profile of the network, or None. Set it to change the default: `streets.default_travel_profile = "foot"`.
- When the default is None on a network of two travel profiles or more, a query without `travel_profile` raises a `ValueError` that lists the travel profiles. An unknown name raises it too.
- On a network of two travel profiles or more, the result of `get_route` gives its travel profile under the key `travel_profile`. Each route of `get_pareto_routes` gives it in a list under the key `travel_profiles`. Each road leg and each off-graph leg of a route has the key `travel_profile`.
- An edge keeps its weight in each metric for each travel profile that may take it. So the route has the weight of the route on `select(travel_profiles=[name])`, when the two networks have the same components.
- The first query of a travel profile builds its weights, its reduction and its snapping index. `prepare()` builds them for the default travel profile and for the travel profile of each metric. `prepare(travel_profiles=["car", "foot"])` builds them for these two. [ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md) (section 2) gives their memory.
- `graph_object` holds the edges of every travel profile. A search on it can give a route that no travel profile may take. Search `get_graph_object(travel_profile="car")` instead.

### A Metric for One Travel Profile

You create a metric with the hours of a truck. Some roads are closed to trucks. A query that names only the metric takes the default travel profile, such as `car`. So its route could follow a road that the truck may not take. To prevent this, name the vehicle when you create the metric. Each query by this metric then takes the roads of this vehicle:

```py
roads = GeoGraph.load_from_osm("monaco-latest.osm.pbf", travel_profiles=["car", "truck"])
roads.create_hours_metric("truck_hours", travel_profile="truck", speed_in_km_per_hour=50)
by_truck = roads.get_route(origin=origin, destination=destination, metric="truck_hours")
```

- **The route.** `by_truck` takes only the roads that a truck may take. A call with `metric="truck_hours"` and `travel_profile="car"` raises a `ValueError`, because the two arguments name two vehicles.
- **A cost of the truck.** A `weighted_sum_of` that names `truck_hours`, such as 30 euros for each hour, is also a metric for the truck. A sum of the hours of a truck and of the hours of a car raises a `ValueError`. So does a call of `get_pareto_routes` with these two metrics.
- **The route of another vehicle.** The `metric_weights` of a route of a car have no `truck_hours`.
- **A metric without `travel_profile`**, such as `length`, serves every vehicle. scgraph does not read the vehicle in the name of a metric. When you create `truck_hours` without `travel_profile="truck"`, a query by it still takes the default travel profile, such as `car`.
- **The other arguments.** [Hours from the Speed Limits](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md#hours-from-the-speed-limits) gives the other arguments of `create_hours_metric`. `create_metric` takes `travel_profile` too, for example for the CO2 of a truck.

### A Metric by Travel Profile

One metric can also serve several vehicles, each with its own weights. The query then names the vehicle. For example, a car and a bike do not have the same speed on a street. In `create_metric`, a weight per km may be a dictionary that gives the weight of each travel profile:

```py
streets = GeoGraph.load_from_osm("monaco-latest.osm.pbf", travel_profiles=["car", "bike"])
streets.create_metric(
    "hours",
    weight_per_km={"road": {"car": 1 / 60, "bike": 1 / 15}},
    class_weight_per_km={"motorway": {"car": 1 / 110, "bike": float("inf")}, "ferry": 1 / 35},
    off_graph_weight_per_km={"car": 1 / 30, "bike": 1 / 15},
    units="h",
)
hours_by_bike = streets.get_route(
    origin=origin, destination=destination, metric="hours", travel_profile="bike"
)["metric_weights"]["hours"]
```

- The edge mode of a ferry that carries cars or bikes is `road`. Without a weight for the class `ferry`, a bike on board has a speed of 15 km/h. One number gives the ferry the same speed for every travel profile.
- Each dictionary has a weight for every travel profile of the network. Infinity closes the edges to a travel profile.
- A `weighted_sum_of` that names `hours`, such as a cost, is also by travel profile.
- Without `travel_profile`, `get_edges` and `get_path_edges` leave these metrics out, because an edge has one weight for each travel profile. Pass `travel_profile="bike"` to read the weights of a bike in `metric_weights`.

## Choosing an Algorithm

`algorithm_fn` names the algorithm of a query. The default, `'bidirectional_buckets'`, is adapted to a single query on a geographic network.

A **bucket** holds the nodes whose distance from the origin is in one range. A bucket search scans the buckets in the order of their distances. By default, `bidirectional_buckets` and `dijkstra_buckets` give a bucket the range of 8 times the median of the edge weights that are not infinite, divided by the number of edges per node. When this number is below 2, the rule uses 2. After a reduction, both numbers come from the reduced graph. `n` is the number of nodes, `m` the number of edges, `W` the number of buckets that the search scans, and `k` the number of nodes that a query in a hierarchy visits.

| `algorithm_fn` | Use it for | Time |
|---|---|---|
| `'bidirectional_buckets'` | A single query, with weights of zero or more. Bidirectional Dijkstra with buckets (Dial's algorithm) | O(n+m+W) |
| `'dijkstra'` | A single query, with weights of zero or more. Standard Dijkstra | O((n+m) log n) |
| `'bidirectional_dijkstra'` | A single query. The search runs from the origin and from the destination at the same time | O((n+m) log n) |
| `'dijkstra_buckets'` | A search in one direction, with weights of zero or more | O(n+m+W) |
| `'a_star'` | A single query with a good heuristic ([A* Heuristics](#a-heuristics)) | O((n+m) log n) |
| `'dijkstra_negative'` | A graph with negative weights. Dijkstra with cycle detection | Exponential in the worst case. `'bellman_ford'` has the bound O(n·m) |
| `'bellman_ford'` | A graph with negative weights. Slower than Dijkstra | O(n·m) |
| `'bmssp'` | The [BMSSP algorithm](https://arxiv.org/pdf/2504.17033) of the library [bmsspy](https://github.com/connor-makowski/bmsspy). It needs `pip install "scgraph[bmssp]"` | O(m log^(2/3)(n)) with `use_constant_degree_graph=True` |
| `'cached_shortest_path'` | Many queries from one origin. It keeps the **shortest path tree** of the origin: the shortest path from the origin to every node | O((n+m) log n) first, O(path length) after |
| `'contraction_hierarchy'` | Many queries between any points of a fixed graph with weights of zero or more, after a preprocessing | O(k log k) per query |
| `'tnr'` | The same need, for long routes: [Transit Node Routing](https://en.wikipedia.org/wiki/Transit_node_routing) | O(1) per long query |

Each algorithm minimises one metric. `get_pareto_routes` finds every best trade-off between two metrics or more, such as hours and CO2: [Every Best Trade-Off: Pareto Routes](https://github.com/connor-makowski/scgraph/blob/main/guides/time_cost_co2.md#every-best-trade-off-pareto-routes).

`algorithm_fn` also takes an algorithm of your own, in one of two forms:

| Form | What the function gets |
|---|---|
| A function of `@Graph.algorithm`, passed by itself, or by the name that `name=` gives it | The graph of the metric as `self`. It searches the reduced graph, as the algorithms of scgraph do |
| Another function, with the keyword arguments `origin_id`, `destination_id` and `graph` | The edges of the graph as `graph`: `graph[u]` is a dict {v: weight}. This graph is not reduced |

`algorithm_kwargs` passes keyword arguments to the algorithm. [Your Own Graphs and Grids](https://github.com/connor-makowski/scgraph/blob/main/guides/custom_graphs.md#custom-graph) shows how to write an algorithm of `@Graph.algorithm`.

A search of `Graph` returns `{"path": [...], "weight": ...}`. The weight is the sum of the weights of the edges of the route. With `weight_only=True`, each search of `Graph` builds no path, and returns the weight with an empty `path`. Use it when you need the weight alone, as in `world_sea.graph_object.dijkstra(origin_id=0, destination_id=5, weight_only=True)`. `graph_object` is the `Graph` of a geograph.

In every algorithm, a weight of infinity (`float("inf")`) closes its edge: no route takes this edge. When every route between two nodes needs a closed edge, the query raises `PathNotFoundError`.

## Making Many Queries Fast

One query needs no preparation. For many queries, choose a way by the form of your queries. A **sparse network** has long chains of nodes with only two neighbors, such as roads, railways and sea lanes:

| Your queries | Way | The work that it needs |
|---|---|---|
| Many destinations from one origin | `algorithm_fn='cached_shortest_path'` | The first query from an origin computes the tree of this origin |
| Every pair of a list of places | `get_weight_matrix`, `get_weight_matrices` | One tree for each origin |
| Any queries on a sparse network: roads, railways, sea lanes | The reduction of the network | Nothing: the first query builds it, for a loaded network and for a geograph that you create. An edit rebuilds it lazily. The lengths stay exact |
| Very many queries between any points of a large network | A hierarchy: `'contraction_hierarchy'` or `'tnr'` | A preprocessing of seconds to minutes. An edit drops the built hierarchy and rebuilds it lazily with the same settings |
| A program that names several networks and uses only some of them | `lazy=True` at the load | Nothing before the first use |

### Cached Queries from One Origin

Use `cached_shortest_path` for many queries from the same origin. The first call computes the shortest path tree of the origin and keeps it:

```py
shanghai = {"latitude": 31.23, "longitude": 121.47}

# The first call computes the tree: about the cost of one Dijkstra search that visits every node
to_savannah = world_sea.get_route(
    origin=shanghai,
    destination={"latitude": 32.08, "longitude": -81.09},
    algorithm_fn="cached_shortest_path",
)
# A later call from the same origin reads the tree
to_london = world_sea.get_route(
    origin=shanghai,
    destination={"latitude": 51.50, "longitude": -0.13},
    algorithm_fn="cached_shortest_path",
)
```

The first call from an origin takes longer than a query of `dijkstra`. So `cached_shortest_path` saves time only when an origin has many destinations. The geograph keeps one tree for each origin, each metric and each travel profile, and no limit bounds this memory. An edit of the network or `reset_cache(["shortest_path_trees"])` frees the trees. On a reduced network, a tree holds one weight for each node that the first level of the reduction keeps.

### Weight Matrix

Use `get_weight_matrix` for the weight of the shortest route between every pair of a list of places. The weight is the km of the route, unless the call names a metric. The call computes one shortest path tree for each origin, and keeps no tree when it returns:

```py
north_america = GeoGraph.load_geograph("north_america").select(node_modes=["road"])

cities = [
    {"latitude": 34.0522, "longitude": -118.2437},  # Los Angeles
    {"latitude": 40.7128, "longitude": -74.0060},   # New York City
    {"latitude": 41.8781, "longitude": -87.6298},   # Chicago
    {"latitude": 29.7604, "longitude": -95.3698},   # Houston
]

matrix = north_america.get_weight_matrix(cities, output_length_units="km")
matrix[0][1]  # the km from Los Angeles to New York City
```

The two directions of a pair can differ a little: a one-way road is followed in its direction. A pair without a route has the weight `None`.

Give `destinations`, by position or by keyword, when the routes start and end at different places. The matrix then has one row for each origin and one value for each destination:

```py
warehouses = cities[:1]
km_from_each_warehouse = north_america.get_weight_matrix(warehouses, cities[1:])
km_from_each_warehouse[0][2]  # the km from Los Angeles to Houston
```

With a metric, `get_weight_matrix` returns the weights in that metric. Call `get_weight_matrices` to read several metrics of the same routes in one call. By default, it returns one matrix for every metric of the geograph. Pass `output_metrics` to choose a subset:

```py
north_america.create_metric("hours", weight_per_km={"road": 1 / 80}, off_graph_weight_per_km=1 / 30)
fastest = north_america.get_weight_matrices(cities, metric="hours")
hours = fastest["hours"]
km_of_the_fastest_routes = fastest["length"]
```

### Graph Reduction

A loaded network is already reduced: every loader reduces the network that it loads. The first query builds the reduction, so the load itself stays fast. The reduction hides the nodes that a search can skip, such as the nodes along a road between two junctions, and joins the other nodes by direct edges. A search then visits fewer nodes, and every route keeps its exact length and its full path:

```py
# north_america was loaded above, so it is reduced. Every algorithm searches
# the reduced graph, and returns the path on the original nodes
route = north_america.get_route(
    origin={"latitude": 34.05, "longitude": -118.24},      # Los Angeles
    destination={"latitude": 40.71, "longitude": -74.01},  # New York City
    algorithm_fn="bidirectional_dijkstra",
)
```

Call `remove_reduction()` after a load to use the network with no reduction. A load only records the settings of the reduction, and the first query builds it. So this call costs no time. Use it when the reduction costs more time than it saves: for a few queries on a network, or for a large network when time or memory is short, above all with the pure-Python build.

A loader takes no setting of the reduction. Call `create_reduction()` after the load to choose the settings. This call builds the reduction at once.

A geograph that you create with `GeoGraph(...)` records the same default settings as a loader, and its first query builds the reduction. An edit of a geograph, such as `add_edge`, drops its built reduction in O(1) while keeping its reduction settings, and the next query or `prepare()` builds it again lazily. Before a loop that alternates edits and queries on a large network, call `remove_reduction()`, and call `create_reduction()` after the loop.

Most users need no option. This table gives the calls to add for each use:

| What you do | What to call |
|---|---|
| You load a released network and ask a few routes, or one weight matrix | Nothing. The first query builds a reduction with one level |
| You ask thousands of routes on one network in one process | `geograph.create_reduction(level_count="auto")` after the load, then `geograph.prepare()` before the first route. Or a hierarchy ([Hierarchies: CH and TNR](#hierarchies-ch-and-tnr)) |
| You run a server for days with a memory limit | The calls of the line above. When the memory is short, add `routes_to_the_boundary="searched"` for the least memory, and free a structure with `reset_cache(targets)` ([Preparing Upfront and Clearing Caches](#preparing-upfront-and-clearing-caches)) |
| You create several metrics and ask for Pareto routes | Nothing. One reduction serves every metric |
| You add and remove nodes and edges between queries | Nothing: the next query builds the reduction again. Before a long loop of edits and queries, call `remove_reduction()` |
| You use the pure-Python build | Nothing. The results are the same. The routes to the boundary are always stored |

Each option of `create_reduction()` exchanges build time, memory and search time:

| Option | Default | Time of `create_reduction()` | Time of a search |
|---|---|---|---|
| `iterations` | `-1`: passes until a pass hides no node | `iterations=1` runs one pass of each of the two stages, so `create_reduction()` takes less time | Fewer nodes are hidden, so each search visits more nodes |
| `reduction_rule` | `"star_mesh"` | `"star_triangle"` and `"pass_through"` take less time on a small network, on one or two processors and in pure Python | `"star_triangle"` and `"pass_through"` hide fewer nodes, so each search visits more nodes |
| `level_count` | `1`. An integer from 1 to 16, or `"auto"` | Each level after the first reduces the kept nodes of the level below once more. `create_reduction()` takes more time, and the reduction uses more memory | With more levels, a search visits fewer nodes, so it takes less time |
| `max_node_count_of_chain` | `"auto"`: the largest node count of a chain of hidden nodes at each level, from the count of levels (below). One value, or a list with one value for each level | A larger limit, or `None` for no limit, makes `create_reduction()` take more time, because a chain then holds more routes. Only the first level accepts `None` | A smaller limit hides fewer nodes, so each search visits more nodes |
| `routes_to_the_boundary` | `"auto"`: scgraph chooses for each level. One value, or a list with one value for each level | With `"searched"`, a level stores no route from a reduced node to the kept nodes next to its chain. The reduction then uses less memory, and its build takes less time. The pure-Python build always stores these routes | With `"searched"`, a query searches the chain of a reduced origin or destination, and the chain of each contracted edge of its path. So a search takes more time |
| `max_edge_count_of_node_to_remove_beaten_edges` | `"auto"`: `0` at the first level, `256` at every higher level. One value, or a list with one value for each level | A beaten edge joins two kept nodes, and a route of two edges through another kept node is shorter. A larger limit, or `None` for no limit, removes more beaten edges and makes `create_reduction()` take more time | A smaller limit, or `0`, keeps more beaten edges, so each search reads more edges |
| `lazy` | `False`: builds the reduction at the call, for example at the start of a server | `lazy=True` records the settings and builds nothing, as the loaders do | The first query or `prepare()` that needs the reduction builds it |

One reduction serves every metric of the geograph. For a loaded network, create your metrics before the first query. After `create_reduction()`, a metric that you create makes the next query or `prepare()` build the reduction again, with the same hidden nodes. A metric made with `weighted_sum_of` and without `edge_weights` needs no new reduction.

A **reduction rule** marks the nodes that `create_reduction()` hides. `reduction_rule` chooses it:

| `reduction_rule` | The nodes that it hides |
|---|---|
| `"star_mesh"`, the default | A node whose hiding adds no more edges than it removes. An edge that already joins two of its neighbors is not a new edge |
| `"star_triangle"` | A node whose neighbors can be joined by no more edges than the node has. On a two-way network, it is a node with three neighbors or fewer: the star of its edges becomes at most a triangle between its neighbors. Contraction hierarchies call this test the edge difference |
| `"pass_through"` | A node that a route can only pass through. On a two-way network, it is a node with one or two neighbors. Release 3.6 hid these nodes, in another order |

Of these reduction rules, `"star_mesh"` usually hides the most nodes, and `"pass_through"` the fewest. With the C++ extension, each reduction rule runs on several threads ([Threads](#threads)).

`level_count` gives the largest count of levels. The first level is the reduction of `reduction_rule`. Each higher level reduces the kept nodes of the level below once more, with tests that accept more new edges. `create_reduction()` adds a level only when the level below keeps more nodes than `max_node_count_of_chain` of the new level, and when the tests hide at least one node:

| `level_count` | The levels that `create_reduction()` builds |
|---|---|
| An integer from 1 to 16 | Levels until this count, or until it cannot add a level |
| `"auto"` | The same, and it also stops when a new level hides less than 30 % of the nodes of its graph, or when its graph has 3 times its chain limit or fewer nodes. It builds 16 levels at most |

A higher level needs a chain limit, so `max_node_count_of_chain=None` raises a `ValueError` for any level after the first. At a higher level, the first test runs in two stages (stage 1 on several threads with the C++ extension), and each later test runs on one thread. `iterations` counts the passes of each stage and of each later test.

Choose more levels when the searches between two edits save more time than `create_reduction()` adds. Example: `create_reduction()` takes 3 s more and each search takes 1 ms less, so the levels pay back after 3,000 searches. After a load, call `geograph.create_reduction(level_count="auto")`. Give an integer in place of `"auto"` to limit the build time and the memory of the reduction. `get_weight_matrix` and `get_weight_matrices` build their trees on the last level, so each tree takes less time. `cached_shortest_path` builds its trees on the first level, so more levels do not change its time. `get_pareto_routes` searches the first level, so its time does not change. `contraction_hierarchy` and `tnr` build their hierarchy on the deepest level that keeps 32 nodes or more. When the first level keeps about `max_node_count_of_chain` nodes, more levels make no search faster.

`max_node_count_of_chain="auto"` gives each level a chain limit from the count of levels:

| `level_count` | The limit of each level |
|---|---|
| 1 or 2 | 256 |
| 3 | 64, then 128 and 128 |
| 4 to 16, or `"auto"` | 64 |

Keep `"auto"` unless you compare the build time and the search time of other limits on your network. A larger limit hides more nodes at each level, so a search visits fewer nodes, and `create_reduction()` takes more time.

`routes_to_the_boundary` chooses, for each level, whether the level stores its routes to the boundary or a search finds them. A route to the boundary joins a reduced node to a kept node next to its chain. The docstring of `Graph.create_reduction` gives the rule of `"auto"`, and when to choose each value. With `"auto"`, every higher level stores its routes. `"searched"` uses the least memory.

`reduction_level_statistics` shows what the reduction has built. It has one row for each level. A read builds nothing, so call `prepare()` first:

```python
north_america.create_reduction(level_count="auto")
north_america.prepare(["reduction"])
print(north_america.reduction_level_statistics)
# [{'name': 'first level', 'kept_node_count': ..., 'stored_edge_count': ..., 'routes_to_the_boundary': ...},
#  {'name': 'second level', 'kept_node_count': ..., 'stored_edge_count': ..., 'routes_to_the_boundary': 'stored'},
#  ...]
```

No value changes a length. On a level that searches its routes, the first read of `reduced_graph_connections` builds a second reduction with stored routes. The graph then uses more memory.

On a small network, on one or two processors and in pure Python, a script that loads a network and answers ten queries takes less time with `"star_triangle"`. After a load, call `geograph.create_reduction(reduction_rule="star_triangle")`.

Route lengths are the same with every reduction rule, and without a reduction, up to rounding in their last digits. A reduced graph adds the weights of a route in another order. So compare two lengths with a tolerance, for example with `math.isclose`, and not with `==` or `>`.

[ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#4-graph-reduction) explains the reduction.

### Lazy Loading

Use `lazy=True` when a program names several networks and may not use them all. The loader then returns immediately, and downloads nothing:

```py
europe = GeoGraph.load_geograph("europe", lazy=True)  # a LazyGeoGraph: nothing is loaded yet

europe.load()  # loads the network now; without this call, the first query loads it
```

### Hierarchies: CH and TNR

Use a contraction hierarchy (CH) for very many queries between any points of one large graph. The query of a long route is then much faster than with Dijkstra. For many queries from one origin, a cached tree is still faster.

```py
oceania_roads = GeoGraph.load_geograph("oceania").select(node_modes=["road"])

# The preprocessing: once for each metric. Options are passed by keyword (metric, settled_limit, heuristic_fn, lazy)
oceania_roads.create_contraction_hierarchy()

route = oceania_roads.get_route(
    origin={"latitude": -33.87, "longitude": 151.21},       # Sydney
    destination={"latitude": -31.95, "longitude": 115.86},  # Perth
    algorithm_fn="contraction_hierarchy",
)
```

A hierarchy belongs to one metric. By default, `create_contraction_hierarchy()` and `create_tnr_hierarchy()` configure `default_metric`. Pass `metric="hours"` to build a hierarchy for another metric. `GeoGraph` keeps these settings across edits, `reset_cache()`, and reduction rebuilds, and rebuilds each hierarchy lazily on the next query or `prepare()`. Call `remove_contraction_hierarchy(metric=...)` or `remove_tnr_hierarchy(metric=...)` to drop a hierarchy and forget its settings.

`CHGraph` and `TNRGraph` are read-only snapshots. Edit the `Graph` or `GeoGraph` instead: it invalidates built hierarchies in O(1) and rebuilds them lazily when needed.

With the C++ extension, the build of a `TNRGraph` runs on several threads ([Threads](#threads)).

A hierarchy can be saved, and loaded again in place of a new preprocessing. A hierarchy with transit nodes (`algorithm_fn='tnr'`) is built and saved the same way:

```py
from scgraph import CHGraph, TNRGraph

ch = oceania_roads.create_contraction_hierarchy()
ch.save_as_chjson("oceania_roads.chjson")
ch = CHGraph.load_from_chjson("oceania_roads.chjson")
# A hierarchy answers a query between two of its node ids: ch.get_shortest_path(origin_id, destination_id)

tnr = oceania_roads.create_tnr_hierarchy()
tnr.save_as_tnrjson("oceania_roads.tnrjson")
tnr = TNRGraph.load_from_tnrjson("oceania_roads.tnrjson")
```

On a reduced graph, such as a loaded network, the returned hierarchy holds the kept nodes only, numbered from 0 in the order of their node ids. To query between two points, use `get_route(..., algorithm_fn="contraction_hierarchy")`. To query the hierarchy with the node ids of the graph, call `remove_reduction()` before you create the hierarchy.

[ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#trees-and-hierarchies) explains how a tree and a hierarchy answer a query.

### Preparing Upfront and Clearing Caches

Derived structures (lazy metrics, reductions, hierarchies, and snapping indexes) build on demand at the first query. To pay that cost once at startup, call `prepare()`:

```py
oceania_roads.create_metric("hours", weight_per_km={"road": 1 / 80}, off_graph_weight_per_km=1 / 30, lazy=True)
oceania_roads.create_contraction_hierarchy(metric="hours", lazy=True)

# Build every configured derived structure in dependency order (metrics -> reduction -> hierarchy)
oceania_roads.prepare()

# Or prepare only a subset: {"metrics", "reduction", "hierarchy", "snap_index"} on GeoGraph,
# and {"reduction", "hierarchy"} on Graph
oceania_roads.prepare(["metrics", "reduction"])
```

Call `reset_cache()` on a `Graph` or `GeoGraph` to free built caches in memory. It keeps configured settings (reduction settings, metric definitions, and hierarchy settings) and raw input data. The next query or `prepare()` rebuilds what it needs:

```py
# Free every built cache in memory
oceania_roads.reset_cache()

# Or free only a subset: {"metrics", "reduction", "hierarchy", "snap_index", "shortest_path_trees"}
# on GeoGraph, and {"reduction", "hierarchy", "shortest_path_trees"} on Graph
oceania_roads.reset_cache(["shortest_path_trees"])
```

Clearing an upstream target also clears caches built on top of it. Clearing `"metrics"` also clears `"reduction"`, `"hierarchy"`, and `"shortest_path_trees"`. Clearing `"reduction"` also clears `"hierarchy"` and `"shortest_path_trees"`.

[ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#6-caches-and-invalidation) lists every in-memory cache and when it is dropped.

### Threads

With the C++ extension, `create_reduction()`, `get_weight_matrix` and the build of a `TNRGraph` use one thread for each processor that the process may use. `get_weight_matrices` does the same when it returns only `metric`, and uses one thread when it returns another metric. The result does not depend on the count of threads.

Set the environment variable `SCGRAPH_MAX_THREADS` to a smaller count on a machine that you share, or in a container that limits the processor time. A value that is not a whole number of 1 or more raises a `ValueError`. The pure-Python build runs on one thread and does not read this variable.

Your own threads can send queries to the same geograph. Call `geograph.prepare()` before you start them, so that the first queries do not wait for the reduction. Do not change the geograph during the queries: an edit, `create_metric` or `reset_cache` in another thread can make a query fail. In the C++ build, `a_star` with a heuristic written in Python then raises a `RuntimeError`.

## A* Heuristics

A* needs a heuristic: a function that gives a lower bound of the distance left to the destination. A geograph has two heuristics, in its own units (`geograph_units`):

```py
route = world_sea.get_route(
    origin={"latitude": 31.23, "longitude": 121.47},
    destination={"latitude": 32.08, "longitude": -81.09},
    algorithm_fn="a_star",
    algorithm_kwargs={"heuristic_fn": world_sea.haversine},
)
```

- `geograph.haversine`: the great-circle distance. It is a lower bound, and the C++ build computes it inside the search.
- `geograph.cheap_ruler`: a fast approximate distance (the method of Mapbox). Over thousands of kilometers, it can exceed the great-circle distance. The route is then not always the shortest: use `geograph.haversine` for long routes.

With any metric, scgraph scales its two heuristics to the weights of the metric. It does not scale a function of your own. Such a function must never exceed the weight in the metric that is left to the destination.

A function of your own receives two node ids: a node that the search reaches, and one of the destination nodes of the query, also on a reduced graph. The search calls it once for each such pair.

[ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#3-shortest-path-search) gives the rule of the scale, and the case where A* computes no lower bound.

## Distance Utilities

`scgraph.utils` computes a distance between two points without a network:

```py
from scgraph.utils import haversine, cheap_ruler, distance_converter

dist_km = haversine([31.23, 121.47], [32.08, -81.09], units="km")    # great-circle distance
dist_km = cheap_ruler([31.23, 121.47], [32.08, -81.09], units="km")  # fast and approximate
dist_mi = distance_converter(dist_km, input_units="km", output_units="mi")
```

Each conversion uses 1 mile = 1.609344 km and 1 foot = 0.3048 m.

## Logging

scgraph reports through the `logging` module of Python, on the logger `scgraph`. One message shows with no setup of logging. It is the WARNING at the import of scgraph, when the C++ extension is missing (README, *Installation*).

Show the INFO messages to see the progress of a long call. Four calls can be long: the first load of a released network, `build_geograph`, `load_from_geojson` and `get_multi_path_geojson`. A download then logs its progress at each tenth of its size. A build of the reduction also logs one line, with its duration. The first query or `prepare()` after a load or after `create_reduction(lazy=True)` builds the reduction, and the first query or `prepare()` after a change of the metrics builds it again:

```py
import logging

logging.basicConfig()  # send log messages to the console
logging.getLogger("scgraph").setLevel(logging.INFO)
world_sea = GeoGraph.load_geograph("world_sea")
world_sea.get_route({"latitude": 31.23, "longitude": 121.47}, {"latitude": 32.08, "longitude": -81.09})
# INFO:scgraph.geographs.geograph_reduction:reduce the graph: {'iterations': -1, 'reduction_rule': 'star_mesh', 'level_count': 1, 'max_node_count_of_chain': 256, 'metrics': 1, 'nodes': ..., 'levels': [...], 'duration_ms': ...}
```

Show the DEBUG messages to see how much work a load or a query did. Each step then logs one line:

```py
logging.getLogger("scgraph").setLevel(logging.DEBUG)
world_sea = GeoGraph.load_geograph("world_sea")
world_sea.get_route({"latitude": 31.23, "longitude": 121.47}, {"latitude": 32.08, "longitude": -81.09})
# DEBUG:scgraph.geographs.geograph_io:read the network file: {'file': '.../world_sea.scgraph', 'mapped': True, 'nodes': ..., ...}
# DEBUG:scgraph.snapping.node_snapping:build the snapping index: {'nodes': ..., 'sorted_for_the_index': False, 'duration_ms': ...}
# INFO:scgraph.geographs.geograph_reduction:reduce the graph: {'iterations': -1, 'reduction_rule': 'star_mesh', 'level_count': 1, 'max_node_count_of_chain': 256, 'metrics': 1, ...}
# DEBUG:scgraph.geographs.geograph_routing:find the shortest path: {'algorithm': 'bidirectional_buckets', 'node_scans': ..., ...}
```

- `node_scans` is the size of the search: the number of times that the search read the edges of a node. Dijkstra, bidirectional Dijkstra, A* and the bucket searches report it.
- `origin_snap_distance` and `destination_snap_distance` are the distances from each query point to the closest node that it snaps to, in `distance_units`.
- `metrics` is the number of metrics that the reduction holds, and `levels` gives the rows of `reduction_level_statistics` for each level built. `edges` is the number of edges read from a network file.
- `get_pareto_routes` on a reduced geograph searches the graph of the kept nodes of the reduction. `kept_nodes` is its count of kept nodes, and `kept_node_graph_edges` is the number of its edges.
- `blocks` is the number of pieces of the zones file that the step downloaded: the roads of one zone are a block, for example.
- `mapped` is true when the load maps the file and reads it in place. `sorted_for_the_index` is true when scgraph had to sort a copy of the nodes.

| Step | Values |
|---|---|
| `read the network file` | `file`, `mapped`, `nodes`, `edges`, `duration_ms` |
| `convert the built-in network` | `name`, `duration_ms` |
| `build the snapping index` | `nodes`, `node_mode` (the name of the node mode, only for the index of one node mode), `sorted_for_the_index`, `duration_ms` |
| `reduce the graph` (at INFO, at `create_reduction()`, at `prepare()`, or at the first query after a load, after `create_reduction(lazy=True)` or after an edit) | `iterations`, `reduction_rule`, `level_count`, `max_node_count_of_chain`, `travel_profile` (on a network of two travel profiles or more), `metrics`, `nodes`, `levels`, `duration_ms`. `levels` holds the rows of `reduction_level_statistics`: one row for each level that the build made |
| `build the reduction again` (at INFO, at `prepare()` or at the first query after a change of the metrics) | `travel_profile` (on a network of two travel profiles or more), `metrics`, `nodes`, `levels`, `duration_ms` |
| `download the zones` (at INFO, on a network loaded with `bbox` or `load_zones_when_needed`) | `url`, `blocks`, `bytes`, `duration_ms` |
| `build the geograph of the loaded zones` (at INFO, with `load_zones_when_needed`, at a route or a metric that needs new zones) | `name`, `zones`, `duration_ms` |
| `build the graph of the kept nodes` (at the first `get_pareto_routes` after a build of the reduction) | `nodes`, `kept_nodes`, `kept_node_graph_edges`, `duration_ms` |
| `find the shortest path` | `algorithm`, `distance_units`, `origin_snap_distance`, `destination_snap_distance`, `node_scans` |

`build_geograph` also logs one line for each step of the OSM pipelines, with its counts and `duration_ms`. A step that removes nodes logs the counts that it received and the counts that it kept (`kept_nodes`, `kept_edges`).

A program gets the same values as a dict, in the attribute `scgraph` of each log record. The key `step` of the dict names the step. The names of the values may change between versions.

```py
class Collector(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        if hasattr(record, "scgraph"):
            self.records.append(record.scgraph)

collector = Collector()
logging.getLogger("scgraph").addHandler(collector)
# After a query, collector.records[-1]["node_scans"] is its number of node scans
```
