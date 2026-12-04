import pytest

from scgraph import NegativeCycleError
from scgraph.graph import Graph as PyGraph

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
    g.reduce()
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


@needs_the_cpp_extension
@pytest.mark.parametrize(
    "reduction_rule, max_chain_size",
    [
        ("star_triangle", None),
        ("star_mesh", None),
        ("star_mesh", 10),
        ("pass_through", None),
        ("pass_through", 10),
    ],
)
def test_dual_sided_reduction_parity_marnet(
    marnet, reduction_rule, max_chain_size
):
    py_g = PyGraph(marnet.graph)
    cpp_g = CppGraph(marnet.graph)

    py_g.reduce(reduction_rule=reduction_rule, max_chain_size=max_chain_size)
    cpp_g.reduce(reduction_rule=reduction_rule, max_chain_size=max_chain_size)

    # Compare properties
    assert py_g.is_reduced == cpp_g.is_reduced
    assert py_g.reduced_node_chain_ids == cpp_g.reduced_node_chain_ids
    assert py_g.reduced_graph == cpp_g.reduced_graph
    assert py_g.reduced_inverse_graph == cpp_g.reduced_inverse_graph

    # Compare query outputs for 20 pairs
    pairs = [
        (0, 5),
        (100, 7999),
        (4022, 8342),
        (10, 20),
        (50, 60),
        (500, 1500),
    ]
    for org, dest in pairs:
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
    py_g.reduce()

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
        cpp_g.reduce()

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


def _build_same_chain_bypass_graph(graph_class, *, one_way_chain: bool = False):
    # Kept clique of 5 hubs {0, 3, 4, 5, 6} so hubs stay unreduced under
    # star_mesh, plus reduced chain 0 - 1 - 2 - 3.
    hubs = [0, 3, 4, 5, 6]
    adj = [{} for _ in range(7)]
    for u in hubs:
        for v in hubs:
            if u != v:
                adj[u][v] = 1.0
    if one_way_chain:
        adj[0][1] = 1.0
        adj[1][2] = 1.0
        adj[2][3] = 1.0
    else:
        adj[0][1] = 1.0
        adj[1][0] = 1.0
        adj[1][2] = 100.0
        adj[2][1] = 100.0
        adj[2][3] = 1.0
        adj[3][2] = 1.0
    return graph_class(adj)


@pytest.mark.parametrize(
    "algo",
    [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "a_star",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
        "alt",
        "bidirectional_alt",
    ],
)
def test_same_chain_core_bypass_beats_local_chain(graph_class, algo):
    g = _build_same_chain_bypass_graph(graph_class)
    g.reduce(reduction_rule="star_mesh")
    assert g.is_same_chain(1, 2)
    res = getattr(g, algo)(1, 2)
    assert res["length"] == pytest.approx(3.0)
    assert res["path"] == [1, 0, 3, 2]


@pytest.mark.parametrize(
    "algo",
    [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "a_star",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
        "alt",
        "bidirectional_alt",
    ],
)
def test_same_chain_one_way_requires_core_detour(graph_class, algo):
    g = _build_same_chain_bypass_graph(graph_class, one_way_chain=True)
    g.reduce(reduction_rule="star_mesh")
    assert g.is_same_chain(2, 1)
    res = getattr(g, algo)(2, 1)
    assert res["length"] == pytest.approx(3.0)
    assert res["path"] == [2, 3, 0, 1]


@pytest.mark.parametrize(
    "algo",
    [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "a_star",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
        "alt",
        "bidirectional_alt",
    ],
)
def test_same_chain_local_wins_over_core(graph_class, algo):
    g = graph_class(
        [
            {1: 1.0, 3: 5.0},
            {0: 1.0, 2: 2.0},
            {1: 2.0, 3: 3.0},
            {2: 3.0, 0: 5.0},
        ]
    )
    g.reduce(reduction_rule="star_mesh")
    assert g.is_reduced == [True, True, True, False]
    assert g.is_same_chain(0, 2)
    res = getattr(g, algo)(0, 2)
    assert res["length"] == pytest.approx(3.0)
    assert res["path"] == [0, 1, 2]


