import json

import pytest
from scgraph import PathNotFoundError

from helpers import CppGraph, CppTNRGraph, needs_the_cpp_extension

# Adversarial contraction graph:
# 1 -> 2 -> 3 (weight 1.5 + 1.5 = 3.0)
# 1 -> 0 -> 4 -> 3 (weight 1.0 + 1.0 + 1.0 = 3.0)
# Nodes 0, 1, 3, and 4 have attached leaf chains so they reach higher levels and
# degrees than node 2, ensuring node 2 is contracted while 0, 1, 3, 4 are active.
# - High settled_limit finds witness path 1 -> 0 -> 4 -> 3 and skips shortcut (1, 3).
# - Low settled_limit aborts and adds shortcut (1, 3) via 2.
_ADVERSARIAL_GRAPH = [
    {4: 1.0, 12: 1.0, 13: 1.0},  # 0
    {2: 1.5, 0: 1.0, 11: 1.0},  # 1
    {3: 1.5},  # 2
    {16: 1.0},  # 3
    {3: 1.0, 5: 1.0, 6: 1.0, 7: 1.0, 8: 1.0, 9: 1.0, 10: 1.0},  # 4
    {},  # 5
    {},  # 6
    {},  # 7
    {},  # 8
    {},  # 9
    {},  # 10
    {},  # 11
    {},  # 12
    {},  # 13
    {15: 1.0},  # 14 -> 15 -> 1 raises level[1] to 2
    {1: 1.0},  # 15
    {17: 1.0},  # 16 -> 17 raises level[3] to 2
    {},  # 17
]


def test_settled_limit(graph_class):
    # 1. High settled limit: should find the witness path and skip adding the shortcut
    g_high = graph_class(_ADVERSARIAL_GRAPH)
    ch_high = g_high.create_contraction_hierarchy(settled_limit=10)
    shortcuts_high = ch_high.shortcuts

    # 2. Low settled limit: should abort and add the shortcut
    g_low = graph_class(_ADVERSARIAL_GRAPH)
    ch_low = g_low.create_contraction_hierarchy(settled_limit=2)
    shortcuts_low = ch_low.shortcuts

    # Verify that shortcuts_low has more shortcuts than shortcuts_high
    assert len(shortcuts_low) > len(shortcuts_high), (
        f"Low settled limit should add more shortcuts ({len(shortcuts_low)}) "
        f"than high settled limit ({len(shortcuts_high)})"
    )

    # Verify that query correctness is preserved in both cases
    res_high = g_high.contraction_hierarchy(1, 3)
    res_low = g_low.contraction_hierarchy(1, 3)
    res_dijkstra = g_high.dijkstra(1, 3)

    assert abs(res_high["weight"] - 3.0) < 1e-9
    assert abs(res_low["weight"] - 3.0) < 1e-9
    assert abs(res_dijkstra["weight"] - 3.0) < 1e-9


# --- Disconnected Graphs / Unreachable Target Test ---
def test_disconnected_graph(graph_class, tnr_class):
    # Two disconnected components: (0, 1) and (2, 3)
    data = [
        {1: 1.0},  # 0
        {0: 1.0},  # 1
        {3: 2.0},  # 2
        {2: 2.0},  # 3
    ]
    g = graph_class(data)

    # 1. Same-node queries (0 -> 0)
    res_ch = g.contraction_hierarchy(0, 0)
    assert res_ch["weight"] == 0.0
    assert res_ch["path"] == [0]

    # 2. Connected query (0 -> 1)
    res_ch = g.contraction_hierarchy(0, 1)
    assert res_ch["weight"] == 1.0
    assert res_ch["path"] == [0, 1]

    # 3. Unreachable query (0 -> 2)
    with pytest.raises(PathNotFoundError):
        g.contraction_hierarchy(0, 2)

    # TNR behavior
    tnr = tnr_class(graph=data, num_transit_nodes=2)

    # Connected
    res_tnr = tnr.get_shortest_path(0, 1)
    assert res_tnr["weight"] == 1.0
    assert res_tnr["path"] == [0, 1]

    # Unreachable
    with pytest.raises(PathNotFoundError):
        tnr.get_shortest_path(0, 2)


