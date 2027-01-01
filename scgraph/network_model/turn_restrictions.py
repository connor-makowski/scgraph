"""Turn restrictions: the nodes that they add to a junction, and how a route uses them.

WHAT IT ANSWERS

A "forbidden turn" is a list of nodes that no route may follow in this order, one
right after the other. `[W, J, S]` says that a route that arrives at the junction J
from the node W may not go on to the node S. A route may still go from W to S by
another way, and it may take every other turn at J.

A search of scgraph remembers the node where it is, and not the node that it comes
from. So the build writes the forbidden turns into the graph itself:
`add_junction_nodes` adds one node or more to some junctions. After that, every
search follows the turn restrictions without a change. Only the two ends of a route need a
rule (*Where a route starts and ends*).

WHAT THE BUILD CHANGES AT A JUNCTION

Four two-way streets meet at the junction J. The forbidden turn is `[W, J, S]`.

    BEFORE: one node for the junction     AFTER: two nodes at the same point

              N                                     N
              |                                     |
      W ----- J ----- E                     W       J ----- E
              |                              \\      |
              S                               `--> J'       S

      W -> J                                W -> J'           replaces W -> J
      J -> N, E, S, W                       J  -> N, E, S, W
                                            J' -> N, E, W     no edge to S

    J  is the junction for a route that arrives from N, E or S.
    J' is the junction for a route that arrives from W.

The "nodes of a junction" are J and the nodes that the build adds to it. J is the
"first node" of the junction, and J' is an "added node". They have the same point.
An edge of J' has the length, the class and the shape of the edge of J along the
same street. With streets of 1 km, the shortest route from W to S
was 2 km long. It is now 4 km long: W, J', N, J, S goes to N, turns back there and
passes the junction a second time.

WHERE A ROUTE STARTS AND ENDS

    A route that starts at the junction       A route that ends at the junction
    takes the edges of J: it arrives          may end at J or at J':
    from no street, so every turn is open.    both are the junction.

            J  -> N, E, S, W                      N, E, S -> J
            J' -> N, E, W                         W       -> J'

So a query point that is connected to one node of a junction is connected to each
of them, at the same distance (`connect_to_nodes_of_junctions`). This is also right
for a route that starts at the junction. Each edge of J' follows the same street as
an edge of J. So a route that starts at J' is never shorter than the shortest route
that starts at J.

A FORBIDDEN TURN THROUGH A STREET

OpenStreetMap also forbids a turn "from the street of A to the street of B, through
the street from J to K". This is how it forbids a U-turn between the two roadways of
a boulevard. The forbidden turn is `[A, J, K, B]`, and it adds two nodes:

    A --> J' --> K'' --> every exit of K, except B
          |
          `--> every other exit of J

    J'  is J for a route that arrives from A.
    K'' is K for a route that arrives from A through J.

A route that arrives at K from J, and did not come from A, is at the node K itself.
It may go on to B.

WHERE A ROUTE TURNS BACK AFTER A FORBIDDEN TURN

A route that may not turn at a junction can go on, turn back, and pass the junction
again. A driver turns back at another junction, or at a dead end. But a graph also has
nodes in the middle of a street: where the build cuts a long street, or where a footway
crosses it.

A node is "in the middle of a street" for a travel profile when the edges that are
open to the profile join it to exactly two neighbors, in both directions. After a
junction with a forbidden turn, `forbid_u_turns_in_streets` forbids to turn back at
these nodes, up to the next node that is not in the middle of a street. The reader of
OpenStreetMap calls this function only for a network that holds the local streets
(`scgraph.sources.osm.reader.list_forbidden_turns`).

    W ----- J ----- M ----- N      forbidden turn: [W, J, S]
            |       :              M is in the middle of the street for a car.
            S       :              A footway (:) crosses the street at M.

The function adds `[J, M, J]` for a car. With streets of 1 km and M halfway, a car
goes from W to S by N in 4 km, as in a network without the footway. A person on foot
has three neighbors at M, so M is a junction for this travel profile.

A street that goes on in one direction only ends the walk at the node where this
part starts. A forbidden turn that closes the way on, such as `no_straight_on`, also
ends the walk: at this node, a route can only turn back. So each street where the
function adds a turn is open in both directions, up to its end. A route can go on to
this end and come back.

The graph keeps one edge from a node to another. So a dead end that ends in a small
loop, with one node in the loop, looks like a longer dead end: a car goes to the node
of the loop, and turns back there.

HOW THE NODES ARE ADDED

An "arrival" is a list of nodes that a route has just visited, one right after the
other. `[W, J]` is the arrival "at J, from W". An arrival "of a forbidden turn" is
the turn without its last node, or without several of its last nodes, with two nodes
at least. `[A, J, K, B]` has the arrivals `[A, J]` and `[A, J, K]`.

1. Each arrival of a forbidden turn gets one added node, at the last node of the
   arrival. Two forbidden turns with the same arrival share its node.
2. Take a route that follows an edge to a node Y. When the last nodes of the route
   are an arrival of a forbidden turn, the edge goes to the added node of this
   arrival. When several arrivals fit, the longest one is taken. When none fits, the
   edge goes to Y itself.
3. An edge that completes a forbidden turn is left out.

Aho and Corasick (1975) find words in a text this way. Villeneuve and Desaulniers
(2005) apply their method to the paths that a route may not follow.

THE TURNS OF SEVERAL TRAVEL PROFILES

A network may keep the edges of several travel profiles, such as car and foot
(`scgraph.network_model.travel_profile_access`). A forbidden turn then holds the
access that it closes: the bits of the travel profiles that may not make it. The
build adds the nodes of every forbidden turn, whatever its travel profiles. Rule 3
changes: an edge that completes a forbidden turn loses the bits of its closed
access, and it is left out when no bit stays.

Example: with the rows car and foot, `[W, J, S]` closes the access 0b01. The edge
from J' to S keeps the access 0b10: a person on foot who arrives from W may go on
to S. A route on foot follows the same edges as before, through J' or J.

WHY THE RESULT IS RIGHT

- Each edge of the new graph has the two ends and the length of one edge of the
  given graph. So a route of the new graph is a route of the given graph, with the
  same length.
- A route of the given graph that follows no forbidden turn has one route in the
  new graph, from the node where it starts. At each node, rule 2 gives its next
  edge, and rule 3 never removes this edge.
- A route that follows a forbidden turn has none. The turn without its last node is
  an arrival. After the nodes of this arrival, the route is at its added node, or
  at the added node of a longer arrival with the same last nodes. Rule 3 leaves the
  last edge of the turn out of both nodes.

HOW A NETWORK SAYS THAT IT FOLLOWS TURN RESTRICTIONS

The nodes of a junction come one right after the other: the first node of the
junction, then its added nodes. They have the same external id and the same node
mode. The row of this node mode in `GeoGraph.node_mode_table` has
`"has_turn_restrictions": True`. Without this key, two nodes with the same external
id are not one junction.

A build keeps these facts true (`scgraph.network_assembly.assembly`). It keeps all the nodes
of a junction, or removes them all. It never contracts a chain through a junction
with several nodes.
"""

