"""Tests of `GeoGraph.join`: the connectors at the hubs and at the connection
points, and what the joined geograph holds.

Each test builds its geographs on the equator, where 0.1 degree of longitude is
11.12 km. A connector is 1.2 times its straight line.
"""

import copy

import pytest
from helpers import (
    write_elevation_tile,
    write_network_of_points_and_edges,
    write_network_of_two_nodes,
)

from scgraph import GeoGraph
from scgraph.utils import haversine


def _two_way_line(points, node_mode=None, **keywords):
    # A geograph of nodes in a line, joined in order by edges of 10 km in
    # each direction, all of one node mode
    edges = [{} for _ in points]
    for node_id in range(len(points) - 1):
        edges[node_id][node_id + 1] = edges[node_id + 1][node_id] = 10.0
    return GeoGraph(
        graph=edges,
        nodes=[list(point) for point in points],
        node_mode_table=[{"name": node_mode}],
        **keywords,
    )


def _port_and_sea(port_longitude):
    # A port on the equator, and a sea node at longitude 1, joined both ways
    return GeoGraph(
        graph=[{1: 94.5}, {0: 94.5}],
        nodes=[[0, port_longitude], [0, 1]],
        node_mode_ids=[0, 1],
        node_mode_table=[{"name": "port"}, {"name": "sea"}],
    )


def _get_edge_classes_of_node_mode(geograph, node_mode):
    # The classes of the edges from the nodes of one node mode
    return sorted(
        edge["edge_class"]
        for node in geograph.get_nodes(node_mode=node_mode)
        for edge in geograph.get_edges(origin_id=node["node_id"])
    )


def test_a_port_joins_the_road_of_another_geograph_within_20_km():
    roads = _two_way_line([(0, 0), (0, 0.1)], "road")
    # 5.56 km east of the road node at longitude 0.1
    port_and_sea = _port_and_sea(0.15)

    joined = GeoGraph.join([roads, port_and_sea])

    route = joined.get_route(
        {"latitude": 0, "longitude": 0},
        {"latitude": 0, "longitude": 1},
        origin_snap_type="closest",
        destination_snap_type="closest",
        snap_to_node_modes=["road", "sea"],
    )
    connector_km = 1.2 * haversine([0, 0.1], [0, 0.15])
    assert route["length"] == pytest.approx(10 + connector_km + 94.5)


def _roads_with_travel_profiles(folder, travel_profiles, longitudes, accesses):
    # A geograph of road nodes in a line, with an edge in each direction between two
    # neighbours. `accesses` gives the travel profile access of each such pair.
    roads = GeoGraph.load_from_scgraph(
        write_network_of_points_and_edges(
            folder / f"{'_'.join(travel_profiles)}.scgraph",
            [{"name": name} for name in travel_profiles],
            [(0, longitude) for longitude in longitudes],
            sorted(
                edge
                for node_id, access in enumerate(accesses)
                for edge in (
                    (node_id, node_id + 1, access),
                    (node_id + 1, node_id, access),
                )
            ),
        ),
    )
    roads.node_mode_table = [{"name": "road"}]
    return roads


def _get_connectors_of_port(joined):
    # The longitude of the road node and the travel profiles of each connector
    (port,) = joined.get_nodes(node_mode="port")
    return [
        (
            joined.nodes[edge["destination_id"]][1],
            edge["travel_profiles"],
        )
        for edge in joined.get_edges(
            origin_id=port["node_id"], edge_class="road_connector"
        )
    ]


@pytest.mark.parametrize(
    "access_of_motorway, access_of_road, connectors",
    [
        # The motorway is closed to bikes: the bikes join the next road
        (0b01, 0b11, [(0.01, ["car"]), (0.03, ["bike"])]),
        # The two travel profiles share the connector to a road open to both
        (0b11, 0b11, [(0.01, ["car", "bike"])]),
        # Every road is closed to bikes: the bikes get no connector
        (0b01, 0b01, [(0.01, ["car"])]),
    ],
)
def test_a_port_joins_for_each_travel_profile_the_closest_road_open_to_it(
    tmp_path, access_of_motorway, access_of_road, connectors
):
    # The motorway goes from longitude 0.01 to 0.03, and the road goes on to 0.06
    roads = _roads_with_travel_profiles(
        tmp_path,
        ["car", "bike"],
        [0.01, 0.03, 0.06],
        [access_of_motorway, access_of_road],
    )

    joined = GeoGraph.join([roads, _port_and_sea(0)])

    assert _get_connectors_of_port(joined) == connectors


