"""The integer form of a coordinate, and its conversion to degrees and back.

The integer form stores a coordinate as an int32 number of units of 1e-7 degree. This
is the form of OpenStreetMap, and one unit is about 1 cm. `load_from_osm` and the
pipelines build their points in this form, the snapping index reads it, and a network
file may store it.

This module is internal. Every conversion between degrees and units uses its
functions, or divides by `UNITS_PER_DEGREE` in a hot loop. Two formulas would give two
floats for one stored value: `value * 1e-7` and `value / 1e7` differ for about 3 values
in 10.

Example: the stored value -1222909963 is -122.2909963 degrees.

`hard_round` rounds a coordinate to a count of decimal places, half away from zero.
"""

import math
from array import array
from collections.abc import Sequence
from numbers import Real

# The units of one degree in the integer form
UNITS_PER_DEGREE = 1e7
# The types of a stored coordinate: int32 units of 1e-7 degree, or float64 degrees
COORDINATE_DTYPES = ("int32", "float64")


def encode_coordinates(
    point_arrays: Sequence[Sequence[float]], dtype: str
) -> list[Sequence[float]]:
    """Return arrays of points in the form that a network file stores.

    Args:
        point_arrays: Arrays of points, in float64 degrees.
        dtype: "float64" keeps the arrays as they are. "int32" converts each value to
            units of 1e-7 degree and rounds it. This is the encoding of OpenStreetMap,
            and one unit is about 1 cm.

    Returns:
        One array for each array of `point_arrays`, in `dtype`.

    Raises:
        ValueError: `dtype` is not one of the two names, a value is not a finite
            number, or an int32 value is beyond ±214.7483647 degrees.
    """
    if dtype not in COORDINATE_DTYPES:
        raise ValueError(
            f"coordinate_dtype must be 'float64' or 'int32', not {dtype!r}"
        )
    if dtype == "int32":
        try:
            return [
                array("i", (round(x * UNITS_PER_DEGREE) for x in v))
                for v in point_arrays
            ]
        # Not finite, or beyond the int32 range
        except (OverflowError, ValueError):
            raise ValueError(
                "Coordinates stored as int32 must be finite numbers within"
                " ±214.7483647 degrees"
            ) from None
    if not all(all(map(math.isfinite, values)) for values in point_arrays):
        raise ValueError("Coordinates must be finite numbers")
    return list(point_arrays)


def encode_coordinate(degrees: float) -> int:
    """Return one coordinate in degrees as units of 1e-7 degree, rounded."""
    return round(degrees * UNITS_PER_DEGREE)


def decode_coordinate(units: int) -> float:
    """Return the degrees of one coordinate in units of 1e-7 degree."""
    return units / UNITS_PER_DEGREE


def decode_coordinates(units: array | memoryview) -> array:
    """Return the float64 degrees of an array of coordinates in units of 1e-7
    degree. The loop runs in C."""
    return array("d", map(UNITS_PER_DEGREE.__rtruediv__, units))


def get_units_per_degree(values: array | memoryview) -> float:
    """Return the units of one degree in an array of coordinates: 1e7 for int32
    values, and 1 for float64 degrees."""
    return UNITS_PER_DEGREE if memoryview(values).format == "i" else 1.0


def check_query_point(point: object, role: str) -> None:
    """Refuse a query point that is not a dict with a valid latitude and longitude.

    The methods that add a node or an edge at a point call it. `read_query_point` is
    the other rule of this module: the methods that snap a query point call it, and it
    accepts any mapping and checks only that each coordinate is a finite number.

    Args:
        point: The value to check. A valid point is a dict with a number `latitude`
            from -90 to 90 and a number `longitude` from -180 to 180, in degrees.
        role: What the point is for, such as "origin". The error message names it.

    Raises:
        TypeError: `point` is not a dict, or a coordinate of `point` is not a
            number.
        ValueError: `point` lacks a coordinate, or has a coordinate out of range.
    """
    if not isinstance(point, dict):
        raise TypeError(f"The {role} must be a dictionary, not {point!r}")
    for key, limit in (("latitude", 90), ("longitude", 180)):
        if key not in point:
            raise ValueError(f"The {role} must have a {key}")
        value = point[key]
        if not isinstance(value, Real):
            raise TypeError(f"The {role} {key} must be a number, not {value!r}")
        if not -limit <= value <= limit:
            raise ValueError(
                f"The {role} {key} must be between {-limit} and {limit}"
            )


def read_query_point(point: object, argument: str) -> list[float]:
    """Return the `[latitude, longitude]` of a query point, after its checks.

    Each public method that takes a query point to snap it calls this function, so
    they raise the same errors. `check_query_point` is the other rule of this module:
    the methods that add a node or an edge at a point call it, and it also checks the
    range of each coordinate. This function accepts any mapping, and checks only that
    each coordinate is a finite number.

    Args:
        point: A mapping with the keys 'latitude' and 'longitude', in degrees.
        argument: The name of the argument, such as 'origin', for the messages.

    Raises:
        TypeError: `point` is not a mapping.
        ValueError: `point` has no 'latitude' or no 'longitude' key.
        ValueError: The latitude or the longitude is not a finite number.
    """
    # Read `latitude` and `longitude` via `.get` so any mapping accepted in
    # 3.6.0 works, while raising a clear TypeError or ValueError on bad inputs.
    try:
        latitude = point.get("latitude")  # type: ignore[attr-defined]
        longitude = point.get("longitude")  # type: ignore[attr-defined]
    except AttributeError:
        raise TypeError(
            f"{argument} must be a mapping with 'latitude' and 'longitude' keys, "
            f"not {type(point).__name__} ({point!r})."
        ) from None
    if latitude is None or longitude is None:
        raise ValueError(
            f"{argument} must contain 'latitude' and 'longitude' keys: "
            f"got {point!r}."
        )
    lat_type = type(latitude)
    lon_type = type(longitude)
    if (
        (lat_type is float or lat_type is int)
        and (lon_type is float or lon_type is int)
        and math.isfinite(latitude)
        and math.isfinite(longitude)
    ):
        return [float(latitude), float(longitude)]
    if (
        isinstance(latitude, bool)
        or isinstance(longitude, bool)
        or not isinstance(latitude, Real)
        or not isinstance(longitude, Real)
        or not math.isfinite(latitude)
        or not math.isfinite(longitude)
    ):
        raise ValueError(
            f"{argument} latitude and longitude must be finite numbers: "
            f"got latitude={latitude!r}, longitude={longitude!r}."
        )
    return [float(latitude), float(longitude)]


def hard_round(decimal_places: int, a: float) -> float:
    """
    Function:

    - Round a number to a specified number of decimal places

    Required Arguments:

    - `decimal_places`:
        - Type: int
        - What: number of decimal places to round to
    - `a`:
        - Type: int | float
        - What: number to round
    """
    return int(a * (10**decimal_places) + (0.5 if a > 0 else -0.5)) / (
        10**decimal_places
    )