from array import array
from collections.abc import Iterable, Mapping, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only
    from scgraph.geographs.geograph import GeoGraph


def forbid_u_turns_in_streets(
    node_first_edge_ids: Sequence[int],
    edge_destination_node_ids: Sequence[int],
    forbidden_turns: Mapping[tuple[int, ...], int],
    edge_travel_profile_access: Sequence[int] | None = None,
    street_start_node_ids: Iterable[int] | None = None,
) -> dict[tuple[int, ...], int]:
    """Forbid to turn back in the middle of the streets that leave a junction with a
    forbidden turn (module docstring, *Where a route turns back after a forbidden
    turn*).

    Args:
        node_first_edge_ids, edge_destination_node_ids, forbidden_turns,
            edge_travel_profile_access: The graph and its forbidden turns, as
            `add_junction_nodes` takes them. The graph holds the roads only. With
            a hub, the function would follow its connectors as streets.
        street_start_node_ids: The nodes where the streets to follow start, for every
            travel profile. None takes the junctions with a forbidden turn. The build of
            one region gives the nodes where the border of the region cuts a street. The
            forbidden turn can be in the other region, which this build does not see.

    Returns:
        `forbidden_turns` and the turns that the function adds. The closed access
        of an added turn has the bits of the travel profiles that have a forbidden
        turn at the junction and the middle of a street at the node.
    """
    turns = dict(forbidden_turns)
    access = edge_travel_profile_access

    def list_next_ids(node_id, bit):
        # The nodes that the travel profile of `bit` reaches from a node by one edge
        return [
            edge_destination_node_ids[edge_id]
            for edge_id in range(
                node_first_edge_ids[node_id], node_first_edge_ids[node_id + 1]
            )
            if access is None or access[edge_id] & bit
        ]

    for bit in (1 << travel_profile_id for travel_profile_id in range(8)):
        junction_ids = street_start_node_ids
        if junction_ids is None:
            junction_ids = {
                node_id
                for turn, closed_access in forbidden_turns.items()
                if closed_access & bit
                for node_id in turn[1:-1]
            }
        if not junction_ids:
            continue
        # The count of the open edges that enter each node
        in_edge_counts = array("i", bytes(4 * (len(node_first_edge_ids) - 1)))
        for edge_id, destination_id in enumerate(edge_destination_node_ids):
            if access is None or access[edge_id] & bit:
                in_edge_counts[destination_id] += 1
        for junction_id in junction_ids:
            for node_id in list_next_ids(junction_id, bit):
                previous_id = junction_id
                # A closed loop comes back to the junction
                while node_id != junction_id and in_edge_counts[node_id] == 2:
                    next_ids = list_next_ids(node_id, bit)
                    if len(next_ids) != 2 or previous_id not in next_ids:
                        break
                    next_ids.remove(previous_id)
                    # One more street enters the node, or the street goes on one way
                    if node_id not in list_next_ids(next_ids[0], bit):
                        break
                    # A forbidden turn closes the way on, so the only way out is back
                    way_on = (previous_id, node_id, next_ids[0])
                    if forbidden_turns.get(way_on, 0) & bit:
                        break
                    turn = (previous_id, node_id, previous_id)
                    turns[turn] = turns.get(turn, 0) | bit
                    previous_id, node_id = node_id, next_ids[0]
    return turns


