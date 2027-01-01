"""
This module is the pure-Python version of the C++ kernel
`find_pareto_paths_gap_by_gap`. It finds the Pareto paths between two sets of
nodes for two metrics when one search makes too many labels. This module is
internal.

A "Pareto path" is a path that no other path beats, for example in hours and in
euros together. The "front" is the list of the Pareto paths, from the fastest to
the cheapest. A "label" is a path from the origin to one node, which
`find_pareto_paths` keeps in memory. On a trip between continents, this search
finds the fast paths, such as those by plane, makes too many labels, and stops
before the slow and cheap ones, such as those by ship. This module then finds a few
paths far from each other, without labels. They divide the front into "gaps", and
each gap is searched alone.

Example: six paths join two places, with their (hours, euros): P1 (1, 20),
P2 (2, 12), P3 (3, 8), P4 (6, 5), P5 (10, 3) and P6 (18, 1). The tolerance is 0.1,
and the first search stops before it finds a path.

| Step | What the run finds                  | What is left to search              |
|------|-------------------------------------|-------------------------------------|
| 3    | P1, the path with the fewest hours  | Below 20 / 1.1 = 18.18 euros        |
| 3    | P6, the path with the fewest euros  | Also below 18 / 1.1 = 16.36 hours   |
| 4    | P3, the best mix of hours and euros | A gap before P3, and a gap after it |
| 3    | P2, in the gap before P3            | Nothing in this gap                 |
| 3    | P4 and P5, in the gap after P3      | Below 9.09 hours and 4.55 euros     |
| 5    | Nothing, in a search with labels    | Nothing                             |

The limit is 16.36 hours and not 18, because of the tolerance. A path of 16.36 hours
or more needs no search. P6 "stands for" it: P6 has at most 1.1 times its hours, and no
path has fewer euros.

`scgraph/cpp/src/pareto_gaps.hpp` explains each step of this example, the data, and why
no good path is lost. The code below has the same step numbers.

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
    """The part of the network that a gap needs: some edges, and the nodes that they
    join. A search in it is much faster than in the whole network. Its nodes and its
    edges get new ids, from 0. `network_node_ids` and `network_edge_ids` give, by new
    id, their ids in the network."""

    node_first_edge_ids: array
    edge_destination_node_ids: array
    weights_of_metrics: list[array]
    network_node_ids: array | range
    network_edge_ids: array | range
    origin_node_ids: list[int]
    destination_node_ids: list[int]


@dataclass
class Gap:
    """A place in the front where paths can still be missing. The paths to find have a
    first total of `first_total_at_start` or more, and both their totals are below
    `total_limits`. They take only the edges of `part`."""

    first_total_at_start: float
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
    arguments. This search can stop at `max_search_labels` and miss paths. Then,
    if the query has two metrics, a `dominance_tolerance` above 0 and no
    `max_paths`, find the missing paths gap by gap.

    Returns:
        The paths and `first_key_at_stop`, as `find_pareto_paths` returns them.
        `first_key_at_stop` is infinity when no gap is left. Otherwise, paths
        can be missing above this total of the first metric.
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

    # 2. The first gap: from the first total where the search stopped, without
    # limits, with the whole network as its part. A weight of infinity closes an
    # edge. An edge that is closed in one metric gets infinity in both, so that no
    # search of one metric alone takes it.
    weight_pairs_of_edges = [
        pair if inf not in pair else (inf, inf)
        for pair in zip(*weights_of_metrics)
    ]
    network = NetworkPart(
        node_first_edge_ids,
        edge_destination_node_ids,
        [array("d", weights) for weights in zip(*weight_pairs_of_edges)],
        range(len(node_first_edge_ids) - 1),
        range(len(edge_destination_node_ids)),
        origin_node_ids,
        destination_node_ids,
    )
    gaps = [Gap(first_key_at_stop, (inf, inf), network)]
    # The paths found so far. Each one is a pair: its two totals, and the path with
    # its ids in the network
    known_paths = [_get_known_path(network, path) for path in paths]

    # The last gap of the list holds the paths with the smallest first totals
    first_key_at_stop = inf
    while gaps:
        # 3. Take the last gap, and lower its limits
        gap = gaps.pop()
        part, first_total_at_start = gap.part, gap.first_total_at_start
        total_limits = list(gap.total_limits)
        for totals, _ in known_paths:
            # This known path is close to the start of the gap. So it stands for
            # each path of the gap that has this limit in euros, or more
            if totals[0] <= tolerance_factor * first_total_at_start:
                total_limits[1] = min(
                    total_limits[1], totals[1] / tolerance_factor
                )
        reversed_edges = reverse_edges(
            part.node_first_edge_ids, part.edge_destination_node_ids
        )
        # A path has three totals here, by total id: 0 and 1 are its totals in the
        # two metrics, and 2 is its weighted sum. The first list holds the weights
        # of the edges for each of them. The second list holds, for each of them,
        # the smallest total from an origin to each node, and from each node to a
        # destination
        weights_by_total_id, totals_of_nodes_by_total_id = [
            *part.weights_of_metrics
        ], []
        smallest_totals = []
        for metric_id, weights in enumerate(part.weights_of_metrics):
            smallest_total, path_with_totals, totals_of_nodes = (
                _find_path_with_smallest_total(part, weights, reversed_edges)
            )
            smallest_totals.append(smallest_total)
            totals_of_nodes_by_total_id.append(totals_of_nodes)
            if path_with_totals and all(
                map(lt, path_with_totals[0], total_limits)
            ):
                known_paths.append(path_with_totals)
                other_metric_id = 1 - metric_id
                total_limits[other_metric_id] = (
                    path_with_totals[0][other_metric_id] / tolerance_factor
                )
        if (
            total_limits[0] <= max(smallest_totals[0], first_total_at_start)
            or total_limits[1] <= smallest_totals[1]
        ):
            continue  # The gap is empty: no path is below both limits

        # 4. Divide the gap at the path with the smallest weighted sum. The
        # coefficient of a metric is the size of the gap in the other metric, so
        # that to cross the whole gap counts the same in both metrics
        coefficients = (
            total_limits[1] - smallest_totals[1],
            total_limits[0] - smallest_totals[0],
        )
        weighted_sums = array(
            "d",
            (
                coefficients[0] * first_weight + coefficients[1] * second_weight
                for first_weight, second_weight in zip(*part.weights_of_metrics)
            ),
        )
        _, path_with_totals, totals_of_nodes = _find_path_with_smallest_total(
            part, weighted_sums, reversed_edges
        )
        weights_by_total_id.append(weighted_sums)
        totals_of_nodes_by_total_id.append(totals_of_nodes)
        if path_with_totals and all(map(lt, path_with_totals[0], total_limits)):
            known_paths.append(path_with_totals)
            first_total, second_total = path_with_totals[0]
            # The gap after the path, then the gap before it: their start and
            # their limits. The run takes the last one first
            new_gaps = [
                (
                    max(first_total_at_start, first_total),
                    (total_limits[0], second_total / tolerance_factor),
                ),
                (
                    first_total_at_start,
                    (first_total / tolerance_factor, total_limits[1]),
                ),
            ]
        else:
            # 5. One label search of the gap. If it stops, divide what is left of
            # the gap at the middle of its first totals, such as its hours.
            paths, first_key_at_stop = find_pareto_paths(
                part.node_first_edge_ids,
                part.edge_destination_node_ids,
                part.weights_of_metrics,
                part.origin_node_ids,
                part.destination_node_ids,
                max_paths=0,
                dominance_tolerance=dominance_tolerance,
                max_search_labels=max_search_labels,
                limits=GapLimits(
                    total_limits, coefficients, totals_of_nodes[1]
                ),
            )
            known_paths.extend(_get_known_path(part, path) for path in paths)
            if first_key_at_stop == inf:
                continue
            first_key_at_stop = max(first_key_at_stop, first_total_at_start)
            if total_limits[0] <= tolerance_factor * first_total_at_start:
                break  # The gap is too narrow to divide
            first_total_at_middle = (first_key_at_stop + total_limits[0]) / 2
            new_gaps = [
                (first_total_at_middle, total_limits),
                (first_key_at_stop, (first_total_at_middle, total_limits[1])),
            ]
            first_key_at_stop = inf
        for first_total_at_start_of_new_gap, limits in new_gaps:
            # Not sum(), which rounds in another way than the C++ kernel
            weighted_sum_of_limits = (
                coefficients[0] * limits[0] + coefficients[1] * limits[1]
            )
            smaller_part = _keep_edges_below_limits(
                part,
                weights_by_total_id,
                totals_of_nodes_by_total_id,
                [*limits, weighted_sum_of_limits],
            )
            if smaller_part.origin_node_ids:
                gaps.append(
                    Gap(first_total_at_start_of_new_gap, limits, smaller_part)
                )

    # 6. The known paths that no other known path dominates, in the order of
    # their totals. In this order, each path has at least the hours of the paths
    # before it. So it must have fewer euros
    paths, last_second_total = [], inf
    for totals, path in sorted(known_paths):
        if totals[1] < last_second_total:
            last_second_total = totals[1]
            paths.append(path)
    return paths, first_key_at_stop


def _get_known_path(
    part: NetworkPart, path: tuple[list[int], list[int]]
) -> tuple[list[float], tuple[list[int], list[int]]]:
    # Return the two totals of a path of the part, and this path with its ids in
    # the network
    node_ids, edge_ids = path
    totals = [0.0, 0.0]
    for edge_id in edge_ids:
        for metric_id, weights in enumerate(part.weights_of_metrics):
            totals[metric_id] += weights[edge_id]
    return totals, (
        [part.network_node_ids[node_id] for node_id in node_ids],
        [part.network_edge_ids[edge_id] for edge_id in edge_ids],
    )


def _find_path_with_smallest_total(
    part: NetworkPart, weights: array, reversed_edges: tuple
) -> tuple[float, tuple | None, tuple[list[float], list[float]]]:
    # Find the path of the part with the smallest total of `weights`, such as the
    # path with the fewest hours. Return three things:
    # 1. This smallest total, or infinity when no path joins the ends.
    # 2. The path, as `_get_known_path` returns it, or None without a path.
    # 3. Two lists by node id: the smallest total from an origin node to each node,
    #    and from each node to a destination node. They tell which edges a path
    #    below the limits can take.
    from_origin, _ = find_smallest_totals(
        part.origin_node_ids,
        weights,
        part.node_first_edge_ids,
        range(len(weights)),
        part.edge_destination_node_ids,
    )
    to_destination, next_edge_ids = find_smallest_totals(
        part.destination_node_ids, weights, *reversed_edges
    )
    first_node_id = min(part.origin_node_ids, key=to_destination.__getitem__)
    smallest_total, known_path = to_destination[first_node_id], None
    if smallest_total != inf:
        path = ([first_node_id], [])
        while (edge_id := next_edge_ids[path[0][-1]]) != -1:
            path[0].append(part.edge_destination_node_ids[edge_id])
            path[1].append(edge_id)
        known_path = _get_known_path(part, path)
    return smallest_total, known_path, (from_origin, to_destination)


def _keep_edges_below_limits(
    part: NetworkPart,
    weights_by_total_id: list[array],
    totals_of_nodes_by_total_id: list[tuple[list[float], list[float]]],
    limits_by_total_id: list[float],
) -> NetworkPart:
    # Return a smaller part, for a new gap. It keeps an edge when a path below the
    # limits can take it.
    # A path has three totals, by total id: one in each metric, and its weighted
    # sum. The best path through an edge has the sum of three numbers: the smallest
    # total from an origin node to the edge, the weight of the edge, and the
    # smallest total from the edge to a destination node. Each of its three totals
    # must be below the limit.
    # Example: the edge 0 -> 1 weighs 5 euros, and from node 1 no path has less
    # than 5 euros. With a limit of 9.09 euros, no path of the gap takes this edge.
    first_edge_ids, edge_destination_ids = (
        part.node_first_edge_ids,
        part.edge_destination_node_ids,
    )
    kept_edge_ids_of_nodes = [
        [
            edge_id
            for edge_id in range(
                first_edge_ids[node_id], first_edge_ids[node_id + 1]
            )
            if all(
                from_origin[node_id]
                + weights[edge_id]
                + to_destination[edge_destination_ids[edge_id]]
                < limit
                for (from_origin, to_destination), weights, limit in zip(
                    totals_of_nodes_by_total_id,
                    weights_by_total_id,
                    limits_by_total_id,
                )
            )
        ]
        for node_id in range(len(first_edge_ids) - 1)
    ]
    kept_edge_ids = list(chain.from_iterable(kept_edge_ids_of_nodes))
    kept_node_ids = {edge_destination_ids[edge_id] for edge_id in kept_edge_ids}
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
        array(
            "i",
            (new_node_ids[edge_destination_ids[id]] for id in kept_edge_ids),
        ),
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