def test_a_connector_keeps_its_travel_profile_when_the_tables_differ(tmp_path):
    # A road for cars only 1.1 km east, and a road for trucks only 2.2 km west
    east = _roads_with_travel_profiles(
        tmp_path, ["car", "bike"], [0.01, 0.03], [0b01]
    )
    west = _roads_with_travel_profiles(
        tmp_path, ["bike", "truck"], [-0.02, -0.04], [0b10]
    )

    joined = GeoGraph.join([east, west, _port_and_sea(0)])

    assert sorted(_get_connectors_of_port(joined)) == [
        (-0.02, ["truck"]),
        (0.01, ["car"]),
    ]


def test_a_port_beyond_20_km_joins_no_road_and_the_join_warns():
    roads = _two_way_line([(0, 0), (0, 0.1)], "road")
    # 22.2 km east of the road node at longitude 0.1
    port_and_sea = _port_and_sea(0.3)

    with pytest.warns(UserWarning, match="adds no connector"):
        joined = GeoGraph.join([roads, port_and_sea])

    assert _get_edge_classes_of_node_mode(joined, "port") == [None]


# A hub joins only a node of the node mode `road` or `rail`. So lines whose
# node mode has no name get no connector, even when the hub joins a road. A
# warning gives the position of these lines, and says how to give the name.
def test_a_join_warns_which_geograph_has_no_name_for_its_node_mode():
    terminal = GeoGraph(
        graph=[{}],
        nodes=[[0.005, 0.1]],
        node_mode_table=[{"name": "rail_terminal"}],
    )
    # A road and lines, both 0.6 km from the terminal. The node mode of the
    # lines has no name.
    roads = _two_way_line([(0, 0), (0, 0.1)], "road")
    lines = _two_way_line([(0.01, 0), (0.01, 0.1)])

    with pytest.warns(UserWarning, match=r"geographs\[2\], .* node_mode"):
        GeoGraph.join([terminal, roads, lines])


def test_a_rail_terminal_joins_the_roads_and_the_railways_and_a_port_the_roads():
    roads = _two_way_line([(0, 0), (0, 0.1)], "road")
    railways = _two_way_line([(0.01, 0), (0.01, 0.1)], "rail")
    # The terminal and the port are near the roads and the railways
    hubs = GeoGraph(
        graph=[{}, {}],
        nodes=[[0.005, 0.05], [0.005, 0.06]],
        node_mode_ids=[0, 1],
        node_mode_table=[{"name": "rail_terminal"}, {"name": "port"}],
    )

    joined = GeoGraph.join([roads, railways, hubs])

    assert _get_edge_classes_of_node_mode(joined, "rail_terminal") == [
        "rail_connector",
        "road_connector",
    ]
    assert _get_edge_classes_of_node_mode(joined, "port") == ["road_connector"]


# A network read from an OpenStreetMap file has the node mode of its ways:
# `road` for a road, `rail` for a railway line. So a rail terminal joins it with
# the connector of this node mode.
@pytest.mark.parametrize(
    "way_tags, classes, connector_class",
    [
        ('<tag k="highway" v="primary"/>', None, "road_connector"),
        (
            '<tag k="railway" v="rail"/><tag k="usage" v="main"/>',
            ["rail_main"],
            "rail_connector",
        ),
    ],
)
def test_a_rail_terminal_joins_the_way_of_an_openstreetmap_file(
    tmp_path, way_tags, classes, connector_class
):
    # load_from_osm reads the file with osmium, an optional dependency
    pytest.importorskip("osmium")
    # One way on the equator, from longitude 0 to longitude 0.1
    osm_file = tmp_path / "one_way.osm"
    osm_file.write_text(
        '<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">'
        '<node id="1" version="1" lat="0" lon="0"/>'
        '<node id="2" version="1" lat="0" lon="0.1"/>'
        f'<way id="1" version="1"><nd ref="1"/><nd ref="2"/>{way_tags}</way>'
        "</osm>"
    )
    way = GeoGraph.load_from_osm(
        osm_file, classes=classes, min_node_count_of_component=0
    )
    # The terminal is 0.6 km from the end of the way at longitude 0.1
    terminal = GeoGraph(
        graph=[{}],
        nodes=[[0.005, 0.1]],
        node_mode_table=[{"name": "rail_terminal"}],
    )

    joined = GeoGraph.join([way, terminal])

    assert _get_edge_classes_of_node_mode(joined, "rail_terminal") == [
        connector_class
    ]


