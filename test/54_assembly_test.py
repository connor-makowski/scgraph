import math
import random
from array import array
from itertools import accumulate, groupby
from types import SimpleNamespace

import pytest
from helpers import great_circle_km, needs_the_cpp_extension

from scgraph.network_assembly import assembly
from scgraph.network_assembly.edge_selection import (
    flag_edges_between_flagged_nodes,
    select_edges,
)
from scgraph.geometry.douglas_peucker import simplify_shapes
from scgraph.geometry.near_nodes import NearNodes
from scgraph.network_assembly.polylines import PieceArrays
from scgraph.utils import has_cpp

PYTHON = SimpleNamespace(
    **vars(assembly.python),
    simplify_shapes=simplify_shapes,
    select_edges=select_edges,
    flag_edges_between_flagged_nodes=flag_edges_between_flagged_nodes,
)
BACKENDS = {"python": PYTHON}
if has_cpp():
    from scgraph import cpp

    BACKENDS["cpp"] = cpp
both_backends = pytest.mark.parametrize(
    "backend", list(BACKENDS.values()), ids=list(BACKENDS)
)

# These tests call the steps that assemble a network during a build. No public
# call runs one step alone: a build needs the download of its sources.

BIG = 2**40  # an id beyond 32 bits


# Edges between source ids, as (origin, destination, weight, class). The id 5
# is on a self-loop only, and -7 is a destination only.
EDGES_WITH_PARALLELS_AND_LOOPS = [
    (BIG, 10, 2.0, 0),
    (10, BIG, 1.0, 0),
    (BIG, 10, 1.5, 0),  # shorter than edge 0
    (5, 5, 1.0, 0),
    (BIG, 10, 1.5, 1),  # as short as edge 2, and of another class
    (BIG, -7, 4.0, 0),
    (20, BIG, 3.0, 0),
    (BIG, 20, 0.5, 0),
    (20, BIG, 3.5, 1),  # longer than edge 6, and of another class
    (10, 10, 0.5, 1),  # a self-loop on a node that has other edges
    (BIG, 10, 3.0, 1),  # longer than edge 4, and of the same class
]


def _columns(edges):
    """The origins, the destinations, the weights and the classes of `edges`,
    as the four arrays that `build_csr_from_edges` takes."""
    return [
        array(typecode, [edge[k] for edge in edges])
        for k, typecode in enumerate("qqdB")
    ]


# The result of `build_csr_from_edges` is (node ids, node_first_edge_ids, edge_destination_node_ids, weights,
# kept, parallel_edges). The ids are sorted: 5 is not among them. The rows are
# those of -7 (no edge), 10 (to BIG), 20 (to BIG) and BIG (to -7, 10 and 20),
# each sorted by destination. `kept` gives the input index of each stored
# edge. From BIG to 10, edge 2 is kept: edge 0 is longer, and edge 4 is as
# short but comes later. From 20 to BIG, edge 6 is kept. `parallel_edges`
# gives the edges 4 and 8: each is the shortest edge of class 1 between its
# two nodes, and is not kept.
CSR_OF_THE_SHORTEST_EDGES = (
    [-7, 10, 20, BIG],
    [0, 0, 1, 2, 5],
    [3, 3, 0, 1, 2],
    [1.0, 3.0, 4.0, 1.5, 0.5],
    [1, 6, 5, 2, 7],
    [4, 8],
)


@both_backends
@pytest.mark.parametrize(
    "edges, csr",
    [
        pytest.param(
            EDGES_WITH_PARALLELS_AND_LOOPS,
            CSR_OF_THE_SHORTEST_EDGES,
            id="parallel edges and self-loops",
        ),
        pytest.param([], ([], [0], [], [], [], []), id="no edges"),
    ],
)
def test_csr_from_edges_stores_the_shortest_edges_by_origin(
    backend, edges, csr
):
    result = backend.build_csr_from_edges(*_columns(edges))

    assert tuple(map(list, result)) == csr


# Three edges of class 0 go from 10 to 20. Edge 0 is open to car and foot
# (0b11), the edges 1 and 2 to foot only (0b10). Edge 1 is the shortest edge of
# its class and its access, so it is parallel to the kept edge 0.
@both_backends
def test_csr_from_edges_finds_a_parallel_edge_of_the_same_class_and_another_access(
    backend,
):
    origins, destinations, weights, edge_class_ids = _columns(
        [(10, 20, 1.0, 0), (10, 20, 2.0, 0), (10, 20, 3.0, 0)]
    )

    parallel_edges = backend.build_csr_from_edges(
        origins,
        destinations,
        weights,
        edge_class_ids,
        array("B", [0b11, 0b10, 0b10]),
    )[5]

    assert list(parallel_edges) == [1]


def _random_edges(seed):
    # Few ids, so many self-loops and edges between the same two nodes; integer
    # weights, so ties
    rng = random.Random(seed)
    ids = [rng.randrange(-(2**62), 2**62) for _ in range(300)]
    edges = [
        (rng.choice(ids), rng.choice(ids), float(rng.randint(1, 5)))
        for _ in range(5000)
    ]
    return [(*edge, rng.randrange(3)) for edge in edges]  # three classes


# The expected edges are found another way: the edges that are not self-loops
# are sorted by origin, destination, weight and input index. The first edge of
# each pair (origin, destination) is then its shortest edge, and the first in
# the input among equals. The same sort, with the class after the destination,
# gives the shortest edge of each class of a pair. Such an edge is parallel
# when it is not the kept edge of its pair.
@both_backends
@pytest.mark.parametrize("seed", range(3))
def test_csr_from_random_edges_finds_the_kept_and_the_parallel_edges(
    backend, seed
):
    edges = _random_edges(seed)
    sorted_edges = sorted(
        (origin, destination, weight, i)
        for i, (origin, destination, weight, _class) in enumerate(edges)
        if origin != destination
    )
    expected = [
        next(edges_of_pair)
        for _pair, edges_of_pair in groupby(sorted_edges, lambda edge: edge[:2])
    ]
    sorted_by_class = sorted(
        (origin, destination, class_id, weight, i)
        for i, (origin, destination, weight, class_id) in enumerate(edges)
        if origin != destination
    )
    shortest_of_each_class = {
        next(edges_of_class)[-1]
        for _class, edges_of_class in groupby(
            sorted_by_class, lambda edge: edge[:3]
        )
    }

    (
        external_node_ids,
        node_first_edge_ids,
        edge_destination_node_ids,
        weights,
        kept,
        parallel_edges,
    ) = backend.build_csr_from_edges(*_columns(edges))

    assert list(parallel_edges) == sorted(shortest_of_each_class - set(kept))
    assert list(kept) == [i for _, _, _, i in expected]
    assert list(weights) == [weight for _, _, weight, _ in expected]
    stored_pairs = [
        (external_node_ids[u], external_node_ids[edge_destination_node_ids[a]])
        for u in range(len(external_node_ids))
        for a in range(node_first_edge_ids[u], node_first_edge_ids[u + 1])
    ]
    assert stored_pairs == [
        (origin, destination) for origin, destination, _, _ in expected
    ]