def add_junction_nodes(
    node_first_edge_ids: Sequence[int],
    edge_destination_node_ids: Sequence[int],
    forbidden_turns: Mapping[tuple[int, ...], int],
    edge_travel_profile_access: Sequence[int] | None = None,
) -> tuple[array, array, array, array, array | None]:
    """Add the nodes that make a graph follow forbidden turns (module docstring,
    *How the nodes are added* and *The turns of several travel profiles*).

    Args:
        node_first_edge_ids: For each node, the id of its first edge, and one more
            value at the end: the count of the edges.
        edge_destination_node_ids: The destination id of each edge.
        forbidden_turns: The forbidden turns, each as a tuple of three node ids or
            more, with the access that it closes. A forbidden turn with an edge
            that the graph does not have is ignored: no route can follow it.
        edge_travel_profile_access: The travel profile access of each edge, or None
            for a graph without access. In such a graph, an edge that completes a
            forbidden turn is left out.

    Returns:
        `(node_first_edge_ids, edge_destination_node_ids, given_node_ids,
        given_edge_ids, edge_travel_profile_access)` for the new graph. The first
        four are int32 arrays. The first two store
        its edges by origin, and the edges of a node are sorted by destination id.
        `given_node_ids[i]` is the id that the node `i` has in the given graph. An
        added node comes right after the first node of its junction, so `given_node_ids`
        never decreases. `given_edge_ids[e]` is the id of the edge of the given
        graph with the same ends as the edge `e`. The caller reads the length, the
        class and the shape of an edge with it. The last one gives the access of
        each edge (uint8), or is None without `edge_travel_profile_access`.

    Raises:
        ValueError: A forbidden turn has fewer than three nodes, or a node id that
            the graph does not have.
    """
    node_count = len(node_first_edge_ids) - 1

    def has_edge(origin_id, destination_id):
        return (
            destination_id
            in edge_destination_node_ids[
                node_first_edge_ids[origin_id] : node_first_edge_ids[
                    origin_id + 1
                ]
            ]
        )

    turns = {}  # the closed access of each forbidden turn of the graph
    for turn, closed_access in forbidden_turns.items():
        if len(turn) < 3:
            raise ValueError(
                f"A forbidden turn has three nodes or more: got {list(turn)}"
            )
        if not all(0 <= node_id < node_count for node_id in turn):
            raise ValueError(
                f"The graph has the node ids 0 to {node_count - 1}: got the "
                f"forbidden turn {list(turn)}"
            )
        if all(map(has_edge, turn, turn[1:])):
            turns[turn] = closed_access

    # 1. One added node for each arrival. `arrival_of_new_node` lists the new
    # nodes in order: each node as `(node,)`, then the arrivals that end at it.
    arrivals_of_node = {}
    for arrival in sorted(
        {turn[:size] for turn in turns for size in range(2, len(turn))}
    ):
        arrivals_of_node.setdefault(arrival[-1], []).append(arrival)
    arrival_of_new_node = []
    # The new id of each node of the given graph, and of each arrival
    new_node_ids, new_id_of_arrival = array("i"), {}
    for node_id in range(node_count):
        new_node_ids.append(len(arrival_of_new_node))
        arrival_of_new_node.append((node_id,))
        for arrival in arrivals_of_node.get(node_id, ()):
            new_id_of_arrival[arrival] = len(arrival_of_new_node)
            arrival_of_new_node.append(arrival)
    # Most nodes are the first node of no arrival. An edge of such a node makes
    # no arrival, so it goes to its destination itself, without a call of `follow`.
    first_nodes_of_arrivals = {arrival[0] for arrival in new_id_of_arrival}

    def follow(route):
        # The new id of the node that `route` reaches, and the access that the
        # forbidden turns completed by its last edge close. `route` is an
        # arrival and one more node.
        closed_access = 0
        for first in range(len(route) - 2):
            closed_access |= turns.get(route[first:], 0)
        # 2. The longest arrival that the route has made, or the node itself
        for first in range(len(route) - 1):
            if route[first:] in new_id_of_arrival:
                return new_id_of_arrival[route[first:]], closed_access
        return new_node_ids[route[-1]], closed_access

    new_first_edge_ids, new_destination_node_ids = array("i", [0]), array("i")
    given_edge_ids, new_access = array("i"), array("B")
    for arrival in arrival_of_new_node:
        node_id = arrival[-1]
        makes_no_arrival = (
            len(arrival) == 1 and node_id not in first_nodes_of_arrivals
        )
        # (new destination id, id of the edge of the given graph, access)
        edges = []
        for edge_id in range(
            node_first_edge_ids[node_id], node_first_edge_ids[node_id + 1]
        ):
            destination_id = edge_destination_node_ids[edge_id]
            new_destination_id, closed_access = (
                (new_node_ids[destination_id], 0)
                if makes_no_arrival
                else follow(arrival + (destination_id,))
            )
            # 3. The edge loses the closed access, and is left out without access
            access = (
                int(not closed_access)
                if edge_travel_profile_access is None
                else edge_travel_profile_access[edge_id] & ~closed_access
            )
            if access:
                edges.append((new_destination_id, edge_id, access))
        for new_destination_id, edge_id, access in sorted(edges):
            new_destination_node_ids.append(new_destination_id)
            given_edge_ids.append(edge_id)
            new_access.append(access)
        new_first_edge_ids.append(len(new_destination_node_ids))
    return (
        new_first_edge_ids,
        new_destination_node_ids,
        array("i", (arrival[-1] for arrival in arrival_of_new_node)),
        given_edge_ids,
        None if edge_travel_profile_access is None else new_access,
    )


