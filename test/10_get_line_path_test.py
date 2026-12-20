from scgraph import GeoGraph
from scgraph.utils import get_line_path


def test_get_line_path(marnet):
    output = marnet.get_route(
        origin={"latitude": 30, "longitude": 160},
        destination={"latitude": 30, "longitude": 170},
    )
    line = get_line_path(output, filename=None)
    # A GeoJSON line holds [longitude, latitude] points
    assert line["type"] == "LineString"
    assert line["coordinates"][0] == [160, 30]
    assert line["coordinates"][-1] == [170, 30]
    assert len(line["coordinates"]) == len(output["coordinate_path"])


def test_get_line_path_cuts_a_route_at_longitude_180():
    route = {"coordinate_path": [[1, 179], [5, -177], [6, 180], [7, 179]]}

    # Eastwards, 1 of the 4 degrees of longitude is before 180, so the latitude
    # there is 1 + 4 / 4 = 2. Westwards, the route has a point at 180.
    east, middle, west = get_line_path(route)["coordinates"]
    assert east == [[179, 1], [180, 2]]
    assert middle == [[-180, 2], [-177, 5], [-180, 6]]
    assert west == [[180, 6], [179, 7]]


def test_get_line_path_gives_one_line_to_a_route_that_touches_longitude_180():
    route = {"coordinate_path": [[0, 180], [1, 180], [2, -179], [3, 180]]}

    assert get_line_path(route) == {
        "type": "LineString",
        "coordinates": [[-180, 0], [-180, 1], [-179, 2], [-180, 3]],
    }


def test_get_line_path_gives_longitudes_from_minus_180_to_180():
    route = {"coordinate_path": [[1, 200], [2, -170]]}

    assert get_line_path(route) == {
        "type": "LineString",
        "coordinates": [[-160, 1], [-170, 2]],
    }


def test_get_line_path_reads_a_route_of_dictionaries():
    points = [{"latitude": 1, "longitude": 2}, {"latitude": 3, "longitude": 4}]

    line = get_line_path({"coordinate_path": points})

    assert line["coordinates"] == [[2, 1], [4, 3]]


def test_get_multi_path_geojson_without_the_shapes_of_the_edges():
    start, end = ({"latitude": 0.0, "longitude": x} for x in (0.0, 0.02))
    geograph = GeoGraph(
        graph=[{1: 3}, {0: 3}],
        nodes=[[0.0, 0.0], [0.0, 0.02]],
        shapes=[{1: [[0.01, 0.01]]}, {}],
    )
    route = {"geograph": geograph, "origin": start, "destination": end}
    route["properties"] = {}

    geojson = GeoGraph.get_multi_path_geojson(
        [route], get_intermediate_nodes=False
    )

    line = geojson["features"][0]["geometry"]["coordinates"]
    # The origin, its node, the node of the destination, and the destination
    assert line == [[0.0, 0.0], [0.0, 0.0], [0.02, 0.0], [0.02, 0.0]]
