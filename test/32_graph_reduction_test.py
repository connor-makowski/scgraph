import gc
from scgraph import Graph


def test_graph_reduction():
    # Simple chain graph
    # 0 (non-reduced) -> 1 (reduced) -> 2 (reduced) -> 3 (non-reduced)
    g_data = [
        {1: 5},  # 0: non-reduced
        {2: 10},  # 1: reduced (1 outflow)
        {3: 3},  # 2: reduced (1 outflow)
        {},  # 3: non-reduced
    ]
    g = Graph(g_data)
    g.create_reduction(reduction_rule="pass_through")
    assert g.is_reduced == [False, True, True, False]
    assert g.reduced_graph[0] == {3: 18.0}
    assert g.reduced_graph_connections[0] == {3: [1, 2]}

    # Verify routing outputs match
    p_orig = 18.0
    for algo in ["dijkstra", "dijkstra_buckets", "a_star", "bellman_ford"]:
        fn = getattr(g, algo)
        res = fn(0, 3)
        assert abs(res["length"] - p_orig) < 1e-5
        assert res["path"] == [0, 1, 2, 3]


def test_graph_reduction_endpoints():
    g_data = [
        {1: 5},
        {2: 10},
        {3: 3},
        {},
    ]
    g = Graph(g_data)
    g.create_reduction()

    # 1 is reduced origin node
    res1 = g.dijkstra(1, 3)
    assert res1["length"] == 13.0
    assert res1["path"] == [1, 2, 3]

    # 2 is reduced destination node
    res2 = g.dijkstra(0, 2)
    assert res2["length"] == 15.0
    assert res2["path"] == [0, 1, 2]


def test_split_rejoin_path():
    # Graph split at 1 and rejoin at 4
    g_data = [
        {1: 1},
        {2: 1, 3: 2},
        {4: 1},
        {4: 2},
        {5: 1},
        {},
    ]
    g = Graph(g_data)
    g.create_reduction()

    # If origin is 0 and destination is 5, it should use the shorter path via 2
    res_0_5 = g.dijkstra(0, 5)
    assert res_0_5["length"] == 4.0
    assert res_0_5["path"] == [0, 1, 2, 4, 5]

    # If origin is 0 and destination is 3, it should go 0, 1, 3
    res_0_3 = g.dijkstra(0, 3)
    assert res_0_3["length"] == 3.0
    assert res_0_3["path"] == [0, 1, 3]


def test_reduction_cache_clearing():
    g_data = [
        {1: 5},
        {2: 10},
        {3: 3},
        {},
    ]
    g = Graph(g_data)
    g.create_reduction()
    assert getattr(g, "reduced_graph", None) is not None
    g.add_edge(0, 3, 50)
    assert getattr(g, "reduced_graph", None) is None


def test_a_reduced_graph_returns_the_paths_of_the_graph(us_freeway):
    # A graph of its own: the shared geograph stays as it is
    graph = Graph([dict(row) for row in us_freeway.graph])

    # Pick 5 different origins
    origins = [0, 1000, 5000, 10000, 11000]
    pairs = []

    for idx, org in enumerate(origins):
        tree = graph.get_shortest_path_tree(org)
        dists = tree["distance_matrix"]
        valid = [i for i, d in enumerate(dists) if 0 < d < float("inf")]
        # Use different fractions to ensure unique destinations
        fraction = [4, 3, 2, 5, 8][idx]
        dest = valid[len(valid) * (fraction - 1) // fraction]
        pairs.append((org, dest))
    orig_results = [graph.dijkstra(org, dest) for org, dest in pairs]

    graph.create_reduction()

    for (org, dest), p_orig in zip(pairs, orig_results):
        p_red = graph.dijkstra(org, dest)
        assert abs(p_orig["length"] - p_red["length"]) < 1e-5
        assert p_orig["path"] == p_red["path"]


# The pure-Python create_reduction() stops the garbage collector while it works.
# Afterwards the collector must run again if it ran before. It must stay
# stopped if the caller had stopped it.
def test_reduce_leaves_garbage_collection_enabled(graph_class):
    graph = graph_class([{1: 1}, {0: 1, 2: 1}, {1: 1}])
    graph.create_reduction(-1)
    assert gc.isenabled()


def test_reduce_leaves_garbage_collection_disabled(graph_class):
    graph = graph_class([{1: 1}, {0: 1, 2: 1}, {1: 1}])
    gc.disable()
    try:
        graph.create_reduction(-1)
        assert not gc.isenabled()
    finally:
        gc.enable()


if __name__ == "__main__":
    test_graph_reduction()
    test_graph_reduction_endpoints()
    test_split_rejoin_path()
    test_reduction_cache_clearing()
