import copy
import math
from itertools import permutations
import pytest
from scgraph import GeoGraph, Graph
from scgraph.utils import distance_converter, haversine
from helpers import assert_result

_NODES = [
    [0, 0],
    [0, 1],
    [1, 0],
    [1, 1],
    [1, 2],
    [2, 1],
]
_GRAPH = [
    {1: 5, 2: 1},
    {0: 5, 2: 2, 3: 1},
    {0: 1, 1: 2, 3: 4, 4: 8},
    {1: 1, 2: 4, 4: 3, 5: 6},
    {2: 8, 3: 3},
    {3: 6},
]
_EXPECTED = {
    "coordinate_path": [[0, 0], [0, 0], [1, 0], [0, 1], [1, 1], [2, 1], [2, 1]],
    "length": 10,
}


@pytest.fixture(scope="module")
def basic_geograph():
    return GeoGraph(nodes=_NODES, graph=_GRAPH)


def test_graph_validation(basic_geograph):
    basic_geograph.validate()


def test_node_validation(basic_geograph):
    basic_geograph.validate_nodes()


def test_route(basic_geograph):
    assert_result(
        basic_geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 2, "longitude": 1},
        ),
        _EXPECTED,
    )


def test_coordinate_path_holds_each_node_and_the_shape_of_each_link():
    # Three nodes on the equator, linked 0 - 1 - 2. The shape of a link is the
    # list of the points that the link passes between its two nodes.
    nodes = [[0, 0], [0, 1], [0, 2]]
    links = [{1: 1}, {0: 1, 2: 1}, {1: 1}]
    # The link 0 -> 1 bends to the north and the link 1 -> 0 bends to the
    # south. The links between nodes 1 and 2 have no shape.
    link_shapes = [{1: [[0.1, 0.5]]}, {0: [[-0.1, 0.5]]}, {}]
    geograph = GeoGraph(nodes=nodes, graph=links, shapes=link_shapes)

    route = geograph.get_route(
        origin={"latitude": 0, "longitude": 0},
        destination={"latitude": 0, "longitude": 2},
    )

    assert route["coordinate_path"] == [
        (0, 0),  # the requested origin
        (0, 0),  # node 0, which is at the same place
        (0.1, 0.5),  # the shape of the link 0 -> 1
        (0, 1),  # node 1
        (0, 2),  # node 2
        (0, 2),  # the requested destination
    ]


def _point(node):
    return {"latitude": node[0], "longitude": node[1]}


def _shape_of_link(u, v):
    """Two points on the link u -> v, at one third and at two thirds of the way.
    They are moved 0.01 degree north when u < v and south when u > v, so the
    shapes of u -> v and of v -> u differ. They are rounded to 1e-7 degree, as
    a network file stores them."""
    (lat_u, lon_u), (lat_v, lon_v) = _NODES[u], _NODES[v]
    offset = 0.01 if u < v else -0.01
    return [
        [
            round(lat_u + (lat_v - lat_u) * t + offset, 7),
            round(lon_u + (lon_v - lon_u) * t, 7),
        ]
        for t in (1 / 3, 2 / 3)
    ]


# The shape of every link of _GRAPH, in each direction. The links 3 -> 5 and
# 5 -> 3 have none: every route to node 5 ends with a link without a shape.
_LINK_SHAPES = [
    {v: _shape_of_link(u, v) for v in links if {u, v} != {3, 5}}
    for u, links in enumerate(_GRAPH)
]


def _geograph_with_link_shapes():
    return GeoGraph(
        nodes=copy.deepcopy(_NODES),
        graph=copy.deepcopy(_GRAPH),
        shapes=copy.deepcopy(_LINK_SHAPES),
    )


def _save_and_read_back(geograph, tmp_path):
    """Save the geograph to a network file and return the geograph read from
    that file."""
    filename = str(tmp_path / "shaped.scgraph")
    geograph.save_as_scgraph(filename)
    return GeoGraph.load_from_scgraph(filename)


