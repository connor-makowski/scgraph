import gzip
import math
import os
import struct

import pytest

from scgraph.utils import hard_round

# The classes of the C++ extension, and the extension itself as the module of
# the kernel of the reductions, or None when the extension is not built.
try:
    from scgraph import cpp as cpp_graph_reduction
    from scgraph.cpp import CHGraph as CppCHGraph
    from scgraph.cpp import Graph as CppGraph
    from scgraph.cpp import TNRGraph as CppTNRGraph
except ImportError:
    CppGraph = CppCHGraph = CppTNRGraph = cpp_graph_reduction = None

# The mark of a test that compares the C++ classes with the pure-Python ones,
# or that checks a behaviour of the C++ classes alone. Any other test takes
# the fixture graph_class, ch_class or tnr_class of conftest.py.
needs_the_cpp_extension = pytest.mark.skipif(
    CppGraph is None, reason="The C++ extension is not built"
)

# The mark of a test that makes a file or a folder read-only, then expects that a write
# fails. This write succeeds for the user root, who can write everywhere. The tests of the
# Linux wheels run as root, so they skip such a test. Windows skips it too, because a
# folder has no such protection there.
needs_a_user_other_than_root = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="Only POSIX has folders that their owner cannot write, except root",
)


def assert_result(realized, expected):
    # Every route has `metric_weights`, and the expected results of release
    # 3.6.0 do not have it: the comparison ignores it when they do not.
    if isinstance(realized, dict) and "metric_weights" not in expected:
        realized = {
            key: value
            for key, value in realized.items()
            if key != "metric_weights"
        }
    # A point of a route is a tuple. The expected results of release 3.6.0 hold
    # lists.
    if isinstance(expected, dict) and "coordinate_path" in expected:
        points = [
            tuple(point) if isinstance(point, list) else point
            for point in expected["coordinate_path"]
        ]
        expected = {**expected, "coordinate_path": points}
    # A route of a geograph has a `length`, and a route of a graph a `weight`
    for key in ("length", "weight"):
        if isinstance(realized, dict) and key in realized:
            realized = {**realized, key: hard_round(3, realized[key])}
        if isinstance(expected, dict) and key in expected:
            expected = {**expected, key: hard_round(3, expected[key])}
    assert realized == expected


def write_network_of_points_and_edges(
    path, travel_profile_table, points, edges, lengths=None, header=None
):
    """Write a network file, as a pipeline writes it, and return its path.
    `points` holds the (latitude, longitude) of each node. `edges` holds
    (origin id, destination id, access) by origin id: bit i of the access is set
    when the travel profile of row i of `travel_profile_table` may take the edge.
    The length of an edge is the distance of its ends, or its value in
    `lengths`. `header` gives more keys of the header. With its key `classes`, every
    edge has the first class."""
    from array import array

    from scgraph.network_model import network_file

    node_first_edge_ids = [0] * (len(points) + 1)
    for origin_id, _, _ in edges:
        node_first_edge_ids[origin_id + 1] += 1
    for node_id in range(len(points)):
        node_first_edge_ids[node_id + 1] += node_first_edge_ids[node_id]
    network_file.write(
        str(path),
        {
            "node_first_edge_ids": array("i", node_first_edge_ids),
            "edge_destination_node_ids": array("i", [d for _, d, _ in edges]),
            "metric_length": array(
                "d",
                lengths
                or [great_circle_km(points[o], points[d]) for o, d, _ in edges],
            ),
            "node_points": array("d", [x for point in points for x in point]),
            "edge_travel_profile_access": array("B", [a for _, _, a in edges]),
            **(
                {"edge_class_ids": array("B", bytes(len(edges)))}
                if header
                else {}
            ),
        },
        {
            "crs": "EPSG:4326",
            "node_order": "hilbert",
            "metrics": [{"name": "length", "units": "km"}],
            "travel_profiles": travel_profile_table,
            **(header or {}),
        },
    )
    return str(path)


