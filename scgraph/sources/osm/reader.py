"""Read the ways of an OpenStreetMap file and cut them into pieces, for
`GeoGraph.load_from_osm` and for the OpenStreetMap pipelines.

`build_way_pieces` calls `locate_ways`, then cuts the ways into pieces.

The module needs the optional dependency `osmium` (`pip install scgraph[osm]`). It
imports `osmium` only when it reads a file.

WHAT IT ANSWERS

`locate_ways` gives the ways of a file that select functions keep, each with the
positions of its nodes. A select function takes the tags of a way. It returns
the direction of the way: 1 (one way, in the order of its nodes), -1 (one way, against
that order) or 0 (both ways). It returns None to exclude the way. In place of the
direction, it may return a pair: the direction and the name of the class of the way.

A pipeline gives its select functions as `{node mode: {kind: select}}`. A node mode is
the kind of place where a node is, such as `road` or `rail`. The ways of one node mode
are cut and joined together: their nodes get this node mode. A node mode has one select
function for each kind of way. `load_from_osm` gives one select function for its
ways, and one for its ferries.

`build_way_pieces` gives the pieces of the kept ways
(`scgraph.network_assembly.polylines.PieceArrays`). It takes the select functions of the
ferries in their own argument, `ferry_selects`. It does not cut a ferry by length, and
attaches it to the nodes of its node mode.

A select function may return the direction with the class of the way (docstring of
`scgraph.pipelines`, *The classes*). Example: for a one-way trunk road,
`select_main_roads_with_class` returns `(1, "trunk")`.

The module holds the select functions of the main roads, of the vehicle ferries and
of the railway lines, for the pipelines. `build_selects_for_classes` builds the select
functions of `load_from_osm(classes=...)`, from a list of class names and a traveler.
`scgraph.sources.osm.traveler_rules` gives the rules of each traveler: the ways that are
closed to the traveler, and the directions of the other ways.

HOW A FILE IS READ

An OpenStreetMap file lists the nodes, then the ways. A way lists the ids of its
nodes, not their positions. So `locate_ways` reads the file in three passes:

1. It reads the ways. It notes the ids of the nodes of the kept ways. In the ways of
   each node mode, a node met a second time is a junction of that node mode.
2. It reads the nodes, and stores the position of each noted node.
3. It reads the ways again, and gives each kept way with the positions of its nodes.

Passes 2 and 3 give osmium the noted ids in parts, so that the memory follows the count
of these ids, not the size of the file (`scgraph.sources.osm.id_filter`).

These three passes are one read of the file.

`cut_polylines` then cuts each way into pieces: at each junction of its node mode, and
at the first point where a piece reaches `max_km_between_nodes`.

Example: two roads share node 7, and no other node. Pass 1 meets node 7 twice, so node
7 is a junction, and each road is cut there.

HOW A TURN RESTRICTION IS READ

A "turn restriction" says which turn a driver may not make at a junction, or the only
turn that the driver may make. OpenStreetMap stores it as a relation with the tag
`type=restriction`. Its members have three roles:

- `from`: the way by which the driver arrives;
- `via`: the node where the driver turns, or one or more ways that the driver follows
  between the `from` way and the `to` way;
- `to`: the way by which the driver leaves.

Its tag `restriction` gives its kind. A value that starts with `no_`, such as
`no_left_turn`, forbids the turn from the `from` way to the `to` way. A value that
starts with `only_`, such as `only_straight_on`, forbids every other turn from the
`from` way.

`read_turn_restrictions` reads the turn restrictions of one traveler, a car by
default. A walker follows none. The tag `except` of a relation lists the vehicles
that may make the turn, with `;` between them. A tag such as `restriction:hgv` gives
the kind of the relation for one kind of vehicle. `scgraph.sources.osm.traveler_rules` gives
the rule of each traveler.

`read_turn_restrictions` reads a relation when all of these are true:

1. Its kind for the traveler starts with `no_` or `only_`. So a relation that holds
   for some hours only (`restriction:conditional`) is not read.
2. Its tag `except` does not name a key of the traveler, such as `motorcar` for a
   car. Example: `except=psv; motorcar` excepts buses and cars, so the relation is
   not read for a car.
3. It has one `from` way, one `to` way, and one `via` node or some `via` ways.

Example: a relation with `restriction=no_left_turn` has the way 10 as `from`, the
node 3 as `via` and the way 11 as `to`. It is read as
`TurnRestriction(is_only=False, from_way_id=10, via_node_id=3, via_way_ids=[],
to_way_id=11)`.

A turn restriction names its ways by their ids. `list_forbidden_turns` finds the
edges of these ways in a graph, and gives each turn restriction as forbidden turns. A
"forbidden turn" is a list of node ids that no route may follow in this order.
`scgraph/network_model/turn_restrictions.py` explains what a build does with a forbidden turn.

The graph is a dict of arrays, as `assembly.build_graph_from_pieces` returns
it. `edge_way_ids` gives the id of the way of each edge, and `external_node_ids`
gives the OpenStreetMap id of each node. A way is cut at each junction, and at some
other nodes when it is long. So a way is one edge or more, one after the other.

A forbidden turn is built in four steps:

1. The "turn nodes" are the nodes where the driver turns. With a `via` node, it is
   this node alone. With `via` ways, they are the nodes of these ways, from the node
   where the driver leaves the `from` way to the node where the driver enters the
   `to` way.
2. The "node before the turn" is the origin of the edge of the `from` way that ends
   at the first turn node.
3. The "node after the turn" is the destination of the edge of the `to` way that
   leaves the last turn node.
4. The forbidden turn is the node before the turn, the turn nodes, then the node
   after the turn.

Example: the way 10 goes through the nodes 1, 2 and 3 of OpenStreetMap, and the way 11
goes from node 3 to node 4. Node 2 is a shape point, so the graph has the nodes 1, 3
and 4. A relation forbids the turn from the way 10 to the way 11 at node 3. The turn
node is node 3. The node before the turn is node 1: the edge from node 1 to node 3 is
the edge of the way 10 that ends at node 3. The node after the turn is node 4. The
forbidden turn is the nodes 1, 3 and 4, given by their ids in the graph.

An `only_` restriction gives one forbidden turn for each other edge that leaves the
last turn node. In the example, with `only_left_turn` and one more edge from node 3
to a node 5, the forbidden turn is the nodes 1, 3 and 5.

A relation with the same way as `from` and as `to`, and a `via` node, forbids a
U-turn at this node: the driver arrives along the way and may not go back along it.
Each edge of the way that ends at the `via` node gives one forbidden turn: back to
the node that the edge comes from. Example: the two-way way 10 goes through the
nodes 1, 3 and 6, and the `via` node is node 3. The forbidden turns are the nodes
1, 3, 1 and the nodes 6, 3, 6. A one-way way has no edge back, so no route can make
its forbidden turn. A driver may still go straight on along the way.

A turn restriction gives no forbidden turn in these cases:

- The graph does not have one of its edges. Example: the graph does not keep the `to`
  way, or the `from` way is a one-way street that leaves the `via` node.
- A step above has two answers or more. Example: the `via` node is in the middle of
  the `from` way, so two edges of this way end there.
- Its `via` ways do not follow each other. The `from` way and the first `via` way
  meet at one node only. From there, each `via` way is followed edge after edge to
  its other end, where the next `via` way or the `to` way leaves.
- It is an `only_` restriction with the same way as `from` and as `to`.

HOW THE WAYS OF TWO NODE MODES ARE KEPT SEPARATE

One read is used for every node mode. Each node mode has its own junctions and its own
pieces. So a piece of a road is never joined to a piece of a railway.

Example: a road and a railway share node 9, at a level crossing. Pass 1 meets node 9
once in the ways of `road` and once in the ways of `rail`. Node 9 is a junction of
neither node mode, and neither way is cut there.

Example: a way with the tags `railway=rail` and `route=shuttle_train` is a railway and
a ferry, so both node modes keep it. In the ways of each node mode, pass 1 meets
each node of this way once. No node of the way is a junction for that reason. With one
set of met nodes for the two node modes, pass 1 would meet the way twice: each of its
nodes would be a junction, and the way would be cut at every node.
"""

