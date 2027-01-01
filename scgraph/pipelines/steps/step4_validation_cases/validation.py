"""
This module holds the rules that check a network against validation cases.
The docstring of `validate_network` describes the kinds of cases and their
rules. The docstring of the package `step4_validation_cases` describes the CSV
columns and the `VALIDATION` entries of a pipeline.
"""

import csv
import importlib
import logging
import math
import warnings
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import cache, lru_cache
from itertools import chain, compress, groupby, repeat
from operator import and_, sub
from pathlib import Path
from typing import TYPE_CHECKING

import requests

from scgraph.geometry.coordinates import read_query_point
from scgraph.geometry.distances import haversine
from scgraph.infrastructure.files import resolve_offline
from scgraph.network_assembly.network_joining import HUB_NODE_MODES
from scgraph.network_assembly.network_selection import is_inside_bbox
from scgraph.network_model.node_modes import ROAD_NODE_MODE
from scgraph.network_model.travel_profile_access import (
    get_default_travel_profile,
)
from scgraph.pipelines.steps.step2_land_mask import download_land_mask
from scgraph.pipelines.steps.step2_sea_lane_corrections import find_land_between
from scgraph.search.components import (
    build_graph_of_flagged_edges,
    find_strongly_connected_components,
)
from scgraph.search.errors import PathNotFoundError
from scgraph.sources.osm.travel_profiles import TRAVEL_PROFILE_TABLE

if TYPE_CHECKING:
    from scgraph.geographs.geograph import GeoGraph

logger = logging.getLogger(__name__)

CASES_DIR = Path(__file__).parent / "cases"
ACCEPTED_EXCEPTIONS_FILE = Path(__file__).parents[1] / "accepted_exceptions.csv"
# The bbox of a selection without a bbox: every point is inside it.
_WHOLE_GLOBE = (-90, -180, 90, 180)


@dataclass
class ValidationResult:
    """The result of `validate_network`.

    Attributes:
        passed: Count of cases that passed.
        failed: Count of cases that failed.
        total: Total count of checked cases.
        cases: List of checked case dicts.
        failures: List of dicts (`id`, `kind`, `error`), one for each failed
            case.
    """

    passed: int = 0
    failed: int = 0
    total: int = 0
    cases: list[dict] = field(default_factory=list)
    failures: list[dict] = field(default_factory=list)

    @property
    def is_success(self) -> bool:
        """True when at least one case was checked and no case failed."""
        return self.failed == 0 and self.total > 0

    def summary(self) -> str:
        """Return one line for the log: PASSED or FAILED, with the counts."""
        status = "PASSED" if self.is_success else "FAILED"
        return f"{status}: {self.passed}/{self.total} cases OK (failed: {self.failed})"


# ----------------------------------------------------------------------------
# Measures on a network
# ----------------------------------------------------------------------------


def _list_snap_to_node_modes(network, case) -> list[str] | None:
    """Return the node modes that the points of `case` snap to: the node modes of
    its kind that the network has. A kind without node modes gives every named
    node mode of the network. None, when the network has none of them, leaves the
    default rule of a query."""
    names = network.node_modes
    kind_modes = RULES[case["kind"]][0]
    return [
        name
        for name in names
        if name is not None and (not kind_modes or name in kind_modes)
    ] or None


def _find_path(
    network, case, origin, destination, with_path=False, from_tree=False
) -> dict | None:
    """Return the shortest route between two (latitude, longitude) points, or None
    when no route joins them. Each point is snapped to its closest node of the node
    modes of `case`. The length includes the straight line from each point to its
    node.
    With `from_tree`, the shortest path tree of the origin is computed once and
    kept. The next routes from the same origin are read from that tree."""
    options = {"algorithm_fn": "cached_shortest_path"} if from_tree else {}
    try:
        return network.get_route(
            origin,
            destination,
            metric="length",
            weight_only=not with_path,
            snap_to_node_modes=_list_snap_to_node_modes(network, case),
            travel_profile=case.get("travel_profile"),
            **options,
        )
    except PathNotFoundError:
        return None


def _find_path_km(
    network, case, origin, destination, **options
) -> float | None:
    route = _find_path(network, case, origin, destination, **options)
    return None if route is None else route["metric_weights"]["length"]


def _find_closest_node(network, point, node_mode=None) -> tuple:
    """Return the distance in km from `point` to the closest node, and the coordinates
    of that node. The node mode of a node is the kind of place where the node is, such
    as `road` or `port`. With `node_mode`, only the nodes of that node mode are candidates.
    When the network does not have that node mode, all its nodes are candidates. This is
    the case of a published network and of a file with a single node mode."""
    node_mode_names = network.node_modes
    if node_mode is None or node_mode not in node_mode_names:
        node = network.nodes[network.snap_index.closest_idx(point=list(point))]
        return haversine(point, node), tuple(node)
    wanted = node_mode_names.index(node_mode)
    return min(
        (haversine(point, node), tuple(node))
        for node, node_mode_id in zip(network.nodes, network.node_mode_ids)
        if node_mode_id == wanted
    )


def _find_km_to_road(network, case, point) -> float:
    """Return the distance in km from `point` to the closest road that is open to the
    travel profile of `case`. The route of the case starts or ends at this road.

    Example: a road passes 1 km from a town, and is closed to trucks. The closest road
    for a truck is 40 km away. The distance is 40 km for a case of a truck."""
    node_id = network.get_closest_node_id(
        point,
        node_modes=_list_snap_to_node_modes(network, case),
        travel_profile=case.get("travel_profile"),
    )
    return haversine(point, network.nodes[node_id])


