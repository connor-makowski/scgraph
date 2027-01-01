"""The join of several networks at their hubs.

WHAT IT ANSWERS

A "join" makes one network of several networks: all their nodes and edges, and the
connectors between them. `GeoGraph.join` calls `join_network_arrays`.

- A "hub" is a node of the node mode `port`, `airport` or `rail_terminal`
  (`HUB_NODE_MODES`). A route changes its mode at a hub.
- A "connector" is an edge between a hub and a road or rail node of another network.
  Its class is `road_connector` or `rail_connector`.
- A "connection point" is a point that the caller gives. It becomes a new node, with
  a connector to the closest node of each of two networks.

A join adds edges at the hubs and at the connection points only. Two networks that
share a place, such as two neighbouring regions, are not joined at their border. A
node that both networks hold stays two nodes.

THE RULE OF A LAND CONNECTOR

`LandConnectorSearch` finds the nodes that the connectors of a hub join. The multimodal
pipelines use it too (`scgraph.pipelines.steps.step2_hub_connectors`). They give it
their check of the water that the line of a connector crosses.

| Rule | Value |
|---|---|
| Node modes that a hub joins | `NODE_MODES_JOINED_BY_HUB` |
| Longest straight line | `MAX_KM_OF_LAND_CONNECTOR`: 20 km to a road node, 10 km to a rail node |
| Node | For each travel profile, the closest node of the largest strongly connected component of the edges that the profile may take, among the nodes within the limit |
| Travel profiles | Those whose node it is |
| Length | The straight line times `CIRCUITY`, in each direction |

A "strongly connected component" is a part of a network where every node can reach
every other node. The largest component comes first, so that a hub does not join a
road that is cut off from the network.

Each travel profile has its own node, because the closest road can be closed to it.
Example: a motorway node is 0.1 km from a port, and a node of a secondary road is
1.3 km from it. The port gets a connector to the motorway node for `car`, and a
connector to the other node for `bike`. With one connector to the motorway node, a bike
could not leave the port by road. When the node is the same for two travel profiles,
they share the connector. A connector is open to every travel profile when it
serves all those of the network, or when the network has no travel profiles.

A travel profile gets no connector to a node that no edge open to it leaves.

A limit: the roads open to a travel profile can have a small part near a hub and a larger
part farther away, within 20 km. The connector goes to the larger part, so a route of
this profile cannot go from the small part to the hub.

A "junction" with a turn restriction has several nodes at one point: its first node, which
has every exit, and added nodes, which have fewer exits
(`scgraph.network_model.turn_restrictions`). So the connector has several edges
(`list_edges_of_connector`):

- from the hub, one edge to the first node of the junction;
- to the hub, one edge from each node of the junction, because a route can arrive on any
  of them.

The search must read a network whose turns are already forbidden. A forbidden turn can
leave a junction without a way out. Example: a port is 0.6 km from node 3 of a one-way
road, and the only turn at the end of this road is forbidden. In a network without this
turn restriction, node 3 seems to be a good node, and the port joins it. Then a truck can
come to the port and cannot leave. With the turn restriction, node 3 is not in the largest
component. The port joins node 1, which is 2.5 km away and has a way in and a way out.

HOW A RUN GOES

1. Join the tables. The rows of the node modes, of the classes and of the travel
   profiles join by name. The sources keep their order, and a repeated name gets a
   suffix: `osm`, then `osm_2`.
2. Give each node its external id (*External ids*).
3. Find the connectors of the hubs and of the connection points.
4. Copy the arrays of the networks, one network after the other. The connectors of
   a node come after its own edges. The connection points come last. The class ids
   and the travel profile access of each network take the ids of the joined tables
   (`scgraph.network_model.travel_profile_access`).
5. Number the nodes by node mode, then along the Hilbert curve, as in every network
   file (`assembly.order_nodes`).

EXTERNAL IDS

The external id of a node is its id outside the network, such as its id in
OpenStreetMap. The nodes of the first network keep their ids. A node of a later
network keeps its id, with two exceptions:

- A negative id moves below the ids of the networks before it. A read gives the ids
  -1, -2, ... to the nodes that it adds, so two reads have the same negative ids.
- A node gets a new id below zero when an earlier network has its positive id in a
  node mode of the same name. An example is a node at the border of two extracts.
  The nodes of one junction share the new id. Two copies of a node are then never
  read as one junction.

A connection point gets the next id below zero.

Example: a first extract has the road nodes 5, 7 and -1. A second extract has the
road nodes 7, 7, 9 and -1, where the two nodes 7 are one junction. The join gives
the ids 5, 7 and -1 to the first extract, and -3, -3, 9 and -2 to the second.

EXAMPLE

Network A has the road nodes 0 at (0, 0) and 1 at (0, 0.1), 11.1 km apart, with an
edge in each direction. Network B has the port node 0 at (0, 0.15) and the sea node 1
at (0, 1), with an edge in each direction. The port is 5.56 km from road node 1, and
16.7 km from road node 0. So the port joins road node 1 by two connectors of
1.2 * 5.56 = 6.67 km. The joined network has 4 nodes and 6 edges. Its route from
(0, 0) to the port is 11.1 + 6.67 = 17.8 km long.

WHY THE RESULT IS RIGHT

Each edge of a network keeps its two ends, its length, its class and its shape. So
each route of a network is a route of the joined network, with the same length. A
route from one network to another takes a connector.
"""

