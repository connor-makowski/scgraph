"""Merge the networks of several regions into one network, region after region.

WHAT IT ANSWERS

`merge_networks` takes the network of each region and one more network, with the sea lanes and
the hubs. It returns the arrays of the network of all the regions. A route of this network has
the length that it has in a network built at once, except in the cases that
`scgraph.pipelines.region_files` lists (*What differs from one build*).

WHAT IT READS

The arrays of the network file of each region (`scgraph.pipelines.region_files`). These arrays
are views of a file, so a network does not need to fit in memory. The regions share two kinds
of nodes:

- A "border node" is in the middle of a road that crosses a border. Its external id is
  `FIRST_BORDER_NODE_ID` or more, and the two regions give it the same id. In the network of a
  region, the road ends there.
- A "hub" is a port, an airport or a rail terminal. A region holds each hub near its roads,
  with the connectors from the hub to its roads and to its railways.

These nodes are the "connecting nodes". Any other node is an "inner node" of one region.

HOW THE DATA IS STORED

The merge makes one "part" for each region, and one more part.

- The part of a region holds its inner nodes, and the edges that leave them.
- The "connecting part" holds the border nodes, the hubs and the sea nodes, once each, and the
  edges that leave them.

Example: the way 7 joins the node 2 of the region A to the node 3 of the region B, and the
border node b is in its middle. The part A holds the edge from 2 to the border node, the part B
holds the edge from 3 to the border node, and the connecting part holds the edges b -> 2 and
b -> 3.

An edge of a part may go to a node of another part. So each part numbers its own nodes and the
"outside nodes" where its edges go. The outside nodes have no edge in this part.

HOW A ROUTE PASSES A BORDER NODE

A route must not turn back at b: this place is not a junction. The network of a region forbids
it, as it forbids a turn at a junction. A route that comes from the node 2 arrives at a second
node b_A with the external id of b, and no edge leaves b_A in the region A
(`scgraph.network_model.turn_restrictions`). The merge gives to b_A the edges of b in the other
regions: b_A -> 3. The node b itself keeps the edges to both sides, for a route that starts
there.

HOW A MERGE RUNS

1. List the connecting nodes (`_list_connecting_nodes`).
2. Choose the connectors of each hub (`_choose_connectors`). Several regions can offer
   connectors of one hub. For each travel profile and each node mode, the merge keeps the
   shortest one.
3. Build the graph of the edges that leave the connecting nodes (`_build_connecting_graph`).
4. Choose the strongly connected components that the network keeps (`_keep_components`). They go
   through several regions, so the merge puts the graphs of the regions and the connecting graph
   one after the other, in one large graph on the disk. The "global id" of a node is its id in
   this graph. An edge of a region that goes to a border node or to a hub goes to the connecting
   node there. Example: the region A has 5 nodes, so the node 3 of the region B has the global
   id 8.
5. Region after region, keep the nodes and the edges of these components, and write the part
   to the disk (`_write_part`).
6. Give the new node ids (`_find_runs`). The nodes of a network file are in the order of their
   Hilbert key. Each part has this order. The merge of the keys gives the "runs": the nodes that
   follow each other in one part and in the network. Example: the part A has the keys 1, 2 and
   7, and the part B has the keys 4 and 5. The runs are 1 2 of A, 4 5 of B, and 7 of A.
7. Array after array, write the runs in their order, with the new ids (`_join_parts`).

WHY THE RESULT IS RIGHT

Each edge leaves one node, and this node is in one part. So the merged network holds each edge
once.

The two halves of a road that crosses a border have the length of the whole road. Example: the
way 7 is 2 km long between the nodes 2 and 3, and each region holds 1 km of it. The route
2 -> b_A -> 3 is 2 km long, as the edge 2 -> 3 of one build.

A route that arrives at a border node from A can only go on in B. So the merge adds no route,
and it loses none.

The components are those of the large graph. So the merge keeps a road of A that only a road of
B joins to the rest.

WHY THE RESULT DOES NOT DEPEND ON THE ORDER OF THE BUILDS

The caller gives the regions in the order of their names. Two nodes with the same key are in
the order of their global ids.
"""