def _find_road_component_of_each_hub(
    network, travel_profile: str | None
) -> dict[int, tuple[int, int, int]]:
    """Find the part of the roads that a trip can use from each hub and back. The rule of
    `every_hub` needs it.

    A "hub" is a port, an airport or a rail terminal. A "road connector" is an edge that
    joins a hub to a road node. A "component of roads" is a part of the roads where a
    trip can go from any node to any other node and come back. It is a strongly connected
    component of the roads and of the road connectors that `travel_profile` may take.

    Example: an airport is beside a street of 2 nodes. A one-way road goes from this
    street to the roads of a country, which have 5,000 nodes. No road comes back. So the
    component of the airport has 2 road nodes, and a road joins it to a larger component
    of 5,000 road nodes. The function gives `(2, 5000, component id)` for this airport.

    Returns:
        For the node id of each hub that has a road connector, a tuple of three values:

        - the count of road nodes in the component of the hub. It is 0 when no trip can
          leave the hub by road and come back, for example when its connectors are closed
          to `travel_profile`;
        - the count of road nodes in the largest other component that roads join to this
          one, in any direction, directly or through other components. It is 0 when there
          is none, as on an island;
        - the id of the component of the hub.
    """
    node_modes = network.node_modes
    node_mode_ids = network.node_mode_ids
    # 1. Find the roads and the road connectors. Such an edge has a road node at one
    # end, and a road node or a hub at the other end. This set holds the node mode ids of
    # the two ends, such as (road, road) and (road, airport). A flight joins two
    # airports, so (airport, airport) is not in the set.
    node_mode_ids_at_ends_of_roads = {
        (a, b)
        for a, name in enumerate(node_modes)
        for b, other_name in enumerate(node_modes)
        if ROAD_NODE_MODE in (name, other_name)
        and {name, other_name} <= {ROAD_NODE_MODE, *HUB_NODE_MODES}
    }

    def list_values_at_ends_of_edges(
        value_of_each_node, node_first_edge_ids, destination_ids
    ):
        # For each edge, the value of its origin node and the value of its destination
        # node. A value is, for example, the node mode id of the node.
        edge_counts = map(sub, node_first_edge_ids[1:], node_first_edge_ids)
        return zip(
            chain.from_iterable(map(repeat, value_of_each_node, edge_counts)),
            map(value_of_each_node.__getitem__, destination_ids),
        )

    edges = network._read_edge_arrays()[:2]
    is_edge_kept = bytes(
        map(
            node_mode_ids_at_ends_of_roads.__contains__,
            list_values_at_ends_of_edges(node_mode_ids, *edges),
        )
    )
    is_road = [
        node_modes[mode_id] == ROAD_NODE_MODE for mode_id in node_mode_ids
    ]
    # 2. List the hubs with a road connector. This comes before step 3, so that a hub
    # whose connectors are all closed to the travel profile is in the result.
    node_ids = range(len(node_mode_ids))
    hub_ids = {
        node_id
        for ends in compress(
            list_values_at_ends_of_edges(node_ids, *edges), is_edge_kept
        )
        for node_id in ends
        if not is_road[node_id]
    }
    # 3. Keep the edges that are open to the travel profile, and find their components
    travel_profile_id = network._find_travel_profile_id_of_query(travel_profile)
    if travel_profile_id is not None:
        is_open = network._read_edge_is_open_to_travel_profile(
            travel_profile_id
        )
        is_edge_kept = bytes(map(and_, is_edge_kept, is_open))
    roads = build_graph_of_flagged_edges(*edges, is_edge_kept)
    component_ids, _ = find_strongly_connected_components(*roads)
    road_node_counts = Counter(compress(component_ids, is_road))
    # 4. For each component, find the other components that an edge joins to it. Such an
    # edge goes one way: with a way back, the two would be one component.
    ids_of_joined_components = defaultdict(set)
    for a, b in list_values_at_ends_of_edges(component_ids, *roads):
        if a != b:
            ids_of_joined_components[a].add(b)
            ids_of_joined_components[b].add(a)

    # Many hubs are in the same component, so the answer for a component is kept
    @cache
    def count_road_nodes_of_largest_other_component(component_id):
        seen, to_visit = {component_id}, [component_id]
        while to_visit:
            new_ids = ids_of_joined_components[to_visit.pop()] - seen
            seen |= new_ids
            to_visit += new_ids
        return max(
            (road_node_counts[i] for i in seen - {component_id}), default=0
        )

    component_of_each_hub = {}
    for hub_id in sorted(hub_ids):
        component_id = component_ids[hub_id]
        component_of_each_hub[hub_id] = (
            road_node_counts[component_id],
            count_road_nodes_of_largest_other_component(component_id),
            component_id,
        )
    return component_of_each_hub


def read_accepted_exceptions(kind: str) -> dict[tuple, str]:
    """Read the places that may fail a case of this kind, from the table
    `accepted_exceptions.csv`. The docstring of `validate_network` says why they may
    (*The accepted exceptions*).

    Args:
        kind: The kind of the case: `every_hub` or `every_sea_lane`.

    Returns:
        The name of each place, by place. A place is a tuple of points `(latitude,
        longitude)`:

        - a hub has one point: `((34.4273, 135.244),)` is the airport of Kansai;
        - a segment of a sea lane has two points, its ends, in ascending order.
    """
    with open(ACCEPTED_EXCEPTIONS_FILE, newline="", encoding="utf-8") as file:
        return {
            tuple(
                sorted(
                    (float(row[f"{end}_lat"]), float(row[f"{end}_lon"]))
                    for end in ("start", "end")
                    if row[f"{end}_lat"]
                )
            ): row["name"]
            for row in csv.DictReader(file)
            if row["kind"] == kind
        }


def _find_and_log_accepted_places(
    kind, checked_places, failed_places, travel_profile=None
) -> set:
    """Return the places that fail and that `accepted_exceptions.csv` accepts, and log
    their names.

    Also log a warning for a place of the table that no longer fails, because its row may
    be too old. Example: a new bridge reaches the airport of Kansai. The warning names the
    travel profile, because the place can still fail for another one.

    Args:
        kind: The kind of the case: `every_hub` or `every_sea_lane`.
        checked_places: Every place of the network that the rule checked, in the form of
            `read_accepted_exceptions`.
        failed_places: The places of `checked_places` that fail the rule.
        travel_profile: The travel profile of the case, or None for a sea lane.
    """
    names = read_accepted_exceptions(kind)
    accepted_places = names.keys() & failed_places
    case = f"{kind} for {travel_profile}" if travel_profile else kind
    if accepted_places:
        logger.info(
            "%s accepts %s", case, sorted(map(names.get, accepted_places))
        )
    for place in (names.keys() & checked_places) - accepted_places:
        logger.warning("%s finds no fault at %s", case, names[place])
    return accepted_places


