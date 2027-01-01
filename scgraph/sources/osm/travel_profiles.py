"""The travel profiles of a read of OpenStreetMap: which ways one kind of traffic
may use, in which directions, and which turn restrictions it follows.

WHAT IT ANSWERS

A **travel profile** is the rules of one kind of traffic on the roads. A profile
sets no speed: a metric does. `TRAVEL_PROFILE_TABLE` has one row for each profile:
`car`, `truck`, `bike` and `foot`, the profile of a person on foot. A row is a dict
that starts with `name`. The code reads the fields of a row, and never tests the
name of a profile.

A way of OpenStreetMap is a line of a road or of a path, with tags. A tag is a pair of
a key and a value. The class of a way is its `highway` value, or its `route` value for
a ferry.
`scgraph.sources.osm.way_filter` keeps the ways of some classes, and calls three
functions of this module:

- `is_closed_to` says whether a way is closed to a profile (rules 1 and 3).
- `get_way_direction` gives the directions of a way for a profile (rule 2).
- `get_turn_restriction_kind` says what a relation forbids to a profile (rule 4).

`read_travel_profile_table` gives the rows of the profiles of a read. The rules of
the caller replace some fields of these rows. One read keeps the ways of several
profiles: a way is kept when one profile may take it.

THE FIELDS OF A ROW

| Field | What it holds |
|---|---|
| `name` | The name of the profile |
| `access_tag_keys` | The keys of the access tags of the profile, from the most specific to the most general. An access tag says who may use a way |
| `classes_closed_by_default` | The classes that the profile may not take, unless an access tag more specific than `vehicle` and `access` opens the way. OpenStreetMap calls them default access restrictions |
| `follows_one_way` | Whether the profile follows the tag `oneway` |
| `follows_turn_restrictions` | Whether the profile follows the tag `restriction` of a turn restriction |
| `limit_tag_keys` | For each name of `vehicle`, the keys of the tags that give the limit of a way for it, such as `maxheight` for `height_in_meters` |
| `vehicle` | The values of the vehicle, by the names of `limit_tag_keys`. An empty dict applies no limit |

The four profiles have these access tag keys:

| Profile | Access tag keys |
|---|---|
| `car` | `motorcar`, `motor_vehicle`, `vehicle`, `access` |
| `truck` | `hgv`, `motor_vehicle`, `vehicle`, `access` |
| `bike` | `bicycle`, `vehicle`, `access` |
| `foot` | `foot`, `access` |

A car, a truck and a bike follow the tags `oneway` and `restriction`. A person on
foot follows neither, because OpenStreetMap applies them to vehicles only.

RULE 1: A CLOSED WAY

The first access tag key that the way has decides. These values close the way:
`no`, `private`, `agricultural`, `forestry`, `military` and `use_sidepath`
(`CLOSING_VALUES`). A value with several parts, such as `agricultural;forestry`,
closes the way when each part does. Any other value keeps the way open: `yes`,
`designated`, `destination`, `delivery`, `customers`. A trip may start or end on
a way for local traffic, and the read cannot tell such a trip from another.

The value `use_sidepath` says that a path runs beside the road, and that a bike or a
person on foot must take it. Mappers give this side path the class `cycleway`, `path`
or `footway`. So the value closes the road only when the read keeps these three
classes. Without one of them, the network may not hold the side path. The road then
stands for its side path and stays open, also when its class is closed by default,
such as a trunk road for a bike.

A way of a class in `classes_closed_by_default` is closed, unless an access tag
key more specific than `vehicle` and `access` opens it. The general keys `vehicle`
and `access` (`GENERAL_ACCESS_TAG_KEYS`) do not open such a way. This is the rule of
OSRM, an open-source routing engine. A car and a truck may not use a cycleway,
footway, pedestrian street, path or steps. A bike and a person on foot may not use
a motorway, a trunk road or a shuttle train. A bike may not use a footway, pedestrian
street or steps. A person on foot may not use a cycleway.

Examples:

- `highway=residential, access=private, foot=yes` is closed to a car. It is open
  to a person on foot, because `foot` comes before `access`.
- `highway=primary, bicycle=no` is closed to a bike.
- `highway=primary, bicycle=use_sidepath` is closed to a bike in a read of
  `ALL_ROADS + BIKE_AND_FOOT_WAYS`, which holds the three classes of a side
  path. It is open to a bike in a read of `MAIN_ROADS`, or of
  `[*ALL_ROADS, "cycleway"]`.
- `highway=primary, hgv=no` is closed to a truck and open to a car.
- `highway=footway, bicycle=yes` is open to a bike.
- `highway=trunk, bicycle=yes` is open to a bike.
- `highway=footway, access=yes` is closed to a car and open to a person on foot.
- `highway=footway, motorcar=yes` is open to a car.

RULE 2: THE DIRECTIONS

The read takes the first of these steps that gives an answer:

1. A tag `oneway:<key>`, where `<key>` is one of the `access_tag_keys` of the
   profile, decides the direction, also for a profile without `follows_one_way`.
   `yes`, `true` and `1` make the way one way, in the order of the nodes of the
   way. `-1` and `reverse` make it one way, against that order. `no` makes it a
   way for both directions. The first key that the way has with one of these
   values decides.
2. A profile with the key `bicycle` goes both ways on a way whose `cycleway` value
   starts with `opposite`. This value is deprecated, and older data holds it.
3. A profile without `follows_one_way` goes both ways.
4. The tag `oneway` gives the direction, with the values of step 1. A motorway and
   a roundabout are one way without this tag. A way with the value `reversible`
   changes its direction with the time of day, such as into the city in the morning
   and out of it in the evening. A route of scgraph has no time of day, so the read
   leaves this way out of the network, as OSRM does.
5. The way goes both ways. This is also the rule for `oneway=alternating`: a road with
   one lane for the two directions, such as a narrow bridge with traffic lights. The
   cars of each direction pass in turn, so a trip can always pass after a wait.
   scgraph does not count this wait.

Examples: a street with `oneway=yes` is one way for a car and for a bike, and
two-way for a person on foot. A street with `oneway=yes, oneway:bicycle=no` is
two-way for a bike. A footway with `oneway:foot=yes` is one way for a person on
foot.

RULE 3: THE LIMITS OF A VEHICLE

The field `vehicle` gives the values of the vehicle. A way is closed when one of the
tags of `limit_tag_keys` gives a limit below the value of the vehicle. A way whose
limit equals the value of the vehicle stays open. A profile applies a limit tag only
when its row lists the key of this tag in `limit_tag_keys`. A car reads `maxheight`, `maxweight` and `maxweightrating`. A truck also
reads `maxwidth`, `maxlength`, `maxaxleload`, `maxweight:hgv` and
`maxweightrating:hgv`. A bike and a person on foot read no limit.

| Value of the vehicle | Tag value | Unit | Example |
|---|---|---|---|
| `height_in_meters`, `width_in_meters`, `length_in_meters` | A number, or a number and `m` | meters | `3.8`, `3.8 m`, `3,8` |
| `height_in_meters`, `width_in_meters`, `length_in_meters` | Feet and inches | 0.3048 m per foot, 0.0254 m per inch | `13'9"` and `13' 9"` are 4.19 m |
| `weight_in_tonnes`, `axle_load_in_tonnes` | A number, or a number and `t` | tonnes | `7.5`, `7.5 t` |
| `weight_in_tonnes`, `axle_load_in_tonnes` | A number and `st` | short tons, 0.90718474 t each | `2.5 st` is 2.27 t |
| `weight_in_tonnes`, `axle_load_in_tonnes` | A number and `lbs` | pounds, 0.00045359237 t each | `5000 lbs` is 2.27 t |

A number may have a decimal comma: `3,8` is 3.8. A comma before groups of three digits
separates the thousands: `45,000 lbs` is 45000 pounds. Another value, such as `default`
or `none`, gives no limit. Example:
`maxheight=13'9"` closes the way to a vehicle 4.2 m high, and keeps it open to a
vehicle 4 m high.

RULE 4: THE TURN RESTRICTIONS

A turn restriction is a relation of OpenStreetMap: an object with tags that links the
ways that meet at a junction (docstring of `scgraph.sources.osm.reader`). Its **kind**
says what it forbids, such as `no_left_turn`. The read takes the first of these steps that gives an answer:

1. A relation whose tag `except` names a key of `access_tag_keys` does not apply
   to the profile.
2. The tag `restriction:<key>`, for the first key of `access_tag_keys` that the
   relation has, gives the kind. It applies only to a profile that has this key in
   `access_tag_keys`.
3. A profile with `follows_turn_restrictions` takes the kind of the tag
   `restriction`.

Examples: for a truck, `restriction:hgv=no_left_turn` forbids the left turn, and
a car ignores it. For a bike, a relation with `except=bicycle` forbids nothing. A
person on foot follows `restriction:foot=no_left_turn`, and ignores
`restriction=no_left_turn`.
"""

