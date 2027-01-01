"""Tests of `GeoGraph.get_pareto_routes`: every route between two points that no
other route dominates, for several metrics."""

import random
import re
from array import array
from itertools import product
from math import inf

import pytest

from helpers import great_circle_km, needs_the_cpp_extension

from scgraph import GeoGraph, Graph, PathNotFoundError
from scgraph.search import graph_reduction
from scgraph.search import kept_node_graph
from scgraph.search.pareto_gaps import find_pareto_paths_gap_by_gap

# The network of the example of scgraph/cpp/src/pareto_paths.hpp: four nodes, and
# each edge with its (hours, euros). From node 0 to node 3, the paths are
# A = 0-1-3 (1, 10), B = 0-2-3 (6, 6), C = 0-3 (10, 1) and D = 0-1-2-3 (6, 10).
# A dominates D. No weighted sum of hours and euros finds B: for any coefficient,
# A or C has a smaller score.
EDGES = {
    (0, 1): (0.5, 5),
    (0, 2): (3, 3),
    (0, 3): (10, 1),
    (1, 2): (2.5, 2),
    (1, 3): (0.5, 5),
    (2, 3): (3, 3),
}
ORIGIN = {"latitude": 0, "longitude": 0}  # the point of node 0
DESTINATION = {"latitude": 1, "longitude": 1}  # the point of node 3


# The three states of the example network in the tests below. create_reduction()
# with iterations=0 leaves the geograph as it is. The star-triangle rule reduces
# the nodes 0, 1 and 2, and the pass through reduces the nodes 1 and 2. On a
# reduced geograph, the paths A, B and C are then three edges from node 0 to
# node 3, two of them parallel edges: in the row of the reduced origin, or in
# the row of the kept node 0.
REDUCTIONS = pytest.mark.parametrize(
    "iterations, reduction_rule",
    [(0, "star_triangle"), (-1, "star_triangle"), (-1, "pass_through")],
    ids=["not reduced", "star triangle", "pass through"],
)


def _example_geograph(
    edges_closed_in_euros=(), km_are_hours=False, edges=EDGES
):
    """The example network, with a length of 1 km for each edge, or as many km
    as hours with `km_are_hours`. An edge of `edges_closed_in_euros` gets an
    infinite weight in the metric `euros`. `edges` replaces the edges of the
    example, with the same four nodes."""
    graph = [{}, {}, {}, {}]
    for origin_id, destination_id in edges:
        graph[origin_id][destination_id] = (
            edges[(origin_id, destination_id)][0] if km_are_hours else 1.0
        )
    geograph = GeoGraph(graph=graph, nodes=[[0, 0], [0, 1], [1, 0], [1, 1]])
    for metric_id, name in enumerate(["hours", "euros"]):
        edge_weights = {
            edge: weights[metric_id] for edge, weights in edges.items()
        }
        if name == "euros":
            edge_weights.update(dict.fromkeys(edges_closed_in_euros, inf))
        geograph.create_metric(name, weight_per_km=1, edge_weights=edge_weights)
    # The tests count the labels of a search on the network as it is
    geograph.remove_reduction()
    return geograph


