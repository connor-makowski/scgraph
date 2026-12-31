"""
This module is the pure-Python version of the C++ kernel
`find_pareto_paths_gap_by_gap`. It finds the Pareto paths between two sets of
nodes for two metrics when one search makes too many labels. This module is
internal.
`scgraph/cpp/src/pareto_gaps.hpp` explains the algorithm, its data and its steps,
with an example. It defines the words gap, limit and known path. Read it first.

Both versions do the same steps, and add the weights in the same order. So they
return the same paths, in the same order.
"""

from array import array
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import accumulate, chain
from math import inf
from operator import lt

from scgraph.search.pareto_paths import (
    GapLimits,
    find_pareto_paths,
    find_smallest_totals,
    reverse_edges,
)


@dataclass
class NetworkPart:
    """A part of the network: some of its edges, and the nodes that they join. The
    nodes and the edges have ids of their own in the part. `network_node_ids` and
    `network_edge_ids` give their ids in the network."""

    node_first_edge_ids: array
    edge_destination_node_ids: array
    weights_of_metrics: list[array]
    network_node_ids: array | range
    network_edge_ids: array | range
    origin_node_ids: list[int]
    destination_node_ids: list[int]


@dataclass
class Gap:
    """The paths of `part` whose first total is `least_first_total` or more, and
    whose totals are below `total_limits`."""

    least_first_total: float
    total_limits: Sequence[float]
    part: NetworkPart


