"""Build the reduced graph of a zone of a network, and of a group of zones.

WHAT IT ANSWERS

`scgraph.network_model.network_zones` cuts a network into zones. A route goes through few
of them. The "reduced graph" of a zone lets a search cross the zone without its nodes and
its edges. It takes a few percent of the bytes of the zone. The reduced graph of a "group"
lets a search cross several neighbor zones at once.

WHAT THE REDUCED GRAPH HOLDS

An "inner edge" of a zone joins two of its nodes. A "border node" of a zone has an edge to
another zone, or from another zone. The reduced graph holds:

- the kept nodes: every border node, and some other nodes where routes meet;
- the contracted edges between the kept nodes. A contracted edge stands for a route on
  inner edges. Its length is the length of this route;
- the edges that leave the zone.

Example: a zone holds the road A - B - C - D, with 1 km for each edge. A and D have an
edge to another zone. A longer road, A - E - D, has 2 km for each edge. The reduced graph
holds A, D, and an edge of 3 km in each direction. No shortest route between A and D goes
through E, so the reduced graph does not hold E.

HOW A RUN GOES

1. Contract nodes. A node goes away when the contracted edges that replace it are not more
   than its own edges. A border node stays.
2. Find the shortest route from each border node to each other one. Keep the edges of these
   routes, and drop the other ones.
3. Contract nodes again: fewer edges are left, so more nodes can go away.
4. Add the edges that leave the zone.

Step 1 does not change the lengths between the border nodes. It makes step 2 faster,
because the searches read fewer nodes.

WHY A SEARCH CAN READ IT

A route that crosses the zone enters it at a border node and leaves it at a border node.
Take such a route, of length L. The kept edges have a shortest route between the same two
border nodes, so its length is L or less. This is also true when the route takes edges
that step 2 dropped.

The steps read the lengths only, not the classes and not the travel profiles. In a metric,
a contracted edge weighs its length times the smallest weight per km of the inner edges of
its node mode, and it is open to every travel profile. So the route on the kept edges
weighs at most L times this smallest weight. The route that crosses the zone weighs at
least this value, for any metric of weights per km and any travel profile.

A GROUP OF ZONES

A group is a range of consecutive zones. Its reduced graph is defined as the one of a zone,
with the group in place of the zone: an inner edge joins two nodes of the group, and a
border node has an edge to another group, or from another group.

The steps read the reduced graphs of the zones of the group, joined into one graph
(`join_reduced_graphs`), and not the network. This gives the same lengths. A border node of
the group is a border node of its zone, so the joined graph has it. The joined graph also
has the edges between the zones, and the shortest lengths inside each zone.

Example: a group has the zones 0 and 1, and a road goes from the zone 7 to the zone 8
through both. The road enters the group at the node 10, goes from the zone 0 to the zone 1
by the edge 900 -> 13000, and leaves the group at the node 20000. The reduced graph of the
zone 0 holds 10 and 900, and the one of the zone 1 holds 13000 and 20000. The reduced graph
of the group holds 10 and 20000 only, with one edge between them.

HOW THE NUMBERS ARE ROUNDED

Two routes can have the same length up to a rounding error. Step 2 keeps one of them, and
it can be the longer one. A route in a group has at most 768,000 edges (64 zones of 12,000
nodes), so the difference is at most 2e-10 of the length, in float64 numbers. The file
rounds each length down by at least 5e-8 of it (`_FACTOR_TO_ROUND_DOWN`), and the lengths
of a group twice. So the bound stays below the weight of every route.
"""

from array import array
from collections.abc import Sequence
from math import inf

from scgraph.network_model.travel_profile_access import (
    OPEN_TO_EVERY_TRAVEL_PROFILE,
)
from scgraph.search.graph_backend import Graph