def _grid_geograph():
    """A grid of 6 x 6 hubs, 0.01 degree apart, with the ids 0 to 35 row after
    row. A road joins two neighbouring hubs, both ways, through one node of its
    own. The road from hub 27 to hub 28 is one way, through three nodes of its
    own. Road k has
    1 + k % 4 hours and 4 - k % 4 euros. The last road is a second road from
    hub 8 to hub 14, with the hours and the euros of the first one swapped.
    Return the geograph and the points of four nodes, by name: "origin", the
    node of the road from hub 7 to hub 8, and "first", "middle" and "last", the
    three nodes of the road from hub 27 to hub 28."""
    nodes = [
        [row * 0.01, column * 0.01] for row in range(6) for column in range(6)
    ]
    roads = [(hub, hub + 1) for hub in range(36) if hub % 6 < 5]
    roads += [(hub, hub + 6) for hub in range(30)] + [(8, 14)]
    graph = [{} for _ in range(len(nodes) + len(roads) + 2)]
    hours, euros = {}, {}
    for road_id, (hub, other_hub) in enumerate(roads):
        road_hours, road_euros = 1 + road_id % 4, 4 - road_id % 4
        if road_id == len(roads) - 1:
            first_road_id = roads.index((8, 14))
            road_hours, road_euros = (
                4 - first_road_id % 4,
                1 + first_road_id % 4,
            )
        is_one_way = (hub, other_hub) == (27, 28)
        road_node_count = 3 if is_one_way else 1
        route = [hub]
        for position in range(1, road_node_count + 1):
            share = position / (road_node_count + 1)
            nodes.append(
                [
                    a + (b - a) * share
                    for a, b in zip(nodes[hub], nodes[other_hub])
                ]
            )
            route.append(len(nodes) - 1)
        route.append(other_hub)
        if (hub, other_hub) == (7, 8):
            points = {"origin": nodes[route[1]]}
        if is_one_way:
            points |= {
                name: nodes[node_id]
                for name, node_id in zip(
                    ["first", "middle", "last"], route[1:-1]
                )
            }
        for edge in zip(route, route[1:]):
            for u, v in [edge] if is_one_way else [edge, edge[::-1]]:
                graph[u][v] = 1.0
                hours[(u, v)] = road_hours / (road_node_count + 1)
                euros[(u, v)] = road_euros / (road_node_count + 1)
    geograph = GeoGraph(graph=graph, nodes=nodes)
    geograph.create_metric("hours", weight_per_km=1, edge_weights=hours)
    geograph.create_metric("euros", weight_per_km=1, edge_weights=euros)
    return geograph, {
        name: dict(zip(["latitude", "longitude"], point))
        for name, point in points.items()
    }


def _stages_geograph(stages):
    """Return a geograph that is a line of places, and the points of its first and
    of its last place. A "stage" joins a place to the next one. It is a list of
    branches, and each branch has its (hours, euros). A route takes one branch of
    each stage, and adds their weights.

    Example: `[[(1, 5), (2, 3)], [(4, 1)]]` has three places, and two routes, of
    (5, 6) and (6, 4).

    Two edges of a graph cannot join the same two nodes, so each branch passes a
    node of its own. Its first edge has its weights, and its second edge has 0.
    """
    hours, euros, next_node_id = {}, {}, 0
    for branches in stages:
        start_id, end_id = next_node_id, next_node_id + len(branches) + 1
        for branch_id, hours_and_euros in enumerate(branches):
            edge = (start_id, start_id + 1 + branch_id)
            hours[edge], euros[edge] = hours_and_euros
            hours[(edge[1], end_id)] = euros[(edge[1], end_id)] = 0
        next_node_id = end_id
    graph = [{} for _ in range(next_node_id + 1)]
    for origin_id, destination_id in hours:
        graph[origin_id][destination_id] = 1.0
    nodes = [[0, node_id / 100] for node_id in range(len(graph))]
    geograph = GeoGraph(graph=graph, nodes=nodes)
    geograph.create_metric("hours", weight_per_km=1, edge_weights=hours)
    geograph.create_metric("euros", weight_per_km=1, edge_weights=euros)
    return geograph, nodes[0], nodes[-1]


def _paths_and_weights(results):
    return [
        (
            result["path"],
            result["metric_weights"]["hours"],
            result["metric_weights"]["euros"],
        )
        for result in results
    ]


@REDUCTIONS
def test_pareto_routes_include_the_route_that_no_weighted_sum_finds(
    iterations, reduction_rule
):
    geograph = _example_geograph()
    geograph.create_reduction(
        iterations=iterations, reduction_rule=reduction_rule
    )

    results = geograph.get_pareto_routes(
        ORIGIN, DESTINATION, ["hours", "euros"], output_path=True
    )

    assert _paths_and_weights(results) == [
        ([0, 1, 3], 1, 10),
        ([0, 2, 3], 6, 6),
        ([0, 3], 10, 1),
    ]


def test_a_result_of_more_than_1000_routes_warns_and_names_max_routes():
    # Ten stages of two branches give 2**10 = 1024 routes. In the stage k, one
    # branch has 1 + 2**k hours and 1 euro, and the other one has 1 hour and
    # 1 + 2**k euros. So no two routes have the same hours, and the hours and the
    # euros of each route add up to 1043. A faster route always costs more, so
    # each route is a Pareto route.
    geograph, origin, destination = _stages_geograph(
        [[(1 + 2**k, 1), (1, 1 + 2**k)] for k in range(10)]
    )

    with pytest.warns(UserWarning, match="returned 1024 routes.*max_routes"):
        routes = geograph.get_pareto_routes(
            origin, destination, ["hours", "euros"]
        )

    assert len(routes) == 1024


