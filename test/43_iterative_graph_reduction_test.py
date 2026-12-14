import random
from array import array
from collections import Counter
from copy import deepcopy

import pytest
from scgraph import GeoGraph
from scgraph.search.graph import Graph as PyGraph
from scgraph.search.reduction_rules import REDUCTION_RULES

from helpers import CppGraph, needs_the_cpp_extension


def _build_iterative_reducible_graph():
    graph = [
        {1: 1.0, 6: 1.0},  # 0
        {0: 1.0, 2: 1.0},  # 1
        {1: 1.0, 3: 1.0},  # 2
        {2: 1.0, 4: 1.0, 7: 1.0, 8: 1.0},  # 3
        {3: 1.0, 5: 1.0},  # 4
        {4: 1.0, 10: 1.0, 11: 1.0},  # 5 (degree 3)
        {0: 1.0, 7: 1.0},  # 6
        {3: 1.0, 6: 1.0},  # 7
        {3: 1.0, 9: 1.0},  # 8
        {8: 1.0, 12: 1.0, 13: 1.0},  # 9 (degree 3)
        {5: 1.0},  # 10
        {5: 1.0},  # 11
        {9: 1.0},  # 12
        {9: 1.0},  # 13
    ]
    return graph


# `iterations` counts the passes of each of the two stages of
# create_reduction(). Nodes 0 to 3 have edges both ways: 0-1, 0-2, 0-3, 1-2 and
# 1-3. Node 4 has edges both ways with node 3 only, and node 5 with node 2 only.
# With one pass of each stage, stage 1 hides nodes 4 and 5. Nodes 2 and 3 then
# have two neighbors, 0 and 1, and stage 2 hides them. Node 0 then has one
# neighbor, node 1, but its id is lower: only a second pass hides it. Node 1
# then has no neighbor left.
def test_reduce_iterations_python():
    g = PyGraph(
        [
            {1: 1.0, 2: 1.0, 3: 1.0},  # 0
            {0: 1.0, 2: 1.0, 3: 1.0},  # 1
            {0: 1.0, 1: 1.0, 5: 1.0},  # 2
            {0: 1.0, 1: 1.0, 4: 1.0},  # 3
            {3: 1.0},  # 4
            {2: 1.0},  # 5
        ]
    )

    # iterations = 0 -> no reduction
    g.create_reduction(0)
    assert g.reduced_graph is None

    # iterations = 1 -> one pass of each stage
    g.create_reduction(1, reduction_rule="pass_through")
    assert [u for u in range(6) if g.is_reduced[u]] == [2, 3, 4, 5]

    # iterations = 2 -> the second pass reduces node 0
    g.create_reduction(2, reduction_rule="pass_through")
    assert [u for u in range(6) if g.is_reduced[u]] == [0, 2, 3, 4, 5]

    # iterations = -1 -> convergence (same as 2 here)
    g.create_reduction(-1, reduction_rule="pass_through")
    assert [u for u in range(6) if g.is_reduced[u]] == [0, 2, 3, 4, 5]

    # Query works across multi-iteration reduction
    res = g.dijkstra(5, 1)
    assert res["path"] == [5, 2, 1]
    assert abs(res["length"] - 2.0) < 1e-6


@needs_the_cpp_extension
def test_reduce_iterations_parity():
    py_g = PyGraph(_build_iterative_reducible_graph())
    cpp_g = CppGraph(_build_iterative_reducible_graph())

    for iters in [0, 1, 2, -1]:
        py_g.create_reduction(iters)
        cpp_g.create_reduction(iters)

        assert py_g.is_reduced == cpp_g.is_reduced
        assert py_g.reduced_node_chain_ids == cpp_g.reduced_node_chain_ids
        assert py_g.reduced_graph == cpp_g.reduced_graph
        assert py_g.reduced_inverse_graph == cpp_g.reduced_inverse_graph

        if py_g.reduced_graph is not None:
            py_res = py_g.dijkstra(10, 12)
            cpp_res = cpp_g.dijkstra(10, 12)
            assert py_res == cpp_res


