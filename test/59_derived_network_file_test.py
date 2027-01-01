"""Tests of `scgraph.pipelines.derived_networks`: a network file derived from a parent file."""

import json
import runpy
import shutil
import subprocess
import sys
from array import array
from pathlib import Path

import pytest
from helpers import write_network_of_points_and_edges

from scgraph import GeoGraph, pipelines
from scgraph.network_model import network_file
from scgraph.network_model.edge_classes import CLASS_TABLE
from scgraph.pipelines import derived_networks
from scgraph.pipelines.derived_networks import __main__ as derived_command

# The parent network of these tests. A node is `id: [latitude, longitude]`.
# A road joins the nodes 1, 2 and 3 along the equator. A second road goes
# from node 2 to node 4, two degrees north. Node 10 is a port. It joins node
# 3 to the sea lane from node 20 to node 21, which is at 50 degrees east.
# A flight joins the airports 30 and 31.
ROAD_NODES = {1: (0, 0), 2: (0, 0.03), 3: (0, 0.06), 4: (2, 0.03)}
PORT_NODES = {10: (0, 0.07)}
SEA_NODES = {20: (-0.1, 0.07), 21: (-0.1, 50)}
AIRPORT_NODES = {30: (0.5, 0.5), 31: (0.5, 40)}
NODES = ROAD_NODES | PORT_NODES | SEA_NODES | AIRPORT_NODES
# Each link is (node, node, km), and gives one edge each way.
ROAD_LINKS = [(1, 2, 3.0), (2, 3, 3.0), (2, 4, 222.0)]
PORT_AND_SEA_LINKS = [(3, 10, 1.0), (10, 20, 11.0), (20, 21, 5550.0)]
FLIGHT_LINKS = [(30, 31, 4392.0)]
# The road from node 1 to node 2 bends at these two points: the only edge
# shape. The road from node 2 to node 1 passes them in the reverse order.
BEND = [(0.01, 0.01), (0.01, 0.02)]
NODE_MODE_TABLE = [
    {"name": "road", "source": "osm"},
    {"name": "port", "source": "ports"},
    {"name": "sea", "source": "sea"},
    {"name": "airport", "source": "airports", "edge_source": "flights"},
]
# No node mode names the source `land`, as in a multimodal pipeline.
SOURCES = [
    {"name": name}
    for name in ("osm", "ports", "sea", "airports", "flights", "land")
]
# The bbox (south, west, north, east) holds the nodes 1, 2, 3 and 30. The
# nodes 4, 21 and 31 are outside it.
BBOX = (-1, -1, 1, 1)


@pytest.fixture(scope="module")
def parent_file(tmp_path_factory):
    """The network file of the parent network, with the header that a
    pipeline writes."""
    position = {node: u for u, node in enumerate(NODES)}
    graph, shapes = [{} for _ in NODES], [{} for _ in NODES]
    for a, b, km in ROAD_LINKS + PORT_AND_SEA_LINKS + FLIGHT_LINKS:
        graph[position[a]][position[b]] = graph[position[b]][position[a]] = km
    shapes[position[1]][position[2]] = BEND
    shapes[position[2]][position[1]] = BEND[::-1]
    path = str(tmp_path_factory.mktemp("parent") / "parent.scgraph")
    GeoGraph(
        graph=graph,
        nodes=list(NODES.values()),
        shapes=shapes,
        external_node_ids=list(NODES),
        node_mode_ids=[0] * 4
        + [1]
        + [2] * 2
        + [3] * 2,  # rows of NODE_MODE_TABLE
        node_mode_table=NODE_MODE_TABLE,
        coordinate_dtype="int32",
    ).save_as_scgraph(
        path,
        metadata=pipelines.build_metadata(
            "osm_world_multimodal", None, 1, SOURCES
        ),
    )
    return path


# The networks of these tests have fewer than 10 nodes, the default smallest
# component. So each derivation that keeps nodes gives
# `min_node_count_of_component=1`.
@pytest.fixture(scope="module")
def sea_file(parent_file, tmp_path_factory):
    """The file derived from the parent file with the modes of the sea."""
    path = str(tmp_path_factory.mktemp("sea") / "sea.scgraph")
    pipelines.derive_network_file(
        parent_file,
        path,
        node_modes=["sea", "port"],
        min_node_count_of_component=1,
    )
    return path


@pytest.fixture(scope="module")
def bbox_file(parent_file, tmp_path_factory):
    """The file derived from the parent file with the bbox."""
    path = str(tmp_path_factory.mktemp("bbox") / "bbox.scgraph")
    derived_networks.derive_network_file(
        parent_file,
        path,
        bbox=BBOX,
        node_modes_cut_by_bbox=["road"],
        min_node_count_of_component=1,
    )
    return path


def _nodes_by_mode(file):
    """The nodes of a network file: for each mode, the sorted ids of its nodes."""
    network = GeoGraph.load_from_scgraph(file)
    nodes = {name: [] for name in network.node_modes}
    for row, node in zip(network.node_mode_ids, network.external_node_ids):
        nodes[network.node_modes[row]].append(node)
    return {mode: sorted(ids) for mode, ids in nodes.items()}


