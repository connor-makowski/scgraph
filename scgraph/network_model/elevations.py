"""The rules of the elevations of a network, and the form in which a network file
stores them.

This module is internal. `scgraph.sources.elevation_tiles` reads the elevation of the
ground in tiles, and applies these rules to the nodes and the edges of a network.
`scgraph.network_assembly.network_joining` applies the rule of a connector.

THE RULES OF A NETWORK

The "elevation" of a node is its height above sea level, in metres. The "elevation
gain" of an edge is the sum of the rises along its line, and its "elevation loss" the
sum of the falls. Its "steepest grade" is its steepest rise over run, in percent.

| Case | Rule | Name in this module |
|---|---|---|
| A node of the node mode `sea` | It is at 0 m, because the tiles give the sea floor under a ship | `NODE_MODES_AT_SEA_LEVEL` |
| A port | It takes the elevation of the closest road node, or else the closest rail node, that it joins. A port that joins none is at 0 m | `find_land_nodes_of_ports` |
| An edge of the edge mode `sea` or `air`, or of the class `ferry` | It climbs nothing | `find_class_ids_without_elevation` |
| A bridge, a tunnel, a connector or a shuttle train | It climbs in a straight line from its origin to its destination | `compute_elevation_changes_between_ends` |
| A node inside a bridge or a tunnel | It lies on the line between the two nearest ends of the bridge or the tunnel | `find_nearest_ends`, `place_inside_nodes` |
| Another edge | It reads the ground along its line | `scgraph.sources.elevation_tiles` |

A "connector" is a straight line between a hub and a road or a railway, of the class
`road_connector` or `rail_connector`. The ground under a bridge, above a tunnel or
under a connector means nothing for a vehicle on it.

Example: a connector of 500 m goes from an airport at 12 m to a road node at 20 m. It
climbs 8 m and descends 0 m. Its steepest grade is 100 x 8 / 500 = 1.6 %.

HOW A NETWORK FILE STORES THE ELEVATIONS

A network file stores the elevation gain and the elevation loss of each edge as an
unsigned 16-bit integer, in decimetres. One decimetre is 0.1 m, so an edge may climb
6,553.5 m at most. `encode_decimetres` converts metres to this form. The file stores
the steepest grade of each edge as an unsigned 16-bit integer, in permille. One
permille is 0.1 %. `encode_permille` converts percents to this form.

Example: a gain of 24.8 m is stored as 248, and a steepest grade of 12.3 % as 123.
"""

import heapq
import math
from array import array
from collections.abc import Callable, Iterable, Sequence

from scgraph.network_model.array_views import NodePoints

# The largest value of a network file, in decimetres: a uint16
_MAX_DECIMETRES = 65535
# The largest value of a uint16 array of decimetres, in metres: 6,553.5
MAX_METRES = _MAX_DECIMETRES / 10
# The largest steepest grade of a network file, in permille: a uint16
_MAX_PERMILLE = 65535
# The elevation that a node without an elevation stores: the lowest int16
VOID = -32768
# The name of the source record of the elevation tiles in the sources of a network
ELEVATION_SOURCE_NAME = "elevation"


def remove_credit_of_elevation_tiles(metadata: dict) -> dict:
    """Return the metadata of a network without the record of the elevation tiles
    in its sources. An edit that removes the elevations and a join that drops them
    call it. The function does not change `metadata`."""
    if "sources" not in metadata:
        return metadata
    return {
        **metadata,
        "sources": [
            source
            for source in metadata["sources"]
            if source.get("name") != ELEVATION_SOURCE_NAME
        ],
    }


# The node modes whose nodes are at 0 m: under a ship, the elevation tiles give the
# sea floor
NODE_MODES_AT_SEA_LEVEL = frozenset({"sea"})
# The point of a port is rounded to the minute in its table, so its ground may be a
# hill above the quay or the bed of a lake. A port reads instead the elevation of the
# closest node that its connectors join, of the first of these node modes that it
# reaches; a port that reaches none is at 0 m.
NODE_MODES_THAT_PORTS_READ = ("road", "rail")
# The classes whose edges climb nothing, as the edge modes `sea` and `air`: a
# vehicle ferry floats above the sea floor that the elevation tiles give
CLASSES_WITHOUT_ELEVATION = frozenset({"ferry"})
# The classes whose edges take the elevations of their two ends only. A connector is
# a straight line that a pipeline draws between a hub and a road or a railway. A
# shuttle train carries cars through a long tunnel, such as the Lotschberg or the
# Channel Tunnel, and its way is often not mapped as a tunnel.
CLASSES_READ_AT_TWO_ENDS = frozenset(
    {"road_connector", "rail_connector", "shuttle_train"}
)


