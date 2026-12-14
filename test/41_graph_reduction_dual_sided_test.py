import random

import pytest

from scgraph.search.graph import Graph as PyGraph
from scgraph.search.reduction_rules import REDUCTION_RULES

from helpers import CppGraph, needs_the_cpp_extension


def _build_complex_chain_graph(graph_class):
    # Graph layout:
    # J0 (0) is a junction (degree 3) -> unreduced
    # Chain 1: 0 - 1 - 2 - 3 (1, 2 reduced)
    # J1 (3) is a junction (degree 3) -> unreduced
    # Chain 2: 3 - 4 - 5 - 6 (4, 5 reduced)
    # J2 (6) is a junction (degree 3) -> unreduced
    # Side dummy nodes on junctions with degree 3:
    # 0 connects to 100, 101
    # 3 connects to 102, 103
    # 6 connects to 104, 105
    data = {
        0: {1: 2.0, 100: 10.0, 101: 10.0},
        1: {0: 2.0, 2: 3.0},  # reduced, Chain A
        2: {1: 3.0, 3: 4.0},  # reduced, Chain A
        3: {2: 4.0, 4: 1.5, 102: 10.0, 103: 10.0},  # unreduced junction
        4: {3: 1.5, 5: 2.5},  # reduced, Chain B
        5: {4: 2.5, 6: 3.5},  # reduced, Chain B
        6: {5: 3.5, 104: 10.0, 105: 10.0},  # unreduced junction
        100: {0: 10.0, 101: 10.0, 106: 1.0, 107: 1.0},
        101: {0: 10.0, 100: 10.0, 108: 1.0, 109: 1.0},
        102: {3: 10.0, 103: 10.0, 110: 1.0, 111: 1.0},
        103: {3: 10.0, 102: 10.0, 112: 1.0, 113: 1.0},
        104: {6: 10.0, 105: 10.0, 114: 1.0, 115: 1.0},
        105: {6: 10.0, 104: 10.0, 116: 1.0, 117: 1.0},
        106: {100: 1.0, 107: 1.0},
        107: {100: 1.0, 106: 1.0},
        108: {101: 1.0, 109: 1.0},
        109: {101: 1.0, 108: 1.0},
        110: {102: 1.0, 111: 1.0},
        111: {102: 1.0, 110: 1.0},
        112: {103: 1.0, 113: 1.0},
        113: {103: 1.0, 112: 1.0},
        114: {104: 1.0, 115: 1.0},
        115: {104: 1.0, 114: 1.0},
        116: {105: 1.0, 117: 1.0},
        117: {105: 1.0, 116: 1.0},
    }

    max_node = max(data.keys())
    adj_list = [data.get(i, {}) for i in range(max_node + 1)]
    return graph_class(adj_list)


def test_dual_sided_reduction(graph_class):
    g = _build_complex_chain_graph(graph_class)
    g.create_reduction()
    # The cases below start or end on reduced chain nodes
    assert all(g.is_reduced[u] for u in (1, 2, 4, 5))

    algorithms = [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "dijkstra_negative",
        "a_star",
        "bellman_ford",
    ]

    # Test cases:
    # Case 1: Same chain query (1 -> 2)
    for algo in algorithms:
        res = getattr(g, algo)(1, 2)
        assert (
            abs(res["length"] - 3.0) < 1e-6
        ), f"{algo} same-chain length mismatch"
        assert res["path"] == [1, 2], f"{algo} same-chain path mismatch"

    # Case 2: Unreduced origin to Reduced destination across junction (0 -> 4)
    # Path: 0 -> 1 -> 2 -> 3 -> 4 (length: 2 + 3 + 4 + 1.5 = 10.5)
    for algo in algorithms:
        res = getattr(g, algo)(0, 4)
        assert (
            abs(res["length"] - 10.5) < 1e-6
        ), f"{algo} 0->4 length mismatch: {res}"
        assert res["path"] == [
            0,
            1,
            2,
            3,
            4,
        ], f"{algo} 0->4 path mismatch: {res}"

    # Case 3: Reduced origin in Chain A to Reduced destination in Chain B (1 -> 5)
    # Path: 1 -> 2 -> 3 -> 4 -> 5 (length: 3 + 4 + 1.5 + 2.5 = 11.0)
    for algo in algorithms:
        res = getattr(g, algo)(1, 5)
        assert (
            abs(res["length"] - 11.0) < 1e-6
        ), f"{algo} 1->5 length mismatch: {res}"
        assert res["path"] == [
            1,
            2,
            3,
            4,
            5,
        ], f"{algo} 1->5 path mismatch: {res}"

    # Case 4: Reverse query from Chain B to Chain A (5 -> 1)
    # Path: 5 -> 4 -> 3 -> 2 -> 1 (length: 2.5 + 1.5 + 4 + 3 = 11.0)
    for algo in algorithms:
        res = getattr(g, algo)(5, 1)
        assert (
            abs(res["length"] - 11.0) < 1e-6
        ), f"{algo} 5->1 length mismatch: {res}"
        assert res["path"] == [
            5,
            4,
            3,
            2,
            1,
        ], f"{algo} 5->1 path mismatch: {res}"

    # Case 5: Multi-origin query ({0, 100} -> 5)
    for algo in ["dijkstra", "bidirectional_dijkstra"]:
        res = getattr(g, algo)({0, 100}, 5)
        assert (
            abs(res["length"] - 13.0) < 1e-6
        ), f"{algo} multi-origin length mismatch"
        assert res["path"] == [
            0,
            1,
            2,
            3,
            4,
            5,
        ], f"{algo} multi-origin path mismatch"


