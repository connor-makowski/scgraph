"""The paths that keep the hubs and the ferries on the roads of a part of a network.

WHAT IT ANSWERS

`GeoGraph.select(classes=...)` keeps the edges of some classes, such as the main
roads. In a network, each travel profile has one connector from a port to the roads.
This connector goes to a road near the port, and this road is often a small one. Without
the small roads, the port would be cut from the main roads. A ferry has the same problem
at each of its ends.

`keep_paths_to_hubs_and_ferries` also keeps the edges that join these places to the
kept roads: for each of them, a path to the kept roads, and a path back. These edges can
have any class.

- A "hub" and its "connectors" are those of `scgraph.network_assembly.network_joining`:
  a port joins the roads and the sea, and a connector is an edge between a port and a
  road node. A connection point of a join is a hub here.
- A "ferry" is an edge of a class of `FERRIES`. Its two ends are road nodes.
- A "component" is a set of road nodes that can all reach each other on kept roads. A
  "land" is a set of road nodes that can all reach each other on roads of any class.
  Neither uses a ferry: the port of an island goes to the kept roads of the island.

THE RULE OF A PATH

The rule comes from the rule of a land connector (`network_joining`), with the length of
the path in place of the straight line. The path goes to the closest node of the largest
component, among the nodes within `MAX_KM_OF_LAND_CONNECTOR`: 20 km for a road, 10 km for
a railway. The largest component comes first, because a port often has a short piece of
a main road that only small roads join to the others.

The network can have a kept road at a longer distance only, or a short piece of a kept
road within the limit. The search then goes on beyond the limit, until it finds a
component of `min_node_count_of_component` nodes. It never goes on when the land has no
larger component. The path back comes from the same component.

A place gets no path when the search reaches no land with a kept road within the limit.
Beyond the limit, all the searches of a travel profile together reach at most
`MAX_NODE_COUNT_BEYOND_LIMIT` nodes. The other places then get the largest component
within the limit, or no path, and the function gives a warning. This happens when
`classes` keeps few roads for a travel profile, such as the trunk roads for a bike.

The railways have the same rule: read "railway" for "road". A rail terminal then stays
on the kept lines.

HOW A RUN GOES

The search looks at the roads, then at the railways, and at one travel profile at a
time: a road that a car may take can be closed to a bike.

1. Find where the paths start. A route that leaves a hub starts at the road nodes where
   the connectors from the hub end. A route that arrives at a hub ends at the road nodes
   where the connectors to the hub start. In the same way, a route leaves a ferry at one
   end, and arrives at the other end.
2. Find the components and the lands.
3. Search the path from each place on the roads, and the path to each place on the same
   roads backwards.

The two searches are independent, because a road is often one way near a hub. A ferry
can start at the end of a boarding lane that no car leaves. A junction with turn
restrictions has several nodes, and a car can arrive at one node and leave from another
(`scgraph.network_model.turn_restrictions`).

EXAMPLE

The port P has a connector of 1 km to the road node 1. A secondary road goes from node
1 to node 2, 3 km away. A primary road goes on from node 2 to node 3. The caller keeps
the classes `primary` and `road_connector`.

- The path from P starts at node 1, where the connector of P ends.
- The nodes 2 and 3 are the only component of the kept roads, 3 km from node 1.
- The path from P is the edge 1 -> 2, and the path to P is the edge 2 -> 1.

So the part keeps the secondary road between the nodes 1 and 2. The primary road is
4 km from the port, as in the network.

WHY THE RESULT IS RIGHT

The function only keeps more edges of the network. So a route of the part is a route
of the network, with the same length and the same weight in each metric.
"""

import math
import warnings
from array import array
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Sequence
from functools import reduce
from heapq import heappop, heappush
from itertools import chain, compress, repeat
from operator import and_, sub

from scgraph.geometry.distances import get_units_per_km
from scgraph.network_assembly.network_joining import MAX_KM_OF_LAND_CONNECTOR
from scgraph.network_model.edge_classes import FERRIES
from scgraph.network_model.travel_profile_access import flag_edges_open_to
from scgraph.search.components import find_strongly_connected_components

try:
    from scgraph.cpp import flag_edges_between_flagged_nodes
except ImportError:
    from scgraph.network_assembly.edge_selection import (
        flag_edges_between_flagged_nodes,
    )

# The largest count of nodes that the searches of one travel profile reach beyond the
# limit, all together. A million nodes take a few seconds in Python.
MAX_NODE_COUNT_BEYOND_LIMIT = 1_000_000

# A table for `bytes.translate`, which changes each flag into its opposite: 0 becomes 1, and 1
# becomes 0. Example: from "is a road node", it gives "is not a road node"
_OPPOSITE_FLAG = bytes([1, 0]) + bytes(254)