# No path joins node 0 to node 2. A search for the weight alone raises the
# error of a search for the path.
def test_tnr_weight_only_raises_when_no_path_exists(tnr_class):
    tnr = tnr_class([{1: 1}, {}, {}], num_transit_nodes=1)

    with pytest.raises(PathNotFoundError):
        tnr.search(0, 2, weight_only=True)


# --- Very Small Graphs Test ---
def test_very_small_graph(graph_class, tnr_class):
    # Single node graph
    g1 = graph_class([{}])
    res_ch1 = g1.contraction_hierarchy(0, 0)
    assert res_ch1["weight"] == 0.0
    assert res_ch1["path"] == [0]

    # Single node TNR
    tnr1 = tnr_class(graph=[{}], num_transit_nodes=1)
    res_tnr1 = tnr1.get_shortest_path(0, 0)
    assert res_tnr1["weight"] == 0.0
    assert res_tnr1["path"] == [0]

    # Two nodes, disconnected
    g2 = graph_class([{}, {}])
    with pytest.raises(PathNotFoundError):
        g2.contraction_hierarchy(0, 1)

    tnr2 = tnr_class(graph=[{}, {}], num_transit_nodes=1)
    with pytest.raises(PathNotFoundError):
        tnr2.get_shortest_path(0, 1)


# --- Transit Nodes Selection Edge Cases in TNR ---
def test_tnr_transit_count_edge_cases(tnr_class):
    # Graph of 4 nodes
    data = [
        {1: 1.0},
        {2: 1.0},
        {3: 1.0},
        {},
    ]

    # Case A: Request more transit nodes than exists in graph
    tnr_large = tnr_class(graph=data, num_transit_nodes=10)
    res_large = tnr_large.get_shortest_path(0, 3)
    assert res_large["weight"] == 3.0
    assert res_large["path"] == [0, 1, 2, 3]

    # Case B: Request 0 transit nodes
    tnr_zero = tnr_class(graph=data, num_transit_nodes=0)
    res_zero = tnr_zero.get_shortest_path(0, 3)
    assert res_zero["weight"] == 3.0
    assert res_zero["path"] == [0, 1, 2, 3]


# --- Dynamic Node Addition Test ---
def test_dynamic_node_addition(graph_class):
    # Standard graph
    data = [
        {1: 5.0, 2: 1.0},
        {0: 5.0, 2: 2.0, 3: 1.0},
        {0: 1.0, 1: 2.0, 3: 4.0, 4: 8.0},
        {1: 1.0, 2: 4.0, 4: 3.0, 5: 6.0},
        {2: 8.0, 3: 3.0},
        {3: 6.0},
    ]
    # Use separate copies to prevent in-place modifications from interfering
    data_ch = [d.copy() for d in data]
    g = graph_class(data_ch)
    g.create_contraction_hierarchy()

    # Dynamic add new node 6, connected to node 0 with weight 2.0 and node 5 with weight 3.0
    new_node_id = g.add_node({0: 2.0, 5: 3.0}, symmetric=True)
    assert new_node_id == 6

    # Query using CH from the dynamic node to other nodes
    res_ch_to = g.contraction_hierarchy(6, 3)
    res_ch_from = g.contraction_hierarchy(3, 6)

    # Dijkstra baseline for verification (should include the new node)
    res_dijkstra = g.dijkstra(6, 3)

    assert abs(res_ch_to["weight"] - res_dijkstra["weight"]) < 1e-9
    assert abs(res_ch_from["weight"] - res_dijkstra["weight"]) < 1e-9
    assert res_ch_to["path"] == res_dijkstra["path"]

    # TNR dynamic node addition via Graph (rebuilds hierarchy lazily)
    data_tnr = [d.copy() for d in data]
    g_tnr = graph_class(data_tnr)
    g_tnr.create_tnr_hierarchy(num_transit_nodes=2)
    new_tnr_node_id = g_tnr.add_node({0: 2.0, 5: 3.0}, symmetric=True)
    assert new_tnr_node_id == 6

    res_tnr_to = g_tnr.tnr(6, 3)
    res_tnr_from = g_tnr.tnr(3, 6)

    assert abs(res_tnr_to["weight"] - res_dijkstra["weight"]) < 1e-9
    assert abs(res_tnr_from["weight"] - res_dijkstra["weight"]) < 1e-9
    assert res_tnr_to["path"] == res_dijkstra["path"]