@pytest.fixture
def marnet_rows(marnet):
    return marnet.graph


# graph_with_one_way_edges has a one-way ring through its 300 nodes, so every
# node reaches every other node. Each node also has 3 one-way edges to random
# nodes. The in-neighbors of a node are the nodes with an edge to it, and its
# out-neighbors are the nodes that it has an edge to. In this graph, the
# in-neighbors and the out-neighbors of a node differ. In marnet, the built-in
# maritime network, every edge goes both ways, so they are the same nodes.
@pytest.fixture
def graph_with_one_way_edges():
    rng = random.Random(41)
    node_count = 300
    rows = [{(node_id + 1) % node_count: 1.0} for node_id in range(node_count)]
    for node_id, row in enumerate(rows):
        for neighbor_id in rng.sample(range(node_count), 3):
            if neighbor_id != node_id:
                row[neighbor_id] = float(rng.randint(1, 20))
    return rows


# The default limit of a chain is 256 nodes. A limit of 4 nodes refuses the
# marks of many more nodes. With two levels, the two builds also mark the same
# nodes at the second level.
@needs_the_cpp_extension
@pytest.mark.parametrize(
    "rows_name", ["marnet_rows", "graph_with_one_way_edges"]
)
@pytest.mark.parametrize("level_count", [1, 2])
@pytest.mark.parametrize("max_node_count_of_chain", [256, 4])
@pytest.mark.parametrize("reduction_rule", list(REDUCTION_RULES))
def test_dual_sided_reduction_parity_marnet(
    request, rows_name, reduction_rule, max_node_count_of_chain, level_count
):
    rows = request.getfixturevalue(rows_name)
    py_g = PyGraph(rows)
    cpp_g = CppGraph(rows)

    py_g.create_reduction(
        reduction_rule=reduction_rule,
        level_count=level_count,
        max_node_count_of_chain=max_node_count_of_chain,
    )
    cpp_g.create_reduction(
        reduction_rule=reduction_rule,
        level_count=level_count,
        max_node_count_of_chain=max_node_count_of_chain,
    )

    # Compare properties
    assert py_g._get_second_level_marks() == cpp_g._get_second_level_marks()
    assert py_g.is_reduced == cpp_g.is_reduced
    assert py_g.reduced_node_chain_ids == cpp_g.reduced_node_chain_ids
    # On a level that searches its routes, the C++ build finds the row of a
    # reduced node by a search inside its chain. This search adds the weights in
    # another order than the stored routes of the pure-Python build, so a weight
    # can differ in its last digits.
    assert py_g.reduced_graph == [
        pytest.approx(row) for row in cpp_g.reduced_graph
    ]
    assert py_g.reduced_inverse_graph == [
        pytest.approx(row) for row in cpp_g.reduced_inverse_graph
    ]

    # Compare query outputs for 6 pairs
    pairs = [
        (0, 5),
        (100, 7999),
        (4022, 8342),
        (10, 20),
        (50, 60),
        (500, 1500),
    ]
    # The node ids are taken modulo the node count, so that they exist in
    # each graph.
    for org, dest in pairs:
        org, dest = org % len(rows), dest % len(rows)
        for algo in [
            "dijkstra",
            "bidirectional_dijkstra",
            "a_star",
            "dijkstra_buckets",
        ]:
            py_res = getattr(py_g, algo)(org, dest)
            cpp_res = getattr(cpp_g, algo)(org, dest)
            assert abs(py_res["length"] - cpp_res["length"]) < 1e-5
            assert py_res["path"] == cpp_res["path"]


def test_dual_sided_reduction_thread_safety(marnet):
    import concurrent.futures

    py_g = PyGraph(marnet.graph)
    py_g.create_reduction()

    pairs = [
        (0, 5),
        (100, 7999),
        (4022, 8342),
        (10, 20),
        (50, 60),
    ]

    def run_query(pair):
        org, dest = pair
        return py_g.dijkstra(org, dest)

    # Each query gives in a thread what it gives alone
    expected = [run_query(pair) for pair in pairs] * 10
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(run_query, pair) for pair in pairs * 10]
        results = [f.result() for f in futures]
        assert results == expected

    if CppGraph is not None:
        cpp_g = CppGraph(marnet.graph)
        cpp_g.create_reduction()

        def run_cpp_query(pair):
            org, dest = pair
            return cpp_g.dijkstra(org, dest)

        expected = [run_cpp_query(pair) for pair in pairs] * 10
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = [
                executor.submit(run_cpp_query, pair) for pair in pairs * 10
            ]
            results = [f.result() for f in futures]
            assert results == expected
