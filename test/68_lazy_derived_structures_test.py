"""Tests of lazy derived structures: reductions, metrics, hierarchies,
`prepare()`, and `reset_cache()` on `Graph` and `GeoGraph`."""

import logging
import math
import shutil
import subprocess
import sys

import pytest

from scgraph import GeoGraph, Graph, NegativeCycleError, PathNotFoundError
from scgraph.graph import Graph as PythonGraph
from helpers import needs_the_cpp_extension, write_elevation_tile

# A 6-node undirected graph for hierarchy and lazy-preparation tests.
_SMALL_GRAPH = [
    {1: 5.0, 2: 1.0},
    {0: 5.0, 2: 2.0, 3: 1.0},
    {0: 1.0, 1: 2.0, 3: 4.0, 4: 8.0},
    {1: 1.0, 2: 4.0, 4: 3.0, 5: 6.0},
    {2: 8.0, 3: 3.0},
    {3: 6.0},
]

# A 6-node chain (0-1-2-3-4-5) whose interior nodes every reduction rule hides.
_CHAIN_GRAPH = [
    {1: 1.0},
    {0: 1.0, 2: 1.0},
    {1: 1.0, 3: 1.0},
    {2: 1.0, 4: 1.0},
    {3: 1.0, 5: 1.0},
    {4: 1.0},
]

# A 6-node prism plus pass-through node 6 between 0 and 5: `pass_through` hides
# node 6 while keeping nodes 0..5, so queries run both reduction and hierarchy.
_PRISM_NODES = [
    [0.0, 0.0],
    [0.0, 0.1],
    [0.1, 0.0],
    [0.0, 0.3],
    [0.1, 0.3],
    [0.1, 0.2],
    [0.05, 0.1],
]
_PRISM_GRAPH = [
    {1: 10.0, 2: 10.0, 6: 5.0},
    {0: 10.0, 2: 10.0, 3: 20.0},
    {0: 10.0, 1: 10.0, 4: 20.0},
    {1: 20.0, 4: 10.0, 5: 10.0},
    {2: 20.0, 3: 10.0, 5: 10.0},
    {3: 10.0, 4: 10.0, 6: 5.0},
    {0: 5.0, 5: 5.0},
]
_PRISM_ORIGIN = {"latitude": 0.0, "longitude": 0.0}
_PRISM_DEST = {"latitude": 0.1, "longitude": 0.2}

# Small road + rail network:
# 0 --primary(20 km)-- 1 --primary(20 km)-- 2
# 0 --------rail(30 km)-------------------- 2
# 1 --primary(10 km)-- 3 --primary(10 km)-- 2
_GEO_NODES = [[0.0, 0.0], [0.0, 0.2], [0.0, 0.4], [0.1, 0.3]]
_GEO_GRAPH = [
    {1: 20.0, 2: 30.0},
    {0: 20.0, 2: 20.0, 3: 10.0},
    {0: 30.0, 1: 20.0, 3: 10.0},
    {1: 10.0, 2: 10.0},
]
_GEO_CLASSES = [
    {"name": "primary", "edge_mode": "road"},
    {"name": "rail_main", "edge_mode": "rail"},
]
_GEO_EDGE_CLASSES = [
    {1: "primary", 2: "rail_main"},
    {0: "primary", 2: "primary", 3: "primary"},
    {0: "rail_main", 1: "primary", 3: "primary"},
    {1: "primary", 2: "primary"},
]
_GEO_ORIGIN = {"latitude": 0.0, "longitude": 0.0}
_GEO_DEST = {"latitude": 0.0, "longitude": 0.4}

# Hierarchy API tuples shared across CH and TNR tests.
_HIERARCHIES = [
    pytest.param(
        "create_contraction_hierarchy",
        "remove_contraction_hierarchy",
        "contraction_hierarchy",
        {},
        {"settled_limit": 10},
        id="ch",
    ),
    pytest.param(
        "create_tnr_hierarchy",
        "remove_tnr_hierarchy",
        "tnr",
        {"num_transit_nodes": 2},
        {"num_transit_nodes": 3},
        id="tnr",
    ),
]


def _copy_graph(rows):
    return [dict(row) for row in rows]


def _make_geograph():
    return GeoGraph(
        graph=_copy_graph(_GEO_GRAPH),
        nodes=[list(point) for point in _GEO_NODES],
        class_table=[dict(row) for row in _GEO_CLASSES],
        edge_classes=[dict(row) for row in _GEO_EDGE_CLASSES],
    )


def _make_prism_geograph():
    return GeoGraph(
        graph=_copy_graph(_PRISM_GRAPH),
        nodes=[list(point) for point in _PRISM_NODES],
    )


class _CountingHeuristic:
    def __init__(self):
        self.calls = []

    def score(self, _ch, node_id):
        self.calls.append(node_id)
        return float(node_id)


def _count_log_steps(caplog, step_name):
    return sum(
        1
        for record in caplog.records
        if getattr(record, "scgraph", {}).get("step") == step_name
    )


# ---------------------------------------------------------------------------
# Hierarchies stay exact after graph edits
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "base, edit_graph, origin, destination, expected_path, expected_length",
    [
        pytest.param(
            [{1: 2.0}, {2: 2.0}, {3: 2.0}, {}],
            lambda g: g.add_edge(0, g.add_node({3: 1.0}), 1.0),
            0,
            3,
            [0, 4, 3],
            2.0,
            id="one_way_shortcut",
        ),
        pytest.param(
            [{1: 2.0}, {0: 2.0}, {3: 2.0}, {2: 2.0}],
            lambda g: g.add_node({1: 1.0, 2: 1.0}, symmetric=True),
            0,
            3,
            [0, 1, 4, 2, 3],
            6.0,
            id="join_disconnected_components",
        ),
        pytest.param(
            [
                {1: 7.0, 3: 4.0},
                {0: 7.0, 2: 2.0},
                {1: 2.0, 3: 7.0},
                {0: 4.0, 2: 7.0},
            ],
            lambda g: g.add_node({0: 1.0, 2: 1.0}, symmetric=True),
            0,
            2,
            [0, 4, 2],
            2.0,
            id="ring_shortcut",
        ),
    ],
)
def test_graph_ch_and_tnr_match_dijkstra_after_add_node(
    graph_class,
    base,
    edit_graph,
    origin,
    destination,
    expected_path,
    expected_length,
):
    graph = graph_class(_copy_graph(base))
    graph.create_contraction_hierarchy()
    graph.create_tnr_hierarchy(num_transit_nodes=2)

    edit_graph(graph)

    expected = {"path": expected_path, "length": expected_length}
    assert graph.dijkstra(origin, destination) == expected
    assert graph.contraction_hierarchy(origin, destination) == expected
    assert graph.tnr(origin, destination) == expected
    assert graph.tnr(origin, destination, length_only=True) == {
        "path": [],
        "length": expected_length,
    }


def test_graph_ch_and_tnr_raise_path_not_found_for_unreachable_added_node(
    graph_class,
):
    # Node 2 has only an outgoing edge 2 -> 0, so it is unreachable from node 1.
    graph = graph_class([{1: 1.0}, {0: 1.0}])
    graph.create_contraction_hierarchy()
    graph.create_tnr_hierarchy(num_transit_nodes=1)
    graph.add_node({0: 1.0}, symmetric=False)

    with pytest.raises(PathNotFoundError):
        graph.contraction_hierarchy(1, 2)
    with pytest.raises(PathNotFoundError):
        graph.tnr(1, 2)


# ---------------------------------------------------------------------------
# Graph: reductions, hierarchies, reset_cache(), prepare(), GC and parity
# ---------------------------------------------------------------------------