def _km_from_node_1_to_node_21(file):
    """The length of the shortest route of a network file from the west end
    of the road to the east end of the sea lane."""
    return GeoGraph.load_from_scgraph(file).get_route(
        {"latitude": 0, "longitude": 0},
        {"latitude": -0.1, "longitude": 50},
        snap_to_node_modes=["road", "sea"],
    )["length"]


def test_a_derived_file_holds_only_the_nodes_of_the_modes_asked(sea_file):
    assert _nodes_by_mode(sea_file) == {"port": [10], "sea": [20, 21]}


def test_a_derived_file_cites_only_the_sources_that_serve_it(sea_file):
    sources = GeoGraph.get_scgraph_info(sea_file)["sources"]

    # Only the modes `road` and `airport`, which are removed, use `osm`,
    # `airports` and `flights`: a flight joins two airports.
    assert sources == [{"name": "ports"}, {"name": "sea"}, {"name": "land"}]


def test_a_derived_file_with_airports_cites_the_source_of_the_flights(
    bbox_file,
):
    sources = GeoGraph.get_scgraph_info(bbox_file)["sources"]

    # The bbox removes no mode, so every source serves the file.
    assert sources == SOURCES


def test_a_bbox_cuts_the_roads_and_keeps_every_sea_node(bbox_file):
    # Node 4 is a road node north of the bbox. Node 21 is a sea node east of
    # the bbox, and node 31 an airport east of it. Node 2 lost its road to
    # node 4, and it stays.
    assert _nodes_by_mode(bbox_file) == {
        "road": [1, 2, 3],
        "port": [10],
        "sea": [20, 21],
        "airport": [30, 31],
    }


def test_a_route_of_a_derived_file_has_its_length_in_the_parent_file(bbox_file):
    # The links of the parent network on this route: 3 + 3 km of road, 1 + 11
    # km at the port, 5550 km of sea
    assert _km_from_node_1_to_node_21(bbox_file) == pytest.approx(5568.0)


# A network file stores the bend once, for one direction of the road. The
# derived file and a selection of its roads must keep the bend in both directions.
def test_the_roads_of_a_derived_file_keep_their_bend_both_ways(bbox_file):
    roads = GeoGraph.load_from_scgraph(bbox_file).select(
        node_modes=["road"], min_node_count_of_component=0
    )

    node_1, node_2 = map(list(roads.external_node_ids).index, (1, 2))
    assert roads.intermediate_nodes[node_1][node_2] == BEND
    assert roads.intermediate_nodes[node_2][node_1] == BEND[::-1]


def _name_each_edge(arrays):
    """A name for each edge of the arrays of a network, in the order of the
    edges: "1-2" for the edge from node 1 to node 2."""
    ids, node_first_edge_ids, edge_destination_node_ids = (
        arrays[name]
        for name in (
            "external_node_ids",
            "node_first_edge_ids",
            "edge_destination_node_ids",
        )
    )
    return [
        f"{ids[u]}-{ids[edge_destination_node_ids[edge]]}"
        for u in range(len(ids))
        for edge in range(node_first_edge_ids[u], node_first_edge_ids[u + 1])
    ]


def test_a_derived_file_keeps_the_class_of_each_edge_and_the_list_of_classes(
    parent_file, tmp_path
):
    # The parent file again, where each of the 14 edges has a class of its own.
    # The name of the class is the name of the edge, and its mode is "road".
    arrays, metadata = network_file.read(parent_file)
    class_names = _name_each_edge(arrays)
    classes = [{"name": name, "edge_mode": "road"} for name in class_names]
    arrays["edge_class_ids"] = array("B", range(len(class_names)))
    classed_file = str(tmp_path / "classed.scgraph")
    network_file.write(classed_file, arrays, metadata | {"classes": classes})
    bbox_file = str(tmp_path / "bbox.scgraph")

    derived_networks.derive_network_file(
        classed_file,
        bbox_file,
        bbox=BBOX,
        node_modes_cut_by_bbox=["road"],
        min_node_count_of_component=1,
    )

    # The bbox removes node 4 and its two edges, so the other edges move up.
    arrays, metadata = network_file.read(bbox_file)
    assert metadata["classes"] == classes
    assert [
        class_names[row] for row in arrays["edge_class_ids"]
    ] == _name_each_edge(arrays)


def test_a_derived_file_keeps_the_elevations_of_its_edges(
    parent_file, tmp_path
):
    # The parent file again. Edge e climbs e dm and descends 100 + e dm.
    arrays, metadata = network_file.read(parent_file)
    names = _name_each_edge(arrays)
    count = len(names)
    arrays["edge_elevation_gains_dm"] = array("H", range(count))
    arrays["edge_elevation_losses_dm"] = array("H", range(100, 100 + count))
    arrays["node_elevations_m"] = array("h", bytes(len(arrays["node_points"])))
    elevated = tmp_path / "elevated.scgraph"
    network_file.write(elevated, arrays, metadata)

    derived_networks.derive_network_file(
        elevated,
        tmp_path / "derived.scgraph",
        bbox=BBOX,
        min_node_count_of_component=1,
    )

    arrays, _ = network_file.read(tmp_path / "derived.scgraph")
    gains = [names.index(name) for name in _name_each_edge(arrays)]
    assert list(arrays["edge_elevation_gains_dm"]) == gains
    assert list(arrays["edge_elevation_losses_dm"]) == [100 + g for g in gains]