def list_junctions_with_several_nodes(
    external_node_ids: Sequence[int],
    node_mode_ids: Sequence[int] | None = None,
) -> list[range]:
    """List the junctions of a graph that have added nodes (module docstring, *How
    a network says that it follows turn restrictions*).

    This function groups the nodes of one node mode that come one right after the
    other with the same external id. It does not ask whether the node mode has
    `has_turn_restrictions`, as `find_nodes_of_junction` does: the assembly of a
    network does not hold the table of the node modes. Both give the same
    junctions when only the node modes with `has_turn_restrictions` hold two nodes
    with one external id, which is true of every network that scgraph builds.

    Args:
        external_node_ids: The external id of each node of a graph that a build
            made with turn restrictions.
        node_mode_ids: The node mode id of each node, or None for a graph of one
            node mode.

    Returns:
        The node ids of each such junction, as a range: the first node of the junction,
        then its added nodes.
    """
    junctions, first = [], 0
    for node_id in range(1, len(external_node_ids) + 1):
        if node_id < len(external_node_ids) and _are_one_junction(
            external_node_ids, node_mode_ids, node_id - 1, node_id
        ):
            continue
        if node_id - first > 1:
            junctions.append(range(first, node_id))
        first = node_id
    return junctions


def _are_one_junction(external_node_ids, node_mode_ids, node_id, other_id):
    # Whether two nodes that follow each other are nodes of one junction
    return external_node_ids[node_id] == external_node_ids[other_id] and (
        node_mode_ids is None
        or node_mode_ids[node_id] == node_mode_ids[other_id]
    )


