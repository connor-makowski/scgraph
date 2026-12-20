"""Read and simplify GeoJSON files of lines.

`read_line_pieces` cuts the lines of a GeoJSON file into the pieces of a network, for
`GeoGraph.load_from_geojson`. `simplify_geojson` rounds the coordinates, simplifies each
line, and merges all lines into one MultiLineString. A user calls it to simplify the
lines before a read.
"""

import json
import logging
import os
from collections import Counter

from scgraph.geometry.coordinates import hard_round
from scgraph.network_assembly.polylines import PieceArrays, cut_polylines
from scgraph.network_model.network_file import NO_CLASS_ID, check_class_count
from scgraph.infrastructure.deprecations import warn_deprecated_parameter
from scgraph.geometry.douglas_peucker import douglas_peucker
from scgraph.geometry.visvalingam import visvalingam
from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)


__all__ = [
    "format_coord_list",
    "format_coord_tuple",
    "lessThanAbs",
    "simplify_geojson",
]


def lessThanAbs(  # noqa: N802 (public since 3.6.0)
    threshold: float, a: float
) -> int | float:
    """Bring a longitude within [-threshold, threshold]: longitudes beyond 180 wrap around
    the globe; values in the range, including -threshold and threshold, are unchanged.
    """
    if -threshold <= a <= threshold:
        return a
    return (a + threshold) % (2 * threshold) - threshold


def _latitude(value):
    if not -90 <= value <= 90:
        raise ValueError(f"Latitude {value} is outside [-90, 90]")
    return value


def format_coord_tuple(
    coord: Sequence[float], round_to: int = 3
) -> tuple[float, float]:
    # Rounded again after the wrap, whose floating point noise (-169.15020000000004 for
    # 190.8498) would make two nodes of one point
    return (
        hard_round(round_to, lessThanAbs(180, hard_round(round_to, coord[0]))),
        _latitude(hard_round(round_to, coord[1])),
    )


def format_coord_list(coord: Sequence[float], round_to: int = 3) -> list[float]:
    # Rounded again after the wrap, whose floating point noise (-169.15020000000004 for
    # 190.8498) would make two nodes of one point
    return [
        hard_round(round_to, lessThanAbs(180, hard_round(round_to, coord[0]))),
        _latitude(hard_round(round_to, coord[1])),
    ]


def simplify_geojson(
    filename_in: str | os.PathLike,
    filename_out: str | os.PathLike | None = None,
    precision: int = 4,
    pct_to_keep: float = 100,
    min_points: int = 3,
    silent: bool | None = None,
    *,
    algorithm: str | Callable = "visvalingam",
    tolerance_degrees: float = 0.0,
) -> list[list[list[float]]]:
    """
    Simplify the GeoJSON features by rounding coordinates and ensuring all geometries are MultiLineStrings.
    Removes empty features or features with only single points after simplification.
    Merges all LineStrings into a single MultiLineString to cut down on data size.
    Removes all features and properties except for the line / multi line coordinates.

    Args:

    - filename_in: Input GeoJSON file path
        - Type: str
        - Note: Must be either a FeatureCollection or GeometryCollection.

    Optional Args:

    - filename_out: Output GeoJSON file path
        - Defaults to None, meaning the output will not be written to a file.
    - precision: Decimal places to round coordinates
    - pct_to_keep: Percentage of the interior line points to keep (0.0 to 100.0)
        - Note: Used when algorithm is 'visvalingam'. See `visvalingam` function for how this is applied.
    - min_points: Minimum number of points to keep in the simplified line
        - Note: Applied across all simplification algorithms.
    - silent: Deprecated and without effect. scgraph reports its messages through `logging`.
    - algorithm: Simplification algorithm to use
        - Options: 'visvalingam' (default), 'douglas_peucker', or a custom callable `(coords, min_points=...)`
    - tolerance_degrees: Distance threshold for 'douglas_peucker', in degrees
        - Default: 0.0 (removes strictly colinear points)

    Returns:

    - All cleaned coordinates as a single MultiLineString.
        - If `filename_out` is provided, this will be written into a GeoJSON file.
        - Note: Always returns a GeometryCollection with a single MultiLineString containing all cleaned coordinates.
    """
    warn_deprecated_parameter("silent", silent)
    data = json.load(open(filename_in, "r"))
    if data["type"] == "FeatureCollection":
        features = data["features"]
        geometries = [feature.get("geometry", {}) for feature in features]
    elif data["type"] == "GeometryCollection":
        geometries = data["geometries"]
    else:
        raise ValueError(f"Unsupported GeoJSON type: {data['type']}")

    # Clean the features
    # Round all coordinates to {precision} decimal places
    single_multi_line = []
    idx = 0
    for geometry in geometries:
        geom_type = geometry.get("type")
        # Get all coordinates as multi line strings
        if geom_type == "LineString":
            coordinates = [geometry.get("coordinates", [])]
        elif geom_type == "MultiLineString":
            coordinates = geometry.get("coordinates", [])
        else:
            continue  # Skip non-line geometries

        for line in coordinates:
            idx += 1
            new_line = []
            prev_coord = None
            for coord in line:
                new_coord = format_coord_list(coord, round_to=precision)
                if new_coord != prev_coord:
                    new_line.append(new_coord)
                    prev_coord = new_coord
            if len(new_line) > 1:
                if algorithm == "visvalingam":
                    simplified = visvalingam(
                        new_line,
                        pct_to_keep=pct_to_keep,
                        min_points=min_points,
                    )
                elif algorithm == "douglas_peucker":
                    simplified = douglas_peucker(
                        new_line,
                        tolerance=tolerance_degrees,
                        min_points=min_points,
                    )
                elif callable(algorithm):
                    simplified = algorithm(new_line, min_points=min_points)
                else:
                    raise ValueError(
                        f"Unsupported simplification algorithm: {algorithm}. "
                        "Choose 'visvalingam', 'douglas_peucker', or provide a callable."
                    )
                single_multi_line.append(simplified)
    logger.info(
        "Read %d geometries from %s: kept %d of %d lines",
        len(geometries),
        filename_in,
        len(single_multi_line),
        idx,
    )

    if isinstance(filename_out, str):
        with open(filename_out, "w") as f:
            json.dump(
                {
                    "type": "GeometryCollection",
                    "geometries": [
                        {
                            "type": "MultiLineString",
                            "coordinates": single_multi_line,
                        }
                    ],
                },
                f,
            )
        logger.info("Wrote %s", filename_out)
    return single_multi_line


