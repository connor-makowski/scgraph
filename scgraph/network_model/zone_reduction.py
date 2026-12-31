"""Build the reduced graph of a zone of a network.

WHAT IT ANSWERS

`scgraph.network_model.network_zones` cuts a network into zones. A route goes through few
of them. The "reduced graph" of a zone lets a search cross the zone without its nodes and
its edges. It takes about a tenth of the bytes of the zone.

WHAT THE REDUCED GRAPH HOLDS

An "inner edge" of a zone joins two of its nodes. A "border node" of a zone has an edge to
another zone, or from another zone. The reduced graph holds:

- the kept nodes: every border node, and the nodes that the reduction keeps;
- the contracted edges between the kept nodes. A contracted edge stands for a route on
  inner edges. Its length is the length of this route;
- the edges that leave the zone.

Example: a zone holds the road A - B - C - D, with 1 km for each edge. A and D have an
edge to another zone. The reduced graph holds A, D, and an edge of 3 km in each direction.

HOW A RUN GOES

1. Build the graph of the inner edges, and reduce it with two levels (`ARCHITECTURE.md`,
   section 4).
2. Clear the mark of each border node, and build the two levels again from the marks. A
   level gives the right lengths for any marks.
3. Add the edges that leave the zone.

WHY A SEARCH CAN READ IT

The shortest route between two border nodes on inner edges has the same length on the
contracted edges. The reduction reads the length only, and it does not read the travel
profiles. So for one travel profile, or for another metric, a contracted edge gives a
lower bound: its length times the smallest weight per km of the zone. The lengths are
float32 numbers, rounded down, so they are never above the lengths of the network.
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
}
# A float32 number is the closest one, so it can be above the float64 number. This
# factor is below 1 by twice the largest relative error.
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
    node_ids: range,
    is_border_node: bytearray,
    class_id: int,
) -> tuple[dict[str, array], set[int]]:
    """Return the reduced graph of a zone. The module docstring describes it.

    Args:
        arrays: The network arrays, with `edge_class_ids`.
        node_ids: The ids of the nodes of the zone.
        is_border_node: The result of `find_border_nodes`.
        class_id: The class id to give to the contracted edges.

    Returns:
        `(reduced_graph, class_ids)`: the arrays of `ARRAYS_OF_REDUCED_GRAPH`, by name,
        and the ids of the classes of the inner edges.
    """
    first_edge_ids = arrays["node_first_edge_ids"]
    destination_node_ids = arrays["edge_destination_node_ids"]
    lengths = arrays["metric_length"]
    edge_class_ids = arrays["edge_class_ids"]
    accesses = arrays.get("edge_travel_profile_access")
    rows, edge_ids_to_other_zones, class_ids = [], [], set()
    for node_id in node_ids:
        row, leaving_edge_ids = {}, []
        for edge_id in range(
            first_edge_ids[node_id], first_edge_ids[node_id + 1]
        ):
            destination_id = destination_node_ids[edge_id]
            if destination_id not in node_ids:
                leaving_edge_ids.append(edge_id)
            elif destination_id != node_id:
                class_ids.add(edge_class_ids[edge_id])
                index = destination_id - node_ids.start
                row[index] = min(lengths[edge_id], row.get(index, inf))
        rows.append(row)
        edge_ids_to_other_zones.append(leaving_edge_ids)
    reduced = {
        name: array(typecode)
        for name, (typecode, _) in ARRAYS_OF_REDUCED_GRAPH.items()
    }
    is_border = is_border_node[node_ids.start : node_ids.stop]
    for index, row in _reduce(rows, is_border):
        reduced["kept_node_ids"].append(node_ids[index])
        reduced["node_first_edge_ids"].append(len(reduced["metric_length"]))
        edges = [
            (node_ids[i], length, class_id, OPEN_TO_EVERY_TRAVEL_PROFILE)
            for i, length in row.items()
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
            reduced["edge_destination_node_ids"].append(destination_id)
            reduced["metric_length"].append(length * _FACTOR_TO_ROUND_DOWN)
            reduced["edge_class_ids"].append(edge_class_id)
            reduced["edge_travel_profile_access"].append(access)
    return reduced, class_ids


def _reduce(rows, is_border):
    """The kept nodes of a graph, as `(index, row)`. `rows` gives the edges of each node,
    as `{index of the destination: length}`. A border node stays."""
    graph = Graph(rows)
    graph.create_reduction(level_count=2)
    marks_of_levels = [
        bytes(
            bool(mark) and not border for mark, border in zip(marks, is_border)
        )
        for marks in (graph.is_reduced, graph._get_second_level_marks())
        if marks is not None
    ]
    graph._reduce_with(
        graph._build_reduction_from_marks(
            marks_of_levels[0], "searched", False, 0
        ),
        0,
    )
    indexes = range(len(rows))
    if len(marks_of_levels) == 2:
        graph._add_second_level_from_marks(marks_of_levels[1], "searched", 256)
        # The second level is a graph of the nodes that the first one keeps
        indexes = [i for i in indexes if not marks_of_levels[0][i]]
        graph = graph._second_level_graph
    return [
        (index, {indexes[i]: length for i, length in row.items()})
        for index, is_reduced, row in zip(
            indexes, graph.is_reduced, graph.reduced_graph
        )
        if not is_reduced
    ]
