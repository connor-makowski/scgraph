"""Join hubs to the road, rail and sea networks.

A hub is a place where goods change from one kind of transport to another: a port, an
airport or a rail terminal. Each hub becomes one node. It joins each network that it
serves by connectors. A connector is an edge in each direction:

- road or rail: a straight line to a node of that network, by the rule of
  `scgraph.network_assembly.network_joining` (`LandConnectorSearch`): at most
  `MAX_KM_OF_LAND_CONNECTOR` away, the closest node of the largest component of each
  travel profile, and `CIRCUITY` times the line. So a port next to a motorway gets a
  second connector, for the bikes. This step adds a check: the line crosses less than
  WATER_KM of water (ROADSTEAD_WATER_KM for an open roadstead).
- sea: the shortest path over water to a sea node, at most MAX_KM_OF_SEA_CONNECTOR
  long, on the cells of a `LandMask`. The edge weighs the length of that path, plus
  the short line from its last cell to the sea node.

A hub serves the networks of `NODE_MODES_JOINED_BY_HUB` (`network_joining`): road for
a port and an airport, road and rail for a rail terminal. A port also serves the sea,
and rail when its table says so. The flights of an airport count as a second network:
two airports with regular flights between them are joined by an edge in each
direction, with the great-circle length.

A hub that reaches fewer than two networks stays out: a port without a road would join
the sea to nothing. Two networks never share a node, so a route goes from one network
to another only through a hub.

When the networks have the class of each edge (`edge_class_ids`), the joined network has
it too. A connector then has the class of the network that it reaches, for example
`road_connector`, and a flight has the class `flight`.

Example: the port of Arhus (World Port Index 30260, served by rail) lies 0.76 km from a
rail node and 4.08 km from a road node, and the water path to the closest sea node is
0.99 km long. Its node gets three connectors, each in both directions: 0.91 km to the
railway (1.2 times 0.76), 4.90 km to the road (1.2 times 4.08) and 0.99 km to the sea.

`join_networks_at_hubs` takes a list of `Hub`.
`scgraph.pipelines.steps.step1_hub_tables` reads such a list from the hub tables.
"""

import math
from array import array
from bisect import bisect_left
from collections.abc import Iterable, Sequence
from itertools import repeat
from typing import TYPE_CHECKING, NamedTuple

from scgraph.geometry.coordinates import decode_coordinate, encode_coordinates
from scgraph.network_assembly.network_joining import (
    CIRCUITY,
    MAX_KM_OF_LAND_CONNECTOR,
    LandConnectorSearch,
    append_edges_with_connectors,
    list_edges_of_connector,
)
from scgraph.geometry.distances import haversine
from scgraph.network_model import network_file
from scgraph.network_model.travel_profile_access import (
    OPEN_TO_EVERY_TRAVEL_PROFILE,
)
from scgraph.network_model.turn_restrictions import find_nodes_of_junction
from scgraph.network_assembly.assembly import FIRST_BORDER_NODE_ID

if TYPE_CHECKING:
    from scgraph.pipelines.steps.step2_land_mask import LandMask

# The longest water path of a sea connector, in km
MAX_KM_OF_SEA_CONNECTOR = 2500
# The most water that the line of a land connector may cross, in km. An open
# roadstead has no shelter and its ships anchor off the coast, so its limit is higher.
WATER_KM, ROADSTEAD_WATER_KM = 3, 10


class Hub(NamedTuple):
    """A hub. `node_mode` is `port`, `airport` or `rail_terminal`. `id` is its id in its
    source. `point` is `[latitude, longitude]`. `joined_node_modes` lists the networks
    that it serves. `open_roadstead` is true for a port without shelter, where ships anchor off
    the coast. The road connector of such a port may cross up to ROADSTEAD_WATER_KM of
    water.
    """

    node_mode: str
    id: int
    point: list[float]
    joined_node_modes: tuple[str, ...]
    open_roadstead: bool = False


class _Network:
    """One network, such as the road network, from the network file's arrays
    (`assembly.build_graph_from_pieces`'s layout): its node points in 1e-7 degree, its
    node ids and its edges, each with its class.
    """

    def __init__(self, network: dict):
        points = memoryview(network["node_points"])
        self.latitudes, self.longitudes = points[0::2], points[1::2]
        self.ids = array("q", network["external_node_ids"])
        self.node_first_edge_ids, self.edge_destination_node_ids = (
            network["node_first_edge_ids"],
            network["edge_destination_node_ids"],
        )
        self.network = network

    def __len__(self):
        return len(self.ids)

    def release(self) -> None:
        """Free the arrays of the network, and keep only its node ids. The function
        empties the dict of arrays that the caller gave.
        """
        self.latitudes = self.longitudes = self.node_first_edge_ids = (
            self.edge_destination_node_ids
        ) = None
        self.network.clear()
        self.network = None

    def point(self, u: int) -> list[float]:
        return [
            decode_coordinate(self.latitudes[u]),
            decode_coordinate(self.longitudes[u]),
        ]


