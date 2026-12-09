"""
Pure-Python version of the C++ kernel `build_graph_reduction`: the reduction of a graph,
for one metric or for several. This module is internal.
`scgraph/cpp/src/graph_reduction.hpp` explains the reduction, its arrays and the steps
of a run, with an example. Read it first.

This version differs in four ways. It reads the edges as rows, one list of pairs for
each node, the form in which the pure-Python `Graph` holds them. A search writes the
edges of a row to a list of this row. No sort is needed, because the searches run in
the order of the kept nodes, which is the order of a row. `graph_reduction.hpp`
defines a label. Each label has one entry in the priority queue of its search, and
this entry holds the weights of the label. And it always builds the routes to the
boundary of every reduced node, because the pure-Python searches read them. It takes
the arguments `routes_to_the_boundary` and `is_first_of_two_levels` of the C++
kernel, and does not read them.
"""

from array import array
from bisect import bisect_left
from heapq import heappop, heappush
from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import NamedTuple
from itertools import accumulate, chain, compress
from math import isfinite
from operator import add, le

from scgraph.errors import NegativeCycleError

# The edges of a graph as rows: for each node, the pairs (node that the edge goes
# to, weight of the edge). The weight is a number for one metric, and a tuple
# with one number for each metric for several metrics.
Rows = Sequence[Iterable[tuple[int, object]]]


class RoutesToTheBoundary(StrEnum):
    """The values of the setting `routes_to_the_boundary` of `create_reduction()`
    for one level. `Graph.create_reduction` gives the meaning of each value. The
    C++ kernel has the same three values (`scgraph/cpp/src/graph_reduction.hpp`).
    """

    AUTO = "auto"
    STORED = "stored"
    SEARCHED = "searched"


class GraphReduction(NamedTuple):
    """
    The reduction of a graph, for one metric or more: the arrays of two reduced
    graphs, which `scgraph/cpp/src/graph_reduction.hpp` explains. It is never
    changed, and several graphs can read it, each with the weights of one
    metric. The C++ class `scgraph.cpp.GraphReduction` has the same attributes
    and the same method.
    """

    # 1 for a reduced node, 0 for a kept node: one byte for each node
    node_is_reduced: bytes
    # The chain of a reduced node, -1 for a kept node
    node_chain_ids: array
    # The rows of the reduced graph: the edges of the row of the node `node_id`
    # have the ids `node_first_edge_ids[node_id]` to
    # `node_first_edge_ids[node_id + 1] - 1`. An edge stands for a route from
    # the node of its row to its kept node, `edge_destination_node_ids[edge_id]`.
    node_first_edge_ids: array
    edge_destination_node_ids: array
    # The nearest hidden node of each edge: the hidden node of its route next
    # to the node of its row, or -1
    edge_nearest_hidden_node_ids: array
    # For each edge, the edge of the row of its nearest hidden node that stands
    # for the rest of its route, or -1. Empty for a reduction of one metric.
    edge_next_expanded_edge_ids: array
    # For each metric, the weight of each edge
    weights_of_metrics: list[array]
    # The same arrays for the reduced inverse graph. An edge of the row of a
    # node stands for a route from its kept node to this node.
    inverse_node_first_edge_ids: array
    inverse_edge_destination_node_ids: array
    inverse_edge_nearest_hidden_node_ids: array
    inverse_edge_next_expanded_edge_ids: array
    inverse_weights_of_metrics: list[array]
    kept_node_count: int
    # For each metric, the largest and the median finite weight of the reduced
    # graph, 0 when it has none
    largest_finite_weights: list[float]
    median_finite_weights: list[float]

    @property
    def node_count(self) -> int:
        """The count of nodes of the graph, kept or reduced."""
        return len(self.node_is_reduced)

    @property
    def has_routes_to_the_boundary(self) -> bool:
        """True: the kernel of this module stores the routes to the boundary
        of every reduced node."""
        return True

    def with_metric_weights(
        self,
        reduced_graph_weights: array | memoryview,
        reduced_inverse_graph_weights: array | memoryview,
    ) -> "GraphReduction":
        """
        Return the same reduction with other weights as its one metric. The new
        reduction reads the arrays of this one in place.

        A search on the new reduction finds the lengths of the graph when the
        weight of each edge is a sum of its weights in the metrics of this
        reduction, with coefficients above zero.

        Args:
            reduced_graph_weights: The weight of each edge of the reduced
                graph, by edge id (float64).
            reduced_inverse_graph_weights: The weight of each edge of the
                reduced inverse graph, by edge id (float64).
        """
        largest_finite_weight, median_finite_weight = (
            find_largest_and_median_finite_weight(reduced_graph_weights)
        )
        return self._replace(
            weights_of_metrics=[reduced_graph_weights],
            inverse_weights_of_metrics=[reduced_inverse_graph_weights],
            largest_finite_weights=[largest_finite_weight],
            median_finite_weights=[median_finite_weight],
        )


