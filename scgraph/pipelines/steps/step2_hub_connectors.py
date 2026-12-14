"""Join hubs to the road, rail and sea networks.

A hub is a place where goods change from one kind of transport to another: a port, an
airport or a rail terminal. Each hub becomes one node. It joins each network that it
serves by one connector, an edge in each direction:

- road or rail: a straight line to a node of that network, by the rule of
  `scgraph.network_assembly.network_joining` (`LandConnectorSearch`): at most
  `MAX_KM_OF_LAND_CONNECTOR` away, the closest node of the largest component, and
  `CIRCUITY` times the line. This step adds a check: the line crosses less than
  WATER_KM of water (ROADSTEAD_WATER_KM for an open roadstead).
- sea: the shortest path over water to a sea node, at most MAX_KM_OF_SEA_CONNECTOR
  long, on the cells of a `LandMask`. The edge weighs the length of that path, plus
  the short line from its last cell to the sea node.

A hub serves the networks of `JOINED_NODE_MODES_OF_HUBS` (`network_joining`): road for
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

The hubs come from small tables kept with scgraph (`HUB_SOURCE_TABLE`, in `scgraph/pipelines/data/`),
each made by `utils/build_hub_tables.py` from its source. A pipeline may name its own
table instead: a source whose URL starts with http is downloaded.
"""

import csv
import math
import os
import shutil
from array import array
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from scgraph.geometry.coordinates import decode_coordinate, encode_coordinates
from scgraph.network_assembly.network_joining import (
    CIRCUITY,
    JOINED_NODE_MODES_OF_HUBS,
    MAX_KM_OF_LAND_CONNECTOR,
    LandConnectorSearch,
)
from scgraph.geometry.distances import haversine

if TYPE_CHECKING:
    from scgraph.pipelines.steps.step2_land_mask import LandMask

# The longest water path of a sea connector, in km
MAX_KM_OF_SEA_CONNECTOR = 2500
# The most water that the line of a land connector may cross, in km. An open
# roadstead has no shelter and its ships anchor off the coast, so its limit is higher.
WATER_KM, ROADSTEAD_WATER_KM = 3, 10
DATA = Path(__file__).parents[1] / "data"


def copy_table(url: str, filename: str | os.PathLike) -> None:
    """The `download` of a hub table: copy the table kept with scgraph named by the last
    part of `url`, or download `url` if it starts with http."""
    if url.startswith(("http://", "https://")):
        from scgraph.pipelines import download_file

        download_file(url, filename)
    else:
        shutil.copyfile(DATA / Path(url).name, filename)


def _describe_table(
    name: str, credit: str, license: str, license_url: str, version: str
):
    return {
        "name": name,
        "url": f"scgraph/pipelines/data/{name}.csv",
        "download": copy_table,
        "credit": credit,
        "license": license,
        "license_url": license_url,
        "version": version,
    }


# The sources of the hub tables: rows of the `SOURCE_TABLE` of a pipeline
HUB_SOURCE_TABLE = [
    _describe_table(
        "ports",
        "National Geospatial-Intelligence Agency, World Port Index (Pub. 150)",
        "LicenseRef-US-Government-Work",
        "https://msi.nga.mil/Publications/WPI",
        "UpdatedPub150.csv, SHA-256 315644f1e7796629",
    ),
    _describe_table(
        "airports",
        "OurAirports",
        "LicenseRef-public-domain",
        "https://ourairports.com/data/",
        "airports.csv at commit 1cdbf9cbed1e47bed8f115ec173b91aeb999e44f",
    ),
    _describe_table(
        "flights",
        "The OpenSky Network, flight list (Strohmeier et al., Earth Syst. Sci. "
        "Data 13, 357-366, 2021); US Bureau of Transportation Statistics, "
        "T-100 Segment; Eurostat, air transport routes (avia_par, avia_gor)",
        "CC-BY-4.0",
        "https://zenodo.org/records/5815448",
        "flights of 2021: OpenSky v21.12; T-100 and Eurostat read on 2026-11-17",
    ),
    _describe_table(
        "rail_terminals",
        "Wikidata",
        "CC0-1.0",
        "https://www.wikidata.org/wiki/Wikidata:Licensing",
        "query of 2026-11-16",
    ),
]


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


def _read_rows(filename: str | os.PathLike) -> Iterator[dict]:
    with open(filename, newline="", encoding="utf-8") as file:
        yield from csv.DictReader(file)