@pytest.fixture(scope="module")
def file_with_a_street(tmp_path_factory):
    """A primary road 0-1-2-3, and a residential street that leaves it at node 1:

        0 --- 1 --- 2 --- 3
              |
              4

    | Link | Class       | km   | hours | Open to           |
    |------|-------------|------|-------|-------------------|
    | 0-1  | primary     | 1.25 | 0.25  | cars and walkers  |
    | 1-2  | primary     | 0.75 | 0.5   | cars and walkers  |
    | 2-3  | primary     | 0.5  | 1     | cars and walkers  |
    | 1-4  | residential | 12   | 2     | walkers           |

    The link 0-1 has one bend. Without the street, a route can only go straight on at
    node 1."""
    path = str(tmp_path_factory.mktemp("street") / "street.scgraph")
    # Each link gives two edges. In the order of the arrays: 0-1, 1-0, 1-2, 1-4, 2-1, 2-3,
    # 3-2 and 4-1. In the access of an edge, 1 stands for the cars and 2 for the walkers,
    # so 3 stands for both
    arrays = {
        "node_first_edge_ids": array("i", [0, 1, 4, 6, 7, 8]),
        "edge_destination_node_ids": array("i", [1, 0, 2, 4, 1, 3, 2, 1]),
        "metric_length": array("d", [1.25, 1.25, 0.75, 12, 0.75, 0.5, 0.5, 12]),
        "metric_hours": array("d", [0.25, 0.25, 0.5, 2, 0.5, 1, 1, 2]),
        "edge_class_ids": array("B", [0, 0, 0, 1, 0, 0, 0, 1]),
        "edge_travel_profile_access": array("B", [3, 3, 3, 2, 3, 3, 3, 2]),
        "node_points": array("d", [0, 0, 0, 0.01, 0, 0.02, 0, 0.03, 0.1, 0]),
        "edge_first_shape_point_ids": array("i", [0, 1, 2, 2, 2, 2, 2, 2, 2]),
        "shape_points": array("d", [0.001, 0.002, 0.001, 0.002]),
    }
    header = network_file.build_header_metadata(
        pipelines.build_metadata("osm_world_multimodal", None, 1, []),
        node_mode_table=[{"name": "road"}],
        node_mode_ids=bytes(5),
        metric_table=[
            {"name": "length", "units": "km"},
            {"name": "hours", "units": "h", "off_graph_weight_per_km": 1},
        ],
        class_table=[
            {"name": name, "edge_mode": "road"}
            for name in ("primary", "residential")
        ],
        travel_profile_table=[{"name": "car"}, {"name": "foot"}],
    )
    network_file.write(path, arrays, header)
    return path


@pytest.mark.parametrize(
    "selection",
    [
        {"classes": ["primary"]},
        {"classes": ["primary"], "save_shapes": False},
        {"travel_profiles": ["car"]},
    ],
)
def test_a_junction_that_lost_its_street_is_not_a_node_of_a_derived_file(
    file_with_a_street, tmp_path, selection
):
    path = tmp_path / "road.scgraph"

    derived_networks.derive_network_file(
        file_with_a_street, path, **selection, min_node_count_of_component=1
    )

    # One edge 0-2 replaces 0-1 and 1-2: 1.25 + 0.75 = 2 km, and 0.25 + 0.5 = 0.75 h.
    # Node 2 stays, because an edge ends where it reaches 2 km
    arrays, _ = network_file.read(path)
    assert _name_each_edge(arrays) == ["0-2", "2-0", "2-3", "3-2"]
    assert list(arrays["metric_length"]) == [2, 2, 0.5, 0.5]
    assert list(arrays["metric_hours"]) == [0.75, 0.75, 1, 1]


def test_a_derived_file_keeps_the_max_km_between_nodes_of_its_parent(
    file_with_a_street, tmp_path
):
    arrays, metadata = network_file.read(file_with_a_street)
    metadata["pipeline"]["options"] = {"max_km_between_nodes": 1}
    parent = tmp_path / "parent.scgraph"
    network_file.write(parent, arrays, metadata)
    path = tmp_path / "road.scgraph"

    derived_networks.derive_network_file(
        parent, path, classes=["primary"], min_node_count_of_component=1
    )

    # The limit is 1 km. The edge 0-1 has 1.25 km, so it ends at node 1, which stays. The
    # edge 1-2 has 0.75 km only, so it goes on to node 3
    arrays, _ = network_file.read(path)
    assert _name_each_edge(arrays) == ["0-1", "1-0", "1-3", "3-1"]