def test_graph_create_reduction_lazy_builds_on_first_search(graph_class):
    graph = graph_class(_copy_graph(_CHAIN_GRAPH))
    graph.create_reduction(lazy=True)
    assert graph.reduced_graph is None

    result = graph.dijkstra(0, 5)
    assert graph.reduced_graph is not None
    assert result == {"path": [0, 1, 2, 3, 4, 5], "length": 5.0}


# reduction_level_statistics describes what the graph has built. A read builds
# nothing, so the table is empty until the first build.
def test_graph_reduction_level_statistics_is_empty_until_the_reduction_is_built(
    graph_class,
):
    graph = graph_class(_copy_graph(_CHAIN_GRAPH))
    graph.create_reduction(lazy=True)

    statistics_before_the_build = graph.reduction_level_statistics
    graph.prepare(["reduction"])

    assert statistics_before_the_build == []
    assert [row["name"] for row in graph.reduction_level_statistics] == [
        "first level"
    ]


def test_graph_remove_reduction_stops_rebuilds(graph_class):
    graph = graph_class(_copy_graph(_CHAIN_GRAPH))
    graph.create_reduction()
    graph.remove_reduction()

    graph.prepare()
    graph.dijkstra(0, 5)
    assert graph.reduced_graph is None


def test_graph_reduce_emits_deprecation_warnings(graph_class):
    graph = graph_class(_copy_graph(_CHAIN_GRAPH))
    with pytest.warns(DeprecationWarning, match="create_reduction"):
        graph.reduce()
    assert graph.reduced_graph is not None

    with pytest.warns(DeprecationWarning, match="remove_reduction"):
        graph.reduce(0)
    assert graph.reduced_graph is None


def test_graph_reduction_rebuilds_lazily_after_edit_and_reset_cache(
    graph_class,
):
    graph = graph_class(_copy_graph(_CHAIN_GRAPH))
    graph.create_reduction(reduction_rule="pass_through")

    graph.add_edge(0, 5, 2.0, symmetric=True)
    assert graph.reduced_graph is None
    assert graph.dijkstra(0, 5) == {"path": [0, 5], "length": 2.0}
    assert graph.reduced_graph is not None

    graph.reset_cache()
    assert graph.reduced_graph is None
    graph.prepare(["reduction"])
    assert graph.reduced_graph is not None


def test_graph_create_reduction_rebuilds_when_rule_changes(graph_class):
    # Every node of this triangular prism has degree 3: `pass_through` hides
    # no node while `star_mesh` hides nodes.
    prism = [
        {1: 1.0, 2: 1.0, 3: 1.0},
        {0: 1.0, 2: 1.0, 4: 1.0},
        {0: 1.0, 1: 1.0, 5: 1.0},
        {0: 1.0, 4: 1.0, 5: 1.0},
        {1: 1.0, 3: 1.0, 5: 1.0},
        {2: 1.0, 3: 1.0, 4: 1.0},
    ]
    graph = graph_class(prism)
    graph.create_reduction(reduction_rule="pass_through")
    assert sum(graph.is_reduced) == 0

    graph.create_reduction(reduction_rule="star_mesh")
    assert sum(graph.is_reduced) > 0


def test_graph_failed_lazy_reduction_forgets_settings(graph_class):
    # Node 1 and node 2 form a hidden negative cycle reachable from kept node 0.
    graph = graph_class(
        [
            {1: 1.0, 3: 5.0, 4: 5.0},
            {0: 1.0, 2: 1.0},
            {1: -2.0},
            {0: 5.0, 4: 5.0},
            {0: 5.0, 3: 5.0},
        ]
    )
    graph.create_reduction(lazy=True)

    with pytest.raises(NegativeCycleError):
        graph.prepare(["reduction"])

    assert graph.reduced_graph is None
    # Failed settings were forgotten, so a later prepare() does not raise.
    graph.prepare(["reduction"])
    assert graph.reduced_graph is None


@pytest.mark.parametrize(
    "create_method, _remove, search_method, base_kwargs, _changed",
    _HIERARCHIES,
)
def test_graph_hierarchy_lazy_build_and_bound_method_reuse(
    graph_class, create_method, _remove, search_method, base_kwargs, _changed
):
    counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_SMALL_GRAPH))

    assert (
        getattr(graph, create_method)(
            heuristic_fn=counter.score, lazy=True, **base_kwargs
        )
        is None
    )
    assert counter.calls == []

    graph.prepare(["hierarchy"])
    after_prepare = len(counter.calls)
    assert after_prepare > 0
    assert getattr(graph, search_method)(0, 5) == graph.dijkstra(0, 5)
    assert len(counter.calls) == after_prepare

    # Bound method equality reuses the built hierarchy in both C++ and Python.
    getattr(graph, create_method)(heuristic_fn=counter.score, **base_kwargs)
    assert len(counter.calls) == after_prepare


@pytest.mark.parametrize(
    "create_method, _remove, _search, base_kwargs, changed_kwargs",
    _HIERARCHIES,
)
def test_graph_hierarchy_rebuilds_when_options_change(
    graph_class, create_method, _remove, _search, base_kwargs, changed_kwargs
):
    counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_SMALL_GRAPH))

    first = getattr(graph, create_method)(
        heuristic_fn=counter.score, **base_kwargs
    )
    after_first = len(counter.calls)

    rebuilt = getattr(graph, create_method)(
        heuristic_fn=counter.score, **changed_kwargs
    )
    assert rebuilt is not first
    assert len(counter.calls) > after_first


@pytest.mark.parametrize(
    "create_method, _remove, search_method, base_kwargs, _changed",
    _HIERARCHIES,
)
def test_graph_hierarchy_rebuilds_lazily_after_edit_and_reset_cache(
    graph_class, create_method, _remove, search_method, base_kwargs, _changed
):
    counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_SMALL_GRAPH))
    getattr(graph, create_method)(heuristic_fn=counter.score, **base_kwargs)
    after_build = len(counter.calls)

    graph.add_edge(0, 5, 2.0, symmetric=True)
    assert getattr(graph, search_method)(0, 5) == {
        "path": [0, 5],
        "length": 2.0,
    }
    after_edit = len(counter.calls)
    assert after_edit > after_build

    graph.reset_cache()
    graph.prepare(["hierarchy"])
    assert len(counter.calls) > after_edit


@pytest.mark.parametrize(
    "create_method, remove_method, _search, base_kwargs, _changed",
    _HIERARCHIES,
)
def test_graph_remove_hierarchy_forgets_settings(
    graph_class, create_method, remove_method, _search, base_kwargs, _changed
):
    counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_SMALL_GRAPH))
    getattr(graph, create_method)(heuristic_fn=counter.score, **base_kwargs)
    after_build = len(counter.calls)

    getattr(graph, remove_method)()
    graph.prepare(["hierarchy"])
    assert len(counter.calls) == after_build


@pytest.mark.parametrize("lazy", [False, True])
@pytest.mark.parametrize(
    "method, kwargs, error_type",
    [
        ("create_contraction_hierarchy", {"heuristic_fn": 123}, TypeError),
        ("create_contraction_hierarchy", {"settled_limit": "bad"}, TypeError),
        ("create_contraction_hierarchy", {"settled_limit": True}, TypeError),
        ("create_contraction_hierarchy", {"settled_limit": -1}, ValueError),
        ("create_tnr_hierarchy", {"heuristic_fn": 123}, TypeError),
        ("create_tnr_hierarchy", {"settled_limit": "bad"}, TypeError),
        ("create_tnr_hierarchy", {"num_transit_nodes": "bad"}, TypeError),
        ("create_tnr_hierarchy", {"num_transit_nodes": True}, TypeError),
        ("create_tnr_hierarchy", {"num_transit_nodes": -1}, ValueError),
        ("create_tnr_hierarchy", {"settled_limit": -1}, ValueError),
    ],
)
def test_graph_hierarchy_refuses_invalid_options(
    graph_class, method, kwargs, error_type, lazy
):
    graph = graph_class(_copy_graph(_SMALL_GRAPH))
    with pytest.raises(error_type):
        getattr(graph, method)(lazy=lazy, **kwargs)


