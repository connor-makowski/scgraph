"""Decide which ways of an OpenStreetMap file a traveler may use, and in which
directions, for `GeoGraph.load_from_osm`.

WHAT IT ANSWERS

A **traveler** is `car`, `truck`, `bike` or `walker`. A way of OpenStreetMap is
a line of a road or of a path, with tags. The class of a way is its `highway`
value, or its `route` value for a ferry. `scgraph.helpers.osm` keeps the ways of
some classes, and asks this module three questions about each of them:

- `is_closed_to`: may the traveler use the way?
- `get_way_direction`: in which directions may the traveler follow the way?
- `get_turn_restriction_kind`: which turn restriction of a relation holds for
  the traveler?

THE ACCESS KEYS

An **access key** is a tag key that says who may use a way. `ACCESS_KEYS` gives
the access keys of each traveler, from the most exact to the most general:

| Traveler | Access keys |
|---|---|
| `car` | `motorcar`, `motor_vehicle`, `vehicle`, `access` |
| `truck` | `hgv`, `motor_vehicle`, `vehicle`, `access` |
| `bike` | `bicycle`, `vehicle`, `access` |
| `walker` | `foot`, `access` |

RULE 1: A CLOSED WAY

The first access key that the way has decides. The way is closed when the value
is one of `CLOSING_VALUES`, such as `no` or `private`. Another value keeps the
way open, such as `destination` or `delivery`. A trip may start or end on such a
way, and the load does not know the trip.

When the way has none of the access keys, it is open, unless its class is in
`CLASSES_CLOSED_WITHOUT_A_TAG`. For example, a footway is closed to a bike
without a tag. A footway with `bicycle=yes` is open to a bike.

Examples:

- `highway=residential, access=private, foot=yes` is closed to a car. It is open
  to a walker, because `foot` comes before `access`.
- `highway=primary, bicycle=no` is closed to a bike.
- `highway=primary, hgv=no` is closed to a truck and open to a car.
- `highway=secondary, hgv=destination` is open to a truck.

RULE 2: THE DIRECTIONS

A car and a truck follow the tag `oneway`. A motorway and a roundabout are one
way without this tag. A bike follows the same rule, except on a way with
`oneway:bicycle=no`, or with a `cycleway` value that starts with `opposite`. A
bike follows these ways in both directions. A walker follows every way in both
directions.

Examples: a street with `oneway=yes` is one way for a car and for a bike, and
two-way for a walker. A street with `oneway=yes, oneway:bicycle=no` is two-way
for a bike.

RULE 3: THE LIMITS OF A VEHICLE

A load may give the height of the vehicle in meters, and its weight in tonnes.
They hold for a car and a truck. A way is closed when a tag of `HEIGHT_KEYS`
holds a lower height, or a tag of `WEIGHT_KEYS` a lower weight. A value is read
in these forms:

| Value | Unit | Example |
|---|---|---|
| A number, or a number and `m` | meters | `3.8`, `3.8 m` |
| Feet and inches | 0.3048 m each foot, 0.0254 m each inch | `13'9"` is 4.19 m |
| A number, or a number and `t` | tonnes | `7.5`, `7.5 t` |
| A number and `st` | short tons, 0.90718474 t each | `2.5 st` is 2.27 t |
| A number and `lbs` | pounds, 0.00045359237 t each | `5000 lbs` is 2.27 t |

Another value, such as `default` or `none`, gives no limit. Example:
`maxheight=13'9"` closes the way to a vehicle 4.2 m high, and keeps it open to a
vehicle 4 m high.

RULE 4: THE TURN RESTRICTIONS

A turn restriction is a relation of the file (docstring of
`scgraph.helpers.osm`). Its kind is the value of its tag `restriction:<key>`,
for the first key of `TURN_RESTRICTION_KEYS` that the relation has, and else of
its tag `restriction`. A relation does not hold for the traveler when its tag
`except` names one of these keys. A walker follows no turn restriction.

Examples: for a truck, `restriction:hgv=no_left_turn` forbids the left turn. For
a bike, a relation with `except=bicycle` forbids nothing.
"""

import re
import warnings
from numbers import Real
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only: osmium stays optional at run time
    import osmium