def find_pareto_paths_gap_by_gap(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    weights_of_metrics: list[array | memoryview],
    origin_node_ids: list[int],
    destination_node_ids: list[int],
    *,
    max_paths: int,
    dominance_tolerance: float,
    max_search_labels: int,
) -> tuple[list[tuple[list[int], list[int]]], float]:
    """
    Return the Pareto paths that `find_pareto_paths` returns, with the same
    arguments. When this search stops at `max_search_labels`, and the query has
    two metrics, a `dominance_tolerance` above 0 and no `max_paths`, find the
    other paths gap by gap.

    Returns:
        The paths and `first_key_at_stop`, as `find_pareto_paths` returns them.
        `first_key_at_stop` is infinity when no gap is left.
    """
    # 1. One label search of the whole front
    paths, first_key_at_stop = find_pareto_paths(
        node_first_edge_ids,
        edge_destination_node_ids,
        weights_of_metrics,
        origin_node_ids,
        destination_node_ids,
        max_paths=max_paths,
        dominance_tolerance=dominance_tolerance,
        max_search_labels=max_search_labels,
    )
    tolerance_factor = 1.0 + dominance_tolerance
    if (
        first_key_at_stop == inf
        or len(weights_of_metrics) != 2
        or max_paths
        or tolerance_factor == 1.0
    ):
        return paths, first_key_at_stop

    # 2. The first gap holds the paths from the first key where the search
    # stopped. Its part is the whole network. An edge that one metric closes is
    # closed in both.
    open_weights = [
        pair if inf not in pair else (inf, inf)
        for pair in zip(*weights_of_metrics)
    ]
    network = NetworkPart(
        node_first_edge_ids,
        edge_destination_node_ids,
        [array("d", weights) for weights in zip(*open_weights)],
        range(len(node_first_edge_ids) - 1),
        range(len(edge_destination_node_ids)),
        origin_node_ids,
        destination_node_ids,
    )
    gaps = [Gap(first_key_at_stop, (inf, inf), network)]
    # The totals of each known path, and the path in the network
    known_paths = [_get_known_path(network, path) for path in paths]

    # The last gap of the list holds the paths with the smallest first totals
    first_key_at_stop = inf
    while gaps:
        # 3. Take the last gap, and lower its limits
        gap = gaps.pop()
        part, least_first_total = gap.part, gap.least_first_total
        total_limits = list(gap.total_limits)
        for totals, _ in known_paths:
            # A known path that is close in the first metric to every path of
            # the gap
            if totals[0] <= tolerance_factor * least_first_total:
                total_limits[1] = min(
                    total_limits[1], totals[1] / tolerance_factor
                )
        reversed_edges = reverse_edges(
            part.node_first_edge_ids, part.edge_destination_node_ids
        )
        # A gap has one limit for each metric, then one for the weighted sum
        weights_of_limits, totals_of_limits = [*part.weights_of_metrics], []
        smallest_totals = []
        for metric_id, weights in enumerate(part.weights_of_metrics):
            smallest_total, path, totals_by_node = _find_path(
                part, weights, reversed_edges
            )
            smallest_totals.append(smallest_total)
            totals_of_limits.append(totals_by_node)
            if path and all(map(lt, path[0], total_limits)):
                known_paths.append(path)
                other_id = 1 - metric_id
                total_limits[other_id] = path[0][other_id] / tolerance_factor
        if (
            total_limits[0] <= max(smallest_totals[0], least_first_total)
            or total_limits[1] <= smallest_totals[1]
        ):
            continue  # The gap has no path

        # 4. Divide the gap at the path with the smallest weighted sum
        coefficients = (
            total_limits[1] - smallest_totals[1],
            total_limits[0] - smallest_totals[0],
        )
        sums = array(
            "d",
            (
                coefficients[0] * first_weight + coefficients[1] * second_weight
                for first_weight, second_weight in zip(*part.weights_of_metrics)
            ),
        )
        _, path, totals_by_node = _find_path(part, sums, reversed_edges)
        weights_of_limits.append(sums)
        totals_of_limits.append(totals_by_node)
        if path and all(map(lt, path[0], total_limits)):
            known_paths.append(path)
            first_total, second_total = path[0]
            new_gaps = [
                (
                    max(least_first_total, first_total),
                    (total_limits[0], second_total / tolerance_factor),
                ),
                (
                    least_first_total,
                    (first_total / tolerance_factor, total_limits[1]),
                ),
            ]
        else:
            # 5. One label search of the gap. If it stops, divide the gap in the
            # middle.
            paths, first_key_at_stop = find_pareto_paths(
                part.node_first_edge_ids,
                part.edge_destination_node_ids,
                part.weights_of_metrics,
                part.origin_node_ids,
                part.destination_node_ids,
                max_paths=0,
                dominance_tolerance=dominance_tolerance,
                max_search_labels=max_search_labels,
                limits=GapLimits(total_limits, coefficients, totals_by_node[1]),
            )
            known_paths.extend(_get_known_path(part, path) for path in paths)
            if first_key_at_stop == inf:
                continue
            first_key_at_stop = max(first_key_at_stop, least_first_total)
            if total_limits[0] <= tolerance_factor * least_first_total:
                break  # The gap is too narrow to divide
            middle = (first_key_at_stop + total_limits[0]) / 2
            new_gaps = [
                (middle, total_limits),
                (first_key_at_stop, (middle, total_limits[1])),
            ]
            first_key_at_stop = inf
        for new_least_first_total, limits in new_gaps:
            # Not sum(), which rounds in another way than the C++ kernel
            limit_of_sums = (
                coefficients[0] * limits[0] + coefficients[1] * limits[1]
            )
            kept_part = _keep_edges_below_limits(
                part,
                weights_of_limits,
                totals_of_limits,
                [*limits, limit_of_sums],
            )
            if kept_part.origin_node_ids:
                gaps.append(Gap(new_least_first_total, limits, kept_part))

    # 6. The known paths that no other known path dominates, in the order of
    # their totals
    paths, last_second_total = [], inf
    for totals, path in sorted(known_paths):
        if totals[1] < last_second_total:
            last_second_total = totals[1]
            paths.append(path)
    return paths, first_key_at_stop


