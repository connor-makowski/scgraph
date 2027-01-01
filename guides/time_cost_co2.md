# Routes by Time, Cost and CO2

This guide shows how to find the fastest route, the cheapest route or the route with the least CO2. You give each edge your own weight, read the legs of a route, and close a canal. You also find the fastest route by the speed limit of each road, and the route that climbs the least or that burns the least fuel on the slopes.

```py
from scgraph import GeoGraph

europe = GeoGraph.load_geograph("europe")

# Hours: a speed by road, by rail, by sea and by air, and a wait at each port, airport and rail terminal
europe.create_metric(
    "hours",
    weight_per_km={"road": 1 / 70, "rail": 1 / 50, "sea": 1 / 30, "air": 1 / 750},
    off_graph_weight_per_km=1 / 30,
    class_weight_per_km={"motorway": 1 / 90},
    weight_at_hub={"port": {"sea": 12, "rail": 4}, "airport": {"air": 3}, "rail_terminal": {"rail": 4}},
    units="h",
)

paris = {"latitude": 48.8566, "longitude": 2.3522}
berlin = {"latitude": 52.52, "longitude": 13.405}
route = europe.get_route(origin=paris, destination=berlin, metric="hours")
route["length"]         # the km of the fastest route
route["metric_weights"]  # {'length': ..., 'hours': ...}: its km and its hours
```

A **metric** gives each edge a weight under a name, such as its hours. The **weight** of a route in a metric is the sum of the weights of its edges. A query with `metric="hours"` returns the route with the smallest weight in hours.

