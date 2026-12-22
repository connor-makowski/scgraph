import pickle
import pytest
from copy import deepcopy
from scgraph import GeoGraph
from scgraph.utils import has_cpp, haversine
from helpers import assert_result, write_network_of_two_nodes

_NODES = [[0, 0], [0, 1], [1, 0], [1, 1]]
_GRAPH = [
    {1: 100, 2: 200},
    {0: 100, 3: 100},
    {0: 200, 3: 100},
    {1: 100, 2: 100},
]
_ORIGIN = {"latitude": 0, "longitude": 0}
_DEST = {"latitude": 1, "longitude": 1}


def _fresh():
    return GeoGraph(nodes=deepcopy(_NODES), graph=deepcopy(_GRAPH))


def test_add_edge():
    g = _fresh()
    g.add_edge(origin_id=0, destination_id=3, length=50, symmetric=True)
    assert_result(
        g.get_route(origin=_ORIGIN, destination=_DEST),
        {"coordinate_path": [[0, 0], [0, 0], [1, 1], [1, 1]], "length": 50},
    )


def test_remove_edge():
    g = _fresh()
    g.remove_edge(origin_id=0, destination_id=1, symmetric=True)
    assert_result(
        g.get_route(origin=_ORIGIN, destination=_DEST),
        {
            "coordinate_path": [[0, 0], [0, 0], [1, 0], [1, 1], [1, 1]],
            "length": 300,
        },
    )


def test_add_coord_edge():
    g = _fresh()
    g.add_coord_edge(
        origin_coord_dict={"latitude": 0.1, "longitude": 0.1},
        destination_coord_dict={"latitude": 0.9, "longitude": 0.9},
        length=50,
        symmetric=True,
    )
    assert_result(
        g.get_route(origin=_ORIGIN, destination=_DEST),
        {"coordinate_path": [[0, 0], [0, 0], [1, 1], [1, 1]], "length": 50},
    )


def test_add_coord_node_returns_id():
    g = _fresh()
    new_id = g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )
    assert new_id == 4


def test_add_coord_node_grows_graph():
    g = _fresh()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )
    assert len(g.graph_object.graph) == 5


def test_graph_shows_a_node_and_an_edge_added_to_the_geograph():
    g = _fresh()
    new_id = g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )
    g.add_edge(origin_id=0, destination_id=new_id, length=7)

    assert g.graph[0] == {1: 100, 2: 200, new_id: 7}
    assert g.graph[new_id] == {}


def test_graph_drops_an_edge_and_a_node_removed_from_the_geograph():
    g = _fresh()
    # The edges read before the changes show the changes.
    graph = g.graph
    graph[0]  # noqa: B018
    g.remove_edge(origin_id=0, destination_id=1)
    g.remove_node()

    assert graph == [{2: 200}, {0: 100}, {0: 200}]


def test_add_coord_node_isolated_path_unchanged():
    g = _fresh()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )
    assert_result(
        g.get_route(origin=_ORIGIN, destination=_DEST),
        {
            "coordinate_path": [[0, 0], [0, 0], [0, 1], [1, 1], [1, 1]],
            "length": 200,
        },
    )


def test_add_coord_node_auto_edge_grows_graph():
    g = _fresh()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5},
        auto_edge=True,
        circuity=1.1,
    )
    assert len(g.graph_object.graph) == 5


def test_add_coord_node_auto_edge_shortens_path():
    g = _fresh()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5},
        auto_edge=True,
        circuity=1.1,
    )
    result = g.get_route(origin=_ORIGIN, destination=_DEST)
    assert result["length"] < 200


def test_remove_coord_node_restores_size():
    g = _fresh()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )
    g.remove_coord_node()
    assert len(g.graph_object.graph) == 4


def test_remove_coord_node_restores_path():
    g = _fresh()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )
    g.remove_coord_node()
    assert_result(
        g.get_route(origin=_ORIGIN, destination=_DEST),
        {
            "coordinate_path": [[0, 0], [0, 0], [0, 1], [1, 1], [1, 1]],
            "length": 200,
        },
    )


# The edge from the added node to its neighbor is removed first. The edge from the
# neighbor to the added node stays, and the removal of the node removes it.
def test_remove_coord_node_removes_an_edge_without_an_edge_back():
    g = _fresh()
    node_id = g.add_coord_node({"latitude": 0.1, "longitude": 0.1})
    neighbor_id = g.get_edges(origin_id=node_id)[0]["destination_id"]
    g.remove_edge(node_id, neighbor_id)

    g.remove_coord_node()

    assert g.get_edges() == _fresh().get_edges()


