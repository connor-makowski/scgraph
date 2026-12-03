import random
from copy import deepcopy

import pytest
from scgraph.graph import Graph as PyGraph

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


def test_reduce_iterations_python():
    g = PyGraph(_build_iterative_reducible_graph())

    # iterations = 0 -> no reduction
    g.reduce(0)
    assert g.reduced_graph is None

    # iterations = 1 -> pass 1 only
    g.reduce(1, reduction_rule="pass_through")
    assert g.reduced_graph is not None
    assert g.is_reduced[1] is True
    assert g.is_reduced[2] is True
    assert g.is_reduced[4] is True
    assert g.is_reduced[6] is True
    assert g.is_reduced[7] is True
    assert g.is_reduced[8] is True
    assert g.is_reduced[0] is True
    assert g.is_reduced[3] is False  # not reduced in pass 1
    assert g.is_reduced[5] is False  # degree 3
    assert g.is_reduced[9] is False  # degree 3

    # iterations = 2 -> pass 2 reduces node 3
    g.reduce(2, reduction_rule="pass_through")
    assert g.is_reduced[3] is True

    # iterations = -1 -> convergence (same as 2 here)
    g.reduce(-1, reduction_rule="pass_through")
    assert g.is_reduced[3] is True

    # Query works across multi-iteration reduction
    res = g.dijkstra(10, 12)
    assert res["path"] == [10, 5, 4, 3, 8, 9, 12]
    assert abs(res["length"] - 6.0) < 1e-6


@needs_the_cpp_extension
def test_reduce_iterations_parity():
    py_g = PyGraph(_build_iterative_reducible_graph())
    cpp_g = CppGraph(_build_iterative_reducible_graph())

    for iters in [0, 1, 2, -1]:
        py_g.reduce(iters)
        cpp_g.reduce(iters)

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
    # only. A kept node is a node that reduce() did not reduce.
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
    # A pass-through node only carries traffic between its neighbors: reduce()
    # can replace it by direct links. Its neighbors are the kept nodes next to
    # it once the reduced nodes are hidden. The node is entered from some
    # neighbor. It leaves towards one neighbor only (a one-way chain), or
    # towards two neighbors that are also all its entries (a two-way chain).
    inverse = [{} for _ in graph]
    for u, row in enumerate(graph):
        for v in row:
            inverse[v][u] = 1
    exits = _find_kept_nodes_reached(node, graph, is_reduced)
    entries = _find_kept_nodes_reached(node, inverse, is_reduced)
    is_one_way_chain = len(exits) == 1
    is_two_way_chain = len(exits) == 2 and entries <= exits
    return bool(entries) and (is_one_way_chain or is_two_way_chain)


# By default, reduce() repeats its passes until no pass reduces a node. The
# 200 random graphs are small enough to print when the test fails.
def test_reduce_by_default_leaves_no_pass_through_node(graph_class):
    rng = random.Random(0)
    for _ in range(200):
        graph = _build_random_graph(rng)
        g = graph_class(deepcopy(graph))
        g.reduce()
        kept_nodes = [u for u in range(len(graph)) if not g.is_reduced[u]]
        assert [
            u for u in kept_nodes if _is_pass_through(u, graph, g.is_reduced)
        ] == [], graph


# The star-triangle reduction rule reduces a node when the new edges
# between its neighbors are not more than its own edges. The seven nodes have
# edges both ways: 0-1, 0-2, 0-3, 0-4, and one edge between each pair of the
# nodes 1, 2, 3, 5 and 6. The first pass reduces node 4: 1 * 1 - 1 = 0 new edges
# for 2 edges. Node 0 then has three neighbors. The second pass reduces it:
# 3 * 3 - 3 = 6 new edges for 6 edges. Each other node has four neighbors or
# more, so it stays.
@pytest.mark.parametrize(
    "iterations, reduced_ids", [(1, [4]), (-1, [0, 4])], ids=["1", "-1"]
)
def test_star_triangle_reduces_a_node_that_adds_no_more_edges_than_it_removes(
    graph_class, iterations, reduced_ids
):
    graph = graph_class(
        [
            {1: 1, 2: 1, 3: 1, 4: 1},
            {0: 1, 2: 1, 3: 1, 5: 1, 6: 1},
            {0: 1, 1: 1, 3: 1, 5: 1, 6: 1},
            {0: 1, 1: 1, 2: 1, 5: 1, 6: 1},
            {0: 1},
            {1: 1, 2: 1, 3: 1, 6: 1},
            {1: 1, 2: 1, 3: 1, 5: 1},
        ]
    )

    graph.reduce(iterations, reduction_rule="star_triangle")

    assert [
        node_id for node_id in range(7) if graph.is_reduced[node_id]
    ] == reduced_ids