def test_an_airport_between_two_flights_stays_in_a_derived_file(
    file_with_a_street, tmp_path
):
    # The same graph, where each node is an airport and each edge a flight. Node 1 has two
    # flights. A traveller can stop there, so it must stay
    arrays, metadata = network_file.read(file_with_a_street)
    metadata["node_modes"][0]["name"] = "airport"
    parent = tmp_path / "parent.scgraph"
    network_file.write(parent, arrays, metadata)
    path = tmp_path / "flights.scgraph"

    derived_networks.derive_network_file(
        parent, path, classes=["primary"], min_node_count_of_component=1
    )

    arrays, _ = network_file.read(path)
    flights = ["0-1", "1-0", "1-2", "2-1", "2-3", "3-2"]
    assert _name_each_edge(arrays) == flights


def test_a_derived_road_passes_through_the_junction_that_lost_its_street(
    file_with_a_street, tmp_path
):
    path = tmp_path / "road.scgraph"

    derived_networks.derive_network_file(
        file_with_a_street,
        path,
        classes=["primary"],
        min_node_count_of_component=1,
    )

    # From node 0 to node 2: the bend at (0.001, 0.002), then the removed junction, node
    # 1 at (0, 0.01). In the other direction, the same points in the reverse order
    shapes = GeoGraph.load_from_scgraph(path).intermediate_nodes
    assert shapes[0][1] == [(0.001, 0.002), (0, 0.01)]
    assert shapes[1][0] == [(0, 0.01), (0.001, 0.002)]


def test_a_query_point_snaps_to_its_closest_node_in_a_derived_file_without_roads(
    sea_file,
):
    sea_lanes = GeoGraph.load_from_scgraph(sea_file)

    # The origin is 0.001 degree east of the port, node 10. In the parent file,
    # which has roads, it snaps to the road node 3.
    route = sea_lanes.get_route(
        {"latitude": 0, "longitude": 0.071},
        {"latitude": -0.1, "longitude": 50},
        output_path=True,
    )

    assert sea_lanes.nodes[route["path"][0]] == PORT_NODES[10]


def test_a_file_without_shapes_holds_the_network_of_the_file_with_shapes(
    parent_file, bbox_file, tmp_path
):
    no_shapes_file = str(tmp_path / "bbox.no_shapes.scgraph")

    derived_networks.derive_network_file(
        parent_file,
        no_shapes_file,
        bbox=BBOX,
        node_modes_cut_by_bbox=["road"],
        save_shapes=False,
        min_node_count_of_component=1,
    )

    assert GeoGraph.get_scgraph_info(no_shapes_file)["has_shapes"] is False
    assert _km_from_node_1_to_node_21(
        no_shapes_file
    ) == _km_from_node_1_to_node_21(bbox_file)


def test_the_header_of_a_derived_file_records_its_selection(
    parent_file, bbox_file
):
    selection = GeoGraph.get_scgraph_info(bbox_file)["selection"]

    assert selection == {
        "parent_content_sha256": GeoGraph.get_scgraph_info(parent_file)[
            "content_sha256"
        ],
        "parent_file_name": Path(parent_file).name,
        "node_modes": None,
        "classes": None,
        "bbox": list(BBOX),
        "node_modes_cut_by_bbox": ["road"],
        "min_node_count_of_component": 1,
    }


# A one-way fork with a turn restriction, as a build stores it
# (`scgraph/network_model/turn_restrictions.py`). The street from W enters the junction J, and
# two streets leave J: to A and to B. The streets from A to B and from B to W
# let a route come back to W. Each street is 1 km long. The turn from W to B is
# forbidden, so J has two nodes, with the external id 20. The street from W
# enters the second one, which has no edge to B. No edge enters the first one.
# The network also has one sea node, and no edge has a shape point.
def test_a_derived_file_keeps_every_node_of_a_junction(tmp_path):
    w, first_node_of_j, added_node_of_j, a, b = range(5)
    fork = GeoGraph(
        graph=[
            {added_node_of_j: 1.0},
            {a: 1.0, b: 1.0},
            {a: 1.0},
            {b: 1.0},
            {w: 1.0},
            {},
        ],
        nodes=[
            [0, 0],
            [0, 0.01],
            [0, 0.01],
            [0.01, 0.02],
            [-0.01, 0.02],
            [-1, 0],
        ],
        shapes=[{} for _ in range(6)],
        external_node_ids=[10, 20, 20, 30, 40, 50],
        node_mode_ids=[0] * 5 + [1],
        node_mode_table=[
            {"name": "road", "source": "osm", "has_turn_restrictions": True},
            {"name": "sea", "source": "sea"},
        ],
        coordinate_dtype="int32",
    )
    parent_file = str(tmp_path / "fork.scgraph")
    fork.save_as_scgraph(
        parent_file,
        metadata=pipelines.build_metadata(
            "osm_world_multimodal", None, 1, SOURCES
        ),
    )
    derived_file = str(tmp_path / "derived.scgraph")

    derived_networks.derive_network_file(
        parent_file,
        derived_file,
        node_modes=["road"],
        min_node_count_of_component=2,
    )

    # A route that starts at J takes the street to B
    route = GeoGraph.load_from_scgraph(derived_file).get_route(
        {"latitude": 0, "longitude": 0.01},
        {"latitude": -0.01, "longitude": 0.02},
    )
    assert route["length"] == pytest.approx(1.0)