# --- CHGraph and TNRGraph are read-only ---
_READ_ONLY_GRAPH = [
    {1: 5.0, 2: 1.0},
    {0: 5.0, 2: 2.0, 3: 1.0},
    {0: 1.0, 1: 2.0, 3: 4.0, 4: 8.0},
    {1: 1.0, 2: 4.0, 4: 3.0, 5: 6.0},
    {2: 8.0, 3: 3.0},
    {3: 6.0},
]
_FORBIDDEN_HIERARCHY_METHODS = (
    "add_node",
    "add_edge",
    "remove_node",
    "remove_edge",
    "get_cache",
    "reset_cache",
    "validate",
)


def test_ch_has_no_edit_or_graph_utils_methods(ch_class):
    ch = ch_class(graph=[dict(row) for row in _READ_ONLY_GRAPH])

    for method in _FORBIDDEN_HIERARCHY_METHODS:
        assert not hasattr(ch, method)


def test_tnr_has_no_edit_or_graph_utils_methods(tnr_class):
    tnr = tnr_class(
        graph=[dict(row) for row in _READ_ONLY_GRAPH], num_transit_nodes=2
    )

    for method in _FORBIDDEN_HIERARCHY_METHODS:
        assert not hasattr(tnr, method)


# --- Contraction order: custom heuristics and reduced graphs ---
# Directed graphs on which some contraction orders need shortcuts that a stale
# cached shortcut list misses
_CUSTOM_HEURISTIC_GRAPH = [
    {1: 2.0, 2: 1.0},
    {0: 1.0, 4: 1.0},
    {},
    {0: 1.0, 4: 1.0},
    {},
    {3: 3.0, 1: 3.0},
]
_REDUCED_GRAPH = [
    {3: 5.0},
    {3: 5.0, 2: 3.0},
    {5: 2.0, 4: 3.0},
    {4: 1.0, 0: 5.0},
    {3: 1.0, 2: 3.0},
    {4: 4.0, 2: 2.0},
    {0: 3.0, 5: 5.0},
]


def _assert_ch_matches_dijkstra(graph_class, data, g):
    reference = graph_class([dict(d) for d in data])
    for origin in range(len(data)):
        for destination in range(len(data)):
            if origin == destination:
                continue
            try:
                expected = reference.dijkstra(origin, destination)["weight"]
            except PathNotFoundError:
                continue  # not connected
            result = g.contraction_hierarchy(origin, destination)
            assert result["weight"] == expected, (origin, destination)


def test_contraction_order(graph_class):
    # CH lengths must match Dijkstra whatever the contraction order
    # A custom heuristic: priority = node id
    g = graph_class([dict(d) for d in _CUSTOM_HEURISTIC_GRAPH])
    g.create_contraction_hierarchy(heuristic_fn=lambda ch, n: n)
    _assert_ch_matches_dijkstra(graph_class, _CUSTOM_HEURISTIC_GRAPH, g)
    # create_reduction() orders the contraction with its own heuristic wrapper
    for data in (_CUSTOM_HEURISTIC_GRAPH, _REDUCED_GRAPH):
        g = graph_class([dict(d) for d in data])
        g.create_reduction()
        _assert_ch_matches_dijkstra(graph_class, data, g)