import difflib
import gc
import logging
import warnings
import math
import os
from array import array
from collections.abc import Callable, Container, Iterable, Iterator, Sequence
from typing import NamedTuple
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

from scgraph.geometry.coordinates import decode_coordinate
from scgraph.network_model.edge_classes import CLASS_IDS, CLASS_TABLE
from scgraph.geometry.near_nodes import NearNodes
from scgraph.sources.osm.traveler_rules import (
    CLASSES_CLOSED_WITHOUT_AN_ACCESS_KEY,
    TURN_RESTRICTION_KEYS,
    get_turn_restriction_kind,
    get_way_direction,
    is_closed_to,
)
from scgraph.sources.osm.id_filter import (
    SortedIds,
    read_with_id_filter,
    sort_ids,
)
from scgraph.network_assembly.polylines import (
    PieceArrays,
    cut_polylines,
)
from scgraph.infrastructure.step_logs import log_step
from scgraph.infrastructure.argument_checks import check_is_not_string

if TYPE_CHECKING:  # annotations only: osmium stays optional at run time
    import osmium

__all__ = [
    "CYCLEWAYS",
    "FERRIES",
    "FOOTWAYS",
    "HIGHWAY_VALUES",
    "LOCAL_STREETS",
    "MAIN_RAILWAY_LINES",
    "MAIN_ROADS",
    "MOTORWAYS",
    "RAILWAY_LINES",
    "REGIONAL_ROADS",
    "ROADS_BETWEEN_TOWNS",
    "STREETS_FOR_BIKES",
    "STREETS_FOR_CARS",
    "STREETS_FOR_TRUCKS",
    "STREETS_FOR_WALKERS",
    "get_way_direction",
    "select_main_roads",
    "select_main_roads_with_class",
]

# The steps of a build log under one logger name, wherever their module is.
logger = logging.getLogger("scgraph.pipelines")


# THE NAMED LISTS OF CLASSES
#
# Each named list below is a tuple of names of classes, for the argument `classes`
# of `GeoGraph.load_from_osm`. `+` joins two named lists. The load accepts a name
# that is there twice.
#
# A named list names ways. The traveler of the load says which of these ways are
# open (`scgraph.sources.osm.traveler_rules`). The quoted definitions come from two pages of
# the OpenStreetMap wiki, `Key:highway` and `Tag:highway=unclassified`
# (https://wiki.openstreetmap.org/wiki/Key:highway).
#
# The first group names the ways by what they are.

# The motorways, with the links that join them to the other roads
MOTORWAYS = ("motorway", "motorway_link")
# The roads between large towns, with their links: the roads of the released networks
MAIN_ROADS = (*MOTORWAYS, "trunk", "trunk_link", "primary", "primary_link")
# The roads that "often link towns" (secondary) and "smaller towns and villages"
# (tertiary), with their links
REGIONAL_ROADS = ("secondary", "secondary_link", "tertiary", "tertiary_link")
# The streets of a town. An `unclassified` road is one of "the least important
# through roads". A `residential` road gives "access to housing". On a
# `living_street`, "pedestrians have legal priority over cars".
LOCAL_STREETS = ("unclassified", "residential", "living_street")
# The ways made for bicycles
CYCLEWAYS = ("cycleway",)
# The ways made for walkers, and the paths without a stated user
FOOTWAYS = ("footway", "pedestrian", "path", "steps")
# The ferries, and the shuttle trains that carry vehicles as in the Channel Tunnel.
# The traveler of the load says which are open. Their `route` values are their
# classes. Give them together with classes of roads: a ferry joins two road nodes.
FERRIES = ("ferry", "shuttle_train")
# The high-speed lines and the main lines. One load reads roads and ferries, or
# railway lines.
MAIN_RAILWAY_LINES = ("rail_highspeed", "rail_main")
# Every railway line: the branch lines and the other lines too
RAILWAY_LINES = (*MAIN_RAILWAY_LINES, "rail_branch", "rail_other")

# The second group names the roads and the streets that one kind of traveler uses.
# None of its named lists holds the ferries.

