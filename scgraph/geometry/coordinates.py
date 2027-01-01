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


def round_to_stored_degrees(degrees: float) -> float:
    """Round a latitude or a longitude as a network file with int32 points does: to
    1e-7 degree. An infinite value stays infinite.

    A user asks for the nodes inside a box, and a node is exactly on the north side of
    this box. Without this function, the search could miss the node. Example: the north
    side and the node both have the latitude 48.12345678. The file stores the node at
    48.1234568, which is a little north of the side. So the code rounds the side too,
    before it compares: 48.1234568 <= 48.1234568, and the node is inside.
    """
    return round(degrees * UNITS_PER_DEGREE, 0) / UNITS_PER_DEGREE


def decode_coordinates(units: array | memoryview) -> array:
    """Return the float64 degrees of an array of coordinates in units of 1e-7
    degree. The loop runs in C."""
    return array("d", map(UNITS_PER_DEGREE.__rtruediv__, units))


def get_units_per_degree(values: array | memoryview) -> float:
    """Return the units of one degree in an array of coordinates: 1e7 for int32
    values, and 1 for float64 degrees."""
    return UNITS_PER_DEGREE if memoryview(values).format == "i" else 1.0


def read_query_point(point: object, argument: str) -> tuple[float, float]:
    """Return the `(latitude, longitude)` of a query point, after its checks.

    Every public function that takes a point of the caller calls this function, so
    they take the same points and raise the same errors. Example: `(48.85, 2.35)` and `{"latitude": 48.85, "longitude": 2.35}` both give
    `(48.85, 2.35)`, and a latitude of 91 raises a ValueError.

    Args:
        point: A tuple or a list (latitude, longitude), or a mapping with the keys
            'latitude' and 'longitude', in degrees.
        argument: The name of the argument, such as 'origin', for the messages.

    Raises:
        TypeError: `point` is not a tuple, a list or a mapping.
        ValueError: `point` does not hold two values, or has no 'latitude' or no
            'longitude' key.
        TypeError: The latitude or the longitude is not a number, such as a
            string or a bool.
        ValueError: The latitude is not from -90 to 90, or is NaN.
        ValueError: The longitude is not from -180 to 180, or is NaN.
    """
    # Read `latitude` and `longitude` via `.get` so any mapping accepted in
    # 3.6.0 works, while raising a clear TypeError or ValueError on bad inputs.
    try:
        latitude = point.get("latitude")  # type: ignore[attr-defined]
        longitude = point.get("longitude")  # type: ignore[attr-defined]
    except AttributeError:
        if not isinstance(point, (tuple, list)):
            raise TypeError(
                f"{argument} must be a tuple or a list (latitude, longitude), or a "
                "mapping with 'latitude' and 'longitude' keys, not "
                f"{type(point).__name__} ({point!r})."
            ) from None
        if len(point) != 2:
            raise ValueError(
                f"{argument} must hold two values, (latitude, longitude): got "
                f"{point!r}."
            ) from None
        latitude, longitude = point
    else:
        if latitude is None or longitude is None:
            raise ValueError(
                f"{argument} must contain 'latitude' and 'longitude' keys: "
                f"got {point!r}."
            )
    lat_type = type(latitude)
    lon_type = type(longitude)
    # A comparison with NaN is false and an infinity is out of range, so the
    # range check also refuses a number that is not finite.
    if (
        (lat_type is float or lat_type is int)
        and (lon_type is float or lon_type is int)
        and -90 <= latitude <= 90
        and -180 <= longitude <= 180
    ):
        return (float(latitude), float(longitude))
    for name, value, limit in (
        ("latitude", latitude, 90),
        ("longitude", longitude, 180),
    ):
        if isinstance(value, bool) or not isinstance(value, Real):
            raise TypeError(
                f"{argument} {name} must be a number, not {value!r}"
            )
        if not -limit <= value <= limit:
            message = (
                f"{argument} {name} must be from {-limit} to {limit}, "
                f"not {value!r}"
            )
            # GeoJSON writes the longitude first. This value can be one
            if (
                name == "latitude"
                and abs(value) <= 180
                and isinstance(point, (tuple, list))
            ):
                message += ". The order of a pair is (latitude, longitude)"
            raise ValueError(message)
    return (float(latitude), float(longitude))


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