# Node 0 has four neighbors {1, 2, 3, 4} (8 directed edges removed). Pairs 1-2
# and 3-4 already have edges both ways (4 directed edges), so only 12 - 4 = 8
# directed edges are missing. star_triangle keeps node 0 (12 > 8), while
# star_mesh reduces node 0 (8 <= 8). Hubs 5 and 6 keep nodes 1..4 at degree 5+
# without enough edges among their neighbors to be reduced.
def _degree_four_with_two_neighbor_edges():
    return [
        {1: 1, 2: 1, 3: 1, 4: 1},
        {0: 1, 2: 1, 5: 1, 6: 1, 7: 1},
        {0: 1, 1: 1, 5: 1, 6: 1, 8: 1},
        {0: 1, 4: 1, 5: 1, 7: 1, 8: 1},
        {0: 1, 3: 1, 6: 1, 7: 1, 8: 1},
        {1: 1, 2: 1, 3: 1, 9: 1, 10: 1},
        {1: 1, 2: 1, 4: 1, 9: 1, 10: 1},
        {1: 1, 3: 1, 4: 1, 9: 1, 10: 1},
        {2: 1, 3: 1, 4: 1, 9: 1, 10: 1},
        {5: 1, 6: 1, 7: 1, 8: 1, 10: 1},
        {5: 1, 6: 1, 7: 1, 8: 1, 9: 1},
    ]


def test_star_mesh_reduces_degree_four_node_when_missing_edges_fit(graph_class):
    star_triangle_graph = graph_class(_degree_four_with_two_neighbor_edges())
    star_triangle_graph.reduce(1, reduction_rule="star_triangle")
    assert star_triangle_graph.is_reduced[0] is False

    star_mesh_graph = graph_class(_degree_four_with_two_neighbor_edges())
    star_mesh_graph.reduce(1, reduction_rule="star_mesh")
    assert star_mesh_graph.is_reduced[0] is True


# A degree-4 node whose neighbors have no edges between them needs 12 new edges
# for 8 removed, so star_mesh keeps it.
def test_star_mesh_keeps_degree_four_node_when_missing_edges_exceed_removed(
    graph_class,
):
    # Node 0 joins {1, 2, 3, 4} with no edges between {1, 2, 3, 4}.
    # Nodes 1..4 each also join four separate hubs so none of them is reduced.
    adj = [{} for _ in range(9)]
    for neighbor in (1, 2, 3, 4):
        adj[0][neighbor] = 1
        adj[neighbor][0] = 1
        for hub in (5, 6, 7, 8):
            adj[neighbor][hub] = 1
            adj[hub][neighbor] = 1
    graph = graph_class(adj)
    graph.reduce(1, reduction_rule="star_mesh")
    assert graph.is_reduced[0] is False


# The missing-edge pair check stops at degree 16: a complete graph of 18 nodes
# (each node has 17 in-neighbors and 17 out-neighbors) keeps every node.
def test_star_mesh_keeps_clique_above_degree_16(graph_class):
    clique = [{v: 1 for v in range(18) if v != u} for u in range(18)]
    graph = graph_class(clique)
    graph.reduce(-1, reduction_rule="star_mesh")
    assert not any(graph.is_reduced)


