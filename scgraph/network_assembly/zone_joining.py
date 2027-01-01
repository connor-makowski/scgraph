"""Join some zones of a network into the arrays of one network.

WHAT IT ANSWERS

The file of a large network is cut into small pieces, the "zones"
(`scgraph.network_model.network_zones`). A user loads the roads around one city, and scgraph
downloads only the zones that this area needs: the "loaded zones". `join_zones` makes one
network from them, as if the rest of the world did not exist.
`network_selection.select_part` then cuts this network at the sides of the area, as it cuts
a whole network.

HOW A RUN GOES

1. Put the arrays of the loaded zones one after the other, in the order of the network.
2. Give new ids. The arrays of a zone hold ids of the whole network. But in the new network,
   the first loaded zone starts at the node 0, and so on. The nodes of a zone stay side by
   side, so the same number is added to all their ids. The ids of its edges and of its shape
   points move in the same way.
3. Drop the edges to a zone that is not loaded: their destination is not in the new network.

Example: the network has 12 road nodes in three zones, and a port in a fourth zone. Each
line is two edges, one in each direction.

        zone 0              zone 1               zone 2           zone 3
    0 - 1 - 2 - 3  ----  4 -- 5 -- 7  ----  8 - 9 - 10 - 11  ----  12
                         |         |
                         +--- 6 ---+

The area of the user needs the zones 1 and 2.

- Step 1 puts the nodes 4 to 7, then the nodes 8 to 11.
- Step 2 adds -4 to each id: the nodes 4 to 11 become 0 to 7. The edge 7 -> 8 becomes the
  edge 3 -> 4.
- Step 3 drops the edge 4 -> 3, to the zone 0, and the edge 11 -> 12, to the zone 3.

WHY THE AREA IS THE SAME AS IN THE WHOLE NETWORK

`find_zones_of_area` finds each zone that can hold a node of the area. So a zone that is not
loaded has no node of the area, and `select_part` would drop all its nodes and their edges.
The order of the other nodes does not change, and the edges of each node keep their order.
So the result has exactly the same arrays as a selection in the whole network.

THE NETWORK OF A ROUTE

A search of a route needs more than the loaded zones: the route can cross a zone that is not
loaded. The caller then also gives reduced graphs: small graphs that stand for the zones
that are not loaded (`scgraph.network_model.zone_reduction`). One reduced graph stands for
one zone, or for a group of zones. `scgraph.geographs.geograph_by_zones` explains the
search.

Example: the zones 0, 2 and 3 are loaded. The reduced graph of the zone 1 has the nodes 4
and 7, and an edge 4 -> 7 in place of the route 4 -> 5 -> 7. Such an edge is a "contracted
edge": it stands for a route through the zone. The new network has the nodes of the loaded
zones first, then those of the reduced graph:

| Part | Ids in the whole network | New ids |
|---|---|---|
| Zone 0 | 0 to 3 | 0 to 3 |
| Zone 2 | 8 to 11 | 4 to 7 |
| Zone 3 | 12 | 8 |
| Reduced graph of the zone 1 | 4 and 7 | 9 and 10 |

Step 3 drops no edge here: the edge 3 -> 4 becomes the edge 3 -> 9.

The header of the new network says which nodes and which edges come from a reduced graph:

- The nodes have the node mode `reduced`. A reduced graph does not hold the points of its
  nodes, so they all have the point (0, 0). So the caller must not let a point of a user
  snap to this node mode.
- The contracted edges have a class for each node mode, such as `contracted_road`. The row
  of this class in `class_table` has the key `classes_of_inner_edges`: the classes of the
  roads that these edges stand for. A metric needs them to give a weight to these edges
  (`scgraph.metrics.metric.set_weights_of_contracted_edges`).
"""

from array import array
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import chain, count, repeat
from operator import add, ne

from scgraph.network_assembly.network_selection import select_nodes_and_edges
from scgraph.network_model import network_file
from scgraph.network_model.network_zones import list_first_node_ids

# The new id that `join_zones` gives to a node of a zone that is not loaded. No node has
# this id
_NOT_LOADED = -1


