import pytest
from scgraph.search.graph import Graph as PyGraph
from scgraph.search.graph_utils import normalize_node_input
from heapq import heapify, heappop, heappush


def _build_test_graph():
    # Chain A: 0 - 1 - 2 - 3 (pass-throughs: 1, 2)
    # Chain B: 3 - 4 - 5 - 6 (pass-throughs: 4, 5)
    # Junction: 3 (with leaf 7)
    # Leaf: 6
    return [
        {1: 2.0},  # 0
        {0: 2.0, 2: 3.0},  # 1 (pass-through)
        {1: 3.0, 3: 4.0},  # 2 (pass-through)
        {2: 4.0, 4: 1.5, 7: 1.0},  # 3 (junction)
        {3: 1.5, 5: 2.5},  # 4 (pass-through)
        {4: 2.5, 6: 1.0},  # 5 (pass-through)
        {5: 1.0},  # 6
        {3: 1.0},  # 7: leaf on the junction, so that 3 stays a kept node
    ]


def _tree(graph, ends):
    """Dijkstra from every entry of ends (a node id, or node id -> start distance, as the
    decorator passes them): distances and predecessors."""
    dist, pred = [float("inf")] * len(graph), [-1] * len(graph)
    heap = [(d, n) for n, d in normalize_node_input(ends).items()]
    for d, n in heap:
        dist[n] = d
    heapify(heap)
    while heap:
        d, u = heappop(heap)
        if d > dist[u]:
            continue
        for v, w in graph[u].items():
            if d + w < dist[v]:
                dist[v], pred[v] = d + w, u
                heappush(heap, (d + w, v))
    return dist, pred


def _walk(pred, node):
    path = []
    while node != -1:
        path.append(node)
        node = pred[node]
    return path


# Custom algorithms written as the guides show: they read search_graph and
# search_inverse_graph, and accept dicts of nodes with distances
@PyGraph.algorithm
def _custom(self, origin_id, destination_id):
    dist, pred = _tree(self.search_graph, origin_id)
    targets = normalize_node_input(destination_id)
    end = min(targets, key=lambda t: dist[t] + targets[t])
    return {"path": _walk(pred, end)[::-1], "weight": dist[end] + targets[end]}


@PyGraph.algorithm(bidirectional=True)
def _custom_bidirectional(self, origin_id, destination_id):
    forward, forward_pred = _tree(self.search_graph, origin_id)
    backward, backward_pred = _tree(self.search_inverse_graph, destination_id)
    meet = min(range(len(forward)), key=lambda v: forward[v] + backward[v])
    return {
        "path": _walk(forward_pred, meet)[::-1]
        + _walk(backward_pred, meet)[1:],
        "weight": forward[meet] + backward[meet],
    }


@pytest.mark.parametrize("algorithm", [_custom, _custom_bidirectional])
def test_custom_algorithm_decorator(graph_class, algorithm):
    g = graph_class(_build_test_graph())
    across = {"path": [1, 2, 3, 4, 5], "weight": pytest.approx(11.0)}
    assert algorithm(g, 1, 5) == across
    g.create_reduction()
    assert algorithm(g, 1, 2) == {"path": [1, 2], "weight": pytest.approx(3.0)}
    assert algorithm(g, 1, 5) == across  # from one chain to another, through 3


# A grid of 5 rows of 5 nodes, with an edge of weight 1 between two neighbors
# in both directions. With chains of 2 nodes, the grid gets three levels. A
# route between two opposite corners has 8 edges.
@pytest.mark.parametrize("algorithm", [_custom, _custom_bidirectional])
def test_custom_algorithm_runs_on_three_levels(graph_class, algorithm):
    # A neighbor is in the same row or in the same column.
    grid = [
        {
            v: 1
            for v in (u - 5, u - 1, u + 1, u + 5)
            if 0 <= v < 25 and (v // 5 == u // 5 or v % 5 == u % 5)
        }
        for u in range(25)
    ]
    g = graph_class(grid)
    g.create_reduction(level_count=3, max_node_count_of_chain=2)

    assert algorithm(g, 0, 24)["weight"] == 8


# A user algorithm may take no origin: scgraph passes its arguments on, also
# after create_reduction().
@PyGraph.algorithm
def _count_nodes(self, origin_id=None, destination_id=None):
    return {"path": [], "weight": len(self.search_graph)}


def test_custom_algorithm_without_an_origin_runs_on_a_reduced_graph(
    graph_class,
):
    g = graph_class(_build_test_graph())
    g.create_reduction()

    assert _count_nodes(g)["weight"] == 8


def test_registered_algorithm(graph_class):
    @graph_class.algorithm(name="my_plugin_algo")
    def my_plugin(self, origin_id: int, destination_id: int) -> dict:
        return self.dijkstra(origin_id, destination_id)

    g = graph_class(_build_test_graph())
    assert hasattr(g, "my_plugin_algo")
    res = g.my_plugin_algo(0, 6)
    assert abs(res["weight"] - 14.0) < 1e-6
    assert res["path"] == [0, 1, 2, 3, 4, 5, 6]

    g.create_reduction()
    res_red = g.my_plugin_algo(1, 5)
    assert abs(res_red["weight"] - 11.0) < 1e-6
    assert res_red["path"] == [1, 2, 3, 4, 5]


def test_a_registered_algorithm_cannot_take_a_built_in_name(graph_class):
    def my_dijkstra(self, origin_id, destination_id):
        return {"path": [], "weight": 0.0}

    with pytest.raises(ValueError, match="not 'dijkstra'"):
        graph_class.algorithm(name="dijkstra")(my_dijkstra)


def test_a_name_registered_again_uses_the_new_function(graph_class):
    # A notebook cell that registers an algorithm can run twice
    @graph_class.algorithm(name="first_then_second")
    def first(self, origin_id, destination_id):
        return {"path": [], "weight": 1.0}

    @graph_class.algorithm(name="first_then_second")
    def second(self, origin_id, destination_id):
        return {"path": [], "weight": 2.0}

    graph = graph_class(_build_test_graph())

    assert graph.first_then_second(0, 6)["weight"] == 2.0