def find_reduced_edge(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    weights: array | memoryview,
    node_id: int,
    kept_node_id: int,
) -> int:
    """
    Return the edge of the row of `node_id` to the kept node `kept_node_id`
    with the smallest weight, the first one of two equal weights, or -1. The
    arrays are those of one reduced graph of a reduction, with the weights of
    one metric. The edges of a row are sorted by their kept node.
    """
    end = node_first_edge_ids[node_id + 1]
    best_edge_id = bisect_left(
        edge_destination_node_ids,
        kept_node_id,
        node_first_edge_ids[node_id],
        end,
    )
    if (
        best_edge_id == end
        or edge_destination_node_ids[best_edge_id] != kept_node_id
    ):
        return -1
    edge_id = best_edge_id + 1
    while edge_id < end and edge_destination_node_ids[edge_id] == kept_node_id:
        if weights[edge_id] < weights[best_edge_id]:
            best_edge_id = edge_id
        edge_id += 1
    return best_edge_id


def list_hidden_nodes(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    edge_nearest_hidden_node_ids: array | memoryview,
    edge_next_expanded_edge_ids: array | memoryview,
    edge_id: int,
) -> list[int]:
    """
    Return the hidden nodes of the edge `edge_id` of one reduced graph of a
    reduction, in the order of its route from the node of its row. Without
    `edge_next_expanded_edge_ids` (one metric), the row of a hidden node holds
    one edge to each kept node, and the edge to the kept node of `edge_id`
    stands for the rest of the route.
    """
    kept_node_id = edge_destination_node_ids[edge_id]
    hidden_node_ids = []
    hidden_node_id = edge_nearest_hidden_node_ids[edge_id]
    while hidden_node_id != -1:
        hidden_node_ids.append(hidden_node_id)
        if len(edge_next_expanded_edge_ids):
            edge_id = edge_next_expanded_edge_ids[edge_id]
        else:
            # The edges of a row are sorted by their kept node
            edge_id = bisect_left(
                edge_destination_node_ids,
                kept_node_id,
                node_first_edge_ids[hidden_node_id],
                node_first_edge_ids[hidden_node_id + 1],
            )
        hidden_node_id = edge_nearest_hidden_node_ids[edge_id]
    return hidden_node_ids