def test_max_routes_keeps_the_routes_with_the_smallest_first_weight():
    results = _example_geograph().get_pareto_routes(
        ORIGIN, DESTINATION, ["hours", "euros"], max_routes=2, output_path=True
    )

    assert _paths_and_weights(results) == [
        ([0, 1, 3], 1, 10),
        ([0, 2, 3], 6, 6),
    ]


def test_dominance_tolerance_drops_a_route_close_to_a_returned_route():
    # With a tolerance of 0.9, a route may have 1.9 times the weights of another
    # one. A has 1 hour and 10 euros, B has 6 hours and 6 euros. A is below
    # 1.9 * 6 = 11.4 hours and 11.4 euros, so the result holds A and leaves out B
    results = _example_geograph().get_pareto_routes(
        ORIGIN,
        DESTINATION,
        ["hours", "euros"],
        dominance_tolerance=0.9,
        output_path=True,
    )

    assert _paths_and_weights(results) == [([0, 1, 3], 1, 10), ([0, 3], 10, 1)]


def test_a_dominance_tolerance_written_as_a_percentage_warns():
    # The user writes 1 for 1 %, but 1 is a fraction: 100 %
    with pytest.warns(UserWarning, match="For 1 %, give 0.01"):
        _example_geograph().get_pareto_routes(
            ORIGIN, DESTINATION, ["hours", "euros"], dominance_tolerance=1
        )


# The edges have small whole weights, such as 2 and 3 hours. These are not within 1 % of
# each other, so the test needs a tolerance of 100 % to merge some routes.
# A user gets a warning for such a value, and this test ignores it
@pytest.mark.filterwarnings("ignore:dominance_tolerance=1 is 100%")
def test_routes_with_dominance_tolerance_are_in_order_and_none_dominates_another():
    # With a tolerance, the search does not find the routes in the order of their
    # weights. In this network, it finds three routes, in this order of their
    # (hours, euros, kg): (4, 0, 1), (3, 3, 0), (3, 1, 0). The last one dominates
    # the second one. So the result must hold (3, 1, 0), then (4, 0, 1).
    edges = {(0, 1): (3, 0, 0), (0, 2): (2, 0, 0), (0, 4): (2, 1, 1)}
    edges |= {(1, 4): (0, 3, 0), (2, 1): (0, 0, 1), (2, 3): (0, 0, 0)}
    edges |= {(2, 4): (2, 0, 1), (3, 4): (1, 1, 0)}
    graph = [{v: 1.0 for u, v in edges if u == node_id} for node_id in range(5)]
    geograph = GeoGraph(graph=graph, nodes=[[0, k] for k in range(5)])
    metrics = ["hours", "euros", "kg"]
    for metric_id, name in enumerate(metrics):
        weights = {edge: edges[edge][metric_id] for edge in edges}
        geograph.create_metric(name, weight_per_km=1, edge_weights=weights)
    geograph.remove_reduction()

    routes = geograph.get_pareto_routes(
        [0, 0], [0, 4], metrics, dominance_tolerance=1
    )

    hours, euros = (
        [route["metric_weights"][name] for route in routes]
        for name in ("hours", "euros")
    )
    assert hours == sorted(set(hours)) and len(hours) > 1
    assert euros == sorted(set(euros), reverse=True)


@pytest.mark.filterwarnings("error")
def test_no_route_with_dominance_tolerance_comes_back_to_a_node():
    # The places 1 and 2 are 0.1 hour and 0.1 euro apart. The place 1 is the faster
    # one to reach, and the place 2 the cheaper one. With a tolerance of 1 %, the
    # search takes one for the other. It finds the path 0, 1, 2, 1, 4, 5, which goes
    # from place 1 to place 2 and back. The returned route must not have this detour
    hours_and_euros = {
        (0, 1): (100, 100),
        (0, 2): (100.5, 99.5),
        (1, 2): (0.1, 0.1),
        (2, 1): (0.1, 0.1),
        (1, 3): (1, 50),
        (1, 4): (50, 1),
        (3, 5): (1, 1),
        (4, 5): (1, 1),
    }
    geograph = GeoGraph(
        nodes=[[0, node_id] for node_id in range(6)],
        graph=[
            {end: 1.0 for start, end in hours_and_euros if start == node_id}
            for node_id in range(6)
        ],
    )
    for metric_id, metric in enumerate(["hours", "euros"]):
        geograph.create_metric(
            metric,
            weight_per_km=1,
            edge_weights={
                edge: weights[metric_id]
                for edge, weights in hours_and_euros.items()
            },
        )
    geograph.remove_reduction()

    routes = geograph.get_pareto_routes(
        [0, 0],
        [0, 5],
        ["hours", "euros"],
        dominance_tolerance=0.01,
        output_path=True,
    )

    assert [route["path"] for route in routes] == [[0, 1, 3, 5], [0, 1, 4, 5]]


