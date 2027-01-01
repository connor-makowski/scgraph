"""Join some zones of a network into the arrays of one network.

WHAT IT ANSWERS

The file of a large network is cut into small pieces, the "zones"
(`scgraph.network_model.network_zones`). A user loads the roads around one city, and scgraph
downloads only the zones that this area needs: the "loaded zones". `join_zones` makes one
network from them, as if the rest of the world did not exist. `network_selection.select_part`
then cuts this network at the sides of the area, as it cuts a whole network.

HOW A RUN GOES

1. Put the arrays of the loaded zones one after the other, in the order of the network.
2. Give new ids. The arrays of a zone hold ids of the whole network. But in the new network,
   the first loaded zone starts at the node 0, and so on. The nodes of a zone stay side by
   side, so the same number is added to all their ids. The ids of its edges and of its shape
   points move in the same way.
3. Drop the edges to a zone that is not loaded: their destination is not in the new network.

Example: the network has 12 road nodes in three zones, and a port in a fourth zone. Each line
is two edges, one in each direction.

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
The order of the other nodes does not change, and the edges of each node keep their order. So
the result has exactly the same arrays as a selection in the whole network.
"""

from array import array
from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable, Sequence
from itertools import accumulate, repeat
from operator import add

from scgraph.network_assembly.network_selection import select_nodes_and_edges


def join_zones(
    index: dict,
    zone_ids: Sequence[int],
    arrays_of_zones: Iterable[dict[str, array]],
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

    Returns:
        `(arrays, metadata)`, as `network_selection.select_part` takes them.
    """
    zones = index["zones"]
    first_node_ids = list(
        accumulate((zone["node_count"] for zone in zones), initial=0)
    )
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
    joined_arrays = {}
    is_edge_kept = bytearray()
    for arrays in arrays_of_zones:
        # 2. The new ids of the edges and of the shape points. The zones before this one have
        # already `len(is_edge_kept)` edges, so the edges of this zone start there
        arrays["node_first_edge_ids"] = _move_ids(
            arrays["node_first_edge_ids"], len(is_edge_kept)
        )
        if "shape_points" in arrays:
            arrays["edge_first_shape_point_ids"] = _move_ids(
                arrays["edge_first_shape_point_ids"],
                len(joined_arrays.get("shape_points", ())) // 2,
            )
        destinations = array("i")
        for node_id in arrays["edge_destination_node_ids"]:
            shift = shift_of_each_zone[
                bisect_right(first_node_ids, node_id) - 1
            ]
            is_edge_kept.append(shift is not None)
            destinations.append(node_id + shift if shift is not None else 0)
        arrays["edge_destination_node_ids"] = destinations
        # 1. The arrays, one zone after the other
        for name, values in arrays.items():
            joined_arrays.setdefault(name, array(values.typecode)).extend(
                values
            )
    joined_arrays["node_first_edge_ids"].append(len(is_edge_kept))
    if "shape_points" in joined_arrays:
        joined_arrays["edge_first_shape_point_ids"].append(
            len(joined_arrays["shape_points"]) // 2
        )
    # 3. Drop the edges to a zone that is not loaded
    if 0 in is_edge_kept:
        joined_arrays = select_nodes_and_edges(
            joined_arrays, b"\1" * node_count, is_edge_kept
        )
    return joined_arrays, metadata


def _move_ids(ids, new_first_id):
    """Add the same number to all the ids, so that the first one becomes `new_first_id`.
    Example: [7, 10, 12, 14] with the new first id 0 becomes [0, 3, 5, 7]."""
    shift = new_first_id - ids[0] if ids else 0
    return array("i", map(add, ids, repeat(shift)))