def _random_graph(seed):
    rng = random.Random(seed)
    n = rng.randint(1, 40)
    return [
        sorted(rng.randrange(n) for _ in range(rng.choice([0, 1, 1, 2, 3])))
        for _ in range(n)
    ]


def _reachable(rows, start):
    seen, stack = {start}, [start]
    while stack:
        for v in rows[stack.pop()]:
            if v not in seen:
                seen.add(v)
                stack.append(v)
    return seen


@both_backends
@pytest.mark.parametrize(
    "rows",
    [
        [],
        # Components {0, 3}, {1, 2}, {4}: the search finds {4} first
        [[1, 3], [2], [1], [0], []],
        *(_random_graph(seed) for seed in range(20)),
    ],
)
def test_strongly_connected_components_groups_nodes_that_reach_each_other(
    backend, rows
):
    node_first_edge_ids, edge_destination_node_ids = array("i", [0]), array("i")
    for row in rows:
        edge_destination_node_ids.extend(row)
        node_first_edge_ids.append(len(edge_destination_node_ids))
    labels, sizes = map(
        list,
        backend.find_strongly_connected_components(
            node_first_edge_ids, edge_destination_node_ids
        ),
    )
    reach = [_reachable(rows, u) for u in range(len(rows))]
    assert all(
        (labels[u] == labels[v]) == (v in reach[u] and u in reach[v])
        for u in range(len(rows))
        for v in range(len(rows))
    )
    # Numbered in the order of their smallest node
    assert list(dict.fromkeys(labels)) == list(range(len(sizes)))
    assert sizes == [labels.count(label) for label in range(len(sizes))]


# A street of three nodes: 0 - 1 - 2. Its four edges, by origin, are 0 -> 1, 1 -> 0, 1 -> 2
# and 2 -> 1. The first array gives the id of the first edge of each node, then the count of
# the edges. The second array gives the destination of each edge.
STREET = array("i", [0, 1, 3, 4]), array("i", [1, 0, 2, 1])


@both_backends
def test_the_search_of_components_follows_the_flagged_edges_only(backend):
    without_the_edge_2_to_1 = bytes([1, 1, 1, 0])

    labels, sizes = backend.find_strongly_connected_components(
        *STREET, without_the_edge_2_to_1
    )

    assert labels[0] == labels[1] != labels[2]
    assert [sizes[label] for label in labels] == [2, 2, 1]


@both_backends
@pytest.mark.parametrize(
    "is_node_flagged, labels, is_edge_flagged",
    [
        ([1, 1, 0], None, [1, 1, 0, 0]),
        ([1, 1, 0], [7, 7, 7], [1, 1, 0, 0]),
        ([1, 1, 1], [7, 8, 8], [0, 0, 1, 1]),
        ([0, 0, 1], [7, 7, 7], [0, 0, 0, 0]),
    ],
)
def test_an_edge_between_two_flagged_nodes_with_the_same_label_is_flagged(
    backend, is_node_flagged, labels, is_edge_flagged
):
    flags = backend.flag_edges_between_flagged_nodes(
        *STREET, bytes(is_node_flagged), labels and array("i", labels)
    )

    assert list(flags) == is_edge_flagged


# A graph of 6 nodes in three components. Node 0 is alone: its one edge goes
# to node 1, and none comes back. Nodes 1, 2 and 3 are joined both ways (1-2
# and 2-3). Nodes 4 and 5 are joined both ways. The edges are stored by origin:
# the edges of node u are EDGE_DESTINATION_NODE_IDS[NODE_FIRST_EDGE_IDS[u]:NODE_FIRST_EDGE_IDS[u + 1]].
NODE_FIRST_EDGE_IDS = array("i", [0, 1, 2, 4, 5, 6, 7])
EDGE_DESTINATION_NODE_IDS = array("i", [1, 2, 1, 3, 2, 5, 4])


@pytest.mark.parametrize(
    "options, is_node_kept",
    [
        pytest.param(
            {},
            [0, 1, 1, 1, 0, 0],
            id="only the largest component without a minimum size",
        ),
        pytest.param(
            {"min_node_count_of_component": 2},
            [0, 1, 1, 1, 1, 1],
            id="every component of the minimum size",
        ),
    ],
)
def test_components_are_kept_by_their_size(options, is_node_kept):
    is_kept, labels = assembly.keep_strongly_connected_components(
        NODE_FIRST_EDGE_IDS, EDGE_DESTINATION_NODE_IDS, **options
    )

    assert list(is_kept) == is_node_kept
    # The label of a node is the number of its component, kept or not
    assert list(labels) == [0, 1, 1, 1, 2, 2]


def _scatter_nodes_around(centre):
    """The latitudes and the longitudes of 2,000 nodes drawn around `centre`,
    most of them within a few hundred kilometres. A longitude beyond 180
    degrees comes back on the other side of the antimeridian."""
    rng = random.Random(0)
    latitudes, longitudes = array("d"), array("d")
    for _ in range(2000):
        latitudes.append(max(-90, min(90, centre[0] + rng.gauss(0, 2))))
        longitudes.append((centre[1] + rng.gauss(0, 4) + 180) % 360 - 180)
    return latitudes, longitudes


# NearNodes sorts the nodes in rows of 0.2 degree of latitude. The centres are
# next to a limit between two rows in the south, on each side of the
# antimeridian, and next to a pole.
around_special_places = pytest.mark.parametrize(
    "centre", [(-30.1, 10), (0.1, 179.99), (-0.2, -180), (89.8, 0)]
)


