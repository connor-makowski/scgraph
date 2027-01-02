"""Find routes in a large network, and load only the parts of the network that they need.

WHAT IT ANSWERS

A user needs the route of a truck from Lyon to Berlin. The whole network of Europe is a
large download for one route, and the user does not know which areas the route crosses.
`load_geograph("europe", load_zones_when_needed=True)` returns a `GeoGraphByZones`. Its
method `get_route` finds the areas that the route needs, loads them, and returns the same
route as in the whole network.

THE ZONES

The file of the network is cut into small pieces, the "zones"
(`scgraph.network_model.network_zones`). This module uses two kinds of zones:

- A "loaded zone" has all its nodes and edges in memory.
- A zone that is not loaded has a small graph in its place, its "reduced graph"
  (`scgraph.network_model.zone_reduction`). It has a few nodes of the zone, and "contracted
  edges" between them. A contracted edge stands for a route through the zone. It gives the
  length of this route, but not its roads.

HOW A ROUTE IS FOUND

The object keeps one ordinary `GeoGraph`. It holds the loaded zones, and the reduced graphs
of the other zones that the route can cross.

Europe has many zones, and most of them are far from the route. To read a reduced graph for
each of them takes time. So the file also has a reduced graph for each "group": up to 64
zones that follow each other in the file. The object chooses the reduced graphs in this way:

- No zone of the group is loaded: one reduced graph stands for the whole group.
- A zone of the group is loaded: each other zone of the group has its own reduced graph.
- The group is too far from the route: nothing stands for it. See below, *Which groups are
  near enough*.

1. Load the zones around the origin and around the destination (see below, *How the closest
   node is found*).
2. Search the route in the `GeoGraph`.
3. When the route goes through a node of a reduced graph, its roads are not known there.
   Load the zone of this node, build a new `GeoGraph`, and go back to step 2. Do the same
   when a better route could cross a group that the `GeoGraph` does not have. Otherwise,
   return the route.

Example: each edge of this network is 1 km long, except the two edges at the node 6, which
are 2 km long. The nodes 0 to 11 are on a road, and the node 12 is a port. A user wants the
route from the node 1 to the node 9.

        zone 0              zone 1               zone 2           zone 3
    0 - 1 - 2 - 3  ----  4 -- 5 -- 7  ----  8 - 9 - 10 - 11  ----  12
                         |         |
                         +--- 6 ---+

| Step | What happens |
|---|---|
| 1 | The object loads the zone 0 for the node 1, and the zone 2 for the node 9. It always loads the zone 3, which has a port |
| 2 | The zone 1 is not loaded. Its reduced graph has the nodes 4 and 7, and a contracted edge 4 -> 7 of 2 km. The search finds 1 - 2 - 3 - 4 - 7 - 8 - 9, of 7 km |
| 3 | The nodes 4 and 7 are in the zone 1. The object loads this zone |
| 2 | The search finds 1 - 2 - 3 - 4 - 5 - 7 - 8 - 9, of 7 km |
| 3 | All the nodes are in loaded zones. This route is the answer |

The object always loads the zones of the ports, the airports and the rail terminals, which
are the "hubs". A metric can add a weight at a hub, such as 12 hours to load a ship, and a
contracted edge has no such weight. These zones are few.

THE WEIGHT OF A CONTRACTED EDGE

The contracted edges of one node mode have one class, such as `contracted_road`. They stand
for roads of several classes, such as motorways and streets. In each metric, they get the
smallest weight per km of these classes. Example: in the hours of a truck, a motorway takes
1/80 = 0.0125 hour per km and a street 1/20 = 0.05. The contracted edges get 0.0125.
`scgraph.metrics.metric.set_weights_of_contracted_edges` computes this weight. It explains
what changes when the metric reads the speed limits of the roads.

WHICH GROUPS ARE NEAR ENOUGH

A route from Paris to Lyon cannot cross China. With the groups of the whole world, each
`GeoGraph` would take more time to build, for nothing. So the object uses only the groups
that a good route can cross.

The file gives the shortest length between each pair of groups, in km (`km_between_groups`).
Paris is in the group P, and Lyon in the group L. A route from Paris to Lyon that crosses a
group G has two parts. The first one is as long as the shortest length from P to G, or
longer. The second one is as long as the shortest length from G to L, or longer.

Example: the search has found a route of 5 hours. The fastest roads of the network have 100
km/h, so no route of 5 hours or less is longer than 500 km. This is the "longest length".

| Group G | From P to G | From G to L | Sum | Can a better route cross it? |
|---|---|---|---|---|
| Around Dijon | 120 km | 60 km | 180 km | Yes |
| Around Madrid | 900 km | 800 km | 1,700 km | No, a route through it takes 17 hours or more |

1. Before the first search, no route is known. The object takes the shortest length from P to
   L as the longest length. The groups on the way from P to L then pass the test.
2. After each search, the route gives a new longest length. The object adds the groups that
   now pass the test.
3. When the search finds no route, the object adds all the groups.

The smallest weight of 1 km in the metric gives the longest length. In the example, it is
1/100 hour. `join_zones` adds an edge of 1 km that has this weight, the edge of the "dead end".

HOW THE CLOSEST NODE IS FOUND

`get_route` starts at the node that is the closest to the point of the user. This node can
be in a zone that is not loaded, so the object must first load the zones around the point.
It does not know how far to look. So it looks within a distance D of the point, 100 m at
first:

1. Load each zone that can hold a node within D of the point.
2. Measure the distance d from the point to its closest node in the loaded zones.
3. When d is D or less, this node is the answer: each zone that could hold a closer node is
   loaded. Otherwise, increase D and go back to step 1. The new D is d, but it is never more
   than 1.5 times the old D.

Example: the closest node is at 200 m, in a zone that is loaded from the start. D is 100 m,
then 150 m, then 200 m. Now no other zone can have a closer node.

Why not use d at once? In the first loaded zones, the closest node can be at 50 km, when the
real closest node is at 3 km in another zone. With D = 50 km, the object would load all the
zones within 50 km. With small steps, it stops soon after 3 km.

WHY THE ROUTE IS THE BEST ONE

A better route could be hidden in a zone that is not loaded. The object does not miss it,
because of one rule: a contracted edge never weighs more than the route that it stands for
(`zone_reduction` explains why). So the search sees each route of the whole network, with
its real weight or with a smaller one. It never sees a route as worse than it is. It does not
see the routes through the groups that are too far, but each of them weighs more than the
route that the object returns.

Example: a route A through loaded zones weighs 9 hours. A route B crosses a zone that is not
loaded. Its real weight is 10 hours, but the search sees 8 hours. So the search finds B
first. The object loads the zone. The search now sees the 10 hours of B, and finds A. Now A
is the best route: every other route has a real weight of 9 hours or more, because the
search sees it with 9 hours or more.

Each time that the object goes back to step 2, it has at least one more zone or one more
group. Their counts are limited, so the search ends.
"""