# A road joins W and E both ways, and a one-way street goes from E to the dead
# end D. No route comes back from D, so D is a component of its own, and the
# street joins two components. Each edge is 1 km long. The network also has
# one sea node.
def test_a_derivation_with_min_node_count_of_component_0_keeps_every_edge(
    tmp_path,
):
    w, e, d, sea = range(4)
    parent = GeoGraph(
        graph=[{e: 1.0}, {w: 1.0, d: 1.0}, {}, {}],
        nodes=[[0, 0], [0, 0.01], [0, 0.02], [-1, 0]],
        shapes=[{} for _ in range(4)],
        node_mode_ids=[0, 0, 0, 1],
        node_mode_table=[
            {"name": "road", "source": "osm"},
            {"name": "sea", "source": "sea"},
        ],
        coordinate_dtype="int32",
    )
    parent_file = str(tmp_path / "dead_end.scgraph")
    parent.save_as_scgraph(
        parent_file,
        metadata=pipelines.build_metadata(
            "osm_world_multimodal", None, 1, SOURCES
        ),
    )
    derived_file = str(tmp_path / "derived.scgraph")

    derived_networks.derive_network_file(
        parent_file, derived_file, min_node_count_of_component=0
    )

    # The route from W to D takes the road, then the one-way street
    route = GeoGraph.load_from_scgraph(derived_file).get_route(
        {"latitude": 0, "longitude": 0}, {"latitude": 0, "longitude": 0.02}
    )
    assert route["length"] == pytest.approx(2.0)


def test_a_derivation_that_keeps_no_node_is_refused(parent_file, tmp_path):
    # The network of the parent file has 8 nodes. The smallest component that a
    # derivation keeps has 10 nodes, unless the call gives another size.
    with pytest.raises(ValueError, match="no component of 10 nodes"):
        derived_networks.derive_network_file(
            parent_file, str(tmp_path / "empty.scgraph")
        )


@pytest.fixture(scope="module")
def file_without_a_pipeline(parent_file, tmp_path_factory):
    """The network of the parent file, saved with its sources and without a
    pipeline in its header, as a user saves a network of their own."""
    path = str(tmp_path_factory.mktemp("own") / "own.scgraph")
    GeoGraph.load_from_scgraph(parent_file).save_as_scgraph(
        path, metadata={"sources": SOURCES}
    )
    return path


def test_a_parent_file_without_a_pipeline_is_refused(
    file_without_a_pipeline, tmp_path
):
    # The validation cases of a derived file are those of the pipeline of its
    # parent file
    with pytest.raises(ValueError, match="has no pipeline in its header"):
        derived_networks.derive_network_file(
            file_without_a_pipeline,
            str(tmp_path / "derived.scgraph"),
            min_node_count_of_component=1,
        )


def test_the_cases_of_a_part_without_a_pipeline_are_refused(
    file_without_a_pipeline, tmp_path
):
    # The header of a part records its selection, as a derived file does
    part_file = str(tmp_path / "part.scgraph")
    GeoGraph.load_from_scgraph(file_without_a_pipeline).select(
        node_modes=["sea", "port"], min_node_count_of_component=1
    ).save_as_scgraph(part_file)

    with pytest.raises(ValueError, match="no pipeline in its header"):
        derived_networks.list_validation_cases_of_derived_file(part_file)


# A derivation reads the header of the parent file only. The pipeline of the
# parent file may be a module of scgraph or not: scgraph has no pipeline
# atlantis_multimodal.
def test_a_parent_file_of_a_pipeline_of_your_own_is_derived_with_node_modes_cut_by_bbox(
    parent_file, bbox_file, tmp_path
):
    other_parent_file = str(tmp_path / "other_parent.scgraph")
    GeoGraph.load_from_scgraph(parent_file).save_as_scgraph(
        other_parent_file,
        metadata=pipelines.build_metadata(
            "atlantis_multimodal", None, 1, SOURCES
        ),
    )
    derived_file = str(tmp_path / "derived.scgraph")

    derived_networks.derive_network_file(
        other_parent_file,
        derived_file,
        bbox=BBOX,
        node_modes_cut_by_bbox=["road"],
        min_node_count_of_component=1,
    )

    assert _nodes_by_mode(derived_file) == _nodes_by_mode(bbox_file)


def test_a_bbox_without_node_modes_cut_by_bbox_cuts_every_node_mode(
    parent_file, tmp_path
):
    derived_file = str(tmp_path / "derived.scgraph")

    derived_networks.derive_network_file(
        parent_file, derived_file, bbox=BBOX, min_node_count_of_component=1
    )

    # The nodes 4, 21 and 31 are outside the bbox: a road node, a sea node and
    # an airport.
    assert _nodes_by_mode(derived_file) == {
        "road": [1, 2, 3],
        "port": [10],
        "sea": [20],
        "airport": [30],
    }


