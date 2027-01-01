"""The queries of a `GeoGraph`: routes between points, their legs and weights, and matrices.

This module is internal. `GeoGraphUtils` and `GeoGraphDistanceCalculations` are mixins of
release 3.6.0. `GeoGraphRouting` is the mixin of `GeoGraph` that answers `get_route`,
`get_pareto_routes`, `get_weight_matrix` and `get_weight_matrices`.
"""

from scgraph.geometry.distances import (
    haversine,
    distance_converter,
    cheap_ruler,
    check_units,
    get_units_per_km,
    earth_radius,
    radians_per_degree,
)
from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.network_model import array_views
from bisect import bisect_left, bisect_right
import difflib
import inspect
import logging
import numbers
import operator
import warnings
import types
from array import array
from functools import partial, reduce
from operator import add, le
from decimal import ROUND_FLOOR, Context
from math import cos, inf, isfinite
from typing import TYPE_CHECKING, Literal, NamedTuple
from collections.abc import Callable, Iterator, Sequence
from scgraph.search.errors import PathNotFoundError
from scgraph.search.graph_utils import (
    BUILTIN_WEIGHT_ONLY_ALGORITHMS,
    check_search_result_has_weight,
    list_graph_algorithms,
    supports_weight_only,
)
from scgraph.snapping.node_snapping import get_connected_node_distances
from scgraph.geometry.coordinates import read_query_point
from scgraph.network_assembly.network_joining import (
    HUB_NODE_MODES,
    MAX_KM_OF_LAND_CONNECTOR,
)
from scgraph.network_model.node_modes import ROAD_NODE_MODE
from scgraph.network_model.turn_restrictions import (
    find_nodes_of_junction,
    has_turn_restrictions,
)

try:
    from scgraph.cpp import (
        find_pareto_paths_gap_by_gap,
        find_pareto_paths_on_reduction,
    )
except ImportError:
    from scgraph.search.kept_node_graph import find_pareto_paths_on_reduction
    from scgraph.search.pareto_gaps import find_pareto_paths_gap_by_gap

if TYPE_CHECKING:  # Only for annotations.
    from scgraph.search.graph_backend import Graph

logger = logging.getLogger(__name__)

# `get_pareto_routes` warns when it returns more routes than this count without
# `max_routes`. A result of this size takes hundreds of MB on a released network.
_MAX_ROUTE_COUNT_WITHOUT_WARNING = 1000

# The values of `output_coordinate_path`
_COORDINATE_PATH_FORMATS = (
    "list_of_tuples",
    "list_of_lists",
    "list_of_lists_long_first",
    "list_of_dicts",
)

# What to write in place of each keyword of the route query that release 4.0
# renamed. The query ignores a keyword that it does not take. It must not ignore
# one of these: a caller of release 3.6.0 would get a result in another unit or of
# another form, without an error.
_REPLACEMENT_OF_EACH_RENAMED_KEYWORD = {
    "origin_node": "origin",
    "destination_node": "destination",
    "output_units": "output_length_units",
    "length_only": "weight_only, and read the weight in result['metric_weights']",
    "node_addition_type": "origin_snap_type",
    "destination_node_addition_type": "destination_snap_type",
    "node_addition_circuity": "snap_circuity",
    "node_addition_lat_lon_bound": "snap_lat_lon_bound",
    "auto_lat_lon_bound_max": "max_auto_snap_lat_lon_bound",
}


def _add_path_weights(
    weights: array | memoryview, edge_ids: list[int]
) -> float:
    # The weight of a path: the weights of its edges, added one after the other
    # in the order of the path, as a search adds them. sum() of floats rounds
    # otherwise since Python 3.12.
    return reduce(add, map(weights.__getitem__, edge_ids), 0.0)


def _remove_loops(
    node_ids: list[int], edge_ids: list[int]
) -> tuple[list[int], list[int]]:
    """Return the path without its loops. A "loop" is the part of a path between two
    visits of one node: a detour that brings nothing.

    Example: the path through the nodes 0, 1, 2, 1, 3 visits node 1 twice. The result
    has the nodes 0, 1, 3, and the ids of the edges 0-1 and 1-3."""
    index_of_last_visit = {
        node_id: index for index, node_id in enumerate(node_ids)
    }
    # An index in `node_ids`. At each node, go on from the last visit of this node
    index = index_of_last_visit[node_ids[0]]
    kept_node_ids, kept_edge_ids = [node_ids[index]], []
    while index + 1 < len(node_ids):
        kept_edge_ids.append(edge_ids[index])
        index = index_of_last_visit[node_ids[index + 1]]
        kept_node_ids.append(node_ids[index])
    return kept_node_ids, kept_edge_ids


def _cut_legs(edges: list[dict]) -> list[dict]:
    """Cut the edges of a path into legs, and give each leg its length and its
    weights. A "leg" is a part of a route on one edge mode: consecutive edges
    whose classes have the same edge mode.

    Example, a path of four edges: a road of 2 km, two railways of 1 km and 90 km,
    and a road of 2 km. Its legs are a road leg of 2 km, a rail leg of 91 km and a
    road leg of 2 km: the two road legs stay two legs.

    Args:
        edges: The dict of each edge, in the order of the path (see
            `GeoGraph.get_path_edges`).

    Returns:
        One dict for each leg: its `edge_mode`, its `length`, its weights
        `metric_weights` by metric name, its lengths by class `class_lengths`
        and its node ids `path`. When the edges have the key `speed_limit_in_km_per_hour`,
        the leg also has `length_with_known_speed_limit`: the length of its edges
        whose `speed_limit_in_km_per_hour` is not None. For example, a leg has an edge of 10
        km at 90 km/h and an edge of 4 km with no known speed limit. Its `length` is 14, and
        its `length_with_known_speed_limit` is 10. A leg starts at the node where the leg
        before it ends.
    """
    legs = []
    for edge in edges:
        if not legs or legs[-1]["edge_mode"] != edge["edge_mode"]:
            legs.append(
                {
                    "edge_mode": edge["edge_mode"],
                    "length": 0.0,
                    "metric_weights": dict.fromkeys(
                        edge["metric_weights"], 0.0
                    ),
                    "class_lengths": {},
                    "path": [edge["origin_id"]],
                }
            )
            if "speed_limit_in_km_per_hour" in edge:
                legs[-1]["length_with_known_speed_limit"] = 0.0
        leg = legs[-1]
        leg["length"] += edge["length"]
        for name, weight in edge["metric_weights"].items():
            leg["metric_weights"][name] += weight
        class_lengths = leg["class_lengths"]
        class_lengths[edge["edge_class"]] = (
            class_lengths.get(edge["edge_class"], 0.0) + edge["length"]
        )
        if edge.get("speed_limit_in_km_per_hour"):
            leg["length_with_known_speed_limit"] += edge["length"]
        leg["path"].append(edge["destination_id"])
    return legs


def _check_coordinate_path_format(output_coordinate_path: str) -> None:
    """Raise a ValueError when `output_coordinate_path` is not one of the formats.
    A query calls this check first, because its search can take minutes."""
    if output_coordinate_path not in _COORDINATE_PATH_FORMATS:
        raise ValueError(
            "output_coordinate_path must be one of "
            f"{', '.join(map(repr, _COORDINATE_PATH_FORMATS))}: got "
            f"{output_coordinate_path!r}"
        )


def _join_coordinate_paths_of_legs(
    legs: list[dict],
) -> list[tuple[float, float]]:
    """Return the coordinate path of a route: the points of its legs, one leg after
    the other. A leg starts at the point where the leg before it ends, and the
    result holds this point once. The result holds the tuples of the legs, not
    new ones."""
    coordinate_path = list(legs[0]["coordinate_path"])
    for leg in legs[1:]:
        coordinate_path += leg["coordinate_path"][1:]
    return coordinate_path


def get_lat_lon_bound_between_pts(
    origin: dict[str, float] | Sequence[float],
    destination: dict[str, float] | Sequence[float],
) -> float:
    """
    Function:

    - Calculate a rough bounding latitude and longitude difference given two points
    - This is the haversine distance divided by 111, which is roughly the number of kilometers per degree of latitude and longitude at the equator

    Required Arguments:

    - `origin`:
        - Type: tuple | list | dict
        - What: The origin, as a point of `GeoGraph.get_route`
    - `destination`:
        - Type: tuple | list | dict
        - What: The destination, as a point of `GeoGraph.get_route`
    """
    return (
        haversine(
            read_query_point(origin, "origin"),
            read_query_point(destination, "destination"),
            units="km",
        )
        / 111
    )


class _SnappedPoint(NamedTuple):
    """A point of a weight matrix, with the node that it snaps to."""

    # The latitude and the longitude of the point
    coordinates: list[float]
    # Cosine of the point's latitude, for the longitude bound in `_get_direct_km`
    cos_latitude: float
    # The node where a route from the point starts
    node_id: int
    # The nodes where a route to the point may end: `node_id` alone, or the
    # nodes of its junction on a network with turn restrictions
    node_ids_of_junction: list[int]
    # The straight-line distance in km between the point and `node_id`, without
    # circuity
    off_graph_km: float


class _OutputMetric(NamedTuple):
    """One metric evaluated along the routes of a weight matrix."""

    name: str
    weights: array | memoryview | None
    length_unit_factor: float
    # Weight of 1 straight-line km off the network, after `off_graph_circuity`
    # and unit conversion
    off_graph_weight_per_straight_km: float


def _is_direct_route(
    direct_distance: float,
    origin_snap_distance: float,
    destination_snap_distance: float,
) -> bool:
    """Return True when the straight line between two query points is not
    longer than the shorter off-graph access leg (ARCHITECTURE.md, section 3).

    A route also takes the straight line in a second case, which this function does
    not test: the two points snap to the same node. Each caller compares the two nodes
    itself. Example: the node is 5 km north of one point and 5 km east of the other.
    The way through the node has 10 km, and the straight line has 7.1 km.
    """
    return direct_distance <= (
        origin_snap_distance
        if origin_snap_distance < destination_snap_distance
        else destination_snap_distance
    )


def _find_direct_pairs(
    snapped_origins: list[_SnappedPoint],
    snapped_destinations: list[_SnappedPoint],
) -> Iterator[tuple[int, int, float]]:
    """Yield `(origin_index, destination_index, direct_km)` for every pair of
    points where `get_route` takes the direct straight line instead of the
    network.

    The function yields the pairs one by one and keeps no list of them. In the worst
    case, all the points snap to one node, and every pair is direct. A list of every
    pair would then take more memory than the matrix of the weights."""
    ordered_destinations = sorted(
        enumerate(snapped_destinations),
        key=lambda item: item[1].coordinates[0],
    )
    sorted_latitudes = [
        destination.coordinates[0] for _, destination in ordered_destinations
    ]
    destination_indexes_by_node_id: dict[int, list[int]] = {}
    for destination_index, destination in enumerate(snapped_destinations):
        destination_indexes_by_node_id.setdefault(
            destination.node_id, []
        ).append(destination_index)
    for origin_index, origin in enumerate(snapped_origins):
        origin_latitude, origin_longitude = origin.coordinates
        origin_off_graph_km = origin.off_graph_km
        # The origin and these destinations snap to the same node. The way through this
        # node is never shorter than the straight line, so every pair is direct.
        for destination_index in destination_indexes_by_node_id.get(
            origin.node_id, ()
        ):
            direct_km = haversine(
                origin.coordinates,
                snapped_destinations[destination_index].coordinates,
            )
            yield origin_index, destination_index, direct_km
        # A meridian arc is over 111 km per degree, so only destinations inside
        # this latitude band can be within `origin_off_graph_km`.
        latitude_bound = origin_off_graph_km / 111.0 + 1e-12
        first = bisect_left(sorted_latitudes, origin_latitude - latitude_bound)
        last = bisect_right(sorted_latitudes, origin_latitude + latitude_bound)
        for destination_index, destination in ordered_destinations[first:last]:
            if destination.node_id == origin.node_id:
                continue  # the loop above already gave this pair
            shorter_off_graph_km = (
                origin_off_graph_km
                if origin_off_graph_km < destination.off_graph_km
                else destination.off_graph_km
            )
            destination_latitude, destination_longitude = (
                destination.coordinates
            )
            if (
                abs(origin_latitude - destination_latitude) * 111.0
                > shorter_off_graph_km
            ):
                continue
            # On a sphere of radius 6371 km, great-circle distance is at least
            # (2 * 6371 / 180) * min(cos(lat1), cos(lat2)) * dlon > 70 * min_cos * dlon.
            longitude_difference = abs(origin_longitude - destination_longitude)
            if longitude_difference > 180.0:
                longitude_difference = 360.0 - longitude_difference
            smaller_cos_latitude = (
                origin.cos_latitude
                if origin.cos_latitude < destination.cos_latitude
                else destination.cos_latitude
            )
            if (
                smaller_cos_latitude * longitude_difference * 70.0
                > shorter_off_graph_km
            ):
                continue
            direct_km = haversine(origin.coordinates, destination.coordinates)
            if _is_direct_route(
                direct_km, origin_off_graph_km, destination.off_graph_km
            ):
                yield origin_index, destination_index, direct_km