def _get_known_path(
    part: NetworkPart, path: tuple[list[int], list[int]]
) -> tuple[list[float], tuple[list[int], list[int]]]:
    # The two totals of a path of the part, and the path in the network
    node_ids, edge_ids = path
    totals = [0.0, 0.0]
    for edge_id in edge_ids:
        for metric_id, weights in enumerate(part.weights_of_metrics):
            totals[metric_id] += weights[edge_id]
    return totals, (
        [part.network_node_ids[node_id] for node_id in node_ids],
        [part.network_edge_ids[edge_id] for edge_id in edge_ids],
    )


def _find_path(
    part: NetworkPart, weights: array, reversed_edges: tuple
) -> tuple[float, tuple | None, tuple[list[float], list[float]]]:
    # The smallest total of `weights` of a path, the known path that has it (None
    # without a path), and, by node, the smallest total from an origin node and
    # the smallest total to a destination node
    from_origin, _ = find_smallest_totals(
        part.origin_node_ids,
        weights,
        part.node_first_edge_ids,
        range(len(weights)),
        part.edge_destination_node_ids,
    )
    to_destination, edge_ids = find_smallest_totals(
        part.destination_node_ids, weights, *reversed_edges
    )
    first_node_id = min(part.origin_node_ids, key=to_destination.__getitem__)
    smallest_total, known_path = to_destination[first_node_id], None
    if smallest_total != inf:
        path = ([first_node_id], [])
        while (edge_id := edge_ids[path[0][-1]]) != -1:
            path[0].append(part.edge_destination_node_ids[edge_id])
            path[1].append(edge_id)
        known_path = _get_known_path(part, path)
    return smallest_total, known_path, (from_origin, to_destination)


def _keep_edges_below_limits(
    part: NetworkPart,
    weights_of_limits: list[array],
    totals_of_limits: list[tuple[list[float], list[float]]],
    limits: list[float],
) -> NetworkPart:
    # The part with the edges that a path below the limits can take. The path has
    # three totals: one in each metric, and its weighted sum. For each of them,
    # the smallest total from an origin node, the weight of the edge and the
    # smallest total to a destination node are together below the limit.
    first_ids, next_node_ids = (
        part.node_first_edge_ids,
        part.edge_destination_node_ids,
    )
    kept_edge_ids_of_nodes = [
        [
            edge_id
            for edge_id in range(first_ids[node_id], first_ids[node_id + 1])
            if all(
                totals[node_id]
                + weights[edge_id]
                + next_totals[next_node_ids[edge_id]]
                < limit
                for (totals, next_totals), weights, limit in zip(
                    totals_of_limits, weights_of_limits, limits
                )
            )
        ]
        for node_id in range(len(first_ids) - 1)
    ]
    kept_edge_ids = list(chain.from_iterable(kept_edge_ids_of_nodes))
    kept_node_ids = {next_node_ids[edge_id] for edge_id in kept_edge_ids}
    kept_node_ids.update(
        node_id for node_id, ids in enumerate(kept_edge_ids_of_nodes) if ids
    )
    # The id in the new part of each kept node
    new_node_ids = {
        node_id: new_id for new_id, node_id in enumerate(sorted(kept_node_ids))
    }
    edge_counts = (
        len(kept_edge_ids_of_nodes[node_id]) for node_id in new_node_ids
    )
    return NetworkPart(
        array("i", accumulate(edge_counts, initial=0)),
        array("i", (new_node_ids[next_node_ids[id]] for id in kept_edge_ids)),
        [
            array("d", map(weights.__getitem__, kept_edge_ids))
            for weights in part.weights_of_metrics
        ],
        array("i", map(part.network_node_ids.__getitem__, new_node_ids)),
        array("i", map(part.network_edge_ids.__getitem__, kept_edge_ids)),
        [new_node_ids[id] for id in part.origin_node_ids if id in new_node_ids],
        [
            new_node_ids[id]
            for id in part.destination_node_ids
            if id in new_node_ids
        ],
    )
