"""Build the reduced graph of a zone, or of a group of zones: a small graph that stands for
them in a search.

WHAT IT ANSWERS

A user asks for the route from Lyon to Berlin. The file of the network of Europe is cut into
small pieces, the "zones" (`scgraph.network_model.network_zones`), and the user wants to
download only the zones of this route. But scgraph does not know these zones before the
search. And the search cannot go from Lyon to Berlin when the graph has a hole between them.

So each zone also has a "reduced graph". It says how long it is to cross the zone, but not
by which roads. It takes a few percent of the bytes of the zone, so scgraph can load the
reduced graphs of all the zones. `scgraph.geographs.geograph_by_zones` explains the search.

WHAT THE REDUCED GRAPH HOLDS

Example: the nodes 0 to 11 are on a road, and the node 12 is a port. Each edge is 1 km long,
except the two edges at the node 6, which are 2 km long. Each line is two edges, one in each
direction.

        zone 0              zone 1               zone 2           zone 3
    0 - 1 - 2 - 3  ----  4 -- 5 -- 7  ----  8 - 9 - 10 - 11  ----  12
                         |         |
                         +--- 6 ---+

A route enters or leaves the zone 1 at the node 4 or at the node 7, because only these two
nodes have an edge to another zone. So a search that crosses the zone needs one thing: the
shortest length between 4 and 7. This is the reduced graph of the zone 1:

| Edge | Length | What it is |
|---|---|---|
| 4 -> 7 | 2 km | A contracted edge. It stands for the route 4 -> 5 -> 7 |
| 7 -> 4 | 2 km | A contracted edge. It stands for the route 7 -> 5 -> 4 |
| 4 -> 3 | 1 km | The edge of the network to the zone 0 |
| 7 -> 8 | 1 km | The edge of the network to the zone 2 |

- A "contracted edge" stands for a route through the zone. Its length is the length of this
  route.
- The "kept nodes" are the nodes of the reduced graph: here, 4 and 7. Each node with an edge
  to another zone, or from another zone, is a kept node.
- The node 5 is not in the reduced graph, because the contracted edges pass over it. The
  node 6 is not there either: the way through it has 4 km, so no shortest route uses it.

In a larger zone, the reduced graph also keeps some other nodes, where many routes meet.
Example: 10 nodes have an edge to another zone, and all the routes between them go through
one junction. With the junction, the reduced graph has 10 edges to it and 10 edges from it.
Without the junction, it would need one edge for each pair: 10 x 9 = 90 edges.

HOW A RUN GOES

To "contract" a node is to remove it, and to join its neighbors by new edges. Example:
without the node 5, the edges 4 -> 5 and 5 -> 7 of 1 km become one edge 4 -> 7 of 2 km. When
two edges join the same two nodes, only the shortest one stays.

1. Contract nodes. A node stays in two cases: it has an edge to or from another zone, or its
   removal would add more edges than it removes.
2. Find the shortest route from each node with an edge to another zone, to each other such
   node. Keep the edges of these routes, and drop the other ones.
3. Contract nodes again. Step 2 left fewer edges, so more nodes can go away.
4. Add the edges that go to another zone.

Steps 1 and 3 use the test of the star-mesh rule (`star_mesh` in
`scgraph/search/reduction_rules.py`), which also reduces a whole network. But they do not
call `Graph.create_reduction`, for two reasons. That method chooses alone the nodes that
stay, and here each node with an edge to another zone must stay. And step 2 must run between
the two contractions: it removes edges that the star-mesh rule keeps.

Step 1 does not change the shortest lengths, because a contracted edge has the length of the
route that it replaces. Step 1 makes step 2 faster, because the searches visit fewer nodes.

WHY A SEARCH CANNOT MISS A GOOD ROUTE

The search must never avoid a zone that the best route crosses. So a route on the reduced
graph must never weigh more than the real route through the zone.

- For the length: step 2 keeps the shortest route between the two nodes where the real route
  enters and leaves the zone. So the length on the reduced graph is the same or smaller.
- For another metric, such as the hours of a truck: the reduced graph gives lengths, but not
  the class of each road. So a contracted edge gets the smallest weight per km of all the
  classes of roads that it can stand for. Example: a motorway takes 1/80 = 0.0125 hour per
  km, and a street 1/20 = 0.05. The real route has 4 km of motorway and 6 km of street: 0.05
  + 0.3 = 0.35 hour. The shortest route through the zone has 8 km, so the contracted edge
  has the weight 8 x 0.0125 = 0.1 hour. This is less than 0.35.
- For a travel profile, such as a car or a bike: a contracted edge is open to every travel
  profile. So it cannot hide a route that only one of them may take.

The weight of a contracted edge can be too small, as in this example. The search then loads
the zone, and uses the exact weights of its roads.

A GROUP OF ZONES

The network of Europe has many zones, and a route crosses few of them. To load the reduced
graph of each other zone takes time. So the file also has one reduced graph for each
"group": up to 64 zones that follow each other in the file, and so are near each other on
the map. Far from the route, the search uses the reduced graphs of the groups.

The reduced graph of a group is the same thing as the one of a zone, for a larger area. It
keeps each node with an edge to another group. Its contracted edges stand for routes through
the group.

Example: suppose that the zones 1 and 2 form a group. Only the nodes 4 and 11 have an edge
to another group. This is the reduced graph of the group:

| Edge | Length | What it is |
|---|---|---|
| 4 -> 11, and 11 -> 4 | 6 km | Contracted edges. They stand for the route 4 -> 5 -> 7 -> 8 -> 9 -> 10 -> 11, in the two directions |
| 4 -> 3 | 1 km | The edge of the network to the zone 0 |
| 11 -> 12 | 1 km | The edge of the network to the zone 3 |

The code does not read the network again to build it. It reads the reduced graphs of the
zones 1 and 2, which are much smaller. `join_reduced_graphs` puts them into one graph: 4 ->
7 of 2 km, 7 -> 8 of 1 km and 8 -> 11 of 3 km. Then the steps above run on this graph, and
remove the nodes 7 and 8: 2 + 1 + 3 = 6 km.

The result has the same lengths as with the whole zones, because each reduced graph has the
shortest lengths through its zone. And no node is missing: a node with an edge to another
group also has an edge to another zone, so the reduced graph of its zone has it.

HOW THE LENGTHS ARE ROUNDED

A computer rounds each number, so a stored length could be a little larger than the length
of the real route. This would break the rule above. So the code makes each length smaller
before it stores it, by about one part in 10 million: 2 km becomes 1.9999998 km
(`_FACTOR_TO_ROUND_DOWN`).

This margin also covers the errors of the sums. Step 2 adds the lengths of the edges of a
route, in float64 numbers. A route in a group has at most 64 x 12,000 = 768,000 edges, so
the error of its length is at most 2e-10 of this length. The margin is 5e-8 of the length or
more. The lengths of a group are made smaller two times: for the zone, then for the group.
"""