def test_every_coordinate_path_follows_the_links_of_its_path():
    geograph = _geograph_with_link_shapes()

    for origin_id, destination_id in permutations(range(6), 2):
        route = geograph.get_route(
            origin=_point(_NODES[origin_id]),
            destination=_point(_NODES[destination_id]),
            output_path=True,
        )

        # The requested origin and the first node, which are at the same place.
        # Then, for each link of the path, the shape of the link and the node
        # at its end. Then the requested destination.
        expected = [_NODES[origin_id], _NODES[origin_id]]
        for u, v in zip(route["path"], route["path"][1:]):
            expected += _LINK_SHAPES[u].get(v, []) + [_NODES[v]]
        expected.append(_NODES[destination_id])
        assert route["path"][-1] == destination_id
        assert route["coordinate_path"] == list(map(tuple, expected))


def test_reduction_changes_no_route_of_a_geograph_with_link_shapes():
    unreduced = _geograph_with_link_shapes()
    reduced = _geograph_with_link_shapes()

    reduced.create_reduction(iterations=1)

    for origin, destination in permutations(_NODES, 2):
        query = {
            "origin": _point(origin),
            "destination": _point(destination),
            "output_path": True,
        }
        expected = unreduced.get_route(**query)
        assert reduced.get_route(**query) == expected


def test_network_file_changes_no_route_of_a_geograph_with_link_shapes(
    tmp_path,
):
    saved = _geograph_with_link_shapes()

    read_back = _save_and_read_back(saved, tmp_path)

    for origin, destination in permutations(_NODES, 2):
        query = {
            "origin": _point(origin),
            "destination": _point(destination),
            "output_path": True,
        }
        expected = saved.get_route(**query)
        assert read_back.get_route(**query) == expected


def test_reduction_changes_no_route_of_a_geograph_read_from_a_network_file(
    tmp_path,
):
    # A geograph read from a network file reads the shapes of its links from
    # the file. The reduction must work on these shapes too.
    unreduced = _geograph_with_link_shapes()
    reduced = _save_and_read_back(unreduced, tmp_path)

    reduced.create_reduction(iterations=1)

    for origin, destination in permutations(_NODES, 2):
        query = {
            "origin": _point(origin),
            "destination": _point(destination),
            "output_path": True,
        }
        expected = unreduced.get_route(**query)
        assert reduced.get_route(**query) == expected


def test_route_between_two_points_far_from_the_network_is_a_straight_line():
    geograph = _geograph_with_link_shapes()

    # The two points are 0.01 degree apart and about 12 degrees away from the
    # closest node: the route does not enter the network.
    route = geograph.get_route(
        origin={"latitude": 10, "longitude": 10},
        destination={"latitude": 10, "longitude": 10.01},
    )

    assert route["coordinate_path"] == [(10, 10), (10, 10.01)]


@pytest.mark.parametrize("weight_only", [False, True])
@pytest.mark.parametrize("snap_type", ["closest", "quadrant", "all"])
def test_route_between_two_points_of_one_node_is_as_long_as_the_straight_line(
    snap_type, weight_only
):
    geograph = GeoGraph(nodes=[[0, 0], [0, 1]], graph=[{1: 111.2}, {0: 111.2}])

    # Both points snap to node 0. One is 0.045 degree (5 km) north of it, and the other is
    # 0.045 degree east of it. So the way through node 0 has 10 km.
    route = geograph.get_route(
        origin=(0.045, 0),
        destination=(0, 0.045),
        origin_snap_type=snap_type,
        snap_circuity=1,
        weight_only=weight_only,
    )

    # The two points and node 0 make a right triangle, with two sides of 0.045 degree. The
    # straight line is its third side: 0.045 x sqrt(2) degree, or 7.1 km.
    expected_km = 6371 * math.radians(0.045 * math.sqrt(2))
    assert route["metric_weights"] == {"length": pytest.approx(expected_km)}