def _build_random_graph(rng):
    # One-way and two-way links, self-loops and separate parts.
    n = rng.randint(2, 30)
    graph = [{} for _ in range(n)]
    for _ in range(rng.randint(n - 1, 2 * n)):
        a, b = rng.randrange(n), rng.randrange(n)
        graph[a][b] = 1
        if rng.random() < 0.5:
            graph[b][a] = 1
    return graph


def _find_kept_nodes_reached(node, adjacency, is_reduced):
    # The kept nodes that a walk from `node` reaches through reduced nodes
    # only. A kept node is a node that create_reduction() did not reduce.
    found, stack, seen = set(), [node], {node}
    while stack:
        for v in adjacency[stack.pop()]:
            if v not in seen:
                seen.add(v)
                if is_reduced[v]:
                    stack.append(v)
                else:
                    found.add(v)
    return found


def _is_pass_through(node, graph, is_reduced):
    # A pass-through node only carries traffic between its neighbors:
    # create_reduction() can replace it by direct links. Its neighbors are the
    # kept nodes next to it once the reduced nodes are hidden. The node is
    # entered from some neighbor. It leaves towards one neighbor only (a one-way
    # chain), or towards two neighbors that are also all its entries (a two-way
    # chain).
    inverse = [{} for _ in graph]
    for u, row in enumerate(graph):
        for v in row:
            inverse[v][u] = 1
    exits = _find_kept_nodes_reached(node, graph, is_reduced)
    entries = _find_kept_nodes_reached(node, inverse, is_reduced)
    is_one_way_chain = len(exits) == 1
    is_two_way_chain = len(exits) == 2 and entries <= exits
    return bool(entries) and (is_one_way_chain or is_two_way_chain)


# By default, create_reduction() repeats its passes until no pass reduces a
# node. The 200 random graphs are small enough to print when the test fails.
def test_reduce_by_default_leaves_no_pass_through_node(graph_class):
    rng = random.Random(0)
    for _ in range(200):
        graph = _build_random_graph(rng)
        g = graph_class(deepcopy(graph))
        g.create_reduction()
        kept_nodes = [u for u in range(len(graph)) if not g.is_reduced[u]]
        assert [
            u for u in kept_nodes if _is_pass_through(u, graph, g.is_reduced)
        ] == [], graph


# The star-triangle reduction rule reduces a node when the new edges
# between its neighbors are not more than its own edges. The eight nodes have
# edges both ways: 0-1, 0-2, 0-3, 0-4, 1-2, 1-3, 1-7, and one edge between each
# pair of the nodes 2, 3, 4, 5 and 6. With one pass of each stage, stage 1
# reduces node 7: 1 * 1 - 1 = 0 new edges for 2 edges. Node 1 then has three
# neighbors, 0, 2 and 3, and stage 2 reduces it: 3 * 3 - 3 = 6 new edges for 6
# edges. Node 0 then has three neighbors, 2, 3 and 4, but its id is lower: only
# a second pass reduces it. Each other node has four neighbors or more, so it
# stays.
@pytest.mark.parametrize(
    "iterations, reduced_ids", [(1, [1, 7]), (-1, [0, 1, 7])], ids=["1", "-1"]
)
def test_star_triangle_reduces_a_node_that_adds_no_more_edges_than_it_removes(
    graph_class, iterations, reduced_ids
):
    graph = graph_class(
        [
            {1: 1, 2: 1, 3: 1, 4: 1},
            {0: 1, 2: 1, 3: 1, 7: 1},
            {0: 1, 1: 1, 3: 1, 4: 1, 5: 1, 6: 1},
            {0: 1, 1: 1, 2: 1, 4: 1, 5: 1, 6: 1},
            {0: 1, 2: 1, 3: 1, 5: 1, 6: 1},
            {2: 1, 3: 1, 4: 1, 6: 1},
            {2: 1, 3: 1, 4: 1, 5: 1},
            {1: 1},
        ]
    )

    graph.create_reduction(iterations, reduction_rule="star_triangle")

    assert [
        node_id for node_id in range(8) if graph.is_reduced[node_id]
    ] == reduced_ids


