"""The distances between two points of the Earth, and their units.

`haversine` gives the great circle distance, and `cheap_ruler` gives a faster
approximation. `distance_converter` converts a length between `km`, `m`, `mi` and `ft`.
`scgraph.utils` exports `haversine`, `cheap_ruler` and `distance_converter`.
"""

from collections.abc import Sequence
from math import pi, sin, cos, asin

# The length of 1 km in each unit, by the exact definitions: 1 mile is 1.609344
# km, and 1 foot is 0.3048 m. Every conversion of a length reads this table.
units_per_km = {"km": 1, "m": 1000, "mi": 1 / 1.609344, "ft": 1000 / 0.3048}
# The radius of the earth in each unit, for `haversine` and `cheap_ruler`: 6371
# km times the length of 1 km in the unit, from the table above
earth_radius = {unit: 6371 * length for unit, length in units_per_km.items()}
# No two points of the earth are farther from each other than this distance, in km: half of the
# circumference of the earth at the equator
MAX_KM_ON_THE_EARTH = 20038
radians_per_degree = pi / 180  # radians per degree
cheap_e2 = (1 / 298.257223563) * (2 - (1 / 298.257223563))


def haversine(
    origin: Sequence[float],
    destination: Sequence[float],
    units: str = "km",
    circuity: float = 1,
) -> float:
    """
    Function:

    - Calculate the great circle distance in kilometers between two points on the earth (specified in decimal degrees)

    Required Arguments:

    - `origin`:
        - Type: list of two floats | ints
        - What: The origin point as a list of "latitude" and "longitude"
    - `destination`:
        - Type: list of two floats | ints
        - What: The destination point as a list of "latitude" and "longitude"

    Optional Arguments:

    - `units`:
        - Type: str
        - What: units to return the distance in? (one of "km", "m", "mi", or "ft")
        - Default: "km"
    - `circuity`:
        - Type: int | float
        - What: Multiplier to increase the calculated distance (to account for circuity)
        - Default: 1

    Raises:

    - `ValueError`: `units` is not one of the four units
    """
    # convert decimal degrees to radians
    lon1 = radians_per_degree * origin[1]
    lat1 = radians_per_degree * origin[0]
    lon2 = radians_per_degree * destination[1]
    lat2 = radians_per_degree * destination[0]

    # haversine formula
    dlon = lon2 - lon1
    dlat = lat2 - lat1
    a = sin(dlat / 2) ** 2 + cos(lat1) * cos(lat2) * sin(dlon / 2) ** 2
    c = 2 * asin(a**0.5)
    if units not in earth_radius:
        check_units(units, "units")
    return c * earth_radius[units] * circuity


def cheap_ruler(
    origin: Sequence[float],
    destination: Sequence[float],
    units: str = "km",
    circuity: float = 1,
) -> float:
    """
    Function:

    Calculates a fast approximate distance between two lat/lon points using Mapbox's "cheap ruler" method.

    Note: In general, this method is considered faster than the haversine formula, but less accurate, especially near the poles and for long distances.
    For this implementation, it tests slower than haversine, but it seems like there might be some room for optimization.

    Required Arguments
    - `origin`
        - Type: list of two floats | ints
        - What: The origin point as a list of "latitude" and "longitude"
    - `destination`
        - Type: list of two floats | ints
        - What: The destination point as a list of "latitude" and "longitude"

    Optional Arguments

    - `units`
        - Type: str
        - What: units to return the distance in? (one of "km", "m", "mi", or "ft")
        - Default: "km"
        origin: [lat, lon] in degrees
        destination: [lat, lon] in degrees
        units: 'km', 'm', 'mi', or 'ft'
    - `circuity`
        - Type: int | float
        - What: Multiplier to increase the calculated distance (to account for circuity)
        - Default: 1
        - Note: Consider using this as less than 1 when you are writing a heuristic function for
            A* as this method can overestimate distances, especially near the Earth's poles.

    Returns:
        Distance in the specified units

    Raises:
        ValueError: `units` is not one of the four units
    """

    # Constants
    if units not in earth_radius:
        check_units(units, "units")
    radius = earth_radius[units]
    lat1, lon1 = origin
    lat2, lon2 = destination
    # Get the adjusted longitude difference
    lon_diff = abs(lon2 - lon1)
    lon_diff = min(360 - lon_diff, lon_diff)

    # Midpoint latitude in radians
    mid_lat = (lat1 + lat2) / 2 * radians_per_degree
    cos_lat = cos(mid_lat)

    # Radius adjustments
    w_squared = 1 / (1 - cheap_e2 * (1 - cos_lat**2))
    w = w_squared**0.5

    # Meters per degree at this latitude (scaled for km)
    m = radians_per_degree * radius
    kx = m * w * cos_lat
    ky = m * w * w_squared * (1 - cheap_e2)

    dx = (lon_diff) * kx
    dy = (lat2 - lat1) * ky

    return (dx**2 + dy**2) ** 0.5 * circuity


def distance_converter(
    distance: float, input_units: str, output_units: str
) -> float:
    """
    Function:

    - Convert a distance from one unit to another

    Required Arguments:

    - `distance`:
        - Type: int | float
        - What: distance to convert
    - `input_units`:
        - Type: str
        - What: units of the input distance (one of "mi", "km", "m", or "ft")
    - `output_units`:
        - Type: str
        - What: units of the output distance (one of "mi", "km", "m", or "ft")
    """
    check_units(input_units, "input_units")
    check_units(output_units, "output_units")
    return (distance / units_per_km[input_units]) * units_per_km[output_units]


def check_units(units: str, parameter: str) -> None:
    """Refuse a unit that is not a key of `units_per_km`.

    Args:
        units: The name of a unit of length, such as `km`.
        parameter: The name of the parameter that holds `units`, for the message.

    Raises:
        ValueError: `units` is not `km`, `m`, `mi` or `ft`.
    """
    if units not in units_per_km:
        raise ValueError(
            f"{parameter} must be one of {', '.join(map(repr, units_per_km))}"
        )


def get_units_per_km(geograph_units: str) -> float:
    """Return 1 km in the units of a geograph: 0.621 for `mi`.

    The value is the one of `units_per_km`. The constructor of `GeoGraph` checks
    the unit with `check_units`.

    Args:
        geograph_units: The `geograph_units` of the geograph.
    """
    return units_per_km[geograph_units]
