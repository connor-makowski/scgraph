import functools
import math
import random
import warnings
from array import array

import pytest
from geokdtree import GeoKDTree

from scgraph import GeoGraph
from scgraph.geometry.hilbert import get_hilbert_order
from scgraph.snapping.snap_index import OrderedSnapIndex as PythonSnapIndex
from scgraph.snapping.node_snapping import SnapIndex

# The pure-Python index and, when the extension is built, the C++ index.
SNAP_INDEX_CLASSES = {"python": PythonSnapIndex}
try:
    from scgraph.cpp import OrderedSnapIndex as CppSnapIndex

    SNAP_INDEX_CLASSES["cpp"] = CppSnapIndex
except ImportError:
    pass
both_snap_index_classes = pytest.mark.parametrize(
    "implementation",
    list(SNAP_INDEX_CLASSES.values()),
    ids=list(SNAP_INDEX_CLASSES),
)


def _chord2(a, b):
    # Squared straight-line distance between two points of the unit sphere: it orders
    # points as the great-circle distance does
    def xyz(p):
        la, lo = math.radians(p[0]), math.radians(p[1])
        return (
            math.cos(la) * math.cos(lo),
            math.cos(la) * math.sin(lo),
            math.sin(la),
        )

    return sum((u - v) ** 2 for u, v in zip(xyz(a), xyz(b)))


def _is_closest(nodes, point, ids, found):
    # found is a node of ids at the smallest distance, or None if ids is empty. The
    # same distance up to rounding, or up to 1e-24 (micrometres: the same place under
    # two names, as longitudes -180 and 180)
    if not ids:
        return found is None
    smallest = min(_chord2(point, nodes[i]) for i in ids)
    return (
        found in ids
        and _chord2(point, nodes[found]) <= smallest * (1 + 1e-12) + 1e-24
    )


def _quadrants(nodes, point):
    # GeoKDTree's quadrants: north if latitude >= the point's, east if within 180 degrees
    # of longitude eastwards (180 degrees exactly is both east and west)
    found = {"ne": [], "nw": [], "se": [], "sw": []}
    for i, (la, lo) in enumerate(nodes):
        d = (lo - point[1] + 180.0) % 360.0 - 180.0
        east, west = d >= 0 or d == -180.0, d <= 0 or d == -180.0
        for name, inside in (
            ("ne", la >= point[0] and east),
            ("nw", la >= point[0] and west),
            ("se", la <= point[0] and east),
            ("sw", la <= point[0] and west),
        ):
            if inside:
                found[name].append(i)
    return found


@functools.cache
def _networks():
    # Built once: the tests read these lists and do not change them
    rng = random.Random(53)

    def sphere(count):
        return [
            [
                math.degrees(math.asin(2 * rng.random() - 1)),
                rng.uniform(-180, 180),
            ]
            for _ in range(count)
        ]

    spread = sphere(1200)
    cluster = [
        [48.85 + rng.gauss(0, 0.05), 2.35 + rng.gauss(0, 0.05)]
        for _ in range(200)
    ]
    # Nodes at the same place (ties), on the antimeridian and at the poles
    special = [
        [10.0, 20.0],
        [10.0, 20.0],
        [0.0, 180.0],
        [0.0, -180.0],
        [90.0, 0.0],
    ]
    special += [[-90.0, 45.0], [45.0, 179.999], [45.0, -179.999]]
    # Twelve nodes one centimetre apart on a meridian: single-precision numbers
    # cannot tell them apart
    special += [[11.0 - i * 1e-7, 20.0] for i in range(12)]
    # Twelve nodes about 1 km around [11.0, 21.0], at the same distance within
    # centimetres
    degrees_east = 0.01 / math.cos(math.radians(11.0))
    special += [
        [11.0 + 0.01 * math.cos(k), 21.0 + degrees_east * math.sin(k)]
        for k in range(12)
    ]
    mixed = spread + cluster + special
    # Along a Hilbert curve, as network files are (a query scans about 4 leaves)
    ordered = [mixed[i] for i in get_hilbert_order(mixed)]
    shuffled = ordered[:]
    rng.shuffle(shuffled)  # a query would scan about 40 leaves
    return {
        "one node": [[12.0, 34.0]],
        "two nodes": [[12.0, 34.0], [-12.0, -34.0]],
        # Any order is accepted while a query can't scan many leaves
        "one leaf plus one": sphere(33),
        "ordered": ordered,
        "shuffled": shuffled,
        "ordered plus scattered": ordered + sphere(800),  # about 26 leaves
    }