import functools
import math
import warnings
from array import array
from collections.abc import Callable, Sequence
from itertools import chain, compress, islice, repeat
from operator import add, lt, mul

from scgraph.geometry.coordinates import (
    read_query_point,
    decode_coordinates,
    encode_coordinate,
    get_units_per_degree,
)
from scgraph.geometry.distances import get_units_per_km
from scgraph.geometry.near_nodes import NearNodes
from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.network_assembly import assembly
from scgraph.network_model import network_file
from scgraph.network_model.array_views import ExternalNodeIds
from scgraph.network_model.edge_classes import (
    CLASS_IDS,
    CLASS_TABLE,
    join_class_tables,
)
from scgraph.network_model.elevations import (
    VOID,
    remove_credit_of_elevation_tiles,
    compute_elevation_changes_between_ends,
    encode_decimetres,
    encode_permille,
)
from scgraph.network_model.node_modes import (
    ROAD_NODE_MODE,
    check_node_mode_count,
)
from scgraph.network_model.travel_profile_access import (
    OPEN_TO_EVERY_TRAVEL_PROFILE,
    flag_edges_open_to,
    join_travel_profile_tables,
)
from scgraph.network_model.turn_restrictions import find_nodes_of_junction
from scgraph.search.components import (
    build_graph_of_flagged_edges,
    find_strongly_connected_components,
)

# The node modes that a hub of each node mode joins. A port and an airport join the
# roads, and a rail terminal joins the roads and the railways. A multimodal pipeline
# also joins a port to the sea lanes, and to the railways when its table says so.
NODE_MODES_JOINED_BY_HUB = {
    "port": (ROAD_NODE_MODE,),
    "airport": (ROAD_NODE_MODE,),
    "rail_terminal": (ROAD_NODE_MODE, "rail"),
}
# The node modes of the hubs
HUB_NODE_MODES = tuple(NODE_MODES_JOINED_BY_HUB)
# The longest straight line of a land connector to a node of each node mode, in km
MAX_KM_OF_LAND_CONNECTOR = {ROAD_NODE_MODE: 20, "rail": 10}
# A land connector weighs this many times its straight line, because a real road bends
CIRCUITY = 1.2
# Half the circumference of the Earth, in km: every node is within this distance
_MAX_KM_ON_THE_EARTH = 20038


class LandConnectorSearch:
    """The search of the nodes that the land connectors of a hub join, in one network
    (module docstring, *The rule of a land connector*)."""

    def __init__(
        self,
        node_points: array | memoryview,
        node_first_edge_ids: array | memoryview,
        edge_destination_node_ids: array | memoryview,
        edge_travel_profile_access: array | memoryview | None,
        travel_profile_count: int,
        find_nodes_of_junction_fn: Callable[[int], range],
    ) -> None:
        """
        Args:
            node_points: The points of the nodes of the network, as in a network
                file. The search reads them in place.
            node_first_edge_ids, edge_destination_node_ids: The edges of the
                network, as in a network file.
            edge_travel_profile_access: The travel profile access of each edge, or
                None for a network without travel profiles.
            travel_profile_count: The count of the travel profiles of
                `edge_travel_profile_access`, or 0 without this array.
            find_nodes_of_junction_fn: A function that receives the id of a node, and
                returns the ids of all the nodes of its junction. It is
                `turn_restrictions.find_nodes_of_junction` with the arrays of the network.
        """
        self._find_nodes_of_junction_fn = find_nodes_of_junction_fn
        # For each travel profile, the count of the nodes of the component of each
        # node. A network without travel profiles has one such array.
        self._node_counts_of_components = [
            _count_nodes_of_component_of_each_node(
                *build_graph_of_flagged_edges(
                    node_first_edge_ids,
                    edge_destination_node_ids,
                    flag_edges_open_to(
                        travel_profile_id, edge_travel_profile_access
                    ),
                )
            )
            for travel_profile_id in range(travel_profile_count)
        ] or [
            _count_nodes_of_component_of_each_node(
                node_first_edge_ids, edge_destination_node_ids
            )
        ]
        points = memoryview(node_points)
        self.near_nodes = NearNodes(points[0::2], points[1::2])

    def find_junctions(
        self,
        point: Sequence[float],
        max_km: float,
        is_connector_allowed_fn: Callable[[int, float], bool],
    ) -> dict[range, tuple[float, int]]:
        """Return the junctions that the connectors from a point join: one for each
        travel profile, or one for a network without travel profiles. A node without a
        turn restriction is a junction of one node.

        Example: the nodes 6 and 7 are one junction, and the closest node is 6 for a car
        and 7 for a truck. The two travel profiles then share one connector, to the
        junction `range(6, 8)`.

        Args:
            point: The `[latitude, longitude]` of the hub, in degrees.
            max_km: The longest straight line of the connector.
            is_connector_allowed_fn: A check of each node, in the order of the rule. It
                receives the id of the node and the km of the straight line.

        Returns:
            One item for each junction. The key is the range of the ids of its nodes. The
            value is `(km of the straight line, travel profile access of the connector)`.
            The dict is empty when no node fits. `list_edges_of_connector` gives the edges
            of each connector.
        """
        near_nodes = list(self.near_nodes.find_within(point, max_km))
        is_connector_allowed_fn = functools.cache(is_connector_allowed_fn)
        found = {}
        for travel_profile_id, node_counts in enumerate(
            self._node_counts_of_components
        ):
            for _, km, node_id in sorted(
                (-node_counts[node_id], km, node_id)
                for km, node_id in near_nodes
                if node_counts[node_id]
            ):
                if is_connector_allowed_fn(node_id, km):
                    junction = self._find_nodes_of_junction_fn(node_id)
                    _, access = found.get(junction, (km, 0))
                    found[junction] = km, access | 1 << travel_profile_id
                    break
        access_of_every_travel_profile = (
            1 << len(self._node_counts_of_components)
        ) - 1
        for junction, (km, access) in found.items():
            if access == access_of_every_travel_profile:
                found[junction] = km, OPEN_TO_EVERY_TRAVEL_PROFILE
        return found


