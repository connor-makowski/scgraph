"""Cut polylines into the pieces of a network.

A "polyline" is a road, a railway or a sea lane, given as a list of "vertices". A vertex
is a pair (id, point). A point is [latitude, longitude]. The id names the vertex in its
source, for example an OSM node id. Two vertices with the same id have the same point.

WHAT IT ANSWERS
    `cut_polylines` gives the "pieces" of a polyline. A piece is the part of a polyline
    between two consecutive nodes. Each piece becomes an edge.
    `PieceArrays` stores the pieces of a large network as arrays.
    `scgraph.network_assembly.assembly.build_graph_from_pieces` builds the graph from
    the pieces. A path in the graph goes from one node to another node along the
    polylines, in the directions that they allow. Its length is the length along the
    polylines, in kilometers.
    A path can go from one polyline to another only at a node. So each place where two
    polylines meet must be a node. Such a place is a "junction". The caller gives the ids
    of the junctions.

HOW A POLYLINE IS CUT
    A walk along a polyline cuts it at a vertex in three cases:
    1. the vertex is the last vertex of the polyline;
    2. the vertex is a junction;
    3. the piece since the last cut is `max_km_between_nodes` long or longer.
    The first vertex starts the first piece. Each vertex where a piece starts or ends
    becomes a node. The vertices inside a piece become its "shape points". They give the
    shape of the edge, but a route cannot start or end there.
    Case 3 keeps a node every few kilometers. GeoGraph snaps an origin or a destination to
    a node, so a long edge with no node would make it snap far from the road. A piece cut
    in case 3 can be longer than the limit, by less than the length of its last segment.
    Example, with `max_km_between_nodes` = 2. Road A goes both ways. Its vertices 1 to 5
    are on the equator, at the longitudes 0, 0.01, 0.02, 0.03 and 0.04. Two consecutive
    vertices are 1.112 km apart. Road B goes one way, from vertex 2 north to vertex 6, at
    [0.01, 0.01]. Vertex 2 is the only junction.
    - Road A. Vertex 2 is a junction, so the walk cuts there: piece 1 -> 2, 1.112 km. At
      vertex 3, the new piece is 1.112 km long, so there is no cut. At vertex 4, it is
      2.224 km long, so the walk cuts there: piece 2 -> 4, 2.224 km, with the shape point
      [0, 0.02]. Vertex 5 is the last vertex: piece 4 -> 5, 1.112 km.
    - Road B. Vertex 6 is the last vertex: piece 2 -> 6, 1.112 km.
    The nodes are the vertices 1, 2, 4, 5 and 6. Vertex 3 is a shape point.
"""

import mmap
import os
from array import array
from collections.abc import Container, Hashable, Iterable, Iterator, Sequence

try:
    from scgraph.cpp import simplify_shapes
except ImportError:
    from scgraph.geometry.douglas_peucker import simplify_shapes

from scgraph.geometry.coordinates import encode_coordinates
from scgraph.geometry.distances import haversine
from scgraph.infrastructure.read_only_values import ReadOnlyDict

# The length in km at which a read cuts a way, at the next point, when its caller
# gives no length. With nodes this close, the origin and the destination of a route
# join the network near where they are.
MAX_KM_BETWEEN_NODES = 2


