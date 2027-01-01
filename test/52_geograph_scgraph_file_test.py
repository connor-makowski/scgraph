import copy
import hashlib
import json
import math
import os
import pickle
import random
from array import array

import pytest
from helpers import (
    write_elevation_tile,
    write_network_of_points_and_edges,
    write_network_of_two_nodes,
)

from scgraph import GeoGraph
from scgraph.geometry import coordinates
from scgraph.network_model import network_file
from scgraph.geometry.hilbert import get_hilbert_order
from scgraph.utils import has_cpp

# The small network has four nodes, listed in Hilbert order. Node 0 has a
# one-way edge to node 2 and a two-way edge with node 1, with an integer weight.
# Node 3 has no edge. Only the edge from 0 to 1 has a shape.
SMALL_GRAPH = [{2: 1.25, 1: 5}, {0: 5}, {}, {}]
SMALL_NODES = [(0.0, 0.0), (0.0, 0.01), (0.01, 0.0), (1.0, 1.0)]
# In floating point, 0.0029 * 1e7 is just below 29000. A file that stores
# 1e-7 degree must round this latitude, not cut it.
SMALL_SHAPES = [{1: [(0.0029, 0.0058)]}, {}, {}, {}]
# The sources that `build_geograph` records look like these. A network built
# from many extracts keeps them all.
SOURCES = [
    {
        "name": f"region-{i}",
        "url": f"https://download.geofabrik.de/region-{i}-latest.osm.pbf",
        "sha256": f"{i:064x}",
        "credit": "© OpenStreetMap contributors",
        "license": "ODbL-1.0",
    }
    for i in range(100)
]


def _small(external_node_ids=None, nodes=SMALL_NODES, shapes=SMALL_SHAPES):
    return GeoGraph(
        graph=[dict(row) for row in SMALL_GRAPH],
        nodes=[list(node) for node in nodes],
        shapes=shapes,
        geograph_units="mi",
        external_node_ids=external_node_ids,
    )


def _route_0_to_1(geograph):
    # Through the edge 0 -> 1, which has a shape
    return geograph.get_route(
        origin={"latitude": 0, "longitude": 0},
        destination={"latitude": 0, "longitude": 0.01},
        origin_snap_type="closest",
        destination_snap_type="closest",
    )["coordinate_path"]


@pytest.fixture(scope="module")
def small_file(tmp_path_factory):
    """The path of a file of the small network, saved with its sources. The
    tests read this file and do not change it."""
    path = str(tmp_path_factory.mktemp("small") / "small.scgraph")
    _small().save_as_scgraph(path, metadata={"sources": SOURCES})
    return path


def test_a_saved_network_is_read_back_as_it_was_saved(small_file):
    loaded = GeoGraph.load_from_scgraph(small_file)

    assert loaded.graph_object.graph == SMALL_GRAPH
    assert loaded.nodes == SMALL_NODES
    assert loaded.geograph_units == "mi"
    assert loaded.intermediate_nodes == SMALL_SHAPES
    assert loaded.metadata == {"sources": SOURCES}


def test_a_network_saved_without_its_shapes_is_read_back_without_shapes(
    tmp_path,
):
    path = str(tmp_path / "small.scgraph")
    _small().save_as_scgraph(path, save_shapes=False)

    loaded = GeoGraph.load_from_scgraph(path)

    assert loaded.intermediate_nodes is None
    assert loaded.graph_object.graph == SMALL_GRAPH


def test_a_loaded_network_is_saved_again_with_its_sources(small_file, tmp_path):
    again = str(tmp_path / "again.scgraph")

    GeoGraph.load_from_scgraph(small_file).save_as_scgraph(again)

    assert GeoGraph.get_scgraph_info(again)["sources"] == SOURCES


def test_shapes_read_from_a_file_behave_as_the_list_that_was_saved(small_file):
    shapes = GeoGraph.load_from_scgraph(small_file).intermediate_nodes

    assert shapes[-4] == SMALL_SHAPES[0]
    assert shapes[1:3] == SMALL_SHAPES[1:3]
    assert type(copy.copy(shapes)) is list
    assert copy.deepcopy(shapes) == SMALL_SHAPES


# A node keeps the id that the geograph was given for it. Without ids, the id
# of a node is its position. A node added since gets a negative id, and a save
# keeps them all.
@pytest.mark.parametrize(
    "external_node_ids, ids_before_the_addition",
    [
        pytest.param([7, 5, 3, 1], [7, 5, 3, 1], id="ids within 32 bits"),
        pytest.param(
            [2**40, 5, 3, 1], [2**40, 5, 3, 1], id="an id beyond 32 bits"
        ),
        pytest.param(None, [0, 1, 2, 3], id="no ids: the positions"),
    ],
)
def test_external_node_ids_and_the_id_of_an_added_node_are_kept_through_saves(
    tmp_path, external_node_ids, ids_before_the_addition
):
    path, again = str(tmp_path / "small.scgraph"), str(
        tmp_path / "again.scgraph"
    )
    _small(external_node_ids).save_as_scgraph(path)
    loaded = GeoGraph.load_from_scgraph(path)
    loaded.add_coord_node({"latitude": 2.0, "longitude": 2.0}, auto_edge=False)
    # Saved to another file: Windows does not replace a mapped file
    loaded.save_as_scgraph(again)

    assert GeoGraph.load_from_scgraph(again).external_node_ids == [
        *ids_before_the_addition,
        -1,
    ]


# OpenStreetMap has node ids beyond 32 bits. No call of GeoGraph shows the
# size of the ids in the file: the test reads the arrays of the file.
@pytest.mark.parametrize(
    "external_node_ids, bytes_per_id",
    [
        pytest.param([7, 5, 3, 1], 4, id="ids within 32 bits"),
        pytest.param([2**40, 5, 3, 1], 8, id="an id beyond 32 bits"),
    ],
)
def test_external_node_ids_are_stored_in_32_bits_when_they_all_fit_and_else_in_64(
    tmp_path, external_node_ids, bytes_per_id
):
    path = str(tmp_path / "small.scgraph")
    _small(external_node_ids).save_as_scgraph(path)

    arrays, _ = network_file.read(path)

    assert arrays["external_node_ids"].itemsize == bytes_per_id


def _small_listed_backwards():
    """The small network with its nodes listed from the last to the first:
    node i of the small network is node 3 - i here."""
    return GeoGraph(
        graph=[{}, {}, {3: 5}, {1: 1.25, 2: 5}],
        nodes=[[1.0, 1.0], [0.01, 0.0], [0.0, 0.01], [0.0, 0.0]],
        shapes=[{}, {}, {}, {2: [[0.0029, 0.0058]]}],
    )


def test_a_file_lists_the_nodes_in_hilbert_order(tmp_path):
    # The small network lists its nodes in Hilbert order: the file of the
    # same network listed backwards holds the small network.
    path = str(tmp_path / "small.scgraph")
    _small_listed_backwards().save_as_scgraph(path)

    loaded = GeoGraph.load_from_scgraph(path)

    assert loaded.nodes == SMALL_NODES
    assert loaded.graph_object.graph == SMALL_GRAPH
    assert loaded.intermediate_nodes == SMALL_SHAPES
    # A node moved by the save keeps its former position as its id.
    assert list(loaded.external_node_ids) == [3, 2, 1, 0]


def test_a_save_does_not_change_the_order_of_the_nodes_of_the_geograph(
    tmp_path,
):
    backwards = _small_listed_backwards()

    backwards.save_as_scgraph(str(tmp_path / "small.scgraph"))

    assert backwards.nodes == [(1.0, 1.0), (0.01, 0.0), (0.0, 0.01), (0.0, 0.0)]
    assert backwards.graph_object.graph == [{}, {}, {3: 5}, {1: 1.25, 2: 5}]


both_coordinate_dtypes = pytest.mark.parametrize(
    "coordinate_dtype", ["float64", "int32"]
)


@both_coordinate_dtypes
def test_a_loaded_file_is_saved_again_as_the_same_file(
    tmp_path, coordinate_dtype
):
    # The second file has the digest of the first: the same bytes, so the
    # same order of nodes, the same ids and the same dtype of coordinates
    path, again = str(tmp_path / "small.scgraph"), str(
        tmp_path / "again.scgraph"
    )
    digest = _small_listed_backwards().save_as_scgraph(
        path, coordinate_dtype=coordinate_dtype
    )

    digest_again = GeoGraph.load_from_scgraph(path).save_as_scgraph(again)

    assert digest_again == digest


# The sea network has two nodes. The road network has two nodes, then gets a
# node without a mode and a road node. The join adds the sea network, through a
# connection point without a mode.
@pytest.fixture(scope="module")
def sea():
    sea = GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}],
        nodes=[[1, 0], [1, 1]],
        node_mode_table=[{"name": "sea", "source": "lanes"}],
    )
    sea.metadata = {"sources": [{"name": "lanes"}]}
    return sea


@pytest.fixture(scope="module")
def road_joined_with_sea(sea):
    road = GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}],
        nodes=[[0, 1], [0, 0]],
        node_mode_table=[{"name": "road", "source": "osm"}],
    )
    road.metadata = {"sources": [{"name": "osm"}]}
    road.add_coord_node({"latitude": 0, "longitude": 3})
    road.add_coord_node({"latitude": 0, "longitude": 2}, node_mode="road")
    return GeoGraph.join([road, sea], connection_points=[[0.5, 0.5]])


@pytest.fixture(scope="module")
def road_and_sea_file(road_joined_with_sea, tmp_path_factory):
    path = str(tmp_path_factory.mktemp("modes") / "modes.scgraph")
    road_joined_with_sea.save_as_scgraph(path)
    return path


def test_additions_and_a_join_give_each_node_its_node_mode_and_cite_both_sources(
    road_joined_with_sea,
):
    road = road_joined_with_sea

    # The mode of the additions comes after the road mode. The connection
    # point has the mode without a name.
    assert road.node_mode_table == [
        {"name": "road", "source": "osm"},
        {"name": None},
        {"name": "sea", "source": "lanes"},
    ]
    assert road.node_modes == ["road", None, "sea"]
    # The three road nodes, the node without a mode and the connection point,
    # then the two sea nodes
    assert list(road.node_mode_ids) == [0, 0, 0, 1, 1, 2, 2]
    # Each mode names its source, so the joined geograph needs both sources
    assert road.metadata["sources"] == [{"name": "osm"}, {"name": "lanes"}]


