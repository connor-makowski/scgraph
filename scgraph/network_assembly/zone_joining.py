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

THE NETWORK OF A ROUTE

A route may cross an absent zone (`scgraph.geographs.geograph_by_zones`). The caller then
gives reduced graphs that stand for all the absent zones, and `join_zones` drops no edge.
The nodes of the reduced graphs come after the nodes of the present zones. They have a node
mode of their own, `reduced`. Their stored point is (0, 0), so `GeoGraphByZones` always names
the node modes that a query point snaps to, without `reduced`. The contracted
edges between the nodes of a node mode have a class of their own, such as
`contracted_road`. The row of this class in `class_table` also gives the classes that the
edges stand for, so that a metric gives them their lowest weight per km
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

_ABSENT = -1  # the new id of a node of an absent zone


def join_zones(
    index: dict,
    zone_ids: Sequence[int],
    arrays_of_zones: Iterable[dict[str, array]],
    reduced_graphs: Sequence[dict[str, array]] | None = None,
) -> tuple[dict[str, array | memoryview], dict]:
    """Return the network arrays and the header of a network that holds some zones.
    The module docstring gives the steps.

    Args:
        index: The index of the zones file.
        zone_ids: The ids of the zones to join, in increasing order.
        arrays_of_zones: For each zone of `zone_ids`, its arrays by name, as
            `network_zones.read_block` returns them. The function reads one zone at a
            time, so an iterator keeps one zone in memory.
        reduced_graphs: The reduced graphs that stand for all the absent zones, or None to
            drop the edges to the absent zones. With reduced graphs, `zone_ids` has at
            least one zone.

    Returns:
        `(arrays, metadata)`, as `network_selection.select_part` takes them.
    """
    zones = index["zones"]
    first_node_ids = list_first_node_ids(zones)
    # What to add to the id of a node of each zone, or None for an absent zone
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
        # A route reads few zones, and its reduced graphs have millions of edges. So the
        # new id of each node is in a dict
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
            shift = shift_of_each_zone[
                bisect_right(first_node_ids, node_id) - 1
            ]
            return _ABSENT if shift is None else node_id + shift

    joined = {"edge_destination_node_ids": array("i")}
    new_destinations = joined["edge_destination_node_ids"]
    for arrays in chain(
        arrays_of_zones,
        # `joined` holds every array when the first reduced graph is read
        (_add_missing_arrays(graph, joined) for graph in reduced_graphs or ()),
    ):
        # 2. Move the ids of the zone after those of the zones before it
        arrays["node_first_edge_ids"] = _move_ids(
            arrays["node_first_edge_ids"], len(new_destinations)
        )
        if "shape_points" in arrays:
            arrays["edge_first_shape_point_ids"] = _move_ids(
                arrays["edge_first_shape_point_ids"],
                len(joined.get("shape_points", ())) // 2,
            )
        destinations = array(
            "i", map(find_new_id, arrays["edge_destination_node_ids"])
        )
        arrays["edge_destination_node_ids"] = destinations
        if reduced_graphs and 1 in arrays.get("edge_has_reversed_shape", ()):
            # Such an edge reads the shape of the edge in the other direction, which a
            # reduced graph does not have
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
            joined.setdefault(name, array(values.typecode)).extend(values)
    joined["node_first_edge_ids"].append(len(new_destinations))
    if "shape_points" in joined:
        joined["edge_first_shape_point_ids"].append(
            len(joined["shape_points"]) // 2
        )
    # 3. Drop the edges to an absent zone
    if _ABSENT in new_destinations:
        is_edge_kept = bytes(map(ne, new_destinations, repeat(_ABSENT)))
        # The selection reads the destination of a dropped edge too: give it a node
        joined["edge_destination_node_ids"] = array(
            "i", map(max, new_destinations, repeat(0))
        )
        joined = select_nodes_and_edges(
            joined, b"\1" * node_count, is_edge_kept
        )
    return joined, metadata


def _add_missing_arrays(reduced_graph, joined):
    """The arrays of `joined` for a reduced graph. An array that the reduced graph does
    not have holds zeros."""
    entity_counts = {
        "node": len(reduced_graph["kept_node_ids"]),
        "edge": len(reduced_graph["metric_length"]),
        "shape_point": 0,
    }
    arrays = {}
    for name, values in joined.items():
        array_format = network_file.get_array_format(name)
        value_count = (
            array_format.value_count * entity_counts[array_format.entity]
        )
        arrays[name] = array(
            values.typecode,
            reduced_graph.get(name) or bytes(values.itemsize * value_count),
        )
    return arrays


def _move_ids(ids, new_first_id):
    """The ids, in increasing order, moved so that the first one becomes `new_first_id`."""
    if ids and ids[0] == ids[-1]:
        # The ids of the shape points of a reduced graph, which has none
        return array("i", [new_first_id]) * len(ids)
    shift = new_first_id - ids[0] if ids else 0
    return array("i", map(add, ids, repeat(shift)))