from array import array
from collections.abc import Sequence
from itertools import accumulate, pairwise
from math import inf

from scgraph.network_model.travel_profile_access import (
    OPEN_TO_EVERY_TRAVEL_PROFILE,
)
from scgraph.search.graph_backend import Graph

# The arrays of a reduced graph. For each one: the type of its values, as in the Python
# module `array`, and the thing that has one value in it, a kept node or an edge of the
# reduced graph ("kept_edge"). `kept_node_ids` and `edge_destination_node_ids` hold ids of
# the whole network. The names are those of a network file, except `kept_node_ids`.
ARRAYS_OF_REDUCED_GRAPH = {
    "kept_node_ids": ("i", "kept_node"),
    "node_first_edge_ids": ("i", "kept_node"),
    "edge_destination_node_ids": ("i", "kept_edge"),
    "metric_length": ("f", "kept_edge"),
    "edge_class_ids": ("B", "kept_edge"),
    "edge_travel_profile_access": ("B", "kept_edge"),
    "edge_speed_limits_in_hundredths_of_km_per_hour": ("H", "kept_edge"),
}
# The code multiplies each length by this factor before it stores it in a float32 number.
# This format takes the closest number that it can hold, which can be larger than the
# length, by 2**-24 of it at most. The factor removes 2**-23 of the length, which is two
# times more. So the stored length is always below the real one.
_FACTOR_TO_ROUND_DOWN = 1 - 2**-23