def join_networks_at_hubs(
    layers: dict[str, dict],
    hubs: Iterable[Hub],
    land_mask: "LandMask",
    node_modes: Sequence[str],
    class_table: Sequence[dict],
    travel_profile_count: int,
    flights: Iterable[tuple[int, int]] = (),
    network_count_of_each_hub_elsewhere: Sequence[int] | None = None,
) -> tuple[dict, dict[str, int]]:
    """Join several networks at their hubs.

    A hub becomes a node when it reaches at least two networks. A flight is kept when
    both its airports have a connector.

    The joined network holds the nodes of each layer, in the order of `layers`, then
    the hubs. The first layer keeps its node ids. Each node keeps its edges, and its connectors and flights come after
    them. The connectors and the flights go to hubs, so the edges of a node stay
    sorted by destination id. Example: road node 7 of the first layer has edges to
    the road nodes 3 and 9. A port that becomes node 50,000 joins node 7. Node 7 then
    has edges to the nodes 3, 9 and 50,000.

    Args:
        layers: Each network, by its node mode, as the network file's arrays, with
            `edge_class_ids`. The arrays are emptied.
        hubs: The hubs to join.
        land_mask: Land and water around the hubs. Its raster is released.
        node_modes: The names of the node modes: every layer and every kind
            of hub.
        class_table: The class table of the network that the build writes. It has
            a row for `flight`, and a row `<node mode>_connector` for each layer,
            such as `road_connector`.
        travel_profile_count: The count of the travel profiles of
            `edge_travel_profile_access`, for the layers that hold this array.
        flights: The two airport ids of each pair with regular flights.
        network_count_of_each_hub_elsewhere: For each hub, the count of the networks that
            it reaches outside `layers`. None when `layers` holds every network. A
            large network is built region by region, then merged
            (`scgraph.pipelines.region_files`). No call then sees all the networks of a
            hub. Example: a port joins a road and the sea lanes. The build of the region
            sees the road only, and the merge sees the sea lanes only. With a count of 1,
            each call knows that the port reaches two networks, and keeps it.

    Returns:
        The joined network as the network file's arrays, and the number of hubs
        joined of each kind. `node_mode_ids` gives the position of the node mode of each
        node in `node_modes`. `external_node_ids` keeps each layer's ids and gives each
        hub its id in its table. `edge_class_ids` gives the id of the class of each edge
        in `class_table`. The joined network also holds each other array of the
        edges of the layers that has a `value_without_data`
        (`network_file.ArrayFormat`), such as `edge_is_bridge_or_tunnel`. A
        connector or a flight gets this value. Only the travel profile access of a
        connector can differ: it names the travel profiles that the connector serves.
    """
    layers = {mode: _Network(network) for mode, network in layers.items()}
    # The class id of a connector, by the network that it reaches, and of a flight
    class_ids = {row["name"]: i for i, row in enumerate(class_table)}
    connector_class_id = {
        mode: class_ids[f"{mode}_connector"] for mode in layers
    }
    flight_class_id = class_ids["flight"]
    first, n = {}, 0  # the index of each layer's first node
    for mode, layer in layers.items():
        first[mode], n = n, n + len(layer)
    points = []  # of the hubs, in degrees, after the layers' nodes
    # The connectors and the flights of each node: destination -> (km, shape, class
    # id, travel profile access). Of two edges between the same two nodes, the first
    # one stays.
    added = {}

    def add(u, v, km, shape, class_id, access=OPEN_TO_EVERY_TRAVEL_PROFILE):
        if u != v:
            added.setdefault(u, {}).setdefault(v, (km, shape, class_id, access))

    # 1. The connectors of each hub, and its node if it reaches two networks
    connect = {
        mode: _build_land_connector(
            layer,
            land_mask,
            MAX_KM_OF_LAND_CONNECTOR[mode],
            travel_profile_count,
        )
        for mode, layer in layers.items()
        if mode != "sea"
    }
    if "sea" in layers:
        connect["sea"] = _build_sea_connector(layers["sea"], land_mask)
    # For each hub: the hub, the count of the networks that it reaches, here and elsewhere, and
    # the connectors that it finds here: network -> [(junction, km, shape, access)]. A junction
    # is the range of the ids of its nodes, in the network of its layer.
    connectors = []
    for hub, count_elsewhere in zip(
        hubs, network_count_of_each_hub_elsewhere or repeat(0)
    ):
        edges = {
            mode: connect[mode](hub)
            for mode in hub.joined_node_modes
            if mode in connect
        }
        edges = {mode: edge for mode, edge in edges.items() if edge}
        connectors.append((hub, count_elsewhere + len(edges), edges))
    # A flight is kept when both its airports have a road connector
    reached = {
        hub.id
        for hub, network_count, _ in connectors
        if hub.node_mode == "airport" and network_count
    }
    flights = [flight for flight in flights if set(flight) <= reached]
    flying = {a for flight in flights for a in flight}
    kinds, ids, airport = [], array("q"), {}
    for hub, network_count, edges in connectors:
        flies = hub.node_mode == "airport" and hub.id in flying
        if (
            network_count + flies < 2
        ):  # the flights count as a network of an airport
            continue
        h = n + len(points)
        points.append(hub.point)
        kinds.append(hub.node_mode)
        ids.append(hub.id)
        if hub.node_mode == "airport":
            airport[hub.id] = h
        for mode, connectors_to_layer in edges.items():
            class_id = connector_class_id[mode]
            for junction, km, shape, access in connectors_to_layer:
                junction_in_join = range(
                    first[mode] + junction.start, first[mode] + junction.stop
                )
                for u, v in list_edges_of_connector(h, junction_in_join):
                    # `shape` goes from the hub to the network
                    shape_of_edge = shape if u == h else shape[::-1]
                    add(u, v, km, shape_of_edge, class_id, access)
    # 2. The flights, airport to airport
    for one, other in flights:
        a, b = airport[one], airport[other]
        km = haversine(points[a - n], points[b - n])
        add(a, b, km, [], flight_class_id)
        add(b, a, km, [], flight_class_id)
    # 3. The joined arrays: the nodes of each layer, then the hubs
    land_mask.bits = None
    del connect
    joined = {
        "node_first_edge_ids": array("i", [0]),
        "edge_destination_node_ids": array("i"),
        "metric_length": array("d"),
        "node_points": array("i"),
        "edge_first_shape_point_ids": array("i", [0]),
        "shape_points": array("i"),
        "external_node_ids": array("q"),
        "node_mode_ids": array("B"),
        # The arrays of the edges of the layers that give a value to an edge
        # without data, such as `edge_class_ids`. The join drops the others.
        **{
            name: array(memoryview(layer.network[name]).format)
            for layer in layers.values()
            for name in network_file.list_arrays_of_entity(
                layer.network, "edge"
            )
            if network_file.get_array_format(name).value_without_data
            is not None
        },
    }
    for mode, layer in layers.items():
        joined["node_points"] += array("i", layer.network["node_points"])
        append_edges_with_connectors(
            joined,
            layer.network,
            first[mode],
            added,
            {},  # the edges of a layer already have the class ids of `class_table`
            lambda joined, origin_id, edges: _append_edges(joined, edges),
        )
        joined["external_node_ids"] += layer.ids
        node_mode_id = node_modes.index(mode)
        joined["node_mode_ids"] += array("B", [node_mode_id] * len(layer))
        layer.release()  # freed before the next layer is copied
    for h in range(n, n + len(points)):
        _append_edges(joined, added.get(h, {}))
    (hub_points,) = encode_coordinates(
        [[x for point in points for x in point]], "int32"
    )
    joined["node_points"] += hub_points
    joined["external_node_ids"] += ids
    joined["node_mode_ids"] += array(
        "B", (node_modes.index(kind) for kind in kinds)
    )
    return joined, {kind: kinds.count(kind) for kind in dict.fromkeys(kinds)}