def cut_polylines(
    polyline: tuple[int, list[tuple[Hashable, list[float]]]],
    junctions: Container,
    max_km_between_nodes: float,
) -> Iterator[tuple[Hashable, Hashable, float, int, list[list[float]]]]:
    """
    Cut a polyline into pieces, as *How a polyline is cut* in the module docstring
    says.

    Args:
        polyline: A pair `(direction, vertices)`. `direction` is 1 for one way along the
            vertices, -1 for one way against them, and 0 for both ways. `vertices` is a
            list of pairs `(id, point)`.
        junctions: The ids of the vertices where polylines meet.
        max_km_between_nodes: The length in kilometers at which a piece ends, at the
            next vertex.

    Yields:
        `(origin_id, destination_id, km, direction, shape)` for each piece, in the order
        of the vertices. `km` is the length of the piece along the polyline. `shape` is
        the list of its shape points, empty if it has none. `direction` is the direction
        of the polyline. The origin and the destination can be the same vertex.
    """
    direction, vertices = polyline
    start, km = 0, 0.0
    for i in range(1, len(vertices)):
        km += haversine(vertices[i - 1][1], vertices[i][1])
        if (
            i == len(vertices) - 1
            or vertices[i][0] in junctions
            or km >= max_km_between_nodes
        ):
            shape = [point for _, point in vertices[start + 1 : i]]
            yield vertices[start][0], vertices[i][0], km, direction, shape
            start, km = i, 0.0