@pytest.mark.parametrize(
    "algo",
    [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "a_star",
        "contraction_hierarchy",
        "tnr",
        "alt",
        "bidirectional_alt",
    ],
)
def test_multi_seed_mixed_shared_chain_and_core(graph_class, algo):
    g = _build_complex_chain_graph(graph_class)
    g.reduce()
    # Origins span Chain A (node 1), Chain B (node 5), and a kept hub (node 0).
    # Destinations span Chain A (node 2) and Chain B (node 4).
    # Local shared-chain route 1 -> 2 costs 0.5 + 3.0 + 0.25 = 3.75 (wins over
    # Chain B local 5 -> 4 = 10.0 + 2.5 + 0.2 = 12.7 and core routes).
    res_local = getattr(g, algo)({1: 0.5, 5: 10.0, 0: 20.0}, {2: 0.25, 4: 0.2})
    assert res_local["length"] == pytest.approx(3.75)
    assert res_local["path"] == [1, 2]

    # When the kept hub origin (node 0, offset 0.0) beats the weighted
    # same-chain origin (node 1, offset 50.0), the core route 0 -> 1 -> 2
    # (length 2.0 + 3.0 = 5.0) must win cleanly.
    res_core = getattr(g, algo)({1: 50.0, 0: 0.0}, {2: 0.0, 4: 50.0})
    assert res_core["length"] == pytest.approx(5.0)
    assert res_core["path"] == [0, 1, 2]


@pytest.mark.parametrize("algo", ["dijkstra_negative", "bellman_ford"])
def test_same_chain_negative_core_bypass_not_skipped(graph_class, algo):
    # Kept 5-hub clique {0, 3, 4, 5, 6} (all stay kept under star_triangle
    # since degree >= 4) with a negative one-way core link 0 -> 3 (-2.0) and no
    # negative cycles. On reduced chain 0 - 1 - 2 - 3:
    #   local 1 -> 2 = 5.0 <= naive core_lb (3.0 + 3.0 = 6.0)
    #   core route 1 -> 0 -> 3 -> 2 = 3.0 - 2.0 + 3.0 = 4.0 (must win!).
    hubs = [0, 3, 4, 5, 6]
    adj = [{} for _ in range(7)]
    for u in hubs:
        for v in hubs:
            if u != v:
                adj[u][v] = 10.0
    adj[0][3] = -2.0
    adj[0][1] = 3.0
    adj[1][0] = 3.0
    adj[1][2] = 5.0
    adj[2][1] = 5.0
    adj[2][3] = 3.0
    adj[3][2] = 3.0

    g = graph_class(adj)
    g.reduce(reduction_rule="star_triangle")
    assert not g.is_reduced[0] and not g.is_reduced[3]
    assert g.is_same_chain(1, 2)
    res = getattr(g, algo)(1, 2)
    assert res["length"] == pytest.approx(4.0)
    assert res["path"] == [1, 0, 3, 2]


@pytest.mark.parametrize("algo", ["dijkstra_negative", "bellman_ford"])
def test_same_chain_negative_local_edge_wins(graph_class, algo):
    # One-way negative edge 1 -> 2 (-2.0) inside reduced chain, no negative
    # cycles anywhere; local in-chain search must find [1, 2] (-2.0).
    hubs = [0, 3, 4, 5, 6]
    adj = [{} for _ in range(7)]
    for u in hubs:
        for v in hubs:
            if u != v:
                adj[u][v] = 10.0
    adj[0][1] = 1.0
    adj[1][0] = 1.0
    adj[1][2] = -2.0
    adj[2][1] = 10.0
    adj[2][3] = 1.0
    adj[3][2] = 1.0

    g = graph_class(adj)
    g.reduce(reduction_rule="star_triangle")
    assert not g.is_reduced[0] and not g.is_reduced[3]
    assert g.is_same_chain(1, 2)
    res = getattr(g, algo)(1, 2)
    assert res["length"] == pytest.approx(-2.0)
    assert res["path"] == [1, 2]


@pytest.mark.parametrize("algo", ["dijkstra_negative", "bellman_ford"])
def test_same_chain_negative_cycle_on_core_raises(graph_class, algo):
    # Kept clique with a negative cycle 3 -> 4 -> 3 (-5.0 + 1.0 = -4.0)
    # strictly on kept core nodes, reachable from same-chain query 1 -> 2,
    # must raise NegativeCycleError.
    hubs = [0, 3, 4, 5, 6]
    adj = [{} for _ in range(7)]
    for u in hubs:
        for v in hubs:
            if u != v:
                adj[u][v] = 10.0
    adj[3][4] = -5.0
    adj[4][3] = 1.0
    adj[0][1] = 1.0
    adj[1][0] = 1.0
    adj[1][2] = 1.0
    adj[2][1] = 1.0
    adj[2][3] = 1.0
    adj[3][2] = 1.0

    g = graph_class(adj)
    g.reduce(reduction_rule="star_triangle")
    assert not g.is_reduced[3] and not g.is_reduced[4]
    assert g.is_same_chain(1, 2)
    with pytest.raises(NegativeCycleError):
        getattr(g, algo)(1, 2)
