"""The geograph of a released network whose zones load when a route needs them.

`load_geograph(name, load_zones_when_needed=True)` returns a `GeoGraphByZones`.
`scgraph.network_model.network_zones` defines a zone, and
`scgraph.network_model.zone_reduction` defines the reduced graph of a zone, and of a group
of zones.

WHAT IT ANSWERS

A route through a large network uses few zones of it. `GeoGraphByZones.get_route` returns
the route of the whole network, and downloads only the zones that it needs.

HOW A ROUTE IS FOUND

The object keeps one ordinary `GeoGraph`. This geograph holds the "read zones", with all
their nodes and edges. The ports, the airports and the rail terminals are always in read
zones. A group without a read zone is in the geograph as one reduced graph. In a group with
a read zone, each other zone is there as its own reduced graph.

The contracted edges of one node mode have one class, such as `contracted_road`. They stand
for roads of several classes, such as motorways and streets. In each metric, they get the
smallest weight per km of these classes. `scgraph.metrics.metric.set_weights_of_contracted_edges`
computes it, with an example.

1. Read the zones near the origin and near the destination, until the closest node of each
   point is known.
2. Call `get_route` on the geograph.
3. If the route goes through a node of a reduced graph, read the zone of this node, and go
   back to step 2. Otherwise, return the route.

Example: a truck goes from a city in the zone 1 to a city in the zone 9. Step 1 reads
these two zones. The first route goes through a node of the reduced graph of the zone 5.
The object reads this zone. The next route stays in the zones 1, 5 and 9, so it is the
answer.

HOW THE CLOSEST NODE IS KNOWN

The object reads the zones that can hold a node within a distance D of the point. D is 100 m
at first. The closest node of the geograph is then at a distance d. If d is D or less, no
other zone can hold a closer node. Otherwise, D grows to d, but by half at most, and the
object reads the zones again.

Example: the closest node is at 200 m. D is 100 m, then 150 m, then 200 m.

D grows in small steps because the first node found can be much farther than the closest
one. So a point far from every road reads few zones that are farther than its closest node.

WHY THE ROUTE IS THE BEST ONE

Take any route of the whole network between the two points. The geograph has a route
between them that does not weigh more. This route takes the same edges in the read zones.
In any other zone or group, it takes contracted edges, from the node where the route enters to the
node where it leaves. `zone_reduction` shows that these edges weigh no more than the part
that they replace.

So the best route of the geograph weighs no more than any route of the whole network. When
all its nodes are in read zones, it has no contracted edge. It is then a route of the whole
network with its exact weight, so it is the best one. Step 3 reads at least one new zone
each time, so the search ends.
"""

import logging
from array import array
from bisect import bisect_right
from collections.abc import Sequence
from copy import deepcopy
from inspect import signature
from itertools import chain
from math import cos, inf, radians
from operator import le
from typing import TYPE_CHECKING

from scgraph.geometry.coordinates import read_query_point
from scgraph.geometry.distances import MAX_KM_ON_THE_EARTH, haversine
from scgraph.infrastructure.build_lock import BuildLock, run_under_build_lock
from scgraph.infrastructure.read_only_values import ReadOnlyDict, ReadOnlyList
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_assembly.network_joining import HUB_NODE_MODES
from scgraph.network_assembly.zone_joining import join_zones
from scgraph.network_model.network_zones import (
    find_zones_near_bbox,
    list_first_node_ids,
)
from scgraph.network_model.node_modes import (
    ROAD_NODE_MODE,
    list_node_mode_names,
)

if TYPE_CHECKING:  # Only for annotations.

    from scgraph.geographs.geograph import GeoGraph
    from scgraph.network_distribution.released_zones import ReleasedZones

logger = logging.getLogger(__name__)