# Networks whose order the index refuses, and GeoGraph indexes in Hilbert order
SCATTERED = ["shuffled", "ordered plus scattered"]


def _queries(nodes):
    rng = random.Random(len(nodes))
    queries = [
        [math.degrees(math.asin(2 * rng.random() - 1)), rng.uniform(-180, 180)]
        for _ in range(150)
    ]
    queries += [list(p) for p in nodes[:20]]  # exactly on a node
    queries += [
        [10.0, 20.0],
        [0.0, 180.0],
        [0.0, -180.0],
        [90.0, 0.0],
        [-90.0, 0.0],
    ]
    queries += [[45.0, 180.0], [48.85, 2.35], [-1e-9, 179.9999999]]
    # South and north of the nodes one centimetre apart, the centre of the ring, and
    # a point due south of the first node of the ring
    queries += [[10.5, 20.0], [11.5, 20.0], [11.0, 21.0], [11.005, 21.0]]
    # Each point is exactly 180 degrees of longitude from one node of "two nodes":
    # that node counts as east and as west of the point
    queries += [[0.0, -146.0], [0.0, 146.0]]
    return queries


# Each builder returns three values: the index, the nodes that the index holds, and
# arrays of zeros. A test keeps these arrays until it ends. They may sit in the memory
# of an array that the builder deleted.
def _from_points(implementation, nodes):
    return implementation(nodes), nodes, None


def _from_array(implementation, nodes, typecode="d"):
    # This builder indexes the nodes as scgraph indexes a network file: from one array
    # of points. Then it deletes its own reference to the array and creates two arrays
    # of zeros of the same size. These new arrays are likely to take the memory of the
    # deleted array. If the index read the array in place without keeping a reference
    # to it, the index would read zeros, and the test would fail.
    node_points = array(typecode, [value for p in nodes for value in p])
    index = implementation.from_array(node_points)
    del node_points
    return (
        index,
        nodes,
        [array(typecode, [0]) * (2 * len(nodes)) for _ in range(2)],
    )


def _from_units(implementation, nodes):
    # A network file can store coordinates as int32 integers, in units of 1e-7 degree.
    # This builder indexes such integers. The expected answers use the same rounded
    # coordinates, in degrees.
    units = [[round(v * 1e7) for v in p] for p in nodes]
    index, _, reused = _from_array(implementation, units, "i")
    return index, [[v / 1e7 for v in p] for p in units], reused


def _check_answers(nodes, index):
    """Compare the answers of `index` with a search of every node, for each
    point of `_queries`: the closest node, then the closest node of each
    quadrant."""
    everything = list(range(len(nodes)))
    for point in _queries(nodes):
        assert _is_closest(nodes, point, everything, index.closest_idx(point))
        found = index.closest_idx_per_quadrant(point)
        for name, ids in _quadrants(nodes, point).items():
            assert _is_closest(nodes, point, ids, found[name])


@both_snap_index_classes
@pytest.mark.parametrize(
    "network", [n for n in _networks() if n not in SCATTERED]
)
@pytest.mark.parametrize("builder", [_from_points, _from_array, _from_units])
def test_snap_index_finds_the_closest_node(implementation, network, builder):
    index, nodes, _reused = builder(implementation, _networks()[network])
    _check_answers(nodes, index)


