"""Build the reduced graph of a zone: a small graph that stands for the zone in a search.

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

HOW THE LENGTHS ARE ROUNDED

A computer rounds each number, so a stored length could be a little larger than the length
of the real route. This would break the rule above. So the code makes each length smaller
before it stores it, by about one part in 10 million: 2 km becomes 1.9999998 km
(`_FACTOR_TO_ROUND_DOWN`).

This margin also covers the errors of the sums. Step 2 adds the lengths of the edges of a
route, in float64 numbers. A route in a zone has at most 12,000 edges, so the error of its
length is at most 3e-12 of this length. The margin is 5e-8 of the length or more.
"""

from array import array
from collections.abc import Sequence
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
    node_ids: range,
    has_edge_to_other_zone: bytearray,
    class_id: int,
) -> tuple[dict[str, array], set[int]]:
    """Return the reduced graph of a zone. The module docstring describes it.

    Args:
        arrays: The network arrays, with `edge_class_ids`.
        node_ids: The ids of the nodes of the zone.
        has_edge_to_other_zone: The result of `find_nodes_with_edges_to_other_zones`.
        class_id: The class id to give to the contracted edges.

    Returns:
        `(reduced_graph, class_ids)`: the arrays of `ARRAYS_OF_REDUCED_GRAPH`, by name,
        and the ids of the classes of the edges inside the zone. The contracted edges
        stand for routes on these edges, so a metric needs these classes to give a weight
        to the contracted edges.
    """
    first_edge_ids = arrays["node_first_edge_ids"]
    destination_node_ids = arrays["edge_destination_node_ids"]
    lengths = arrays["metric_length"]
    edge_class_ids = arrays["edge_class_ids"]
    accesses = arrays.get("edge_travel_profile_access")
    # 1. Read the edges of each node of the zone. The index of a node is its place in
    # `node_ids`. An edge inside the zone goes into `edges_by_origin`: for each origin, a
    # dictionary {index of the destination: length}. Any other edge goes to another zone
    edges_by_origin, edge_ids_to_other_zones, class_ids = [], [], set()
    for node_id in node_ids:
        edges_of_node, edge_ids_of_node_to_other_zones = {}, []
        for edge_id in range(
            first_edge_ids[node_id], first_edge_ids[node_id + 1]
        ):
            destination_id = destination_node_ids[edge_id]
            if destination_id not in node_ids:
                edge_ids_of_node_to_other_zones.append(edge_id)
            elif destination_id != node_id:
                class_ids.add(edge_class_ids[edge_id])
                index = destination_id - node_ids.start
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
    has_edge_to_other_zone_by_index = has_edge_to_other_zone[
        node_ids.start : node_ids.stop
    ]
    for index, edges_of_node in _reduce_edges(
        edges_by_origin, has_edge_to_other_zone_by_index
    ):
        reduced_graph["kept_node_ids"].append(node_ids[index])
        reduced_graph["node_first_edge_ids"].append(
            len(reduced_graph["metric_length"])
        )
        edges = [
            (node_ids[i], length, class_id, OPEN_TO_EVERY_TRAVEL_PROFILE)
            for i, length in edges_of_node.items()
        ] + [
            (
                destination_node_ids[edge_id],
                lengths[edge_id],
                edge_class_ids[edge_id],
                accesses[edge_id] if accesses else OPEN_TO_EVERY_TRAVEL_PROFILE,
            )
            for edge_id in edge_ids_to_other_zones[index]
        ]
        for destination_id, length, edge_class_id, access in edges:
            reduced_graph["edge_destination_node_ids"].append(destination_id)
            reduced_graph["metric_length"].append(
                length * _FACTOR_TO_ROUND_DOWN
            )
            reduced_graph["edge_class_ids"].append(edge_class_id)
            reduced_graph["edge_travel_profile_access"].append(access)
    return reduced_graph, class_ids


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