# The four nodes of the geograph come from its creation: no node was added, so
# remove_coord_node has no node to remove.
def test_remove_coord_node_refuses_a_node_that_add_coord_node_did_not_add():
    g = _fresh()

    with pytest.raises(ValueError, match="add_coord_node"):
        g.remove_coord_node()


# remove_node removes the node 3 of the network. The coord node added next takes
# its place in `nodes`, but it is a new node: it gets the external id -1, not
# the id 3 of the removed node.
def test_a_coord_node_added_after_remove_node_gets_a_new_external_id():
    g = _fresh()
    g.remove_node()

    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )

    assert list(g.external_node_ids) == [0, 1, 2, -1]


def test_remove_coord_node_removes_a_node_added_after_remove_node():
    g = _fresh()
    g.remove_node()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )

    g.remove_coord_node()

    assert g.nodes == [[0, 0], [0, 1], [1, 0]]


# A copy of a geograph keeps the nodes that add_coord_node added.
@pytest.mark.skipif(has_cpp(), reason="a C++ graph is not picklable")
@pytest.mark.parametrize(
    "copy_geograph",
    [deepcopy, lambda geograph: pickle.loads(pickle.dumps(geograph))],
    ids=["deepcopy", "pickle"],
)
def test_remove_coord_node_removes_a_node_added_before_a_copy(copy_geograph):
    g = _fresh()
    g.add_coord_node(
        coord_dict={"latitude": 0.5, "longitude": 0.5}, auto_edge=False
    )
    copied = copy_geograph(g)

    copied.remove_coord_node()

    assert copied.nodes == _NODES


def test_remove_node_removes_the_point_of_the_node():
    g = _fresh()

    g.remove_node()

    assert g.nodes == [[0, 0], [0, 1], [1, 0]]


def _snapped(g, point):
    # Node a point is connected to when snapping to the closest node only
    return g.get_route(
        origin=point,
        destination=_DEST,
        origin_snap_type="closest",
        output_path=True,
    )["path"][0]


# The point is next to the added node 4, in the middle of the four nodes.
def test_snapping_finds_an_added_node():
    g = _fresh()
    g.add_coord_node({"latitude": 0.5, "longitude": 0.5})
    assert _snapped(g, {"latitude": 0.45, "longitude": 0.55}) == 4


# The first query snaps to node 4 while it exists. After the removal, node 1
# at [0, 1] is the closest node to the same point.
def test_snapping_forgets_a_removed_node():
    g = _fresh()
    near_node_4 = {"latitude": 0.45, "longitude": 0.55}
    g.add_coord_node({"latitude": 0.5, "longitude": 0.5})
    _snapped(g, near_node_4)
    g.remove_coord_node()
    assert _snapped(g, near_node_4) == 1


# The second node 4 is far from the first one. The graph has five nodes both
# times: the number of nodes does not tell that node 4 moved.
def test_snapping_finds_a_node_added_in_place_of_a_removed_node():
    g = _fresh()
    near_first_node_4 = {"latitude": 0.45, "longitude": 0.55}
    near_second_node_4 = {"latitude": 0.95, "longitude": -0.95}
    g.add_coord_node({"latitude": 0.5, "longitude": 0.5})
    _snapped(g, near_first_node_4)
    g.remove_coord_node()
    g.add_coord_node(
        {"latitude": 1, "longitude": -1},
        snap_type="all",
        snap_lat_lon_bound=180,
    )
    assert _snapped(g, near_second_node_4) == 4
    assert _snapped(g, near_first_node_4) == 1


def test_add_haversine_edge():
    g = _fresh()
    g.add_haversine_edge(origin_id=0, destination_id=3, symmetric=True)
    expected_dist = haversine(_NODES[0], _NODES[3])
    assert_result(
        g.get_route(origin=_ORIGIN, destination=_DEST),
        {
            "coordinate_path": [[0, 0], [0, 0], [1, 1], [1, 1]],
            "length": expected_dist,
        },
    )


@pytest.mark.parametrize(
    "add_edge_without_length",
    [
        pytest.param(
            lambda geograph: geograph.add_haversine_edge(0, 3),
            id="add_haversine_edge",
        ),
        pytest.param(
            lambda geograph: geograph.add_coord_edge(_ORIGIN, _DEST),
            id="add_coord_edge",
        ),
    ],
)
def test_an_edge_added_without_a_length_has_its_length_in_the_units_of_the_geograph(
    add_edge_without_length,
):
    geograph = GeoGraph(
        nodes=deepcopy(_NODES), graph=deepcopy(_GRAPH), geograph_units="mi"
    )

    add_edge_without_length(geograph)

    assert geograph.graph[0][3] == pytest.approx(
        haversine(_NODES[0], _NODES[3], units="mi")
    )


