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
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import chain, repeat
from operator import ne

from scgraph.network_assembly.network_selection import select_nodes_and_edges
from scgraph.network_model import network_file
from scgraph.network_model.network_zones import list_first_node_ids

try:
    from scgraph.cpp import (
        find_indexes_of_ids,
        flag_edges_between_flagged_nodes,
        join_first_ids,
    )
except ImportError:
    from scgraph.network_assembly.edge_selection import (
        flag_edges_between_flagged_nodes,
    )
    from scgraph.network_assembly.id_renumbering import (
        find_indexes_of_ids,
        join_first_ids,
    )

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
        reduced_graphs: The reduced graphs that stand for all the zones that are not loaded.
            With None, the function drops the edges to these zones. With reduced graphs,
            `zone_ids` has at least one zone.

    Returns:
        `(arrays, metadata)`, as `network_selection.select_part` takes them.
    """
    zones = index["zones"]
    node_count_of_each_mode = Counter()
    for zone_id in zone_ids:
        zone = zones[zone_id]
        node_count_of_each_mode[zone["node_mode_id"]] += zone["node_count"]
    metadata = dict(index["metadata"])
    metadata["node_modes"] = [
        {**row, "node_count": node_count_of_each_mode[node_mode_id]}
        for node_mode_id, row in enumerate(metadata["node_modes"])
    ]
    ids_in_the_whole_network = list_ids_in_the_whole_network(
        index, zone_ids, reduced_graphs or ()
    )
    node_count = len(ids_in_the_whole_network)
    first_kept_node_id = sum(node_count_of_each_mode.values())
    if reduced_graphs is not None:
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

    # 1. The arrays, one zone after the other, then the reduced graphs. The arrays of ids of
    # edges and of shape points stay apart: step 2 joins them
    joined_arrays, first_edge_ids, first_shape_point_ids = {}, [], []
    edge_counts, shape_point_counts = [], []
    for arrays in arrays_of_zones:
        first_edge_ids.append(arrays.pop("node_first_edge_ids"))
        edge_counts.append(len(arrays["edge_destination_node_ids"]))
        if "shape_points" in arrays:
            first_shape_point_ids.append(
                arrays.pop("edge_first_shape_point_ids")
            )
            shape_point_counts.append(len(arrays["shape_points"]) // 2)
        for name, values in arrays.items():
            joined_arrays.setdefault(name, array(values.typecode)).extend(
                values
            )
    loaded_edge_count = sum(edge_counts)
    if reduced_graphs:
        first_edge_ids += [
            graph["node_first_edge_ids"] for graph in reduced_graphs
        ]
        edge_counts += [
            len(graph["edge_destination_node_ids"]) for graph in reduced_graphs
        ]
        _add_reduced_graphs(
            joined_arrays, reduced_graphs, node_count, sum(edge_counts)
        )
        if first_shape_point_ids:
            # An edge of a reduced graph has no shape. So each one starts at the same shape
            # point, right after the last one
            first_shape_point_ids.append(
                array("i", [0]) * (sum(edge_counts) - loaded_edge_count)
            )
            shape_point_counts.append(0)

    # 2. The new ids
    joined_arrays["node_first_edge_ids"] = join_first_ids(
        first_edge_ids, edge_counts
    )
    if first_shape_point_ids:
        joined_arrays["edge_first_shape_point_ids"] = join_first_ids(
            first_shape_point_ids, shape_point_counts
        )
    joined_arrays["edge_destination_node_ids"] = new_destinations = (
        find_indexes_of_ids(
            ids_in_the_whole_network, joined_arrays["edge_destination_node_ids"]
        )
    )
    if reduced_graphs and "edge_has_reversed_shape" in joined_arrays:
        # The two directions of a road have the same shape. The file stores it once, for
        # the edge 4 -> 3 for example. The edge 3 -> 4 then has the flag 1, which means
        # "read the shape of the edge 4 -> 3 backwards". When the node 4 is in a reduced
        # graph, its edges have no shapes. So the edge 3 -> 4 gets the flag 0, and has
        # no shape either
        is_between_loaded_nodes = flag_edges_between_flagged_nodes(
            joined_arrays["node_first_edge_ids"],
            new_destinations,
            b"\1" * first_kept_node_id + bytes(node_count - first_kept_node_id),
        )
        # The AND of two long integers is the AND of each pair of bytes, in one pass in C
        joined_arrays["edge_has_reversed_shape"] = (
            int.from_bytes(joined_arrays["edge_has_reversed_shape"])
            & int.from_bytes(is_between_loaded_nodes)
        ).to_bytes(len(new_destinations))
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


def list_ids_in_the_whole_network(
    index: dict,
    zone_ids: Sequence[int],
    reduced_graphs: Sequence[dict[str, array]],
) -> array:
    """Return the id that each node of the new network has in the whole network, by its new
    id. Example of the module docstring: [0, 1, 2, 3, 8, 9, 10, 11, 12, 4, 7].

    The arguments are those of `join_zones`."""
    first_node_ids = list_first_node_ids(index["zones"])
    ids = array("i")
    for node_ids in chain(
        (range(*first_node_ids[z : z + 2]) for z in zone_ids),
        (graph["kept_node_ids"] for graph in reduced_graphs),
    ):
        ids.extend(node_ids)
    return ids


def _add_reduced_graphs(joined_arrays, reduced_graphs, node_count, edge_count):
    """Put the arrays of the reduced graphs after those of the loaded zones. A reduced graph
    has no points and no external ids, for example. The function then adds zeros, until the
    array has a value for each of the nodes, or of the edges, of the new network.
    """
    entity_counts = {"node": node_count, "edge": edge_count}
    for name, values in joined_arrays.items():
        array_format = network_file.get_array_format(name)
        if name in reduced_graphs[0]:
            # One call with all the bytes is faster than one call for each graph
            values.frombytes(b"".join(graph[name] for graph in reduced_graphs))
        elif array_format.entity in entity_counts:
            value_count = (
                array_format.value_count * entity_counts[array_format.entity]
            )
            values.frombytes(
                bytes(values.itemsize * (value_count - len(values)))
            )
