"""Merge the networks of several regions into one network, region after region.

WHAT IT ANSWERS

`merge_networks` takes the network of each region and one more network, with the sea lanes and
the hubs. It returns the arrays of the network of all the regions. A route of this network has
the length that it has in a network built at once.

WHAT IT READS

The arrays of the network file of each region (`scgraph.pipelines.region_files`). These arrays
are views of a file, so a network does not need to fit in memory. The regions share two kinds
of nodes:

- A "border node" is in the middle of a road that crosses a border. Its external id is
  `FIRST_BORDER_NODE_ID` or more, and the two regions give it the same id. In the network of a
  region, the road ends there.
- A "hub" is a port, an airport or a rail terminal. A region holds each hub near its roads,
  with the connectors from the hub to its roads and to its railways.

Any other node is an "inner node" of one region.

HOW THE DATA IS STORED

The merge makes one "part" for each region, and one more part.

- The part of a region holds its inner nodes, and the edges that leave them.
- The "connecting part" holds the border nodes, the hubs and the sea nodes, once each, and the
  edges that leave them.

Example: the way 7 joins the node 2 of the region A to the node 3 of the region B, and the
border node b is in its middle. The part A holds the edge 2 -> b, the part B holds the edge
3 -> b, and the connecting part holds the edges b -> 2 and b -> 3.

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
        folder: An empty folder for the arrays of the merge. They take about 2.4 times
            the space of the networks.

    Returns:
        The arrays of the merged network, as views of files in `folder`.
    """
    merge = _Merge([*networks, sea_network], folder)
    merge._list_connecting_nodes(set(hub_node_mode_ids))
    merge._choose_connectors(set(hub_node_mode_ids), travel_profile_count)
    merge._build_connecting_graph()
    merge._keep_components(travel_profile_count, min_node_count_of_component)
    for q in range(len(networks) + 1):
        merge._write_part(q)
    return merge._join_parts()


