"""The queries of a `GeoGraph`: paths between points, their legs and totals, and matrices.

This module is internal. `GeoGraphUtils` and `GeoGraphDistanceCalculations` are mixins of
release 3.6.0. `GeoGraphRouting` is the mixin of `GeoGraph` that answers `get_shortest_path`,
`get_pareto_paths` and `distance_matrix`.
"""

from scgraph.geometry.distances import (
    haversine,
    distance_converter,
    cheap_ruler,
    get_units_per_km,
    earth_radius,
    radians_per_degree,
)
from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.infrastructure.deprecations import warn_deprecated, warn_deprecated_parameter
from scgraph.network_model import array_views
import difflib
import inspect
import logging
import numbers
import operator
import warnings
import types
from array import array
from functools import partial, reduce
from operator import add, itemgetter, le
from decimal import ROUND_FLOOR, Context
from math import inf, isfinite
from typing import TYPE_CHECKING, Literal
from collections.abc import Callable, Sequence
from scgraph.search.errors import PathNotFoundError
from scgraph.search.graph_utils import (
    BUILTIN_LENGTH_ONLY_ALGORITHMS,
    list_graph_algorithms,
    supports_length_only,
)
from scgraph.snapping.node_snapping import get_connected_node_distances
from scgraph.network_model.turn_restrictions import (
    find_route_end_at_junction,
    find_nodes_of_junction,
    has_turn_restrictions,
)

try:
    from scgraph.cpp import find_pareto_paths, find_pareto_paths_on_reduction
except ImportError:
    from scgraph.search.pareto_paths import find_pareto_paths
    from scgraph.search.kept_node_graph import find_pareto_paths_on_reduction

if TYPE_CHECKING:  # Only for annotations.
    from scgraph.search.graph_backend import Graph

logger = logging.getLogger(__name__)


def _add_path_weights(
    weights: array | memoryview, edge_ids: list[int]
) -> float:
    # The total of the weights of the edges of a path, added one after the other in
    # the order of the path, as a search adds them. sum() of floats rounds otherwise
    # since Python 3.12.
    return reduce(add, map(weights.__getitem__, edge_ids), 0.0)


def _cut_legs(edges: list[dict]) -> list[dict]:
    """Cut the edges of a path into legs, and total each leg. A "leg" is a part of
    a route on one edge mode: consecutive edges whose classes have the same edge
    mode.

    Example, a path of four edges: a road of 2 km, two railways of 1 km and 90 km,
    and a road of 2 km. Its legs are a road leg of 2 km, a rail leg of 91 km and a
    road leg of 2 km: the two road legs stay two legs.

    Args:
        edges: The dict of each edge, in the order of the path (see
            `GeoGraph.get_path_edges`).

    Returns:
        One dict for each leg: its `edge_mode`, its total `length`, its totals
        `metric_totals` by name, its lengths by class `class_lengths` and its node
        ids `path`. A leg starts at the node where the leg before it ends.
    """
    legs = []
    for edge in edges:
        if not legs or legs[-1]["edge_mode"] != edge["edge_mode"]:
            legs.append(
                {
                    "edge_mode": edge["edge_mode"],
                    "length": 0.0,
                    "metric_totals": dict.fromkeys(edge["metric_weights"], 0.0),
                    "class_lengths": {},
                    "path": [edge["origin_id"]],
                }
            )
        leg = legs[-1]
        leg["length"] += edge["length"]
        for name, weight in edge["metric_weights"].items():
            leg["metric_totals"][name] += weight
        class_lengths = leg["class_lengths"]
        class_lengths[edge["edge_class"]] = (
            class_lengths.get(edge["edge_class"], 0.0) + edge["length"]
        )
        leg["path"].append(edge["destination_id"])
    return legs


def get_lat_lon_bound_between_pts(
    origin: dict[str, int | float], destination: dict[str, int | float]
) -> float:
    """
    Function:

    - Calculate a rough bounding latitude and longitude difference given two points
    - This is the haversine distance divided by 111, which is roughly the number of kilometers per degree of latitude and longitude at the equator

    Required Arguments:

    - `origin`:
        - Type: dict
        - What: Origin point with "latitude" and "longitude" keys
    - `destination`:
        - Type: dict
        - What: Destination point with "latitude" and "longitude" keys
    """
    return (
        haversine(
            (origin["latitude"], origin["longitude"]),
            (destination["latitude"], destination["longitude"]),
            units="km",
        )
        / 111
    )


def _read_query_point(point: object, name: str) -> list[float]:
    # Read `latitude` and `longitude` via `.get` so any mapping accepted in
    # 3.6.0 works, while raising a clear TypeError or ValueError on bad inputs.
    try:
        latitude = point.get("latitude")  # type: ignore[attr-defined]
        longitude = point.get("longitude")  # type: ignore[attr-defined]
    except AttributeError:
        raise TypeError(
            f"{name} must be a mapping with 'latitude' and 'longitude' keys, "
            f"not {type(point).__name__} ({point!r})."
        ) from None
    if latitude is None or longitude is None:
        raise ValueError(
            f"{name} must contain 'latitude' and 'longitude' keys: "
            f"got {point!r}."
        )
    lat_type = type(latitude)
    lon_type = type(longitude)
    if (
        (lat_type is float or lat_type is int)
        and (lon_type is float or lon_type is int)
        and isfinite(latitude)
        and isfinite(longitude)
    ):
        return [float(latitude), float(longitude)]
    if (
        isinstance(latitude, bool)
        or isinstance(longitude, bool)
        or not isinstance(latitude, numbers.Real)
        or not isinstance(longitude, numbers.Real)
        or not isfinite(latitude)
        or not isfinite(longitude)
    ):
        raise ValueError(
            f"{name} latitude and longitude must be finite numbers: "
            f"got latitude={latitude!r}, longitude={longitude!r}."
        )
    return [float(latitude), float(longitude)]