@pytest.mark.parametrize(
    "kwargs, error_type",
    [
        ({"heuristic_fn": 123}, TypeError),
        ({"settled_limit": "bad"}, TypeError),
        ({"settled_limit": -1}, ValueError),
    ],
)
def test_ch_class_refuses_invalid_options(ch_class, kwargs, error_type):
    with pytest.raises(error_type):
        ch_class(_copy_graph(_SMALL_GRAPH), **kwargs)


@pytest.mark.parametrize(
    "kwargs, error_type",
    [
        ({"heuristic_fn": 123}, TypeError),
        ({"settled_limit": -1}, ValueError),
        ({"num_transit_nodes": "bad"}, TypeError),
        ({"num_transit_nodes": -1}, ValueError),
    ],
)
def test_tnr_class_refuses_invalid_options(tnr_class, kwargs, error_type):
    with pytest.raises(error_type):
        tnr_class(_copy_graph(_SMALL_GRAPH), **kwargs)


@needs_the_cpp_extension
def test_cpp_graph_with_cyclic_heuristic_closure_is_garbage_collected():
    script = (
        "import gc\n"
        "from scgraph import Graph\n"
        "def make_cycle():\n"
        "    g = Graph([{1: 1.0}, {0: 1.0, 2: 1.0}, {1: 1.0}])\n"
        "    g.create_contraction_hierarchy(\n"
        "        heuristic_fn=lambda ch, n: float(n + len(g.graph)), lazy=True\n"
        "    )\n"
        "    g.create_tnr_hierarchy(\n"
        "        num_transit_nodes=1,\n"
        "        heuristic_fn=lambda ch, n: float(n + len(g.graph)),\n"
        "        lazy=False,\n"
        "    )\n"
        "make_cycle()\n"
        "gc.collect()\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "leaked" not in result.stderr


def test_graph_prepare_respects_targets_and_dependency_order(graph_class):
    counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_CHAIN_GRAPH))
    graph.create_reduction(lazy=True)
    graph.create_contraction_hierarchy(heuristic_fn=counter.score, lazy=True)

    graph.prepare([])
    assert graph.reduced_graph is None
    assert counter.calls == []

    graph.prepare(["reduction"])
    assert graph.reduced_graph is not None
    assert counter.calls == []

    graph.reset_cache()
    graph.prepare(["hierarchy"])
    assert graph.reduced_graph is not None
    assert len(counter.calls) > 0


@pytest.mark.parametrize(
    "bad_targets, error_type",
    [
        ("reduction", TypeError),
        (b"reduction", TypeError),
        ([123], TypeError),
        (["metrics"], ValueError),
    ],
)
def test_graph_prepare_refuses_invalid_targets(
    graph_class, bad_targets, error_type
):
    graph = graph_class(_copy_graph(_CHAIN_GRAPH))
    with pytest.raises(error_type):
        graph.prepare(bad_targets)


def test_graph_reset_cache_empty_targets_keeps_all_caches(graph_class):
    ch_counter = _CountingHeuristic()
    tnr_counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_PRISM_GRAPH))
    graph.create_reduction(reduction_rule="pass_through")
    graph.create_contraction_hierarchy(heuristic_fn=ch_counter.score)
    graph.create_tnr_hierarchy(
        num_transit_nodes=2, heuristic_fn=tnr_counter.score
    )
    graph.cached_shortest_path(0, 5)
    calls_before = (len(ch_counter.calls), len(tnr_counter.calls))

    graph.reset_cache([])
    assert graph.reduced_graph is not None
    assert graph.get_cache()[0] != 0

    graph.prepare()
    assert (len(ch_counter.calls), len(tnr_counter.calls)) == calls_before


def test_graph_reset_cache_shortest_path_trees_keeps_reduction_and_hierarchies(
    graph_class,
):
    ch_counter = _CountingHeuristic()
    tnr_counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_PRISM_GRAPH))
    graph.create_reduction(reduction_rule="pass_through")
    graph.create_contraction_hierarchy(heuristic_fn=ch_counter.score)
    graph.create_tnr_hierarchy(
        num_transit_nodes=2, heuristic_fn=tnr_counter.score
    )
    expected = graph.cached_shortest_path(0, 5)
    calls_before = (len(ch_counter.calls), len(tnr_counter.calls))

    graph.reset_cache(["shortest_path_trees"])
    assert all(entry == 0 for entry in graph.get_cache())
    assert graph.reduced_graph is not None

    graph.prepare()
    assert (len(ch_counter.calls), len(tnr_counter.calls)) == calls_before
    assert graph.cached_shortest_path(0, 5) == expected
    assert graph.get_cache()[0] != 0


def test_graph_reset_cache_hierarchy_keeps_reduction_and_trees(graph_class):
    ch_counter = _CountingHeuristic()
    tnr_counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_PRISM_GRAPH))
    graph.create_reduction(reduction_rule="pass_through")
    graph.create_contraction_hierarchy(heuristic_fn=ch_counter.score)
    graph.create_tnr_hierarchy(
        num_transit_nodes=2, heuristic_fn=tnr_counter.score
    )
    expected = graph.cached_shortest_path(0, 5)
    calls_before = (len(ch_counter.calls), len(tnr_counter.calls))

    graph.reset_cache(["hierarchy"])
    assert graph.reduced_graph is not None
    assert graph.get_cache()[0] != 0

    graph.prepare(["hierarchy"])
    assert len(ch_counter.calls) > calls_before[0]
    assert len(tnr_counter.calls) > calls_before[1]
    assert graph.contraction_hierarchy(0, 5) == expected
    assert graph.tnr(0, 5) == expected


def test_graph_reset_cache_reduction_cascades_to_hierarchy_and_trees(
    graph_class,
):
    ch_counter = _CountingHeuristic()
    graph = graph_class(_copy_graph(_PRISM_GRAPH))
    graph.create_reduction(reduction_rule="pass_through")
    graph.create_contraction_hierarchy(heuristic_fn=ch_counter.score)
    expected = graph.cached_shortest_path(0, 5)
    calls_before = len(ch_counter.calls)

    graph.reset_cache(["reduction"])
    assert graph.reduced_graph is None
    assert all(entry == 0 for entry in graph.get_cache())

    graph.prepare()
    assert graph.reduced_graph is not None
    assert len(ch_counter.calls) > calls_before
    assert graph.contraction_hierarchy(0, 5) == expected


@pytest.mark.parametrize(
    "bad_targets, error_type",
    [
        ("reduction", TypeError),
        (b"reduction", TypeError),
        (123, TypeError),
        ([123], TypeError),
        (["metrics"], ValueError),
        (["reduction", "unknown"], ValueError),
    ],
)
def test_graph_reset_cache_refuses_invalid_targets_without_clearing(
    graph_class, bad_targets, error_type
):
    graph = graph_class(_copy_graph(_PRISM_GRAPH))
    graph.create_reduction(reduction_rule="pass_through")
    graph.cached_shortest_path(0, 5)

    with pytest.raises(error_type):
        graph.reset_cache(bad_targets)

    assert graph.reduced_graph is not None
    assert graph.get_cache()[0] != 0