def _append_edges(joined, edges):
    """Append the edges of `edges` (destination -> (km, shape, class id, travel profile
    access)) to the joined arrays, sorted by destination id, and end their node there.
    A shape is a list of points in degrees.
    """
    # A connector or a flight has no data in the other arrays of the edges
    values_without_data = {
        name: network_file.get_array_format(name).value_without_data
        for name in network_file.list_arrays_of_entity(joined, "edge")
        if name
        not in ("metric_length", "edge_class_ids", "edge_travel_profile_access")
    }
    for v in sorted(edges):
        km, shape, class_id, access = edges[v]
        joined["edge_destination_node_ids"].append(v)
        joined["metric_length"].append(km)
        joined["edge_class_ids"].append(class_id)
        if "edge_travel_profile_access" in joined:
            joined["edge_travel_profile_access"].append(access)
        for name, value in values_without_data.items():
            joined[name].append(value)
        (shape_points,) = encode_coordinates(
            [[x for point in shape for x in point]], "int32"
        )
        joined["shape_points"] += shape_points
        joined["edge_first_shape_point_ids"].append(
            len(joined["shape_points"]) // 2
        )
    joined["node_first_edge_ids"].append(
        len(joined["edge_destination_node_ids"])
    )


def _build_land_connector(
    layer: _Network,
    land_mask: "LandMask",
    max_km: float,
    travel_profile_count: int,
):
    """`connect(hub)` -> [(junction of `layer`, km, shape, travel profile access)], by
    the rule of the module docstring for road and rail."""
    edge_travel_profile_access = layer.network.get("edge_travel_profile_access")
    # `find_nodes_of_junction` reads the node mode of each node, and a layer has no such
    # array: all its nodes have one node mode. So give it a table of one row, and the node
    # mode id 0 for each node. Nodes with the same id in `layer.ids` are one junction.
    node_mode_table = [{"has_turn_restrictions": True}]
    node_mode_ids = bytes(len(layer))
    first_edge_ids = layer.node_first_edge_ids
    ends = layer.edge_destination_node_ids
    # A hub joins the closest node of the largest component. The build of one region does not
    # see the roads of the other regions. Example: two roads of `west` leave by the border, and
    # meet in `east` only. In `west` they look like two components, and the hub could join the
    # wrong one. A "border node" is a node that the build adds where a road crosses the border
    # of a region (`scgraph.sources.osm.region_cut`). The search supposes that the other regions
    # join all the border nodes, so it takes them as one node, the first of them. Their ids are
    # the largest ones and the nodes are sorted by id, so the border nodes are the last nodes
    first_border_node_id = bisect_left(layer.ids, FIRST_BORDER_NODE_ID)
    if first_border_node_id < len(layer):
        first_edge_ids = array("i", first_edge_ids[: first_border_node_id + 1])
        first_edge_ids.append(len(ends))
        ends = array("i", map(min, ends, repeat(first_border_node_id)))
    search = LandConnectorSearch(
        layer.network["node_points"][: 2 * len(first_edge_ids) - 2],
        first_edge_ids,
        ends,
        edge_travel_profile_access,
        0 if edge_travel_profile_access is None else travel_profile_count,
        lambda node_id: find_nodes_of_junction(
            node_mode_table, node_mode_ids, layer.ids, node_id
        ),
    )

    def connect(hub):
        water_km = ROADSTEAD_WATER_KM if hub.open_roadstead else WATER_KM
        found = search.find_junctions(
            hub.point,
            max_km,
            # A hub never joins a border node: one build of everything does not have it
            lambda u, km: u != first_border_node_id
            and _measure_water_km(land_mask, hub.point, layer.point(u), km)
            < water_km,
        )
        return [
            (junction, CIRCUITY * km, [], access)
            for junction, (km, access) in found.items()
        ]

    return connect