import heapq
import mmap
import os
from array import array
from collections import defaultdict
from collections.abc import Sequence
from itertools import accumulate, compress, count, repeat, takewhile

from scgraph.geometry.coordinates import UNITS_PER_DEGREE, encode_coordinates
from scgraph.geometry.hilbert import hilbert_key
from scgraph.network_assembly.assembly import (
    FIRST_BORDER_NODE_ID,
    keep_components_of_each_travel_profile,
    renumber_nodes,
)
from scgraph.network_model import network_file
from scgraph.network_model.array_views import EdgeShapes
from scgraph.network_model.elevations import VOID
from scgraph.network_model.reversed_shapes import remove_reversed_shapes

_ARRAYS_OF_FIRST_IDS = ("node_first_edge_ids", "edge_first_shape_point_ids")


def merge_networks(
    networks: Sequence[dict],
    sea_network: dict,
    *,
    hub_node_mode_ids: Sequence[int],
    travel_profile_count: int,
    min_node_count_of_component: int | None,
    folder: str | os.PathLike,
) -> dict[str, memoryview]:
    """Merge the networks of several regions (module docstring).

    Args:
        networks: The arrays of the network of each region, with `node_mode_ids`. The arrays
            of all the regions have the same names.
        sea_network: The sea lanes, every hub of the merged network, the connectors between
            both and the flights, with the same arrays. It has no
            elevations: a sea node is at 0 m, and a region gives the elevation of a hub.
        hub_node_mode_ids: The ids of the node modes of the hubs.
        travel_profile_count: The count of the rows of the travel profile table.
        min_node_count_of_component: The smallest number of nodes of a kept component. None
            keeps only the largest component.
        folder: An empty folder for the arrays of the merge. They take about 2.5 times
            the space of the networks.

    Returns:
        The arrays of the merged network, as views of files in `folder`.
    """
    merge = _Merge([*networks, sea_network], folder)
    merge._number_added_nodes()
    merge._list_connecting_nodes(set(hub_node_mode_ids))
    merge._choose_connectors(set(hub_node_mode_ids), travel_profile_count)
    merge._build_connecting_graph()
    merge._keep_components(travel_profile_count, min_node_count_of_component)
    for network_id in range(len(networks) + 1):
        merge._write_part(network_id)
    return merge._join_parts()


