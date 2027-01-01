"""
Order nodes along a Hilbert curve over latitude and longitude, so that nodes close on the
globe get close ids. Searches then read memory in fewer places, and a range of ids covers a
compact area.

The curve has order 16: longitude is scaled to x in [0, 2^16) and latitude to y in [0, 2^16),
cells of about 600 m by 300 m at the equator. Nodes in the same cell keep their relative order.

THE RANGES OF THE CURVE THAT COVER A BBOX

A user asks for the nodes inside a bounding box, such as the nodes around Paris. To compare
every node of a world network with the box takes seconds. The order of the nodes avoids most
of this work: the nodes near Paris are close on the curve, so they have close ids.

A "bbox" is such a box: `(south, west, north, east)`, in degrees. The "position" of a cell is
its rank on the curve, from 0. `find_curve_ranges_that_cover` gives the ranges of positions
that hold every cell of the bbox. The search then reads only the nodes in these ranges.

Example on a small grid of 4 x 4 cells. Each number is the position of a cell, and north is
at the top:

     5   6 |  9  10
     4   7 |  8  11
    -------+-------
     3   2 | 13  12
     0   1 | 14  15

A bbox touches the cells 1, 2, 13 and 14, in the middle of the south side. It gives two
ranges: the positions 1 to 2, and the positions 13 to 14.

The function finds these ranges without a look at each cell. It uses a property of the curve:
the curve visits every cell of a quarter of the grid before it leaves this quarter. The
south-west quarter is the range 0 to 3, the north-west quarter is the range 4 to 7, and so
on. The same is true for each quarter of a quarter. So the function starts with the whole
grid, and looks at one square at a time:

- The square is outside the bbox: the function drops it. In the example, it drops the two
  quarters of the north, which are 8 cells, in two steps.
- The square is inside the bbox: the function keeps its whole range.
- The bbox cuts the square: the function cuts the square into 4, and looks at each of them.

The real grid has 65536 x 65536 cells. There, the function does not cut a square of 128 x 128
cells: it keeps its whole range, of 128 x 128 = 16384 positions. Smaller squares would give
more ranges, and each range needs two binary searches. So the ranges can also hold some nodes
just outside the bbox. The caller compares the point of each node with the bbox.

Example: the bbox of Paris `(48.6, 1.9, 49.1, 2.8)` touches four squares of 128 x 128 cells.
They form one square of 256 x 256 cells, so the result is one range of 65536 positions.
"""

from array import array
from collections.abc import Sequence

from scgraph.geometry.coordinates import get_units_per_degree

__all__ = ["get_hilbert_order"]

CURVE_ORDER = 16
# Recorded in network files' headers; changing it means raising PIPELINE_VERSION in each
# scgraph/pipelines/*.py, so that cached builds are built again
NODE_ORDER = "hilbert"
# `find_curve_ranges_that_cover` does not cut a square of this side. Such a square is about
# 80 km by 40 km at the equator
SIDE_OF_SMALLEST_SQUARE_IN_CELLS = 128


def _find_cell_of_point(latitude, longitude):
    """Return the column and the row of the grid cell that holds a point. The column 0 is
    at longitude -180, and the row 0 is at the South Pole. A point outside the grid gets
    the closest cell."""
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
    position = _find_position_of_cell(*_find_cell_of_point(latitude, longitude))
    return node_mode_id << 2 * CURVE_ORDER | position


def _find_position_of_cell(x, y):
    """Return the position on the curve of the cell in the column `x` and the row `y`."""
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
    """Return the position of a node on the Hilbert curve. This is the `hilbert_key` of
    its point with the node mode id 0.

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
    side_of_smallest_square_in_cells: int = SIDE_OF_SMALLEST_SQUARE_IN_CELLS,
) -> list[tuple[int, int]]:
    """Return the ranges of positions on the Hilbert curve that hold every point of a
    bbox. The module docstring explains them, with an example.

    Args:
        bbox: `(south, west, north, east)`, in degrees. When the west is larger than the
            east, the bbox crosses longitude 180.
        side_of_smallest_square_in_cells: The function does not cut a square of this side.
            It is a power of 2. With a smaller side, the ranges hold fewer points outside
            the bbox, but there are more ranges.

    Returns:
        The ranges, from the lowest position to the highest. Each one is
        `(first position, position after the last one)`. Two ranges that touch are
        joined. The position of a point is its `hilbert_key`.
    """
    south, west, north, east = bbox
    crosses_longitude_180 = west > east
    # A user gives an infinite side for "no limit". It becomes the border of the grid,
    # because an infinite value has no cell
    south, north = (min(90.0, max(-90.0, value)) for value in (south, north))
    west, east = (min(180.0, max(-180.0, value)) for value in (west, east))
    side_of_grid = 1 << CURVE_ORDER
    first_column, first_row = _find_cell_of_point(south, west)
    last_column, last_row = _find_cell_of_point(north, east)
    # A bbox that crosses longitude 180 has two parts: one at the east border of the grid,
    # and one at its west border. Each part has its first and its last column
    columns_of_parts = (
        [(0, last_column), (first_column, side_of_grid - 1)]
        if crosses_longitude_180
        else [(first_column, last_column)]
    )
    ranges = []
    # The squares to look at: the column and the row of the south-west cell, the side in
    # cells, then the first and the last column of the part of the bbox. The search starts
    # with the whole grid
    squares = [(0, 0, side_of_grid, *columns) for columns in columns_of_parts]
    while squares:
        x, y, side, first_column, last_column = squares.pop()
        if (
            x > last_column
            or y > last_row
            or x + side <= first_column
            or y + side <= first_row
        ):
            continue
        is_inside = (
            first_column <= x
            and x + side - 1 <= last_column
            and first_row <= y
            and y + side - 1 <= last_row
        )
        if is_inside or side == side_of_smallest_square_in_cells:
            # A square has side**2 positions, and the first one is a multiple of side**2.
            # So the position of any cell of the square gives the first position. Example
            # with a side of 2: the cell 13 is in the square 13 // 4 * 4 = 12 to 15
            first_position = _find_position_of_cell(x, y) // side**2 * side**2
            ranges.append((first_position, first_position + side**2))
        else:
            half = side // 2
            squares += [
                (x + dx, y + dy, half, first_column, last_column)
                for dx in (0, half)
                for dy in (0, half)
            ]
    # Two squares side by side often have ranges that touch: (0, 4) and (4, 8) become (0, 8)
    joined_ranges = []
    for first_position, end_position in sorted(ranges):
        if joined_ranges and first_position <= joined_ranges[-1][1]:
            joined_ranges[-1] = (
                joined_ranges[-1][0],
                max(end_position, joined_ranges[-1][1]),
            )
        else:
            joined_ranges.append((first_position, end_position))
    return joined_ranges