class GeoGraphUtils:
    def _format_coordinates(
        self,
        coordinate_path: list[list[int | float]],
        output_format: str = "list_of_lists",
    ) -> list:
        """
        Function:

        Arguments:

        - `coordinate_path`
            - Type: list of lists
            - What: A list of lists where each sublist is a point [latitude, longitude]
        - `output_format`
            - Type: str
            - What: The format to return the coordinates in
            - Options:
                - 'list_of_lists': A list of lists with the first value being latitude and the second being longitude
                - 'list_of_lists_long_first': A list of lists with the first value being longitude and the second being latitude
                - 'list_of_dicts': A list of dictionaries with keys 'latitude' and 'longitude'
            - Default: 'list_of_lists'

        """
        if output_format == "list_of_lists":
            return coordinate_path
        elif output_format == "list_of_lists_long_first":
            return [[i[1], i[0]] for i in coordinate_path]
        elif output_format == "list_of_dicts":
            return [
                {"latitude": i[0], "longitude": i[1]} for i in coordinate_path
            ]
        else:
            raise ValueError(
                "Invalid output_format. Must be one of 'list_of_lists', 'list_of_lists_long_first', or 'list_of_dicts'"
            )

    def _get_coordinate_path(
        self, path: list[int], get_intermediate_nodes: bool = False
    ) -> list[list[float]]:
        """
        Function:

        - Return a list of node dictionaries (lat + long) in the order they are visited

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
        nodes = self.nodes
        coordinates = (
            nodes.take(path)
            if isinstance(nodes, array_views.NodePoints)
            else [nodes[node_id] for node_id in path]
        )
        if get_intermediate_nodes:
            return array_views.get_coordinate_path(
                self.intermediate_nodes, path, coordinates
            )
        return coordinates

    def get_path_weight(
        self,
        path_result: dict,
        off_graph_circuity: float | None = None,
        output_units: str = "km",
        *,
        metric: str | None = None,
    ) -> float:
        """
        Function:

        - Compute the total weight of a pre-computed path in this geograph's units
        - With `metric`, compute the total of this metric along the path: `geograph.get_path_weight(result, metric="hours")`

        - This allows computing the weight of a path optimized for one metric
          (e.g., time) using a different geograph's weights (e.g., distance),
          including the two off-graph legs using this geograph's
          circuity.

        Required Arguments:

        - `path_result`
            - Type: dict
            - What: The output from `get_shortest_path` called with `output_path=True`
            - Must contain both a `path` key (list of on-graph node ids) and a
              `coordinate_path` key (list of [lat, lon] pairs)

        Optional Arguments:

        - `off_graph_circuity`
            - Type: float | int | None
            - What: Circuity to apply to the off-graph entry and exit haversine
              distances. Defaults to `self.default_off_graph_circuity`.
            - Default: None

        - `output_units`
            - Type: str
            - What: Units for the returned weight value
            - Default: 'km'

        - `metric`
            - Type: str
            - What: The name of a metric of `metrics`. The total is the weight in
              this metric of the edges of the path, plus the weight of the two
              off-graph legs: their km times `off_graph_circuity` times the
              weight of 1 km of an off-graph leg in the metric
            - Note: The total of a metric other than 'length' is not converted to
              `output_units`. An unknown name raises a ValueError
            - Note: With a metric other than `length`, the result is the total of
              this metric, not a length. `get_shortest_path` returns both: `length`
              and `metric_totals`
            - Default: None (the `default_metric` of the geograph, which is
              'length' unless a loader or the caller set it)

        Returns:

        - The total weight of the path in this geograph's edge units, converted
          to `output_units`
        """
        if off_graph_circuity is None:
            off_graph_circuity = self.default_off_graph_circuity
        if metric is None:
            metric = self.default_metric
        path = path_result.get("path")
        coordinate_path = path_result.get("coordinate_path")
        if not (path is not None):
            raise ValueError(
                "path_result must contain a 'path' key; call get_shortest_path with output_path=True"
            )
        if not (coordinate_path is not None):
            raise ValueError("path_result must contain a 'coordinate_path' key")

        origin = coordinate_path[0]
        destination = coordinate_path[-1]

        off_graph_km = off_graph_circuity * self._get_off_graph_km(
            path, origin, destination
        )
        total = (
            self.get_graph_object(metric).get_path_weight(path)
            + off_graph_km * self._read_metric(metric).off_graph_weight_per_km
        )
        return self._read_metric(metric).convert_total(total, output_units)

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
        - Passed as `heuristic_fn` to `get_shortest_path` with `algorithm_fn='a_star'`, the same bound is computed natively (C++ build) from a cache of the node coordinates, rebuilt when nodes are added or removed; edit nodes through the GeoGraph methods rather than in place.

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
    """The queries of a `GeoGraph`: paths between points, their legs and totals, and matrices."""

    def _get_node_radians(self) -> tuple[array, array]:
        # Also rebuilt when nodes were appended or removed directly; in-place edits of
        # existing nodes are not detected (as for the snapping index)
        if self._node_radians is None or len(self._node_radians[0]) != len(
            self.nodes
        ):
            self._node_radians = (
                array(
                    "d", (radians_per_degree * node[0] for node in self.nodes)
                ),
                array(
                    "d", (radians_per_degree * node[1] for node in self.nodes)
                ),
            )
        return self._node_radians

    def _get_path_total(self, path: list[int], metric: str) -> float:
        # The total of a metric along the edges of a path
        return _add_path_weights(
            self._read_metric_weights(metric), self._find_edge_ids_of_path(path)
        )

    def _get_metric_totals(
        self,
        path: list[int],
        edge_ids: list[int],
        origin: Sequence[float],
        destination: Sequence[float],
        off_graph_circuity: float,
    ) -> dict[str, float]:
        """Return the total of each metric other than `length` along a route: the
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
            for name, metric_record in self._read_metrics().items()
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
        the totals of a route read their km here."""
        if len(path) > 1:
            off_graph_paths = [
                [origin, self.nodes[path[0]]],
                [self.nodes[path[-1]], destination],
            ]
        else:
            off_graph_paths = [
                [
                    origin,
                    *(self.nodes[node_id] for node_id in path),
                    destination,
                ]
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
    ) -> tuple[list[dict], list[dict]]:
        """Return the legs and the transfers of a route, as `get_shortest_path`
        describes them. `_cut_legs` makes the legs on the network from the edges of
        `path`, whose ids are `edge_ids`. An off-graph leg joins each point of the
        query to its node (`_get_off_graph_legs`). The lengths are in the units of
        the geograph, and each coordinate path is a list of [latitude, longitude].
        `_format_leg` then gives a leg the units and the format that the query asks
        for."""
        legs = _cut_legs(list(self._iter_edge_dicts(zip(path, edge_ids))))
        transfers = self._get_transfers(legs)
        for leg in legs:
            leg["coordinate_path"] = self._get_coordinate_path(
                leg.pop("path"), get_intermediate_nodes=get_intermediate_nodes
            )
        off_graph_legs = self._get_off_graph_legs(
            path, origin, destination, off_graph_circuity
        )
        return [off_graph_legs[0], *legs, *off_graph_legs[1:]], transfers

    def _get_transfers(self, legs: list[dict]) -> list[dict]:
        """Return the transfers of a route: each node where a leg on the network
        ends and the next one starts. `legs` are the legs of `_cut_legs`, which
        still have the node ids of their `path`."""
        transfers = []
        node_mode_ids = self._read_node_mode_ids()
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
    ) -> list[dict]:
        """Return the off-graph legs of a route (`_list_off_graph_legs`), with
        the keys of a leg of `_cut_legs` and a `coordinate_path` in place of
        `path`. An off-graph leg has the weight that `_get_metric_totals` gives
        it in the totals of the route."""
        units_per_km = get_units_per_km(self.geograph_units)
        off_graph_legs = []
        for points, km in self._list_off_graph_legs(path, origin, destination):
            off_graph_km = off_graph_circuity * km
            off_graph_legs.append(
                {
                    "edge_mode": "off_graph",
                    "length": off_graph_km * units_per_km,
                    "metric_totals": {
                        name: off_graph_km
                        * metric_record.off_graph_weight_per_km
                        for name, metric_record in self._read_metrics().items()
                    },
                    "class_lengths": {},
                    "coordinate_path": points,
                }
            )
        return off_graph_legs

    def _format_leg(
        self, leg: dict, output_units: str, output_coordinate_path: str
    ) -> None:
        """Give a leg of `_get_legs` the form that a query asks for: its lengths in
        `output_units`, and its coordinate path in the format
        `output_coordinate_path`. Its `metric_totals` get its length. The leg is
        changed in place."""
        leg["length"] = distance_converter(
            leg["length"],
            input_units=self.geograph_units,
            output_units=output_units,
        )
        leg["class_lengths"] = {
            name: distance_converter(
                length,
                input_units=self.geograph_units,
                output_units=output_units,
            )
            for name, length in leg["class_lengths"].items()
        }
        leg["coordinate_path"] = self._format_coordinates(
            coordinate_path=leg["coordinate_path"],
            output_format=output_coordinate_path,
        )
        leg["metric_totals"] = {"length": leg["length"], **leg["metric_totals"]}

    def get_shortest_path(
        self,
        origin_node: dict[str, float],
        destination_node: dict[str, float],
        *,
        output_units: str = "km",
        algorithm_fn: str | Callable = "bidirectional_buckets",
        algorithm_kwargs: dict | None = None,
        off_graph_circuity: float = 1,
        node_addition_type: str = "closest",
        node_addition_circuity: float = 4,
        output_coordinate_path: str = "list_of_lists",
        output_path: bool = False,
        node_addition_lat_lon_bound: float | Literal["auto"] = "auto",
        node_addition_math: str = "euclidean",
        destination_node_addition_type: str = "closest",
        auto_lat_lon_bound_max: float = 2,
        silent: bool | None = None,
        length_only: bool = False,
        get_intermediate_nodes: bool | None = None,
        metric: str | None = None,
        snap_to_node_modes: list[str] | None = None,
        output_legs: bool = False,
        totals_only: bool = False,
        **kwargs,
    ) -> dict:
        """
        Function:

        - Identify the shortest path between two nodes in a sparse network graph

        - Return a dictionary of various path information including:
            - `path`: With `output_path=True`, a list of node ids in the order they are visited
            - `coordinate_path`: A list of coordinates (latitude then longitude) in the order they are visited, in the format of `output_coordinate_path`
            - `length`: The length of the path, in `output_units`
            - `metric_totals`: A dictionary `{name: total}` with the total of each metric of `metrics` along the path. `metric_totals["length"]` is `length`. The total of another metric is in the unit of this metric
            - `legs`: With `output_legs=True`, the legs of the path in their order. A leg is a part of the path on one mode, as a dictionary `{"edge_mode", "length", "metric_totals", "class_lengths", "coordinate_path"}`
                - `edge_mode` is the edge mode of the edges of the leg (see `class_table` in the docstring of the `GeoGraph` constructor). A new leg starts where this edge mode changes. The edges of a geograph without classes make one leg of the mode None
                - The first and the last leg are the off-graph legs, of the mode 'off_graph'
                - An off-graph leg is the straight line from the origin to the first node of the path, or from the last node of the path to the destination
                - A path without an edge is one leg of the mode 'off_graph'
                - `length` and `metric_totals` are the totals of the leg, as those of the path. The length of the path is the sum of the lengths of its legs, and so is each total of `metric_totals`
                - `class_lengths` is a dictionary `{class name: length}`: the length of the leg on each class of edges, in `output_units`. It is empty for an off-graph leg
                - `coordinate_path` holds the coordinates of the leg, in the format of `output_coordinate_path`
            - `transfers`: With `output_legs=True`, a list of dictionaries `{"node_id", "node_mode"}`
                - Each dictionary gives a node where the path goes from a leg of one edge mode to a leg of another
                - It also gives the node mode of this node, such as road, sea or port (see `node_modes`)
                - The two nodes where an off-graph leg meets the network are not transfers

         Required Arguments:

        - `origin_node`
            - Type: dict of int | float
            - What: A dictionary with the keys 'latitude' and 'longitude'
        - `destination_node`
            - Type: dict of int | float
            - What: A dictionary with the keys 'latitude' and 'longitude'

        Optional Arguments:

        - `output_units`
            - Type: str
            - What: The units in which to return the length of the path
            - Default: 'km'
            - Options:
                - 'km': Kilometers
                - 'm': Meters
                - 'mi': Miles
                - 'ft': Feet
        - `algorithm_fn`
            - Type: str | callable
            - What: The algorithm to use for shortest path calculation. Can be a string name of a method on the underlying Graph object, or any callable.
            - A function of `@Graph.algorithm`, passed by its name or by itself, gets the graph of the metric as `self`. It searches the reduced graph.
            - Another callable gets the keyword arguments `origin_id`, `destination_id` and `graph`. `graph` holds the edges of the graph that is not reduced: `graph[u]` is a dict {node id: weight}.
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
                    - Note: Requires that both node_addition_type and destination_node_addition_type are 'closest'
                - 'contraction_hierarchy' -> GraphAlgorithms.contraction_hierarchy
                    - Bidirectional Dijkstra on a preprocessed Contraction Hierarchy graph
                    - Uses one-time preprocessing per metric via `create_contraction_hierarchy()`
                      (called automatically on first use if not already configured)
                    - Very fast for arbitrary origin-destination queries on large graphs
                    - Note: Requires that both node_addition_type and destination_node_addition_type are 'closest'
                - 'tnr' -> TNRGraph.search
                    - Transit Node Routing; extremely fast for global queries on large graphs
                    - Uses one-time preprocessing per metric via `create_tnr_hierarchy()`
                      (called automatically on first use if not already configured)
                    - Note: Requires that both node_addition_type and destination_node_addition_type are 'closest'
                - Any callable that accepts:
                    - `graph`: The graph (list[dict[int, int | float]]) to perform the shortest path on
                    - `origin_id`: The id of the origin node
                    - `destination_id`: The id of the destination node
                    - `**algorithm_kwargs`: Additional keyword arguments
        - `algorithm_kwargs`
            - Type: dict
            - What: Additional keyword arguments to pass to the algorithm function assuming it accepts them
        - `off_graph_circuity`
            - Type: int | float
            - What: The physical distance multiplier applied to final off-graph access legs (origin -> entrance node and exit node -> destination) after the route is solved
            - Default: 1 (more specifically `self.default_off_graph_circuity`)
            - Notes:
                - A circuity is a factor that multiplies the straight-line distance of an off-graph leg
                - During pathfinding, `node_addition_circuity` is used to penalize off-graph travel and select the entry/exit nodes
                - Once the optimal route sequence is determined, the actual reported `length` scales the access distance by `off_graph_circuity`
                - Set to 0 if access legs should not contribute to total route length/time
        - `node_addition_type`
            - Type: str
            - What: The snapping strategy used to connect off-graph origin and destination coordinates to the network
            - Default: 'closest'
            - Options:
                - 'closest' (deprecated alias: 'kdclosest'): Snap to the single closest node using `snap_index`
                - 'quadrant' (deprecated alias: 'kdquadrant'): Snap to the closest node in each spatial quadrant (up to 4 candidates)
                - 'all': Snap to all nodes within the spatial bounding box
        - `node_addition_circuity`
            - Type: int | float
            - What: The algorithmic search penalty applied to candidate off-graph connection legs *during* pathfinding
            - Default: 4 (more specifically `self.default_node_addition_circuity`)
            - Notes:
                - Penalizes off-network travel relative to on-network routing to prevent shortcuts across impassable terrain (e.g. crossing land in a maritime graph)
                - A higher penalty pushes the route to enter the network at a closer node rather than traveling off-graph towards the destination
                - Active when `node_addition_type` is 'quadrant' or 'all' (not needed for 'closest' where only one entry node exists)
                - Only influences route selection; final reported `length` uses `off_graph_circuity`
        - `output_coordinate_path`
            - Type: str
            - What: The format of the output coordinate path
            - Default: 'list_of_lists'
            - Options:
                - 'list_of_dicts': A list of dictionaries with keys 'latitude' and 'longitude'
                - 'list_of_lists': A list of lists with the first value being latitude and the second being longitude
                - 'list_of_lists_long_first': A list of lists with the first value being longitude and the second being latitude
        - `output_path`
            - Type: bool
            - What: Whether to output the path as a list of geograph node ids (for debugging and other advanced uses)
            - Default: False
        - `node_addition_lat_lon_bound`
            - Type: int | float | Literal["auto"]
            - What: Forms a bounding box around the origin and destination nodes as they are added to graph
                - The bound filters candidates only when node_addition_type is 'all'
            - Default: 'auto'
            - If set to 'auto', the bounding box is set based on the distance between the origin and destination nodes capped at `auto_lat_lon_bound_max` for the origin node
            - Note: This is only used when adding a new node (the specified origin and destination) to the graph
        - `auto_lat_lon_bound_max`
            - Type: int | float
            - What: The maximum value for the automatic latitude/longitude bounding box used only for the origin node when `node_addition_lat_lon_bound` is set to 'auto'
            - Default: 2
            - Note: Only used if `node_addition_lat_lon_bound` is set to 'auto'
        - `node_addition_math`
            - Type: str
            - What: Deprecated but kept for backwards compatibility.
        - `destination_node_addition_type`
            - Type: str
            - What: The method to use when adding the destination node to the graph
            - Default: 'closest'
            - Options:
                - 'closest' (deprecated alias: 'kdclosest'): Add the closest node with the snapping index (`snap_index`)
                - 'quadrant' (deprecated alias: 'kdquadrant'): Add the closest node in each quadrant with the snapping index (`snap_index`)
                - 'all': Add the node to all points in the graph within the bounding box
        - `silent`
            - Deprecated and without effect. scgraph reports its messages through `logging`.
        - `length_only`
            - Deprecated: use `totals_only`. If True, only returns the length of a path by length: `{"length": length}`
            - Note: With a `metric` other than 'length', it raises a ValueError
            - Default: False
        - `get_intermediate_nodes`
            - Type: bool
            - What: If True, returns the intermediate nodes in the path (if they exist for each edge)
            - Default: self.default_get_intermediate_nodes
        - `metric`
            - Type: str
            - What: The name of the metric to minimise, a name of `metrics`: the path is the one with the smallest total of this metric. `length` in the result stays the length of the path
            - Default: None (the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it)
            - Notes:
                - EG: `geograph.get_shortest_path(origin_node, destination_node, metric="hours")`
                - The search runs on `get_graph_object(metric)`. An unknown name raises a ValueError
                - When no route by the metric joins the two points, the PathNotFoundError names the metric: an edge that is closed in the metric cannot be taken
                - With `algorithm_fn='a_star'`, the bound of `geograph.haversine` or of `geograph.cheap_ruler` is a length: the geograph multiplies it by the smallest weight of 1 km of an edge in the metric. Another `heuristic_fn` is used as it is: it must give a lower bound of the total of the metric between two nodes
                - The weight of an off-graph leg is its km times the weight of 1 km in the metric (`off_graph_weight_per_km` in `metric_table`), with `node_addition_circuity` during pathfinding and with `off_graph_circuity` in the reported totals
        - `snap_to_node_modes`
            - Type: list of str | None
            - What: The names of the node modes (see `node_modes`) that the origin and the destination may snap to: each one is connected only to nodes of these node modes, for every `node_addition_type`
            - Default: None (the road nodes when the geograph has a node of the node mode `road`, and the nodes that `add_coord_node` added without `node_mode`; every node otherwise)
            - Notes:
                - EG: `geograph.get_shortest_path(origin_node, destination_node, snap_to_node_modes=["road"])` starts and ends the path on a road, also when a railway or a sea lane is closer
                - An empty list, a name that is not in `node_modes`, or node modes that no node has, raise a ValueError
                - The first query that snaps to a node mode builds the snapping index of its nodes. The geograph keeps it until its nodes change
        - `output_legs`
            - Type: bool
            - What: Whether to output the legs of the path and its transfers, under the keys `legs` and `transfers` described above
            - Default: False
        - `totals_only`
            - Type: bool
            - What: If True, only returns the total of the metric of the search: `{"metric_totals": {metric: total}}`. With `output_path` or `output_legs`, it raises a ValueError
            - Default: False
        - `**kwargs`
            - Additional keyword arguments. The call ignores them, and gives a `DeprecationWarning` that names each one. Release 5.0 will raise a `TypeError` for them.
            - When a keyword is close to the name of a parameter, the warning also names this parameter.
        """
        if silent is not None:
            warn_deprecated_parameter("silent", silent)
        if kwargs:
            for name in kwargs:
                # A keyword close to a parameter name is most likely a typo of it
                close_names = difflib.get_close_matches(
                    name,
                    inspect.signature(self.get_shortest_path).parameters,
                    n=1,
                )
                hint = (
                    f" Did you mean {close_names[0]!r}?" if close_names else ""
                )
                warn_deprecated(
                    f"The keyword `{name}`",
                    instead="get_shortest_path ignores it. Release 5.0 will "
                    f"raise a TypeError for it.{hint}",
                )
        if get_intermediate_nodes is None:
            get_intermediate_nodes = self.default_get_intermediate_nodes
        if off_graph_circuity is None:
            off_graph_circuity = self.default_off_graph_circuity
        if node_addition_circuity is None:
            node_addition_circuity = self.default_node_addition_circuity
        algorithm_kwargs = dict(algorithm_kwargs) if algorithm_kwargs else None
        if metric is None:
            metric = self.default_metric
        if length_only or totals_only:
            self._check_totals_arguments(
                metric, length_only, totals_only, output_path, output_legs
            )
        # The graph whose weights are those of the metric
        graph_object = self.get_graph_object(metric)
        search_function = self._build_search_function(
            algorithm_fn, algorithm_kwargs, graph_object, metric
        )
        if node_addition_type != "closest":
            node_addition_type = self._get_node_addition_type(
                node_addition_type
            )
        if destination_node_addition_type != "closest":
            destination_node_addition_type = self._get_node_addition_type(
                destination_node_addition_type
            )
        snap_index = self._snap_indexes.get_index(self, snap_to_node_modes)
        # Parse origin and destination before any snap or bound calculation
        origin = _read_query_point(origin_node, "origin_node")
        destination = _read_query_point(destination_node, "destination_node")
        units = self.geograph_units
        # Get the node addition direct distance between origin and destination
        direct_length = haversine(
            origin,
            destination,
            circuity=node_addition_circuity,
            units=units,
        )
        # Calculate the circuity ratio for the node addition
        circuity_ratio = (
            off_graph_circuity / node_addition_circuity
            if node_addition_circuity != 0
            else 1.0
        )
        debug_enabled = logger.isEnabledFor(logging.DEBUG)
        use_single_node_int = (
            node_addition_type == "closest"
            and destination_node_addition_type == "closest"
            and isinstance(algorithm_fn, str)
            and algorithm_fn in BUILTIN_LENGTH_ONLY_ALGORITHMS
            and not has_turn_restrictions(self)
        )
        if use_single_node_int:
            nodes = self.nodes
            origin_node_id = snap_index.closest_idx(origin)
            destination_node_id = snap_index.closest_idx(destination)
            origin_distance = haversine(
                origin,
                nodes[origin_node_id],
                circuity=node_addition_circuity,
                units=units,
            )
            destination_distance = haversine(
                destination,
                nodes[destination_node_id],
                circuity=node_addition_circuity,
                units=units,
            )
            is_direct = direct_length <= (
                origin_distance
                if origin_distance < destination_distance
                else destination_distance
            )
            if metric != "length":
                off_graph_weight_per_unit = self._read_metric(
                    metric
                ).off_graph_weight_per_km / get_units_per_km(units)
                if off_graph_weight_per_unit != 1.0:
                    direct_length *= off_graph_weight_per_unit
                    origin_distance *= off_graph_weight_per_unit
                    destination_distance *= off_graph_weight_per_unit
            if debug_enabled:
                graph_object._reset_node_scans()
            if is_direct:
                output = {"path": [], "length": direct_length * circuity_ratio}
            else:
                had_ch_settings = graph_object._has_ch_settings
                had_tnr_settings = graph_object._has_tnr_settings
                pass_length_only = (totals_only or length_only) and (
                    algorithm_kwargs is None
                    or "length_only" not in algorithm_kwargs
                )
                try:
                    output = self._find_route(
                        search_function,
                        algorithm_kwargs,
                        origin_node_id,
                        destination_node_id,
                        metric,
                        pass_length_only=pass_length_only,
                    )
                finally:
                    self._store_implicit_hierarchy_settings(
                        metric, graph_object, had_ch_settings, had_tnr_settings
                    )
                output["length"] += (
                    origin_distance + destination_distance
                ) * circuity_ratio
            if debug_enabled:
                self._log_query_values(
                    algorithm_fn,
                    graph_object,
                    origin,
                    destination,
                    {origin_node_id: origin_distance},
                    {destination_node_id: destination_distance},
                )
        else:
            # If auto lat lon bounds are needed, then calculate them.
            if (
                node_addition_type == "all"
                or destination_node_addition_type == "all"
            ):
                if node_addition_lat_lon_bound == "auto":
                    node_addition_lat_lon_bound = min(
                        get_lat_lon_bound_between_pts(
                            origin_node, destination_node
                        )
                        * 1.01,
                        auto_lat_lon_bound_max,
                    )
            # Snap the origin and destination to their closest nodes in the graph
            origin_id = get_connected_node_distances(
                self,
                origin,
                node_addition_type,
                node_addition_circuity,
                node_addition_lat_lon_bound,
                snap_index,
            )
            destination_id = get_connected_node_distances(
                self,
                destination,
                destination_node_addition_type,
                node_addition_circuity,
                node_addition_lat_lon_bound,
                snap_index,
            )
            # If direct distance is better than any entry or exit distance, bypass graph search
            is_direct = direct_length <= min(
                min(origin_id.values()), min(destination_id.values())
            )
            # In the search, the weight of an off-graph leg is its km times the
            # weight of 1 km. The test above compares lengths: a metric whose
            # off-graph legs have a weight of zero must not make every route direct.
            if metric != "length":
                direct_length, origin_id, destination_id = (
                    self._convert_to_metric(
                        metric, direct_length, origin_id, destination_id
                    )
                )
            if debug_enabled:
                graph_object._reset_node_scans()
            if is_direct:
                output = {"path": [], "length": direct_length * circuity_ratio}
            else:
                had_ch_settings = graph_object._has_ch_settings
                had_tnr_settings = graph_object._has_tnr_settings
                pass_length_only = (
                    (totals_only or length_only)
                    and (
                        algorithm_kwargs is None
                        or "length_only" not in algorithm_kwargs
                    )
                    and (
                        circuity_ratio == 1.0
                        or (len(origin_id) == 1 and len(destination_id) == 1)
                    )
                    and supports_length_only(algorithm_fn, search_function)
                )
                try:
                    output = self._find_route(
                        search_function,
                        algorithm_kwargs,
                        origin_id,
                        destination_id,
                        metric,
                        pass_length_only=pass_length_only,
                    )
                finally:
                    self._store_implicit_hierarchy_settings(
                        metric, graph_object, had_ch_settings, had_tnr_settings
                    )
                if circuity_ratio != 1.0:
                    path = output.get("path")
                    entry_node = path[0] if path else next(iter(origin_id))
                    exit_node = path[-1] if path else next(iter(destination_id))
                    output["length"] += (
                        origin_id[entry_node] + destination_id[exit_node]
                    ) * (circuity_ratio - 1.0)
            if debug_enabled:
                algorithm_name = (
                    algorithm_fn if isinstance(algorithm_fn, str) else "custom"
                )
                self._log_query_values(
                    algorithm_name,
                    graph_object,
                    origin,
                    destination,
                    origin_id,
                    destination_id,
                )
        # The search returned the total of the metric
        if metric == "length" and output_units == units:
            metric_total = output["length"]
        else:
            metric_total = self._read_metric(metric).convert_total(
                output["length"], output_units
            )
        if totals_only:
            return {"metric_totals": {metric: metric_total}}
        if length_only:
            return {"length": metric_total}
        return self._build_route_result(
            output,
            origin,
            destination,
            off_graph_circuity=off_graph_circuity,
            output_units=output_units,
            output_coordinate_path=output_coordinate_path,
            output_path=output_path,
            output_legs=output_legs,
            get_intermediate_nodes=get_intermediate_nodes,
            search_metric=metric,
            search_total=metric_total,
        )

    def _build_route_result(
        self,
        route: dict,
        origin: Sequence[float],
        destination: Sequence[float],
        *,
        off_graph_circuity: float,
        output_units: str,
        output_coordinate_path: str,
        output_path: bool,
        output_legs: bool,
        get_intermediate_nodes: bool,
        search_metric: str | None = None,
        search_total: float | None = None,
        edge_ids: list[int] | None = None,
    ) -> dict:
        """Return the result of a route, as `get_shortest_path` describes it.

        Args:
            route: A dict with the node ids of the route under `path`, such as the
                result of a search. The method adds the other keys to it.
            origin, destination: The [latitude, longitude] of the query points.
            off_graph_circuity, output_units, output_coordinate_path, output_path,
                output_legs, get_intermediate_nodes: The arguments of
                `get_shortest_path`.
            search_metric: The metric that a search minimised, or None. Its total
                in `metric_totals` is then `search_total`, not the sum of the
                weights along the route.
            search_total: The total of `search_metric` that the search returned,
                converted by `convert_total`.
            edge_ids: The id of each edge of the route, or None. The method then
                finds them when the result needs them.

        Returns:
            `route`, with `length`, `metric_totals`, `coordinate_path`, and
            `long_first`, `legs` and `transfers` on request. `path` stays only with
            `output_path`.
        """
        path = route["path"]
        # The key `length` of release 3.6.0 holds the length of the route, which
        # `get_path_weight` computes for a search by another metric
        if search_metric == "length":
            length = search_total
        else:
            length = self.get_path_weight(
                {"path": path, "coordinate_path": [origin, destination]},
                off_graph_circuity=off_graph_circuity,
                output_units=output_units,
                metric="length",
            )
        route["length"] = length
        route["metric_totals"] = {"length": length}
        has_metrics = bool(self._read_metrics())
        if edge_ids is None and (has_metrics or output_legs):
            edge_ids = self._find_edge_ids_of_path(path)
        if has_metrics:
            route["metric_totals"].update(
                self._get_metric_totals(
                    path, edge_ids, origin, destination, off_graph_circuity
                )
            )
        if search_metric is not None:
            route["metric_totals"][search_metric] = search_total
        route["coordinate_path"] = (
            [origin]
            + self._get_coordinate_path(
                path, get_intermediate_nodes=get_intermediate_nodes
            )
            + [destination]
        )
        if output_coordinate_path != "list_of_lists":
            route["coordinate_path"] = self._format_coordinates(
                coordinate_path=route["coordinate_path"],
                output_format=output_coordinate_path,
            )
            if output_coordinate_path == "list_of_lists_long_first":
                route["long_first"] = True
        if output_legs:
            route["legs"], route["transfers"] = self._get_legs(
                path,
                edge_ids,
                origin,
                destination,
                off_graph_circuity,
                get_intermediate_nodes,
            )
            for leg in route["legs"]:
                self._format_leg(leg, output_units, output_coordinate_path)
        if not output_path:
            del route["path"]
        return route

    def get_pareto_paths(
        self,
        origin_node: dict[str, float],
        destination_node: dict[str, float],
        metrics: list[str],
        *,
        max_paths: int | None = None,
        dominance_tolerance: float = 0.0,
        max_search_labels: int | None = 30_000_000,
        output_units: str = "km",
        off_graph_circuity: float | None = None,
        snap_to_node_modes: list[str] | None = None,
        output_coordinate_path: str = "list_of_lists",
        output_path: bool = False,
        output_legs: bool = False,
        get_intermediate_nodes: bool | None = None,
    ) -> list[dict]:
        """
        Function:

        - Identify every best trade-off between two points for several metrics, such as hours and euros: every Pareto path
        - A path dominates another path when its total is not above the other's in any metric of `metrics`, and below it in one at least. A Pareto path is a path that no other path dominates. The totals of the Pareto paths form the Pareto front
        - Return a list with one dictionary for each Pareto path.
          The list is sorted by the total of the first metric of `metrics`, then of the second, and so on.
          Each dictionary has the keys of a result of `get_shortest_path`: `length`, `metric_totals`, `coordinate_path`, and `path`, `legs` and `transfers` on request.
          `metric_totals` gives the total of every metric of the geograph, also of a metric that `metrics` does not name
        - EG: `geograph.get_pareto_paths(origin_node, destination_node, ["hours", "euros"])` returns the fastest path, the cheapest path, and every path between them that no other path makes both faster and cheaper
        - Notes:
            - A search by a weighted sum of the metrics finds only the Pareto paths on the convex hull of the front. This call finds them all
            - Of several paths with the same totals in the metrics of `metrics`, one is returned
            - Each query point snaps to its closest node.
              Sometimes the straight line between the two points is not longer than the line from one of the points to its closest node.
              The result is then this straight line alone, as in `get_shortest_path`
            - The search keeps several paths at each node, so it takes longer than `get_shortest_path` and needs more memory. Its time and its memory grow with the count of metrics and with the length of the path. `max_paths` and `dominance_tolerance` bound a large front. `max_search_labels` bounds the memory of the search
            - On a network of roads and of other edge modes, each road node keeps the paths of many combinations of edge modes.
              A label is a path from the origin to one node that the search keeps.
              The count of labels grows with the length of the path.
              When the search reaches `max_search_labels`, it returns the Pareto paths that it found so far, and warns.
              A loaded network is already reduced, because its loader reduces it.
              A network loaded without the node mode `road` makes fewer labels
            - On a reduced geograph (`create_reduction()`), the search runs on the kept nodes of the reduction and returns the same Pareto paths, with fewer labels.
              Of several paths with the same totals, it may return another one.
              The reduced geograph adds the weights of the edges of a route in another order than the network.
              So a total can differ in its last digits, by the rounding of a sum.
              When two totals differ only by this rounding, the reduced geograph and the network can return one path more or less.
              With `max_paths`, they can also differ in one path whose total of the first metric equals the total of another path.
              The first search after `create_reduction()`, or after a change of the metrics, builds the graph of the kept nodes once.
              A geograph whose metrics are `length` and sums of `length` alone searches the network, because its reduction holds the lengths alone
            - A reduction that does not store its routes to the boundary (`routes_to_the_boundary` of `create_reduction()`) makes the search walk the chain of each reduced end.
              The search then makes more labels than on a reduction with stored routes, so `max_search_labels` can stop it with fewer paths
            - `scgraph/cpp/src/pareto_paths.hpp` explains the algorithm: the label-setting algorithm of Martins, with lower bounds as in A*

        Required Arguments:

        - `origin_node`
            - Type: dict of int | float
            - What: A dictionary with the keys 'latitude' and 'longitude'
        - `destination_node`
            - Type: dict of int | float
            - What: A dictionary with the keys 'latitude' and 'longitude'
        - `metrics`
            - Type: list of str
            - What: The names of two metrics or more of the geograph, each one once. 'length' is a metric
            - Note: An unknown name, a name given twice, or fewer than two names raise a ValueError

        Optional Arguments:

        - `max_paths`
            - Type: int | None
            - What: The largest count of paths to return, 1 or more. The result then holds the `max_paths` Pareto paths with the smallest totals of the first metric of `metrics`, and the search stops when it has found them
            - Default: None (every Pareto path)
        - `dominance_tolerance`
            - Type: float
            - What: A path is not returned when a returned path has, in every metric of `metrics`, a total at most `1 + dominance_tolerance` times its own. Each Pareto path then has a returned path within this factor of it in every metric
            - Default: 0 (every Pareto path)
            - Note: EG: With 0.01, a path is left out when a returned path is within 1 % of it in every metric
        - `max_search_labels`
            - Type: int | None
            - What: The count of labels at which the search stops, 1 or more. A label is a path from the origin to one node, which the search keeps while no other path to this node is better on every metric
            - Default: 30,000,000. None sets no limit
            - Note: A search that stops returns the Pareto paths that it found, and warns. These paths are every Pareto path below a total of the first metric of `metrics`, which the warning gives. A search that stops before it finds a path raises a MemoryError
            - Note: With two metrics, one million labels take about 40 MB of memory with the C++ extension, and about 150 MB in pure Python. The default is sized for the C++ extension: its 30 million labels take about 1.2 GB with it, and about 4.5 GB in pure Python
        - `output_units`
            - Type: str
            - What: The units of `length`, as in `get_shortest_path`
            - Default: 'km'
        - `off_graph_circuity`
            - Type: int | float | None
            - What: The multiplier of the length of the two off-graph legs in the totals, as in `get_shortest_path`
            - Default: None, which takes `self.default_off_graph_circuity`
        - `snap_to_node_modes`
            - Type: list of str | None
            - What: The names of the node modes that the origin and the destination may snap to
            - Default: None, with the rule of `get_shortest_path`
        - `output_coordinate_path`
            - Type: str
            - What: The format of each coordinate path: 'list_of_lists', 'list_of_lists_long_first' or 'list_of_dicts', as in `get_shortest_path`
            - Default: 'list_of_lists'
        - `output_path`
            - Type: bool
            - What: Whether to output the node ids of each path under the key `path`
            - Default: False
        - `output_legs`
            - Type: bool
            - What: Whether to output the legs and the transfers of each path, as in `get_shortest_path`
            - Default: False
        - `get_intermediate_nodes`
            - Type: bool
            - What: If True, each coordinate path holds the shape of each edge (if it exists)
            - Default: self.default_get_intermediate_nodes

        Raises:

        - `TypeError`: `metrics` is a string: give a list of names
        - `ValueError`: An argument is wrong. The message names it
        - `PathNotFoundError`: No path joins the two points with edges that are open in every metric of `metrics`
        - `MemoryError`: The search made more than `max_search_labels` labels before it found a path
        """
        max_paths, max_search_labels = self._check_pareto_arguments(
            metrics, max_paths, dominance_tolerance, max_search_labels
        )
        origin = _read_query_point(origin_node, "origin_node")
        destination = _read_query_point(destination_node, "destination_node")
        if get_intermediate_nodes is None:
            get_intermediate_nodes = self.default_get_intermediate_nodes
        if off_graph_circuity is None:
            off_graph_circuity = self.default_off_graph_circuity
        snap_index = self._snap_indexes.get_index(self, snap_to_node_modes)
        # Each point snaps to its closest node. With turn restrictions, a path may
        # start or end at each node of the junction of this node
        origin_node_distances, destination_node_distances = (
            get_connected_node_distances(
                self,
                point,
                node_addition_type="closest",
                circuity=1,
                lat_lon_bound=0,
                snap_index=snap_index,
            )
            for point in (origin, destination)
        )
        # The test of `get_shortest_path` for the straight line
        if haversine(origin, destination, units=self.geograph_units) <= min(
            *origin_node_distances.values(),
            *destination_node_distances.values(),
        ):
            paths = [([], [])]
        else:
            origin_node_ids = sorted(origin_node_distances)
            destination_node_ids = sorted(destination_node_distances)
            reduction_with_weights = self._get_reduction_with_weights(metrics)
            paths, first_key_at_stop = self._search_pareto_paths(
                metrics,
                origin_node_ids,
                destination_node_ids,
                reduction_with_weights,
                max_paths=max_paths or 0,
                dominance_tolerance=dominance_tolerance,
                max_search_labels=max_search_labels or 0,
            )
            # The search stopped at max_search_labels: the paths found are the
            # Pareto paths whose first total is below first_key_at_stop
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
                        f"{max_search_labels} labels before it found a path."
                    )
                    error.add_note(
                        "A label is a path from the origin to one node that the "
                        f"search keeps. To find a path, {advice}"
                    )
                    raise error
                # The bound in the units of `metric_totals`. Each path also has
                # two off-graph legs. The nodes of one junction share one point,
                # so every pair of an origin node and a destination node gives
                # the same legs.
                first_metric = self._read_metric(metrics[0])
                off_graph_km = off_graph_circuity * self._get_off_graph_km(
                    [origin_node_ids[0], destination_node_ids[0]],
                    origin,
                    destination,
                )
                bound = first_metric.convert_total(
                    first_key_at_stop
                    + off_graph_km * first_metric.off_graph_weight_per_km,
                    output_units,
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
                    f"{len(paths)} path(s): every Pareto path whose total of "
                    f"{metrics[0]!r} is below {bound_text}. Paths above it may "
                    f"be missing. For every Pareto path, {advice} For the "
                    "first Pareto paths only, give max_paths.",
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
        return [
            self._build_route_result(
                {"path": path},
                origin,
                destination,
                off_graph_circuity=off_graph_circuity,
                output_units=output_units,
                output_coordinate_path=output_coordinate_path,
                output_path=output_path,
                output_legs=output_legs,
                get_intermediate_nodes=get_intermediate_nodes,
                edge_ids=edge_ids,
            )
            for path, edge_ids in paths
        ]

    def _search_pareto_paths(
        self,
        metrics: list[str],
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
        `_get_reduction_with_weights` returned for `metrics`. A reduced geograph
        searches the graph of the kept nodes of its reduction. It searches the
        network when an origin node and a destination node are in one chain,
        or when its reduction has the lengths alone: the metrics of the query
        are then lengths and sums of lengths."""
        if reduction_with_weights is not None:
            reduction, kept_node_graph, weights, inverse_weights = (
                reduction_with_weights
            )
        if (
            reduction_with_weights is None
            or len(reduction.weights_of_metrics) == 1
            or self.graph_object.is_same_chain(
                set(origin_node_ids), set(destination_node_ids)
            )
        ):
            node_first_edge_ids, edge_destination_node_ids, _ = (
                self._read_edge_arrays()
            )
            found_paths, first_key_at_stop = find_pareto_paths(
                node_first_edge_ids,
                edge_destination_node_ids,
                [self._read_metric_weights(metric) for metric in metrics],
                origin_node_ids,
                destination_node_ids,
                max_paths=max_paths,
                dominance_tolerance=dominance_tolerance,
                max_search_labels=max_search_labels,
            )
            return found_paths, first_key_at_stop
        metric_weights = [
            self._read_metric_weights(metric) for metric in metrics
        ]
        found_paths, first_key_at_stop = find_pareto_paths_on_reduction(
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
        # The totals of each path along the edges of the network, as the
        # search on the network adds them. The totals of the reduction add the
        # weights of a route from its kept node, so they can differ in the last
        # bit, and two paths can then both stay. A path is dropped when another
        # path is not above it in any metric: of two paths with the same
        # totals, the first one stays.
        edge_ids_of_paths = []
        totals_of_paths = []
        for path in found_paths:
            edge_ids = self._find_edge_ids_of_path(path)
            edge_ids_of_paths.append(edge_ids)
            totals_of_paths.append(
                tuple(
                    _add_path_weights(weights, edge_ids)
                    for weights in metric_weights
                )
            )
        kept_paths = [
            (totals, path, edge_ids)
            for path_id, (path, edge_ids, totals) in enumerate(
                zip(found_paths, edge_ids_of_paths, totals_of_paths)
            )
            if not any(
                other_id != path_id
                and all(map(le, other_totals, totals))
                and (other_totals != totals or other_id < path_id)
                for other_id, other_totals in enumerate(totals_of_paths)
            )
        ]
        kept_paths.sort(key=itemgetter(0))
        return [
            (path, edge_ids) for _, path, edge_ids in kept_paths
        ], first_key_at_stop

    def _check_pareto_arguments(
        self,
        metrics: list[str],
        max_paths: int | None,
        dominance_tolerance: float,
        max_search_labels: int | None,
    ) -> tuple[int | None, int | None]:
        """Raise the error that names a wrong argument of `get_pareto_paths`."""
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
            ("max_paths", max_paths),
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
        return normalized_limits[0], normalized_limits[1]

    def _build_search_function(
        self,
        algorithm_fn: str | Callable,
        algorithm_kwargs: dict | None,
        graph_object: "Graph",
        metric: str,
    ) -> Callable:
        """Return the function that searches a route on `graph_object`, the graph
        of `metric`, for the argument `algorithm_fn` of `get_shortest_path`. The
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
                    # The total of a route of the length d is at least d times
                    # `min_weight_per_length_unit`: the radius times it is the bound.
                    radius = earth_radius[
                        self.geograph_units
                    ] * self._read_metric(
                        metric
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
                        metric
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
    ) -> tuple[float, dict[int, float], dict[int, float]]:
        """Return the length of the direct line and the lengths from each query
        point to its nodes as weights of `metric`: in the search, the weight of
        an off-graph leg is its length times the weight of 1 length unit of an
        off-graph leg in the metric. A weight of 1 per length unit, as for
        `length`, returns the arguments without a copy."""
        off_graph_weight_per_unit = self._read_metric(
            metric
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

    def _check_totals_arguments(
        self,
        metric: str,
        length_only: bool,
        totals_only: bool,
        output_path: bool,
        output_legs: bool,
    ) -> None:
        """Raise a ValueError when `totals_only` comes with an argument that needs
        the path, or when `length_only` comes with a metric other than `length`.
        Warn that `length_only` is deprecated."""
        if totals_only and (output_path or output_legs):
            raise ValueError(
                "totals_only=True returns no path: it cannot be used with "
                f"{'output_path' if output_path else 'output_legs'}=True"
            )
        if length_only:
            # `length_only` of release 3.6.0 gives a length, and no other total
            if metric != "length":
                raise ValueError(
                    "length_only=True gives the length of a route by length. "
                    f"For the metric {metric!r}, use totals_only=True"
                )
            warn_deprecated(
                "The parameter `length_only`",
                stacklevel=4,
                instead="Use `totals_only=True`: it returns "
                "{'metric_totals': {metric: total}}",
            )

    def _find_route(
        self,
        search_function: Callable,
        algorithm_kwargs: dict | None,
        origin_id: int | dict[int, float],
        destination_id: int | dict[int, float],
        metric: str,
        *,
        pass_length_only: bool = False,
    ) -> dict:
        """Return the result of the search between the nodes of the two query
        points: `{"path": node ids, "length": total of the metric}`. When no route
        joins them, the PathNotFoundError names the metric, or gets a note on a
        disconnected graph."""
        try:
            if algorithm_kwargs:
                if pass_length_only:
                    return search_function(
                        origin_id=origin_id,
                        destination_id=destination_id,
                        length_only=True,
                        **algorithm_kwargs,
                    )
                return search_function(
                    origin_id=origin_id,
                    destination_id=destination_id,
                    **algorithm_kwargs,
                )
            if isinstance(origin_id, int):
                if pass_length_only:
                    return search_function(
                        origin_id, destination_id, length_only=True
                    )
                return search_function(origin_id, destination_id)
            if pass_length_only:
                return search_function(
                    origin_id=origin_id,
                    destination_id=destination_id,
                    length_only=True,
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
                " destination_node_addition_type='all' and"
                " node_addition_lat_lon_bound=180 ensures a solution, at a much"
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
        Logs at DEBUG the values of a shortest-path query: what the query did, which
        its result does not show.

        - `algorithm_name`: the name of the search, or "custom" for a search function
        - `graph_object`: the graph that the query searched, which counts the node scans
        - `origin`, `destination`: the [latitude, longitude] of the two ends of the query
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

    def distance_matrix(
        self,
        nodes: list[dict[str, float]],
        off_graph_circuity: float = 1,
        output_units: str = "km",
        silent: bool | None = None,
        *,
        metric: str | None = None,
        output_metric: str | None = None,
        snap_to_node_modes: list[str] | None = None,
    ) -> list[list[int | float | None]]:
        """
        Function:

        - Calculate the distance matrix for a list of nodes in a very efficient way using cached shortest path trees and cached node addition distances
        - This should run in O(((n+m)*log(n)*i) + (i*i)) time where i is the number of nodes in the distance matrix, n is the number of nodes in the graph, and m is the number of edges in the graph
           - Compare this to a naive matrix implementation time of O(((n+m)*log(n)*(i*i)) where paths are fetched for each pair of nodes in the distance matrix without caching
        - This is useful for calculating the distance between multiple nodes at the same time

        Required Arguments:

        - `nodes`
            - Type: list[dict[str, float | int]]
            - What: A list of dictionaries with the keys 'latitude' and 'longitude'
            - EG: [{"latitude": 39.2904, "longitude": -76.6122}, {"latitude": 39.2905, "longitude": -76.6123}]

        Optional Arguments:

        - `off_graph_circuity`
            - Type: float | int
            - What: The circuity to apply to the distance calculations for nodes that are not in the graph
            - Default: 1
        - `output_units`
            - Type: str
            - What: The units of the output distance matrix
            - Default: 'km'
            - Options: 'km', 'm', 'mi', 'ft'
            - Note: Ignored when the matrix holds the totals of a metric other than 'length'
        - `silent`
            - Deprecated and without effect. scgraph reports its messages through `logging`.
        - `metric`
            - Type: str
            - What: The name of the metric to minimise, a name of `metrics`: the path between two nodes is the one with the smallest total of this metric
            - Note: With a metric other than `length`, a value of the matrix is the total of this metric, not a length. `get_shortest_path` returns both: `length` and `metric_totals`
            - Default: None (the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it)
        - `output_metric`
            - Type: str | None
            - What: The name of the metric that the matrix holds: the entry at (i, j) is the total of this metric along the path between node i and node j
            - Default: None (the metric of `metric`)
            - Notes:
                - EG: `geograph.distance_matrix(nodes, metric="hours", output_metric="length")` gives the lengths of the fastest paths
                - With an `output_metric` other than `metric`, the call is slower: it reads the path of each pair, where it otherwise reads only its total
        - `snap_to_node_modes`
            - Type: list of str | None
            - What: The names of the node modes (see `node_modes`) that the nodes of the matrix may snap to, as in `get_shortest_path`
            - Default: None (as in `get_shortest_path`)

        Returns:

        - A list of lists representing the distance matrix between the nodes
        - The distance matrix is a square matrix where the entry at (i, j) is the distance between node i and node j
        - A pair of nodes without a path has the distance None, and the call warns once with the number of such pairs
        - The distances are in the units specified by `output_units`
        - An unknown `metric` or `output_metric` raises a ValueError
        - EG:
        ```
        [
            [0.0, 0.1, ...],
            [0.1, 0.0, ...],
            ...
        ]
        """
        warn_deprecated_parameter("silent", silent)
        failed_pairs = 0
        output_matrix = [[None] * len(nodes) for _ in range(len(nodes))]
        if metric is None:
            metric = self.default_metric
        graph_object = self.get_graph_object(metric)
        if output_metric is None:
            output_metric = metric
        output_metric_record = self._read_metric(output_metric)
        dist_multiplier = output_metric_record.convert_total(1, output_units)
        # The weight of an off-graph leg is its km times the weight of 1 km
        off_graph_weight_per_km = (
            output_metric_record.off_graph_weight_per_km * dist_multiplier
        )
        snap_index = self._snap_indexes.get_index(self, snap_to_node_modes)
        follows_turn_restrictions = has_turn_restrictions(self)
        # Get the entry idx for each node as well as the distance to that node given the off-graph circuity
        # [(entry_idx, distance), ...]
        entry_idx_and_distance = []
        for node in nodes:
            node_idx = snap_index.closest_idx(
                point=[node["latitude"], node["longitude"]]
            )
            if follows_turn_restrictions:
                # A route starts at the first node of a junction, which has an
                # edge along every street that leaves the junction
                # (`scgraph/network_model/turn_restrictions.py`)
                node_idx = find_nodes_of_junction(
                    self.node_mode_table,
                    self._read_node_mode_ids(),
                    self.external_node_ids,
                    node_idx,
                ).start
            distance = (
                haversine(
                    [node["latitude"], node["longitude"]],
                    self.nodes[node_idx],
                    circuity=off_graph_circuity,
                )
                * off_graph_weight_per_km
            )
            entry_idx_and_distance.append((node_idx, distance))

        if output_metric == metric:
            # The nodes where a route can end: each node of the junction of a
            # point with turn restrictions, and the point's node otherwise.
            # One call gives the length of every pair at once.
            ends_of_each_point = [
                (
                    find_nodes_of_junction(
                        self.node_mode_table,
                        self._read_node_mode_ids(),
                        self.external_node_ids,
                        node_idx,
                    )
                    if follows_turn_restrictions
                    else [node_idx]
                )
                for node_idx, _ in entry_idx_and_distance
            ]
            end_ids = sorted({i for ends in ends_of_each_point for i in ends})
            column_of_end = {end_id: j for j, end_id in enumerate(end_ids)}
            route_lengths = graph_object._find_route_lengths(
                [node_idx for node_idx, _ in entry_idx_and_distance], end_ids
            )
        for node_idx_start, (entry_idx_start, entry_length_start) in enumerate(
            entry_idx_and_distance
        ):
            for node_idx_end, (entry_idx_end, entry_length_end) in enumerate(
                entry_idx_and_distance
            ):
                if entry_idx_start == entry_idx_end:
                    output_matrix[node_idx_start][node_idx_end] = 0.0
                    continue
                if output_metric == metric:
                    length = min(
                        route_lengths[node_idx_start][column_of_end[end_id]]
                        for end_id in ends_of_each_point[node_idx_end]
                    )
                    if length == float("inf"):
                        failed_pairs += 1
                    else:
                        output_matrix[node_idx_start][node_idx_end] = (
                            (length * dist_multiplier)
                            + entry_length_start
                            + entry_length_end
                        )
                    continue
                if follows_turn_restrictions:
                    entry_idx_end = find_route_end_at_junction(
                        self, graph_object, entry_idx_start, entry_idx_end
                    )
                try:
                    path = graph_object.cached_shortest_path(
                        origin_id=entry_idx_start,
                        destination_id=entry_idx_end,
                    )["path"]
                    length = self._get_path_total(path, output_metric)
                    output_matrix[node_idx_start][node_idx_end] = (
                        (length * dist_multiplier)
                        + entry_length_start
                        + entry_length_end
                    )
                except PathNotFoundError:
                    failed_pairs += 1
        if failed_pairs:
            warnings.warn(
                f"{failed_pairs} pair(s) of nodes have no path between them:"
                " their distance is None",
                stacklevel=2,
            )
        return output_matrix
