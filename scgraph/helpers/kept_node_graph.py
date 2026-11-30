"""
Pure-Python version of the C++ kernels `build_kept_node_graph` and
`find_pareto_paths_on_reduction`: every Pareto path of a reduced geograph, from
a search on the kept nodes of its reduction. This module is internal.
`scgraph/cpp/src/kept_node_graph.hpp` explains the graph of the kept nodes, the
steps of a query and why the result is right, with an example. Read it first.
A parallel edge is a second edge between the same two nodes in a row of the
reduction. The graph of the kept nodes splits it in two halves, with a new node
between them: a parallel edge node. The first half holds the weights of the
edge, and the second half holds zero weights. A parallel edge node is not a node
of the network. A query also adds an end node for each reduced origin node and
each reduced destination node: a node that stands for this end in the arrays of
the query.

Both versions number the nodes and order the edges in the same way, and copy
the weights without a sum. So they give the same arrays and the same paths.

This version differs in one way: it builds the arrays of a query from slices of
the arrays of the graph of the kept nodes, because the copy of a slice runs in
C.
"""

from array import array
from bisect import bisect_left
from itertools import repeat

from scgraph.helpers.pareto_paths import find_pareto_paths


def build_kept_node_graph(
    reduction: object,
) -> tuple[array, array, array, array]:
    """
    Return the graph of the kept nodes of a reduction: the kept nodes, each with
    its row of `reduced_graph`. A second edge to one kept node goes through a
    parallel edge node of its own, between the two halves of this parallel edge.

    Args:
        reduction: A `GraphReduction`, read in place.

    Returns:
        Four arrays of int32: `kept_node_ids` (the node id of each kept node,
        in ascending order), `node_first_edge_ids`,
        `edge_destination_node_ids`, and `edge_reduction_edge_ids` (the edge of
        `reduced_graph` of each edge, or -1 for the second half of a parallel
        edge).

    Raises:
        ValueError: An edge of `reduced_graph` goes to a reduced node.
    """
    reduced_first_edge_ids = reduction.node_first_edge_ids
    reduced_destination_node_ids = reduction.edge_destination_node_ids
    # 1. The id of each kept node in the graph of the kept nodes, -1 for a
    # reduced node
    kept_node_ids = array(
        "i",
        [
            node_id
            for node_id, is_reduced in enumerate(reduction.node_is_reduced)
            if not is_reduced
        ],
    )
    node_kept_ids = array("i", repeat(-1, reduction.node_count))
    for kept_id, node_id in enumerate(kept_node_ids):
        node_kept_ids[node_id] = kept_id
    kept_node_count = len(kept_node_ids)
    # 2. The row of each kept node. A parallel edge goes to a new parallel edge
    # node. parallel_edge_node_destination_ids gives the kept node at the end of
    # the second half of each parallel edge, by parallel edge node, from the id
    # kept_node_count.
    node_first_edge_ids = array("i", [0])
    edge_destination_node_ids = array("i")
    edge_reduction_edge_ids = array("i")
    parallel_edge_node_destination_ids = array("i")
    for node_id in kept_node_ids:
        first_edge_id = reduced_first_edge_ids[node_id]
        end_edge_id = reduced_first_edge_ids[node_id + 1]
        row = reduced_destination_node_ids[first_edge_id:end_edge_id]
        destination_ids = [node_kept_ids[destination] for destination in row]
        if -1 in destination_ids:
            raise ValueError("an edge of reduced_graph goes to a reduced node")
        for position in range(1, len(row)):
            if row[position - 1] == row[position]:
                parallel_edge_node_destination_ids.append(
                    destination_ids[position]
                )
                destination_ids[position] = (
                    kept_node_count
                    + len(parallel_edge_node_destination_ids)
                    - 1
                )
        edge_destination_node_ids.extend(destination_ids)
        edge_reduction_edge_ids.extend(range(first_edge_id, end_edge_id))
        node_first_edge_ids.append(len(edge_destination_node_ids))
    # 3. The row of each parallel edge node: the second half of its parallel
    # edge, with no edge of the reduction
    for destination_id in parallel_edge_node_destination_ids:
        edge_destination_node_ids.append(destination_id)
        edge_reduction_edge_ids.append(-1)
        node_first_edge_ids.append(len(edge_destination_node_ids))
    return (
        kept_node_ids,
        node_first_edge_ids,
        edge_destination_node_ids,
        edge_reduction_edge_ids,
    )