# ----------------------------------------------------------------------------
# The rules. Each rule returns None when the case passes, or a message that
# says why the case fails.
# ----------------------------------------------------------------------------


def _check_road_distance(network, case) -> str | None:
    # The reference is a driving distance in each direction. A much longer route
    # shows a missing road. Two very different directions show a one-way error.
    there = _find_path_km(network, case, case["origin"], case["destination"])
    back = _find_path_km(network, case, case["destination"], case["origin"])
    if there is None or back is None:
        return "no road route"
    references = (
        case["reference"],
        case.get("reference_back") or case["reference"],
    )
    tolerance = case.get("tolerance") or 0.10
    for km, reference in zip((there, back), references):
        if abs(km / float(reference) - 1) > tolerance:
            return f"{km:.0f} km against {float(reference):.0f} km"
    if abs(there - back) > 0.05 * (there + back) / 2:
        return f"the two directions differ: {there:.0f} and {back:.0f} km"


def _check_crossing(network, case) -> str | None:
    # Each end must be close to a road. Without this check, a network with no
    # road on an island would still pass: the route would start from the closest
    # road, on the other side of the water.
    for end in ("origin", "destination"):
        km = _find_km_to_road(network, case, case[end])
        if km > 5.0:
            return f"the {end} is {km:.1f} km from a road"
    if (
        _find_path_km(network, case, case["origin"], case["destination"])
        is None
    ):
        return f"no road route ({case['reference']})"


def _check_coverage(network, case) -> str | None:
    # The origin is a large city. The destination is the main city of the same
    # landmass. A route between them shows that the city is on the main road
    # network, and not on a separate piece of it.
    km = _find_km_to_road(network, case, case["origin"])
    if km > 5.0:
        return f"the closest road is {km:.1f} km away"
    # The tree of the main city is kept between the cities of one landmass
    # (`validate_network`).
    if (
        _find_path_km(
            network, case, case["destination"], case["origin"], from_tree=True
        )
        is None
    ):
        return "no road route to the main city of the landmass"


def _check_rail_corridor(network, case) -> str | None:
    # A missing piece of track makes the route longer. A shorter route follows another line
    # (a high-speed line, a shortcut), so the lower limit is wider.
    (origin_km, origin), (destination_km, destination) = (
        _find_closest_node(network, case[end])
        for end in ("origin", "destination")
    )
    if max(origin_km, destination_km) > 10.0:
        return f"the track is {max(origin_km, destination_km):.1f} km away"
    km = _find_path_km(network, case, origin, destination)
    if km is None:
        return "no rail route"
    if not -0.20 <= km / float(case["reference"]) - 1 <= 0.10:
        return f"{km:.0f} km against {case['reference']} km"


def _check_sea_distance(network, case) -> str | None:
    # The route starts and ends at the port node of each port. When a port has no
    # port node within 5 km, the route uses the closest sea node instead. This
    # rule checks sea distances only. The river port rule reports a port that is
    # not joined to the sea.
    ends = []
    for end in ("origin", "destination"):
        km, node = _find_closest_node(network, case[end], "port")
        if km > 5.0:
            _, node = _find_closest_node(network, case[end], "sea")
        ends.append(node)
    km = _find_path_km(network, case, *ends)
    if km is None:
        return "no water route"
    # On a short route, the approach to each port is a large part of the
    # distance. The rule therefore also accepts a difference of 30 km.
    reference = float(case["reference"])
    if abs(km / reference - 1) > 0.10 and abs(km - reference) > 30.0:
        return f"{km:.0f} km against {reference:.0f} km"


def _check_passage(network, case) -> str | None:
    # The case gives a box around the passage. The route is tested every 5 km,
    # because one long straight edge can cross the box between two nodes.
    route = _find_path(
        network, case, case["origin"], case["destination"], with_path=True
    )
    if route is None:
        return "no sea route"
    south, west, north, east = (
        float(case[f"box_{side}"])
        for side in ("south", "west", "north", "east")
    )
    enters = False
    points = route["coordinate_path"]
    for (lat1, lon1), (lat2, lon2) in zip(points, points[1:]):
        # Two points, one on each side of longitude 180, are close to each other
        lon2 += 360 if lon1 - lon2 > 180 else -360 if lon2 - lon1 > 180 else 0
        steps = max(1, math.ceil(haversine((lat1, lon1), (lat2, lon2)) / 5.0))
        for step in range(steps + 1):
            lat = lat1 + (lat2 - lat1) * step / steps
            lon = (lon1 + (lon2 - lon1) * step / steps + 180) % 360 - 180
            if south <= lat <= north and west <= lon <= east:
                enters = True
    measured = "enters" if enters else "avoids"
    if measured != case["reference"]:
        return f"the route {measured} {case['passage']}"


def _check_river_port(network, case) -> str | None:
    # The origin is the port. The destination is a point at sea, at the mouth of
    # the river. A water route much longer than the straight line makes a detour.
    join_km, port = _find_closest_node(network, case["origin"], "port")
    if join_km > 5.0:
        return f"the closest port node is {join_km:.1f} km away"
    _, sea = _find_closest_node(network, case["destination"], "sea")
    km = _find_path_km(network, case, port, sea)
    if km is None:
        return "no water route to the sea"
    if km > 1.8 * haversine(port, sea):
        return f"{km / haversine(port, sea):.2f} times the straight line"