# For a trip between two towns, without the streets of the towns
ROADS_BETWEEN_TOWNS = MAIN_ROADS + REGIONAL_ROADS
# For a car or a van, to every address of a town
STREETS_FOR_CARS = ROADS_BETWEEN_TOWNS + LOCAL_STREETS
# For a truck in a town: the through roads, without the streets that give access to
# housing. An `unclassified` road is "commonly found in industrial, retail, or
# commercial areas".
STREETS_FOR_TRUCKS = ROADS_BETWEEN_TOWNS + ("unclassified",)
# For a bicycle: no motorway and no trunk road. A bike takes a footway or a
# pedestrian street only where a tag opens it, such as `bicycle=yes`.
STREETS_FOR_BIKES = (
    "primary",
    "primary_link",
    *REGIONAL_ROADS,
    *LOCAL_STREETS,
    *CYCLEWAYS,
    "path",
    "footway",
    "pedestrian",
)
# For a walker: no motorway and no trunk road. A walker takes a cycleway only where a
# tag opens it, such as `foot=yes`.
STREETS_FOR_WALKERS = (
    "primary",
    "primary_link",
    *REGIONAL_ROADS,
    *LOCAL_STREETS,
    *FOOTWAYS,
    *CYCLEWAYS,
)

# The length in km at which a way is cut, at the next point. With nodes this close,
# the origin and the destination of a route join the network near where they are.
MAX_KM_BETWEEN_NODES = 2
# The farthest that an end of a ferry may be from the road node that it joins, in km
FERRY_END_KM = 2

# The classes of a load that names none, for each traveler. For a car and a truck,
# they are the road classes of the released networks.
DEFAULT_CLASSES = {
    "car": MAIN_ROADS + FERRIES,
    "truck": MAIN_ROADS + FERRIES,
    "bike": STREETS_FOR_BIKES + FERRIES,
    "walker": STREETS_FOR_WALKERS + FERRIES,
}
# The names of `MAIN_ROADS`, as a set: `select_main_roads` tests each way of a file
_NAMES_OF_MAIN_ROADS = frozenset(MAIN_ROADS)
# The `highway` values of a way that the OpenStreetMap wiki gives for a road or a
# path (https://wiki.openstreetmap.org/wiki/Key:highway). Each one is the name of a
# class of roads. The values `proposed` and `construction` are roads that are planned
# or being built. Another name is most often a typing mistake, so a load refuses it.
HIGHWAY_VALUES = set(MAIN_ROADS) | {
    "secondary",
    "secondary_link",
    "tertiary",
    "tertiary_link",
    "unclassified",
    "residential",
    "living_street",
    "service",
    "pedestrian",
    "track",
    "bus_guideway",
    "escape",
    "raceway",
    "road",
    "busway",
    "footway",
    "bridleway",
    "steps",
    "corridor",
    "path",
    "via_ferrata",
    "cycleway",
    "proposed",
    "construction",
}


def require_osmium() -> ModuleType:
    """Return the module `osmium`. Raise an ImportError that says how to install it
    when it is missing."""
    try:
        import osmium
    except ImportError as error:
        raise ImportError(
            "Reading OSM files needs the optional dependency osmium: pip install scgraph[osm]"
        ) from error
    return osmium


def select_main_roads(tags: "osmium.osm.TagList") -> int | None:
    """Return the direction of a main road (`MAIN_ROADS`), and None for any other way."""
    return (
        get_way_direction(tags)
        if tags.get("highway") in _NAMES_OF_MAIN_ROADS
        else None
    )


def select_main_roads_with_class(
    tags: "osmium.osm.TagList",
) -> tuple[int, str] | None:
    """Return the direction and the class of a main road, and None for any other way.
    The class is the `highway` value of the way. Example: a one-way motorway gives
    `(1, "motorway")`.
    """
    direction = select_main_roads(tags)
    return None if direction is None else (direction, tags["highway"])


def select_vehicle_ferries(tags: "osmium.osm.TagList") -> int | None:
    """Return 0 (both ways) for a vehicle ferry, and None for any other way. A vehicle
    ferry is a ferry, or a shuttle train that carries cars and lorries (as in the Channel
    Tunnel), that is not closed to motor vehicles.
    """
    if tags.get("route") in FERRIES and "no" not in (
        tags.get("motor_vehicle"),
        tags.get("motorcar"),
    ):
        return 0
    return None


def select_vehicle_ferries_with_class(
    tags: "osmium.osm.TagList",
) -> tuple[int, str] | None:
    """Return the direction and the class of a vehicle ferry, and None for any other
    way. The class is the `route` value of the way. Example: a shuttle train gives
    `(0, "shuttle_train")`.
    """
    direction = select_vehicle_ferries(tags)
    return None if direction is None else (direction, tags["route"])


def select_rail(tags: "osmium.osm.TagList") -> int | None:
    """Return 0 (both ways) for a railway line (`railway=rail`) that is not a siding,
    a spur or a yard track, and None for any other way.
    """
    if tags.get("railway") != "rail":
        return None
    # Of the service tracks, only a crossover is kept: it joins the two tracks of a
    # double line drawn track by track. Without it, one track is an island.
    if tags.get("service") not in (None, "crossover"):
        return None
    # A track carries trains both ways, and the two tracks of a double line have the
    # same km. A `oneway` tag is not followed: where no crossover lies beyond the end
    # of a one-way track (a terminus, the edge of an extract), that end would have no
    # return and would fall out of the strongly connected network.
    return 0


def select_rail_with_class(
    tags: "osmium.osm.TagList",
) -> tuple[int, str] | None:
    """Return the direction and the class of a railway line, and None for any other
    way. A line with `highspeed=yes` has the class `rail_highspeed`. Another line has
    the class of its `usage` value: `rail_main` for `main`, `rail_branch` for `branch`,
    and `rail_other` for any other value or none.
    """
    direction = select_rail(tags)
    if direction is None:
        return None
    if tags.get("highspeed") == "yes":
        return direction, "rail_highspeed"
    usage = {"main": "rail_main", "branch": "rail_branch"}
    return direction, usage.get(tags.get("usage"), "rail_other")


