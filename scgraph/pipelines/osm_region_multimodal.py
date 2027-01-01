"""Roads and railways of one region or of several regions, joined to the sea lanes of
the world and to flights at ports, airports and rail terminals. A region is an
OpenStreetMap extract of Geofabrik, for example `regions=["europe/denmark"]`.

`osm_world_multimodal` builds the same network for the whole world, from the
OpenStreetMap planet. It calls the `build` of this module.

THE OPTIONS

- `travel_profiles` and `travel_profile_rules`: the travel profiles of the roads, as
  the arguments of `GeoGraph.load_from_osm`. `car`, `truck` and `bike` by default, as
  in the released networks. Each profile chooses its open roads and ferries, their
  directions and its forbidden turns. A railway, a sea lane and a flight are open to
  every profile. A connector is open to the profiles that it serves.
- `classes`: the classes of the roads and of the ferries, as the argument of
  `GeoGraph.load_from_osm`. `CLASSES_OF_RELEASED_NETWORKS` by default:
  `MAIN_ROADS + FERRIES`, as in the released networks. A name is
  a class of roads or of ferries. None gives the default.
- `max_km_between_nodes`: the length in km at which a way is cut, and at which a
  chain is cut. 2 by default
  (`scgraph.network_assembly.polylines.MAX_KM_BETWEEN_NODES`).
- `min_node_count_of_component`: the smallest number of nodes of a kept strongly
  connected component. None by default: the network keeps its largest component.
- `load_speed_limits`: whether each road edge keeps its speed limit, as the argument of
  `GeoGraph.load_from_osm`. `GeoGraph.create_hours_metric` can then compute the hours
  from the limits. False by default. An edge holds one limit, so with true the build keeps
  a node where the limit of a road changes, and the network has more edges. The cuts of
  `max_km_between_nodes` start again at each of these nodes, so they can be at other
  places.
- `add_elevations`: whether the build adds the elevation of each node, and the gain,
  the loss and the steepest grade of each edge. False by default. With true, the
  build reads the elevation tiles of the area, and warns before it downloads more
  than 100 MB of them. A value that is not true or false raises a `TypeError` before
  any download.

WHAT THE NETWORK HOLDS

- A distance is in km along the network. There are no times and no costs: a user
  derives them from the km and the class of each edge.
- Roads. By default, the network holds the motorway, trunk, primary and secondary
  roads, and their links (`classes`). It leaves out a road that is closed to every
  travel profile. Each road edge keeps the travel profiles that may take it, in the
  legal direction for each profile (`scgraph.sources.osm.travel_profiles`).
  `guides/networks.md`, *The Travel Profiles*, gives the limits of these roads for a
  bike and for a truck.
- Turn restrictions. The network follows the turn restrictions of OpenStreetMap for
  each travel profile, between two of these roads. `scgraph.sources.osm.reader`
  explains which turn restrictions are read. `scgraph/network_model/turn_restrictions.py` explains how a network
  follows them: a junction may have several nodes at the same point, with the same
  id.
- Vehicle ferries. A vehicle ferry joins road nodes, both ways. Its edge has the
  length of its route, and of the straight line from each end of the route to its
  road node. The pipeline reads as a ferry each way tagged `route=ferry` or
  `route=shuttle_train` (a train that carries cars and lorries, as in the Channel
  Tunnel). It leaves out a ferry that is closed to every travel profile, such as a
  ferry with `motor_vehicle=no` for a car alone. Each end of a ferry joins the closest
  road node within 2 km. A travel profile that cannot arrive at this node to board, or
  leave it after the ferry, takes the closest node where it can. This node is within
  2 km of the end of the ferry, and a road joins it to the closest node inside this
  distance, so it is on the same bank. So a ferry that ends beside the start of a
  one-way road still goes both ways. Without such a node, the travel profile does not
  get the ferry edge. A ferry whose two ends have the same closest road node is left
  out. A ferry drawn as several ways that meet at sea is left out too, because each
  of its parts has an end at sea.
- Railways. The network holds the lines tagged `railway=rail`, without sidings,
  spurs and yard tracks. Every line is read both ways, whatever its `oneway` tag.
- Sea lanes. They are the sea lanes of the world, as `eurostat_sea_lanes` reads them,
  both ways.
- Flights. Two airports with regular flights are joined both ways, with the
  great-circle distance between them: large or medium airports with at least 104
  flights in 2021 between them (about one a week each way). Three sources count the
  flights: the OpenSky flight list, BTS T-100 for the flights that touch the United
  States, and Eurostat for those that touch Europe. The flights inside mainland
  China, and between China and the rest of Asia, are missing: no open source counts
  them.

HUBS AND CONNECTORS

- The road, rail and sea networks never share a node. A route goes from one network
  to another only through a hub: a port (road, sea, and rail where the port has a
  railway), an airport (road, and its flights) or a rail terminal (road and rail).
  A change of edge mode at a hub adds no km.
- A connector joins a hub to one network (`step2_hub_connectors.join_networks_at_hubs`). A hub joins the
  network when it reaches at least two networks. A hub that reaches fewer than two
  networks stays out.
- Road connector, and rail connector. It is a straight line from the hub to a node
  within 20 km for a road, or 10 km for a railway. The line crosses less than 3 km of
  water, or 10 km for an open roadstead (a port where ships anchor off the coast).
  Among the nodes that fit, each travel profile takes the closest one of the largest
  component of its own roads. Two travel profiles with the same node share the
  connector. So a port next to a motorway has a second connector, for the bikes.
  The connector weighs 1.2 times the length of the line, because a real road bends.
- Sea connector. It is the shortest path over water from a port to a sea node, at
  most 2,500 km long. The path starts at a water cell within 6 km of the port. It
  stays within 2 degrees of the roads of the region. It runs on cells of 1/240
  degree, made from the land, the lakes and the river centrelines of Natural Earth
  1:10m. The connector weighs the length of the path, plus the short line from its
  last cell to the sea node. Its shape points are the centres of the cells.

NODE MODES AND CLASSES

- The node mode of a node is the kind of place where the node is (`node_mode_ids`):
  `road`, `rail`, `sea`, `port`, `airport` or `rail_terminal`. Each node mode names the
  source of its node ids: OpenStreetMap for roads and railways, the World Port Index for
  a port, OurAirports for an airport, Wikidata for a rail terminal. A node with a
  negative id is in no source: the build added it (*Nodes and shapes*).
- Each edge has a class. `edge_class_ids` gives its position in the class table, which
  lists the classes in alphabetical order. A road edge
  has the `highway` value of its way, and a vehicle ferry is `ferry` or `shuttle_train`.
  A railway edge is `rail_highspeed`, `rail_main`, `rail_branch` or `rail_other`. A sea
  edge has the name of its passage, for example `suez`, or `open_sea`. A flight is
  `flight`. A connector to a road has the class `road_connector`, a connector to a
  railway `rail_connector`, and a connector to a sea lane `sea_connector`.

NODES AND SHAPES

- The network of a region keeps its strongly connected components of at least
  `min_node_count_of_component` nodes, or its largest one by default.
- A chain is a run of nodes without a junction. The build contracts a chain into one
  edge. The chain ends where the node mode or the class changes. With
  `load_speed_limits`, it also ends where the speed limit changes.
- A road or a railway is cut every `max_km_between_nodes`, and a contracted edge
  ends at the first node where it reaches this length. Two nodes along a road or a
  railway are then at most about twice this length apart. A sea lane is not cut,
  but its chains are contracted like those of a road.
- The shape of each road, ferry or railway edge is simplified to within 50 m. Its
  length is measured on the full shape.
- With the option `add_elevations`, each edge has its elevation gain, its elevation
  loss and its steepest grade (`step3_elevation`), read every 30 m along its
  simplified shape from the AWS Terrain Tiles.
- One edge at most goes from a node to another. Of several roads from one junction
  to another, the build keeps the shortest of each class, travel profile access and
  speed limit (`scgraph.network_assembly.assembly`). The shortest of all joins
  the two junctions. Each other one passes through a node that the build adds at its
  middle, with a negative id. The same rule holds for ferries and railways.

SEVERAL REGIONS

- The build reads the extracts of several regions as one extract
  (`step1_osm_sources.download`). A road that crosses the border of two regions stays
  joined, because the two extracts share its node at the border. Example:
  `regions=["europe/france/haute-normandie", "europe/france/ile-de-france"]` joins
  the roads of Paris to the port of Le Havre.
- The network keeps its largest component by default. A region that no road, ferry
  or hub joins to the others may then keep no node. The build warns for each such
  region. `min_node_count_of_component` keeps it.
- The land mask covers the roads of all the regions. For two regions far apart, it
  covers the large box around both of them.

SOURCES AND LIMITS

- Sources: the OpenStreetMap extract of Geofabrik, the sea lanes of Eurostat
  SeaRoute, and Natural Earth for the land and the water. The hubs and the flights
  come from the four hub tables of the scgraph repository.
  `utils/build_hub_tables.py` makes the tables, and
  `step1_hub_tables.HUB_SOURCE_TABLE` gives their URLs.
- The Geofabrik URL always gives the newest extract, and `PIPELINE_VERSION` does not
  change when a source changes. So a rebuild can give another network.
- A shortest route in km takes any edge mode. Between two distant places it takes a
  flight, because a flight is a straight line. To compare the edge modes, derive a
  cost per edge mode (time, CO2) from the km, or select the nodes of some node modes
  only (`GeoGraph.select(node_modes=...)`).
- A region without a railway, such as `europe/malta`, has no rail node. Its hubs join
  the roads and the sea lanes.
- `GeoGraph.load_from_osm` gives another graph from the same extract. That loader
  reads one network, contracts no chain and simplifies no shape.
- Not for navigation, timetables, the capacity of a terminal, or inland navigation
  between two points of a river.
"""

