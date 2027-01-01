"""
Pure-Python version of the C++ kernels that compute the weight of each edge in a
metric: `compute_weights_from_km`, `close_edges` and `compute_weighted_sum`, and of the
kernel `check_edge_weights`, which checks the weights of a metric. This module is internal.
`scgraph/cpp/src/metric_weights.hpp` explains the kernels, their parameters and their
steps. Read it first.

Both versions make the same operations on each weight, in the same order. So they
return the same weights, bit for bit.

This version differs in one way: a pass over all the edges runs in C (`map`,
`compress`, `translate`), not in a Python loop. Step 1 multiplies every edge by the weight
per km of its class. It then visits the edges with a known speed limit, and writes
infinity on the edges of a closed class. Steps 2 and 3 visit only the edges
that leave or enter a hub. Step 4 checks the weights at the end.
"""

from array import array
from bisect import bisect_right
from itertools import compress, count, repeat
from math import inf
from operator import add, mul, not_

# The speed limits are 16-bit numbers
SPEED_LIMIT_COUNT = 65536


def compute_weights_from_km(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    lengths_km: array | memoryview,
    edge_class_ids: array | memoryview,
    node_mode_ids: array | memoryview,
    class_weights_per_km: array | memoryview,
    hub_weights: array | memoryview,
    edge_speed_limits_in_hundredths_of_km_per_hour: (
        array | memoryview | None
    ) = None,
    weights_per_km_at_limits: array | memoryview | None = None,
) -> array:
    """
    Return the float64 weight of each edge, in the order of the edge ids: the weight
    per km of its class times its km, plus the weight of each hub that it leaves or
    enters. A closed edge has the weight infinity. With speed limits, an edge with a known
    speed limit takes its weight per km from `weights_per_km_at_limits`, by its limit.

    Raises:
        ValueError: The lengths of the arrays do not agree, or a weight is below zero
            or not a number.
    """
    node_count, edge_count = len(node_first_edge_ids) - 1, len(
        edge_destination_node_ids
    )
    class_count = len(class_weights_per_km)
    if (
        node_count < 0
        or len(node_mode_ids) != node_count
        or len(lengths_km) != edge_count
        or len(edge_class_ids) != edge_count
    ):
        raise ValueError(
            "expected one node mode per node, and one length and one class per edge"
        )
    if class_count == 0 or len(hub_weights) % class_count != 0:
        raise ValueError("expected one hub weight per node mode and per class")
    limits = edge_speed_limits_in_hundredths_of_km_per_hour
    if limits is not None and (
        len(limits) != edge_count
        or weights_per_km_at_limits is None
        or len(weights_per_km_at_limits) != SPEED_LIMIT_COUNT
    ):
        raise ValueError(
            "expected one speed limit per edge, and one weight per km for each of the 65536 speed limits"
        )
    if max(node_mode_ids, default=-1) >= len(hub_weights) // class_count:
        raise ValueError(
            "an edge has a class without a weight per km, or a node has a node mode without hub weights"
        )
    try:
        # 1. The weight per km of the class times the km, or infinity for a closed class
        # A list holds the weights per km as Python floats: an array would make a new
        # float at each read
        weights_per_km = map(
            list(class_weights_per_km).__getitem__, edge_class_ids
        )
        weights = array("d", map(mul, lengths_km, weights_per_km))
        if limits is not None:
            for edge_id in compress(count(), limits):
                # The weight of a class without a weight is not a number: the edge keeps it,
                # and step 4 refuses it
                if class_weights_per_km[edge_class_ids[edge_id]] >= 0.0:
                    weights[edge_id] = (
                        weights_per_km_at_limits[limits[edge_id]]
                        * lengths_km[edge_id]
                    )
        is_closed = bytes(
            weight_per_km == inf for weight_per_km in class_weights_per_km
        )
        if 1 in is_closed:
            closed_edges = bytes(edge_class_ids).translate(
                is_closed.ljust(256, b"\0")
            )
            for edge_id in compress(count(), closed_edges):
                weights[edge_id] = inf

        # For each node, 1 if a class has a weight at a hub of the node mode of the
        # node, else 0. `translate` maps the node mode of each node in C.
        is_hub_mode = bytes(
            any(hub_weights[first : first + class_count])
            for first in range(0, len(hub_weights), class_count)
        )
        is_hub = bytes(node_mode_ids).translate(is_hub_mode.ljust(256, b"\0"))
        if 1 in is_hub:
            # 2. The weight of the hub that the edge leaves
            for origin_id in compress(count(), is_hub):
                hub_weights_start = node_mode_ids[origin_id] * class_count
                for edge_id in range(
                    node_first_edge_ids[origin_id],
                    node_first_edge_ids[origin_id + 1],
                ):
                    weight = hub_weights[
                        hub_weights_start + edge_class_ids[edge_id]
                    ]
                    if weight != 0.0:
                        weights[edge_id] += weight
            # 3. The weight of the hub that the edge enters
            for edge_id in compress(
                count(), map(is_hub.__getitem__, edge_destination_node_ids)
            ):
                hub_weights_start = (
                    node_mode_ids[edge_destination_node_ids[edge_id]]
                    * class_count
                )
                weight = hub_weights[
                    hub_weights_start + edge_class_ids[edge_id]
                ]
                if weight != 0.0:
                    weights[edge_id] += weight
    except IndexError:
        raise ValueError(
            "an edge has a class without a weight per km, or a node has a node mode without hub weights"
        ) from None

    # 4. A weight below zero or not a number
    check_edge_weights(node_first_edge_ids, edge_destination_node_ids, weights)
    return weights


