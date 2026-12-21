import pytest
from scgraph import GeoGraph, PathNotFoundError

# Two pairs of nodes far apart, with no edge between the pairs: no route joins
# them
graph_in_two_parts = GeoGraph(
    nodes=[[0.0, 0.0], [0.1, 0.1], [50.0, 50.0], [50.1, 50.1]],
    graph=[{1: 15.0}, {0: 15.0}, {3: 15.0}, {2: 15.0}],
)
origin = {"latitude": 0.0, "longitude": 0.0}
destination = {"latitude": 50.0, "longitude": 50.0}


def test_a_query_without_a_route_prints_nothing(capsys):
    with pytest.raises(PathNotFoundError):
        graph_in_two_parts.get_route(origin, destination)
    assert capsys.readouterr().out == ""


def test_a_query_without_a_route_explains_in_a_note_of_the_exception():
    with pytest.raises(PathNotFoundError) as raised:
        graph_in_two_parts.get_route(origin, destination)
    assert "destination_snap_type='all'" in str(raised.value.__notes__)


def test_the_silent_parameter_is_deprecated():
    with pytest.warns(DeprecationWarning, match="silent"):
        with pytest.raises(PathNotFoundError):
            graph_in_two_parts.get_route(origin, destination, silent=True)


def test_the_node_addition_math_parameter_of_add_coord_node_is_deprecated():
    geograph = GeoGraph(
        nodes=[[0.0, 0.0], [0.1, 0.1]], graph=[{1: 15.0}, {0: 15.0}]
    )

    with pytest.warns(DeprecationWarning, match="node_addition_math"):
        geograph.add_coord_node(
            {"latitude": 0.05, "longitude": 0.0}, node_addition_math="haversine"
        )


def test_distance_matrix_warns_once_with_the_number_of_pairs_without_a_route():
    with pytest.warns(UserWarning, match="^2 pair"):
        matrix = graph_in_two_parts.get_weight_matrix([origin, destination])
    # The pairs (origin, destination) and (destination, origin) have no route
    assert matrix == [[0.0, None], [None, 0.0]]


def test_weight_matrices_warns_once_when_pairs_have_no_route():
    geograph = GeoGraph(
        nodes=[[0.0, 0.0], [0.1, 0.1], [50.0, 50.0], [50.1, 50.1]],
        graph=[{1: 15.0}, {0: 15.0}, {3: 15.0}, {2: 15.0}],
    )
    geograph.create_metric("hours", weight_per_km=1 / 50)

    with pytest.warns(UserWarning, match="^2 pair") as caught:
        matrices = geograph.get_weight_matrices([origin, destination])

    assert len(caught) == 1
    assert matrices == {
        "length": [[0.0, None], [None, 0.0]],
        "hours": [[0.0, None], [None, 0.0]],
    }