from bisect import bisect_left
from collections.abc import Iterable, Sequence
import logging
import os
import warnings
from array import array

from scgraph.infrastructure.argument_checks import check_is_bool
from scgraph.network_assembly import assembly
from scgraph.geometry.coordinates import decode_coordinate
from scgraph.network_model.node_modes import (
    ROAD_NODE_MODE,
    list_node_mode_names,
)
from scgraph.network_assembly.polylines import MAX_KM_BETWEEN_NODES
from scgraph.network_model.edge_classes import CLASS_TABLE, build_class_table
from scgraph.sources.osm.classes import FERRIES, MAIN_ROADS
from scgraph.sources.osm.reader import (
    build_way_pieces,
    list_forbidden_turns,
    read_turn_restrictions,
)
from scgraph.network_assembly.assembly import FIRST_BORDER_NODE_ID
from scgraph.network_model.turn_restrictions import forbid_u_turns_in_streets
from scgraph.sources.osm.region_cut import RegionCut
from scgraph.sources.osm.travel_profiles import read_travel_profile_table
from scgraph.sources.osm.way_filter import (
    build_way_filter,
    resolve_classes,
    select_rail_with_class,
)
from scgraph.pipelines import eurostat_sea_lanes
from scgraph.pipelines.steps import step1_osm_sources
from scgraph.pipelines.steps import (
    step1_hub_tables,
    step2_hub_connectors,
    step3_elevation,
)
from scgraph.pipelines.steps.step2_land_mask import (
    NATURAL_EARTH_SOURCE_TABLE,
    LandMask,
)
from scgraph.infrastructure.step_logs import log_step

