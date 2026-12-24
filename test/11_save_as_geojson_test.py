import json
import pytest
from helpers import great_circle_km
from scgraph import GeoGraph

_NODES = [
    (0, 0),
    (0, 1),
    (1, 0),
    (1, 1),
    (1, 2),
    (2, 1),
]
_GRAPH = [
    {1: 5, 2: 1},
    {0: 5, 2: 2, 3: 1},
    {0: 1, 1: 2, 3: 4, 4: 8},
    {1: 1, 2: 4, 4: 3, 5: 6},
    {2: 8, 3: 3},
    {3: 6},
]


@pytest.fixture
def tmp_graph(tmp_path):
    return GeoGraph(nodes=list(_NODES), graph=list(_GRAPH)), tmp_path


# Saving must write the original graph, whether or not the geograph was reduced
@pytest.mark.parametrize("reduce", [False, True])
def test_save_load_geojson(tmp_graph, reduce):
    geo, tmp = tmp_graph
    if reduce:
        geo.create_reduction()
    geojson_path = str(tmp / "test.geojson")
    geo.save_as_geojson(geojson_path)
    loaded = GeoGraph.load_from_geojson(geojson_path)
    assert loaded.nodes == _NODES
    # GeoJSON stores geometries: compare edges, not their recomputed lengths
    edges = [set(d) for d in loaded.graph_object.graph]
    assert edges == [set(d) for d in _GRAPH]


def test_save_as_geojson_writes_a_node_added_to_a_geograph_with_shapes(
    tmp_path,
):
    # The edge between nodes 0 and 1 bends through the point (0.001, 0.01)
    geo = GeoGraph(
        graph=[{1: 2.0}, {0: 2.0}],
        nodes=[[0, 0], [0, 0.02]],
        shapes=[{1: [[0.001, 0.01]]}, {0: [[0.001, 0.01]]}],
    )
    # The added node 2 has no shape, so its edges are straight lines
    geo.add_coord_node({"latitude": 0.01, "longitude": 0.01})
    geojson_path = tmp_path / "test.geojson"
    geo.save_as_geojson(str(geojson_path))

    lines = [
        line["geometry"]["coordinates"]
        for line in json.loads(geojson_path.read_text())["features"]
    ]
    # The edge from node 2 to node 0, as [longitude, latitude] pairs
    assert [[0.01, 0.01], [0, 0]] in lines


@pytest.mark.parametrize("reduce", [False, True])
def test_save_load_graphjson(tmp_graph, reduce):
    geo, tmp = tmp_graph
    if reduce:
        geo.create_reduction()
    graphjson_path = str(tmp / "test.graphjson")
    geo.save_as_graphjson(graphjson_path)
    loaded = GeoGraph.load_from_graphjson(graphjson_path)
    assert loaded.graph_object.graph == _GRAPH
    assert loaded.nodes == _NODES


def test_a_graphjson_file_of_release_3_6_keeps_its_snap_circuity(tmp_path):
    # Release 3.6.0 writes the snap circuity under its old name
    path = tmp_path / "release_3_6.graphjson"
    path.write_text(
        json.dumps(
            {
                "type": "GeoGraph",
                "graph": [{"1": 5}, {"0": 5}],
                "nodes": [[0, 0], [0, 1]],
                "default_off_graph_circuity": 1,
                "default_node_addition_circuity": 7,
                "geograph_units": "km",
            }
        )
    )

    loaded = GeoGraph.load_from_graphjson(str(path))
    loaded.save_as_graphjson(str(path))

    assert loaded.default_snap_circuity == 7
    assert json.loads(path.read_text())["default_node_addition_circuity"] == 7