# The ordered network has two nodes at (10, 20).
@both_snap_index_classes
@pytest.mark.parametrize("builder", [_from_points, _from_array, _from_units])
def test_snap_index_gives_the_lowest_id_of_nodes_at_the_same_place(
    implementation, builder
):
    index, nodes, _reused = builder(implementation, _networks()["ordered"])
    first_node_there = nodes.index([10.0, 20.0])

    assert index.closest_idx([10.0, 20.0]) == first_node_there
    assert index.closest_idx_per_quadrant([10.0, 20.0])["ne"] == (
        first_node_there
    )


# The ordered network has a node at longitude 180 and a node at longitude
# -180, on the equator: the same place under two names. A network often has
# such a pair, with no edge between the two nodes. A point snaps to the node
# whose longitude has its sign.
@both_snap_index_classes
@pytest.mark.parametrize("builder", [_from_points, _from_array, _from_units])
def test_snap_index_gives_the_node_on_the_same_side_of_the_antimeridian(
    implementation, builder
):
    index, nodes, _reused = builder(implementation, _networks()["ordered"])

    assert nodes[index.closest_idx([0.0, -179.99])] == [0.0, -180.0]
    assert nodes[index.closest_idx([0.0, 179.99])] == [0.0, 180.0]


@both_snap_index_classes
def test_snap_index_refuses_an_odd_number_of_coordinates(implementation):
    with pytest.raises(ValueError):
        implementation.from_array(array("d", [0.0, 0.0, 1.0]))


# The constructor takes [latitude, longitude] pairs. A flat array, points of
# three numbers and a string are not pairs. The message names from_array, which
# reads a flat array.
@both_snap_index_classes
@pytest.mark.parametrize(
    "points",
    [
        array("d", [0.0, 0.0, 1.0, 1.0]),
        [[0.0, 0.0, 5.0], [1.0, 1.0, 5.0]],
        "ab",
    ],
)
def test_snap_index_refuses_points_that_are_not_pairs(implementation, points):
    with pytest.raises(TypeError, match="from_array"):
        implementation(points)


@both_snap_index_classes
@pytest.mark.parametrize("network", SCATTERED)
def test_snap_index_refuses_scattered_nodes_and_says_how_to_sort(
    implementation, network
):
    with pytest.raises(ValueError, match="get_hilbert_order"):
        implementation(_networks()[network])


# `scgraph.snapping.node_snapping.SnapIndex` is the index that a caller builds. It
# also takes the scattered networks that the two classes above refuse. A node keeps
# its id: its position in the order given.
@pytest.mark.parametrize("network", list(_networks()))
@pytest.mark.parametrize("builder", [_from_points, _from_array, _from_units])
def test_public_snap_index_finds_the_closest_node_of_nodes_in_any_order(
    network, builder
):
    # The index warns of a scattered network: the next test checks this warning
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        index, nodes, _reused = builder(SnapIndex, _networks()[network])

    _check_answers(nodes, index)


def test_public_snap_index_warns_of_scattered_nodes_and_says_how_to_sort():
    with pytest.warns(UserWarning, match="get_hilbert_order"):
        SnapIndex(_networks()["shuffled"])


def test_public_snap_index_does_not_warn_of_nodes_sorted_as_its_warning_says():
    nodes = _networks()["shuffled"]
    order = get_hilbert_order(nodes)
    nodes = [nodes[i] for i in order]

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        SnapIndex(nodes)


# A GeoGraph may list its nodes in any order. A network file lists them in
# Hilbert order. The two geographs below hold the shuffled network in these
# two orders. The answers are checked against the nodes of each geograph.
@pytest.fixture(scope="module")
def geograph_with_shuffled_nodes():
    nodes = _networks()["shuffled"]
    return GeoGraph(graph=[{} for _ in nodes], nodes=[list(p) for p in nodes])