def has_turn_restrictions(geograph: "GeoGraph") -> bool:
    """Return whether a node mode of the geograph follows turn restrictions."""
    return any(
        row.get("has_turn_restrictions") for row in geograph.node_mode_table
    )


def find_nodes_of_junction(
    node_mode_table: list[dict],
    node_mode_ids: Sequence[int],
    external_node_ids: Sequence[int],
    node_id: int,
) -> range:
    """Return the ids of the nodes of a junction, from the id of any of them.

    Args:
        node_mode_table: The node mode table of the network.
        node_mode_ids: The node mode id of each node.
        external_node_ids: The external id of each node.
        node_id: The id of a node of the junction.

    Returns:
        The range of the ids: the first node of the junction, then its added
        nodes. A node of a node mode without `has_turn_restrictions`, or of a
        junction without an added node, gives a range of one id.

    Example: the nodes 6, 7 and 8 have the external id 42, and the nodes 5 and 9
    have other ids. The ids 6, 7 and 8 each give `range(6, 9)`.
    """
    if not node_mode_table[node_mode_ids[node_id]].get("has_turn_restrictions"):
        return range(node_id, node_id + 1)
    first, last = node_id, node_id
    while first > 0 and _are_one_junction(
        external_node_ids, node_mode_ids, first - 1, first
    ):
        first -= 1
    while last + 1 < len(node_mode_ids) and _are_one_junction(
        external_node_ids, node_mode_ids, last, last + 1
    ):
        last += 1
    return range(first, last + 1)


def connect_to_nodes_of_junctions(
    geograph: "GeoGraph", node_distances: dict[int, float]
) -> dict[int, float]:
    """Connect a query point to each node of the junctions that it is connected to
    (module docstring, *Where a route starts and ends*).

    Args:
        node_distances: The distance from the query point to each node that it is
            connected to, by node id.

    Returns:
        `node_distances` with the other nodes of each junction, at the distance of
        the junction.
    """
    if not has_turn_restrictions(geograph):
        return node_distances
    node_mode_ids = geograph.node_mode_ids
    return {
        node_id: distance
        for connected_node_id, distance in node_distances.items()
        for node_id in find_nodes_of_junction(
            geograph.node_mode_table,
            node_mode_ids,
            geograph.external_node_ids,
            connected_node_id,
        )
    }