class _Merge:
    """The state of one merge.

    A node is `(network_id, node_id)`. A network is a region, or the sea network, which comes
    last. The connecting part has the id of the sea network.
    """

    def __init__(self, networks, folder):
        self.networks, self.folder = networks, folder
        self.sea_id = len(networks) - 1
        # The nodes whose edges each connecting node takes. The first of them gives its point
        # and its elevation.
        self.connecting_nodes = []
        # For each network, the connecting node of each of its nodes, or None for a hub that
        # the merge drops
        self.connecting_id_of = [{} for _ in networks]
        # The graph of the connecting nodes, and the node of a network for each of its nodes
        self.connecting_graph, self.nodes_of_graph = {}, []
        # The graph of each part. In the large graph: the first node and the first edge of
        # each graph, the access of each edge, and what the merge keeps
        self.graphs, self.first_global_ids, self.first_edge_ids = [], [], [0]
        self.access = self.is_node_kept = self.is_edge_kept = None
        # The global id of each node of each graph, and the arrays of each part
        self.global_ids, self.parts = [], []

    def _number_added_nodes(self):
        # A build gives the ids -1, -2... to the nodes that it adds. So two regions use the
        # same ones, for two places
        lowest_id = 0
        for network_id, network in enumerate(self.networks):
            ids = array(
                "q",
                (
                    external_id + lowest_id if external_id < 0 else external_id
                    for external_id in network["external_node_ids"]
                ),
            )
            lowest_id = min(lowest_id, min(ids, default=0))
            ids = self._write_array(f"external_ids_{network_id}", ids)
            self.networks[network_id] = {**network, "external_node_ids": ids}

    def _list_edges(self, network_id, node_id):
        first_edge_ids = self.networks[network_id]["node_first_edge_ids"]
        return range(first_edge_ids[node_id], first_edge_ids[node_id + 1])

    def _get_destination(self, network_id, edge_id):
        ends = self.networks[network_id]["edge_destination_node_ids"]
        return network_id, ends[edge_id]

    def _list_nodes_of_junction(self, network_id, node_id):
        """The nodes with the external id of `node_id`, the first of them
        (`scgraph.network_model.turn_restrictions`)."""
        ids = self.networks[network_id]["external_node_ids"]
        others = range(node_id, len(ids))
        return takewhile(lambda other: ids[other] == ids[node_id], others)

    # 1 to 3. The connecting nodes, their connectors, and the graph of their edges

    def _list_connecting_nodes(self, hub_node_mode_ids):
        copies_of_node = defaultdict(lambda: defaultdict(list))
        for network_id, network in enumerate(self.networks):
            for node_id, external_id in enumerate(network["external_node_ids"]):
                if (
                    network_id == self.sea_id
                    or external_id >= FIRST_BORDER_NODE_ID
                    or network["node_mode_ids"][node_id] in hub_node_mode_ids
                ):
                    node = _get_key(network, node_id), external_id
                    copies_of_node[node][network_id].append(node_id)
        for (_, external_id), copies in sorted(copies_of_node.items()):
            nodes = sorted(
                (
                    (network_id, node_ids[0])
                    for network_id, node_ids in copies.items()
                ),
                key=self._get_rank_of_copy,
            )
            if self.sea_id not in copies and external_id < FIRST_BORDER_NODE_ID:
                # A hub that joins one network only
                for network_id, node_id in nodes:
                    self.connecting_id_of[network_id][node_id] = None
                continue
            connecting_id = len(self.connecting_nodes)
            for network_id, node_id in nodes:
                self.connecting_id_of[network_id][node_id] = connecting_id
            self.connecting_nodes.append(nodes)
            for network_id, (_, *arrival_node_ids) in copies.items():
                # A route from this region leaves by the edges of the other regions
                others = [node for node in nodes if node[0] != network_id]
                for node_id in arrival_node_ids:
                    connecting_id = len(self.connecting_nodes)
                    self.connecting_id_of[network_id][node_id] = connecting_id
                    origin = network_id, node_id
                    self.connecting_nodes.append([origin, *others])

    def _get_rank_of_copy(self, node):
        """The rank of a region among those that hold a connecting node. The first one gives
        the point and the elevation of the node."""
        network_id, node_id = node
        network = self.networks[network_id]
        edge_ids = self._list_edges(*node)
        if network_id == self.sea_id:
            return 2, 0, 0
        # A one-way road arrives from a region without an edge that leaves the border node
        if not edge_ids:
            return 0, 0, 0
        # A port has the elevation of its closest road, or else of its closest railway
        # (`scgraph.pipelines.steps.step3_elevation`). The roads are the first node mode
        ends = network["edge_destination_node_ids"]
        return 1, *min(
            (network["node_mode_ids"][ends[e]], network["metric_length"][e])
            for e in edge_ids
        )

    def _choose_connectors(self, hub_node_mode_ids, travel_profile_count):
        # The connectors of each region, by hub, node mode and travel profile
        offers = defaultdict(list)
        for network_id, network in enumerate(self.networks[: self.sea_id]):
            modes = network["node_mode_ids"]
            access = array("B", network["edge_travel_profile_access"])
            self.networks[network_id] = {
                **network,
                "edge_travel_profile_access": access,
            }
            ends = network["edge_destination_node_ids"]
            connecting_ids = self.connecting_id_of[network_id]
            for hub_id, connecting_id in connecting_ids.items():
                is_hub = modes[hub_id] in hub_node_mode_ids
                if connecting_id is None or not is_hub:
                    continue
                for edge_id in self._list_edges(network_id, hub_id):
                    junction = network_id, ends[edge_id]
                    # Every node of the junction has the connector to the hub
                    edges = [edge_id]
                    for node_id in self._list_nodes_of_junction(*junction):
                        for back_id in self._list_edges(network_id, node_id):
                            if ends[back_id] == hub_id:
                                edges.append(back_id)
                    offer = network["metric_length"][edge_id], network_id, edges
                    for travel_profile_id in range(travel_profile_count):
                        if access[edge_id] >> travel_profile_id & 1:
                            mode = modes[ends[edge_id]]
                            use = connecting_id, mode, travel_profile_id
                            offers[use].append(offer)
        every_bit = (1 << travel_profile_count) - 1
        for (*_, travel_profile_id), found in offers.items():
            for _, network_id, edges in sorted(found)[1:]:
                access = self.networks[network_id]["edge_travel_profile_access"]
                for edge_id in edges:
                    access[edge_id] &= every_bit & ~(1 << travel_profile_id)

    def _build_connecting_graph(self):
        """Build the graph of the connecting nodes. The inner nodes where their edges go come
        after them, without an edge."""
        given = self.networks[0]
        nodes = [nodes[0] for nodes in self.connecting_nodes]
        graph_id_of = {
            (network_id, node_id): connecting_id
            for network_id, ids in enumerate(self.connecting_id_of)
            for node_id, connecting_id in ids.items()
        }
        columns = defaultdict(list)
        names = network_file.list_arrays_of_entity(given, "edge")
        names.remove("edge_has_reversed_shape")
        shapes = [EdgeShapes(network) for network in self.networks]
        ends, shape_points = columns["edge_destination_node_ids"], []
        columns["edge_first_shape_point_ids"].append(0)
        for connecting_id, sources in enumerate(self.connecting_nodes):
            columns["node_first_edge_ids"].append(len(ends))
            for network_id, node_id in sources:
                for edge_id in self._list_edges(network_id, node_id):
                    network = self.networks[network_id]
                    origin = network_id, node_id
                    node = self._get_destination(network_id, edge_id)
                    if node not in graph_id_of:
                        graph_id_of[node] = len(nodes)
                        nodes.append(node)
                    ends.append(graph_id_of[node])
                    for point in shapes[network_id][node_id].get(node[1], ()):
                        shape_points += point
                    columns["edge_first_shape_point_ids"].append(
                        len(shape_points) // 2
                    )
                    edge = {
                        name: network[name][edge_id] if name in network else 0
                        for name in names
                    }
                    # A sea lane, a flight and their connectors climb nothing
                    if "node_elevations_m" in network:
                        self._add_climb(
                            edge, nodes[connecting_id], origin, node
                        )
                    for name, value in edge.items():
                        columns[name].append(value)
        for name in network_file.list_arrays_of_entity(given, "node"):
            size = 2 if name == "node_points" else 1
            for network_id, node_id in nodes:
                values = self.networks[network_id].get(name) or bytes(
                    node_id + 1
                )
                columns[name] += values[size * node_id : size * (node_id + 1)]
        inner_node_count = len(nodes) - len(self.connecting_nodes)
        columns["node_first_edge_ids"] += [len(ends)] * (inner_node_count + 1)
        self.connecting_graph = {
            name: array(memoryview(given[name]).format, values)
            for name, values in columns.items()
        }
        (self.connecting_graph["shape_points"],) = encode_coordinates(
            [shape_points], "int32"
        )
        self.nodes_of_graph = nodes

    def _add_climb(self, edge, connecting_node, origin, destination):
        """Add to an edge the climb that no region knows.

        Two regions can give two elevations to a border node inside a bridge, because each
        region knows one end of the bridge. Example: the bridge climbs from 10 m to 14 m. The
        region A gives 10 m to its border node, and the region B gives 14 m. A route that
        arrives from A is at 10 m, so its edge in B climbs 4 m more.
        """
        nodes = [origin, connecting_node]
        network_id, node_id = destination
        connecting_id = self.connecting_id_of[network_id].get(node_id)
        if connecting_id is not None:
            nodes += [self.connecting_nodes[connecting_id][0], destination]
        elevations = [
            self.networks[network_id]["node_elevations_m"][node_id]
            for network_id, node_id in nodes
        ]
        if VOID in elevations:  # an edge next to a void climbs nothing
            return
        climb = sum(elevations[::2]) - sum(elevations[1::2])
        change = "gains" if climb > 0 else "losses"
        edge[f"edge_elevation_{change}_dm"] += 10 * abs(climb)
        # 1 permille is 1 m in 1 km
        grade = round(abs(climb) / edge["metric_length"]) if climb else 0
        edge["edge_steepest_grades_permille"] = min(
            65535, edge["edge_steepest_grades_permille"] + grade
        )

    # 4. The components

    def _keep_components(self, travel_profile_count, min_node_count):
        """Choose the components of the whole network. Set the access of each edge, and one
        byte for each node and each edge: 1 for a kept one."""
        self.graphs = [*self.networks[: self.sea_id], self.connecting_graph]
        node_counts = [len(graph["node_mode_ids"]) for graph in self.graphs]
        self.first_global_ids = [*accumulate(node_counts, initial=0)]
        large_graph = {}
        for network_id, graph in enumerate(self.graphs):
            first_id = self.first_global_ids[network_id]
            ids = array(
                "i", range(first_id, first_id + node_counts[network_id])
            )
            access = array("B", graph["edge_travel_profile_access"])
            if network_id == self.sea_id:
                first_inner_id = len(self.connecting_nodes)
                for graph_id in range(first_inner_id, len(ids)):
                    region_id, node_id = self.nodes_of_graph[graph_id]
                    ids[graph_id] = self.first_global_ids[region_id] + node_id
            else:
                first_id = self.first_global_ids[self.sea_id]
                connecting_ids = self.connecting_id_of[network_id]
                for node_id, connecting_id in connecting_ids.items():
                    if connecting_id is not None:
                        ids[node_id] = first_id + connecting_id
                    # The connecting graph has the edges that leave this node
                    for edge_id in self._list_edges(network_id, node_id):
                        access[edge_id] = 0
            ends = map(ids.__getitem__, graph["edge_destination_node_ids"])
            ends = array("i", ends)
            first_edge_id = self.first_edge_ids[-1]
            self.first_edge_ids.append(first_edge_id + len(ends))
            first_edge_ids = map(
                first_edge_id.__add__,
                graph["node_first_edge_ids"][network_id > 0 :],
            )
            for name, values in {
                "first_edge_ids": array("i", first_edge_ids),
                "ends": ends,
                "external_ids": array("q", graph["external_node_ids"]),
                "modes": array("B", graph["node_mode_ids"]),
                "access": access,
            }.items():
                large_graph[name] = self._write_array(f"large_{name}", values)
            ids = self._write_array(f"ids_in_large_graph_{network_id}", ids)
            self.global_ids.append(ids)
        self.access, self.is_node_kept, self.is_edge_kept = (
            keep_components_of_each_travel_profile(
                *large_graph.values(), travel_profile_count, min_node_count
            )
        )

    # 5. The parts

    def _write_part(self, network_id):
        graph, ids = self.graphs[network_id], self.global_ids[network_id]
        edges = slice(*self.first_edge_ids[network_id : network_id + 2])
        keys = array(
            "Q", (_get_key(graph, node_id) for node_id in range(len(ids)))
        )
        # In this order, the edges of each node are sorted by destination id, as in one build
        order = sorted(
            compress(count(), map(self.is_node_kept.__getitem__, ids)),
            key=lambda node_id: keys[node_id] << 32 | ids[node_id],
        )
        part = renumber_nodes(
            {**graph, "edge_travel_profile_access": self.access[edges]},
            order,
            is_edge_kept=self.is_edge_kept[edges],
        )
        shapes = remove_reversed_shapes(
            part["node_first_edge_ids"],
            part["edge_destination_node_ids"],
            part["edge_first_shape_point_ids"],
            part["shape_points"],
        )
        part.update(zip(network_file.SHAPE_ARRAYS, shapes))
        part["keys"] = array("Q", map(keys.__getitem__, order))
        part["global_ids"] = array("i", map(ids.__getitem__, order))
        for name, values in part.items():
            part[name] = self._write_array(f"{name}_{network_id}", values)
        self.parts.append(part)

    # 6 and 7. The merged network

    def _find_runs(self):
        """Return the runs in the order of the network, each as `[part id, first node, last
        node + 1]`, and the new id of each global id."""

        def list_own_nodes(part_id, part):
            first_id, last_id = self.first_global_ids[part_id : part_id + 2]
            ids = part["global_ids"]
            nodes = zip(part["keys"], ids, repeat(part_id), count())
            return (node for node in nodes if first_id <= node[1] < last_id)

        new_ids = array("i", [-1]) * self.first_global_ids[-1]
        runs = []
        own_nodes = heapq.merge(*map(list_own_nodes, count(), self.parts))
        for new_id, (_, global_id, part_id, node_id) in enumerate(own_nodes):
            new_ids[global_id] = new_id
            if runs and runs[-1][::2] == [part_id, node_id]:
                runs[-1][2] += 1
            else:
                runs.append([part_id, node_id, node_id + 1])
        return runs, new_ids

    def _join_parts(self):
        """Write the arrays of the merged network, and return them."""
        runs, new_ids = self._find_runs()
        merged = {}
        for name, values_of_first_part in self.parts[0].items():
            array_format = network_file.get_array_format(name)
            if array_format is None:
                continue
            size = 2 if name in network_file.POINT_ARRAYS else 1
            holds_first_ids = name in _ARRAYS_OF_FIRST_IDS
            next_id = 0  # of the first edge or shape point of the next run
            with open(os.path.join(self.folder, name), "wb") as file:
                for part_id, *ids in runs:
                    part = self.parts[part_id]
                    # The first and the last node, edge or shape point of the run
                    if array_format.entity != "node":
                        ids = [part["node_first_edge_ids"][i] for i in ids]
                    if array_format.entity == "shape_point":
                        first_ids = part["edge_first_shape_point_ids"]
                        ids = [first_ids[i] for i in ids]
                    values = part[name][size * ids[0] : size * ids[1]]
                    if name == "edge_destination_node_ids":
                        values = map(part["global_ids"].__getitem__, values)
                        values = map(new_ids.__getitem__, values)
                        values = array("i", values)
                    elif holds_first_ids:
                        first_id, last_id = (part[name][i] for i in ids)
                        shift = next_id - first_id
                        values = array("i", map(shift.__add__, values))
                        next_id += last_id - first_id
                    file.write(values)
                if holds_first_ids:
                    file.write(array("i", [next_id]))
            merged[name] = self._map_array(name, values_of_first_part.format)
        return merged

    def _write_array(self, name, values):
        """Write values at the end of a file, and return a view of the file."""
        with open(os.path.join(self.folder, name), "ab") as file:
            values.tofile(file)
        return self._map_array(name, values.typecode)

    def _map_array(self, name, typecode):
        with open(os.path.join(self.folder, name), "r+b") as file:
            if not os.fstat(file.fileno()).st_size:  # `mmap` refuses it
                return memoryview(array(typecode))
            return memoryview(mmap.mmap(file.fileno(), 0)).cast(typecode)


def _get_key(network, node_id):
    latitude, longitude = network["node_points"][2 * node_id : 2 * node_id + 2]
    return hilbert_key(
        latitude / UNITS_PER_DEGREE,
        longitude / UNITS_PER_DEGREE,
        network["node_mode_ids"][node_id],
    )