# A search that stops at the limit of labels gives a warning
@pytest.mark.filterwarnings("error")
def test_a_search_with_dominance_tolerance_ends_with_fewer_labels():
    # Each stage has two branches that differ by 1.8 %: one is faster, and the other
    # one is cheaper. The search makes 54 labels, so it ends before the limit of 100
    # labels. It would make 151 labels if it did not merge the labels of a node.
    geograph, origin, destination = _stages_geograph(
        [[(2**k, 1.018 * 2**k), (1.018 * 2**k, 2**k)] for k in range(6)]
    )
    geograph.remove_reduction()

    routes = geograph.get_pareto_routes(
        origin,
        destination,
        # With two metrics, the call would go on after the limit, one part of the
        # front after the other. With a third one, a search that reaches it stops
        ["hours", "euros", "length"],
        dominance_tolerance=0.01,
        max_search_labels=100,
    )

    assert routes


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize(
    "network_change, expected_paths",
    [
        ({}, [[0, 1, 3], [0, 2, 3], [0, 3]]),
        ({"edges_closed_in_euros": [(0, 1)]}, [[0, 2, 3], [0, 3]]),
        # The edge from 0 to 3 now has the 1 hour of the path 0-1-3, and 12 euros
        # where this path has 10. So it is not a Pareto path
        ({"edges": EDGES | {(0, 3): (1, 12)}}, [[0, 1, 3], [0, 2, 3]]),
    ],
)
def test_a_front_beyond_max_search_labels_is_complete_with_dominance_tolerance(
    network_change, expected_paths
):
    # A limit of 1 label stops the first search at once, before it finds a route.
    # So every route comes from the searches of the parts of the front. The first
    # case is the second example of scgraph/cpp/src/pareto_gaps.hpp.
    results = _example_geograph(**network_change).get_pareto_routes(
        ORIGIN,
        DESTINATION,
        ["hours", "euros"],
        dominance_tolerance=0.1,
        max_search_labels=1,
        output_path=True,
    )

    assert [result["path"] for result in results] == expected_paths


def _search_routes_of_eight_stages(max_search_labels):
    """Return the routes that `get_pareto_routes` finds with a tolerance of 1 %, and
    every route of the network, to check the first ones. Each route is its (hours,
    euros).

    Each of the eight stages has a fast and expensive branch, a slow and cheap one,
    and one between them. So the network has 3**8 = 6561 routes, of 49 to 99 hours.
    One search needs more than 1150 labels to find the whole front."""
    stages = [
        [(size, 2.5 * size), (1.4 * size, 1.9 * size), (2 * size, size)]
        for size in (1.5**k for k in range(8))
    ]
    geograph, origin, destination = _stages_geograph(stages)
    geograph.remove_reduction()
    results = geograph.get_pareto_routes(
        origin,
        destination,
        ["hours", "euros"],
        dominance_tolerance=0.01,
        max_search_labels=max_search_labels,
        output_path=True,
    )
    every_route = [
        [sum(weights) for weights in zip(*branches)]
        for branches in product(*stages)
    ]
    return [route[1:] for route in _paths_and_weights(results)], every_route


def _has_a_returned_route_within_one_percent(route, returned_routes):
    # 1.01001 and not 1.01: two sums of the same weights in another order can differ
    # in their last digits
    return any(
        hours <= 1.01001 * route[0] and euros <= 1.01001 * route[1]
        for hours, euros in returned_routes
    )


@pytest.mark.filterwarnings("error")
def test_the_gaps_of_a_front_keep_the_promise_of_dominance_tolerance():
    # The first search stops at 63 hours. The searches of the parts of the front find
    # the rest, up to 99 hours, without a warning.
    returned_routes, every_route = _search_routes_of_eight_stages(
        max_search_labels=1150
    )

    assert all(
        _has_a_returned_route_within_one_percent(route, returned_routes)
        for route in every_route
    )