def find_pareto_paths_on_reduction(
    kept_node_graph: tuple[array | memoryview, ...],
    reduction: object,
    weights_of_metrics: list[array | memoryview],
    inverse_weights_of_metrics: list[array | memoryview],
    origin_node_ids: list[int],
    destination_node_ids: list[int],
    *,
    max_paths: int,
    dominance_tolerance: float,
    max_search_labels: int,
) -> tuple[list[tuple[list[int], list[float]]], float]:
    """
    Return every Pareto path from a node of `origin_node_ids` to a node of
    `destination_node_ids` of a reduced geograph, from a search on the graph of
    the kept nodes, as `find_pareto_paths` does on the network.

    Args:
        kept_node_graph: The four arrays that `build_kept_node_graph` returns
            for `reduction`.
        reduction: A `GraphReduction` of two metrics or more, read in place.
        weights_of_metrics: For each metric of the query, two at least, the
            weight of each edge of `reduced_graph` (float64).
        inverse_weights_of_metrics: The same for `reduced_inverse_graph`.
        origin_node_ids: The nodes of the network where a path may start.
        destination_node_ids: The nodes of the network where a path may end.
        max_paths: As in `find_pareto_paths`.
        dominance_tolerance: As in `find_pareto_paths`.
        max_search_labels: As in `find_pareto_paths`.

    Returns:
        The paths and `first_key_at_stop`, as `find_pareto_paths` returns them.
        Each path is a list of node ids of the network, with its totals as sums
        of the weights of the reduction.

    The caller checks that no origin node and no destination node are in one
    chain, and the arguments that `find_pareto_paths` does not check.

    Raises:
        ValueError: The reduction has one metric, an array has a wrong length,
            or an end is not a node, besides the errors of `find_pareto_paths`.
    """
    _check_arguments(
        kept_node_graph,
        reduction,
        weights_of_metrics,
        inverse_weights_of_metrics,
        [*origin_node_ids, *destination_node_ids],
    )
    (
        kept_node_ids,
        graph_first_edge_ids,
        graph_destination_node_ids,
        graph_reduction_edge_ids,
    ) = kept_node_graph
    graph_node_count = len(graph_first_edge_ids) - 1

    # 1. The node of each end, and the edges that the reduced ends add. The
    # query adds end nodes and parallel edge nodes after the graph of the kept
    # nodes. added_node_ids[k] is the node of the network of the node
    # graph_node_count + k: the reduced end of an end node, or -1 for a
    # parallel edge node. The added edges of a node
    # are tuples (destination, edge of the reduction or -1, whether it is an
    # edge of reduced_inverse_graph), in the order in which they were added.
    added_node_ids = []
    added_edges_by_node = {}

    def add_node(node_id):
        added_node_ids.append(node_id)
        return graph_node_count + len(added_node_ids) - 1

    def add_edge(origin_id, destination_id, reduction_edge_id, is_inverse):
        added_edges_by_node.setdefault(origin_id, []).append(
            (destination_id, reduction_edge_id, is_inverse)
        )

    def add_row(first_edge_ids, destination_ids, node_id, end_id, is_inverse):
        # The edges of the row of a reduced end, in one reduced graph. A
        # parallel edge is split in two halves, with a parallel edge node
        # between them.
        first_edge_id = first_edge_ids[node_id]
        for edge_id in range(first_edge_id, first_edge_ids[node_id + 1]):
            kept_id = bisect_left(kept_node_ids, destination_ids[edge_id])
            origin_id, destination_id = (
                (kept_id, end_id) if is_inverse else (end_id, kept_id)
            )
            if (
                edge_id > first_edge_id
                and destination_ids[edge_id - 1] == destination_ids[edge_id]
            ):
                parallel_edge_node_id = add_node(-1)
                add_edge(parallel_edge_node_id, destination_id, -1, is_inverse)
                destination_id = parallel_edge_node_id
            add_edge(origin_id, destination_id, edge_id, is_inverse)

    query_end_ids = ([], [])
    for end_node_ids, end_ids, row_arrays, is_inverse in (
        (
            origin_node_ids,
            query_end_ids[0],
            (
                reduction.node_first_edge_ids,
                reduction.edge_destination_node_ids,
            ),
            False,
        ),
        (
            destination_node_ids,
            query_end_ids[1],
            (
                reduction.inverse_node_first_edge_ids,
                reduction.inverse_edge_destination_node_ids,
            ),
            True,
        ),
    ):
        for node_id in end_node_ids:
            if not reduction.node_is_reduced[node_id]:
                end_ids.append(bisect_left(kept_node_ids, node_id))
            else:
                end_id = add_node(node_id)
                end_ids.append(end_id)
                add_row(*row_arrays, node_id, end_id, is_inverse)

    # 2. The arrays of the query: each row of the graph of the kept nodes, then
    # the edges that the query adds to it, then the rows of the added nodes.
    # With no reduced end, the query reads the arrays of the graph of the kept
    # nodes. An end node can have no edge, so the test reads the added nodes,
    # not the added edges.
    # The second halves of the parallel edges are the last edges of the graph
    # of the kept nodes, and they have no edge of the reduction: their weights
    # are 0.
    parallel_edge_node_count = graph_node_count - len(kept_node_ids)
    kept_row_edge_count = (
        len(graph_reduction_edge_ids) - parallel_edge_node_count
    )
    graph_weights = []
    for weights in weights_of_metrics:
        graph_metric_weights = array(
            "d",
            map(
                weights.__getitem__,
                graph_reduction_edge_ids[:kept_row_edge_count],
            ),
        )
        graph_metric_weights.extend(repeat(0.0, parallel_edge_node_count))
        graph_weights.append(graph_metric_weights)
    if not added_node_ids:
        node_first_edge_ids = graph_first_edge_ids
        edge_destination_node_ids = graph_destination_node_ids
        query_reduction_edge_ids = graph_reduction_edge_ids
        query_edge_is_inverse = bytes(len(graph_reduction_edge_ids))
        query_weights = graph_weights
    else:
        node_first_edge_ids = array("i", [0])
        edge_destination_node_ids = array("i")
        query_reduction_edge_ids = array("i")
        query_edge_is_inverse = bytearray()
        query_weights = [array("d") for _ in weights_of_metrics]

        def append_rows(start_node_id, end_node_id):
            # The rows of the graph of the kept nodes from start_node_id to
            # end_node_id - 1, as slices
            start_edge_id = graph_first_edge_ids[start_node_id]
            end_edge_id = graph_first_edge_ids[end_node_id]
            offset = len(edge_destination_node_ids) - start_edge_id
            edge_destination_node_ids.extend(
                graph_destination_node_ids[start_edge_id:end_edge_id]
            )
            query_reduction_edge_ids.extend(
                graph_reduction_edge_ids[start_edge_id:end_edge_id]
            )
            query_edge_is_inverse.extend(bytes(end_edge_id - start_edge_id))
            for query_metric_weights, graph_metric_weights in zip(
                query_weights, graph_weights
            ):
                query_metric_weights.extend(
                    graph_metric_weights[start_edge_id:end_edge_id]
                )
            node_first_edge_ids.extend(
                [
                    first_edge_id + offset
                    for first_edge_id in graph_first_edge_ids[
                        start_node_id + 1 : end_node_id + 1
                    ]
                ]
            )

        def append_added_edges(node_id):
            # The added edges of a node, at the end of its row
            for (
                destination_id,
                reduction_edge_id,
                is_inverse,
            ) in added_edges_by_node.get(node_id, ()):
                edge_destination_node_ids.append(destination_id)
                query_reduction_edge_ids.append(reduction_edge_id)
                query_edge_is_inverse.append(is_inverse)
                for query_metric_weights, weights in zip(
                    query_weights,
                    (
                        inverse_weights_of_metrics
                        if is_inverse
                        else weights_of_metrics
                    ),
                ):
                    query_metric_weights.append(
                        0.0
                        if reduction_edge_id == -1
                        else weights[reduction_edge_id]
                    )
            node_first_edge_ids[-1] = len(edge_destination_node_ids)

        start_node_id = 0
        for node_id in sorted(
            node_id
            for node_id in added_edges_by_node
            if node_id < graph_node_count
        ):
            append_rows(start_node_id, node_id + 1)
            append_added_edges(node_id)
            start_node_id = node_id + 1
        append_rows(start_node_id, graph_node_count)
        for node_id in range(
            graph_node_count, graph_node_count + len(added_node_ids)
        ):
            node_first_edge_ids.append(len(edge_destination_node_ids))
            append_added_edges(node_id)

    # 3. The search
    paths, first_key_at_stop = find_pareto_paths(
        node_first_edge_ids,
        edge_destination_node_ids,
        query_weights,
        *query_end_ids,
        max_paths=max_paths,
        dominance_tolerance=dominance_tolerance,
        max_search_labels=max_search_labels,
    )

    # 4. The nodes of the network of each path
    kept_node_count = len(kept_node_ids)

    def append_node(node_id, node_ids):
        if node_id < kept_node_count:
            node_ids.append(kept_node_ids[node_id])
        elif (
            node_id >= graph_node_count
            and added_node_ids[node_id - graph_node_count] != -1
        ):
            node_ids.append(added_node_ids[node_id - graph_node_count])

    network_paths = []
    for path, totals in paths:
        node_ids = []
        append_node(path[0], node_ids)
        for origin_id, destination_id in zip(path, path[1:]):
            edge_id = node_first_edge_ids[origin_id]
            while edge_destination_node_ids[edge_id] != destination_id:
                edge_id += 1
            reduction_edge_id = query_reduction_edge_ids[edge_id]
            if reduction_edge_id != -1:
                if query_edge_is_inverse[edge_id]:
                    hidden_node_ids = _list_hidden_nodes(
                        reduction.inverse_edge_nearest_hidden_node_ids,
                        reduction.inverse_edge_next_expanded_edge_ids,
                        reduction_edge_id,
                    )
                    hidden_node_ids.reverse()
                else:
                    hidden_node_ids = _list_hidden_nodes(
                        reduction.edge_nearest_hidden_node_ids,
                        reduction.edge_next_expanded_edge_ids,
                        reduction_edge_id,
                    )
                node_ids.extend(hidden_node_ids)
            append_node(destination_id, node_ids)
        network_paths.append((node_ids, totals))
    return network_paths, first_key_at_stop


