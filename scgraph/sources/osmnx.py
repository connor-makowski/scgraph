"""The reader of a graph of OSMnx.

OSMnx (https://osmnx.readthedocs.io) downloads the streets of a place from
OpenStreetMap, and gives them as a graph of networkx. This module turns the edges of
such a graph into the pieces of a network, for `GeoGraph.load_from_osmnx_graph`. The
assembly (`scgraph.network_assembly.assembly`) then builds the network from the pieces,
as for the other readers.

WHAT IT READS
    A node of OSMnx has its longitude `x` and its latitude `y`. Its id is its id in
    OpenStreetMap. An edge goes one way, from its first node to its second node. It
    has its `length` in meters, its `highway` value, and its `geometry`, a line of
    (longitude, latitude) points, when it is not a straight line. After
    `add_edge_travel_times` of OSMnx, it also has its `travel_time` in seconds. A
    street that goes both ways gives two edges, with the same points in reverse order.

HOW AN EDGE BECOMES PIECES
    1. The points of the geometry between the two nodes are the "shape points" of the
       edge (`array_views.get_shape_from_line`).
    2. The walk along the edge starts at the node with the lower id. So the two edges
       of a street that goes both ways are cut at the same points.
    3. `cut_polylines` cuts the edge where a piece reaches `max_km_between_nodes`. A
       cut point becomes a node, with an id below zero and below every id of OSMnx.
       The two edges of a street get the same node at a cut point.
    4. The pieces of an edge share its length and its travel time in proportion to
       their great-circle lengths.

    Example: an edge from node 1 to node 2 is 4.4 km long, with 4 segments of
    1.1 km, and takes 400 s. With `max_km_between_nodes` = 2, the walk cuts it at its
    second shape point. The two pieces are 2.2 km long and take 200 s each.
"""

from operator import index
from typing import TYPE_CHECKING

from scgraph.network_assembly.polylines import PieceArrays, cut_polylines
from scgraph.network_model.array_views import (
    ExternalNodeIds,
    get_shape_from_line,
)
from scgraph.network_model.network_file import NO_CLASS_ID

if (
    TYPE_CHECKING
):  # Only for annotations: osmnx and networkx are not dependencies.
    import networkx

# OSMnx gives a length in meters, and a network holds kilometers
METERS_PER_KM = 1000


def read_edge_pieces(
    osmnx_graph: "networkx.MultiDiGraph",
    *,
    max_km_between_nodes: float,
    decimal_places_of_coordinates: int,
    decimal_places_of_weights: int,
) -> tuple[PieceArrays, list[str]]:
    """Return the pieces of the edges of a graph of OSMnx.

    The module docstring gives the steps. The pieces carry the metric `travel_time`
    when every edge has a `travel_time`.

    Args:
        osmnx_graph: The graph of OSMnx.
        max_km_between_nodes: The length in km at which an edge is cut.
        decimal_places_of_coordinates: The decimal places of the rounded points.
        decimal_places_of_weights: The decimal places of the rounded lengths in km
            and travel times in seconds, of the edges and of their pieces.

    Returns:
        `(pieces, class_names)`. The id of a node is its id in OSMnx, when every id
        is an integer, and its position in `osmnx_graph.nodes` otherwise.
        `class_names` lists the `highway` values in alphabetical order: the first
        value when OSMnx gives a list. The class id of a piece is the position of its
        class in this list, or `NO_CLASS_ID` for an edge without `highway`.
    """
    points = {
        node: [
            round(data["y"], decimal_places_of_coordinates),
            round(data["x"], decimal_places_of_coordinates),
        ]
        for node, data in osmnx_graph.nodes(data=True)
    }
    try:
        vertex_ids = {node: index(node) for node in points}
    except TypeError:
        vertex_ids = {node: position for position, node in enumerate(points)}
    first_cut_id = ExternalNodeIds.get_first_added_id(
        min(vertex_ids.values(), default=0)
    )
    cut_ids = {}  # the id of each point of a shape, by its edge and its point
    edges = list(osmnx_graph.edges(data=True))
    has_travel_times = all("travel_time" in data for _, _, data in edges)

    def get_class_name(data):
        highway = data.get("highway")
        return highway[0] if isinstance(highway, list) else highway

    class_names = sorted(
        {get_class_name(data) for _, _, data in edges} - {None}
    )
    class_ids = {name: class_id for class_id, name in enumerate(class_names)}
    pieces = PieceArrays(
        tolerance_meters=None,
        metrics=("travel_time",) if has_travel_times else (),
    )
    for origin, destination, data in edges:
        origin_point, destination_point = points[origin], points[destination]
        # 1. The shape points
        line = [
            [
                round(latitude, decimal_places_of_coordinates),
                round(longitude, decimal_places_of_coordinates),
            ]
            for longitude, latitude in (
                data["geometry"].coords if "geometry" in data else ()
            )
        ]
        shape = get_shape_from_line(line, origin_point, destination_point)
        # 2. The walk starts at the lower id: direction -1 goes against the walk
        ends = (vertex_ids[origin], vertex_ids[destination])
        key = (min(ends), max(ends))
        vertices = [
            (ends[0], origin_point),
            *(
                (_get_cut_id(cut_ids, key, point, first_cut_id), point)
                for point in shape
            ),
            (ends[1], destination_point),
        ]
        direction = 1
        if ends[0] > ends[1]:
            vertices.reverse()
            direction = -1
        # 3. The cuts. 4. The shares of the length and of the travel time.
        edge_pieces = list(
            cut_polylines((direction, vertices), (), max_km_between_nodes)
        )
        total_km = sum(km for _, _, km, _, _ in edge_pieces)
        weights = [float(data["length"]) / METERS_PER_KM]
        if not weights[0] >= 0:  # also refuses NaN
            raise ValueError(
                f"The edge from {origin} to {destination} must have a length of 0 "
                f"or more, not {data['length']!r}"
            )
        if has_travel_times:
            weights.append(float(data["travel_time"]))
        point_of_vertex = dict(vertices)
        class_name = get_class_name(data)
        for piece_origin, piece_destination, km, _, piece_shape in edge_pieces:
            share = km / total_km if total_km else 1 / len(edge_pieces)
            length_km, *metric_weights = (
                round(weight * share, decimal_places_of_weights)
                for weight in weights
            )
            pieces.append(
                piece_origin,
                piece_destination,
                length_km,
                direction,
                [
                    point_of_vertex[piece_origin],
                    point_of_vertex[piece_destination],
                ],
                piece_shape,
                class_ids.get(class_name, NO_CLASS_ID) if class_names else None,
                metric_weights=metric_weights,
            )
    pieces.flush()
    return pieces, class_names


def _get_cut_id(cut_ids, key, point, first_cut_id):
    """Return the id of a shape point that a cut may make a node. The two edges of a
    street between the same two nodes give one id to one point. A new point gets the
    id below the last one, from `first_cut_id`."""
    return cut_ids.setdefault((key, tuple(point)), first_cut_id - len(cut_ids))