def test_a_file_lists_the_nodes_node_mode_by_node_mode_with_their_node_modes_and_ids(
    road_joined_with_sea, road_and_sea_file
):
    road = road_joined_with_sea

    loaded = GeoGraph.load_from_scgraph(road_and_sea_file)

    assert loaded.node_mode_table == road.node_mode_table
    assert list(loaded.node_mode_ids) == [0, 0, 0, 1, 1, 2, 2]
    # Each node keeps its mode and its id, whatever its new position.
    assert sorted(
        zip(loaded.node_mode_ids, loaded.external_node_ids, loaded.nodes)
    ) == sorted(zip(road.node_mode_ids, road.external_node_ids, road.nodes))


# The road nodes of this network make components of fewer than 10 nodes, the
# smallest component that a selection keeps by default. So a selection of this
# network keeps every component.
def test_a_part_of_one_node_mode_has_the_nodes_of_that_node_mode_only(
    road_and_sea_file,
):
    roads = GeoGraph.load_from_scgraph(road_and_sea_file).select(
        node_modes=["road"], min_node_count_of_component=0
    )

    assert sorted(roads.nodes) == [(0, 0), (0, 1), (0, 2)]


def test_a_part_of_one_node_mode_routes_on_that_node_mode(road_and_sea_file):
    # The destination is a sea node of the file. On roads only, the route
    # ends at the road node closest to it, (0, 1).
    roads = GeoGraph.load_from_scgraph(road_and_sea_file).select(
        node_modes=["road"], min_node_count_of_component=0
    )

    route = roads.get_route(
        origin={"latitude": 0, "longitude": 0},
        destination={"latitude": 1, "longitude": 1},
        origin_snap_type="closest",
        destination_snap_type="closest",
    )

    assert route["coordinate_path"] == [(0, 0), (0, 0), (0, 1), (1, 1)]


def test_a_node_of_a_257th_node_mode_is_refused_and_changes_nothing():
    node_mode_table = [{"name": str(i)} for i in range(256)]
    geograph = GeoGraph(
        graph=[{}], nodes=[[0, 0]], node_mode_table=node_mode_table
    )

    with pytest.raises(ValueError, match="at most 256 node modes"):
        geograph.add_coord_node(
            {"latitude": 0, "longitude": 1}, node_mode="new"
        )

    assert (len(geograph.nodes), len(geograph.node_mode_table)) == (1, 256)


@pytest.mark.skipif(has_cpp(), reason="a C++ graph is not picklable")
def test_a_pickled_geograph_keeps_its_external_node_ids(tmp_path):
    geo = pickle.loads(pickle.dumps(_small([7, 5, 3, 1])))
    geo.add_coord_node({"latitude": 2.0, "longitude": 2.0}, auto_edge=False)
    geo.save_as_scgraph(str(tmp_path / "small.scgraph"))
    loaded = GeoGraph.load_from_scgraph(str(tmp_path / "small.scgraph"))
    assert loaded.external_node_ids == [7, 5, 3, 1, -1]


# Without `node_mode_table`, a geograph has one node mode: the node mode id 1 does
# not exist.
@pytest.mark.parametrize(
    "columns, message",
    [
        pytest.param(
            {"external_node_ids": [7, 5, 3]},
            "one id per node",
            id="fewer node ids than nodes",
        ),
        pytest.param(
            {"node_mode_ids": [0, 0, 0]},
            "a row of node_mode_table",
            id="fewer node modes than nodes",
        ),
        pytest.param(
            {"node_mode_ids": [0, 0, 0, 1]},
            "a row of node_mode_table",
            id="a node mode id beyond the node modes",
        ),
    ],
)
def test_a_geograph_whose_external_node_ids_or_node_mode_ids_do_not_fit_is_refused(
    columns, message
):
    with pytest.raises(ValueError, match=message):
        GeoGraph(graph=[{}, {}, {}, {}], nodes=SMALL_NODES, **columns)


def _small_with_fine_coordinates(coordinate_dtype):
    """The small network with two coordinates that are not multiples of 1e-7
    degree: the longitude of node 3 and the latitude of the shape point.
    `coordinate_dtype` is how the geograph says its coordinates are stored."""
    geograph = _small(nodes=[*SMALL_NODES[:3], (1.0, 1.000000001)])
    geograph.coordinate_dtype = coordinate_dtype
    geograph.intermediate_nodes = [{1: [[0.0029000001, 0.0058]]}, {}, {}, {}]
    return geograph


def test_a_loaded_file_keeps_the_circuity_defaults_of_the_saved_geograph(
    tmp_path,
):
    path = str(tmp_path / "small.scgraph")
    geograph = _small()
    geograph.default_off_graph_circuity = 2
    geograph.default_snap_circuity = 3
    geograph.save_as_scgraph(path)

    loaded = GeoGraph.load_from_scgraph(path)

    assert loaded.default_off_graph_circuity == 2
    assert loaded.default_snap_circuity == 3


# A file stores its coordinates as the geograph does, unless `save_as_scgraph`
# gets a `coordinate_dtype`. The two cases of each test below give the dtype
# in these two ways.
@pytest.mark.parametrize(
    "dtype_of_the_geograph, save_options",
    [
        pytest.param("float64", {}, id="a float64 geograph"),
        pytest.param(
            "int32", {"coordinate_dtype": "float64"}, id="saved as float64"
        ),
    ],
)
def test_a_file_stored_as_float64_keeps_the_exact_coordinates(
    tmp_path, dtype_of_the_geograph, save_options
):
    path = str(tmp_path / "small.scgraph")
    _small_with_fine_coordinates(dtype_of_the_geograph).save_as_scgraph(
        path, **save_options
    )

    loaded = GeoGraph.load_from_scgraph(path)

    assert GeoGraph.get_scgraph_info(path)["coordinate_dtype"] == "float64"
    assert loaded.nodes[3] == (1.0, 1.000000001)
    assert loaded.intermediate_nodes[0][1] == [(0.0029000001, 0.0058)]


@pytest.mark.parametrize(
    "dtype_of_the_geograph, save_options",
    [
        pytest.param("int32", {}, id="an int32 geograph"),
        pytest.param(
            "float64", {"coordinate_dtype": "int32"}, id="saved as int32"
        ),
    ],
)
def test_a_file_stored_as_int32_rounds_the_coordinates_to_1e_7_degree(
    tmp_path, dtype_of_the_geograph, save_options
):
    path = str(tmp_path / "small.scgraph")
    _small_with_fine_coordinates(dtype_of_the_geograph).save_as_scgraph(
        path, **save_options
    )

    loaded = GeoGraph.load_from_scgraph(path)

    assert GeoGraph.get_scgraph_info(path)["coordinate_dtype"] == "int32"
    assert loaded.nodes[3] == (1.0, 1.0)
    assert loaded.intermediate_nodes[0][1] == [(0.0029, 0.0058)]


@both_coordinate_dtypes
def test_a_route_on_a_loaded_network_passes_the_points_of_the_shapes(
    tmp_path, coordinate_dtype
):
    path = str(tmp_path / "small.scgraph")
    _small().save_as_scgraph(path, coordinate_dtype=coordinate_dtype)

    route = _route_0_to_1(GeoGraph.load_from_scgraph(path))

    assert (0.0029, 0.0058) in route
    assert route == _route_0_to_1(_small())


# A road goes both ways between node 0 and node 1, and bends at two points. The
# edge 1 -> 0 passes the bend points in the reverse order. A file stores the
# points of the edge 0 -> 1 only, because the edge 1 -> 0 has the higher
# origin id. The edge 1 -> 0 reads them backwards.
TWO_WAY_ROAD = [{1: 1.2}, {0: 1.2}]
TWO_WAY_ROAD_NODES = [(0.0, 0.0), (0.0, 0.01)]
BEND = [(0.002, 0.003), (0.002, 0.007)]
TWO_WAY_ROAD_SHAPES = [{1: BEND}, {0: BEND[::-1]}]


def _two_way_road(shapes):
    return GeoGraph(
        graph=[dict(row) for row in TWO_WAY_ROAD],
        nodes=[list(node) for node in TWO_WAY_ROAD_NODES],
        shapes=shapes,
    )


def _route_1_to_0(geograph):
    # Through the edge 1 -> 0, which reads the points of its reverse edge
    return geograph.get_route(
        origin={"latitude": 0, "longitude": 0.01},
        destination={"latitude": 0, "longitude": 0},
    )["coordinate_path"]


@both_coordinate_dtypes
def test_a_two_way_road_is_read_with_its_shape_both_ways_and_stored_once(
    tmp_path, coordinate_dtype
):
    path = str(tmp_path / "road.scgraph")
    _two_way_road(TWO_WAY_ROAD_SHAPES).save_as_scgraph(
        path, coordinate_dtype=coordinate_dtype
    )

    loaded = GeoGraph.load_from_scgraph(path)

    assert loaded.intermediate_nodes == TWO_WAY_ROAD_SHAPES
    # A latitude and a longitude for each of the 2 bend points
    assert len(network_file.read(path)[0]["shape_points"]) == 4


def test_a_route_over_a_two_way_road_passes_the_bend_points_in_its_direction(
    tmp_path,
):
    path = str(tmp_path / "road.scgraph")
    _two_way_road(TWO_WAY_ROAD_SHAPES).save_as_scgraph(path)

    route = _route_1_to_0(GeoGraph.load_from_scgraph(path))

    assert route == _route_1_to_0(_two_way_road(TWO_WAY_ROAD_SHAPES))


# Two roads join node 0 and node 1, one road in each direction. The road from
# node 1 to node 0 passes south of the bend, so the two shapes differ.
def test_two_roads_of_different_shapes_between_two_nodes_keep_both_shapes(
    tmp_path,
):
    south_bend = [(-0.002, 0.007), (-0.002, 0.003)]
    shapes = [{1: BEND}, {0: south_bend}]
    path = str(tmp_path / "roads.scgraph")
    _two_way_road(shapes).save_as_scgraph(path)

    loaded = GeoGraph.load_from_scgraph(path)

    assert loaded.intermediate_nodes == shapes