def test_custom_graph_algorithm_triggers_lazy_reduction():
    class CustomGraph(PythonGraph):
        @PythonGraph.algorithm
        def custom_dijkstra(self, origin_id, destination_id):
            return self.dijkstra(origin_id, destination_id)

    graph = CustomGraph(_copy_graph(_CHAIN_GRAPH))
    graph.create_reduction(lazy=True)
    assert graph.reduced_graph is None

    result = graph.custom_dijkstra(0, 5)
    assert graph.reduced_graph is not None
    assert result == {"path": [0, 1, 2, 3, 4, 5], "length": 5.0}


def test_registered_graph_algorithm_triggers_lazy_reduction_on_active_graph():
    algo_name = "_test_lazy_reduction_custom_algo"
    try:

        @Graph.algorithm(name=algo_name)
        def _custom_algo(self, origin_id, destination_id):
            return self.dijkstra(origin_id, destination_id)

        graph = Graph(_copy_graph(_CHAIN_GRAPH))
        graph.create_reduction(lazy=True)
        assert graph.reduced_graph is None

        result = getattr(graph, algo_name)(0, 5)
        assert graph.reduced_graph is not None
        assert result == {"path": [0, 1, 2, 3, 4, 5], "length": 5.0}
    finally:
        if hasattr(Graph, algo_name):
            delattr(Graph, algo_name)


# ---------------------------------------------------------------------------
# GeoGraph: reductions, lazy metrics, edits, hierarchies, prepare, reset
# ---------------------------------------------------------------------------


def test_geograph_create_and_remove_reduction_and_deprecated_reduce():
    geograph = _make_geograph()
    geograph.create_reduction(lazy=True)
    assert geograph.graph_object.reduced_graph is None

    geograph.prepare(["reduction"])
    assert geograph.graph_object.reduced_graph is not None

    geograph.remove_reduction()
    geograph.prepare()
    assert geograph.graph_object.reduced_graph is None

    with pytest.warns(DeprecationWarning, match="create_reduction"):
        geograph.reduce()
    assert geograph.graph_object.reduced_graph is not None

    with pytest.warns(DeprecationWarning, match="remove_reduction"):
        geograph.reduce(0)
    assert geograph.graph_object.reduced_graph is None


def test_geograph_create_metric_lazy_defers_computation():
    geograph = _make_geograph()
    calls = []

    def weight_fn(edge):
        calls.append((edge["origin_id"], edge["destination_id"]))
        return edge["length"] * 2.0

    geograph.create_metric(
        "double_km",
        edge_weight_fn=weight_fn,
        off_graph_weight_per_km=2.0,
        lazy=True,
    )
    assert geograph.metrics == ["length", "double_km"]
    assert [row["name"] for row in geograph.metric_table] == [
        "length",
        "double_km",
    ]
    assert calls == []

    geograph.prepare(["metrics"])
    assert len(calls) > 0


@pytest.mark.parametrize(
    "kwargs, error_type, pattern",
    [
        (
            {"weight_per_km": {"road": 1.0, "rail": 2.0}},
            ValueError,
            "off_graph_weight_per_km",
        ),
        (
            {"weight_per_km": -1.0, "off_graph_weight_per_km": 1.0},
            ValueError,
            "zero or more",
        ),
        (
            {
                "weight_per_km": {"road": -1.0, "rail": 1.0},
                "off_graph_weight_per_km": 1.0,
            },
            ValueError,
            "zero or more",
        ),
        (
            {
                "weight_per_km": 1.0,
                "class_weight_per_km": {"primary": math.nan},
            },
            ValueError,
            "zero or more",
        ),
        ({"weighted_sum_of": {"missing": 1.0}}, ValueError, "unknown metric"),
        (
            {"weight_per_km": 1.0, "edge_weights": {(0, 1): -5.0}},
            ValueError,
            "edge_weights",
        ),
        (
            {"edge_weight_fn": "not_callable", "off_graph_weight_per_km": 1.0},
            TypeError,
            "callable",
        ),
    ],
)
def test_geograph_create_metric_lazy_refuses_invalid_arguments(
    kwargs, error_type, pattern
):
    geograph = _make_geograph()
    with pytest.raises(error_type, match=pattern):
        geograph.create_metric("invalid", lazy=True, **kwargs)
    assert geograph.metrics == ["length"]


def test_geograph_created_metrics_recompute_in_dependency_order_after_edits():
    geograph = _make_geograph()
    geograph.create_metric(
        "hours",
        weight_per_km={"road": 1 / 50.0, "rail": 1 / 100.0, None: 1 / 25.0},
        off_graph_weight_per_km=1 / 25.0,
    )
    geograph.create_metric(
        "cost", weighted_sum_of={"hours": 10.0, "length": 0.5}
    )
    geograph.create_metric(
        "first_fn",
        edge_weight_fn=lambda edge: edge["metric_weights"]["cost"] + 1.0,
        off_graph_weight_per_km=1.0,
    )
    geograph.create_metric(
        "second_fn",
        edge_weight_fn=lambda edge: edge["metric_weights"]["first_fn"] * 2.0,
        off_graph_weight_per_km=2.0,
    )

    # Direct 10 km road 0-2: hours=0.2, cost=7.0, first_fn=8.0, second_fn=16.0.
    geograph.add_edge(0, 2, 10.0, symmetric=True, edge_class="primary")

    route = geograph.get_shortest_path(
        _GEO_ORIGIN, _GEO_DEST, metric="second_fn", output_path=True
    )
    assert route["path"] == [0, 2]
    assert route["metric_totals"]["hours"] == pytest.approx(0.2)
    assert route["metric_totals"]["cost"] == pytest.approx(7.0)
    assert route["metric_totals"]["first_fn"] == pytest.approx(8.0)
    assert route["metric_totals"]["second_fn"] == pytest.approx(16.0)


def test_geograph_created_metrics_recompute_after_add_coord_node_and_remove_node():
    geograph = _make_geograph()
    geograph.create_metric("cost", weight_per_km=2.0)

    node_id = geograph.add_coord_node(
        coord_dict={"latitude": 0.0, "longitude": 0.5},
        auto_edge=True,
        edge_class="primary",
    )
    assert node_id == 4
    route = geograph.get_shortest_path(
        _GEO_ORIGIN, {"latitude": 0.0, "longitude": 0.5}, metric="cost"
    )
    assert route["metric_totals"]["cost"] == pytest.approx(
        route["length"] * 2.0
    )

    geograph.remove_node()
    route_after_remove = geograph.get_shortest_path(
        _GEO_ORIGIN, _GEO_DEST, metric="cost"
    )
    assert route_after_remove["metric_totals"]["cost"] == pytest.approx(
        route_after_remove["length"] * 2.0
    )


def test_geograph_recomputing_metric_with_deleted_edge_weight_raises():
    geograph = _make_geograph()
    geograph.create_metric(
        "tolled", weight_per_km=1.0, edge_weights={(0, 1): 99.0}
    )
    geograph.remove_edge(0, 1)

    with pytest.raises(ValueError, match="edge_weights"):
        geograph.prepare(["metrics"])


def test_geograph_recomputing_metric_after_removing_node_with_edge_weight_raises():
    geograph = _make_geograph()
    geograph.create_metric(
        "tolled", weight_per_km=1.0, edge_weights={(1, 3): 50.0}
    )
    geograph.remove_node()

    with pytest.raises(ValueError, match="edge_weights"):
        geograph.prepare(["metrics"])