def list_edges_of_connector(
    hub_id: int, junction: range
) -> list[tuple[int, int]]:
    """Return `(origin id, destination id)` for each edge of the connector between a
    hub and a junction. The module docstring gives the reason (*The rule of a land
    connector*).

    Example: the hub 20 and the junction `range(6, 8)` give `(20, 6)`, `(6, 20)` and
    `(7, 20)`."""
    return [
        (hub_id, junction[0]),
        *((node_id, hub_id) for node_id in junction),
    ]


def _count_nodes_of_component_of_each_node(
    node_first_edge_ids, edge_destination_node_ids
):
    """The count of the nodes of the strongly connected component of each node, or 0 for
    a node that no edge leaves, such as a node of a road closed to a travel profile.
    """
    labels, node_counts = find_strongly_connected_components(
        node_first_edge_ids, edge_destination_node_ids
    )
    has_leaving_edge = map(
        lt, node_first_edge_ids, islice(node_first_edge_ids, 1, None)
    )
    return array(
        "i", map(mul, map(node_counts.__getitem__, labels), has_leaving_edge)
    )


def join_network_arrays(
    networks: Sequence[tuple[dict[str, array | memoryview], dict]],
    *,
    hub_node_modes: Sequence[str] = HUB_NODE_MODES,
    connection_points: Sequence[Sequence[float]] | None = None,
) -> tuple[dict[str, array], dict]:
    """Return the network arrays and the header of a join of networks. The module
    docstring gives the rules, and `GeoGraph.join` gives what the joined network
    holds.

    Args:
        networks: The network arrays and the header of each network, as
            `GeoGraph._get_network_arrays` returns them. The arrays may also hold
            `edge_is_bridge_or_tunnel`, 1 for each edge on a bridge or in a tunnel.
            The function does not change them.
        hub_node_modes: The node modes of the hubs that get connectors. Each name
            is a key of `NODE_MODES_JOINED_BY_HUB`.
        connection_points: The `[latitude, longitude]` of each connection point, in
            degrees. None adds no point.

    Returns:
        `(arrays, metadata)` of the joined network, as `network_file.write` and
        `GeoGraph._from_network_arrays` take them.

    Raises:
        TypeError: `hub_node_modes` is a string.
        ValueError: `networks` holds fewer than two networks. A name of
            `hub_node_modes` is not a node mode of hubs. `connection_points` is
            given with more than two networks, or a point is outside the globe. The networks have different units.
            The joined network has more than 256 node modes or 255 classes, or a
            class name has two edge modes.
    """
    # 1. Check the call and join the tables
    check_is_not_string(hub_node_modes, "hub_node_modes")
    unknown = [name for name in hub_node_modes if name not in HUB_NODE_MODES]
    if unknown:
        raise ValueError(
            f"hub_node_modes names {unknown}, which are not node modes of hubs: "
            f"the node modes of hubs are {list(HUB_NODE_MODES)}"
        )
    if len(networks) < 2:
        raise ValueError(
            f"A join takes two geographs or more: got {len(networks)}"
        )
    connection_points = [
        read_query_point(point, "connection_points")
        for point in connection_points or ()
    ]
    if connection_points and len(networks) != 2:
        raise ValueError(
            "connection_points joins two geographs: each point joins the closest "
            f"node of each geograph, and the call joins {len(networks)}"
        )
    units = {metadata["metrics"][0]["units"] for _, metadata in networks}
    if len(units) > 1:
        raise ValueError(
            f"The geographs have the units {sorted(units)}: a join takes "
            "geographs of one unit"
        )
    (geograph_units,) = units
    elevation_names = _find_kept_elevation_names(networks)
    # The node mode table and the node mode ids of each network
    node_mode_tables, node_mode_ids_of_networks = zip(
        *(
            network_file.read_node_mode_table_and_ids(
                metadata, len(arrays["node_first_edge_ids"]) - 1
            )
            for arrays, metadata in networks
        )
    )
    node_mode_ids_of_networks = [
        bytes(ids) for ids in node_mode_ids_of_networks
    ]
    sources, renamed_sources = _join_sources(networks)
    # The joined node mode id of each node mode id of each network
    node_mode_table, joined_node_mode_ids = _join_node_mode_tables(
        node_mode_tables,
        renamed_sources,
        has_connection_points=bool(connection_points),
    )
    typecode = (
        "d"
        if any(
            get_units_per_degree(arrays["node_points"]) == 1
            for arrays, _ in networks
        )
        else "i"
    )
    # 2. Give each node its external id, and copy the arrays of the nodes
    joined = {
        "node_points": array(typecode),
        "external_node_ids": _join_external_node_ids(
            networks, node_mode_tables, node_mode_ids_of_networks
        ),
        "node_mode_ids": array("B"),
    }
    if elevation_names:
        joined["node_elevations_m"] = array("h")
    first_node_ids = [0]  # the id in the join of the first node of each network
    for (arrays, _), node_mode_ids, translation in zip(
        networks, node_mode_ids_of_networks, joined_node_mode_ids
    ):
        joined["node_points"].extend(
            _convert_points(arrays["node_points"], typecode)
        )
        joined["node_mode_ids"].frombytes(node_mode_ids.translate(translation))
        if elevation_names:
            joined["node_elevations_m"].extend(arrays["node_elevations_m"])
        first_node_ids.append(first_node_ids[-1] + len(node_mode_ids))
    # 3. Find the connectors
    travel_profile_table, access_translations = join_travel_profile_tables(
        [metadata.get("travel_profiles") or [] for _, metadata in networks]
    )
    connectors = _find_connectors(
        networks,
        access_translations,
        node_mode_tables,
        node_mode_ids_of_networks,
        first_node_ids,
        hub_node_modes,
        connection_points,
    )
    _append_connection_points(
        joined,
        connection_points,
        connectors,
        first_node_ids[-1],
        node_mode_table,
    )
    class_names_of_connectors = dict.fromkeys(
        class_name
        for edges in connectors.values()
        for _, class_name, _ in edges.values()
    )
    class_rows_of_connectors = [
        CLASS_TABLE[CLASS_IDS[name]]
        for name in class_names_of_connectors
        if name is not None
    ]
    class_table, joined_class_ids = join_class_tables(
        [
            *(metadata.get("classes") or [] for _, metadata in networks),
            class_rows_of_connectors,
        ]
    )
    edge_modes = {row["edge_mode"] for row in class_rows_of_connectors}
    if None in class_names_of_connectors:
        edge_modes.add("null")  # the header writes the edge mode None so
    metric_table = _join_metric_tables(networks, edge_modes)
    # A hub joins only a node of the node mode road or rail. So a geograph whose
    # node modes all lack a name gets a connector only at a connection point.
    geographs_without_node_mode_name = ", ".join(
        f"geographs[{network_id}]"
        for network_id, table in enumerate(node_mode_tables)
        if all(row.get("name") is None for row in table)
    )
    if geographs_without_node_mode_name and not connection_points:
        warnings.warn(
            f"The join adds no connector to {geographs_without_node_mode_name}, "
            "because no node mode has a name there. A hub joins only a node of "
            "the node mode 'road' or 'rail'. Give the name with the argument "
            "node_mode of the loader, such as node_mode='rail', or in the "
            "node_mode_table of the geograph",
            stacklevel=3,
        )
    if not connectors:
        warnings.warn(
            "The join adds no connector: no hub is within reach of a road or a "
            "railway of another geograph, and no connection point is given. The "
            "geographs stay separate networks",
            stacklevel=3,
        )
    # 4. Copy the arrays of the edges: each array of the edges of a network, with its
    # value without data for a network without it (`append_edges_with_connectors`).
    # The join drops the weights of the other metrics,
    # and the elevations that a network lacks.
    typecodes_of_arrays_by_edge = {}
    for arrays, _ in networks:
        for name in network_file.list_arrays_of_entity(arrays, "edge"):
            typecodes_of_arrays_by_edge.setdefault(
                name, memoryview(arrays[name]).format
            )
    if class_table:  # the connectors may have the only classes
        typecodes_of_arrays_by_edge.setdefault("edge_class_ids", "B")
    joined.update(
        node_first_edge_ids=array("i", [0]),
        edge_destination_node_ids=array("i"),
        **{
            name: array(typecode)
            for name, typecode in typecodes_of_arrays_by_edge.items()
            if (name == "metric_length" or not name.startswith("metric_"))
            and (
                name not in network_file.EDGE_ELEVATION_ARRAYS
                or name in elevation_names
            )
        },
    )
    if any("edge_first_shape_point_ids" in arrays for arrays, _ in networks):
        joined["edge_first_shape_point_ids"] = array("i", [0])
        joined["shape_points"] = array(typecode)
    # What a connector needs: the names of the classes, and 1 km in the units
    class_names = [row["name"] for row in class_table]
    units_per_km = get_units_per_km(geograph_units)

    def append_connectors(joined, origin_id, edges):
        _append_connectors(joined, origin_id, edges, class_names, units_per_km)

    for network_id, (arrays, _) in enumerate(networks):
        append_edges_with_connectors(
            joined,
            arrays,
            first_node_ids[network_id],
            connectors,
            {
                "edge_class_ids": joined_class_ids[network_id],
                "edge_travel_profile_access": access_translations[network_id],
            },
            append_connectors,
        )
    for point_id in range(first_node_ids[-1], len(joined["node_mode_ids"])):
        append_connectors(joined, point_id, connectors.get(point_id, {}))
    # 5. Number the nodes as in a network file
    joined = assembly.order_nodes(joined, keeps_edge_order=True)
    node_mode_ids = joined.pop("node_mode_ids")
    try:  # half the size when every id fits
        joined["external_node_ids"] = array("i", joined["external_node_ids"])
    except OverflowError:
        pass
    build_metadata = {
        **({"sources": sources} if sources else {}),
        "joined_from": [
            {
                key: value
                for key, value in metadata.items()
                if key not in network_file.RESERVED_METADATA_KEYS
                and key != "sources"
            }
            for _, metadata in networks
        ],
    }
    header = network_file.build_header_metadata(
        build_metadata,
        node_mode_table=node_mode_table,
        node_mode_ids=node_mode_ids,
        metric_table=metric_table,
        class_table=class_table if class_table else None,
        travel_profile_table=travel_profile_table or None,
        # The first network gives the defaults of the off-graph legs
        geograph_defaults=networks[0][1],
    )
    if not elevation_names:
        header = remove_credit_of_elevation_tiles(header)
    return joined, header


