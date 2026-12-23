import pytest

from helpers import assert_result


def test_bmssp_marnet_0_5(marnet):
    graph = marnet.graph_object
    assert_result(graph.bmssp(0, 5), graph.dijkstra(0, 5))


def test_bmssp_marnet_100_7999(marnet):
    graph = marnet.graph_object
    assert_result(graph.bmssp(100, 7999), graph.dijkstra(100, 7999))


def test_bmssp_marnet_4022_8342(marnet):
    graph = marnet.graph_object
    assert_result(graph.bmssp(4022, 8342), graph.dijkstra(4022, 8342))


def test_bmssp_us_freeway_0_5(us_freeway):
    graph = us_freeway.graph_object
    assert_result(graph.bmssp(0, 5), graph.dijkstra(0, 5))


def test_bmssp_us_freeway_4022_8342(us_freeway):
    graph = us_freeway.graph_object
    assert_result(graph.bmssp(4022, 8342), graph.dijkstra(4022, 8342))


def test_bmssp_refuses_a_weight_that_bmsspy_cannot_count(graph_class):
    graph = graph_class([{1: 1e300}, {}])

    with pytest.raises(ValueError, match="very large weight"):
        graph.bmssp(0, 1)


def test_bmssp_refuses_a_start_distance_that_bmsspy_cannot_count(graph_class):
    # The two origin nodes 0 and 1 have an edge to the node 2. bmsspy counts up
    # to 9.2e12, and the shortest distance is 9e12 + 1e12 = 1e13.
    graph = graph_class([{2: 1e12}, {2: 1e12}, {}])

    with pytest.raises(ValueError, match="very large weight"):
        graph.bmssp({0: 9e12, 1: 9e12}, 2)