import difflib
import re
import warnings
from collections.abc import Callable, Sequence
from numbers import Real
from typing import TYPE_CHECKING

from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.network_model.travel_profile_access import (
    DEFAULT_TRAVEL_PROFILE,
)

if TYPE_CHECKING:  # annotations only: osmium stays optional at run time
    import osmium

# The values of an access tag that close a way
CLOSING_VALUES = frozenset(
    ("no", "private", "agricultural", "forestry", "military", "use_sidepath")
)
# The classes that a path beside a road can have
SIDE_PATH_CLASSES = frozenset(("cycleway", "path", "footway"))
# The access tag keys of every vehicle, or of every traffic. A value of these keys
# does not open a class that is closed by default to a profile.
GENERAL_ACCESS_TAG_KEYS = frozenset(("vehicle", "access"))
# The classes that no motor vehicle takes without an access tag
_CLASSES_CLOSED_TO_MOTOR_VEHICLES = (
    "cycleway",
    "footway",
    "pedestrian",
    "path",
    "steps",
)
# The motorways and the trunk roads, which no bike and no person on foot takes
# without an access tag. A shuttle train carries motor vehicles only.
_CLASSES_FOR_MOTOR_VEHICLES_ONLY = (
    "motorway",
    "motorway_link",
    "trunk",
    "trunk_link",
    "shuttle_train",
)
_WEIGHT_LIMIT_TAG_KEYS_OF_A_CAR = ("maxweight", "maxweightrating")