def _check_route_length(network, case) -> str | None:
    km = _find_path_km(network, case, case["origin"], case["destination"])
    if km is None:
        return "no route"
    if abs(km / float(case["reference"]) - 1) > (case.get("tolerance") or 0.05):
        return f"{km:.1f} km against {case['reference']} km"


def _check_roads_of_hubs(network, case, point=None) -> str | None:
    # Can a trip by road leave a hub and come back? The kind `every_hub` asks it for every
    # hub, and the kind `hubs` for the hub at `point`. A hub fails when its component of
    # roads has less than two road nodes, or when a component as large or larger is
    # joined to it.
    component_of_each_hub = _find_road_component_of_each_hub(
        network, case.get("travel_profile")
    )
    hub_ids = [
        hub_id
        for hub_id in component_of_each_hub
        if point in (None, network.nodes[hub_id])
    ]
    if not hub_ids:
        return "no connector to the road network"
    # The place of a hub is its point with 5 decimals, as in accepted_exceptions.csv
    place_of_each_hub = {
        i: (tuple(round(x, 5) for x in network.nodes[i]),) for i in hub_ids
    }
    failed_hub_ids = [
        hub_id
        for hub_id in hub_ids
        if component_of_each_hub[hub_id][0]
        <= max(1, component_of_each_hub[hub_id][1])
    ]
    accepted_places = set()
    if point is None:
        accepted_places = _find_and_log_accepted_places(
            "every_hub",
            place_of_each_hub.values(),
            map(place_of_each_hub.get, failed_hub_ids),
            case.get("travel_profile")
            or next(iter(network.travel_profiles), None),
        )
    reported_hubs = defaultdict(list)  # by component of roads
    for hub_id in failed_hub_ids:
        if place_of_each_hub[hub_id] not in accepted_places:
            mode = network.node_modes[network.node_mode_ids[hub_id]]
            latitude, longitude = network.nodes[hub_id]
            # A hub without a connector in both directions is alone in its component. One
            # line of the message gives all these hubs, so they have one key.
            component = component_of_each_hub[hub_id]
            reported_hubs[component if component[0] else (0, 0, 0)].append(
                f"{mode} at ({latitude:.4f}, {longitude:.4f})"
            )
    if not reported_hubs:
        return None
    reported_hub_count = sum(map(len, reported_hubs.values()))
    message = (
        f"{reported_hub_count} of {len(hub_ids)} hubs have no round trip by road to the "
        "largest component of roads around them"
    )
    if accepted_places:
        message += (
            f", and {len(failed_hub_ids) - reported_hub_count} more in "
            "accepted_exceptions.csv"
        )
    for (road_node_count, road_node_count_of_other, _), hubs in sorted(
        reported_hubs.items()
    ):
        message += (
            f"\n- component of {road_node_count} road node(s)"
            if road_node_count
            else "\n- no connector open in both directions"
        )
        if road_node_count_of_other:
            message += (
                f", joined one way to a component of {road_node_count_of_other}"
            )
        message += f": {', '.join(hubs)}"
    return message


def _check_hub(network, case) -> str | None:
    travel_profile = case.get("travel_profile")
    # A hub that the pipeline left out, or a connector that it could not find, shows as
    # a route that leaves the hub by another network: two networks meet only at hubs, so
    # the first edge of the route from a hub to the closest node of a network is the
    # hub's connector to that network, when it has one.
    km, hub = _find_closest_node(network, case["origin"], case["hub_kind"])
    if km > 5.0:
        return f"the closest {case['hub_kind']} is {km:.1f} km away"
    names = network.node_modes
    for mode in case["reference"].split():
        if mode == ROAD_NODE_MODE and travel_profile:
            # The code below looks for a route to the closest road node. This node can
            # be closed to trucks while another road of the hub is open to them. So a
            # case with a travel profile checks the roads of the hub instead.
            error = _check_roads_of_hubs(network, case, hub)
            if error:
                return error
            continue
        if mode == "air":
            first_mode = "airport"
            km, end = _find_closest_node(
                network, case["destination"], "airport"
            )
            if km > 5.0:
                return f"the airport of the flight is {km:.1f} km away"
        else:
            first_mode = mode
            _, end = _find_closest_node(network, hub, mode)
        try:
            path = network.get_route(
                hub,
                end,
                output_path=True,
                snap_to_node_modes=_list_snap_to_node_modes(network, case),
                travel_profile=travel_profile,
            )["path"]
        except PathNotFoundError:
            return f"no route to the {mode} network"
        if len(path) < 2 or names[network.node_mode_ids[path[1]]] != first_mode:
            return f"no connector to the {mode} network"
        # A direct flight is the shortest route between two airports: a stop
        # or a road between them is longer
        if mode == "air" and len(path) != 2:
            return "no direct flight to the airport of the case"


def _check_every_sea_lane(network, case) -> str | None:
    # List each segment of the lanes once: the line between two points of a lane that
    # follow each other. The points are rounded as in `accepted_exceptions.csv`.
    segments = set()
    first_edge_ids, destination_ids, _ = network._read_edge_arrays()
    for origin_id in range(len(network.nodes)):
        for destination_id in destination_ids[
            first_edge_ids[origin_id] : first_edge_ids[origin_id + 1]
        ]:
            points = [
                tuple(round(x, 5) for x in point)
                for point in network._get_coordinate_path(
                    [origin_id, destination_id], get_intermediate_nodes=True
                )
            ]
            segments.update(
                tuple(sorted(segment)) for segment in zip(points, points[1:])
            )
    if not segments:
        return "no sea lane"
    latitudes, longitudes = zip(*(end for ends in segments for end in ends))
    # The land mask covers the lanes and one degree around them. A point outside the mask
    # counts as land, so without this border, a lane at the edge would seem to be on land.
    bbox = (
        max(-90, min(latitudes) - 1),
        max(-180, min(longitudes) - 1),
        min(90, max(latitudes) + 1),
        min(180, max(longitudes) + 1),
    )
    try:
        land_mask = download_land_mask(bbox)
    except requests.RequestException as error:
        # An exception would lose the results of the other cases, so this case fails
        return f"the download of a map failed: {error}"
    segments_across_land = {
        segment
        for segment in segments
        if find_land_between(land_mask, *segment)
    }
    segments_across_land -= _find_and_log_accepted_places(
        "every_sea_lane", segments, segments_across_land
    )
    if segments_across_land:
        without_shapes = (
            " (the network has no shapes, so each lane is a straight line "
            "between two nodes)"
            if network.intermediate_nodes is None
            else ""
        )
        list_of_segments = ", ".join(
            f"{start} to {end}" for start, end in sorted(segments_across_land)
        )
        return (
            f"{len(segments_across_land)} of {len(segments)} segments cross "
            f"land{without_shapes}: {list_of_segments}"
        )