import logging
from array import array
from bisect import bisect_right
from collections.abc import Sequence, Set
from copy import deepcopy
from inspect import signature
from math import cos, inf, radians
from operator import le
from typing import TYPE_CHECKING

from scgraph.geometry.coordinates import read_query_point
from scgraph.geometry.distances import MAX_KM_ON_THE_EARTH, haversine
from scgraph.infrastructure.build_lock import BuildLock, run_under_build_lock
from scgraph.infrastructure.read_only_values import ReadOnlyDict, ReadOnlyList
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_assembly.network_joining import HUB_NODE_MODES
from scgraph.network_assembly.zone_joining import (
    join_zones,
    list_ids_in_the_whole_network,
)
from scgraph.network_distribution.released_files import (
    is_published_as_zones_only,
)
from scgraph.network_model.network_file import RESERVED_METADATA_KEYS
from scgraph.network_model.network_zones import (
    find_zones_near_bbox,
    list_first_node_ids,
)
from scgraph.network_model.node_modes import (
    ROAD_NODE_MODE,
    list_node_mode_names,
)
from scgraph.search.errors import PathNotFoundError

if TYPE_CHECKING:  # Only for annotations.

    from scgraph.geographs.geograph import GeoGraph
    from scgraph.network_distribution.released_zones import ReleasedZones

logger = logging.getLogger(__name__)

# The first value of the distance D of the module docstring, *How the closest node is found*
_FIRST_KM_AROUND_A_POINT = 0.1
# The length of a degree of latitude. `_build_bbox_around` divides by it, to change km into
# degrees. The exact value in `haversine` is 111.19 km. With a smaller value, the box is a
# little too large, and not too small: it cannot miss a node
_KM_PER_DEGREE = 111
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
        "speed_in_km_per_hour",
        "class_speed_in_km_per_hour",
        "hours_at_hub",
        "off_graph_speed_in_km_per_hour",
        "share_of_speed_limit",
        "max_vehicle_speed_in_km_per_hour",
        "travel_profile",
        "description",
        "lazy",
    ),
}


