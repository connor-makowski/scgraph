import time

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


def test_weight_matrix_keeps_no_shortest_path_tree():
    # Five nodes on the equator, 1 degree apart, joined by edges of 111.2 km.
    # The reduction keeps the two ends and reduces the three nodes between them.
    geograph = GeoGraph(
        graph=[
            {1: 111.2},
            {0: 111.2, 2: 111.2},
            {1: 111.2, 3: 111.2},
            {2: 111.2, 4: 111.2},
            {3: 111.2},
        ],
        nodes=[[0.0, 0.0], [0.0, 1.0], [0.0, 2.0], [0.0, 3.0], [0.0, 4.0]],
    )
    geograph.graph_object.create_reduction()

    # The two points are on the two ends
    geograph.get_weight_matrix(
        [
            {"latitude": 0.0, "longitude": 0.0},
            {"latitude": 0.0, "longitude": 4.0},
        ]
    )

    # The cache holds 0 for a node without a tree
    assert geograph.graph_object.get_cache() == [0, 0, 0, 0, 0]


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