@pytest.mark.parametrize(
    "coordinates, message",
    [
        pytest.param(
            {"nodes": [*SMALL_NODES[:3], [1.0, float("nan")]]},
            "Node 3",
            id="a node",
        ),
        pytest.param(
            {
                "shapes": [
                    {1: [[0.0029, float("inf")]]},
                    {},
                    {},
                    {},
                ]
            },
            "edge 0 -> 1",
            id="a shape point",
        ),
    ],
)
def test_a_coordinate_that_is_not_a_finite_number_is_refused_and_located(
    tmp_path, coordinates, message
):
    geograph = _small(**coordinates)

    with pytest.raises(ValueError, match=message):
        geograph.save_as_scgraph(str(tmp_path / "small.scgraph"))


def test_a_coordinate_beyond_the_range_of_int32_is_refused_as_int32(tmp_path):
    # An int32 holds up to 214.7483647 degrees, in units of 1e-7 degree
    geograph = _small()
    geograph.intermediate_nodes = [{1: [[0.0029, 214.75]]}, {}, {}, {}]

    with pytest.raises(ValueError, match="within ±214.7483647"):
        geograph.save_as_scgraph(
            str(tmp_path / "small.scgraph"), coordinate_dtype="int32"
        )


def test_an_unknown_coordinate_dtype_is_refused(tmp_path):
    with pytest.raises(ValueError, match="must be 'float64' or 'int32'"):
        _small().save_as_scgraph(
            str(tmp_path / "small.scgraph"), coordinate_dtype="int16"
        )


# scgraph writes the metrics of the geograph itself, and `get_scgraph_info`
# computes `has_elevations` from the arrays of the file
@pytest.mark.parametrize("key", ["metrics", "has_elevations"])
def test_metadata_may_not_set_a_key_that_scgraph_writes(tmp_path, key):
    with pytest.raises(ValueError, match="may not set"):
        _small().save_as_scgraph(
            str(tmp_path / "small.scgraph"), metadata={key: []}
        )


# Three sources. The first two give the time up to which their data goes. The
# first two also share a credit and a license.
DATED_SOURCES = [
    {**SOURCES[0], "version": "2026-11-06T20:21:43Z"},
    {**SOURCES[1], "version": "2026-10-01T00:00:00Z"},
    {**SOURCES[2], "credit": "NGA", "license": "NOASSERTION"},
]


@pytest.fixture(scope="module")
def dated_file(tmp_path_factory):
    """The path of a file of the small network with the dated sources, its
    coordinates stored as int32. The fixture also gives the digest that
    `save_as_scgraph` returned."""
    path = str(tmp_path_factory.mktemp("dated") / "small.scgraph")
    digest = _small().save_as_scgraph(
        path, metadata={"sources": DATED_SOURCES}, coordinate_dtype="int32"
    )
    return path, digest


def test_scgraph_info_describes_a_file_and_its_sources(dated_file):
    path, digest = dated_file

    info = GeoGraph.get_scgraph_info(path)

    assert (info["nodes"], info["edges"]) == (4, 3)
    assert info["metrics"] == [{"name": "length", "units": "mi"}]
    assert info["coordinate_dtype"] == "int32"
    assert info["has_shapes"] is True
    # The ids of the small network are the positions: the file stores none.
    assert info["has_external_node_ids"] is False
    assert info["content_sha256"] == digest
    assert info["sources"] == DATED_SOURCES
    # The credit line gives each credit once, with its license.
    assert info["attribution"] == (
        "© OpenStreetMap contributors (ODbL-1.0); NGA (NOASSERTION)"
    )
    # The data goes up to the latest of the times that the sources give.
    assert info["data_up_to"] == "2026-11-06T20:21:43Z"
    # The function of `network_file` gives the same dict.
    assert network_file.get_scgraph_info(path) == info


def test_a_node_mode_must_name_a_source_of_the_metadata(tmp_path):
    geograph = _small()
    geograph.node_mode_table = [{"name": None, "source": "region-0"}]

    with pytest.raises(ValueError, match="names no source"):
        geograph.save_as_scgraph(
            str(tmp_path / "small.scgraph"),
            metadata={"sources": [{"name": "elsewhere"}]},
        )


# Four nodes: west, north, south and east. Two routes of the same length go
# from west to east, through north or through south. The two graphs differ
# only by the order in which the edges of west and east are listed. A search
# visits the edges in that order, and a network file keeps it.
WEST_NORTH_SOUTH_EAST = [[0.0, 0.0], [0.01, 0.01], [-0.01, 0.01], [0.0, 0.02]]
NORTH_LISTED_FIRST = [
    {1: 1.0, 2: 1.0},
    {3: 1.0, 0: 1.0},
    {0: 1.0, 3: 1.0},
    {2: 1.0, 1: 1.0},
]
SOUTH_LISTED_FIRST = [
    {2: 1.0, 1: 1.0},
    {3: 1.0, 0: 1.0},
    {0: 1.0, 3: 1.0},
    {1: 1.0, 2: 1.0},
]


def _route_west_to_east(geograph):
    return geograph.get_route(
        origin={"latitude": 0, "longitude": 0},
        destination={"latitude": 0, "longitude": 0.02},
        origin_snap_type="closest",
        destination_snap_type="closest",
    )["coordinate_path"]


@pytest.mark.parametrize(
    "graph",
    [NORTH_LISTED_FIRST, SOUTH_LISTED_FIRST],
    ids=["north listed first", "south listed first"],
)
def test_a_network_file_gives_the_route_of_the_graph_where_two_tie(
    tmp_path, graph
):
    path = str(tmp_path / "tie.scgraph")
    geograph = GeoGraph(
        graph=[dict(row) for row in graph], nodes=WEST_NORTH_SOUTH_EAST
    )
    geograph.save_as_scgraph(path)

    # Neither geograph is reduced: a reduction can break the tie the other way
    loaded = GeoGraph.load_from_scgraph(path)
    loaded.remove_reduction()
    geograph.remove_reduction()

    assert _route_west_to_east(loaded) == _route_west_to_east(geograph)


# The tests below write a file from arrays with `network_file.write`, as a
# pipeline does. This is the way to write a file that `save_as_scgraph` would
# never write. The edges are stored by origin: the edges of node u go to
# edge_destination_node_ids[node_first_edge_ids[u]:node_first_edge_ids[u + 1]].
# The header names the metrics of the file: the length first. Another metric
# gives its weight for 1 km between a query point and its node: here, no toll.
# Every header names the coordinate system and the order of the nodes.
CRS_AND_NODE_ORDER = {"crs": "EPSG:4326", "node_order": "hilbert"}
LENGTH_IN_KM = {"name": "length", "units": "km"}
TOLL = {"name": "toll", "units": "EUR", "off_graph_weight_per_km": 0.0}
ROAD_AND_PORT = [
    {"name": "road", "source": "roads"},
    {"name": "port", "source": "ports"},
]
# In a file, the row of a node mode also gives the count of its nodes. The
# nodes 0 and 1 are road nodes, and the node 2 is a port.
ROAD_AND_PORT_IN_A_FILE = [
    {"name": "road", "source": "roads", "node_count": 2},
    {"name": "port", "source": "ports", "node_count": 1},
]
ROAD_AND_PORT_HEADER = CRS_AND_NODE_ORDER | {
    "metrics": [LENGTH_IN_KM],
    "node_modes": ROAD_AND_PORT_IN_A_FILE,
}


def _two_road_nodes_and_a_port():
    """The arrays of a network of three nodes: two road nodes joined both
    ways, and a port without edges. The first node id is beyond 32 bits."""
    return {
        "node_first_edge_ids": array("i", [0, 1, 2, 2]),
        "edge_destination_node_ids": array("i", [1, 0]),
        "metric_length": array("d", [1.0, 1.0]),
        "node_points": array("d", [0.0, 0.0, 0.0, 1.0, 1.0, 1.0]),
        "external_node_ids": array("q", [2**40, 7, -1]),
    }