# A custom heuristic may call `default_heuristic` on another node. Here the
# heuristic calls it on the next node id. The graph is the path 5 - 0 - 3 - 4,
# and the nodes 1 and 2 have no edge.
def test_contraction_order_with_a_heuristic_that_calls_default_heuristic(
    graph_class,
):
    data = [{3: 3, 5: 5}, {}, {}, {4: 3, 0: 3}, {3: 3}, {0: 5}]

    def heuristic(ch, node_id):
        ch.default_heuristic((node_id + 1) % len(data))
        return node_id

    g = graph_class([dict(d) for d in data])
    g.create_contraction_hierarchy(heuristic_fn=heuristic)
    _assert_ch_matches_dijkstra(graph_class, data, g)


# The rule `pass_through` keeps the nodes 1, 2 and 6 of this graph. The
# hierarchy holds them only, as its nodes 0, 1 and 2. A custom heuristic gets
# these ids, not the node ids of the graph.
def test_a_heuristic_on_a_reduced_graph_gets_the_node_ids_of_the_hierarchy(
    graph_class,
):
    node_ids_given = set()

    def heuristic(hierarchy, node_id):
        node_ids_given.add(node_id)
        return node_id

    g = graph_class([dict(d) for d in _REDUCED_GRAPH])
    g.create_reduction(reduction_rule="pass_through")
    g.create_contraction_hierarchy(heuristic_fn=heuristic)
    assert node_ids_given == {0, 1, 2}


# Node 3 is added next to node 0, and node 4 next to node 3. The path from node 2
# to node 4 goes through the two added nodes.
def test_tnr_path_to_a_node_added_next_to_an_added_node(graph_class):
    g = graph_class([{1: 1}, {0: 1, 2: 1}, {1: 1}])
    g.create_tnr_hierarchy(num_transit_nodes=1)
    g.add_node({0: 1}, symmetric=True)
    g.add_node({3: 1}, symmetric=True)
    assert g.tnr(2, 4) == {"path": [2, 1, 0, 3, 4], "weight": 4}


# A hierarchy of two nodes, as a load reads it: one upward edge from node 0 to node 1
_SAVED_HIERARCHY = {
    "nodes_count": 2,
    "ranks": [0, 1],
    "forward_graph": [{1: 1.0}, {}],
    "backward_graph": [{}, {}],
    "shortcuts": {},
    "original_graph": None,
}


@pytest.mark.parametrize(
    "changed_part, error",
    [
        pytest.param({"nodes_count": 10}, ValueError, id="sizes"),
        pytest.param(
            {"forward_graph": [{5: 1.0}, {}]},
            ValueError,
            id="destination out of bounds",
        ),
        pytest.param(
            {"forward_graph": [{1: float("nan")}, {}]},
            ValueError,
            id="NaN weight",
        ),
        pytest.param(
            {"forward_graph": [{1: -1.0}, {}]}, ValueError, id="negative weight"
        ),
        pytest.param({"forward_graph": {}}, TypeError, id="wrong type"),
        pytest.param(
            {"original_graph": [{}], "forward_graph": [{}, {}]},
            ValueError,
            id="short original_graph",
        ),
        pytest.param(
            {"original_graph": [{}, {}, {7: 1.0}]},
            ValueError,
            id="destination out of bounds in original_graph",
        ),
    ],
)
def test_a_hierarchy_loaded_with_inconsistent_parts_is_refused(
    ch_class, changed_part, error
):
    with pytest.raises(error):
        ch_class(**{**_SAVED_HIERARCHY, **changed_part})


@pytest.mark.parametrize(
    "graph",
    [
        pytest.param([{1: -1.0}, {}], id="negative weight"),
        pytest.param([{1: float("nan")}, {}], id="NaN weight"),
        pytest.param([{1: 1.0}, {7: 1.0}], id="destination not a node"),
    ],
)
def test_a_hierarchy_is_not_built_from_a_graph_that_it_cannot_search(
    ch_class, graph
):
    with pytest.raises(ValueError):
        ch_class(graph)


# The same hierarchy as a .tnrjson file, with node 1 as its transit node
_SAVED_TNR_HIERARCHY = {
    "type": "TNRGraph",
    "nodes_count": 2,
    "transit_nodes": [1],
    "distance_table": {"(1,1)": 0.0},
    "forward_access_nodes": [{"1": 1.0}, {"1": 0.0}],
    "backward_access_nodes": [{}, {"1": 0.0}],
    "ch_data": {
        "ranks": [0, 1],
        "forward_graph": [{"1": 1.0}, {}],
        "backward_graph": [{}, {}],
        "shortcuts": {},
        "original_graph": None,
        "nodes_count": 2,
    },
}


