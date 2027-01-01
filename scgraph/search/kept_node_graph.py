"""
This module is the pure-Python version of the C++ kernels
`build_kept_node_graph` and `find_pareto_paths_on_reduction`. A kernel is a
function of `scgraph/cpp/src/` that has a pure-Python version in the folder
of its domain, here `scgraph/search/`. A Pareto path is a path that no other path dominates
(`scgraph/cpp/src/pareto_paths.hpp`). A reduced geograph is a `GeoGraph` whose
graph has a reduction. `ARCHITECTURE.md`, section 4, defines the reduction and
its kept nodes. The two kernels find every Pareto path of a reduced geograph,
with a search on the kept nodes of its reduction. This module is internal.
`scgraph/cpp/src/kept_node_graph.hpp` explains the graph of the kept nodes, the
steps of a query and why the result is right, with an example. Read it first.
A query adds an "added node" for each reduced origin node and each reduced
destination node. An added node is a reduced node that a query adds to its
arrays, after the kept nodes.

This version differs from the C++ version in one way. It builds the arrays of
a query from slices of the arrays of the graph of the kept nodes. The reason is
that Python copies a slice in C.
"""

from array import array
from bisect import bisect_left
from itertools import repeat

from scgraph.search.graph_reduction import list_hidden_nodes
from scgraph.search.pareto_gaps import find_pareto_paths_gap_by_gap