# The access keys of each traveler, from the most exact to the most general
ACCESS_KEYS = {
    "car": ("motorcar", "motor_vehicle", "vehicle", "access"),
    "truck": ("hgv", "motor_vehicle", "vehicle", "access"),
    "bike": ("bicycle", "vehicle", "access"),
    "walker": ("foot", "access"),
}
TRAVELERS = tuple(ACCESS_KEYS)
# The values of an access key that close a way
CLOSING_VALUES = frozenset(
    ("no", "private", "agricultural", "forestry", "military", "use_sidepath")
)
# The classes closed to a traveler when the way has none of its access keys
CLASSES_CLOSED_WITHOUT_A_TAG = {
    "car": frozenset(("cycleway", "footway", "pedestrian", "path", "steps")),
    "truck": frozenset(("cycleway", "footway", "pedestrian", "path", "steps")),
    "bike": frozenset(
        (
            "motorway",
            "motorway_link",
            "footway",
            "pedestrian",
            "steps",
            "shuttle_train",
        )
    ),
    "walker": frozenset(
        ("motorway", "motorway_link", "cycleway", "shuttle_train")
    ),
}
# The tag keys of the limits of each traveler. A bike and a walker have none.
HEIGHT_KEYS = {"car": ("maxheight",), "truck": ("maxheight",)}
_WEIGHT_KEYS_OF_A_CAR = ("maxweight", "maxweightrating")
WEIGHT_KEYS = {
    "car": _WEIGHT_KEYS_OF_A_CAR,
    "truck": _WEIGHT_KEYS_OF_A_CAR + ("maxweight:hgv", "maxweightrating:hgv"),
}
# The keys that name the traveler in a turn restriction: its access keys without
# `access`, which names no vehicle. A walker follows no turn restriction.
TURN_RESTRICTION_KEYS = {
    "car": ACCESS_KEYS["car"][:-1],
    "truck": ACCESS_KEYS["truck"][:-1],
    "bike": ACCESS_KEYS["bike"][:-1],
    "walker": (),
}

_ONE_WAY = {"yes": 1, "true": 1, "1": 1, "-1": -1, "reverse": -1}
_NUMBER_AND_UNIT = re.compile(r"(\d+(?:\.\d+)?) ?([a-z]*)")
_FEET_AND_INCHES = re.compile(r"(\d+)'(?:(\d+(?:\.\d+)?)\")?")
_METERS_IN_UNIT = {"": 1, "m": 1}
_TONNES_IN_UNIT = {"": 1, "t": 1, "st": 0.90718474, "lbs": 0.00045359237}


def resolve_vehicle_limits(
    traveler: str,
    vehicle_height_meters: float | None,
    vehicle_weight_tonnes: float | None,
) -> tuple[float | None, float | None]:
    """Return the height and the weight of the vehicle that hold for the
    traveler.

    A bike and a walker read no limit. The function warns when a limit is given
    for them, and returns None in its place.

    Args:
        traveler: One of `TRAVELERS`.
        vehicle_height_meters: The height of the vehicle, in meters, or None.
        vehicle_weight_tonnes: The weight of the vehicle, in tonnes, or None.

    Returns:
        The height and the weight as floats, or None for a limit that does not
        hold.

    Raises:
        ValueError: The traveler is not one of `TRAVELERS`, or a limit is not a
            number above 0.
    """
    if traveler not in ACCESS_KEYS:
        raise ValueError(
            f"traveler is one of {', '.join(TRAVELERS)}: got {traveler!r}"
        )
    limits = {
        "vehicle_height_meters": vehicle_height_meters,
        "vehicle_weight_tonnes": vehicle_weight_tonnes,
    }
    for name, value in limits.items():
        is_number = isinstance(value, Real) and not isinstance(value, bool)
        if value is not None and not (is_number and value > 0):
            raise ValueError(f"{name} is a number above 0: got {value!r}")
    if traveler not in HEIGHT_KEYS:
        if (
            vehicle_height_meters is not None
            or vehicle_weight_tonnes is not None
        ):
            warnings.warn(
                "vehicle_height_meters and vehicle_weight_tonnes have no "
                f"effect for a {traveler}: the load reads no limit for a "
                f"{traveler}",
                stacklevel=3,
            )
        return None, None
    return tuple(
        None if value is None else float(value) for value in limits.values()
    )


