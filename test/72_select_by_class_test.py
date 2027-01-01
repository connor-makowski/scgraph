"""`GeoGraph.select(classes=...)` keeps the hubs and the ferries on the kept roads: the
part also has a path to these roads and a path back, on roads of any class.
"""

from array import array

import pytest

from scgraph import GeoGraph
from scgraph.network_model import network_file

CLASS_TABLE = [
    {"name": "ferry", "edge_mode": "road"},
    {"name": "primary", "edge_mode": "road"},
    {"name": "rail_branch", "edge_mode": "rail"},
    {"name": "rail_connector", "edge_mode": "rail"},
    {"name": "rail_main", "edge_mode": "rail"},
    {"name": "road_connector", "edge_mode": "road"},
    {"name": "secondary", "edge_mode": "road"},
]


def _two_way(first_id, second_id, km, edge_class):
    return [
        (first_id, second_id, km, edge_class),
        (second_id, first_id, km, edge_class),
    ]


def _network(edges, node_modes, external_node_ids=None, geograph_units="km"):
    """A geograph of the edges `(origin id, destination id, length, class)`. `node_modes`
    holds the node mode of each node."""
    names = sorted(set(node_modes), key=node_modes.index)
    graph = [{} for _ in node_modes]
    edge_classes = [{} for _ in node_modes]
    for origin_id, destination_id, km, edge_class in edges:
        graph[origin_id][destination_id] = km
        edge_classes[origin_id][destination_id] = edge_class
    return GeoGraph(
        graph=graph,
        nodes=[[0.0, 0.01 * i] for i in range(len(node_modes))],
        geograph_units=geograph_units,
        external_node_ids=external_node_ids,
        node_mode_ids=[names.index(name) for name in node_modes],
        node_mode_table=[
            {
                "name": name,
                "has_turn_restrictions": external_node_ids is not None,
            }
            for name in names
        ],
        class_table=CLASS_TABLE,
        edge_classes=edge_classes,
    )


def _select_edges(network, classes, min_node_count_of_component=2):
    """The edges of the part of some classes, with the node ids of the network."""
    part = network.select(
        classes=classes, min_node_count_of_component=min_node_count_of_component
    )
    ids = part.external_node_ids
    return sorted(
        (
            ids[edge["origin_id"]],
            ids[edge["destination_id"]],
            edge["length"],
            edge["edge_class"],
        )
        for edge in part.get_edges()
    )


def test_a_part_of_the_main_roads_keeps_the_secondary_road_to_a_port():
    port_and_its_road = (
        _two_way(4, 0, 1, "road_connector")
        + _two_way(0, 1, 3, "secondary")
        + _two_way(1, 2, 5, "primary")
    )
    other_road = _two_way(1, 3, 2, "secondary")
    network = _network(port_and_its_road + other_road, ["road"] * 4 + ["port"])

    edges = _select_edges(network, ["primary", "road_connector"])

    assert edges == sorted(port_and_its_road)


def test_a_part_of_roads_without_the_connectors_of_its_port_gives_a_warning():
    # A primary road joins the nodes 0 and 1. A connector joins node 1 to the port, node 2
    road_and_connector = _two_way(0, 1, 3, "primary") + _two_way(
        1, 2, 1, "road_connector"
    )
    network = _network(road_and_connector, ["road", "road", "port"])

    with pytest.warns(UserWarning, match="road_connector"):
        network.select(classes=["primary"], min_node_count_of_component=2)


def test_a_part_of_roads_without_hubs_gives_no_warning(recwarn):
    # A primary road joins the nodes 0 and 1. A connector joins node 1 to the port, node 2
    road_and_connector = _two_way(0, 1, 3, "primary") + _two_way(
        1, 2, 1, "road_connector"
    )
    network = _network(road_and_connector, ["road", "road", "port"])

    network.select(
        classes=["primary"], node_modes=["road"], min_node_count_of_component=2
    )

    assert not recwarn.list


def test_a_part_keeps_the_path_from_a_port_and_the_path_back_on_one_way_roads():
    all_edges = (
        _two_way(4, 0, 1, "road_connector")
        + [(0, 1, 3, "secondary"), (2, 3, 3, "secondary")]
        + [(3, 0, 3, "secondary")]
        + _two_way(1, 2, 5, "primary")
    )
    network = _network(all_edges, ["road"] * 4 + ["port"])

    edges = _select_edges(network, ["primary", "road_connector"])

    assert edges == sorted(all_edges)