def test_load_from_graphjson_reads_a_shape_with_or_without_its_end_nodes(
    tmp_path,
):
    # Three nodes on the equator, 0.01 degree apart, linked 0 - 1 - 2. The
    # shape of a link is the list of the points between its two nodes. Here
    # each link has one such point, 0.003 degree north of its middle.
    geograph = GeoGraph(
        nodes=[[0.0, 0.0], [0.0, 0.01], [0.0, 0.02]],
        graph=[{1: 1.5}, {0: 1.5, 2: 1.5}, {1: 1.5}],
        shapes=[
            # Form of the files of scgraph 3.6: the shape repeats the two nodes
            {1: [[0.0, 0.0], [0.003, 0.005], [0.0, 0.01]]},
            {
                0: [[0.0, 0.01], [0.003, 0.005], [0.0, 0.0]],
                # Form of today: the shape holds the point between the nodes
                2: [[0.003, 0.015]],
            },
            {1: [[0.0, 0.02], [0.003, 0.015], [0.0, 0.01]]},
        ],
    )
    filename = str(tmp_path / "shaped.graphjson")
    geograph.save_as_graphjson(filename)

    loaded = GeoGraph.load_from_graphjson(filename)

    route = loaded.get_route(
        origin={"latitude": 0.001, "longitude": 0.0},
        destination={"latitude": 0.001, "longitude": 0.02},
        output_coordinate_path="list_of_lists",
    )
    assert route["coordinate_path"] == [
        [0.001, 0.0],  # the requested origin
        [0.0, 0.0],  # node 0
        [0.003, 0.005],  # the shape of the link 0 -> 1, without nodes 0 and 1
        [0.0, 0.01],  # node 1
        [0.003, 0.015],  # the shape of the link 1 -> 2
        [0.0, 0.02],  # node 2
        [0.001, 0.02],  # the requested destination
    ]


def _write_geojson_line(path, coordinates):
    """Write a GeoJSON file of one line of [longitude, latitude] points."""
    path.write_text(
        json.dumps(
            {
                "type": "GeometryCollection",
                "geometries": [
                    {"type": "LineString", "coordinates": coordinates}
                ],
            }
        )
    )


# A longitude above 180 or below -180 is the same place as a longitude within
# the range, 360 degrees away. The loader keeps 180 and -180 as they are.
@pytest.mark.parametrize(
    "written_longitude, loaded_longitude",
    [
        (180, 180),
        (-180, -180),
        (190.5, -169.5),
        (190.8498, -169.1502),
        (-180.5, 179.5),
    ],
)
def test_load_from_geojson_brings_a_longitude_back_within_180_degrees(
    tmp_path, written_longitude, loaded_longitude
):
    path = tmp_path / "line.geojson"
    # The line ends on the equator, at the longitude that the test checks
    _write_geojson_line(
        path, [[written_longitude - 0.5, 89.5], [written_longitude, 0]]
    )

    loaded = GeoGraph.load_from_geojson(str(path))

    assert (0, loaded_longitude) in loaded.nodes


def test_load_from_geojson_joins_two_lines_that_meet_at_longitude_180(tmp_path):
    # RFC 7946 cuts a line at longitude 180: the first line ends at 180 and the
    # second starts at -180
    lines = [[[179, 0], [180, 10]], [[-180, 10], [-179, 0]]]
    geometry = {"type": "MultiLineString", "coordinates": lines}
    path = tmp_path / "lines.geojson"
    path.write_text(
        json.dumps({"type": "GeometryCollection", "geometries": [geometry]})
    )

    route = GeoGraph.load_from_geojson(str(path)).get_route(
        origin={"latitude": 0, "longitude": 179},
        destination={"latitude": 0, "longitude": -179},
    )

    # The route goes from (0, 179) up to (10, 180) and down to (0, -179)
    assert route["length"] == pytest.approx(
        great_circle_km([0, 179], [10, 180])
        + great_circle_km([10, 180], [0, -179])
    )


def test_select_with_a_bbox_that_crosses_longitude_180_keeps_both_sides(
    tmp_path,
):
    path = tmp_path / "line.geojson"
    # A line along the equator, from 170 E across longitude 180 to 170 W
    longitudes = [170, 177, 179, -179, -177, -170]
    _write_geojson_line(path, [[longitude, 0] for longitude in longitudes])
    loaded = GeoGraph.load_from_geojson(str(path), max_km_between_nodes=0)

    # As the bbox of Fiji in RFC 7946 (west 177, east -178), it crosses 180
    part = loaded.select(bbox=(-1, 177, 1, -177), min_node_count_of_component=0)

    assert sorted(lon for _, lon in part.nodes) == [-179, -177, 177, 179]