def test_route_from_an_added_node_starts_with_that_node():
    geograph = _geograph_with_link_shapes()
    # add_coord_node links the new node to the nodes around it. These new
    # links have no shape.
    added_point = {"latitude": 3, "longitude": 1.5}
    geograph.add_coord_node(added_point)

    # origin_snap_type="all" joins the requested origin to every node
    # around it, so also to the added node, which is at the same place.
    route = geograph.get_route(
        origin=added_point,
        destination={"latitude": 0, "longitude": 1.5},
        origin_snap_type="all",
    )

    # The requested origin, then the added node. The rest of the route follows
    # links that have a shape, which the tests above check.
    assert route["coordinate_path"][:2] == [(3, 1.5), (3, 1.5)]


def test_route_from_a_node_added_to_a_reduced_geograph_read_from_a_file(
    tmp_path,
):
    # The same requirement as the test above, on a geograph that was read
    # from a network file and then reduced: both change how the geograph
    # stores its nodes and links.
    geograph = _save_and_read_back(_geograph_with_link_shapes(), tmp_path)
    geograph.create_reduction(iterations=1)
    added_point = {"latitude": 3, "longitude": 1.5}
    geograph.add_coord_node(added_point)

    route = geograph.get_route(
        origin=added_point,
        destination={"latitude": 0, "longitude": 1.5},
        origin_snap_type="all",
    )

    assert route["coordinate_path"][:2] == [(3, 1.5), (3, 1.5)]


@pytest.mark.parametrize(
    "output_coordinate_path, second_node_of_the_route",
    [
        ("list_of_tuples", (1, 0)),
        ("list_of_lists", [1, 0]),
        ("list_of_lists_long_first", [0, 1]),
        ("list_of_dicts", {"latitude": 1, "longitude": 0}),
    ],
)
def test_output_coordinate_path_chooses_the_form_of_each_point(
    basic_geograph, output_coordinate_path, second_node_of_the_route
):
    route = basic_geograph.get_route(
        origin={"latitude": 0, "longitude": 0},
        destination={"latitude": 2, "longitude": 1},
        output_coordinate_path=output_coordinate_path,
    )

    # The origin and its node come first
    assert route["coordinate_path"][2] == second_node_of_the_route


def test_a_change_of_a_point_of_a_route_raises_and_moves_nothing():
    """A route shares its points with the geograph, so a caller cannot change them."""
    # The edge from the node 0 to the node 1 has one shape point. The caller
    # gives each point as a list.
    network = GeoGraph(
        graph=[{1: 300.0}, {}],
        nodes=[[0.0, 0.0], [0.0, 2.0]],
        shapes=[{1: [[1.0, 1.0]]}, {}],
    )
    route = network.get_route(
        {"latitude": 0.0, "longitude": 0.0},
        {"latitude": 0.0, "longitude": 2.0},
    )

    # The first and the last point are the two points of the query
    for point in route["coordinate_path"][1:-1]:
        with pytest.raises(TypeError):
            point[0] = 45.0

    assert network.nodes[0] == (0.0, 0.0)
    assert network.intermediate_nodes == [{1: [(1.0, 1.0)]}, {}]


def test_the_error_of_a_change_of_a_node_names_the_methods_to_call():
    network = GeoGraph(graph=[{}], nodes=[(0.0, 0.0)])

    with pytest.raises(TypeError, match="add_coord_node"):
        network.nodes[0] = (45.0, 0.0)


def test_a_geograph_refuses_a_new_list_of_nodes():
    network = GeoGraph(graph=[{}], nodes=[(0.0, 0.0)])

    with pytest.raises(AttributeError):
        network.nodes = [(45.0, 0.0)]


def test_a_route_gives_a_tuple_for_each_point_that_the_caller_writes():
    network = GeoGraph(
        graph=[{1: 300.0}, {}],
        nodes=[(0.0, 0.0), (0.0, 2.0)],
        shapes=[{1: [(0.5, 0.5)]}, {}],
    )

    network.intermediate_nodes[0][1] = [[1.0, 1.0]]
    route = network.get_route(
        {"latitude": 0.0, "longitude": 0.0},
        {"latitude": 0.0, "longitude": 2.0},
    )

    # The first and the last point are the two points of the query
    assert route["coordinate_path"][1:-1] == [
        (0.0, 0.0),
        (1.0, 1.0),
        (0.0, 2.0),
    ]