# The port has a primary road of 2 nodes, which only a secondary road joins to the
# primary road of 3 nodes, 5 km away. The limit of 20 km does not depend on the unit of
# the network.
@pytest.mark.parametrize("units, units_per_km", [("km", 1), ("m", 1000)])
def test_a_part_joins_a_port_to_the_largest_component_of_the_kept_roads_near_it(
    units, units_per_km
):
    all_edges = [
        (origin_id, destination_id, km * units_per_km, edge_class)
        for origin_id, destination_id, km, edge_class in (
            _two_way(5, 0, 1, "road_connector")
            + _two_way(0, 1, 1, "primary")
            + _two_way(1, 2, 4, "secondary")
            + _two_way(2, 3, 5, "primary")
            + _two_way(3, 4, 5, "primary")
        )
    ]
    network = _network(all_edges, ["road"] * 5 + ["port"], geograph_units=units)

    edges = _select_edges(network, ["primary", "road_connector"])

    assert edges == sorted(all_edges)


# The port has a primary road of 2 nodes, and the primary road of 3 nodes is 25 km away.
# The part keeps the components of 3 nodes or more.
def test_a_part_joins_a_port_with_a_short_kept_road_to_a_component_at_more_than_20_km():
    all_edges = (
        _two_way(5, 0, 1, "road_connector")
        + _two_way(0, 1, 1, "primary")
        + _two_way(1, 2, 24, "secondary")
        + _two_way(2, 3, 5, "primary")
        + _two_way(3, 4, 5, "primary")
    )
    network = _network(all_edges, ["road"] * 5 + ["port"])

    edges = _select_edges(
        network, ["primary", "road_connector"], min_node_count_of_component=3
    )

    assert edges == sorted(all_edges)


# The primary road of 3 nodes is 25 km away. The port already has a primary road of 2
# nodes, and the part keeps the components of 2 nodes or more.
def test_a_part_keeps_no_secondary_road_to_a_larger_component_at_more_than_20_km():
    port_and_its_road = _two_way(5, 0, 1, "road_connector") + _two_way(
        0, 1, 1, "primary"
    )
    far_road = _two_way(2, 3, 5, "primary") + _two_way(3, 4, 5, "primary")
    network = _network(
        port_and_its_road + _two_way(1, 2, 24, "secondary") + far_road,
        ["road"] * 5 + ["port"],
    )

    edges = _select_edges(network, ["primary", "road_connector"])

    assert edges == sorted(port_and_its_road + far_road)


# From the port, the road 1 - 2 is the closest primary road. To the port, it is the road
# 3 - 4. A path to one road and a path back from the other would not join the port to
# any of them in both directions.
def test_a_part_keeps_the_path_back_to_a_port_from_the_road_where_the_path_goes():
    network = _network(
        _two_way(5, 0, 1, "road_connector")
        + [(0, 1, 1, "secondary"), (1, 0, 9, "secondary")]
        + [(0, 3, 9, "secondary"), (3, 0, 1, "secondary")]
        + _two_way(1, 2, 5, "primary")
        + _two_way(3, 4, 5, "primary"),
        ["road"] * 5 + ["port"],
    )

    edges = _select_edges(network, ["primary", "road_connector"])

    assert [edge for edge in edges if edge[3] == "secondary"] == [
        (0, 1, 1, "secondary"),
        (1, 0, 9, "secondary"),
    ]


def test_a_part_joins_a_port_to_a_kept_road_at_more_than_20_km():
    all_edges = (
        _two_way(3, 0, 1, "road_connector")
        + _two_way(0, 1, 50, "secondary")
        + _two_way(1, 2, 5, "primary")
    )
    network = _network(all_edges, ["road"] * 3 + ["port"])

    edges = _select_edges(network, ["primary", "road_connector"])

    assert edges == sorted(all_edges)


# The nodes 0 and 1 are on the mainland. The nodes 2 and 3 are on an island that has
# secondary roads only.
def test_a_part_keeps_no_secondary_road_to_a_port_on_an_island_without_a_kept_road():
    mainland_road = _two_way(0, 1, 5, "primary")
    connector = _two_way(4, 2, 1, "road_connector")
    network = _network(
        mainland_road + connector + _two_way(2, 3, 5, "secondary"),
        ["road"] * 4 + ["port"],
    )

    edges = _select_edges(network, ["primary", "road_connector"])

    assert edges == sorted(mainland_road + connector)


def test_a_part_keeps_the_secondary_roads_to_the_two_ends_of_a_ferry():
    all_edges = (
        _two_way(0, 1, 5, "primary")
        + _two_way(1, 2, 1, "secondary")
        + _two_way(2, 3, 9, "ferry")
        + _two_way(3, 4, 1, "secondary")
        + _two_way(4, 5, 5, "primary")
    )
    network = _network(all_edges, ["road"] * 6)

    edges = _select_edges(network, ["primary", "ferry"])

    assert edges == sorted(all_edges)


# A car boards at node 2, at the end of a one-way lane, and lands at node 3
def test_a_part_keeps_the_one_way_lanes_to_and_from_a_ferry():
    all_edges = (
        _two_way(0, 1, 5, "primary")
        + [(1, 2, 1, "secondary"), (3, 1, 1, "secondary")]
        + [(2, 4, 9, "ferry"), (4, 3, 9, "ferry")]
        + _two_way(4, 5, 5, "primary")
    )
    network = _network(all_edges, ["road"] * 6)

    edges = _select_edges(network, ["primary", "ferry"])

    assert edges == sorted(all_edges)