def test_a_file_written_from_arrays_is_loaded_as_the_network_of_the_arrays(
    tmp_path,
):
    path = str(tmp_path / "arrays.scgraph")
    network_file.write(path, _two_road_nodes_and_a_port(), ROAD_AND_PORT_HEADER)

    loaded = GeoGraph.load_from_scgraph(path)

    assert loaded.graph_object.graph == [{1: 1.0}, {0: 1.0}, {}]
    assert loaded.nodes == [(0.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
    assert list(loaded.external_node_ids) == [2**40, 7, -1]
    assert list(loaded.node_mode_ids) == [0, 0, 1]
    assert loaded.node_mode_table == ROAD_AND_PORT


# A pipeline says in the header what its lengths measure.
def test_a_load_then_a_save_keeps_the_description_of_the_lengths(tmp_path):
    length = LENGTH_IN_KM | {"description": "Length along the road."}
    path = str(tmp_path / "arrays.scgraph")
    saved = str(tmp_path / "saved.scgraph")
    network_file.write(
        path,
        _two_road_nodes_and_a_port(),
        CRS_AND_NODE_ORDER | {"metrics": [length]},
    )

    GeoGraph.load_from_scgraph(path).save_as_scgraph(saved)

    assert GeoGraph.get_scgraph_info(saved)["metrics"] == [length]


# scgraph writes one coordinate system and one order of the nodes. A file of
# another tool may name another one: its distances would be wrong.
@pytest.mark.parametrize(
    "written, other",
    [(b"EPSG:4326", b"EPSG:3857"), (b"hilbert", b"shuffle")],
)
def test_a_file_with_another_crs_or_node_order_is_refused_at_load(
    tmp_path, written, other
):
    path = tmp_path / "arrays.scgraph"
    network_file.write(
        str(path), _two_road_nodes_and_a_port(), ROAD_AND_PORT_HEADER
    )
    path.write_bytes(path.read_bytes().replace(written, other))

    with pytest.raises(ValueError, match=f"not '{other.decode()}'"):
        GeoGraph.load_from_scgraph(str(path))


# A file holds the three arrays of the shapes, or none of them. Here the file
# gives another name to its array of flags, so a reader does not find it.
def test_a_file_with_shapes_and_without_their_flags_is_refused_at_load(
    tmp_path,
):
    path = tmp_path / "arrays.scgraph"
    arrays = _two_road_nodes_and_a_port() | {
        "edge_first_shape_point_ids": array("i", [0, 0, 0]),
        "shape_points": array("d"),
    }
    network_file.write(str(path), arrays, ROAD_AND_PORT_HEADER)
    path.write_bytes(
        path.read_bytes().replace(
            b"edge_has_reversed_shape", b"edge_has_reversed_shapX"
        )
    )

    with pytest.raises(ValueError, match="missing shape arrays"):
        GeoGraph.load_from_scgraph(str(path))


# A search needs weights of zero or more. `network_file.write` does not check
# the weights, so a file may hold a toll below zero.
def test_a_file_with_a_weight_below_zero_is_refused_at_load(tmp_path):
    path = str(tmp_path / "arrays.scgraph")
    arrays = _two_road_nodes_and_a_port() | {
        "metric_toll": array("d", [2.5, -2.5])
    }
    network_file.write(
        path, arrays, ROAD_AND_PORT_HEADER | {"metrics": [LENGTH_IN_KM, TOLL]}
    )

    with pytest.raises(
        ValueError, match="node 1 to node 0 .*, in the metric 'toll'"
    ):
        GeoGraph.load_from_scgraph(path)


def test_a_file_with_a_length_below_zero_is_refused_at_load(tmp_path):
    path = str(tmp_path / "arrays.scgraph")
    arrays = _two_road_nodes_and_a_port() | {
        "metric_length": array("d", [1.0, -1.0])
    }
    network_file.write(path, arrays, ROAD_AND_PORT_HEADER)

    with pytest.raises(
        ValueError, match="node 1 to node 0 .*, in the metric 'length'"
    ):
        GeoGraph.load_from_scgraph(path)


# `bellman_ford` takes lengths below zero, so the other loads accept them.
def test_a_geograph_with_a_length_below_zero_is_read_back_from_graphjson(
    tmp_path,
):
    path = str(tmp_path / "small.graphjson")
    geograph = GeoGraph(graph=[{1: -1.0}, {0: 3.0}], nodes=[[0, 0], [0, 1]])
    geograph.save_as_graphjson(path)

    loaded = GeoGraph.load_from_graphjson(path)

    assert loaded.graph_object.bellman_ford(0, 1)["weight"] == -1.0


# The load refuses a length below zero, so a save must not write such a file.
def test_save_as_scgraph_refuses_a_length_below_zero(tmp_path):
    path = tmp_path / "small.scgraph"
    geograph = GeoGraph(graph=[{1: -1.0}, {0: 1.0}], nodes=[[0, 0], [0, 1]])

    with pytest.raises(ValueError, match="in the metric 'length'"):
        geograph.save_as_scgraph(path)

    assert not path.exists()


# `network_file.write` must refuse arrays that do not fit together, and name
# what is wrong. Each case below replaces or adds arrays of the valid network
# above.
@pytest.mark.parametrize(
    "invalid_arrays, message",
    [
        pytest.param(
            {"external_node_ids": array("q", [1, 2])},
            "one value of external_node_ids for each node",
            id="fewer node ids than nodes",
        ),
        pytest.param(
            {
                "edge_first_shape_point_ids": array("i", [0, 0, 0]),
                "shape_points": array("i"),
            },
            "coordinates of two dtypes",
            id="node points and shape points of two dtypes",
        ),
        pytest.param(
            {"edge_class_ids": array("B", [0])},
            "one value of edge_class_ids for each edge",
            id="fewer edge classes than edges",
        ),
        pytest.param(
            {
                "edge_first_shape_point_ids": array("i", [0, 0, 0]),
                "edge_has_reversed_shape": array("B", [0]),
                "shape_points": array("d"),
            },
            "one value of edge_has_reversed_shape for each edge",
            id="fewer flags of a reversed shape than edges",
        ),
        pytest.param(
            {
                "edge_speed_limits_in_hundredths_of_km_per_hour": array(
                    "H", [5000]
                )
            },
            "one value of edge_speed_limits_in_hundredths_of_km_per_hour for each edge",
            id="fewer speed limits than edges",
        ),
        pytest.param(
            {"edge_travel_profile_access": array("B", [1, 1])},
            "travel_profiles exactly when",
            id="travel profile access without a table of travel profiles",
        ),
    ],
)
def test_writing_arrays_that_do_not_fit_together_is_refused(
    tmp_path, invalid_arrays, message
):
    path = str(tmp_path / "arrays.scgraph")
    arrays = {**_two_road_nodes_and_a_port(), **invalid_arrays}

    with pytest.raises(ValueError, match=message):
        network_file.write(path, arrays, ROAD_AND_PORT_HEADER)


# A row of the list `classes` gives a class and the edge mode of its edges.
MOTORWAY = {"name": "motorway", "edge_mode": "road"}


# A value of `edge_class_ids` is the position of a row of the list `classes`
# of the metadata: a file has both, or neither. Each case gives the class ids
# of the edges, the header, and words of the error.
@pytest.mark.parametrize(
    "class_id_arrays, header, message",
    [
        pytest.param(
            {"edge_class_ids": array("B", [0, 0])},
            ROAD_AND_PORT_HEADER,
            "without a list of classes",
            id="class ids without a list of classes",
        ),
        pytest.param(
            {},
            ROAD_AND_PORT_HEADER | {"classes": [MOTORWAY]},
            "no array `edge_class_ids`",
            id="a list of classes without class ids",
        ),
    ],
)
def test_writing_class_ids_or_classes_alone_is_refused(
    tmp_path, class_id_arrays, header, message
):
    path = str(tmp_path / "arrays.scgraph")
    arrays = _two_road_nodes_and_a_port() | class_id_arrays

    with pytest.raises(ValueError, match=message):
        network_file.write(path, arrays, header)


# The header must describe the arrays of the file, and `network_file.write`
# must name what is wrong. Here the valid network above also has a class and a
# toll for each edge. Each case below replaces or adds a key of the valid
# header.
ROAD_AND_PORT_HEADER_WITH_A_TOLL = CRS_AND_NODE_ORDER | {
    "metrics": [LENGTH_IN_KM, TOLL],
    "node_modes": ROAD_AND_PORT_IN_A_FILE,
    "classes": [MOTORWAY],
}


@pytest.mark.parametrize(
    "invalid_header, message",
    [
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL
            | {"metrics": [TOLL, TOLL | {"name": "length"}]},
            "the first metric must be length",
            id="the toll before the length",
        ),
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL | {"crs": None},
            "crs must be 'EPSG:4326'",
            id="a header without its coordinate system",
        ),
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL
            | {"metrics": [{"name": "length"}, TOLL]},
            "length, with its units",
            id="a length without its units",
        ),
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL | {"metrics": [LENGTH_IN_KM]},
            "one array of weights per metric",
            id="tolls without their row of metric",
        ),
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL
            | {"metrics": [LENGTH_IN_KM, {"name": "toll"}]},
            "must give off_graph_weight_per_km",
            id="a toll without off_graph_weight_per_km",
        ),
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL | {"classes": ["motorway"]},
            "a row with a name and an edge mode",
            id="a class without its edge mode",
        ),
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL
            | {
                "node_modes": [
                    {"name": "road", "node_count": 2},
                    {"name": "port", "node_count": 2},
                ]
            },
            "must add up to the count of the nodes",
            id="four nodes in the node modes of three nodes",
        ),
        pytest.param(
            ROAD_AND_PORT_HEADER_WITH_A_TOLL
            | {
                "classes": [
                    {"name": f"class_{class_id}", "edge_mode": "road"}
                    for class_id in range(256)
                ]
            },
            "255 classes at most",
            id="a 256th class",
        ),
    ],
)
def test_writing_a_header_that_does_not_describe_the_arrays_is_refused(
    tmp_path, invalid_header, message
):
    path = str(tmp_path / "arrays.scgraph")
    arrays = _two_road_nodes_and_a_port() | {
        "edge_class_ids": array("B", [0, 0]),
        "metric_toll": array("d", [2.0, 2.0]),
    }

    with pytest.raises(ValueError, match=message):
        network_file.write(path, arrays, invalid_header)


EDGE_CLASSES = [
    {"name": "connector", "edge_mode": "sea"},
    {"name": "motorway", "edge_mode": "road"},
    {"name": "primary", "edge_mode": "road"},
    {"name": "lane", "edge_mode": "sea"},
    {"name": "strait", "edge_mode": "sea"},
]


def _write_road_port_and_sea(
    path, coordinate_typecode, with_external_node_ids=True, more_arrays=None
):
    """Write a file of five nodes, listed mode by mode: the road nodes 10 and
    11, the port 20, the sea nodes 30 and 31. A node has its id as latitude
    and minus its id as longitude, stored as they are in `coordinate_typecode`
    ("d" for float64, "i" for int32). The edges, by origin:

        10 -> 11 (1 km)    11 -> 10 (1.5 km)    11 -> 20 (2 km)
        20 -> 30 (3 km)    30 -> 31 (4 km)      31 -> 20 (5 km)
        31 -> 30 (6 km)

    The shape of an edge repeats the point (origin id, destination id): once
    from 10 and 31, twice from 11 and 20, never from 30.

    Each edge has a class, a row of EDGE_CLASSES. The four edges between two
    road nodes or two sea nodes have a class each. The three edges of the port
    are connectors.

    The file has a second metric, `toll`. The toll of an edge is ten times its
    km.
    """
    arrays = {
        "node_first_edge_ids": array("i", [0, 1, 3, 4, 5, 7]),
        "edge_destination_node_ids": array("i", [1, 0, 2, 3, 4, 2, 3]),
        "metric_length": array("d", [1.0, 1.5, 2.0, 3.0, 4.0, 5.0, 6.0]),
        "metric_toll": array("d", [10.0, 15.0, 20.0, 30.0, 40.0, 50.0, 60.0]),
        "node_points": array(
            coordinate_typecode,
            [10, -10, 11, -11, 20, -20, 30, -30, 31, -31],
        ),
        "external_node_ids": array("i", [10, 11, 20, 30, 31]),
        "edge_first_shape_point_ids": array("i", [0, 1, 3, 5, 7, 7, 8, 9]),
        "shape_points": array(
            coordinate_typecode,
            [10, 11]
            + [11, 10, 11, 10]
            + [11, 20, 11, 20]
            + [20, 30, 20, 30]
            + [31, 20]
            + [31, 30],
        ),
        "edge_class_ids": array("B", [1, 2, 0, 0, 3, 0, 4]),
    }
    if not with_external_node_ids:
        del arrays["external_node_ids"]
    arrays.update(more_arrays or {})
    names = [
        {"name": "road", "node_count": 2},
        {"name": "port", "node_count": 1},
        {"name": "sea", "node_count": 2},
    ]
    metadata = CRS_AND_NODE_ORDER | {
        "metrics": [LENGTH_IN_KM, TOLL],
        "node_modes": names,
        "classes": EDGE_CLASSES,
    }
    network_file.write(path, arrays, metadata)