def test_the_gaps_give_every_route_on_both_sides_of_a_route_that_divides_them():
    # Nine routes join two places, each with its (hours, euros). The first search
    # stops before it finds one. The run then finds the fastest route, the cheapest
    # route, and the route of (3, 30) between them. It searches the two parts of the
    # front that are left, from 1 to 3 hours and from 3 to 21 hours. The seven Pareto
    # routes differ by more than 1 %, so the result must hold all of them.
    pareto_branches = [
        (1, 60),
        (2, 40),
        (3, 30),
        (5, 29),
        (8, 27),
        (13, 7),
        (21, 4),
    ]
    dominated_branches = [(3, 45), (13, 9)]
    geograph, origin, destination = _stages_geograph(
        [pareto_branches + dominated_branches]
    )

    routes = geograph.get_pareto_routes(
        origin,
        destination,
        ["hours", "euros"],
        dominance_tolerance=0.01,
        max_search_labels=1,
        output_path=True,
    )

    assert [
        route[1:] for route in _paths_and_weights(routes)
    ] == pareto_branches


def test_the_bound_of_a_search_that_stops_in_a_gap_is_true():
    # With 500 labels, the first search stops at 53 hours. The searches of the parts
    # of the front go on, and find more routes. One part, near 56 hours, still needs
    # more than 500 labels and is too small to divide, so the call ends there. Its
    # warning gives the bound below which the front is complete. This bound must be
    # above 53 hours, and no route below it may be missing.
    with pytest.warns(UserWarning) as warning:
        returned_routes, every_route = _search_routes_of_eight_stages(
            max_search_labels=500
        )

    hours_where_the_front_is_complete = float(
        re.search(r"is below ([^ ]+)\. ", str(warning[0].message)).group(1)
    )
    assert hours_where_the_front_is_complete > 53.1
    assert all(
        _has_a_returned_route_within_one_percent(route, returned_routes)
        for route in every_route
        if route[0] < hours_where_the_front_is_complete
    )


def test_a_route_is_not_returned_when_another_has_the_same_first_weight_and_a_smaller_second_weight():
    # The paths 0-1 and 0-2-1 both reach node 1 in 1 hour. The path 0-1 has
    # 5 euros. The path 0-2-1 has 2 euros, so it dominates the path 0-1. The two
    # paths have the same hours, so only their euros decide which path the search
    # keeps. The path 0-1-3 (2 hours, 6 euros) must not be returned, because the
    # path 0-2-1-3 (2 hours, 3 euros) dominates it.
    edges = {(0, 1): (1, 5), (0, 2): (0.5, 1), (2, 1): (0.5, 1), (1, 3): (1, 1)}

    results = _example_geograph(edges=edges).get_pareto_routes(
        ORIGIN, DESTINATION, ["hours", "euros"], output_path=True
    )

    assert _paths_and_weights(results) == [([0, 2, 1, 3], 2, 3)]


def _example_search():
    return _example_geograph(), ORIGIN, DESTINATION


def _reduced_grid_search():
    geograph, points = _grid_geograph()
    # `star_mesh`, the default, puts every node of this small grid but one in
    # one chain, and the search then runs on the network
    geograph.create_reduction(reduction_rule="star_triangle")
    return geograph, points["origin"], points["middle"]


# In the first case, the search on the example makes 7 labels. The run in
# scgraph/cpp/src/pareto_paths.hpp has made 6 labels after round 2 and 7 after
# round 4. With a limit of 6 labels, the search stops before it takes the label
# of B. The first key of this label, as pareto_paths.hpp defines it, is 6 hours.
# The second case: the search on the reduced grid makes 40 labels. With a limit
# of 30 labels, it stops before the second path, which has 13.5 hours.
@pytest.mark.parametrize(
    "build_search, max_search_labels, expected, hours_below",
    [
        (_example_search, 6, [([0, 1, 3], 1, 10)], 6),
        (
            _reduced_grid_search,
            30,
            [([42, 8, 98, 14, 48, 15, 83, 21, 89, 27, 59, 60], 12.5, 12.5)],
            13.5,
        ),
    ],
    ids=["example", "reduced grid"],
)
def test_a_search_stopped_by_max_search_labels_returns_its_first_pareto_routes(
    build_search, max_search_labels, expected, hours_below
):
    geograph, origin, destination = build_search()

    with pytest.warns(
        UserWarning, match=re.escape(f"'hours' is below {hours_below}.")
    ):
        results = geograph.get_pareto_routes(
            origin,
            destination,
            ["hours", "euros"],
            max_search_labels=max_search_labels,
            output_path=True,
        )

    assert _paths_and_weights(results) == expected