# A degree-4 node whose neighbors share one undirected edge (2 directed edges)
# needs 10 new directed edges for 8 removed (fill = +2): star_mesh keeps it,
# while star_mesh_fill reduces it.
def test_star_mesh_fill_reduces_degree_four_node_within_fill_budget(
    graph_class,
):
    adj = [{} for _ in range(9)]
    for neighbor in (1, 2, 3, 4):
        adj[0][neighbor] = 1
        adj[neighbor][0] = 1
        for hub in (5, 6, 7, 8):
            adj[neighbor][hub] = 1
            adj[hub][neighbor] = 1
    adj[1][2] = adj[2][1] = 1

    strict_graph = graph_class([dict(row) for row in adj])
    strict_graph.reduce(1, reduction_rule="star_mesh")
    assert strict_graph.is_reduced[0] is False

    fill_graph = graph_class([dict(row) for row in adj])
    fill_graph.reduce(1, reduction_rule="star_mesh_fill")
    assert fill_graph.is_reduced[0] is True


# A degree-4 node with no edges between its neighbors needs 12 new edges for 8
# removed (fill = +4 > +2), so star_mesh_fill keeps it.
def test_star_mesh_fill_keeps_node_exceeding_fill_budget(graph_class):
    adj = [{} for _ in range(9)]
    for neighbor in (1, 2, 3, 4):
        adj[0][neighbor] = 1
        adj[neighbor][0] = 1
        for hub in (5, 6, 7, 8):
            adj[neighbor][hub] = 1
            adj[hub][neighbor] = 1
    graph = graph_class(adj)
    graph.reduce(1, reduction_rule="star_mesh_fill")
    assert graph.is_reduced[0] is False


# The fill pair check stops at degree 12: a complete graph of 14 nodes (each
# node has 13 in-neighbors and 13 out-neighbors) keeps every node.
def test_star_mesh_fill_keeps_clique_above_degree_12(graph_class):
    clique = [{v: 1 for v in range(14) if v != u} for u in range(14)]
    graph = graph_class(clique)
    graph.reduce(-1, reduction_rule="star_mesh_fill")
    assert not any(graph.is_reduced)


@pytest.mark.parametrize(
    "reduction_rule",
    ["star_triangle", "star_mesh", "star_mesh_fill", "pass_through"],
)
def test_max_chain_size_caps_every_chain(graph_class, reduction_rule):
    # A line of 12 nodes (0-1-...-11) joined at both ends to a 5-node core
    adj = [{v: 1 for v in range(5) if v != u} for u in range(5)]
    for _ in range(10):
        adj.append({})
    # Link 0 - 5 - 6 - ... - 14 - 1
    line = [0, *range(5, 15), 1]
    for u, v in zip(line, line[1:]):
        adj[u][v] = 1
        adj[v][u] = 1
    graph = graph_class(adj)

    graph.reduce(reduction_rule=reduction_rule, max_chain_size=3)

    chain_sizes = {}
    for chain_id in graph.reduced_node_chain_ids:
        if chain_id is not None:
            chain_sizes[chain_id] = chain_sizes.get(chain_id, 0) + 1
    assert chain_sizes
    assert max(chain_sizes.values()) <= 3
    # Node 9 sits five hops from node 0 along 0-5-6-7-8-9 (and six hops via 0-1-14-..-9)
    assert graph.bidirectional_dijkstra(0, 9)["length"] == 5.0


@needs_the_cpp_extension
def test_star_mesh_fill_marks_match_between_cpp_and_python(marnet):
    py_graph = PyGraph([dict(row) for row in marnet.graph])
    cpp_graph = CppGraph([dict(row) for row in marnet.graph])
    py_graph.reduce(-1, reduction_rule="star_mesh_fill")
    cpp_graph.reduce(-1, reduction_rule="star_mesh_fill")
    assert py_graph.is_reduced == cpp_graph.is_reduced
    # Controlled fill hides strictly more nodes than strict star_mesh on marnet
    strict_graph = CppGraph([dict(row) for row in marnet.graph])
    strict_graph.reduce(-1, reduction_rule="star_mesh")
    assert sum(cpp_graph.is_reduced) > sum(strict_graph.is_reduced)
