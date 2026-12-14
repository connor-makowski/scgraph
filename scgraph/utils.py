"""The public module of the distance functions and of `has_cpp`, as in release 3.6.0.

Users import `haversine`, `cheap_ruler`, `distance_converter` and `has_cpp` from this
module. It gives every name that `scgraph.utils` gave in release 3.6.0, and no module of
scgraph imports it.

Five functions live in this module: `print_console`, `adjacency_dict_to_list_tuples`,
`adjacency_list_tuples_to_dict`, `validate` and `time_test`. scgraph does not call them.
The other names live in the module of their domain, and this module imports them:

- `scgraph.geometry.distances`: `haversine`, `cheap_ruler`, `distance_converter`, and
  the constants `earth_radius`, `radians_per_degree` and `cheap_e2`.
- `scgraph.geometry.coordinates`: `hard_round`.
- `scgraph.geographs.geograph_io`: `get_line_path`.
- `scgraph.geographs.geograph_routing`: `get_lat_lon_bound_between_pts`.
- `scgraph.search.graph_backend`: `has_cpp` and `cpp_check`.
- `scgraph.network_distribution.cache_directory`: `get_default_cache_path`.
"""

import logging
import time
from collections.abc import Callable, Iterable

from scgraph.geographs.geograph_io import get_line_path
from scgraph.geographs.geograph_routing import get_lat_lon_bound_between_pts
from scgraph.geometry.coordinates import hard_round
from scgraph.geometry.distances import (
    cheap_e2,
    cheap_ruler,
    distance_converter,
    earth_radius,
    haversine,
    radians_per_degree,
)
from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.network_distribution.cache_directory import get_default_cache_path
from scgraph.search.graph_backend import cpp_check, has_cpp

# The names of `scgraph.utils` in release 3.6.0
__all__ = [
    "adjacency_dict_to_list_tuples",
    "adjacency_list_tuples_to_dict",
    "cheap_e2",
    "cheap_ruler",
    "cpp_check",
    "distance_converter",
    "earth_radius",
    "get_default_cache_path",
    "get_line_path",
    "get_lat_lon_bound_between_pts",
    "hard_round",
    "has_cpp",
    "haversine",
    "print_console",
    "radians_per_degree",
    "time_test",
    "validate",
]

logger = logging.getLogger(__name__)


def print_console(*args, silent: bool = False, **kwargs) -> None:
    """
    Deprecated. Logs a message at INFO, unless `silent` is true.

    - `*args`: the parts of the message, joined by spaces
    - `**kwargs`: the other arguments of `print`, which are ignored
    """
    warn_deprecated("scgraph.utils.print_console")
    if not silent:
        logger.info(" ".join(str(arg) for arg in args))


def adjacency_dict_to_list_tuples(
    graph: list[dict[int, int | float]],
) -> list[list[tuple[int, int | float]]]:
    """
    Convert a graph from adjacency dictionary representation to adjacency list representation.

    Required Arguments:

    - `graph`:
        - Type: list[dict[int, int | float]]
        - What: The input graph to convert

    Returns:

    - Type: list[list[tuple[int, int | float]]]
    - What: The converted graph in adjacency list representation
    """
    warn_deprecated(
        "scgraph.utils.adjacency_dict_to_list_tuples",
        instead="Nothing replaces it: copy the function into your code. "
        "Release 5.0 or later removes it.",
    )
    if not graph:
        return []

    return [
        [(to_id, weight) for to_id, weight in connections.items()]
        for connections in graph
    ]


def adjacency_list_tuples_to_dict(
    graph: list[list[tuple[int, int | float]]],
) -> list[dict[int, int | float]]:
    """
    Convert a graph from adjacency list representation to adjacency dictionary representation.

    Required Arguments:

    - `graph`:
        - Type: list[list[tuple[int, int | float]]]
        - What: The input graph to convert

    Returns:

    - Type: list[dict[int, int | float]]
    - What: The converted graph in adjacency dictionary representation
    """
    warn_deprecated(
        "scgraph.utils.adjacency_list_tuples_to_dict",
        instead="Nothing replaces it: copy the function into your code. "
        "Release 5.0 or later removes it.",
    )
    if not graph:
        return []

    return [
        {to_id: weight for to_id, weight in connections}
        for connections in graph
    ]


def validate(name: str, realized: object, expected: object) -> None:
    """
    Deprecated. Logs at INFO whether `realized` equals `expected`.

    - The lengths in dictionaries are rounded to 3 decimals before the comparison
    """
    warn_deprecated("scgraph.utils.validate")
    # Custom length rounding for floating point precision issues
    if isinstance(realized, dict):
        if "length" in realized:
            realized["length"] = hard_round(3, realized["length"])
    if isinstance(expected, dict):
        if "length" in expected:
            expected["length"] = hard_round(3, expected["length"])
    if realized == expected:
        logger.info("%s: PASS", name)
    else:
        logger.info(
            "%s: FAIL\nExpected: %s\nRealized: %s", name, expected, realized
        )


def time_test(
    name: str,
    function: Callable,
    args: Iterable | None = None,
    kwargs: dict | None = None,
) -> None:
    """
    Deprecated. Logs at INFO the time that `function(*args, **kwargs)` takes, in
    milliseconds.
    """
    warn_deprecated("scgraph.utils.time_test")
    if args is None:
        args = ()
    if kwargs is None:
        kwargs = {}
    start = time.perf_counter()
    function(*args, **kwargs)
    logger.info(
        "%s: %sms", name, round((time.perf_counter() - start) * 1000, 4)
    )