def test_a_rail_terminal_joins_geojson_lines_loaded_with_the_node_mode_rail(
    tmp_path,
):
    # One railway line on the equator, from longitude 0 to longitude 0.1.
    # GeoJSON gives a point as [longitude, latitude].
    railway_file = tmp_path / "railway.geojson"
    railway_file.write_text(
        '{"type": "GeometryCollection", "geometries": [{"type": "LineString", '
        '"coordinates": [[0, 0], [0.1, 0]]}]}'
    )
    railway = GeoGraph.load_from_geojson(railway_file, node_mode="rail")
    # The terminal is 0.6 km from the end of the line at longitude 0.1
    terminal = GeoGraph(
        graph=[{}],
        nodes=[[0.005, 0.1]],
        node_mode_table=[{"name": "rail_terminal"}],
    )

    joined = GeoGraph.join([railway, terminal])

    assert _get_edge_classes_of_node_mode(joined, "rail_terminal") == [
        "rail_connector"
    ]


def test_the_external_ids_of_two_extracts_that_share_a_border_node_stay_apart():
    # Both extracts hold the border node 7 at longitude 0.1. In the second one,
    # node 7 is a junction of two nodes. Each extract added a node of id -1.
    west = _two_way_line(
        [(0, 0), (0, 0.1), (0, 0.05)], "road", external_node_ids=[5, 7, -1]
    )
    east = GeoGraph(
        graph=[{2: 10.0}, {2: 10.0}, {0: 10.0}, {}],
        nodes=[[0, 0.1], [0, 0.1], [0, 0.2], [0, 0.3]],
        external_node_ids=[7, 7, 9, -1],
        node_mode_table=[{"name": "road", "has_turn_restrictions": True}],
    )

    with pytest.warns(UserWarning, match="adds no connector"):
        joined = GeoGraph.join([west, east])

    # The -1 of the east moves to -2. Its two nodes 7 share the new id -3.
    assert sorted(joined.external_node_ids) == [-3, -3, -2, -1, 5, 7, 9]


def test_the_class_tables_join_by_name():
    motorway = {"name": "motorway", "edge_mode": "road"}
    ferry = {"name": "ferry", "edge_mode": "sea"}
    roads = GeoGraph(
        graph=[{1: 10.0}, {}],
        nodes=[[0, 0], [0, 0.1]],
        class_table=[motorway],
        edge_classes=[{1: "motorway"}, {}],
    )
    # The class id of `motorway` is 0 in the roads, and 1 here
    ferry_and_road = GeoGraph(
        graph=[{1: 20.0}, {2: 30.0}, {}],
        nodes=[[1, 0], [1, 0.1], [1, 0.2]],
        class_table=[ferry, motorway],
        edge_classes=[{1: "ferry"}, {2: "motorway"}, {}],
    )

    joined = GeoGraph.join(
        [roads, ferry_and_road], connection_points=[[0.5, 0]]
    )

    assert joined.class_table == [motorway, ferry]
    assert sorted(
        (edge["length"], edge["edge_class"])
        for edge in joined.get_edges()
        if edge["edge_class"] is not None
    ) == [(10.0, "motorway"), (20.0, "ferry"), (30.0, "motorway")]


def test_a_class_name_with_two_edge_modes_is_refused():
    def one_edge_of_class(edge_mode):
        return GeoGraph(
            graph=[{1: 10.0}, {}],
            nodes=[[0, 0], [0, 0.1]],
            class_table=[{"name": "ferry", "edge_mode": edge_mode}],
            edge_classes=[{1: "ferry"}, {}],
        )

    with pytest.raises(ValueError, match="'ferry' has two edge modes"):
        GeoGraph.join([one_edge_of_class("road"), one_edge_of_class("sea")])


def test_a_join_of_more_than_255_classes_is_refused():
    def one_edge_of_each_class(first_class_id, class_count):
        names = [f"class_{first_class_id + i}" for i in range(class_count)]
        return GeoGraph(
            graph=[{1: 10.0}, {}],
            nodes=[[0, 0], [0, 0.1]],
            class_table=[{"name": name, "edge_mode": "road"} for name in names],
        )

    # 200 and 100 classes of other names: 300 classes
    with pytest.raises(ValueError, match="255 classes"):
        GeoGraph.join(
            [one_edge_of_each_class(0, 200), one_edge_of_each_class(200, 100)]
        )