def test_geograph_noop_edits_do_not_invalidate_caches_or_hierarchies(caplog):
    geograph = _make_geograph()
    metric_calls = []
    ch_counter = _CountingHeuristic()
    geograph.create_metric(
        "counted",
        edge_weight_fn=lambda e: (metric_calls.append(1), e["length"])[1],
        off_graph_weight_per_km=1.0,
    )
    geograph.create_reduction()
    geograph.create_contraction_hierarchy(
        metric="length", heuristic_fn=ch_counter.score
    )
    initial_metric_calls = len(metric_calls)
    initial_ch_calls = len(ch_counter.calls)

    with caplog.at_level(logging.INFO, logger="scgraph.geograph"):
        assert geograph.remove_edge(0, 3) is None
        # Self-loop is a no-op on Graph.add_edge.
        geograph.add_edge(0, 0, 1.0)
        geograph.prepare(["metrics", "reduction", "hierarchy"])

    assert len(metric_calls) == initial_metric_calls
    assert len(ch_counter.calls) == initial_ch_calls
    assert _count_log_steps(caplog, "reduce the graph") == 0


def test_geograph_edit_removes_raw_metric_and_dependent_sum_and_fn_only(
    tmp_path,
):
    source = _make_geograph()
    source.create_metric("saved_metric", weight_per_km=2.0)
    file_path = tmp_path / "mixed.scgraph"
    source.save_as_scgraph(file_path)

    loaded = GeoGraph.load_from_scgraph(str(file_path))
    loaded.create_metric("sum_of_saved", weighted_sum_of={"saved_metric": 3.0})
    loaded.create_metric(
        "fn_of_saved",
        edge_weight_fn=lambda e: e["metric_weights"]["saved_metric"] + 1.0,
        off_graph_weight_per_km=1.0,
    )
    loaded.create_metric(
        "independent_fn",
        edge_weight_fn=lambda e: e["length"] * 5.0,
        off_graph_weight_per_km=5.0,
    )

    with pytest.warns(
        UserWarning, match="'saved_metric', 'sum_of_saved', 'fn_of_saved'"
    ):
        loaded.add_edge(0, 3, 15.0, symmetric=True, edge_class="primary")

    assert loaded.metrics == ["length", "independent_fn"]
    route = loaded.get_shortest_path(_GEO_ORIGIN, _GEO_DEST)
    assert route["metric_totals"]["independent_fn"] == pytest.approx(
        route["length"] * 5.0
    )


def test_geograph_edit_removes_elevation_metrics_and_dependent_fuel_fn(
    tmp_path,
):
    write_elevation_tile(tmp_path, "N00E000", [[100] * 11 for _ in range(11)])
    geograph = _make_geograph()
    geograph.create_elevation_metrics(cache_dir=tmp_path)
    geograph.create_metric(
        "litres",
        edge_weight_fn=lambda e: (
            0.25 * e["length"] + 0.009 * e["metric_weights"]["elevation_gain"]
        ),
        off_graph_weight_per_km=0.25,
    )

    with pytest.warns(
        UserWarning,
        match="elevation_gain.*elevation_loss.*litres.*create_elevation_metrics",
    ):
        geograph.add_edge(0, 3, 15.0, symmetric=True, edge_class="primary")

    assert geograph.metrics == ["length"]
    assert geograph.get_shortest_path(_GEO_ORIGIN, _GEO_DEST)["length"] > 0


@pytest.mark.parametrize("lazy", [False, True])
def test_replacing_metric_with_self_referencing_sum_detaches_cleanly(lazy):
    geograph = _make_geograph()
    geograph.create_reduction()
    geograph.create_metric("a", weight_per_km=1.0)

    geograph.create_metric("a", weighted_sum_of={"a": 2.0}, lazy=lazy)
    assert geograph.get_path_edges([0, 1])[0]["metric_weights"][
        "a"
    ] == pytest.approx(40.0)

    geograph.reset_cache()
    assert geograph.get_path_edges([0, 1])[0]["metric_weights"][
        "a"
    ] == pytest.approx(40.0)
    assert geograph.get_graph_object("a").dijkstra(0, 1)["length"] == (
        pytest.approx(40.0)
    )


def test_replacing_metric_detaches_dependent_sum_and_fn_across_reset_cache():
    geograph = _make_geograph()
    geograph.create_metric("hours", weight_per_km=1.0)
    geograph.create_metric("cost", weighted_sum_of={"hours": 3.0}, lazy=True)
    geograph.create_metric(
        "fuel",
        edge_weight_fn=lambda e: e["metric_weights"]["hours"] * 10.0,
        off_graph_weight_per_km=10.0,
    )
    geograph.create_metric(
        "co2",
        edge_weight_fn=lambda e: e["length"] * 0.5,
        off_graph_weight_per_km=0.5,
        lazy=True,
    )

    # Replacing `hours` keeps old weights for `cost` and `fuel`, while `co2`
    # does not read `hours` and remains recomputable.
    geograph.create_metric("hours", weight_per_km=5.0)
    geograph.reset_cache()

    edge = geograph.get_path_edges([0, 1])[0]
    assert edge["metric_weights"]["hours"] == pytest.approx(100.0)
    assert edge["metric_weights"]["cost"] == pytest.approx(60.0)
    assert edge["metric_weights"]["fuel"] == pytest.approx(200.0)
    assert edge["metric_weights"]["co2"] == pytest.approx(10.0)


def test_removing_metric_detaches_dependent_fn_across_reset_cache():
    geograph = _make_geograph()
    geograph.create_metric("hours", weight_per_km=1.0)
    geograph.create_metric(
        "fuel",
        edge_weight_fn=lambda e: e["metric_weights"]["hours"] * 10.0,
        off_graph_weight_per_km=10.0,
    )

    geograph.remove_metric("hours")
    geograph.reset_cache()

    edge = geograph.get_path_edges([0, 1])[0]
    assert edge["metric_weights"]["fuel"] == pytest.approx(200.0)


def test_mutual_edge_weight_fn_replacement_has_no_cycle_after_reset_cache():
    geograph = _make_geograph()
    geograph.create_metric(
        "a", edge_weight_fn=lambda e: e["length"], off_graph_weight_per_km=1.0
    )
    geograph.create_metric(
        "b",
        edge_weight_fn=lambda e: e["metric_weights"]["a"] * 2.0,
        off_graph_weight_per_km=2.0,
    )
    # Replacing `a` detaches `b`, preventing an a <-> b cycle after reset_cache.
    geograph.create_metric(
        "a",
        edge_weight_fn=lambda e: e["metric_weights"]["b"] * 3.0,
        off_graph_weight_per_km=6.0,
    )
    geograph.reset_cache()

    edge = geograph.get_path_edges([0, 1])[0]
    assert edge["metric_weights"]["b"] == pytest.approx(40.0)
    assert edge["metric_weights"]["a"] == pytest.approx(120.0)


def test_remove_metric_refuses_length_and_clears_metric_hierarchies():
    geograph = _make_geograph()
    with pytest.raises(ValueError, match="length"):
        geograph.remove_metric("length")

    counter = _CountingHeuristic()
    geograph.create_metric("cost", weight_per_km=2.0)
    geograph.create_contraction_hierarchy(
        metric="cost", heuristic_fn=counter.score, lazy=True
    )
    geograph.remove_metric("cost")

    # Creating `cost` again does not restore the removed hierarchy settings.
    geograph.create_metric("cost", weight_per_km=3.0)
    geograph.prepare(["hierarchy"])
    assert counter.calls == []


