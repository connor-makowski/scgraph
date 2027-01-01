"""Sea lanes of Eurostat SeaRoute at 5 km resolution, with the lanes cut at the
antimeridian joined and the Arctic passages left out.

Eurostat stores the ends of a lane cut at the antimeridian twice, at -180 and at 180:
-180 becomes 180. The lines whose `pass` is `northeast` or `northwest` (Northern Sea
Route, Northwest Passage) are dropped: no query can avoid a passage yet, and these are
open only part of the year.

Some lanes of Eurostat go straight across an island or a peninsula, so their distance is
too short. The pipeline leads them around the land, with the points of a table. The
docstring of `steps/step2_sea_lane_corrections.py` gives the rule, the source of the
table and its limits.

The class of an edge is the `pass` of its lane, for example `suez`. It is `open_sea`
for a lane outside a passage.

`build_sea_lane_arrays` gives the network as the arrays of a graph. `build` returns
these arrays, and a pipeline that joins the sea lanes to other networks takes them from
that function.
"""

import contextlib
import struct
from array import array

from scgraph.network_assembly import assembly
from scgraph.geometry.coordinates import encode_coordinate
from scgraph.network_model.edge_classes import (
    CLASS_IDS,
    CLASS_TABLE,
    build_class_table,
)
from scgraph.sources.geojson import format_coord_list
from scgraph.network_model.node_modes import get_default_node_mode_table
from scgraph.geometry.coordinates import hard_round
from scgraph.geometry.distances import haversine
from scgraph.pipelines.steps.step2_sea_lane_corrections import (
    check_corrections_are_used,
    correct_sea_lane,
    read_sea_lane_corrections,
)

PIPELINE_VERSION = 2

SOURCE_TABLE = [
    {
        "name": "sea_lanes",
        # The table of the corrections fits the lanes of this file only. After a change
        # of this address, run utils/build_sea_lane_corrections.py again.
        "url": "https://raw.githubusercontent.com/eurostat/searoute/88a2e568a8e0144d1f5a81c3931a7bc2bcce6901/modules/core/src/main/resources/marnet/marnet_plus_5km.gpkg",
        "credit": "Eurostat, SeaRoute maritime network (from the Oak Ridge National Laboratory Global Shipping Lane Network, 2000, enriched with AIS-based lines around European coasts)",
        "license": "EUPL-1.2",
        "license_url": "https://github.com/eurostat/searoute/blob/88a2e568a8e0144d1f5a81c3931a7bc2bcce6901/LICENSE",
    }
]
# The decimal places that the coordinates of the lanes are rounded to: about 1 m
COORDINATE_DECIMALS = 5


def read_lines(
    files: dict[str, str],
) -> list[tuple[list[list[float]], str | None]]:
    """Read the lines of the source file, without the lines of the Arctic passages.

    Each point of a line is rounded to COORDINATE_DECIMALS decimals, as
    `GeoGraph.load_from_geojson` rounds it. A point equal to the point before it is
    left out.

    Args:
        files: The path of the downloaded file of the source `sea_lanes`.

    Returns:
        A list of pairs `(points, passage)`, one for each row of the source file: a
        part of a lane. `points` holds its `[latitude, longitude]` points, in
        degrees. `passage` is the strait or the canal of this row, such as `suez`, or
        None for the open sea.
    """
    import sqlite3  # optional in a Python build: only the networks of Eurostat lanes need it

    with contextlib.closing(sqlite3.connect(files["sea_lanes"])) as database:
        rows = database.execute('select geometry, pass from "type"').fetchall()
    lines = []
    for geometry, passage in rows:
        if passage in ("northeast", "northwest"):
            continue
        # Every row of the pinned file: a GeoPackage header with a 32-byte envelope
        # (40 bytes), then a big-endian WKB LineString
        (count,) = struct.unpack_from(">I", geometry, 45)
        xy = struct.unpack_from(f">{2 * count}d", geometry, 49)
        points = []
        for x, y in zip(xy[::2], xy[1::2]):
            point = format_coord_list(
                [180.0 if x == -180 else x, y], COORDINATE_DECIMALS
            )[::-1]
            if not points or point != points[-1]:
                points.append(point)
        lines.append((points, passage))
    return lines