def keep_paths_to_hubs_and_ferries(
    arrays: dict[str, array | memoryview],
    metadata: dict,
    node_mode_table: list[dict],
    travel_profile_count: int,
    is_node_kept: bytes | bytearray,
    is_edge_kept: bytes,
    min_node_count_of_component: int | None,
) -> bytes:
    """Return the flags of the kept edges, with the edges of the paths to the hubs and
    to the ferries. The module docstring gives the rule.

    Args:
        arrays: The network arrays, as in a network file, with `node_mode_ids` and
            `edge_class_ids`.
        metadata: The header of the network, with its `classes` and its `metrics`.
        node_mode_table: The node mode table of the network.
        travel_profile_count: The count of the travel profiles of
            `edge_travel_profile_access`, or 0 for a network without this array.
        is_node_kept: One byte for each node: 1 for a kept node. No path takes
            another node.
        is_edge_kept: One byte for each edge: 1 for an edge of a kept class.
        min_node_count_of_component: Beyond the limit, the search does not stop at a
            component with fewer nodes. None stops at the largest component only.

    Returns:
        One byte for each edge: 1 for an edge of `is_edge_kept` or of a path.
    """
    node_mode_ids = bytes(arrays["node_mode_ids"])
    node_first_edge_ids = arrays["node_first_edge_ids"]
    destination_node_ids = arrays["edge_destination_node_ids"]
    origin_node_ids = array(
        "i",
        chain.from_iterable(
            map(
                repeat,
                range(len(node_mode_ids)),
                map(sub, node_first_edge_ids[1:], node_first_edge_ids),
            )
        ),
    )
    edges_by_origin = node_first_edge_ids, destination_node_ids
    is_between_kept_nodes = flag_edges_between_flagged_nodes(
        *edges_by_origin, is_node_kept
    )
    ferry_class_ids = {
        class_id
        for class_id, row in enumerate(metadata["classes"])
        if row["name"] in FERRIES
    }
    is_not_ferry = bytes(arrays["edge_class_ids"]).translate(
        bytes(class_id not in ferry_class_ids for class_id in range(256))
    )
    units_per_km = get_units_per_km(metadata["metrics"][0]["units"])
    edge_ids, is_search_stopped = set(), False
    for node_mode_id, row in enumerate(node_mode_table):
        if row["name"] not in MAX_KM_OF_LAND_CONNECTOR:
            continue
        is_road_node = node_mode_ids.translate(
            bytes(value == node_mode_id for value in range(256))
        )
        # The roads of any class: the edges between two road nodes, without the ferries
        is_road = intersect_flags(
            flag_edges_between_flagged_nodes(*edges_by_origin, is_road_node),
            is_not_ferry,
            is_between_kept_nodes,
        )
        if is_road == intersect_flags(is_road, is_edge_kept):
            continue  # every road is kept, so no hub and no ferry lost its road
        has_no_road_node = flag_edges_between_flagged_nodes(
            *edges_by_origin, is_road_node.translate(_OPPOSITE_FLAG)
        )
        is_kept_connector_or_ferry = intersect_flags(
            bytes(has_no_road_node).translate(_OPPOSITE_FLAG),
            is_road.translate(_OPPOSITE_FLAG),
            is_between_kept_nodes,
            is_edge_kept,
        )
        if not any(is_kept_connector_or_ferry):
            continue
        list_entering_edges = _index_edges_by_destination(arrays, is_road)
        for travel_profile_id in range(max(travel_profile_count, 1)):
            # Without travel profiles, every edge is open
            is_open = (
                flag_edges_open_to(
                    travel_profile_id, arrays["edge_travel_profile_access"]
                )
                if travel_profile_count
                else bytes([1]) * len(is_edge_kept)
            )
            is_open_road = intersect_flags(is_road, is_open)
            components = _ComponentsOfRoads(
                arrays,
                is_open_road,
                intersect_flags(is_open_road, is_edge_kept),
                MAX_KM_OF_LAND_CONNECTOR[row["name"]] * units_per_km,
                # None keeps the largest component only
                (
                    math.inf
                    if min_node_count_of_component is None
                    # A component of one node has no road
                    else max(min_node_count_of_component, 2)
                ),
            )
            edge_ids.update(
                _find_edges_of_paths(
                    arrays,
                    origin_node_ids,
                    list_entering_edges,
                    is_open_road,
                    components,
                    _list_road_nodes_of_places(
                        arrays["external_node_ids"],
                        origin_node_ids,
                        destination_node_ids,
                        is_road_node,
                        intersect_flags(is_kept_connector_or_ferry, is_open),
                    ),
                )
            )
            is_search_stopped |= components.is_search_stopped
    if is_search_stopped:
        warnings.warn(
            "The roads of `classes` are far from many ports, airports, rail terminals or "
            "ferries, so the part can cut some of them from these roads. Add classes, "
            "or give in `travel_profiles` only the travel profiles that use these "
            "classes.",
            stacklevel=4,
        )
    is_edge_flagged = bytearray(is_edge_kept)
    for edge_id in edge_ids:
        is_edge_flagged[edge_id] = 1
    return bytes(is_edge_flagged)