def test_load_from_geojson_accepts_a_point_at_the_pole(tmp_path):
    path = tmp_path / "line.geojson"
    _write_geojson_line(path, [[12, 89.5], [12.5, 90]])

    loaded = GeoGraph.load_from_geojson(str(path))

    assert (90, 12.5) in loaded.nodes


def test_load_from_geojson_refuses_a_latitude_beyond_the_pole(tmp_path):
    path = tmp_path / "line.geojson"
    _write_geojson_line(path, [[12, 89.5], [12.5, 95]])

    with pytest.raises(ValueError, match="Latitude"):
        GeoGraph.load_from_geojson(str(path))


def test_load_from_geojson_weighs_a_link_by_its_great_circle_length(tmp_path):
    # The line is far from the equator and from Greenwich. If the loader
    # swapped latitude and longitude there, the length would differ.
    path = tmp_path / "line.geojson"
    _write_geojson_line(path, [[100, 50], [101, 51]])

    loaded = GeoGraph.load_from_geojson(str(path))

    expected = great_circle_km([50, 100], [51, 101])
    assert loaded.graph_object.graph[0][1] == pytest.approx(expected, abs=0.001)


def _france():
    """Paris (0), Dijon (1) and Lyon (2) of the guide `custom_graphs.md`. The
    metric `hours` gives 110 km/h on the motorway, and closes the main roads.
    The first edge is Paris -> Dijon, the second is Paris -> Lyon."""
    france = GeoGraph(
        nodes=[[48.8566, 2.3522], [47.3220, 5.0415], [45.7640, 4.8357]],
        graph=[{1: 263, 2: 465}, {0: 263, 2: 175}, {0: 465, 1: 175}],
        edge_classes=[
            {1: "main_road", 2: "motorway"},
            {0: "main_road", 2: "main_road"},
            {0: "motorway", 1: "main_road"},
        ],
        class_table=[
            {"name": "motorway", "edge_mode": "road"},
            {"name": "main_road", "edge_mode": "road"},
        ],
    )
    france.create_metric(
        "hours",
        weight_per_km={"road": 1 / 70},
        off_graph_weight_per_km=1 / 30,
        class_weight_per_km={"motorway": 1 / 110, "main_road": None},
    )
    return france


def _save_and_read(geograph, filename, metrics=None):
    """Save the geograph and return the properties of each feature, in the
    order of the edges."""
    geograph.save_as_geojson(filename, metrics=metrics)
    features = json.loads(filename.read_text())["features"]
    return [feature["properties"] for feature in features]


def test_save_as_geojson_writes_the_class_and_the_metric_weights_of_each_edge(
    tmp_path,
):
    paris_to_lyon = _save_and_read(_france(), tmp_path / "france.geojson")[1]

    assert paris_to_lyon["edge_class"] == "motorway"
    assert paris_to_lyon["edge_mode"] == "road"
    assert paris_to_lyon["metric_hours"] == pytest.approx(465 / 110)


def test_save_as_geojson_writes_null_for_an_edge_that_a_metric_closes(
    tmp_path,
):
    paris_to_dijon = _save_and_read(_france(), tmp_path / "france.geojson")[0]

    assert paris_to_dijon["metric_hours"] is None


def test_save_as_geojson_writes_only_the_metrics_that_it_is_given(tmp_path):
    france = _france()
    france.create_metric(
        "km", weight_per_km={"road": 1}, off_graph_weight_per_km=1
    )

    properties = _save_and_read(france, tmp_path / "france.geojson", ["km"])[0]

    assert "metric_km" in properties
    assert "metric_hours" not in properties
    assert "metric_length" not in properties


def test_save_as_geojson_refuses_an_unknown_metric(tmp_path):
    with pytest.raises(ValueError, match="Unknown metric 'speed'"):
        _france().save_as_geojson(
            tmp_path / "france.geojson", metrics=["speed"]
        )