def test_a_part_of_the_main_lines_keeps_the_branch_line_to_a_rail_terminal():
    all_edges = (
        _two_way(3, 0, 1, "rail_connector")
        + _two_way(0, 1, 3, "rail_branch")
        + _two_way(1, 2, 5, "rail_main")
    )
    network = _network(all_edges, ["rail"] * 3 + ["rail_terminal"])

    edges = _select_edges(network, ["rail_main", "rail_connector"])

    assert edges == sorted(all_edges)


# A dead-end road where a U-turn is forbidden has two nodes at its end, with the
# external id 70. A route from the port leaves by the node 0, and a route to the port
# arrives at the node 1.
def test_a_part_keeps_the_path_back_to_a_port_at_the_end_of_a_dead_end_road():
    network = _network(
        [
            (4, 0, 1, "road_connector"),
            (0, 4, 1, "road_connector"),
            (1, 4, 1, "road_connector"),
            (0, 2, 3, "secondary"),
            (2, 1, 3, "secondary"),
        ]
        + _two_way(2, 3, 5, "primary"),
        ["road"] * 4 + ["port"],
        external_node_ids=[70, 70, 72, 73, 74],
    )

    edges = _select_edges(network, ["primary", "road_connector"])

    assert [edge for edge in edges if edge[3] == "secondary"] == [
        (70, 72, 3, "secondary"),
        (72, 70, 3, "secondary"),
    ]


# From node 0, where the connector of the port ends, a car takes the road 0 - 1. This
# road is closed to a bike, which takes the longer road 0 - 2 - 1.
def test_a_part_keeps_the_path_of_each_travel_profile_to_a_port(tmp_path):
    car, bike, both = 0b01, 0b10, 0b11
    class_names = [row["name"] for row in CLASS_TABLE]
    edges = [
        (0, 1, 3, "secondary", car),
        (0, 2, 3, "secondary", bike),
        (0, 4, 1, "road_connector", both),
        (1, 0, 3, "secondary", car),
        (1, 2, 3, "secondary", bike),
        (1, 3, 5, "primary", both),
        (2, 0, 3, "secondary", bike),
        (2, 1, 3, "secondary", bike),
        (3, 1, 5, "primary", both),
        (4, 0, 1, "road_connector", both),
    ]
    path = str(tmp_path / "port.scgraph")
    network_file.write(
        path,
        {
            "node_first_edge_ids": array("i", [0, 3, 6, 8, 9, 10]),
            "edge_destination_node_ids": array("i", [e[1] for e in edges]),
            "metric_length": array("d", [e[2] for e in edges]),
            "node_points": array("d", [0, 0, 0, 1, 1, 0, 1, 1, 2, 2]),
            "edge_class_ids": array(
                "B", [class_names.index(e[3]) for e in edges]
            ),
            "edge_travel_profile_access": array("B", [e[4] for e in edges]),
        },
        {
            "crs": "EPSG:4326",
            "node_order": "hilbert",
            "metrics": [{"name": "length", "units": "km"}],
            "node_modes": [
                {"name": "road", "node_count": 4},
                {"name": "port", "node_count": 1},
            ],
            "classes": CLASS_TABLE,
            "travel_profiles": [{"name": "car"}, {"name": "bike"}],
        },
    )

    part_edges = _select_edges(
        GeoGraph.load_from_scgraph(path), ["primary", "road_connector"]
    )

    assert part_edges == [edge[:4] for edge in edges]


def test_a_part_of_joined_networks_keeps_the_roads_from_a_connection_point_to_each_one():
    west, east = (
        GeoGraph(
            graph=[{1: 2.0}, {0: 2.0, 2: 5.0}, {1: 5.0}],
            nodes=[[0.0, longitude + 0.01 * i] for i in (0, 1, 2)],
            node_mode_ids=[0, 0, 0],
            node_mode_table=[{"name": "road"}],
            class_table=CLASS_TABLE,
            edge_classes=[
                {1: "secondary"},
                {0: "secondary", 2: "primary"},
                {1: "primary"},
            ],
        )
        for longitude in (0.0, 0.05)
    )
    joined = GeoGraph.join([west, east], connection_points=[[0.0, 0.035]])
    ends = {
        "origin": {"latitude": 0.0, "longitude": 0.02},
        "destination": {"latitude": 0.0, "longitude": 0.07},
    }

    part = joined.select(
        classes=["primary", "road_connector"], min_node_count_of_component=2
    )

    assert part.get_route(**ends)["length"] == pytest.approx(
        joined.get_route(**ends)["length"]
    )