def test_a_search_stopped_before_its_first_route_raises_a_memory_error():
    # With a limit of 5 labels, the search stops before round 3, which finds A
    with pytest.raises(MemoryError, match="max_search_labels=5"):
        _example_geograph().get_pareto_routes(
            ORIGIN, DESTINATION, ["hours", "euros"], max_search_labels=5
        )


def test_pareto_routes_take_no_edge_that_a_metric_closes():
    # Without the edge 0 -> 3, C = 0-3 is no longer a path
    results = _example_geograph(
        edges_closed_in_euros=[(0, 3)]
    ).get_pareto_routes(
        ORIGIN, DESTINATION, ["hours", "euros"], output_path=True
    )

    assert _paths_and_weights(results) == [
        ([0, 1, 3], 1, 10),
        ([0, 2, 3], 6, 6),
    ]


@REDUCTIONS
@pytest.mark.parametrize(
    "points", [(ORIGIN, DESTINATION), (DESTINATION, ORIGIN)], ids=["0-3", "3-0"]
)
def test_no_route_with_open_edges_raises_path_not_found(
    iterations, reduction_rule, points
):
    # The edges into node 3 are closed in euros, and no edge enters node 0. The
    # star-triangle rule reduces node 0, which then has no route from a kept node.
    geograph = _example_geograph(edges_closed_in_euros=[(0, 3), (1, 3), (2, 3)])
    geograph.create_reduction(
        iterations=iterations, reduction_rule=reduction_rule
    )

    with pytest.raises(PathNotFoundError):
        geograph.get_pareto_routes(*points, ["hours", "euros"])


def test_the_bound_of_a_stopped_search_is_the_weight_of_the_next_pareto_route():
    # Each edge is as many km long as it has hours, so the length orders the
    # paths as the hours do. Each point is 0.01 degree from its node: each path
    # has two off-graph legs. With 6 labels, the search stops before it takes
    # the label of B. The bound is the length of B, in metres with its legs.
    geograph = _example_geograph(km_are_hours=True)
    origin = {"latitude": 0, "longitude": -0.01}
    destination = {"latitude": 1, "longitude": 1.01}
    length_of_b = 1000 * (
        6
        + great_circle_km([0, -0.01], [0, 0])
        + great_circle_km([1, 1], [1, 1.01])
    )

    with pytest.warns(UserWarning) as warning:
        geograph.get_pareto_routes(
            origin,
            destination,
            ["length", "euros"],
            max_search_labels=6,
            output_length_units="m",
        )

    bound = float(
        re.search(r"is below ([^ ]+)\. ", str(warning[0].message)).group(1)
    )
    # Six digits, rounded down
    assert length_of_b * (1 - 1e-5) < bound <= length_of_b


def test_the_routes_of_a_front_hold_one_tuple_for_each_point(tmp_path):
    # The points of a network file become Python objects when a route reads them.
    # The three routes pass the nodes 0 and 3, and each route has legs.
    path = str(tmp_path / "example.scgraph")
    _example_geograph().save_as_scgraph(path)
    geograph = GeoGraph.load_from_scgraph(path)

    routes = geograph.get_pareto_routes(
        ORIGIN, DESTINATION, ["hours", "euros"], output_legs=True
    )

    points = [
        point
        for route in routes
        for part in (route, *route["legs"])
        for point in part["coordinate_path"]
    ]
    assert len(routes) == 3
    # One object in memory for each of the four nodes
    assert len({id(point) for point in points}) == len(set(points)) == 4


def test_length_is_a_metric_of_the_pareto_routes():
    # Each edge is 1 km long: C = 0-3 is the shortest path and the cheapest
    results = _example_geograph().get_pareto_routes(
        ORIGIN, DESTINATION, ["length", "euros"], output_path=True
    )

    assert [
        (result["path"], result["length"], result["metric_weights"]["euros"])
        for result in results
    ] == [([0, 3], 1, 1)]


def test_two_points_of_one_node_have_one_pareto_route_the_straight_line():
    # Each point is 0.045 degree (5 km) from node 0, and snaps to it
    north_of_node_0, east_of_node_0 = (0.045, 0), (0, 0.045)

    results = _example_geograph().get_pareto_routes(
        north_of_node_0, east_of_node_0, ["hours", "euros"]
    )

    assert [result["coordinate_path"] for result in results] == [
        [north_of_node_0, east_of_node_0]
    ]


