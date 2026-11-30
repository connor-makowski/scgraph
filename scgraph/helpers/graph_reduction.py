"""
Pure-Python version of the C++ kernel `build_graph_reduction`: the reduction of a graph,
for one metric or for several. This module is internal.
`scgraph/cpp/src/graph_reduction.hpp` explains the reduction, its arrays and the steps
of a run, with an example. Read it first.

Both versions run the searches in the same order, take the labels in the same order and
add the weights in the same order. So they give the same arrays, value for value.

This version differs in three ways. It reads the edges as rows, one list of pairs for
each node, the form in which the pure-Python `Graph` holds them. A search writes the
edges of a row to a list of this row, so no sort is needed: the searches run in the
order of the kept nodes, which is the order of a row. And a label holds its weights in
its entry of the queue.
"""

from array import array
from bisect import bisect_left
from heapq import heappop, heappush
from collections.abc import Iterable, Sequence
from itertools import accumulate, chain
from math import isfinite
from operator import add, le

from scgraph.array_checks import is_sorted_from_zero
from scgraph.errors import NegativeCycleError

# The edges of a graph as rows: for each node, the pairs (node that the edge goes
# to, weight of the edge). The weight is a number for one metric, and a tuple
# with one number for each metric for several metrics.
Rows = Sequence[Iterable[tuple[int, object]]]