def find_nodes_with_edges_to_other_zones(
    arrays: dict[str, array | memoryview], first_node_ids: Sequence[int]
) -> bytearray:
    """Return, for each node id, 1 if the node has an edge to another zone or from another
    zone, and 0 if it has none. Routes enter and leave a zone at these nodes only, so the
    reduced graph must keep them.

    Args:
        arrays: The network arrays. first_node_ids: The id of the first node of each zone,
        then the count of the nodes of
            the network. Example, for the network of the module docstring:
            [0, 4, 8, 12, 13].
    """
    first_edge_ids = arrays["node_first_edge_ids"]
    destination_node_ids = arrays["edge_destination_node_ids"]
    has_edge_to_other_zone = bytearray(first_node_ids[-1])
    for first_node_id, end_node_id in zip(first_node_ids, first_node_ids[1:]):
        for node_id in range(first_node_id, end_node_id):
            for destination_id in destination_node_ids[
                first_edge_ids[node_id] : first_edge_ids[node_id + 1]
            ]:
                if not first_node_id <= destination_id < end_node_id:
                    has_edge_to_other_zone[node_id] = has_edge_to_other_zone[
                        destination_id
                    ] = 1
    return has_edge_to_other_zone


def build_reduced_graph(
    arrays: dict[str, array | memoryview],
    node_ids: Sequence[int],
    has_edge_to_other_zone: bytearray,
    class_id: int,
) -> tuple[dict[str, array], dict[int, int]]:
    """Return the reduced graph of a zone or of a group. The module docstring describes
    it.

    Args:
        arrays: The arrays of the edges: those of the network, with `edge_class_ids`, or
            those of `join_reduced_graphs`. `node_first_edge_ids` holds only the nodes of
            `node_ids`: the id of the first edge of each one, then the id after the last
            edge of the last one.
        node_ids: The ids of the nodes of the zone or of the group.
        has_edge_to_other_zone: The result of `find_nodes_with_edges_to_other_zones`.
        class_id: The class id to give to the contracted edges.

    Returns:
        `(reduced_graph, highest_limits)`: the arrays of `ARRAYS_OF_REDUCED_GRAPH`, by name,
        and the highest speed limit of each class of the edges inside the zone. Example:
        {0: 9000, 3: 0} says that the class 0 has a road with a limit of 90 km/h and no
        higher limit, and that no edge of the class 3 has a known limit. The contracted
        edges stand for routes on these edges, so a metric needs these classes and these
        limits to give a weight to the contracted edges.
    """
    index_of_each_node = {node_id: i for i, node_id in enumerate(node_ids)}
    first_edge_ids = arrays["node_first_edge_ids"]
    destination_node_ids = arrays["edge_destination_node_ids"]
    lengths = arrays["metric_length"]
    edge_class_ids = arrays["edge_class_ids"]
    accesses = arrays.get("edge_travel_profile_access")
    limits = arrays.get("edge_speed_limits_in_hundredths_of_km_per_hour")
    # 1. Read the edges of each node of the zone. The index of a node is its place in
    # `node_ids`. An edge inside the zone goes into `edges_by_origin`: for each origin, a
    # dictionary {index of the destination: length}. Any other edge goes to another zone
    edges_by_origin, edge_ids_to_other_zones, highest_limits = [], [], {}
    for node_id, first_edge_id, end_edge_id in zip(
        node_ids, first_edge_ids, first_edge_ids[1:]
    ):
        edges_of_node, edge_ids_of_node_to_other_zones = {}, []
        for edge_id in range(first_edge_id, end_edge_id):
            index = index_of_each_node.get(destination_node_ids[edge_id])
            if index is None:
                edge_ids_of_node_to_other_zones.append(edge_id)
            elif node_ids[index] != node_id:
                edge_class_id = edge_class_ids[edge_id]
                highest_limits[edge_class_id] = max(
                    limits[edge_id] if limits else 0,
                    highest_limits.get(edge_class_id, 0),
                )
                edges_of_node[index] = min(
                    lengths[edge_id], edges_of_node.get(index, inf)
                )
        edges_by_origin.append(edges_of_node)
        edge_ids_to_other_zones.append(edge_ids_of_node_to_other_zones)
    # 2. Reduce the edges inside the zone. Then write, for each kept node, its edges inside
    # the zone, and its edges to other zones as the network has them
    reduced_graph = {
        name: array(typecode)
        for name, (typecode, _) in ARRAYS_OF_REDUCED_GRAPH.items()
    }
    has_edge_to_other_zone_by_index = bytes(
        has_edge_to_other_zone[node_id] for node_id in node_ids
    )
    for index, edges_of_node in _reduce_edges(
        edges_by_origin, has_edge_to_other_zone_by_index
    ):
        reduced_graph["kept_node_ids"].append(node_ids[index])
        reduced_graph["node_first_edge_ids"].append(
            len(reduced_graph["metric_length"])
        )
        edges = [
            # The speed limit is 0, which means "not known": the contracted edge can stand for
            # roads with several limits. The metric uses the highest one of the class
            (node_ids[i], length, class_id, OPEN_TO_EVERY_TRAVEL_PROFILE, 0)
            for i, length in edges_of_node.items()
        ] + [
            (
                destination_node_ids[edge_id],
                lengths[edge_id],
                edge_class_ids[edge_id],
                accesses[edge_id] if accesses else OPEN_TO_EVERY_TRAVEL_PROFILE,
                limits[edge_id] if limits else 0,
            )
            for edge_id in edge_ids_to_other_zones[index]
        ]
        for destination_id, length, edge_class_id, access, limit in edges:
            reduced_graph["edge_destination_node_ids"].append(destination_id)
            reduced_graph["metric_length"].append(
                length * _FACTOR_TO_ROUND_DOWN
            )
            reduced_graph["edge_class_ids"].append(edge_class_id)
            reduced_graph["edge_travel_profile_access"].append(access)
            reduced_graph[
                "edge_speed_limits_in_hundredths_of_km_per_hour"
            ].append(limit)
    # The reduced graphs of the zones of a group already have contracted edges, with the
    # class `class_id`. It is not a class of the network, so remove it
    highest_limits.pop(class_id, None)
    return reduced_graph, highest_limits


