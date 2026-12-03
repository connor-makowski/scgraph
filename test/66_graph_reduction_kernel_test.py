from array import array
from operator import add

# The example of scgraph/cpp/src/graph_reduction.hpp: five nodes and six one-way
# edges, with two metrics, hours and kg. Nodes 0 and 1 are kept. Three routes
# join node 0 to node 1: through node 2 (1 hour, 5 kg), through node 3
# (2 hours, 3 kg) and through node 4 (3 hours, 4 kg).
_NODE_FIRST_EDGE_IDS = array("i", [0, 3, 3, 4, 5, 6])
_EDGE_DESTINATION_NODE_IDS = array("i", [2, 3, 4, 1, 1, 1])
_HOURS = array("d", [0.5, 1, 1, 0.5, 1, 2])
_KG = array("d", [2, 1, 2, 3, 2, 2])
_NODE_IS_REDUCED = bytes([0, 0, 1, 1, 1])


def test_a_row_holds_each_route_that_no_other_route_dominates(graph_reduction):
    reduction = graph_reduction.build_graph_reduction(
        _NODE_FIRST_EDGE_IDS,
        _EDGE_DESTINATION_NODE_IDS,
        [_HOURS, _KG],
        _NODE_IS_REDUCED,
    )

    # The row of node 0 holds the routes through nodes 2 and 3, in the order of
    # their hours. The route through node 4 has more hours and more kg than the
    # route through node 3. The rows of nodes 2, 3 and 4 hold one edge each.
    assert list(reduction.node_first_edge_ids) == [0, 2, 2, 3, 4, 5]
    assert list(reduction.edge_destination_node_ids) == [1, 1, 1, 1, 1]
    assert list(reduction.weights_of_metrics[0]) == [1, 2, 0.5, 1, 2]
    assert list(reduction.weights_of_metrics[1]) == [5, 3, 3, 2, 2]
    assert list(reduction.edge_nearest_hidden_node_ids) == [2, 3, -1, -1, -1]
    assert list(reduction.edge_next_expanded_edge_ids) == [2, 3, -1, -1, -1]


def test_a_row_keeps_one_edge_when_a_negative_weight_shortens_a_route(
    graph_reduction,
):
    # Three edges: from node 0 to node 1 (-1), from node 0 to node 2 (-3) and
    # from node 1 to node 2 (-3). Node 1 is reduced. The search from node 2
    # takes node 0 at -3, by the edge to node 2, then at -4, through node 1.
    reduction = graph_reduction.build_graph_reduction(
        array("i", [0, 2, 3, 3]),
        array("i", [1, 2, 2]),
        [array("d", [-1, -3, -3])],
        bytes([0, 1, 0]),
    )

    assert list(reduction.node_first_edge_ids) == [0, 1, 2, 2]
    assert list(reduction.edge_destination_node_ids) == [2, 2]
    assert list(reduction.weights_of_metrics[0]) == [-4, -3]
    assert list(reduction.edge_nearest_hidden_node_ids) == [1, -1]


def test_a_graph_reads_a_reduction_with_the_weights_of_a_sum(
    graph_class, graph_reduction
):
    # The sum of the hours and the kg: the route through node 3 has the
    # smallest sum, 2 + 3
    reduction = graph_reduction.build_graph_reduction(
        _NODE_FIRST_EDGE_IDS,
        _EDGE_DESTINATION_NODE_IDS,
        [_HOURS, _KG],
        _NODE_IS_REDUCED,
    )
    graph = graph_class([{2: 2.5, 3: 2, 4: 3}, {}, {1: 3.5}, {1: 3}, {1: 4}])

    graph._reduce_with(
        reduction.with_metric_weights(
            array("d", map(add, *reduction.weights_of_metrics)),
            array("d", map(add, *reduction.inverse_weights_of_metrics)),
        ),
        0,
    )

    assert graph.dijkstra(0, 1) == {"path": [0, 3, 1], "length": 5}


def _row_pairs(first_edge_ids, dest_ids, weights, node_id):
    return {
        dest_ids[edge_id]: weights[edge_id]
        for edge_id in range(
            first_edge_ids[node_id], first_edge_ids[node_id + 1]
        )
    }