def test_geograph_merge_keeps_created_metrics_and_implicit_length_hierarchy():
    geograph = _make_geograph()
    geograph.create_metric("cost", weight_per_km=2.0)
    geograph.get_shortest_path(
        _GEO_ORIGIN, _GEO_DEST, algorithm_fn="contraction_hierarchy"
    )
    other = GeoGraph(graph=[{1: 5.0}, {0: 5.0}], nodes=[[0.0, 0.5], [0.0, 0.6]])

    geograph.merge_with_other_geograph(other, connection_nodes=[[0.0, 0.45]])
    geograph.prepare(["hierarchy"])

    assert geograph.graph_object._ch_graph is not None
    route = geograph.get_shortest_path(
        _GEO_ORIGIN, {"latitude": 0.0, "longitude": 0.6}, metric="cost"
    )
    assert route["metric_totals"]["cost"] == pytest.approx(
        route["length"] * 2.0
    )


@pytest.mark.parametrize(
    "create_method, _remove, algorithm_fn, base_kwargs, _changed",
    _HIERARCHIES,
)
def test_geograph_per_metric_hierarchy_lazy_build_and_query_reuse(
    create_method, _remove, algorithm_fn, base_kwargs, _changed
):
    counter = _CountingHeuristic()
    geograph = _make_prism_geograph()
    geograph.create_reduction(reduction_rule="pass_through", lazy=True)
    geograph.create_metric("hours", weight_per_km=1 / 50.0)

    assert (
        getattr(geograph, create_method)(
            metric="hours",
            heuristic_fn=counter.score,
            lazy=True,
            **base_kwargs,
        )
        is None
    )
    assert counter.calls == []

    geograph.prepare(["hierarchy"])
    after_prepare = len(counter.calls)
    assert after_prepare > 0
    assert geograph.get_shortest_path(
        _PRISM_ORIGIN, _PRISM_DEST, metric="hours", algorithm_fn=algorithm_fn
    ) == geograph.get_shortest_path(
        _PRISM_ORIGIN, _PRISM_DEST, metric="hours", algorithm_fn="dijkstra"
    )
    assert len(counter.calls) == after_prepare


@pytest.mark.parametrize(
    "create_method, _remove, algorithm_fn, base_kwargs, _changed",
    _HIERARCHIES,
)
def test_geograph_per_metric_hierarchy_survives_reduction_rebuild_and_edits(
    create_method, _remove, algorithm_fn, base_kwargs, _changed
):
    counter = _CountingHeuristic()
    geograph = _make_prism_geograph()
    geograph.create_reduction(reduction_rule="pass_through", lazy=True)
    geograph.create_metric("hours", weight_per_km=1 / 50.0)
    getattr(geograph, create_method)(
        metric="hours", heuristic_fn=counter.score, **base_kwargs
    )
    after_build = len(counter.calls)

    # Adding another metric rebuilds the shared reduction and re-applies settings.
    geograph.create_metric("cost", weight_per_km=2.0)
    geograph.prepare(["hierarchy"])
    after_reduction = len(counter.calls)
    assert after_reduction > after_build

    geograph.add_edge(0, 5, 2.0, symmetric=True)
    assert geograph.get_shortest_path(
        _PRISM_ORIGIN, _PRISM_DEST, metric="hours", algorithm_fn=algorithm_fn
    ) == geograph.get_shortest_path(
        _PRISM_ORIGIN, _PRISM_DEST, metric="hours", algorithm_fn="dijkstra"
    )
    assert len(counter.calls) > after_reduction


@pytest.mark.parametrize(
    "create_method, remove_method, _algo, base_kwargs, _changed",
    _HIERARCHIES,
)
def test_geograph_per_metric_hierarchy_survives_reset_cache_until_removed(
    create_method, remove_method, _algo, base_kwargs, _changed
):
    counter = _CountingHeuristic()
    geograph = _make_prism_geograph()
    geograph.create_metric("hours", weight_per_km=1 / 50.0)
    getattr(geograph, create_method)(
        metric="hours", heuristic_fn=counter.score, **base_kwargs
    )
    after_build = len(counter.calls)

    geograph.reset_cache()
    geograph.prepare(["hierarchy"])
    after_reset = len(counter.calls)
    assert after_reset > after_build

    getattr(geograph, remove_method)(metric="hours")
    geograph.prepare(["hierarchy"])
    assert len(counter.calls) == after_reset


@pytest.mark.parametrize(
    "method, kwargs, error_type",
    [
        ("create_contraction_hierarchy", {"heuristic_fn": 123}, TypeError),
        ("create_contraction_hierarchy", {"settled_limit": "bad"}, TypeError),
        ("create_contraction_hierarchy", {"settled_limit": -1}, ValueError),
        ("create_tnr_hierarchy", {"heuristic_fn": 123}, TypeError),
        ("create_tnr_hierarchy", {"num_transit_nodes": "bad"}, TypeError),
        ("create_tnr_hierarchy", {"num_transit_nodes": -1}, ValueError),
    ],
)
def test_geograph_hierarchy_refuses_invalid_options_before_metric_graph_exists(
    method, kwargs, error_type
):
    geograph = _make_geograph()
    geograph.create_metric("cost", weight_per_km=2.0, lazy=True)
    with pytest.raises(error_type):
        getattr(geograph, method)(metric="cost", lazy=True, **kwargs)


def test_geograph_failed_lazy_ch_forgets_ch_without_dropping_sibling_tnr():
    geograph = _make_geograph()
    geograph.create_metric("m", weight_per_km=1.0)
    geograph.create_contraction_hierarchy(
        metric="m", heuristic_fn=lambda _ch, _n: 1 / 0, lazy=True
    )
    geograph.create_tnr_hierarchy(metric="m", num_transit_nodes=1, lazy=True)

    with pytest.raises(ZeroDivisionError):
        geograph.prepare(["hierarchy"])

    # CH settings were dropped on failure; TNR settings survive edit + prepare.
    geograph.add_edge(0, 3, 5.0, symmetric=True, edge_class="primary")
    geograph.prepare(["hierarchy"])
    metric_graph = geograph.get_graph_object("m")
    assert metric_graph._ch_graph is None
    assert metric_graph._tnr_graph is not None


def test_geograph_failed_eager_ch_on_negative_cycle_does_not_leak_settings():
    geograph = GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}], nodes=[[0.0, 0.0], [0.0, 0.1]]
    )
    geograph.create_reduction(lazy=True)
    # Configuring with lazy=True records settings on `graph_object`. A failed
    # immediate build must clear both the geograph and `graph_object`.
    geograph.create_contraction_hierarchy(metric="length", lazy=True)
    geograph.add_edge(0, 1, -2.0)

    with pytest.raises(NegativeCycleError):
        geograph.create_contraction_hierarchy(metric="length", lazy=False)

    geograph.add_edge(0, 1, 1.0)
    geograph.prepare(["hierarchy"])
    assert geograph.graph_object._ch_graph is None


def test_geograph_prepare_builds_only_requested_targets(caplog):
    metric_calls = []
    ch_counter = _CountingHeuristic()
    geograph = _make_geograph()
    geograph.create_reduction(lazy=True)
    geograph.create_metric(
        "cost",
        edge_weight_fn=lambda e: (metric_calls.append(1), e["length"] * 2.0)[1],
        off_graph_weight_per_km=2.0,
        lazy=True,
    )
    geograph.create_contraction_hierarchy(
        metric="cost", heuristic_fn=ch_counter.score, lazy=True
    )

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        geograph.prepare(["metrics"])
        assert len(metric_calls) > 0
        assert _count_log_steps(caplog, "reduce the graph") == 0
        assert _count_log_steps(caplog, "build the snapping index") == 0
        assert ch_counter.calls == []

        geograph.prepare(["snap_index"])
        assert _count_log_steps(caplog, "build the snapping index") == 1
        assert _count_log_steps(caplog, "reduce the graph") == 0

        geograph.prepare(["reduction"])
        assert _count_log_steps(caplog, "reduce the graph") == 1
        assert ch_counter.calls == []