@around_special_places
@pytest.mark.parametrize("km", [2, 20, 500])
def test_near_nodes_finds_every_node_within_a_distance(centre, km):
    latitudes, longitudes = _scatter_nodes_around(centre)
    nodes_within_km = [
        i
        for i in range(len(latitudes))
        if great_circle_km(centre, [latitudes[i], longitudes[i]]) <= km
    ]

    found = NearNodes(latitudes, longitudes).find_within(list(centre), km)

    assert sorted(i for _, i in found) == nodes_within_km


@around_special_places
def test_near_nodes_finds_the_closest_node(centre):
    latitudes, longitudes = _scatter_nodes_around(centre)
    closest_km, closest_node = min(
        (great_circle_km(centre, [latitudes[i], longitudes[i]]), i)
        for i in range(len(latitudes))
    )

    km, node = NearNodes(latitudes, longitudes).find_closest(list(centre), 500)

    assert node == closest_node
    assert km == pytest.approx(closest_km)


def test_near_nodes_finds_no_closest_node_beyond_the_distance():
    # One node, one degree of latitude north of the point: 111 km away
    near_nodes = NearNodes(array("d", [1.0]), array("d", [0.0]))

    assert near_nodes.find_closest([0.0, 0.0], 100) == (math.inf, None)


# Four pieces of ways between five places, given by their source ids. A piece
# is (origin, destination, direction): 0 for both ways, 1 for one way. Places
# 1, 2 and 3 are on a road along the equator. Places 4 and 5 are on a road one
# degree north. The piece from 3 to 4 joins the two roads one way only. The
# length of a piece is the id of its origin, in km.
PLACES = {1: [0, 0], 2: [0, 0.01], 3: [0, 0.02], 4: [1, 0], 5: [1, 0.01]}
PIECES = [(1, 2, 0), (2, 3, 0), (3, 4, 1), (4, 5, 0)]
# The points between the ends of the pieces 1-2 and 2-3. Each point is more
# than 300 m off the straight line of its piece, so that the simplification of
# the shapes (within 50 m) keeps it.
POINTS_FROM_1_TO_2 = [[0.003, 0.003], [0.004, 0.006]]
POINTS_FROM_2_TO_3 = [[0.003, 0.013], [0.004, 0.016]]


def _by_external_node_ids(arrays, value_of_edge):
    """One value per edge of the network arrays, as a dict. Its keys are the
    pairs (id of the origin, id of the destination)."""
    ids, node_first_edge_ids, edge_destination_node_ids = (
        arrays[name]
        for name in (
            "external_node_ids",
            "node_first_edge_ids",
            "edge_destination_node_ids",
        )
    )
    return {
        (ids[u], ids[edge_destination_node_ids[edge]]): value_of_edge(edge)
        for u in range(len(ids))
        for edge in range(node_first_edge_ids[u], node_first_edge_ids[u + 1])
    }


@pytest.fixture(scope="module")
def assembled(tmp_path_factory):
    """The arrays of the network built from the four pieces. The arguments
    keep every component, even of one node, and cut no edge: no chain reaches
    100 km."""
    pieces = PieceArrays(work_dir=tmp_path_factory.mktemp("pieces"))
    shapes = {1: POINTS_FROM_1_TO_2, 2: POINTS_FROM_2_TO_3}
    for origin, destination, direction in PIECES:
        pieces.append(
            origin,
            destination,
            float(origin),
            direction,
            [PLACES[origin], PLACES[destination]],
            shapes.get(origin, []),
        )
    arrays = assembly.assemble_network(
        assembly.build_graph_from_pieces(pieces),
        max_km_between_nodes=100,
        min_node_count_of_component=1,
    )
    return arrays


def test_assemble_keeps_closed_components_and_contracts_their_chains(
    assembled,
):
    # The piece from 3 to 4 joins two components one way only: it is left
    # out. Place 2 is between 1 and 3 only: it is contracted. The edge from 1
    # to 3 has the length of the two pieces, 1 km + 2 km.
    edges = _by_external_node_ids(
        assembled, lambda edge: assembled["metric_length"][edge]
    )

    assert edges == {(1, 3): 3.0, (3, 1): 3.0, (4, 5): 4.0, (5, 4): 4.0}


def _shape_points(arrays, edge):
    """The points of the shape of `edge`, as (latitude, longitude) pairs in
    units of 1e-7 degree, the units of the network arrays."""
    points, starts = (
        arrays["shape_points"],
        arrays["edge_first_shape_point_ids"],
    )
    flat = points[2 * starts[edge] : 2 * starts[edge + 1]]
    return list(zip(flat[0::2], flat[1::2]))


def test_the_shape_of_a_contracted_edge_passes_through_the_contracted_node(
    assembled,
):
    shapes = _by_external_node_ids(
        assembled, lambda edge: _shape_points(assembled, edge)
    )

    # The points of piece 1-2, then place 2, then the points of piece 2-3
    points_from_1_to_3 = [
        (30000, 30000),
        (40000, 60000),
        (0, 100000),
        (30000, 130000),
        (40000, 160000),
    ]
    assert shapes[1, 3] == points_from_1_to_3
    # The reverse edge lists the same points from its own origin
    assert shapes[3, 1] == points_from_1_to_3[::-1]


def test_an_assembled_edge_has_the_class_of_its_pieces(tmp_path):
    # The road 1-2-3-4 has pieces of 1 km, both ways. It is a primary road up
    # to place 3, then a trunk road. A class is given by its id in the classes
    # table.
    primary, trunk = 5, 3
    places = {1: [0, 0], 2: [0, 0.01], 3: [0, 0.02], 4: [0, 0.03]}
    pieces = PieceArrays(work_dir=tmp_path)
    for origin, class_id in ((1, primary), (2, primary), (3, trunk)):
        ends = [places[origin], places[origin + 1]]
        pieces.append(origin, origin + 1, 1.0, 0, ends, [], class_id)

    arrays = assembly.assemble_network(
        assembly.build_graph_from_pieces(pieces),
        max_km_between_nodes=100,
        min_node_count_of_component=1,
    )

    # Place 2 is contracted. Place 3 stays, and each edge has its class.
    class_ids = _by_external_node_ids(
        arrays, lambda edge: arrays["edge_class_ids"][edge]
    )
    assert class_ids == {
        (1, 3): primary,
        (3, 1): primary,
        (3, 4): trunk,
        (4, 3): trunk,
    }


