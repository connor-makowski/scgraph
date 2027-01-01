"""Assemble the graph of a network from the pieces of its ways.

WHAT IT ANSWERS

`build_graph_from_pieces` turns the pieces that `scgraph.sources.osm.reader.build_way_pieces`
cut (`scgraph.network_assembly.polylines.PieceArrays`) into a graph. `assemble_network` turns this graph into the arrays of a network file. A route between
two nodes of the same kept component has the same length before and after `assemble_network`.

HOW A GRAPH IS STORED

A graph is a dict of arrays, with the names of the network file. Node `u` has the edges
`node_first_edge_ids[u]` to `node_first_edge_ids[u + 1] - 1`. Edge `a` goes to node `edge_destination_node_ids[a]` and is
`metric_length[a]` km long. `node_points` holds the latitude, then the longitude of each
node, in units of 1e-7 degree. The shape points of edge `a` are
`shape_points[2 * edge_first_shape_point_ids[a]:2 * edge_first_shape_point_ids[a + 1]]`. `external_node_ids` holds
the id of each node in its source. A node that stage 1 adds has an id below zero.
The node mode of a node is the kind of place where the node is, such as `port`.
`node_mode_ids` holds the node mode id of each node, in a graph of several node modes.
A network file does not hold it: its header gives the count of the nodes of each node mode.

`edge_class_ids`, if the pieces have classes, holds the id of the class of each edge in the classes
table (`scgraph.network_model.edge_classes.CLASS_TABLE`). `edge_is_bridge_or_tunnel` holds 1 for an edge on a
bridge or in a tunnel, if the pieces come from ways: the step of the elevations reads it
before stage 2, and a network file does not hold it.

Example: two nodes joined both ways by a trunk road of 1.5 km give
`node_first_edge_ids = [0, 1, 2]`, `edge_destination_node_ids = [1, 0]` and `metric_length = [1.5, 1.5]`. `trunk` has
the id 2 in the classes table, so `edge_class_ids = [2, 2]`.

HOW A RUN GOES

1. `build_graph_from_pieces` makes one edge from a one-way piece and two edges from a
   two-way piece. An edge has the class of its piece. `build_csr_from_edges` stores the
   edges by origin. It drops an edge from a node to itself. Of several edges between the
   same two nodes, it keeps the shortest. But a longer edge can be the fastest one, or the
   only one that a truck may take. So the graph needs some of the longer edges too. Two
   edges have the same "kind" when they have the same class, the same travel profile
   access (`edge_travel_profile_access`: the vehicles that may take the edge) and the
   same speed limit. Of two edges of one kind, the shorter one is also the faster one. So
   the graph needs only the shortest edge of each kind. When this edge is not the
   shortest of all, it is a "parallel edge". `build_graph_from_pieces`
   splits the piece of each parallel edge in two halves, with a new node between them
   (*How a piece is split*). It then stores the edges again. So one edge at most goes
   from a node to another, and the shortest edge of each kind stays
   in the graph. A caller that
   applies turn restrictions then calls `forbid_turns`, before stage 2. This function
   gives some junctions several nodes. `scgraph.network_model.turn_restrictions` gives the reason.
2. `keep_strongly_connected_components` keeps the largest strongly connected
   component, or each component of at least a given number of nodes. In such a
   component, every node can reach every other node. An edge between two components
   is dropped. A junction with a node in a kept component keeps all its nodes:
   `keep_components` adds the other nodes of the junction to this component. With
   `min_node_count_of_component=0`, `keep_components` keeps every node and every
   edge. With two travel profiles or more, each travel profile keeps the components
   of its own edges, in place of the components of all the edges
   (`keep_components_of_each_travel_profile`).
3. `contract_chains` removes each pass-through node. A pass-through node has exactly
   two neighbours, and a route that enters it can only go on to the other neighbour.
   There are two cases. Either an edge joins the node to each neighbour in each
   direction. Or the node has one edge in, from one neighbour, and one edge out, to the
   other. A chain is a run of such nodes between two kept nodes. One contracted edge
   replaces the chain, with the sum of its lengths. The edges that the contracted edge
   replaces are its members. The walk ends a contracted edge at the first node where
   its length reaches `max_km_between_nodes`, and starts the next edge there. A chain
   is never contracted across two node modes. In a graph with classes, a pass-through
   node meets one more condition. All the edges that enter it or leave it have the same
   class. So a chain is never contracted across two classes, and a contracted edge has
   the class of its members, the sum of their elevation gains and losses, and the
   steepest of their steepest grades. A node of a junction with several nodes is never
   removed. A node is also kept where a route through it changes its value in
   another array of the edges whose format in `network_file.ARRAYS` has
   `is_equal_along_chain`, such as the travel profile access or the speed limits. For
   example, a road has a limit of 50 km/h before a node and 90 km/h after it: one
   contracted edge could not hold the two limits. This rule compares the values in each
   direction (`flag_nodes_where_values_change`).
4. `build_chain_shapes` gives each contracted edge the shape points of its members,
   with the removed nodes between them.
5. `assemble_network` numbers the nodes by node mode, then along a Hilbert curve. A
   network file has this order. The nodes of a junction have the same node mode and
   the same point. So `order_nodes` keeps them together, in the same order.

Example of stage 1: a motorway of 3 km and a primary road of 4 km join the junctions 10
and 20, both ways. The motorway is shorter, so its two edges are kept. The two edges of
the primary road are parallel edges. The primary road is split at its middle, where the
new node -1 is. The graph has the nodes -1, 10 and 20. It has two motorway edges of 3 km
between 10 and 20. It has four primary edges of 2 km: from 10 to -1, from -1 to 20, and
their reverses. Without the split, the graph would lose the primary road.

Example of the speed limits in stage 1: two primary roads join the junctions 10 and 20.
One is 2 km long and has a limit of 30 km/h: a car at the limit takes 2 / 30 hours, which
is 4 minutes. The other is 3 km long and has a limit of 90 km/h: 3 / 90 hours, which is
2 minutes. The longer road is the faster one. The two limits differ, so the two roads are
of two kinds, and both stay. With a limit of 30 km/h on both roads, they would be of one
kind, and only the road of 2 km would stay.

Example of stage 3: the road 0-4-3-2-1-5 has edges of 1 km, both ways, and
`max_km_between_nodes` is 2. The walk starts at node 0 and cuts at node 3, then at
node 1. The nodes 0, 1, 3 and 5 are kept. The edges 0-3 and 3-1 are 2 km long, and the
edge 1-5 is 1 km long.

Example of the classes in stage 3: the road 0-1-2-3-4 has edges of 1 km, both ways. It
is a motorway from node 0 to node 2, and a primary road from node 2 to node 4. Node 2
has two motorway edges and two primary edges, so it is kept. The nodes 1 and 3 are
removed. The contracted edges between 0 and 2 are motorway edges of 2 km, and the
contracted edges between 2 and 4 are primary edges of 2 km. A node is removed only when
all its edges have one class. With a primary edge from 2 to 1 only, node 1 is kept too.

HOW A PIECE IS SPLIT

A piece is split when one of its edges is a parallel edge. A two-way piece is split in
both directions. The middle of a piece with `k` shape points is its shape point number
`k // 2`, counted from 0. The middle of a piece without a shape point is the point
halfway between its two ends. The new node is at the middle. Each half has the class,
the access, the speed limits and the direction of the piece. The polyline of a half is the line through its two ends and
its shape points. The two halves share the length of the piece, and its weight in
each other metric, in proportion to the great-circle lengths of their polylines. The new nodes get the ids below zero and below
every id of the pieces: -1, then -2, when no piece has a negative id.

Example: the primary road above goes from junction 10 at (0, 0) to junction 20 at
(0, 0.03). Its shape points are (0.01, 0.01), (0.01, 0.015) and (0.01, 0.02). Its
middle is shape point number 1, (0.01, 0.015). The half from 10 keeps the shape point
(0.01, 0.01), and the half to 20 keeps (0.01, 0.02). The polylines of the two halves
have the same length, so each half is 2 km long.

WHY THE RESULT IS RIGHT

The two halves of a split piece have its length together, so stage 1 does not change the
length of a route. Each half has the new node at one end, and no other piece has this
node. So the second run of `build_csr_from_edges` drops no half.

A pass-through node offers no choice, so stage 3 does not change the length of a route
between two kept nodes. Stage 3 never makes an edge from a node to itself, nor a second
edge between two nodes. When a chain would give one, the function keeps the middle
node of the chain. So stage 3 keeps the new node of a split piece: the kept edge already
joins the two ends of its chain.

Example: the chains 0-1-3 and 0-2-3 would give two edges from 0 to 3. The first chain
loses node 1. The second chain keeps node 2.

THE C++ VERSION

`build_csr_from_edges`, `find_strongly_connected_components`, `keep_junctions_whole`,
`flag_nodes_where_values_change` and `contract_chains` have a C++ version
(`cpp/src/network_assembly.hpp`), which a network of the planet needs.
`flag_edges_between_flagged_nodes`, which finds the edges inside a set of nodes, has one in
`cpp/src/edge_selection.hpp`. This module uses these C++ versions when the extension is
built, and they take `array` or `memoryview` buffers. The
pure-Python versions give the same results. The namespace `python` of this module gives
them, for example `assembly.python.contract_chains`. The C++ version returns
memoryviews, and the Python version returns `array`s.

`scgraph.search.components` holds the functions of strongly connected components.
"""