class GeoGraphByZones:
    """
    A released network that loads its pieces, the "zones", when a route needs them.

    It answers `get_route`, with the metrics of `create_metric` and of
    `create_hours_metric`. For anything else, load an area with
    `load_geograph(name, bbox=...)`, or the whole network with `load_geograph(name)`:
    these calls return a `GeoGraph`.

    The attributes `classes`, `node_modes` and `travel_profiles` list the names that you can
    give to these methods, as in a `GeoGraph`. `has_speed_limits` says whether the network
    has the speed limits of its roads. `metadata` has the same content as in the `GeoGraph`
    of the whole network, and is read-only. Its `sources` name the open data of the network, and
    how to cite them. When you publish a route, cite them.

    Give `metric` and `travel_profile` to each call of `get_route` that needs them. The
    object has no `default_metric` and no `default_travel_profile` to set.

    The loaded zones stay in memory for the next routes. They also stay in the cache, for
    the next program that loads this network.
    """

    # A user of `GeoGraph` can write `geograph.default_travel_profile = "bike"`. Here, this
    # line would have no effect. With `__slots__`, Python refuses each attribute that is not
    # in this list, so the user gets an error
    __slots__ = (
        "_calls_that_create_the_metrics",
        "_build_lock",
        "_first_node_ids",
        "_reduced_graphs",
        "_geograph",
        "_ids_of_near_groups",
        "_name",
        "_ids_in_the_whole_network",
        "_loaded_zone_ids",
        "_zones",
        "classes",
        "has_speed_limits",
        "metadata",
        "node_modes",
        "travel_profiles",
    )

    def __init__(self, name: str, zones: "ReleasedZones") -> None:
        # A route can load a zone and replace `_geograph`. With this lock, two threads
        # cannot do it at the same time
        self._build_lock = BuildLock()
        self._name = name
        self._zones = zones
        index = zones.index
        header = index["metadata"]
        # The same keys as in the `metadata` of a `GeoGraph`. This is a copy, so that a
        # change by the user cannot reach the index: each new `GeoGraph` is built from it
        self.metadata = ReadOnlyDict(
            deepcopy(
                {
                    key: value
                    for key, value in header.items()
                    if key not in RESERVED_METADATA_KEYS
                }
            )
        )
        self.node_modes, self.classes, self.travel_profiles = (
            ReadOnlyList(row["name"] for row in header.get(key, ()))
            for key in ("node_modes", "classes", "travel_profiles")
        )
        self.has_speed_limits = any(
            row["block"] == "graph"
            and row["name"] == "edge_speed_limits_in_hundredths_of_km_per_hour"
            for row in index["arrays"]
        )
        self._first_node_ids = list_first_node_ids(index["zones"])
        # Each new zone needs a new `GeoGraph`, and the metrics must be created again on it.
        # So this dictionary keeps, for each metric name, the method to call and its arguments:
        # {"hours": ("create_hours_metric", {"speed_in_km_per_hour": 80, "lazy": True})}
        self._calls_that_create_the_metrics = {}
        # The zones of the hubs are always loaded (module docstring). In a network without
        # hubs, the object loads the first zone, because `join_zones` needs at least one
        self._loaded_zone_ids = {
            zone_id
            for zone_id, zone in enumerate(index["zones"])
            if self.node_modes[zone["node_mode_id"]] in HUB_NODE_MODES
        } or {0}
        # The groups that are near enough to a route (module docstring), by the id of their
        # reduced graph. A group stays for the next routes, like a loaded zone
        self._ids_of_near_groups = set()
        # The reduced graphs of the last `GeoGraph`, by id. The next one needs most of them
        # again, so the object does not read them from the disk each time
        self._reduced_graphs = {}
        # The `GeoGraph` of the loaded zones and of the reduced graphs. It is None before
        # the first route, and each time that a new zone is loaded
        self._geograph = None
        # Its nodes have other ids than in the whole network. This array gives, for each
        # node of `_geograph`, its id in the whole network
        self._ids_in_the_whole_network = array("i")

    def __repr__(self) -> str:
        return (
            f"<GeoGraphByZones {self._name!r}, {len(self._loaded_zone_ids)} of "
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

        - `**arguments`: These arguments of `GeoGraph.create_metric`: `weight_per_km`, `class_weight_per_km`, `weight_at_hub`, `off_graph_weight_per_km`, `weighted_sum_of`, `travel_profile`, `units`, `description` and `lazy`. The others are refused. Example: `edge_weight_fn` is a function that gives the weight of each edge, so it needs the edges of the zones that are not loaded

        Raises:

        - `ValueError`: The call gives another argument. Or it replaces a metric that another metric sums (`weighted_sum_of`). Or an argument breaks a rule of `GeoGraph.create_metric`
        - `TypeError`: An argument has a type that `GeoGraph.create_metric` refuses
        - `FileNotFoundError`, `ConnectionError`, `requests.RequestException`: As in `get_route`. The first call of `create_metric` or of `get_route` downloads the zones of the ports, the airports and the rail terminals, and small graphs that stand for the other zones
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

        - `**arguments`: The arguments of `GeoGraph.create_hours_metric`. This method requires `speed_in_km_per_hour` too. `share_of_speed_limit` needs a network with speed limits (`has_speed_limits`)

        Raises:

        - `ValueError`: A metric of this name exists, and another metric sums it (`weighted_sum_of`). Or the call gives an argument that `GeoGraph.create_hours_metric` does not have, or a value that it refuses
        - `TypeError`: An argument has a type that `GeoGraph.create_hours_metric` refuses
        """
        self._create_metric("create_hours_metric", name, arguments)

    def _create_metric(self, method_name, name, arguments):
        """Create a metric on the `GeoGraph` of the loaded zones, and remember the call. When a
        route needs a new zone, `get_route` builds another `GeoGraph`. It then makes the same
        call again, because the new `GeoGraph` has no metric.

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
        # A metric can be a sum of other metrics, by their names. The new metric must not
        # change the value of a sum that exists, and must not sum itself
        for other_name, (_, other_arguments) in (
            *self._calls_that_create_the_metrics.items(),
            (name, (method_name, arguments)),
        ):
            if name in (other_arguments.get("weighted_sum_of") or {}):
                raise ValueError(
                    f"The metric {other_name!r} sums {name!r}: create the new "
                    "metric under another name"
                )
        # The `GeoGraph` has one more node mode, `reduced`, for the nodes of the reduced
        # graphs. A user does not know it, so refuse it as any unknown name
        for argument in ("weight_at_hub", "hours_at_hub"):
            if isinstance(arguments.get(argument), dict):
                list_node_mode_names(
                    self._zones.index["metadata"]["node_modes"],
                    arguments[argument],
                    argument,
                )
        # The method of `GeoGraph` checks the arguments first. When one is wrong, it raises an
        # error here, and the object keeps its metrics as they were
        getattr(self._get_or_build_geograph(), method_name)(name, **arguments)
        self._calls_that_create_the_metrics.pop(name, None)
        # A copy, because the caller can change its dictionary before the next `GeoGraph` is
        # built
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
        - The network is cut into small pieces, the zones. The first call of `create_metric` or of `get_route` downloads small graphs that stand for the other zones, and give the length to cross them. So a search can cross a zone that is not loaded. Each call then downloads the zones that its route needs, when the cache does not hold them

        Required Arguments:

        - `origin`, `destination`: The two points, as in `GeoGraph.get_route`

        Optional Arguments:

        - `**options`: The optional arguments of `GeoGraph.get_route`, with three limits. `origin_snap_type` and `destination_snap_type` are 'closest'. `algorithm_fn` is a name, not a function. There is no `algorithm_kwargs`. Any other value can need the whole network, so the call refuses it. An error message of `GeoGraph.get_route` can still advise such a value

        Returns:

        - The dictionary of `GeoGraph.get_route`. The node ids of `path` and of `transfers` are those of the whole network

        Raises:

        - `ValueError`: An option breaks one of the three limits. Or a downloaded zone is damaged
        - `TypeError`: `GeoGraph.get_route` has no such option
        - `FileNotFoundError`: The call may not download (`offline`), and the cache does not hold a zone that the route needs
        - `ConnectionError`, `requests.RequestException`: A download fails. The cache keeps the zones received, and the same call continues with the missing ones
        - The errors of `GeoGraph.get_route`
        """
        from scgraph.geographs.geograph import GeoGraph

        # A user can make an error in the name of an option, such as `travel_profil`.
        # `GeoGraph.get_route` ignores an unknown option, with a DeprecationWarning. Python
        # shows this warning only for a call in the program of the user, and here the call
        # is in scgraph. So the user would not see it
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
            # In a network without roads, a point snaps to every node mode by default. The
            # nodes of the reduced graphs have a node mode too, but they have no point on
            # the map. So give the names of the node modes of the network
            options["snap_to_node_modes"] = self.node_modes
        zone_ids_of_ends = self._load_zones_near(
            (
                read_query_point(origin, "origin"),
                read_query_point(destination, "destination"),
            ),
            options.get("snap_to_node_modes") or [ROAD_NODE_MODE],
            options.get("travel_profile"),
            options.get("metric"),
        )
        options_with_path = {
            **options,
            "output_path": True,
            "weight_only": False,
        }
        self._load(group_ids=self._find_near_groups(*zone_ids_of_ends, 0))
        # The steps 2 and 3 of the module docstring. The object needs the path to find the
        # zones of the route, also when the user does not ask for it
        # No variable keeps the `GeoGraph`. It would stay in memory during the build of the next
        # one
        while True:
            try:
                route = self._get_or_build_geograph().get_route(
                    origin, destination, **options_with_path
                )
            except PathNotFoundError:
                if self._load(
                    group_ids=self._find_near_groups(*zone_ids_of_ends, inf)
                ):
                    continue
                raise
            node_ids = [
                self._ids_in_the_whole_network[i] for i in route["path"]
            ]
            # A route without a path is a straight line between the two points. It is shorter
            # than any way through the network
            if not node_ids or not self._load(
                set(map(self._find_zone, node_ids)),
                self._find_near_groups(
                    *zone_ids_of_ends,
                    _compute_longest_km(
                        self._get_or_build_geograph(), route, options
                    ),
                ),
            ):
                break
        if options.get("weight_only"):
            return self._get_or_build_geograph().get_route(
                origin, destination, **options
            )
        route["path"] = node_ids
        if not options.get("output_path"):
            del route["path"]
        for transfer in route.get("transfers", ()):
            transfer["node_id"] = self._ids_in_the_whole_network[
                transfer["node_id"]
            ]
        return route

    def _find_zone(self, node_id: int) -> int:
        """Return the id of the zone of a node. `node_id` is its id in the whole network."""
        return bisect_right(self._first_node_ids, node_id) - 1

    def _find_near_groups(
        self, origin_zone_id: int, destination_zone_id: int, longest_km: float
    ) -> set[int]:
        """Return the groups that a route between two zones can cross, when its length is
        `longest_km` or less. A group has the id of its reduced graph. The module docstring
        explains the test (*Which groups are near enough*).

        `longest_km` can be less than the shortest length between the groups of the two zones.
        This shortest length then takes its place."""
        km_between_groups = self._zones.index["km_between_groups"]
        # The reduced graphs of the groups come after those of the zones
        first_group_id = len(self._zones.index["zones"])
        first_zone_ids = [
            row["first_zone_id"]
            for row in self._zones.index["reduced_graphs"][first_group_id:]
        ]
        origin_group, destination_group = (
            bisect_right(first_zone_ids, zone_id) - 1
            for zone_id in (origin_zone_id, destination_zone_id)
        )
        km_from_origin = km_between_groups[origin_group]
        shortest_km = km_from_origin[destination_group]
        if shortest_km is None:  # No route joins the two zones
            return set()
        return {
            first_group_id + group
            for group, km in enumerate(km_from_origin)
            if km is not None
            and (km_after := km_between_groups[group][destination_group])
            is not None
            and km + km_after <= max(longest_km, shortest_km)
        }

    def _load(
        self,
        zone_ids: Set[int] = frozenset(),
        group_ids: Set[int] = frozenset(),
    ) -> bool:
        """Load zones, and add groups to the near ones. Return False when the object has all of
        them already. When a download fails, nothing changes."""
        if (
            zone_ids <= self._loaded_zone_ids
            and group_ids <= self._ids_of_near_groups
        ):
            return False
        self._zones.fetch(sorted(zone_ids - self._loaded_zone_ids))
        # The user can stop the program between these two lines, with Ctrl+C. In this order,
        # `_geograph` is then None, and the next route builds it. In the other order, an old
        # `_geograph` would stay, without the new zones
        self._geograph = None
        self._loaded_zone_ids = self._loaded_zone_ids | zone_ids
        self._ids_of_near_groups = self._ids_of_near_groups | group_ids
        return True

    def _get_or_build_geograph(self) -> "GeoGraph":
        """Return the `GeoGraph` of the loaded zones and of the reduced graphs of the other
        zones of the near groups. Build it when `_load` has changed these zones or these
        groups since the last call."""
        if self._geograph is not None:
            return self._geograph
        from scgraph.geographs.geograph import GeoGraph

        zones = self._zones
        loaded_zone_ids = sorted(self._loaded_zone_ids)
        reduced_graph_ids = self._choose_reduced_graphs()
        with log_step(
            logger,
            "build the geograph of the loaded zones",
            {"name": self._name, "zones": len(loaded_zone_ids)},
            logging.INFO,
        ):
            missing_ids = [
                graph_id
                for graph_id in reduced_graph_ids
                if graph_id not in self._reduced_graphs
            ]
            read_graphs = self._reduced_graphs | dict(
                zip(missing_ids, zones.read(missing_ids, reduced=True))
            )
            # Forget the reduced graphs of the zones and of the groups that are now loaded
            self._reduced_graphs = {
                graph_id: read_graphs[graph_id]
                for graph_id in reduced_graph_ids
            }
            reduced_graphs = list(self._reduced_graphs.values())
            geograph = GeoGraph._from_network_arrays(
                *join_zones(
                    zones.index,
                    loaded_zone_ids,
                    zones.read(loaded_zone_ids),
                    reduced_graphs,
                )
            )
            for name, (
                method_name,
                arguments,
            ) in self._calls_that_create_the_metrics.items():
                getattr(geograph, method_name)(name, **arguments)
            # A `GeoGraph` builds a reduction at its first search, to make the next ones
            # faster. This build is useful only for many searches. Here, the next route that
            # needs a new zone replaces the `GeoGraph`, and the build would take more time
            # than it saves
            geograph.remove_reduction()
        self._ids_in_the_whole_network = list_ids_in_the_whole_network(
            zones.index, loaded_zone_ids, reduced_graphs
        )
        # This line is the last one. When the user stops the program before it, `_geograph`
        # is still None, and never has the ids of another `GeoGraph`
        self._geograph = geograph
        return geograph

    def _choose_reduced_graphs(self) -> list[int]:
        """Return the ids of the reduced graphs that stand for the zones of the near groups
        that are not loaded. They are the graph of each near group without a loaded zone, and
        the graph of each other zone of a near group that is not loaded.

        Example: the zones 0, 1 and 2 form a group, and the zone 3 forms another one. The
        reduced graphs 0 to 3 are those of the zones, and the reduced graphs 4 and 5 are
        those of the two groups. The two groups are near. When only the zone 3 is loaded, the
        function returns [4]. When the zones 0, 2 and 3 are loaded, it returns [1]. When only
        the group 5 is near, the function returns [] in these two cases."""
        zone_count = len(self._zones.index["zones"])
        # The ids of the zones that are loaded, that a chosen reduced graph stands for, or that
        # are in a group that is not near
        covered_zone_ids = set(self._loaded_zone_ids)
        reduced_graph_ids = []
        # Look at the groups before the zones. In the index, they come after the zones, so
        # start at the end
        for reduced_graph_id, row in reversed(
            list(enumerate(self._zones.index["reduced_graphs"]))
        ):
            zone_ids = range(
                row["first_zone_id"], row["first_zone_id"] + row["zone_count"]
            )
            if (
                reduced_graph_id >= zone_count
                and reduced_graph_id not in self._ids_of_near_groups
            ):
                covered_zone_ids.update(zone_ids)
            elif covered_zone_ids.isdisjoint(zone_ids):
                covered_zone_ids.update(zone_ids)
                reduced_graph_ids.append(reduced_graph_id)
        return sorted(reduced_graph_ids)

    def _load_zones_near(
        self,
        points: Sequence[tuple[float, float]],
        node_modes: list[str],
        travel_profile: str | None,
        metric: str | None,
    ) -> tuple[int, ...]:
        """Load zones around each point, until the closest node of the point is in a loaded
        zone. Return the zone of each of these nodes. The module docstring gives the steps
        (*How the closest node is found*). Only the nodes of `node_modes` that are open to the
        travel profile count."""
        index = self._zones.index
        list_node_mode_names(
            index["metadata"]["node_modes"], node_modes, "snap_to_node_modes"
        )
        km_around_points = [_FIRST_KM_AROUND_A_POINT] * len(points)
        while True:
            self._load(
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
            # This `GeoGraph` finds the travel profile of the query, which can be the one of the
            # metric
            geograph = self._get_or_build_geograph()
            travel_profile_id = geograph._find_travel_profile_id_of_query(
                travel_profile, metric
            )
            name_of_travel_profile = (
                None
                if travel_profile_id is None
                else self.travel_profiles[travel_profile_id]
            )
            km_to_closest_nodes, zone_ids_of_closest_nodes = zip(
                *(
                    self._find_closest_node(
                        point, node_modes, name_of_travel_profile
                    )
                    for point in points
                )
            )
            if all(map(le, km_to_closest_nodes, km_around_points)):
                return zone_ids_of_closest_nodes
            if max(km_around_points) > MAX_KM_ON_THE_EARTH:
                raise ValueError(
                    f"No node of the node modes {node_modes} is open to the travel "
                    f"profile {name_of_travel_profile!r}"
                )
            # The factor 1.001 covers the rounding errors: with D a little above d, the next
            # turn finds that d is D or less
            km_around_points = [
                max(km, min(closest_km * 1.001, km * 1.5))
                for km, closest_km in zip(km_around_points, km_to_closest_nodes)
            ]

    def _find_closest_node(self, point, node_modes, travel_profile):
        """Return `(km, zone_id)`: the distance from a point to its closest node in the loaded
        zones, and the zone of this node. Return `(infinity, None)` when they have no node that
        the point can snap to."""
        geograph = self._get_or_build_geograph()
        try:
            node_id = geograph.get_closest_node_id(
                point, node_modes, travel_profile
            )
        except ValueError:
            return inf, None
        return (
            haversine(point, geograph.nodes[node_id]),
            self._find_zone(self._ids_in_the_whole_network[node_id]),
        )


def _compute_longest_km(
    geograph: "GeoGraph", route: dict, options: dict
) -> float:
    """Return the longest length of a route that weighs as much as `route`, or less, in km.

    Example: `route` takes 5 hours, and the smallest weight of 1 km in the metric is 1/100
    hour. The longest length is 5 / (1/100) = 500 km.

    Args:
        geograph: The `GeoGraph` of `GeoGraphByZones`. Its last edge is the one of the dead end
            (`zone_joining`): it has 1 km, and the smallest weight of 1 km in each metric.
        route: The result of `geograph.get_route`.
        options: The optional arguments that the user gave to `get_route`.
    """
    metric = options.get("metric") or "length"
    record = geograph._read_metric(
        metric,
        travel_profile_id=geograph._find_travel_profile_id_of_query(
            options.get("travel_profile"), metric
        ),
    )
    # The record of `length` has no weights, because they are the lengths of the edges
    smallest_weight = 1 if record.weights is None else record.weights[-1]
    # The user can ask for the length of the route in miles. Use the same unit
    smallest_weight = record.convert_weight(
        smallest_weight, options.get("output_length_units", "km")
    )
    if smallest_weight == 0:
        return inf
    return route["metric_weights"][metric] / smallest_weight


def describe_other_loads(name: str) -> str:
    """Return the end of an error message: the other ways to load the network `name`. They
    return a `GeoGraph`, which has all the methods.

    Example: "Load an area with load_geograph('europe', bbox=...), or the whole network with
    load_geograph('europe')". A network that a network release publishes as zones only, such as
    `world_streets`, cannot be loaded whole. The message then gives only the first way.
    """
    advice_to_load_an_area = (
        f"Load an area with load_geograph({name!r}, bbox=...)"
    )
    if is_published_as_zones_only(name):
        return advice_to_load_an_area
    return f"{advice_to_load_an_area}, or the whole network with load_geograph({name!r})"


def _build_bbox_around(
    point: tuple[float, float], km: float
) -> tuple[float, float, float, float]:
    """Return a bbox `(south, west, north, east)` that holds every point within `km` of a
    point. Example: 111 km around the point (0, 10) give (-1, 9, 1, 11), with a little
    more to the west and to the east."""
    latitude, longitude = point
    south = max(-90.0, latitude - km / _KM_PER_DEGREE)
    north = min(90.0, latitude + km / _KM_PER_DEGREE)
    # A degree of longitude is shorter near a pole than at the equator. So the side of the
    # bbox closest to a pole needs the most degrees, and the code uses the length of a
    # degree there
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