def resolve_classes(
    classes: Iterable[str] | None, traveler: str = "car"
) -> tuple[list[str], str]:
    """Return the names of the classes of the ways to keep, and their edge mode.

    `classes` is the argument of `GeoGraph.load_from_osm`. The names come back
    sorted, each one once. So two calls that name the same classes, in any order,
    keep the same ways with the same class ids.

    Example: `["trunk", "motorway", "trunk"]` gives `(["motorway", "trunk"], "road")`,
    and `["rail_main"]` gives `(["rail_main"], "rail")`.

    Args:
        classes: A list of names, or None for the classes of the traveler in
            `DEFAULT_CLASSES`. A name is a class of `CLASS_TABLE` or a value of
            `HIGHWAY_VALUES`.
        traveler: One of `scgraph.sources.osm.traveler_rules.TRAVELERS`, as
            `check_traveler` checks it.

    Returns:
        The sorted names, and their edge mode: `rail` for railway lines, and `road`
        for roads and ferries.

    Raises:
        TypeError: `classes` is a string: a list of names is expected.
        ValueError: No name is given, or a name is not a class. The names have more
            than one edge mode, or the edge mode of the sea lanes or of the flights.
            Every name is a class of ferries: a ferry joins two road nodes, so a load
            of ferries alone keeps no way.
    """
    check_is_not_string(classes, "classes")
    class_names = sorted(
        set(DEFAULT_CLASSES[traveler] if classes is None else classes)
    )
    if not class_names:
        raise ValueError(
            "classes is empty: name one class at least, or give no classes to "
            "load the default classes of the traveler"
        )
    edge_mode_of_class = {row["name"]: row["edge_mode"] for row in CLASS_TABLE}
    known_names = HIGHWAY_VALUES | edge_mode_of_class.keys()
    unknown_names = [
        f"'{name}'"
        + "".join(
            f" (did you mean '{close_name}'?)"
            for close_name in difflib.get_close_matches(name, known_names, n=1)
        )
        for name in class_names
        if name not in known_names
    ]
    if unknown_names:
        raise ValueError(
            f"classes names {', '.join(unknown_names)}: not a class of scgraph, "
            "and not a `highway` value of a road or of a path. "
            "`scgraph.sources.osm.reader.HIGHWAY_VALUES` holds these values. Give a "
            "`select` function to keep the ways of another value"
        )
    edge_modes = {edge_mode_of_class.get(name, "road") for name in class_names}
    if len(edge_modes) > 1 or not edge_modes <= {"road", "rail"}:
        raise ValueError(
            f"The classes {class_names} have the edge modes {sorted(edge_modes)}. "
            "One load reads roads and ferries, or railway lines: "
            "build_geograph('osm_region_multimodal', region=...) builds a network "
            "with every edge mode"
        )
    if set(class_names) <= set(FERRIES):
        raise ValueError(
            f"The classes {class_names} are ferries. A ferry joins two "
            "road nodes: name the classes of the roads with them"
        )
    return class_names, edge_modes.pop()


def warn_of_closed_classes(class_names: Iterable[str], traveler: str) -> None:
    """Warn when a caller names classes that are closed to the traveler.

    Such a class is closed without an access key
    (`CLASSES_CLOSED_WITHOUT_AN_ACCESS_KEY`), and it is not a default class of the
    traveler. The load keeps its ways only where a tag opens them. So the named
    list of another traveler gives a network without most of its ways.

    Example: `STREETS_FOR_BIKES` with the traveler `car` warns of `cycleway`,
    `footway`, `path` and `pedestrian`.
    """
    closed = sorted(
        set(class_names)
        & CLASSES_CLOSED_WITHOUT_AN_ACCESS_KEY[traveler]
        - set(DEFAULT_CLASSES[traveler])
    )
    if closed:
        warnings.warn(
            f"The classes {closed} are closed to a {traveler}: the load keeps "
            "their ways only where a tag opens them. Name the traveler of these "
            "classes with the argument traveler",
            stacklevel=3,
        )


def build_selects_for_classes(
    class_names: Iterable[str],
    edge_mode: str,
    traveler: str = "car",
    vehicle_height_meters: float | None = None,
    vehicle_weight_tonnes: float | None = None,
) -> tuple[Callable, Callable | None, tuple[str, ...]]:
    """Return the select functions and the tag keys that keep the ways of some classes
    that are open to a traveler.

    The class of a road is its `highway` value: `residential` or `service` as well
    as `motorway`. The class of a ferry is its `route` value. The select functions
    keep a way of these classes unless it is closed to the traveler, and give its
    direction for the traveler (`scgraph.sources.osm.traveler_rules`). A railway line gets
    its class from `select_rail_with_class`. The traveler has no effect on railway
    lines.

    Example: with `["motorway", "residential"]`, the edge mode `road` and a car, the
    first function returns `(1, "motorway")` for a motorway, `(0, "residential")` for
    a two-way residential street and None for a primary road. The second value is
    None, and the tag keys are `("highway",)`. With `"ferry"` among the names, the
    second function returns `(0, "ferry")` for a ferry, and the tag keys are
    `("highway", "route")`.

    Args:
        class_names: The names of the classes to keep, as `resolve_classes` returns
            them.
        edge_mode: The edge mode of these classes: `rail` for railway lines, and
            `road` for roads and ferries.
        traveler: One of `scgraph.sources.osm.traveler_rules.TRAVELERS`.
        vehicle_height_meters: The height of the vehicle in meters, or None.
        vehicle_weight_tonnes: The weight of the vehicle in tonnes, or None.

    Returns:
        The select function of the ways, the select function of the ferries, and the
        tag keys of the ways that reach them. The select function of the ferries is
        None when no name is a class of ferries.
    """
    class_names = frozenset(class_names)

    def keep_named_classes(select_with_class):
        def select(tags):
            selected = select_with_class(tags)
            if selected is None or selected[1] not in class_names:
                return None
            return selected

        return select

    if edge_mode == "rail":
        return keep_named_classes(select_rail_with_class), None, ("railway",)

    limits = (vehicle_height_meters, vehicle_weight_tonnes)

    # Each function tests the class first: a way of another class costs one lookup.
    def select_roads(tags):
        highway = tags.get("highway")
        if highway not in class_names or is_closed_to(
            tags, highway, traveler, *limits
        ):
            return None
        return get_way_direction(tags, traveler), highway

    def select_ferries(tags):
        route = tags.get("route")
        if route not in class_names or is_closed_to(
            tags, route, traveler, *limits
        ):
            return None
        return 0, route

    if class_names.isdisjoint(FERRIES):
        return select_roads, None, ("highway",)
    return select_roads, select_ferries, ("highway", "route")


@contextmanager
def _open_source(source, entities):
    # `source` is a path, an osmium input, or a source object. A source object gives
    # a new stream for each pass (see `locate_ways`).
    if not hasattr(source, "stream"):
        yield source
        return
    with source.stream(entities) as stream:
        yield require_osmium().io.File(f"/dev/fd/{stream.fileno()}", "pbf")


