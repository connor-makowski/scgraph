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

from scgraph.geometry.coordinates import read_query_point
from scgraph.geometry.distances import haversine
from scgraph.infrastructure.files import is_offline
from scgraph.network_assembly.network_joining import HUB_NODE_MODES
from scgraph.network_assembly.network_selection import is_inside_bbox
from scgraph.network_model.node_modes import ROAD_NODE_MODE
from scgraph.network_model.travel_profile_access import (
    get_default_travel_profile,
)
from scgraph.pipelines.steps.step2_land_mask import download_land_mask
from scgraph.pipelines.steps.step2_sea_lane_corrections import find_crossing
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


def _find_groups_of_roads_at_hubs(
    network, travel_profile: str | None
) -> dict[int, tuple[int, int, int]]:
    """Return, for the node id of each hub that has a road connector, the group of
    roads of the hub: `(count of road nodes, count of road nodes of the largest other
    group, group id)`. A connector counts even if it is closed to `travel_profile`.

    The groups are the strongly connected components of the roads and of the road
    connectors that `travel_profile` may take: in one group, a trip can go from any
    node to any other node and back. The other groups are those that roads join to the
    group of the hub, in any direction and through any count of groups. The second value
    is 0 when there is none, as on an island.
    """
    node_modes = network.node_modes
    node_mode_ids = network.node_mode_ids
    # The node modes of the two ends of a road, or of a road connector. A flight
    # joins two hubs, so it is not here.
    ends_of_roads = {
        (a, b)
        for a, name in enumerate(node_modes)
        for b, other_name in enumerate(node_modes)
        if ROAD_NODE_MODE in (name, other_name)
        and {name, other_name} <= {ROAD_NODE_MODE, *HUB_NODE_MODES}
    }

    def list_ends_of_edges(values, node_first_edge_ids, destination_ids):
        # The values of the two end nodes of each edge
        edge_counts = map(sub, node_first_edge_ids[1:], node_first_edge_ids)
        return zip(
            chain.from_iterable(map(repeat, values, edge_counts)),
            map(values.__getitem__, destination_ids),
        )

    edges = network._read_edge_arrays()[:2]
    is_edge_kept = bytes(
        map(
            ends_of_roads.__contains__,
            list_ends_of_edges(node_mode_ids, *edges),
        )
    )
    is_road = [
        node_modes[mode_id] == ROAD_NODE_MODE for mode_id in node_mode_ids
    ]
    node_ids = range(len(node_mode_ids))
    hub_ids = {
        node_id
        for ends in compress(list_ends_of_edges(node_ids, *edges), is_edge_kept)
        for node_id in ends
        if not is_road[node_id]
    }
    travel_profile_id = network._find_travel_profile_id_of_query(travel_profile)
    if travel_profile_id is not None:
        is_open = network._read_edge_is_open_to_travel_profile(
            travel_profile_id
        )
        is_edge_kept = bytes(map(and_, is_edge_kept, is_open))
    roads = build_graph_of_flagged_edges(*edges, is_edge_kept)
    group_ids, _ = find_strongly_connected_components(*roads)
    road_node_counts = Counter(compress(group_ids, is_road))
    joined_ids = defaultdict(set)
    for a, b in list_ends_of_edges(group_ids, *roads):
        if a != b:
            joined_ids[a].add(b)
            joined_ids[b].add(a)

    @cache
    def count_road_nodes_of_largest_other_group(group_id):
        seen, to_visit = {group_id}, [group_id]
        while to_visit:
            new_ids = joined_ids[to_visit.pop()] - seen
            seen |= new_ids
            to_visit += new_ids
        return max((road_node_counts[i] for i in seen - {group_id}), default=0)

    groups = {}
    for hub_id in sorted(hub_ids):
        group_id = group_ids[hub_id]
        count_of_other = count_road_nodes_of_largest_other_group(group_id)
        groups[hub_id] = (road_node_counts[group_id], count_of_other, group_id)
    return groups


def read_accepted_exceptions(case_id: str) -> dict[tuple, str]:
    """Return the places where a case of the whole network accepts what its rule finds,
    from the table `accepted_exceptions.csv`: `{place: name}`. A place is a tuple of
    points `(latitude, longitude)`: the point of a hub, or the two ends of a segment in
    ascending order. The column `source` says why the place is accepted: the network is
    correct there, or it has a known fault."""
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
            if row["case"] == case_id
        }