_FIVE_NODE_STAR_MESH_GRAPH = [
    {1: 1, 2: 1, 3: 1, 4: 1},
    {0: 1, 2: 1},
    {0: 1, 1: 1},
    {0: 1, 4: 1},
    {0: 1, 3: 1},
]


def _line(node_count):
    # This graph is a line of nodes. An edge of weight 1 joins two neighbors
    # both ways.
    return [
        {v: 1.0 for v in (u - 1, u + 1) if 0 <= v < node_count}
        for u in range(node_count)
    ]


# The star-mesh reduction rule reduces a node when the missing edges between
# its neighbors are not more than its own edges. Node 0 has edges both ways
# with nodes 1, 2, 3 and 4, and the graph also has the edges 1-2 and 3-4, both
# ways. Without node 0, 8 edges leave the graph. Its neighbors make 12 pairs,
# and 4 of them have an edge, so 8 edges are missing. So the star-mesh rule
# reduces node 0. The star-triangle rule counts the 12 pairs, and keeps it.
def test_star_mesh_counts_only_the_missing_edges_between_the_neighbors(
    graph_class,
):
    graph = graph_class([dict(row) for row in _FIVE_NODE_STAR_MESH_GRAPH])

    graph.create_reduction(1, reduction_rule="star_mesh")

    assert graph.is_reduced[0] is True


# A row of a graph can list one destination twice. The graph then has two
# parallel edges. The star-mesh rule counts the neighbors of a node, so it
# counts such a destination once. In the graph of the test above, the row of
# node 0 lists node 1 twice.
def test_star_mesh_marks_the_same_nodes_with_a_destination_listed_twice(
    graph_class,
):
    graph_listing_node_1_twice = graph_class._from_edge_arrays(
        array("i", [0, 5, 7, 9, 11, 13]),
        array("i", [1, 1, 2, 3, 4, 0, 2, 0, 1, 0, 4, 0, 3]),
        array("d", [1.0] * 13),
    )
    graph = graph_class([dict(row) for row in _FIVE_NODE_STAR_MESH_GRAPH])

    graph_listing_node_1_twice.create_reduction(reduction_rule="star_mesh")
    graph.create_reduction(reduction_rule="star_mesh")

    assert graph_listing_node_1_twice.is_reduced == graph.is_reduced


# A chain is a group of reduced nodes joined by edges. By default, each
# reduction rule keeps a chain at 256 nodes. On a line of nodes with edges both
# ways, it reduces 256 nodes in a row, then keeps one node. The line has 9,000
# nodes, so it crosses windows of 4,096 node ids of the star-mesh rule. The
# chains of two windows meet in stage 2, and the limit holds there too.
@pytest.mark.parametrize("reduction_rule", list(REDUCTION_RULES))
def test_create_reduction_limits_a_chain_to_256_nodes(
    graph_class, reduction_rule
):
    graph = graph_class(_line(9000))

    graph.create_reduction(reduction_rule=reduction_rule)

    chain_node_counts = Counter(graph.reduced_node_chain_ids)
    del chain_node_counts[None]
    assert max(chain_node_counts.values()) == 256


# With max_node_count_of_chain=None, a chain has no limit. On the line of the
# test above, each reduction rule then makes a chain of more than 256 nodes.
@pytest.mark.parametrize("reduction_rule", list(REDUCTION_RULES))
def test_create_reduction_with_no_limit_makes_a_chain_of_more_than_256_nodes(
    graph_class, reduction_rule
):
    graph = graph_class(_line(9000))

    graph.create_reduction(
        reduction_rule=reduction_rule, max_node_count_of_chain=None
    )

    chain_node_counts = Counter(graph.reduced_node_chain_ids)
    del chain_node_counts[None]
    assert max(chain_node_counts.values()) > 256