def test_a_contracted_edge_climbs_what_its_members_climb(tmp_path):
    # The primary road 1-2-3 (class id 5) has pieces of 1 km, both ways. The
    # edge from u to v climbs 10 u + v dm, descends 100 dm, and has a steepest
    # grade of 10 u + v permille.
    places = {1: [0, 0], 2: [0, 0.01], 3: [0, 0.02]}
    pieces = PieceArrays(work_dir=tmp_path)
    for origin in (1, 2):
        ends = [places[origin], places[origin + 1]]
        pieces.append(origin, origin + 1, 1.0, 0, ends, [], 5)
    graph = assembly.build_graph_from_pieces(pieces)
    gains = _by_external_node_ids(graph, lambda edge: edge)
    graph["edge_elevation_gains_dm"] = array("H", [0] * len(gains))
    for (u, v), edge in gains.items():
        graph["edge_elevation_gains_dm"][edge] = 10 * u + v
    graph["edge_elevation_losses_dm"] = array("H", [100] * len(gains))
    graph["edge_steepest_grades_permille"] = array(
        "H", graph["edge_elevation_gains_dm"]
    )

    arrays = assembly.assemble_network(
        graph, max_km_between_nodes=100, min_node_count_of_component=1
    )

    # Place 2 is contracted: each edge adds up the gains and the losses of its
    # two members, and keeps the steeper of their grades
    assert _by_external_node_ids(
        arrays,
        lambda edge: (
            arrays["edge_elevation_gains_dm"][edge],
            arrays["edge_elevation_losses_dm"][edge],
            arrays["edge_steepest_grades_permille"][edge],
        ),
    ) == {(1, 3): (12 + 23, 200, 23), (3, 1): (32 + 21, 200, 32)}


def test_a_chain_is_not_contracted_where_its_travel_profiles_change_in_one_direction(
    tmp_path,
):
    # The road 1-2-3 has pieces of 1 km, both ways. Car and foot (bits 0 and 1)
    # may take each edge, except the edge from 2 to 3: foot only.
    places = {1: [0, 0], 2: [0, 0.01], 3: [0, 0.02]}
    pieces = PieceArrays(work_dir=tmp_path)
    for origin in (1, 2):
        pieces.append(
            origin, origin + 1, 1.0, 0, [places[origin], places[origin + 1]], []
        )
    graph = assembly.build_graph_from_pieces(pieces)
    edge_ids = _by_external_node_ids(graph, lambda edge: edge)
    graph["edge_travel_profile_access"] = array("B", [0b11] * len(edge_ids))
    graph["edge_travel_profile_access"][edge_ids[2, 3]] = 0b10

    arrays = assembly.assemble_network(
        graph, max_km_between_nodes=100, min_node_count_of_component=1
    )

    # Place 2 stays: an edge from 1 to 3 would be open to car
    assert _by_external_node_ids(
        arrays, lambda edge: arrays["edge_travel_profile_access"][edge]
    ) == {(1, 2): 0b11, (2, 1): 0b11, (2, 3): 0b10, (3, 2): 0b11}


def test_a_chain_is_not_contracted_where_its_speed_limit_changes():
    # The road 1-2-3-4-5 has four pieces of 1 km, both ways. Its limits are in hundredths
    # of km/h, in two bytes, and the assembly compares one byte at a time. So the limits
    # change in one byte only at each place:
    #
    #     1 ----- 2 ----- 3 ----- 4 ----- 5
    #       5000    5000    5256    5257
    #      0x1388  0x1388  0x1488  0x1489
    pieces = PieceArrays()
    for origin, limit in ((1, 5000), (2, 5000), (3, 5256), (4, 5257)):
        ends = [[0, 0.01 * origin], [0, 0.01 * (origin + 1)]]
        pieces.append(
            origin, origin + 1, 1.0, 0, ends, [], speed_limits=[limit, limit]
        )

    arrays = assembly.assemble_network(
        assembly.build_graph_from_pieces(pieces),
        max_km_between_nodes=100,
        min_node_count_of_component=1,
    )

    # The limit does not change at place 2, so the edge 1-3 has no node there. The limit
    # changes at places 3 and 4, which stay.
    limits = arrays["edge_speed_limits_in_hundredths_of_km_per_hour"]
    limits_from_1_to_5 = {(1, 3): 5000, (3, 4): 5256, (4, 5): 5257}
    limits_from_5_to_1 = {(3, 1): 5000, (4, 3): 5256, (5, 4): 5257}
    assert (
        _by_external_node_ids(arrays, limits.__getitem__)
        == limits_from_1_to_5 | limits_from_5_to_1
    )


def test_pieces_with_and_without_a_class_are_refused():
    pieces = PieceArrays()
    pieces.append(1, 2, 1.0, 0, [[0, 0], [0, 0.01]], [], 5)
    pieces.append(2, 3, 1.0, 0, [[0, 0.01], [0, 0.02]], [])

    with pytest.raises(ValueError, match="have a class and the others"):
        assembly.build_graph_from_pieces(pieces)


# A one-way fork. The street from W enters the junction J, and two streets leave
# J: to A and to B. The streets from A to B and from B to W let a route come
# back to W. A street is (origin, destination): its ids in the source, which are
# also its node ids in the graph. Street number i is i + 1 km long, and it has
# one shape point. A class is given by its id in the classes table.
W, J, A, B = range(4)
FORK_STREETS = [(W, J), (J, A), (J, B), (A, B), (B, W)]
FORK_PLACES = {W: [0, 0], J: [0, 0.01], A: [0.01, 0.02], B: [-0.01, 0.02]}
FORK_CLASS_IDS = [5, 3, 5, 3, 5]
# `scgraph.network_model.turn_restrictions` explains the node that this forbidden turn adds to
# J. The street from W then enters the added node, and no street enters the
# node of the junction.
NO_TURN_FROM_W_TO_B = {(W, J, B): 1}