def _find_kept_elevation_names(networks):
    """The names of the elevation arrays that every network holds. Warn when a
    network has elevations and the join drops them."""
    held_names = [
        {name for name in network_file.ELEVATION_ARRAYS if name in arrays}
        for arrays, _ in networks
    ]
    kept_names = set.intersection(*held_names)
    if "node_elevations_m" not in kept_names and any(held_names):
        warnings.warn(
            "The join drops the elevations: some geographs have none. Call "
            "add_elevations() on the joined geograph to add them",
            stacklevel=4,
        )
        return set()
    return kept_names


def _join_metric_tables(networks, edge_modes_of_connectors):
    """The rows of the metrics of the joined network: `length`, and each metric by
    travel profile that has the same row in every network and a weight for each edge
    mode of the connectors. Warn once of the other metrics, which the join drops.
    """
    tables = [metadata["metrics"] for _, metadata in networks]
    joined = {"length": {"name": "length", "units": tables[0][0]["units"]}}
    for row in tables[0][1:]:
        definition = row.get("definition")
        if definition is None or any(row not in table for table in tables):
            continue
        weight_per_km = definition.get("weight_per_km")
        # A sum needs the metrics that it names, which come before it
        if joined.keys() >= definition.get("weighted_sum_of", {}).keys() and (
            not isinstance(weight_per_km, dict)
            or weight_per_km.keys() >= edge_modes_of_connectors
        ):
            joined[row["name"]] = row
    names = dict.fromkeys(row["name"] for table in tables for row in table)
    dropped = [name for name in names if name not in joined]
    if dropped:
        warnings.warn(
            f"The join drops the metrics {dropped}. It keeps `length`, and a metric by "
            "travel profile that is the same in every geograph and has a weight for "
            "each connector. Call create_metric() on the joined geograph",
            stacklevel=4,
        )
    return list(joined.values())