# A grid of 120 x 120 nodes, which has 4 windows of 4,096 node ids. Each edge
# of the grid is kept with a probability of 0.7, and a kept edge is one-way
# with a probability of 0.2. So the grid has nodes with one, two, three and
# four neighbors, and each reduction rule hides nodes in each window.
def _grid_with_random_one_way_edges():
    rng = random.Random(0)
    grid = [{} for _ in range(120 * 120)]
    for u in range(120 * 120):
        for v in (u + 1, u + 120):
            if (v == u + 1 and v % 120 == 0) or v >= 120 * 120:
                continue
            if rng.random() < 0.7:
                grid[u][v] = 1.0
                if rng.random() >= 0.2:
                    grid[v][u] = 1.0
    return grid


# The marks of each reduction rule do not depend on the count of threads. With
# the C++ extension, create_reduction() marks the nodes of windows of 4,096 node
# ids on several threads at the same time.
@needs_the_cpp_extension
@pytest.mark.parametrize("reduction_rule", list(REDUCTION_RULES))
def test_create_reduction_marks_the_same_nodes_on_one_thread(
    monkeypatch, reduction_rule
):
    graph_on_all_threads = CppGraph(_grid_with_random_one_way_edges())
    graph_on_one_thread = CppGraph(_grid_with_random_one_way_edges())

    graph_on_all_threads.create_reduction(reduction_rule=reduction_rule)
    monkeypatch.setenv("SCGRAPH_MAX_THREADS", "1")
    graph_on_one_thread.create_reduction(reduction_rule=reduction_rule)

    assert graph_on_one_thread.is_reduced == graph_on_all_threads.is_reduced


def _reduce_a_graph(node_count, **settings):
    graph = CppGraph(_line(node_count))
    graph.create_reduction(max_node_count_of_chain=1, **settings)
    return graph.reduction_level_statistics


def _reduce_a_geograph(node_count, **settings):
    geograph = GeoGraph(
        graph=_line(node_count),
        nodes=[[0, node_id * 0.01] for node_id in range(node_count)],
    )
    geograph.create_reduction(max_node_count_of_chain=1, **settings)
    return geograph.reduction_level_statistics


# The setting routes_to_the_boundary chooses the form of each level of a
# reduction, and reduction_level_statistics shows it. The docstring of
# Graph.create_reduction gives the rule of "auto". Each graph is a line. With
# chains of 1 node, each level keeps one node in two. The largest chain has 1
# node, so level 1 with "auto" searches its routes from 140 kept nodes up,
# while higher levels (level 2 and above) store their routes under "auto".
@needs_the_cpp_extension
@pytest.mark.parametrize(
    "build_reduction_statistics, node_count, settings, kept_node_counts_and_forms",
    [
        pytest.param(
            _reduce_a_graph,
            100,
            {},
            [(50, "stored")],
            id="50 kept < 140 x 1: stored",
        ),
        pytest.param(
            _reduce_a_graph,
            400,
            {},
            [(200, "searched")],
            id="200 kept >= 140 x 1: searched",
        ),
        pytest.param(
            _reduce_a_graph,
            100,
            {"level_count": 2},
            [(50, "stored"), (25, "stored")],
            id="small 2-level: stored, then stored",
        ),
        pytest.param(
            _reduce_a_graph,
            1200,
            {"level_count": 2},
            [(600, "searched"), (300, "stored")],
            id="600 kept >= 140 x 1: searched at level 1; higher level stored",
        ),
        pytest.param(
            _reduce_a_graph,
            1200,
            {"level_count": 3},
            [(600, "searched"), (300, "stored"), (150, "stored")],
            id="3-level auto: searched at level 1; higher levels stored",
        ),
        pytest.param(
            _reduce_a_graph,
            400,
            {"level_count": 2, "routes_to_the_boundary": "searched"},
            [(200, "searched"), (100, "searched")],
            id="searched at each level",
        ),
        pytest.param(
            _reduce_a_graph,
            1200,
            {
                "level_count": 2,
                "routes_to_the_boundary": ["stored", "searched"],
            },
            [(600, "stored"), (300, "searched")],
            id="explicit stored, then searched",
        ),
        pytest.param(
            _reduce_a_geograph,
            1200,
            {"level_count": 2},
            [(600, "searched"), (300, "stored")],
            id="geograph 2-level auto: searched at level 1; higher level stored",
        ),
    ],
)
def test_routes_to_the_boundary_chooses_the_form_of_each_level(
    build_reduction_statistics, node_count, settings, kept_node_counts_and_forms
):
    table = build_reduction_statistics(node_count, **settings)

    assert [
        (row["kept_node_count"], row["routes_to_the_boundary"]) for row in table
    ] == kept_node_counts_and_forms


