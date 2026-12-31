"""Join some zones of a network into the arrays of one network.

WHAT IT ANSWERS

A load of one area downloads the zones that can hold a node of the area
(`scgraph.network_model.network_zones` defines a zone and a block). `join_zones` returns
the arrays and the header of a network that holds the nodes of these zones only.
`network_selection.select_part` then takes the area from it, as from a whole network.

HOW A RUN GOES

A present zone is a zone that the caller gives. An absent zone is any other zone.

1. Put the arrays of the present zones one after the other, in the order of the network.
2. Give new ids. In a block, `node_first_edge_ids`, `edge_first_shape_point_ids` and
   `edge_destination_node_ids` hold ids of the whole network. The nodes of a present
   zone stay consecutive, so all of them move by one number, and so do its edges and
   its shape points.
3. Drop the edges to an absent zone: their destination has no new id.

Example: the zones hold the nodes 0 to 99, 100 to 199 and 200 to 299. The zones 0 and 2
are present. The nodes 200 to 299 become 100 to 199: they move by -100. An edge of zone 0
to the node 250 now goes to the node 150. An edge to the node 120 is dropped.

WHY THE AREA IS THE SAME

Every node inside the bbox is in a present zone, and so is every node of a node mode
that the bbox does not cut. So an absent zone holds only nodes that `select_part`
drops, with their edges. The nodes keep their order, and so do the edges of each node.
The part therefore has the same arrays as a part of the whole network.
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
    """Return the network arrays and the header of a network that holds some zones.
    The module docstring gives the steps.

    Args:
        index: The index of the zones file.
        zone_ids: The ids of the zones to join, in increasing order.
        arrays_of_zones: For each zone of `zone_ids`, its arrays by name, as
            `network_zones.read_block` returns them. The function reads one zone at a
            time, so an iterator keeps one zone in memory.

    Returns:
        `(arrays, metadata)`, as `network_selection.select_part` takes them.
    """
    zones = index["zones"]
    first_node_ids = list(
        accumulate((zone["node_count"] for zone in zones), initial=0)
    )
    # What to add to the id of a node of each zone, or None for an absent zone
    shift_of_each_zone = [None] * len(zones)
    node_count, node_count_of_each_mode = 0, Counter()
    for zone_id in zone_ids:
        zone = zones[zone_id]
        shift_of_each_zone[zone_id] = node_count - first_node_ids[zone_id]
        node_count += zone["node_count"]
        node_count_of_each_mode[zone["node_mode_id"]] += zone["node_count"]
    metadata = dict(index["metadata"])
    if "node_modes" in metadata:
        metadata["node_modes"] = [
            {**row, "node_count": node_count_of_each_mode[node_mode_id]}
            for node_mode_id, row in enumerate(metadata["node_modes"])
        ]
    joined = {}
    is_edge_kept = bytearray()
    for arrays in arrays_of_zones:
        # 2. Move the ids of the zone after those of the zones before it
        arrays["node_first_edge_ids"] = _move_ids(
            arrays["node_first_edge_ids"], len(is_edge_kept)
        )
        if "shape_points" in arrays:
            arrays["edge_first_shape_point_ids"] = _move_ids(
                arrays["edge_first_shape_point_ids"],
                len(joined.get("shape_points", ())) // 2,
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
            joined.setdefault(name, array(values.typecode)).extend(values)
    joined["node_first_edge_ids"].append(len(is_edge_kept))
    if "shape_points" in joined:
        joined["edge_first_shape_point_ids"].append(
            len(joined["shape_points"]) // 2
        )
    # 3. Drop the edges to an absent zone
    if 0 in is_edge_kept:
        joined = select_nodes_and_edges(
            joined, b"\1" * node_count, is_edge_kept
        )
    return joined, metadata


def _move_ids(ids, new_first_id):
    """The ids, moved so that the first one becomes `new_first_id`."""
    shift = new_first_id - ids[0] if ids else 0
    return array("i", map(add, ids, repeat(shift)))