def _build_sea_connector(layer: _Network, land_mask: "LandMask"):
    """`connect(hub)` -> [(junction of `layer`, km, path, travel profile access)], with
    one connector at most: the shortest path over water from the hub to the cell of a sea
    node, then straight to that node. The sea has no turn restriction, so the junction is
    a range of one node id."""
    cells = {}  # mask cell -> its first sea node
    for s in range(len(layer)):
        cells.setdefault(land_mask.get_cell(*layer.point(s)), s)
    cells.pop(None, None)
    targets = array("q", sorted(cells))

    def connect(hub):
        found = land_mask.find_water_path(
            hub.point, targets, MAX_KM_OF_SEA_CONNECTOR
        )
        if not found:
            return []
        km, path = found
        s = cells[land_mask.get_cell(*path[-1])]
        km += haversine(path[-1], layer.point(s))
        return [(range(s, s + 1), km, path, OPEN_TO_EVERY_TRAVEL_PROFILE)]

    return connect


def _measure_water_km(land_mask, point_a, point_b, distance_km):
    """km of water along the straight line point_a-point_b (`distance_km` long),
    sampled every 0.25 km."""
    n = max(1, math.ceil(distance_km / 0.25))
    water = sum(
        not land_mask.is_on_land(
            *(x + (j + 0.5) / n * (y - x) for x, y in zip(point_a, point_b))
        )
        for j in range(n)
    )
    return distance_km * water / n