def _select_ways(osmium, source, selects, tag_keys, *filters, class_names=()):
    """Yield `(node mode, kind, direction, class_name, way)` for each way, once for
    each node mode that keeps it. In a node mode, a way goes to the first select
    function that keeps it, in the order of the dict. `class_name` is None when the
    select function returns a direction alone, and one of `class_names` otherwise.
    osmium drops the ways that have none of `tag_keys`, and the ways that `filters`
    refuse, before Python sees them.
    """
    with _open_source(source, osmium.osm.WAY) as file:
        ways = osmium.FileProcessor(file, osmium.osm.WAY)
        if tag_keys:
            ways = ways.with_filter(osmium.filter.KeyFilter(*tag_keys))
        for osmium_filter in filters:
            ways = ways.with_filter(osmium_filter)
        for way in ways:
            for mode, kinds in selects.items():
                for kind, select in kinds.items():
                    selected = select(way.tags)
                    if selected is None:
                        continue
                    direction, class_name = (
                        selected
                        if isinstance(selected, tuple)
                        else (selected, None)
                    )
                    if (
                        type(direction) is not int
                        or not -1 <= direction <= 1
                        or (
                            class_name is not None
                            and class_name not in class_names
                        )
                    ):
                        raise ValueError(
                            f"select returned {selected!r}: 1, -1, 0, a pair "
                            "(direction, name of scgraph.pipelines.CLASS_TABLE) or None"
                        )
                    yield mode, kind, direction, class_name, way
                    break


def _is_bridge_or_tunnel(tags):
    """Return True when the tag `bridge` or `tunnel` has a value other than `no`."""
    return tags.get("bridge", "no") != "no" or tags.get("tunnel", "no") != "no"


