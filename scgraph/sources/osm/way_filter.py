"""The way filter: which ways of an OpenStreetMap file a read keeps, and in which
directions.

A **way filter** is a function that takes the tags of a way. It returns the
direction of the way and its class, or None to leave the way out. The direction is
1 (one way, in the order of its nodes), -1 (one way, against that order) or 0 (both
ways). `scgraph.sources.osm.reader.build_way_pieces` takes the way filters of a read.

`build_way_filter` builds the way filters of `GeoGraph.load_from_osm` and of the
OpenStreetMap pipelines, from two things:

- the names of the classes that the network may hold (`scgraph.sources.osm.classes`);
- a travel profile, which says which of these ways are open, and in which
  directions (`scgraph.sources.osm.travel_profiles`).

A way is kept when its class is one of the names, and the travel profile may take
it. Example: with `["primary", "cycleway"]` and the profile `car`, a primary road
is kept, and a cycleway is kept only where an access tag such as `motorcar=yes`
opens it.

A railway line takes its class from `select_rail_with_class`. A travel profile has
no effect on railway lines.
"""

import difflib
import warnings
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.network_model.edge_classes import CLASS_TABLE
from scgraph.sources.osm.classes import FERRIES, HIGHWAY_VALUES, ROADS_AND_PATHS
from scgraph.sources.osm.travel_profiles import get_way_direction, is_closed_to

if TYPE_CHECKING:  # annotations only: osmium stays optional at run time
    import osmium


def resolve_classes(classes: Iterable[str] | None) -> tuple[list[str], str]:
    """Return the names of the classes of the ways to keep, and their edge mode.

    `classes` is the argument of `GeoGraph.load_from_osm`. The names come back
    sorted, each one once. So two calls that name the same classes, in any order,
    keep the same ways with the same class ids.

    Example: `["trunk", "motorway", "trunk"]` gives `(["motorway", "trunk"], "road")`,
    and `["rail_main"]` gives `(["rail_main"], "rail")`.

    Args:
        classes: A list of names, or None for `ROADS_AND_PATHS` and `FERRIES`. A
            name is a class of `CLASS_TABLE` or a value of `HIGHWAY_VALUES`.

    Returns:
        The sorted names, and their edge mode: `rail` for railway lines, and `road`
        for roads and ferries.

    Raises:
        TypeError: `classes` is a string: a list of names is expected.
        ValueError: No name is given, or a name is not a class. The names have more
            than one edge mode, or the edge mode of the sea lanes or of the flights.
            Every name is a class of ferries: a ferry joins two road nodes, so a read
            of ferries alone keeps no way.
    """
    check_is_not_string(classes, "classes")
    class_names = sorted(
        set(ROADS_AND_PATHS + FERRIES if classes is None else classes)
    )
    if not class_names:
        raise ValueError(
            "classes is empty: name one class at least, or give no classes to "
            "read ROADS_AND_PATHS and FERRIES"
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
            "`scgraph.sources.osm.HIGHWAY_VALUES` holds these values. Give a "
            "`way_filter_fn` to keep the ways of another value"
        )
    edge_modes = {row["edge_mode"] for row in build_class_table(class_names)}
    if len(edge_modes) > 1 or not edge_modes <= {"road", "rail"}:
        raise ValueError(
            f"The classes {class_names} have the edge modes {sorted(edge_modes)}. "
            "One read keeps roads and ferries, or railway lines: "
            "build_geograph('osm_region_multimodal', regions=[...]) builds a network "
            "with every edge mode"
        )
    if set(class_names) <= set(FERRIES):
        raise ValueError(
            f"The classes {class_names} are ferries. A ferry joins two "
            "road nodes: name the classes of the roads with them"
        )
    return class_names, edge_modes.pop()


def build_class_table(class_names: Iterable[str]) -> list[dict]:
    """Return the class table of a read: one row `{"name", "edge_mode"}` for each
    name, in the order of the names.

    A class of `CLASS_TABLE` has the edge mode of its row there: a ferry has `road`
    and a railway line `rail`. Another `highway` value of `HIGHWAY_VALUES` has
    `road`. Any other name, such as the `"river"` of a `way_filter_fn`, has None.

    Example: `["residential", "rail_main", "river"]` gives the edge modes `road`,
    `rail` and None.
    """
    edge_mode_of_class = {row["name"]: row["edge_mode"] for row in CLASS_TABLE}
    return [
        {
            "name": name,
            "edge_mode": edge_mode_of_class.get(
                name, "road" if name in HIGHWAY_VALUES else None
            ),
        }
        for name in class_names
    ]


def warn_of_closed_classes(
    class_names: Iterable[str], travel_profile: dict
) -> None:
    """Warn when every class of road that a caller names is closed by default to
    the travel profile.

    The read then keeps only the ways that an access tag opens, so the network
    holds few ways or none. The classes of ferries do not count.

    Example: `CYCLEWAYS` with the profile `car` warns of `cycleway`.
    `LOCAL_STREETS + CYCLEWAYS` with the profile `car` does not warn.

    Args:
        class_names: The names of the classes that the caller gave.
        travel_profile: A row, as `read_travel_profile` returns it.
    """
    road_class_names = set(class_names) - set(FERRIES)
    if road_class_names <= set(travel_profile["classes_closed_by_default"]):
        warnings.warn(
            f"The classes {sorted(road_class_names)} are closed by default to "
            f"the travel profile '{travel_profile['name']}': the read keeps their "
            "ways only where an access tag opens them. Choose the travel profile "
            "of these classes with the argument travel_profile",
            stacklevel=3,
        )


def build_way_filter(
    classes: Iterable[str] | None, travel_profile: dict
) -> tuple[Callable, Callable | None, tuple[str, ...]]:
    """Return the way filters and the tag keys that keep the ways of some classes
    that are open to a travel profile.

    Example: with `["motorway", "residential"]` and the profile `car`, the first
    function returns `(1, "motorway")` for a motorway, `(0, "residential")` for a
    two-way residential street and None for a primary road. The second value is
    None, and the tag keys are `("highway",)`. With `"ferry"` among the names, the
    second function returns `(0, "ferry")` for a ferry, and the tag keys are
    `("highway", "route")`.

    Args:
        classes: The names of the classes to keep, as `resolve_classes` takes them.
        travel_profile: A row, as `read_travel_profile` returns it.

    Returns:
        The way filter of the ways, the way filter of the ferries, and the tag keys
        of the ways that reach them. The way filter of the ferries is None when no
        name is a class of ferries. `build_way_pieces` takes the three.

    Raises:
        TypeError, ValueError: `resolve_classes` refuses `classes`.
    """
    class_names, edge_mode = resolve_classes(classes)
    class_names = frozenset(class_names)

    if edge_mode == "rail":

        def select_named_railway_lines(tags):
            selected = select_rail_with_class(tags)
            if selected is None or selected[1] not in class_names:
                return None
            return selected

        return select_named_railway_lines, None, ("railway",)

    # Each function tests the class first: a way of another class costs one lookup.
    def select_roads(tags):
        highway = tags.get("highway")
        if highway not in class_names or is_closed_to(
            tags, highway, travel_profile
        ):
            return None
        return get_way_direction(tags, travel_profile), highway

    def select_ferries(tags):
        route = tags.get("route")
        if route not in class_names or is_closed_to(
            tags, route, travel_profile
        ):
            return None
        return 0, route

    if class_names.isdisjoint(FERRIES):
        return select_roads, None, ("highway",)
    return select_roads, select_ferries, ("highway", "route")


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
