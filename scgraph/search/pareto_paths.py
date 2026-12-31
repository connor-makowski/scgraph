"""
This module is the pure-Python version of the C++ kernel `find_pareto_paths`. It finds
every Pareto path between two sets of nodes, for several metrics. This module is
internal.
`scgraph/cpp/src/pareto_paths.hpp` explains the algorithm, its data and its steps,
with an example. It defines the words label, total, key, first key and queue. Read it
first.

Both versions do each of these three things in the same order:

- They take the labels from the queue.
- They visit the edges of a node.
- They add the weights.

So they return the same paths, in the same order.

This version differs in two ways:

- The entry of a label in the queue holds all its keys, its label id and its totals.
  This entry is a Python tuple, and a Python tuple is already one object. The C++
  queue holds only the first key and the label id of each label. The C++ version
  stores the totals in the label arrays.
- With two metrics, the C++ version keeps one second total for each node. This version
  keeps the list of the second totals of each node, and reads its last item.
"""

from array import array
from collections import defaultdict
from heapq import heapify, heappop, heappush
from itertools import accumulate, repeat
from math import inf
from operator import add, le
from typing import NamedTuple


class GapLimits(NamedTuple):
    """The limits of a gap (`pareto_gaps.py`). A path of the gap has a total below
    the limit of each of the two metrics. So its weighted sum, with one
    coefficient for each metric, is below the weighted sum of the two limits.
    `smallest_sums` holds, for each node, the smallest weighted sum of the paths
    from this node to a destination node."""

    total_limits: tuple[float, float]
    coefficients: tuple[float, float]
    smallest_sums: list[float]