# The first search of the closest node of a point reads the zones within this distance
_FIRST_KM_AROUND_A_POINT = 0.1
_KM_PER_DEGREE = (
    111  # a little less than a degree of latitude in `haversine`, 111.19 km
)
# A user creates a metric with `create_metric` or with `create_hours_metric`. This table
# gives the arguments that a network loaded by zones accepts in each of these methods.
#
# The other arguments are refused, because they could make the object miss the best route.
# A zone that is not loaded has no roads in memory, only "contracted edges". Each one
# stands for a route through the zone. Its weight must never be above the weight of this
# route. Otherwise, the search could avoid a zone that the best route crosses.
#
# - `weight_per_km` is accepted. Example: every road of the zone weighs 2 per km or more.
#   Then a route of 10 km weighs 20 or more, and the contracted edge gets the weight 20.
# - `edge_weight_fn` is refused. It is a function that gives the weight of one road, so it
#   needs the roads of the zone.
_ACCEPTED_ARGUMENTS_FOR_METRIC_CREATION = {
    "create_metric": (
        "weight_per_km",
        "class_weight_per_km",
        "weight_at_hub",
        "off_graph_weight_per_km",
        "weighted_sum_of",
        "travel_profile",
        "units",
        "description",
        "lazy",
    ),
    "create_hours_metric": (
        "speed_kmh",
        "class_speed_kmh",
        "hours_at_hub",
        "off_graph_speed_kmh",
        "share_of_speed_limit",
        "max_vehicle_speed_kmh",
        "travel_profile",
        "description",
        "lazy",
    ),
}