@pytest.fixture(scope="module")
def geograph_read_from_a_file(geograph_with_shuffled_nodes, tmp_path_factory):
    path = str(tmp_path_factory.mktemp("snap") / "nodes.scgraph")
    geograph_with_shuffled_nodes.save_as_scgraph(path)
    return GeoGraph.load_from_scgraph(path)


both_geographs = pytest.mark.parametrize(
    "name", ["geograph_with_shuffled_nodes", "geograph_read_from_a_file"]
)


@both_geographs
def test_geograph_snaps_to_the_closest_node_whatever_the_order_of_its_nodes(
    name, request
):
    geograph = request.getfixturevalue(name)

    _check_answers([list(p) for p in geograph.nodes], geograph.snap_index)


@both_geographs
def test_geograph_snaps_to_the_lowest_id_of_nodes_at_the_same_place(
    name, request
):
    geograph = request.getfixturevalue(name)
    first_node_there = list(geograph.nodes).index((10.0, 20.0))

    assert geograph.snap_index.closest_idx([10.0, 20.0]) == first_node_there
    assert geograph.snap_index.closest_idx_per_quadrant([10.0, 20.0])["ne"] == (
        first_node_there
    )


@both_geographs
def test_geograph_snaps_to_the_node_on_the_same_side_of_the_antimeridian(
    name, request
):
    geograph = request.getfixturevalue(name)

    west_of_it = geograph.snap_index.closest_idx([0.0, 179.99])
    east_of_it = geograph.snap_index.closest_idx([0.0, -179.99])

    assert geograph.nodes[west_of_it] == (0.0, 180.0)
    assert geograph.nodes[east_of_it] == (0.0, -180.0)


def test_geograph_snaps_nodes_added_to_a_network_file(tmp_path):
    # A file in Hilbert order, then enough scattered nodes added to make the order refused
    network = _networks()["ordered plus scattered"]
    ordered = _networks()["ordered"]
    path = str(tmp_path / "ordered.scgraph")
    GeoGraph(
        graph=[{} for _ in ordered], nodes=[list(p) for p in ordered]
    ).save_as_scgraph(path)
    geograph = GeoGraph.load_from_scgraph(path)
    for latitude, longitude in network[len(ordered) :]:
        geograph.add_coord_node(
            {"latitude": latitude, "longitude": longitude}, auto_edge=False
        )
    _check_answers(network, geograph.snap_index)


def test_geograph_snaps_a_query_point_to_its_modes_among_nodes_in_any_order():
    # The shuffled network: a road node, then a rail node, and so on. A snapping
    # index needs nearby nodes to follow each other. The rail nodes are not in
    # such an order, so the geograph sorts them before it builds their index.
    # Each node has an edge to the node 0 and back, so that every route exists.
    nodes = [list(p) for p in _networks()["shuffled"]]
    geograph = GeoGraph(
        graph=[{i: 1.0 for i in range(1, len(nodes))}]
        + [{0: 1.0} for _ in nodes[1:]],
        nodes=nodes,
        node_mode_ids=[i % 2 for i in range(len(nodes))],
        node_mode_table=[{"name": "road"}, {"name": "rail"}],
    )
    origin, destination = [-5.0, -5.0], [5.0, 5.0]

    route = geograph.get_route(
        {"latitude": origin[0], "longitude": origin[1]},
        {"latitude": destination[0], "longitude": destination[1]},
        snap_to_node_modes=["rail"],
        output_path=True,
    )

    # The rail nodes have the odd ids.
    rail_nodes = range(1, len(nodes), 2)
    assert _is_closest(nodes, origin, rail_nodes, route["path"][0])
    assert _is_closest(nodes, destination, rail_nodes, route["path"][-1])