def find_pareto_paths(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    weights_of_metrics: list[array | memoryview],
    origin_node_ids: list[int],
    destination_node_ids: list[int],
    *,
    max_paths: int,
    dominance_tolerance: float,
    max_search_labels: int,
    limits: GapLimits | None = None,
) -> tuple[list[tuple[list[int], list[int]]], float]:
    """
    Return every Pareto path from a node of `origin_node_ids` to a node of
    `destination_node_ids`: every path that no other path dominates. A path
    dominates another when its total is not above the other's in any metric and
    its totals differ. Of several paths with the same totals, one is returned.

    Args:
        node_first_edge_ids: The edges of the node u have the ids
            node_first_edge_ids[u] to node_first_edge_ids[u + 1] - 1 (int32).
        edge_destination_node_ids: The node that each edge goes to (int32).
        weights_of_metrics: For each metric, two at least, the weight of each
            edge by edge id (float64, zero or more). Infinity closes an edge.
        origin_node_ids: The nodes where a path may start.
        destination_node_ids: The nodes where a path may end.
        max_paths: The largest count of paths to return, 0 for no limit. The
            search then stops at the paths with the smallest totals.
        dominance_tolerance: Each Pareto path has a returned path whose total,
            in every metric, is at most `1 + dominance_tolerance` times its own.
        max_search_labels: The search stops before it takes its next label when
            it has made more than `max_search_labels` labels, 0 for no limit. A
            label is a path from an origin node to one node.
        limits: The limits of a gap (`pareto_gaps.py`), for a search with two
            metrics. The search then looks only for the paths of this gap.

    Returns:
        The paths and `first_key_at_stop`. The paths are one pair (node ids,
        edge ids) for each Pareto path found, sorted by the total of the first
        metric, then of the next ones. Two edges can join the same two nodes:
        the edge ids say which one the path takes.
        `first_key_at_stop` is the first key of the next label when the search
        stopped at `max_search_labels`, and infinity otherwise. The paths then
        hold every Pareto path whose first total is below it.

    The caller checks every argument: the arrays of a graph, nodes of this
    graph as ends, `max_paths`, `dominance_tolerance` and `max_search_labels`.
    """
    node_count = len(node_first_edge_ids) - 1
    label_limit = max_search_labels or inf
    # 1. The lower bound of each node in each metric
    reversed_edges = reverse_edges(
        node_first_edge_ids, edge_destination_node_ids
    )
    lower_bounds_of_metrics = [
        find_smallest_totals(destination_node_ids, weights, *reversed_edges)[0]
        for weights in weights_of_metrics
    ]

    # 2. One label at each origin node, with zero totals
    label_node_ids, label_predecessor_ids = array("i"), array("i")
    label_edge_ids = array("i")
    # With a tolerance above 0, the mergeable labels of each node: by node id,
    # then by label id, the parts (merged totals, totals of the path,
    # predecessor id, edge id) of each label
    tolerance_factor = 1.0 + dominance_tolerance
    merges_labels = tolerance_factor > 1.0
    mergeable_labels = defaultdict(dict)
    zero_totals = (0.0,) * len(weights_of_metrics)
    queue = []
    for node_id in origin_node_ids:
        key = tuple(
            lower_bounds[node_id] for lower_bounds in lower_bounds_of_metrics
        )
        if inf not in key:
            queue.append((key, len(label_node_ids), zero_totals))
            label = (zero_totals, zero_totals, -1, -1)
            mergeable_labels[node_id][len(label_node_ids)] = label
            label_node_ids.append(node_id)
            label_predecessor_ids.append(-1)
            label_edge_ids.append(-1)
    heapify(queue)

    # 3. to 5. Take the smallest key, make the label permanent, extend it
    is_destination = bytearray(node_count)
    for node_id in destination_node_ids:
        is_destination[node_id] = 1
    # The last totals of the permanent labels of each node, by node id
    permanent_totals = {}
    # The totals of the path and the label id of each path found, and the last
    # totals of the paths found
    found_labels, found_totals = [], []
    first_key_at_stop = inf
    while queue:
        # The stop of step 5, between two labels: every pending label is in the
        # queue
        if len(label_node_ids) > label_limit:
            first_key_at_stop = queue[0][0][0]
            break
        key, label_id, totals = heappop(queue)
        node_id = label_node_ids[label_id]
        path_totals = totals
        if merges_labels:
            label = mergeable_labels[node_id].pop(label_id, None)
            if label is None:  # Another label replaced this one
                continue
            path_totals = label[1]
        node_totals = permanent_totals.get(node_id)
        if node_totals and _is_dominated(node_totals, totals[1:], 1.0):
            continue
        if found_totals and _is_dominated(
            found_totals, key[1:], tolerance_factor
        ):
            continue
        permanent_totals.setdefault(node_id, []).append(totals[1:])
        if is_destination[node_id]:
            if merges_labels:
                # The path of a merged label can dominate a path found before it
                found_labels = [
                    label
                    for label in found_labels
                    if not all(map(le, path_totals, label[0]))
                ]
            found_labels.append((path_totals, label_id))
            found_totals.append(path_totals[1:])
            if len(found_labels) == max_paths:
                break
            continue
        for edge_id in range(
            node_first_edge_ids[node_id], node_first_edge_ids[node_id + 1]
        ):
            next_node_id = edge_destination_node_ids[edge_id]
            edge_weights = [weights[edge_id] for weights in weights_of_metrics]
            next_totals = tuple(map(add, totals, edge_weights))
            next_lower_bounds = [
                lower_bounds[next_node_id]
                for lower_bounds in lower_bounds_of_metrics
            ]
            next_key = tuple(map(add, next_totals, next_lower_bounds))
            # A closed edge, or a node from which no path reaches a destination
            if inf in next_key or (
                limits is not None
                and not _is_below_limits(
                    limits, next_node_id, next_totals, next_key
                )
            ):
                continue
            next_node_totals = permanent_totals.get(next_node_id)
            if next_node_totals and _is_dominated(
                next_node_totals, next_totals[1:], 1.0
            ):
                continue
            if found_totals and _is_dominated(
                found_totals, next_key[1:], tolerance_factor
            ):
                continue
            next_predecessor_id, next_edge_id = label_id, edge_id
            if merges_labels:
                next_path_totals = tuple(map(add, path_totals, edge_weights))
                new_label = _merge_into_new_label(
                    (next_totals, next_path_totals, label_id, edge_id),
                    mergeable_labels[next_node_id],
                    tolerance_factor,
                )
                if new_label is None:
                    continue
                mergeable_labels[next_node_id][len(label_node_ids)] = new_label
                next_totals, _, next_predecessor_id, next_edge_id = new_label
                next_key = tuple(map(add, next_totals, next_lower_bounds))
            heappush(queue, (next_key, len(label_node_ids), next_totals))
            label_node_ids.append(next_node_id)
            label_predecessor_ids.append(next_predecessor_id)
            label_edge_ids.append(next_edge_id)

    # 6. The node ids and the edge ids of each path, from its predecessor
    # labels. The sort is for merged labels: the queue returns them in the order
    # of their merged totals.
    paths = []
    for _, label_id in sorted(found_labels):
        node_ids, edge_ids = [], []
        while label_id != -1:
            node_ids.append(label_node_ids[label_id])
            edge_ids.append(label_edge_ids[label_id])
            label_id = label_predecessor_ids[label_id]
        node_ids.reverse()
        edge_ids.pop()
        edge_ids.reverse()
        paths.append((node_ids, edge_ids))
    return paths, first_key_at_stop