def find_class_ids_without_elevation(class_rows: list[dict]) -> set[int]:
    """Return the ids of the classes whose edges get 0 gain and 0 loss: a class of
    the edge mode `sea` or `air`, and each class of `CLASSES_WITHOUT_ELEVATION`.

    Args:
        class_rows: The classes, as rows `{"name": ..., "edge_mode": ...}`. The id
            of a class is the position of its row.
    """
    return {
        class_id
        for class_id, row in enumerate(class_rows)
        if row["edge_mode"] in ("sea", "air")
        or row["name"] in CLASSES_WITHOUT_ELEVATION
    }


def find_class_ids_read_at_two_ends(class_rows: list[dict]) -> set[int]:
    """Return the ids of the classes of `CLASSES_READ_AT_TWO_ENDS`: their edges take
    the elevations of their two ends only."""
    names = CLASSES_READ_AT_TWO_ENDS
    return {i for i, row in enumerate(class_rows) if row["name"] in names}


def classify_edges_for_elevations(
    arrays: dict[str, array | memoryview], class_table: list[dict] | None
) -> tuple[bytes, bytes, bytes]:
    """Return three flags by edge id. The first marks an edge on the ground,
    which reads the tiles along its line. The second marks a bridge, a tunnel,
    a connector or a shuttle train. They do not follow the ground, so their gain
    and loss come from the elevations of their two end nodes. The third marks a bridge or a tunnel.
    A ferry, a sea lane or a flight has no flag."""
    edge_count = len(arrays["edge_destination_node_ids"])
    # Without classes, the sets below are empty, so no edge is skipped
    edge_class_ids = arrays.get("edge_class_ids") or bytes(edge_count)
    skipped_ids = find_class_ids_without_elevation(class_table or [])
    two_end_ids = find_class_ids_read_at_two_ends(class_table or [])
    flags = arrays.get("edge_is_bridge_or_tunnel") or bytes(edge_count)
    is_bridge_or_tunnel = bytes(
        flag and class_id not in skipped_ids
        for flag, class_id in zip(flags, edge_class_ids)
    )
    is_read_at_two_ends = bytes(
        flag or class_id in two_end_ids
        for flag, class_id in zip(is_bridge_or_tunnel, edge_class_ids)
    )
    is_on_ground = bytes(
        not (flag or class_id in skipped_ids)
        for flag, class_id in zip(is_read_at_two_ends, edge_class_ids)
    )
    return is_on_ground, is_read_at_two_ends, is_bridge_or_tunnel


def make_point_reader_for_node_elevations(
    arrays: dict[str, array | memoryview],
    node_mode_table: list[dict],
    nodes: NodePoints,
) -> Callable[[int], Sequence[float] | None]:
    """Return the function that gives the point where the elevation of a node
    is read, or None for a node at 0 m (`NODE_MODES_AT_SEA_LEVEL`)."""
    node_mode_ids = arrays.get("node_mode_ids") or bytes(len(nodes))
    sea_mode_ids = _find_node_mode_ids(node_mode_table, NODE_MODES_AT_SEA_LEVEL)
    land_node_of_port = find_land_nodes_of_ports(arrays, node_mode_table)

    def get_node_point(node_id):
        if node_id in land_node_of_port:
            node_id = land_node_of_port[node_id]
        if node_id is None or node_mode_ids[node_id] in sea_mode_ids:
            return None
        return nodes[node_id]

    return get_node_point


def find_land_nodes_of_ports(
    arrays: dict[str, array | memoryview], node_mode_table: list[dict]
) -> dict[int, int | None]:
    """Return the closest node that each port joins by an edge, of the first node mode
    of `NODE_MODES_THAT_PORTS_READ` that it reaches, or None.

    Example: a port has a connector of 0.1 km to a motorway node for the cars, and one
    of 15 km to a road node on a hill for the bikes. It takes the elevation of the
    motorway node."""
    node_first_edge_ids = arrays["node_first_edge_ids"]
    edge_destination_node_ids = arrays["edge_destination_node_ids"]
    node_mode_ids = arrays.get("node_mode_ids") or bytes(
        len(node_first_edge_ids) - 1
    )
    ranks = {}
    for rank, name in enumerate(NODE_MODES_THAT_PORTS_READ):
        ranks.update(
            dict.fromkeys(_find_node_mode_ids(node_mode_table, {name}), rank)
        )
    port_mode_ids = _find_node_mode_ids(node_mode_table, {"port"})
    land_node_of_port = {}
    for port_id in range(len(node_mode_ids)):
        if node_mode_ids[port_id] not in port_mode_ids:
            continue
        edges_to_land = [
            (
                ranks[node_mode_ids[node_id]],
                arrays["metric_length"][edge_id],
                node_id,
            )
            for edge_id in range(
                node_first_edge_ids[port_id],
                node_first_edge_ids[port_id + 1],
            )
            if node_mode_ids[node_id := edge_destination_node_ids[edge_id]]
            in ranks
        ]
        land_node_of_port[port_id] = (
            min(edges_to_land)[-1] if edges_to_land else None
        )
    return land_node_of_port