import logging
import math
from array import array
from bisect import bisect_left
from collections.abc import Collection, Sequence
from functools import reduce
from itertools import accumulate, compress, repeat
from operator import add
from types import SimpleNamespace
from typing import NamedTuple

from scgraph.network_model.array_views import ExternalNodeIds
from scgraph.network_model import network_file
from scgraph.network_model.network_file import EDGE_ELEVATION_ARRAYS
from scgraph.geometry.coordinates import (
    UNITS_PER_DEGREE,
    get_units_per_degree,
)
from scgraph.search.components import (
    find_strongly_connected_components as find_strongly_connected_components,
    find_strongly_connected_components_python,
    keep_strongly_connected_components,
)
from scgraph.network_model.elevations import encode_decimetres
from scgraph.network_model.travel_profile_access import flag_edges_open_to
from scgraph.geometry.hilbert import hilbert_key
from scgraph.network_assembly.polylines import PieceArrays
from scgraph.network_model.reversed_shapes import find_shape_of_reverse_edge
from scgraph.geometry.distances import haversine
from scgraph.infrastructure.array_checks import is_sorted_from_zero
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_model.turn_restrictions import (
    add_junction_nodes,
    list_junctions_with_several_nodes,
)

try:
    from scgraph.cpp import flag_edges_between_flagged_nodes
except ImportError:
    from scgraph.network_assembly.edge_selection import (
        flag_edges_between_flagged_nodes,
    )

logger = logging.getLogger(__name__)

# A table for `bytes.translate`. It changes the flag of an edge into a mask for the access of
# this edge: the flag 1 becomes 255, which keeps the eight bits in an `&`, and the flag 0
# stays 0, which removes them
_BIT_MASK_OF_FLAG = bytes([0, 255]) + bytes(254)
# A large network can be built region by region. A "border node" is a node that the build adds
# where a road crosses the border of a region (`scgraph.sources.osm.region_cut`). Its id must not
# be the id of a node of OpenStreetMap. Those ids are below 2**34 today, so the ids of
# the border nodes start far above them. An id of this value or more is always a border node
FIRST_BORDER_NODE_ID = 2**50


def build_csr_from_edges_python(
    origins: Sequence[int],
    destinations: Sequence[int],
    weights: Sequence[int | float],
    edge_class_ids: Sequence[int] | None = None,
    edge_travel_profile_access: Sequence[int] | None = None,
    edge_speed_limits_in_hundredths_of_km_per_hour: Sequence[int] | None = None,
) -> tuple[array, array, array, array, array, array]:
    """Store edges by origin, in CSR arrays.

    Args:
        origins: The id of the origin of each edge in its source (int64).
        destinations: The id of the destination of each edge (int64).
        weights: The length of each edge (float64).
        edge_class_ids: The id of the class of each edge (uint8), or None for edges
            without classes.
        edge_travel_profile_access: The travel profile access of each edge (uint8),
            or None for edges without access.
        edge_speed_limits_in_hundredths_of_km_per_hour: The speed limit of each edge
            (uint16), 0 for an edge with no known speed limit. None when the source was
            read without the speed limits.

    Returns:
        `(external_node_ids, node_first_edge_ids, edge_destination_node_ids, weights, kept, parallel_edges)`.
        `external_node_ids` (int64) lists the ids of the ends, sorted, each once. Node `u`
        is the id at position `u`. The edges of node `u` are
        `edge_destination_node_ids[node_first_edge_ids[u]:node_first_edge_ids[u + 1]]` (int32),
        sorted by destination id, with their `weights`. `kept[a]` (int32) is the input index of
        edge `a`: the caller finds the shape of the edge with it. The function drops an
        edge from a node to itself, and an id that has only such edges gives no node.
        Of several edges between the same two nodes, the function keeps the shortest,
        and the first of the input when two are as short. `parallel_edges` (int32)
        lists the input indices of the parallel edges, in rising order. A parallel edge
        is the shortest edge of its kind between its two nodes, by the same rule, and it
        is not the kept edge. Two edges are of one kind when they have the same class,
        the same access and the same speed limit. When one of the three arrays is None,
        the other two make the kind. When the three are None, `parallel_edges` is empty.
    """
    arrays_that_make_the_kind = (
        edge_class_ids,
        edge_travel_profile_access,
        edge_speed_limits_in_hundredths_of_km_per_hour,
    )
    if not len(origins) == len(destinations) == len(weights) or any(
        values is not None and len(values) != len(origins)
        for values in arrays_that_make_the_kind
    ):
        raise ValueError(
            "expected one destination, one weight, one class, one access and one "
            "speed limit for each edge"
        )
    best = (
        {}
    )  # (origin, destination) -> input index of the shortest edge so far
    for i, edge in enumerate(zip(origins, destinations)):
        if (
            edge[0] != edge[1]
            and weights[i] < weights[best.setdefault(edge, i)]
        ):
            best[edge] = i
    # (origin, destination, kind) -> input index of the shortest edge so far
    shortest_edge_of_each_kind = {}
    # The kind of an edge is the tuple (class id, access, speed limit). Without any of the
    # three arrays, the list is empty: the loop below reads no edge, and no edge is parallel
    kind_of_each_edge = ()
    if any(values is not None for values in arrays_that_make_the_kind):
        kind_of_each_edge = zip(
            *(
                repeat(0) if values is None else values
                for values in arrays_that_make_the_kind
            )
        )
    for i, edge in enumerate(zip(origins, destinations, kind_of_each_edge)):
        if (
            edge[0] != edge[1]
            and weights[i]
            < weights[shortest_edge_of_each_kind.setdefault(edge, i)]
        ):
            shortest_edge_of_each_kind[edge] = i
    parallel_edges = sorted(
        i
        for edge, i in shortest_edge_of_each_kind.items()
        if best[edge[:2]] != i
    )
    external_node_ids = array("q", sorted({id for edge in best for id in edge}))
    position = {id: u for u, id in enumerate(external_node_ids)}
    rows = [[] for _ in external_node_ids]
    for (origin, destination), i in best.items():
        rows[position[origin]].append((position[destination], i))
    node_first_edge_ids, edge_destination_node_ids, kept = (
        array("i", [0]),
        array("i"),
        array("i"),
    )
    for row in rows:
        for destination_id, i in sorted(row):
            edge_destination_node_ids.append(destination_id)
            kept.append(i)
        node_first_edge_ids.append(len(edge_destination_node_ids))
    return (
        external_node_ids,
        node_first_edge_ids,
        edge_destination_node_ids,
        array("d", (weights[i] for i in kept)),
        kept,
        array("i", parallel_edges),
    )


class ContractedGraph(NamedTuple):
    """The result of `contract_chains`.

    Attributes:
        kept: The nodes of the input graph that stay, in rising order.
        node_first_edge_ids: For each kept node, the id of its first contracted
            edge, and one more value at the end: the count of the contracted edges.
        edge_destination_node_ids: The destination id of each contracted edge, as a position in `kept`.
        weights: The length of each contracted edge in km: the sum of its members.
        member_offsets: Where the members of each contracted edge start in `members`.
        members: The edges of the input graph that each contracted edge replaces, in
            travel order. The members of edge `i` are
            `members[member_offsets[i]:member_offsets[i + 1]]`.
    """

    kept: array | memoryview
    node_first_edge_ids: array | memoryview
    edge_destination_node_ids: array | memoryview
    weights: array | memoryview
    member_offsets: array | memoryview
    members: array | memoryview