def _get_point(row: dict) -> list[float]:
    return [float(row["latitude"]), float(row["longitude"])]


def read_ports(filename: str | os.PathLike) -> list[Hub]:
    """The ports of a ports table; a port served by rail also joins the rail network."""
    return [
        Hub(
            "port",
            int(row["id"]),
            _get_point(row),
            (*JOINED_NODE_MODES_OF_HUBS["port"], "sea")
            + (("rail",) if row["rail"] == "1" else ()),
            row["harbor_type"] == "Open Roadstead",
        )
        for row in _read_rows(filename)
    ]


def read_airports(filename: str | os.PathLike) -> list[Hub]:
    """The airports of an airports table; an airport joins the road network."""
    return [
        Hub(
            "airport",
            int(row["id"]),
            _get_point(row),
            JOINED_NODE_MODES_OF_HUBS["airport"],
        )
        for row in _read_rows(filename)
    ]


def read_rail_terminals(filename: str | os.PathLike) -> list[Hub]:
    """The terminals of a rail terminals table; a terminal joins the road and rail
    networks."""
    return [
        Hub(
            "rail_terminal",
            int(row["id"]),
            _get_point(row),
            JOINED_NODE_MODES_OF_HUBS["rail_terminal"],
        )
        for row in _read_rows(filename)
    ]


def read_flights(filename: str | os.PathLike) -> list[tuple[int, int]]:
    """The two airport ids of each pair of airports with regular flights."""
    return [
        (int(row["airport_a"]), int(row["airport_b"]))
        for row in _read_rows(filename)
    ]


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
    flights: Iterable[tuple[int, int]] = (),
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
        flights: The two airport ids of each pair with regular flights.

    Returns:
        The joined network as the network file's arrays, and the number of hubs
        joined of each kind. `node_mode_ids` gives the position of the node mode of each
        node in `node_modes`. `external_node_ids` keeps each layer's ids and gives each
        hub its id in its table. `edge_class_ids` gives the id of the class of each edge
        in `class_table`, and `edge_is_bridge_or_tunnel` its flag: 0 for a
        connector or a flight.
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
    # id). Of two edges between the same two nodes, the first one stays.
    added = {}

    def add(u, v, km, shape, class_id):
        if u != v:
            added.setdefault(u, {}).setdefault(v, (km, shape, class_id))

    # 1. The connectors of each hub, and its node if it reaches two networks
    connect = {
        mode: _build_land_connector(
            layer, land_mask, MAX_KM_OF_LAND_CONNECTOR[mode]
        )
        for mode, layer in layers.items()
        if mode != "sea"
    }
    if "sea" in layers:
        connect["sea"] = _build_sea_connector(layers["sea"], land_mask)
    connectors = (
        []
    )  # each hub, with the connectors it finds: network -> (node, km, shape)
    for hub in hubs:
        edges = {
            mode: connect[mode](hub)
            for mode in hub.joined_node_modes
            if mode in connect
        }
        connectors.append(
            (hub, {mode: edge for mode, edge in edges.items() if edge})
        )
    # A flight is kept when both its airports have a road connector
    reached = {
        hub.id
        for hub, edges in connectors
        if hub.node_mode == "airport" and edges
    }
    flights = [flight for flight in flights if set(flight) <= reached]
    flying = {a for flight in flights for a in flight}
    kinds, ids, airport = [], array("q"), {}
    for hub, edges in connectors:
        flies = hub.node_mode == "airport" and hub.id in flying
        if (
            len(edges) + flies < 2
        ):  # the flights count as a network of an airport
            continue
        h = n + len(points)
        points.append(hub.point)
        kinds.append(hub.node_mode)
        ids.append(hub.id)
        if hub.node_mode == "airport":
            airport[hub.id] = h
        for mode, (u, km, shape) in edges.items():
            u += first[mode]
            add(h, u, km, shape, connector_class_id[mode])
            add(u, h, km, shape[::-1], connector_class_id[mode])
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
        "edge_class_ids": array("B"),
        "edge_is_bridge_or_tunnel": array("B"),
        "node_mode_ids": array("B"),
    }
    for mode, layer in layers.items():
        end = first[mode] + len(layer)
        _append_layer(
            joined,
            layer.network,
            first[mode],
            {
                u - first[mode]: added[u]
                for u in added
                if first[mode] <= u < end
            },
        )
        joined["external_node_ids"] += layer.ids
        node_mode_id = node_modes.index(mode)
        joined["node_mode_ids"] += array("B", [node_mode_id] * len(layer))
        layer.release()  # freed before the next layer is copied
    for h in range(n, n + len(points)):
        _append_edges(joined, added[h])
    (hub_points,) = encode_coordinates(
        [[x for point in points for x in point]], "int32"
    )
    joined["node_points"] += hub_points
    joined["external_node_ids"] += ids
    joined["node_mode_ids"] += array(
        "B", (node_modes.index(kind) for kind in kinds)
    )
    return joined, {kind: kinds.count(kind) for kind in dict.fromkeys(kinds)}