def test_remove_node_warns_that_symmetric_node_is_deprecated():
    geograph = _fresh()

    with pytest.warns(DeprecationWarning, match="symmetric_node"):
        geograph.remove_node(symmetric_node=True)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(
            lambda graph: graph.add_edge(5, 0, 1.0),
            id="add_edge from an origin that is not in the graph",
        ),
        pytest.param(
            lambda graph: graph.add_edge(0, 5, 1.0),
            id="add_edge to a destination that is not in the graph",
        ),
        pytest.param(
            lambda graph: graph.add_edge(-1, 0, 1.0),
            id="add_edge from a negative origin id",
        ),
        pytest.param(
            lambda graph: graph.add_edge(0, -1, 1.0),
            id="add_edge to a negative destination id",
        ),
        pytest.param(
            lambda graph: graph.remove_edge(5, 0),
            id="remove_edge from an origin that is not in the graph",
        ),
        pytest.param(
            lambda graph: graph.remove_edge(0, 5),
            id="remove_edge to a destination that is not in the graph",
        ),
        pytest.param(
            lambda graph: graph.remove_edge(-1, 0),
            id="remove_edge from a negative origin id",
        ),
        pytest.param(
            lambda graph: graph.remove_edge(0, -1),
            id="remove_edge to a negative destination id",
        ),
    ],
)
def test_a_change_of_an_edge_refuses_a_node_that_is_not_in_the_graph(
    graph_class, change
):
    # Two nodes joined both ways: only the ids 0 and 1 exist.
    graph = graph_class([{1: 1.0}, {0: 1.0}])

    with pytest.raises(ValueError, match="is not in this graph"):
        change(graph)


def test_add_node_refuses_an_edge_to_a_node_that_is_not_in_the_graph(
    graph_class,
):
    # Two nodes joined both ways: only the ids 0 and 1 exist. The edge to node
    # 0 is valid, and the edge to node 5 is not.
    graph = graph_class([{1: 1.0}, {0: 1.0}])

    with pytest.raises(ValueError, match="is not in this graph"):
        graph.add_node({0: 1.0, 5: 1.0}, symmetric=True)

    # The refusal comes before any change: node 0 gets no edge to a new node.
    assert graph.graph == [{1: 1.0}, {0: 1.0}]


def test_an_edit_keeps_the_travel_profiles_of_the_other_edges_and_opens_its_edges_to_every_profile(
    tmp_path,
):
    # The street is open to car and foot (bits 0 and 1) from node 0 to node 1,
    # and to foot only (bit 1) back
    path = write_network_of_two_nodes(
        tmp_path / "street.scgraph",
        [{"name": "car"}, {"name": "foot"}],
        [0b11, 0b10],
    )
    geograph = GeoGraph.load_from_scgraph(path)

    # The new node 2 joins node 1, its closest node, both ways
    geograph.add_coord_node(
        {"latitude": 0, "longitude": 0.02}, snap_type="closest"
    )

    assert [
        (edge["origin_id"], edge["destination_id"], edge["travel_profiles"])
        for edge in geograph.get_edges()
    ] == [
        (0, 1, ["car", "foot"]),
        (1, 0, ["foot"]),
        (1, 2, ["car", "foot"]),
        (2, 1, ["car", "foot"]),
    ]


def test_remove_node_refuses_a_graph_without_nodes(graph_class):
    graph = graph_class([{}])
    graph.remove_node()

    with pytest.raises(RuntimeError):
        graph.remove_node()


# A removal of an edge that does not exist leaves the graph unchanged, so the
# graph keeps what it computed from its edges, such as its reduced graph.
def test_remove_edge_of_a_missing_edge_keeps_the_reduced_graph(graph_class):
    # A line of three nodes: node 0 has no edge to node 2.
    graph = graph_class([{1: 1.0}, {0: 1.0, 2: 1.0}, {1: 1.0}])
    graph.create_reduction()

    graph.remove_edge(0, 2, symmetric=True)

    assert graph.reduced_graph is not None


def test_get_multi_path_geojson_refuses_a_wrong_point():
    route = {
        "geograph": _fresh(),
        "origin": {"latitude": 0, "longitude": 181},
        "destination": _DEST,
        "properties": {},
    }
    with pytest.raises(ValueError, match=r"\['origin'\] longitude"):
        GeoGraph.get_multi_path_geojson([route])