def _list_road_nodes_of_places(
    external_node_ids,
    origin_node_ids,
    destination_node_ids,
    is_road_node,
    is_connector_or_ferry,
):
    """Step 1: `(ids of the road nodes where a route that leaves the place starts, ids of
    the road nodes where a route to the place ends)` for each hub and each end of a
    ferry."""
    # The key of a place is the hub, or the road node at the end of a ferry, with the
    # external id of its road node. The nodes of a junction share this id. A hub of
    # joined networks has one place for each network.
    places = defaultdict(lambda: (set(), set()))
    for edge_id in compress(
        range(len(is_connector_or_ferry)), is_connector_or_ferry
    ):
        origin_id = origin_node_ids[edge_id]
        destination_id = destination_node_ids[edge_id]
        is_ferry = is_road_node[origin_id] and is_road_node[destination_id]
        for road_node_id, other_id, index in (
            (destination_id, origin_id, 0),
            (origin_id, destination_id, 1),
        ):
            if is_road_node[road_node_id]:
                places[
                    road_node_id if is_ferry else other_id,
                    external_node_ids[road_node_id],
                ][index].add(road_node_id)
    return places.values()


class _ComponentsOfRoads:
    """The components of the kept roads and the lands, for one node mode and one travel
    profile (step 2). The methods choose a path among the nodes that `_reach_nodes`
    gives, by the rule of the module docstring."""

    def __init__(
        self, arrays, is_road, is_kept_road, max_length, min_node_count
    ):
        self._max_length = max_length
        self._min_node_count = min_node_count
        self._land_ids, _ = _find_components(arrays, is_road)
        self._component_ids, self._node_counts = _find_components(
            arrays, is_kept_road
        )
        # A component of one node has no road
        is_on_kept_road = bytes(
            map(
                bytes(map((1).__lt__, self._node_counts)).__getitem__,
                self._component_ids,
            )
        )
        self._land_of_each_component = dict(
            zip(
                compress(self._component_ids, is_on_kept_road),
                compress(self._land_ids, is_on_kept_road),
            )
        )
        self._node_count_beyond_limit = 0
        self.is_search_stopped = False
        # Only the lands with a kept road are in this dict
        self._largest_node_count_on_land = {}
        for component_id, land_id in self._land_of_each_component.items():
            self._largest_node_count_on_land[land_id] = max(
                self._largest_node_count_on_land.get(land_id, 0),
                self._node_counts[component_id],
            )

    def choose_component(self, reached_nodes):
        """Return `(id of the component that the rule chooses, path to it)`, or `(None,
        ())` when no kept road is on the land of the place."""
        chosen_id, chosen_path, node_count = None, (), 1
        land_id = None
        for length, node_id, path in reached_nodes:
            land_id_of_node = self._land_ids[node_id]
            # The place is on the first land with a kept road that the search reaches.
            # A route could not come back from another land.
            if (
                land_id is None
                and land_id_of_node in self._largest_node_count_on_land
            ):
                land_id = land_id_of_node
            if length > self._max_length:
                if land_id is None or node_count >= self._min_node_count:
                    break
                if self._node_count_beyond_limit == MAX_NODE_COUNT_BEYOND_LIMIT:
                    self.is_search_stopped = True
                    break
                self._node_count_beyond_limit += 1
            component_id = self._component_ids[node_id]
            if (
                land_id_of_node == land_id
                and self._node_counts[component_id] > node_count
            ):
                chosen_id, chosen_path = component_id, path
                node_count = self._node_counts[component_id]
                if node_count == self._largest_node_count_on_land[land_id]:
                    break
        return chosen_id, chosen_path

    def find_path_back_from_component(self, component_id, reached_nodes):
        """Return the path from a component back to the place where the search starts, or
        `()` when the place is on another land."""
        is_on_land = False
        for length, node_id, path in reached_nodes:
            if self._component_ids[node_id] == component_id:
                return path
            land_id = self._land_ids[node_id]
            if land_id == self._land_of_each_component[component_id]:
                is_on_land = True
            # From another land, the search would reach the whole network
            elif not is_on_land and (
                length > self._max_length
                or land_id in self._largest_node_count_on_land
            ):
                break
        return ()