def _join_sources(networks):
    """The source records of every network, in order, and the new name of each
    source of each network. A name that an earlier network has gets a suffix. The
    records of one network that share a name keep one name: a build of several
    regions has one record `osm` for each extract. A record that an earlier network
    has, with the same name and values, is cited once: two geographs with
    elevations cite the elevation tiles once."""
    sources, renamed_sources, names = [], [], set()
    for _, metadata in networks:
        renamed = {}
        for source in metadata.get("sources", []):
            name = source.get("name")
            if source in sources:
                renamed.setdefault(name, name)
                continue
            if name not in renamed:
                new_name, suffix = name, 2
                while new_name in names:
                    new_name, suffix = f"{name}_{suffix}", suffix + 1
                names.add(new_name)
                renamed[name] = new_name
            sources.append({**source, "name": renamed[name]})
        renamed_sources.append(renamed)
    return sources, renamed_sources


def _join_node_mode_tables(
    node_mode_tables, renamed_sources, *, has_connection_points
):
    """The node mode table of the join, and the joined node mode id of each node
    mode id of each table, as 256 bytes for `bytes.translate`.

    The rows of the same name are one row. It has `has_turn_restrictions` when one
    of them has it. It cites the sources of all of them: one name, or a list of
    names. The connection points add the node mode without a name.
    """
    rows, cited_sources = {}, {}  # by name of node mode
    for table, renamed in zip(node_mode_tables, renamed_sources):
        for row in table:
            name = row.get("name")
            joined_row = rows.setdefault(name, dict(row))
            if row.get("has_turn_restrictions"):
                joined_row["has_turn_restrictions"] = True
            for key in ("source", "edge_source"):
                source_names = cited_sources.setdefault((name, key), [])
                for source_name in network_file.list_cited_sources(row, key):
                    source_name = renamed.get(source_name, source_name)
                    if source_name not in source_names:
                        source_names.append(source_name)
    if has_connection_points:
        rows.setdefault(None, {"name": None})
    check_node_mode_count(len(rows))
    for (name, key), source_names in cited_sources.items():
        if source_names:
            rows[name][key] = (
                source_names[0] if len(source_names) == 1 else source_names
            )
    names = list(rows)
    joined_node_mode_ids = [
        bytes(names.index(row.get("name")) for row in table).ljust(256, b"\0")
        for table in node_mode_tables
    ]
    return list(rows.values()), joined_node_mode_ids