def _fork_graph():
    pieces = PieceArrays(tolerance_meters=None)
    for i, (origin, destination) in enumerate(FORK_STREETS):
        pieces.append(
            origin,
            destination,
            i + 1.0,
            1,
            [FORK_PLACES[origin], FORK_PLACES[destination]],
            [[0.02, 0.001 * i]],
            FORK_CLASS_IDS[i],
        )
    return assembly.build_graph_from_pieces(pieces)


def _length_class_and_shape(arrays):
    return _by_external_node_ids(
        arrays,
        lambda edge: (
            arrays["metric_length"][edge],
            arrays["edge_class_ids"][edge],
            _shape_points(arrays, edge),
        ),
    )


def test_an_edge_of_an_added_node_has_the_length_the_class_and_the_shape_of_its_street():
    fork = _fork_graph()

    with_added_node = assembly.forbid_turns(fork, NO_TURN_FROM_W_TO_B)

    # The added node has the id of J in the source. So its edge to A, and the
    # edge that enters it from W, are read here as the streets (J, A) and (W, J).
    assert _length_class_and_shape(with_added_node) == _length_class_and_shape(
        fork
    )


# A route may start at a junction that no route enters. So a junction with a
# node in a kept component keeps all its nodes, with their edges.
def test_a_kept_junction_keeps_its_node_that_no_edge_enters():
    with_added_node = assembly.forbid_turns(_fork_graph(), NO_TURN_FROM_W_TO_B)

    kept = assembly.keep_components(with_added_node, None)

    # The street from J to B is an edge of the first node of the junction only.
    assert set(_length_class_and_shape(kept)) == set(FORK_STREETS)


# Each of two travel profiles keeps the components of its own edges first. A
# kept junction then keeps the edges of all its nodes for each profile.
def test_a_kept_junction_keeps_its_node_that_no_edge_enters_for_each_travel_profile():
    fork = _fork_graph()
    fork["edge_travel_profile_access"] = array("B", [0b11] * len(FORK_STREETS))
    # The turn is forbidden to both travel profiles
    with_added_node = assembly.forbid_turns(fork, {(W, J, B): 0b11})

    kept = assembly.keep_components(
        with_added_node, None, travel_profile_count=2
    )

    assert set(_length_class_and_shape(kept)) == set(FORK_STREETS)


# Two junctions are on the equator, at the longitudes 0 and 0.03. A primary
# road of 4 km joins them both ways. A motorway of 3 km goes one way, from the
# second junction to the first. Each test below gives its shape points to the
# primary road. A class is given by its id in the classes table.
MOTORWAY, PRIMARY = 0, 4


def _motorway_and_primary_road(points_of_primary_road, junctions=(10, 20)):
    pieces = PieceArrays(tolerance_meters=None)
    ends = [[0, 0], [0, 0.03]]
    pieces.append(*junctions, 3.0, -1, ends, [], MOTORWAY)
    pieces.append(*junctions, 4.0, 0, ends, points_of_primary_road, PRIMARY)
    return assembly.build_graph_from_pieces(pieces)


def test_a_longer_road_of_another_class_between_two_junctions_is_split():
    # From 20 to 10 the motorway is shorter, so its edge joins the junctions.
    # The primary road is split in both directions. Its shape point is at one
    # third of its way from 10 to 20. The new node -1 is there, so the two
    # halves are 4/3 km and 8/3 km long.
    graph = _motorway_and_primary_road([[0, 0.01]])

    edges = _by_external_node_ids(
        graph,
        lambda edge: (
            graph["edge_class_ids"][edge],
            graph["metric_length"][edge],
        ),
    )
    assert edges == {
        (20, 10): (MOTORWAY, 3.0),
        (10, -1): (PRIMARY, pytest.approx(4 / 3)),
        (-1, 20): (PRIMARY, pytest.approx(8 / 3)),
        (20, -1): (PRIMARY, pytest.approx(8 / 3)),
        (-1, 10): (PRIMARY, pytest.approx(4 / 3)),
    }


def test_the_new_node_of_a_split_road_has_an_id_below_every_other_id():
    # A source may give ids below zero: here the junction -7
    graph = _motorway_and_primary_road([], junctions=(-7, 20))

    assert list(graph["external_node_ids"]) == [-8, -7, 20]


# A road is split at its middle shape point, or halfway between its two ends
# when it has no shape point. The expected values are the shape points from 10
# to the new node, the new node, and the shape points from the new node to 20,
# in units of 1e-7 degree.
@pytest.mark.parametrize(
    "points_of_primary_road, expected",
    [
        pytest.param(
            [[0.01, 0.01], [0.01, 0.015], [0.01, 0.02]],
            ([(100000, 100000)], (100000, 150000), [(100000, 200000)]),
            id="three shape points",
        ),
        pytest.param([], ([], (0, 150000), []), id="no shape point"),
    ],
)
def test_a_road_is_split_at_its_middle_point_and_its_halves_keep_the_others(
    points_of_primary_road, expected
):
    graph = _motorway_and_primary_road(points_of_primary_road)

    shapes = _by_external_node_ids(
        graph, lambda edge: _shape_points(graph, edge)
    )
    # The new node has the lowest id, so it is node 0
    new_node = tuple(graph["node_points"][0:2])
    assert (shapes[10, -1], new_node, shapes[-1, 20]) == expected


def test_pieces_stored_in_two_batches_keep_their_own_points(tmp_path):
    # PieceArrays stores the pieces by batches of 10,000. Each of the 10,002
    # pieces has one point, at its own latitude: i units of 1e-7 degree.
    pieces = PieceArrays(tolerance_meters=None, work_dir=tmp_path)
    for i in range(10_002):
        pieces.append(i, i + 1, 1.0, 0, [[0, 0], [0, 0.01]], [[i * 1e-7, 0]])
    pieces.flush()

    last = 10_001
    first_point, end = (
        pieces.piece_first_shape_point_ids[last],
        pieces.piece_first_shape_point_ids[last + 1],
    )

    assert list(pieces.points[2 * first_point : 2 * end]) == [last, 0]
    assert list(pieces.origins[-2:]) == [10_000, 10_001]