# The arrays of a reduced graph: the typecode, and the entity that has the values.
# `kept_node_ids` and `edge_destination_node_ids` hold ids of the whole network. The
# other names are those of a network file.
ARRAYS_OF_REDUCED_GRAPH = {
    "kept_node_ids": ("i", "kept_node"),
    "node_first_edge_ids": ("i", "kept_node"),
    "edge_destination_node_ids": ("i", "kept_edge"),
    "metric_length": ("f", "kept_edge"),
    "edge_class_ids": ("B", "kept_edge"),
    "edge_travel_profile_access": ("B", "kept_edge"),
    "edge_speed_limits_in_hundredths_of_kmh": ("H", "kept_edge"),
}
# A float32 number is the closest one, so it can be above the float64 number, by 2**-24 of
# it at most. With this factor, it is below the float64 number, by 2**-24 of it at least.
_FACTOR_TO_ROUND_DOWN = 1 - 2**-23


def find_border_nodes(
    arrays: dict[str, array | memoryview], first_node_ids: Sequence[int]
) -> bytearray:
    """Return 1 for each border node of a network and 0 for each other node, by node id.

    Args:
        arrays: The network arrays.
        first_node_ids: The first node id of each zone, then the count of the nodes.
    """
    first_edge_ids = arrays["node_first_edge_ids"]
    destination_node_ids = arrays["edge_destination_node_ids"]
    is_border_node = bytearray(first_node_ids[-1])
    for first, end in zip(first_node_ids, first_node_ids[1:]):
        for node_id in range(first, end):
            for destination_id in destination_node_ids[
                first_edge_ids[node_id] : first_edge_ids[node_id + 1]
            ]:
                if not first <= destination_id < end:
                    is_border_node[node_id] = is_border_node[destination_id] = 1
    return is_border_node