def join_zones(
    index: dict,
    zone_ids: Sequence[int],
    arrays_of_zones: Iterable[dict[str, array]],
    reduced_graphs: Sequence[dict[str, array]] | None = None,
) -> tuple[dict[str, array | memoryview], dict]:
    """Return the arrays and the header of a network that holds some zones only. The module
    docstring gives the steps, with an example.

    Args:
        index: The index of the zones file.
        zone_ids: The ids of the zones to join, in increasing order.
        arrays_of_zones: For each zone of `zone_ids`, its arrays by name, as
            `network_zones.read_block` returns them. The function takes one zone at a
            time. So the caller can give an iterator that reads each zone only when the
            function needs it.
        reduced_graphs: The reduced graphs that stand for all the zones that are not loaded,
            as `index_destinations` returns them.
            With None, the function drops the edges to these zones. With reduced graphs,
            `zone_ids` has at least one zone.

    Returns:
        `(arrays, metadata)`, as `network_selection.select_part` takes them.
    """
    zones = index["zones"]
    first_node_ids = list_first_node_ids(zones)
    # The number to add to the node ids of each zone, or None for a zone that is not loaded.
    # Example: the zones 1 and 2 are loaded, and each zone has 4 nodes. The zone 1 starts at
    # the node 4 and becomes the first one: 0 - 4 = -4. For the zone 2, 4 - 8 = -4
    shift_of_each_zone = [None] * len(zones)
    node_count, node_count_of_each_mode = 0, Counter()
    for zone_id in zone_ids:
        zone = zones[zone_id]
        shift_of_each_zone[zone_id] = node_count - first_node_ids[zone_id]
        node_count += zone["node_count"]
        node_count_of_each_mode[zone["node_mode_id"]] += zone["node_count"]
    metadata = dict(index["metadata"])
    metadata["node_modes"] = [
        {**row, "node_count": node_count_of_each_mode[node_mode_id]}
        for node_mode_id, row in enumerate(metadata["node_modes"])
    ]
    first_kept_node_id = node_count
    if reduced_graphs is not None:
        # A dictionary gives the new id of each node of the new network, by its id in the
        # whole network. Example of the module docstring: {0: 0, ..., 12: 8, 4: 9, 7: 10}. A
        # route loads few zones, so the dictionary is small, and it is faster than the search
        # of the zone below
        kept_node_ids = [graph["kept_node_ids"] for graph in reduced_graphs]
        node_ids = chain(
            *(
                range(*first_node_ids[zone_id : zone_id + 2])
                for zone_id in zone_ids
            ),
            *kept_node_ids,
        )
        find_new_id = dict(zip(node_ids, count())).__getitem__
        node_count += sum(map(len, kept_node_ids))
        metadata["classes"] = [
            *metadata["classes"],
            *(
                {
                    "name": f"contracted_{row['name']}",
                    "edge_mode": None,
                    "classes_of_inner_edges": classes,
                }
                for row, classes in zip(
                    metadata["node_modes"], index["classes_of_inner_edges"]
                )
            ),
        ]
        metadata["node_modes"].append(
            {
                "name": "reduced",
                "node_count": node_count - first_kept_node_id,
            }
        )
    else:

        def find_new_id(node_id):
            # Find the zone of the node, then add the number of this zone
            shift = shift_of_each_zone[
                bisect_right(first_node_ids, node_id) - 1
            ]
            return _NOT_LOADED if shift is None else node_id + shift

    joined_arrays = {"edge_destination_node_ids": array("i")}
    new_destinations = joined_arrays["edge_destination_node_ids"]
    for arrays in arrays_of_zones:
        # 2. The new ids of the edges and of the shape points. The zones before this one
        # have already `len(new_destinations)` edges, so the edges of this zone start there
        arrays["node_first_edge_ids"] = _move_ids(
            arrays["node_first_edge_ids"], len(new_destinations)
        )
        if "shape_points" in arrays:
            arrays["edge_first_shape_point_ids"] = _move_ids(
                arrays["edge_first_shape_point_ids"],
                len(joined_arrays.get("shape_points", ())) // 2,
            )
        destinations = array(
            "i", map(find_new_id, arrays["edge_destination_node_ids"])
        )
        arrays["edge_destination_node_ids"] = destinations
        if reduced_graphs and 1 in arrays.get("edge_has_reversed_shape", ()):
            # The two directions of a road have the same shape. The file stores it once, for
            # the edge 4 -> 3 for example. The edge 3 -> 4 then has the flag 1, which means
            # "read the shape of the edge 4 -> 3 backwards". When the node 4 is in a reduced
            # graph, its edges have no shapes. So the edge 3 -> 4 gets the flag 0, and has
            # no shape either
            arrays["edge_has_reversed_shape"] = array(
                "B",
                (
                    is_reversed and node_id < first_kept_node_id
                    for is_reversed, node_id in zip(
                        arrays["edge_has_reversed_shape"], destinations
                    )
                ),
            )
        # 1. The arrays, one zone after the other
        for name, values in arrays.items():
            joined_arrays.setdefault(name, array(values.typecode)).extend(
                values
            )
    if reduced_graphs:
        _add_reduced_graphs(joined_arrays, reduced_graphs, find_new_id)
    joined_arrays["node_first_edge_ids"].append(len(new_destinations))
    if "shape_points" in joined_arrays:
        joined_arrays["edge_first_shape_point_ids"].append(
            len(joined_arrays["shape_points"]) // 2
        )
    # 3. Drop the edges to a zone that is not loaded
    if reduced_graphs is None and _NOT_LOADED in new_destinations:
        is_edge_kept = bytes(map(ne, new_destinations, repeat(_NOT_LOADED)))
        # `select_nodes_and_edges` reads the destination of each edge, also of the edges
        # that it drops. -1 is not a node, so replace it by the node 0
        joined_arrays["edge_destination_node_ids"] = array(
            "i", map(max, new_destinations, repeat(0))
        )
        joined_arrays = select_nodes_and_edges(
            joined_arrays, b"\1" * node_count, is_edge_kept
        )
    return joined_arrays, metadata