def find_largest_and_median_finite_weight(
    weights: Iterable[float],
) -> tuple[float, float]:
    """
    Return the largest and the median finite weight of `weights`, 0.0 for each
    when no weight is finite. The median is the weight in the middle of the
    sorted finite weights. The searches with buckets read these two numbers of
    each metric of a reduction. Example: the finite weights 1, 2, 0.5, 1, 2
    have the median 1, the third of 0.5, 1, 1, 2, 2.
    """
    finite_weights = sorted(filter(isfinite, weights))
    if not finite_weights:
        return 0.0, 0.0
    return (
        max(0.0, finite_weights[-1]),
        finite_weights[len(finite_weights) // 2],
    )


def build_graph_reduction(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    weights_of_metrics: list[array | memoryview],
    node_is_reduced: bytes | bytearray | memoryview,
    routes_to_the_boundary: str = RoutesToTheBoundary.STORED,
    is_first_of_two_levels: bool = False,
) -> GraphReduction:
    """
    Build the reduction of a graph, for one metric or more.

    Args:
        node_first_edge_ids: The edges of the node `node_id` have the ids
            `node_first_edge_ids[node_id]` to
            `node_first_edge_ids[node_id + 1] - 1` (int32: 32-bit integers).
        edge_destination_node_ids: The node that each edge goes to (int32).
        weights_of_metrics: The weights of one metric or more. Each metric
            gives the weight of each edge by edge id, as float64 numbers
            (64-bit floats). A weight of infinity closes an edge, so no route
            goes through it. With one metric, a weight can be negative.
        node_is_reduced: One mark for each node. A mark is 1 for a node that
            a reduction rule marked, and 0 for a kept node.
        routes_to_the_boundary: The setting of the level. This kernel stores
            the routes to the boundary with every value.
        is_first_of_two_levels: True for the first level of a reduction with
            two levels. This kernel does not read it.

    Returns:
        The reduction. `scgraph/cpp/src/graph_reduction.hpp` explains it.

    Raises:
        ValueError: A weight is negative with several metrics.
        NegativeCycleError: A search met a cycle of negative length. The nodes
            of such a cycle are all reduced, or all reduced but one.
    """
    node_count = len(node_is_reduced)
    if len(weights_of_metrics) > 1 and any(
        min(weights, default=0.0) < 0 for weights in weights_of_metrics
    ):
        raise ValueError(
            "a reduction for several metrics needs weights that are not"
            " negative"
        )

    # The searches read the edges as rows. The inverse rows hold the edges
    # reversed, by destination, in the order of their edge ids.
    metric_count = len(weights_of_metrics)
    edge_weights = (
        weights_of_metrics[0]
        if metric_count == 1
        else list(zip(*weights_of_metrics))
    )
    rows = []
    inverse_rows = [[] for _ in range(node_count)]
    first_edge_id = 0
    for node_id, end in enumerate(node_first_edge_ids[1:]):
        row = list(
            zip(
                edge_destination_node_ids[first_edge_id:end],
                edge_weights[first_edge_id:end],
            )
        )
        rows.append(row)
        for next_node_id, weight in row:
            inverse_rows[next_node_id].append((node_id, weight))
        first_edge_id = end
    return build_graph_reduction_from_rows(
        rows,
        inverse_rows,
        node_is_reduced,
        metric_count,
    )


def build_graph_reduction_from_rows(
    rows: Rows,
    inverse_rows: Rows,
    node_is_reduced: bytes | bytearray | memoryview | list[bool],
    metric_count: int,
    max_edge_count_of_node_to_remove_beaten_edges: int | None = 0,
) -> GraphReduction:
    """
    Build the reduction of a graph from its rows of edges.

    The row of a node lists the edges that leave the node. The pure-Python
    `Graph` holds its edges in this form. This function returns the same
    reduction as `build_graph_reduction`.

    Args:
        rows: For each node, the pairs (node that the edge goes to, weight of
            the edge), in the order of the edge ids. The weight is a number
            for one metric, and a tuple with one number for each metric for
            several metrics.
        inverse_rows: The rows of the reversed edges. For each node, the
            pairs (node that the edge comes from, weight of the edge), in the
            order of the edge ids.
        node_is_reduced: One mark for each node, true for a reduced node.
        metric_count: The count of metrics.
        max_edge_count_of_node_to_remove_beaten_edges: The limit of the
            removal of the beaten edges, as the C++ kernel reads it. 0 removes
            none, and None sets no limit.
    """
    node_is_reduced = bytes(node_is_reduced)
    node_chain_ids = _number_chains(rows, inverse_rows, node_is_reduced)
    # The searches on the inverse rows find the routes that end at a kept
    # node, and the searches on the rows find the routes that start at one.
    reduced_graph = _build_reduced_graph(
        inverse_rows, node_is_reduced, metric_count
    )
    reduced_inverse_graph = _build_reduced_graph(
        rows, node_is_reduced, metric_count
    )
    # The removal of the beaten edges keeps every shortest length only with one
    # metric and no negative weight (`scgraph/cpp/src/graph_reduction.hpp`,
    # BEATEN EDGES).
    if (
        max_edge_count_of_node_to_remove_beaten_edges != 0
        and metric_count == 1
        and min(reduced_graph[4][0], default=0.0) >= 0
    ):
        reduced_graph, reduced_inverse_graph = (
            _remove_beaten_edges_from_reduction(
                node_is_reduced,
                reduced_graph,
                reduced_inverse_graph,
                max_edge_count_of_node_to_remove_beaten_edges,
            )
        )
    largest_finite_weights, median_finite_weights = [], []
    for weights in reduced_graph[4]:
        largest_finite_weight, median_finite_weight = (
            find_largest_and_median_finite_weight(weights)
        )
        largest_finite_weights.append(largest_finite_weight)
        median_finite_weights.append(median_finite_weight)
    return GraphReduction(
        node_is_reduced=node_is_reduced,
        node_chain_ids=node_chain_ids,
        node_first_edge_ids=reduced_graph[0],
        edge_destination_node_ids=reduced_graph[1],
        edge_nearest_hidden_node_ids=reduced_graph[2],
        edge_next_expanded_edge_ids=reduced_graph[3],
        weights_of_metrics=reduced_graph[4],
        inverse_node_first_edge_ids=reduced_inverse_graph[0],
        inverse_edge_destination_node_ids=reduced_inverse_graph[1],
        inverse_edge_nearest_hidden_node_ids=reduced_inverse_graph[2],
        inverse_edge_next_expanded_edge_ids=reduced_inverse_graph[3],
        inverse_weights_of_metrics=reduced_inverse_graph[4],
        kept_node_count=node_is_reduced.count(0),
        largest_finite_weights=largest_finite_weights,
        median_finite_weights=median_finite_weights,
    )


def _number_chains(
    rows: Rows, inverse_rows: Rows, node_is_reduced: bytes
) -> array:
    # Numbers the chains: the groups of reduced nodes joined by edges, in any
    # direction. Returns the chain of each node, -1 for a kept node.
    node_chain_ids = array("i", [-1]) * len(node_is_reduced)
    chain_count = 0
    for first_node_id, is_reduced in enumerate(node_is_reduced):
        if not is_reduced or node_chain_ids[first_node_id] != -1:
            continue
        node_chain_ids[first_node_id] = chain_count
        open_node_ids = [first_node_id]
        while open_node_ids:
            node_id = open_node_ids.pop()
            for searched_rows in (rows, inverse_rows):
                for next_node_id, _ in searched_rows[node_id]:
                    if (
                        node_is_reduced[next_node_id]
                        and node_chain_ids[next_node_id] == -1
                    ):
                        node_chain_ids[next_node_id] = chain_count
                        open_node_ids.append(next_node_id)
        chain_count += 1
    return node_chain_ids


def _build_reduced_graph(
    searched_rows: Rows, node_is_reduced: bytes, metric_count: int
) -> tuple[array, array, array, array, list[array]]:
    # Runs the searches on `searched_rows` and returns the arrays of one
    # reduced graph: the first edge id of each node, then for each edge its
    # kept node, its nearest hidden node, the edge that stands for the rest of
    # its route (no array with one metric), and its weight in each metric.
    # The records of the edges of each row, in the order of the row
    rows = [[] for _ in node_is_reduced]
    if metric_count == 1:
        record_length = 3
        _search_with_one_metric(searched_rows, node_is_reduced, rows)
    else:
        record_length = 3 + metric_count
        _search_with_labels(searched_rows, node_is_reduced, rows, record_length)
    node_first_edge_ids = array(
        "i",
        accumulate((len(row) // record_length for row in rows), initial=0),
    )
    records = list(chain.from_iterable(rows))
    del rows
    edge_nearest_hidden_node_ids = array("i", records[1::record_length])
    if metric_count == 1:
        edge_next_expanded_edge_ids = array("i")
    else:
        # A record holds the position, in the row of the nearest hidden node,
        # of the edge that is expanded next: the first edge of a row has the
        # position 0
        edge_next_expanded_edge_ids = array(
            "i",
            [
                (
                    -1
                    if hidden_node_id == -1
                    else node_first_edge_ids[hidden_node_id]
                    + next_expanded_edge_row_position
                )
                for hidden_node_id, next_expanded_edge_row_position in zip(
                    edge_nearest_hidden_node_ids, records[2::record_length]
                )
            ],
        )
    return (
        node_first_edge_ids,
        array("i", records[0::record_length]),
        edge_nearest_hidden_node_ids,
        edge_next_expanded_edge_ids,
        [
            array(
                "d",
                records[
                    record_length - metric_count + metric_id :: record_length
                ],
            )
            for metric_id in range(metric_count)
        ],
    )


def _remove_beaten_edges_from_reduction(
    node_is_reduced: bytes,
    reduced_graph: tuple,
    reduced_inverse_graph: tuple,
    max_edge_count_of_node_to_remove_beaten_edges: int | None,
) -> tuple[tuple, tuple]:
    # This function returns the two reduced graphs of a reduction of one
    # metric without their beaten edges, as `remove_beaten_edges_from_reduction`
    # of the C++ kernel does. `scgraph/cpp/src/graph_reduction.hpp` explains the
    # step, in BEATEN EDGES. The numbers of the comments are the steps of its
    # part "How a run goes". A dictionary gives the edge from u to each node,
    # in place of the array of the C++ kernel.
    node_first_edge_ids, edge_destination_node_ids, _, _, (weights,) = (
        reduced_graph
    )
    inverse_node_first_edge_ids, inverse_edge_destination_node_ids = (
        reduced_inverse_graph[:2]
    )
    limit = max_edge_count_of_node_to_remove_beaten_edges
    edge_is_beaten = bytearray(len(edge_destination_node_ids))
    inverse_edge_is_beaten = bytearray(len(inverse_edge_destination_node_ids))
    for origin_id, is_reduced in enumerate(node_is_reduced):
        if is_reduced:
            continue
        # 1. List the edges of the row of origin_id by their end.
        edge_ids_of_origin = range(
            node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
        )
        edge_id_from_origin_to_each_node = {
            edge_destination_node_ids[edge_id]: edge_id
            for edge_id in edge_ids_of_origin
        }
        # 2. Compare each route of two edges from origin_id with the edge from
        # origin_id to its end.
        for first_edge_id in edge_ids_of_origin:
            middle_node_id = edge_destination_node_ids[first_edge_id]
            edge_ids_of_middle_node = range(
                node_first_edge_ids[middle_node_id],
                node_first_edge_ids[middle_node_id + 1],
            )
            if limit is not None and len(edge_ids_of_middle_node) > limit:
                continue
            for second_edge_id in edge_ids_of_middle_node:
                edge_id = edge_id_from_origin_to_each_node.get(
                    edge_destination_node_ids[second_edge_id], -1
                )
                if edge_id != -1 and (
                    weights[first_edge_id] + weights[second_edge_id]
                    < weights[edge_id]
                ):
                    edge_is_beaten[edge_id] = 1
        # 3. Mark each beaten edge from origin_id in the row of its end
        # destination_id in the reduced inverse graph.
        for edge_id in compress(
            edge_ids_of_origin,
            edge_is_beaten[edge_ids_of_origin.start : edge_ids_of_origin.stop],
        ):
            destination_id = edge_destination_node_ids[edge_id]
            inverse_edge_is_beaten[
                bisect_left(
                    inverse_edge_destination_node_ids,
                    origin_id,
                    inverse_node_first_edge_ids[destination_id],
                    inverse_node_first_edge_ids[destination_id + 1],
                )
            ] = 1
    # 4. Remove the marked edges.
    return (
        _remove_marked_edges(reduced_graph, edge_is_beaten),
        _remove_marked_edges(reduced_inverse_graph, inverse_edge_is_beaten),
    )


def _remove_marked_edges(
    reduced_graph: tuple, edge_is_marked: bytearray
) -> tuple:
    # This function returns the arrays of a reduced graph of one metric
    # without the edges with the mark 1. The other edges keep their order.
    (
        node_first_edge_ids,
        edge_destination_node_ids,
        edge_nearest_hidden_node_ids,
        edge_next_expanded_edge_ids,
        (weights,),
    ) = reduced_graph
    # `marked_edge_count_before_each_edge[edge_id]` is the count of marked
    # edges with a smaller id. An edge that stays gets its id minus this count.
    marked_edge_count_before_each_edge = list(
        accumulate(edge_is_marked, initial=0)
    )
    edge_stays = [not is_marked for is_marked in edge_is_marked]
    return (
        array(
            "i",
            [
                edge_id - marked_edge_count_before_each_edge[edge_id]
                for edge_id in node_first_edge_ids
            ],
        ),
        array("i", compress(edge_destination_node_ids, edge_stays)),
        array("i", compress(edge_nearest_hidden_node_ids, edge_stays)),
        edge_next_expanded_edge_ids,
        [array("d", compress(weights, edge_stays))],
    )


def _search_with_one_metric(
    searched_rows: Rows, node_is_reduced: bytes, rows: list[list]
) -> None:
    # Dijkstra's algorithm from each kept node, in ascending node id. A search
    # goes through reduced nodes and stops at kept nodes. Each node that it
    # reaches gets one record in its row: the kept node of the search, the
    # nearest hidden node or -1, and the weight. Before the search gives a
    # smaller distance to a node that it has taken, it checks that this does
    # not close a cycle of negative length.
    for kept_node_id, is_reduced in enumerate(node_is_reduced):
        if is_reduced:
            continue
        best_distances = {kept_node_id: 0.0}
        previous_node_ids = {}
        queue = [(0.0, kept_node_id)]
        while queue:
            distance, node_id = heappop(queue)
            if distance > best_distances[node_id]:
                continue
            if node_id != kept_node_id:
                previous_node_id = previous_node_ids[node_id]
                if previous_node_id == kept_node_id:
                    previous_node_id = -1
                row = rows[node_id]
                if row and row[-3] == kept_node_id:
                    # With a negative weight, the search can take a node again,
                    # with a smaller distance: its record is replaced
                    row[-2:] = (previous_node_id, distance)
                else:
                    row += (kept_node_id, previous_node_id, distance)
                if not node_is_reduced[node_id]:
                    continue
            for next_node_id, weight in searched_rows[node_id]:
                next_distance = distance + weight
                best_distance = best_distances.get(next_node_id)
                if best_distance is None or next_distance < best_distance:
                    if best_distance is not None:
                        # The search has taken the node when it is the kept
                        # node, or when its row ends with a record of this
                        # search
                        next_row = rows[next_node_id]
                        if next_node_id == kept_node_id or (
                            next_row and next_row[-3] == kept_node_id
                        ):
                            _check_route_has_no_negative_cycle(
                                previous_node_ids,
                                node_id,
                                next_node_id,
                                kept_node_id,
                            )
                    best_distances[next_node_id] = next_distance
                    previous_node_ids[next_node_id] = node_id
                    heappush(queue, (next_distance, next_node_id))


def _check_route_has_no_negative_cycle(
    previous_node_ids: dict[int, int],
    node_id: int,
    improved_node_id: int,
    kept_node_id: int,
) -> None:
    # Raises NegativeCycleError when the route of `node_id` in the current
    # search goes through `improved_node_id`: this route and the edge that
    # improves the node are then a cycle of negative length. The C++ kernel
    # explains it with an example (check_route_has_no_negative_cycle).
    while True:
        if node_id == improved_node_id:
            raise NegativeCycleError(
                "create_reduction() found a cycle of negative length at node"
                f" {improved_node_id}"
            )
        if node_id == kept_node_id:
            return
        node_id = previous_node_ids[node_id]


def _search_with_labels(
    searched_rows: Rows,
    node_is_reduced: bytes,
    rows: list[list],
    record_length: int,
) -> None:
    # The same searches for two metrics or more: a search keeps, for each node,
    # every label that no other label of the node dominates. A record holds the
    # kept node of the search, the nearest hidden node or -1, the position of
    # the next edge in the row of the hidden node, and the weight of each metric.
    zero_weights = (0.0,) * (record_length - 3)
    for kept_node_id, is_reduced in enumerate(node_is_reduced):
        if is_reduced:
            continue
        # The labels of this search, by label id. The label 0 is the kept node.
        label_predecessor_ids = [-1]
        label_node_ids = [kept_node_id]
        label_row_positions = [-1]
        # The weights after the first one of the permanent labels of each node
        permanent_weights = {}
        queue = [(zero_weights, kept_node_id, 0)]
        while queue:
            label_weights, node_id, label_id = heappop(queue)
            node_weights = permanent_weights.get(node_id)
            if node_weights is None:
                permanent_weights[node_id] = [label_weights[1:]]
            elif _is_dominated(node_weights, label_weights[1:]):
                continue
            else:
                node_weights.append(label_weights[1:])
            if label_id != 0:
                predecessor_id = label_predecessor_ids[label_id]
                row = rows[node_id]
                label_row_positions[label_id] = len(row) // record_length
                if predecessor_id == 0:
                    row += (kept_node_id, -1, -1, *label_weights)
                else:
                    row += (
                        kept_node_id,
                        label_node_ids[predecessor_id],
                        label_row_positions[predecessor_id],
                        *label_weights,
                    )
                if not node_is_reduced[node_id]:
                    continue
            for next_node_id, edge_weights in searched_rows[node_id]:
                next_weights = tuple(map(add, label_weights, edge_weights))
                next_node_weights = permanent_weights.get(next_node_id)
                if next_node_weights and _is_dominated(
                    next_node_weights, next_weights[1:]
                ):
                    continue
                heappush(
                    queue, (next_weights, next_node_id, len(label_node_ids))
                )
                label_node_ids.append(next_node_id)
                label_predecessor_ids.append(label_id)
                label_row_positions.append(-1)


def _is_dominated(
    permanent_weights: list[tuple], weights_after_first: tuple
) -> bool:
    # Whether a permanent label of the node dominates a label, or has its
    # weights. The permanent labels were taken before, so their first weight is
    # not above the one of the label, and the first metric needs no test.
    return any(
        all(map(le, weights, weights_after_first))
        for weights in permanent_weights
    )