TRAVEL_PROFILE_TABLE = [
    {
        "name": "car",
        "access_tag_keys": ("motorcar", "motor_vehicle", "vehicle", "access"),
        "classes_closed_by_default": _CLASSES_CLOSED_TO_MOTOR_VEHICLES,
        "follows_one_way": True,
        "follows_turn_restrictions": True,
        "limit_tag_keys": {
            "height_in_meters": ("maxheight",),
            "weight_in_tonnes": _WEIGHT_LIMIT_TAG_KEYS_OF_A_CAR,
        },
        "vehicle": {},
    },
    {
        "name": "truck",
        "access_tag_keys": ("hgv", "motor_vehicle", "vehicle", "access"),
        "classes_closed_by_default": _CLASSES_CLOSED_TO_MOTOR_VEHICLES,
        "follows_one_way": True,
        "follows_turn_restrictions": True,
        "limit_tag_keys": {
            "height_in_meters": ("maxheight",),
            "width_in_meters": ("maxwidth",),
            "length_in_meters": ("maxlength",),
            "weight_in_tonnes": (
                *_WEIGHT_LIMIT_TAG_KEYS_OF_A_CAR,
                "maxweight:hgv",
                "maxweightrating:hgv",
            ),
            "axle_load_in_tonnes": ("maxaxleload",),
        },
        "vehicle": {},
    },
    {
        "name": "bike",
        "access_tag_keys": ("bicycle", "vehicle", "access"),
        "classes_closed_by_default": (
            *_CLASSES_FOR_MOTOR_VEHICLES_ONLY,
            "footway",
            "pedestrian",
            "steps",
        ),
        "follows_one_way": True,
        "follows_turn_restrictions": True,
        "limit_tag_keys": {},
        "vehicle": {},
    },
    {
        "name": "foot",
        "access_tag_keys": ("foot", "access"),
        "classes_closed_by_default": (
            *_CLASSES_FOR_MOTOR_VEHICLES_ONLY,
            "cycleway",
        ),
        "follows_one_way": False,
        "follows_turn_restrictions": False,
        "limit_tag_keys": {},
        "vehicle": {},
    },
]
# The travel profiles of a read that names none, in `load_from_osm` and in the
# pipeline `osm_extract_ways`
DEFAULT_TRAVEL_PROFILES = (DEFAULT_TRAVEL_PROFILE,)