@pytest.mark.filterwarnings("error")
@pytest.mark.parametrize("reduction_rule", ["star_triangle", "pass_through"])
@pytest.mark.parametrize(
    "ends, routes_to_the_boundary",
    [
        pytest.param(("origin", "middle"), "stored", id="two chains"),
        pytest.param(("first", "last"), "stored", id="one chain"),
        pytest.param(
            ("origin", "middle"),
            "searched",
            marks=needs_the_cpp_extension,
            id="two chains, searched routes",
        ),
    ],
)
def test_a_reduced_geograph_returns_the_pareto_routes_of_the_network(
    reduction_rule, ends, routes_to_the_boundary
):
    # Both reduction rules reduce the four named nodes. "origin" and "middle"
    # are in two chains: the search reads the reduction. The route into
    # "middle" passes a hidden node, which reduced_inverse_graph gives. One
    # Pareto route takes the second road from hub 8 to hub 14. In the reduction,
    # this road is a parallel edge. A parallel edge joins the same two nodes as
    # another edge. "first" and "last" are in one chain: the search runs on the
    # network. The search from "origin" to "middle" on the network makes 66
    # labels, so the limit of 50 labels stops it. The search on the reduction
    # makes 40 or 37 labels. A search that stops at the limit gives a warning,
    # and the test turns a warning into an error.
    # With "searched", the reduction stores no route to the boundary. The query
    # adds the chain of each end, and a search in its chain gives the hidden
    # nodes of each contracted edge of a path. The search from "first" to "last"
    # runs on the network, so this case has no form with searched routes.
    geograph, points = _grid_geograph()
    origin, destination = (points[name] for name in ends)
    expected = geograph.get_pareto_routes(
        origin, destination, ["hours", "euros"], output_path=True
    )
    geograph.create_reduction(
        reduction_rule=reduction_rule,
        routes_to_the_boundary=routes_to_the_boundary,
    )

    results = geograph.get_pareto_routes(
        origin,
        destination,
        ["hours", "euros"],
        max_search_labels=50,
        output_path=True,
    )

    assert _paths_and_weights(results) == _paths_and_weights(expected)


def test_a_reduced_geograph_follows_a_metric_created_after_a_search():
    # The pass through keeps the nodes 0 and 3, and the row of node 0 holds A, B
    # and C: A dominates D = 0-1-2-3. The metric "tolls" has 1 euro on the edges
    # of D and 10 on the other edges, so D becomes a Pareto route. The geograph
    # builds its reduction again, and the search must read the graph of the
    # kept nodes of the new reduction, not the one of the first search.
    geograph = _example_geograph()
    geograph.create_reduction(reduction_rule="pass_through")
    geograph.get_pareto_routes(ORIGIN, DESTINATION, ["hours", "euros"])
    geograph.create_metric(
        "tolls",
        weight_per_km=1,
        edge_weights={
            edge: 1 if edge in [(0, 1), (1, 2), (2, 3)] else 10
            for edge in EDGES
        },
    )

    results = geograph.get_pareto_routes(
        ORIGIN, DESTINATION, ["hours", "tolls"], output_path=True
    )

    assert [
        (
            result["path"],
            result["metric_weights"]["hours"],
            result["metric_weights"]["tolls"],
        )
        for result in results
    ] == [([0, 1, 3], 1, 11), ([0, 1, 2, 3], 6, 3)]


@pytest.mark.parametrize(
    "wrong_argument",
    [
        {"metrics": ["hours"]},
        {"metrics": ["hours", "hours"]},
        {"max_routes": 0},
        {"dominance_tolerance": -1},
        {"max_search_labels": 0},
        {"output_coordinate_path": "no_such_format"},
    ],
)
def test_a_wrong_argument_raises_a_value_error_that_names_it(wrong_argument):
    arguments = {"metrics": ["hours", "euros"], **wrong_argument}
    (name,) = wrong_argument

    with pytest.raises(ValueError, match=name):
        _example_geograph().get_pareto_routes(ORIGIN, DESTINATION, **arguments)