def _find_node_mode_ids(
    node_mode_table: list[dict], names: Iterable[str]
) -> set[int]:
    """Return the ids of the node modes of these names."""
    return {i for i, row in enumerate(node_mode_table) if row["name"] in names}


def find_nearest_ends(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    lengths: array | memoryview,
    nodes: Sequence[Sequence[float]],
    is_bridge_or_tunnel: bytes,
    is_on_ground: bytes,
) -> dict[int, list[tuple[int, float]]]:
    """Return the two nearest ends of each node inside a bridge or a tunnel.

    WHAT IT ANSWERS

    A bridge or a tunnel takes its elevations from its two ends, because the
    ground under a bridge or above a tunnel means nothing. A long bridge or
    tunnel is often mapped as several ways, for example one way in each
    country. The node where two of these ways meet is inside the bridge or the
    tunnel, and the ground at this node means nothing either. This function
    finds the two nearest ends of each such node, along the edges of the
    bridge or the tunnel. `place_inside_nodes` then places the node on the
    line between these two ends.

    An edge on the ground is an edge that reads the tiles along its line. An
    end is a node with an edge on a bridge or in a tunnel and an edge on the
    ground. A node inside a bridge or a tunnel has an edge on a bridge or in a
    tunnel, and no edge on the ground. A turn restriction adds copies of a
    junction node at its point (`scgraph.network_model.turn_restrictions`), and a copy may
    lose its edges on the ground. So a node at the point of an end is an end
    too.

    Example: the Cristo Redentor road tunnel, 3.1 km long, joins Chile and
    Argentina. OpenStreetMap maps it as two ways, which meet at the border.
    The tiles give 3,190 m at the Chilean end, about 3,900 m on the ridge above
    the border, and 3,217 m at the Argentine end. The node at the border is
    inside the tunnel. Its two nearest ends are the Argentine end, 1.541 km
    away, and the Chilean end, 1.554 km away.

    HOW THE DATA IS STORED

    A dict gives each node with an edge on a bridge or in a tunnel the list of
    its neighbours along these edges, as pairs (id of the node, km of the
    edge). The list holds the edges in both directions, so that the search can
    also go against a one-way bridge or tunnel. A set holds the ends. A label
    of the search is a tuple (km, id of a node, id of an end) in a heap. A node
    keeps its labels in a list of at most two pairs (id of an end, km). In all,
    the function holds about 650 bytes for each edge on a bridge or in a
    tunnel.

    HOW A RUN GOES

    1. One pass over the edges lists the neighbours of each node along the
       bridges and the tunnels, and finds the ends.
    2. A search starts from every end at once. It follows the edges on a bridge
       or in a tunnel in both directions, by length, as Dijkstra's algorithm
       does. A node keeps the first two labels that reach it from two
       different ends. The search never goes through an end, so it stays
       inside each bridge or tunnel.

    Example: the heap starts with (0, Chilean end, Chilean end) and (0,
    Argentine end, Argentine end). The node at the border keeps (Argentine
    end, 1.541) and then (Chilean end, 1.554).

    WHY THE RESULT IS RIGHT

    The search takes the labels in the order of their lengths. So the two
    labels that a node keeps hold its two nearest ends, with their shortest
    lengths along the bridge or the tunnel. The cases:

    | Node inside a bridge or a tunnel | Labels |
    |---|---|
    | In a chain of ways between two ends | These two ends |
    | At a junction of three tunnels | The two nearest of their three ends |
    | In a bridge with one end | This end |
    | In a bridge without an end, whose roads are not in the geograph | None |

    Args:
        node_first_edge_ids, edge_destination_node_ids, lengths: The arrays of
            the edges, with the lengths in km.
        nodes: The point of each node.
        is_bridge_or_tunnel: 1 for each edge on a bridge or in a tunnel, by edge
            id.
        is_on_ground: 1 for each edge on the ground, by edge id.

    Returns:
        For each node inside a bridge or a tunnel that an end reaches, a list of
        one or two pairs: the id of an end, and the km from this end.
    """
    node_count = len(node_first_edge_ids) - 1
    neighbours = {}  # node id -> [(node id, km)], along bridges and tunnels
    has_ground_edge = bytearray(node_count)
    for origin_id in range(node_count):
        for edge_id in range(
            node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
        ):
            destination_id = edge_destination_node_ids[edge_id]
            if is_bridge_or_tunnel[edge_id]:
                km = lengths[edge_id]
                neighbours.setdefault(origin_id, []).append(
                    (destination_id, km)
                )
                neighbours.setdefault(destination_id, []).append(
                    (origin_id, km)
                )
            elif is_on_ground[edge_id]:
                has_ground_edge[origin_id] = has_ground_edge[destination_id] = 1
    end_points = {tuple(nodes[i]) for i in neighbours if has_ground_edge[i]}
    ends = {i for i in neighbours if tuple(nodes[i]) in end_points}
    labels = {}  # node id -> [(id of an end, km)]
    queue = [(0.0, end_id, end_id) for end_id in ends]
    heapq.heapify(queue)
    while queue:
        km, node_id, end_id = heapq.heappop(queue)
        node_labels = labels.setdefault(node_id, [])
        if len(node_labels) == 2 or end_id in (e for e, _ in node_labels):
            continue
        node_labels.append((end_id, km))
        for neighbour_id, edge_km in neighbours[node_id]:
            if neighbour_id not in ends:
                heapq.heappush(queue, (km + edge_km, neighbour_id, end_id))
    return {
        node_id: node_labels
        for node_id, node_labels in labels.items()
        if node_id not in ends
    }