def _read_lane_edges(files, class_ids):
    """Return the edges of the lines, with the nodes in the order of their first
    point in the lines.

    A line that crosses an island or a peninsula first gets points that lead it around
    the land (`step2_sea_lane_corrections`). The points with the same rounded value are
    one node. Two consecutive points that
    differ give one edge each way, with their great-circle distance in km, rounded to
    3 decimals. The edge has the class of its line.

    Example: two lines meet at the point (36.000001, 14.5). Both lines round it to
    (36.0, 14.5), so they share one node there.

    Returns:
        `(points, origins, destinations, weights, edge_class_ids)`. `points` holds the
        `[latitude, longitude]` of each node, in degrees. The four arrays give the
        origin id, the destination id, the km and the class id of each edge, in the
        order of the lines. `assembly.build_csr_from_edges` takes the first three.
    """
    node_ids = {}  # the node id of each rounded point
    points = []
    origins, destinations, weights = array("q"), array("q"), array("d")
    edge_class_ids = array("B")
    corrections = read_sea_lane_corrections()
    for line, passage in read_lines(files):
        if len(line) < 2:  # a line that rounds to one point gives no edge
            continue
        nodes = []
        for point in correct_sea_lane(line, corrections):
            node_id = node_ids.setdefault(tuple(point), len(points))
            if node_id == len(points):
                points.append(point)
            nodes.append(node_id)
        class_id = class_ids[passage or "open_sea"]
        for a, b in zip(nodes, nodes[1:]):
            # Each direction has its own haversine
            for origin, destination in ((a, b), (b, a)):
                origins.append(origin)
                destinations.append(destination)
                weights.append(
                    hard_round(
                        3, haversine(points[origin], points[destination])
                    )
                )
                edge_class_ids.append(class_id)
    check_corrections_are_used(corrections, node_ids.keys())
    return points, origins, destinations, weights, edge_class_ids


def build(
    files: dict[str, str],
) -> tuple[dict[str, array], list[dict], list[dict], None]:
    """Build the sea lanes, with the class of each edge.

    A lane gives one node for each of its points, and one edge each way between two
    consecutive points. The two edges have the class of the lane. Every component
    stays.

    This rule differs from the rule of `GeoGraph.load_from_geojson`, for three reasons.
    The lanes form one component, so a rule of components would remove nothing. A
    contraction of the chains would remove few nodes, and their points would stay as
    shape points. `osm_region_multimodal` joins its ports to the nodes of these lanes.

    Example: a lane with the `pass` value `suez` has the points A, B and C. The edges
    A-B, B-A, B-C and C-B have the class `suez`.

    Args:
        files: The path of the downloaded file of the source `sea_lanes`.

    Returns:
        `(arrays, node_mode_table, class_table, None)`: the arrays that
        `build_sea_lane_arrays` gives, the table of one node mode without a name, and
        the class table of the classes of a lane (`build_class_table`): `open_sea`
        and the passages. The network has no travel profile table.
    """
    class_table = build_class_table(
        row["name"]
        for row in CLASS_TABLE
        if row["edge_mode"] == "sea" and row["name"] != "sea_connector"
    )
    return (
        build_sea_lane_arrays(
            files,
            {row["name"]: class_id for class_id, row in enumerate(class_table)},
        ),
        get_default_node_mode_table(),
        class_table,
        None,
    )


def build_sea_lane_arrays(
    files: dict[str, str], class_ids: dict[str, int] = CLASS_IDS
) -> dict[str, array]:
    """Build the sea lanes as the arrays of a graph, for a pipeline that joins them
    to other networks, or to write the file of the sea lanes.

    The nodes are in the order of the network file: along a Hilbert curve. The edges of
    a node are sorted by destination id.

    Args:
        files: The path of the downloaded file of the source `sea_lanes`.
        class_ids: The id of each class of a lane, by name. By default, the ids of
            `CLASS_TABLE`. A pipeline that joins the lanes gives the ids of its own
            class table.

    Returns:
        The graph as a dict of arrays, as `assembly.build_graph_from_pieces` returns
        it, with `edge_class_ids`. The edges have no shape points.
    """
    points, origins, destinations, weights, edge_class_ids = _read_lane_edges(
        files, class_ids
    )
    # Each point is the end of an edge. So node u has the external id u, and
    # points[u] is its point.
    (
        external_node_ids,
        node_first_edge_ids,
        edge_destination_node_ids,
        metric_length,
        kept,
        _,
    ) = assembly.build_csr_from_edges(origins, destinations, weights)
    graph = {
        "node_first_edge_ids": node_first_edge_ids,
        "edge_destination_node_ids": edge_destination_node_ids,
        "metric_length": metric_length,
        "node_points": array(
            "i", (encode_coordinate(x) for point in points for x in point)
        ),
        "edge_first_shape_point_ids": array(
            "i", bytes(4 * (len(edge_destination_node_ids) + 1))
        ),
        "shape_points": array("i"),
        "external_node_ids": external_node_ids,
        "edge_class_ids": array("B", (edge_class_ids[i] for i in kept)),
    }
    return assembly.order_nodes(graph)


# The kind `sea_distances` measures between ports. This network has no port
# node, so that kind is checked on the network of `osm_world_multimodal`.
VALIDATION = {
    "cases": [
        "passages",
        "every_sea_lane",
        "rotterdam_to_new_york",
        "rotterdam_to_singapore",
    ],
}