def test_geograph_prepare_hierarchy_prepares_metrics_and_reduction_first(
    caplog,
):
    metric_calls = []
    ch_counter = _CountingHeuristic()
    geograph = _make_geograph()
    geograph.create_reduction(lazy=True)
    geograph.create_metric(
        "cost",
        edge_weight_fn=lambda e: (metric_calls.append(1), e["length"] * 2.0)[1],
        off_graph_weight_per_km=2.0,
        lazy=True,
    )
    geograph.create_contraction_hierarchy(
        metric="cost", heuristic_fn=ch_counter.score, lazy=True
    )

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        geograph.prepare(["hierarchy"])

    assert len(metric_calls) > 0
    assert _count_log_steps(caplog, "reduce the graph") == 1
    assert len(ch_counter.calls) > 0


@pytest.mark.parametrize(
    "bad_targets, error_type",
    [
        ("metrics", TypeError),
        ([123], TypeError),
        (["invalid"], ValueError),
    ],
)
def test_geograph_prepare_refuses_invalid_targets(bad_targets, error_type):
    geograph = _make_geograph()
    with pytest.raises(error_type):
        geograph.prepare(bad_targets)


def test_geograph_reset_cache_clears_caches_and_preserves_settings_and_raw_data(
    tmp_path, monkeypatch, caplog
):
    write_elevation_tile(tmp_path, "N00E000", [[100] * 11 for _ in range(11)])
    source = _make_geograph()
    source.create_metric("file_metric", weight_per_km=3.0)
    source.create_elevation_metrics(cache_dir=tmp_path)
    file_path = tmp_path / "full.scgraph"
    source.save_as_scgraph(file_path)
    shutil.rmtree(tmp_path / "elevation")
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    metric_calls = []
    ch_counter = _CountingHeuristic()
    loaded = GeoGraph.load_from_scgraph(str(file_path))
    loaded.create_metric(
        "created_metric",
        edge_weight_fn=lambda e: (metric_calls.append(1), e["length"] * 2.0)[1],
        off_graph_weight_per_km=2.0,
    )
    loaded.create_contraction_hierarchy(
        metric="created_metric", heuristic_fn=ch_counter.score
    )
    loaded.prepare()
    calls_before = (len(metric_calls), len(ch_counter.calls))

    loaded.reset_cache()
    assert loaded.graph_object.reduced_graph is None
    assert loaded.metrics == ["length", "file_metric", "created_metric"]
    assert loaded.get_node_elevations() == [100] * len(loaded.nodes)

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        loaded.prepare()

    assert len(metric_calls) > calls_before[0]
    assert len(ch_counter.calls) > calls_before[1]
    assert _count_log_steps(caplog, "reduce the graph") == 1
    assert _count_log_steps(caplog, "build the snapping index") == 1
    assert loaded.get_path_edges([0, 1])[0]["metric_weights"][
        "file_metric"
    ] == pytest.approx(loaded.get_path_edges([0, 1])[0]["length"] * 3.0)


def _make_fully_cached_geograph():
    metric_calls = []
    length_ch_counter = _CountingHeuristic()
    cost_ch_counter = _CountingHeuristic()
    geograph = GeoGraph(
        graph=_copy_graph(_PRISM_GRAPH),
        nodes=[list(point) for point in _PRISM_NODES],
    )
    geograph.create_reduction(reduction_rule="pass_through", lazy=True)
    geograph.create_metric(
        "cost",
        edge_weight_fn=lambda e: (metric_calls.append(1), e["length"] * 2.0)[1],
        off_graph_weight_per_km=2.0,
    )
    geograph.create_contraction_hierarchy(
        metric="length", heuristic_fn=length_ch_counter.score
    )
    geograph.create_contraction_hierarchy(
        metric="cost", heuristic_fn=cost_ch_counter.score
    )
    geograph.prepare()
    geograph.get_shortest_path(
        _PRISM_ORIGIN,
        _PRISM_DEST,
        metric="length",
        algorithm_fn="cached_shortest_path",
        node_addition_type="closest",
    )
    geograph.get_shortest_path(
        _PRISM_ORIGIN,
        _PRISM_DEST,
        metric="cost",
        algorithm_fn="cached_shortest_path",
        node_addition_type="closest",
    )
    assert geograph.graph_object.get_cache()[0] != 0
    assert geograph.get_graph_object("cost").get_cache()[0] != 0
    return geograph, metric_calls, length_ch_counter, cost_ch_counter


def test_geograph_reset_cache_empty_targets_keeps_all_caches(caplog):
    geograph, metric_calls, length_ch, cost_ch = _make_fully_cached_geograph()
    counts_before = (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    )

    geograph.reset_cache([])
    assert geograph.graph_object.reduced_graph is not None
    assert geograph.graph_object.get_cache()[0] != 0
    assert geograph.get_graph_object("cost").get_cache()[0] != 0

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        geograph.prepare()

    assert (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    ) == counts_before
    assert _count_log_steps(caplog, "reduce the graph") == 0
    assert _count_log_steps(caplog, "build the snapping index") == 0


def test_geograph_reset_cache_snap_index_keeps_other_caches(caplog):
    geograph, metric_calls, length_ch, cost_ch = _make_fully_cached_geograph()
    counts_before = (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    )

    geograph.reset_cache(["snap_index"])
    assert geograph.graph_object.reduced_graph is not None
    assert geograph.graph_object.get_cache()[0] != 0
    assert geograph.get_graph_object("cost").get_cache()[0] != 0

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        geograph.prepare()

    assert (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    ) == counts_before
    assert _count_log_steps(caplog, "reduce the graph") == 0
    assert _count_log_steps(caplog, "build the snapping index") == 1


def test_geograph_reset_cache_shortest_path_trees_clears_all_metrics_trees_only(
    caplog,
):
    geograph, metric_calls, length_ch, cost_ch = _make_fully_cached_geograph()
    counts_before = (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    )

    geograph.reset_cache(["shortest_path_trees"])
    assert all(entry == 0 for entry in geograph.graph_object.get_cache())
    assert all(
        entry == 0 for entry in geograph.get_graph_object("cost").get_cache()
    )
    assert geograph.graph_object.reduced_graph is not None

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        geograph.prepare()

    assert (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    ) == counts_before
    assert _count_log_steps(caplog, "reduce the graph") == 0
    assert _count_log_steps(caplog, "build the snapping index") == 0


def test_geograph_reset_cache_hierarchy_clears_all_metrics_hierarchies_only(
    caplog,
):
    geograph, metric_calls, length_ch, cost_ch = _make_fully_cached_geograph()
    counts_before = (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    )

    geograph.reset_cache(["hierarchy"])
    assert geograph.graph_object.reduced_graph is not None
    assert geograph.graph_object.get_cache()[0] != 0
    assert geograph.get_graph_object("cost").get_cache()[0] != 0

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        geograph.prepare()

    assert len(metric_calls) == counts_before[0]
    assert len(length_ch.calls) > counts_before[1]
    assert len(cost_ch.calls) > counts_before[2]
    assert _count_log_steps(caplog, "reduce the graph") == 0
    assert _count_log_steps(caplog, "build the snapping index") == 0