def write_network_of_two_nodes(
    path, travel_profile_table, edge_travel_profile_access, km=1.0
):
    """Write the network file of a street, and return its path. The nodes 0 and 1
    are on the equator, at the longitudes 0 and 0.01. The edges 0 -> 1 and 1 -> 0
    are `km` long, and have the travel profile access of
    `edge_travel_profile_access`, in this order."""
    access_0_to_1, access_1_to_0 = edge_travel_profile_access
    return write_network_of_points_and_edges(
        path,
        travel_profile_table,
        [(0.0, 0.0), (0.0, 0.01)],
        [(0, 1, access_0_to_1), (1, 0, access_1_to_0)],
        [km, km],
    )


def write_elevation_tile(cache_dir, name, elevations):
    # Write an elevation tile into the folder of the tiles of a cache
    # directory. A tile is gzip of signed 16-bit integers, big-endian, row
    # after row from the north. `elevations` is a list of rows.
    grid = [elevation for row in elevations for elevation in row]
    folder = cache_dir / "elevation" / "skadi"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.hgt.gz").write_bytes(
        gzip.compress(struct.pack(f">{len(grid)}h", *grid))
    )


def list_files(folder):
    """The files under `folder`, as a set of paths relative to it."""
    return {
        path.relative_to(folder).as_posix()
        for path in folder.rglob("*")
        if path.is_file()
    }


def find_source(pipeline, name):
    """Return the row of the source `name` in the `SOURCE_TABLE` of a pipeline."""
    return next(row for row in pipeline.SOURCE_TABLE if row["name"] == name)


def great_circle_km(a, b):
    """Great-circle distance between [lat, lon] points (R = 6371 km), written apart from
    scgraph's own formula so that tests check it."""
    la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
    h = (
        math.sin((la2 - la1) / 2) ** 2
        + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    )
    return 2 * 6371 * math.asin(math.sqrt(h))


def select_direction_only(way_filter):
    """Return a select function that gives the direction that `way_filter` gives
    to a way, without its class."""

    def select(tags):
        selected = way_filter(tags)
        return None if selected is None else selected[0]

    return select


def build_main_roads(files, *, work_dir=None):
    """Build the main roads and the vehicle ferries of the OSM file `files["roads"]`,
    as the arrays of a network file, a node mode table, no class table and no
    travel profile table.

    The function is the `build` of a small pipeline for the tests. For the roads
    alone, it runs the steps that the pipeline `osm_region_multimodal` runs for each
    mode: read and cut the ways, store the pieces as a graph, assemble the arrays.
    Its select functions give no class.
    """
    from scgraph.network_assembly import assembly
    from scgraph.network_assembly.polylines import MAX_KM_BETWEEN_NODES
    from scgraph.sources.osm import FERRIES, MAIN_ROADS
    from scgraph.sources.osm import reader as osm
    from scgraph.sources.osm.travel_profiles import read_travel_profile_table
    from scgraph.sources.osm.way_filter import build_way_filter
    from scgraph.pipelines.steps import step1_osm_sources

    select_roads, select_ferries, tag_keys = build_way_filter(
        MAIN_ROADS + FERRIES, read_travel_profile_table(["car"])
    )
    pieces = osm.build_way_pieces(
        step1_osm_sources.get_source(files["roads"]),
        {"road": select_direction_only(select_roads)},
        tag_keys,
        MAX_KM_BETWEEN_NODES,
        os.path.join(work_dir, "ways") if work_dir else None,
        ferry_selects={"road": select_direction_only(select_ferries)},
    )
    graph = assembly.build_graph_from_pieces(pieces["road"])
    arrays = assembly.assemble_network(
        graph,
        max_km_between_nodes=MAX_KM_BETWEEN_NODES,
        min_node_count_of_component=None,  # only the largest component
    )
    return arrays, [{"name": None}], None, None
