"""The public module of the distance functions and of `has_cpp`, kept for release 3.6.0.

Users import `haversine`, `cheap_ruler`, `distance_converter` and `has_cpp` from here. No
module of scgraph imports this module. It also holds the functions of release 3.6.0 that
scgraph no longer calls: `print_console`, `adjacency_dict_to_list_tuples`,
`adjacency_list_tuples_to_dict`, `validate` and `time_test`.

Each other name of release 3.6.0 has a new home, and this module imports it from there:

- `scgraph.geometry.distances` holds the distance functions, `distance_converter`,
  `check_units` and `get_units_per_km`.
- `scgraph.geometry.coordinates` holds `hard_round`.
- `scgraph.geographs.geograph_io` holds `get_line_path`.
- `scgraph.geographs.geograph_routing` holds `get_lat_lon_bound_between_pts`.
- `scgraph.search.graph_backend` holds `has_cpp` and `cpp_check`.
- `scgraph.network_distribution.cache_directory` holds `resolve_cache_dir` and
  `get_default_cache_path`.
- `scgraph.infrastructure.argument_checks` holds `check_is_not_string`.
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
    check_units,
    distance_converter,
    earth_radius,
    get_units_per_km,
    haversine,
    radians_per_degree,
    units_per_km,
)
from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.network_distribution.cache_directory import (
    get_default_cache_path,
    resolve_cache_dir,
)
from scgraph.search.graph_backend import cpp_check, has_cpp

# The names that this module imports from their new home are public here.
__all__ = [
    "adjacency_dict_to_list_tuples",
    "adjacency_list_tuples_to_dict",
    "cheap_e2",
    "cheap_ruler",
    "check_is_not_string",
    "check_units",
    "cpp_check",
    "distance_converter",
    "earth_radius",
    "get_default_cache_path",
    "get_line_path",
    "get_lat_lon_bound_between_pts",
    "get_units_per_km",
    "hard_round",
    "has_cpp",
    "haversine",
    "print_console",
    "radians_per_degree",
    "resolve_cache_dir",
    "time_test",
    "units_per_km",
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