logger = logging.getLogger(__name__)

PIPELINE_VERSION = 9

# The options that a caller may give: keyword parameters of `build`
OPTIONS = (
    "travel_profiles",
    "travel_profile_rules",
    "classes",
    "max_km_between_nodes",
    "min_node_count_of_component",
    "load_speed_limits",
    "add_elevations",
)
# The travel profiles of a build that names none. `foot` is not among them, because a
# person on foot needs the streets, and these networks do not hold them.
TRAVEL_PROFILES_OF_RELEASED_NETWORKS = ("car", "truck", "bike")
# The classes of the roads and of the ferries of a build that names none, sorted as
# `resolve_options` sorts the classes of a caller
CLASSES_OF_RELEASED_NETWORKS = sorted(MAIN_ROADS + FERRIES)


def resolve_options(options: dict) -> dict:
    """Return the options of a caller, after the checks that need no download.

    The names of the classes come back sorted, each one once. So the same classes
    in another order are the same options, and the cache keeps one network for
    them. `classes=None` gives `CLASSES_OF_RELEASED_NETWORKS`, the default. The names of
    the travel profiles come back in the order `car`, `truck`, `bike`, `foot`.

    Raises:
        TypeError: `classes` or `travel_profiles` is a string, or a rule of a
            travel profile has the wrong type. `load_speed_limits` or
            `add_elevations` is not true or false.
        ValueError: A travel profile or a rule is unknown, or a travel profile is
            named twice. A class is not a class of roads or of ferries.
    """
    for option_name in ("load_speed_limits", "add_elevations"):
        if option_name in options:
            check_is_bool(options[option_name], option_name)
    travel_profile_table = read_travel_profile_table(
        options.get("travel_profiles", TRAVEL_PROFILES_OF_RELEASED_NETWORKS),
        options.get("travel_profile_rules"),
    )
    if "travel_profiles" in options:
        options = {
            **options,
            "travel_profiles": [row["name"] for row in travel_profile_table],
        }
    class_names, edge_mode = resolve_classes(
        CLASSES_OF_RELEASED_NETWORKS
        if options.get("classes") is None
        else options["classes"]
    )
    if edge_mode != "road":
        raise ValueError(
            f"The classes {class_names} are not classes of roads or of ferries: "
            "the railways of the network are always read"
        )
    return {**options, "classes": class_names}