def test_a_bbox_node_mode_that_the_parent_file_lacks_is_refused(
    parent_file, tmp_path
):
    with pytest.raises(ValueError, match="node_modes_cut_by_bbox"):
        derived_networks.derive_network_file(
            parent_file,
            str(tmp_path / "derived.scgraph"),
            bbox=BBOX,
            node_modes_cut_by_bbox=["tram"],
        )


def test_a_bbox_with_its_south_above_its_north_is_refused(
    parent_file, tmp_path
):
    south, west, north, east = 1, -1, -1, 1

    with pytest.raises(ValueError, match="south above its north"):
        derived_networks.derive_network_file(
            parent_file,
            str(tmp_path / "bbox.scgraph"),
            bbox=(south, west, north, east),
        )


# The network of the validation test, at the ends of three cases that the
# pipeline `osm_region_multimodal` lists for `europe/denmark`. A road of 100 + 87 km
# joins Aarhus to Copenhagen. It passes through a road node north of Denmark.
# - `aarhus_to_copenhagen_intermodal` asks for a route of 186.9 km, within
#   10 %, between the two towns. This network passes the case.
# - `arhus_port` asks that the port of Aarhus is joined to a road, to a
#   railway and to a sea lane. `aalborg_airport` asks for an airport at
#   Aalborg. This network fails the two cases.
AARHUS, COPENHAGEN = [56.1629, 10.2039], [55.6761, 12.5683]
ARHUS_PORT, NORTH_OF_DENMARK = [56.15, 10.216667], [58, 11.4]
# This bbox holds the two towns and the port. The node north of Denmark and
# Aalborg are outside it.
DENMARK_BBOX = (55, 9, 57, 13)


@pytest.fixture(scope="module")
def denmark_file(tmp_path_factory):
    path = str(tmp_path_factory.mktemp("denmark") / "denmark.scgraph")
    GeoGraph(
        graph=[{1: 1.6, 2: 100.0}, {0: 1.6}, {0: 100.0, 3: 87.0}, {2: 87.0}],
        nodes=[AARHUS, ARHUS_PORT, NORTH_OF_DENMARK, COPENHAGEN],
        shapes=[{}, {}, {}, {}],
        node_mode_ids=[0, 1, 0, 0],
        node_mode_table=[{"name": "road"}, {"name": "port"}],
        coordinate_dtype="int32",
    ).save_as_scgraph(
        path,
        metadata=pipelines.build_metadata(
            "osm_region_multimodal", "europe/denmark", 1, []
        ),
    )
    return path


def test_a_derived_file_fails_only_for_a_case_that_its_parent_file_passes(
    denmark_file, tmp_path
):
    whole_file = str(tmp_path / "whole.scgraph")
    cut_file = str(tmp_path / "cut.scgraph")
    derived_networks.derive_network_file(
        denmark_file, whole_file, min_node_count_of_component=1
    )
    derived_networks.derive_network_file(
        denmark_file,
        cut_file,
        bbox=DENMARK_BBOX,
        node_modes_cut_by_bbox=["road"],
        min_node_count_of_component=1,
    )

    # The whole network passes one case and fails two, as its parent file.
    derived_command.validate_derived_network_file(whole_file, denmark_file)
    # The bbox cuts the road between the two towns. The message names this
    # case, and not the case of the port, which the parent file fails too.
    with pytest.raises(
        RuntimeError, match="passes: aarhus_to_copenhagen_intermodal$"
    ):
        derived_command.validate_derived_network_file(cut_file, denmark_file)


# A small world for the files of a network release, with the six modes of
# `osm_world_multimodal`. Each of the eight regions of `DERIVED_NETWORKS` has a
# road of 10 nodes. Europe also has a railway of 10 nodes. A port at the end of
# the road of Europe starts a sea lane of 10 nodes. Two neighbours are 1 km
# apart. Each derived network then has components of at least 10 nodes, the
# smallest that a derivation keeps by default.
WORLD_NODE_MODE_TABLE = [
    {"name": name}
    for name in ("road", "rail", "sea", "port", "airport", "rail_terminal")
]
# One point inside the bbox of each region, where its road starts
REGION_POINTS = {
    "europe": [50, 10],
    "north_america": [40, -100],
    "south_america": [-20, -60],
    "africa": [0, 20],
    "west_south_asia": [25, 60],
    "east_southeast_asia": [20, 110],
    "north_asia": [60, 100],
    "oceania": [-25, 135],
}


# What a pipeline records in the header of the file that it builds: its docstring,
# and each source with its credit and its license
WORLD_DESCRIPTION = (
    "The roads, the railways and the sea lanes of a small world."
)
WORLD_SOURCE = {"name": "osm", "credit": "The mappers", "license": "ODbL-1.0"}