- A **geograph** is a `GeoGraph` object, such as `europe`.
- A **weight per km** is the weight of 1 km of an edge. One number as `weight_per_km` gives this weight to every edge and to the off-graph legs. The numbers above are examples. scgraph has tables of [published values](#published-values-for-freight) for the speed of a train, a ship and a plane, for the hours at a hub, and for CO2. It gives no speed on a road and no cost.
- An **edge** is a link between two nodes of the network, such as a piece of motorway. Its **edge mode** is its kind of transport: `road`, `rail`, `sea` or `air`. A ferry that carries trucks has the edge mode `road`, because the truck stays the vehicle of the trip.
- The **class** of an edge is its category in the source, such as `motorway`, `suez` or `flight`. Each class has one edge mode.
- The **node mode** of a node is the kind of place where the node is. A **hub** is a node of the node mode `port`, `airport` or `rail_terminal`.
- A **query point** is the origin or the destination of a query. An **off-graph leg** is the straight line from a query point to its node. The weight of a route includes its two off-graph legs.

The call above gives the weights in four arguments:

| Argument | Its keys | Its values | In `hours` above |
|---|---|---|---|
| `weight_per_km` | The edge modes | The weight of 1 km | `1 / 70`: 70 km/h on a road |
| `off_graph_weight_per_km` | No keys: one number | The weight of 1 km of an off-graph leg | `1 / 30`: 30 km/h off the network |
| `class_weight_per_km` | Classes | The weight of 1 km, in place of the weight of the edge mode | `1 / 90`: 90 km/h on a motorway |
| `weight_at_hub` | The node mode of a hub, then an edge mode | A weight, added to each edge of this edge mode that enters or leaves the hub | 3 hours at each end of a flight |

**The result.** `length` is the length of the route, in `output_length_units`. `metric_weights` holds the weight of the route in each metric, each in its own unit.

**The default metric.** A query that names no metric uses the **default metric** of the geograph: `geograph.default_metric`. It is `length` after a load, and you can set it: `europe.default_metric = "hours"`. `get_route`, `get_weight_matrix`, `get_weight_matrices`, `get_path_weight` and `get_graph_object` apply this rule.

Metrics created by `create_metric()` keep their definition across edits and recompute lazily at the next read or `prepare()`. Raw metrics have no definition: they come from a network file or from OSMnx. An edit removes raw metrics, and any `weighted_sum_of` or `edge_weight_fn` metrics that depend on them, with a `UserWarning`. If an edit removes the default metric, queries without `metric` raise a `ValueError` until you create it again or change `default_metric`.

## The Legs of a Route

A **leg** is a part of a route on one edge mode. The `edge_mode` of the leg is this edge mode. A **transfer** is a node where a route goes from a leg of one edge mode to a leg of another. `output_legs=True` returns the legs of a route, its edge modes and its transfers:

```py
route = europe.get_route(origin=paris, destination=berlin, metric="hours", output_legs=True)
for leg in route["legs"]:
    print(leg["edge_mode"], round(leg["length"]), "km", round(leg["metric_weights"]["hours"], 1), "h")
# One line for each leg: mode, km, hours
route["edge_modes"]  # ['road', 'air']: each edge mode of the route, once
route["transfers"]  # [{'node_id': ..., 'node_mode': 'airport'}, ...]: each transfer with its node mode
```

The first leg and the last leg are the two off-graph legs: their `edge_mode` is `off_graph`. An off-graph leg ends at a node of the network: this node is not a transfer. Here each query point is less than 0.5 km from its node, so the loop prints 0 km for each off-graph leg.

The hours of a leg by air include the wait at its two airports: 3 hours at each, from `weight_at_hub`. A leg also holds `class_lengths` and `coordinate_path`. `class_lengths` gives the km of the leg on each class.
On a network of two travel profiles or more, a leg of the mode `road`, `off_graph` or None also holds `travel_profile`: the name of the travel profile of the route.

## Three Ways to Compute the Weights

`create_metric` computes the weights in one of three ways:

| Way | Argument | Use it when |
|---|---|---|
| Weights per km | `weight_per_km`, with `class_weight_per_km` and `weight_at_hub` | Each edge mode or each class has a weight per km, as in `hours` above. For hours, [`create_hours_metric`](#hours-from-the-speed-limits) takes speeds in km/h in place of weights per km, and can read the speed limit of each road |
| A weighted sum | `weighted_sum_of` | A metric combines other metrics, for example a cost of the hours and of the km |
| A function of an edge | `edge_weight_fn`, with `off_graph_weight_per_km` | The weight of an edge is not its km times a weight per km |

With each of the three ways, `edge_weights` gives the weights of chosen edges. Use it when a few edges differ from the others. These weights replace the computed ones.

```py
# A weighted sum: 30 euros for each hour and 0.5 euro for each km
europe.create_metric("euros", weighted_sum_of={"hours": 30, "length": 0.5}, units="EUR")

# A function of an edge: a short flight emits more CO2 for each km than a long flight
from scgraph.metrics.reference_tables import KG_CO2E_PER_TONNE_KM_DESNZ_2026 as KG_PER_KM

# The result is the kg of CO2 of 1 tonne of freight on this edge
def get_co2(edge):
    if edge["edge_mode"] == "air" and edge["length"] < 1000:
        # The table has the value of a long flight, 0.666. Its source gives 0.96 for a short flight.
        # This example counts a flight of less than 1,000 km as short
        return edge["length"] * 0.96
    # None is the edge mode of an edge without a class, such as an edge that you add
    return edge["length"] * KG_PER_KM[edge["edge_mode"] or "road"]

# The function gets the edges only: off_graph_weight_per_km is the kg of 1 km of an off-graph leg
europe.create_metric("co2", edge_weight_fn=get_co2, off_graph_weight_per_km=KG_PER_KM["road"], units="kg")

# The weights of chosen edges: each vehicle ferry takes twice its hours.
# A sum of one metric with the coefficient 1 copies it
ferries = europe.get_edges(edge_class="ferry")
europe.create_metric(
    "hours_with_slow_ferries",
    weighted_sum_of={"hours": 1},
    edge_weights={
        (edge["origin_id"], edge["destination_id"]): 2 * edge["metric_weights"]["hours"]
        for edge in ferries
    },
)
```

**Metrics that read other metrics.** A `weighted_sum_of` or `edge_weight_fn` metric keeps its definition across edits while its input metrics also have definitions. If an input metric is replaced or removed, the dependent metric keeps its old weights and drops its definition. Create it again to use the new input metric, because a later edit removes it as a raw metric.

A weighted sum can also add two metrics of different units: `weighted_sum_of={"co2": 1, "hours": 10}` counts one hour as 10 kg of CO2. A **closed** edge is an edge that no route by the metric takes ([below](#closing-an-edge-mode-a-class-or-an-edge)). An edge closed in one metric of the sum is closed in the sum. The notebook [Trade-offs between time, cost and CO2](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/13_pareto_front_time_cost_co2.ipynb) creates such a sum, and compares its route with the best route of each metric.

**The function.** The function receives one edge as a dict, with the keys `origin_id`, `destination_id`, `length`, `edge_class`, `edge_mode` and `metric_weights`. `metric_weights` holds the weight of the edge in each metric that exists at the call. A geograph with speed limits adds the key of [Hours from the Speed Limits](#hours-from-the-speed-limits), and a geograph with elevations adds the keys of [Routes on Slopes](#routes-on-slopes). The function is called once for each edge, so a function is slower than weights per km.

**The rules of a call.**

- **The way.** A call gives exactly one of `weight_per_km`, `weighted_sum_of` and `edge_weight_fn`. `class_weight_per_km` and `weight_at_hub` need `weight_per_km`.
- **The off-graph legs.** `off_graph_weight_per_km` gives the weight of 1 km of an off-graph leg. A call with `edge_weight_fn` or with a dict of `weight_per_km` gives it. Without it, a number of `weight_per_km` gives this weight, and a weighted sum adds the weights of its metrics.
- **The classes.** Each class that has an edge needs a weight per km: its own, or that of its edge mode. A geograph without classes takes one number as `weight_per_km`.
- **The values.** A weight is a number of zero or more. A wrong value raises a `ValueError` that names the argument, and a wrong type raises a `TypeError`.
- **The name.** A metric of the same name is replaced, and `remove_metric(name)` removes a metric.
- **Lazy computation.** Pass `lazy=True` to validate argument types, metric names, class/mode keys, and `off_graph_weight_per_km` at the call. Edge-dependent checks and weight computation run at `prepare()` or the next read.

The docstring of [`create_metric`](https://connor-makowski.github.io/scgraph/scgraph.html#GeoGraph.create_metric) gives every argument.

## Hours from the Speed Limits

The hours on a road are its km divided by the speed of the vehicle. So a metric of hours needs a speed for each road. One speed for each class is often not enough. For example, two primary roads join the same two towns:

| Road | Length | Speed limit | Duration at the limit |
|---|---|---|---|
| Through the villages | 10 km | 30 km/h | 10 / 30 = 0.33 hours, 20 minutes |
| Around the villages | 22 km | 110 km/h | 22 / 110 = 0.2 hours, 12 minutes |

With one speed for the class `primary`, the shorter road always wins. With the speed limits, the longer road wins. OpenStreetMap gives the **speed limit** of a road in its tag `maxspeed`. `load_speed_limits=True` reads it. `create_hours_metric` creates a metric of hours from these limits, and from speeds in km/h for the other roads:

```py
monaco = GeoGraph.build_geograph(
    "osm_extract_ways",
    pipeline_options={"url": "https://download.geofabrik.de/europe/monaco-latest.osm.pbf", "load_speed_limits": True},
)

# The junctions and the traffic lights make a car slower than the limit. This example supposes that
# its mean speed is 80 % of the limit, and 25 km/h on a road with no known speed limit.
# 1 km with a limit of 50 km/h takes 1 / (0.8 * 50) = 0.025 hours, 90 seconds
monaco.create_hours_metric("hours", speed_in_km_per_hour=25, share_of_speed_limit=0.8)

palace = {"latitude": 43.7314, "longitude": 7.4202}
beach = {"latitude": 43.7475, "longitude": 7.4349}
route = monaco.get_route(origin=palace, destination=beach, metric="hours", output_legs=True)
route["metric_weights"]  # {'length': ..., 'hours': ...}

# The km of the route on the roads with a known speed limit
sum(leg["length_with_known_speed_limit"] for leg in route["legs"])
```

**Where the speed on a road comes from.** scgraph gives no speed of its own. The speed comes from the speed limit of the road or from your call. For each road, scgraph takes the first line of this table that applies. The last column is the speed of a truck, in a call with `speed_in_km_per_hour=50`, `class_speed_in_km_per_hour={"residential": 25}`, `share_of_speed_limit=0.8` and `max_vehicle_speed_in_km_per_hour=85`:

| The road | Its speed | Example |
|---|---|---|
| It has a known speed limit | `share_of_speed_limit` times the limit | A limit of 50 km/h: 0.8 x 50 = 40 km/h |
| It has no known speed limit, and its class is in `class_speed_in_km_per_hour` | The speed of its class | A residential street: 25 km/h |
| It has no known speed limit, and its class is not in `class_speed_in_km_per_hour` | The speed of the roads in `speed_in_km_per_hour`: the number, or the value of the key `road` | A primary road: 50 km/h |

`max_vehicle_speed_in_km_per_hour` then lowers the speeds that the vehicle cannot reach. With a limit of 130 km/h, the first line gives 0.8 x 130 = 104 km/h, and the truck has 85 km/h. Without `share_of_speed_limit`, the first line never applies: the metric ignores the limits.

A point of a query is often at some distance from its node, where the network has no road. The speed there is `off_graph_speed_in_km_per_hour`. By default, it is the speed of the roads in `speed_in_km_per_hour`.

- **The share of the limit.** A vehicle is slower than the limit on average, because of the junctions and the traffic lights. Two routing programs have a fixed share: 0.8 in OSRM and 0.9 in GraphHopper. These shares are conventions. Measured speeds show that one share does not fit every road. For example, on the main roads of Japan, the mean speed of cars was a little under 90 % of the limit outside towns, and about half of it in dense towns (computed from the [road census of 2021](https://www.mlit.go.jp/road/census/r3/index.html), outside the peak hours, without the motorways). So choose the share with trips whose duration you know. For example, the metric gives 2 hours with a share of 0.8, and the real trip takes 2.3 hours. Then 0.8 x 2 / 2.3 = 0.7 is a better share, if most roads of the trip have a known speed limit.
- **How far to trust the hours.** On a road with a known speed limit, the hours come from this limit and from your share. On the other roads, they come from the speeds that you gave, which can be far from the truth. So look at the part of the route with a known speed limit. Each leg gives its km in `length_with_known_speed_limit`. For example, the legs by road have 120 km, and 90 of them have a known speed limit: 90 / 120 = 75 %. Your own speeds then decide the hours of the last 25 %. `sum(leg["length"] for leg in route["legs"] if leg["edge_mode"] == "road")` gives the 120 km. This sum also counts the ferries that carry vehicles, and a ferry has no known speed limit.
- **The same km for a matrix.** A matrix gives no legs. Create a metric of these km, and ask for its matrix: `create_metric("known_km", edge_weight_fn=lambda edge: edge["length"] if edge["speed_limit_in_km_per_hour"] else 0, off_graph_weight_per_km=0)`.
- **A road with no known speed limit.** Many roads have no `maxspeed` in OpenStreetMap, or a value that is not a number, such as `none` or `FR:urban`. Their speed can change the routes, so give each class its usual speed on your network: `class_speed_in_km_per_hour={"residential": 25, "living_street": 10, "primary": 50, "motorway_link": 50}`. A class that you leave out has the speed of `speed_in_km_per_hour`. With `speed_in_km_per_hour=25`, a living street (`living_street`) has 25 km/h. It is then faster than a street with a limit of 30 km/h, which has 0.8 x 30 = 24 km/h. On a German motorway, the law can set no limit at all. OpenStreetMap then has `maxspeed=none`, and scgraph treats it as a road with no known speed limit. So give a speed to the class `motorway` too, such as 110.
- **A ferry.** A ferry that carries vehicles has the edge mode `road`. When you give it no speed, it has the speed of the roads, which is too fast for a ship. Give the speed of its class: `class_speed_in_km_per_hour={"ferry": 30}`.
- **A truck.** The limit of a motorway is above the speed of a truck. `max_vehicle_speed_in_km_per_hour=85` gives the highest speed of the truck on every road, with a known speed limit or not. It does not apply to the classes `ferry` and `shuttle_train`, nor to the other edge modes, because something else carries the truck there. scgraph does not read the limits of trucks (`maxspeed:hgv`).
- **What the hours leave out.** They count no break of the driver and no traffic jam. Only `hours_at_hub` adds a wait, at a port, an airport or a rail terminal.
- **Minutes or a cost.** Create the hours first, then a weighted sum. `weighted_sum_of={"hours": 60}` gives minutes. `weighted_sum_of={"hours": 30, "length": 0.5}` gives a cost of 30 euros for each hour and 0.5 euro for each km.
- **The networks with speed limits.** `GeoGraph.load_from_osm(file, load_speed_limits=True)` reads the limits of a file on your disk. `save_as_scgraph`, `select` and `join` keep them, and so does an edit of the network. Of the networks that `load_geograph` downloads, those of a network release after `networks-2026.12.22` have speed limits. `geograph.has_speed_limits` is True when a network has them. A network that you build with the pipeline `osm_region_multimodal` has them with the option `load_speed_limits` ([Building Networks from Their Sources](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#building-networks-from-their-sources)).

**One metric for each vehicle.** A truck and a bike do not have the same speeds, and they may not take the same roads. A network can hold the roads of several vehicles, its travel profiles. On such a network, create one metric for each vehicle, and name the vehicle in `travel_profile`. A query by this metric then takes the roads of this vehicle ([A Metric for One Travel Profile](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#a-metric-for-one-travel-profile)):

```py
streets = GeoGraph.build_geograph(
    "osm_extract_ways",
    pipeline_options={
        "url": "https://download.geofabrik.de/europe/monaco-latest.osm.pbf",
        "load_speed_limits": True,
        "travel_profiles": ["car", "truck", "bike"],
    },
)
streets.create_hours_metric(
    "truck_hours",
    travel_profile="truck",
    speed_in_km_per_hour=20,  # on a road with no known speed limit
    share_of_speed_limit=0.8,  # on a road with a known speed limit
    max_vehicle_speed_in_km_per_hour=85,
)
streets.create_hours_metric("bike_hours", travel_profile="bike", speed_in_km_per_hour=15)
streets.create_metric("euros", weighted_sum_of={"truck_hours": 30, "length": 0.5}, units="EUR")
streets.get_route(origin=palace, destination=beach, metric="euros")  # the cheapest route of the truck
```

**Freight that takes a train, a ship or a plane.** Give a speed for each edge mode of the network. The hours are then those of the freight, and `travel_profile` is the vehicle that carries it on the roads. If `europe.has_speed_limits` is True, you can add `share_of_speed_limit` for the roads. Without speed limits, `share_of_speed_limit` raises an error:

```py
from scgraph.metrics.reference_tables import HOURS_PER_HUB_OF_FREIGHT_2022, KM_PER_HOUR_OF_FREIGHT_2026

europe.create_hours_metric(
    "freight_hours",
    travel_profile="truck",
    # The table gives the speeds of a train, a ship and a plane. You add the speed of your trucks:
    # 60 km/h here, for a trip of one day. A longer trip has the rests of the driver, hence 22.5 km/h
    speed_in_km_per_hour={"road": 60, **KM_PER_HOUR_OF_FREIGHT_2026},
    class_speed_in_km_per_hour={"ferry": 30},
    hours_at_hub=HOURS_PER_HUB_OF_FREIGHT_2022,
)
```

[Published Values for Freight](#published-values-for-freight) explains the two tables and the 22.5 km/h. None in place of a speed closes an edge mode. With `{"road": 60, **KM_PER_HOUR_OF_FREIGHT_2026, "air": None}`, no route takes a plane. None in `class_speed_in_km_per_hour` closes a class, also on the roads with a known speed limit.

**A rule of your own.** One share for every road can be too simple for you. Then write a function that computes the hours of one edge, and give it to `create_metric`. The function finds the speed limit of the edge, in its direction and in km/h, under the key `speed_limit_in_km_per_hour`. A limit of `30 mph` is 48.28, and None is an edge with no known speed limit. `get_edges` gives the same key. In this example, a car drives at 90 % of a limit above 80 km/h, and at 70 % of a lower limit:

```py
def get_car_hours(edge):
    speed_limit = edge["speed_limit_in_km_per_hour"]
    if speed_limit is None:
        return edge["length"] / 25
    return edge["length"] / (speed_limit * (0.9 if speed_limit > 80 else 0.7))

monaco.create_metric("car_hours", edge_weight_fn=get_car_hours, off_graph_weight_per_km=1 / 20, units="h")
```

## Published Values for Freight

To compare a truck, a train, a ship and a plane, you need the speed of each one, the hours of each change at a hub, and the CO2 of each km. `scgraph.metrics.reference_tables` has three tables of such values, each with its source. No metric uses a table on its own: you give the table to the call. This code creates a metric of the kg of CO2 of 1 tonne of freight:

```py
from scgraph.metrics.reference_tables import KG_CO2E_PER_TONNE_KM_DESNZ_2026

europe.create_metric(
    "kg_co2e_per_tonne",
    weight_per_km=KG_CO2E_PER_TONNE_KM_DESNZ_2026,
    # A ferry has the edge mode "road", so without this line it has the CO2 of a truck. The same source
    # gives 0.063 for a ferry that takes trucks only, and 0.46 for a ferry that also takes passengers
    class_weight_per_km={"ferry": 0.063},
    off_graph_weight_per_km=KG_CO2E_PER_TONNE_KM_DESNZ_2026["road"],
    travel_profile="truck",
    units="kg CO2e/t",
)
```

| Table | The argument that takes it | Its values | Its source |
|---|---|---|---|
| `KM_PER_HOUR_OF_FREIGHT_2026` | `speed_in_km_per_hour` | A train 38 km/h, a ship 30, a plane 750 | [Surface Transportation Board](https://www.stb.gov/reports-data/rail-service-data/) of the United States for the train. [Verschuur, Koks and Hall (2022)](https://doi.org/10.1038/s41467-022-32070-0) for the ship and the plane |
| `HOURS_PER_HUB_OF_FREIGHT_2022` | `hours_at_hub` | The hours to unload the freight and to load it again: from a truck or a train to a ship 50 hours, from a truck to a train 32, from a truck to a plane 40, from a plane to another plane 18. The other direction has the same hours | [Verschuur, Koks and Hall (2022)](https://doi.org/10.1038/s41467-022-32070-0), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) |
| `KG_CO2E_PER_TONNE_KM_DESNZ_2026` | `weight_per_km` | For 1 tonne over 1 km: a truck 0.096 kg, a train 0.033, a ship 0.020, a plane on a long flight 0.666 | [Conversion factors 2026](https://www.gov.uk/government/publications/greenhouse-gas-reporting-conversion-factors-2026) of the British government. Contains public sector information licensed under the [Open Government Licence v3.0](https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/) |

- **The year.** A name ends with the year of the newest source of the table. The values of a table never change, so your results stay the same after an upgrade.
- **No speed on a road.** The speed on a road depends on the country, on the vehicle and on the rests of the driver. So you give the speed of your trucks. On a trip of more than one day, count the rests of the driver. In the European Union, one driver may drive 9 hours a day. At 60 km/h, the truck makes 9 x 60 = 540 km in a day of 24 hours, and 540 / 24 is 22.5 km/h: `{"road": 22.5, **KM_PER_HOUR_OF_FREIGHT_2026}`. This number can decide between a truck and a plane. A ferry has the edge mode `road`, so give its speed too: `class_speed_in_km_per_hour={"ferry": 30}`.
- **The speeds are not measures of your network.** The ship and the plane are settings of the model of the article. The train is the median of the six large railroads of the United States. Many international freight trains of the European Union have about 18 km/h ([European Court of Auditors](https://www.eca.europa.eu/Lists/ECADocuments/INSR16_08/INSR_RAIL_FREIGHT_EN.pdf)).
- **Trains are slow in these tables.** A train has 38 km/h and waits 32 hours at each end. So the fastest route takes a train only on a very long trip. A train emits less CO2 than a truck: [compare the hours and the CO2](#every-best-trade-off-pareto-routes) to see the routes by train.
- **The hours at a hub are settings of a model.** The article took them from earlier studies, for its model of world trade. It did not measure them, and it does not say how much of these hours is a wait. They can be too long for a trip inside one country. For a shorter wait, give your own hours, such as `{"port": {"sea": 12, "rail": 4}}`. A port needs hours for `rail` too, because freight can change there from a truck to a train.
- **The hours of a change are in two parts.** A metric adds hours on the edge that enters the hub and on the edge that leaves it. So the table divides each value of the article between the two edge modes of the change. For example, the table has 31 hours for the road and 9 for the air at an airport. From a truck to a plane, the sum is 31 + 9 = 40 hours. From a plane to another plane, it is 9 + 9 = 18 hours. With 40 hours for the air alone, two planes would count 40 + 40 = 80 hours in place of 18.
- **The stay at a hub is not in the table.** The article also counts a stay of the freight at the hub, and adds it apart. In Europe, the United States, Canada, Japan and Australia, it is 3 days for a container at a port and 4 hours at an airport. In the other countries, it is 6 days and 48 hours.
- **A trip from port to port** has no change of edge mode, so no published value fits it. Leave out `hours_at_hub`. The table would add 34 hours at each port, the part of the ship in a change.
- **The CO2 is British.** British trains are almost all diesel, so an electric train emits less. The value of a plane is that of a long flight. It omits the other effects of a plane on the climate, such as its condensation trails. The source advises to count them, and says that their size is uncertain. To count them, write `{**KG_CO2E_PER_TONNE_KM_DESNZ_2026, "air": 1.03}`.
- **A network without one of the hubs or of the edge modes.** A part of a network can have no port, for example. `create_hours_metric` then refuses the whole table, and the error names what is missing. Take the values that you need from the table: `{"rail_terminal": HOURS_PER_HUB_OF_FREIGHT_2022["rail_terminal"]}`.

## Routes on Slopes

A truck burns more fuel uphill. `add_elevations` gives each edge its **elevation gain** and its **elevation loss**: the metres that the edge climbs and the metres that it descends. The function of a metric reads them in the dict of the edge:

```py
STREETS = ["primary", "secondary", "tertiary", "residential"]
city = GeoGraph.build_geograph(
    "osm_extract_ways",
    pipeline_options={"url": "https://download.bbbike.org/osm/bbbike/MexicoCity/MexicoCity.osm.pbf", "classes": STREETS},
)
city.add_elevations()  # reads the elevation tiles of the area, and creates no metric

# Litres of diesel of a truck of 6 t: 0.25 L for each km, and 0.009 L for each metre of climb
def get_litres(edge):
    return 0.25 * edge["length"] + 0.009 * edge["elevation_gain"]

city.create_metric("litres", edge_weight_fn=get_litres, off_graph_weight_per_km=0.25, units="L")

market = {"latitude": 19.3724, "longitude": -99.0907}  # in the east of the city, on flat ground
customer = {"latitude": 19.4462, "longitude": -99.2669}  # on the hills of the west
route = city.get_route(origin=market, destination=customer, metric="litres")
route["metric_weights"]  # {'length': ..., 'litres': ...}
```

After `add_elevations`, the dict of each edge has three more keys. `get_edges` gives them too.

| Key | What it holds |
|---|---|
| `elevation_gain` | The metres that the edge climbs along its line. The line of an edge goes from its origin node through its shape points to its destination node. The shape points are the points of the drawing of the road between its two nodes. The call reads the elevation every 30 m along the line |
| `elevation_loss` | The metres that the edge descends along its line |
| `steepest_grade_percent` | The steepest grade of the edge in its direction, in percent. This metric counts an edge steeper than 8 % as 3 times longer. So a route takes a steep street of 200 m only when the way around has more than 600 m: `edge_weight_fn=lambda edge: edge["length"] * (3 if edge["steepest_grade_percent"] > 8 else 1)` |

The reverse edge of an edge climbs what the edge descends. An off-graph leg climbs nothing: `off_graph_weight_per_km` gives its litres. The numbers of `get_litres` are an example: scgraph gives no fuel model. The notebook [Delivery rounds that save fuel on the slopes of Mexico City](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/22_elevation_and_fuel_routing.ipynb) uses a published fuel model of a truck, with its load, to plan a delivery round.

**A network that already has the elevations.** `geograph.has_elevations` tells whether a geograph has them. These geographs have them without a download:

| Geograph | Why it has the elevations |
|---|---|
| A released network, such as `europe` | Its network file holds them |
| A network of `osm_extract_ways` or `osm_region_multimodal` built with `pipeline_options={"add_elevations": True, ...}` | The build reads the tiles once, and the network file in the cache holds them |
| A geograph loaded with `load_from_scgraph` from a file that `save_as_scgraph` wrote after `add_elevations` | The save writes them |
| A part of one of these geographs, from `select` | `select` keeps them |

A file that scgraph 4.0 saved with elevations keeps the values of 4.0. They have more false climbs on flat streets (see **The limits** below), and `add_elevations` does not replace them. To get the new values, load the network without elevations, call `add_elevations`, then save it again.

**The elevation of the nodes.** `city.get_node_elevations([node_id])` gives the metres above the mean sea level of a node, such as `[2367]`. With these values, you can close the roads above 2,000 m in winter, or find the depots below the level of a flood.

**The credit.** The elevations come from the [AWS Terrain Tiles](https://registry.opendata.aws/terrain-tiles/). The tiles mix several sources, each with its own licence. Give the credit lines of the [attribution page of the tiles](https://github.com/tilezen/joerd/blob/master/docs/attribution.md) where you show a result. `add_elevations` adds the record of the tiles to the `sources` of `city.metadata`. A save writes it, and `GeoGraph.get_scgraph_info(file)["attribution"]` gives the credit line.

**The limits.**

- A flat street can have a false climb. The tiles give one elevation every 30 m or so. It is often the elevation of a roof or of a tree, with an error of a few metres. A flat street then seems to go up and down, and each false rise counts in its `elevation_gain`. To lower these false climbs, `add_elevations` reads each elevation of the grid as the mean of the 5 x 5 elevations around it. The mean does not remove them all: in the five cities that were measured, the streets on flat ground still climb 5 to 10 m for each km.
- The mean hides some short steep streets. In five hilly cities, `steepest_grade_percent` finds 64 to 79 % of the km that are steeper than 8 %. It also gives a value above 8 % to some streets that are less steep: 3 to 8 % of all the km. So do not close a street with this value alone. A street that is closed by error can leave a place without a route. The metric of the table above counts the street as longer instead.
- An edge of the edge mode `sea` or `air`, or of the class `ferry`, climbs nothing: the tiles give the sea floor under a ship, and a flight does not follow the ground.
- A bridge, a tunnel and an edge of the class `shuttle_train` climb in a straight line from one end to the other. A shuttle train carries cars through a long tunnel.
- The tiles give the bed of the sea under water, so a value below sea level reads 0 m. A road beside a fjord does not dive to its bed, and the few roads below sea level, such as at the Dead Sea, read 0 m.
- In very steep terrain, a few edges climb more than their road can. In a gorge of the Himalaya, a node reads 3,001 m on the slope, between two neighbours that read 1,950 m and 2,111 m on the road.
- An edit of the network removes the elevations with a `UserWarning`. It also removes each metric whose `edge_weight_fn` read them. Call `add_elevations` again after the edits, then create the metric again. The call reads the tiles again, and downloads the ones that the cache does not hold.

The docstring of [`add_elevations`](https://connor-makowski.github.io/scgraph/scgraph.html#GeoGraph.add_elevations) gives the other rules: the bridges, the tunnels and the connectors, the downloads and their size, and the calls offline.

## Every Best Trade-Off: Pareto Routes

A route **dominates** another route when its weight is not above the other's in any metric, and below it in one. A **Pareto route** is a route that no other route dominates: a best trade-off. The weights of the Pareto routes form the **Pareto front**. `get_pareto_routes` returns every Pareto route between two points, for two metrics or more:

```py
london = {"latitude": 51.5074, "longitude": -0.1278}
routes = europe.get_pareto_routes(london, paris, ["hours", "co2"], output_legs=True)
for route in routes:
    print(round(route["metric_weights"]["hours"]), "h", round(route["metric_weights"]["co2"]), "kg")
# One line for each route, from the fastest to the one with the least CO2
```

Each route has the keys of a result of `get_route`. With `output_legs=True`, `"sea" in route["edge_modes"]` tells whether a route takes a sea lane. A ferry that carries trucks is not a sea lane: it has the edge mode `road` and the class `ferry`. For the best routes without a flight, do not filter the routes of the front: a route without a flight can be missing, because a route with a flight dominates it. Close the flights in the metrics, as in [*Closing an Edge Mode, a Class or an Edge*](#closing-an-edge-mode-a-class-or-an-edge) below. The routes are sorted by the weight in the first metric, then in the next ones.

A weighted sum such as `weighted_sum_of={"hours": 10, "co2": 1}` finds one route of the front, and several coefficients find more. But draw the front on a chart of the two weights. Its **convex hull** is the line of straight segments that joins some of its points and has every other point above it. A weighted sum finds only the routes on the convex hull, whatever its coefficient. `get_pareto_routes` also finds the routes above it. The notebook [Trade-offs between time, cost and CO2](https://colab.research.google.com/github/connor-makowski/scgraph/blob/main/examples/13_pareto_front_time_cost_co2.ipynb) draws the Pareto routes on a chart of two weights, and on a map.

The search keeps several routes at each node, so it takes longer than `get_route` and needs more memory. Its time and its memory grow with the count of metrics and with the length of the route. Three arguments bound the search:

| Argument | What it does | Default |
|---|---|---|
| `max_routes` | The result holds the `max_routes` Pareto routes with the smallest weights in the first metric. The search stops when it has found them. These routes are often small variants of the fastest route | Every Pareto route |
| `dominance_tolerance` | The error that you accept, to get fewer routes and a search that ends on longer trips. With `0.01`, the result leaves out a Pareto route only when it holds another route that is at most 1 % worse in every metric. So the first route can have up to 1 % more hours than the fastest route, and a returned route is not always a Pareto route | `0`: every Pareto route |
| `max_search_labels` | A **label** is a route from the origin to one node that the search keeps. This argument limits the count of labels, and so the memory. A search that reaches it stops, returns the routes that it found, and warns. The warning gives a weight in the first metric, such as 79 hours. Below this weight, the front is complete. Above it, routes can be missing. A search that stops before it finds a route raises a `MemoryError`. With two metrics, a `dominance_tolerance` above 0 and no `max_routes`, the call does not stop at this limit: it goes on with other searches, and each of them has the same limit | 30,000,000 labels |

On `europe`, each road node keeps the routes of many combinations of road, rail, sea and air. So the search makes many labels at each road node. The count of labels grows with the length of the route.

A trip between continents makes more labels than the limit. The search finds the fast routes first, such as those by plane, and stops before the slow and cheap ones, such as those by ship. To find these too, give two metrics and `dominance_tolerance=0.01`, without `max_routes`. When the search reaches the limit, `get_pareto_routes` then goes on: it divides the rest of the front into parts, and makes one search for each part.

- Such a trip takes minutes with the C++ extension, and no argument limits this time. Ctrl+C stops the call.
- The call can still end before the front is complete, when a part is too small to divide. It then warns.
- To take less time and less memory, first select the travel profile of the trip only, without the secondary roads ([Selecting a Part of a Network](https://github.com/connor-makowski/scgraph/blob/main/guides/networks.md#selecting-a-part-of-a-network)).
- On a small machine, call `get_pareto_routes` before `get_route`. The first `get_route` in a metric keeps a graph of the network in memory.
- With three metrics, a search that reaches the limit stops. Give two metrics, or add two of them into one with `weighted_sum_of`.

To choose between a few routes, give a larger `dominance_tolerance`. With `0.2`, the result leaves out a Pareto route when it holds another route that is at most 20 % worse in every metric. So the first route can have up to 20 % more hours than the fastest route. The routes still go from the fast ones to the cheap ones, and the search takes less time. Start with a large value, then give a smaller one.

A loaded network needs no call for its reduction, because its first query builds it ([Graph Reduction](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#graph-reduction)). To make fewer labels, load the network without the roads: `GeoGraph.load_geograph("europe").select(node_modes=["rail", "sea", "port", "airport", "rail_terminal"])`. In `europe`, an airport joins the rest of the network by road only, so a route that starts on a railway or at sea takes no flight. A place that snaps to an airport still gets a route by air: give `snap_to_node_modes` to start on a railway or at a port.

Each query point snaps to its closest node. The docstring of [`get_pareto_routes`](https://connor-makowski.github.io/scgraph/scgraph.html#GeoGraph.get_pareto_routes) gives every argument.

## Closing an Edge Mode, a Class or an Edge

`None` in place of a weight per km closes an edge mode or a class. No route by this metric then takes one of its edges. `weight_per_km={"air": None, ...}` closes every flight, and `class_weight_per_km={"ferry": None}` closes every vehicle ferry. The Suez Canal is the class `suez` of the sea lanes:

```py
world_sea = GeoGraph.load_geograph("world_sea")
world_sea.create_metric("km_without_suez", weight_per_km={"sea": 1}, off_graph_weight_per_km=1, class_weight_per_km={"suez": None})

rotterdam = {"latitude": 51.95, "longitude": 4.14}
singapore = {"latitude": 1.26, "longitude": 103.82}
by_the_canal = world_sea.get_route(origin=rotterdam, destination=singapore)
around_africa = world_sea.get_route(
    origin=rotterdam, destination=singapore, metric="km_without_suez"
)
around_africa["length"] > by_the_canal["length"]  # True
```

The network is not edited. A query by `length`, or by another metric, still takes the canal. When every route between two query points needs a closed edge, the query raises `PathNotFoundError`.

To close one edge, name it in `edge_weights`: `edge_weights={(origin_id, destination_id): None}`. An edge has one direction. Name `(destination_id, origin_id)` too to close both.

## Listing Nodes and Edges

A geograph lists its node modes, classes, metrics, nodes and edges. A plural name gives names, and a name that ends with `_table` gives rows:

```py
europe.node_modes  # ['road', 'rail', ...]: the names of the node modes
europe.classes  # ['babelmandeb', 'bering', ...]: the names of the classes, in alphabetical order
europe.metrics  # ['length', 'hours', ...]: the names of the metrics

# One row for each: the source of a node mode, the edge mode of a class, the units of a metric
europe.node_mode_table  # [{'name': 'road', 'source': 'osm', ...}, ...]
europe.class_table  # [{'edge_mode': 'sea', 'name': 'babelmandeb'}, ...]
europe.metric_table  # [{'name': 'length', 'units': 'km', ...}, {'name': 'hours', 'units': 'h', ...}, ...]

# The airports around Paris: bbox is (south, west, north, east) in degrees
europe.get_nodes(node_mode="airport", bbox=(48, 1, 50, 4))
# [{'node_id': ..., 'latitude': ..., 'longitude': ..., 'node_mode': 'airport'}, ...]

# The edges of one class, or the edges that leave one node: get_edges(origin_id=...)
europe.get_edges(edge_class="ferry")
# [{'origin_id': ..., 'destination_id': ..., 'length': ..., 'edge_class': 'ferry', 'edge_mode': 'road', 'metric_weights': {...}}, ...]

# The edges of a route, in its order: get_path_edges takes the node ids of the route
route = europe.get_route(origin=paris, destination=berlin, metric="hours", output_path=True)
europe.get_path_edges(route["path"])
```

**Files and edits.** `save_as_scgraph` writes the weights of each metric to the network file, but not the default metric. `load_from_scgraph` reads them. `guides/custom_graphs.md` explains the edits in [Modifying a GeoGraph](https://github.com/connor-makowski/scgraph/blob/main/guides/custom_graphs.md#modifying-a-geograph).

## Metrics and Algorithms

Each metric has its own graph: the edges of the network, with the weights of the metric. A query by a metric searches this graph, so every `algorithm_fn` works with every metric.

Use `geograph.create_contraction_hierarchy(metric=...)` or `geograph.create_tnr_hierarchy(metric=...)` to build a hierarchy for a metric, or `get_graph_object(metric)` to inspect its underlying `Graph`. The routing guide gives the calls in [Hierarchies: CH and TNR](https://github.com/connor-makowski/scgraph/blob/main/guides/routing.md#hierarchies-ch-and-tnr). [ARCHITECTURE.md](https://github.com/connor-makowski/scgraph/blob/main/ARCHITECTURE.md#classes-and-metrics) explains the graph of a metric.