# The small sources come first. When one of them fails, the extract is not yet
# downloaded.
SOURCE_TABLE = [
    {**eurostat_sea_lanes.SOURCE_TABLE[0], "name": "sea"},
    *NATURAL_EARTH_SOURCE_TABLE,
    *step1_hub_tables.HUB_SOURCE_TABLE,
    {"name": "osm", **step1_osm_sources.GEOFABRIK},
]
NODE_MODE_TABLE = [
    # The roads follow turn restrictions: a road junction may have several nodes. A
    # query point snaps to a road node by default.
    {"name": ROAD_NODE_MODE, "source": "osm", "has_turn_restrictions": True},
    {"name": "rail", "source": "osm"},
    {"name": "sea", "source": "sea"},
    {"name": "port", "source": "ports"},
    # A flight joins two airports: a file without the node mode `airport` holds no
    # flight (`scgraph.pipelines`, *The node modes*).
    {"name": "airport", "source": "airports", "edge_source": "flights"},
    {"name": "rail_terminal", "source": "rail_terminals"},
]
# The land mask covers the roads of the region and this margin around them, in
# degrees. A sea connector runs inside the mask.
MARGIN_DEGREES = 2

download = (
    step1_osm_sources.download
)  # for the sources without their own download: checks osmium first


def build(
    files: dict[str, str],
    *,
    travel_profiles: Sequence[str] = TRAVEL_PROFILES_OF_RELEASED_NETWORKS,
    travel_profile_rules: dict | None = None,
    classes: list[str] = CLASSES_OF_RELEASED_NETWORKS,
    max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
    min_node_count_of_component: int | None = None,
    work_dir: str | os.PathLike | None = None,
    cache_dir: str | os.PathLike | None = None,
    load_speed_limits: bool = False,
    add_elevations: bool = False,
    keep_tiles: bool = True,
    offline: bool | None = None,
    regions: list[str] | None = None,
    region_cut: RegionCut | None = None,
) -> tuple[dict, list[dict], list[dict], list[dict]]:
    """Build the multimodal network of a region. `osm_world_multimodal` calls this
    function with other values of the keywords.

    Args:
        files: The path of the downloaded file of each source of `SOURCE_TABLE`.
        travel_profiles, travel_profile_rules: The travel profiles of the roads, as
            `GeoGraph.load_from_osm` takes them.
        classes: The classes of the roads and of the ferries, as `resolve_options`
            returns them.
        max_km_between_nodes: The length in km at which a way is cut, and at which a
            chain is cut. Two nodes along a way are at most about twice this far apart.
        min_node_count_of_component: The smallest number of nodes of a kept
            component. None keeps only the largest component, and 0 keeps every node
            and every edge.
        work_dir: A folder where the build keeps files between its steps, so that a later
            build resumes from them. None keeps nothing.
        cache_dir: The cache directory, which keeps the elevation tiles.
        load_speed_limits: Whether each road edge keeps its speed limit. An edge then ends
            where the limit changes.
        add_elevations: Whether the build adds the elevations of the nodes and of
            the edges.
        keep_tiles: False deletes each elevation tile that the build downloaded, after
            its read.
        offline: Whether the elevation step reads only the tiles of the cache. None
            is True when the environment variable `SCGRAPH_OFFLINE` is `1`.
        regions: The regions of the extracts of `files["osm"]`, which the runner
            passes. With several regions, the build warns for each region that keeps
            no node. None checks nothing.
        region_cut: None builds a whole network. Another value builds one region of a
            larger network, which a merge completes later
            (`scgraph.pipelines.region_files`, which also says what a region is
            there). It cuts the ways at the border of the
            region. The network then holds the roads and the railways inside the
            region, and each hub that joins them. It holds no sea lane and no flight:
            the merge adds them. It keeps a road that nothing joins to the others,
            because another region can join it to the rest.

    Returns:
        `(arrays, node_mode_table, class_table, travel_profile_table)`: the arrays
        of the network file, its node modes, its classes and its travel profiles.
        The class table lists in alphabetical order the names of `classes` and the
        classes of `CLASS_TABLE` that are not roads, with `road_connector`
        (`build_class_table`). The travel profile table holds the `name` of each
        travel profile.
    """

    def folder(step):
        return os.path.join(work_dir, step) if work_dir else None

    # 1. The railways and the roads, in one read of the extract. Each network has its
    # own junctions and its own pieces, so that a level crossing does not join them.
    # Each select function gives the class of a way with its direction.
    travel_profile_table = read_travel_profile_table(
        travel_profiles, travel_profile_rules
    )
    select_roads, select_ferries, road_tag_keys = build_way_filter(
        classes, travel_profile_table
    )
    # The classes of the roads that the caller names, and every class of the
    # railways, of the sea lanes, of the flights and of the connectors
    class_table = build_class_table(
        {*classes, "road_connector"}
        | {row["name"] for row in CLASS_TABLE if row["edge_mode"] != "road"}
    )
    class_ids = {row["name"]: i for i, row in enumerate(class_table)}
    pieces = build_way_pieces(
        step1_osm_sources.get_source(files["osm"]),
        {"rail": select_rail_with_class, "road": select_roads},
        ("railway", *road_tag_keys),
        max_km_between_nodes,
        folder("ways"),
        optional_modes=("rail",),
        ferry_selects={"road": select_ferries} if select_ferries else None,
        class_ids=class_ids,
        load_speed_limits=load_speed_limits,
        region_cut=region_cut,
    )
    roads = assembly.build_graph_from_pieces(pieces["road"])
    layers = {"road": roads}
    # A region may have no railway. Its hubs then join the roads and the sea lanes.
    if len(pieces["rail"].km):
        layers["rail"] = assembly.build_graph_from_pieces(pieces["rail"])
    del pieces  # the graphs hold their own arrays
    # 2. Forbid the turns of the roads. A forbidden turn can leave a junction without a way
    # out. A hub that joins such a junction can be reached by road, and not left. So this
    # step comes before the join of the hubs (6), which then takes another junction.
    with log_step(logger, "read the turn restrictions", {}) as counts:
        restrictions = read_turn_restrictions(
            step1_osm_sources.get_source(files["osm"]), travel_profile_table
        )
        forbidden_turns = list_forbidden_turns(roads, restrictions, classes)
        if region_cut is not None:
            forbidden_turns = _forbid_turns_back_at_borders(
                roads, classes, forbidden_turns
            )
        counts["turn_restrictions"] = len(restrictions)
        counts["forbidden_turns"] = len(forbidden_turns)
    layers["road"] = roads = assembly.forbid_turns(roads, forbidden_turns)
    # 3. The sea lanes, with the passage of each lane as its class
    if region_cut is None:
        layers["sea"] = read_sea_lanes(files, class_ids)
    # 4. The land and the water around the roads, where connectors are checked
    mask = build_land_mask(files, [roads["node_points"]])
    # 5. The hubs inside the raster
    region_hubs = [
        hub for hub in read_hubs(files) if mask.get_cell(*hub.point) is not None
    ]
    flights = step1_hub_tables.read_flights(files["flights"])
    network_count_of_each_hub_elsewhere = None
    if region_cut is not None:
        # A hub stays in the network when it reaches two networks. In one region, a port can
        # reach a road only, because the merge adds the sea lanes later. So each hub counts one
        # network more. For the same reason, every small component stays (0 as its smallest
        # count of nodes): a road of another region can join it to the rest
        flights = ()
        network_count_of_each_hub_elsewhere = [1] * len(region_hubs)
        min_node_count_of_component = 0
    # 6. Join the networks at the hubs, and the airports by their flights
    with log_step(
        logger, "join at the hubs", {"hubs": len(region_hubs)}
    ) as counts:
        graph, joined = step2_hub_connectors.join_networks_at_hubs(
            layers,
            region_hubs,
            mask,
            list_node_mode_names(NODE_MODE_TABLE),
            class_table,
            len(travel_profile_table),
            flights=flights,
            network_count_of_each_hub_elsewhere=network_count_of_each_hub_elsewhere,
        )
        counts.update(joined)
    # 7. The elevations of the nodes and of the edges, before the contraction.
    # The flag of the bridges and the tunnels leaves the graph in every case.
    flags = graph.pop("edge_is_bridge_or_tunnel", None)
    if add_elevations:
        with log_step(logger, "add the elevations", {}) as counts:
            step3_elevation.add_elevations(
                graph,
                flags,
                NODE_MODE_TABLE,
                class_table,
                cache_dir,
                offline,
                keep_tiles,
            )
            counts["edges"] = len(graph["edge_destination_node_ids"])
    # 8. Keep the connected network, contract its chains, number its nodes
    arrays = assembly.assemble_network(
        graph,
        max_km_between_nodes=max_km_between_nodes,
        min_node_count_of_component=min_node_count_of_component,
        travel_profile_count=len(travel_profile_table),
    )
    # 9. A region that no road, ferry or hub joins to the others may keep no node
    if regions and len(regions) > 1:
        _warn_of_regions_without_nodes(files["osm"], regions, arrays)
    return (
        arrays,
        NODE_MODE_TABLE,
        class_table,
        [{"name": row["name"]} for row in travel_profile_table],
    )


