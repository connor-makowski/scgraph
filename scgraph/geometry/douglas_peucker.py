"""Douglas-Peucker line simplification for coordinates and shape arrays."""

import math
from array import array
from collections.abc import Sequence
from scgraph.infrastructure.array_checks import is_sorted_from_zero
from scgraph.geometry.coordinates import UNITS_PER_DEGREE

__all__ = ["douglas_peucker"]

# Metres per 1e-7 degree of latitude
_METRES = 6371000.0 * math.pi / (180 * UNITS_PER_DEGREE)


def perpendicular_distance(
    point: Sequence[float],
    start: Sequence[float],
    end: Sequence[float],
) -> float:
    """Return the distance from a point to a line segment, in a plane.

    Args:
        point: The `[x, y]` coordinates of the point.
        start: The `[x, y]` coordinates of the start of the segment.
        end: The `[x, y]` coordinates of the end of the segment.

    Returns:
        The shortest Euclidean distance from the point to the segment, in the unit of
        the coordinates.
    """
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    t = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length2
    t = 0.0 if t < 0.0 else 1.0 if t > 1.0 else t
    proj_x = start[0] + t * dx
    proj_y = start[1] + t * dy
    return math.hypot(point[0] - proj_x, point[1] - proj_y)


def douglas_peucker(
    coords: list[list[int | float]],
    tolerance: float = 0.0,
    min_points: int = 2,
) -> list[list[int | float]]:
    """Simplify a line with the Ramer-Douglas-Peucker algorithm.

    The function keeps the two ends of the line. It drops a point between them when
    the point is within `tolerance` of the segment that joins the kept points around
    it.

    Args:
        coords: The `[x, y]` coordinates of the points of the line.
        tolerance: The largest distance from a dropped point to the simplified line,
            in the unit of the coordinates. The default, 0.0, drops only the points
            that are exactly on a straight line.
        min_points: The smallest number of points that the simplified line keeps.
            The default, 2, keeps at least the two ends.

    Returns:
        The `[x, y]` coordinates of the kept points.

    Raises:
        ValueError: `tolerance` is negative.
    """
    if tolerance < 0:
        raise ValueError("tolerance must be >= 0")
    if len(coords) <= min_points:
        return coords

    n = len(coords)
    max_distances = [0.0] * n
    keep = [False] * n
    keep[0] = True
    keep[-1] = True

    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        farthest_point_id = -1
        farthest_dist = tolerance
        for i in range(a + 1, b):
            d = perpendicular_distance(coords[i], coords[a], coords[b])
            if d > max_distances[i]:
                max_distances[i] = d
            if d > farthest_dist:
                farthest_point_id = i
                farthest_dist = d
        if farthest_point_id >= 0:
            keep[farthest_point_id] = True
            stack.append((a, farthest_point_id))
            stack.append((farthest_point_id, b))

    # Guarantee min_points by retaining points with the highest deviations
    kept_count = sum(keep)
    if kept_count < min_points:
        candidates = sorted(
            (i for i in range(1, n - 1) if not keep[i]),
            key=lambda i: max_distances[i],
            reverse=True,
        )
        for i in candidates[: min_points - kept_count]:
            keep[i] = True

    return [coords[i] for i in range(n) if keep[i]]


def simplify_shapes(
    shape_points: array | memoryview,
    edge_first_shape_point_ids: array | memoryview,
    endpoint_coords: array | memoryview,
    tolerance_meters: float,
) -> tuple[array, array]:
    """Simplify the shapes of many edges with the Douglas-Peucker algorithm.

    The shape of an edge is the list of points between its two nodes. The function
    drops a shape point when it is within `tolerance_meters` of the segment that joins
    the kept points around it. It measures this distance on a flat map around each
    edge.

    Args:
        shape_points: The shape points of all the edges, as int32 values in units of
            1e-7 degree: the latitude of a point, then its longitude.
        edge_first_shape_point_ids: For each edge, the id of its first shape point
            (int32), and one more value at the end. The points of shape `i` are
            the points `edge_first_shape_point_ids[i]`
            to `edge_first_shape_point_ids[i + 1] - 1`.
        endpoint_coords: Four int32 values for each shape, in units of 1e-7 degree:
            the latitude and the longitude of the origin, then of the destination.
            The function always keeps these two ends.
        tolerance_meters: The largest distance from a dropped point to the simplified
            shape, in meters. It is zero or more.

    Returns:
        `(kept_points, kept_edge_first_shape_point_ids)`: the kept shape points, and
        for each edge the id of its first kept point, in the layout of
        `shape_points` and `edge_first_shape_point_ids`.

    Raises:
        ValueError: `tolerance_meters` is negative, an array has the wrong length, or
            `edge_first_shape_point_ids` does not start at 0, or decreases.
    """
    shapes = len(edge_first_shape_point_ids) - 1
    if not tolerance_meters >= 0:
        raise ValueError("tolerance_meters must be >= 0")
    if (
        shapes < 0
        or len(shape_points) % 2
        or len(endpoint_coords) != 4 * shapes
    ):
        raise ValueError("expected two ints per point and four ends per shape")
    if edge_first_shape_point_ids[shapes] != len(
        shape_points
    ) // 2 or not is_sorted_from_zero(edge_first_shape_point_ids):
        raise ValueError(
            "edge_first_shape_point_ids must rise from 0 to the number of items"
        )

    kept, kept_edge_first_shape_point_ids = array("i"), array("i", [0])
    for s in range(shapes):
        lat0, lon0 = endpoint_coords[4 * s], endpoint_coords[4 * s + 1]
        kx = _METRES * math.cos(lat0 * math.pi / (180 * UNITS_PER_DEGREE))
        line = shape_points[
            2
            * edge_first_shape_point_ids[s] : 2
            * edge_first_shape_point_ids[s + 1]
        ]
        # The points of the shape on a flat map, in meters, with their position
        # along the shape: the ends are the positions 0 and `last`.
        flat_points = []
        for position, (latitude, longitude) in enumerate(
            zip(
                [lat0, *line[::2], endpoint_coords[4 * s + 2]],
                [lon0, *line[1::2], endpoint_coords[4 * s + 3]],
            )
        ):
            dlon = longitude - lon0
            if dlon > 1800000000:
                dlon -= 3600000000
            elif dlon < -1800000000:
                dlon += 3600000000
            flat_points.append(
                [dlon * kx, (latitude - lat0) * _METRES, position]
            )
        for _, _, position in douglas_peucker(flat_points, tolerance_meters)[
            1:-1
        ]:
            kept.extend(line[2 * position - 2 : 2 * position])
        kept_edge_first_shape_point_ids.append(len(kept) // 2)
    return kept, kept_edge_first_shape_point_ids
