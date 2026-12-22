"""The way filter: which ways of an OpenStreetMap file a read keeps, and in which
directions.

A **way filter** is a function that takes the tags of a way. It returns the
direction of the way and its class, or None to leave the way out. The direction is
1 (one way, in the order of its nodes), -1 (one way, against that order) or 0 (both
ways). `scgraph.sources.osm.reader.build_way_pieces` takes the way filters of a read.

`build_way_filter` builds the way filters of `GeoGraph.load_from_osm` and of the
OpenStreetMap pipelines, from two things:

- the names of the classes that the network may hold (`scgraph.sources.osm.classes`);
- the travel profile table, which says which of these ways are open to each
  travel profile, and in which directions (`scgraph.sources.osm.travel_profiles`).

A way is kept when its class is one of the names, and one travel profile may take
it. Example: with `["primary", "cycleway"]` and the profile `car`, a primary road
is kept, and a cycleway is kept only where an access tag such as `motorcar=yes`
opens it.

These way filters return a `WaySelection`: the direction, the class, and the access
of the way in each direction, as a pair `(forward, backward)`. Bit i of an access is set when the travel profile of row i
may take the way in this direction (`scgraph.network_model.travel_profile_access`).
Example: with the rows car and foot, a street with `oneway=yes` gives
`WaySelection(0, "residential", (0b11, 0b10))`: car and foot go forward, and foot only goes
backward. A way that is reversible or closed for one travel profile loses the bits
of this profile only.

A railway line takes its class from `select_rail_with_class`. A travel profile has
no effect on railway lines.
"""

import difflib
import warnings
from collections.abc import Callable, Iterable, Sequence
from typing import TYPE_CHECKING, NamedTuple

from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.network_model.edge_classes import (
    CLASS_TABLE,
    HIGHWAY_VALUES,
    build_class_table,
)
from scgraph.sources.osm.classes import (
    ALL_ROADS,
    BIKE_AND_FOOT_WAYS,
    FERRIES,
)
from scgraph.sources.osm.travel_profiles import (
    SIDE_PATH_CLASSES,
    get_way_direction,
    is_closed_to,
)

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
        classes: A list of names, or None for `ALL_ROADS`, `BIKE_AND_FOOT_WAYS`
            and `FERRIES`. A name is a class of `CLASS_TABLE` or a value of
            `HIGHWAY_VALUES`.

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
        set(
            ALL_ROADS + BIKE_AND_FOOT_WAYS + FERRIES
            if classes is None
            else classes
        )
    )
    if not class_names:
        raise ValueError(
            "classes is empty: name one class at least, or give no classes to "
            "read ALL_ROADS, BIKE_AND_FOOT_WAYS and FERRIES"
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
            "and not a `highway` value of a road or of a path in OpenStreetMap. "
            "Give a `way_filter_fn` to keep the ways of another value"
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


class WaySelection(NamedTuple):
    """What a select function gives for one way that it keeps.

    A way filter of the caller gives the direction alone, or the direction and the
    class. `scgraph.sources.osm.reader` turns it into a `WaySelection`. Only the
    way filters of `build_way_filter` give an access.
    """

    # 1 for one way in the order of the nodes, -1 against it, 0 for both ways
    direction: int
    class_name: str | None = None
    # The access of the way forward, then backward, or None for a way without access
    travel_profile_access: tuple[int, int] | None = None


def warn_of_closed_classes(
    class_names: Iterable[str], travel_profile_table: Sequence[dict]
) -> None:
    """Warn when every class of road that a caller names is closed by default to
    every travel profile of a read.

    The read then keeps only the ways that an access tag opens, so the network
    holds few ways or none. The classes of ferries do not count.

    Example: `BIKE_AND_FOOT_WAYS` with the profile `car` warns of those
    classes. `ALL_ROADS + BIKE_AND_FOOT_WAYS` with the profile `car` does not
    warn, nor `BIKE_AND_FOOT_WAYS` with the profiles `car` and `bike`.

    Args:
        class_names: The names of the classes that the caller gave.
        travel_profile_table: The rows of the travel profiles, as
            `read_travel_profile_table` returns them.
    """
    road_class_names = set(class_names) - set(FERRIES)
    if all(
        road_class_names <= set(row["classes_closed_by_default"])
        for row in travel_profile_table
    ):
        names = [row["name"] for row in travel_profile_table]
        warnings.warn(
            f"The classes {sorted(road_class_names)} are closed by default to "
            f"the travel profiles {names}: the read keeps their ways only where "
            "an access tag opens them. Choose the travel profile of these "
            "classes with the argument travel_profiles",
            stacklevel=4,
        )


def build_way_filter(
    class_names: Iterable[str], travel_profile_table: Sequence[dict]
) -> tuple[Callable, Callable | None, tuple[str, ...]]:
    """Return the way filters and the tag keys that keep the ways of some classes
    that are open to a travel profile of a table.

    Example: with `["motorway", "residential"]` and the table of `car` alone, the
    first function returns `WaySelection(1, "motorway", (1, 0))` for a motorway,
    `WaySelection(0, "residential", (1, 1))` for a two-way residential street and None for a
    primary road. The second value is None, and the tag keys are `("highway",)`.
    With `"ferry"` among the names, the second function returns
    `WaySelection(0, "ferry", (1, 1))` for a ferry, and the tag keys are `("highway", "route")`.

    Args:
        class_names: The names of the classes to keep, as `resolve_classes`
            returns them.
        travel_profile_table: The rows of the travel profiles, as
            `read_travel_profile_table` returns them. The way filters of railway
            lines do not read them.

    Returns:
        The way filter of the ways, the way filter of the ferries, and the tag keys
        of the ways that reach them. The way filter of the ferries is None when no
        name is a class of ferries. `build_way_pieces` takes the three.
    """
    class_names = frozenset(class_names)

    if {row["edge_mode"] for row in build_class_table(class_names)} == {"rail"}:

        def select_named_railway_lines(tags):
            selected = select_rail_with_class(tags)
            if selected is None or selected[1] not in class_names:
                return None
            return selected

        return select_named_railway_lines, None, ("railway",)

    # Each function tests the class first: a way of another class costs one lookup.
    def select_roads(tags):
        highway = tags.get("highway")
        if highway not in class_names:
            return None
        return select_open_way(tags, highway, get_way_direction)

    def select_ferries(tags):
        route = tags.get("route")
        if route not in class_names:
            return None
        # A ferry goes both ways for every travel profile
        return select_open_way(tags, route, lambda tags, travel_profile: 0)

    def select_open_way(tags, class_name, get_direction):
        forward = backward = 0
        for travel_profile_id, travel_profile in enumerate(
            travel_profile_table
        ):
            if is_closed_to(
                tags,
                class_name,
                travel_profile,
                keeps_side_paths=SIDE_PATH_CLASSES <= class_names,
            ):
                continue
            direction = get_direction(tags, travel_profile)
            if direction is not None:
                forward |= (direction >= 0) << travel_profile_id
                backward |= (direction <= 0) << travel_profile_id
        if not forward | backward:
            return None
        direction = 0 if forward and backward else 1 if forward else -1
        return WaySelection(direction, class_name, (forward, backward))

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

    `utils/draft_network_release.py` gives these tags in the notes of a network
    release: change them there too.
    """
    direction = select_rail(tags)
    if direction is None:
        return None
    if tags.get("highspeed") == "yes":
        return direction, "rail_highspeed"
    usage = {"main": "rail_main", "branch": "rail_branch"}
    return direction, usage.get(tags.get("usage"), "rail_other")