def test_geograph_gives_the_closest_node_of_the_given_node_modes():
    # The road nodes 0 and 1, and the rail nodes 2 and 3, on the equator. The
    # point is 11.1 km from the road node 1, its closest node, and 55.6 km from
    # the rail node 2, the closest rail node.
    geograph = GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}, {3: 1.0}, {2: 1.0}],
        nodes=[[0.0, 0.0], [0.0, 1.0], [0.0, 0.4], [0.0, 3.0]],
        node_mode_ids=[0, 0, 1, 1],
        node_mode_table=[{"name": "road"}, {"name": "rail"}],
    )
    point = {"latitude": 0.0, "longitude": 0.9}

    assert geograph.get_closest_node_id(point, node_modes=["rail"]) == 2


@both_snap_index_classes
@pytest.mark.parametrize(
    "point_that_is_not_finite", [[float("nan"), 0.0], [0.0, float("inf")]]
)
def test_snap_index_refuses_a_coordinate_that_is_not_finite(
    implementation, point_that_is_not_finite
):
    with pytest.raises(ValueError, match="finite"):
        implementation([[0.0, 0.0], point_that_is_not_finite])


@both_snap_index_classes
@pytest.mark.parametrize("latitude", [90.1, -400.0])
def test_snap_index_refuses_a_latitude_beyond_a_pole(implementation, latitude):
    with pytest.raises(ValueError, match="latitude must be from -90 to 90"):
        implementation([[0.0, 0.0], [latitude, 0.0]])


# Release 3.6.0 gave a GeoGraph the attribute `geokdtree`.
def test_geokdtree_of_a_geograph_gives_the_id_of_the_closest_node():
    geograph = GeoGraph(graph=[{}, {}], nodes=[[0.0, 0.0], [0.0, 10.0]])

    assert geograph.geokdtree.closest_idx([0.0, 9.0]) == 1


def test_a_geokdtree_that_is_assigned_snaps_the_nodes_of_the_geograph():
    geograph = GeoGraph(graph=[{}, {}], nodes=[[0.0, 0.0], [0.0, 10.0]])
    # The ids of this tree are the reverse of the ids of the nodes, so only
    # the assigned tree gives 1 for the point at the first node.
    geograph.geokdtree = GeoKDTree(points=[[0.0, 10.0], [0.0, 0.0]])

    assert geograph.snap_index.closest_idx([0.0, 0.0]) == 1


def _region_with_a_port_abroad():
    # Two road nodes on the equator, a port that joins them, and a port 59
    # degrees of longitude away, which only a sea lane reaches
    return GeoGraph(
        graph=[
            {1: 111.0},
            {0: 111.0, 2: 1.0},
            {1: 1.0, 3: 6560.0},
            {2: 6560.0},
        ],
        nodes=[[0.0, 0.0], [0.0, 1.0], [0.0, 1.01], [0.0, 60.0]],
        node_mode_ids=[0, 0, 1, 1],
        node_mode_table=[{"name": "road"}, {"name": "port"}],
    )


def test_a_route_to_a_place_without_roads_warns_and_names_the_node_modes():
    with pytest.warns(
        UserWarning, match=r"destination.*snap_to_node_modes=\['road', 'port'\]"
    ):
        _region_with_a_port_abroad().get_route(
            {"latitude": 0.0, "longitude": 0.0},
            {"latitude": 0.0, "longitude": 60.01},
        )


def test_two_points_of_one_road_node_near_a_port_give_no_warning():
    # Each point is 55.6 km from the same road node, and as far from the port beside it.
    # The port is not closer than the road, so a route from the port would not be better.
    # The route is the straight line between the two points, of 111 km. This length must
    # not count as the distance to the closest road.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _region_with_a_port_abroad().get_route(
            {"latitude": 0.5, "longitude": 1.0},
            {"latitude": -0.5, "longitude": 1.0},
        )


def test_a_route_to_a_point_near_a_port_that_a_road_joins_gives_no_warning():
    # The destination is 27.8 km from a road and 26.7 km from the port of the region
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        _region_with_a_port_abroad().get_route(
            {"latitude": 0.0, "longitude": 0.0},
            {"latitude": 0.0, "longitude": 1.25},
        )