def _append_layer(joined, network, first_node_id, added):
    """Append the nodes and the edges of one layer to the joined arrays. The node ids
    of the layer grow by `first_node_id`. `added[u]` holds the connectors of node
    `u` of the layer, which come after its own edges.
    """
    node_first_edge_ids = network["node_first_edge_ids"]
    edge_first_shape_point_ids = network["edge_first_shape_point_ids"]
    node_count = len(node_first_edge_ids) - 1
    # A layer without the flags, such as the sea lanes, has no bridge
    flags = network.get("edge_is_bridge_or_tunnel") or bytes(
        len(network["edge_destination_node_ids"])
    )
    joined["node_points"] += array("i", network["node_points"])
    u = 0  # the first node of the layer that is not yet appended
    # Each step appends the nodes u to v - 1, and the edges of node v
    for v in [*sorted(added), node_count]:
        a, b = (
            node_first_edge_ids[u],
            node_first_edge_ids[min(v + 1, node_count)],
        )
        edge_shift = len(joined["edge_destination_node_ids"]) - a
        point_shift = (
            len(joined["shape_points"]) // 2 - edge_first_shape_point_ids[a]
        )
        joined["node_first_edge_ids"].extend(
            edge_id + edge_shift
            for edge_id in node_first_edge_ids[u + 1 : v + 1]
        )
        joined["edge_destination_node_ids"].extend(
            node_id + first_node_id
            for node_id in network["edge_destination_node_ids"][a:b]
        )
        joined["metric_length"].extend(network["metric_length"][a:b])
        joined["edge_class_ids"].extend(network["edge_class_ids"][a:b])
        joined["edge_is_bridge_or_tunnel"].extend(flags[a:b])
        # The shape points of the edges a to b - 1: two values for each point
        start, stop = (
            2 * edge_first_shape_point_ids[a],
            2 * edge_first_shape_point_ids[b],
        )
        joined["shape_points"].extend(network["shape_points"][start:stop])
        joined["edge_first_shape_point_ids"].extend(
            point_id + point_shift
            for point_id in edge_first_shape_point_ids[a + 1 : b + 1]
        )
        if v < node_count:
            _append_edges(joined, added[v])
        u = v + 1


def _append_edges(joined, edges):
    """Append the edges of `edges` (destination -> (km, shape, class id)) to the
    joined arrays, sorted by destination id, and end their node there. A shape is a
    list of points in degrees.
    """
    for v in sorted(edges):
        km, shape, class_id = edges[v]
        joined["edge_destination_node_ids"].append(v)
        joined["metric_length"].append(km)
        joined["edge_class_ids"].append(class_id)
        joined["edge_is_bridge_or_tunnel"].append(0)  # a connector or a flight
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
    layer: _Network, land_mask: "LandMask", max_km: float
):
    """`connect(hub)` -> (node of `layer`, km, shape) or None, by the rule of the module
    docstring for road and rail."""
    search = LandConnectorSearch(
        layer.network["node_points"],
        layer.node_first_edge_ids,
        layer.edge_destination_node_ids,
    )

    def connect(hub):
        water_km = ROADSTEAD_WATER_KM if hub.open_roadstead else WATER_KM
        found = search.find_node(
            hub.point,
            max_km,
            lambda u, km: _measure_water_km(
                land_mask, hub.point, layer.point(u), km
            )
            < water_km,
        )
        if found is None:
            return None
        u, km = found
        return u, CIRCUITY * km, []

    return connect


def _build_sea_connector(layer: _Network, land_mask: "LandMask"):
    """`connect(hub)` -> (sea node, km, path) or None: the shortest path over water
    from the hub to the cell of a sea node, then straight to that node."""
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
            return None
        km, path = found
        s = cells[land_mask.get_cell(*path[-1])]
        return s, km + haversine(path[-1], layer.point(s)), path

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