@pytest.mark.parametrize(
    "changed_part",
    [
        pytest.param({"forward_access_nodes": []}, id="short forward list"),
        pytest.param({"backward_access_nodes": [{}]}, id="short backward list"),
    ],
)
def test_a_tnr_hierarchy_loaded_with_short_access_lists_is_refused(
    tnr_class, tmp_path, changed_part
):
    path = tmp_path / "hierarchy.tnrjson"
    path.write_text(json.dumps({**_SAVED_TNR_HIERARCHY, **changed_part}))
    with pytest.raises(ValueError):
        tnr_class.load_from_tnrjson(str(path))


# A search from start distances that are all infinite finds no route
@pytest.mark.parametrize("algorithm", ["contraction_hierarchy", "tnr"])
def test_a_hierarchy_finds_no_route_from_infinite_start_distances(
    graph_class, algorithm
):
    g = graph_class([{1: 1.0}, {0: 1.0}])
    with pytest.raises(PathNotFoundError):
        getattr(g, algorithm)({0: float("inf")}, 1)


# Edge weights near 1e-12 give the shortest length, as weights near 1 do. The
# graph is the graph of test/23 with each weight times 1e-12. The shortest route
# from node 0 to node 5, [0, 2, 1, 3, 5], has the length 10e-12.
@pytest.mark.parametrize(
    "create_method, create_kwargs, search_method",
    [
        ("create_contraction_hierarchy", {}, "contraction_hierarchy"),
        ("create_tnr_hierarchy", {"num_transit_nodes": 2}, "tnr"),
    ],
    ids=["contraction_hierarchy", "tnr"],
)
def test_hierarchies_give_the_shortest_length_with_tiny_weights(
    graph_class, create_method, create_kwargs, search_method
):
    graph_of_test_23 = [
        {1: 5, 2: 1},
        {0: 5, 2: 2, 3: 1},
        {0: 1, 1: 2, 3: 4, 4: 8},
        {1: 1, 2: 4, 4: 3, 5: 6},
        {2: 8, 3: 3},
        {3: 6},
    ]
    g = graph_class(
        [{v: w * 1e-12 for v, w in row.items()} for row in graph_of_test_23]
    )
    getattr(g, create_method)(**create_kwargs)
    assert getattr(g, search_method)(0, 5)["weight"] == pytest.approx(
        10e-12, rel=1e-6
    )


@pytest.mark.parametrize("bad_transit_node", [-5, 99])
def test_a_tnr_hierarchy_loaded_with_out_of_range_transit_node_is_refused(
    tnr_class, tmp_path, bad_transit_node
):
    path = tmp_path / "hierarchy.tnrjson"
    path.write_text(
        json.dumps(
            {**_SAVED_TNR_HIERARCHY, "transit_nodes": [bad_transit_node]}
        )
    )
    with pytest.raises(ValueError, match="Transit node"):
        tnr_class.load_from_tnrjson(str(path))


def test_ch_default_heuristic_outside_build_raises_runtime_error(ch_class):
    ch = ch_class([{1: 1.0}, {0: 1.0}])
    with pytest.raises(RuntimeError, match="building"):
        ch.default_heuristic(0)


@pytest.mark.parametrize("bad_node_id", [-1, 99])
def test_ch_default_heuristic_rejects_out_of_range_node_id(
    ch_class, bad_node_id
):
    with pytest.raises(ValueError, match="Node"):
        ch_class(
            [{1: 1.0}, {0: 1.0}],
            heuristic_fn=lambda ch, _node_id: ch.default_heuristic(bad_node_id),
        )