def _csr(one_way=(), two_way=()):
    # (origin, destination, km) edges, two_way ones in both directions, by
    # origin
    edges = [*one_way, *two_way, *((v, u, km) for u, v, km in two_way)]
    columns = (array(t, c) for t, c in zip("qqd", zip(*edges)))
    return assembly.python.build_csr_from_edges(*columns)[1:4]


def _two_way(*pairs):
    return _csr(two_way=[(u, v, 1.0) for u, v in pairs])


# Each case below is the four arguments of `contract_chains`: a graph as
# (node_first_edge_ids, edge_destination_node_ids, km), the mode of each node or None, the length at which a
# chain is cut, and the class of each edge or None. The edges are 1 km long.

# Node 2 is between 1 and 3. Node 4 is a dead end off node 1.
ROAD_WITH_A_DEAD_END = (
    _two_way((0, 1), (1, 2), (2, 3), (1, 4)),
    None,
    math.inf,
    None,
)
# The chains 0-1-3 and 0-2-3 would give two edges from 0 to 3. The first one
# contracts node 1. The second one keeps its middle node, 2.
TWO_CHAINS_BETWEEN_THE_SAME_NODES = (
    _two_way((0, 1), (1, 3), (0, 2), (2, 3)),
    None,
    math.inf,
    None,
)
# The loop 0 -> 1 -> 2 -> 3 -> 0 would give an edge from 0 to 0. It keeps its
# middle node, 2.
ONE_WAY_LOOP_OFF_A_ROAD = (
    _csr(
        one_way=[(0, 1, 1), (1, 2, 1), (2, 3, 1), (3, 0, 1)],
        two_way=[(0, 4, 1)],
    ),
    None,
    math.inf,
    None,
)
TWO_ONE_WAY_ROADS_THAT_MERGE = (
    _csr(one_way=[(0, 2, 1), (1, 2, 1), (2, 3, 1)]),
    None,
    math.inf,
    None,
)
ONE_WAY_CYCLE = (
    _csr(one_way=[(1, 2, 1), (2, 3, 1), (3, 0, 1), (0, 1, 1)]),
    None,
    math.inf,
    None,
)
# The mode of each node: a road (nodes 0 and 1), a port (2), the sea (3 and 4)
ROAD_PORT_SEA = (
    _two_way((0, 1), (1, 2), (2, 3), (3, 4)),
    array("B", [0, 0, 1, 2, 2]),
    math.inf,
    None,
)
# The road is 0-4-3-2-1-5. It is walked from its lower end, node 0, and cut
# every 2 km: at node 3, then at node 1.
LONG_ROAD_CUT_EVERY_2_KM = (
    _two_way((5, 1), (1, 2), (2, 3), (3, 4), (4, 0)),
    None,
    2.0,
    None,
)
# The one-way road 0 -> 1 -> 2 -> 3 -> 4 has the class 0 up to node 2, then
# the class 1.
ONE_WAY_ROAD_OF_TWO_CLASSES = (
    _csr(one_way=[(0, 1, 1), (1, 2, 1), (2, 3, 1), (3, 4, 1)]),
    None,
    math.inf,
    array("B", [0, 0, 1, 1]),
)
# The edges of the road 0-1-2-3-4 are listed by origin, then by destination id: 0-1, 1-0,
# 1-2, 2-1, 2-3, 3-2, 3-4, 4-3. Only the edge from 2 to 1 has the class 1. Edges
# of two classes enter node 1, and edges of two classes leave node 2. The four
# edges of node 3 have the class 0.
ROAD_WITH_ONE_EDGE_OF_ANOTHER_CLASS = (
    _two_way((0, 1), (1, 2), (2, 3), (3, 4)),
    None,
    math.inf,
    array("B", [0, 0, 0, 1, 0, 0, 0, 0]),
)


# `contract_chains` gives first the nodes that it keeps.
@both_backends
@pytest.mark.parametrize(
    "graph, node_mode_ids, max_km, edge_class_ids, kept_nodes",
    [
        pytest.param(
            *ROAD_WITH_A_DEAD_END,
            [0, 1, 3, 4],
            id="a node between two others is contracted and a dead end stays",
        ),
        pytest.param(
            *TWO_CHAINS_BETWEEN_THE_SAME_NODES,
            [0, 2, 3],
            id="the second of two parallel chains is cut at its middle",
        ),
        pytest.param(
            *ONE_WAY_LOOP_OFF_A_ROAD,
            [0, 2, 4],
            id="a chain that comes back to its start is cut at its middle",
        ),
        pytest.param(
            *TWO_ONE_WAY_ROADS_THAT_MERGE,
            [0, 1, 2, 3],
            id="a node where two one-way roads merge is kept",
        ),
        pytest.param(
            *ONE_WAY_CYCLE,
            [0, 2],
            id="a cycle joined to nothing keeps its lowest node and its middle",
        ),
        pytest.param(
            *ROAD_PORT_SEA,
            [0, 1, 2, 3, 4],
            id="a node between two nodes of other modes is kept",
        ),
        pytest.param(
            *LONG_ROAD_CUT_EVERY_2_KM,
            [0, 1, 3, 5],
            id="a long chain is cut each time it reaches max_km_between_nodes",
        ),
        pytest.param(
            *ONE_WAY_ROAD_OF_TWO_CLASSES,
            [0, 2, 4],
            id="a node between one-way edges of two classes is kept",
        ),
        pytest.param(
            *ROAD_WITH_ONE_EDGE_OF_ANOTHER_CLASS,
            [0, 1, 2, 4],
            id="a node is kept when one edge in or one edge out has another class",
        ),
    ],
)
def test_contract_chains_keeps_the_nodes_where_a_chain_ends_or_is_cut(
    backend, graph, node_mode_ids, max_km, edge_class_ids, kept_nodes
):
    kept, *_ = backend.contract_chains(
        *graph, node_mode_ids, max_km, edge_class_ids
    )

    assert list(kept) == kept_nodes


@both_backends
def test_contract_chains_keeps_a_node_that_the_caller_asks_to_keep(backend):
    # Node 2 is between the nodes 1 and 3: it is contracted when no node is
    # flagged in `kept_node_flags`.
    graph, node_mode_ids, max_km, edge_class_ids = ROAD_WITH_A_DEAD_END
    node_2_only = array("B", [0, 0, 1, 0, 0])

    kept, *_ = backend.contract_chains(
        *graph, node_mode_ids, max_km, edge_class_ids, node_2_only
    )

    assert list(kept) == [0, 1, 2, 3, 4]