def _find_edges_of_paths(
    arrays, origin_node_ids, list_entering_edges, is_road, components, places
):
    """Step 3: the ids of the edges of the paths from each place and to each place, for
    one node mode and one travel profile. `components` is a `_ComponentsOfRoads`, and
    `places` the result of `_list_road_nodes_of_places`."""
    node_first_edge_ids = arrays["node_first_edge_ids"]

    def list_leaving_edges(node_id):
        return range(
            node_first_edge_ids[node_id], node_first_edge_ids[node_id + 1]
        )

    edge_ids = []
    for start_node_ids, end_node_ids in places:
        nodes_after_place = _reach_nodes(
            start_node_ids,
            list_leaving_edges,
            arrays["edge_destination_node_ids"],
            arrays["metric_length"],
            is_road,
        )
        nodes_before_place = _reach_nodes(
            end_node_ids,
            list_entering_edges,
            origin_node_ids,
            arrays["metric_length"],
            is_road,
        )
        component_id, path = components.choose_component(nodes_after_place)
        if component_id is None:
            _, path_back = components.choose_component(nodes_before_place)
        else:
            # The two paths take the same component, so a route can go and come back
            path_back = components.find_path_back_from_component(
                component_id, nodes_before_place
            )
        for remaining_path in (path, path_back):
            while remaining_path:
                edge_id, remaining_path = remaining_path
                edge_ids.append(edge_id)
    return edge_ids


def _find_components(arrays, is_edge_flagged):
    """The strongly connected components of the graph of all the nodes and of the
    flagged edges: `(id of the component of each node, node count of each
    component)`."""
    return find_strongly_connected_components(
        arrays["node_first_edge_ids"],
        arrays["edge_destination_node_ids"],
        is_edge_flagged,
    )


def _index_edges_by_destination(
    arrays, is_edge_flagged
) -> Callable[[int], Iterable[int]]:
    """Return the function that lists the ids of the flagged edges that enter a node.
    The network arrays give only the edges that leave a node."""
    last_edge_ids = array("i", [-1]) * (len(arrays["node_first_edge_ids"]) - 1)
    # For each edge, the flagged edge before it with the same destination, or -1
    previous_edge_ids = array("i", [-1]) * len(is_edge_flagged)
    destination_node_ids = arrays["edge_destination_node_ids"]
    for edge_id in compress(range(len(is_edge_flagged)), is_edge_flagged):
        node_id = destination_node_ids[edge_id]
        previous_edge_ids[edge_id] = last_edge_ids[node_id]
        last_edge_ids[node_id] = edge_id

    def list_entering_edges(node_id):
        edge_id = last_edge_ids[node_id]
        while edge_id >= 0:
            yield edge_id
            edge_id = previous_edge_ids[edge_id]

    return list_entering_edges


def _reach_nodes(
    start_node_ids: Iterable[int],
    list_edges_fn: Callable[[int], Iterable[int]],
    next_node_ids: Sequence[int],
    lengths: Sequence[float],
    is_edge_open: bytes,
) -> Iterator[tuple[float, int, tuple]]:
    """Give each node that the open edges reach from the start nodes, from the closest
    to the farthest: `(length, node id, path)`. The path is `(id of the last edge, path
    before this edge)`, and the path to a start node is `()`.

    `list_edges_fn` gives the edges that leave a node, with their destinations in
    `next_node_ids`. For a search backwards, it gives the edges that enter a node, with
    their origins.

    This is Dijkstra's algorithm in Python, in both builds. The caller stops it.
    """
    reached = set()
    heap = [(0, node_id, ()) for node_id in sorted(start_node_ids)]
    while heap:
        length, node_id, path = heappop(heap)
        if node_id in reached:
            continue
        reached.add(node_id)
        yield length, node_id, path
        for edge_id in list_edges_fn(node_id):
            next_node_id = next_node_ids[edge_id]
            if is_edge_open[edge_id] and next_node_id not in reached:
                heappush(
                    heap,
                    (length + lengths[edge_id], next_node_id, (edge_id, path)),
                )


def intersect_flags(*flags: bytes) -> bytes:
    """Find the edges that have several properties at the same time.

    Each argument holds one byte for each edge: 1 when the edge has one property. The
    result has 1 where all the arguments have 1. Example: an edge is a road, and a car may
    take it. With `is_road = bytes([1, 1, 0])` and `is_open = bytes([1, 0, 0])`, the result
    is `bytes([1, 0, 0])`: only the first edge is an open road.
    """
    # Python reads the whole array as one large integer. Then one `&` does the work for
    # every edge, which is faster than a loop over the edges
    return reduce(and_, map(int.from_bytes, flags)).to_bytes(len(flags[0]))