def _write_small_world(path, pipeline_name):
    """Write the small world to `path`, as a file that the pipeline
    `pipeline_name` built."""
    nodes, node_mode_ids, links = [], [], []

    def add_chain(start, mode, count=10):
        first = len(nodes)
        latitude, longitude = start
        nodes.extend([latitude, longitude + 0.01 * i] for i in range(count))
        node_mode_ids.extend([mode] * count)
        links.extend((u, u + 1) for u in range(first, first + count - 1))
        return first + count - 1  # the last node of the chain

    for name, point in REGION_POINTS.items():
        end_of_road = add_chain(point, mode=0)
        if name == "europe":
            add_chain([51, 10], mode=1)  # the railway
            port = add_chain([50, 10.1], mode=3, count=1)
            links.append((end_of_road, port))
            links.append((port, len(nodes)))  # to the first node of the lane
            add_chain([50, 10.11], mode=2)
    graph = [{} for _ in nodes]
    for u, v in links:
        graph[u][v] = graph[v][u] = 1.0
    shapes = [{} for _ in nodes]
    shapes[0][1] = shapes[1][0] = [[50.001, 10.005]]  # one edge has a shape
    GeoGraph(
        graph=graph,
        nodes=nodes,
        shapes=shapes,
        node_mode_ids=node_mode_ids,
        node_mode_table=WORLD_NODE_MODE_TABLE,
        # A zones file needs a network with classes. This network has no travel profiles, so
        # its edges get the class `road_connector`. For any other class of roads, the notes of
        # a network release must also describe the travel profiles
        class_table=[{"name": "road_connector", "edge_mode": "road"}],
        edge_classes=[
            dict.fromkeys(edges, "road_connector") for edges in graph
        ],
        coordinate_dtype="int32",
    ).save_as_scgraph(
        path,
        metadata=pipelines.build_metadata(
            pipeline_name, None, 1, [WORLD_SOURCE], WORLD_DESCRIPTION
        ),
    )
    return path


@pytest.fixture(scope="module")
def small_world_file(tmp_path_factory):
    folder = tmp_path_factory.mktemp("world")
    return _write_small_world(
        str(folder / "world_multimodal.scgraph"), "osm_world_multimodal"
    )


# The ten derived networks of a network release
DERIVED_NAMES = ["world_sea", "world_rail", *REGION_POINTS]


def test_a_network_release_gets_two_files_for_each_derived_network(
    small_world_file, tmp_path
):
    written = derived_networks.derive_network_release_files(
        small_world_file, tmp_path
    )

    assert [Path(path).name for path in written] == [
        f"{name}{suffix}.scgraph"
        for name in DERIVED_NAMES
        for suffix in ("", ".no_shapes")
    ] + ["world_multimodal.no_shapes.scgraph"]


def _draft_network_release(files, folder):
    """Run `utils/draft_network_release.py` on the network files of the folder `files`,
    as the workflow `build_networks.yml` does. The draft is in `folder / "release"`.
    """
    previous = folder / "previous"
    previous.mkdir()
    return subprocess.run(
        [
            sys.executable,
            Path(__file__).parent.parent / "utils" / "draft_network_release.py",
            files,
            previous,
            folder / "release",
            "networks-2000.01.01",
            "the commit of the run",
        ],
        capture_output=True,
        text=True,
    )


# The world file without shapes is derived from the world file, and it is not a derived
# network.
def test_the_index_of_a_network_release_describes_every_file(
    small_world_file, tmp_path
):
    files = tmp_path / "files"
    files.mkdir()
    shutil.copy(small_world_file, files)
    derived_networks.derive_network_release_files(small_world_file, files)

    draft = _draft_network_release(files, tmp_path)

    assert draft.returncode == 0, draft.stderr

    index = json.loads((tmp_path / "release" / "networks.json").read_text())
    description = {
        network["file"]: network["description"] for network in index["networks"]
    }
    assert (
        description["world_multimodal.no_shapes.scgraph.gz"]
        == description["world_multimodal.scgraph.gz"]
        == WORLD_DESCRIPTION
    )
    assert description["europe.no_shapes.scgraph.gz"] == (
        derived_networks.describe_derived_network("europe")
    )


def _run_pinned_module(index):
    """Return the constants of the module that `utils/pin_network_release.py` writes, by name.

    A maintainer runs this script after the publication of a network release. The script reads
    `networks.json` of this release, and writes a Python module. Here, `index` is the content of
    the `networks.json` of a draft, so the test needs no publication."""
    utils = Path(__file__).parent.parent / "utils"
    pin_network_release = runpy.run_path(str(utils / "pin_network_release.py"))
    module = {}
    exec(pin_network_release["format_module"](**index), module)
    return module


@pytest.fixture
def files_with_streets(small_world_file, tmp_path):
    """The folder of the files from which a network release is made. As in the workflow
    `build_networks.yml`, one job first writes the zones of `world_streets` into a draft of its
    own. The folder holds this draft beside the files of the other networks."""
    streets_folder, files = tmp_path / "streets", tmp_path / "files"
    streets_folder.mkdir()
    files.mkdir()
    _write_small_world(
        str(streets_folder / "world_streets.scgraph"), "osm_world_multimodal"
    )
    _draft_network_release(streets_folder, streets_folder)
    (streets_folder / "release").rename(files / "world_streets")
    shutil.copy(small_world_file, files)
    derived_networks.derive_network_release_files(small_world_file, files)
    return files