def is_refused_weight(weight: float) -> bool:
    """Return True for a weight below zero or not a number. A search needs weights
    of zero or more. Infinity is allowed: it closes an edge. A comparison with a value
    that is not a number is false, so the test also refuses it."""
    return not weight >= 0.0


def check_edge_weights(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    weights: array | memoryview,
) -> None:
    """
    Raise a ValueError when a weight is below zero or not a number.

    Raises:
        ValueError: The arrays do not have one weight per edge, or a weight is
            refused. The message names the two nodes of the first such edge.
    """
    if len(weights) != len(edge_destination_node_ids):
        raise ValueError("expected one weight per edge")
    # `0.0 <= weight` is `not is_refused_weight(weight)`, in a loop that runs in C
    if all(map((0.0).__le__, weights)):
        return
    edge_id = next(
        edge_id
        for edge_id, weight in enumerate(weights)
        if is_refused_weight(weight)
    )
    # The origin is the last node whose first edge id is not above edge_id
    origin_id = bisect_right(node_first_edge_ids, edge_id) - 1
    raise ValueError(
        f"The weight of the edge from node {origin_id} to node "
        f"{edge_destination_node_ids[edge_id]} is below zero or not a number"
    )


def close_edges(
    weights: array | memoryview, edge_is_open: bytes | memoryview
) -> array:
    """
    Return the same weights, with infinity for each edge that is not open.

    Args:
        weights: The float64 weight of each edge.
        edge_is_open: One byte for each edge: 1 for an open edge, 0 for a closed one.

    Raises:
        ValueError: The arrays do not have one value for each edge.
    """
    if len(weights) != len(edge_is_open):
        raise ValueError("expected one weight and one flag per edge")
    closed = array("d", weights)
    for edge_id in compress(count(), map(not_, edge_is_open)):
        closed[edge_id] = inf
    return closed


def compute_weighted_sum(
    weights_of_metrics: list[array | memoryview],
    coefficients: array | memoryview,
) -> array:
    """
    Return the float64 weight of each edge in a weighted sum of metrics: the sum of
    its weight in each metric times the coefficient of the metric. An edge that is
    closed in one of the metrics has the weight infinity.

    Raises:
        ValueError: The lengths of the arrays do not agree.
    """
    if not weights_of_metrics or len(coefficients) != len(weights_of_metrics):
        raise ValueError(
            "expected one coefficient per metric, and one metric at least"
        )
    edge_count = len(weights_of_metrics[0])
    if any(len(weights) != edge_count for weights in weights_of_metrics):
        raise ValueError("expected one weight per edge in each metric")
    terms = (
        map(mul, repeat(coefficient), weights)
        for coefficient, weights in zip(coefficients, weights_of_metrics)
    )
    sums = array("d", next(terms))
    for term in terms:
        sums = array("d", map(add, sums, term))
    return sums