class GeoGraphUtils:
    def _format_coordinates(
        self,
        coordinate_path: list[tuple[float, float]],
        output_format: str = "list_of_tuples",
    ) -> list:
        """
        Function:

        - Return `coordinate_path` itself for 'list_of_tuples', and a new list of new points for another format

        Arguments:

        - `coordinate_path`
            - Type: list of tuples
            - What: The points of a route or of a leg, each as (latitude, longitude)
        - `output_format`
            - Type: str
            - What: The format to return the coordinates in
            - Options:
                - 'list_of_tuples': A list of tuples with the first value being latitude and the second being longitude
                - 'list_of_lists': A list of lists with the first value being latitude and the second being longitude
                - 'list_of_lists_long_first': A list of lists with the first value being longitude and the second being latitude
                - 'list_of_dicts': A list of dictionaries with keys 'latitude' and 'longitude'
            - Default: 'list_of_tuples'

        """
        if output_format == "list_of_tuples":
            return coordinate_path
        if output_format == "list_of_lists":
            return list(map(list, coordinate_path))
        if output_format == "list_of_lists_long_first":
            return [[i[1], i[0]] for i in coordinate_path]
        return [{"latitude": i[0], "longitude": i[1]} for i in coordinate_path]

    def _get_points_of_nodes(
        self, node_ids: list[int]
    ) -> list[tuple[float, float]]:
        """Return the point of each node of `node_ids`, in a new list."""
        nodes = self.nodes
        if isinstance(nodes, array_views.NodePoints):
            return nodes.take(node_ids)
        return [nodes[node_id] for node_id in node_ids]

    def _get_coordinate_path(
        self, path: list[int], get_intermediate_nodes: bool = False
    ) -> list[tuple[float, float]]:
        """
        Function:

        - Return a new list of the points of a path, each as a tuple (latitude, longitude), in the order they are visited

        Required Arguments:

        - `path`
            - Type: list
            - What: A list of node ids in the order they are visited

        Optional Arguments:

        - `get_intermediate_nodes`
            - Type: bool
            - What: If True, returns the intermediate nodes in the path (if they exist for each edge)
            - Default: False
        """
        coordinate_path = self._get_points_of_nodes(path)
        if get_intermediate_nodes:
            return array_views.get_coordinate_path(
                self.intermediate_nodes, path, coordinate_path
            )
        return coordinate_path

    def get_path_weight(
        self,
        path_result: dict,
        off_graph_circuity: float | None = None,
        output_length_units: str = "km",
        *,
        metric: str | None = None,
        travel_profile: str | None = None,
    ) -> float:
        """
        Function:

        - Compute the weight of a route in a metric, from the `path` and the `coordinate_path` of a result of `get_route`. A length is in `output_length_units`. A weight in another metric stays in the unit of its metric
        - With `metric`, compute the weight of the route in this metric: `geograph.get_path_weight(result, metric="hours")`

        - This allows computing the weight of a route optimized for one metric
          (e.g., time) using a different geograph's weights (e.g., distance),
          including the two off-graph legs using this geograph's
          circuity.

        Required Arguments:

        - `path_result`
            - Type: dict
            - What: The output from `get_route` called with `output_path=True`
            - Must contain both a `path` key (list of on-graph node ids) and a
              `coordinate_path` key (list of (latitude, longitude) pairs). So
              the `output_coordinate_path` of `get_route` must be
              'list_of_tuples' or 'list_of_lists'

        Optional Arguments:

        - `off_graph_circuity`
            - Type: int | float | None
            - What: The factor that multiplies the straight-line length of
              each off-graph leg in the returned lengths and weights. An
              off-graph leg joins a query point to the node where the route
              enters or leaves the network. It must be a finite number of 0 or more
            - Default: None (the `default_off_graph_circuity` of the geograph)

        - `output_length_units`
            - Type: str
            - What: The unit of a returned length: 'km', 'm', 'mi' or 'ft'. A weight in another metric stays in the unit of its metric
            - Default: 'km'

        - `metric`
            - Type: str
            - What: The name of a metric of `metrics`. The result is the weight
              in this metric of the edges of the route, plus the weight of the two
              off-graph legs: their km times `off_graph_circuity` times the
              weight of 1 km of an off-graph leg in the metric
            - Note: The weight in a metric other than 'length' is not converted
              to `output_length_units`. An unknown name raises a ValueError
            - Note: With a metric other than `length`, the result is the weight
              of the route in this metric, not a length. `get_route`
              returns both: `length` and `metric_weights`
            - Default: None (the `default_metric` of the geograph, which is
              'length' unless a loader or the caller set it)

        - `travel_profile`
            - Type: str | None
            - What: The name of a travel profile of `travel_profiles`, as in
              `get_route`. An edge of the route that this profile may not take
              has the weight infinity
            - Default: None (the `travel_profile` of `path_result`, or the
              name in its `travel_profiles`, which a route of
              `get_pareto_routes` gives. When it has neither, the travel profile
              of the metric, else the `default_travel_profile` of the geograph)

        Returns:

        - The weight of the route in the metric: a length in
          `output_length_units`, or a weight in the unit of another metric
        """
        if travel_profile is None:
            travel_profile = path_result.get(
                "travel_profile", path_result.get("travel_profiles", [None])[0]
            )
        return self._get_path_weight(
            path_result,
            off_graph_circuity,
            output_length_units,
            metric,
            self._find_travel_profile_id_of_query(travel_profile, metric),
        )

    def _get_path_weight(
        self,
        path_result: dict,
        off_graph_circuity: float | None,
        output_length_units: str,
        metric: str | None,
        travel_profile_id: int | None,
    ) -> float:
        # The weight of `get_path_weight`, for the travel profile of
        # `travel_profile_id` that `_find_travel_profile_id_of_query` found
        off_graph_circuity = self._get_off_graph_circuity(off_graph_circuity)
        if metric is None:
            metric = self.default_metric
        path = path_result.get("path")
        coordinate_path = path_result.get("coordinate_path")
        if not (path is not None):
            raise ValueError(
                "path_result must contain a 'path' key; call get_route with output_path=True"
            )
        if not (coordinate_path is not None):
            raise ValueError("path_result must contain a 'coordinate_path' key")

        origin = coordinate_path[0]
        destination = coordinate_path[-1]

        off_graph_km = off_graph_circuity * self._get_off_graph_km(
            path, origin, destination
        )
        record = self._read_metric(metric, travel_profile_id=travel_profile_id)
        weight = (
            self._get_graph_object(metric, travel_profile_id).get_path_weight(
                path
            )
            + off_graph_km * record.off_graph_weight_per_km
        )
        return record.convert_weight(weight, output_length_units)

    def validate(
        self,
        check_symmetry: bool = True,
        check_connected: bool = True,
    ) -> None:
        return self.graph_object.validate(
            check_symmetry=check_symmetry,
            check_connected=check_connected,
        )


class GeoGraphDistanceCalculations:
    def haversine(
        self,
        origin_id: int,
        destination_id: int,
    ) -> float:
        """
        Function:

        - Calculate the haversine distance between two points on the Earth, in the units of the GeoGraph (`geograph_units`).
        - Passed as `heuristic_fn` to `get_route` with `algorithm_fn='a_star'`, the same bound is computed natively (C++ build) from a cache of the node coordinates, rebuilt when nodes are added or removed.

        Required Arguments:

        - `origin_id`
            - Type: int
            - What: The id of the origin node in the graph
        - `destination_id`
            - Type: int
            - What: The id of the destination node in the graph

        Optional Arguments:

        - None
        """
        return haversine(
            origin=self.nodes[origin_id],
            destination=self.nodes[destination_id],
            units=self.geograph_units,
            circuity=1,
        )

    def cheap_ruler(
        self,
        origin_id: int,
        destination_id: int,
    ) -> float:
        """
        Function:

        - Calculate the distance between two points on the Earth using the cheap ruler algorithm.
        - This is based off of Mapbox's cheap ruler algorithm which is a fast approximation of the haversine distance
        - It has modifications to support distances across the antimeridian
        - The distance is in the units of the GeoGraph (`geograph_units`).
        - Over thousands of kilometers, it can exceed the haversine distance. `a_star` can then return a route that is not the shortest. `haversine` has no such limit.

        Required Arguments:

        - `origin_id`
            - Type: int
            - What: The id of the origin node in the graph
        - `destination_id`
            - Type: int
            - What: The id of the destination node in the graph

        Optional Arguments:

        - None
        """
        return cheap_ruler(
            origin=self.nodes[origin_id],
            destination=self.nodes[destination_id],
            units=self.geograph_units,
            # Use a circuity factor of 0.95 to account for the fact that cheap_ruler can overestimate distances
            circuity=0.9,
        )