# For each kind: the node modes that its routes may use, and its rule. An empty tuple of
# node modes means all the node modes of the network. The points of a case snap to the
# nodes of these node modes (see `validate_network`).
RULES = {
    "road_distances": (("road",), _check_road_distance),
    "crossings": (("road",), _check_crossing),
    "coverage": (("road",), _check_coverage),
    "rail_corridors": (("rail",), _check_rail_corridor),
    "sea_distances": (("port", "sea"), _check_sea_distance),
    "passages": (("sea",), _check_passage),
    "river_ports": (("port", "sea"), _check_river_port),
    "route_lengths": ((), _check_route_length),
    "hubs": ((), _check_hub),
    "every_sea_lane": (("sea",), _check_every_sea_lane),
    "every_hub": ((), _check_roads_of_hubs),
}
# The source of the coverage cases places a few cities in the sea, and a few
# cities are on islands without a road link. Coverage passes when at most this
# share of the cities fails.
MAX_SHARE_OF_FAILED_CITIES = 0.01


# ----------------------------------------------------------------------------
# Cases, and the validation of a network
# ----------------------------------------------------------------------------


@lru_cache(maxsize=1)
def _read_all_cases() -> dict[str, dict]:
    """Return every case of `cases/` by its id. A row is disabled when its id
    starts with `#`. Two cases with the same id raise a ValueError."""
    cases = {}
    for path in sorted(CASES_DIR.glob("*.csv")):
        with open(path, newline="", encoding="utf-8") as file:
            for row in csv.DictReader(file):
                if row["id"].startswith("#"):
                    continue
                if row["id"] in cases:
                    raise ValueError(
                        f"Validation case '{row['id']}' is defined twice; "
                        f"the second time in {path.name}"
                    )
                cases[row["id"]] = {
                    **row,
                    "kind": path.stem,
                    **{
                        end: (
                            (
                                float(row[f"{end}_lat"]),
                                float(row[f"{end}_lon"]),
                            )
                            if row.get(f"{end}_lat")
                            else None
                        )
                        for end in ("origin", "destination")
                    },
                    "tolerance": float(row.get("tolerance") or 0) or None,
                    "reference_back": row.get("reference_back"),
                    "travel_profile": row.get("travel_profile") or None,
                }
    return cases


def load_validation_cases(
    validation: dict, regions: Sequence[str] | None = None
) -> list[dict]:
    """Return the cases that the `VALIDATION` of a pipeline lists (the package
    docstring describes the entries). For a regional pipeline, return the cases of
    each region of `regions`, and no case for a region that has none. Without
    `regions`, return the cases of every region.

    Args:
        validation: The `VALIDATION` dict of a pipeline.
        regions: The regions of the build, for a regional pipeline. None for every
            region.

    Raises:
        ValueError: An entry is neither the id of a case nor the name of a kind. Or the
            name after the colon is no travel profile of scgraph, as in
            `coverage:trucks`.
    """
    entries = validation["cases"]
    if isinstance(entries, dict):  # region -> entries
        entries = [
            entry
            for region, entries_of_region in entries.items()
            if regions is None or region in regions
            for entry in entries_of_region
        ]
    all_cases = _read_all_cases()
    names_of_travel_profiles = [row["name"] for row in TRAVEL_PROFILE_TABLE]
    cases = []
    for entry in entries:
        if isinstance(entry, dict):
            cases.append(dict(entry))
            continue
        kind, _, travel_profile = entry.partition(":")
        if travel_profile and travel_profile not in names_of_travel_profiles:
            raise ValueError(
                f"Unknown travel profile in {entry!r}: expected one of "
                f"{', '.join(names_of_travel_profiles)}"
            )
        if kind in RULES:
            cases += [
                (
                    {
                        **case,
                        "id": f"{case['id']}:{travel_profile}",
                        "travel_profile": travel_profile,
                    }
                    if travel_profile
                    else dict(case)
                )
                for case in all_cases.values()
                if case["kind"] == kind
                and not (travel_profile and case["travel_profile"])
            ]
        elif entry in all_cases:
            cases.append(dict(all_cases[entry]))
        else:
            raise ValueError(f"Unknown validation case or kind: {entry}")
    return cases


def keep_cases_that_can_be_checked(
    cases: Sequence[dict],
    travel_profiles: Sequence[str],
    has_shapes: bool,
    offline: bool | None = None,
) -> list[dict]:
    """Return the built-in cases that can be checked on a network. The function leaves out
    two kinds of cases:

    - The cases of a travel profile that the network does not have. Example: a network
      for cars only does not say which roads are open to trucks, so the cases of a truck
      are left out. The log gives the count of these cases.
    - The case `every_sea_lane`, offline or on a network without the shapes of its edges.
      This case needs maps to download, and the shapes. The function warns, because
      nothing else checks the sea lanes.

    Args:
        cases: The cases, as `load_validation_cases` returns them.
        travel_profiles: The names of the travel profiles of the network.
        has_shapes: Whether the network holds the shapes of its edges.
        offline: True leaves out a case that needs a download. None lets the
            environment variable `SCGRAPH_OFFLINE` decide.
    """
    missing_travel_profiles = {case.get("travel_profile") for case in cases}
    missing_travel_profiles -= {None, *travel_profiles}
    kept = [
        case
        for case in cases
        if case.get("travel_profile") not in missing_travel_profiles
    ]
    if missing_travel_profiles:
        logger.info(
            "%d case(s) left out: the network has no travel profile %s",
            len(cases) - len(kept),
            ", ".join(sorted(missing_travel_profiles)),
        )
    if resolve_offline(offline):
        reason = "it downloads maps. Check the network again, not offline"
    elif not has_shapes:
        reason = (
            "the network has no shapes of its edges. Check the network file that "
            "has them"
        )
    else:
        return kept
    for case in kept:
        if case["kind"] == "every_sea_lane":
            warnings.warn(
                f"The case {case['id']} is not checked: {reason}", stacklevel=3
            )
    return [case for case in kept if case["kind"] != "every_sea_lane"]