def build_kept_node_graph(
    reduction: object,
) -> tuple[array, array, array, array]:
    """
    Return the graph of the kept nodes of a reduction: the kept nodes, each with
    its row of `reduced_graph`.

    Args:
        reduction: A `GraphReduction`, read in place.

    Returns:
        Four arrays of int32: `kept_node_ids` (the node id of each kept node,
        in ascending order), `node_first_edge_ids`,
        `edge_destination_node_ids`, and `edge_reduction_edge_ids` (the edge of
        `reduced_graph` of each edge).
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
    # 2. The row of each kept node
    node_first_edge_ids = array("i", [0])
    edge_destination_node_ids = array("i")
    edge_reduction_edge_ids = array("i")
    for node_id in kept_node_ids:
        first_edge_id = reduced_first_edge_ids[node_id]
        end_edge_id = reduced_first_edge_ids[node_id + 1]
        edge_destination_node_ids.extend(
            map(
                node_kept_ids.__getitem__,
                reduced_destination_node_ids[first_edge_id:end_edge_id],
            )
        )
        edge_reduction_edge_ids.extend(range(first_edge_id, end_edge_id))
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
    network_edges: tuple[array | memoryview, array | memoryview],
    network_weights_of_metrics: list[array | memoryview],
    origin_node_ids: list[int],
    destination_node_ids: list[int],
    *,
    max_paths: int,
    dominance_tolerance: float,
    max_search_labels: int,
) -> tuple[list[list[int]], float]:
    """
    Return every Pareto path from a node of `origin_node_ids` to a node of
    `destination_node_ids` of a reduced geograph. The search runs on the graph
    of the kept nodes. It finds the Pareto paths that `find_pareto_paths` finds
    on the network.

    Args:
        kept_node_graph: The four arrays that `build_kept_node_graph` returns
            for `reduction`.
        reduction: The reduction of the geograph, a `GraphReduction` of two
            metrics or more. The function reads it in place, with no copy.
        weights_of_metrics: For each metric of the query, two at least, the
            weight of each edge of `reduced_graph` (float64).
        inverse_weights_of_metrics: For each metric of the query, the weight
            of each edge of `reduced_inverse_graph` (float64).
            An edge in the row of a node in `reduced_inverse_graph` stands for
            a route from a kept node to this node.
        network_edges: The edges of the network by origin, as two arrays:
            `node_first_edge_ids` and `edge_destination_node_ids`.
        network_weights_of_metrics: For each metric of the query, the weight
            of each edge of the network. Only a reduction without routes to the
            boundary needs `network_edges` and `network_weights_of_metrics`.
            The pure-Python kernel always stores these routes, so this version
            does not read the two arguments.
        origin_node_ids: The nodes of the network where a path may start.
        destination_node_ids: The nodes of the network where a path may end.
        max_paths: `find_pareto_paths` describes this argument.
        dominance_tolerance: `find_pareto_paths` describes this argument.
        max_search_labels: `find_pareto_paths_gap_by_gap` describes this argument.

    Returns:
        The paths and `first_key_at_stop`, as `find_pareto_paths_gap_by_gap`
        returns them. Each path is a list of node ids of the network. It has no
        edge ids.

    The ends of a query are its origin nodes and its destination nodes. The
    caller gives the ends as nodes of the network. It checks that no origin
    node and no destination node are in one chain, and the arguments that
    `find_pareto_paths` does not check.
    """
    (
        kept_node_ids,
        graph_first_edge_ids,
        graph_destination_node_ids,
        graph_reduction_edge_ids,
    ) = kept_node_graph
    graph_node_count = len(graph_first_edge_ids) - 1

    # 1. The node of each end, and the edges that the reduced ends add. An end
    # is an origin node or a destination node of the query. The query adds its
    # added nodes after the graph of the kept nodes.
    # graph_node_count is the count of kept nodes. The added node k has the id
    # graph_node_count + k in the query, and added_node_ids[k] is its node id.
    # added_edges_by_node gives the added edges of each node, in the order in
    # which they were added. Each added edge is a tuple of three values: its
    # destination, its edge of the reduction, and whether this edge is in
    # reduced_inverse_graph.
    added_node_ids = []
    added_edges_by_node = {}

    def add_node(node_id):
        added_node_ids.append(node_id)
        return graph_node_count + len(added_node_ids) - 1

    def add_edge(origin_id, destination_id, reduction_edge_id, is_inverse):
        added_edges_by_node.setdefault(origin_id, []).append(
            (destination_id, reduction_edge_id, is_inverse)
        )

    def add_row(
        first_edge_ids, destination_ids, node_id, added_node_id, is_inverse
    ):
        # The edges of the row of a reduced end, in one reduced graph
        for edge_id in range(
            first_edge_ids[node_id], first_edge_ids[node_id + 1]
        ):
            kept_id = bisect_left(kept_node_ids, destination_ids[edge_id])
            origin_id, destination_id = (
                (kept_id, added_node_id)
                if is_inverse
                else (added_node_id, kept_id)
            )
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
                added_node_id = add_node(node_id)
                end_ids.append(added_node_id)
                add_row(*row_arrays, node_id, added_node_id, is_inverse)

    # 2. The arrays of the query. They hold each row of the graph of the kept
    # nodes, followed by the edges that the query adds to this row. The rows of
    # the added nodes come last.
    # With no reduced end, the query reads the arrays of the graph of the kept
    # nodes. An added node can have no edge in the query. So the test of a
    # reduced end reads added_node_ids, not the added edges.
    graph_weights = [
        array("d", map(weights.__getitem__, graph_reduction_edge_ids))
        for weights in weights_of_metrics
    ]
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
                    query_metric_weights.append(weights[reduction_edge_id])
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
    paths, first_key_at_stop = find_pareto_paths_gap_by_gap(
        node_first_edge_ids,
        edge_destination_node_ids,
        query_weights,
        *query_end_ids,
        max_paths=max_paths,
        dominance_tolerance=dominance_tolerance,
        max_search_labels=max_search_labels,
    )

    # 4. The nodes of the network of each path. Each edge of the reduction
    # that the path takes gives its hidden nodes.
    def get_network_node_id(node_id):
        if node_id < graph_node_count:
            return kept_node_ids[node_id]
        return added_node_ids[node_id - graph_node_count]

    network_paths = []
    for node_ids_of_query, edge_ids in paths:
        node_ids = [get_network_node_id(node_ids_of_query[0])]
        for edge_id in edge_ids:
            reduction_edge_id = query_reduction_edge_ids[edge_id]
            if query_edge_is_inverse[edge_id]:
                hidden_node_ids = list_hidden_nodes(
                    reduction.inverse_node_first_edge_ids,
                    reduction.inverse_edge_destination_node_ids,
                    reduction.inverse_edge_nearest_hidden_node_ids,
                    reduction.inverse_edge_next_expanded_edge_ids,
                    reduction_edge_id,
                )
                hidden_node_ids.reverse()
            else:
                hidden_node_ids = list_hidden_nodes(
                    reduction.node_first_edge_ids,
                    reduction.edge_destination_node_ids,
                    reduction.edge_nearest_hidden_node_ids,
                    reduction.edge_next_expanded_edge_ids,
                    reduction_edge_id,
                )
            node_ids.extend(hidden_node_ids)
            node_ids.append(
                get_network_node_id(edge_destination_node_ids[edge_id])
            )
        network_paths.append(node_ids)
    return network_paths, first_key_at_stop