def _merge_into_new_label(
    new_label: tuple, labels: dict[int, tuple], tolerance_factor: float
) -> tuple | None:
    # Merge mergeable labels of `labels` into `new_label`, a label of the same
    # node, and remove them from the dict. Return the parts of the merged label,
    # or None when the search needs no new label: the merged totals of a
    # mergeable label are not above the totals of `new_label`.
    for label_id, label in list(labels.items()):
        merged_totals = tuple(map(min, new_label[0], label[0]))
        if merged_totals == label[0]:
            return None
        limits = [total * tolerance_factor for total in merged_totals]
        for _, path_totals, *last_edge in (new_label, label):
            if all(map(le, path_totals, limits)):
                new_label = (merged_totals, path_totals, *last_edge)
                del labels[label_id]
                break
    return new_label


def _is_dominated(
    kept_totals: list[tuple], totals_after_first: tuple, tolerance_factor: float
) -> bool:
    # Whether a point of `kept_totals` is not above `totals_after_first` times
    # `tolerance_factor` in any metric after the first. The points came in the
    # order of their first total, so the first metric needs no test. With two
    # metrics, the second totals of the points decrease, so the last point
    # decides.
    if len(totals_after_first) == 1:
        return kept_totals[-1][0] <= totals_after_first[0] * tolerance_factor
    limits = [total * tolerance_factor for total in totals_after_first]
    return any(all(map(le, point, limits)) for point in kept_totals)


def _is_below_limits(
    limits: GapLimits, node_id: int, totals: tuple, key: tuple
) -> bool:
    # Whether a path can continue from a label of the node to a total below the
    # limits of the gap
    (first_limit, second_limit), coefficients, smallest_sums = limits
    first_coefficient, second_coefficient = coefficients
    return (
        key[0] < first_limit
        and key[1] < second_limit
        and first_coefficient * totals[0]
        + second_coefficient * totals[1]
        + smallest_sums[node_id]
        < first_coefficient * first_limit + second_coefficient * second_limit
    )


def reverse_edges(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
) -> tuple[list[int], array, array]:
    """Return the edges sorted by the node that they go to, then by edge id, as
    `find_smallest_totals` takes them: the index of the first edge of each node,
    the edge ids in this order, and the node where each edge starts, by edge
    id."""
    node_count = len(node_first_edge_ids) - 1
    edge_origin_node_ids = array("i")
    for node_id in range(node_count):
        edge_origin_node_ids.extend(
            repeat(
                node_id,
                node_first_edge_ids[node_id + 1] - node_first_edge_ids[node_id],
            )
        )
    reverse_edge_ids = array(
        "i",
        sorted(
            range(len(edge_destination_node_ids)),
            key=edge_destination_node_ids.__getitem__,
        ),
    )
    reverse_edge_counts = [0] * (node_count + 1)
    for node_id in edge_destination_node_ids:
        reverse_edge_counts[node_id + 1] += 1
    reverse_first_edge_ids = list(accumulate(reverse_edge_counts))
    return reverse_first_edge_ids, reverse_edge_ids, edge_origin_node_ids


def find_smallest_totals(
    destination_node_ids: list[int],
    weights: array | memoryview,
    reverse_first_edge_ids: list[int] | array | memoryview,
    reverse_edge_ids: array | range,
    edge_origin_node_ids: array | memoryview,
) -> tuple[list[float], list[int]]:
    """Return, for each node, the smallest total of the paths from this node to a
    node of `destination_node_ids`, or infinity, and the first edge of a path
    with this total, or -1. This is Dijkstra's algorithm on the edges that
    `reverse_edges` returns, from every destination node at 0. With the edges of
    the network as they are, and origin nodes as `destination_node_ids`, it
    returns the smallest total from an origin node to each node."""
    totals = [inf] * (len(reverse_first_edge_ids) - 1)
    edge_ids = [-1] * len(totals)
    queue = []
    for node_id in destination_node_ids:
        totals[node_id] = 0.0
        queue.append((0.0, node_id))
    heapify(queue)
    while queue:
        total, node_id = heappop(queue)
        if total > totals[node_id]:
            continue
        for reverse_id in range(
            reverse_first_edge_ids[node_id], reverse_first_edge_ids[node_id + 1]
        ):
            edge_id = reverse_edge_ids[reverse_id]
            origin_id = edge_origin_node_ids[edge_id]
            next_total = total + weights[edge_id]
            if next_total < totals[origin_id]:
                totals[origin_id] = next_total
                edge_ids[origin_id] = edge_id
                heappush(queue, (next_total, origin_id))
    return totals, edge_ids