def _join_external_node_ids(
    networks, node_mode_tables, node_mode_ids_of_networks
):
    """The external id of each node of the join, in the order of the networks
    (module docstring, *External ids*)."""
    joined_ids = array("q")
    # The external ids of the rows of each node mode name in the earlier networks
    ids_of_node_modes = {}
    for network_id, ((arrays, _), table, node_mode_ids) in enumerate(
        zip(networks, node_mode_tables, node_mode_ids_of_networks)
    ):
        node_count = len(arrays["node_first_edge_ids"]) - 1
        ids = arrays.get("external_node_ids")
        ids = range(node_count) if ids is None else memoryview(ids)
        lowest_id = min(joined_ids, default=0)
        # The id -1 of a later network becomes the first id below the earlier ids
        shift = (
            0
            if network_id == 0
            else ExternalNodeIds.get_first_added_id(lowest_id) + 1
        )
        next_new_id = min(0, lowest_id, shift + min(ids, default=0)) - 1
        ids_of_this_network, first = [], 0
        for node_mode_id, row in enumerate(table):
            # The nodes of a network are sorted by node mode
            node_count_of_node_mode = node_mode_ids.count(node_mode_id)
            row_ids = ids[first : first + node_count_of_node_mode]
            first += node_count_of_node_mode
            earlier_ids = ids_of_node_modes.setdefault(row.get("name"), [])
            ids_of_this_network.append((earlier_ids, row_ids))
            # One set of the ids of one row, never of the earlier networks
            shared_ids = (
                set(filter((0).__le__, row_ids)).intersection(
                    chain.from_iterable(earlier_ids)
                )
                if earlier_ids
                else set()
            )
            previous_id = new_id = None
            for external_id in row_ids:
                if external_id < 0:
                    joined_ids.append(external_id + shift)
                elif external_id in shared_ids:
                    # The nodes of a junction follow each other with one id
                    if external_id != previous_id:
                        new_id, next_new_id = next_new_id, next_new_id - 1
                    joined_ids.append(new_id)
                else:
                    joined_ids.append(external_id)
                previous_id = external_id
        for earlier_ids, row_ids in ids_of_this_network:
            earlier_ids.append(row_ids)
    return joined_ids


def _convert_points(points, typecode):
    """The points as `typecode` values: int32 units of 1e-7 degree become float64
    degrees for a join with a float64 network."""
    if memoryview(points).format == typecode:
        return points
    return decode_coordinates(points)


def _add(ids, shift):
    """The ids plus `shift`, one after the other. The loop runs in C."""
    return map(add, ids, repeat(shift))