def is_closed_to(
    tags: "osmium.osm.TagList",
    class_name: str,
    traveler: str,
    vehicle_height_meters: float | None = None,
    vehicle_weight_tonnes: float | None = None,
) -> bool:
    """Return True when the way is closed to the traveler, by rules 1 and 3 of
    the module docstring.

    Args:
        tags: The tags of the way.
        class_name: The class of the way: its `highway` value, or its `route`
            value for a ferry.
        traveler: One of `TRAVELERS`.
        vehicle_height_meters: The height of the vehicle, in meters, or None to
            read no height limit.
        vehicle_weight_tonnes: The weight of the vehicle, in tonnes, or None to
            read no weight limit.
    """
    access = next(
        (tags[key] for key in ACCESS_KEYS[traveler] if key in tags), None
    )
    if access is None:
        if class_name in CLASSES_CLOSED_WITHOUT_A_TAG[traveler]:
            return True
    elif access in CLOSING_VALUES:
        return True
    return _is_below_the_vehicle(
        tags, HEIGHT_KEYS.get(traveler, ()), _read_meters, vehicle_height_meters
    ) or _is_below_the_vehicle(
        tags, WEIGHT_KEYS.get(traveler, ()), _read_tonnes, vehicle_weight_tonnes
    )


def get_way_direction(tags: "osmium.osm.TagList", traveler: str = "car") -> int:
    """Return the direction of a way for the traveler, by rule 2 of the module
    docstring.

    - 1 (one way, in the order of its nodes) for `oneway=yes`, `true` or `1`,
      and for a motorway or a roundabout without a `oneway` tag;
    - -1 (one way, against that order) for `oneway=-1` or `reverse`;
    - 0 (both ways) otherwise, for every way of a walker, and for a way of a
      bike with `oneway:bicycle=no` or a `cycleway` value that starts with
      `opposite`.
    """
    if traveler == "walker":
        return 0
    if traveler == "bike" and (
        tags.get("oneway:bicycle") == "no"
        or tags.get("cycleway", "").startswith("opposite")
    ):
        return 0
    if tags.get("oneway") in _ONE_WAY:
        return _ONE_WAY[tags["oneway"]]
    # One way without a tag in OSM: motorways and roundabouts
    if tags.get("oneway") is None and (
        tags.get("highway") == "motorway"
        or tags.get("junction") in ("roundabout", "circular")
    ):
        return 1
    return 0


def get_turn_restriction_kind(
    tags: "osmium.osm.TagList", traveler: str
) -> str | None:
    """Return the kind of a turn restriction for the traveler, such as
    `no_left_turn`, by rule 4 of the module docstring. Return None when the
    relation does not hold for the traveler.

    Example: for a bike, `restriction=no_left_turn, except=bicycle` gives None.
    """
    keys = TURN_RESTRICTION_KEYS[traveler]
    # Mappers write `psv;motorcar` and `psv; motorcar`
    excepted = {key.strip() for key in tags.get("except", "").split(";")}
    if not keys or excepted.intersection(keys):
        return None
    for key in keys:
        if tags.get(f"restriction:{key}") is not None:
            return tags.get(f"restriction:{key}")
    return tags.get("restriction")


def _is_below_the_vehicle(tags, keys, read_value, vehicle_value):
    """Return True when one of the tag keys holds a value below the value of the
    vehicle."""
    if vehicle_value is None:
        return False
    way_values = (read_value(tags.get(key)) for key in keys)
    return any(
        way_value is not None and way_value < vehicle_value
        for way_value in way_values
    )


def _read_number(value, factor_of_unit):
    """Return the number of a value such as `7.5 t`, times the factor of its
    unit. Return None for a value without a number or with another unit."""
    match = _NUMBER_AND_UNIT.fullmatch(value or "")
    if match is None or match[2] not in factor_of_unit:
        return None
    return float(match[1]) * factor_of_unit[match[2]]


def _read_meters(value):
    """Return a height in meters, or None (rule 3 of the module docstring)."""
    feet_and_inches = _FEET_AND_INCHES.fullmatch(value or "")
    if feet_and_inches:
        inches = float(feet_and_inches[2] or 0)
        return int(feet_and_inches[1]) * 0.3048 + inches * 0.0254
    return _read_number(value, _METERS_IN_UNIT)


def _read_tonnes(value):
    """Return a weight in tonnes, or None (rule 3 of the module docstring)."""
    return _read_number(value, _TONNES_IN_UNIT)