def place_inside_nodes(
    node_elevations: array,
    nearest_ends: dict[int, list[tuple[int, float]]],
    node_ids: Iterable[int],
) -> None:
    # Place each node inside a bridge or a tunnel on the line between its two
    # nearest ends, in proportion to the length from each end, so that the
    # bridge or the tunnel keeps one grade between them. Example: 3,217 m at
    # 1.541 km and 3,190 m at 1.554 km give 3,203.6 m. An end on a void is left
    # out. A node with one known end takes its elevation, and a node with none
    # keeps the elevation of the ground.
    for node_id in node_ids:
        known = [
            (node_elevations[end_id], km)
            for end_id, km in nearest_ends.get(node_id, ())
            if not math.isnan(node_elevations[end_id])
        ]
        if len(known) == 2:
            (first, first_km), (second, second_km) = known
            total_km = first_km + second_km
            share = first_km / total_km if total_km else 0.5
            node_elevations[node_id] = first + share * (second - first)
        elif known:
            node_elevations[node_id] = known[0][0]


def compute_elevation_changes_between_ends(
    origin_elevation_m: float, destination_elevation_m: float, run_m: float
) -> tuple[float, float, float]:
    """Return the elevation gain and the elevation loss of an edge that climbs in a
    straight line from its origin to its destination, and its steepest grade.

    A bridge, a tunnel and a connector follow this rule (module docstring).

    Args:
        origin_elevation_m: The elevation of the origin node, or NaN for a node
            without an elevation.
        destination_elevation_m: The elevation of the destination node, or NaN.
        run_m: The length of the line of the edge, in metres.

    Returns:
        The gain and the loss in metres, and the steepest grade in percent. An end
        without an elevation gives 0, 0 and 0.
    """
    if math.isnan(origin_elevation_m) or math.isnan(destination_elevation_m):
        return 0.0, 0.0, 0.0
    gain = max(0.0, destination_elevation_m - origin_elevation_m)
    loss = max(0.0, origin_elevation_m - destination_elevation_m)
    return gain, loss, 100 * gain / run_m if run_m else 0.0


def encode_decimetres(metres: Iterable[float]) -> array:
    """Return the values in decimetres, as the uint16 array of a network file.

    Raises:
        ValueError: A value is above 6,553.5 m. It is never cut.
    """
    decimetres = array("H")
    for value in metres:
        if round(10 * value) > _MAX_DECIMETRES:
            raise ValueError(
                f"An edge climbs or descends {value:.1f} m: a network file "
                "stores 6,553.5 m at most"
            )
        decimetres.append(round(10 * value))
    return decimetres


def encode_permille(percents: Iterable[float]) -> array:
    """Return the grades in permille, as the uint16 array of a network file. A grade
    above 6,553.5 % is stored as 6,553.5 %."""
    return array(
        "H", (min(_MAX_PERMILLE, round(10 * value)) for value in percents)
    )