class GeoGraphByZones:
    """
    A released network whose zones load when a route needs them.

    It answers `get_route`, with the metrics of `create_metric` and of
    `create_hours_metric`. For anything else, load an area with
    `load_geograph(name, bbox=...)`, or the whole network with `load_geograph(name)`:
    these calls return a `GeoGraph`.

    The attributes `classes`, `node_modes` and `travel_profiles` give the names that the
    arguments of these methods take, as those of a `GeoGraph`. `has_speed_limits` says
    whether the network has the speed limits of its roads. `metadata` is the header of the
    network file, read-only. Its `sources` give the credits to cite with a route.

    Give `metric` and `travel_profile` to each call of `get_route` that needs them. The
    object has no `default_metric` and no `default_travel_profile` to set.

    The zones that a route needed stay in memory for the next routes, and in the cache
    for the next sessions.
    """

    # An attribute that a user sets, such as `default_travel_profile`, would have no
    # effect. With `__slots__`, Python refuses it.
    __slots__ = (
        "_calls_that_create_the_metrics",
        "_build_lock",
        "_first_node_ids",
        "_geograph",
        "_name",
        "_node_ids",
        "_read_zone_ids",
        "_zones",
        "classes",
        "has_speed_limits",
        "metadata",
        "node_modes",
        "travel_profiles",
    )

    def __init__(self, name: str, zones: "ReleasedZones") -> None:
        self._build_lock = BuildLock()  # a route may replace the geograph
        self._name = name
        self._zones = zones
        index = zones.index
        # A copy: each new geograph reads the rows of the index
        self.metadata = ReadOnlyDict(deepcopy(index["metadata"]))
        self.node_modes, self.classes, self.travel_profiles = (
            ReadOnlyList(row["name"] for row in self.metadata.get(key, ()))
            for key in ("node_modes", "classes", "travel_profiles")
        )
        self.has_speed_limits = any(
            row["block"] == "graph"
            and row["name"] == "edge_speed_limits_in_hundredths_of_kmh"
            for row in index["arrays"]
        )
        self._first_node_ids = list_first_node_ids(index["zones"])
        # Each new zone needs a new `GeoGraph`, and the metrics must be created again on it.
        # So the object keeps, for each metric name, the method to call and its arguments:
        # {"hours": ("create_hours_metric", {"speed_kmh": 80})}
        self._calls_that_create_the_metrics = {}
        # The object always reads the hubs. They take few zones, and a metric may add a
        # weight at a hub, which a contracted edge does not have. In a network without
        # hubs, it reads the first zone, because `join_zones` needs one.
        self._read_zone_ids = {
            zone_id
            for zone_id, zone in enumerate(index["zones"])
            if self.node_modes[zone["node_mode_id"]] in HUB_NODE_MODES
        } or {0}
        # The geograph of the read zones, or None before its build, and the id in the
        # whole network of each of its nodes
        self._geograph = None
        self._node_ids = array("i")

    def __repr__(self) -> str:
        return (
            f"<GeoGraphByZones {self._name!r}, {len(self._read_zone_ids)} of "
            f"{len(self._zones.index['zones'])} zones loaded>"
        )

    def __getattr__(self, name: str):
        if name.startswith("_"):  # `copy` and `pickle` look for such names
            raise AttributeError(name)
        raise AttributeError(
            f"{name!r} needs more than the zones of a route. A network loaded with "
            "load_zones_when_needed=True answers get_route, with the metrics of "
            "create_metric and of create_hours_metric. "
            f"{describe_other_loads(self._name)}"
        )

    @run_under_build_lock
    def create_metric(self, name: str, **arguments) -> None:
        """
        Function:

        - Create a metric, as `GeoGraph.create_metric` does. `get_route(metric=name)` then finds the route with the smallest weight in this metric
        - A metric of the same name is replaced

        Required Arguments:

        - `name`: The name of the metric

        Optional Arguments:

        - `**arguments`: These arguments of `GeoGraph.create_metric`: `weight_per_km`, `class_weight_per_km`, `weight_at_hub`, `off_graph_weight_per_km`, `weighted_sum_of`, `travel_profile`, `units`, `description` and `lazy`. The others, such as `edge_weight_fn`, give no smallest weight per km for a zone that is not loaded

        Raises:

        - `ValueError`: Another argument is given, or the metric to replace is in the sum of another metric. Or an argument breaks a rule of `GeoGraph.create_metric`
        - `TypeError`: An argument has a type that `GeoGraph.create_metric` refuses
        - `FileNotFoundError`, `ConnectionError`, `requests.RequestException`: As in `get_route`. The first call of `create_metric` or of `get_route` downloads the ports, the airports, the rail terminals and a small graph of the other zones
        """
        self._create_metric("create_metric", name, arguments)

    @run_under_build_lock
    def create_hours_metric(self, name: str, **arguments) -> None:
        """
        Function:

        - Create a metric of the hours of one vehicle, as `GeoGraph.create_hours_metric` does. `get_route(metric=name)` then finds its fastest route
        - A metric of the same name is replaced

        Required Arguments:

        - `name`: The name of the metric

        Optional Arguments:

        - `**arguments`: The arguments of `GeoGraph.create_hours_metric`. `speed_kmh` is required. `share_of_speed_limit` needs a network with speed limits (`has_speed_limits`)

        Raises:

        - `ValueError`: The metric to replace is in the sum of another metric. Or an argument breaks a rule of `GeoGraph.create_hours_metric`, or is not one of its arguments
        - `TypeError`: An argument has a type that `GeoGraph.create_hours_metric` refuses
        """
        self._create_metric("create_hours_metric", name, arguments)

    def _create_metric(self, method_name, name, arguments):
        """Create a metric on the present `GeoGraph`, and keep the call. When a route needs
        a new zone, the object builds another `GeoGraph` and makes the same call on it.

        `method_name` is the method of `GeoGraph` to call: "create_metric" or
        "create_hours_metric"."""
        for argument, value in arguments.items():
            if (
                argument
                not in _ACCEPTED_ARGUMENTS_FOR_METRIC_CREATION[method_name]
                and value is not None
            ):
                raise ValueError(
                    f"For a network loaded with load_zones_when_needed=True, {method_name} "
                    "takes the arguments "
                    f"{', '.join(_ACCEPTED_ARGUMENTS_FOR_METRIC_CREATION[method_name])}: got "
                    f"{argument}. {describe_other_loads(self._name)}"
                )
        for other_name, (_, other) in (
            *self._calls_that_create_the_metrics.items(),
            (name, (method_name, arguments)),
        ):
            if name in (other.get("weighted_sum_of") or {}):
                raise ValueError(
                    f"The metric {other_name!r} sums {name!r}: create the new "
                    "metric under another name"
                )
        # The geograph checks the arguments. It does so before it changes a metric
        getattr(self._get_or_build_geograph(), method_name)(name, **arguments)
        self._calls_that_create_the_metrics.pop(name, None)
        # A copy: the caller may change a dictionary before the next geograph
        self._calls_that_create_the_metrics[name] = (
            method_name,
            {**deepcopy(arguments), "lazy": True},
        )

    @run_under_build_lock
    def get_route(
        self,
        origin: dict[str, float] | Sequence[float],
        destination: dict[str, float] | Sequence[float],
        **options,
    ) -> dict:
        """
        Function:

        - Find the shortest route between two points of the network. The result is the one that `GeoGraph.get_route` gives on the whole network
        - The first call of `create_metric` or of `get_route` downloads a small graph of the network, which lets a search cross the zones that are not loaded. Each call then downloads the zones that its route needs and that the cache does not hold

        Required Arguments:

        - `origin`, `destination`: The two points, as in `GeoGraph.get_route`

        Optional Arguments:

        - `**options`: The optional arguments of `GeoGraph.get_route`, with three limits. `origin_snap_type` and `destination_snap_type` are 'closest'. `algorithm_fn` is a name, not a function. There is no `algorithm_kwargs`. The other values can need the whole network, also when the message of an error advises one

        Returns:

        - The dictionary of `GeoGraph.get_route`. The node ids of `path` and of `transfers` are those of the whole network

        Raises:

        - `ValueError`: An option breaks one of the three limits. Or a downloaded block is damaged
        - `TypeError`: `GeoGraph.get_route` has no such option
        - `FileNotFoundError`: The call may not download (`offline`), and the cache does not hold a zone that the route needs
        - `ConnectionError`, `requests.RequestException`: A download fails. The cache keeps the zones received, and the same call continues with the missing ones
        - The errors of `GeoGraph.get_route`
        """
        from scgraph.geographs.geograph import GeoGraph

        # `GeoGraph.get_route` ignores an unknown option with a DeprecationWarning, which
        # Python hides when the line of the call is in scgraph
        for option in options.keys() - signature(GeoGraph.get_route).parameters:
            raise TypeError(f"get_route has no option {option!r}")
        for argument, needs_the_whole_network in (
            ("origin_snap_type", lambda value: value != "closest"),
            ("destination_snap_type", lambda value: value != "closest"),
            ("algorithm_fn", callable),
            ("algorithm_kwargs", lambda value: value is not None),
        ):
            if argument in options and needs_the_whole_network(
                options[argument]
            ):
                raise ValueError(
                    f"{argument}={options[argument]!r} can need more than the zones "
                    f"of a route. {describe_other_loads(self._name)}"
                )
        if (
            options.get("snap_to_node_modes") is None
            and ROAD_NODE_MODE not in self.node_modes
        ):
            # The default would let a point snap to a node of a reduced graph
            options["snap_to_node_modes"] = self.node_modes
        geograph = self._get_or_build_geograph()
        travel_profile_id = geograph._find_travel_profile_id_of_query(
            options.get("travel_profile"), options.get("metric")
        )
        self._read_zones_near(
            (
                read_query_point(origin, "origin"),
                read_query_point(destination, "destination"),
            ),
            options.get("snap_to_node_modes") or [ROAD_NODE_MODE],
            (
                None
                if travel_profile_id is None
                else self.travel_profiles[travel_profile_id]
            ),
        )
        options_with_path = {
            **options,
            "output_path": True,
            "weight_only": False,
        }
        while True:
            route = self._get_or_build_geograph().get_route(
                origin, destination, **options_with_path
            )
            node_ids = [self._node_ids[i] for i in route["path"]]
            zone_ids = {
                bisect_right(self._first_node_ids, node_id) - 1
                for node_id in node_ids
            }
            if zone_ids <= self._read_zone_ids:
                break
            self._read_zones(zone_ids)
        if options.get("weight_only"):
            return self._get_or_build_geograph().get_route(
                origin, destination, **options
            )
        route["path"] = node_ids
        if not options.get("output_path"):
            del route["path"]
        for transfer in route.get("transfers", ()):
            transfer["node_id"] = self._node_ids[transfer["node_id"]]
        return route

    def _read_zones(self, zone_ids: set[int]) -> None:
        """Add zones to the read zones. When a download fails, nothing changes."""
        if zone_ids <= self._read_zone_ids:
            return
        self._zones.fetch(sorted(zone_ids - self._read_zone_ids))
        # In this order, an interrupted call never leaves a geograph without its zones
        self._geograph = None
        self._read_zone_ids = self._read_zone_ids | zone_ids

    def _get_or_build_geograph(self) -> "GeoGraph":
        """Return the geograph of the read zones and of the reduced graphs of the other
        zones."""
        if self._geograph is not None:
            return self._geograph
        from scgraph.geographs.geograph import GeoGraph

        zones = self._zones
        read_zone_ids = sorted(self._read_zone_ids)
        reduced_graph_ids = self._choose_reduced_graphs()
        with log_step(
            logger,
            "build the geograph of the read zones",
            {"name": self._name, "zones": len(read_zone_ids)},
            logging.INFO,
        ):
            reduced_graphs = list(zones.read(reduced_graph_ids, reduced=True))
            geograph = GeoGraph._from_network_arrays(
                *join_zones(
                    zones.index,
                    read_zone_ids,
                    zones.read(read_zone_ids),
                    reduced_graphs,
                )
            )
            for name, (
                method_name,
                arguments,
            ) in self._calls_that_create_the_metrics.items():
                getattr(geograph, method_name)(name, **arguments)
            # A route that needs a zone replaces the geograph. The build of the default
            # reduction takes more time than the few searches before that
            geograph.remove_reduction()
        self._node_ids = array(
            "i",
            chain(
                *(
                    range(*self._first_node_ids[zone_id : zone_id + 2])
                    for zone_id in read_zone_ids
                ),
                *(graph["kept_node_ids"] for graph in reduced_graphs),
            ),
        )
        # Last, so that an interrupted call never leaves a geograph with other ids
        self._geograph = geograph
        return geograph

    def _choose_reduced_graphs(self) -> list[int]:
        """The ids of the reduced graphs that stand for the zones not read: the graph of
        each group without a read zone, and the graph of each other zone."""
        covered_zone_ids = set(self._read_zone_ids)
        reduced_graph_ids = []
        # The groups come after the zones, so this order takes them first
        for reduced_graph_id, row in reversed(
            list(enumerate(self._zones.index["reduced_graphs"]))
        ):
            zone_ids = range(
                row["first_zone_id"], row["first_zone_id"] + row["zone_count"]
            )
            if covered_zone_ids.isdisjoint(zone_ids):
                covered_zone_ids.update(zone_ids)
                reduced_graph_ids.append(reduced_graph_id)
        return sorted(reduced_graph_ids)

    def _read_zones_near(
        self,
        points: Sequence[tuple[float, float]],
        node_modes: list[str],
        travel_profile: str | None,
    ) -> None:
        """Read zones until the closest node of each point in the geograph is its closest
        node in the whole network (module docstring), among the nodes of `node_modes`
        that are open to the travel profile."""
        index = self._zones.index
        list_node_mode_names(
            index["metadata"]["node_modes"], node_modes, "snap_to_node_modes"
        )
        km_around_points = [_FIRST_KM_AROUND_A_POINT] * len(points)
        while True:
            self._read_zones(
                {
                    zone_id
                    for point, km in zip(points, km_around_points)
                    for zone_id in find_zones_near_bbox(
                        index, _build_bbox_around(point, km)
                    )
                    if self.node_modes[index["zones"][zone_id]["node_mode_id"]]
                    in node_modes
                }
            )
            closest_kms = [
                self._measure_km_to_closest_node(
                    point, node_modes, travel_profile
                )
                for point in points
            ]
            if all(map(le, closest_kms, km_around_points)):
                return
            if max(km_around_points) > MAX_KM_ON_THE_EARTH:
                raise ValueError(
                    f"No node of the node modes {node_modes} is open to the travel "
                    f"profile {travel_profile!r}"
                )
            km_around_points = [
                max(km, min(closest_km * 1.001, km * 1.5))
                for km, closest_km in zip(km_around_points, closest_kms)
            ]

    def _measure_km_to_closest_node(self, point, node_modes, travel_profile):
        """The distance from a point to its closest node in the geograph, or infinity when
        the geograph has no node that the point may snap to."""
        geograph = self._get_or_build_geograph()
        try:
            node_id = geograph.get_closest_node_id(
                point, node_modes, travel_profile
            )
        except ValueError:
            return inf
        return haversine(point, geograph.nodes[node_id])


def describe_other_loads(name: str) -> str:
    """Return the sentence of an error message that gives the two loads of the network
    `name` whose geograph has every method."""
    return (
        f"Load an area with load_geograph({name!r}, bbox=...), or the whole network "
        f"with load_geograph({name!r})"
    )


def _build_bbox_around(
    point: tuple[float, float], km: float
) -> tuple[float, float, float, float]:
    """Return a bbox `(south, west, north, east)` that holds every point within `km` of a
    point."""
    latitude, longitude = point
    south = max(-90.0, latitude - km / _KM_PER_DEGREE)
    north = min(90.0, latitude + km / _KM_PER_DEGREE)
    # A degree of longitude is the shortest at the side closest to a pole
    km_per_degree = _KM_PER_DEGREE * cos(radians(max(-south, north)))
    if km >= 180 * km_per_degree:
        return south, -180.0, north, 180.0
    degrees = km / km_per_degree
    return (
        south,
        (longitude - degrees + 180) % 360 - 180,
        north,
        (longitude + degrees + 180) % 360 - 180,
    )