def _find_connectors(
    networks,
    access_translations,
    node_mode_tables,
    node_mode_ids_of_networks,
    first_node_ids,
    hub_node_modes,
    connection_points,
):
    """The connectors of the join, in each direction: `{origin id: {destination id:
    (km of the straight line, class name or None, travel profile access)}}`, by node ids
    of the join."""
    connectors = {}
    searches = {}  # by network id, built at their first use

    def find_nodes_of_junction_in(network_id, node_id):
        arrays = networks[network_id][0]
        return find_nodes_of_junction(
            node_mode_tables[network_id],
            node_mode_ids_of_networks[network_id],
            arrays.get("external_node_ids")
            or range(len(arrays["node_first_edge_ids"]) - 1),
            node_id,
        )

    def get_search(network_id):
        if network_id not in searches:
            arrays, metadata = networks[network_id]
            searches[network_id] = LandConnectorSearch(
                arrays["node_points"],
                arrays["node_first_edge_ids"],
                arrays["edge_destination_node_ids"],
                arrays.get("edge_travel_profile_access"),
                len(metadata.get("travel_profiles") or ()),
                functools.partial(find_nodes_of_junction_in, network_id),
            )
        return searches[network_id]

    def add_connector(point_id, network_id, junction, km, class_name, access):
        # `junction` has the node ids of its network. In the join, these ids start at
        # the first node id of this network.
        first_node_id = first_node_ids[network_id]
        junction_in_join = range(
            first_node_id + junction.start, first_node_id + junction.stop
        )
        for origin_id, destination_id in list_edges_of_connector(
            point_id, junction_in_join
        ):
            connectors.setdefault(origin_id, {})[destination_id] = (
                km,
                class_name,
                access,
            )

    names_of_networks = [
        [row.get("name") for row in table] for table in node_mode_tables
    ]

    @functools.cache
    def flag_nodes_of_node_mode(network_id, node_mode):
        # One byte for each node of a network: 1 for a node of this node mode name
        is_of_node_mode = bytes(
            name == node_mode for name in names_of_networks[network_id]
        ).ljust(256, b"\0")
        return node_mode_ids_of_networks[network_id].translate(is_of_node_mode)

    for network_id, (arrays, _) in enumerate(networks):
        names = names_of_networks[network_id]
        is_hub = bytes(name in hub_node_modes for name in names).ljust(
            256, b"\0"
        )
        node_mode_ids = node_mode_ids_of_networks[network_id]
        for hub_id in compress(
            range(len(node_mode_ids)), node_mode_ids.translate(is_hub)
        ):
            point = [
                value / get_units_per_degree(arrays["node_points"])
                for value in arrays["node_points"][2 * hub_id : 2 * hub_id + 2]
            ]
            for other_id, other_names in enumerate(names_of_networks):
                if other_id == network_id:
                    continue
                for node_mode in NODE_MODES_JOINED_BY_HUB[
                    names[node_mode_ids[hub_id]]
                ]:
                    if node_mode not in other_names:
                        continue
                    is_of_node_mode = flag_nodes_of_node_mode(
                        other_id, node_mode
                    )
                    found = get_search(other_id).find_junctions(
                        point,
                        MAX_KM_OF_LAND_CONNECTOR[node_mode],
                        lambda node_id, km, flags=is_of_node_mode: flags[
                            node_id
                        ],
                    )
                    for junction, (km, access) in found.items():
                        add_connector(
                            first_node_ids[network_id] + hub_id,
                            other_id,
                            junction,
                            km,
                            f"{node_mode}_connector",
                            access_translations[other_id][access],
                        )
    for point_number, point in enumerate(connection_points):
        point_id = first_node_ids[-1] + point_number
        for network_id in range(len(networks)):
            found = _find_closest_node(get_search(network_id).near_nodes, point)
            if found is None:
                continue
            node_id, km = found
            name = names_of_networks[network_id][
                node_mode_ids_of_networks[network_id][node_id]
            ]
            add_connector(
                point_id,
                network_id,
                find_nodes_of_junction_in(network_id, node_id),
                km,
                (
                    f"{name}_connector"
                    if name in MAX_KM_OF_LAND_CONNECTOR
                    else None
                ),
                OPEN_TO_EVERY_TRAVEL_PROFILE,
            )
    return connectors


def _find_closest_node(near_nodes, point):
    """`(node id, km)` of the node closest to a point, at any distance, or None for
    a network without nodes. A search within a small distance is fast, so the
    distance grows until a node is found."""
    for max_km in (10, 1000, _MAX_KM_ON_THE_EARTH):
        km, node_id = near_nodes.find_closest(point, max_km)
        if node_id is not None:
            return node_id, km
    return None


def _append_connection_points(
    joined, connection_points, connectors, first_point_id, node_mode_table
):
    """Append the nodes of the connection points. A point takes the node mode
    without a name, and the elevation of the node of the first network that it
    joins."""
    if not connection_points:
        return
    node_mode_id = [row.get("name") for row in node_mode_table].index(None)
    next_id = ExternalNodeIds.get_first_added_id(
        min(joined["external_node_ids"], default=0)
    )
    for point_number, point in enumerate(connection_points):
        point_id = first_point_id + point_number
        joined["node_points"].extend(
            point
            if joined["node_points"].typecode == "d"
            else map(encode_coordinate, point)
        )
        joined["external_node_ids"].append(next_id - point_number)
        joined["node_mode_ids"].append(node_mode_id)
        if "node_elevations_m" in joined:
            # The networks come in order, so the first network that the point
            # joins holds the lowest node id
            joined_node_ids = sorted(connectors.get(point_id, ()))
            joined["node_elevations_m"].append(
                joined["node_elevations_m"][joined_node_ids[0]]
                if joined_node_ids
                else VOID
            )


