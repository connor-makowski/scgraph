from array import array

from helpers import cpp_graph_reduction, needs_the_cpp_extension
from scgraph.helpers import graph_reduction as python_graph_reduction

# The example of scgraph/cpp/src/graph_reduction.hpp: five nodes and six one-way
# edges, with two metrics, hours and kg. Nodes 0 and 1 are kept. Three routes
# join node 0 to node 1: through node 2 (1 hour, 5 kg), through node 3
# (2 hours, 3 kg) and through node 4 (3 hours, 4 kg).
_NODE_FIRST_EDGE_IDS = array("i", [0, 3, 3, 4, 5, 6])
_EDGE_DESTINATION_NODE_IDS = array("i", [2, 3, 4, 1, 1, 1])
_HOURS = array("d", [0.5, 1, 1, 0.5, 1, 2])
_KG = array("d", [2, 1, 2, 3, 2, 2])
_NODE_IS_REDUCED = bytes([0, 0, 1, 1, 1])

_ARRAYS = [
    "node_is_reduced",
    "node_chain_ids",
    "node_first_edge_ids",
    "edge_destination_node_ids",
    "edge_nearest_hidden_node_ids",
    "edge_next_expanded_edge_ids",
    "inverse_node_first_edge_ids",
    "inverse_edge_destination_node_ids",
    "inverse_edge_nearest_hidden_node_ids",
    "inverse_edge_next_expanded_edge_ids",
]
_NUMBERS = [
    "kept_node_count",
    "chain_count",
    "largest_finite_weights",
    "median_finite_weights",
]


def _get_values(reduction):
    # Every array and every number of a reduction, as the arguments of the
    # constructor of a reduction
    values = {name: getattr(reduction, name) for name in _ARRAYS + _NUMBERS}
    for name in ("weights_of_metrics", "inverse_weights_of_metrics"):
        values[name] = list(getattr(reduction, name))
    return values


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


def test_a_graph_reads_a_reduction_created_from_buffers(
    graph_class, graph_reduction
):
    built = graph_reduction.build_graph_reduction(
        _NODE_FIRST_EDGE_IDS,
        _EDGE_DESTINATION_NODE_IDS,
        [_HOURS, _KG],
        _NODE_IS_REDUCED,
    )
    graph = graph_class._from_edge_arrays(
        _NODE_FIRST_EDGE_IDS, _EDGE_DESTINATION_NODE_IDS, _KG
    )

    graph._reduce_with(graph_reduction.GraphReduction(**_get_values(built)), 1)

    assert graph.dijkstra(0, 1) == {"path": [0, 3, 1], "length": 3}


@needs_the_cpp_extension
def test_both_builds_give_the_same_arrays_of_a_reduction():
    arguments = (
        _NODE_FIRST_EDGE_IDS,
        _EDGE_DESTINATION_NODE_IDS,
        [_HOURS, _KG, _HOURS],
        _NODE_IS_REDUCED,
    )
    cpp_values = _get_values(
        cpp_graph_reduction.build_graph_reduction(*arguments)
    )
    python_values = _get_values(
        python_graph_reduction.build_graph_reduction(*arguments)
    )

    # A memoryview compares its values, and a list of them does the same
    assert cpp_values == python_values