def _read_sorted_ids(filename):
    """Return the sorted ids that a file of the work folder holds, 8 bytes each."""
    ids = array("q")
    with open(filename, "rb") as file:
        ids.fromfile(file, os.path.getsize(filename) // 8)
    return SortedIds(ids)


def locate_ways(
    source: "str | os.PathLike | object",
    selects: dict[str, dict[str, Callable]],
    tag_keys: tuple[str, ...] = (),
    work_dir: str | os.PathLike | None = None,
    class_names: Container[str] = (),
) -> tuple[
    dict[str, SortedIds],
    Iterator[
        tuple[
            str, str, int, str | None, list[tuple[int, list[float]]], int, bool
        ]
    ],
]:
    """Locate the ways of `source` that the select functions keep.

    The function reads the file in three passes (ways, nodes, ways again), as the module
    docstring explains. One call reads the ways of every node mode. Example: the node
    modes `road` and `rail`, and the kinds `ways` and `ferries` of the node mode `road`.

    Args:
        source: The path of an OSM file, or a source object such as `StreamedPbf`. A
            source object has a method `stream(entities)`. It returns a context manager
            that gives the bytes of a new input for `osmium.FileProcessor`: one per pass,
            for the entities that the pass reads (`osmium.osm.WAY` or `NODE`). The context
            manager ends the input when the pass ends, and stops it when the pass ended on
            an exception.
        selects: The select functions, as `{node mode: {kind: select}}`. In a node
            mode, a way goes to the first function that keeps it, in the order of the
            dict. A way that two node modes keep goes to each of them.
        tag_keys: If given, osmium drops the ways that have none of these tag keys,
            before a select function sees them.
        work_dir: A folder for the files of the function. Without it, the positions of
            the nodes are in memory (osmium index `flex_mem`). With it, they are in the
            file `nodes` of the folder (`sparse_file_array`), which a planet file needs.
            The folder also keeps the junctions and the ids of the kept ways. When its
            marker `pass2.done` is there, the function reuses these files and skips
            passes 1 and 2. Otherwise it empties `nodes` first. The caller deletes the
            folder.
        class_names: The class names that a select function may give with the direction
            of a way. A pipeline gives the names of `scgraph.pipelines.CLASS_TABLE`. Empty
            by default: a select function then gives the direction alone.

    Returns:
        `(junctions, polylines)`. `junctions[mode]` holds the OSM ids of the nodes
        where kept ways of the node mode `mode` meet, or where one of them crosses
        itself. `id in junctions[mode]` tests one id. `polylines` is a generator of
        `(node mode, kind, direction, class_name, vertices, way_id, flag)`.
        `class_name` is the class that the select function gave to the way, or None.
        `vertices` is a list of `(id, [latitude, longitude])`. The pair `(direction,
        vertices)` is a polyline, in the form that `cut_polylines` takes. `way_id` is
        the id of the way in the file. `flag` is true for a way on a bridge or in a
        tunnel. A way is split where one of its nodes is missing from the file.

    Memory: 8 bytes for each node of each kept way while pass 1 sorts them, then 8
    bytes for each node id that pass 2 looks for, 16 bytes for each node position in
    the index of osmium, and 8 bytes for each kept way. An id filter of osmium takes 32
    MiB at most (`scgraph.sources.osm.id_filter`). None of this depends on the size of
    the file.
    """
    osmium = require_osmium()
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
    pass2_done = os.path.join(work_dir, "pass2.done") if work_dir else None
    junction_files = (
        {
            mode: os.path.join(work_dir, f"pass1_junctions_{mode}.bin")
            for mode in selects
        }
        if work_dir
        else {}
    )
    ways_file = os.path.join(work_dir, "pass1_ways.bin") if work_dir else None
    nodes_file = os.path.join(work_dir, "nodes") if work_dir else None
    node_store = "sparse_file_array," + nodes_file if nodes_file else "flex_mem"

    # Resume: if pass 2 was already completed, reload junctions and kept ways from disk
    if (
        work_dir
        and pass2_done
        and os.path.isfile(pass2_done)
        and all(map(os.path.isfile, junction_files.values()))
        and os.path.isfile(ways_file)
        and nodes_file
        and os.path.isfile(nodes_file)
        and os.path.getsize(nodes_file) > 0
    ):
        junctions = {
            mode: _read_sorted_ids(junction_file)
            for mode, junction_file in junction_files.items()
        }
        kept_ways = _read_sorted_ids(ways_file)
        store = osmium.index.create_map(node_store)
    else:
        # First pass: the nodes of the kept ways, for each node mode. In the ways of
        # one node mode, a node met a second time is a junction of that node mode.
        refs = {mode: array("q") for mode in selects}
        kept_way_ids = array("q")
        for mode, _, _, _, way in _select_ways(
            osmium, source, selects, tag_keys, class_names=class_names
        ):
            kept_way_ids.append(way.id)
            refs[mode].extend(node.ref for node in way.nodes)
        junctions, node_ids = {}, array("q")
        for mode, mode_refs in refs.items():
            mode_node_ids, junctions[mode] = sort_ids(mode_refs)
            node_ids.extend(mode_node_ids.ids)
        node_ids, _ = sort_ids(node_ids)
        kept_ways, _ = sort_ids(kept_way_ids)
        del refs
        gc.collect()

        if work_dir and ways_file:
            for mode, junction_file in junction_files.items():
                with open(junction_file, "wb") as f:
                    junctions[mode].ids.tofile(f)
            with open(ways_file, "wb") as f:
                kept_ways.ids.tofile(f)

        # Second pass: the positions of the nodes of the kept ways, into `store`
        if nodes_file:
            open(nodes_file, "wb").close()
        store = osmium.index.create_map(node_store)
        for nodes, id_filter in read_with_id_filter(
            osmium, source, osmium.osm.NODE, node_ids
        ):
            with osmium.io.Reader(nodes, osmium.osm.NODE) as reader:
                osmium.apply(
                    reader, id_filter, osmium.NodeLocationsForWays(store)
                )
        del node_ids
        gc.collect()

        # Drop OS page cache to avoid memory pressure on large extracts
        if nodes_file and hasattr(os, "posix_fadvise"):
            try:
                fd = os.open(nodes_file, os.O_RDONLY)
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                os.close(fd)
            except OSError:
                pass

        if work_dir and pass2_done:
            Path(pass2_done).write_text("done\n")

    # Third pass, as the polylines are read: the located pieces of the kept ways
    def polylines(locations):
        locations.ignore_errors()
        for ways, id_filter in read_with_id_filter(
            osmium, source, osmium.osm.WAY, kept_ways
        ):
            for mode, kind, direction, class_name, way in _select_ways(
                osmium,
                ways,
                selects,
                tag_keys,
                id_filter,
                locations,
                class_names=class_names,
            ):
                flag = _is_bridge_or_tunnel(way.tags)
                for piece in _split_at_unlocated_nodes(way.nodes):
                    yield mode, kind, direction, class_name, piece, way.id, flag

    return junctions, polylines(osmium.NodeLocationsForWays(store))


def build_way_pieces(
    source: "str | os.PathLike | object",
    selects: dict[str, Callable],
    tag_keys: tuple[str, ...],
    max_km_between_nodes: float,
    work_dir: str | os.PathLike | None = None,
    optional_modes: tuple[str, ...] = (),
    shape_tolerance_meters: float | None = 50,
    ferry_selects: dict[str, Callable] | None = None,
    class_ids: dict[str, int] | None = None,
) -> dict[str, PieceArrays]:
    """Read the ways of `source` that the select functions keep, and cut them into pieces.

    `selects` gives the select function of the ways of each node mode, as
    `{mode: select}`. One call reads the file once for all the node modes.
    A way is cut at the junctions of its node mode, and at the first point where a piece
    reaches `max_km_between_nodes` (`cut_polylines`). `ferry_selects` gives the
    select function of the ferries of a node mode, as `{mode: select}`. The
    function reads them as the kind `ferries` of the node mode. A ferry is cut at
    its junctions only, not by length. Each piece of a ferry joins the
    nodes closest its two ends, if both are within FERRY_END_KM
    (`build_ferry_edges`). A ferry joins nodes of its own node mode: the ends of the
    pieces of that node mode. A piece has the class that the select function gave to
    its way, if it gave one. `class_ids` gives the id of each class that a select
    function may give, as `{name: id}`. None takes the ids of
    `scgraph.pipelines.CLASS_TABLE`. The shape of a piece is simplified to within
    `shape_tolerance_meters`, and None keeps every shape point. With `work_dir`, the
    positions of the nodes and the pieces are kept in files of that folder, and a
    later call reuses them. A folder serves one set of arguments: the caller empties it
    before a call with other arguments. Each step logs its counts at DEBUG.

    Returns:
        The pieces of each node mode, by name (`scgraph.network_assembly.polylines.PieceArrays`).

    Raises:
        ValueError: The select functions of a node mode keep no way, and the node mode
            is not in `optional_modes`. The message names the node mode. An optional
            node mode without a way has no piece.
    """
    if class_ids is None:
        class_ids = CLASS_IDS
    # One read of the file gives the ways and the ferries, as two kinds of each node
    # mode
    kinds = {mode: {"ways": select} for mode, select in selects.items()}
    for mode, select in (ferry_selects or {}).items():
        kinds.setdefault(mode, {})["ferries"] = select
    # `PieceArrays` names its files by column, so two node modes cannot share a folder.
    pieces_dirs = {
        mode: os.path.join(work_dir, f"pieces_{mode}") if work_dir else None
        for mode in kinds
    }
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
        done_marker = os.path.join(work_dir, "ways.done")
        if os.path.isfile(done_marker):
            return {
                mode: PieceArrays(work_dir=pieces_dirs[mode], truncate=False)
                for mode in kinds
            }
    with log_step(logger, "read and cut the ways", {}) as counts:
        junctions, ways = locate_ways(
            source,
            kinds,
            tag_keys,
            work_dir=work_dir,
            class_names=class_ids,
        )
        pieces = {
            mode: PieceArrays(shape_tolerance_meters, pieces_dirs[mode])
            for mode in kinds
        }
        # The ferries of each node mode, as (class id, flag of a bridge or a
        # tunnel, direction, vertices)
        ferries = {mode: [] for mode in kinds}
        for mode, kind, direction, class_name, vertices, way_id, flag in ways:
            # A way without a class has no row
            class_id = class_ids.get(class_name)
            if kind == "ferries":
                ferries[mode].append((class_id, flag, direction, vertices))
                continue
            vertex_points = dict(vertices)
            # A bridge or a tunnel is cut only where it meets another way. A node
            # inside a tunnel would read the mountain above it, and the elevation
            # of a bridge or a tunnel comes from its two ends.
            cut_km = math.inf if flag else max_km_between_nodes
            for origin_id, destination_id, km, _, shape in cut_polylines(
                (direction, vertices), junctions[mode], cut_km
            ):
                ends = vertex_points[origin_id], vertex_points[destination_id]
                pieces[mode].append(
                    origin_id,
                    destination_id,
                    km,
                    direction,
                    ends,
                    shape,
                    class_id,
                    way_id,
                    flag,
                )
        for mode_pieces in pieces.values():
            mode_pieces.flush()
        counts["pieces"] = sum(
            len(mode_pieces.km) for mode_pieces in pieces.values()
        )
    for mode, mode_pieces in pieces.items():
        if not len(mode_pieces.km) and mode not in optional_modes:
            raise ValueError(
                f"No way of {source} is kept for the node mode {mode}"
            )
    for mode, mode_pieces in pieces.items():
        if mode not in (ferry_selects or {}):
            continue
        with log_step(logger, "attach the ferries", {}) as counts:
            # The road nodes are the ends of the pieces, in units of 1e-7 degree. They
            # are read in place. Each piece has two ends, and the ends are numbered in
            # a row: end `2 * i` is the origin of piece `i`, and end `2 * i + 1` is
            # its destination. When two ends are as near, the first one is taken.
            latitudes = mode_pieces.ends[0::2]
            longitudes = mode_pieces.ends[1::2]
            ids = (mode_pieces.origins, mode_pieces.destinations)
            near = NearNodes(latitudes, longitudes)
            closest = partial(near.find_closest, km=FERRY_END_KM)
            # A ferry is cut at its junctions only. Each piece gives edges of its class.
            edges = []
            for class_id, flag, direction, vertices in ferries[mode]:
                vertex_points = dict(vertices)
                for origin_id, destination_id, km, _, shape in cut_polylines(
                    (direction, vertices), junctions[mode], math.inf
                ):
                    edges += (
                        (*edge, class_id, flag)
                        for edge in build_ferry_edges(
                            vertex_points[origin_id],
                            vertex_points[destination_id],
                            km,
                            direction,
                            shape,
                            closest,
                        )
                    )
            for u, v, km, shape, class_id, flag in edges:
                road = [
                    [
                        decode_coordinate(latitudes[w]),
                        decode_coordinate(longitudes[w]),
                    ]
                    for w in (u, v)
                ]
                end_ids = ids[u % 2][u // 2], ids[v % 2][v // 2]
                # A ferry edge joins two road nodes: it is the piece of no way
                mode_pieces.append(
                    *end_ids, km, 1, road, shape, class_id, 0, flag
                )
            mode_pieces.flush()
            counts["edges"] = len(edges)
    if work_dir:
        # The marker is written after the last flush: it says that every piece is on
        # disk
        Path(done_marker).write_text("done\n")
    return pieces


def build_ferry_edges(
    origin: list[float],
    destination: list[float],
    km: float,
    direction: int,
    shape: list[list[float]],
    closest: Callable,
) -> Iterator[tuple[int, int, float, list[list[float]]]]:
    """Yield `(u, v, km, shape)` for each ferry edge that a piece of a ferry gives.

    `origin`, `destination`, `km`, `direction` and `shape` are one piece, as
    `cut_polylines` returns it, with the points of its two ends. `closest(point)`
    returns `(km, road node)` for an end of a ferry. The piece gives no edge unless
    both its ends are within FERRY_END_KM of a road node, and these two road nodes
    differ. It then gives the edge from `u` to `v` if `direction` is 0 or 1, and the
    edge from `v` to `u` if `direction` is 0 or -1. `u` and `v` are these road nodes.
    `shape` starts and ends with the ends of the ferry, unless they are the road nodes
    themselves. `km` is the length of this drawing: the ferry route, and the straight
    line from each of its ends to its road node. So the edge is never shorter than the
    straight line between its two nodes, which the heuristics of an A* search rely on.

    Example: a ferry route of 5 km starts 0.6 km from the road node `u` and ends at the
    road node `v`. Its edge has 5.6 km.
    """
    (to_u, u), (to_v, v) = closest(origin), closest(destination)
    if u == v or max(to_u, to_v) > FERRY_END_KM:
        return
    drawing = [origin] * (to_u > 0) + shape + [destination] * (to_v > 0)
    if direction >= 0:
        yield u, v, to_u + km + to_v, drawing
    if direction <= 0:
        yield v, u, to_v + km + to_u, drawing[::-1]


def _split_at_unlocated_nodes(way_nodes):
    """Split a way where a node has no position: the node is missing from the file, for
    example outside an extract.
    """
    piece = []
    for node in way_nodes:
        if node.location.valid():
            piece.append((node.ref, [node.lat, node.lon]))
            continue
        if len(piece) > 1:
            yield piece
        piece = []
    if len(piece) > 1:
        yield piece


class TurnRestriction(NamedTuple):
    """A turn restriction of an OpenStreetMap file (module docstring, *How a turn
    restriction is read*)."""

    # True when the restriction gives the only turn that is allowed
    is_only: bool
    from_way_id: int
    # The node where the driver turns, or None when the relation has `via` ways
    via_node_id: int | None
    # The ways between the `from` way and the `to` way, in the order of the relation
    via_way_ids: list[int]
    to_way_id: int


def read_turn_restrictions(
    source: "str | os.PathLike | object", traveler: str = "car"
) -> list[TurnRestriction]:
    """Read the turn restrictions of an OpenStreetMap file for a traveler.

    Args:
        source: The path of an OSM file, or a source object, as `locate_ways`
            takes. The function calls `source.stream(osmium.osm.RELATION)` once.
        traveler: One of `scgraph.sources.osm.traveler_rules.TRAVELERS`. A walker follows
            no turn restriction, so the function reads no file for a walker.

    Returns:
        The turn restrictions that the rules of the module docstring keep.
    """
    if not TURN_RESTRICTION_KEYS[traveler]:
        return []
    osmium = require_osmium()
    restrictions = []
    with _open_source(source, osmium.osm.RELATION) as file:
        for relation in osmium.FileProcessor(
            file, osmium.osm.RELATION
        ).with_filter(osmium.filter.TagFilter(("type", "restriction"))):
            kind = get_turn_restriction_kind(relation.tags, traveler) or ""
            if not kind.startswith(("no_", "only_")):
                continue
            # The ids of the members of each role, by the type of the member:
            # "n" for a node, "w" for a way
            members = {"from": {}, "via": {}, "to": {}}
            for member in relation.members:
                if member.role in members:
                    members[member.role].setdefault(member.type, []).append(
                        member.ref
                    )
            from_way_ids = members["from"].get("w", [])
            to_way_ids = members["to"].get("w", [])
            via_node_ids = members["via"].get("n", [])
            via_way_ids = members["via"].get("w", [])
            if (
                len(from_way_ids) == len(to_way_ids) == 1
                and len(members["from"]) == len(members["to"]) == 1
                and len(members["via"]) == 1
                and (len(via_node_ids) == 1 or via_way_ids)
            ):
                restrictions.append(
                    TurnRestriction(
                        kind.startswith("only_"),
                        from_way_ids[0],
                        via_node_ids[0] if via_node_ids else None,
                        via_way_ids,
                        to_way_ids[0],
                    )
                )
    return restrictions


def list_forbidden_turns(
    graph: dict, restrictions: Sequence[TurnRestriction]
) -> list[list[int]]:
    """Give turn restrictions as the forbidden turns of a graph (the docstring of
    this module, *How a turn restriction is read*).

    Args:
        graph: The graph, as a dict of arrays with `edge_way_ids` and
            `external_node_ids`. A graph without `edge_way_ids` gives no forbidden
            turn. The function removes `edge_way_ids` from the dict, because no later
            step reads it.
        restrictions: The turn restrictions, as `read_turn_restrictions` returns
            them.

    Returns:
        The forbidden turns, each as a list of node ids of the graph.
    """
    edge_way_ids = graph.pop("edge_way_ids", None)
    if edge_way_ids is None or not restrictions:
        return []
    node_first_edge_ids = graph["node_first_edge_ids"]
    edge_destination_node_ids = graph["edge_destination_node_ids"]
    named_way_ids, via_node_ids = set(), set()
    for restriction in restrictions:
        named_way_ids.update(
            (
                restriction.from_way_id,
                *restriction.via_way_ids,
                restriction.to_way_id,
            )
        )
        via_node_ids.add(restriction.via_node_id)
    # The edges of each named way, as (origin id, destination id)
    edges_of_way = {way_id: [] for way_id in named_way_ids}
    for origin_id in range(len(node_first_edge_ids) - 1):
        for edge_id in range(
            node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
        ):
            if edge_way_ids[edge_id] in edges_of_way:
                edges_of_way[edge_way_ids[edge_id]].append(
                    (origin_id, edge_destination_node_ids[edge_id])
                )
    node_id_of_via = {
        external_id: node_id
        for node_id, external_id in enumerate(graph["external_node_ids"])
        if external_id in via_node_ids
    }

    forbidden_turns = []
    for restriction in restrictions:
        from_edges = edges_of_way[restriction.from_way_id]
        if (
            restriction.via_node_id is not None
            and restriction.from_way_id == restriction.to_way_id
        ):
            # A U-turn at the `via` node: the node after the turn is the node
            # before the turn. The steps below would take the next node of the
            # way as the node after the turn, and forbid to go straight on.
            via_id = node_id_of_via.get(restriction.via_node_id)
            if not restriction.is_only:
                forbidden_turns.extend(
                    [before_id, via_id, before_id]
                    for before_id, destination_id in from_edges
                    if destination_id == via_id
                )
            continue
        # 1. The turn nodes
        if restriction.via_node_id is not None:
            turn_node_ids = [node_id_of_via.get(restriction.via_node_id)]
        else:
            turn_node_ids = _follow_via_ways(
                from_edges,
                [edges_of_way[way_id] for way_id in restriction.via_way_ids],
            )
        if turn_node_ids is None or turn_node_ids[0] is None:
            continue
        # 2. The node before the turn. 3. The node after the turn. The driver
        # does not come back along the first `via` way, nor go on along the last
        # one.
        before_node_ids = [
            origin_id
            for origin_id, destination_id in from_edges
            if destination_id == turn_node_ids[0]
            and origin_id not in turn_node_ids[1:2]
        ]
        after_node_ids = [
            destination_id
            for origin_id, destination_id in edges_of_way[restriction.to_way_id]
            if origin_id == turn_node_ids[-1]
            and destination_id not in turn_node_ids[-2:-1]
        ]
        if len(before_node_ids) != 1 or len(after_node_ids) != 1:
            continue
        # 4. The forbidden turn, or one for each other edge of the last turn node
        first_node_ids = before_node_ids + turn_node_ids
        if not restriction.is_only:
            forbidden_turns.append(first_node_ids + after_node_ids)
            continue
        last = turn_node_ids[-1]
        forbidden_turns.extend(
            first_node_ids + [destination_id]
            for destination_id in edge_destination_node_ids[
                node_first_edge_ids[last] : node_first_edge_ids[last + 1]
            ]
            if destination_id != after_node_ids[0]
        )
    return forbidden_turns


def _follow_via_ways(from_edges, edges_of_via_ways):
    """Return the turn nodes of a restriction with `via` ways, or None when the ways
    do not follow each other in one way only.

    `from_edges` are the edges of the `from` way, and `edges_of_via_ways` are the
    edges of each `via` way, in the order of travel. An edge is
    `(origin id, destination id)`.
    """
    # The node where the `from` way meets the first `via` way
    meeting_node_ids = {destination_id for _, destination_id in from_edges} & {
        origin_id for origin_id, _ in edges_of_via_ways[0]
    }
    if len(meeting_node_ids) != 1:
        return None
    turn_node_ids = [meeting_node_ids.pop()]
    for via_edges in edges_of_via_ways:
        # Follow the way from the last turn node to its other end, edge after
        # edge, without turning back
        previous_id = None
        while True:
            next_ids = [
                destination_id
                for origin_id, destination_id in via_edges
                if origin_id == turn_node_ids[-1]
                and destination_id != previous_id
            ]
            if len(next_ids) != 1 or next_ids[0] in turn_node_ids:
                break
            previous_id = turn_node_ids[-1]
            turn_node_ids.append(next_ids[0])
        if previous_id is None:  # the way does not leave the last turn node
            return None
    return turn_node_ids