def _find_accepted_places(case_id, places, faults, travel_profile=None) -> set:
    """Return the places of `faults` that the table of the exceptions accepts, and log
    their names. `places` holds each place of the network that the rule of the case
    judged. Log a warning for a place of the table that is in the network and has no
    fault for `travel_profile`. Another travel profile can still have the fault.
    """
    names = read_accepted_exceptions(case_id)
    accepted = names.keys() & faults
    case = f"{case_id} for {travel_profile}" if travel_profile else case_id
    if accepted:
        logger.info("%s accepts %s", case, sorted(map(names.get, accepted)))
    for place in (names.keys() & places) - accepted:
        logger.warning("%s finds no fault at %s", case, names[place])
    return accepted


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
        km, _ = _find_closest_node(network, case[end])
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
    km, _ = _find_closest_node(network, case["origin"])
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
    # The check of the hub at `point`, or of every hub without `point`
    groups = _find_groups_of_roads_at_hubs(network, case.get("travel_profile"))
    hub_ids = [i for i in groups if point in (None, network.nodes[i])]
    if not hub_ids:
        return "no connector to the road network"
    # The place of each hub, as in the table of the accepted exceptions
    place_of_hub = {
        i: (tuple(round(x, 5) for x in network.nodes[i]),) for i in hub_ids
    }
    # A group of one road node or less has no round trip
    failed = [i for i in hub_ids if groups[i][0] <= max(1, groups[i][1])]
    accepted = set()
    if point is None:
        accepted = _find_accepted_places(
            "every_hub",
            place_of_hub.values(),
            map(place_of_hub.get, failed),
            case.get("travel_profile")
            or next(iter(network.travel_profiles), None),
        )
    places = defaultdict(list)  # the hubs to report, by group of roads
    for hub_id in failed:
        if place_of_hub[hub_id] not in accepted:
            mode = network.node_modes[network.node_mode_ids[hub_id]]
            latitude, longitude = network.nodes[hub_id]
            # A hub without a connector in both directions is alone in its group
            group = groups[hub_id] if groups[hub_id][0] else (0, 0, 0)
            places[group].append(f"{mode} at ({latitude:.4f}, {longitude:.4f})")
    if not places:
        return None
    reported = sum(map(len, places.values()))
    message = (
        f"{reported} of {len(hub_ids)} hubs have no round trip by road to the "
        "largest group of roads around them"
    )
    if accepted:
        message += f", and {len(failed) - reported} more with a known fault"
    for (count, count_of_other, _), places_of_group in sorted(places.items()):
        message += (
            f"\n- group of {count} road node(s)"
            if count
            else "\n- no connector open in both directions"
        )
        if count_of_other:
            message += f", joined one way to a group of {count_of_other}"
        message += f": {', '.join(places_of_group)}"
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
            # The closest road node can be closed to the travel profile, so a
            # route to that node does not tell whether the hub has a road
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


def _check_sea_lanes(network, case) -> str | None:
    if is_offline():
        return "the maps of Natural Earth need a download: SCGRAPH_OFFLINE is 1"
    # The segments of an edge join its two nodes, through its shape points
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
    # One degree around the lanes. A lane outside the mask would be on land.
    land_mask = download_land_mask(
        (
            max(-90, min(latitudes) - 1),
            max(-180, min(longitudes) - 1),
            min(90, max(latitudes) + 1),
            min(180, max(longitudes) + 1),
        )
    )
    crossings = {
        segment for segment in segments if find_crossing(land_mask, *segment)
    }
    crossings -= _find_accepted_places("every_sea_lane", segments, crossings)
    if crossings:
        return (
            f"{len(crossings)} of {len(segments)} segments cross land: "
            f"{', '.join(f'{start} to {end}' for start, end in sorted(crossings))}"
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
    "sea_lanes": (("sea",), _check_sea_lanes),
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
        ValueError: An entry is neither the id of a case nor the name of a kind, or
            the travel profile after the colon is not one of scgraph.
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
    offline: bool = False,
) -> list[dict]:
    """Return the built-in cases that can be checked on a network. A case that names a
    travel profile needs a network with this travel profile: the log gives the count of
    the cases left out. A case of the kind `sea_lanes` needs a download, and the shapes of
    the edges: the function warns when it leaves out such a case.

    Args:
        cases: The cases, as `load_validation_cases` returns them.
        travel_profiles: The travel profiles of the network.
        has_shapes: Whether the network holds the shapes of its edges.
        offline: True forbids a download, as `SCGRAPH_OFFLINE=1` does.
    """
    left_out = {case.get("travel_profile") for case in cases}
    left_out -= {None, *travel_profiles}
    kept = [
        case for case in cases if case.get("travel_profile") not in left_out
    ]
    if left_out:
        logger.info(
            "%d case(s) left out: the network has no travel profile %s",
            len(cases) - len(kept),
            ", ".join(sorted(left_out)),
        )
    if offline or is_offline():
        reason = "it downloads maps. Check the network again, not offline"
    elif not has_shapes:
        reason = (
            "the network has no shapes of its edges. Check the network file that "
            "has them"
        )
    else:
        return kept
    for case in kept:
        if case["kind"] == "sea_lanes":
            warnings.warn(
                f"The case {case['id']} is not checked: {reason}", stacklevel=3
            )
    return [case for case in kept if case["kind"] != "sea_lanes"]