def _forbid_turns_back_at_borders(
    roads: dict,
    classes: Sequence[str],
    forbidden_turns: dict[tuple[int, ...], int],
) -> dict[tuple[int, ...], int]:
    """Forbid to turn back at the places where the border of a region cuts a road.

    Situation: a network is built region by region. A "border node" is a node that
    the build adds where a road crosses the border of a region
    (`scgraph.sources.osm.region_cut`). Here, a road goes from the node 2 to the node 3, and b7
    is its border node. In one build of everything,
    b7 does not exist, and a car cannot turn back between 2 and 3.

    Without this function, a car that may not turn left at 2 could go to b7, turn back, and come
    to 2 from the other side. There, the turn restriction does not hold. The route would be
    shorter than in one build. So the function adds the forbidden turn `[2, b7, 2]`, for every
    travel profile.

    In a network with the local streets, a street has other nodes in its middle, such as the
    crossing of a footway. After a junction with a forbidden turn, a route may not turn back at
    these nodes either (`scgraph.network_model.turn_restrictions`, *Where a route turns back
    after a forbidden turn*). The junction can be in the other region, which this build does not
    see. So the function also forbids to turn back along each street that leaves a border node.

    Args:
        roads: The graph of the roads and of the ferries of the region.
        classes: The names of the classes of the roads.
        forbidden_turns: The forbidden turns of the turn restrictions, each as a tuple of node
            ids with the travel profiles that it closes, one bit for each.

    Returns:
        `forbidden_turns` with the turns that the function adds.
    """
    external_node_ids = roads["external_node_ids"]
    node_first_edge_ids = roads["node_first_edge_ids"]
    # The nodes are sorted by external id, and the border nodes have the largest ones. So they
    # are the last nodes
    border_node_ids = range(
        bisect_left(external_node_ids, FIRST_BORDER_NODE_ID),
        len(external_node_ids),
    )
    all_forbidden_turns = dict(forbidden_turns)
    for node_id in border_node_ids:
        first, last = node_first_edge_ids[node_id : node_id + 2]
        for neighbor_id in roads["edge_destination_node_ids"][first:last]:
            # 255 sets the eight bits: the turn is closed to every travel profile
            all_forbidden_turns[neighbor_id, node_id, neighbor_id] = 255
    if "residential" in classes:
        all_forbidden_turns = forbid_u_turns_in_streets(
            node_first_edge_ids,
            roads["edge_destination_node_ids"],
            all_forbidden_turns,
            roads["edge_travel_profile_access"],
            border_node_ids,
        )
    return all_forbidden_turns