def test_no_network_release_is_drafted_without_the_zones_of_the_streets(
    files_with_streets, tmp_path
):
    (files_with_streets / "world_streets" / "world_streets.zones").unlink()

    draft = _draft_network_release(files_with_streets, tmp_path)

    assert draft.returncode != 0
    assert "world_streets.zones: its parts" in draft.stderr


def test_a_network_release_publishes_the_streets_of_the_world_as_zones_only(
    files_with_streets, tmp_path
):
    draft = _draft_network_release(files_with_streets, tmp_path)

    assert draft.returncode == 0, draft.stderr
    release = tmp_path / "release"
    assert [file.name for file in release.glob("world_streets*")] == [
        "world_streets.zones"
    ]
    module = _run_pinned_module(
        json.loads((release / "networks.json").read_text())
    )
    # Bytes 8 to 39 of a zones file hold the digest of its index
    digest_of_each_index = {
        file.stem: file.read_bytes()[8:40].hex()
        for file in release.glob("*.zones")
    }
    assert {"europe", "world_streets"} <= digest_of_each_index.keys()
    assert module["ZONES_INDEX_SHA256"] == digest_of_each_index
    assert not any("streets" in name for name in module["CONTENT_SHA256"])
    # The size that `GeoGraph.list_geographs` gives is the size of all the zones
    size_mb = (release / "world_streets.zones").stat().st_size / 1e6
    assert module["NETWORKS"]["world_streets"]["download_mb"] == round(
        size_mb, 1
    )


def _write_world_of_two_nodes(folder, class_table):
    """Write the file `world_multimodal.scgraph` of a network of one road, with the
    classes of `class_table` and the travel profiles `car` and `bike`."""
    write_network_of_points_and_edges(
        folder / "world_multimodal.scgraph",
        [{"name": "car"}, {"name": "bike"}],
        points=[(50, 10), (50, 10.01)],
        edges=[(0, 1, 0b11), (1, 0, 0b11)],
        header={
            "classes": class_table,
            **pipelines.build_metadata(
                "osm_world_multimodal",
                None,
                1,
                [WORLD_SOURCE],
                WORLD_DESCRIPTION,
            ),
        },
    )


# `CLASS_TABLE` holds every class of railway lines. So this test also fails when a new
# class has no known tag, long before the build of a network release.
def test_the_notes_of_a_network_release_describe_each_class(tmp_path):
    files = tmp_path / "files"
    files.mkdir()
    _write_world_of_two_nodes(files, CLASS_TABLE)

    draft = _draft_network_release(files, tmp_path)

    assert draft.returncode == 0, draft.stderr
    notes = (tmp_path / "release" / "notes.md").read_text()
    assert (
        "| `motorway` | `highway=motorway` | `car`. `bike` only with a tag such as "
        "`bicycle=yes` |" in notes
    )
    assert (
        "| `rail_main` | `railway=rail` with `usage=main`, without `highspeed=yes` | "
        "Not applicable |" in notes
    )


def test_no_network_release_is_drafted_with_a_class_without_a_known_tag(
    tmp_path,
):
    files = tmp_path / "files"
    files.mkdir()
    _write_world_of_two_nodes(
        files, [{"name": "ice_road", "edge_mode": "road"}]
    )

    draft = _draft_network_release(files, tmp_path)

    assert draft.returncode != 0
    assert "'ice_road' has no known OpenStreetMap tag" in draft.stderr


def test_a_derived_network_has_the_modes_or_the_bbox_of_its_name(
    small_world_file, tmp_path
):
    written = derived_networks.derive_network_release_files(
        small_world_file,
        tmp_path,
        ["europe", "world_sea"],
    )

    europe, europe_without_shapes, world_sea, _ = map(
        GeoGraph.get_scgraph_info, written
    )
    # The road and the railway of Europe, the port and the sea lane. The
    # roads of the seven other regions are outside the bbox.
    assert (europe["nodes"], europe["has_shapes"]) == (31, True)
    assert (
        europe_without_shapes["nodes"],
        europe_without_shapes["has_shapes"],
    ) == (
        31,
        False,
    )
    # `world_sea` keeps the port and the sea lane.
    assert world_sea["nodes"] == 11
    assert world_sea["selection"]["node_modes"] == ["sea", "port"]


def test_a_name_that_is_not_a_derived_network_is_refused(
    small_world_file, tmp_path
):
    with pytest.raises(ValueError, match="Unknown derived network 'atlantis'"):
        derived_networks.derive_network_release_files(
            small_world_file, tmp_path, ["atlantis"]
        )


# The command writes the two files of each derived network that it names. With
# `--no-validate`, it does not check them against the cases of the pipeline.
def test_the_derive_command_writes_without_validation_when_asked(
    small_world_file, tmp_path, capsys
):
    derived_command.main(
        [
            small_world_file,
            str(tmp_path),
            "world_sea",
            "--no-validate",
        ]
    )

    printed = capsys.readouterr().out.split()
    assert printed == [
        str(tmp_path / "world_sea.scgraph"),
        str(tmp_path / "world_sea.no_shapes.scgraph"),
    ]
    assert all(Path(path).is_file() for path in printed)