def _select_node_modes(
    geograph: "GeoGraph", node_modes: tuple, travel_profile: str | None
) -> "GeoGraph":
    """Return the part of `geograph` that a group of cases needs: the nodes and the edges
    of `node_modes`. Example: the part of a road distance has the roads only, so its
    route cannot take a ship.

    On a geograph of two travel profiles or more, the part depends on `travel_profile`:

    - None: the part has the edges of one travel profile, `car` when the geograph has
      it. The queries of the cases then name no travel profile.
    - A name, such as `truck`: the part has the edges of every travel profile, and each
      query names this one. So the point of a case snaps to a node that a truck may
      leave, and not to a road that is closed to trucks.

    Return `geograph` itself when the part would hold all its nodes and edges.
    """
    names = {name for name in geograph.node_modes if name is not None}
    has_other_node_modes = bool(node_modes) and not names <= set(node_modes)
    travel_profiles = geograph.travel_profiles
    selects_travel_profile = travel_profile is None and len(travel_profiles) > 1
    if not selects_travel_profile and not has_other_node_modes:
        return geograph
    # Every component stays: a case checks the network as the build wrote it.
    # No reduction: each kind of case other than coverage makes a few queries.
    part = geograph.select(
        node_modes=sorted(node_modes) if has_other_node_modes else None,
        min_node_count_of_component=0,
        travel_profiles=(
            [get_default_travel_profile(travel_profiles) or travel_profiles[0]]
            if selects_travel_profile
            else None
        ),
    )
    part.remove_reduction()
    return part


def _normalize_case(case: dict) -> dict:
    """Return a copy of `case` after checking its kind and normalizing its
    points."""
    kind = case.get("kind")
    if kind not in RULES:
        raise ValueError(
            f"Unknown validation case kind {kind!r}: expected one of "
            f"{', '.join(RULES)}"
        )
    if kind in ("every_hub", "every_sea_lane"):
        known_fields = {"id", "kind", "travel_profile", "name", "source"}
        unread_fields = {
            field for field, value in case.items() if value
        } - known_fields
        if unread_fields:
            raise ValueError(
                f"The kind {kind} reads no field {sorted(unread_fields)}. Its "
                f"fields are {', '.join(sorted(known_fields))}"
            )
    normalized = dict(case)
    for end in ("origin", "destination"):
        if end in normalized and normalized[end] is not None:
            normalized[end] = read_query_point(normalized[end], end)
    return normalized


def find_validation_cases_of_metadata(metadata: dict) -> list[dict]:
    """Return the built-in validation cases for the pipeline recorded in
    `metadata`.

    When `metadata` holds a `selection`, the function filters the cases. It
    keeps a case only when its ends lie inside the bbox of the selection. A case
    without ends, such as `every_hub`, checks the whole network. A bbox can cut the road
    between a hub and the rest of the network. The hub would then fail, but the data has
    no fault. So a selection with a bbox omits this case, and the log names it. The
    function also checks that the node modes of the case are in `node_modes`. A kind
    without node modes searches on every node mode, so it stays only when the selection
    kept every node mode.

    Args:
        metadata: The header metadata of a network file or of a `GeoGraph`.

    Returns:
        The matching cases, as `load_validation_cases` returns them.

    Raises:
        ValueError: `metadata` has no `pipeline`.
        ModuleNotFoundError: This version of scgraph does not have the pipeline
            that built the network.
    """
    from scgraph.pipelines import BUILDABLE_NETWORKS

    pipeline_header = metadata.get("pipeline")
    if pipeline_header is None:
        raise ValueError(
            "This network has no pipeline in its metadata: pass `cases` to "
            "validate_network"
        )
    pipeline_name = pipeline_header["name"]
    if pipeline_name not in BUILDABLE_NETWORKS:
        raise ModuleNotFoundError(
            f"No built-in pipeline named {pipeline_name!r}"
        )
    pipeline = importlib.import_module(f"scgraph.pipelines.{pipeline_name}")
    validation = getattr(pipeline, "VALIDATION", None)
    if not validation:
        return []
    cases = load_validation_cases(
        validation, regions=pipeline_header.get("regions")
    )
    selection = metadata.get("selection")
    if selection is None:
        return cases
    node_modes = selection.get("node_modes")
    bbox = selection.get("bbox") or _WHOLE_GLOBE
    ids_of_omitted_cases = []

    def is_selected(case):
        # A kind without node modes searches its routes on every node mode
        case_modes = RULES[case["kind"]][0]
        has_the_modes = node_modes is None or (
            bool(case_modes) and set(case_modes) <= set(node_modes)
        )
        points = [
            read_query_point(case[end], end)
            for end in ("origin", "destination")
            if case.get(end) is not None
        ]
        if not points and selection.get("bbox") is not None and has_the_modes:
            ids_of_omitted_cases.append(case["id"])
            return False
        is_inside_the_bbox = all(
            is_inside_bbox(*point, bbox) for point in points
        )
        return has_the_modes and is_inside_the_bbox

    selected = [case for case in cases if is_selected(case)]
    if ids_of_omitted_cases:
        logger.info(
            "Not checked, because a bbox cut the network: %s",
            ", ".join(ids_of_omitted_cases),
        )
    return selected


