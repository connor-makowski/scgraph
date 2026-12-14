"""The storage of the elevations of a network: gains and losses in decimetres.

This module is internal. A network file stores the elevation gain and the elevation loss
of each edge as an unsigned 16-bit integer, in decimetres. One decimetre is 0.1 m, so
an edge may climb 6,553.5 m at most. `encode_decimetres` converts the metres of a
`GeoGraph` to this form, and `decode_decimetres` converts it back.

Example: a gain of 24.8 m is stored as 248.
"""

from array import array
from collections.abc import Iterable

# The largest value of a network file, in decimetres: a uint16
_MAX_DECIMETRES = 65535
# The largest value of a uint16 array of decimetres, in metres: 6,553.5
MAX_METRES = _MAX_DECIMETRES / 10


def encode_decimetres(metres: Iterable[float]) -> array:
    """Return the values in decimetres, as the uint16 array of a network file.

    Raises:
        ValueError: A value is above 6,553.5 m. It is never cut.
    """
    decimetres = array("H")
    for value in metres:
        if round(10 * value) > _MAX_DECIMETRES:
            raise ValueError(
                f"An edge climbs or descends {value:.1f} m: a network file "
                "stores 6,553.5 m at most"
            )
        decimetres.append(round(10 * value))
    return decimetres


def decode_decimetres(decimetres: array | memoryview) -> array:
    """Return the values of a uint16 array of decimetres, in metres."""
    return array("d", (value / 10 for value in decimetres))
