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

With a `dominance_tolerance` above 0, the search also merges the labels of one node that
have nearly the same totals. The part THE TOLERANCE of `pareto_paths.hpp` explains why no
good path is lost. Here is its example, with a tolerance of 0.1. Two roads, X and Y, join
node 0 to node 1, and the search needs only one label at node 1:

| label at node 1           | hours | euros | its path             |
|---------------------------|-------|-------|----------------------|
| the label of X, pending   | 10    | 23    | X                    |
| the new label of Y        | 11    | 20    | Y                    |
| the label that stays      | 10    | 20    | Y, with (11, 20)     |

1. The "merged totals" are the smaller total in each metric: 10 hours and 20 euros.
2. A path can stand for both labels when each of its totals is at most 1.1 times the
   merged total. The limits are 11 hours and 22 euros. X has 23 euros, which is too much.
   Y has 11 hours and 20 euros.
3. So one label stays, with two rows of totals: the merged totals, and the totals of Y.
   The merged totals order the queue, and they remember the 10 hours of X. The next merge
   compares a path with these 10 hours, so several errors of 10 % do not add up.
"""

from array import array
from collections import defaultdict
from heapq import heapify, heappop, heappush
from itertools import accumulate, repeat
from math import inf
from operator import add, le
from typing import NamedTuple


class GapLimits(NamedTuple):
    """Tell `find_pareto_paths` to look for the paths of one gap only. A "gap" is a
    small piece of the front, such as the paths with less than 9 hours and less than
    9 euros (`pareto_gaps.py`).

    A path of the gap has a total below `total_limits` in each of the two metrics. Its
    "weighted sum", `coefficients[0]` * first total + `coefficients[1]` * second
    total, is below the weighted sum of the two limits.
    `smallest_sums_to_destination` holds, by node id, the smallest weighted sum of a
    path from this node to a destination node."""

    total_limits: tuple[float, float]
    coefficients: tuple[float, float]
    smallest_sums_to_destination: list[float]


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
        limits: With `limits`, the search looks only for the paths of one gap,
            a small piece of the front (`GapLimits`). The query then has two
            metrics.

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
    # With a tolerance above 0, two labels of one node with nearly the same
    # totals merge into one. This dict holds the labels that a new label can
    # merge with: the pending labels that no other label replaced. They are in
    # the dict by node id, then by label id. Each label is a tuple of four parts:
    # its merged totals, the totals of its path, the id of its predecessor and
    # the id of its last edge
    tolerance_factor = 1.0 + dominance_tolerance
    merges_close_labels = tolerance_factor > 1.0
    mergeable_labels = defaultdict(dict)
    zero_totals = (0.0,) * len(weights_of_metrics)
    queue = []
    for node_id in origin_node_ids:
        key = tuple(
            lower_bounds[node_id] for lower_bounds in lower_bounds_of_metrics
        )
        if inf not in key:
            queue.append((key, len(label_node_ids), zero_totals))
            parts_of_label = (zero_totals, zero_totals, -1, -1)
            mergeable_labels[node_id][len(label_node_ids)] = parts_of_label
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
    # For each path found, the pair (totals of the path, id of its label), and
    # the same totals without the first one
    labels_of_found_paths, found_totals = [], []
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
        if merges_close_labels:
            parts_of_label = mergeable_labels[node_id].pop(label_id, None)
            if parts_of_label is None:  # Another label replaced this one
                continue
            path_totals = parts_of_label[1]
        node_totals = permanent_totals.get(node_id)
        if node_totals and _is_dominated(node_totals, totals[1:], 1.0):
            continue
        if found_totals and _is_dominated(
            found_totals, key[1:], tolerance_factor
        ):
            continue
        permanent_totals.setdefault(node_id, []).append(totals[1:])
        if is_destination[node_id]:
            if merges_close_labels:
                # The queue compares the merged totals, and not the totals of
                # the paths. So the path of this label can dominate a path found
                # before it
                labels_of_found_paths = [
                    found_path
                    for found_path in labels_of_found_paths
                    if not all(map(le, path_totals, found_path[0]))
                ]
            labels_of_found_paths.append((path_totals, label_id))
            found_totals.append(path_totals[1:])
            if len(labels_of_found_paths) == max_paths:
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
            # A closed edge, a node from which no path reaches a destination, or a
            # label that no path of the gap can continue
            if inf in next_key or (
                limits is not None
                and not _can_end_below_limits(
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
            if merges_close_labels:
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
    # labels. The queue returned the merged labels in the order of their merged
    # totals, so sort them by the totals of their paths.
    paths = []
    for _, label_id in sorted(labels_of_found_paths):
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
    new_label: tuple, labels_at_node: dict[int, tuple], tolerance_factor: float
) -> tuple | None:
    # Before the search creates `new_label`, merge into it each label of
    # `labels_at_node` that is close to it, and remove this label from the dict.
    # Each label is a tuple of four parts, as in `mergeable_labels`. Return the
    # four parts of the label to create. Return None when the new label adds
    # nothing: the merged totals of a label of the node are not above its own.
    # The docstring of this file gives an example.
    for label_id, pending_label in list(labels_at_node.items()):
        merged_totals = tuple(map(min, new_label[0], pending_label[0]))
        if merged_totals == pending_label[0]:
            return None
        highest_accepted_totals = [
            total * tolerance_factor for total in merged_totals
        ]
        for _, path_totals, *predecessor_and_edge in (new_label, pending_label):
            if all(map(le, path_totals, highest_accepted_totals)):
                new_label = (merged_totals, path_totals, *predecessor_and_edge)
                del labels_at_node[label_id]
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


def _can_end_below_limits(
    limits: GapLimits, node_id: int, totals: tuple, key: tuple
) -> bool:
    # Whether a path through a label of the node can end below the limits of the gap,
    # in each metric and for the weighted sum. Without this test, the search of a
    # small gap would make the labels of the whole front. `totals` and `key` are
    # those of the label.
    (first_limit, second_limit), coefficients, smallest_sums_to_destination = (
        limits
    )
    first_coefficient, second_coefficient = coefficients
    return (
        key[0] < first_limit
        and key[1] < second_limit
        and first_coefficient * totals[0]
        + second_coefficient * totals[1]
        + smallest_sums_to_destination[node_id]
        < first_coefficient * first_limit + second_coefficient * second_limit
    )


def reverse_edges(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
) -> tuple[list[int], array, array]:
    """Return the edges sorted by the node that they go to, then by edge id. A
    search that starts at the destination needs this order: at each node, it reads
    the edges that arrive there. `find_smallest_totals` takes the three results:

    - For each node, the index of its first edge in this order.
    - The edge ids in this order.
    - By edge id, the node where the edge starts.

    Example: the edges 0 (0 -> 2), 1 (1 -> 2) and 2 (2 -> 1). In this order, they are
    2, 0, 1. The result is [0, 0, 1, 3], [2, 0, 1] and [0, 1, 2]."""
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
    """Return the best way from each node to a destination node, in one metric, as
    two lists by node id:

    - The smallest total of a path from the node to a node of
      `destination_node_ids`, or infinity when there is no path.
    - The edge that this path takes at the node, or -1 at a destination node and at
      a node without a path. To read the whole path, follow these edges until -1.

    This is Dijkstra's algorithm on the edges that `reverse_edges` returns, from
    every destination node at 0. The same function also gives the smallest total
    from an origin node to each node. For this, give the origin nodes as
    `destination_node_ids`, and the edges in their own direction."""
    totals = [inf] * (len(reverse_first_edge_ids) - 1)
    next_edge_ids = [-1] * len(totals)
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
                next_edge_ids[origin_id] = edge_id
                heappush(queue, (next_total, origin_id))
    return totals, next_edge_ids