def test_witness_pruning_drops_strictly_dominated_kept_edge_from_both_graphs(
    graph_reduction,
):
    # Kept nodes 0, 1, 2: edge 0 -> 2 (10) is strictly beaten by 0 -> 1 -> 2 (7).
    reduction = graph_reduction.build_graph_reduction(
        array("i", [0, 2, 3, 3]),
        array("i", [1, 2, 2]),
        [array("d", [3.0, 10.0, 4.0])],
        bytes([0, 0, 0]),
    )

    assert _row_pairs(
        reduction.node_first_edge_ids,
        reduction.edge_destination_node_ids,
        reduction.weights_of_metrics[0],
        0,
    ) == {1: 3.0}
    assert _row_pairs(
        reduction.inverse_node_first_edge_ids,
        reduction.inverse_edge_destination_node_ids,
        reduction.inverse_weights_of_metrics[0],
        2,
    ) == {1: 4.0}


def test_witness_pruning_keeps_equal_weight_tie(graph_reduction):
    # Kept nodes 0, 1, 2: edge 0 -> 2 (7) ties 0 -> 1 -> 2 (3 + 4 = 7), so it stays.
    reduction = graph_reduction.build_graph_reduction(
        array("i", [0, 2, 3, 3]),
        array("i", [1, 2, 2]),
        [array("d", [3.0, 7.0, 4.0])],
        bytes([0, 0, 0]),
    )

    assert _row_pairs(
        reduction.node_first_edge_ids,
        reduction.edge_destination_node_ids,
        reduction.weights_of_metrics[0],
        0,
    ) == {1: 3.0, 2: 7.0}


def test_witness_pruning_keeps_zero_weight_triangle(graph_reduction):
    # A zero-weight triangle among kept nodes 0, 1, 2 keeps every edge.
    reduction = graph_reduction.build_graph_reduction(
        array("i", [0, 2, 4, 6]),
        array("i", [1, 2, 0, 2, 0, 1]),
        [array("d", [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])],
        bytes([0, 0, 0]),
    )

    assert list(reduction.edge_destination_node_ids) == [1, 2, 0, 2, 0, 1]
    assert list(reduction.inverse_edge_destination_node_ids) == [
        1,
        2,
        0,
        2,
        0,
        1,
    ]


def test_witness_pruning_never_prunes_rows_of_reduced_nodes(graph_reduction):
    # Node 0 is reduced; nodes 1 and 2 are kept. Even though 0 -> 1 -> 2 (7)
    # beats 0 -> 2 (10), node 0's row keeps both kept outlets.
    reduction = graph_reduction.build_graph_reduction(
        array("i", [0, 2, 3, 3]),
        array("i", [1, 2, 2]),
        [array("d", [3.0, 10.0, 4.0])],
        bytes([1, 0, 0]),
    )

    assert _row_pairs(
        reduction.node_first_edge_ids,
        reduction.edge_destination_node_ids,
        reduction.weights_of_metrics[0],
        0,
    ) == {1: 3.0, 2: 10.0}


def test_witness_pruning_skips_graph_with_negative_weight(graph_reduction):
    # Kept nodes 0, 1, 2 with a negative edge weight skip pruning.
    reduction = graph_reduction.build_graph_reduction(
        array("i", [0, 2, 3, 3]),
        array("i", [1, 2, 2]),
        [array("d", [-1.0, 10.0, 2.0])],
        bytes([0, 0, 0]),
    )

    assert _row_pairs(
        reduction.node_first_edge_ids,
        reduction.edge_destination_node_ids,
        reduction.weights_of_metrics[0],
        0,
    ) == {1: -1.0, 2: 10.0}


def test_witness_pruning_skips_kept_node_above_degree_64(graph_reduction):
    # Kept node 0 has 65 outgoing edges (above the 64 cap), so 0 -> 2 (10) stays
    # even though 0 -> 1 -> 2 has length 2.
    dests = list(range(1, 66)) + [2]
    weights = [1.0, 10.0] + [5.0] * 63 + [1.0]
    first = [0, 65, 66] + [66] * 64
    reduction = graph_reduction.build_graph_reduction(
        array("i", first),
        array("i", dests),
        [array("d", weights)],
        bytes([0] * 66),
    )

    row0 = _row_pairs(
        reduction.node_first_edge_ids,
        reduction.edge_destination_node_ids,
        reduction.weights_of_metrics[0],
        0,
    )
    assert row0[2] == 10.0