def test_a_join_of_more_than_256_node_modes_is_refused():
    road = GeoGraph(
        graph=[{}],
        nodes=[[0, 0]],
        node_mode_table=[{"name": f"road {i}"} for i in range(200)],
    )
    sea = GeoGraph(
        graph=[{}],
        nodes=[[1, 1]],
        node_mode_table=[{"name": f"sea {i}"} for i in range(57)],
    )

    with pytest.raises(ValueError, match="at most 256 node modes"):
        GeoGraph.join([road, sea])


def test_a_join_keeps_length_and_drops_the_other_metrics_with_one_warning():
    roads = _two_way_line([(0, 0), (0, 0.1)], "road")
    roads.create_metric("minutes", weight_per_km=0.75)
    roads.create_metric("cost", weight_per_km=2.0)

    with pytest.warns(
        UserWarning, match=r"drops the metrics \['minutes', 'cost'\]"
    ):
        joined = GeoGraph.join([roads, _port_and_sea(0.15)])

    assert joined.metrics == ["length"]


# The ground rises 100 m for each 0.1 degree east: the road node at longitude
# 0.2 is at 200 m. A port joined to no road is at 0 m.
RISING_EAST = [[100 * column for column in range(11)]] * 11


def _port(point):
    # A geograph of one port
    return GeoGraph(
        graph=[{}], nodes=[point], node_mode_table=[{"name": "port"}]
    )


def test_a_join_keeps_the_shapes_and_gives_none_to_a_geograph_without_shapes():
    # The road bends 0.01 degree north between its two nodes
    bend = [(0.01, 0.05)]
    with_shapes = GeoGraph(
        graph=[{1: 10.0}, {0: 10.0}],
        nodes=[[0, 0], [0, 0.1]],
        shapes=[{1: bend}, {0: bend}],
    )
    without_shapes = _two_way_line([(1, 0), (1, 0.1)])

    joined = GeoGraph.join(
        [with_shapes, without_shapes], connection_points=[[0.5, 0]]
    )

    # The shape of each edge, by the points of its two nodes
    assert {
        (
            tuple(joined.nodes[origin_id]),
            tuple(joined.nodes[destination_id]),
        ): list(shape)
        for origin_id, shapes in enumerate(joined.intermediate_nodes)
        for destination_id, shape in shapes.items()
        if shape
    } == {((0, 0), (0, 0.1)): bend, ((0, 0.1), (0, 0)): bend}


def test_a_join_drops_the_elevations_when_a_geograph_has_none(tmp_path):
    write_elevation_tile(tmp_path, "N00E000", RISING_EAST)
    roads = _two_way_line([(0.5, 0.1), (0.5, 0.2)], "road")
    roads.add_elevations(cache_dir=tmp_path)

    with pytest.warns(UserWarning, match="drops the elevations"):
        joined = GeoGraph.join([roads, _port([0.5, 0.25])])

    assert joined.has_elevations is False
    sources = joined.metadata.get("sources", [])
    assert "elevation" not in [source["name"] for source in sources]


def test_a_connector_climbs_from_the_elevation_of_one_end_to_the_other(
    tmp_path,
):
    write_elevation_tile(tmp_path, "N00E000", RISING_EAST)
    roads = _two_way_line([(0.5, 0.1), (0.5, 0.2)], "road")
    port = _port([0.5, 0.25])
    roads.add_elevations(cache_dir=tmp_path)
    port.add_elevations(cache_dir=tmp_path)

    joined = GeoGraph.join([roads, port])

    # From the port at 0 m to the road node at 200 m, and back
    assert sorted(
        (edge["elevation_gain"], edge["elevation_loss"])
        for edge in joined.get_edges()
        if edge["edge_class"] == "road_connector"
    ) == [(0, 200), (200, 0)]


def test_a_port_with_two_connectors_has_the_elevation_of_the_closest_road(
    tmp_path,
):
    write_elevation_tile(tmp_path, "N00E000", RISING_EAST)
    # The port is 2.2 km from a motorway node at 200 m, where the cars join it, and
    # 13.3 km from a road node at 100 m, where the bikes join it
    roads = _roads_with_travel_profiles(
        tmp_path, ["car", "bike"], [0.05, 0.1, 0.2], [0b11, 0b01]
    )
    joined = GeoGraph.join([roads, _port_and_sea(0.22)])

    joined.add_elevations(cache_dir=tmp_path)

    (port,) = joined.get_nodes(node_mode="port")
    assert joined.get_node_elevations()[port["node_id"]] == 200