_ONE_WAY = {"yes": 1, "true": 1, "1": 1, "-1": -1, "reverse": -1}
_NUMBER_AND_UNIT = re.compile(r"(\d+(?:,\d{3})*(?:[.,]\d+)?) ?([a-z]*)")
_FEET_AND_INCHES = re.compile(r"(\d+)' ?(?:(\d+(?:\.\d+)?)\")?")
# A number whose commas separate groups of three digits, such as `45,000`
_NUMBER_WITH_THOUSANDS = re.compile(r"\d{1,3}(?:,\d{3})+")
_METERS_IN_UNIT = {"": 1, "m": 1}
_TONNES_IN_UNIT = {"": 1, "t": 1, "st": 0.90718474, "lbs": 0.00045359237}


def read_travel_profile_table(
    travel_profiles: Sequence[str], travel_profile_rules: dict | None = None
) -> list[dict]:
    """Return the rows of some travel profiles, in the order of
    `TRAVEL_PROFILE_TABLE`. The rules of the caller replace some fields of these
    rows.

    Example: `read_travel_profile_table(["truck", "car"], {"truck": {"vehicle":
    {"height_in_meters": 4.2}}})` gives the row of `car`, then the row of `truck`
    with a vehicle 4.2 m high. The function warns when a value of `vehicle` has
    no key in `limit_tag_keys`, because a read then applies no limit for this
    value.

    Args:
        travel_profiles: The names of rows of `TRAVEL_PROFILE_TABLE`, each once.
        travel_profile_rules: For the name of a travel profile of
            `travel_profiles`, the fields that replace the fields of its row. None
            replaces no field. The function converts a list to a tuple, so the
            JSON form of a field works.

    Returns:
        New rows. Their lists of names are tuples.

    Raises:
        TypeError: `travel_profiles` is a string, or holds a value that is not a
            string. The rules are not a dict of dicts, or a field has another type
            than in `TRAVEL_PROFILE_TABLE`.
        ValueError: `travel_profiles` is empty or names a profile twice. A profile,
            a field or a value of a vehicle is unknown: the message gives the
            closest name. The rules name a profile that is not in
            `travel_profiles`. A value of `vehicle` is not above 0.
    """
    check_is_not_string(travel_profiles, "travel_profiles")
    travel_profiles = list(travel_profiles)
    rows = {row["name"]: row for row in TRAVEL_PROFILE_TABLE}
    for name in travel_profiles:
        if not isinstance(name, str):
            raise TypeError(f"travel_profiles must hold names, not {name!r}")
        _check_is_known(name, rows, "travel_profiles")
    if not travel_profiles or len(set(travel_profiles)) < len(travel_profiles):
        raise ValueError(
            "travel_profiles must name one travel profile or more, each once: "
            f"got {travel_profiles}"
        )
    if travel_profile_rules is None:
        travel_profile_rules = {}
    if not isinstance(travel_profile_rules, dict):
        raise TypeError(
            "travel_profile_rules must be a dict of rules by the name of a "
            f"travel profile, not {travel_profile_rules!r}"
        )
    for name in travel_profile_rules:
        _check_is_known(name, travel_profiles, "travel_profile_rules")
    return [
        _replace_fields(rows[name], travel_profile_rules.get(name, {}))
        for name in rows
        if name in travel_profiles
    ]


def _replace_fields(row: dict, new_fields: object) -> dict:
    """Return a row of `TRAVEL_PROFILE_TABLE` with `new_fields`, the rules of the
    caller for its travel profile, in place of its own fields, after checking them.
    """
    name = row["name"]
    if not isinstance(new_fields, dict):
        raise TypeError(
            f"travel_profile_rules[{name!r}] must be a dict of travel profile "
            f"fields, not {new_fields!r}"
        )
    for field in new_fields:
        _check_is_known(field, set(row) - {"name"}, "travel_profile_rules")
    row = {**row, **new_fields}
    for field in ("access_tag_keys", "classes_closed_by_default"):
        row[field] = _read_names(row[field], field)
    for field in ("follows_one_way", "follows_turn_restrictions"):
        if not isinstance(row[field], bool):
            raise TypeError(
                f"{field} must be True or False, not {row[field]!r}"
            )
    _check_names_of_vehicle_values(row["limit_tag_keys"], "limit_tag_keys")
    row["limit_tag_keys"] = {
        name: _read_names(tag_keys, f"limit_tag_keys[{name!r}]")
        for name, tag_keys in row["limit_tag_keys"].items()
    }
    _check_names_of_vehicle_values(row["vehicle"], "vehicle")
    row["vehicle"] = {
        name: _read_vehicle_value(name, value)
        for name, value in row["vehicle"].items()
    }
    names_without_tag_keys = sorted(
        name for name in row["vehicle"] if not row["limit_tag_keys"].get(name)
    )
    if names_without_tag_keys:
        warnings.warn(
            f"The travel profile '{name}' reads no limit tag for "
            f"{names_without_tag_keys}: these values of vehicle have no effect. "
            "Give their tag keys in limit_tag_keys",
            stacklevel=4,
        )
    return row