def _random_chains(seed):
    # Junctions 0-19 joined by chains of new nodes, both ways or one way (loops and
    # parallel chains among them), numbered at random, the same length both ways; a few
    # nodes of another mode; one edge in ten of another class
    rng = random.Random(seed)
    ids, edges, count = rng.sample(range(10**6), 400), ([], []), 20
    for _ in range(60):
        size = rng.randrange(6)
        path = [
            rng.randrange(20),
            *range(count, count + size),
            rng.randrange(20),
        ]
        count += size
        edges[rng.random() < 0.7].extend(
            (ids[u], ids[v], (0.1, 0.2, 0.3)[(u + v) % 3])
            for u, v in zip(path, path[1:])
            if u != v
        )
    graph = _csr(*edges)
    node_mode_ids = array(
        "B", (rng.random() < 0.05 for _ in range(len(graph[0]) - 1))
    )
    max_km = rng.choice([math.inf, 0.5])
    edge_class_ids = array("B", (rng.random() < 0.1 for _ in graph[1]))
    return graph, node_mode_ids, max_km, edge_class_ids


# The test below states what holds for any graph: it runs on the first seven
# cases above and on six random graphs. A contracted edge is given by its
# `members`: the edges of the graph that it replaces, in travel order. The
# graphs are taken without classes: classes only keep more nodes, and the test
# after this one gives the random graphs their classes.
on_every_graph = pytest.mark.parametrize(
    "graph, node_mode_ids, max_km",
    [
        case[:3]
        for case in (
            ROAD_WITH_A_DEAD_END,
            TWO_CHAINS_BETWEEN_THE_SAME_NODES,
            ONE_WAY_LOOP_OFF_A_ROAD,
            TWO_ONE_WAY_ROADS_THAT_MERGE,
            ONE_WAY_CYCLE,
            ROAD_PORT_SEA,
            LONG_ROAD_CUT_EVERY_2_KM,
            *(_random_chains(seed) for seed in range(6)),
        )
    ],
)


def _origin_of_each_edge(node_first_edge_ids):
    return [
        u
        for u in range(len(node_first_edge_ids) - 1)
        for _ in range(node_first_edge_ids[u], node_first_edge_ids[u + 1])
    ]


def _members_of_each_edge(member_offsets, members):
    return [
        list(members[start:end])
        for start, end in zip(member_offsets, member_offsets[1:])
    ]


@both_backends
@on_every_graph
def test_contracted_edges_replace_the_chains_of_the_graph(
    backend, graph, node_mode_ids, max_km
):
    node_first_edge_ids, edge_destination_node_ids, weights = graph
    origin_of = _origin_of_each_edge(node_first_edge_ids)

    kept, first_edge_ids, ends, km, member_offsets, members = (
        backend.contract_chains(*graph, node_mode_ids, max_km)
    )
    origins = _origin_of_each_edge(first_edge_ids)

    # Every edge is a member of exactly one contracted edge
    assert sorted(members) == list(range(len(edge_destination_node_ids)))
    # The contracted edges are sorted by origin then end, without twin or loop
    pairs = list(zip(origins, ends))
    assert pairs == sorted(set(pairs))
    assert all(origin != end for origin, end in pairs)
    # A contracted edge follows its members between two kept nodes
    members_of = _members_of_each_edge(member_offsets, members)
    for origin, end, edges in zip(origins, ends, members_of):
        assert origin_of[edges[0]] == kept[origin]
        assert edge_destination_node_ids[edges[-1]] == kept[end]
        # Each member starts where the one before ends, at a contracted node
        for edge, next_edge in zip(edges, edges[1:]):
            assert edge_destination_node_ids[edge] == origin_of[next_edge]
            assert edge_destination_node_ids[edge] not in kept
    # A contracted edge has the length of its members
    assert list(km) == pytest.approx(
        [sum(weights[edge] for edge in edges) for edges in members_of]
    )
    # The two directions of a chain have the same length to the last bit.
    # `km_along` gives the length of each contracted edge by the nodes that it
    # passes. A chain that has no reverse edge is compared with itself.
    km_along = {
        (
            origin_of[edges[0]],
            *(edge_destination_node_ids[edge] for edge in edges),
        ): length
        for edges, length in zip(members_of, km)
    }
    for nodes, length in km_along.items():
        assert km_along.get(nodes[::-1], length) == length


# A contracted edge has one class: the class of each of its members.
@both_backends
def test_the_members_of_a_contracted_edge_have_the_same_class(backend):
    for seed in range(6):
        graph, node_mode_ids, max_km, edge_class_ids = _random_chains(seed)

        *_, member_offsets, members = backend.contract_chains(
            *graph, node_mode_ids, max_km, edge_class_ids
        )

        for edges in _members_of_each_edge(member_offsets, members):
            assert (
                len({edge_class_ids[edge] for edge in edges}) == 1
            ), f"seed {seed}"


# Both builds must give the same network file. Where a loop or a parallel
# chain is cut is a choice that the two kernels make the same way. Each
# random graph is contracted without its classes, then with them.
@needs_the_cpp_extension
def test_the_cpp_kernel_contracts_random_chains_as_the_python_kernel():
    for seed in range(6):
        graph, node_mode_ids, max_km, edge_class_ids = _random_chains(seed)
        without_classes = (*graph, node_mode_ids, max_km)
        for arguments in (without_classes, (*without_classes, edge_class_ids)):
            contracted = cpp.contract_chains(*arguments)

            assert list(map(list, contracted)) == list(
                map(
                    list,
                    assembly.python.contract_chains(*arguments),
                )
            ), f"seed {seed}"