class GeoGraphRouting:
    """The queries of a `GeoGraph`: routes between points, their legs and weights, and matrices."""

    def _get_node_radians(self) -> tuple[array, array]:
        if self._node_radians is None:
            self._node_radians = (
                array(
                    "d", (radians_per_degree * node[0] for node in self.nodes)
                ),
                array(
                    "d", (radians_per_degree * node[1] for node in self.nodes)
                ),
            )
        return self._node_radians

    def _get_metric_weights_of_route(
        self,
        path: list[int],
        edge_ids: list[int],
        origin: Sequence[float],
        destination: Sequence[float],
        off_graph_circuity: float,
        travel_profile_id: int | None,
    ) -> dict[str, float]:
        """Return the weight of a route in each metric other than `length`: the
        weight of each edge of `path`, plus the off-graph legs from the points
        `origin` and `destination` of the query. `edge_ids` gives the id of each
        edge of `path`. The weight of an off-graph leg is its km, times
        `off_graph_circuity`, times `off_graph_weight_per_km` of the metric."""
        off_graph_km = off_graph_circuity * self._get_off_graph_km(
            path, origin, destination
        )
        return {
            name: _add_path_weights(metric_record.weights, edge_ids)
            + off_graph_km * metric_record.off_graph_weight_per_km
            for name, metric_record in self._read_metrics_for_travel_profile(
                travel_profile_id
            ).items()
            if name != "length"
        }

    def _get_off_graph_km(
        self,
        path: list[int],
        origin: Sequence[float],
        destination: Sequence[float],
    ) -> float:
        # The km of the off-graph legs of a route, without circuity
        return sum(
            km for _, km in self._list_off_graph_legs(path, origin, destination)
        )

    def _list_off_graph_legs(
        self,
        path: list[int],
        origin: Sequence[float],
        destination: Sequence[float],
    ) -> list[tuple[list, float]]:
        """Return the points and the km, without circuity, of each off-graph leg
        of a route. A route with an edge has two: from `origin` to the first node
        of `path`, and from its last node to `destination`. A route without an
        edge has one, through the node of its path if it has one. The legs and
        the weights of a route read their km here."""
        if len(path) > 1:
            first_point, last_point = self._get_points_of_nodes(
                [path[0], path[-1]]
            )
            off_graph_paths = [
                [origin, first_point],
                [last_point, destination],
            ]
        else:
            off_graph_paths = [
                [origin, *self._get_points_of_nodes(path), destination]
            ]
        return [
            (
                points,
                sum(
                    haversine(start, end)
                    for start, end in zip(points, points[1:])
                ),
            )
            for points in off_graph_paths
        ]

    def _get_legs(
        self,
        path: list[int],
        edge_ids: list[int],
        origin: Sequence[float],
        destination: Sequence[float],
        off_graph_circuity: float,
        get_intermediate_nodes: bool,
        travel_profile_id: int | None,
    ) -> tuple[list[dict], list[dict]]:
        """Return the legs and the transfers of a route, as `get_route`
        describes them. `_cut_legs` makes the legs on the network from the edges of
        `path`, whose ids are `edge_ids`. An off-graph leg joins each point of the
        query to its node (`_get_off_graph_legs`). The lengths are in the units of
        the geograph, and each coordinate path is a list of (latitude, longitude).
        `_format_leg` then gives a leg the units and the format that the query asks
        for."""
        edges = self._iter_edge_dicts(
            zip(path, edge_ids), travel_profile_id=travel_profile_id
        )
        legs = _cut_legs(list(edges))
        transfers = self._get_transfers(legs)
        for leg in legs:
            leg["coordinate_path"] = self._get_coordinate_path(
                leg.pop("path"), get_intermediate_nodes=get_intermediate_nodes
            )
        off_graph_legs = self._get_off_graph_legs(
            path, origin, destination, off_graph_circuity, travel_profile_id
        )
        # A vehicle of the travel profile drives the road legs and the off-graph
        # legs. A train, a ship or a plane carries the other legs.
        if travel_profile_id is not None:
            travel_profile = self.travel_profiles[travel_profile_id]
            for leg in legs + off_graph_legs:
                if leg["edge_mode"] in ("road", None, "off_graph"):
                    leg["travel_profile"] = travel_profile
        return [off_graph_legs[0], *legs, *off_graph_legs[1:]], transfers

    def _get_transfers(self, legs: list[dict]) -> list[dict]:
        """Return the transfers of a route: each node where a leg on the network
        ends and the next one starts. `legs` are the legs of `_cut_legs`, which
        still have the node ids of their `path`."""
        transfers = []
        node_mode_ids = self.node_mode_ids
        for leg in legs[1:]:
            node_id = leg["path"][0]
            node_mode = self.node_mode_table[node_mode_ids[node_id]]
            transfers.append(
                {"node_id": node_id, "node_mode": node_mode.get("name")}
            )
        return transfers

    def _get_off_graph_legs(
        self,
        path: list[int],
        origin: Sequence[float],
        destination: Sequence[float],
        off_graph_circuity: float,
        travel_profile_id: int | None,
    ) -> list[dict]:
        """Return the off-graph legs of a route (`_list_off_graph_legs`), with
        the keys of a leg of `_cut_legs` and a `coordinate_path` in place of
        `path`. An off-graph leg has the weight that
        `_get_metric_weights_of_route` gives it in the weights of the route."""
        units_per_km = get_units_per_km(self.geograph_units)
        records = self._read_metrics_for_travel_profile(travel_profile_id)
        off_graph_legs = []
        for points, km in self._list_off_graph_legs(path, origin, destination):
            off_graph_km = off_graph_circuity * km
            off_graph_legs.append(
                {
                    "edge_mode": "off_graph",
                    "length": off_graph_km * units_per_km,
                    "metric_weights": {
                        name: off_graph_km
                        * metric_record.off_graph_weight_per_km
                        for name, metric_record in records.items()
                        if name != "length"
                    },
                    "class_lengths": {},
                    "coordinate_path": points,
                }
            )
            if self.has_speed_limits:
                # No road joins a point to its node, so nothing gives a speed limit
                off_graph_legs[-1]["length_with_known_speed_limit"] = 0.0
        return off_graph_legs

    def _format_leg(
        self, leg: dict, output_length_units: str, output_coordinate_path: str
    ) -> None:
        """Give a leg of `_get_legs` the form that a query asks for: its lengths in
        `output_length_units`, and its coordinate path in the format
        `output_coordinate_path`. Its `metric_weights` get its length. The leg
        is changed in place."""
        # A leg has the second length only on a geograph with speed limits
        for length_key in {"length", "length_with_known_speed_limit"} & set(
            leg
        ):
            leg[length_key] = distance_converter(
                leg[length_key],
                input_units=self.geograph_units,
                output_units=output_length_units,
            )
        leg["class_lengths"] = {
            name: distance_converter(
                length,
                input_units=self.geograph_units,
                output_units=output_length_units,
            )
            for name, length in leg["class_lengths"].items()
        }
        leg["coordinate_path"] = self._format_coordinates(
            coordinate_path=leg["coordinate_path"],
            output_format=output_coordinate_path,
        )
        leg["metric_weights"] = {
            "length": leg["length"],
            **leg["metric_weights"],
        }

    def get_route(
        self,
        origin: dict[str, float] | Sequence[float],
        destination: dict[str, float] | Sequence[float],
        *,
        output_length_units: str = "km",
        algorithm_fn: str | Callable = "bidirectional_buckets",
        algorithm_kwargs: dict | None = None,
        off_graph_circuity: float | None = None,
        origin_snap_type: str = "closest",
        destination_snap_type: str = "closest",
        snap_circuity: float | None = None,
        output_coordinate_path: str = "list_of_tuples",
        output_path: bool = False,
        snap_lat_lon_bound: float | Literal["auto"] = "auto",
        max_auto_snap_lat_lon_bound: float = 2,
        get_intermediate_nodes: bool | None = None,
        metric: str | None = None,
        snap_to_node_modes: list[str] | None = None,
        output_legs: bool = False,
        weight_only: bool = False,
        travel_profile: str | None = None,
        **kwargs,
    ) -> dict:
        """
        Function:

        - Find the shortest route between two points. A route is the way through the network from the origin to the destination, with its length and its weights. `path` lists the node ids of the route
        - Before the search, scgraph connects each point to one or more nearby nodes, with a straight leg: this step is snapping. The parameters `origin_snap_type`, `destination_snap_type`, `snap_circuity`, `snap_lat_lon_bound`, `max_auto_snap_lat_lon_bound` and `snap_to_node_modes` set it
        - On a geograph of two travel profiles or more, a route takes only the edges that its travel profile may take (`travel_profile`)
        - The route is the straight line between the two points, without a node of the network, in two cases. `path` is then empty:
            - The straight line is not longer than the line from one of the points to its closest node
            - The two points snap to the same node. The way through this node is never shorter than the straight line

        - Return a dictionary that describes the route, with the keys:
            - `path`: With `output_path=True`, the list of the node ids of the route, in the order that the route visits them
            - `coordinate_path`: The list of the points of the route, in the order that the route visits them, in the format of `output_coordinate_path`. By default, each point is a tuple (latitude, longitude)
            - `length`: The length of the route, in `output_length_units`
            - `travel_profile`: The name of the travel profile of the route, on a geograph of two travel profiles or more only
            - `metric_weights`: A dictionary `{name: weight}` with the weight of the route in each metric of `metrics`. The weight of a route in a metric is the sum of the weights of its edges and of its two off-graph legs. `metric_weights["length"]` is `length`. The weight in another metric is in the unit of this metric
            - `legs`: With `output_legs=True`, the legs of the route in their order. A leg is a part of the route on one mode, as a dictionary `{"edge_mode", "length", "metric_weights", "class_lengths", "coordinate_path"}`. On a geograph of two travel profiles or more, a leg of the mode 'road', 'off_graph' or None also has `travel_profile`: the name of the travel profile of the route
                - `edge_mode` is the edge mode of the edges of the leg (see `class_table` in the docstring of the `GeoGraph` constructor). A new leg starts where this edge mode changes. The edges of a geograph without classes make one leg of the mode None
                - The first and the last leg are the off-graph legs, of the mode 'off_graph'
                - An off-graph leg is the straight line from the origin to the first node of the route, or from the last node of the route to the destination
                - A route without an edge is one leg of the mode 'off_graph'
                - `length` and `metric_weights` are the length and the weights of the leg, as those of the route. The length of the route is the sum of the lengths of its legs, and so is each weight of `metric_weights`
                - `class_lengths` is a dictionary `{class name: length}`: the length of the leg on each class of edges, in `output_length_units`. It is empty for an off-graph leg
                - `length_with_known_speed_limit` is the length of the leg on the edges with a known speed limit, in `output_length_units`. A leg has this key only when `has_speed_limits` is True. It tells how far to trust the hours of `create_hours_metric` with a `share_of_speed_limit`. For a leg of 100 km where it is 80, the limits give the hours of 80 km. The speeds that you gave to `create_hours_metric` decide the hours of the other 20 km
                - `coordinate_path` holds the points of the leg, in the format of `output_coordinate_path`
            - `edge_modes`: With `output_legs=True`, the edge modes of the route, each one once, in the order in which the route first takes them. EG: `["road", "air"]` for a truck, then a plane, then a truck
                - The edge mode of an edge is its kind of transport: `road`, `rail`, `sea` or `air`. A ferry that carries trucks has the edge mode `road`, because the truck stays the vehicle of the trip
                - EG: `"air" not in route["edge_modes"]` is True for a route without a flight
                - For the order of the whole trip, read the `edge_mode` of each leg in `legs`
                - The off-graph legs have no edge, so `off_graph` is not in the list. The list is empty when the origin and the destination snap to the same node. None stands for the edges without an edge mode: the list is `[None]` when the geograph has no classes
            - `transfers`: With `output_legs=True`, a list of dictionaries `{"node_id", "node_mode"}`
                - Each dictionary gives a node where the route goes from a leg of one edge mode to a leg of another
                - It also gives the node mode of this node, such as road, sea or port (see `node_modes`)
                - The two nodes where an off-graph leg meets the network are not transfers

         Required Arguments:

        - `origin`
            - Type: tuple | list | dict, of int | float
            - What: A point: a pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees
        - `destination`
            - Type: tuple | list | dict, of int | float
            - What: A point: a pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees

        Optional Arguments:

        - `output_length_units`
            - Type: str
            - What: The units in which to return the length of the route
            - Default: 'km'
            - Options:
                - 'km': Kilometers
                - 'm': Meters
                - 'mi': Miles
                - 'ft': Feet
        - `algorithm_fn`
            - Type: str | callable
            - What: The algorithm to use for shortest path calculation. Can be a string name of a method on the underlying Graph object, or any callable.
            - A function of `@Graph.algorithm`, passed by itself or by the name that `name=` gives it, gets the graph of the metric as `self`. It searches the reduced graph.
            - Another callable gets the keyword arguments `origin_id`, `destination_id` and `graph`. `graph` holds the edges of the graph that is not reduced: `graph[u]` is a dict {node id: weight}.
            - A callable returns a dict with `path`, the list of the node ids of the route, and `weight`, the sum of the weights of its edges.
            - Default: 'bidirectional_buckets'
            - Options:
                - 'bidirectional_buckets' -> GraphAlgorithms.bidirectional_buckets
                    - Bidirectional Dijkstra with buckets (Dial's algorithm); default algorithm for GeoGraphs, very fast for sparse spatial networks
                - 'dijkstra' -> GraphAlgorithms.dijkstra
                    - Standard Dijkstra's algorithm; general purpose for non-negative edge weights
                - 'bidirectional_dijkstra' -> GraphAlgorithms.bidirectional_dijkstra
                    - Bidirectional Dijkstra's algorithm; searches from both origin and destination simultaneously
                - 'dijkstra_buckets' -> GraphAlgorithms.dijkstra_buckets
                    - Dijkstra with buckets (Dial's algorithm); efficient for non-negative weights
                - 'dijkstra_negative' -> GraphAlgorithms.dijkstra_negative
                    - Modified Dijkstra supporting negative edge weights; detects negative cycles
                - 'a_star' -> GraphAlgorithms.a_star
                    - A* algorithm; requires a heuristic_fn passed via algorithm_kwargs for speedup
                - 'bellman_ford' -> GraphAlgorithms.bellman_ford
                    - Bellman-Ford algorithm; supports negative weights but slower than dijkstra
                - 'bmssp' -> GraphAlgorithms.bmssp
                    - BMSSP algorithm (Bounded Multi-Source Shortest Path)
                    - Note: Requires the extra bmssp: `pip install "scgraph[bmssp]"`
                - 'cached_shortest_path' -> GraphAlgorithms.cached_shortest_path
                    - Computes and caches the full shortest path tree from the origin on the first call;
                      subsequent calls from the same origin node are near-instant
                    - Only the origin graph node is cached (not the off-graph origin point)
                    - Note: Requires that both origin_snap_type and destination_snap_type are 'closest'
                - 'contraction_hierarchy' -> GraphAlgorithms.contraction_hierarchy
                    - Bidirectional Dijkstra on a preprocessed Contraction Hierarchy graph
                    - Uses one-time preprocessing per metric via `create_contraction_hierarchy()`
                      (called automatically on first use if not already configured)
                    - Very fast for arbitrary origin-destination queries on large graphs
                    - Note: Requires that both origin_snap_type and destination_snap_type are 'closest'
                - 'tnr' -> TNRGraph.search
                    - Transit Node Routing; extremely fast for global queries on large graphs
                    - Uses one-time preprocessing per metric via `create_tnr_hierarchy()`
                      (called automatically on first use if not already configured)
                    - Note: Requires that both origin_snap_type and destination_snap_type are 'closest'
                - Any callable that accepts:
                    - `graph`: The graph (list[dict[int, int | float]]) to perform the shortest path on
                    - `origin_id`: The id of the origin node
                    - `destination_id`: The id of the destination node
                    - `**algorithm_kwargs`: Additional keyword arguments
        - `algorithm_kwargs`
            - Type: dict
            - What: Additional keyword arguments to pass to the algorithm function assuming it accepts them
        - `off_graph_circuity`
            - Type: int | float | None
            - What: The factor that multiplies the straight-line length of each off-graph leg in the returned lengths and weights. An off-graph leg joins a query point to the node where the route enters or leaves the network. It must be a finite number of 0 or more
            - Default: None (the `default_off_graph_circuity` of the geograph)
            - Notes:
                - A circuity is a factor that multiplies the straight-line distance of an off-graph leg
                - During the search, `snap_circuity` multiplies the straight legs of snapping, to choose the nodes where the route enters and leaves the network
                - With 0, the returned length and weights omit the off-graph legs
        - `origin_snap_type`
            - Type: str
            - What: The nodes that snapping connects the origin to. The search then starts at one of them
            - Default: 'closest'
            - Options:
                - 'closest' (deprecated alias: 'kdclosest'): the closest node
                - 'quadrant' (deprecated alias: 'kdquadrant'): the closest node in each quadrant around the point (north-east, north-west, south-east, south-west), so up to 4 nodes
                - 'all': every node within `snap_lat_lon_bound` degrees of the point, or the closest node if there is none
        - `destination_snap_type`
            - Type: str
            - What: The nodes that snapping connects the destination to, with the options of `origin_snap_type`. The search then ends at one of them
            - Default: 'closest'
        - `snap_circuity`
            - Type: int | float | None
            - What: The factor that multiplies each straight leg of snapping, in the search only. A high factor makes the route enter the network near the point. It must be a finite number above 0
            - Default: None (the `default_snap_circuity` of the geograph)
            - Notes:
                - EG: With 4, a straight leg of 10 km weighs 40 km in the search. In a sea network, the route then enters the sea lanes near the point, not at a far node
                - The factor changes only the choice of the nodes, when a point has several candidate nodes (`origin_snap_type` or `destination_snap_type` is 'quadrant' or 'all'). The reported `length` uses `off_graph_circuity`
        - `output_coordinate_path`
            - Type: str
            - What: The format of each coordinate path, of the route and of its legs
            - Default: 'list_of_tuples'
            - Options:
                - 'list_of_tuples': A list of tuples with the first value being latitude and the second being longitude. The route and its legs share the tuples, so this format takes the least memory
                - 'list_of_dicts': A list of dictionaries with keys 'latitude' and 'longitude'
                - 'list_of_lists': A list of lists with the first value being latitude and the second being longitude
                - 'list_of_lists_long_first': A list of lists with the first value being longitude and the second being latitude
        - `output_path`
            - Type: bool
            - What: Whether to output `path`, the list of the node ids of the route (for debugging and other advanced uses)
            - Default: False
        - `snap_lat_lon_bound`
            - Type: int | float | Literal["auto"]
            - What: The half side of the box around a point, in degrees of latitude and of longitude, in which snapping of the type 'all' takes the nodes
            - Default: 'auto'
            - Notes:
                - Only `origin_snap_type='all'` and `destination_snap_type='all'` read it. The origin and the destination get the same box size
                - With 'auto', the half side is the distance between the two points in km, divided by 111 km for each degree, plus 1 %. `max_auto_snap_lat_lon_bound` limits it
                - EG: For two points 333 km apart, 'auto' gives a box of 333 / 111 * 1.01 = 3.03 degrees, cut to 2 degrees by default
        - `max_auto_snap_lat_lon_bound`
            - Type: int | float
            - What: The largest half side of the box that `snap_lat_lon_bound='auto'` gives, in degrees
            - Default: 2
        - `get_intermediate_nodes`
            - Type: bool
            - What: If True, `coordinate_path` holds the shape of each edge of the route (if it exists)
            - Default: self.default_get_intermediate_nodes
        - `metric`
            - Type: str
            - What: The name of the metric to minimise, a name of `metrics`: the route is the one with the smallest weight in this metric. `length` in the result stays the length of the route
            - Default: None (the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it)
            - Notes:
                - EG: `geograph.get_route(origin, destination, metric="hours")`
                - The search runs on `get_graph_object(metric, travel_profile)`. An unknown name raises a ValueError
                - When no route by the metric joins the two points, the PathNotFoundError names the metric: an edge that is closed in the metric cannot be taken
                - With `algorithm_fn='a_star'`, the bound of `geograph.haversine` or of `geograph.cheap_ruler` is a length: the geograph multiplies it by the smallest weight of 1 km of an edge in the metric. Another `heuristic_fn` is used as it is: it must give a lower bound of the weight in the metric between two nodes
                - The weight of an off-graph leg is its km times the weight of 1 km in the metric (`off_graph_weight_per_km` in `metric_table`), with `snap_circuity` during pathfinding and with `off_graph_circuity` in the reported weights
        - `snap_to_node_modes`
            - Type: list of str | None
            - What: The names of the node modes (see `node_modes`) that the origin and the destination may snap to: each one is connected only to nodes of these node modes, for every snap type
            - Default: None (the road nodes when the geograph has a node of the node mode `road`, and the nodes that `add_coord_node` added without `node_mode`; every node otherwise)
            - Notes:
                - EG: `geograph.get_route(origin, destination, snap_to_node_modes=["road"])` starts and ends the route on a road, also when a railway or a sea lane is closer
                - An empty list, a name that is not in `node_modes`, or node modes that no node has, raise a ValueError
                - The first query that snaps to a node mode builds the snapping index of its nodes. The geograph keeps it until its nodes change
                - With None, the call gives a `UserWarning` when a port, an airport or a rail terminal is closer to one of the points than the end of its off-graph leg, by more than 20 km. The warning gives the value to write here. With `weight_only=True`, the call does not check this
        - `output_legs`
            - Type: bool
            - What: Whether to output the legs of the route, its edge modes and its transfers, under the keys `legs`, `edge_modes` and `transfers` described above
            - Default: False
        - `weight_only`
            - Type: bool
            - What: If True, only returns the weight of the route in the metric of the search: `{"metric_weights": {metric: weight}}`. With `output_path` or `output_legs`, it raises a ValueError
            - Default: False
        - `travel_profile`
            - Type: str | None
            - What: The name of a travel profile of `travel_profiles`, such as "car" or "foot". The route takes only the edges that this profile may take in their direction. Each point snaps to a node with an edge that leaves it and is open to the travel profile
            - Default: None (the travel profile of the metric, see `create_metric`, else the `default_travel_profile` of the geograph, which is "car" after the load of a network with this travel profile)
            - Notes:
                - On a geograph of two travel profiles or more, None raises a ValueError that lists the travel profiles when `default_travel_profile` is None. An unknown name raises the same error
                - On a geograph of one travel profile, None and the name of this profile give the same route. On a geograph without travel profiles, only None is accepted
                - An open edge keeps its weight in each metric. So the route has the weight of the route on `select(travel_profiles=[travel_profile])`, when the two networks have the same components
                - The first query of a travel profile builds what its queries read. `prepare(travel_profiles=[...])` builds it before
        - `**kwargs`
            - Additional keyword arguments. A keyword that release 4.0 renamed raises a `TypeError` that gives the new name (`MIGRATING.md` lists them). The call ignores the others, and gives a `DeprecationWarning` that names each one. Release 5.0 will raise a `TypeError` for them.
            - When a keyword is close to the name of a parameter, the warning also names this parameter.
        """
        if kwargs:
            for name in kwargs:
                if name in _REPLACEMENT_OF_EACH_RENAMED_KEYWORD:
                    raise TypeError(
                        f"Release 4.0 renamed the keyword {name!r}: write "
                        f"{_REPLACEMENT_OF_EACH_RENAMED_KEYWORD[name]}"
                    )
                # A keyword close to a parameter name is most likely a typo of it
                close_names = difflib.get_close_matches(
                    name,
                    inspect.signature(self.get_route).parameters,
                    n=1,
                )
                hint = (
                    f" Did you mean {close_names[0]!r}?" if close_names else ""
                )
                warn_deprecated(
                    f"The keyword `{name}`",
                    instead="get_route ignores it. Release 5.0 will "
                    f"raise a TypeError for it.{hint}",
                )
        _check_coordinate_path_format(output_coordinate_path)
        if get_intermediate_nodes is None:
            get_intermediate_nodes = self.default_get_intermediate_nodes
        off_graph_circuity = self._get_off_graph_circuity(off_graph_circuity)
        if snap_circuity is None:
            snap_circuity = self.default_snap_circuity
        # A factor of 0 would make every straight leg weigh 0, and every route
        # the straight line between the two points.
        if not 0 < snap_circuity < inf:
            raise ValueError(
                "snap_circuity must be above 0 and finite, not "
                f"{snap_circuity!r}"
            )
        algorithm_kwargs = dict(algorithm_kwargs) if algorithm_kwargs else None
        if metric is None:
            metric = self.default_metric
        if weight_only and (output_path or output_legs):
            raise ValueError(
                "weight_only=True returns no path: it cannot be used with "
                f"{'output_path' if output_path else 'output_legs'}=True"
            )
        if (
            algorithm_kwargs
            and algorithm_kwargs.get("weight_only")
            and not weight_only
        ):
            # The search would give no path, and the result needs one
            raise ValueError(
                "algorithm_kwargs cannot hold weight_only=True: pass "
                "weight_only=True to get_route"
            )
        # The graph whose weights are those of the metric
        travel_profile_id = self._find_travel_profile_id_of_query(
            travel_profile, metric
        )
        graph_object = self._get_graph_object(metric, travel_profile_id)
        search_function = self._build_search_function(
            algorithm_fn,
            algorithm_kwargs,
            graph_object,
            metric,
            travel_profile_id,
        )
        if origin_snap_type != "closest":
            origin_snap_type = self._get_snap_type(
                origin_snap_type, "origin_snap_type"
            )
        if destination_snap_type != "closest":
            destination_snap_type = self._get_snap_type(
                destination_snap_type, "destination_snap_type"
            )
        snap_index = self._get_or_create_travel_profile_network(
            travel_profile_id
        ).snap_indexes.get_index(self, snap_to_node_modes)
        # Parse origin and destination before any snap or bound calculation
        origin_coordinates = read_query_point(origin, "origin")
        destination_coordinates = read_query_point(destination, "destination")
        units = self.geograph_units
        # The straight distance between origin and destination, times the snap circuity
        direct_length = haversine(
            origin_coordinates,
            destination_coordinates,
            circuity=snap_circuity,
            units=units,
        )
        # The ratio that turns a length times the snap circuity into the reported length
        circuity_ratio = off_graph_circuity / snap_circuity
        debug_enabled = logger.isEnabledFor(logging.DEBUG)
        use_single_node_int = (
            origin_snap_type == "closest"
            and destination_snap_type == "closest"
            and isinstance(algorithm_fn, str)
            and algorithm_fn in BUILTIN_WEIGHT_ONLY_ALGORITHMS
            and not has_turn_restrictions(self)
        )
        if use_single_node_int:
            nodes = self.nodes
            origin_node_id = snap_index.closest_idx(origin_coordinates)
            destination_node_id = snap_index.closest_idx(
                destination_coordinates
            )
            origin_distance = haversine(
                origin_coordinates,
                nodes[origin_node_id],
                circuity=snap_circuity,
                units=units,
            )
            destination_distance = haversine(
                destination_coordinates,
                nodes[destination_node_id],
                circuity=snap_circuity,
                units=units,
            )
            # When the two points snap to the same node, the way through this node is never
            # shorter than the straight line
            is_direct = (
                origin_node_id == destination_node_id
                or _is_direct_route(
                    direct_length, origin_distance, destination_distance
                )
            )
            if metric != "length":
                off_graph_weight_per_unit = self._read_metric(
                    metric, travel_profile_id=travel_profile_id
                ).off_graph_weight_per_km / get_units_per_km(units)
                if off_graph_weight_per_unit != 1.0:
                    direct_length *= off_graph_weight_per_unit
                    origin_distance *= off_graph_weight_per_unit
                    destination_distance *= off_graph_weight_per_unit
            if debug_enabled:
                graph_object._reset_node_scans()
            if is_direct:
                output = {"path": [], "weight": direct_length * circuity_ratio}
            else:
                had_ch_settings = graph_object._has_ch_settings
                had_tnr_settings = graph_object._has_tnr_settings
                pass_weight_only = weight_only and (
                    algorithm_kwargs is None
                    or "weight_only" not in algorithm_kwargs
                )
                try:
                    output = self._find_route(
                        search_function,
                        algorithm_kwargs,
                        origin_node_id,
                        destination_node_id,
                        metric,
                        pass_weight_only=pass_weight_only,
                    )
                finally:
                    self._store_implicit_hierarchy_settings(
                        metric, graph_object, had_ch_settings, had_tnr_settings
                    )
                check_search_result_has_weight(output)
                output["weight"] += (
                    origin_distance + destination_distance
                ) * circuity_ratio
            if debug_enabled:
                self._log_query_values(
                    algorithm_fn,
                    graph_object,
                    origin_coordinates,
                    destination_coordinates,
                    {origin_node_id: origin_distance},
                    {destination_node_id: destination_distance},
                )
        else:
            # If auto lat lon bounds are needed, then calculate them.
            if origin_snap_type == "all" or destination_snap_type == "all":
                if snap_lat_lon_bound == "auto":
                    snap_lat_lon_bound = min(
                        get_lat_lon_bound_between_pts(
                            origin_coordinates, destination_coordinates
                        )
                        * 1.01,
                        max_auto_snap_lat_lon_bound,
                    )
            # Connect the origin and the destination to their candidate nodes,
            # as `origin_snap_type` and `destination_snap_type` choose them
            origin_id = get_connected_node_distances(
                self,
                origin_coordinates,
                origin_snap_type,
                snap_circuity,
                snap_lat_lon_bound,
                snap_index,
            )
            destination_id = get_connected_node_distances(
                self,
                destination_coordinates,
                destination_snap_type,
                snap_circuity,
                snap_lat_lon_bound,
                snap_index,
            )
            # If direct distance is better than any entry or exit distance, bypass graph search
            is_direct = _is_direct_route(
                direct_length,
                min(origin_id.values()),
                min(destination_id.values()),
            )
            # In the search, the weight of an off-graph leg is its km times the
            # weight of 1 km. The test above compares lengths: a metric whose
            # off-graph legs have a weight of zero must not make every route direct.
            if metric != "length":
                direct_length, origin_id, destination_id = (
                    self._convert_to_metric(
                        metric,
                        direct_length,
                        origin_id,
                        destination_id,
                        travel_profile_id,
                    )
                )
            if debug_enabled:
                graph_object._reset_node_scans()
            if is_direct:
                output = {"path": [], "weight": direct_length * circuity_ratio}
            else:
                had_ch_settings = graph_object._has_ch_settings
                had_tnr_settings = graph_object._has_tnr_settings
                pass_weight_only = (
                    weight_only
                    and (
                        algorithm_kwargs is None
                        or "weight_only" not in algorithm_kwargs
                    )
                    and (
                        circuity_ratio == 1.0
                        or (len(origin_id) == 1 and len(destination_id) == 1)
                    )
                    # When the two points have a candidate node in common, the best
                    # path can be this node alone. The code after the search finds this
                    # case in the path, so the search must return more than a weight.
                    and origin_id.keys().isdisjoint(destination_id)
                    and supports_weight_only(algorithm_fn, search_function)
                )
                try:
                    output = self._find_route(
                        search_function,
                        algorithm_kwargs,
                        origin_id,
                        destination_id,
                        metric,
                        pass_weight_only=pass_weight_only,
                    )
                finally:
                    self._store_implicit_hierarchy_settings(
                        metric, graph_object, had_ch_settings, had_tnr_settings
                    )
                check_search_result_has_weight(output)
                path = output.get("path")
                if path and len(path) == 1:
                    # The best way goes from the origin to one node, then to the
                    # destination, without an edge. The straight line is never longer.
                    output = {
                        "path": [],
                        "weight": direct_length * circuity_ratio,
                    }
                elif circuity_ratio != 1.0:
                    entry_node = path[0] if path else next(iter(origin_id))
                    exit_node = path[-1] if path else next(iter(destination_id))
                    output["weight"] += (
                        origin_id[entry_node] + destination_id[exit_node]
                    ) * (circuity_ratio - 1.0)
            if debug_enabled:
                algorithm_name = (
                    algorithm_fn if isinstance(algorithm_fn, str) else "custom"
                )
                self._log_query_values(
                    algorithm_name,
                    graph_object,
                    origin_coordinates,
                    destination_coordinates,
                    origin_id,
                    destination_id,
                )
        # The search returned the weight of the route in the metric
        search_weight = output.pop("weight")
        if metric == "length" and output_length_units == units:
            metric_weight = search_weight
        else:
            metric_weight = self._read_metric(metric).convert_weight(
                search_weight, output_length_units
            )
        if weight_only:
            return {"metric_weights": {metric: metric_weight}}
        if snap_to_node_modes is None:
            self._warn_of_hubs_closer_than_roads(
                output["path"],
                origin_coordinates,
                destination_coordinates,
                travel_profile_id,
                snap_index.closest_idx,
            )
        return self._build_route_result(
            output,
            origin_coordinates,
            destination_coordinates,
            off_graph_circuity=off_graph_circuity,
            output_length_units=output_length_units,
            output_coordinate_path=output_coordinate_path,
            output_path=output_path,
            output_legs=output_legs,
            get_intermediate_nodes=get_intermediate_nodes,
            travel_profile_id=travel_profile_id,
            search_metric=metric,
            search_metric_weight=metric_weight,
        )

    def _warn_of_hubs_closer_than_roads(
        self,
        path: list[int],
        origin: Sequence[float],
        destination: Sequence[float],
        travel_profile_id: int | None,
        get_closest_node_id: Callable,
    ) -> None:
        """Warn when a hub is closer to a point than the end of its off-graph leg, by
        more than the longest connector between a hub and a road. The leg ends at the
        closest road, so no road is within reach of this hub: the point is outside
        the region whose roads the network holds."""
        # A route without a path is one straight line between the two points
        start, end = (
            (self.nodes[path[0]], self.nodes[path[-1]])
            if path
            else (destination, origin)
        )
        max_connector_km = MAX_KM_OF_LAND_CONNECTOR[ROAD_NODE_MODE]
        lines, hub_modes = [], set()
        for point_name, point, leg_end in (
            ("origin", origin, start),
            ("destination", destination, end),
        ):
            leg_km = haversine(point, leg_end)
            if leg_km <= max_connector_km:
                continue
            names = [row.get("name") for row in self.node_mode_table]
            try:
                hub_index = self._get_or_create_travel_profile_network(
                    travel_profile_id
                ).snap_indexes.get_index(
                    self, [name for name in HUB_NODE_MODES if name in names]
                )
            except ValueError:  # No node is a hub
                return
            hub_id = hub_index.closest_idx(point)
            hub_km = haversine(point, self.nodes[hub_id])
            km_to_road = leg_km
            if not path:
                # `leg_km` is now the distance to the other point, not to a road.
                # Example: two points are 111 km apart, and a road passes 56 km from
                # each of them. A port beside this road is no reason for a warning. So
                # the test below must read the 56 km.
                closest_node = self.nodes[get_closest_node_id(point)]
                km_to_road = min(leg_km, haversine(point, closest_node))
            if km_to_road > hub_km + max_connector_km:
                hub_mode = names[self.node_mode_ids[hub_id]]
                hub_modes.add(hub_mode)
                lines.append(
                    f"a straight line of {leg_km:,.0f} km at the {point_name}, where "
                    f"a node {hub_mode!r} is {hub_km:,.0f} km away"
                )
        if lines:
            warnings.warn(
                f"The route has {', and '.join(lines)}. Try "
                f"snap_to_node_modes={[ROAD_NODE_MODE, *sorted(hub_modes)]} in this "
                "call",
                stacklevel=3,
            )

    def _build_route_result(
        self,
        route: dict,
        origin: Sequence[float],
        destination: Sequence[float],
        *,
        off_graph_circuity: float,
        output_length_units: str,
        output_coordinate_path: str,
        output_path: bool,
        output_legs: bool,
        get_intermediate_nodes: bool,
        travel_profile_id: int | None,
        search_metric: str | None = None,
        search_metric_weight: float | None = None,
        edge_ids: list[int] | None = None,
    ) -> dict:
        """Return the result of a route, as `get_route` describes it.

        Args:
            route: A dict with the node ids of the route under `path`, such as the
                result of a search. The method adds the other keys to it.
            origin, destination: The (latitude, longitude) of the query points.
            off_graph_circuity, output_length_units, output_coordinate_path,
                output_path, output_legs, get_intermediate_nodes: The arguments
                of `get_route`.
            travel_profile_id: The id that `_find_travel_profile_id_of_query`
                found for the query.
            search_metric: The metric that a search minimised, or None. Its
                weight in `metric_weights` is then `search_metric_weight`, not
                the sum of the weights along the route.
            search_metric_weight: The weight in `search_metric` that the search
                returned, converted by `convert_weight`.
            edge_ids: The id of each edge of the route, or None. The method then
                finds them when the result needs them.

        Returns:
            `route`, with `length`, `metric_weights`, `coordinate_path`,
            `travel_profile` when `travel_profile_id` is not None, and
            `long_first`, `legs` and `transfers` on request. `path` stays only with
            `output_path`.
        """
        path = route["path"]
        # The key `length` of release 3.6.0 holds the length of the route, which
        # `get_path_weight` computes for a search by another metric
        if search_metric == "length":
            length = search_metric_weight
        else:
            length = self._get_path_weight(
                {"path": path, "coordinate_path": [origin, destination]},
                off_graph_circuity,
                output_length_units,
                "length",
                travel_profile_id,
            )
        if travel_profile_id is not None:
            route["travel_profile"] = self.travel_profiles[travel_profile_id]
        route["length"] = length
        route["metric_weights"] = {"length": length}
        has_metrics = bool(self._read_metrics())
        if edge_ids is None and (has_metrics or output_legs):
            edge_ids = self._find_edge_ids_of_path(path)
        if has_metrics:
            route["metric_weights"].update(
                self._get_metric_weights_of_route(
                    path,
                    edge_ids,
                    origin,
                    destination,
                    off_graph_circuity,
                    travel_profile_id,
                )
            )
        if search_metric is not None:
            route["metric_weights"][search_metric] = search_metric_weight
        if output_legs:
            legs, transfers = self._get_legs(
                path,
                edge_ids,
                origin,
                destination,
                off_graph_circuity,
                get_intermediate_nodes,
                travel_profile_id,
            )
            coordinate_path = _join_coordinate_paths_of_legs(legs)
        else:
            coordinate_path = [
                origin,
                *self._get_coordinate_path(
                    path, get_intermediate_nodes=get_intermediate_nodes
                ),
                destination,
            ]
        route["coordinate_path"] = self._format_coordinates(
            coordinate_path, output_coordinate_path
        )
        if output_coordinate_path == "list_of_lists_long_first":
            route["long_first"] = True
        if output_legs:
            for leg in legs:
                self._format_leg(
                    leg, output_length_units, output_coordinate_path
                )
            route["legs"], route["transfers"] = legs, transfers
            edge_modes_of_legs = (
                leg["edge_mode"]
                for leg in legs
                if leg["edge_mode"] != "off_graph"
            )
            # A dictionary keeps each name once, in the order of its first use
            route["edge_modes"] = list(dict.fromkeys(edge_modes_of_legs))
        if not output_path:
            del route["path"]
        return route

    def get_pareto_routes(
        self,
        origin: dict[str, float] | Sequence[float],
        destination: dict[str, float] | Sequence[float],
        metrics: list[str],
        *,
        max_routes: int | None = None,
        dominance_tolerance: float = 0.0,
        max_search_labels: int | None = 30_000_000,
        output_length_units: str = "km",
        off_graph_circuity: float | None = None,
        snap_to_node_modes: list[str] | None = None,
        output_coordinate_path: str = "list_of_tuples",
        output_path: bool = False,
        output_legs: bool = False,
        get_intermediate_nodes: bool | None = None,
        travel_profiles: list[str] | None = None,
    ) -> list[dict]:
        """
        Function:

        - Identify every best trade-off between two points for several metrics, such as hours and euros: every Pareto route
        - A route dominates another route when its weight is not above the other's in any metric of `metrics`, and below it in one at least. A Pareto route is a route that no other route dominates. The weights of the Pareto routes form the Pareto front
        - Return a list with one dictionary for each Pareto route.
          The list is sorted by the weight in the first metric of `metrics`, then in the second, and so on.
          Each dictionary has the keys of a result of `get_route`: `length`, `metric_weights`, `coordinate_path`, and `path`, `legs`, `edge_modes` and `transfers` on request.
          On a geograph of two travel profiles or more, it also has `travel_profiles`: the list of the travel profiles of the route, such as `["bike"]`. It has no key `travel_profile`.
          `metric_weights` gives the weight of the route in every metric of the geograph, also in a metric that `metrics` does not name. It leaves out a metric for another travel profile
        - EG: `geograph.get_pareto_routes(origin, destination, ["hours", "euros"])` returns the fastest route, the cheapest route, and every route between them that no other route makes both faster and cheaper
        - Notes:
            - A search by a weighted sum of the metrics finds only the Pareto routes on the convex hull of the front. This call finds them all
            - Of several routes with the same weights in the metrics of `metrics`, one is returned
            - Each query point snaps to its closest node.
              Sometimes the straight line between the two points is not longer than the line from one of the points to its closest node.
              Sometimes the two points snap to the same node.
              In these two cases, the result is the straight line between the two points alone, as in `get_route`
            - The search keeps several routes at each node, so it takes longer than `get_route` and needs more memory. Its time and its memory grow with the count of metrics and with the length of the route. `max_routes` and `dominance_tolerance` bound a large front. A call without `max_routes` that returns more than 1,000 routes warns. `max_search_labels` bounds the memory of the search
            - On a network of roads and of other edge modes, each road node keeps the routes of many combinations of edge modes.
              A label is a route from the origin to one node that the search keeps.
              The count of labels grows with the length of the route.
              The argument `max_search_labels` limits this count, and its description tells what happens at the limit.
              Ctrl+C stops the search with a KeyboardInterrupt, and the routes found are lost.
              A loaded network is already reduced, because its loader reduces it.
              A network loaded without the node mode `road` makes fewer labels
            - On a reduced geograph (`create_reduction()`), the search runs on the kept nodes of the reduction and returns the same Pareto routes, with fewer labels.
              With a `dominance_tolerance` above 0, the reduced geograph and the network can return different routes. In both results, each Pareto route has a returned route within the tolerance.
              Of several routes with the same weights, it may return another one.
              The reduced geograph adds the weights of the edges of a route in another order than the network.
              So a weight can differ in its last digits, by the rounding of a sum.
              When two weights differ only by this rounding, the reduced geograph and the network can return one route more or less.
              With `max_routes`, they can also differ in one route whose weight in the first metric equals the weight of another route.
              The first search after `create_reduction()`, or after a change of the metrics, builds the graph of the kept nodes once.
              A geograph whose metrics are `length` and sums of `length` alone searches the network, because its reduction holds the lengths alone
            - A reduction that does not store its routes to the boundary (`routes_to_the_boundary` of `create_reduction()`) makes the search walk the chain of each reduced end.
              The search then makes more labels than on a reduction with stored routes, so `max_search_labels` can stop it with fewer routes
            - `scgraph/cpp/src/pareto_paths.hpp` explains the algorithm: the label-setting algorithm of Martins, with lower bounds as in A*. `scgraph/cpp/src/pareto_gaps.hpp` explains how the call goes on after `max_search_labels`

        Required Arguments:

        - `origin`
            - Type: tuple | list | dict, of int | float
            - What: A point: a pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees
        - `destination`
            - Type: tuple | list | dict, of int | float
            - What: A point: a pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees
        - `metrics`
            - Type: list of str
            - What: The names of two metrics or more of the geograph, each one once. 'length' is a metric
            - Note: An unknown name, a name given twice, or fewer than two names raise a ValueError

        Optional Arguments:

        - `max_routes`
            - Type: int | None
            - What: The largest count of routes to return, 1 or more. The result then holds the `max_routes` Pareto routes with the smallest weights in the first metric of `metrics`, and the search stops when it has found them. With a `dominance_tolerance` above 0, one returned route can take the place of several of these routes, so the result can hold fewer routes
            - Note: These routes are often small variants of the fastest route. To get a few routes that differ more, from the fastest to the cheapest, give a larger `dominance_tolerance` and no `max_routes`
            - Default: None (every Pareto route)
        - `dominance_tolerance`
            - Type: float
            - What: The error that you accept, to get fewer routes and a search that ends on longer trips. The result leaves out a Pareto route only when it holds another route that is nearly as good. In every metric of `metrics`, the weight of this other route is at most `1 + dominance_tolerance` times the weight of the Pareto route
            - Default: 0 (every Pareto route)
            - Note: EG: With 0.01, the first route can have up to 1 % more hours than the fastest route
            - Note: With a value above 0, a returned route is not always a Pareto route.
              EG: With 0.01, a network has a route of 100 hours and 150 euros. The result can hold a route of 100.5 hours and 149 euros in its place. It can also hold a route of 100.4 hours and 200 euros, which the route of 100 hours and 150 euros dominates
            - Note: The value is a fraction, not a percentage: 0.05 is 5 %. A value of 1 or more gives a warning, because 1 is 100 %
        - `max_search_labels`
            - Type: int | None
            - What: The largest count of labels that one search makes, 1 or more. It limits the memory of the call. A label is a route from the origin to one node, which the search keeps while no other route to this node is better on every metric.
              A search that reaches this count stops. The call then goes on if it has two metrics, a `dominance_tolerance` above 0 and no `max_routes`. It divides the rest of the Pareto front into parts, and makes one search for each part, with the same limit.
              Any other call ends there, with the routes found
            - Default: 30,000,000. None sets no limit: one search then finds the whole front
            - Note: This argument does not limit the time. A trip between continents can take minutes with a `dominance_tolerance` of 0.01, and much more time with a much smaller value
            - Note: A call that ends before the front is complete returns the routes found, and warns. The warning gives a weight in the first metric of `metrics`. Below this weight, the front is complete. Above it, routes can be missing. When the call stops before it finds a route, it raises a MemoryError.
              A call that goes on can also end in this way, when a search reaches the limit in a part that is too small to divide
            - Note: With two metrics, one million labels take about 40 MB of memory with the C++ extension, and about 150 MB in pure Python. The default is sized for the C++ extension: its 30 million labels take about 1.2 GB with it, and about 4.5 GB in pure Python
            - Note: With three metrics or more, the time of a search grows with the square of the count of labels. Give a `dominance_tolerance`, such as 0.01, or a limit of about one million labels
        - `output_length_units`
            - Type: str
            - What: The units of `length`, as in `get_route`
            - Default: 'km'
        - `off_graph_circuity`
            - Type: int | float | None
            - What: The factor that multiplies the straight-line length of each off-graph leg in the returned lengths and weights. An off-graph leg joins a query point to the node where the route enters or leaves the network. It must be a finite number of 0 or more
            - Default: None (the `default_off_graph_circuity` of the geograph)
        - `snap_to_node_modes`
            - Type: list of str | None
            - What: The names of the node modes that the origin and the destination may snap to
            - Default: None, with the rule of `get_route`
        - `output_coordinate_path`
            - Type: str
            - What: The format of each coordinate path: 'list_of_tuples', 'list_of_lists', 'list_of_lists_long_first' or 'list_of_dicts', as in `get_route`
            - Default: 'list_of_tuples'
            - Note: With 'list_of_tuples', the routes that take the same road share its points in memory. Another format makes new points for each route and for each leg, so a front of many long routes takes much more memory
        - `output_path`
            - Type: bool
            - What: Whether to output the node ids of each route under the key `path`
            - Default: False
        - `output_legs`
            - Type: bool
            - What: Whether to output the legs, the edge modes and the transfers of each route, as in `get_route`
            - Default: False
        - `get_intermediate_nodes`
            - Type: bool
            - What: If True, each coordinate path holds the shape of each edge (if it exists)
            - Default: self.default_get_intermediate_nodes
        - `travel_profiles`
            - Type: list of str | None
            - What: A list with the name of one travel profile of the geograph, such as `["bike"]`. The routes take only the edges that this travel profile may take, as in `get_route`
            - Default: None (the travel profile of the metric, else the `default_travel_profile` of the geograph)
            - Note: An empty list, a list of two names or more, and an unknown name raise a ValueError. On a geograph without travel profiles, a name raises a ValueError, as in `get_route`

        Raises:

        - `TypeError`: `metrics` or `travel_profiles` is a string: give a list of names
        - `ValueError`: An argument is wrong. The message names it
        - `PathNotFoundError`: No route joins the two points with edges that are open in every metric of `metrics`
        - `MemoryError`: The search made more than `max_search_labels` labels before it found a route. With two metrics, a `dominance_tolerance` above 0 and no `max_routes`, the call goes on after this limit and does not raise this error
        """
        max_routes, max_search_labels = self._check_pareto_arguments(
            metrics, max_routes, dominance_tolerance, max_search_labels
        )
        _check_coordinate_path_format(output_coordinate_path)
        check_is_not_string(travel_profiles, "travel_profiles")
        if travel_profiles is not None and len(travel_profiles) != 1:
            raise ValueError(
                "get_pareto_routes takes one travel profile in this version, "
                f"such as travel_profiles=['car']: got {travel_profiles!r}"
            )
        travel_profile_id = self._find_travel_profile_id_of_query(
            None if travel_profiles is None else travel_profiles[0], *metrics
        )
        origin_coordinates = read_query_point(origin, "origin")
        destination_coordinates = read_query_point(destination, "destination")
        if get_intermediate_nodes is None:
            get_intermediate_nodes = self.default_get_intermediate_nodes
        off_graph_circuity = self._get_off_graph_circuity(off_graph_circuity)
        snap_index = self._get_or_create_travel_profile_network(
            travel_profile_id
        ).snap_indexes.get_index(self, snap_to_node_modes)
        # Each point snaps to its closest node. With turn restrictions, a path may
        # start or end at each node of the junction of this node
        origin_node_distances, destination_node_distances = (
            get_connected_node_distances(
                self,
                point,
                snap_type="closest",
                circuity=1,
                snap_lat_lon_bound=0,
                snap_index=snap_index,
            )
            for point in (origin_coordinates, destination_coordinates)
        )
        # The two cases where `get_route` takes the straight line. With turn
        # restrictions, a junction has several nodes at one place, and a point joins all
        # of them. So two points of one junction have the same set of nodes.
        if (
            origin_node_distances.keys() == destination_node_distances.keys()
        ) or _is_direct_route(
            haversine(
                origin_coordinates,
                destination_coordinates,
                units=self.geograph_units,
            ),
            min(origin_node_distances.values()),
            min(destination_node_distances.values()),
        ):
            paths = [([], [])]
        else:
            origin_node_ids = sorted(origin_node_distances)
            destination_node_ids = sorted(destination_node_distances)
            reduction_with_weights = self._get_reduction_with_weights(
                metrics, travel_profile_id
            )
            paths, first_key_at_stop = self._search_pareto_paths(
                metrics,
                travel_profile_id,
                origin_node_ids,
                destination_node_ids,
                reduction_with_weights,
                max_paths=max_routes or 0,
                dominance_tolerance=dominance_tolerance,
                max_search_labels=max_search_labels or 0,
            )
            # The search stopped at max_search_labels. first_key_at_stop is a weight in
            # the first metric, such as 79 hours. Below it, the front is complete.
            # Above it, routes can be missing
            if first_key_at_stop < inf:
                advice = (
                    "give a larger max_search_labels, or load the network with "
                    "fewer node modes"
                    + (
                        ", or call create_reduction() on the geograph first: "
                        "the search then runs on its kept nodes"
                        if reduction_with_weights is None
                        else ""
                    )
                    + "."
                )
                if not paths:
                    error = MemoryError(
                        "The search made more than max_search_labels="
                        f"{max_search_labels} labels before it found a route."
                    )
                    error.add_note(
                        "A label is a route from the origin to one node that "
                        f"the search keeps. To find a route, {advice}"
                    )
                    raise error
                # The bound in the units of `metric_weights`. Each path also has
                # two off-graph legs. The nodes of one junction share one point,
                # so every pair of an origin node and a destination node gives
                # the same legs.
                first_metric = self._read_metric(
                    metrics[0], travel_profile_id=travel_profile_id
                )
                off_graph_km = off_graph_circuity * self._get_off_graph_km(
                    [origin_node_ids[0], destination_node_ids[0]],
                    origin_coordinates,
                    destination_coordinates,
                )
                bound = first_metric.convert_weight(
                    first_key_at_stop
                    + off_graph_km * first_metric.off_graph_weight_per_km,
                    output_length_units,
                )
                # Six digits, rounded down: the printed bound is never above
                # the true one
                bound_text = format(
                    Context(prec=6, rounding=ROUND_FLOOR).create_decimal(bound),
                    "g",
                )
                warnings.warn(
                    "The search stopped at max_search_labels="
                    f"{max_search_labels} labels. The result holds "
                    f"{len(paths)} route(s). The Pareto front is complete where the weight "
                    f"in {metrics[0]!r} is below {bound_text}. Routes above it "
                    "may be missing."
                    + (
                        # This call already went on after the limit, and then
                        # stopped in a part that is too small to divide
                        ""
                        if len(metrics) == 2
                        and dominance_tolerance > 0
                        and max_routes is None
                        else " With two metrics, dominance_tolerance=0.01 and "
                        "no max_routes, the search goes on beyond this limit, "
                        "and returns a route within 1 % of each Pareto route."
                    )
                    + f" To find the missing routes, {advice}",
                    stacklevel=2,
                )
            if not paths:
                raise PathNotFoundError(
                    "No route joins the two points with edges that are open in "
                    f"every metric of {metrics!r}. An edge that is closed in a "
                    "metric cannot be taken: check the weights of the metrics, "
                    "and `snap_to_node_modes`, which names the node modes that "
                    "the points snap to."
                )
            # A search that stopped has already warned, with its own advice
            if (
                max_routes is None
                and first_key_at_stop == inf
                and len(paths) > _MAX_ROUTE_COUNT_WITHOUT_WARNING
            ):
                warnings.warn(
                    f"get_pareto_routes returned {len(paths)} routes. To get a few "
                    "routes that differ more from each other, give "
                    + (
                        "a larger dominance_tolerance"
                        if dominance_tolerance > 0
                        else "dominance_tolerance, such as 0.05 for 5 %"
                    )
                    + ". To get only the routes with the smallest weights in "
                    f"{metrics[0]!r} only, give max_routes.",
                    stacklevel=2,
                )
        routes = []
        # Each point of the routes, as key and as value. Many routes take the same
        # roads: without this dict, each route would hold its own tuples for the
        # thousands of points of these roads.
        points_of_routes = {}
        for path, edge_ids in paths:
            route = self._build_route_result(
                {"path": path},
                origin_coordinates,
                destination_coordinates,
                off_graph_circuity=off_graph_circuity,
                output_length_units=output_length_units,
                output_coordinate_path=output_coordinate_path,
                output_path=output_path,
                output_legs=output_legs,
                get_intermediate_nodes=get_intermediate_nodes,
                travel_profile_id=travel_profile_id,
                edge_ids=edge_ids,
            )
            if output_coordinate_path == "list_of_tuples":
                for route_or_leg in (route, *route.get("legs", ())):
                    coordinate_path = route_or_leg["coordinate_path"]
                    route_or_leg["coordinate_path"] = list(
                        map(
                            points_of_routes.setdefault,
                            coordinate_path,
                            coordinate_path,
                        )
                    )
            if travel_profile_id is not None:
                route["travel_profiles"] = [route.pop("travel_profile")]
            routes.append(route)
        return routes

    def _search_pareto_paths(
        self,
        metrics: list[str],
        travel_profile_id: int | None,
        origin_node_ids: list[int],
        destination_node_ids: list[int],
        reduction_with_weights: tuple | None,
        *,
        max_paths: int,
        dominance_tolerance: float,
        max_search_labels: int,
    ) -> tuple[list[tuple[list[int], list[int]]], float]:
        """Return (node ids, edge ids) of each Pareto path from a node of
        `origin_node_ids` to a node of `destination_node_ids`, and
        `first_key_at_stop` of the search. `reduction_with_weights` is what
        `_get_reduction_with_weights` returned for `metrics`. The weights are
        those of the travel profile of `travel_profile_id`, or of the metrics
        for None. A reduced geograph
        searches the graph of the kept nodes of its reduction. It searches the
        network when an origin node and a destination node are in one chain,
        or when its reduction has the lengths alone: the metrics of the query
        are then lengths and sums of lengths."""
        if reduction_with_weights is not None:
            reduction, kept_node_graph, weights, inverse_weights = (
                reduction_with_weights
            )
        metric_weights = [
            self._read_metric_weights(metric, travel_profile_id)
            for metric in metrics
        ]
        if (
            reduction_with_weights is None
            or len(reduction.weights_of_metrics) == 1
            or self._get_or_build_graph_of_lengths(
                travel_profile_id
            ).is_same_chain(set(origin_node_ids), set(destination_node_ids))
        ):
            node_first_edge_ids, edge_destination_node_ids, _ = (
                self._read_edge_arrays()
            )
            found_paths, first_key_at_stop = find_pareto_paths_gap_by_gap(
                node_first_edge_ids,
                edge_destination_node_ids,
                metric_weights,
                origin_node_ids,
                destination_node_ids,
                max_paths=max_paths,
                dominance_tolerance=dominance_tolerance,
                max_search_labels=max_search_labels,
            )
            if dominance_tolerance == 0:
                return found_paths, first_key_at_stop
        else:
            node_ids_of_paths, first_key_at_stop = (
                find_pareto_paths_on_reduction(
                    kept_node_graph,
                    reduction,
                    weights,
                    inverse_weights,
                    self._read_edge_arrays()[:2],
                    metric_weights,
                    origin_node_ids,
                    destination_node_ids,
                    max_paths=max_paths,
                    dominance_tolerance=dominance_tolerance,
                    max_search_labels=max_search_labels,
                )
            )
            found_paths = [
                (node_ids, self._find_edge_ids_of_path(node_ids))
                for node_ids in node_ids_of_paths
            ]
        if dominance_tolerance > 0:
            # With a tolerance, the search takes two close places for one. So a path
            # can make a small detour, from a place to the other one and back. The path
            # without the detour is never worse, because no edge has a negative weight
            found_paths = [_remove_loops(*path) for path in found_paths]
        # The weights of each path along the edges of the network, as the
        # search on the network adds them. The weights of the reduction add the
        # weights of a route from its kept node, so they can differ in the last
        # bit, and two paths can then both stay. A path is dropped when another
        # path is not above it in any metric: of two paths with the same
        # weights, the first one stays.
        weights_of_paths = [
            tuple(
                _add_path_weights(weights, edge_ids)
                for weights in metric_weights
            )
            for _, edge_ids in found_paths
        ]
        # Read the paths in the order of their weights, such as their hours. Only a path
        # read before can then dominate the present one. So each path is compared with
        # the kept paths only. With two metrics, such as hours and euros, the last kept
        # path has the fewest euros of the kept paths, so it is enough to compare with
        # this one.
        kept_path_ids = []
        for path_id in sorted(
            range(len(found_paths)), key=weights_of_paths.__getitem__
        ):
            path_weights = weights_of_paths[path_id]
            kept_path_ids_to_compare = (
                kept_path_ids[-1:] if len(metrics) == 2 else kept_path_ids
            )
            if not any(
                all(map(le, weights_of_paths[kept_id], path_weights))
                for kept_id in kept_path_ids_to_compare
            ):
                kept_path_ids.append(path_id)
        return [
            found_paths[path_id] for path_id in kept_path_ids
        ], first_key_at_stop

    def _check_pareto_arguments(
        self,
        metrics: list[str],
        max_routes: int | None,
        dominance_tolerance: float,
        max_search_labels: int | None,
    ) -> tuple[int | None, int | None]:
        """Raise the error that names a wrong argument of `get_pareto_routes`, and
        warn of a `dominance_tolerance` that looks like a percentage."""
        check_is_not_string(metrics, "metrics")
        if len(metrics) < 2 or len(set(metrics)) != len(metrics):
            raise ValueError(
                "metrics must name two metrics or more, each one once: "
                f"got {metrics!r}"
            )
        # An unknown name raises the ValueError of a query by this metric
        for metric in metrics:
            self._read_metric(metric)
        normalized_limits: list[int | None] = []
        for name, value in (
            ("max_routes", max_routes),
            ("max_search_labels", max_search_labels),
        ):
            if value is None:
                normalized_limits.append(None)
                continue
            if isinstance(value, bool):
                raise TypeError(
                    f"{name} must be None or an integer, not {value!r}"
                )
            try:
                limit = operator.index(value)
            except TypeError:
                raise TypeError(
                    f"{name} must be None or an integer, not {value!r}"
                ) from None
            if limit < 1:
                raise ValueError(
                    f"{name} must be None or 1 or more: got {value!r}"
                )
            normalized_limits.append(limit)
        if isinstance(dominance_tolerance, bool) or not isinstance(
            dominance_tolerance, numbers.Real
        ):
            raise TypeError(
                "dominance_tolerance must be a finite number of 0 or more, "
                f"not {dominance_tolerance!r}"
            )
        if not (isfinite(dominance_tolerance) and dominance_tolerance >= 0):
            raise ValueError(
                "dominance_tolerance must be a finite number of 0 or more: "
                f"got {dominance_tolerance!r}"
            )
        if dominance_tolerance >= 1:
            warnings.warn(
                f"dominance_tolerance={dominance_tolerance} is "
                f"{dominance_tolerance:.0%}: the value is a fraction. For "
                f"{dominance_tolerance:g} %, give {dominance_tolerance / 100:g}",
                stacklevel=3,
            )
        return normalized_limits[0], normalized_limits[1]

    def _build_search_function(
        self,
        algorithm_fn: str | Callable,
        algorithm_kwargs: dict | None,
        graph_object: "Graph",
        metric: str,
        travel_profile_id: int | None,
    ) -> Callable:
        """Return the function that searches a route on `graph_object`, the graph
        of `metric` for the travel profile of `travel_profile_id`, for the
        argument `algorithm_fn` of `get_route`. The
        method sets in `algorithm_kwargs` what this function needs: the graph for
        a function of the caller, or the A* bound of the metric."""
        if not isinstance(algorithm_fn, str):
            if getattr(algorithm_fn, "_is_graph_algorithm", False):
                # A function of `@Graph.algorithm` takes the graph as `self`.
                return partial(algorithm_fn, graph_object)
            if callable(algorithm_fn):
                if algorithm_kwargs is None:
                    return partial(algorithm_fn, graph=graph_object.graph)
                algorithm_kwargs["graph"] = graph_object.graph
                return algorithm_fn
            raise ValueError(
                "algorithm_fn must be a string or callable, "
                f"not {type(algorithm_fn).__name__} ({algorithm_fn!r})."
            )
        if algorithm_fn == "a_star" and algorithm_kwargs:
            heuristic_fn = algorithm_kwargs.get("heuristic_fn")
            if heuristic_fn is not None:
                is_scgraph_method = (
                    isinstance(heuristic_fn, types.MethodType)
                    and heuristic_fn.__self__ is self
                )
                if (
                    is_scgraph_method
                    and heuristic_fn.__func__
                    is GeoGraphDistanceCalculations.haversine
                ):
                    # The built-in haversine heuristic is computed natively in the C++ build
                    latitudes, longitudes = self._get_node_radians()
                    algorithm_kwargs.pop("heuristic_fn")
                    # The weight of a route of the length d is at least d times
                    # `min_weight_per_length_unit`: the radius times it is the bound.
                    radius = earth_radius[
                        self.geograph_units
                    ] * self._read_metric(
                        metric, travel_profile_id=travel_profile_id
                    ).get_min_weight_per_length_unit(
                        lambda: self._read_edge_arrays()[2]
                    )
                    return partial(
                        graph_object._a_star_great_circle,
                        latitudes=latitudes,
                        longitudes=longitudes,
                        radius=radius,
                    )
                if (
                    is_scgraph_method
                    and heuristic_fn.__func__
                    is GeoGraphDistanceCalculations.cheap_ruler
                ):
                    # `cheap_ruler` gives a length. The bound of the metric is this
                    # length times `min_weight_per_length_unit`, as for `haversine`.
                    min_weight_per_length_unit = self._read_metric(
                        metric, travel_profile_id=travel_profile_id
                    ).get_min_weight_per_length_unit(
                        lambda: self._read_edge_arrays()[2]
                    )
                    # A weight of 1 per length unit, as for `length`, keeps the function
                    if min_weight_per_length_unit != 1.0:
                        algorithm_kwargs["heuristic_fn"] = (
                            lambda origin_id, destination_id: min_weight_per_length_unit
                            * heuristic_fn(origin_id, destination_id)
                        )
        fn = getattr(graph_object, algorithm_fn, None)
        if fn is None:
            raise ValueError(
                f"Unknown algorithm_fn {algorithm_fn!r}. Expected a callable "
                f"or one of {list_graph_algorithms(graph_object)}."
            )
        return fn

    def _convert_to_metric(
        self,
        metric: str,
        direct_length: float,
        origin_id: dict[int, float],
        destination_id: dict[int, float],
        travel_profile_id: int | None,
    ) -> tuple[float, dict[int, float], dict[int, float]]:
        """Return the length of the direct line and the lengths from each query
        point to its nodes as weights of `metric`: in the search, the weight of
        an off-graph leg is its length times the weight of 1 length unit of an
        off-graph leg in the metric. A weight of 1 per length unit, as for
        `length`, returns the arguments without a copy."""
        off_graph_weight_per_unit = self._read_metric(
            metric, travel_profile_id=travel_profile_id
        ).off_graph_weight_per_km / get_units_per_km(self.geograph_units)
        if off_graph_weight_per_unit == 1.0:
            return direct_length, origin_id, destination_id
        return (
            direct_length * off_graph_weight_per_unit,
            {
                node_id: length * off_graph_weight_per_unit
                for node_id, length in origin_id.items()
            },
            {
                node_id: length * off_graph_weight_per_unit
                for node_id, length in destination_id.items()
            },
        )

    def _find_route(
        self,
        search_function: Callable,
        algorithm_kwargs: dict | None,
        origin_id: int | dict[int, float],
        destination_id: int | dict[int, float],
        metric: str,
        *,
        pass_weight_only: bool = False,
    ) -> dict:
        """Return the result of the search between the nodes of the two query
        points: `{"path": node ids, "weight": weight of the route in the
        metric}`. When no route joins them, the PathNotFoundError names the
        metric, or gets a note on a disconnected graph."""
        try:
            if algorithm_kwargs:
                if pass_weight_only:
                    return search_function(
                        origin_id=origin_id,
                        destination_id=destination_id,
                        weight_only=True,
                        **algorithm_kwargs,
                    )
                return search_function(
                    origin_id=origin_id,
                    destination_id=destination_id,
                    **algorithm_kwargs,
                )
            if isinstance(origin_id, int):
                if pass_weight_only:
                    return search_function(
                        origin_id, destination_id, weight_only=True
                    )
                return search_function(origin_id, destination_id)
            if pass_weight_only:
                return search_function(
                    origin_id=origin_id,
                    destination_id=destination_id,
                    weight_only=True,
                )
            return search_function(
                origin_id=origin_id,
                destination_id=destination_id,
            )
        except PathNotFoundError as error:
            # A search by length raises the error of release 3.6.0, with a note
            if metric != "length":
                raise PathNotFoundError(
                    f"No route by the metric {metric!r} joins the two points. An "
                    "edge that is closed in this metric cannot be taken: check the "
                    "weights of the metric, and `snap_to_node_modes`, which names "
                    "the node modes that the points snap to."
                ) from error
            error.add_note(
                "This is likely caused by a disconnect in the graph. Setting"
                " destination_snap_type='all' and"
                " snap_lat_lon_bound=180 ensures a solution, at a much"
                " longer runtime per query."
            )
            raise

    def _log_query_values(
        self,
        algorithm_name: str,
        graph_object: "Graph",
        origin: Sequence[float],
        destination: Sequence[float],
        origin_entries: dict[int, int | float],
        destination_entries: dict[int, int | float],
    ) -> None:
        """
        Logs at DEBUG the values of a route query: what the query did, which
        its result does not show.

        - `algorithm_name`: the name of the search, or "custom" for a search function
        - `graph_object`: the graph that the query searched, which counts the node scans
        - `origin`, `destination`: the (latitude, longitude) of the two ends of the query
        - `origin_entries`, `destination_entries`: the graph nodes that each end was
          joined to, with the cost to reach each node
        - The snapping distance of an end is the great-circle distance to its closest
          entry node, in the units of the geograph, without circuity
        - `node_scans` is present only if the query ran a search that counts them
        - A query builds this record only when DEBUG is on, and does not use `log_step`:
          a query must pay nothing for logging when DEBUG is off. It logs no duration,
          which the caller can measure around its own call
        """
        origin_node = min(origin_entries, key=origin_entries.__getitem__)
        destination_node = min(
            destination_entries, key=destination_entries.__getitem__
        )
        step = "find the shortest path"
        values = {
            "algorithm": algorithm_name,
            "distance_units": self.geograph_units,
            "origin_snap_distance": round(
                haversine(
                    origin, self.nodes[origin_node], units=self.geograph_units
                ),
                3,
            ),
            "destination_snap_distance": round(
                haversine(
                    destination,
                    self.nodes[destination_node],
                    units=self.geograph_units,
                ),
                3,
            ),
        }
        node_scans = graph_object._get_last_node_scans()
        if node_scans is not None:
            values["node_scans"] = node_scans
        logger.debug(
            "%s: %s",
            step,
            values,
            extra={"scgraph": {"step": step, **values}},
        )

    def get_weight_matrix(
        self,
        origins: Sequence[dict[str, float] | Sequence[float]],
        destinations: (
            Sequence[dict[str, float] | Sequence[float]] | None
        ) = None,
        *,
        metric: str | None = None,
        output_length_units: str = "km",
        off_graph_circuity: float | None = None,
        snap_to_node_modes: list[str] | None = None,
        travel_profile: str | None = None,
    ) -> list[list[int | float | None]]:
        """
        Function:

        - Calculate a weight matrix: the weight of the shortest route from each origin to each destination. With the metric `length`, a weight is a distance
        - Without `destinations`, the destinations are the origins: the matrix holds every pair of one list of points
        - Before the search, scgraph connects each point to its closest node, with a straight leg: this step is snapping
        - The call builds the shortest path tree of each origin node once, and uses it for every destination. It keeps no tree when it returns
        - This should run in O(((n+m)*log(n)*i) + (i*j)) time. i is the number of origins, j is the number of destinations, n is the number of nodes of the graph, and m is the number of its edges
           - Compare this to a naive matrix implementation time of O(((n+m)*log(n)*(i*j)) where one search runs for each pair of points
        - A value of the matrix is the weight that `get_route` gives for the same two points, with its default snapping
        - To read several metrics of the same routes in one call, call `get_weight_matrices`

        Required Arguments:

        - `origins`
            - Type: Sequence of tuple | list | dict, of int | float
            - What: The points where the routes start: pairs `(latitude, longitude)`, or dictionaries with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees
            - EG: [{"latitude": 39.2904, "longitude": -76.6122}, {"latitude": 39.2905, "longitude": -76.6123}]

        Optional Arguments:

        - `destinations`
            - Type: Sequence of tuple | list | dict, of int | float, or None
            - What: The points where the routes end, in the form of `origins`
            - Default: None (the points of `origins`)
            - EG: `geograph.get_weight_matrix(warehouses, customers)` gives one row for each warehouse and one value for each customer
        - `metric`
            - Type: str | None
            - What: The name of the metric to minimise, a name of `metrics`: the route between two points is the one with the smallest weight in this metric
            - Note: With a metric other than `length`, a value of the matrix is the weight in this metric, not a length. Call `get_weight_matrices` to read several metrics of these routes
            - Default: None (the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it)
        - `output_length_units`
            - Type: str
            - What: The units of the matrix, when it holds lengths
            - Default: 'km'
            - Options: 'km', 'm', 'mi', 'ft'
            - Note: Checked on every call, and used only when the matrix holds lengths
        - `off_graph_circuity`
            - Type: int | float | None
            - What: The factor that multiplies the straight-line length of each off-graph leg in the returned lengths and weights. An off-graph leg joins a query point to the node where the route enters or leaves the network. It must be a finite number of 0 or more
            - Default: None (the `default_off_graph_circuity` of the geograph)
        - `snap_to_node_modes`
            - Type: list of str | None
            - What: The names of the node modes (see `node_modes`) that the origins and the destinations may snap to, as in `get_route`
            - Default: None (as in `get_route`)
        - `travel_profile`
            - Type: str | None
            - What: The name of a travel profile of `travel_profiles`, as in `get_route`
            - Default: None (the travel profile of the metric, else the `default_travel_profile` of the geograph)

        Returns:

        - A list of lists: the weight matrix, with one row for each origin and one value for each destination
        - The entry at (i, j) is the weight of the shortest route from origin i to destination j, in `metric`. It is 0 when the two points are the same point
        - A pair of points without a route has the weight None, and the call warns once with the number of such pairs
        - With the metric `length`, the weights are distances in the units specified by `output_length_units`
        - An invalid `metric`, `output_length_units` or `travel_profile` raises a ValueError
        - EG:
        ```
        [
            [0.0, 0.1, ...],
            [0.1, 0.0, ...],
            ...
        ]
        """
        search_metric = self.default_metric if metric is None else metric
        return self._compute_weight_matrices(
            origins,
            destinations,
            metric=search_metric,
            output_metrics=[search_metric],
            output_length_units=output_length_units,
            off_graph_circuity=off_graph_circuity,
            snap_to_node_modes=snap_to_node_modes,
            travel_profile=travel_profile,
        )[search_metric]

    def get_weight_matrices(
        self,
        origins: Sequence[dict[str, float] | Sequence[float]],
        destinations: (
            Sequence[dict[str, float] | Sequence[float]] | None
        ) = None,
        *,
        metric: str | None = None,
        output_metrics: Sequence[str] | None = None,
        output_length_units: str = "km",
        off_graph_circuity: float | None = None,
        snap_to_node_modes: list[str] | None = None,
        travel_profile: str | None = None,
    ) -> dict[str, list[list[int | float | None]]]:
        """
        Function:

        - Calculate one weight matrix for each metric of `output_metrics`, along the routes that minimise `metric`
        - The call builds one shortest path tree for each origin, as `get_weight_matrix` does, and keeps no tree when it returns. It computes every metric of `output_metrics` on the same routes
        - Without `destinations`, the destinations are the origins: each matrix holds every pair of one list of points
        - A value in matrix `name` matches `get_route(..., metric=metric)["metric_weights"][name]` for the same two points, with default snapping
        - When the result holds only `metric`, the call reads route weights without building paths, as `get_weight_matrix` does. When the result holds another metric, it builds each path once and adds its weights in each metric

        Required Arguments:

        - `origins`
            - Type: Sequence of tuple | list | dict, of int | float
            - What: The points where the routes start: pairs `(latitude, longitude)`, or dictionaries with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees

        Optional Arguments:

        - `destinations`
            - Type: Sequence of tuple | list | dict, of int | float, or None
            - What: The points where the routes end, in the form of `origins`
            - Default: None (the points of `origins`)
        - `metric`
            - Type: str | None
            - What: The name of the metric to minimise, a name of `metrics`: the route between two points is the one with the smallest weight in this metric
            - Default: None (the `default_metric` of the geograph)
        - `output_metrics`
            - Type: Sequence[str] | None
            - What: The names of the metrics to return in the result dictionary, each a name of `metrics`
            - Default: None (every metric of `metrics`, in the order of `metrics`, except a metric for another travel profile)
            - Notes:
                - EG: `geograph.get_weight_matrices(places, metric="hours", output_metrics=["hours", "length"])` returns the hours and the lengths of the fastest routes in one call
                - A repeated name appears once in the result dictionary
        - `output_length_units`
            - Type: str
            - What: The units of the `length` matrix: 'km', 'm', 'mi' or 'ft'
            - Default: 'km'
            - Note: Checked on every call, and used only for the `length` matrix
        - `off_graph_circuity`
            - Type: int | float | None
            - What: The factor that multiplies the straight-line length of each off-graph leg in the returned lengths and weights. It must be a finite number of 0 or more
            - Default: None (the `default_off_graph_circuity` of the geograph)
        - `snap_to_node_modes`
            - Type: list of str | None
            - What: The names of the node modes (see `node_modes`) that the origins and the destinations may snap to, as in `get_route`
            - Default: None (as in `get_route`)
        - `travel_profile`
            - Type: str | None
            - What: The name of a travel profile of `travel_profiles`, as in `get_route`
            - Default: None (the travel profile of the metric, else the `default_travel_profile` of the geograph)

        Returns:

        - A dictionary `{metric_name: matrix}`, with one matrix for each metric of `output_metrics`
        - Each matrix has one row for each origin and one value for each destination
        - A pair of points without a route in `metric` has the weight None in every matrix, and the call warns once with the number of such pairs
        - A route in `metric` that uses an edge closed in another metric has weight `inf` in that other metric

        Raises:

        - `TypeError`: `output_metrics` or `snap_to_node_modes` is a string, or a query point is not a pair or a dictionary of numbers
        - `ValueError`: `output_metrics` is empty, or `metric`, `output_metrics`, `output_length_units`, `snap_to_node_modes`, `travel_profile` or a query point is invalid
        """
        search_metric = self.default_metric if metric is None else metric
        return self._compute_weight_matrices(
            origins,
            destinations,
            metric=search_metric,
            output_metrics=output_metrics,
            output_length_units=output_length_units,
            off_graph_circuity=off_graph_circuity,
            snap_to_node_modes=snap_to_node_modes,
            travel_profile=travel_profile,
        )

    def _compute_weight_matrices(
        self,
        origins: Sequence[dict[str, float] | Sequence[float]],
        destinations: Sequence[dict[str, float] | Sequence[float]] | None,
        *,
        metric: str,
        output_metrics: Sequence[str] | None,
        output_length_units: str,
        off_graph_circuity: float | None,
        snap_to_node_modes: list[str] | None,
        travel_profile: str | None,
    ) -> dict[str, list[list[int | float | None]]]:
        off_graph_circuity = self._get_off_graph_circuity(off_graph_circuity)
        # Validate units, metric names and travel profile before building any
        # lazy metric weights or graph reduction.
        check_units(output_length_units, "output_length_units")
        if output_metrics is not None:
            check_is_not_string(output_metrics, "output_metrics")
            output_metrics = list(output_metrics)
        travel_profile_id = self._find_travel_profile_id_of_query(
            travel_profile, metric, *(output_metrics or ())
        )
        if output_metrics is None:
            requested_metrics = list(
                self._read_metrics_for_travel_profile(travel_profile_id)
            )
        else:
            requested_metrics = list(dict.fromkeys(output_metrics))
            if not requested_metrics:
                raise ValueError("output_metrics must name one metric or more")
        self._read_metric(metric, compute_weights=False)
        for name in requested_metrics:
            self._read_metric(name, compute_weights=False)
        graph_object = self._get_graph_object(metric, travel_profile_id)
        needs_paths = requested_metrics != [metric]
        evaluated_metrics = []
        for name in requested_metrics:
            record = self._read_metric(
                name, travel_profile_id=travel_profile_id
            )
            # A length is converted to `output_length_units`. A weight in
            # another metric stays in the unit of its metric, and the factor is 1.
            length_unit_factor = record.convert_weight(1, output_length_units)
            evaluated_metrics.append(
                _OutputMetric(
                    name=name,
                    weights=(
                        self._read_metric_weights(name, travel_profile_id)
                        if needs_paths
                        else None
                    ),
                    length_unit_factor=length_unit_factor,
                    off_graph_weight_per_straight_km=(
                        record.off_graph_weight_per_km
                        * length_unit_factor
                        * off_graph_circuity
                    ),
                )
            )
        snapped_origins = self._snap_points_of_matrix(
            origins,
            "origins",
            snap_to_node_modes,
            travel_profile_id,
        )
        snapped_destinations = (
            snapped_origins
            if destinations is None
            else self._snap_points_of_matrix(
                destinations,
                "destinations",
                snap_to_node_modes,
                travel_profile_id,
            )
        )
        node_ids_of_each_destination = [
            destination.node_ids_of_junction
            for destination in snapped_destinations
        ]
        if not needs_paths:
            only_metric = evaluated_metrics[0]
            length_unit_factor = only_metric.length_unit_factor
            off_graph_weight = only_metric.off_graph_weight_per_straight_km
            weights_from_each_origin = graph_object._find_route_weights(
                [origin.node_id for origin in snapped_origins],
                node_ids_of_each_destination,
            )
            origin_off_graph_weights = [
                origin.off_graph_km * off_graph_weight
                for origin in snapped_origins
            ]
            destination_off_graph_weights = (
                origin_off_graph_weights
                if snapped_destinations is snapped_origins
                else [
                    destination.off_graph_km * off_graph_weight
                    for destination in snapped_destinations
                ]
            )
            output_matrices: dict[str, list[list[int | float | None]]] = {
                only_metric.name: [
                    [
                        (
                            None
                            if weight == inf
                            else weight * length_unit_factor
                            + origin_off_graph_weight
                            + destination_off_graph_weight
                        )
                        for weight, destination_off_graph_weight in zip(
                            weights, destination_off_graph_weights
                        )
                    ]
                    for origin_off_graph_weight, weights in zip(
                        origin_off_graph_weights, weights_from_each_origin
                    )
                ]
            }
        else:
            # Read the paths of one origin at a time so their memory stays small.
            output_matrices = {name: [] for name in requested_metrics}
            for origin in snapped_origins:
                paths = graph_object._find_paths_from_origin(
                    origin.node_id, node_ids_of_each_destination
                )
                weights_of_each_metric: list[list[int | float | None]] = [
                    [] for _ in evaluated_metrics
                ]
                for path, destination in zip(paths, snapped_destinations):
                    if not path:
                        for weights_from_origin in weights_of_each_metric:
                            weights_from_origin.append(None)
                    else:
                        edge_ids = self._find_edge_ids_of_path(path)
                        off_graph_km = (
                            origin.off_graph_km + destination.off_graph_km
                        )
                        for weights_from_origin, output_metric in zip(
                            weights_of_each_metric, evaluated_metrics
                        ):
                            assert output_metric.weights is not None
                            weights_from_origin.append(
                                _add_path_weights(
                                    output_metric.weights, edge_ids
                                )
                                * output_metric.length_unit_factor
                                + off_graph_km
                                * output_metric.off_graph_weight_per_straight_km
                            )
                for output_metric, weights_from_origin in zip(
                    evaluated_metrics, weights_of_each_metric
                ):
                    output_matrices[output_metric.name].append(
                        weights_from_origin
                    )
        # Overwrite pairs where `get_route` takes the direct straight line
        # instead of the network (including identical points with direct_km=0).
        for origin_index, destination_index, direct_km in _find_direct_pairs(
            snapped_origins, snapped_destinations
        ):
            for output_metric in evaluated_metrics:
                output_matrices[output_metric.name][origin_index][
                    destination_index
                ] = (direct_km * output_metric.off_graph_weight_per_straight_km)
        first_matrix = output_matrices[requested_metrics[0]]
        failed_pairs = sum(
            weights_from_origin.count(None)
            for weights_from_origin in first_matrix
        )
        if failed_pairs:
            # Two frames below the public caller (`get_weight_matrix` or
            # `get_weight_matrices`)
            warnings.warn(
                f"{failed_pairs} pair(s) of points have no route between them:"
                " their weight is None",
                stacklevel=3,
            )
        return output_matrices

    def _snap_points_of_matrix(
        self,
        points: Sequence[dict[str, float] | Sequence[float]],
        argument: str,
        snap_to_node_modes: list[str] | None,
        travel_profile_id: int | None,
    ) -> list[_SnappedPoint]:
        """Snap each point of a weight matrix to its closest node.

        Args:
            points: The points, as dictionaries with `latitude` and `longitude`.
            argument: The name of the argument that holds the points, for the
                message of an error.
            snap_to_node_modes: The names of the node modes that a point may
                snap to, or None for every node mode.
            travel_profile_id: The id of the travel profile of the matrix, or
                None.

        Returns:
            One snapped point for each point, in the order of `points`.
        """
        snap_index = self._get_or_create_travel_profile_network(
            travel_profile_id
        ).snap_indexes.get_index(self, snap_to_node_modes)
        follows_turn_restrictions = has_turn_restrictions(self)
        snapped_points = []
        for point_id, point in enumerate(points):
            coordinates = read_query_point(point, f"{argument}[{point_id}]")
            node_id = snap_index.closest_idx(point=coordinates)
            node_ids_of_junction = [node_id]
            if follows_turn_restrictions:
                # A route starts at the first node of a junction, which has an
                # edge along every street that leaves the junction
                # (`scgraph/network_model/turn_restrictions.py`)
                node_ids_of_junction = list(
                    find_nodes_of_junction(
                        self.node_mode_table,
                        self.node_mode_ids,
                        self.external_node_ids,
                        node_id,
                    )
                )
                node_id = node_ids_of_junction[0]
            snapped_points.append(
                _SnappedPoint(
                    coordinates,
                    cos(radians_per_degree * coordinates[0]),
                    node_id,
                    node_ids_of_junction,
                    haversine(coordinates, self.nodes[node_id]),
                )
            )
        return snapped_points