def test_a_change_of_the_list_of_the_caller_moves_no_node():
    """The geograph keeps its own points: the lists of the caller stay free."""
    points_of_the_caller = [[0.0, 0.0], [0.0, 2.0]]
    network = GeoGraph(graph=[{1: 300.0}, {}], nodes=points_of_the_caller)

    points_of_the_caller[1][0] = 45.0

    assert network.nodes[1] == (0.0, 2.0)


# `nodes` gives each point as a tuple. A caller can also write a list.
@pytest.mark.parametrize("point_type", [tuple, list])
def test_a_route_can_start_and_end_at_points_that_the_geograph_returned(
    basic_geograph, point_type
):
    route = basic_geograph.get_route(
        origin=point_type(basic_geograph.nodes[0]),
        destination=point_type(basic_geograph.nodes[5]),
    )

    assert_result(route, _EXPECTED)


def test_snap_type_all_finds_the_nodes_on_the_other_side_of_longitude_180():
    # The origin, at longitude 179.9, is 0.2 degrees west of node 0 and 0.9
    # degrees east of node 2. The way through node 2 is much longer.
    geograph = GeoGraph(
        nodes=[[0, -179.9], [0, -170], [0, 179]],
        graph=[{1: 1100, 2: 5000}, {0: 1100}, {0: 5000}],
    )

    route = geograph.get_route(
        origin={"latitude": 0, "longitude": 179.9},
        destination={"latitude": 0, "longitude": -170},
        origin_snap_type="all",
        snap_lat_lon_bound=1,
        output_path=True,
    )

    assert route["path"] == [0, 1]


def test_get_route_refuses_weight_only_in_the_arguments_of_the_algorithm(
    basic_geograph,
):
    with pytest.raises(ValueError, match="weight_only=True to get_route"):
        basic_geograph.get_route(
            origin={"latitude": 0, "longitude": 0},
            destination={"latitude": 2, "longitude": 1},
            algorithm_kwargs={"weight_only": True},
        )


def _dijkstra_on_the_graph_argument(origin_id, destination_id, graph):
    # A custom algorithm that receives the edges of the graph as `graph`.
    return Graph(graph).dijkstra(origin_id, destination_id)


@Graph.algorithm
def _dijkstra_on_the_search_graph(self, origin_id, destination_id):
    # A custom algorithm of `@Graph.algorithm`: it searches the reduced graph.
    return Graph(self.search_graph).dijkstra(origin_id, destination_id)


@pytest.mark.parametrize(
    "custom_dijkstra",
    [_dijkstra_on_the_graph_argument, _dijkstra_on_the_search_graph],
)
def test_custom_algorithm_finds_the_same_routes_on_a_reduced_geograph(
    custom_dijkstra,
):
    unreduced = GeoGraph(nodes=_NODES, graph=_GRAPH)
    reduced = GeoGraph(nodes=_NODES, graph=_GRAPH)

    reduced.create_reduction()

    for origin, destination in permutations(_NODES, 2):
        query = {
            "origin": _point(origin),
            "destination": _point(destination),
            "algorithm_fn": custom_dijkstra,
        }
        expected = unreduced.get_route(**query)
        assert reduced.get_route(**query) == expected


# 1 mile is exactly 1.609344 km. A route of 1 mile on a geograph in miles,
# `distance_converter` and `haversine` give 1.609344 km for 1 mile.
def test_one_mile_is_exactly_1_609344_km_in_every_conversion_of_a_length():
    # Two points of the equator, one degree of longitude apart
    points = [[0, 0], [0, 1]]
    geograph_in_miles = GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}], nodes=points, geograph_units="mi"
    )

    route = geograph_in_miles.get_route(
        {"latitude": 0, "longitude": 0},
        {"latitude": 0, "longitude": 1},
        output_length_units="km",
    )

    assert [
        route["length"],
        distance_converter(1, input_units="mi", output_units="km"),
        haversine(*points) / haversine(*points, units="mi"),
    ] == pytest.approx([1.609344] * 3, rel=1e-12)