class PieceArrays:
    """The pieces of the cut ways, stored as arrays that grow.

    A piece is the part of a way between two consecutive nodes (`cut_polylines`). Entry
    `i` of each array describes piece `i`:

    - `origins`, `destinations` (int64): the ids of its two ends in the source;
    - `ends` (int32, four values per piece): the latitude and the longitude of its two
      ends, in units of 1e-7 degree;
    - `km` (float64): its length;
    - `directions` (int8): its direction, as in a polyline (1, -1 or 0);
    - `points` (int32 pairs) and `piece_first_shape_point_ids`: its shape points. The points of piece `i` are
      `points[2 * piece_first_shape_point_ids[i]:2 * piece_first_shape_point_ids[i + 1]]`;
    - `class_ids` (uint8): the id of its class in the `class_ids` of `build_way_pieces`. The
      array is empty when the pieces have no class;
    - `way_ids` (int64): the id of its way in the OpenStreetMap file, or 0 for a
      piece of no way. The array is empty when the pieces do not come from ways. A
      turn restriction names its ways by these ids;
    - `is_bridge_or_tunnel` (uint8): 1 for a piece of a way on a bridge or in a
      tunnel. The array is empty when the pieces do not come from ways;
    - `metric_weights` (float64): the weight of the piece in each metric of `metrics`,
      the names of the metrics other than `length`. The weight of piece `i` in metric
      `k` is `metric_weights[i * len(metrics) + k]`. The array is empty without
      `metrics`;
    - `travel_profile_access` (uint8, two values per piece): the access of the piece
      from its origin to its destination, then back
      (`scgraph.network_model.travel_profile_access`).
      The array is empty when the pieces have no access;
    - `speed_limits` (uint16, two values per piece): the speed limit of the piece from
      its origin to its destination, then back, in hundredths of km/h. 0 is a direction
      with no known speed limit. For example, a road has a limit of 50 km/h there, and no
      known speed limit back: its two values are 5000 and 0. The array is empty when the
      read does not load the speed limits.

    `flush` simplifies the shapes of the new pieces to within `tolerance_meters`
    (`simplify_shapes`) and stores them. `append` calls it every BATCH pieces.
    `tolerance_meters=None` stores the shapes as they are.

    Without `work_dir`, the arrays are `array`s in memory. With `work_dir`, each array
    is a file of that folder, read through a memory map. The arrays hold the pieces up to
    the last `flush`.
    """

    BATCH = 10_000
    COLUMNS = ReadOnlyDict(
        origins="q",
        destinations="q",
        ends="i",
        km="d",
        directions="b",
        points="i",
        piece_first_shape_point_ids="q",
        class_ids="B",
        way_ids="q",
        is_bridge_or_tunnel="B",
        metric_weights="d",
        travel_profile_access="B",
        speed_limits="H",
    )

    def __init__(
        self, tolerance_meters=50, work_dir=None, truncate=True, metrics=()
    ):
        self.tolerance_meters, self.work_dir = tolerance_meters, work_dir
        self.metrics = tuple(metrics)
        if work_dir is not None:
            os.makedirs(work_dir, exist_ok=True)
        for name, code in self.COLUMNS.items():
            path = (
                os.path.join(work_dir, name) if work_dir is not None else None
            )
            if (
                not truncate
                and path is not None
                and os.path.isfile(path)
                and os.path.getsize(path) > 0
            ):
                with open(path, "rb") as file:
                    view = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
                setattr(self, name, memoryview(view).cast(code))
            else:
                setattr(self, name, array(code))
                if work_dir is not None and truncate:
                    open(path, "wb").close()
        self._new = {name: array(code) for name, code in self.COLUMNS.items()}
        self._new["piece_first_shape_point_ids"].append(0)
        self._starts = [0]

    def append(
        self,
        origin_id: int,
        destination_id: int,
        length_km: float,
        direction: int,
        endpoint_coords: Iterable[Sequence[float]],
        shape_points: Iterable[Sequence[float]],
        class_id: int | None = None,
        way_id: int | None = None,
        is_bridge_or_tunnel: bool | None = None,
        metric_weights: Sequence[float] = (),
        travel_profile_access: Sequence[int] | None = None,
        speed_limits: Sequence[int] | None = None,
    ) -> None:
        """Add one piece. `endpoint_coords` and `shape_points` are `[latitude, longitude]`
        points in degrees. `class_id` is the id of the class of the piece in the
        `class_ids` of `build_way_pieces`. It is None for pieces without a class. `way_id`
        is the id of the way of the piece in the OpenStreetMap file, and
        `is_bridge_or_tunnel` says whether this way is a bridge or a tunnel. Both are
        None for pieces that do not come from ways. `metric_weights` gives the weight
        of the piece in each metric of `metrics`, in the same order.
        `travel_profile_access` gives the access of the piece from its origin to its
        destination, then back, or None for pieces without access. `speed_limits`
        gives the two speed limits of the piece in the same order, in hundredths of km/h,
        or None when the read does not load the speed limits.
        """
        new = self._new
        new["origins"].append(origin_id)
        new["destinations"].append(destination_id)
        new["km"].append(length_km)
        new["directions"].append(direction)
        flat = [
            [x for point in points for x in point]
            for points in (endpoint_coords, shape_points)
        ]
        ends, points = encode_coordinates(flat, "int32")
        new["ends"].extend(ends)
        new["points"].extend(points)
        if class_id is not None:
            new["class_ids"].append(class_id)
        if way_id is not None:
            new["way_ids"].append(way_id)
        if is_bridge_or_tunnel is not None:
            new["is_bridge_or_tunnel"].append(is_bridge_or_tunnel)
        new["metric_weights"].extend(metric_weights)
        if travel_profile_access is not None:
            new["travel_profile_access"].extend(travel_profile_access)
        if speed_limits is not None:
            new["speed_limits"].extend(speed_limits)
        self._starts.append(len(new["points"]) // 2)
        if len(self._starts) > self.BATCH:
            self.flush()

    def flush(self) -> None:
        """Simplify and store the shapes of the pieces added since the last call."""
        new, starts = self._new, self._starts
        if self.tolerance_meters is not None:
            new["points"], starts = simplify_shapes(
                new["points"],
                array("i", starts),
                new["ends"],
                self.tolerance_meters,
            )
        stored = len(self.points) // 2
        new["piece_first_shape_point_ids"].extend(
            stored + start for start in starts[1:]
        )
        for name, column in new.items():
            if self.work_dir is None:
                getattr(self, name).extend(column)
                continue
            with open(os.path.join(self.work_dir, name), "ab+") as file:
                file.write(column)
                file.flush()
                if file.tell():
                    view = mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ)
                    setattr(
                        self, name, memoryview(view).cast(self.COLUMNS[name])
                    )
        self._new = {name: array(code) for name, code in self.COLUMNS.items()}
        self._starts = [0]
