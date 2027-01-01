"""
Order nodes along a Hilbert curve over latitude and longitude, so that nodes close on the
globe get close ids. Searches then read memory in fewer places, and a range of ids covers a
compact area.

The curve has order 16: longitude is scaled to x in [0, 2^16) and latitude to y in [0, 2^16),
cells of about 600 m by 300 m at the equator. Nodes in the same cell keep their relative order.

THE RANGES OF THE CURVE THAT COVER A BBOX

A bbox is a rectangle `(south, west, north, east)`. Its nodes are not one range of ids, but
they are in a few ranges, because of a property of the curve. Cut the grid into 4 squares,
then each square into 4, and so on. The curve visits every cell of such a square before it
leaves the square. So a square of 128 x 128 cells is one range of 16384 positions, and this
range starts at a multiple of 16384.

`find_curve_ranges_that_cover` starts with the whole grid. It drops a square outside the
bbox, and keeps the range of a square inside it. It cuts any other square into 4, down to
squares of 128 x 128 cells by default, and keeps the whole range of such a square. Smaller squares
would give more ranges, and each range needs two binary searches. So the ranges hold every
point of the bbox, and also some points near its border.

Example: the bbox `(0, 0, 90, 180)` is the north-east quarter of the grid. The curve visits
the quarters in the order south-west, north-west, north-east, south-east. So the bbox is
the range from 2 x 4^15 to 3 x 4^15. The bbox of Paris `(48.6, 1.9, 49.1, 2.8)` touches four
squares of 128 x 128 cells. They form one square of 256 x 256 cells, so they give one range
of 65536 positions.
"""

from array import array
from collections.abc import Sequence

from scgraph.geometry.coordinates import get_units_per_degree

__all__ = ["get_hilbert_order"]

CURVE_ORDER = 16
# Recorded in network files' headers; changing it means raising PIPELINE_VERSION in each
# scgraph/pipelines/*.py, so that cached builds are built again
NODE_ORDER = "hilbert"
# The side, in cells, of the smallest squares of `find_curve_ranges_that_cover`: about
# 80 km by 40 km at the equator
SIDE_OF_SMALLEST_SQUARE = 128


def _find_cell(latitude, longitude):
    """The column and the row of the grid cell that holds a point. A point outside the
    grid takes the closest cell."""
    side = 1 << CURVE_ORDER
    return (
        min(side - 1, max(0, int((longitude + 180.0) / 360.0 * side))),
        min(side - 1, max(0, int((latitude + 90.0) / 180.0 * side))),
    )


def hilbert_key(
    latitude: float, longitude: float, node_mode_id: int = 0
) -> int:
    """Return the key that orders the nodes of a network file: the node mode id,
    then the position of the point on the Hilbert curve.

    The position is from 0 to 4^16 - 1, so the node mode id goes above it in the
    same integer. Example: the node mode id 1 and the position 5 give
    `1 << 32 | 5`, which is 4294967301. With the default node mode id 0, the key is
    the position.
    """
    position = _find_position(*_find_cell(latitude, longitude))
    return node_mode_id << 2 * CURVE_ORDER | position


def _find_position(x, y):
    """The position on the curve of the grid cell in the column x and the row y."""
    position, s = 0, 1 << CURVE_ORDER - 1
    while s:
        rx = 1 if x & s else 0
        ry = 1 if y & s else 0
        position += s * s * ((3 * rx) ^ ry)
        if not ry:
            if rx:
                x, y = s - 1 - x, s - 1 - y
            x, y = y, x
        s >>= 1
    return position


def get_key_of_node(node_points: array | memoryview, node_id: int) -> int:
    """Return the `hilbert_key` of a node, without its node mode id.

    Args:
        node_points: The latitude, then the longitude, of each node, as a network file
            stores them.
        node_id: The id of the node.
    """
    units_per_degree = get_units_per_degree(node_points)
    return hilbert_key(
        node_points[2 * node_id] / units_per_degree,
        node_points[2 * node_id + 1] / units_per_degree,
    )


def get_hilbert_order(
    points: list[list[float]], node_mode_ids: list[int] | None = None
) -> list[int]:
    """Return the ids of the nodes in Hilbert order.

    Args:
        points: The point of each node, as `[latitude, longitude]`.
        node_mode_ids: The node mode of each node, as a number. The nodes are then
            ordered by node mode first, and along the curve inside each node mode. The
            nodes of one node mode stay together.

    Returns:
        `order`, where `order[new_id]` is the old id of the node. Nodes with the
        same point keep their order: the nodes of a junction stay together, the
        node of the junction first
        (`scgraph.network_model.turn_restrictions.find_nodes_of_junction`).
    """
    if node_mode_ids is None:
        return sorted(range(len(points)), key=lambda i: hilbert_key(*points[i]))
    return sorted(
        range(len(points)),
        key=lambda i: hilbert_key(*points[i], node_mode_ids[i]),
    )


def find_curve_ranges_that_cover(
    bbox: Sequence[float],
    side_of_smallest_square: int = SIDE_OF_SMALLEST_SQUARE,
) -> list[tuple[int, int]]:
    """Return the ranges of positions on the Hilbert curve that hold every point of a
    bbox.

    Args:
        bbox: `(south, west, north, east)`, in degrees. A west larger than the east
            crosses longitude 180.
        side_of_smallest_square: The side, in cells, of the smallest square that the
            search cuts. It is a power of 2. A smaller side gives ranges closer to the
            bbox, and more of them.

    Returns:
        The ranges, as `(first position, position after the last one)`. They rise, and
        a gap separates two ranges. The module docstring explains them. A position is
        the `hilbert_key` of a point.
    """
    south, west, north, east = bbox
    crosses_longitude_180 = west > east
    # An infinite value has no cell, so it becomes the border of the grid
    south, north = (min(90.0, max(-90.0, value)) for value in (south, north))
    west, east = (min(180.0, max(-180.0, value)) for value in (west, east))
    side_of_grid = 1 << CURVE_ORDER
    first_x, first_y = _find_cell(south, west)
    last_x, last_y = _find_cell(north, east)
    # The first and the last column of each part of the bbox, on both sides of
    # longitude 180
    columns_of_parts = (
        [(0, last_x), (first_x, side_of_grid - 1)]
        if crosses_longitude_180
        else [(first_x, last_x)]
    )
    ranges = []
    squares = [(0, 0, side_of_grid, *columns) for columns in columns_of_parts]
    while squares:
        x, y, side, first_x, last_x = squares.pop()
        if (
            x > last_x
            or y > last_y
            or x + side <= first_x
            or y + side <= first_y
        ):
            continue
        is_inside = (
            first_x <= x
            and x + side - 1 <= last_x
            and first_y <= y
            and y + side - 1 <= last_y
        )
        if is_inside or side == side_of_smallest_square:
            # The position of one cell of the square gives the range of the square
            first = _find_position(x, y) // side**2 * side**2
            ranges.append((first, first + side**2))
        else:
            half = side // 2
            squares += [
                (x + dx, y + dy, half, first_x, last_x)
                for dx in (0, half)
                for dy in (0, half)
            ]
    # Join the ranges that touch
    joined = []
    for first, last in sorted(ranges):
        if joined and first <= joined[-1][1]:
            joined[-1] = joined[-1][0], max(last, joined[-1][1])
        else:
            joined.append((first, last))
    return joined