def is_closed_to(
    tags: "osmium.osm.TagList",
    class_name: str,
    travel_profile: dict,
    *,
    keeps_side_paths: bool,
) -> bool:
    """Return True when the way is closed to the travel profile, by rules 1 and 3
    of the module docstring.

    Args:
        tags: The tags of the way.
        class_name: The class of the way: its `highway` value, or its `route`
            value for a ferry.
        travel_profile: A row, as `read_travel_profile_table` returns it.
        keeps_side_paths: Whether the read keeps every class that the path beside a
            road can have (`SIDE_PATH_CLASSES`).
    """
    deciding_key = next(
        (key for key in travel_profile["access_tag_keys"] if key in tags), None
    )
    if deciding_key is not None:
        access = tags.get(deciding_key)
        # Mappers write `agricultural;forestry` for two kinds of traffic
        if all(
            part.strip() in CLOSING_VALUES
            and (keeps_side_paths or part.strip() != "use_sidepath")
            for part in access.split(";")
        ):
            return True
    if (
        deciding_key is None or deciding_key in GENERAL_ACCESS_TAG_KEYS
    ) and class_name in travel_profile["classes_closed_by_default"]:
        return True
    limit_tag_keys = travel_profile["limit_tag_keys"]
    return any(
        _has_limit_below(
            tags,
            limit_tag_keys.get(name, ()),
            _READ_TAG_VALUE_FOR[name],
            vehicle_value,
        )
        for name, vehicle_value in travel_profile["vehicle"].items()
    )


def get_way_direction(
    tags: "osmium.osm.TagList", travel_profile: dict
) -> int | None:
    """Return the direction of a way for the travel profile, by rule 2 of the
    module docstring: 1 (one way, in the order of its nodes), -1 (one way, against
    that order) or 0 (both ways). Return None to leave the way out.

    Args:
        tags: The tags of the way.
        travel_profile: A row, as `read_travel_profile_table` returns it.
    """
    access_tag_keys = travel_profile["access_tag_keys"]
    # 1. A tag `oneway:<key>`
    for key in access_tag_keys:
        oneway = tags.get(f"oneway:{key}")
        if oneway == "no":
            return 0
        if oneway in _ONE_WAY:
            return _ONE_WAY[oneway]
    # 2. The deprecated `cycleway=opposite`
    if "bicycle" in access_tag_keys and tags.get("cycleway", "").startswith(
        "opposite"
    ):
        return 0
    # 3. A profile that does not follow one-way streets
    if not travel_profile["follows_one_way"]:
        return 0
    # 4. The tag `oneway`, or a motorway or a roundabout without this tag
    oneway = tags.get("oneway")
    if oneway in _ONE_WAY:
        return _ONE_WAY[oneway]
    if oneway == "reversible":  # the direction changes with the time of day
        return None
    if oneway is None and (
        tags.get("highway") == "motorway"
        or tags.get("junction") in ("roundabout", "circular")
    ):
        return 1
    # 5. Both ways
    return 0


def get_turn_restriction_kind(
    tags: "osmium.osm.TagList", travel_profile: dict
) -> str | None:
    """Return the kind of a turn restriction for the travel profile, such as
    `no_left_turn`, by rule 4 of the module docstring. Return None when the
    relation does not hold for the profile.

    Example: for a bike, `restriction=no_left_turn, except=bicycle` gives None.

    Args:
        tags: The tags of the relation.
        travel_profile: A row, as `read_travel_profile_table` returns it.
    """
    access_tag_keys = travel_profile["access_tag_keys"]
    # 1. Mappers write `psv;motorcar` and `psv; motorcar`
    excepted = {key.strip() for key in tags.get("except", "").split(";")}
    if excepted.intersection(access_tag_keys):
        return None
    # 2. A tag for one kind of traffic
    for key in access_tag_keys:
        kind = tags.get(f"restriction:{key}")
        if kind is not None:
            return kind
    # 3. The tag for every vehicle
    if travel_profile["follows_turn_restrictions"]:
        return tags.get("restriction")
    return None


