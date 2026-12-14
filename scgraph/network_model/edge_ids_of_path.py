"""
Pure-Python version of the C++ `find_edge_ids_of_path`, with the same results and the
same error. This module is internal. `scgraph/cpp/src/edge_ids_of_path.hpp` explains
the function. Read it first.
"""

from array import array

from scgraph.network_model.edge_classes import find_edge_id


def find_edge_ids_of_path(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    path: list[int],
) -> list[int]:
    """Return the id of the edge between each two consecutive nodes of a path.

    Args:
        node_first_edge_ids: The id of the first edge of each node, then the count
            of the edges.
        edge_destination_node_ids: The destination of each edge.
        path: The node ids of the path, in its order.

    Returns:
        The edge ids along the path, in its order.

    Raises:
        ValueError: The network has no edge between two consecutive nodes of the
            path, or a node id is not in the network.
    """
    edge_ids = []
    for origin_id, destination_id in zip(path, path[1:]):
        edge_id = find_edge_id(
            node_first_edge_ids,
            edge_destination_node_ids,
            origin_id,
            destination_id,
        )
        if edge_id is None:
            raise ValueError(
                f"The geograph has no edge from node {origin_id} to node "
                f"{destination_id}"
            )
        edge_ids.append(edge_id)
    return edge_ids