class _Merge:
    """The state of one merge.

    A node is `(q, u)`: the node `u` of the network `q`. The network `q` is the region `q`, or
    the sea network, which comes last. The connecting part has the id of the sea network.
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
        # The global id of each node of each graph, and the arrays of each part
        self.global_ids, self.parts = [], []

    def _list_edges(self, q, u):
        first_edge_ids = self.networks[q]["node_first_edge_ids"]
        return range(first_edge_ids[u], first_edge_ids[u + 1])

    def _get_destination(self, q, e):
        return q, self.networks[q]["edge_destination_node_ids"][e]

    def _list_nodes_of_junction(self, q, u):
        """The nodes with the external id of `u`, from `u`, the first of them
        (`scgraph.network_model.turn_restrictions`)."""
        ids = self.networks[q]["external_node_ids"]
        return takewhile(lambda v: ids[v] == ids[u], range(u, len(ids)))

    # 1 to 3. The connecting nodes, their connectors, and the graph of their edges

    def _list_connecting_nodes(self, hub_node_mode_ids):
        copies_of_node = defaultdict(lambda: defaultdict(list))
        for q, network in enumerate(self.networks):
            for u, external_id in enumerate(network["external_node_ids"]):
                if (
                    q == self.sea_id
                    or external_id >= FIRST_BORDER_NODE_ID
                    or network["node_mode_ids"][u] in hub_node_mode_ids
                ):
                    node = _get_key(network, u), external_id
                    copies_of_node[node][q].append(u)
        for (_, external_id), copies in sorted(copies_of_node.items()):
            # A region comes before the sea network, and a region without an edge that leaves
            # the node comes first: a one-way road arrives from there
            nodes = sorted(
                ((q, node_ids[0]) for q, node_ids in copies.items()),
                key=lambda n: (n[0] == self.sea_id, bool(self._list_edges(*n))),
            )
            if self.sea_id not in copies and external_id < FIRST_BORDER_NODE_ID:
                # A hub that joins one network only
                for q, u in nodes:
                    self.connecting_id_of[q][u] = None
                continue
            for q, u in nodes:
                self.connecting_id_of[q][u] = len(self.connecting_nodes)
            self.connecting_nodes.append(nodes)
            for q, (_, *arrival_node_ids) in copies.items():
                # A route from the region `q` leaves by the edges of the other regions
                others = [node for node in nodes if node[0] != q]
                for u in arrival_node_ids:
                    self.connecting_id_of[q][u] = len(self.connecting_nodes)
                    self.connecting_nodes.append([(q, u), *others])

    def _choose_connectors(self, hub_node_mode_ids, travel_profile_count):
        # The connectors of each region, by hub, node mode and travel profile
        offers = defaultdict(list)
        for q, network in enumerate(self.networks[: self.sea_id]):
            modes = network["node_mode_ids"]
            access = array("B", network["edge_travel_profile_access"])
            self.networks[q] = {**network, "edge_travel_profile_access": access}
            for u, i in self.connecting_id_of[q].items():
                if i is None or modes[u] not in hub_node_mode_ids:
                    continue
                for e in self._list_edges(q, u):
                    _, v = self._get_destination(q, e)
                    # Every node of the junction has the connector to the hub
                    edges = [e]
                    for w in self._list_nodes_of_junction(q, v):
                        for k in self._list_edges(q, w):
                            if self._get_destination(q, k) == (q, u):
                                edges.append(k)
                    offer = network["metric_length"][e], q, edges
                    for travel_profile_id in range(travel_profile_count):
                        if access[e] >> travel_profile_id & 1:
                            use = i, modes[v], travel_profile_id
                            offers[use].append(offer)
        every_bit = (1 << travel_profile_count) - 1
        for (*_, travel_profile_id), found in offers.items():
            for _, q, edges in sorted(found)[1:]:
                access = self.networks[q]["edge_travel_profile_access"]
                for e in edges:
                    access[e] &= every_bit & ~(1 << travel_profile_id)

    def _build_connecting_graph(self):
        """Build the graph of the connecting nodes. The inner nodes where their edges go come
        after them, without an edge."""
        given = self.networks[0]
        nodes = [nodes[0] for nodes in self.connecting_nodes]
        graph_id_of = {
            (q, u): i
            for q, ids in enumerate(self.connecting_id_of)
            for u, i in ids.items()
        }
        columns = defaultdict(list)
        names = network_file.list_arrays_of_entity(given, "edge")
        names.remove("edge_has_reversed_shape")
        shapes = [EdgeShapes(network) for network in self.networks]
        ends, shape_points = columns["edge_destination_node_ids"], []
        columns["edge_first_shape_point_ids"].append(0)
        for i, sources in enumerate(self.connecting_nodes):
            columns["node_first_edge_ids"].append(len(ends))
            for q, u in sources:
                for e in self._list_edges(q, u):
                    network = self.networks[q]
                    node = self._get_destination(q, e)
                    if node not in graph_id_of:
                        graph_id_of[node] = len(nodes)
                        nodes.append(node)
                    ends.append(graph_id_of[node])
                    for point in shapes[q][u].get(node[1], ()):
                        shape_points += point
                    columns["edge_first_shape_point_ids"].append(
                        len(shape_points) // 2
                    )
                    edge = {
                        name: network[name][e] if name in network else 0
                        for name in names
                    }
                    # A sea lane, a flight and their connectors climb nothing
                    if "node_elevations_m" in given and q != self.sea_id:
                        self._add_climb(edge, nodes[i], (q, u), node)
                    for name, value in edge.items():
                        columns[name].append(value)
        for name in network_file.list_arrays_of_entity(given, "node"):
            size = 2 if name == "node_points" else 1
            for q, u in nodes:
                values = self.networks[q].get(name) or bytes(u + 1)
                columns[name] += values[size * u : size * (u + 1)]
        inner_node_count = len(nodes) - len(self.connecting_nodes)
        columns["node_first_edge_ids"] += [len(ends)] * (inner_node_count + 1)
        self.connecting_graph = {
            name: array(memoryview(given[name]).format, values)
            for name, values in columns.items()
        }
        (self.connecting_graph["shape_points"],) = encode_coordinates(
            [shape_points], "int32"
        )
        # The node of a network for each node of the graph
        self.nodes_of_graph = nodes

    def _get_elevation(self, node):
        q, u = node
        return self.networks[q]["node_elevations_m"][u]

    def _add_climb(self, edge, connecting_node, origin, destination):
        """Add to an edge the climb that no region knows.

        Two regions can give two elevations to a border node inside a bridge, because each
        region knows one end of the bridge. Example: the bridge climbs from 10 m to 14 m. The
        region A gives 10 m to its border node, and the region B gives 14 m. A route that
        arrives from A is at 10 m, so its edge in B climbs 4 m more.
        """
        climb = self._get_elevation(origin)
        climb -= self._get_elevation(connecting_node)
        j = self.connecting_id_of[destination[0]].get(destination[1])
        if j is not None:
            climb += self._get_elevation(self.connecting_nodes[j][0])
            climb -= self._get_elevation(destination)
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
        # The global id of the first node of each graph
        self.first_global_ids = [*accumulate(node_counts, initial=0)]
        self.first_edge_ids = [0]  # of each graph in the large graph
        large_graph = {}
        for q, graph in enumerate(self.graphs):
            ids = array("i", range(*self.first_global_ids[q : q + 2]))
            access = array("B", graph["edge_travel_profile_access"])
            if q == self.sea_id:
                for i in range(len(self.connecting_nodes), len(ids)):
                    p, u = self.nodes_of_graph[i]
                    ids[i] = self.first_global_ids[p] + u
            else:
                for u, i in self.connecting_id_of[q].items():
                    if i is not None:
                        ids[u] = self.first_global_ids[self.sea_id] + i
                    # The connecting graph has the edges that leave this node
                    for e in self._list_edges(q, u):
                        access[e] = 0
            ends = map(ids.__getitem__, graph["edge_destination_node_ids"])
            ends = array("i", ends)
            first_edge_id = self.first_edge_ids[-1]
            self.first_edge_ids.append(first_edge_id + len(ends))
            first_edge_ids = map(
                first_edge_id.__add__, graph["node_first_edge_ids"][q > 0 :]
            )
            for name, values in {
                "first_edge_ids": array("i", first_edge_ids),
                "ends": ends,
                "external_ids": array("q", graph["external_node_ids"]),
                "modes": array("B", graph["node_mode_ids"]),
                "access": access,
            }.items():
                large_graph[name] = self._write_array(f"large_{name}", values)
            ids = self._write_array(f"ids_in_large_graph_{q}", ids)
            self.global_ids.append(ids)
        self.access, self.is_node_kept, self.is_edge_kept = (
            keep_components_of_each_travel_profile(
                *large_graph.values(), travel_profile_count, min_node_count
            )
        )

    # 5. The parts

    def _write_part(self, q):
        graph, ids = self.graphs[q], self.global_ids[q]
        edges = slice(*self.first_edge_ids[q : q + 2])
        keys = array("Q", (_get_key(graph, u) for u in range(len(ids))))
        # In this order, the edges of each node are sorted by destination id, as in one build
        order = sorted(
            compress(count(), map(self.is_node_kept.__getitem__, ids)),
            key=lambda u: keys[u] << 32 | ids[u],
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
            part[name] = self._write_array(f"{name}_{q}", values)
        self.parts.append(part)

    # 6 and 7. The merged network

    def _find_runs(self):
        """Return the runs in the order of the network, each as `[part id, first node, last
        node + 1]`, and the new id of each global id."""

        def list_own_nodes(q, part):
            first_id, last_id = self.first_global_ids[q : q + 2]
            ids = part["global_ids"]
            nodes = zip(part["keys"], ids, repeat(q), count())
            return (node for node in nodes if first_id <= node[1] < last_id)

        new_ids = array("i", [-1]) * self.first_global_ids[-1]
        runs = []
        own_nodes = heapq.merge(*map(list_own_nodes, count(), self.parts))
        for new_id, (_, global_id, q, u) in enumerate(own_nodes):
            new_ids[global_id] = new_id
            if runs and runs[-1][::2] == [q, u]:
                runs[-1][2] += 1
            else:
                runs.append([q, u, u + 1])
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