def test_geograph_reset_cache_reduction_cascades_but_keeps_metrics_and_snap_index(
    caplog,
):
    geograph, metric_calls, length_ch, cost_ch = _make_fully_cached_geograph()
    counts_before = (
        len(metric_calls),
        len(length_ch.calls),
        len(cost_ch.calls),
    )

    geograph.reset_cache(["reduction"])
    assert geograph.graph_object.reduced_graph is None
    assert all(entry == 0 for entry in geograph.graph_object.get_cache())

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        geograph.prepare()

    assert len(metric_calls) == counts_before[0]
    assert len(length_ch.calls) > counts_before[1]
    assert len(cost_ch.calls) > counts_before[2]
    assert _count_log_steps(caplog, "reduce the graph") == 1
    assert _count_log_steps(caplog, "build the snapping index") == 0


def test_geograph_reset_cache_metrics_cascades_but_keeps_snap_index_and_raw_data(
    tmp_path, monkeypatch, caplog
):
    write_elevation_tile(tmp_path, "N00E000", [[100] * 11 for _ in range(11)])
    source = GeoGraph(
        graph=_copy_graph(_PRISM_GRAPH),
        nodes=[list(point) for point in _PRISM_NODES],
    )
    source.create_metric("file_metric", weight_per_km=3.0)
    source.create_elevation_metrics(cache_dir=tmp_path)
    file_path = tmp_path / "selective_metrics.scgraph"
    source.save_as_scgraph(file_path)
    shutil.rmtree(tmp_path / "elevation")
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")

    metric_calls = []
    ch_counter = _CountingHeuristic()
    loaded = GeoGraph.load_from_scgraph(str(file_path))
    loaded.create_reduction(reduction_rule="pass_through", lazy=True)
    loaded.create_metric(
        "created_metric",
        edge_weight_fn=lambda e: (metric_calls.append(1), e["length"] * 2.0)[1],
        off_graph_weight_per_km=2.0,
    )
    loaded.create_contraction_hierarchy(
        metric="created_metric", heuristic_fn=ch_counter.score
    )
    loaded.prepare()
    loaded.get_shortest_path(
        _PRISM_ORIGIN,
        _PRISM_DEST,
        metric="length",
        algorithm_fn="cached_shortest_path",
        node_addition_type="closest",
    )
    assert any(entry != 0 for entry in loaded.graph_object.get_cache())
    calls_before = (len(metric_calls), len(ch_counter.calls))

    loaded.reset_cache(["metrics"])
    assert loaded.graph_object.reduced_graph is None
    assert all(entry == 0 for entry in loaded.graph_object.get_cache())
    assert loaded.get_node_elevations() == [100] * len(loaded.nodes)

    with caplog.at_level(logging.DEBUG, logger="scgraph.geograph"):
        loaded.prepare()

    assert len(metric_calls) > calls_before[0]
    assert len(ch_counter.calls) > calls_before[1]
    assert _count_log_steps(caplog, "reduce the graph") == 1
    assert _count_log_steps(caplog, "build the snapping index") == 0
    assert loaded.get_path_edges([0, 1])[0]["metric_weights"][
        "file_metric"
    ] == pytest.approx(loaded.get_path_edges([0, 1])[0]["length"] * 3.0)


@pytest.mark.parametrize(
    "bad_targets, error_type",
    [
        ("metrics", TypeError),
        (b"metrics", TypeError),
        (123, TypeError),
        ([123], TypeError),
        (["invalid"], ValueError),
        (["metrics", "invalid"], ValueError),
    ],
)
def test_geograph_reset_cache_refuses_invalid_targets_without_clearing(
    bad_targets, error_type
):
    geograph, _, _, _ = _make_fully_cached_geograph()

    with pytest.raises(error_type):
        geograph.reset_cache(bad_targets)

    assert geograph.graph_object.reduced_graph is not None
    assert geograph.graph_object.get_cache()[0] != 0


def test_geograph_implicit_hierarchy_query_on_metric_is_rebuilt_by_prepare():
    geograph = _make_geograph()
    geograph.create_metric("cost", weight_per_km=2.0)
    geograph.get_shortest_path(
        _GEO_ORIGIN,
        _GEO_DEST,
        metric="cost",
        algorithm_fn="contraction_hierarchy",
    )

    geograph.reset_cache()
    geograph.prepare(["hierarchy"])
    assert geograph.get_graph_object("cost")._ch_graph is not None


def test_geograph_callable_hierarchy_query_on_metric_is_rebuilt_by_prepare():
    geograph = _make_geograph()
    geograph.create_metric("cost", weight_per_km=2.0)
    geograph.get_shortest_path(
        _GEO_ORIGIN,
        _GEO_DEST,
        metric="cost",
        algorithm_fn=Graph.contraction_hierarchy,
    )

    geograph.reset_cache()
    geograph.prepare(["hierarchy"])
    assert geograph.get_graph_object("cost")._ch_graph is not None


def test_geograph_query_does_not_overwrite_graph_object_ch_settings():
    geograph = _make_geograph()
    counter = _CountingHeuristic()
    geograph.graph_object.create_contraction_hierarchy(
        heuristic_fn=counter.score, settled_limit=7
    )
    calls_after_first_build = counter.calls

    geograph.get_shortest_path(
        _GEO_ORIGIN, _GEO_DEST, algorithm_fn="contraction_hierarchy"
    )
    geograph.add_edge(0, 2, 35.0)
    geograph.prepare(["hierarchy"])
    assert counter.calls > calls_after_first_build

    geograph.graph_object.remove_contraction_hierarchy()
    other = GeoGraph(graph=[{1: 5.0}, {0: 5.0}], nodes=[[0.0, 0.4], [0.0, 0.5]])
    geograph.merge_with_other_geograph(other)
    geograph.prepare(["hierarchy"])
    assert geograph.graph_object._ch_graph is None


@pytest.mark.parametrize("lazy", [False, True])
def test_replacing_metric_with_self_referencing_fn_detaches_cleanly(lazy):
    geograph = _make_geograph()
    geograph.create_metric("a", weight_per_km=1.0)

    geograph.create_metric(
        "a",
        edge_weight_fn=lambda e: e["metric_weights"]["a"] * 2.0,
        off_graph_weight_per_km=2.0,
        lazy=lazy,
    )
    geograph.reset_cache()
    assert geograph.get_path_edges([0, 1])[0]["metric_weights"][
        "a"
    ] == pytest.approx(40.0)


def test_edge_weight_fn_keys_and_pop_track_metric_dependencies():
    geograph = _make_geograph()
    geograph.create_metric("a", weight_per_km=1.0)
    geograph.create_metric(
        "uses_keys",
        edge_weight_fn=lambda e: (
            99.0 if "a" in e["metric_weights"].keys() else 1.0
        ),
        off_graph_weight_per_km=1.0,
    )
    geograph.create_metric(
        "uses_pop",
        edge_weight_fn=lambda e: e["metric_weights"].pop("a") * 2.0,
        off_graph_weight_per_km=2.0,
    )

    geograph.remove_metric("a")
    geograph.reset_cache()
    edge = geograph.get_path_edges([0, 1])[0]
    assert edge["metric_weights"]["uses_keys"] == pytest.approx(99.0)
    assert edge["metric_weights"]["uses_pop"] == pytest.approx(40.0)


@pytest.mark.parametrize(
    "bad_limit, error_type", [(-1, ValueError), (True, TypeError)]
)
def test_ch_saved_state_refuses_invalid_settled_limit(
    ch_class, bad_limit, error_type
):
    with pytest.raises(error_type):
        ch_class(
            nodes_count=2,
            ranks=[0, 1],
            forward_graph=[{1: 1.0}, {}],
            backward_graph=[{}, {0: 1.0}],
            shortcuts={},
            original_graph=[{1: 1.0}, {}],
            settled_limit=bad_limit,
        )
