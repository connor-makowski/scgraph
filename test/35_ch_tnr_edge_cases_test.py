import json

import pytest
from scgraph import PathNotFoundError

from scgraph.graph import Graph as PythonGraph

from helpers import CppGraph, CppTNRGraph, needs_the_cpp_extension

# Adversarial contraction graph:
# 1 -> 2 -> 3 (weight 1.5 + 1.5 = 3.0)
# 1 -> 0 -> 4 -> 3 (weight 1.0 + 1.0 + 1.0 = 3.0)
# Node 4 has high degree, so it is contracted after 1 and 3.
# Node 0 and 1 also have higher degrees so they are contracted after 2.
# When 2 is contracted, 0, 1, 4 are all uncontracted.
# - High settled_limit finds witness path 1 -> 0 -> 4 -> 3 and skips shortcut (1, 3).
# - Low settled_limit aborts and adds shortcut (1, 3) via 2.
_ADVERSARIAL_GRAPH = [
    {4: 1.0, 12: 1.0, 13: 1.0},  # 0
    {2: 1.5, 0: 1.0, 11: 1.0},  # 1
    {3: 1.5},  # 2
    {},  # 3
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

    assert abs(res_high["length"] - 3.0) < 1e-9
    assert abs(res_low["length"] - 3.0) < 1e-9
    assert abs(res_dijkstra["length"] - 3.0) < 1e-9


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
    assert res_ch["length"] == 0.0
    assert res_ch["path"] == [0]

    # 2. Connected query (0 -> 1)
    res_ch = g.contraction_hierarchy(0, 1)
    assert res_ch["length"] == 1.0
    assert res_ch["path"] == [0, 1]

    # 3. Unreachable query (0 -> 2)
    with pytest.raises(PathNotFoundError):
        g.contraction_hierarchy(0, 2)

    # TNR behavior
    tnr = tnr_class(graph=data, num_transit_nodes=2)

    # Connected
    res_tnr = tnr.get_shortest_path(0, 1)
    assert res_tnr["length"] == 1.0
    assert res_tnr["path"] == [0, 1]

    # Unreachable
    with pytest.raises(PathNotFoundError):
        tnr.get_shortest_path(0, 2)


# No path joins node 0 to node 2. A search for the length alone raises the
# error of a search for the path.
def test_tnr_length_only_raises_when_no_path_exists(tnr_class):
    tnr = tnr_class([{1: 1}, {}, {}], num_transit_nodes=1)

    with pytest.raises(PathNotFoundError):
        tnr.search(0, 2, length_only=True)


# --- Very Small Graphs Test ---
def test_very_small_graph(graph_class, tnr_class):
    # Single node graph
    g1 = graph_class([{}])
    res_ch1 = g1.contraction_hierarchy(0, 0)
    assert res_ch1["length"] == 0.0
    assert res_ch1["path"] == [0]

    # Single node TNR
    tnr1 = tnr_class(graph=[{}], num_transit_nodes=1)
    res_tnr1 = tnr1.get_shortest_path(0, 0)
    assert res_tnr1["length"] == 0.0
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
    assert res_large["length"] == 3.0
    assert res_large["path"] == [0, 1, 2, 3]

    # Case B: Request 0 transit nodes
    tnr_zero = tnr_class(graph=data, num_transit_nodes=0)
    res_zero = tnr_zero.get_shortest_path(0, 3)
    assert res_zero["length"] == 3.0
    assert res_zero["path"] == [0, 1, 2, 3]


# --- Dynamic Node Addition Test ---
def test_dynamic_node_addition(graph_class, tnr_class):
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

    assert abs(res_ch_to["length"] - res_dijkstra["length"]) < 1e-9
    assert abs(res_ch_from["length"] - res_dijkstra["length"]) < 1e-9
    assert res_ch_to["path"] == res_dijkstra["path"]

    # TNR Dynamic node addition test
    data_tnr = [d.copy() for d in data]
    tnr = tnr_class(graph=data_tnr, num_transit_nodes=2)
    # Add dynamic node to TNR
    new_tnr_node_id = tnr.add_node({0: 2.0, 5: 3.0}, symmetric=True)
    assert new_tnr_node_id == 6

    res_tnr_to = tnr.get_shortest_path(6, 3)
    res_tnr_from = tnr.get_shortest_path(3, 6)

    assert abs(res_tnr_to["length"] - res_dijkstra["length"]) < 1e-9
    assert abs(res_tnr_from["length"] - res_dijkstra["length"]) < 1e-9
    assert res_tnr_to["path"] == res_dijkstra["path"]


# --- Query-Time Dynamic Node Addition on C++ hierarchy classes directly ---
@needs_the_cpp_extension
def test_cpp_hierarchy_query_time_add_node():
    data = [
        {1: 5.0, 2: 1.0},
        {0: 5.0, 2: 2.0, 3: 1.0},
        {0: 1.0, 1: 2.0, 3: 4.0, 4: 8.0},
        {1: 1.0, 2: 4.0, 4: 3.0, 5: 6.0},
        {2: 8.0, 3: 3.0},
        {3: 6.0},
    ]

    # Create C++ Graph and warm up CH
    g = CppGraph(data)
    ch = g.create_contraction_hierarchy()

    # Add dynamic node to CH object directly at query-time (bypassing rebuilding contraction rank)
    new_node_id = ch.add_node({0: 2.0, 5: 3.0}, True)
    assert new_node_id == 6

    # Test CH directly
    res_ch = ch.search(6, 3)
    # Re-calculate correct dijkstra distance including new node
    # Since CppGraph does not rebuild its internal graph structure automatically,
    # we can rebuild to verify with dijkstra, or use known ground truth:
    # 6 -> 0 (2.0) -> 2 (1.0) -> 1 (2.0) -> 3 (1.0) = 6.0
    assert abs(res_ch["length"] - 6.0) < 1e-9
    assert res_ch["path"] == [6, 0, 2, 1, 3]

    # Create C++ TNRGraph
    tnr = CppTNRGraph(graph=data, num_transit_nodes=2)
    # Add dynamic node to C++ TNR object directly
    new_tnr_node_id = tnr.add_node({0: 2.0, 5: 3.0}, True)
    assert new_tnr_node_id == 6

    # Query TNR directly
    res_tnr = tnr.get_shortest_path(6, 3)
    assert abs(res_tnr["length"] - 6.0) < 1e-9
    assert res_tnr["path"] == [6, 0, 2, 1, 3]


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
                expected = reference.dijkstra(origin, destination)["length"]
            except PathNotFoundError:
                continue  # not connected
            result = g.contraction_hierarchy(origin, destination)
            assert result["length"] == expected, (origin, destination)


def test_contraction_order(graph_class):
    # CH lengths must match Dijkstra whatever the contraction order
    # A custom heuristic: priority = node id
    g = graph_class([dict(d) for d in _CUSTOM_HEURISTIC_GRAPH])
    g.create_contraction_hierarchy(heuristic_fn=lambda ch, n: n)
    _assert_ch_matches_dijkstra(graph_class, _CUSTOM_HEURISTIC_GRAPH, g)
    # reduce() orders the contraction with its own heuristic wrapper
    for data in (_CUSTOM_HEURISTIC_GRAPH, _REDUCED_GRAPH):
        g = graph_class([dict(d) for d in data])
        g.reduce()
        _assert_ch_matches_dijkstra(graph_class, data, g)


# A custom heuristic of the pure-Python class may call `default_heuristic` on
# another node. The C++ class does not give `default_heuristic` to a custom
# heuristic. Here the heuristic calls it on the next node id. The graph is the
# path 5 - 0 - 3 - 4, and the nodes 1 and 2 have no edge.
def test_contraction_order_with_a_heuristic_that_calls_default_heuristic():
    data = [{3: 3, 5: 5}, {}, {}, {4: 3, 0: 3}, {3: 3}, {0: 5}]

    def heuristic(ch, node_id):
        ch.default_heuristic((node_id + 1) % len(data))
        return node_id

    g = PythonGraph([dict(d) for d in data])
    g.create_contraction_hierarchy(heuristic_fn=heuristic)
    _assert_ch_matches_dijkstra(PythonGraph, data, g)


# Node 3 is added next to node 0, and node 4 next to node 3. The path from node 2
# to node 4 goes through the two added nodes.
def test_tnr_path_to_a_node_added_next_to_an_added_node(tnr_class):
    tnr = tnr_class([{1: 1}, {0: 1, 2: 1}, {1: 1}], num_transit_nodes=1)
    tnr.add_node({0: 1}, symmetric=True)
    tnr.add_node({3: 1}, symmetric=True)
    assert tnr.search(2, 4) == {"path": [2, 1, 0, 3, 4], "length": 4}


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