def _list_hidden_nodes(
    edge_nearest_hidden_node_ids: array | memoryview,
    edge_next_expanded_edge_ids: array | memoryview,
    edge_id: int,
) -> list[int]:
    # The hidden nodes of an edge of one reduced graph, in the order of its
    # route from the node of its row
    hidden_node_ids = []
    hidden_node_id = edge_nearest_hidden_node_ids[edge_id]
    while hidden_node_id != -1:
        hidden_node_ids.append(hidden_node_id)
        edge_id = edge_next_expanded_edge_ids[edge_id]
        hidden_node_id = edge_nearest_hidden_node_ids[edge_id]
    return hidden_node_ids


def _check_arguments(
    kept_node_graph: tuple[array | memoryview, ...],
    reduction: object,
    weights_of_metrics: list[array | memoryview],
    inverse_weights_of_metrics: list[array | memoryview],
    node_ids: list[int],
) -> None:
    # The checks of the C++ kernel, in the same order and with the same
    # messages
    edge_count = len(reduction.edge_destination_node_ids)
    inverse_edge_count = len(reduction.inverse_edge_destination_node_ids)
    if not (
        len(inverse_weights_of_metrics) == len(weights_of_metrics)
        and len(reduction.edge_next_expanded_edge_ids) == edge_count
        and len(reduction.inverse_edge_next_expanded_edge_ids)
        == inverse_edge_count
        and all(len(weights) == edge_count for weights in weights_of_metrics)
        and all(
            len(weights) == inverse_edge_count
            for weights in inverse_weights_of_metrics
        )
    ):
        raise ValueError(
            "expected a reduction of two metrics or more, and one weight per"
            " edge of each reduced graph"
        )
    (
        kept_node_ids,
        node_first_edge_ids,
        edge_destination_node_ids,
        edge_reduction_edge_ids,
    ) = kept_node_graph
    graph_edge_count = len(edge_destination_node_ids)
    if (
        not node_first_edge_ids
        or len(node_first_edge_ids) - 1 < len(kept_node_ids)
        or len(edge_reduction_edge_ids) != graph_edge_count
        or node_first_edge_ids[-1] != graph_edge_count
    ):
        raise ValueError("invalid graph of the kept nodes")
    if not all(0 <= node_id < reduction.node_count for node_id in node_ids):
        raise ValueError("an origin or a destination id is not a node")
