import math
import time
import warnings

import pytest

from scgraph import GeoGraph

_CITIES = {
    "Los Angeles": (34.0522, -118.2437),
    "New York City": (40.7128, -74.0060),
    "Chicago": (41.8781, -87.6298),
    "Houston": (29.7604, -95.3698),
    "Phoenix": (33.4484, -112.0740),
    "Denver": (39.7392, -104.9903),
    "Seattle": (47.6062, -122.3321),
    "Miami": (25.7617, -80.1918),
    "Washington D.C.": (38.9072, -77.0369),
    "San Francisco": (37.7749, -122.4194),
    "Omaha": (41.2565, -95.9345),
    "Atlanta": (33.7490, -84.3880),
    "Austin": (30.2672, -97.7431),
    "Boston": (42.3601, -71.0589),
    "Las Vegas": (36.1699, -115.1398),
    "Detroit": (42.3314, -83.0458),
}


def test_distance_matrix_matches_route(us_freeway):
    city_nodes = [
        {"longitude": coord[1], "latitude": coord[0]}
        for coord in _CITIES.values()
    ]
    dm = us_freeway.get_weight_matrix(
        city_nodes, off_graph_circuity=1, output_length_units="km"
    )
    for i, origin in enumerate(city_nodes):
        for j, destination in enumerate(city_nodes):
            direct = us_freeway.get_route(
                origin=origin, destination=destination
            )
            assert abs(dm[i][j] - direct["length"]) < 0.001


def test_distance_matrix_uses_the_default_off_graph_circuity_of_the_geograph():
    # Three nodes on the equator, 1 degree apart, joined by edges of 111.2 km
    geograph = GeoGraph(
        graph=[{1: 111.2}, {0: 111.2, 2: 111.2}, {1: 111.2}],
        nodes=[[0.0, 0.0], [0.0, 1.0], [0.0, 2.0]],
        default_off_graph_circuity=0,
    )

    # The first point is 111.2 km north of node 0, and the second is on node 2
    matrix = geograph.get_weight_matrix(
        [
            {"latitude": 1.0, "longitude": 0.0},
            {"latitude": 0.0, "longitude": 2.0},
        ]
    )

    # Two edges of 111.2 km. The off-graph leg of the first point counts for 0 km.
    assert matrix[0][1] == pytest.approx(222.4)


def test_weight_matrix_counts_the_off_graph_legs_of_two_points_on_one_node():
    # Three nodes on the equator, 1 degree apart, joined by edges of 111.2 km
    geograph = GeoGraph(
        graph=[{1: 111.2}, {0: 111.2, 2: 111.2}, {1: 111.2}],
        nodes=[[0.0, 0.0], [0.0, 1.0], [0.0, 2.0]],
    )
    # The two points are on each side of node 0, so both snap to it
    north_of_node = {"latitude": 0.2, "longitude": 0.0}
    south_of_node = {"latitude": -0.2, "longitude": 0.0}

    matrix = geograph.get_weight_matrix([north_of_node, south_of_node])

    route = geograph.get_route(north_of_node, south_of_node)
    assert matrix[0][1] == pytest.approx(route["length"])


@pytest.mark.parametrize("by_keyword", [False, True])
def test_weight_matrix_has_a_row_for_each_origin_and_a_value_for_each_destination(
    by_keyword,
):
    # Three nodes on the equator, 1 degree apart, joined by edges of 111.2 km
    geograph = GeoGraph(
        graph=[{1: 111.2}, {0: 111.2, 2: 111.2}, {1: 111.2}],
        nodes=[[0.0, 0.0], [0.0, 1.0], [0.0, 2.0]],
    )
    origins = [{"latitude": 0.0, "longitude": 0.0}]
    destinations = [
        {"latitude": 0.0, "longitude": 1.0},
        {"latitude": 0.0, "longitude": 2.0},
    ]

    matrix = (
        geograph.get_weight_matrix(origins, destinations=destinations)
        if by_keyword
        else geograph.get_weight_matrix(origins, destinations)
    )

    # One edge of 111.2 km to the first destination, and two to the second
    assert matrix == [[pytest.approx(111.2), pytest.approx(222.4)]]


# All the points snap to node 0. The first point of the matrix is 0.05 degree east of
# node 0. Each case gives the second point:
#
# - It is 0.06 degree east of node 0, so 0.01 degree from the first point.
# - It is 0.05 degree north of node 0. The two points and node 0 then make a right
#   triangle, and the straight line is its long side: 0.05 x sqrt(2) degree.
@pytest.mark.parametrize(
    "second_point, degrees_between_points",
    [((0.0, 0.06), 0.01), ((0.05, 0.0), 0.05 * math.sqrt(2))],
    ids=["same side of the node", "right angle at the node"],
)
def test_weight_matrix_takes_the_direct_line(
    second_point, degrees_between_points
):
    # Two nodes on the equator, 2 degrees apart
    geograph = GeoGraph(
        graph=[{1: 222.4}, {0: 222.4}],
        nodes=[[0.0, 0.0], [0.0, 2.0]],
    )
    first_point = {"latitude": 0.0, "longitude": 0.05}

    matrix = geograph.get_weight_matrix([first_point, second_point])

    expected_km = 6371 * math.radians(degrees_between_points)
    assert matrix[0][1] == pytest.approx(expected_km)


def test_weight_matrix_takes_the_direct_line_across_disconnected_components():
    # Two disconnected nodes 2 degrees apart. Both points are 0.01 degree apart
    # near the midpoint, closer to each other than to their snapped nodes.
    geograph = GeoGraph(
        graph=[{}, {}],
        nodes=[[0.0, 0.0], [0.0, 2.0]],
    )
    west_of_midpoint = {"latitude": 0.0, "longitude": 0.995}
    east_of_midpoint = {"latitude": 0.0, "longitude": 1.005}

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        matrix = geograph.get_weight_matrix(
            [west_of_midpoint, east_of_midpoint]
        )

    assert not caught
    assert matrix[0][1] == pytest.approx(6371 * math.radians(0.01))


def test_weight_matrix_handles_empty_origins_and_destinations():
    geograph = GeoGraph(
        graph=[{1: 111.2}, {0: 111.2}],
        nodes=[[0.0, 0.0], [0.0, 1.0]],
    )
    point = {"latitude": 0.0, "longitude": 0.0}

    assert geograph.get_weight_matrix([]) == []
    assert geograph.get_weight_matrix([point], []) == [[]]
    assert geograph.get_weight_matrices([]) == {"length": []}
    assert geograph.get_weight_matrices([point], []) == {"length": [[]]}


if __name__ == "__main__":
    geograph = GeoGraph.load_geograph("us_freeway")
    now = time.perf_counter()
    test_distance_matrix_matches_route(geograph)
    print(f"Time taken: {time.perf_counter() - now:.2f} seconds")

    now = time.perf_counter()
    geograph.graph_object.create_reduction()
    print(
        f"Time taken to reduce graph: {time.perf_counter() - now:.2f} seconds"
    )

    now = time.perf_counter()
    test_distance_matrix_matches_route(geograph)
    print(
        f"Time taken after reduction: {time.perf_counter() - now:.2f} seconds"
    )