def contract_chains_python(
    node_first_edge_ids: Sequence[int],
    edge_destination_node_ids: Sequence[int],
    weights: Sequence[int | float],
    node_mode_ids: Sequence[int] | None = None,
    max_km_between_nodes: float = math.inf,
    edge_class_ids: Sequence[int] | None = None,
    kept_node_flags: Sequence[int] | None = None,
) -> ContractedGraph:
    """Contract the chains of pass-through nodes of a graph.

    The module docstring (*How a run goes*, stage 3) gives the rule and an example. The
    function walks a chain from its canonical end: the start of a one-way chain, or the
    end with the lower index. A part of a chain that would give an edge from a node to
    itself, or another edge between the same two nodes, is split at its middle node. A cycle of
    pass-through nodes is walked from its lowest node, which is kept.

    Args:
        node_first_edge_ids: For each node, the id of its first edge, and one more
            value at the end: the count of the edges (int32).
        edge_destination_node_ids: The destination id of each edge (int32).
        weights: The length of each edge in km (float64).
        node_mode_ids: The node mode of each node (uint8), or None. A chain is never
            contracted across two node modes.
        max_km_between_nodes: The length in km at which a chain is cut. Along the chain,
            an edge ends at the first node where it is this long or longer. So an edge
            can be longer than this value, by less than the length of one input edge.
        edge_class_ids: The class of each edge (uint8), or None.
        kept_node_flags: One byte for each node, or None. A node with a byte other
            than 0 is never removed. `contract_chains_of_graph` computes these bytes
            with `_flag_nodes_to_keep`, which lists the nodes that must stay.

    Returns:
        A `ContractedGraph`.
    """
    n = len(node_first_edge_ids) - 1
    if (
        len(weights) != len(edge_destination_node_ids)
        or (node_mode_ids is not None and len(node_mode_ids) != n)
        or (kept_node_flags is not None and len(kept_node_flags) != n)
        or (
            edge_class_ids is not None
            and len(edge_class_ids) != len(edge_destination_node_ids)
        )
    ):
        raise ValueError(
            "expected one weight and one class per edge, and one node mode per node"
        )
    if (
        n < 0
        or node_first_edge_ids[n] != len(edge_destination_node_ids)
        or not is_sorted_from_zero(node_first_edge_ids)
    ):
        raise ValueError(
            "node_first_edge_ids must rise from 0 to the number of items"
        )
    rows = [
        edge_destination_node_ids[
            node_first_edge_ids[u] : node_first_edge_ids[u + 1]
        ]
        for u in range(n)
    ]
    ins = [[] for _ in range(n)]
    for u, row in enumerate(rows):
        if any(
            not 0 <= v < n or v == u or (i and v <= row[i - 1])
            for i, v in enumerate(row)
        ):
            raise IndexError("rows must rise within the nodes, without loops")
        for v in row:
            ins[v].append(u)

    def through(v):
        out, inn = list(rows[v]), sorted(ins[v])
        two_way = len(out) == 2 and out == inn
        one_way = len(out) == len(inn) == 1 and out != inn
        same = node_mode_ids is None or all(
            node_mode_ids[x] == node_mode_ids[v] for x in out + inn
        )
        return (
            (two_way or one_way)
            and same
            and (edge_class_ids is None or has_one_class(v, inn))
            and not (kept_node_flags is not None and kept_node_flags[v])
        )

    def has_one_class(v, inn):
        # The edges that leave v, then the edge that enters v from each node of inn
        edges = [
            *range(node_first_edge_ids[v], node_first_edge_ids[v + 1]),
            *(node_first_edge_ids[u] + bisect_left(rows[u], v) for u in inn),
        ]
        return len({edge_class_ids[a] for a in edges}) == 1

    def contract(s, a):
        nodes, path = [s], [a]  # walk to the next kept node
        while not keep[edge_destination_node_ids[path[-1]]]:
            v = edge_destination_node_ids[path[-1]]
            row, seen[v] = rows[v], True
            nodes.append(v)
            path.append(
                node_first_edge_ids[v] + (len(row) == 2 and row[0] == nodes[-2])
            )
        nodes.append(edge_destination_node_ids[path[-1]])
        # Cut where the length from the canonical end reaches max_km_between_nodes
        pieces, start, total = [], 0, 0.0
        for i in range(1, len(path) + 1):
            total += weights[path[i - 1]]
            if total >= max_km_between_nodes or i == len(path):
                pieces.append((start, i))
                start, total = i, 0.0
        pieces, both = pieces[::-1], len(rows[nodes[1]]) == 2
        while pieces:
            i, j = pieces.pop()
            b, e = nodes[i], nodes[j]
            if j - i > 1 and (b == e or exists(b, e) or both and exists(e, b)):
                pieces += [(i + (j - i) // 2, j), (i, i + (j - i) // 2)]
                continue
            keep[b] = keep[e] = True
            emit(b, e, path[i:j], path[i:j])
            if both:
                back = [
                    node_first_edge_ids[nodes[k + 1]]
                    + bisect_left(rows[nodes[k + 1]], nodes[k])
                    for k in range(i, j)
                ]
                emit(e, b, back[::-1], back)

    def emit(u, v, members, canonical):
        # Summed in order from the canonical end, as C++ does (sum() compensates
        # since Python 3.12)
        km = reduce(add, (weights[a] for a in canonical), 0.0)
        edges.append((u, v, km, members))
        pairs.add((u, v))

    def exists(u, v):  # an input edge, or an edge made
        return (u, v) in pairs or v in rows[u]

    chain = [through(v) for v in range(n)]
    keep, seen = [not c for c in chain], [False] * n
    edges = [
        (u, edge_destination_node_ids[a], weights[a], [a])
        for u in range(n)
        for a in range(node_first_edge_ids[u], node_first_edge_ids[u + 1])
        if keep[u] and keep[edge_destination_node_ids[a]]
    ]
    pairs = set()  # (origin, destination id) of the edges made by contraction
    for s in range(n):
        for a in range(node_first_edge_ids[s], node_first_edge_ids[s + 1]):
            if (
                not chain[s]
                and chain[edge_destination_node_ids[a]]
                and not seen[edge_destination_node_ids[a]]
            ):
                contract(s, a)
    for v in range(n):
        if chain[v] and not seen[v]:
            keep[v] = seen[v] = True
            contract(v, node_first_edge_ids[v])
    kept = array("i", (v for v in range(n) if keep[v]))
    position = {v: i for i, v in enumerate(kept)}
    edges.sort(key=lambda edge_: edge_[:2])
    edge_counts = [0] * len(kept)
    for edge_ in edges:
        edge_counts[position[edge_[0]]] += 1
    return ContractedGraph(
        kept,
        array("i", accumulate(edge_counts, initial=0)),
        array("i", (position[edge_[1]] for edge_ in edges)),
        array("d", (edge_[2] for edge_ in edges)),
        array("i", accumulate((len(edge_[3]) for edge_ in edges), initial=0)),
        array("i", (a for edge_ in edges for a in edge_[3])),
    )


def flag_nodes_where_values_change_python(
    node_first_edge_ids: Sequence[int],
    edge_destination_node_ids: Sequence[int],
    values: Sequence[int],
) -> array:
    """Flag each node where a route can change its value in an array of the edges.
    Such a route enters the node `v` by an edge `a` from a node `u`, and leaves it by
    an edge `b` to a node other than `u`, with `values[a] != values[b]`. So the rule
    compares the values in each direction. A node with no such pair of edges is a
    node that `contract_chains` may remove without a change of value along a chain.

    Example: the road 1-2-3 goes both ways. Its edges from 1 to 2, from 2 to 1 and
    from 3 to 2 have the value 3, and its edge from 2 to 3 the value 2. A route from
    1 enters 2 with 3 and leaves it with 2, so node 2 is flagged.

    Args:
        node_first_edge_ids: For each node, the id of its first edge, and one more
            value at the end: the count of the edges (int32).
        edge_destination_node_ids: The destination id of each edge (int32).
        values: The value of each edge (uint8).

    Returns:
        One byte for each node (uint8): 1 for a flagged node, and 0 otherwise.

    Raises:
        ValueError: `values` does not have one value for each edge.
    """
    if len(values) != len(edge_destination_node_ids):
        raise ValueError("expected one value per edge")
    flags = array("B", bytes(len(node_first_edge_ids) - 1))
    for u in range(len(flags)):
        for a in range(node_first_edge_ids[u], node_first_edge_ids[u + 1]):
            v = edge_destination_node_ids[a]
            flags[v] = flags[v] or any(
                edge_destination_node_ids[b] != u and values[b] != values[a]
                for b in range(
                    node_first_edge_ids[v], node_first_edge_ids[v + 1]
                )
            )
    return flags


# The pure-Python functions are in this module, so the choice follows their
# definitions. The C++ `contract_chains` returns a plain tuple, which the caller unpacks.
try:
    from scgraph.cpp import (
        build_csr_from_edges,
        contract_chains,
        flag_nodes_where_values_change,
    )
except ImportError:
    build_csr_from_edges = build_csr_from_edges_python
    contract_chains = contract_chains_python
    flag_nodes_where_values_change = flag_nodes_where_values_change_python


def _list_edges(pieces, skipped=frozenset()):
    """List the edges of `pieces`: two for a two-way piece, and one for a one-way piece
    in its direction. A piece of `skipped` gives no edge.

    Returns:
        Eight arrays, with one value for each edge: the index of its piece, 1 if it
        goes against its piece and 0 otherwise, the id of its origin, the id of its
        destination, its length in km, the id of its class, its travel profile access,
        and its speed limit in its own direction. Each of the last three arrays is None
        when the pieces do not hold this value.
    """
    piece, back = array("i"), array("b")
    for i, direction in enumerate(pieces.directions):
        if i in skipped:
            continue
        for reverse in (0, 1) if direction == 0 else (int(direction < 0),):
            piece.append(i)
            back.append(reverse)
    ends, class_ids = (pieces.origins, pieces.destinations), None
    if len(pieces.class_ids):
        class_ids = array("B", (pieces.class_ids[i] for i in piece))
    access, access_of_pieces = None, pieces.travel_profile_access
    if len(access_of_pieces):
        access = array(
            "B", (access_of_pieces[2 * i + b] for i, b in zip(piece, back))
        )
    speed_limits, speed_limits_of_pieces = None, pieces.speed_limits
    if len(speed_limits_of_pieces):
        speed_limits = array(
            "H",
            (speed_limits_of_pieces[2 * i + b] for i, b in zip(piece, back)),
        )
    return [
        piece,
        back,
        array("q", (ends[b][i] for i, b in zip(piece, back))),
        array("q", (ends[1 - b][i] for i, b in zip(piece, back))),
        array("d", (pieces.km[i] for i in piece)),
        class_ids,
        access,
        speed_limits,
    ]


def _split_pieces(pieces, split_pieces, first_new_id):
    """Split pieces in two halves, by the rule of the module docstring (*How a piece is
    split*).

    Args:
        pieces: The pieces, with their classes and their access.
        split_pieces: The indices of the pieces to split.
        first_new_id: The id of the new node of the first split piece. Each next new
            node gets the id below.

    Returns:
        The halves, as pieces kept in memory. The pieces `2 * j` and `2 * j + 1` are the
        halves of piece `split_pieces[j]`: from its origin to the new node, then from the new
        node to its destination.
    """
    halves = PieceArrays(tolerance_meters=None, metrics=pieces.metrics)
    metric_count = len(pieces.metrics)
    for j, i in enumerate(split_pieces):
        first, last = (
            pieces.piece_first_shape_point_ids[i],
            pieces.piece_first_shape_point_ids[i + 1],
        )
        units = [  # the latitude, then the longitude of each point, in 1e-7 degree
            *pieces.ends[4 * i : 4 * i + 2],
            *pieces.points[2 * first : 2 * last],
            *pieces.ends[4 * i + 2 : 4 * i + 4],
        ]
        # The points of the piece in degrees: its origin, its shape points, its
        # destination
        line = [
            [latitude / UNITS_PER_DEGREE, longitude / UNITS_PER_DEGREE]
            for latitude, longitude in zip(units[0::2], units[1::2])
        ]
        if len(line) == 2:
            # No shape point: the middle is the point halfway between the two ends
            line.insert(1, [(a + b) / 2 for a, b in zip(*line)])
        middle = len(line) // 2  # shape point number k // 2 is point 1 + k // 2
        lengths = [haversine(p, q) for p, q in zip(line, line[1:])]
        # fsum gives the same sum on every version of Python
        total, km = math.fsum(lengths), pieces.km[i]
        first_length = math.fsum(lengths[:middle])
        weights = pieces.metric_weights[
            metric_count * i : metric_count * (i + 1)
        ]
        # The length and the weight in each other metric of the first half
        first_km, *first_weights = (
            value * first_length / total if total else value / 2
            for value in (km, *weights)
        )
        new_id, direction = first_new_id - j, pieces.directions[i]
        class_id = pieces.class_ids[i]
        way_id = pieces.way_ids[i] if len(pieces.way_ids) else None
        flags = pieces.is_bridge_or_tunnel
        is_bridge_or_tunnel = flags[i] if len(flags) else None
        access = pieces.travel_profile_access
        access_of_piece = access[2 * i : 2 * i + 2] if len(access) else None
        speed_limits = pieces.speed_limits[2 * i : 2 * i + 2]
        halves.append(
            pieces.origins[i],
            new_id,
            first_km,
            direction,
            [line[0], line[middle]],
            line[1:middle],
            class_id,
            way_id,
            is_bridge_or_tunnel,
            first_weights,
            access_of_piece,
            speed_limits,
        )
        halves.append(
            new_id,
            pieces.destinations[i],
            km - first_km,
            direction,
            [line[middle], line[-1]],
            line[middle + 1 : -1],
            class_id,
            way_id,
            is_bridge_or_tunnel,
            [weight - first for weight, first in zip(weights, first_weights)],
            access_of_piece,
            speed_limits,
        )
    halves.flush()
    return halves


def build_graph_from_pieces(
    pieces: PieceArrays,
) -> dict[str, array | memoryview]:
    """Build a graph from the pieces of ways.

    A two-way piece gives two edges, and a one-way piece gives one edge in its
    direction. Of several edges between the same two nodes, the shortest is kept. A
    longer edge stays too when it is the shortest one with its class, its access and its
    speed limit, because it can be the fastest one. Its piece is split in two halves,
    with a new node between them. The module docstring gives the rule with an example
    (*How a run goes*, stage 1, and *How a piece is split*).

    Args:
        pieces: The pieces, as `scgraph.sources.osm.reader.build_way_pieces` fills them.

    Returns:
        The graph as a dict of arrays: `node_first_edge_ids`, `edge_destination_node_ids`, `metric_length`,
        `node_points`, `edge_first_shape_point_ids`, `shape_points` and `external_node_ids`, and
        `edge_class_ids` when the pieces have classes. The module docstring describes
        them. `edge_travel_profile_access` gives the access of each edge, when the
        pieces have access. When the pieces have way ids, `edge_way_ids` gives the id of the way
        of each edge. It is not an array of a network file: the caller removes it
        when the turn restrictions are applied. `edge_is_bridge_or_tunnel` gives
        the flag of the piece of each edge, when the pieces come from ways.
        `edge_speed_limits_in_hundredths_of_km_per_hour` gives the speed limit of each edge
        in its direction, when the pieces have speed limits.
        `metric_<name>` gives the weight of each edge in each metric of the
        `metrics` of the pieces.

    Raises:
        ValueError: Every piece joins a node to itself. Or some pieces have a class
            and the others have none.
    """
    pieces.flush()
    if len(pieces.class_ids) not in (0, len(pieces.km)):
        raise ValueError("Some pieces have a class and the others have none")
    piece, back, *columns = _list_edges(pieces)
    (
        external_node_ids,
        node_first_edge_ids,
        edge_destination_node_ids,
        weights,
        kept,
        parallel_edges,
    ) = build_csr_from_edges(*columns)
    if not len(external_node_ids):
        raise ValueError("The pieces join no two points: every one is a loop")
    # The new nodes get the ids below zero and below every id of the pieces. The
    # ids are sorted, so the first one is the lowest.
    split_pieces = sorted({piece[e] for e in parallel_edges})
    halves = _split_pieces(
        pieces,
        split_pieces,
        ExternalNodeIds.get_first_added_id(external_node_ids[0]),
    )
    # The edges below this index are edges of `pieces`. The others are edges of `halves`.
    first_edge_of_halves = len(piece)
    if split_pieces:
        # The edges are stored again, with the halves in place of the split pieces.
        # The split pieces are gone from this second run. So the next shortest edge of
        # each kind would now count as a parallel edge, although the halves already
        # give a shorter road of this kind. Without the arrays that make the kind, the
        # run finds no parallel edge.
        piece = back = columns = None  # freed before the edges are listed again
        piece, back, *columns = _list_edges(pieces, set(split_pieces))
        first_edge_of_halves = len(piece)
        for column, more in zip((piece, back, *columns), _list_edges(halves)):
            if column is not None:
                column.extend(more)
        (
            external_node_ids,
            node_first_edge_ids,
            edge_destination_node_ids,
            weights,
            kept,
            _,
        ) = build_csr_from_edges(*columns[:3])
    node_points = array("i", bytes(8 * len(external_node_ids)))
    points, edge_first_shape_point_ids = array("i"), array("i", [0])
    edge_way_ids, edge_is_bridge_or_tunnel = array("q"), array("B")
    metric_count = len(pieces.metrics)
    metric_weights = [array("d") for _ in pieces.metrics]
    for u in range(len(external_node_ids)):
        for a in range(node_first_edge_ids[u], node_first_edge_ids[u + 1]):
            i, b = piece[kept[a]], back[kept[a]]
            source_pieces = pieces if kept[a] < first_edge_of_halves else halves
            for k, weights_of_metric in enumerate(metric_weights):
                weights_of_metric.append(
                    source_pieces.metric_weights[metric_count * i + k]
                )
            if len(pieces.way_ids):
                edge_way_ids.append(source_pieces.way_ids[i])
            if len(pieces.is_bridge_or_tunnel):
                flag = source_pieces.is_bridge_or_tunnel[i]
                edge_is_bridge_or_tunnel.append(flag)
            e = source_pieces.ends[4 * i : 4 * i + 4]
            # e holds the points of the two ends of the piece, in the order of the
            # piece. For an edge that goes against the piece, the ends swap.
            origin, destination = (e[2:], e[:2]) if b else (e[:2], e[2:])
            v = edge_destination_node_ids[a]
            node_points[2 * u], node_points[2 * u + 1] = origin
            node_points[2 * v], node_points[2 * v + 1] = destination
            first, last = (
                source_pieces.piece_first_shape_point_ids[i],
                source_pieces.piece_first_shape_point_ids[i + 1],
            )
            line = array("i", source_pieces.points[2 * first : 2 * last])
            if b:  # its points from the destination
                line[0::2], line[1::2] = line[-2::-2], line[-1::-2]
            points.extend(line)
            edge_first_shape_point_ids.append(len(points) // 2)
    graph = {
        "node_first_edge_ids": node_first_edge_ids,
        "edge_destination_node_ids": edge_destination_node_ids,
        "metric_length": weights,
        "node_points": node_points,
        "edge_first_shape_point_ids": edge_first_shape_point_ids,
        "shape_points": points,
        "external_node_ids": external_node_ids,
    }
    if columns[3] is not None:
        graph["edge_class_ids"] = array("B", (columns[3][i] for i in kept))
    if columns[4] is not None:
        graph["edge_travel_profile_access"] = array(
            "B", (columns[4][i] for i in kept)
        )
    if columns[5] is not None:
        graph["edge_speed_limits_in_hundredths_of_km_per_hour"] = array(
            "H", (columns[5][i] for i in kept)
        )
    if edge_way_ids:
        graph["edge_way_ids"] = edge_way_ids
    if edge_is_bridge_or_tunnel:
        graph["edge_is_bridge_or_tunnel"] = edge_is_bridge_or_tunnel
    for name, weights_of_metric in zip(pieces.metrics, metric_weights):
        graph[f"metric_{name}"] = weights_of_metric
    return graph


def assemble_network(
    graph: dict[str, array | memoryview],
    *,
    max_km_between_nodes: float,
    min_node_count_of_component: int | None,
    travel_profile_count: int = 0,
) -> dict[str, array]:
    """Turn a graph into the arrays of a network file.

    The function runs stages 2 to 5 of the module docstring. It keeps the strongly
    connected components (`keep_components`), contracts the chains, joins the shapes
    of the contracted edges, and numbers the nodes (`order_nodes`). The stage that
    keeps the components and the stage that contracts the chains log their counts
    at DEBUG.

    Args:
        graph: The graph, as `build_graph_from_pieces` returns it, with `node_mode_ids`
            if it has several node modes. The function empties this dict, to free it.
        max_km_between_nodes: The length in km at which `contract_chains` cuts a chain.
        min_node_count_of_component: The smallest number of nodes of a kept
            component. None keeps only the largest component, and 0 keeps every
            node and every edge.
        travel_profile_count: The count of the rows of the travel profile table
            of `edge_travel_profile_access`, as `keep_components` takes it.

    Returns:
        The arrays of the network file, as `network_file.write` takes them, and
        `node_mode_ids` if the graph has several node modes.
    """
    graph = keep_components(
        graph,
        min_node_count_of_component,
        travel_profile_count=travel_profile_count,
    )
    return order_nodes(
        contract_chains_of_graph(
            graph, max_km_between_nodes=max_km_between_nodes
        )
    )


def contract_chains_of_graph(
    graph: dict[str, array | memoryview],
    *,
    max_km_between_nodes: float,
    node_mode_ids_to_keep: Collection[int] = (),
) -> dict[str, array | memoryview]:
    """Remove the nodes where a route has no choice, such as a node in the middle of a
    road. One contracted edge replaces the edges on both sides of these nodes.

    `contract_chains` finds the nodes to remove and sums the lengths. This function calls
    it, then gives each contracted edge its other values: the shape, the class, the
    elevations, and the weight in each other metric. These are the stages 3 and 4 of the
    module docstring, with examples. A build calls the function
    (`assemble_network`). `derive_network_file` calls it too, for the junctions that
    lost their streets. The function logs its counts at DEBUG.

    Example: the road A-B-C has the edges A-B, of 1 km and 0.25 h, and B-C, of 2 km and
    0.5 h. The function removes B. The contracted edge A-C has 3 km and 0.75 h, and its
    shape passes through the point of B.

    Args:
        graph: The graph, with `node_mode_ids` if it has several node modes. The
            edges of each node are sorted by destination id, and no edge has a
            reversed shape. The function empties this dict, to free it.
        max_km_between_nodes: The length in km at which `contract_chains` cuts a chain.
        node_mode_ids_to_keep: The ids of the node modes whose nodes all stay, such as
            the node mode of the airports. An airport with two flights has two neighbors,
            but it is not a point in the middle of one long flight.

    Returns:
        The graph of the kept nodes, in the same order.
    """
    with log_step(
        logger, "contract the chains", count_nodes_and_edges(graph)
    ) as counts:
        node_mode_ids, edge_class_ids = graph.get("node_mode_ids"), graph.get(
            "edge_class_ids"
        )
        elevations = {
            name: graph[name] for name in EDGE_ELEVATION_ARRAYS if name in graph
        }
        arrays_equal_along_chain = {
            name: memoryview(graph[name])
            for name in network_file.list_arrays_of_entity(graph, "edge")
            if network_file.get_array_format(name).is_equal_along_chain
        }
        (
            kept,
            node_first_edge_ids,
            edge_destination_node_ids,
            weights,
            member_offsets,
            members,
        ) = contract_chains(
            graph["node_first_edge_ids"],
            graph["edge_destination_node_ids"],
            graph["metric_length"],
            node_mode_ids=node_mode_ids,
            max_km_between_nodes=max_km_between_nodes,
            edge_class_ids=edge_class_ids,
            kept_node_flags=_flag_nodes_to_keep(
                graph, arrays_equal_along_chain, node_mode_ids_to_keep
            ),
        )
        uncontracted_graph, graph = graph, {
            "node_first_edge_ids": node_first_edge_ids,
            "edge_destination_node_ids": edge_destination_node_ids,
            "metric_length": weights,
            **_select_nodes(graph, kept),
        }
        if "shape_points" in uncontracted_graph:
            graph["shape_points"], graph["edge_first_shape_point_ids"] = (
                build_chain_shapes(uncontracted_graph, member_offsets, members)
            )
        # The members of a contracted edge are the edges that it replaces. A route through
        # the contracted edge takes them all, so its hours are the sum of their hours. The
        # same holds for each metric. `contract_chains` already summed the lengths
        for name in uncontracted_graph:
            if name.startswith("metric_") and name != "metric_length":
                graph[name] = array(
                    "d",
                    (
                        math.fsum(
                            uncontracted_graph[name][m]
                            for m in members[first:last]
                        )
                        for first, last in zip(
                            member_offsets, member_offsets[1:]
                        )
                    ),
                )
        # The caller still holds this dict. Empty it here, to free its arrays now
        uncontracted_graph.clear()
        # The members of a contracted edge have one value in each of these
        # arrays, so the first member gives it
        for name, values in arrays_equal_along_chain.items():
            graph[name] = array(
                values.format, (values[members[i]] for i in member_offsets[:-1])
            )
        # A contracted edge climbs and descends what its members do, because
        # each node of a chain is a sample of the elevations. Its steepest
        # grade is the steepest grade of a member.
        for name in ("edge_elevation_gains_dm", "edge_elevation_losses_dm"):
            if name in elevations:
                graph[name] = encode_decimetres(
                    sum(elevations[name][m] for m in members[first:last]) / 10
                    for first, last in zip(member_offsets, member_offsets[1:])
                )
        if "edge_steepest_grades_permille" in elevations:
            grades = elevations["edge_steepest_grades_permille"]
            graph["edge_steepest_grades_permille"] = array(
                "H",
                (
                    max(grades[m] for m in members[first:last])
                    for first, last in zip(member_offsets, member_offsets[1:])
                ),
            )
        counts.update(count_nodes_and_edges(graph, "kept_"))
    return graph


def forbid_turns(
    graph: dict[str, array | memoryview],
    forbidden_turns: dict[tuple[int, ...], int],
) -> dict[str, array | memoryview]:
    """Add to a graph the nodes that make it follow forbidden turns
    (`scgraph.network_model.turn_restrictions` explains the method). The function logs its counts
    at DEBUG.

    Args:
        graph: The graph, as `build_graph_from_pieces` returns it, with
            `node_mode_ids` if it has several node modes.
        forbidden_turns: The forbidden turns, each as a tuple of three node ids or
            more, with the access that it closes, as `add_junction_nodes` takes
            them. A forbidden turn names edges of roads only: a connector is never
            the last edge of a forbidden turn.

    Returns:
        The graph with the added nodes. An added node comes right after the node of
        its junction. It has the values of this node in each array of the nodes.
        Each edge of the new graph has the shape of the edge of `graph` between the
        same two points, and its values in each array of the edges
        (`network_file.list_arrays_of_entity`). Its travel profile access loses the
        bits of the travel profiles that may not make its turn. Without a
        forbidden turn, the function returns `graph` itself.
    """
    if not forbidden_turns:
        return graph
    with log_step(
        logger,
        "forbid the turns",
        {
            "forbidden_turns": len(forbidden_turns),
            **count_nodes_and_edges(graph),
        },
    ) as counts:
        (
            node_first_edge_ids,
            edge_destination_node_ids,
            given_node_ids,
            given_edge_ids,
            edge_travel_profile_access,
        ) = add_junction_nodes(
            graph["node_first_edge_ids"],
            graph["edge_destination_node_ids"],
            forbidden_turns,
            graph.get("edge_travel_profile_access"),
        )
        starts, line = (
            graph["edge_first_shape_point_ids"],
            graph["shape_points"],
        )
        edge_first_shape_point_ids, shape_points = array("i", [0]), array("i")
        for edge_id in given_edge_ids:
            shape_points.extend(
                line[2 * starts[edge_id] : 2 * starts[edge_id + 1]]
            )
            edge_first_shape_point_ids.append(len(shape_points) // 2)
        new = {
            "node_first_edge_ids": node_first_edge_ids,
            "edge_destination_node_ids": edge_destination_node_ids,
            "edge_first_shape_point_ids": edge_first_shape_point_ids,
            "shape_points": shape_points,
        }
        if edge_travel_profile_access is not None:
            new["edge_travel_profile_access"] = edge_travel_profile_access
        for name in network_file.list_arrays_of_entity(graph, "edge"):
            if name in new:
                continue
            values = memoryview(graph[name])
            new[name] = array(
                values.format, (values[e] for e in given_edge_ids)
            )
        new.update(_select_nodes(graph, given_node_ids))
        counts.update(count_nodes_and_edges(new, "new_"))
    return new


def _flag_nodes_to_keep(graph, arrays_equal_along_chain, node_mode_ids_to_keep):
    """Find the nodes that must stay, even when they have two neighbors only. Return one
    byte for each node of `graph`, 1 for such a node, or None when every byte is 0.

    The byte is 1 for:

    - a node of a junction with several nodes, which a turn restriction needs
      (`scgraph.network_model.turn_restrictions`);
    - a node where a route can change its value in one of `arrays_equal_along_chain`
      (`flag_nodes_where_values_change`). Example: a road is open to trucks up to this
      node, and closed to them after it. One edge could not say both. The classes are not
      in this test, because `contract_chains` compares them;
    - a node of a node mode of `node_mode_ids_to_keep`, such as an airport.
    """
    flags = bytearray(len(graph["external_node_ids"]))
    if node_mode_ids_to_keep:
        flags = bytearray(
            node_mode_id in node_mode_ids_to_keep
            for node_mode_id in graph["node_mode_ids"]
        )
    for junction in list_junctions_with_several_nodes(
        graph["external_node_ids"], graph.get("node_mode_ids")
    ):
        flags[junction.start : junction.stop] = bytes([1]) * len(junction)
    for name, values in arrays_equal_along_chain.items():
        if name == "edge_class_ids":
            continue  # `contract_chains` compares the classes itself
        # `flag_nodes_where_values_change` compares values of one byte, and a speed
        # limit has two bytes. Two limits differ when at least one of their two bytes
        # differs. So this loop calls the function once for each byte, and keeps a
        # node that one of the calls flags. Example, for the limits of two edges that
        # meet at a node, in hundredths of km/h:
        #
        # | Limits      | High bytes   | Low bytes    | The node         |
        # |-------------|--------------|--------------|------------------|
        # | 5000, 5000  | 0x13, 0x13   | 0x88, 0x88   | can be removed   |
        # | 5000, 5256  | 0x13, 0x14   | 0x88, 0x88   | is kept          |
        # | 5256, 5257  | 0x14, 0x14   | 0x88, 0x89   | is kept          |
        for byte_index in range(values.itemsize):
            bytes_of_values = values.cast("B")[byte_index :: values.itemsize]
            flags = bytearray(
                map(
                    max,
                    flags,
                    flag_nodes_where_values_change(
                        graph["node_first_edge_ids"],
                        graph["edge_destination_node_ids"],
                        bytes_of_values.tobytes(),
                    ),
                )
            )
    return array("B", flags) if any(flags) else None


def keep_junctions_whole_python(
    external_node_ids: array | memoryview,
    node_mode_ids: array | memoryview | None,
    is_node_kept: bytes | array | memoryview,
    labels: array | memoryview,
) -> tuple[bytearray, array]:
    """Keep the other nodes of each junction that has a kept node
    (`scgraph.network_model.turn_restrictions`). A route may start at the first node of a
    junction, even when no edge enters this node.

    Args:
        external_node_ids: The external id of each node.
        node_mode_ids: The node mode id of each node, or None for a graph of one
            node mode.
        is_node_kept: One byte for each node: 1 for a kept node, as
            `keep_strongly_connected_components` returns it.
        labels: The number of the component of each node, from the same call.

    Returns:
        `(is_node_kept, labels)` with the nodes that the function adds. Such a node
        gets the label of the first kept node of its junction. So `renumber_nodes`
        and `select_edges` keep its edges to the kept nodes of this component.

    Raises:
        ValueError: The arrays do not have one value for each node.
    """
    node_count = len(external_node_ids)
    if (
        node_mode_ids is not None and len(node_mode_ids) != node_count
    ) or not len(is_node_kept) == len(labels) == node_count:
        raise ValueError(
            "expected one node mode, one flag and one label per node"
        )
    is_node_kept, labels = bytearray(is_node_kept), array("i", labels)
    for junction in list_junctions_with_several_nodes(
        external_node_ids, node_mode_ids
    ):
        kept_node_id = next((u for u in junction if is_node_kept[u]), None)
        if kept_node_id is not None:
            for node_id in junction:
                if not is_node_kept[node_id]:
                    is_node_kept[node_id] = 1
                    labels[node_id] = labels[kept_node_id]
    return is_node_kept, labels


# The pure-Python function is in this module, so the choice follows its definition
try:
    from scgraph.cpp import keep_junctions_whole
except ImportError:
    keep_junctions_whole = keep_junctions_whole_python


def keep_components(
    graph: dict[str, array | memoryview],
    min_node_count_of_component: int | None,
    *,
    keeps_edge_order: bool = False,
    travel_profile_count: int = 0,
) -> dict[str, array]:
    """Keep the strongly connected components of a graph (stage 2 of the module
    docstring). The function logs its counts at DEBUG.

    Args:
        graph: The graph, as `build_graph_from_pieces` returns it. The function
            empties this dict, to free it, unless it returns it.
        min_node_count_of_component: The smallest number of nodes of a kept
            component. None keeps only the largest component. 0 keeps every node
            and every edge: the function returns `graph`.
        keeps_edge_order: Whether the edges of each node keep their order, as in
            `order_nodes`. False sorts them by their new destination id.
        travel_profile_count: The count of the rows of the travel profile table
            of `edge_travel_profile_access`, or 0 for a graph without this array.
            With 2 rows or more, each travel profile keeps the components of
            its own edges (`keep_components_of_each_travel_profile`), in place
            of the components of all the edges.

    Returns:
        The graph of the kept nodes, with the edges between two nodes of one
        component. A junction with a node in a kept component keeps all its nodes
        (`scgraph.network_model.turn_restrictions`).
    """
    if min_node_count_of_component == 0:
        # A number above 0 drops each edge between two components, also a
        # one-way edge that is on no cycle. 0 keeps these edges too.
        return graph
    with log_step(
        logger,
        "keep the strongly connected components",
        count_nodes_and_edges(graph),
    ) as counts:
        labels = is_edge_kept = None
        if travel_profile_count > 1:
            access, is_node_kept, is_edge_kept = (
                keep_components_of_each_travel_profile(
                    graph["node_first_edge_ids"],
                    graph["edge_destination_node_ids"],
                    graph["external_node_ids"],
                    graph.get("node_mode_ids"),
                    graph["edge_travel_profile_access"],
                    travel_profile_count,
                    min_node_count_of_component,
                )
            )
            graph["edge_travel_profile_access"] = access
        else:
            is_node_kept, labels = keep_junctions_whole(
                graph["external_node_ids"],
                graph.get("node_mode_ids"),
                *keep_strongly_connected_components(
                    graph["node_first_edge_ids"],
                    graph["edge_destination_node_ids"],
                    min_node_count_of_component,
                ),
            )
        kept_nodes = array(
            "i", compress(range(len(is_node_kept)), is_node_kept)
        )
        given, graph = graph, renumber_nodes(
            graph, kept_nodes, labels, keeps_edge_order, is_edge_kept
        )
        given.clear()  # freed now, not when the caller lets it go: one copy at a time
        counts.update(count_nodes_and_edges(graph, "kept_"))
    return graph


def keep_components_of_each_travel_profile(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    external_node_ids: array | memoryview,
    node_mode_ids: array | memoryview | None,
    edge_travel_profile_access: bytes | array | memoryview,
    travel_profile_count: int,
    min_node_count_of_component: int | None,
) -> tuple[array, bytes, bytes]:
    """Keep the strongly connected components of each travel profile of a graph.

    A search of one travel profile must find a route between two nodes that this
    profile can take. So each travel profile keeps the strongly connected
    components of its own edges, as `keep_strongly_connected_components` chooses
    them. The edges of a travel profile are the edges whose access has the bit of
    the profile (`scgraph.network_model.travel_profile_access`). An edge outside the
    kept components of a travel profile loses the bit of this profile. An access of
    255, open to every travel profile, that loses a bit gets the bits of the other
    rows.
    A junction with a node in a kept component of a travel profile keeps all its
    nodes for this profile (`keep_junctions_whole`). A node stays when it is in a
    kept component of one travel profile, and an edge stays when its access is not
    0. So the largest component of each travel profile stays, also when the
    components of two travel profiles share no node.

    Example: with the rows car and foot, the edge 0 -> 1 has the access 3 (car
    and foot), and the edge 1 -> 0 has the access 2 (foot only). With
    `min_node_count_of_component=2`, car has no component of two nodes, so the
    edge 0 -> 1 gets the access 2. Foot keeps both edges and both nodes.

    Args:
        node_first_edge_ids: The id of the first edge of each node, then the count
            of the edges.
        edge_destination_node_ids: The destination of each edge.
        external_node_ids: The external id of each node.
        node_mode_ids: The node mode id of each node, or None for a graph of one
            node mode.
        edge_travel_profile_access: The access of each edge. The function does not
            change it.
        travel_profile_count: The count of the rows of the travel profile table, 2
            or more. A table of one row needs no call: the components of all the
            edges are the components of its travel profile.
        min_node_count_of_component: As in `keep_strongly_connected_components`.

    Returns:
        `(edge_travel_profile_access, is_node_kept, is_edge_kept)`: a new array
        with the access of each edge (uint8), and one byte for each node and for
        each edge, 1 for a kept one. A dropped edge has the access 0.
    """
    # A network of the planet has millions of edges, and a Python loop over them is slow. So
    # the code below reads a whole array of bytes as one large integer. One `|` or one `&`
    # between two of these integers then does the work for every byte. Example with two
    # nodes: the flags [1, 0] and [1, 1] are the integers 0x0100 and 0x0101. Their `|` is
    # 0x0101, which is the flags [1, 1].
    access = bytes(edge_travel_profile_access)
    # The flags of the nodes, as such an integer: no node is in a kept component yet
    is_node_in_kept_component = 0
    access_of_every_row = (1 << travel_profile_count) - 1
    for travel_profile_id in range(travel_profile_count):
        bit = 1 << travel_profile_id
        is_in_component, labels = keep_strongly_connected_components(
            node_first_edge_ids,
            edge_destination_node_ids,
            min_node_count_of_component,
            flag_edges_open_to(travel_profile_id, access),
        )
        is_in_kept_component, labels = keep_junctions_whole(
            external_node_ids, node_mode_ids, is_in_component, labels
        )
        is_node_in_kept_component |= int.from_bytes(is_in_kept_component)
        # memoryview casts only to or from bytes: the labels [4, 9] become 8 bytes,
        # then two int32 again, from the C++ kernel or from Python alike.
        labels = memoryview(labels).cast("B").cast("i")
        # An edge of the profile keeps the bit when its two nodes are in one kept
        # component
        keeps_bit = flag_edges_between_flagged_nodes(
            node_first_edge_ids,
            edge_destination_node_ids,
            is_in_kept_component,
            labels,
        )
        access_without_bit = access.translate(
            bytes(
                (access_of_every_row if value == 255 else value) & ~bit
                for value in range(256)
            )
        )
        # `access_without_bit` holds the access of each edge without the bit of this
        # travel profile. An edge that keeps the bit must get its whole access back.
        # Example: car has the bit 1 and foot has the bit 2. An edge with the access 3 is
        # open to both, and its access without the bit of car is 2.
        # - The edge keeps the bit, so its mask is 255: 2 | (3 & 255) = 3.
        # - The edge loses the bit, so its mask is 0: 2 | (3 & 0) = 2, foot only.
        # An edge that is not open to car has no such bit, so nothing changes for it.
        access = (
            int.from_bytes(access_without_bit)
            | int.from_bytes(access)
            & int.from_bytes(bytes(keeps_bit).translate(_BIT_MASK_OF_FLAG))
        ).to_bytes(len(access))
    # An edge of the access 0 is open to no travel profile
    is_edge_open = access.translate(bytes([0]) + bytes([1]) * 255)
    return (
        array("B", access),
        is_node_in_kept_component.to_bytes(len(node_first_edge_ids) - 1),
        is_edge_open,
    )


def order_nodes(
    graph: dict[str, array | memoryview], *, keeps_edge_order: bool = False
) -> dict[str, array]:
    """Number the nodes of a graph by node mode, then along the Hilbert curve (stage 5
    of the module docstring). A network file has this order, and this function is
    the one that gives it: to a build, to a read, and to a save of a geograph.

    Args:
        graph: The graph, with `node_mode_ids` if it has several node modes. Its
            points are int32 units of 1e-7 degree or float64 degrees.
        keeps_edge_order: Whether the edges of each node keep their order. A search
            visits the edges in this order, so a save of a geograph keeps it: the
            file then gives the same route where two routes tie. False sorts the
            edges of each node by their new destination id, as a build does.

    Returns:
        The graph with its nodes in the new order.
    """
    node_points = memoryview(graph["node_points"])
    latitudes, longitudes = node_points[0::2], node_points[1::2]
    node_count = len(latitudes)
    node_mode_ids = graph.get("node_mode_ids") or bytes(node_count)
    units_per_degree = get_units_per_degree(node_points)

    def key(u):  # the key of a network file, then the node id: one int
        return (
            hilbert_key(
                latitudes[u] / units_per_degree,
                longitudes[u] / units_per_degree,
                node_mode_ids[u],
            )
            << 32
            | u
        )

    # One int per node, not a list; the sorted ints are freed before renumber_nodes
    keys = sorted(map(key, range(node_count)))
    order, keys = array("i", (k & 0xFFFFFFFF for k in keys)), None
    return renumber_nodes(graph, order, keeps_edge_order=keeps_edge_order)


def build_chain_shapes(
    graph: dict[str, array | memoryview],
    member_offsets: Sequence[int],
    members: Sequence[int],
) -> tuple[array, array]:
    """Build the shape of each contracted edge.

    The shape holds the shape points of each member, in travel order. Between two
    members, it holds the point of the node that the contraction removed.

    Returns:
        `(points, edge_first_shape_point_ids)`, as `shape_points` and `edge_first_shape_point_ids` of a graph.
    """
    edge_destination_node_ids, node_points = (
        graph["edge_destination_node_ids"],
        graph["node_points"],
    )
    starts, line = graph["edge_first_shape_point_ids"], graph["shape_points"]
    points = array(memoryview(line).format)
    edge_first_shape_point_ids = array("i", [0])
    for i in range(len(member_offsets) - 1):
        chain = members[member_offsets[i] : member_offsets[i + 1]]
        for k, a in enumerate(chain):
            if k:
                node = edge_destination_node_ids[chain[k - 1]]
                points.extend(node_points[2 * node : 2 * node + 2])
            points.extend(line[2 * starts[a] : 2 * starts[a + 1]])
        edge_first_shape_point_ids.append(len(points) // 2)
    return points, edge_first_shape_point_ids


def _select_nodes(graph, nodes):
    """Copy the arrays of `graph` that describe the nodes
    (`network_file.list_arrays_of_entity`), for the nodes listed in `nodes` only.
    Node `nodes[i]` becomes node `i`. Each array keeps its type."""
    selected = {}
    for name in network_file.list_arrays_of_entity(graph, "node"):
        values = memoryview(graph[name])
        if name == "node_points":
            # One view holds the latitudes and another the longitudes, without a
            # copy. Reading a value from a view is as fast as reading it from an
            # array.
            latitudes, longitudes = values[0::2], values[1::2]
            points = array(
                values.format, bytes(2 * values.itemsize * len(nodes))
            )
            points[0::2] = array(values.format, (latitudes[u] for u in nodes))
            points[1::2] = array(values.format, (longitudes[u] for u in nodes))
            selected[name] = points
        else:
            selected[name] = array(values.format, (values[u] for u in nodes))
    return selected


def renumber_nodes(
    graph, order, labels=None, keeps_edge_order=False, is_edge_kept=None
):
    """Return `graph` with the nodes of `order` only. Node `order[i]` becomes node `i`, and
    the edges of each node are sorted by destination id, or keep their order with
    `keeps_edge_order`. With `labels`, an edge is kept only when
    its two ends have the same label. With `is_edge_kept`, one byte for each edge, an
    edge of the byte 0 is dropped. A kept edge keeps its shape and its values in
    each array of the edges (`network_file.list_arrays_of_entity`).
    The points keep their type: int32 units of 1e-7 degree or float64 degrees. The new graph has no edge
    with a reversed shape: such an edge of `graph` gets the shape of its reverse
    edge, read backwards.
    """
    new = array("i", [-1]) * (len(graph["node_first_edge_ids"]) - 1)
    for i, u in enumerate(order):
        new[u] = i
    node_first_edge_ids, edge_destination_node_ids = (
        graph["node_first_edge_ids"],
        graph["edge_destination_node_ids"],
    )
    has_shapes = "edge_first_shape_point_ids" in graph
    if has_shapes:
        starts, line = (
            graph["edge_first_shape_point_ids"],
            graph["shape_points"],
        )
    has_reversed_shape = graph.get("edge_has_reversed_shape")
    out = {
        "node_first_edge_ids": array("i", [0]),
        "edge_destination_node_ids": array("i"),
    }
    if has_shapes:
        out["edge_first_shape_point_ids"], out["shape_points"] = array(
            "i", [0]
        ), array(memoryview(line).format)
    # The new graph has no edge with a reversed shape, so it has no flag of them
    values_by_edge = {
        name: memoryview(graph[name])
        for name in network_file.list_arrays_of_entity(graph, "edge")
        if name != "edge_has_reversed_shape"
    }
    out.update(
        (name, array(values.format)) for name, values in values_by_edge.items()
    )
    for u in order:
        edges = [
            (new[edge_destination_node_ids[a]], a)
            for a in range(node_first_edge_ids[u], node_first_edge_ids[u + 1])
        ]
        for v, a in edges if keeps_edge_order else sorted(edges):
            if (
                v >= 0
                and (is_edge_kept is None or is_edge_kept[a])
                and (
                    labels is None
                    or labels[u] == labels[edge_destination_node_ids[a]]
                )
            ):
                out["edge_destination_node_ids"].append(v)
                if has_shapes:
                    if has_reversed_shape is not None and has_reversed_shape[a]:
                        first, last = find_shape_of_reverse_edge(
                            node_first_edge_ids,
                            edge_destination_node_ids,
                            starts,
                            u,
                            a,
                        )
                        for point_id in range(last - 1, first - 1, -1):
                            out["shape_points"].extend(
                                line[2 * point_id : 2 * point_id + 2]
                            )
                    else:
                        out["shape_points"].extend(
                            line[2 * starts[a] : 2 * starts[a + 1]]
                        )
                    out["edge_first_shape_point_ids"].append(
                        len(out["shape_points"]) // 2
                    )
                for key, values in values_by_edge.items():
                    out[key].append(values[a])
        out["node_first_edge_ids"].append(len(out["edge_destination_node_ids"]))
    return {**out, **_select_nodes(graph, order)}


def count_nodes_and_edges(graph: dict, prefix: str = "") -> dict[str, int]:
    """The number of nodes and the number of edges of `graph`, as the values of a log:
    `nodes` and `edges`, each with `prefix` before it."""
    return {
        f"{prefix}nodes": len(graph["node_first_edge_ids"]) - 1,
        f"{prefix}edges": len(graph["edge_destination_node_ids"]),
    }


python = SimpleNamespace(
    build_csr_from_edges=build_csr_from_edges_python,
    find_strongly_connected_components=find_strongly_connected_components_python,
    contract_chains=contract_chains_python,
    keep_junctions_whole=keep_junctions_whole_python,
    flag_nodes_where_values_change=flag_nodes_where_values_change_python,
)
