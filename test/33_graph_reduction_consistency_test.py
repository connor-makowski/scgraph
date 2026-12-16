import functools
import itertools
import random
import threading
from array import array
from copy import deepcopy
import pytest
from scgraph import GeoGraph, NegativeCycleError, PathNotFoundError
from scgraph.search.reduction_rules import REDUCTION_RULES

from helpers import CppGraph, needs_the_cpp_extension


def run_network_test(geograph_name, geograph):
    g_large = geograph.graph_object

    # Pick 5 OD pairs
    origins = [0, 1000, 5000, 10000, 11000]
    origins = [o for o in origins if o < len(g_large.graph)]
    pairs = []
    for org in origins:
        tree = g_large.get_shortest_path_tree(org)
        dists = tree["distance_matrix"]
        valid = [i for i, d in enumerate(dists) if 0 < d < float("inf")]
        assert len(valid) > 0
        dest = valid[len(valid) // 2]
        pairs.append((org, dest))

    algorithms = [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "dijkstra_negative",
        "a_star",
        "cached_shortest_path",
    ]

    # 1. Run all algorithms on the ORIGINAL graph
    g_large.reset_cache()
    orig_results = {}
    for algo in algorithms:
        orig_results[algo] = [
            getattr(g_large, algo)(org, dest) for org, dest in pairs
        ]

    # 2. Reduce the graph ONCE for standard algorithms
    g_large.create_reduction()

    # 3. Run all algorithms on the REDUCED graph
    red_results = {}
    for algo in algorithms:
        red_results[algo] = [
            getattr(g_large, algo)(org, dest) for org, dest in pairs
        ]

    # 4. Restore the original graph to evaluate path weights
    g_large.reset_cache()

    # 5. Assert consistency of standard algorithms
    for algo in algorithms:
        for i in range(len(pairs)):
            orig_p = orig_results[algo][i]
            red_p = red_results[algo][i]
            assert abs(orig_p["weight"] - red_p["weight"]) < 1e-5
            assert (
                abs(g_large.get_path_weight(red_p["path"]) - orig_p["weight"])
                < 1e-5
            )

    # The distance matrix
    dm_nodes = [
        {"latitude": geograph.nodes[i][0], "longitude": geograph.nodes[i][1]}
        for i in range(
            0, min(1000, len(g_large.graph)), max(1, len(g_large.graph) // 500)
        )
    ][:10]

    geograph.graph_object.reset_cache()
    dm_orig = geograph.get_weight_matrix(dm_nodes)

    geograph.graph_object.create_reduction()
    dm_red = geograph.get_weight_matrix(dm_nodes)

    # Assert matrix equivalence
    for r in range(len(dm_nodes)):
        for c in range(len(dm_nodes)):
            assert abs(dm_orig[r][c] - dm_red[r][c]) < 1e-5

    # Timing verification completed


def test_reduction_consistency(built_in):
    run_network_test("us_freeway", built_in("us_freeway"))
    run_network_test("marnet", built_in("marnet"))


# Each graph catches reduction faults the others miss: two-way with unit
# weights and chains reduced over several passes; weighted with ties; one-way;
# a ring with a chord, where the two edges between nodes 5 and 0 have an
# infinite weight, so no search may take them. Its long edges between nodes 2
# and 3 give the bucket searches a ring of three buckets. The last graph keeps
# nodes 0 to 4, joined by two-way edges of weight 10. The star-triangle rule
# reduces node 5, with edges in from nodes 0 and 1 and edges out to nodes 0 and
# 2. It also reduces node 6, which has no edge out, and node 7, which has no
# edge in.
REDUCIBLE_GRAPHS = [
    [
        {1: 1, 6: 1},
        {0: 1, 2: 1},
        {1: 1, 3: 1},
        {2: 1, 4: 1, 7: 1, 8: 1},
        {3: 1, 5: 1},
        {4: 1, 10: 1, 11: 1},
        {0: 1, 7: 1},
        {3: 1, 6: 1},
        {3: 1, 9: 1},
        {8: 1, 12: 1, 13: 1},
        {5: 1},
        {5: 1},
        {9: 1},
        {9: 1},
    ],
    [
        {1: 5, 2: 1},
        {0: 5, 2: 2, 3: 1},
        {0: 1, 1: 2, 3: 4, 4: 8},
        {1: 1, 2: 4, 4: 3, 5: 6},
        {2: 8, 3: 3},
        {3: 6},
    ],
    [
        {3: 5},
        {3: 5, 2: 3},
        {5: 2, 4: 3},
        {4: 1, 0: 5},
        {3: 1, 2: 3},
        {4: 4, 2: 2},
        {0: 3, 5: 5},
    ],
    [
        {1: 1, 3: 3, 5: float("inf")},
        {0: 1, 2: 1},
        {1: 1, 3: 40},
        {0: 3, 2: 40, 4: 1},
        {3: 1, 5: 1},
        {0: float("inf"), 4: 1},
    ],
    [
        {1: 10, 2: 10, 3: 10, 4: 10, 5: 1},
        {0: 10, 2: 10, 3: 10, 4: 10, 5: 2},
        {0: 10, 1: 10, 3: 10, 4: 10},
        {0: 10, 1: 10, 2: 10, 4: 10},
        {0: 10, 1: 10, 2: 10, 3: 10, 6: 1},
        {0: 3, 2: 1},
        {},
        {3: 1},
    ],
]


def _small_digraphs(max_nodes):
    # Every directed graph with up to max_nodes nodes, up to relabelling, with
    # unit weights
    graphs = []
    for n in range(1, max_nodes + 1):
        edges = list(itertools.permutations(range(n), 2))
        relabellings = list(itertools.permutations(range(n)))
        seen = set()
        for mask in range(1 << len(edges)):
            chosen = [edge for i, edge in enumerate(edges) if mask >> i & 1]
            key = min(
                tuple(sorted((p[a], p[b]) for a, b in chosen))
                for p in relabellings
            )
            if key not in seen:
                seen.add(key)
                graph = [dict() for _ in range(n)]
                for a, b in chosen:
                    graph[a][b] = 1
                graphs.append(graph)
    return graphs


def _family_graphs(rng):
    # One small random graph per kind of structure
    def build(
        n,
        edges,
        one_way=0.0,
        weight=lambda: rng.randint(1, 5),
        asymmetric=False,
    ):
        # With `asymmetric`, the two directions of a two-way edge have their own
        # weights, as the metric `elevation_gain` gives them
        graph = [dict() for _ in range(n)]
        for a, b in edges:
            graph[a][b] = weight()
            if rng.random() >= one_way:
                graph[b][a] = weight() if asymmetric else graph[a][b]
        return graph

    def tree(n, extra):
        order = rng.sample(range(n), n)
        edges = [(order[i], order[rng.randrange(i)]) for i in range(1, n)]
        return edges + [tuple(rng.sample(range(n), 2)) for _ in range(extra)]

    def ring(n, start=0):
        return [(start + i, start + (i + 1) % n) for i in range(n)]

    with_loops = build(8, tree(8, 2), 0.3)
    for u in rng.sample(range(8), 3):
        with_loops[u][u] = rng.choice([0, 1])
    n = rng.randint(15, 25)
    return [
        build(7, ring(7)),
        build(7, ring(7), one_way=1.0),
        build(8, ring(4) + ring(4, 4) + [(0, 4)], one_way=0.5),
        build(9, ring(3) + ring(3, 3) + ring(3, 6) + [(0, 3), (3, 6)], 0.5),
        build(12, [(i, i + 1) for i in range(11)], one_way=0.5),
        # Two components and an isolated node (5)
        build(10, tree(5, 1) + [(a + 6, b + 6) for a, b in tree(4, 0)], 0.3),
        with_loops,
        build(9, tree(9, 3), 0.3, weight=lambda: rng.choice([0, 1, 2])),
        build(9, tree(9, 3), 0.3, weight=lambda: rng.uniform(0.1, 10)),
        build(10, tree(10, 0), one_way=0.6),
        build(7, itertools.combinations(range(7), 2), one_way=0.3),
        build(7, [(0, i) for i in range(1, 7)], one_way=0.5),
        build(n, tree(n, n // 3), one_way=0.3),
        build(
            7, ring(7), weight=lambda: rng.choice([0, 1, 2]), asymmetric=True
        ),
        build(12, [(i, i + 1) for i in range(11)], 0.2, asymmetric=True),
        build(9, tree(9, 3), 0.3, asymmetric=True),
    ]


def _grid(width, height, one_way_probability, rng):
    # A grid of width by height nodes, with an edge between each pair of
    # neighbors. Each direction of an edge gets a random weight from 1 to 5. An
    # edge has one direction only with the probability `one_way_probability`.
    graph = [dict() for _ in range(width * height)]
    for u in range(width * height):
        right = [u + 1] if (u + 1) % width else []
        below = [u + width] if u + width < width * height else []
        for v in right + below:
            graph[u][v] = rng.randint(1, 5)
            if rng.random() >= one_way_probability:
                graph[v][u] = rng.randint(1, 5)
    return graph


def _fail_instead_of_looping(seconds):
    # A fault that makes a search loop fails the test instead of hanging it.
    # The looping thread keeps running until the test session ends (later tests
    # run slower, in that failure case only). A loop inside the C++ extension
    # is not stopped.
    def decorator(test):
        @functools.wraps(test)
        def wrapper(*args, **kwargs):
            outcome = []

            def run():
                try:
                    test(*args, **kwargs)
                    outcome.append(None)
                # Recorded here and raised again in the thread of the test
                except BaseException as error:  # noqa: BLE001
                    outcome.append(error)

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            thread.join(seconds)
            if thread.is_alive():
                pytest.fail(f"no result after {seconds} s: a search loops")
            if outcome[0] is not None:
                raise outcome[0]

        return wrapper

    return decorator


def _assert_stored_paths_are_valid(graph, g):
    # Every distance create_reduction() stores (reduced_graph[x][B], from a node
    # x to a non-reduced node B; reduced_inverse_graph[x][A], from a non-reduced
    # node A to x) is the length of an original path whose inner nodes, the
    # hidden nodes stored with it, are all reduced. Searches cannot see an edge
    # that crosses a non-reduced node: its length is right, but the reduced
    # graph grows.
    reduced = g.is_reduced

    def assert_path(path, length, boundary):
        assert not reduced[boundary] and path[0] != path[-1], path
        assert all(reduced[v] for v in path[1:-1]), path
        assert all(v in graph[u] for u, v in zip(path, path[1:])), path
        weight = sum(graph[u][v] for u, v in zip(path, path[1:]))
        assert weight == pytest.approx(length), path

    hidden = g.reduced_graph_connections
    for x, row in enumerate(g.reduced_graph):
        for b, length in row.items():
            assert_path([x, *(hidden[x] or {}).get(b, []), b], length, b)
    hidden = g.reduced_inverse_graph_connections
    for x, row in enumerate(g.reduced_inverse_graph):
        for a, length in row.items():
            assert_path([a, *(hidden[x] or {}).get(a, []), x], length, a)


# Raise locally for a longer run: each round adds one graph per structure.
_RANDOM_ROUNDS = 1

# Tests cannot prove that reduction is exact: the proof does not depend on the
# graph (every reduced edge is a shortest path through reduced nodes, every
# original path splits at non-reduced nodes into such segments) and assumes
# non-negative weights. The graphs below check that both implementations follow
# it: the fixed graphs above, every directed graph up to 4 nodes, and random
# graphs of the structures a network can contain (rings, one-way edges,
# separate components, self-loops, zero and real weights, dead ends, dense
# parts, long chains). A fault that affects a fraction p of such graphs is
# missed after N graphs with probability (1 - p) ** N.
CHECKED_GRAPHS = (
    REDUCIBLE_GRAPHS
    + _small_digraphs(4)
    + [
        graph
        for seed in range(_RANDOM_ROUNDS)
        for graph in _family_graphs(random.Random(seed))
    ]
)


# A graph with two metrics, hours and kg: each edge has one weight for each.
# Nodes 0, 1 and 7 are kept, and the other nodes are reduced. Four routes join
# node 0 to node 1:
#   - through node 2, with 1 hour and 5 kg;
#   - through node 3, with 2 hours and 3 kg;
#   - through node 4, with 3 hours and 4 kg;
#   - through nodes 5 and 6, with 6 hours and 1 kg.
# One reduction for both metrics keeps every route but the third one. So a graph
# that reads the kg takes another edge than a graph that reads the hours. The
# fourth route is a contracted edge with two hidden nodes. The edge from node 7
# to node 0 has an infinite length and 1 kg. It is closed for the hours and open
# for the kg, so the reduction keeps it.
TWO_METRIC_GRAPH = [
    {2: (0.5, 2), 3: (1, 1), 4: (1, 2), 5: (4, 0)},
    {2: (0.5, 3), 3: (1, 2), 4: (2, 2), 6: (1, 0), 7: (2, 1)},
    {0: (0.5, 2), 1: (0.5, 3)},
    {0: (1, 1), 1: (1, 2)},
    {0: (1, 2), 1: (2, 2)},
    {0: (4, 0), 6: (1, 1)},
    {5: (1, 1), 1: (1, 0)},
    {1: (2, 1), 8: (3, 0), 0: (float("inf"), 1)},
    {7: (3, 0)},
]
TWO_METRIC_REDUCED_NODES = bytes([0, 0, 1, 1, 1, 1, 1, 0, 1])
ROUTES_TO_THE_BOUNDARY_OF_EACH_BUILD = {
    "python": ["stored"],
    "cpp": ["stored", "searched"],
}

# A graph with negative weights and no cycle. The shortest route from node 0 to
# node 2 goes through node 1, with the length -4. A search of create_reduction()
# takes node 2 at -3 first, by the edge from node 0, then finds the shorter
# route.
NEGATIVE_WEIGHT_GRAPH = [{1: -1, 2: -3}, {2: -3}, {}, {}]

# The graphs with a negative weight that the general test checks, for each
# search that accepts a negative weight.
GRAPHS_WITH_A_NEGATIVE_WEIGHT = {
    "bellman_ford": [NEGATIVE_WEIGHT_GRAPH],
    "dijkstra_negative": [NEGATIVE_WEIGHT_GRAPH],
}

# In this graph, five nodes are joined to each other, both ways. `star_triangle`
# and `pass_through` keep them all.
_FIVE_KEPT_NODES = [{v: 1 for v in range(5) if v != u} for u in range(5)]

# Each reduction rule reduces nodes 0, 1 and 2, and the cycle 0, 1, 0 has the
# length -2.
CYCLE_OF_REDUCED_NODES = [{1: 1, 2: 2}, {0: -3, 3: 2}, {0: 2}, {1: 2}]

# Node 5 is reduced, and the cycle 0, 5, 0 has the length -2.
CYCLE_THROUGH_ONE_KEPT_NODE = [
    {**_FIVE_KEPT_NODES[0], 5: 1},
    *_FIVE_KEPT_NODES[1:],
    {0: -3},
]

# The cycle 0, 1, 0 has the length -2, and node 5 is reduced. `star_triangle`
# keeps the nodes 0 and 1 of the cycle. `star_mesh`, the default, reduces both,
# and create_reduction() then finds the cycle.
CYCLE_THROUGH_TWO_KEPT_NODES = [
    {**_FIVE_KEPT_NODES[0], 1: -3, 5: 1},
    *_FIVE_KEPT_NODES[1:],
    {0: 1},
]

# The cycle 3, 1, 6, 4, 7, 3 has the length -3. With chains of 1 node, a second
# level keeps nodes of this cycle. The removal of a beaten edge between them
# could break the cycle (`scgraph/cpp/src/graph_reduction.hpp`, BEATEN EDGES).
CYCLE_THROUGH_KEPT_NODES_OF_A_SECOND_LEVEL = [
    {1: 3, 4: 2, 7: -3},
    {6: 1, 7: 1},
    {0: 2, 1: 2, 6: -3},
    {0: 0, 1: -2},
    {2: -1, 3: 2, 7: -3},
    {2: 2},
    {3: 0, 4: -3, 5: 2},
    {3: 4},
]

# One pass of create_reduction(), or passes until nothing changes.
_ITERATIONS = [1, -1]

_REDUCTION_RULES = list(REDUCTION_RULES)

# The graphs of the general test have fewer than 30 nodes, so the default limit
# of 256 nodes of a chain cuts no chain. One graph in four is also reduced with
# a limit of 2 nodes. A kept node can then have two chains as neighbors. The
# other graphs would state the same requirement and double the time of the test.
# With this limit, the star-mesh test keeps 8 nodes of the first grid and 11 of
# the second. A second level then reduces the graph of these kept nodes
# (`Graph.create_reduction`), and keeps 5 and 7 nodes. The other graphs keep 7
# nodes or fewer, and 3 or fewer after a second level.
GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES = CHECKED_GRAPHS[::4] + [
    _grid(4, 4, 0.0, random.Random(0)),
    _grid(5, 4, 0.3, random.Random(1)),
]

# The cases of settings of create_reduction() that the general test checks,
# after the default settings: a name, the builds, the graphs and the settings.
# A reduction with two levels needs a small chain limit on these small graphs.
# With "searched", a reduction stores no routes to the boundary: a search then
# finds the routes of a reduced node inside its chain
# (scgraph/cpp/src/graph_reduction.hpp). The pure-Python build always stores
# them, so it has no such case.
_TWO_LEVELS = {"level_count": 2, "max_node_count_of_chain": 2}
# In this grid of 4 x 4 nodes, every edge has the weight 0. Its second level keeps
# 5 or 6 nodes, joined by edges of weight 0. The removal of the beaten edges of
# a second level must keep an edge that a route ties, or these nodes lose their
# routes (`scgraph/cpp/src/graph_reduction.hpp`, BEATEN EDGES).
GRID_OF_EDGES_OF_WEIGHT_0 = [
    {v: 0 for v in row} for row in _grid(4, 4, 0.0, random.Random(0))
]
SETTINGS_CASES = [
    (
        "two levels, stored",
        ("python", "cpp"),
        GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES + [GRID_OF_EDGES_OF_WEIGHT_0],
        {**_TWO_LEVELS, "routes_to_the_boundary": "stored"},
    ),
    (
        "searched",
        ("cpp",),
        CHECKED_GRAPHS,
        {"routes_to_the_boundary": "searched"},
    ),
    (
        "two levels, searched",
        ("cpp",),
        GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES[-2:],
        {**_TWO_LEVELS, "routes_to_the_boundary": "searched"},
    ),
    (
        "two levels, searched then stored",
        ("cpp",),
        GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES[-2:],
        {**_TWO_LEVELS, "routes_to_the_boundary": ["searched", "stored"]},
    ),
    (
        "three levels",
        ("python", "cpp"),
        GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES[-2:],
        {"level_count": 3, "max_node_count_of_chain": 2},
    ),
    (
        "automatic levels",
        ("python", "cpp"),
        GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES[-2:],
        {"level_count": "auto", "max_node_count_of_chain": 2},
    ),
]


# create_reduction() stores, for the searches, links that stand for paths
# through reduced nodes. Each stored link must be a real path of the original
# graph.
@pytest.mark.parametrize("iterations", _ITERATIONS)
@_fail_instead_of_looping(seconds=20)
def test_reduce_stores_only_paths_of_the_original_graph(
    build, graph_class, graph_reduction, iterations
):
    for graph, g, _, _ in _list_reduced_graphs(
        build, graph_class, graph_reduction, iterations, "dijkstra"
    ):
        _assert_stored_paths_are_valid(graph, g)


# A caller of a reduced graph still reads the original graph: its links, its
# inverse links, its rows with get() and its shortest path trees.
@pytest.mark.parametrize("iterations", _ITERATIONS)
@_fail_instead_of_looping(seconds=20)
def test_reduced_graph_still_shows_the_original_graph(graph_class, iterations):
    for graph in CHECKED_GRAPHS:
        inverse = [{} for _ in graph]
        for u, row in enumerate(graph):
            for v, w in row.items():
                inverse[v][u] = w
        reference = graph_class(deepcopy(graph))
        g = graph_class(deepcopy(graph))

        g.create_reduction(iterations)

        assert g.graph == graph
        assert g.inverse_graph == inverse
        # A GeoGraph subclass may keep its graph as a class attribute.
        holder = type("Holder", (), {"graph": g})
        assert [holder.graph.get(u) for u in range(len(graph))] == graph
        for origin in range(len(graph)):
            tree = g.get_shortest_path_tree(origin)
            assert tree == reference.get_shortest_path_tree(origin)


def test_get_on_a_reduced_graph_refuses_an_id_outside_the_graph(graph_class):
    g = graph_class([{1: 1.0}, {0: 1.0, 2: 1.0}, {1: 1.0}])
    g.create_reduction()

    with pytest.raises(ValueError, match="is not in this graph"):
        g.get(-1)


# A search on a reduced graph refuses a node id outside the graph, as a search
# on the graph before create_reduction() does. In the line of three nodes,
# create_reduction() hides node 1, and the id -2 would read node 1 from the end
# of a list.
@pytest.mark.parametrize("origin_id, destination_id", [(0, 99), (-2, 0)])
def test_a_search_on_a_reduced_graph_refuses_a_node_that_is_not_in_the_graph(
    graph_class, origin_id, destination_id
):
    g = graph_class([{1: 1.0}, {0: 1.0, 2: 1.0}, {1: 1.0}])
    g.create_reduction()

    with pytest.raises(ValueError, match="is not in this graph"):
        g.bidirectional_dijkstra(origin_id, destination_id)


# A search on a reduced graph refuses a list as an origin or a destination with
# TypeError, as a search on the graph before create_reduction() does.
@pytest.mark.parametrize("origin_id, destination_id", [([0], 2), (0, [2])])
def test_a_search_on_a_reduced_graph_refuses_a_list_of_nodes(
    graph_class, origin_id, destination_id
):
    g = graph_class([{1: 1.0}, {0: 1.0, 2: 1.0}, {1: 1.0}])
    g.create_reduction()

    with pytest.raises(TypeError):
        g.bidirectional_dijkstra(origin_id, destination_id)


# Only the searches read the reduced graph, through `search_graph`.
@pytest.mark.parametrize("iterations", _ITERATIONS)
@_fail_instead_of_looping(seconds=20)
def test_searches_on_a_reduced_graph_read_the_reduced_links(
    graph_class, iterations
):
    for graph in CHECKED_GRAPHS:
        g = graph_class(deepcopy(graph))

        g.create_reduction(iterations)

        assert g.search_graph == g.reduced_graph
        assert g.search_inverse_graph == g.reduced_inverse_graph


def _list_reduced_graphs(
    build, graph_class, graph_reduction, iterations, algorithm
):
    # The reduced graphs of the general test. Each comes with its graph as
    # dictionaries, with the search that gives the shortest lengths of this
    # graph, and with what an assertion that fails shows.
    for graph, reduction_rule in itertools.product(
        CHECKED_GRAPHS, _REDUCTION_RULES
    ):
        g = graph_class(deepcopy(graph))
        g.create_reduction(iterations, reduction_rule=reduction_rule)
        yield graph, g, "dijkstra", reduction_rule
    for graph, reduction_rule in itertools.product(
        GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES, _REDUCTION_RULES
    ):
        g = graph_class(deepcopy(graph))
        g.create_reduction(
            iterations,
            reduction_rule=reduction_rule,
            max_node_count_of_chain=2,
        )
        yield graph, g, "dijkstra", (reduction_rule, "chains of 2 nodes")
    for name, builds, graphs, settings in SETTINGS_CASES:
        for graph in graphs if build in builds else []:
            g = graph_class(deepcopy(graph))
            g.create_reduction(iterations, **settings)
            yield graph, g, "dijkstra", name
    # One reduction for two metrics, read by a graph of each metric. With the
    # C++ extension, the reduction can also search its routes to the boundary.
    for routes_to_the_boundary in ROUTES_TO_THE_BOUNDARY_OF_EACH_BUILD[build]:
        reduction = graph_reduction.build_graph_reduction(
            array(
                "i", itertools.accumulate(map(len, TWO_METRIC_GRAPH), initial=0)
            ),
            array("i", itertools.chain.from_iterable(TWO_METRIC_GRAPH)),
            [
                array(
                    "d",
                    [w[m] for row in TWO_METRIC_GRAPH for w in row.values()],
                )
                for m in range(2)
            ],
            TWO_METRIC_REDUCED_NODES,
            routes_to_the_boundary,
        )
        for metric_id in range(2):
            graph = [
                {v: weights[metric_id] for v, weights in row.items()}
                for row in TWO_METRIC_GRAPH
            ]
            g = graph_class(deepcopy(graph))
            g._reduce_with(reduction, metric_id)
            yield graph, g, "dijkstra", (
                f"metric {metric_id} of two",
                routes_to_the_boundary,
            )
    # A second level on one reduction for two metrics, as in a geograph. The
    # graph of the first metric runs the tests of the second level, and the
    # graph of the second metric takes its marks.
    grid = GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES[-1]
    grid_of_second_metric = [{v: 6 - w for v, w in row.items()} for row in grid]
    g = graph_class(deepcopy(grid))
    reduction = graph_reduction.build_graph_reduction(
        array("i", itertools.accumulate(map(len, grid), initial=0)),
        array("i", itertools.chain.from_iterable(grid)),
        [
            array("d", [w for row in graph for w in row.values()])
            for graph in (grid, grid_of_second_metric)
        ],
        bytes(g._mark_reduced_nodes(iterations, "star_mesh", 2)),
    )
    g._reduce_with(reduction, 0)
    g._add_second_level(iterations, 2, "stored", None)
    yield grid, g, "dijkstra", "second level, metric 0 of two"
    second_level_marks = g._get_second_level_marks()
    g = graph_class(deepcopy(grid_of_second_metric))
    g._reduce_with(reduction, 1)
    g._add_second_level_from_marks(second_level_marks, "stored", None)
    yield grid_of_second_metric, g, "dijkstra", "second level, metric 1 of two"
    # Dijkstra's algorithm does not accept a negative weight, so the shortest
    # lengths of these graphs come from bellman_ford
    for graph, reduction_rule in itertools.product(
        GRAPHS_WITH_A_NEGATIVE_WEIGHT.get(algorithm, []),
        _REDUCTION_RULES,
    ):
        g = graph_class(deepcopy(graph))
        g.create_reduction(iterations, reduction_rule=reduction_rule)
        yield graph, g, "bellman_ford", reduction_rule


@pytest.mark.parametrize(
    "algorithm",
    [
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "dijkstra_negative",
        "a_star",
        "bellman_ford",
        "bmssp",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
    ],
)
@pytest.mark.parametrize("iterations", _ITERATIONS)
# The slowest case takes about 0.7 s: 20 s leaves a margin for slow runners.
@_fail_instead_of_looping(seconds=20)
def test_reduced_graph_matches_unreduced_graph(
    build, graph_class, graph_reduction, iterations, algorithm
):
    # Every search on a reduced graph finds, for every pair, a path of the
    # original graph with the shortest length of the unreduced graph, for plain
    # node ids, start/exit distances (as GeoGraph passes them) and several
    # destinations
    for graph, g, reference_algorithm, reduction_rule in _list_reduced_graphs(
        build, graph_class, graph_reduction, iterations, algorithm
    ):
        # The keys of each dictionary of the reduced graphs are in ascending
        # order
        for row in [*g.reduced_graph, *g.reduced_inverse_graph]:
            assert list(row) == sorted(row), (reduction_rule, graph)
        reference = graph_class(deepcopy(graph))
        n = len(graph)
        for o in range(n):
            for d in range(n):
                # The first query from each origin has a start distance:
                # `cached_shortest_path` builds the tree of the origin with it.
                for origin, destination in (
                    ({o: 0.5}, {d: 0.25}),
                    (o, d),
                    (o, {d, (d + 1) % n}),
                    ({o: 0.5, (o + 1) % n: 1.5}, d),
                ):
                    case = (reduction_rule, graph, origin, destination)
                    try:
                        expected = getattr(reference, reference_algorithm)(
                            origin, destination
                        )
                    except PathNotFoundError:
                        with pytest.raises(PathNotFoundError):
                            getattr(g, algorithm)(origin, destination)
                        continue
                    result = getattr(g, algorithm)(origin, destination)
                    path = result["path"]
                    origins = origin if isinstance(origin, dict) else {origin}
                    targets = (
                        destination
                        if isinstance(destination, (dict, set))
                        else {destination}
                    )
                    assert path[0] in origins and path[-1] in targets, case
                    offsets = (
                        origin.get(path[0], 0)
                        if isinstance(origin, dict)
                        else 0
                    ) + (
                        destination.get(path[-1], 0)
                        if isinstance(destination, dict)
                        else 0
                    )
                    weight = sum(graph[u][v] for u, v in zip(path, path[1:]))
                    assert result["weight"] == pytest.approx(
                        expected["weight"]
                    ), case
                    assert weight + offsets == pytest.approx(
                        expected["weight"]
                    ), case


# In this graph of 34 nodes, an edge joins each node to every other node, both
# ways. Its second level keeps 32 nodes, so the hierarchies are built on the
# second level.
COMPLETE_GRAPH_OF_34_NODES = [
    {v: 1 + (u + v) % 3 for v in range(34) if v != u} for u in range(34)
]


@pytest.mark.parametrize("algorithm", ["contraction_hierarchy", "tnr"])
def test_a_hierarchy_on_the_second_level_finds_the_shortest_paths(
    graph_class, algorithm
):
    graph = COMPLETE_GRAPH_OF_34_NODES
    reference = graph_class(deepcopy(graph))
    g = graph_class(deepcopy(graph))
    g.create_reduction(**_TWO_LEVELS)
    for o in range(34):
        for d in range(34):
            result = getattr(g, algorithm)(o, d)
            path = result["path"]
            assert (path[0], path[-1]) == (o, d)
            assert (
                sum(graph[u][v] for u, v in zip(path, path[1:]))
                == result["weight"]
                == reference.dijkstra(o, d)["weight"]
            )


# With the C++ extension and routes_to_the_boundary="searched",
# create_reduction() omits the routes to the boundary. The row of a reduced node
# in the reduced graphs then comes from a search in its chain. The attributes
# reduced_graph_connections and reduced_inverse_graph_connections are the
# connections. They give the hidden nodes of each contracted edge. They come
# from a second reduction with routes to the boundary, which the graph builds
# from the same marks. In this graph, create_reduction() reduces nodes 0 and 1.
# The route from node 0 through node 1 to node 2 has an infinite weight. A route
# of infinite weight is closed, and no search takes it. The search in the chain
# ignores this route, as a query does. The stored routes keep it, with the
# weight infinity.
@needs_the_cpp_extension
def test_reduced_graphs_and_their_connections_are_the_same_without_routes_to_the_boundary():
    graph = [{0: 3, 1: 3}, {2: float("inf")}, {2: 3, 1: 2, 0: 1}]
    graph_without_routes_to_the_boundary = CppGraph(deepcopy(graph))
    graph_without_routes_to_the_boundary.create_reduction(
        routes_to_the_boundary="searched"
    )
    graph_with_routes_to_the_boundary = CppGraph(deepcopy(graph))
    graph_with_routes_to_the_boundary.create_reduction(
        routes_to_the_boundary="stored"
    )

    def read_attributes(graph):
        # read_attributes returns the edges of reduced_graph that are not
        # closed, the rows of reduced_inverse_graph, and the two attributes of
        # the connections.
        return [
            [
                {v: w for v, w in row.items() if w != float("inf")}
                for row in graph.reduced_graph
            ],
            list(graph.reduced_inverse_graph),
            graph.reduced_graph_connections,
            graph.reduced_inverse_graph_connections,
        ]

    assert graph_with_routes_to_the_boundary.is_reduced == [True, True, False]
    assert (
        graph_without_routes_to_the_boundary.reduction_level_statistics[0][
            "routes_to_the_boundary"
        ]
        == "searched"
    )
    assert read_attributes(graph_without_routes_to_the_boundary) == (
        read_attributes(graph_with_routes_to_the_boundary)
    )


# A search of create_reduction() on such a cycle would lower its distances
# without end.
@pytest.mark.parametrize(
    "graph",
    [CYCLE_OF_REDUCED_NODES, CYCLE_THROUGH_ONE_KEPT_NODE],
    ids=["reduced nodes only", "one kept node"],
)
@pytest.mark.parametrize("reduction_rule", _REDUCTION_RULES)
@_fail_instead_of_looping(seconds=20)
def test_reduce_refuses_a_cycle_of_negative_length(
    graph_class, graph, reduction_rule
):
    g = graph_class(deepcopy(graph))

    with pytest.raises(NegativeCycleError):
        g.create_reduction(reduction_rule=reduction_rule)


@pytest.mark.parametrize(
    "graph, settings",
    [
        (CYCLE_THROUGH_TWO_KEPT_NODES, {"reduction_rule": "star_triangle"}),
        (
            CYCLE_THROUGH_KEPT_NODES_OF_A_SECOND_LEVEL,
            {"level_count": 2, "max_node_count_of_chain": 1},
        ),
    ],
    ids=["two kept nodes", "kept nodes of a second level"],
)
def test_a_cycle_of_negative_length_through_kept_nodes_stays_after_a_reduction(
    graph_class, graph, settings
):
    g = graph_class(deepcopy(graph))
    g.create_reduction(**settings)

    with pytest.raises(NegativeCycleError):
        g.bellman_ford(3, 0)


# With weight_only=True, tnr reads its table of distances and builds no path.
@pytest.mark.parametrize("iterations", _ITERATIONS)
@_fail_instead_of_looping(seconds=20)
def test_tnr_weight_only_on_a_reduced_graph_gives_the_shortest_weight(
    graph_class, iterations
):
    for graph in CHECKED_GRAPHS:
        reference = graph_class(deepcopy(graph))
        g = graph_class(deepcopy(graph))
        g.create_reduction(iterations)
        n = len(graph)
        for o in range(n):
            for d in range(n):
                for origin, destination in (
                    (o, d),
                    ({o: 0.5}, {d: 0.25}),
                    (o, {d, (d + 1) % n}),
                ):
                    try:
                        expected = reference.dijkstra(origin, destination)
                    except PathNotFoundError:
                        with pytest.raises(PathNotFoundError):
                            g.tnr(origin, destination, weight_only=True)
                        continue
                    result = g.tnr(origin, destination, weight_only=True)
                    assert result["weight"] == pytest.approx(
                        expected["weight"]
                    ), (graph, origin, destination)


# cached_shortest_path keeps the tree of each origin that it searched from,
# reduced origins included: distance matrices reuse these trees. A query inside
# one chain needs no tree. In both builds, the cached tree is the tree of the
# reduced graph: the distances of the original graph on the nodes kept, and inf
# on the reduced nodes. After set_cache() takes these trees back, the queries
# give the same paths.
@pytest.mark.parametrize("iterations", _ITERATIONS)
@_fail_instead_of_looping(seconds=20)
def test_cached_shortest_path_keeps_the_tree_of_each_origin_searched(
    graph_class, iterations
):
    for graph in CHECKED_GRAPHS:
        reference = graph_class(deepcopy(graph))
        g = graph_class(deepcopy(graph))
        g.create_reduction(iterations)
        searched_origins = set()
        results = {}
        for o in range(len(graph)):
            for d in range(len(graph)):
                try:
                    results[o, d] = g.cached_shortest_path(o, d)
                except PathNotFoundError:
                    continue  # not connected in the original graph
                if not g.is_same_chain(o, d):
                    searched_origins.add(o)
        cache = g.get_cache()
        for o in searched_origins:
            full = reference.get_shortest_path_tree(o)["distance_matrix"]
            expected = [
                d if v == o or not g.is_reduced[v] else float("inf")
                for v, d in enumerate(full)
            ]
            assert cache[o]["distance_matrix"] == pytest.approx(expected), graph
        g.set_cache(cache)
        after = {pair: g.cached_shortest_path(*pair) for pair in results}
        assert after == results, graph


# On a reduction of two levels, the cached tree holds the nodes that the last
# level keeps. The grid of 4 x 4 nodes of GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES keeps 5
# nodes at its second level, and its node 0 is reduced. So the tree of node 0
# holds 6 distances, each the distance of the graph without reduction.
def test_cached_tree_on_two_levels_holds_the_distances_of_the_graph(
    graph_class,
):
    grid = GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES[-2]
    reference = graph_class(deepcopy(grid))
    g = graph_class(deepcopy(grid))
    g.create_reduction(**_TWO_LEVELS)

    g.cached_shortest_path(0, 15)

    tree = g.get_cache()[0]["distance_matrix"]
    full = reference.get_shortest_path_tree(0)["distance_matrix"]
    reached = {v: d for v, d in enumerate(tree) if d < float("inf")}
    assert len(reached) == 6
    assert reached == pytest.approx({v: full[v] for v in reached})


# get_weight_matrix on a geograph with several levels gives the matrix of the
# geograph without reduction. Each node is a point, so some pairs are in one
# chain, and on a higher level the entries of several points are in one chain.
# In the second grid, an edge is one-way with the probability 0.3, so some pairs
# have no route: their distance is None. The nodes follow turn restrictions.
# With junctions of 2 nodes, nodes 0 and 1 are one junction, nodes 2 and 3 are
# another, and so on: a route to a point may end at either node of its junction.
@pytest.mark.filterwarnings("ignore:.*have no route between them")
@pytest.mark.parametrize("node_count_of_junction", [1, 2])
@pytest.mark.parametrize("level_count", [2, 3])
@pytest.mark.parametrize("graph", GRAPHS_CHECKED_WITH_CHAINS_OF_2_NODES[-2:])
def test_distance_matrix_on_levels_matches_the_unreduced_matrix(
    graph, level_count, node_count_of_junction
):
    nodes = [[(i // 4) * 0.1, (i % 4) * 0.1] for i in range(len(graph))]
    points = [{"latitude": a, "longitude": b} for a, b in nodes]
    arguments_for_junctions = {
        "external_node_ids": [
            i // node_count_of_junction for i in range(len(graph))
        ],
        "node_mode_table": [{"name": None, "has_turn_restrictions": True}],
    }
    unreduced = GeoGraph(
        graph=deepcopy(graph), nodes=nodes, **arguments_for_junctions
    )
    unreduced.remove_reduction()
    reduced = GeoGraph(
        graph=deepcopy(graph), nodes=nodes, **arguments_for_junctions
    )
    reduced.create_reduction(level_count=level_count, max_node_count_of_chain=2)

    matrix = reduced.get_weight_matrix(points)

    assert matrix == [
        pytest.approx(row) for row in unreduced.get_weight_matrix(points)
    ]


# The cached tree of a reduced origin holds the distance 0 for this origin, in
# the two forms of a reduction: with and without the routes to the boundary.
# The four nodes are in a line, 0-1-2-3, with edges of length 1 both ways. With
# chains of 1 node, nodes 0 and 2 are reduced.
@needs_the_cpp_extension
@pytest.mark.parametrize("routes_to_the_boundary", ["stored", "searched"])
def test_cached_tree_of_a_reduced_origin_holds_the_distance_of_the_origin(
    routes_to_the_boundary,
):
    g = CppGraph([{1: 1}, {0: 1, 2: 1}, {1: 1, 3: 1}, {2: 1}])
    g.create_reduction(
        max_node_count_of_chain=1, routes_to_the_boundary=routes_to_the_boundary
    )

    g.cached_shortest_path(2, 3)

    assert g.get_cache()[2]["distance_matrix"] == [float("inf"), 1, 0, 1]


def test_reduced_cached_shortest_path_ignores_the_trees_that_set_cache_gives(
    graph_class,
):
    g = graph_class([{1: 10.0}, {0: 10.0, 2: 10.0}, {1: 10.0}])
    g.create_reduction(max_node_count_of_chain=1)
    saved_cache = [
        {
            "origin_id": 0,
            "predecessors": [-1, 0, 1],
            "distance_matrix": [0.0, 111.0, 222.0],
        },
        0,
        0,
    ]

    g.set_cache(saved_cache)

    assert g.cached_shortest_path(0, 2)["weight"] == pytest.approx(20.0)


if __name__ == "__main__":
    test_reduction_consistency()