def build_reduced_graph(
    arrays: dict[str, array | memoryview],
    node_ids: Sequence[int],
    is_border_node: bytearray,
    class_id: int,
) -> tuple[dict[str, array], dict[int, int]]:
    """Return the reduced graph of a zone or of a group. The module docstring describes
    it.

    Args:
        arrays: The arrays of the edges of the network, with `edge_class_ids`, or those of
            `join_reduced_graphs`. `node_first_edge_ids` gives the first edge id of each
            node of `node_ids`, then the end of the edges of the last one.
        node_ids: The ids of the nodes of the zone or of the group.
        is_border_node: The result of `find_border_nodes`.
        class_id: The class id to give to the contracted edges.

    Returns:
        `(reduced_graph, highest_limits)`: the arrays of `ARRAYS_OF_REDUCED_GRAPH`, by
        name, and the highest speed limit of the inner edges of each class, by class id,
        without `class_id`. The limit 0 says that no edge of the class has a limit.
    """
    index_of_each_node = {node_id: i for i, node_id in enumerate(node_ids)}
    first_edge_ids = arrays["node_first_edge_ids"]
    destination_node_ids = arrays["edge_destination_node_ids"]
    lengths = arrays["metric_length"]
    edge_class_ids = arrays["edge_class_ids"]
    accesses = arrays.get("edge_travel_profile_access")
    limits = arrays.get("edge_speed_limits_in_hundredths_of_kmh")
    rows, edge_ids_to_other_zones, highest_limits = [], [], {}
    for node_id, first, end in zip(
        node_ids, first_edge_ids, first_edge_ids[1:]
    ):
        row, leaving_edge_ids = {}, []
        for edge_id in range(first, end):
            index = index_of_each_node.get(destination_node_ids[edge_id])
            if index is None:
                leaving_edge_ids.append(edge_id)
            elif node_ids[index] != node_id:
                edge_class_id = edge_class_ids[edge_id]
                highest_limits[edge_class_id] = max(
                    limits[edge_id] if limits else 0,
                    highest_limits.get(edge_class_id, 0),
                )
                row[index] = min(lengths[edge_id], row.get(index, inf))
        rows.append(row)
        edge_ids_to_other_zones.append(leaving_edge_ids)
    reduced = {
        name: array(typecode)
        for name, (typecode, _) in ARRAYS_OF_REDUCED_GRAPH.items()
    }
    is_border = bytes(is_border_node[node_id] for node_id in node_ids)
    for index, row in _reduce(rows, is_border):
        reduced["kept_node_ids"].append(node_ids[index])
        reduced["node_first_edge_ids"].append(len(reduced["metric_length"]))
        edges = [
            (node_ids[i], length, class_id, OPEN_TO_EVERY_TRAVEL_PROFILE, 0)
            for i, length in row.items()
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
            reduced["edge_destination_node_ids"].append(destination_id)
            reduced["metric_length"].append(length * _FACTOR_TO_ROUND_DOWN)
            reduced["edge_class_ids"].append(edge_class_id)
            reduced["edge_travel_profile_access"].append(access)
            reduced["edge_speed_limits_in_hundredths_of_kmh"].append(limit)
    highest_limits.pop(class_id, None)
    return reduced, highest_limits


def join_reduced_graphs(
    reduced_graphs: Sequence[dict[str, array]],
) -> dict[str, array]:
    """Return the reduced graphs of the zones of a group as one graph, for
    `build_reduced_graph`. `kept_node_ids` gives the ids of its nodes."""
    joined = {
        name: array(typecode)
        for name, (typecode, _) in ARRAYS_OF_REDUCED_GRAPH.items()
    }
    for reduced_graph in reduced_graphs:
        edge_count = len(joined["metric_length"])
        for name, values in reduced_graph.items():
            if name == "node_first_edge_ids":
                values = array("i", (edge_count + i for i in values))
            joined[name].extend(values)
    joined["node_first_edge_ids"].append(len(joined["metric_length"]))
    return joined


def _reduce(rows, is_border):
    """The kept nodes of a graph, as `(index, row)`. `rows` gives the edges of each node,
    as `{index of the destination: length}`. The function changes it."""
    _contract_nodes(rows, is_border)
    graph = Graph(rows)
    border_indexes = [i for i, is_kept in enumerate(is_border) if is_kept]
    rows_of_routes = [{} for _ in rows]
    for origin in border_indexes:
        predecessors = graph.get_shortest_path_tree(origin)["predecessors"]
        seen = {origin}
        for index in border_indexes:
            # Follow the route back, until a node of an earlier route. The predecessor -1
            # says that no route arrives
            while index not in seen and predecessors[index] >= 0:
                seen.add(index)
                predecessor = predecessors[index]
                rows_of_routes[predecessor][index] = rows[predecessor][index]
                index = predecessor
    _contract_nodes(rows_of_routes, is_border)
    return [
        (index, row)
        for index, row in enumerate(rows_of_routes)
        if row or is_border[index]
    ]


def _contract_nodes(rows, is_border):
    """Contract each node that is not a border node, unless this adds edges. The shortest
    lengths between the other nodes stay the same. The function changes `rows`.
    """
    origins_of_nodes = [set() for _ in rows]
    for index, row in enumerate(rows):
        for destination in row:
            origins_of_nodes[destination].add(index)
    indexes = [i for i, is_kept in enumerate(is_border) if not is_kept]
    while indexes:
        index = indexes.pop()
        origins, row = origins_of_nodes[index], rows[index]
        routes = [(o, d) for o in origins for d in row if o != d]
        new_edge_count = sum(d not in rows[o] for o, d in routes)
        if new_edge_count > len(origins) + len(row):
            continue
        for origin, destination in routes:
            rows[origin][destination] = min(
                rows[origin][index] + row[destination],
                rows[origin].get(destination, inf),
            )
            origins_of_nodes[destination].add(origin)
        for origin in origins:
            del rows[origin][index]
        for destination in row:
            origins_of_nodes[destination].remove(index)
        # A neighbor has other edges now, so it may go away too
        indexes.extend(i for i in origins.union(row) if not is_border[i])
        rows[index], origins_of_nodes[index] = {}, set()