def join_reduced_graphs(
    reduced_graphs: Sequence[dict[str, array]],
) -> dict[str, array]:
    """Put the reduced graphs of the zones of a group into one graph, which
    `build_reduced_graph` then reduces. The result has the arrays of
    `ARRAYS_OF_REDUCED_GRAPH`, one zone after the other. `kept_node_ids` gives the ids of
    its nodes."""
    joined_arrays = {
        name: array(typecode)
        for name, (typecode, _) in ARRAYS_OF_REDUCED_GRAPH.items()
    }
    for reduced_graph in reduced_graphs:
        edge_count = len(joined_arrays["metric_length"])
        for name, values in reduced_graph.items():
            if name == "node_first_edge_ids":
                # In each reduced graph, the edge ids start at 0. In the joined graph, the
                # edges of the zones before this one come first
                values = array("i", (edge_count + i for i in values))
            joined_arrays[name].extend(values)
    joined_arrays["node_first_edge_ids"].append(
        len(joined_arrays["metric_length"])
    )
    return joined_arrays


def measure_km_between_groups(
    reduced_graphs: Sequence[dict[str, array]],
) -> list[list[int | None]]:
    """Return the shortest length from each group of zones to each other one, in km.

    Example: a network has three groups on one road. The group 1 is between the two others,
    and it takes 250.7 km to cross it. The result is [[0, 0, 250], [0, 0, 0], [250, 0, 0]].
    The value from the group 0 to the group 2 is at the row 0 and the column 2. The value
    from a group to its neighbor is the length of the edge between them, here less than 1 km.

    A length is rounded down to a whole number. So it is never above the length of a route
    between two nodes of the two groups. It is 0 from a group to itself, and None when no route
    joins the two groups.

    Args:
        reduced_graphs: The reduced graphs of all the groups. Together, they have the
            shortest lengths of the whole network.
    """
    network = join_reduced_graphs(reduced_graphs)
    # The nodes of `graph` have the ids 0, 1, 2... in the order of `network`
    new_id_of_each_node = {
        node_id: new_id
        for new_id, node_id in enumerate(network["kept_node_ids"])
    }
    graph = Graph._from_edge_arrays(
        network["node_first_edge_ids"],
        array(
            "i",
            map(
                new_id_of_each_node.__getitem__,
                network["edge_destination_node_ids"],
            ),
        ),
        array("d", network["metric_length"]),
    )
    # The nodes of each group follow each other, so their new ids are a range
    first_node_ids = accumulate(
        (len(graph["kept_node_ids"]) for graph in reduced_graphs), initial=0
    )
    node_ids_of_groups = [range(*ends) for ends in pairwise(first_node_ids)]
    km_between_groups = []
    for group, origin_ids in enumerate(node_ids_of_groups):
        # One search starts from all the nodes of the group at once. A group without an edge
        # to another group has no kept node, so there is no search
        lengths = (
            graph.get_shortest_path_tree(set(origin_ids))["weights"]
            if origin_ids
            else []
        )
        shortest_lengths = [
            min(lengths[node_ids.start : node_ids.stop], default=inf)
            for node_ids in node_ids_of_groups
        ]
        shortest_lengths[group] = 0
        km_between_groups.append(
            [None if km == inf else int(km) for km in shortest_lengths]
        )
    return km_between_groups