def _square_grid(side):
    # A grid of side x side nodes, with an edge of weight 1 between two
    # neighbors in both directions. A neighbor is in the same row or in the
    # same column.
    return [
        {
            v: 1
            for v in (u - side, u - 1, u + 1, u + side)
            if 0 <= v < side * side
            and (v // side == u // side or v % side == u % side)
        }
        for u in range(side * side)
    ]


# The example of the section HIGHER LEVELS of `scgraph/search/graph_reducer.py` uses
# this grid. The grid has 4 rows of 4 nodes. An edge of weight 1 joins two
# neighbors in both directions. The second level of the grid keeps 5 nodes. Some
# edges between these 5 nodes are beaten. For each of these edges, a route of
# two edges through a third kept node is shorter.
def test_the_removal_of_the_beaten_edges_keeps_the_lengths(graph_class):
    grid = _square_grid(4)
    settings = {"level_count": 2, "max_node_count_of_chain": 2}
    limit = "max_edge_count_of_node_to_remove_beaten_edges"
    with_beaten_edges = graph_class(grid)
    with_beaten_edges.create_reduction(**settings, **{limit: 0})
    without_beaten_edges = graph_class(grid)
    without_beaten_edges.create_reduction(**settings, **{limit: None})

    assert (
        without_beaten_edges.reduction_level_statistics[1]["stored_edge_count"]
        < with_beaten_edges.reduction_level_statistics[1]["stored_edge_count"]
    )
    assert (
        without_beaten_edges.dijkstra(0, 15)["length"]
        == with_beaten_edges.dijkstra(0, 15)["length"]
    )


# With level_count="auto", create_reduction() adds no level that reduces fewer
# than 30 % of the nodes of the level below. With chains of 2 nodes, the levels
# of this grid of 5 x 5 nodes keep 14 nodes, then 8. A third level would keep 6
# of these 8 nodes: it would reduce 25 % of them.
def test_automatic_levels_stop_before_a_level_that_reduces_few_nodes(
    graph_class,
):
    g = graph_class(_square_grid(5))
    g.create_reduction(level_count="auto", max_node_count_of_chain=2)

    assert len(g.reduction_level_statistics) == 2


# The hierarchy of a reduced graph holds the kept nodes of the deepest level
# that keeps 32 nodes or more. With chains of 4 nodes, the levels of this grid
# of 10 x 10 nodes keep 67 nodes, then 32, then 18 and fewer.
def test_a_hierarchy_holds_the_kept_nodes_of_the_deepest_level_of_32_nodes(
    graph_class,
):
    g = graph_class(_square_grid(10))
    g.create_reduction(level_count="auto", max_node_count_of_chain=4)

    assert g.create_contraction_hierarchy().nodes_count == 32


# Passing a list of chain limits sets the limit of each level independently.
# On this 6 x 6 grid, [4, 2] keeps [18, 11] nodes while [4, 4] keeps [18, 9].
def test_max_node_count_of_chain_gives_each_level_its_own_limit(graph_class):
    grid = _square_grid(6)
    g = graph_class(grid)
    g.create_reduction(level_count=2, max_node_count_of_chain=[4, 2])

    assert [
        level["kept_node_count"] for level in g.reduction_level_statistics
    ] == [18, 11]