def read_sea_lanes(files: dict[str, str], class_ids: dict[str, int]) -> dict:
    """Return the network of the sea lanes. The class of a lane says which passage it takes,
    such as the Suez Canal.

    Args:
        files: The path of each source of `SOURCE_TABLE`. The function reads `sea`.
        class_ids: The id of each class, by its name.
    """
    with log_step(logger, "read the sea lanes", {}) as counts:
        sea = eurostat_sea_lanes.build_sea_lane_arrays(
            {"sea_lanes": files["sea"]}, class_ids
        )
        counts["nodes"] = len(sea["external_node_ids"])
    return sea


def build_land_mask(
    files: dict[str, str], node_points_of_networks: Iterable[array | memoryview]
) -> LandMask:
    """Return a raster that tells the land from the water around some networks. The build
    reads it to check that the connector of a hub does not cross a wide water, and to find the
    path of a port to a sea lane.

    Args:
        files: The path of each source of `SOURCE_TABLE`. The function reads `land`, `lakes`
            and `rivers`.
        node_points_of_networks: For each network, the latitude and the longitude of each of
            its nodes, one after the other, in units of 1e-7 degree. The raster covers all
            these nodes, with a margin of MARGIN_DEGREES.
    """
    points_of_networks = [
        memoryview(points) for points in node_points_of_networks
    ]
    # The axis 0 reads the latitudes, and the axis 1 the longitudes
    south, west = (
        min(
            decode_coordinate(min(points[axis::2]))
            for points in points_of_networks
        )
        - MARGIN_DEGREES
        for axis in (0, 1)
    )
    north, east = (
        max(
            decode_coordinate(max(points[axis::2]))
            for points in points_of_networks
        )
        + MARGIN_DEGREES
        for axis in (0, 1)
    )
    return LandMask.from_natural_earth(
        *(files[name] for name in ("land", "lakes", "rivers")),
        bbox=(max(-90, south), max(-180, west), min(90, north), min(180, east)),
    )