def read_line_pieces(
    filename: str | os.PathLike,
    *,
    class_property: str | None,
    max_km_between_nodes: float,
    decimal_places_of_coordinates: int,
) -> tuple[PieceArrays, list[str]]:
    """Cut the lines of a GeoJSON file into the pieces of a network.

    The read rounds each point to `decimal_places_of_coordinates`, as
    `simplify_geojson` does. The points of the lines that round to one place are one
    "vertex". Two points with the same latitude, at longitude 180 and at -180, are one
    place too: the vertex keeps the longitude of the first of them in the file. A
    vertex that two lines share, or that one line passes twice, is a junction.
    `scgraph.network_assembly.polylines.cut_polylines` then cuts each line at its
    junctions, at its last point, and where a piece reaches `max_km_between_nodes`.
    A line goes both ways.

    Example: the lines A-B-C and B-D share the point B. With `max_km_between_nodes`
    above their lengths, the pieces are A-B, B-C and B-D.

    Args:
        filename: The path of a FeatureCollection or a GeometryCollection. The read
            keeps its LineString and MultiLineString geometries.
        class_property: The property of a feature that gives the class of its edges,
            or None for edges without a class. A value that is not a string is read as
            its text. A feature without this property gives edges without a class.
        max_km_between_nodes: The length in km at which a line is cut.
        decimal_places_of_coordinates: The decimal places of the rounded points.

    Returns:
        `(pieces, class_names)`. The id of a vertex is the position of its point
        among the points of the file, each counted once, in the order of the file.
        Release 3.6.0 gave this id to the node of each point. `class_names` lists the
        classes in alphabetical order. The class id of a piece is the position of its
        class in this list.

    Raises:
        ValueError: The file is not a collection, a latitude is outside [-90, 90],
            or `class_property` gives more than 255 classes.
    """
    with open(filename, "r") as file:
        data = json.load(file)
    if data["type"] == "FeatureCollection":
        features = [
            (feature.get("geometry") or {}, feature.get("properties") or {})
            for feature in data["features"]
        ]
    elif data["type"] == "GeometryCollection":
        features = [(geometry, {}) for geometry in data["geometries"]]
    else:
        raise ValueError(f"Unsupported GeoJSON type: {data['type']}")
    lines = []  # (class name, points) for each line of two points or more
    # RFC 7946 cuts a line at longitude 180: one line ends at 180 and the next starts
    # at -180, one meridian. The first of the two points in the file gives the point
    # of both ends, so that they are one vertex and the lines join.
    first_point_at_180 = {}  # latitude -> point
    for geometry, properties in features:
        if geometry.get("type") == "LineString":
            coordinates = [geometry.get("coordinates", [])]
        elif geometry.get("type") == "MultiLineString":
            coordinates = geometry.get("coordinates", [])
        else:
            continue
        class_name = properties.get(class_property) if class_property else None
        for line in coordinates:
            points = []
            for lon_lat in line:
                point = format_coord_tuple(
                    lon_lat, decimal_places_of_coordinates
                )
                if abs(point[0]) == 180:
                    point = first_point_at_180.setdefault(point[1], point)
                if not points or point != points[-1]:
                    points.append(point)
            if len(points) > 1:
                lines.append(
                    (None if class_name is None else str(class_name), points)
                )
    class_names = sorted({name for name, _ in lines} - {None})
    check_class_count(len(class_names))
    class_ids = {name: class_id for class_id, name in enumerate(class_names)}
    vertex_ids = {}  # the id of each rounded (longitude, latitude) point
    for _, points in lines:
        for point in points:
            vertex_ids.setdefault(point, len(vertex_ids))
    use_counts = Counter(
        vertex_ids[point] for _, points in lines for point in points
    )
    junctions = {
        vertex_id for vertex_id, count in use_counts.items() if count > 1
    }
    pieces = PieceArrays(tolerance_meters=None)
    for class_name, points in lines:
        # A vertex is (id, [latitude, longitude])
        vertices = [
            (vertex_ids[point], [point[1], point[0]]) for point in points
        ]
        point_of_vertex = dict(vertices)
        for origin_id, destination_id, km, direction, shape in cut_polylines(
            (0, vertices), junctions, max_km_between_nodes
        ):
            pieces.append(
                origin_id,
                destination_id,
                km,
                direction,
                [point_of_vertex[origin_id], point_of_vertex[destination_id]],
                shape,
                class_ids.get(class_name, NO_CLASS_ID) if class_names else None,
            )
    pieces.flush()
    logger.info(
        "Read %d lines of %s into %d pieces",
        len(lines),
        filename,
        len(pieces.km),
    )
    return pieces, class_names