# Both builds select the same part of a graph: the same arrays, the same runs
# and the same edges whose reverse edge is dropped. Each random graph keeps
# about four nodes in five and nine edges in ten. Its labels are its strongly
# connected components, each edge has zero to two shape points, and about one
# edge in three has a reversed shape.
@needs_the_cpp_extension
def test_the_cpp_kernel_selects_random_parts_as_the_python_kernel():
    for seed in range(6):
        graph, *_ = _random_chains(seed)
        node_first_edge_ids, edge_destination_node_ids, _ = graph
        rng = random.Random(seed)
        arguments = (
            node_first_edge_ids,
            edge_destination_node_ids,
            bytes(rng.random() < 0.8 for _ in node_first_edge_ids[1:]),
            bytes(rng.random() < 0.9 for _ in edge_destination_node_ids),
            PYTHON.find_strongly_connected_components(
                node_first_edge_ids, edge_destination_node_ids
            )[0],
            array(
                "i",
                accumulate(
                    (rng.randrange(3) for _ in edge_destination_node_ids),
                    initial=0,
                ),
            ),
            bytes(rng.random() < 0.3 for _ in edge_destination_node_ids),
        )

        assert list(map(list, cpp.select_edges(*arguments))) == list(
            map(list, PYTHON.select_edges(*arguments))
        ), f"seed {seed}"


def _simplify(backend, ends, interior, tolerance_m):
    """The points of `interior` that the simplification keeps. A shape goes
    from (ends[0], ends[1]) to (ends[2], ends[3]) through the points of
    `interior`, all as (latitude, longitude) in units of 1e-7 degree: about
    1.1 cm at the equator. The kernel gets two shapes: an empty one, then
    this one. It must then find the points of this shape through `edge_first_shape_point_ids`.
    """
    points = array("i", [value for point in interior for value in point])
    kept, edge_first_shape_point_ids = backend.simplify_shapes(
        points,
        array("i", [0, 0, len(interior)]),
        array("i", (0, 0, 0, 1000) + ends),
        tolerance_m,
    )
    flat = kept[
        2 * edge_first_shape_point_ids[1] : 2 * edge_first_shape_point_ids[2]
    ]
    return list(zip(flat[0::2], flat[1::2]))


# A line along the equator, from longitude 0 to longitude 0.1: 11 km
ALONG_THE_EQUATOR = (0, 0, 0, 1000000)


# A line to the north at latitude 60, where a degree of longitude is half as
# long as at the equator
NORTH_AT_LATITUDE_60 = (600000000, 0, 601000000, 0)
# Lines of 0.002 degree across the antimeridian
EASTWARDS_ACROSS_THE_ANTIMERIDIAN = (0, 1799900000, 0, -1799900000)
WESTWARDS_ACROSS_THE_ANTIMERIDIAN = (0, -1799900000, 0, 1799900000)


@both_backends
@pytest.mark.parametrize(
    "ends, interior, tolerance_m, kept_points",
    [
        # 500 units of latitude are 5.6 m.
        pytest.param(
            ALONG_THE_EQUATOR,
            [(500, 300000), (-500, 600000)],
            10,
            [],
            id="points within the tolerance of the straight line are dropped",
        ),
        pytest.param(
            ALONG_THE_EQUATOR,
            [(0, 500000)],
            0,
            [],
            id="a point on the straight line is dropped with a tolerance of 0",
        ),
        # The point is on the equator too, 5.6 km east of the end of the line.
        pytest.param(
            ALONG_THE_EQUATOR,
            [(0, 1500000)],
            10,
            [(0, 1500000)],
            id="a point past the end of the line is kept",
        ),
        # The third point is 67 m off the equator: kept. The first point is
        # 55 m off the line from the start to the third point: kept. The
        # second point is 17 m off the line between these two points: dropped.
        pytest.param(
            ALONG_THE_EQUATOR,
            [(3000, 250000), (0, 500000), (-6000, 750000)],
            20,
            [(3000, 250000), (-6000, 750000)],
            id="a point near the line of the kept points is dropped",
        ),
        # The point is 4000 units of longitude east of the line: 22 m at
        # latitude 60. At the equator, it would be 44 m away.
        pytest.param(
            NORTH_AT_LATITUDE_60,
            [(600500000, 4000)],
            30,
            [],
            id="a degree of longitude is counted at the latitude of the line",
        ),
        # The two points are within 1 m of the line only if the line is taken
        # the short way.
        pytest.param(
            EASTWARDS_ACROSS_THE_ANTIMERIDIAN,
            [(0, 1800000000), (0, -1799950000)],
            1,
            [],
            id="a line eastwards across the antimeridian goes the short way",
        ),
        pytest.param(
            WESTWARDS_ACROSS_THE_ANTIMERIDIAN,
            [(0, -1800000000), (0, 1799950000)],
            1,
            [],
            id="a line westwards across the antimeridian goes the short way",
        ),
    ],
)
def test_simplify_keeps_the_points_beyond_the_tolerance_of_the_simplified_line(
    backend, ends, interior, tolerance_m, kept_points
):
    assert _simplify(backend, ends, interior, tolerance_m) == kept_points


@both_backends
def test_simplify_shapes_gives_where_the_points_of_each_shape_start(backend):
    # Three shapes along the equator: no interior point, then a point that is
    # kept (past the end of the line), then a point that is dropped.
    points = array("i", [0, 1500000, 0, 500000])
    edge_first_shape_point_ids = array("i", [0, 0, 1, 2])
    ends = array("i", ALONG_THE_EQUATOR * 3)

    kept, kept_edge_first_shape_point_ids = backend.simplify_shapes(
        points, edge_first_shape_point_ids, ends, 10
    )

    assert list(kept_edge_first_shape_point_ids) == [0, 0, 1, 1]
    assert list(kept) == [0, 1500000]


def _random_shape(seed):
    # A walk of 300 points, steps of up to 50 m, from near the antimeridian or anywhere
    rng = random.Random(seed)
    lat = rng.randint(-800000000, 800000000)
    lon = rng.choice([rng.randint(-1800000000, 1800000000), 1799990000])
    start, interior = (lat, lon), []
    for _ in range(300):
        lat += rng.randint(-4000, 4000)
        lon = (
            lon + rng.randint(-4000, 4000) + 1800000000
        ) % 3600000000 - 1800000000
        interior.append((lat, lon))
    return (*start, lat + 1000, lon), interior


@needs_the_cpp_extension
def test_the_cpp_kernel_simplifies_random_walks_as_the_python_kernel():
    for seed in range(6):
        ends, interior = _random_shape(seed)

        assert _simplify(cpp, ends, interior, 20) == _simplify(
            PYTHON, ends, interior, 20
        ), f"seed {seed}"