def read_hubs(files: dict[str, str]) -> list[step2_hub_connectors.Hub]:
    """Return the ports, the airports and the rail terminals of the hub tables."""
    return (
        step1_hub_tables.read_ports(files["ports"])
        + step1_hub_tables.read_airports(files["airports"])
        + step1_hub_tables.read_rail_terminals(files["rail_terminals"])
    )


def _warn_of_regions_without_nodes(
    filename: str, regions: list[str], arrays: dict
) -> None:
    """Warn for each region whose extract holds no node of the network. The nodes
    of OpenStreetMap are the road and rail nodes with a positive id: a negative id is
    a node that the build added."""
    osm_node_mode_ids = {
        node_mode_id
        for node_mode_id, row in enumerate(NODE_MODE_TABLE)
        if row["source"] == "osm"
    }
    osm_node_ids = array(
        "q",
        (
            node_id
            for node_id, node_mode_id in zip(
                arrays["external_node_ids"], arrays["node_mode_ids"]
            )
            if node_id > 0 and node_mode_id in osm_node_mode_ids
        ),
    )
    for region in step1_osm_sources.find_regions_without_nodes(
        filename, regions, osm_node_ids
    ):
        warnings.warn(
            f"The region '{region}' keeps no node: no road, ferry or hub joins it "
            "to the other regions, and the network keeps its largest component. "
            "The option min_node_count_of_component keeps smaller components",
            stacklevel=5,  # the line that called GeoGraph.build_geograph
        )


VALIDATION = {
    "cases": {
        "europe/denmark": [
            "aarhus_to_copenhagen_intermodal",
            "arhus_port",
            "aalborg_airport",
        ],
    },
}