def _check_is_known(name: str, known_names: set | dict, argument: str) -> None:
    """Raise a ValueError, with the closest known name, when `name` is not one of
    `known_names`."""
    if name in known_names:
        return
    close_names = difflib.get_close_matches(str(name), list(known_names), n=1)
    raise ValueError(
        f"{argument} names {name!r}, which is not one of {sorted(known_names)}"
        + "".join(f" (did you mean '{close}'?)" for close in close_names)
    )


def _read_names(names: object, field: str) -> tuple[str, ...]:
    """Return a list or a tuple of strings as a tuple. Raise a TypeError for
    another value."""
    if not isinstance(names, list | tuple) or not all(
        isinstance(name, str) for name in names
    ):
        raise TypeError(
            f"{field} must be a list or a tuple of strings, not {names!r}"
        )
    return tuple(names)


def _check_names_of_vehicle_values(values: object, field: str) -> None:
    """Check that a field is a dict whose keys are names of the values of a
    vehicle. Raise a TypeError for another type, and a ValueError for an unknown
    name."""
    if not isinstance(values, dict):
        raise TypeError(f"{field} must be a dict, not {values!r}")
    for name in values:
        _check_is_known(name, _READ_TAG_VALUE_FOR, field)


def _read_vehicle_value(name: str, value: object) -> float:
    """Return a value of a vehicle as a float above 0."""
    if not isinstance(value, Real) or isinstance(value, bool):
        raise TypeError(f"vehicle[{name!r}] must be a number, not {value!r}")
    if not value > 0:
        raise ValueError(f"vehicle[{name!r}] must be above 0, not {value!r}")
    return float(value)


def _has_limit_below(
    tags: "osmium.osm.TagList",
    limit_tag_keys: tuple[str, ...],
    read_tag_value: Callable,
    vehicle_value: float,
) -> bool:
    """Return True when one of the limit tag keys of the way holds a limit below
    the value of the vehicle."""
    for key in limit_tag_keys:
        limit = read_tag_value(tags.get(key))
        if limit is not None and limit < vehicle_value:
            return True
    return False


def read_number_with_unit(
    value: str | None, factor_of_unit: dict[str, float]
) -> float | None:
    """Return the number of a tag value, converted to one unit. OpenStreetMap writes a
    number with its unit in one text, such as `7.5 t` or `30 mph`.

    Return None for a value without a number, such as `none`, or with a unit that
    `factor_of_unit` does not have.

    Example: `read_number_with_unit("30 mph", {"": 1, "mph": 1.609344})` gives
    30 x 1.609344 = 48.28, in km/h.

    Args:
        value: The value of the tag, or None for a way without the tag.
        factor_of_unit: For each unit that the value may have, the number that
            multiplies it. The key `""` is for a number without a unit.
    """
    match = _NUMBER_AND_UNIT.fullmatch(value or "")
    if match is None or match[2] not in factor_of_unit:
        return None
    number = match[1]
    if _NUMBER_WITH_THOUSANDS.fullmatch(number):
        number = number.replace(",", "")
    return float(number.replace(",", ".")) * factor_of_unit[match[2]]


def _read_meters(value):
    """Return a length in meters, or None (rule 3 of the module docstring)."""
    feet_and_inches = _FEET_AND_INCHES.fullmatch(value or "")
    if feet_and_inches:
        inches = float(feet_and_inches[2] or 0)
        return int(feet_and_inches[1]) * 0.3048 + inches * 0.0254
    return read_number_with_unit(value, _METERS_IN_UNIT)


def _read_tonnes(value):
    """Return a weight in tonnes, or None (rule 3 of the module docstring)."""
    return read_number_with_unit(value, _TONNES_IN_UNIT)


# The function that reads a limit tag for each value of a vehicle. Its keys are the
# names of the values of a vehicle.
_READ_TAG_VALUE_FOR = {
    "height_in_meters": _read_meters,
    "width_in_meters": _read_meters,
    "length_in_meters": _read_meters,
    "weight_in_tonnes": _read_tonnes,
    "axle_load_in_tonnes": _read_tonnes,
}