def append_edges_with_connectors(
    joined: dict[str, array],
    arrays: dict[str, array | memoryview],
    first_node_id: int,
    connectors: dict[int, dict],
    translations: dict[str, bytes],
    append_connectors_fn: Callable,
) -> None:
    """Append the edges of one network to the joined arrays, and the connectors of
    each node right after its own edges.

    A network file keeps the edges of a node one after the other. A connector of node
    7 then comes after the last edge of node 7, and the later edges move. `GeoGraph.join`
    and the hub step of the pipelines both call this function, so they copy the same
    arrays of the edges.

    Args:
        joined: The joined arrays, which the function extends. The function fills each
            array of the edges that `joined` holds, such as `metric_length`. An array
            that the network does not have gets the `value_without_data` of its
            format (`network_file.ArrayFormat`).
        arrays: The arrays of the network.
        first_node_id: The id in `joined` of the first node of the network. Each node
            id of the network grows by this number.
        connectors: The connectors of each node, by the id of the node in `joined`. The
            function reads the nodes of this network only.
        translations: The table of `bytes.translate` of each array whose values
            are ids in a table of `joined`, by the name of the array. It gives the
            value in `joined` of each value of the network, such as the class id in
            `joined` of each class id of the network. An array without a
            translation keeps its values.
        append_connectors_fn: The function that appends the connectors of one node, as
            `append_connectors_fn(joined, origin_id, connectors[origin_id])`. It also
            ends the edges of the node in `node_first_edge_ids`.
    """
    node_first_edge_ids = arrays["node_first_edge_ids"]
    node_count = len(node_first_edge_ids) - 1
    edge_count = len(arrays["edge_destination_node_ids"])
    values_by_edge = {
        name: (
            arrays[name]
            if name in arrays
            else array(
                joined[name].typecode,
                [network_file.get_array_format(name).value_without_data],
            )
            * edge_count
        )
        for name in network_file.list_arrays_of_entity(joined, "edge")
    }
    # Without a translation, the values of the network serve as they are. A
    # copy would hold them twice, which costs memory for a world network.
    for name, translation in translations.items():
        if name in joined:
            values_by_edge[name] = bytes(values_by_edge[name]).translate(
                translation
            )
    has_shapes = "edge_first_shape_point_ids" in arrays
    if has_shapes:
        starts = arrays["edge_first_shape_point_ids"]
        shape_points = _convert_points(
            arrays["shape_points"], joined["node_points"].typecode
        )
    node_ids_with_connectors = sorted(
        node_id - first_node_id
        for node_id in connectors
        if first_node_id <= node_id < first_node_id + node_count
    )
    node_id = 0  # the first node of the network that is not yet appended
    # Each step appends the nodes from node_id to last_node_id, then the connectors
    # of last_node_id
    for last_node_id in [*node_ids_with_connectors, node_count]:
        first_edge_id = node_first_edge_ids[node_id]
        end_edge_id = node_first_edge_ids[min(last_node_id + 1, node_count)]
        edge_shift = len(joined["edge_destination_node_ids"]) - first_edge_id
        joined["node_first_edge_ids"].extend(
            _add(
                node_first_edge_ids[node_id + 1 : last_node_id + 1], edge_shift
            )
        )
        joined["edge_destination_node_ids"].extend(
            _add(
                arrays["edge_destination_node_ids"][first_edge_id:end_edge_id],
                first_node_id,
            )
        )
        for name, values in values_by_edge.items():
            joined[name].extend(values[first_edge_id:end_edge_id])
        if "edge_first_shape_point_ids" in joined:
            shape_point_count = len(joined["shape_points"]) // 2
            if has_shapes:
                joined["edge_first_shape_point_ids"].extend(
                    _add(
                        starts[first_edge_id + 1 : end_edge_id + 1],
                        shape_point_count - starts[first_edge_id],
                    )
                )
                joined["shape_points"].extend(
                    shape_points[
                        2 * starts[first_edge_id] : 2 * starts[end_edge_id]
                    ]
                )
            else:  # the edges of a network without shapes get no shape points
                joined["edge_first_shape_point_ids"].extend(
                    repeat(shape_point_count, end_edge_id - first_edge_id)
                )
        if last_node_id < node_count:
            origin_id = first_node_id + last_node_id
            append_connectors_fn(joined, origin_id, connectors[origin_id])
        node_id = last_node_id + 1


def _append_connectors(joined, origin_id, edges, class_names, units_per_km):
    """Append the connectors of one node, sorted by destination id, and end the
    edges of the node there. `edges` gives the km of the straight line, the class
    name and the travel profile access of each connector, by destination id. A
    connector has no shape point. Its elevation changes follow the rule of
    `compute_elevation_changes_between_ends`.
    """
    # A connector has no data in the other arrays of the edges: for example, it
    # is not a bridge, and it has its own shape
    values_without_data = {
        name: network_file.get_array_format(name).value_without_data
        for name in network_file.list_arrays_of_entity(joined, "edge")
        if name not in ("edge_class_ids", "edge_travel_profile_access")
    }
    for destination_id in sorted(edges):
        km, class_name, access = edges[destination_id]
        joined["edge_destination_node_ids"].append(destination_id)
        joined["metric_length"].append(CIRCUITY * km * units_per_km)
        if "edge_class_ids" in joined:
            joined["edge_class_ids"].append(
                network_file.NO_CLASS_ID
                if class_name is None
                else class_names.index(class_name)
            )
        if "edge_travel_profile_access" in joined:
            joined["edge_travel_profile_access"].append(access)
        for name, value in values_without_data.items():
            if value is not None:
                joined[name].append(value)
        if "node_elevations_m" in joined:
            # A node without an elevation holds VOID
            origin_m, destination_m = (
                math.nan if elevation == VOID else elevation
                for elevation in (
                    joined["node_elevations_m"][origin_id],
                    joined["node_elevations_m"][destination_id],
                )
            )
            gain, loss, steepest_grade = compute_elevation_changes_between_ends(
                origin_m, destination_m, 1000 * km
            )
            joined["edge_elevation_gains_dm"].extend(encode_decimetres([gain]))
            joined["edge_elevation_losses_dm"].extend(encode_decimetres([loss]))
            if "edge_steepest_grades_permille" in joined:
                joined["edge_steepest_grades_permille"].extend(
                    encode_permille([steepest_grade])
                )
        if "edge_first_shape_point_ids" in joined:
            joined["edge_first_shape_point_ids"].append(
                len(joined["shape_points"]) // 2
            )
    joined["node_first_edge_ids"].append(
        len(joined["edge_destination_node_ids"])
    )