def test_connection_points_join_two_geographs():
    # New York City and Chicago by road; New York City, Chicago and Denver by
    # rail. The rail station of Chicago is 0.83 km west of the road node.
    road = GeoGraph(
        graph=[{1: 1270}, {0: 1270}], nodes=[[40.71, -74.01], [41.88, -87.63]]
    )
    rail = GeoGraph(
        graph=[{1: 1540}, {0: 1540, 2: 1670}, {1: 1670}],
        nodes=[[40.75, -73.99], [41.88, -87.64], [39.75, -105.00]],
    )

    joined = GeoGraph.join(
        [road, rail], connection_points=[[40.71, -74.01], [41.88, -87.63]]
    )

    # By road to Chicago, through the point of Chicago, then by rail
    route = joined.get_route(
        {"latitude": 40.71, "longitude": -74.01},
        {"latitude": 39.75, "longitude": -105.00},
        origin_snap_type="closest",
        destination_snap_type="closest",
    )
    chicago_km = 1.2 * haversine([41.88, -87.63], [41.88, -87.64])
    assert route["length"] == pytest.approx(1270 + chicago_km + 1670)


def test_connection_points_with_three_geographs_are_refused():
    lines = [
        _two_way_line([(latitude, 0), (latitude, 0.1)])
        for latitude in (0, 1, 2)
    ]

    with pytest.raises(
        ValueError, match="connection_points joins two geographs"
    ):
        GeoGraph.join(lines, connection_points=[[0.5, 0]])


def _read_state(geograph):
    # What a join must not change in a geograph
    return copy.deepcopy(
        (
            geograph.nodes,
            list(geograph.graph),
            geograph.node_mode_table,
            geograph.metadata,
        )
    )


def test_the_joined_geographs_do_not_change():
    # Both geographs have a source named `osm`, which the join renames
    roads = _two_way_line([(0, 0), (0, 0.1)], "road")
    port_and_sea = _port_and_sea(0.15)
    for geograph in (roads, port_and_sea):
        geograph.metadata = {"sources": [{"name": "osm"}]}
    before = [_read_state(roads), _read_state(port_and_sea)]

    GeoGraph.join([roads, port_and_sea])

    assert [_read_state(roads), _read_state(port_and_sea)] == before


def test_a_joined_geograph_keeps_the_sources_and_the_records_of_each_geograph():
    # Two reads of OpenStreetMap, each with its source `osm`. The east read is a
    # build of two regions: it has one record `osm` for each extract. Both reads
    # have the same record of the elevation tiles.
    def road_read(latitude, extracts):
        road = _two_way_line([(latitude, 0), (latitude, 0.1)])
        road.node_mode_table = [{"name": "road", "source": "osm"}]
        road.metadata = {
            "sources": [
                *({"name": "osm", "url": extract} for extract in extracts),
                {"name": "tiles", "url": "tiles/"},
            ],
            "pipeline": {"regions": extracts},
        }
        return road

    joined = GeoGraph.join(
        [
            road_read(0, ["west.osm.pbf"]),
            road_read(1, ["east.osm.pbf", "north.osm.pbf"]),
        ],
        connection_points=[[0.5, 0]],
    )

    # The records of the east read keep one name, which its row cites. The
    # record of the tiles is cited once.
    assert joined.metadata["sources"] == [
        {"name": "osm", "url": "west.osm.pbf"},
        {"name": "tiles", "url": "tiles/"},
        {"name": "osm_2", "url": "east.osm.pbf"},
        {"name": "osm_2", "url": "north.osm.pbf"},
    ]
    assert joined.node_mode_table[0] == {
        "name": "road",
        "source": ["osm", "osm_2"],
    }
    assert joined.metadata["joined_from"] == [
        {"pipeline": {"regions": ["west.osm.pbf"]}},
        {"pipeline": {"regions": ["east.osm.pbf", "north.osm.pbf"]}},
    ]
    # A part of the roads keeps every credit
    roads = joined.select(node_modes=["road"], min_node_count_of_component=0)
    assert [source["name"] for source in roads.metadata["sources"]] == [
        "osm",
        "tiles",
        "osm_2",
        "osm_2",
    ]