def test_selecting_a_node_mode_that_the_geograph_does_not_have_is_refused(
    tmp_path,
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")

    with pytest.raises(ValueError, match=r"unknown node modes \['rail'\]"):
        GeoGraph.load_from_scgraph(path).select(node_modes=["rail"])


# `network_file.read` gives the class of each edge, with the rows of the
# classes.
def test_a_file_written_with_edge_classes_is_read_back_with_them(tmp_path):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")

    arrays, metadata = network_file.read(path)

    assert list(arrays["edge_class_ids"]) == [1, 2, 0, 0, 3, 0, 4]
    assert metadata["classes"] == EDGE_CLASSES


def _list_edges_by_external_ids(geograph):
    # (origin, destination, class, km, toll) of each edge, with the external ids
    # of the nodes
    ids = geograph.external_node_ids
    return [
        (
            ids[edge["origin_id"]],
            ids[edge["destination_id"]],
            edge["edge_class"],
            edge["length"],
            edge["metric_weights"]["toll"],
        )
        for edge in geograph.get_edges()
    ]


# The networks of the selections below have fewer than 10 nodes, the smallest
# component that a selection keeps by default. So each selection gives its
# `min_node_count_of_component`.
def test_a_part_of_some_node_modes_keeps_the_class_and_the_weights_of_each_edge(
    tmp_path,
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")

    part = GeoGraph.load_from_scgraph(path).select(
        node_modes=["road", "sea"], min_node_count_of_component=0
    )

    # The edges between two road nodes or two sea nodes, without the port
    assert _list_edges_by_external_ids(part) == [
        (10, 11, "motorway", 1.0, 10.0),
        (11, 10, "primary", 1.5, 15.0),
        (30, 31, "lane", 4.0, 40.0),
        (31, 30, "strait", 6.0, 60.0),
    ]


# `scgraph_file` gives the content and the credit of the file of a geograph
def test_a_part_of_a_geograph_loaded_from_a_file_names_that_file(tmp_path):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")

    part = GeoGraph.load_from_scgraph(path).select(
        min_node_count_of_component=0
    )

    # The part is not the file, and its header names the file that it comes from
    assert part.scgraph_file is None
    assert part.metadata["selection"]["parent_file_name"] == "modes.scgraph"


def test_a_part_of_some_classes_keeps_their_edges_with_their_weights(tmp_path):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")

    # The two road nodes are the only component of 2 nodes that the motorway
    # and the primary road leave
    part = GeoGraph.load_from_scgraph(path).select(
        classes=["motorway", "primary"], min_node_count_of_component=2
    )

    assert _list_edges_by_external_ids(part) == [
        (10, 11, "motorway", 1.0, 10.0),
        (11, 10, "primary", 1.5, 15.0),
    ]


CAR_AND_FOOT = [{"name": "car"}, {"name": "foot"}]


def test_a_saved_network_keeps_the_travel_profiles_of_each_edge_in_its_direction(
    tmp_path,
):
    # The street is open to car and foot (bits 0 and 1) from node 0 to node 1,
    # and to foot only (bit 1) back
    path = write_network_of_two_nodes(
        tmp_path / "street.scgraph", CAR_AND_FOOT, [0b11, 0b10]
    )
    saved_path = tmp_path / "saved.scgraph"
    GeoGraph.load_from_scgraph(path).save_as_scgraph(saved_path)

    saved = GeoGraph.load_from_scgraph(saved_path)

    assert [
        (edge["origin_id"], edge["destination_id"], edge["travel_profiles"])
        for edge in saved.get_edges()
    ] == [(0, 1, ["car", "foot"]), (1, 0, ["foot"])]


def test_a_part_of_one_travel_profile_keeps_the_edges_that_it_may_take(
    tmp_path,
):
    # Only foot (bit 2) may take the edge 0 -> 1, and only car and bike (bits 0
    # and 1) the edge 1 -> 0. In the part, foot is the row 0, so bit 0.
    path = write_network_of_two_nodes(
        tmp_path / "street.scgraph",
        [{"name": "car"}, {"name": "bike"}, {"name": "foot"}],
        [0b100, 0b011],
    )

    part = GeoGraph.load_from_scgraph(path).select(
        travel_profiles=["foot"], min_node_count_of_component=0
    )

    assert [
        (edge["origin_id"], edge["destination_id"], edge["travel_profiles"])
        for edge in part.get_edges()
    ] == [(0, 1, ["foot"])]


def test_a_part_keeps_the_strongly_connected_components_of_each_travel_profile(
    tmp_path,
):
    # Car may go from node 0 to node 1 only, so it has no component of two nodes.
    # Foot may take the street both ways.
    path = write_network_of_two_nodes(
        tmp_path / "street.scgraph", CAR_AND_FOOT, [0b11, 0b10]
    )

    part = GeoGraph.load_from_scgraph(path).select(
        min_node_count_of_component=2
    )

    assert [
        (edge["origin_id"], edge["destination_id"], edge["travel_profiles"])
        for edge in part.get_edges()
    ] == [(0, 1, ["foot"]), (1, 0, ["foot"])]


def _write_street_of_car_and_street_of_foot(path):
    """Write a network of two streets that do not touch, and return its path. Both have
    the class `primary`. Only a car may take the street between the nodes 0 and 1. Only a
    person on foot may take the street between the nodes 2 and 3."""
    return write_network_of_points_and_edges(
        path,
        CAR_AND_FOOT,
        [(0.0, 0.01 * i) for i in range(4)],
        # 0b01 is the bit of car, the first row of CAR_AND_FOOT, and 0b10 the bit of foot
        [(0, 1, 0b01), (1, 0, 0b01), (2, 3, 0b10), (3, 2, 0b10)],
        header={"classes": [{"name": "primary", "edge_mode": "road"}]},
    )


def test_a_part_keeps_each_street_that_one_travel_profile_only_may_take(
    tmp_path,
):
    path = _write_street_of_car_and_street_of_foot(tmp_path / "a.scgraph")

    part = GeoGraph.load_from_scgraph(path).select(
        min_node_count_of_component=2
    )

    assert list(part.external_node_ids) == [0, 1, 2, 3]


def test_a_part_keeps_the_edges_that_have_the_class_and_the_travel_profile(
    tmp_path,
):
    path = _write_street_of_car_and_street_of_foot(tmp_path / "a.scgraph")

    part = GeoGraph.load_from_scgraph(path).select(
        classes=["primary"],
        travel_profiles=["car"],
        min_node_count_of_component=2,
    )

    assert list(part.external_node_ids) == [0, 1]


def _list_random_boxes(count):
    """Return bounding boxes `(south, west, north, east)` at random places, 0.1 to
    316 degrees wide. Some boxes cross longitude 180: their west is larger than their
    east."""
    random_numbers = random.Random(0)
    boxes = []
    for _ in range(count):
        south, west = random_numbers.uniform(-90, 90), random_numbers.uniform(
            -180, 180
        )
        side = 10 ** random_numbers.uniform(-1, 2.5)
        north, east = min(90.0, south + side / 2), west + min(359, side)
        boxes.append((south, west, north, east - 360 * (east > 180)))
    return boxes


# The id of the only sea node of `_build_random_points`. The nodes 0 to 2998 are road nodes
SEA_NODE_ID = 2999
BOXES = [
    (-90, -180, 90, 180),
    (-20, 177, -16, -178),  # Fiji, across longitude 180
    (45, 5, 45, 5),  # holds no node
    (0, -math.inf, math.inf, math.inf),  # the northern half
    *_list_random_boxes(30),
]


def _list_ids_of_road_nodes_inside(points, bbox):
    """Return the ids of the road nodes of `_build_random_points` that are inside a bbox.
    This is the expected result: it compares every node with the box, without scgraph.
    """
    south, west, north, east = bbox
    return [
        node_id
        for node_id, (latitude, longitude) in enumerate(points)
        if node_id != SEA_NODE_ID
        and south <= latitude <= north
        and (
            west <= longitude <= east
            or (west > east and (longitude >= west or longitude <= east))
        )
    ]


def _build_random_points():
    """Build a geograph of 2,999 road nodes and one sea node, at random places of the
    world and without edges. The nodes are not sorted along the Hilbert curve.
    """
    random_numbers = random.Random(1)
    points = [
        (random_numbers.uniform(-90, 90), random_numbers.uniform(-180, 180))
        for _ in range(3000)
    ]
    return GeoGraph(
        graph=[{} for _ in points],
        nodes=points,
        node_mode_ids=[0] * SEA_NODE_ID + [1],
        node_mode_table=[{"name": "road"}, {"name": "sea"}],
    )


def _load_random_points(tmp_path):
    path = tmp_path / "points.scgraph"
    _build_random_points().save_as_scgraph(path, coordinate_dtype="int32")
    return GeoGraph.load_from_scgraph(path)


def _add_node_to_random_points(tmp_path):
    network = _load_random_points(tmp_path)
    network.add_coord_node((10.0, 10.0), auto_edge=False, node_mode="road")
    return network


# Two boxes are enough here: Fiji, across longitude 180, and Europe. `select` finds the nodes
# with the same function as `get_nodes`, and the next test checks this function on every box.
@pytest.mark.parametrize("bbox", [BOXES[1], (36, -10, 60, 30)])
def test_a_part_of_a_bbox_holds_the_same_nodes_as_a_test_of_every_node(bbox):
    network = _build_random_points()

    part = network.select(
        bbox=bbox,
        node_modes_cut_by_bbox=["road"],
        min_node_count_of_component=0,
    )

    points = list(network.nodes)
    ids = _list_ids_of_road_nodes_inside(points, bbox)
    # The bbox does not cut the node mode `sea`
    assert set(part.nodes) == {
        points[node_id] for node_id in [*ids, SEA_NODE_ID]
    }


# The nodes of a network file are sorted along the Hilbert curve, so `get_nodes` can read only
# the nodes near the box. A network built from lists, or with a node added, is not sorted.
# `get_nodes` then compares every node with the box. The result must be right in each case.
@pytest.mark.parametrize(
    "build_network",
    [
        lambda tmp_path: _build_random_points(),
        _load_random_points,
        _add_node_to_random_points,
    ],
    ids=["from_lists", "from_a_file", "with_a_node_added"],
)
def test_get_nodes_gives_the_nodes_of_a_bbox_in_the_order_of_their_ids(
    build_network, tmp_path
):
    network = build_network(tmp_path)
    points = list(network.nodes)
    # The last box has the nodes 0 and 1 in two opposite corners, so they are on its sides
    boxes = [*BOXES, (*map(min, *points[:2]), *map(max, *points[:2]))]

    ids_by_box = [
        [node["node_id"] for node in network.get_nodes("road", bbox)]
        for bbox in boxes
    ]

    assert ids_by_box == [
        _list_ids_of_road_nodes_inside(points, bbox) for bbox in boxes
    ]


@pytest.mark.parametrize(
    "list_nodes",
    [
        lambda network, bbox: network.get_nodes(bbox=bbox),
        lambda network, bbox: network.select(
            bbox=bbox, min_node_count_of_component=0
        ).nodes,
    ],
    ids=["get_nodes", "select"],
)
def test_a_bbox_takes_the_precision_of_the_points_of_a_file(
    list_nodes, tmp_path
):
    network = _load_random_points(tmp_path)
    # A file stores a latitude with a precision of 1e-7 degree. This latitude is 4e-8 degree
    # north of node 0, less than half of it. So both have the same latitude in the file
    latitude = network.nodes[0][0] + 4e-8

    nodes = list_nodes(network, (latitude, -math.inf, latitude, math.inf))

    assert len(nodes) == 1


def test_a_part_without_roads_has_no_travel_profile(tmp_path):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")
    arrays, metadata = network_file.read(path)
    # Only car (bit 0) may take the edges, also at sea
    arrays["edge_travel_profile_access"] = array("B", [0b01] * 7)
    metadata["travel_profiles"] = CAR_AND_FOOT
    network_file.write(path, arrays, metadata)

    sea = GeoGraph.load_from_scgraph(path).select(
        node_modes=["sea", "port"], min_node_count_of_component=0
    )

    assert sea.travel_profiles == []


def _shape_from_11_to_10(geograph):
    ids = list(geograph.external_node_ids)
    return geograph.intermediate_nodes[ids.index(11)][ids.index(10)]


# Here the primary road from 11 to 10 has the shape of the motorway from 10 to
# 11, read backwards. So the file stores this shape once, with the motorway. A
# part of the primary roads drops the motorway. The primary road must keep its
# shape.
def test_a_part_of_some_classes_keeps_the_shape_of_an_edge_whose_reverse_edge_it_drops(
    tmp_path,
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(
        path,
        "d",
        more_arrays={
            "edge_first_shape_point_ids": array("i", [0, 2, 4, 6, 8, 8, 9, 10]),
            "shape_points": array(
                "d",
                [10, 11, 11, 10]
                + [11, 10, 10, 11]
                + [11, 20, 11, 20]
                + [20, 30, 20, 30]
                + [31, 20]
                + [31, 30],
            ),
        },
    )
    network = GeoGraph.load_from_scgraph(path)

    part = network.select(classes=["primary"], min_node_count_of_component=0)

    assert _shape_from_11_to_10(part) == _shape_from_11_to_10(network)


# A two-way road of 10 nodes and a two-way road of 9 nodes, which no edge joins.
# Two neighbours on a road are 1 km apart.
def test_a_part_keeps_a_component_of_10_nodes_and_drops_one_of_9_by_default():
    nodes = [(0, 0.01 * i) for i in range(10)] + [
        (1, 0.01 * i) for i in range(9)
    ]
    graph = [{} for _ in nodes]
    for first, count in ((0, 10), (10, 9)):
        for u in range(first, first + count - 1):
            graph[u][u + 1] = graph[u + 1][u] = 1.0
    network = GeoGraph(graph=graph, nodes=nodes)

    part = network.select()

    assert sorted(part.nodes) == sorted(nodes[:10])


# Two two-way roads of 10 nodes, and a one-way edge from the last node of the
# first road to the first node of the second. Each road is a strongly connected
# component of 10 nodes and 18 edges. The one-way edge joins the two
# components, so the part drops it.
def test_a_part_drops_the_edge_between_two_kept_components():
    nodes = [[latitude, 0.01 * i] for latitude in (0, 1) for i in range(10)]
    graph = [{} for _ in nodes]
    for first in (0, 10):
        for u in range(first, first + 9):
            graph[u][u + 1] = graph[u + 1][u] = 1.0
    graph[9][10] = 1.0
    network = GeoGraph(graph=graph, nodes=nodes)

    part = network.select()

    assert sum(len(edges) for edges in part.graph) == 36


def test_a_selection_does_not_change_the_geograph_that_it_is_called_on(
    tmp_path,
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")
    network = GeoGraph.load_from_scgraph(path)

    network.select(node_modes=["road"], min_node_count_of_component=0)

    assert (network.node_modes, len(network.nodes)) == (
        ["road", "port", "sea"],
        5,
    )


def test_a_geograph_loaded_from_a_file_is_saved_with_the_arrays_of_the_file(
    tmp_path,
):
    path, saved_path = (
        str(tmp_path / name) for name in ("a.scgraph", "b.scgraph")
    )
    _write_road_port_and_sea(path, "d")

    GeoGraph.load_from_scgraph(path).save_as_scgraph(saved_path)

    # The header of the file says that its nodes are in the order of a network
    # file. So the save keeps this order: it writes the arrays of the file, with
    # the class and the toll of each edge.
    arrays, _ = network_file.read(path)
    saved_arrays, saved_metadata = network_file.read(saved_path)
    assert {name: list(values) for name, values in saved_arrays.items()} == {
        name: list(values) for name, values in arrays.items()
    }
    assert saved_metadata["classes"] == EDGE_CLASSES
    assert saved_metadata["metrics"] == [LENGTH_IN_KM, TOLL]


def test_a_part_of_one_node_mode_has_its_nodes_and_the_edges_between_them(
    tmp_path,
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")

    roads = GeoGraph.load_from_scgraph(path).select(
        node_modes=["road"], min_node_count_of_component=0
    )

    assert list(roads.external_node_ids) == [10, 11]
    assert roads.nodes == [(10, -10), (11, -11)]
    assert list(roads.node_mode_ids) == [0, 0]
    # The edge from 11 to the port is left out
    assert roads.graph_object.graph == [{1: 1.0}, {0: 1.5}]
    assert [dict(shapes) for shapes in roads.intermediate_nodes] == [
        {1: [(10, 11)]},
        {0: [(11, 10), (11, 10)]},
    ]


# The elevation gain and loss of each edge of the road, port and sea file, in
# decimetres, in the order of its edges. A reverse edge has the values swapped.
# Then the elevation of each node, in metres. A file may hold no steepest grades.
ELEVATIONS_DM = {
    "edge_elevation_gains_dm": array("H", [12, 30, 0, 0, 7, 25, 0]),
    "edge_elevation_losses_dm": array("H", [30, 12, 25, 0, 0, 0, 7]),
    "node_elevations_m": array("h", [10, 11, 0, 0, 0]),
}


def _elevations_by_external_ids(geograph):
    # {(origin, destination): (gain, loss)}, with the external ids of the nodes
    ids = geograph.external_node_ids
    return {
        (ids[edge["origin_id"]], ids[edge["destination_id"]]): (
            edge["elevation_gain"],
            edge["elevation_loss"],
        )
        for edge in geograph.get_edges()
    }


def test_a_file_saved_with_its_elevations_gives_the_same_elevations(
    tmp_path,
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d", more_arrays=ELEVATIONS_DM)
    GeoGraph.load_from_scgraph(path).save_as_scgraph(tmp_path / "saved.scgraph")

    saved = GeoGraph.load_from_scgraph(str(tmp_path / "saved.scgraph"))

    # The edge 10 -> 11 climbs 1.2 m and descends 3 m, as its 12 and 30 dm
    assert _elevations_by_external_ids(saved) == {
        (10, 11): (1.2, 3.0), (11, 10): (3.0, 1.2), (11, 20): (0.0, 2.5),
        (20, 30): (0.0, 0.0), (30, 31): (0.7, 0.0), (31, 20): (2.5, 0.0),
        (31, 30): (0.0, 0.7),
    }  # fmt: skip


def test_a_part_of_one_node_mode_keeps_the_elevations_of_its_edges(
    tmp_path,
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d", more_arrays=ELEVATIONS_DM)
    every_edge = _elevations_by_external_ids(GeoGraph.load_from_scgraph(path))

    roads = GeoGraph.load_from_scgraph(path).select(
        node_modes=["road"], min_node_count_of_component=0
    )

    assert _elevations_by_external_ids(roads) == {
        edge: every_edge[edge] for edge in [(10, 11), (11, 10)]
    }
    elevations = roads.get_node_elevations()
    assert dict(zip(roads.external_node_ids, elevations)) == {10: 10, 11: 11}


def test_an_edit_drops_the_elevations_of_the_file(tmp_path):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d", more_arrays=ELEVATIONS_DM)
    geograph = GeoGraph.load_from_scgraph(path)
    # New edge ids: the elevations no longer fit. The edit also removes `toll`.
    with (
        pytest.warns(UserWarning, match="elevations"),
        pytest.warns(UserWarning, match="toll"),
    ):
        geograph.add_edge(0, 4, 50.0)

    assert not geograph.has_elevations


def test_a_part_of_two_node_modes_has_their_nodes_in_the_order_of_the_file(
    tmp_path,
):
    # The sea is asked for first, and the file lists the road first
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d")

    geograph = GeoGraph.load_from_scgraph(path).select(
        node_modes=["sea", "road"], min_node_count_of_component=0
    )

    assert list(geograph.external_node_ids) == [10, 11, 30, 31]
    assert geograph.nodes == [(10, -10), (11, -11), (30, -30), (31, -31)]
    # The node modes of the part, in the order of the file
    assert geograph.node_modes == ["road", "sea"]
    assert list(geograph.node_mode_ids) == [0, 0, 1, 1]
    # Without the port, the sea nodes move from the positions 3 and 4 to the
    # positions 2 and 3. The edges 11 -> 20 and 31 -> 20 are left out.
    assert geograph.graph_object.graph == [
        {1: 1.0},
        {0: 1.5},
        {3: 4.0},
        {2: 6.0},
    ]
    assert [dict(shapes) for shapes in geograph.intermediate_nodes] == [
        {1: [(10, 11)]},
        {0: [(11, 10), (11, 10)]},
        {},
        {2: [(31, 30)]},
    ]
    classes = [edge["edge_class"] for edge in geograph.get_edges()]
    assert classes == ["motorway", "primary", "lane", "strait"]


# The typecode "i" stores a coordinate as an int32, in 1e-7 degree. The
# typecode "d" stores it as a float64, in degrees.
@pytest.mark.parametrize(
    "coordinate_typecode, coordinate_dtype", [("i", "int32"), ("d", "float64")]
)
def test_a_part_keeps_the_dtype_of_the_coordinates(
    tmp_path, coordinate_typecode, coordinate_dtype
):
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, coordinate_typecode)

    roads = GeoGraph.load_from_scgraph(path).select(
        node_modes=["road"], min_node_count_of_component=0
    )

    assert roads.coordinate_dtype == coordinate_dtype


# An int32 coordinate is in units of 1e-7 degree. The decoding divides by 1e7:
# the product -1222909963 * 1e-7 gives -122.29099629999999, another float.
def test_a_stored_coordinate_is_decoded_to_its_degrees_and_encoded_back():
    degrees = coordinates.decode_coordinate(-1222909963)

    assert degrees == -122.2909963
    assert list(coordinates.encode_coordinates([[degrees]], "int32")[0]) == [
        -1222909963
    ]


def test_a_part_of_a_geograph_without_external_node_ids_gives_the_node_ids_of_the_geograph(
    tmp_path,
):
    # The id of a node is then its position in the whole file
    path = str(tmp_path / "modes.scgraph")
    _write_road_port_and_sea(path, "d", with_external_node_ids=False)

    geograph = GeoGraph.load_from_scgraph(path).select(
        node_modes=["sea", "road"], min_node_count_of_component=0
    )

    assert list(geograph.external_node_ids) == [0, 1, 3, 4]


def test_load_from_scgraph_reads_an_empty_network(tmp_path):
    path = str(tmp_path / "empty.scgraph")
    GeoGraph(graph=[], nodes=[]).save_as_scgraph(path)
    assert GeoGraph.load_from_scgraph(path).nodes == []


def test_a_file_holds_the_sha256_of_its_bytes_from_byte_40(tmp_path):
    # The digest is in the bytes 8 to 39. `save_as_scgraph` returns it.
    path = tmp_path / "small.scgraph"

    digest = _small().save_as_scgraph(str(path))

    data = path.read_bytes()
    assert digest == data[8:40].hex() == hashlib.sha256(data[40:]).hexdigest()
    assert GeoGraph.get_scgraph_info(str(path))["content_sha256"] == digest


def test_check_scgraph_file_returns_the_digest_of_a_file_that_is_whole(
    tmp_path,
):
    path = tmp_path / "small.scgraph"
    digest = _small().save_as_scgraph(str(path))

    assert GeoGraph.check_scgraph_file(path) == digest


def test_check_scgraph_file_refuses_a_file_that_was_cut(tmp_path):
    path = tmp_path / "small.scgraph"
    _small().save_as_scgraph(str(path))
    path.write_bytes(path.read_bytes()[:-8])

    with pytest.raises(ValueError, match="content_sha256"):
        GeoGraph.check_scgraph_file(path)


def test_the_order_of_the_keys_of_the_metadata_does_not_change_the_file(
    tmp_path,
):
    keys_reversed = [dict(reversed(source.items())) for source in SOURCES]

    digest = _small().save_as_scgraph(
        str(tmp_path / "small.scgraph"), metadata={"sources": SOURCES}
    )
    digest_with_keys_reversed = _small().save_as_scgraph(
        str(tmp_path / "again.scgraph"), metadata={"sources": keys_reversed}
    )

    assert digest_with_keys_reversed == digest


def test_a_save_that_fails_leaves_the_previous_file_and_no_other_file(
    tmp_path,
):
    path = tmp_path / "small.scgraph"
    _small().save_as_scgraph(str(path))
    previous_bytes = path.read_bytes()
    # The weights are every second value of an array. Python cannot write
    # such a view as bytes: the save fails after it wrote the first arrays.
    every_second_value = memoryview(array("d", [1.0, 0.0, 1.0, 0.0]))[::2]
    arrays = {
        "node_first_edge_ids": array("i", [0, 1, 2]),
        "edge_destination_node_ids": array("i", [1, 0]),
        "metric_length": every_second_value,
        "node_points": array("d", [0.0, 0.0, 0.0, 1.0]),
    }

    with pytest.raises(TypeError):
        network_file.write(
            str(path), arrays, CRS_AND_NODE_ORDER | {"metrics": [LENGTH_IN_KM]}
        )

    assert path.read_bytes() == previous_bytes
    assert [file.name for file in tmp_path.iterdir()] == ["small.scgraph"]


def test_load_from_scgraph_keeps_the_original_graph_after_reduction(tmp_path):
    # A chain 0-1-2-3-4: reduction removes 1, 2 and 3 from the searches only
    chain = [
        {1: 1.0},
        {0: 1.0, 2: 2.0},
        {1: 2.0, 3: 1.5},
        {2: 1.5, 4: 1.0},
        {3: 1.0},
    ]
    path = str(tmp_path / "chain.scgraph")
    GeoGraph(
        graph=[dict(row) for row in chain],
        nodes=[[0.0, 0.01 * i] for i in range(5)],
    ).save_as_scgraph(path)
    loaded = GeoGraph.load_from_scgraph(path)
    assert loaded.graph == chain


# The nodes of a loaded network are read from the arrays of the file. They
# must still behave as the list of points that a geograph has.
def test_nodes_read_from_a_file_are_read_as_a_list_with_an_added_node(
    small_file,
):
    loaded = GeoGraph.load_from_scgraph(small_file)

    loaded.add_coord_node({"latitude": 3.0, "longitude": 3.0}, auto_edge=False)

    assert loaded.nodes == [*SMALL_NODES, (3.0, 3.0)]
    assert loaded.nodes[-1] == (3.0, 3.0)
    assert loaded.nodes[-2] == (1.0, 1.0)
    assert loaded.nodes[1:3] == [(0.0, 0.01), (0.01, 0.0)]
    # A route reads the coordinates of its path with `take`. The position -1
    # is the last node, as in a list.
    assert loaded.nodes.take([-1, 0, 4]) == [
        (3.0, 3.0),
        (0.0, 0.0),
        (3.0, 3.0),
    ]


def test_a_node_added_to_a_geograph_on_the_nodes_of_another_stays_in_it(
    small_file,
):
    loaded = GeoGraph.load_from_scgraph(small_file)
    other = GeoGraph(graph=[{}, {}, {}, {}], nodes=loaded.nodes)

    other.add_coord_node({"latitude": 3.0, "longitude": 3.0}, auto_edge=False)

    assert loaded.nodes == SMALL_NODES


def test_remove_node_removes_an_added_node_then_a_node_of_the_file(small_file):
    loaded = GeoGraph.load_from_scgraph(small_file)
    loaded.add_coord_node({"latitude": 3.0, "longitude": 3.0}, auto_edge=False)

    loaded.remove_node()
    loaded.remove_node()

    assert loaded.nodes == SMALL_NODES[:3]


def test_snapping_finds_a_node_added_to_a_loaded_network(small_file):
    loaded = GeoGraph.load_from_scgraph(small_file)

    loaded.add_coord_node({"latitude": 9.0, "longitude": 9.0}, auto_edge=False)

    # The added node is the fifth node: its position is 4
    assert loaded.snap_index.closest_idx([8.9, 8.9]) == 4


@pytest.mark.filterwarnings("ignore:The graphjson format")
def test_a_loaded_network_with_an_added_node_is_saved_as_graphjson(
    small_file, tmp_path
):
    graphjson = str(tmp_path / "small.graphjson")
    loaded = GeoGraph.load_from_scgraph(small_file)
    loaded.add_coord_node({"latitude": 9.0, "longitude": 9.0}, auto_edge=False)

    loaded.save_as_graphjson(graphjson)

    assert GeoGraph.load_from_graphjson(graphjson).nodes == [
        *SMALL_NODES,
        (9.0, 9.0),
    ]


# The C++ graph reads its file in place. Windows does not replace a file that
# a process reads in place; the other systems do.
WINDOWS_WITH_CPP = os.name == "nt" and has_cpp()


@pytest.mark.skipif(
    WINDOWS_WITH_CPP, reason="Windows does not replace a file read in place"
)
def test_a_graph_stays_whole_when_another_network_is_saved_over_its_file(
    tmp_path,
):
    path = str(tmp_path / "small.scgraph")
    _small().save_as_scgraph(path)
    opened = GeoGraph.load_from_scgraph(path)
    other = GeoGraph(graph=[{1: 7.0}, {0: 7.0}], nodes=[[0, 0], [0, 0.01]])

    other.save_as_scgraph(path)

    assert opened.graph_object.dijkstra(0, 1)["weight"] == 5
    assert opened.graph_object.graph == SMALL_GRAPH
    assert GeoGraph.load_from_scgraph(path).graph_object.graph == other.graph


@pytest.mark.skipif(
    not WINDOWS_WITH_CPP,
    reason="the other systems replace a file read in place",
)
def test_a_save_over_a_file_read_in_place_is_refused_on_windows(tmp_path):
    path = str(tmp_path / "small.scgraph")
    _small().save_as_scgraph(path)
    opened = GeoGraph.load_from_scgraph(path)
    other = GeoGraph(graph=[{1: 7.0}, {0: 7.0}], nodes=[[0, 0], [0, 0.01]])

    with pytest.raises(PermissionError, match="open in a graph"):
        other.save_as_scgraph(path)

    assert opened.graph_object.graph == SMALL_GRAPH


# The tests below damage the bytes of a file of the small network. A file
# starts with 8 bytes that name the format and 32 bytes of digest. Then come
# the length of the header in 8 bytes, the header in JSON, zeros up to a
# multiple of 64 bytes, and the arrays. The header gives the position of each
# array, counted from the end of these zeros. Reading does not check the
# digest.
@pytest.fixture
def file_to_damage(tmp_path):
    path = tmp_path / "small.scgraph"
    _small().save_as_scgraph(str(path))
    return path


def _read_header(data):
    header_length = int.from_bytes(data[40:48], "little")
    return json.loads(data[48 : 48 + header_length])


def _find_start_of_arrays(data):
    header_length = int.from_bytes(data[40:48], "little")
    return -(-(48 + header_length) // 64) * 64


def _replace_header(data, header):
    """The bytes of the file with `header` in place of its header, and the
    arrays as they were."""
    text = json.dumps(header).encode()
    zeros = bytes(-(48 + len(text)) % 64)
    arrays = data[_find_start_of_arrays(data) :]
    return data[:40] + len(text).to_bytes(8, "little") + text + zeros + arrays


def _replace_int32(data, array_name, index, value):
    """The bytes of the file with `value` as the int32 at `index` of the
    array `array_name`."""
    array_offset = _read_header(data)["arrays"][array_name]["offset"]
    position = _find_start_of_arrays(data) + array_offset + 4 * index
    return (
        data[:position]
        + value.to_bytes(4, "little", signed=True)
        + data[position + 4 :]
    )


# Each function below takes the bytes of a file and returns them damaged.
def _replace_with_a_file_of_another_format(data):
    return b'{"type": "GeoGraph"}'


def _set_a_later_format_version(data):
    header = _read_header(data)
    header["format_version"] = 2
    return _replace_header(data, header)


def _cut_before_the_end(data):
    return data[:-8]


def _give_an_array_a_wrong_dtype(data):
    header = _read_header(data)
    header["arrays"]["edge_destination_node_ids"]["dtype"] = "float64"
    return _replace_header(data, header)


def _declare_float32_lengths(data):
    header = _read_header(data)
    header["arrays"]["metric_length"]["dtype"] = "float32"
    return _replace_header(data, header)


def _say_the_header_as_long_as_the_file(data):
    return data[:40] + len(data).to_bytes(8, "little") + data[48:]


def _place_an_array_before_the_arrays(data):
    header = _read_header(data)
    header["arrays"]["node_first_edge_ids"]["offset"] = -_find_start_of_arrays(
        data
    )
    return _replace_header(data, header)


def _remove_the_list_of_arrays(data):
    header = _read_header(data)
    del header["arrays"]
    return _replace_header(data, header)


def _put_the_header_in_a_json_list(data):
    return _replace_header(data, [_read_header(data)])


def _point_an_edge_to_a_node_that_does_not_exist(data):
    return _replace_int32(data, "edge_destination_node_ids", 0, 99)


def _set_a_first_edge_id_past_the_edges(data):
    return _replace_int32(data, "node_first_edge_ids", 1, 2**30)


# A damage sets the int32 at `index` of an array, or the `node_count` of the one
# node mode of the header, when the file has 4 nodes.
def _set_int32(array_name, index, value):
    def damage(data):
        return _replace_int32(data, array_name, index, value)

    damage.__name__ = f"set_{array_name}_{index}_to_{value}"
    return damage


def _set_node_count_of_the_node_modes(node_count):
    def damage(data):
        header = _read_header(data)
        header["metadata"]["node_modes"] = [
            {"name": "road", "node_count": node_count}
        ]
        return _replace_header(data, header)

    damage.__name__ = f"set_node_count_to_{node_count}"
    return damage


# A damaged file must be refused with a message that names the damage. It
# must not be read as a wrong network. The last two damages are in the arrays
# of the edges: the C++ graph, which reads the file in place, finds them with
# its own message.
@pytest.mark.parametrize(
    "damage, message",
    [
        (_replace_with_a_file_of_another_format, "not a scgraph network file"),
        (_set_a_later_format_version, "format version 2"),
        (_cut_before_the_end, "invalid array"),
        (_give_an_array_a_wrong_dtype, "invalid array"),
        (
            _declare_float32_lengths,
            "the metric 'length' has float32 weights; this version of scgraph"
            " reads float64 weights only",
        ),
        (_say_the_header_as_long_as_the_file, "invalid header length"),
        (_place_an_array_before_the_arrays, "invalid array"),
        (_remove_the_list_of_arrays, "invalid header"),
        (_put_the_header_in_a_json_list, "invalid header"),
        (
            _point_an_edge_to_a_node_that_does_not_exist,
            "edge to a missing node|is not in the graph",
        ),
        (
            _set_a_first_edge_id_past_the_edges,
            "invalid node_first_edge_ids|non-decreasing",
        ),
        # The small network has 4 nodes, 3 edges and 1 shape point.
        (
            _set_int32("node_first_edge_ids", 0, 1),
            "invalid node_first_edge_ids",
        ),
        (
            _set_int32("node_first_edge_ids", 4, 4),
            "invalid node_first_edge_ids",
        ),
        (
            _set_int32("edge_first_shape_point_ids", 3, 2),
            "invalid edge_first_shape_point_ids",
        ),
        (_set_node_count_of_the_node_modes(3), "node_count of the node modes"),
        (_set_node_count_of_the_node_modes(5), "node_count of the node modes"),
    ],
)
def test_a_damaged_file_is_refused(file_to_damage, damage, message):
    file_to_damage.write_bytes(damage(file_to_damage.read_bytes()))

    with pytest.raises(ValueError, match=message):
        GeoGraph.load_from_scgraph(str(file_to_damage))


# A later version of scgraph may add an array to the file. Here the header
# names the bytes of `edge_destination_node_ids` a second time, as `later_array`.
def test_a_file_with_an_array_that_scgraph_does_not_know_is_read_without_it(
    file_to_damage,
):
    known_arrays, _ = network_file.read(str(file_to_damage))
    data = file_to_damage.read_bytes()
    header = _read_header(data)
    header["arrays"]["later_array"] = header["arrays"][
        "edge_destination_node_ids"
    ]
    file_to_damage.write_bytes(_replace_header(data, header))

    arrays, _ = network_file.read(str(file_to_damage))

    assert arrays == known_arrays


# The C++ build reads the shapes in place and does not check them all at
# load. A value of `edge_first_shape_point_ids` past the shape points is refused at
# load, or when the shape is read.
def test_a_route_refuses_edge_first_shape_point_ids_that_go_past_the_shape_points(
    file_to_damage,
):
    data = file_to_damage.read_bytes()
    file_to_damage.write_bytes(
        _replace_int32(data, "edge_first_shape_point_ids", 1, 2**30)
    )

    with pytest.raises(ValueError, match="invalid edge_first_shape_point_ids"):
        _route_0_to_1(GeoGraph.load_from_scgraph(str(file_to_damage)))


def test_reading_a_shape_refuses_edge_first_shape_point_ids_that_go_past_the_shape_points(
    file_to_damage,
):
    data = file_to_damage.read_bytes()
    file_to_damage.write_bytes(
        _replace_int32(data, "edge_first_shape_point_ids", 1, 2**30)
    )

    with pytest.raises(ValueError, match="invalid edge_first_shape_point_ids"):
        dict(
            GeoGraph.load_from_scgraph(str(file_to_damage)).intermediate_nodes[
                0
            ]
        )


# Another tool may write a file that flags an edge with shape points of its
# own. A route over that edge must refuse the file, and not read the points of
# the reverse edge in their place.
def test_a_route_refuses_a_flagged_edge_with_shape_points_of_its_own(tmp_path):
    path = str(tmp_path / "arrays.scgraph")
    # The edges 0 -> 1 and 1 -> 0 have one shape point each, and the edge
    # 1 -> 0 is flagged as an edge with a reversed shape.
    arrays = _two_road_nodes_and_a_port() | {
        "edge_first_shape_point_ids": array("i", [0, 1, 2]),
        "edge_has_reversed_shape": array("B", [0, 1]),
        "shape_points": array("d", [0.1, 0.5, -0.1, 0.5]),
    }
    network_file.write(path, arrays, ROAD_AND_PORT_HEADER)
    road = GeoGraph.load_from_scgraph(path)

    with pytest.raises(ValueError, match="invalid edge_has_reversed_shape"):
        road.get_route(
            origin={"latitude": 0, "longitude": 1},
            destination={"latitude": 0, "longitude": 0},
        )


def test_hilbert_order_follows_the_curve():
    # One point per quadrant of the globe: north-east, south-west, north-west, south-east;
    # the curve visits them south-west, north-west, north-east, south-east
    nodes = [[45, 90], [-45, -90], [45, -90], [-45, 90]]
    assert get_hilbert_order(nodes) == [1, 2, 0, 3]


def test_a_network_file_is_saved_and_loaded_with_a_path_object(tmp_path):
    saved = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[0, 0], [0, 0.01]])

    saved.save_as_scgraph(tmp_path / "two_nodes.scgraph")
    loaded = GeoGraph.load_from_scgraph(tmp_path / "two_nodes.scgraph")

    assert loaded.nodes == saved.nodes
    assert loaded.scgraph_file == str(tmp_path / "two_nodes.scgraph")


def test_a_graphjson_file_is_saved_and_loaded_with_a_path_object(tmp_path):
    saved = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[0, 0], [0, 0.01]])

    saved.save_as_graphjson(tmp_path / "two_nodes.graphjson")
    loaded = GeoGraph.load_from_graphjson(tmp_path / "two_nodes.graphjson")

    assert loaded.nodes == saved.nodes


def _two_nodes():
    return GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[0.5, 0.2], [0.5, 0.8]])


def _with_classes(tmp_path):
    return GeoGraph(
        graph=[{1: 1.0}, {0: 1.0}],
        nodes=[[0.5, 0.2], [0.5, 0.8]],
        class_table=[{"name": "primary", "edge_mode": "road"}],
        edge_classes=[{1: "primary"}, {0: "primary"}],
    )


def _with_a_metric(tmp_path):
    geograph = _two_nodes()
    geograph.create_metric(
        "hours", weight_per_km=2.0, off_graph_weight_per_km=1.0, units="h"
    )
    return geograph


def _with_elevations(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", [[0] * 11] * 11)
    geograph = _two_nodes()
    geograph.add_elevations(cache_dir=tmp_path)
    return geograph


def _with_sources(tmp_path):
    geograph = _two_nodes()
    geograph.metadata = {"sources": [{"name": "extract.osm.pbf"}]}
    return geograph


@pytest.mark.parametrize(
    "make_geograph, lost",
    [
        (_with_classes, "classes"),
        (_with_a_metric, "metrics other than length"),
        (_with_elevations, "elevations"),
        (_with_sources, "sources"),
    ],
)
def test_save_as_graphjson_warns_of_what_the_format_of_release_3_6_0_cannot_keep(
    tmp_path, make_geograph, lost
):
    geograph = make_geograph(tmp_path)

    with pytest.warns(UserWarning, match=lost):
        geograph.save_as_graphjson(tmp_path / "network.graphjson")