def _select_node_modes(
    geograph: "GeoGraph", node_modes: tuple, travel_profile: str | None
) -> "GeoGraph":
    """Return the part of `geograph` with the nodes and edges of `node_modes` only.
    Without `travel_profile`, the part has the edges of one travel profile when
    `geograph` has two or more (see `validate_network`). With it, the part has the
    edges of all of them, and each query names `travel_profile`: its points then snap
    to the nodes that this travel profile may leave. Return `geograph` itself when
    the part would hold all its nodes and edges."""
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
    if kind == "every_hub":
        fields = {key for key, value in case.items() if value}
        fields -= {"id", "kind", "travel_profile", "name", "source"}
        if fields:
            raise ValueError(
                f"The kind every_hub reads no field {sorted(fields)}"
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
    without ends checks the whole network, so a selection with a bbox omits it. It
    also checks that the node modes of the case are in `node_modes`. A kind
    without node modes searches on every node mode, so it stays only when the
    selection kept every node mode.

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
        if not points:  # a bbox cuts roads, so it can cut a hub from them
            return has_the_modes and selection.get("bbox") is None
        is_inside_the_bbox = all(
            is_inside_bbox(*point, bbox) for point in points
        )
        return has_the_modes and is_inside_the_bbox

    return [case for case in cases if is_selected(case)]


def validate_network(
    geograph: "GeoGraph", cases: Sequence[dict] | None = None
) -> ValidationResult:
    """Check `geograph` against known routes of the real world.

    A case describes one known route. It gives the two ends of the route and a
    reference value from a published source. A case of the kind `every_hub` or
    `sea_lanes` checks a property of the whole network instead. When `cases` is None,
    the function loads the built-in cases of the pipeline recorded in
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
                                      With `travel_profile`, `"road"` means that the
                                      hub passes the rule of `every_hub`.
        every_hub         all         Each hub with a road connector has a round trip by
                                      road to the largest group of roads around it,
                                      except the accepted exceptions.
        sea_lanes         sea         No lane crosses land more than 3 km from water,
                                      except the accepted exceptions. The rule reads no
                                      `origin` and no `destination`.

    A group of roads is a part of the roads where a trip can go from any place to any
    other place and come back. A hub passes the rule of `every_hub` when its group has two
    road nodes or more, and is larger than each other group that roads join to it, even in
    one direction. A small island passes, because no road joins it to another group. A hub
    whose connectors are all closed to the travel profile fails. An example is a port that
    only motorways reach, for a bike. A case of this kind has no `origin` and no
    `reference`: a field that the rule does not read raises an error.

    The table `steps/accepted_exceptions.csv` lists the accepted exceptions of these two
    kinds. A row is a correct place, such as a canal that the maps do not show, or a known
    fault: a truck cannot reach the airport of Kansai by road. The column `source` says
    which. The function logs the names of the exceptions that it uses. It logs a warning
    when the network has the place of a row without a fault for the travel profile of the
    case. The row is no longer needed when no travel profile has the fault.

    The kind `sea_lanes` downloads three maps of Natural Earth (7.5 MB). For the lanes of
    the world, it takes about 30 s and 600 MB of memory. It also needs the shapes of the
    edges. Without them, a lane is a straight line between two nodes, and this line can
    cross land. When `SCGRAPH_OFFLINE` is 1, or when `geograph` has no shapes, the function
    leaves out the built-in case of this kind, and warns. The result does not count it.

    The points of a case snap to the nodes of the node modes of its kind. A road
    distance uses road nodes, and a hub uses any node. The default snapping rule
    of a query does not apply. On a network of two travel profiles or more, a case
    runs on the travel profile that its optional field `travel_profile` names. A
    case without this field runs on `car` when the network has it, or on the first
    travel profile of the network. The built-in cases of a travel profile that the
    network does not have are not checked.

    Args:
        geograph: The geograph of a built or derived network, or any `GeoGraph`
            when `cases` is given. The function checks each kind of case on a
            part of `geograph` (`GeoGraph.select`). It clears the cached
            shortest path trees of `geograph`, and other caches such as its
            snapping index may grow.
        cases: The cases to check, or None to use the built-in cases of the
            pipeline recorded in `geograph.metadata`.

    Returns:
        A `ValidationResult` with the counts, the checked `cases`, and one
        record (`id`, `kind`, `error`) for each failed case. A failed case
        raises no error. Read `is_success` on the result.

    Raises:
        ValueError: `cases` is None and `geograph` has no pipeline in its
            metadata, comes from `select()`, uses a custom pipeline, or has no
            matching built-in case. Also raised for an unknown `kind`, an
            out-of-range coordinate, a `travel_profile` that the network does not
            have, or a field that the kind `every_hub` does not read.
        TypeError: `origin` or `destination` of a case has the wrong type.
        requests.RequestException: The download of a map fails.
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
        # A query raises an error when no edge is open to its travel profile. Here,
        # each case fails.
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
            reason = (
                RULES[case["kind"]][1](part, case)
                if has_open_edge
                else f"no edge is open to the travel profile {travel_profile}"
            )
            if reason:
                failures.append(
                    {"id": case["id"], "kind": case["kind"], "error": reason}
                )
        # Coverage is judged on all the cities of a travel profile together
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