class GraphReduction:
    """
    The reduction of a graph, for one metric or more. It is never changed, and
    several graphs can read it, each with the weights of one metric.

    The constructor reads its buffers in place and keeps them alive. Each array
    is then a read-only `memoryview`. The C++ class `scgraph.cpp.GraphReduction`
    has the same arguments and the same attributes.

    Args:
        node_is_reduced: 1 for a reduced node, 0 for a kept node (uint8, one
            for each node).
        node_chain_ids: The chain of a reduced node, -1 for a kept node (int32).
        node_first_edge_ids: The edges of the row of the node `node_id` in the
            reduced graph have the ids `node_first_edge_ids[node_id]` to
            `node_first_edge_ids[node_id + 1] - 1` (int32).
        edge_destination_node_ids: The kept node that the route of each edge
            leads to (int32).
        edge_nearest_hidden_node_ids: The nearest hidden node of each edge: the
            hidden node of its route next to the node of its row, or -1 (int32).
        edge_next_expanded_edge_ids: For each edge, the edge of the row of its
            nearest hidden node that stands for the rest of its route, or -1
            (int32). Empty for a reduction of one metric.
        weights_of_metrics: For each metric, the weight of each edge (float64).
        inverse_node_first_edge_ids: The rows of the reduced inverse graph. An
            edge of the row of a node stands for a route from a kept node to
            this node.
        inverse_edge_destination_node_ids: The kept node where the route of
            each edge starts.
        inverse_edge_nearest_hidden_node_ids: The nearest hidden node of each
            edge of the reduced inverse graph, or -1.
        inverse_edge_next_expanded_edge_ids: For each edge of the reduced
            inverse graph, the edge of the row of its nearest hidden node that
            stands for the rest of its route, or -1. Empty for a reduction of
            one metric.
        inverse_weights_of_metrics: For each metric, the weight of each edge of
            the reduced inverse graph.
        kept_node_count: The count of kept nodes.
        largest_finite_weights: For each metric, the largest finite weight of
            the reduced graph, 0 when it has none.
        median_finite_weights: For each metric, the median finite weight of the
            reduced graph, 0 when it has none.

    Raises:
        ValueError: The lengths of the arrays do not agree. The constructor
            reads no array, so that buffers of a mapped file cost no page.
    """

    def __init__(
        self,
        *,
        node_is_reduced: bytes | bytearray | memoryview,
        node_chain_ids: array | memoryview,
        node_first_edge_ids: array | memoryview,
        edge_destination_node_ids: array | memoryview,
        edge_nearest_hidden_node_ids: array | memoryview,
        edge_next_expanded_edge_ids: array | memoryview,
        weights_of_metrics: list[array | memoryview],
        inverse_node_first_edge_ids: array | memoryview,
        inverse_edge_destination_node_ids: array | memoryview,
        inverse_edge_nearest_hidden_node_ids: array | memoryview,
        inverse_edge_next_expanded_edge_ids: array | memoryview,
        inverse_weights_of_metrics: list[array | memoryview],
        kept_node_count: int,
        largest_finite_weights: list[float],
        median_finite_weights: list[float],
    ) -> None:
        def view(values):
            return memoryview(values).toreadonly()

        self.node_count = len(node_is_reduced)
        self.kept_node_count = kept_node_count
        self.largest_finite_weights = list(largest_finite_weights)
        self.median_finite_weights = list(median_finite_weights)
        self.node_is_reduced = view(node_is_reduced)
        self.node_chain_ids = view(node_chain_ids)
        self.node_first_edge_ids = view(node_first_edge_ids)
        self.edge_destination_node_ids = view(edge_destination_node_ids)
        self.edge_nearest_hidden_node_ids = view(edge_nearest_hidden_node_ids)
        self.edge_next_expanded_edge_ids = view(edge_next_expanded_edge_ids)
        self.weights_of_metrics = [
            view(weights) for weights in weights_of_metrics
        ]
        self.inverse_node_first_edge_ids = view(inverse_node_first_edge_ids)
        self.inverse_edge_destination_node_ids = view(
            inverse_edge_destination_node_ids
        )
        self.inverse_edge_nearest_hidden_node_ids = view(
            inverse_edge_nearest_hidden_node_ids
        )
        self.inverse_edge_next_expanded_edge_ids = view(
            inverse_edge_next_expanded_edge_ids
        )
        self.inverse_weights_of_metrics = [
            view(weights) for weights in inverse_weights_of_metrics
        ]
        metric_count = len(self.largest_finite_weights)
        is_valid = (
            len(self.node_chain_ids) == self.node_count
            and metric_count >= 1
            and len(self.median_finite_weights) == metric_count
        )
        for (
            node_first_edge_ids,
            edge_destination_node_ids,
            edge_nearest_hidden_node_ids,
            edge_next_expanded_edge_ids,
            weights_of_metrics,
        ) in (
            (
                self.node_first_edge_ids,
                self.edge_destination_node_ids,
                self.edge_nearest_hidden_node_ids,
                self.edge_next_expanded_edge_ids,
                self.weights_of_metrics,
            ),
            (
                self.inverse_node_first_edge_ids,
                self.inverse_edge_destination_node_ids,
                self.inverse_edge_nearest_hidden_node_ids,
                self.inverse_edge_next_expanded_edge_ids,
                self.inverse_weights_of_metrics,
            ),
        ):
            edge_count = len(edge_destination_node_ids)
            is_valid = (
                is_valid
                and len(node_first_edge_ids) == self.node_count + 1
                and len(edge_nearest_hidden_node_ids) == edge_count
                and len(edge_next_expanded_edge_ids) in (0, edge_count)
                and len(weights_of_metrics) == metric_count
                and all(
                    len(weights) == edge_count for weights in weights_of_metrics
                )
            )
        if not is_valid:
            raise ValueError(
                "the arrays of a reduction must have one value per node or per"
                " edge, for one metric at least"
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
    weights: array | memoryview,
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
) -> GraphReduction:
    """
    Build the reduction of a graph, for one metric or more.

    Args:
        node_first_edge_ids: The edges of the node `node_id` have the ids
            `node_first_edge_ids[node_id]` to
            `node_first_edge_ids[node_id + 1] - 1` (int32).
        edge_destination_node_ids: The node that each edge goes to (int32).
        weights_of_metrics: For each metric, one at least, the weight of each
            edge by edge id (float64). Infinity closes an edge. With one
            metric, a weight can be negative.
        node_is_reduced: One mark for each node: 1 for a node that a reduction
            rule marked, 0 for a kept node.

    Returns:
        The reduction. `scgraph/cpp/src/graph_reduction.hpp` explains it.

    Raises:
        ValueError: There is no metric, an array has a wrong length, an edge
            goes to a node that is not in the graph, or a weight is negative
            with several metrics.
        NegativeCycleError: A search met a cycle of negative length. The nodes
            of such a cycle are all reduced, or all reduced but one.
    """
    node_count = len(node_is_reduced)
    edge_count = len(edge_destination_node_ids)
    if (
        not weights_of_metrics
        or len(node_first_edge_ids) != node_count + 1
        or node_first_edge_ids[0] != 0
        or node_first_edge_ids[node_count] != edge_count
        or any(len(weights) != edge_count for weights in weights_of_metrics)
    ):
        raise ValueError(
            "expected one first edge id per node plus one, one mark per node,"
            " and one weight per edge for one metric at least"
        )
    if not is_sorted_from_zero(node_first_edge_ids):
        raise ValueError("node_first_edge_ids must be non-decreasing")
    if edge_count and not (
        0 <= min(edge_destination_node_ids)
        and max(edge_destination_node_ids) < node_count
    ):
        raise ValueError("an edge goes to a node that is not in the graph")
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
        rows, inverse_rows, node_is_reduced, metric_count
    )


def build_graph_reduction_from_rows(
    rows: Rows,
    inverse_rows: Rows,
    node_is_reduced: bytes | bytearray | memoryview | list[bool],
    metric_count: int,
) -> GraphReduction:
    """
    Build the reduction of a graph from its edges as rows, for a caller that
    holds them in this form: the pure-Python `Graph`. The result is the one of
    `build_graph_reduction`.

    Args:
        rows: For each node, the pairs (node that the edge goes to, weight of
            the edge), in the order of the edge ids. The weight is a number
            for one metric, and a tuple with one number for each metric for
            several metrics.
        inverse_rows: The same for the edges reversed: for each node, the
            pairs (node that the edge comes from, weight of the edge), in the
            order of the edge ids.
        node_is_reduced: One mark for each node, true for a reduced node.
        metric_count: The count of metrics.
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
                "reduce() found a cycle of negative length at node"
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
