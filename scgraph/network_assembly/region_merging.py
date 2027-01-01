"""Merge the networks of several regions into one network.

WHICH PROBLEM IT SOLVES

A build holds the whole graph of its network in memory. The streets of a continent do not fit
there. So `scgraph.pipelines.region_files` builds one smaller network for each region, and
writes it to a file. `merge_networks` turns these files into the network of all the regions. It
reads the files from the disk, and writes its own large arrays to the disk too. So it needs less
memory than one build of everything.

A route of the merged network has the length that it has in one build of everything. The
docstring of `scgraph.pipelines.region_files` lists the exceptions (*What differs from one
build*).

THE EXAMPLE OF THIS DOCSTRING

A region is a part of the world that has its own OpenStreetMap file, such as a country
(`scgraph.pipelines.region_files` says more). Here are two regions, `west` and `east`. A road and
a ferry cross their border:

          west            |            east

        1 ~ ~ ~ ~ ~ ~ ~ ~ b8 ~ ~ ~ ~ ~ ~ ~ ~ 4        way 8: a ferry from 1 to 4
        |                 |                  |
        | way 5           |                  | way 9
        |                 |                  |
        2 --------------- b7 --------------- 3        way 7: a road from 2 to 3

The roads of the ways 5 and 9 are 1.1 km long. The ways 7 and 8 are 2.2 km long. OpenStreetMap
has the nodes 1 to 4 only. A "border node" is a node that the build adds where a road crosses the
border of a region, here b7. A ferry gets one too, here b8. The way is cut there, in its middle
(`scgraph.sources.osm.region_cut`), so each half is 1.1 km long.

WHAT IT READS

The arrays of the file of each region. The arrays stay on the disk, and a read brings only the
needed values into memory. Most nodes are in one file. They are the "inner nodes" of their
region: 1 and 2 in `west`, 3 and 4 in `east`. Two kinds of nodes can be in several files:

- A border node. Each region has one half of the road, which ends at the border node. The two
  files give the same external id to this node, `FIRST_BORDER_NODE_ID` or more. So the merge
  recognizes it.
- A "hub": a port, an airport or a rail terminal. A region has each hub that is near its roads,
  with its "connectors": the edges that join the hub to a road or to a railway. A port near a
  border can be in the files of both regions.

One more network comes with the regions: the sea lanes, the flights and the hubs. They belong to
no region. A ferry is not a sea lane. It is a way of OpenStreetMap, as a road is, so the files of
the regions hold it.

The border nodes, the hubs and the nodes of the sea lanes are the "connecting nodes". A route
goes from one region to another only through them.

WHY A BORDER NODE BECOMES SEVERAL NODES

A route that arrives at b7 must go on along the road. It must not turn back there: b7 is a point
in the middle of a road, and no driver knows that a border of a build is there. A search
remembers only the node where it is, not where it comes from. So the merged network has three
nodes at the place of b7, as at a junction with a turn restriction
(`scgraph.network_model.turn_restrictions`):

| Node      | Who uses it                               | Edges that leave it |
|-----------|-------------------------------------------|---------------------|
| `b7`      | a route that starts at this place         | to 2 and to 3       |
| `b7_west` | a route that arrives from the west, by 2  | to 3                |
| `b7_east` | a route that arrives from the east, by 3  | to 2                |

The file of a region already has two of them. In `west`, the edge from 2 goes to `b7_west`, and
no edge leaves `b7_west`, because the road goes on in the other file. The node `b7` has the edge
to 2. The merge gives to `b7_west` the edge to 3, which it finds at the node `b7` of `east`.

HOW THE DATA IS STORED

A node keeps its edges beside it, and the edges of a connecting node come from several files. So
the merge divides the network into "sections". There is one section for each region, and one
more, the "connecting section":

| Section    | Its nodes              | The edges that leave them             |
|------------|------------------------|---------------------------------------|
| `west`     | 1, 2                   | 1-2, 2-1, 1-b8_west, 2-b7_west        |
| `east`     | 3, 4                   | 3-4, 4-3, 3-b7_east, 4-b8_east        |
| connecting | b7, b7_east, b7_west,  | b7-2, b7-3, b7_east-2, b7_west-3,     |
|            | b8, b8_east, b8_west   | b8-1, b8-4, b8_east-1, b8_west-4      |

An edge can go to a node of another section, as 2-b7_west. So a section also has a number for
each node where its edges go. Such a node is an "outside node": the section holds no edge that
leaves it.

HOW A MERGE RUNS

1. List the connecting nodes, and where their copies are in the files
   (`_list_connecting_nodes`).
2. Choose the connectors of each hub (`_choose_connectors`). Example: a port is 3 km from a road
   of `west`, and 5 km from a road of `east`. Each file has a connector for the port. One build
   would join the port to the closest road only. So the merge keeps the shortest connector, for
   each travel profile and for each node mode (road or rail).
3. Build the graph of the edges that leave the connecting nodes (`_build_connecting_graph`).
4. Choose the strongly connected components to keep (`_keep_components`). In such a component,
   every node can reach every other node. A component can go through several regions, so the
   merge must look at the whole network. It writes the graphs of the regions, then the
   connecting graph, one after the other in one "large graph" on the disk. The "global id" of a
   node is its id in the large graph. Example: the file of `east` comes first and has 6 nodes.
   So the first node of the file of `west` has the global id 6.
5. For each section, keep the nodes and the edges of these components, and write the section to
   the disk (`_write_section`).
6. Give each node its id in the merged network (`_find_runs`). The nodes of a network file are
   sorted by their Hilbert key, a number that is close for two places that are close. Each section
   is already sorted. So the merge only has to interleave the sections. A "run" is a row of nodes
   that follow each other both in a section and in the merged network. The example has four runs:

   | Run                  | Section    | Ids in the merged network |
   |----------------------|------------|---------------------------|
   | 1, 2                 | `west`     | 0, 1                      |
   | b7, b7_east, b7_west | connecting | 2, 3, 4                   |
   | 3, 4                 | `east`     | 5, 6                      |
   | b8, b8_east, b8_west | connecting | 7, 8, 9                   |

7. For each array of the file, copy the values run after run, with the new ids
   (`_join_sections`).

WHY THE RESULT IS RIGHT

- No edge is lost, and no edge is there twice. Each edge leaves one node, and this node is in
  one section.
- The lengths are right. One build has the edge 2-3, of 2.2 km. The merged network has the route
  2, b7_west, 3, of 1.1 + 1.1 = 2.2 km.
- No new route appears. From `b7_west`, a route can only go to 3, as on the road itself.
- No road is lost because its region is small. The components are those of the whole network. So
  a road of `west` that only a road of `east` joins to the rest stays.

WHY THE ORDER OF THE BUILDS DOES NOT CHANGE THE RESULT

The caller gives the regions in the order of their names. Two nodes with the same Hilbert key
are in the order of their global ids.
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

# These arrays hold, for each node or each edge, the id of its first edge or of its first shape
# point. They have one more value at the end: the count of the edges or of the shape points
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
        sea_network: The network that belongs to no region, with the same arrays. It holds the
            sea lanes, the flights, every hub of the merged network, and the connectors
            between the hubs and the sea lanes. It has no elevations: a sea node is at 0 m,
            and the file of a region gives the elevation of a hub.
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
    merge._give_distinct_ids_to_added_nodes()
    merge._list_connecting_nodes(set(hub_node_mode_ids))
    merge._choose_connectors(set(hub_node_mode_ids), travel_profile_count)
    merge._build_connecting_graph()
    merge._keep_components(travel_profile_count, min_node_count_of_component)
    for network_id in range(len(networks) + 1):
        merge._write_section(network_id)
    return merge._join_sections()


class _Merge:
    """The state of one merge.

    A network is a region, or the network of the sea lanes, which comes last. Its id is its
    index in `networks`. The code names a node by the pair `(network_id, node_id)`, because each
    network counts its nodes from 0. The connecting section has the id of the network of the sea
    lanes, `sea_id`.

    The examples in the comments below are those of the module docstring. The regions are in the
    order of their names: 0 is `east` and 1 is `west`. In the file of `east`, `b7` is the node 0
    and `b7_east` the node 1. In the file of `west`, `b7` is the node 2 and `b7_west` the node 3.
    """

    def __init__(self, networks, folder):
        self.networks, self.folder = networks, folder
        self.sea_id = len(networks) - 1
        # For each connecting node, the nodes of the networks whose edges it takes. The first of
        # them also gives its point and its elevation. Example:
        #   b7       [(0, 0), (1, 2)]   the edges of b7 in `east` and in `west`
        #   b7_east  [(0, 1), (1, 2)]   `b7_east` has no edge, so the edges of b7 in `west`
        #   b7_west  [(1, 3), (0, 0)]   `b7_west` has no edge, so the edges of b7 in `east`
        self.copies_of_each_connecting_node = []
        # For each network, {node id: index in the list above}. The value is None for a hub that
        # the merged network does not keep. Example for b7 and b7_east in `east`: {0: 0, 1: 1}
        self.connecting_node_id_of = [{} for _ in networks]
        # The graph of the edges that leave the connecting nodes. Its nodes are the connecting
        # nodes, then the inner nodes where these edges go. The list gives the
        # (network_id, node_id) of each of its nodes
        self.connecting_graph, self.network_nodes_of_connecting_graph = {}, []
        # The graph of each section: the regions, then the connecting graph. They follow each
        # other in the large graph. The two lists give the id of the first node and of the first
        # edge of each graph there
        (
            self.graph_of_each_section,
            self.first_global_id_of_each_graph,
            self.first_edge_id_of_each_graph,
        ) = ([], [], [0])
        # For the edges and the nodes of the large graph: the travel profile access of each
        # edge, and one byte for each node and each edge, 1 when the merged network keeps it
        self.access_of_each_edge = self.is_node_kept = self.is_edge_kept = None
        # For each graph, the global id of each of its nodes. Then the arrays of each section
        self.global_ids_of_each_graph, self.sections = [], []

    def _give_distinct_ids_to_added_nodes(self):
        """Change the external ids below zero, so that two regions never have the same one.

        A build sometimes adds a node that OpenStreetMap does not have, for example in the
        middle of a road. It gives these nodes the external ids -1, -2... So the id -1 is one
        place in `east` and another place in `west`. Example: the lowest id of `east` is -2. The
        ids -1 and -2 of `west` become -3 and -4."""
        lowest_id = 0
        for network_id, network in enumerate(self.networks):
            external_ids = array(
                "q",
                (
                    external_id + lowest_id if external_id < 0 else external_id
                    for external_id in network["external_node_ids"]
                ),
            )
            lowest_id = min(lowest_id, min(external_ids, default=0))
            external_ids = self._write_array(
                f"external_ids_{network_id}", external_ids
            )
            self.networks[network_id] = {
                **network,
                "external_node_ids": external_ids,
            }

    def _list_edges(self, network_id, node_id):
        """The ids of the edges that leave a node."""
        first_edge_ids = self.networks[network_id]["node_first_edge_ids"]
        return range(first_edge_ids[node_id], first_edge_ids[node_id + 1])

    def _get_destination(self, network_id, edge_id):
        """The node where an edge goes, as `(network_id, node_id)`."""
        destination_ids = self.networks[network_id]["edge_destination_node_ids"]
        return network_id, destination_ids[edge_id]

    def _list_nodes_of_junction(self, network_id, node_id):
        """The ids of the nodes of a junction, from its first node `node_id`. A junction with a
        turn restriction has several nodes. They follow each other, and they have the same
        external id (`scgraph.network_model.turn_restrictions`)."""
        external_ids = self.networks[network_id]["external_node_ids"]
        next_ids = range(node_id, len(external_ids))
        return takewhile(
            lambda next_id: external_ids[next_id] == external_ids[node_id],
            next_ids,
        )

    # 1 to 3. The connecting nodes, their connectors, and the graph of their edges

    def _list_connecting_nodes(self, hub_node_mode_ids):
        # {place: {network_id: [node id, ...]}}. Two nodes of two files are at one place when
        # they have the same key and the same external id. Example for b7: {0: [0, 1], 1: [2, 3]}
        node_ids_of_each_place = defaultdict(lambda: defaultdict(list))
        for network_id, network in enumerate(self.networks):
            for node_id, external_id in enumerate(network["external_node_ids"]):
                if (
                    network_id == self.sea_id
                    or external_id >= FIRST_BORDER_NODE_ID
                    or network["node_mode_ids"][node_id] in hub_node_mode_ids
                ):
                    place = _get_hilbert_key(network, node_id), external_id
                    node_ids_of_each_place[place][network_id].append(node_id)
        for (_, external_id), node_ids_by_network in sorted(
            node_ids_of_each_place.items()
        ):
            # The first node of the place in each network: a route can start there
            copies = sorted(
                (
                    (network_id, node_ids[0])
                    for network_id, node_ids in node_ids_by_network.items()
                ),
                key=self._get_rank_of_copy,
            )
            if (
                self.sea_id not in node_ids_by_network
                and external_id < FIRST_BORDER_NODE_ID
            ):
                # A hub is useful when it joins two networks, and the network of the sea lanes
                # holds all the useful hubs. This one is not there: it joins a road to nothing
                for network_id, node_id in copies:
                    self.connecting_node_id_of[network_id][node_id] = None
                continue
            connecting_node_id = len(self.copies_of_each_connecting_node)
            for network_id, node_id in copies:
                self.connecting_node_id_of[network_id][
                    node_id
                ] = connecting_node_id
            self.copies_of_each_connecting_node.append(copies)
            # The other nodes of a border node, such as `b7_west`: a route arrives there from
            # one region, and goes on by the edges of the other regions
            for network_id, (
                _,
                *arrival_node_ids,
            ) in node_ids_by_network.items():
                copies_in_other_networks = [
                    copy for copy in copies if copy[0] != network_id
                ]
                for node_id in arrival_node_ids:
                    connecting_node_id = len(
                        self.copies_of_each_connecting_node
                    )
                    self.connecting_node_id_of[network_id][
                        node_id
                    ] = connecting_node_id
                    arrival_node = network_id, node_id
                    self.copies_of_each_connecting_node.append(
                        [arrival_node, *copies_in_other_networks]
                    )

    def _get_rank_of_copy(self, copy):
        """Return a key that sorts the copies of a connecting node. The first copy gives the
        point and the elevation of the node.

        The files can give two elevations to one place, and only one of them stays. Then the
        climb of some edges is wrong. `_add_climb` corrects the edges that leave the connecting
        node, but not the edges that arrive there. So the first copy is the one where the
        arriving edges have the right climb:

        - first, a copy that no edge leaves. Example: a one-way road goes from `west` to `east`.
          In `west`, an edge arrives at the border node and no edge leaves it.
        - then, the copy with the closest road, or else with the closest railway. A port has the
          elevation of its closest road (`scgraph.pipelines.steps.step3_elevation`).
        - last, the copy in the network of the sea lanes, which has no elevation.
        """
        network_id, node_id = copy
        network = self.networks[network_id]
        edge_ids = self._list_edges(*copy)
        if network_id == self.sea_id:
            return 2, 0, 0
        if not edge_ids:
            return 0, 0, 0
        destination_ids = network["edge_destination_node_ids"]
        # The road is the node mode 0, so it comes before the railway
        return 1, *min(
            (
                network["node_mode_ids"][destination_ids[edge_id]],
                network["metric_length"][edge_id],
            )
            for edge_id in edge_ids
        )

    def _choose_connectors(self, hub_node_mode_ids, travel_profile_count):
        """Close the connectors that one build would not have (step 2 of the module docstring).

        The function changes the travel profile access of an edge, which has one bit for each
        travel profile that may take it. Example: the port has a connector of 3.6 km in `west`
        and another of 6 km in `east`, both for cars and bikes. The one of `east` loses the two
        bits, so no travel profile may take it. `_keep_components` then drops it.
        """
        # (hub, node mode, travel profile) -> the connectors of all the regions for this use,
        # as (km, network id, ids of the edges of the connector in both directions)
        connectors_for_each_use = defaultdict(list)
        for network_id, network in enumerate(self.networks[: self.sea_id]):
            node_mode_ids = network["node_mode_ids"]
            # A copy in memory, because the array of the file cannot change
            access = array("B", network["edge_travel_profile_access"])
            self.networks[network_id] = {
                **network,
                "edge_travel_profile_access": access,
            }
            destination_ids = network["edge_destination_node_ids"]
            connecting_node_ids = self.connecting_node_id_of[network_id]
            for hub_id, connecting_node_id in connecting_node_ids.items():
                is_hub = node_mode_ids[hub_id] in hub_node_mode_ids
                if connecting_node_id is None or not is_hub:
                    continue
                for edge_id in self._list_edges(network_id, hub_id):
                    junction = network_id, destination_ids[edge_id]
                    # The hub has one edge to the junction. In the other direction, each node
                    # of the junction has an edge to the hub
                    edge_ids = [edge_id]
                    for node_id in self._list_nodes_of_junction(*junction):
                        for edge_id_to_hub in self._list_edges(
                            network_id, node_id
                        ):
                            if destination_ids[edge_id_to_hub] == hub_id:
                                edge_ids.append(edge_id_to_hub)
                    connector = (
                        network["metric_length"][edge_id],
                        network_id,
                        edge_ids,
                    )
                    for travel_profile_id in range(travel_profile_count):
                        if access[edge_id] >> travel_profile_id & 1:
                            node_mode_id = node_mode_ids[
                                destination_ids[edge_id]
                            ]
                            use = (
                                connecting_node_id,
                                node_mode_id,
                                travel_profile_id,
                            )
                            connectors_for_each_use[use].append(connector)
        access_of_every_profile = (1 << travel_profile_count) - 1
        for (
            *_,
            travel_profile_id,
        ), connectors in connectors_for_each_use.items():
            # Every connector of this use, except the shortest one
            for _, network_id, edge_ids in sorted(connectors)[1:]:
                access = self.networks[network_id]["edge_travel_profile_access"]
                for edge_id in edge_ids:
                    access[edge_id] &= access_of_every_profile & ~(
                        1 << travel_profile_id
                    )

    def _build_connecting_graph(self):
        """Build the graph of the edges that leave the connecting nodes (step 3).

        The nodes of this graph are the connecting nodes, then the inner nodes where their edges
        go. Example: b7, b7_east, b7_west, b8, b8_east, b8_west, then 3, 2, 4 and 1. The graph
        has no edge that leaves an inner node: the section of its region holds these edges.
        """
        # The files of all the regions have the same arrays, so the first one gives their names
        # and their types
        first_region = self.networks[0]
        network_nodes = [
            copies[0] for copies in self.copies_of_each_connecting_node
        ]
        id_in_connecting_graph_of = {
            (network_id, node_id): connecting_node_id
            for network_id, connecting_node_ids in enumerate(
                self.connecting_node_id_of
            )
            for node_id, connecting_node_id in connecting_node_ids.items()
        }
        values_of_each_array = defaultdict(list)
        names_of_edge_arrays = network_file.list_arrays_of_entity(
            first_region, "edge"
        )
        # Each edge gets its own shape below, so no edge needs the shape of its reverse edge
        names_of_edge_arrays.remove("edge_has_reversed_shape")
        shapes = [EdgeShapes(network) for network in self.networks]
        destination_ids, shape_points = (
            values_of_each_array["edge_destination_node_ids"],
            [],
        )
        values_of_each_array["edge_first_shape_point_ids"].append(0)
        for connecting_node_id, copies in enumerate(
            self.copies_of_each_connecting_node
        ):
            values_of_each_array["node_first_edge_ids"].append(
                len(destination_ids)
            )
            for network_id, node_id in copies:
                for edge_id in self._list_edges(network_id, node_id):
                    network = self.networks[network_id]
                    origin = network_id, node_id
                    destination = self._get_destination(network_id, edge_id)
                    if destination not in id_in_connecting_graph_of:
                        id_in_connecting_graph_of[destination] = len(
                            network_nodes
                        )
                        network_nodes.append(destination)
                    destination_ids.append(
                        id_in_connecting_graph_of[destination]
                    )
                    for point in shapes[network_id][node_id].get(
                        destination[1], ()
                    ):
                        shape_points += point
                    values_of_each_array["edge_first_shape_point_ids"].append(
                        len(shape_points) // 2
                    )
                    edge = {
                        name: network[name][edge_id] if name in network else 0
                        for name in names_of_edge_arrays
                    }
                    # The network of the sea lanes has no elevations: a sea lane, a flight and
                    # the connector of a port to the sea climb nothing
                    if "node_elevations_m" in network:
                        self._add_climb(
                            edge,
                            network_nodes[connecting_node_id],
                            origin,
                            destination,
                        )
                    for name, value in edge.items():
                        values_of_each_array[name].append(value)
        for name in network_file.list_arrays_of_entity(first_region, "node"):
            values_per_node = 2 if name == "node_points" else 1
            for network_id, node_id in network_nodes:
                # The network of the sea lanes has no elevations: its nodes get 0
                values = self.networks[network_id].get(name) or bytes(
                    node_id + 1
                )
                values_of_each_array[name] += values[
                    values_per_node * node_id : values_per_node * (node_id + 1)
                ]
        inner_node_count = len(network_nodes) - len(
            self.copies_of_each_connecting_node
        )
        # No edge leaves an inner node here, so each of them has the same value
        values_of_each_array["node_first_edge_ids"] += [
            len(destination_ids)
        ] * (inner_node_count + 1)
        self.connecting_graph = {
            name: array(memoryview(first_region[name]).format, values)
            for name, values in values_of_each_array.items()
        }
        (self.connecting_graph["shape_points"],) = encode_coordinates(
            [shape_points], "int32"
        )
        self.network_nodes_of_connecting_graph = network_nodes

    def _add_climb(self, edge, connecting_node, origin, destination):
        """Correct the climb of an edge that leaves a connecting node, when two files give two
        elevations to this node.

        Example: a bridge crosses the border. Its west end is at 10 m and its east end at 14 m.
        The elevation of a bridge comes from its ends, and each region knows one end only. So
        b7 is at 10 m in the file of `west`, and at 14 m in the file of `east`. In both files,
        the half of the bridge climbs nothing.

        A route from the west arrives at `b7_west`, which has the elevation of `west`, 10 m. The
        edge from `b7_west` to 3 comes from the file of `east`, where it starts at 14 m. So it
        must climb 14 - 10 = 4 m more. The whole bridge then climbs 4 m, as in one build.

        The destination can be a connecting node too, for example when a road crosses two
        borders. Its two elevations then give a second correction, in the same way.

        Args:
            edge: The values of the edge, by the name of their array. The function changes the
                gain, the loss and the steepest grade.
            connecting_node: The node that gives the elevation of the connecting node, as
                `(network_id, node_id)`. In the example, `b7_west` in the file of `west`.
            origin: The node that the edge leaves in its file. In the example, `b7` in the file
                of `east`.
            destination: The node where the edge goes in its file, here 3."""
        nodes = [origin, connecting_node]
        network_id, node_id = destination
        connecting_node_id = self.connecting_node_id_of[network_id].get(node_id)
        if connecting_node_id is not None:
            nodes += [
                self.copies_of_each_connecting_node[connecting_node_id][0],
                destination,
            ]
        elevations = [
            self.networks[network_id]["node_elevations_m"][node_id]
            for network_id, node_id in nodes
        ]
        # VOID is the elevation of a node that no elevation tile knows. An edge next to such a
        # node climbs nothing, as in one build
        if VOID in elevations:
            return
        # origin - connecting node, and the same difference at the destination: 14 - 10 = 4
        climb = sum(elevations[::2]) - sum(elevations[1::2])
        change = "gains" if climb > 0 else "losses"
        edge[f"edge_elevation_{change}_dm"] += 10 * abs(climb)
        # A permille is 1 m of climb for 1 km, so m / km gives permille
        grade = round(abs(climb) / edge["metric_length"]) if climb else 0
        edge["edge_steepest_grades_permille"] = min(
            65535, edge["edge_steepest_grades_permille"] + grade
        )

    # 4. The components

    def _keep_components(self, travel_profile_count, min_node_count):
        """Write the large graph, and choose the nodes and the edges that the merged network
        keeps (step 4)."""
        self.graph_of_each_section = [
            *self.networks[: self.sea_id],
            self.connecting_graph,
        ]
        node_counts = [
            len(graph["node_mode_ids"]) for graph in self.graph_of_each_section
        ]
        # Example: 6 nodes in `east` and 6 in `west` give [0, 6, 12, ...]
        self.first_global_id_of_each_graph = [
            *accumulate(node_counts, initial=0)
        ]
        large_graph = {}
        for network_id, graph in enumerate(self.graph_of_each_section):
            first_global_id = self.first_global_id_of_each_graph[network_id]
            global_ids = array(
                "i",
                range(
                    first_global_id, first_global_id + node_counts[network_id]
                ),
            )
            access = array("B", graph["edge_travel_profile_access"])
            # A node that is in two graphs must have one global id. So an inner node takes the
            # one of its region, and a connecting node the one of the connecting graph
            if network_id == self.sea_id:
                first_inner_id = len(self.copies_of_each_connecting_node)
                for id_in_connecting_graph in range(
                    first_inner_id, len(global_ids)
                ):
                    region_id, node_id = self.network_nodes_of_connecting_graph[
                        id_in_connecting_graph
                    ]
                    global_ids[id_in_connecting_graph] = (
                        self.first_global_id_of_each_graph[region_id] + node_id
                    )
            else:
                first_global_id = self.first_global_id_of_each_graph[
                    self.sea_id
                ]
                connecting_node_ids = self.connecting_node_id_of[network_id]
                for node_id, connecting_node_id in connecting_node_ids.items():
                    if connecting_node_id is not None:
                        global_ids[node_id] = (
                            first_global_id + connecting_node_id
                        )
                    # The connecting graph already has the edges that leave this node. An
                    # access of 0 closes the copies of the region to every travel profile, so
                    # the merged network does not keep them
                    for edge_id in self._list_edges(network_id, node_id):
                        access[edge_id] = 0
            destination_ids = map(
                global_ids.__getitem__, graph["edge_destination_node_ids"]
            )
            destination_ids = array("i", destination_ids)
            first_edge_id = self.first_edge_id_of_each_graph[-1]
            self.first_edge_id_of_each_graph.append(
                first_edge_id + len(destination_ids)
            )
            # The last value of a graph is the first value of the next one, so each graph after
            # the first one leaves out its first value
            first_edge_ids = map(
                first_edge_id.__add__,
                graph["node_first_edge_ids"][network_id > 0 :],
            )
            # The names of the files. The order is the one of the arguments of
            # `keep_components_of_each_travel_profile`
            for name, values in {
                "first_edge_ids": array("i", first_edge_ids),
                "destination_ids": destination_ids,
                "external_ids": array("q", graph["external_node_ids"]),
                "node_mode_ids": array("B", graph["node_mode_ids"]),
                "access": access,
            }.items():
                # Each graph adds its values at the end of the same file
                large_graph[name] = self._write_array(f"large_{name}", values)
            global_ids = self._write_array(
                f"ids_in_large_graph_{network_id}", global_ids
            )
            self.global_ids_of_each_graph.append(global_ids)
        self.access_of_each_edge, self.is_node_kept, self.is_edge_kept = (
            keep_components_of_each_travel_profile(
                *large_graph.values(), travel_profile_count, min_node_count
            )
        )

    # 5. The sections

    def _write_section(self, network_id):
        """Write the arrays of one section to the disk, with its kept nodes and edges only. Its
        nodes are in the order of the merged network."""
        graph, global_ids = (
            self.graph_of_each_section[network_id],
            self.global_ids_of_each_graph[network_id],
        )
        edges_in_large_graph = slice(
            *self.first_edge_id_of_each_graph[network_id : network_id + 2]
        )
        hilbert_keys = array(
            "Q",
            (
                _get_hilbert_key(graph, node_id)
                for node_id in range(len(global_ids))
            ),
        )
        # The outside nodes are in this order too. `renumber_nodes` sorts the edges of each node
        # by destination. So the edges are also sorted in the merged network, as in one build
        kept_node_ids_in_order = sorted(
            compress(count(), map(self.is_node_kept.__getitem__, global_ids)),
            key=lambda node_id: hilbert_keys[node_id] << 32
            | global_ids[node_id],
        )
        section = renumber_nodes(
            {
                **graph,
                "edge_travel_profile_access": self.access_of_each_edge[
                    edges_in_large_graph
                ],
            },
            kept_node_ids_in_order,
            is_edge_kept=self.is_edge_kept[edges_in_large_graph],
        )
        # A network file stores the shape of a two-way road once. Its reverse edge has a flag
        shapes = remove_reversed_shapes(
            section["node_first_edge_ids"],
            section["edge_destination_node_ids"],
            section["edge_first_shape_point_ids"],
            section["shape_points"],
        )
        section.update(zip(network_file.SHAPE_ARRAYS, shapes))
        # Two more arrays, which the steps 6 and 7 read. The merged file does not hold them
        section["keys"] = array(
            "Q", map(hilbert_keys.__getitem__, kept_node_ids_in_order)
        )
        section["global_ids"] = array(
            "i", map(global_ids.__getitem__, kept_node_ids_in_order)
        )
        for name, values in section.items():
            section[name] = self._write_array(f"{name}_{network_id}", values)
        self.sections.append(section)

    # 6 and 7. The merged network

    def _find_runs(self):
        """Interleave the nodes of the sections (step 6).

        Returns:
            `(runs, new_node_ids)`. Each run is `[section id, first node, last node + 1]`, with
            the ids of the nodes in the section. The runs are in the order of the merged
            network. `new_node_ids` gives the id in the merged network of each global id, or -1
            for a dropped node."""

        def list_own_nodes(section_id, section):
            """The nodes of a section without its outside nodes, which are own nodes of another
            section. The global id of an own node is among those of the graph of the section.
            """
            first_global_id, end_global_id = self.first_global_id_of_each_graph[
                section_id : section_id + 2
            ]
            global_ids = section["global_ids"]
            nodes = zip(
                section["keys"], global_ids, repeat(section_id), count()
            )
            return (
                node
                for node in nodes
                if first_global_id <= node[1] < end_global_id
            )

        new_node_ids = array("i", [-1]) * self.first_global_id_of_each_graph[-1]
        runs = []
        own_nodes = heapq.merge(*map(list_own_nodes, count(), self.sections))
        for new_node_id, (_, global_id, section_id, node_id) in enumerate(
            own_nodes
        ):
            new_node_ids[global_id] = new_node_id
            # The node follows the last run when it is the next node of the same section
            if runs and runs[-1][::2] == [section_id, node_id]:
                runs[-1][2] += 1
            else:
                runs.append([section_id, node_id, node_id + 1])
        return runs, new_node_ids

    def _join_sections(self):
        """Write the arrays of the merged network, and return them (step 7)."""
        runs, new_node_ids = self._find_runs()
        merged = {}
        for name, values_of_first_section in self.sections[0].items():
            array_format = network_file.get_array_format(name)
            if array_format is None:  # an array of the merge, such as `keys`
                continue
            values_per_item = 2 if name in network_file.POINT_ARRAYS else 1
            holds_first_ids = name in _ARRAYS_OF_FIRST_IDS
            # The id that the first edge, or the first shape point, of the next run has in the
            # merged network
            next_id = 0
            with open(os.path.join(self.folder, name), "wb") as file:
                for section_id, *bounds in runs:
                    section = self.sections[section_id]
                    # The bounds of the run in this array: its first item, and the one after its
                    # last item. An item is a node, an edge or a shape point. The first edge of
                    # a node gives the bounds of the edges, and so on
                    if array_format.entity != "node":
                        bounds = [
                            section["node_first_edge_ids"][i] for i in bounds
                        ]
                    if array_format.entity == "shape_point":
                        first_shape_point_ids = section[
                            "edge_first_shape_point_ids"
                        ]
                        bounds = [first_shape_point_ids[i] for i in bounds]
                    values = section[name][
                        values_per_item
                        * bounds[0] : values_per_item
                        * bounds[1]
                    ]
                    if name == "edge_destination_node_ids":
                        # Id in the section -> global id -> id in the merged network
                        values = map(section["global_ids"].__getitem__, values)
                        values = map(new_node_ids.__getitem__, values)
                        values = array("i", values)
                    elif holds_first_ids:
                        # Example: the run starts at the edge 10 of its section, and at the edge
                        # 50 of the merged network. So 50 - 10 = 40 is added to each value
                        first_id, end_id = (section[name][i] for i in bounds)
                        shift = next_id - first_id
                        values = array("i", map(shift.__add__, values))
                        next_id += end_id - first_id
                    file.write(values)
                if holds_first_ids:
                    file.write(array("i", [next_id]))  # the count of the items
            merged[name] = self._map_array(name, values_of_first_section.format)
        return merged

    def _write_array(self, name, values):
        """Write values at the end of a file, and return a view of the file. The array in memory
        can then be freed."""
        with open(os.path.join(self.folder, name), "ab") as file:
            values.tofile(file)
        return self._map_array(name, values.typecode)

    def _map_array(self, name, typecode):
        """Return the array that a file of the folder holds, without a copy in memory."""
        with open(os.path.join(self.folder, name), "r+b") as file:
            if not os.fstat(file.fileno()).st_size:  # `mmap` refuses it
                return memoryview(array(typecode))
            return memoryview(mmap.mmap(file.fileno(), 0)).cast(typecode)


def _get_hilbert_key(network, node_id):
    """Return the number that orders the nodes of a network file: first by node mode, then by
    the place of the node on a curve that passes near every point of the map."""
    latitude, longitude = network["node_points"][2 * node_id : 2 * node_id + 2]
    return hilbert_key(
        latitude / UNITS_PER_DEGREE,
        longitude / UNITS_PER_DEGREE,
        network["node_mode_ids"][node_id],
    )