def test_ch_heuristic_can_keep_and_read_its_argument_after_build(ch_class):
    graph_data = [
        {1: 1.0, 2: 4.0},
        {0: 1.0, 2: 1.0, 3: 5.0},
        {0: 4.0, 1: 1.0, 3: 1.0},
        {1: 5.0, 2: 1.0},
    ]
    kept = []

    def keep_then_rank(hierarchy, node_id):
        kept.append(hierarchy)
        return float(node_id)

    ch = ch_class(graph_data, heuristic_fn=keep_then_rank)
    assert kept[0] is ch
    assert kept[0].ranks == ch.ranks
    assert kept[0].search(0, 3)["weight"] == pytest.approx(3.0)


def test_tnr_heuristic_can_keep_and_read_its_argument_after_build(tnr_class):
    graph_data = [
        {1: 1.0, 2: 4.0},
        {0: 1.0, 2: 1.0, 3: 5.0},
        {0: 4.0, 1: 1.0, 3: 1.0},
        {1: 5.0, 2: 1.0},
    ]
    kept = []

    def keep_then_rank(hierarchy, node_id):
        kept.append(hierarchy)
        return float(node_id)

    tnr = tnr_class(
        graph_data, num_transit_nodes=2, heuristic_fn=keep_then_rank
    )
    assert kept[0] is tnr
    assert kept[0].ranks == tnr.ranks
    assert kept[0].search(0, 3)["weight"] == pytest.approx(3.0)


# A heuristic may keep the hierarchy that it gets, while the graph builds it.
# The heuristic can still read it after the graph removes its hierarchy. The
# shortest route from node 0 to node 3 is [0, 1, 2, 3], of length 1 + 1 + 1.
@pytest.mark.parametrize(
    "create_method, create_kwargs, remove_method",
    [
        ("create_contraction_hierarchy", {}, "remove_contraction_hierarchy"),
        (
            "create_tnr_hierarchy",
            {"num_transit_nodes": 2},
            "remove_tnr_hierarchy",
        ),
    ],
    ids=["contraction_hierarchy", "tnr"],
)
def test_a_heuristic_can_read_its_argument_after_the_graph_removes_it(
    graph_class, create_method, create_kwargs, remove_method
):
    kept = []

    def keep_then_rank(hierarchy, node_id):
        kept.append(hierarchy)
        return float(node_id)

    g = graph_class(
        [
            {1: 1.0, 2: 4.0},
            {0: 1.0, 2: 1.0, 3: 5.0},
            {0: 4.0, 1: 1.0, 3: 1.0},
            {1: 5.0, 2: 1.0},
        ]
    )
    getattr(g, create_method)(heuristic_fn=keep_then_rank, **create_kwargs)
    ranks_before_the_removal = kept[0].ranks
    getattr(g, remove_method)()
    assert kept[0].ranks == ranks_before_the_removal
    assert kept[0].search(0, 3)["weight"] == pytest.approx(3.0)


@needs_the_cpp_extension
@pytest.mark.parametrize(
    "read_hierarchy",
    [
        lambda ch: ch.forward_graph,
        lambda ch: ch.backward_graph,
        lambda ch: ch.shortcuts,
        lambda ch: ch.search(0, 1),
    ],
)
def test_cpp_ch_heuristic_reading_unbuilt_hierarchy_raises_runtime_error(
    read_hierarchy,
):
    g = CppGraph([{1: 1.0}, {0: 1.0}])
    with pytest.raises(RuntimeError, match="not built"):
        g.create_contraction_hierarchy(
            heuristic_fn=lambda ch, node_id: (read_hierarchy(ch), 0.0)[1]
        )


@needs_the_cpp_extension
@pytest.mark.parametrize(
    "attribute",
    ["forward_access_nodes", "backward_access_nodes", "distance_table"],
)
def test_cpp_tnr_heuristic_reading_unbuilt_access_nodes_raises_runtime_error(
    attribute,
):
    def read_then_rank(tnr, node_id):
        getattr(tnr, attribute)
        return 0.0

    with pytest.raises(RuntimeError, match="not built"):
        CppTNRGraph(
            [{1: 1.0}, {0: 1.0}],
            num_transit_nodes=1,
            heuristic_fn=read_then_rank,
        )