def _reduce_edges(edges_by_origin, has_edge_to_other_zone):
    """Run the steps 1 to 3 of the module docstring on the edges inside a zone. Return the
    kept nodes, as `(index of the node, {index of the destination: length})`.

    `edges_by_origin` gives the edges of each node in the same form. The function changes
    it. `has_edge_to_other_zone` is 1 for each node with an edge to or from another zone, by
    index."""
    _contract_nodes(edges_by_origin, has_edge_to_other_zone)
    graph = Graph(edges_by_origin)
    indexes_with_edge_to_other_zone = [
        i for i, has_edge in enumerate(has_edge_to_other_zone) if has_edge
    ]
    edges_of_routes_by_origin = [{} for _ in edges_by_origin]
    for origin in indexes_with_edge_to_other_zone:
        predecessors = graph.get_shortest_path_tree(origin)["predecessors"]
        indexes_on_routes = {origin}
        for index in indexes_with_edge_to_other_zone:
            # Follow the shortest route back, from its last node to the origin, and keep its
            # edges. `predecessors[index]` is the node before `index` on this route, or -1
            # when no route arrives at `index`. The loop stops at a node of an earlier
            # route, because the rest of the way is already kept
            while index not in indexes_on_routes and predecessors[index] >= 0:
                indexes_on_routes.add(index)
                predecessor = predecessors[index]
                edges_of_routes_by_origin[predecessor][index] = edges_by_origin[
                    predecessor
                ][index]
                index = predecessor
    _contract_nodes(edges_of_routes_by_origin, has_edge_to_other_zone)
    return [
        (index, edges_of_node)
        for index, edges_of_node in enumerate(edges_of_routes_by_origin)
        if edges_of_node or has_edge_to_other_zone[index]
    ]


def _contract_nodes(edges_by_origin, has_edge_to_other_zone):
    """Remove nodes, and join their neighbors by new edges. The shortest lengths between the
    other nodes stay the same. The arguments are those of `_reduce_edges`, and the function
    changes `edges_by_origin`.

    A node stays when it has an edge to or from another zone, or when its removal would add
    more edges than it removes. Example: a dead end, with an edge to one neighbor and an
    edge from it, goes away without a new edge. A node in the middle of a road, with two
    edges in and two
    edges out, goes away with two new edges."""
    origins_by_destination = [set() for _ in edges_by_origin]
    for index, edges_of_node in enumerate(edges_by_origin):
        for destination in edges_of_node:
            origins_by_destination[destination].add(index)
    indexes_to_contract = [
        i for i, has_edge in enumerate(has_edge_to_other_zone) if not has_edge
    ]
    while indexes_to_contract:
        index = indexes_to_contract.pop()
        origins, edges_of_node = (
            origins_by_destination[index],
            edges_by_origin[index],
        )
        # A route passes over the node from each origin of its edges to each destination.
        # Count the edges to add: an edge that exists only gets a new length
        pairs_to_join = [
            (o, d) for o in origins for d in edges_of_node if o != d
        ]
        new_edge_count = sum(
            d not in edges_by_origin[o] for o, d in pairs_to_join
        )
        if new_edge_count > len(origins) + len(edges_of_node):
            continue
        for origin, destination in pairs_to_join:
            edges_by_origin[origin][destination] = min(
                edges_by_origin[origin][index] + edges_of_node[destination],
                edges_by_origin[origin].get(destination, inf),
            )
            origins_by_destination[destination].add(origin)
        for origin in origins:
            del edges_by_origin[origin][index]
        for destination in edges_of_node:
            origins_by_destination[destination].remove(index)
        # The edges of the neighbors have changed. A neighbor that had to stay before can
        # perhaps go away now, so look at each of them again
        indexes_to_contract.extend(
            i
            for i in origins.union(edges_of_node)
            if not has_edge_to_other_zone[i]
        )
        edges_by_origin[index], origins_by_destination[index] = {}, set()