def index_destinations(reduced_graph: dict[str, array]) -> dict[str, array]:
    """Prepare a reduced graph for `join_zones`, which can then join it many times.

    Each new network gives other ids to the same nodes. A reduced graph has many edges, but
    few nodes at their ends. So this function lists these nodes once, and each edge gives the
    index of its destination in this list. `join_zones` then finds a new id for each node of
    the list, and not for each edge.

    Example: the reduced graph of the zone 1 has the edges 4 -> 7, 4 -> 3, 7 -> 4 and 7 -> 8.
    `node_ids` is [4, 7, 3, 8]: the nodes of the reduced graph, then the nodes of other zones.
    `edge_destination_indexes` is [1, 2, 0, 3].

    Args:
        reduced_graph: The arrays by name, as `network_zones.read_block` returns them.

    Returns:
        The same arrays, with `node_ids` and `edge_destination_indexes` in place of
        `edge_destination_node_ids`, and the lengths in float64.
    """
    arrays = dict(reduced_graph)
    destination_node_ids = arrays.pop("edge_destination_node_ids")
    # The file has these lengths in float32, and those of the zones in float64
    arrays["metric_length"] = array("d", arrays["metric_length"])
    # A dictionary keeps the order, and holds each node once
    node_ids = dict.fromkeys(
        chain(arrays["kept_node_ids"], destination_node_ids)
    )
    index_of_each_node = dict(zip(node_ids, count()))
    arrays["node_ids"] = array("i", node_ids)
    arrays["edge_destination_indexes"] = array(
        "i", map(index_of_each_node.__getitem__, destination_node_ids)
    )
    return arrays


def _add_reduced_graphs(joined_arrays, reduced_graphs, find_new_id):
    """Put the arrays of the reduced graphs after those of the loaded zones, which
    `joined_arrays` holds already."""
    new_destinations = joined_arrays["edge_destination_node_ids"]
    for graph in reduced_graphs:
        joined_arrays["node_first_edge_ids"].extend(
            _move_ids(graph["node_first_edge_ids"], len(new_destinations))
        )
        new_ids = list(map(find_new_id, graph["node_ids"]))
        new_destinations.extend(
            array(
                "i",
                map(new_ids.__getitem__, graph["edge_destination_indexes"]),
            )
        )
        for name in graph.keys() & joined_arrays.keys():
            if name != "node_first_edge_ids":
                joined_arrays[name].extend(graph[name])
    # A reduced graph has no points, no shapes and no external ids, for example. Fill the end
    # of each of these arrays with zeros
    entity_counts = {
        "node": len(joined_arrays["node_first_edge_ids"]),
        "edge": len(new_destinations),
    }
    for name, values in joined_arrays.items():
        array_format = network_file.get_array_format(name)
        if array_format.entity in entity_counts:
            missing_value_count = array_format.value_count * entity_counts[
                array_format.entity
            ] - len(values)
            if name == "edge_first_shape_point_ids":
                # An edge without a shape starts and ends at the same shape point
                end = len(joined_arrays["shape_points"]) // 2
                values.extend(array("i", [end]) * missing_value_count)
            else:
                values.frombytes(bytes(values.itemsize * missing_value_count))


def _move_ids(ids, new_first_id):
    """Add the same number to all the ids, so that the first one becomes `new_first_id`.
    Example: [7, 10, 12, 14] with the new first id 0 becomes [0, 3, 5, 7].

    The ids are in increasing order."""
    shift = new_first_id - ids[0] if ids else 0
    return array("i", map(add, ids, repeat(shift)))