def validate_network(
    geograph: "GeoGraph",
    cases: Sequence[dict] | None = None,
    *,
    offline: bool | None = None,
) -> ValidationResult:
    """Check `geograph` against known routes of the real world.

    A case describes one known route. It gives the two ends of the route and a
    reference value from a published source. A case of the kind `every_hub` or
    `every_sea_lane` checks a property of the whole network instead. When `cases` is
    None, the function loads the built-in cases of the pipeline recorded in
    `geograph.metadata`. For a derived network file, it keeps only the cases inside
    that derivation.

    Each case is a dict with `id`, `kind`, `origin`, `destination` and the
    fields that its rule reads (such as `reference`). Non-air `hubs` cases do
    not need `destination`. Each end is a `{"latitude": ..., "longitude": ...}`
    mapping or a `(latitude, longitude)` pair. `tolerance` is optional (a share
    such as 0.05).

        Kind              Node modes  The case passes when
        ----------------  ----------  -------------------------------------------------
        road_distances    road        The route is within 10 % of the driving distance
                                      (or within `tolerance`), in each direction. The
                                      two directions are within 5 % of each other.
                                      Optional `reference_back` gives the return value.
        crossings         road        Each end is within 5 km of a road, and a road
                                      route joins the two ends.
        coverage          road        The city is within 5 km of a road, and a road
                                      route joins it to the main city of its landmass.
                                      Up to 1 % of the cities may fail, for each
                                      travel profile.
        rail_corridors    rail        Each end is within 10 km of a track. The route is
                                      at most 10 % longer and at most 20 % shorter than
                                      the published length.
        sea_distances     port, sea   The water route is within 10 % of the published
                                      distance, or within 30 km of it.
        passages          sea         The route enters or avoids the box (`box_south`,
                                      `box_west`, `box_north`, `box_east`) of `passage`,
                                      as `reference` ("enters" or "avoids") states.
        river_ports       port, sea   The port has a node within 5 km. Its water route
                                      to the sea is at most 1.8 times the straight line.
        route_lengths     all         The route is within `tolerance` of `reference`
                                      (5 % when `tolerance` is omitted).
        hubs              all         A hub of `hub_kind` is within 5 km. For each
                                      network in `reference` (such as `"road rail sea"`),
                                      the route from the hub to that network takes the
                                      connector of the hub to it. For `"air"`, the route
                                      is a direct flight to the airport of the case.
                                      With a `travel_profile`, `"road"` means more: the
                                      hub passes the rule of `every_hub`, below. To
                                      check the round trip of a car, write
                                      `travel_profile="car"`.
        every_hub         all         A trip by road can leave each hub and come back (the
                                      rule is below).
        every_sea_lane    sea         No lane crosses land more than 3 km from water (the
                                      rule is below).

    **The kind `every_hub`.** A hub is a port, an airport or a rail terminal. A road
    connector is an edge that joins a hub to a road. The rule checks each hub that has a
    road connector.

    A component of roads is a part of the roads where a trip can go from any place to any
    other place and come back. A hub passes when its component has two road nodes or more,
    and is larger than each other component that roads join to it, even in one direction:

    | The hub | Its component of roads | Result |
    |---|---|---|
    | A trip can go from the hub to the main roads, and come back | The main roads | Passes |
    | A one-way road goes from the hub to the main roads, and no road comes back | A few roads, joined to a larger component | Fails |
    | Its connectors are all closed to the travel profile. Example: a port that only motorways reach, for a bike | No road | Fails |
    | It is on a small island without a bridge | All the roads of the island. No road joins them to another component | Passes |
    | A road is missing in the data, and the roads of the hub are cut from the main roads | The same as on an island | Passes: the rule does not find this fault |

    **The kind `every_sea_lane`.** A sea lane that crosses an island gives a distance that
    is too short. So the rule looks for land on each segment of a lane, the straight line
    between two points of the lane that follow each other. Only land more than 3 km from
    water counts, because the maps and the lanes have errors of a few km along a coast.

    The check needs two things:

    - Three maps of Natural Earth, which it downloads (7.5 MB). For the lanes of the
      world, it takes about 30 s and 600 MB of memory.
    - The shapes of the edges, which are the points of a lane between two nodes. Without
      them, a lane is a straight line between its two nodes. This line can cross an
      island that the lane goes around.

    | The case comes from | Offline | `geograph` has no shapes |
    |---|---|---|
    | The built-in cases | Left out with a warning, and not counted in the result | The same |
    | `cases` | Fails, as when a download fails | Checked on the straight lines |

    **The accepted exceptions.** `every_hub` and `every_sea_lane` check every place of the
    network. One place that fails would stop a network release, so the table
    `steps/accepted_exceptions.csv` lists the places that may fail. Its column `reason` says
    why:

    - The network is correct there. Example: a lane takes the Cape Cod Canal, which the maps
      do not show.
    - The fault is known. Example: no road goes to the airport of Kansai for a car.

    The function logs the names of the places that it accepts. When a place of the table is
    in the network and does not fail, it logs a warning, because the row may be too old.
    Remove the row only when the place fails for no travel profile. The kind `hubs` does not
    read this table.

    A case of the kind `every_hub` or `every_sea_lane` has no `origin` and no `reference`.
    A field that its rule does not read raises an error, because this field would have no
    effect. In a case of another kind, a field that no built-in case has, such as the
    misspelt `tolerence`, gives a warning.

    The points of a case snap to the nodes of the node modes of its kind. A road
    distance uses road nodes, and a hub uses any node. The default snapping rule
    of a query does not apply.

    A travel profile is the rules of one kind of traffic, such as `car` or `truck`: it
    says which roads are open. On a network of two travel profiles or more, a case runs on
    the travel profile that its optional field `travel_profile` names. A case without this
    field runs on `car` when the network has it, or on the first travel profile of the
    network. The built-in cases of a travel profile that the network does not have are not
    checked.

    Args:
        geograph: The geograph of a built or derived network, or any `GeoGraph`
            when `cases` is given. The function checks each kind of case on a
            part of `geograph` (`GeoGraph.select`). It clears the cached
            shortest path trees of `geograph`, and other caches such as its
            snapping index may grow.
        cases: The cases to check, or None to use the built-in cases of the
            pipeline recorded in `geograph.metadata`.
        offline: True downloads nothing. False downloads, also when the environment
            variable `SCGRAPH_OFFLINE` is set. None follows this variable.

    Returns:
        A `ValidationResult` with the counts, the checked `cases`, and one
        record (`id`, `kind`, `error`) for each failed case. A failed case
        raises no error. Read `is_success` on the result.

    Raises:
        ValueError: `cases` is None and `geograph` has no pipeline in its
            metadata, comes from `select()`, uses a custom pipeline, or has no
            matching built-in case. Also raised for an unknown `kind`, an
            out-of-range coordinate, a `travel_profile` that the network does not
            have, or a field that the kind `every_hub` or `every_sea_lane` does not read.
        TypeError: `origin` or `destination` of a case has the wrong type, or
            `offline` is neither a bool nor None.
    """
    if cases is None:
        metadata = getattr(geograph, "metadata", None) or {}
        selection = metadata.get("selection")
        if selection is not None and "parent_content_sha256" not in selection:
            raise ValueError(
                "This geograph is a part from select(): pass `cases` to "
                "validate_network"
            )
        try:
            resolved_cases = find_validation_cases_of_metadata(metadata)
        except ModuleNotFoundError as error:
            pipeline_name = metadata["pipeline"]["name"]
            raise ValueError(
                f"Pipeline '{pipeline_name}' is not a pipeline of scgraph: "
                "pass `cases` to validate_network"
            ) from error
        named_modes = {mode for mode in geograph.node_modes if mode is not None}
        if named_modes:
            resolved_cases = [
                case
                for case in resolved_cases
                if set(RULES[case["kind"]][0]) <= named_modes
            ]
        resolved_cases = keep_cases_that_can_be_checked(
            resolved_cases,
            geograph.travel_profiles,
            geograph.intermediate_nodes is not None,
            offline,
        )
        if not resolved_cases:
            pipeline_header = metadata["pipeline"]
            details = []
            if pipeline_header.get("regions") is not None:
                details.append(f"regions={pipeline_header['regions']}")
            if selection is not None:
                details.append(f"selection={selection}")
            detail = f" ({', '.join(details)})" if details else ""
            raise ValueError(
                f"Pipeline '{pipeline_header['name']}' has no built-in "
                f"validation cases for this network{detail}: "
                "pass `cases` to validate_network"
            )
    else:
        resolved_cases = list(cases)
    result = ValidationResult(total=len(resolved_cases), cases=resolved_cases)
    normalized_cases = [_normalize_case(case) for case in resolved_cases]
    known_fields = {
        field for case in _read_all_cases().values() for field in case
    }
    unknown_fields = {
        field for case in resolved_cases for field in case
    } - known_fields
    if unknown_fields:
        warnings.warn(
            f"No rule reads the fields {sorted(unknown_fields)} of the cases",
            stacklevel=2,
        )

    def modes_and_travel_profile_of(case):
        return RULES[case["kind"]][0], case.get("travel_profile") or ""

    # The cities of one landmass follow each other: see the coverage rule
    ordered_cases = sorted(
        normalized_cases, key=lambda case: case.get("landmass") or ""
    )
    for (node_modes, travel_profile), cases_on_part in groupby(
        sorted(ordered_cases, key=modes_and_travel_profile_of),
        key=modes_and_travel_profile_of,
    ):
        part = None  # the previous part is released before the next selection
        part = _select_node_modes(geograph, node_modes, travel_profile or None)
        cases_on_part = list(cases_on_part)
        # A network can have the travel profile `truck` and no road that is open to
        # trucks. A query for a truck then raises an error, and the check would stop.
        # So the loop below makes each of these cases fail instead.
        profile_id = part._find_travel_profile_id_of_query(
            travel_profile or None
        )
        has_open_edge = (
            profile_id is None
            or 1 in part._read_edge_is_open_to_travel_profile(profile_id)
        )
        failures = []
        main_city_of_the_kept_tree = None
        for case in cases_on_part:
            # All the cities of a landmass have the same main city. Its shortest
            # path tree is computed once and serves them all. The tree of the
            # previous landmass is dropped first: on a world network, one tree
            # takes about 150 MB.
            if (
                case["kind"] == "coverage"
                and case["destination"] != main_city_of_the_kept_tree
            ):
                part.reset_cache(["shortest_path_trees"])
                main_city_of_the_kept_tree = case["destination"]
            if not has_open_edge:
                reason = (
                    f"no edge is open to the travel profile {travel_profile}"
                )
            elif case["kind"] == "every_sea_lane" and resolve_offline(offline):
                reason = "the check is offline, and its maps need a download"
            else:
                reason = RULES[case["kind"]][1](part, case)
            if reason:
                failures.append(
                    {"id": case["id"], "kind": case["kind"], "error": reason}
                )
        # A few cities may fail (MAX_SHARE_OF_FAILED_CITIES says why). Their count is
        # compared with the count of all the cities of this travel profile.
        cities = sum(case["kind"] == "coverage" for case in cases_on_part)
        cities_failed = sum(
            failure["kind"] == "coverage" for failure in failures
        )
        if cities_failed <= MAX_SHARE_OF_FAILED_CITIES * cities:
            failures = [f for f in failures if f["kind"] != "coverage"]
        part.reset_cache(["shortest_path_trees"])
        for failure in failures:
            logger.warning("Case %(id)s (%(kind)s) fails: %(error)s", failure)
        result.failures += failures
    result.failed = len(result.failures)
    result.passed = result.total - result.failed
    return result