def test_a_join_refuses_geographs_of_two_units():
    in_km = _two_way_line([(0, 0), (0, 0.1)])
    in_miles = _two_way_line([(1, 0), (1, 0.1)], geograph_units="mi")

    with pytest.raises(ValueError, match="units"):
        GeoGraph.join([in_km, in_miles], connection_points=[[0.5, 0]])


def test_a_join_keeps_float64_coordinates_when_a_geograph_has_them():
    # 0.123456789 needs more digits than int32 units of 1e-7 degree
    in_int32 = _two_way_line([(0, 0), (0, 0.1)], coordinate_dtype="int32")
    in_float64 = _two_way_line([(1, 0), (1, 0.123456789)])

    joined = GeoGraph.join([in_int32, in_float64], connection_points=[[0.5, 0]])

    assert (joined.coordinate_dtype, [1, 0.123456789] in joined.nodes) == (
        "float64",
        True,
    )


def test_hub_node_modes_names_node_modes_of_hubs_only():
    lines = [
        _two_way_line([(latitude, 0), (latitude, 0.1)]) for latitude in (0, 1)
    ]

    with pytest.raises(ValueError, match="not node modes of hubs"):
        GeoGraph.join(lines, hub_node_modes=["road"])


def test_hub_node_modes_as_a_string_is_refused():
    lines = [
        _two_way_line([(latitude, 0), (latitude, 0.1)]) for latitude in (0, 1)
    ]

    with pytest.raises(TypeError, match="list of names"):
        GeoGraph.join(lines, hub_node_modes="port")


def test_a_connector_enters_the_first_node_of_a_junction_and_leaves_from_each():
    # The junction 7 has two nodes at longitude 0.1. A route from node 5
    # arrives on the second node, which may not turn back to node 5.
    roads = GeoGraph(
        graph=[{2: 10.0}, {0: 10.0, 3: 10.0}, {3: 10.0}, {1: 10.0}],
        nodes=[[0, 0], [0, 0.1], [0, 0.1], [0, 0.2]],
        external_node_ids=[5, 7, 7, 6],
        node_mode_table=[{"name": "road", "has_turn_restrictions": True}],
    )

    # 4.45 km east of the junction, and 6.67 km west of node 6
    joined = GeoGraph.join([roads, _port_and_sea(0.14)])

    junction = [
        node_id
        for node_id, external_id in enumerate(joined.external_node_ids)
        if external_id == 7
    ]
    (port,) = [node["node_id"] for node in joined.get_nodes(node_mode="port")]
    edges = joined.get_edges()
    assert [
        edge["destination_id"]
        for edge in edges
        if edge["origin_id"] == port and edge["edge_class"] == "road_connector"
    ] == junction[:1]
    assert [
        edge["origin_id"] for edge in edges if edge["destination_id"] == port
    ] == [
        *junction,
        joined.nodes.index([0, 1]),
    ]


def test_a_join_gives_the_travel_profiles_of_each_edge_by_the_rows_of_the_joined_table(
    tmp_path,
):
    # In the first geograph, car (bit 0) may take the edges of 1 km from node 0
    # to node 1, and foot (bit 1) the edge back. In the second, foot is row 0,
    # and may take its two edges of 2 km. The third has no travel profiles:
    # every travel profile may take its edges of 3 km.
    car_and_foot = GeoGraph.load_from_scgraph(
        write_network_of_two_nodes(
            tmp_path / "car_and_foot.scgraph",
            [{"name": "car"}, {"name": "foot"}],
            [0b01, 0b10],
            km=1.0,
        )
    )
    foot = GeoGraph.load_from_scgraph(
        write_network_of_two_nodes(
            tmp_path / "foot.scgraph", [{"name": "foot"}], [0b1, 0b1], km=2.0
        )
    )
    without_travel_profiles = GeoGraph(
        graph=[{1: 3.0}, {0: 3.0}], nodes=[[0, 0], [0, 0.01]]
    )

    with pytest.warns(UserWarning, match="adds no connector"):
        joined = GeoGraph.join([car_and_foot, foot, without_travel_profiles])

    assert sorted(
        (edge["length"], edge["travel_profiles"]) for edge in joined.get_edges()
    ) == [
        (1.0, ["car"]),
        (1.0, ["foot"]),
        (2.0, ["foot"]),
        (2.0, ["foot"]),
        (3.0, ["car", "foot"]),
        (3.0, ["car", "foot"]),
    ]