@needs_the_cpp_extension
@pytest.mark.parametrize(
    "metric_count, dominance_tolerance, max_search_labels",
    # 0 labels sets no limit. With 3000 labels, the first search stops, and the
    # two builds must divide the front in the same way
    [(3, 0.0, 0), (3, 0.01, 0), (2, 0.01, 3000)],
)
def test_both_builds_return_the_same_pareto_paths(
    us_freeway, metric_count, dominance_tolerance, max_search_labels
):
    from scgraph import cpp

    # Three metrics: the km, and two metrics of km times a random factor per edge
    node_first_edge_ids, edge_destination_node_ids, lengths = (
        us_freeway._read_edge_arrays()
    )
    generator = random.Random(1)
    weights_of_metrics = [lengths] + [
        array("d", (km * generator.uniform(0.5, 1.5) for km in lengths))
        for _ in range(2)
    ]
    nodes = us_freeway.nodes
    seattle, miami = [
        min(
            range(len(nodes)),
            key=lambda node_id: great_circle_km(nodes[node_id], point),
        )
        for point in ([47.6, -122.33], [25.76, -80.19])
    ]
    arguments = (
        node_first_edge_ids,
        edge_destination_node_ids,
        weights_of_metrics[:metric_count],
        [seattle],
        [miami],
    )
    limits = {
        "max_paths": 0,
        "dominance_tolerance": dominance_tolerance,
        "max_search_labels": max_search_labels,
    }

    python_paths, python_first_key_at_stop = find_pareto_paths_gap_by_gap(
        *arguments, **limits
    )
    cpp_paths, cpp_first_key_at_stop = cpp.find_pareto_paths_gap_by_gap(
        *arguments, **limits
    )

    assert len(python_paths) > 2
    assert (cpp_paths, cpp_first_key_at_stop) == (
        python_paths,
        python_first_key_at_stop,
    )


@needs_the_cpp_extension
def test_both_builds_return_the_same_pareto_paths_on_a_reduction(us_freeway):
    from scgraph import cpp

    # The three metrics of the test above. Each end is the reduced node closest
    # to its city.
    node_first_edge_ids, edge_destination_node_ids, lengths = (
        us_freeway._read_edge_arrays()
    )
    generator = random.Random(1)
    weights_of_metrics = [lengths] + [
        array("d", (km * generator.uniform(0.5, 1.5) for km in lengths))
        for _ in range(2)
    ]
    # The marks of the default reduction rule, from a graph of its own: the
    # shared geograph stays as it is
    graph = Graph(graph=[dict(row) for row in us_freeway.graph])
    graph.create_reduction()
    marks = bytes(graph.is_reduced)
    nodes = us_freeway.nodes
    seattle, miami = [
        min(
            (node_id for node_id in range(len(nodes)) if marks[node_id]),
            key=lambda node_id: great_circle_km(nodes[node_id], point),
        )
        for point in ([47.6, -122.33], [25.76, -80.19])
    ]

    def find_paths(build, kernel, routes_to_the_boundary="stored"):
        reduction = build.build_graph_reduction(
            node_first_edge_ids,
            edge_destination_node_ids,
            weights_of_metrics,
            marks,
            routes_to_the_boundary,
        )
        paths, _ = kernel.find_pareto_paths_on_reduction(
            kernel.build_kept_node_graph(reduction),
            reduction,
            reduction.weights_of_metrics,
            reduction.inverse_weights_of_metrics,
            (node_first_edge_ids, edge_destination_node_ids),
            weights_of_metrics,
            [seattle],
            [miami],
            max_paths=0,
            dominance_tolerance=0.0,
            max_search_labels=0,
        )
        return paths

    python_paths = find_paths(graph_reduction, kept_node_graph)
    edge_ids = {
        (node_id, edge_destination_node_ids[edge_id]): edge_id
        for node_id in range(len(node_first_edge_ids) - 1)
        for edge_id in range(
            node_first_edge_ids[node_id], node_first_edge_ids[node_id + 1]
        )
    }

    def find_totals(paths):
        # A pair of nodes that no edge joins raises a KeyError
        return [
            sum(weights[edge_ids[pair]] for pair in zip(path, path[1:]))
            for path in paths
            for weights in weights_of_metrics
        ]

    # Without routes to the boundary, the query adds the chain of each end. A
    # search in this chain gives the hidden nodes of each contracted edge of a
    # path. The weights of two routes can differ only by the rounding of their
    # sums. The search can then give another path. So the test compares the
    # paths of "searched" by their totals.
    assert len(python_paths) > 2
    assert find_paths(cpp, cpp) == python_paths
    assert find_totals(find_paths(cpp, cpp, "searched")) == pytest.approx(
        find_totals(python_paths)
    )
