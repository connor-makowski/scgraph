"""Helpers shared by `Graph`, `CHGraph` and `TNRGraph`.

`GraphUtils` holds the graph and its inverse, and checks the inputs of a search. It
rebuilds a path from the predecessor of each node, the node before it on the path. It
validates a graph, and keeps the cache of shortest path trees. A shortest path tree
gives the shortest paths from one origin to every node. `GraphModifiers` adds and
removes nodes and edges (`add_node`, `add_edge`, `remove_node`, `remove_edge`).
`normalize_node_input` turns an origin or a destination into a dict of node ids and
distances. `check_node_id`, `check_number` and
`check_node_input` check a node id, a number and an origin or a destination.
`check_tree` checks a shortest path tree that the caller gives.
`read_reduction_settings` checks the arguments of `create_reduction()` for both
builds. `check_hierarchy_options` checks the options of CH and TNR hierarchies
for both builds. `ReductionSettings`, `CHSettings`, and `TNRSettings`
hold saved reduction and hierarchy settings.
`read_target_names` checks the `targets` argument of `prepare()` and
`reset_cache()`. `list_graph_algorithms` lists the public search algorithms of
a `Graph`. `BUILTIN_WEIGHT_ONLY_ALGORITHMS` lists the built-in searches that
accept `weight_only`, and `supports_weight_only` checks whether an algorithm
accepts it. `check_search_result_has_weight` checks the result of an algorithm.
"""

import inspect
import threading
from array import array
from copy import copy
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal
import math
import numbers
import operator

from scgraph.infrastructure.argument_checks import check_is_bool
from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.search.errors import NegativeCycleError
from scgraph.search.graph_reduction import RoutesToTheBoundary
from scgraph.search.reduction_rules import (
    MAX_LEVEL_COUNT,
    REDUCTION_RULES,
)
from scgraph.search.node_counts_of_chains import (
    DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
)

# Valid target names for `prepare(targets=...)` and `reset_cache(targets=...)`.
GRAPH_PREPARE_TARGETS = frozenset({"reduction", "hierarchy"})
GRAPH_RESET_CACHE_TARGETS = frozenset(
    {"reduction", "hierarchy", "shortest_path_trees"}
)


BUILTIN_WEIGHT_ONLY_ALGORITHMS: frozenset[str] = frozenset(
    {
        "dijkstra",
        "bidirectional_dijkstra",
        "dijkstra_buckets",
        "bidirectional_buckets",
        "dijkstra_negative",
        "a_star",
        "bellman_ford",
        "bmssp",
        "cached_shortest_path",
        "contraction_hierarchy",
        "tnr",
    }
)


def supports_weight_only(
    algorithm_fn: str | Callable, search_function: Callable
) -> bool:
    """Return True when `search_function` accepts a `weight_only` keyword."""
    if isinstance(algorithm_fn, str) and (
        algorithm_fn in BUILTIN_WEIGHT_ONLY_ALGORITHMS
    ):
        return True
    try:
        return "weight_only" in inspect.signature(search_function).parameters
    except (TypeError, ValueError):
        return False


def check_search_result_has_weight(search_result: dict) -> None:
    """Check that a search algorithm returned the weight of the route.

    A search algorithm returns a dict with `path`, the node ids of the route,
    and `weight`, the sum of the weights of its edges: `{"path": [0, 2],
    "weight": 7.5}`. A search with `weight_only=True` returns no path, so the
    check reads `weight` only. `GeoGraph.get_route` and
    `GridGraph.get_route` call it after each search of `algorithm_fn`.

    Args:
        search_result: The dict that the search algorithm returned.

    Raises:
        TypeError: The result has no key `weight`.
    """
    if "weight" not in search_result:
        raise TypeError(
            "algorithm_fn must return a dict with the keys 'path' and "
            f"'weight', not one with the keys {list(search_result)!r}. "
            "Release 4.0 renamed the key 'length' to 'weight'."
        )


def list_graph_algorithms(graph_object: object) -> list[str]:
    """Return the public shortest-path algorithm names available on `graph_object`.

    Built from the methods marked with `_is_graph_algorithm` on
    `scgraph.search.graph.Graph` and on `type(graph_object)` (including custom
    algorithms registered with `@Graph.algorithm`).

    Args:
        graph_object: The `Graph` instance whose algorithms are inspected.

    Returns:
        Sorted list of algorithm method names available on `graph_object`.
    """
    from scgraph.search.graph import Graph as PythonGraph

    names: set[str] = set()
    for graph_class in (PythonGraph, type(graph_object)):
        for name in dir(graph_class):
            if not name.startswith("_") and getattr(
                getattr(graph_class, name, None), "_is_graph_algorithm", False
            ):
                names.add(name)
    return sorted(name for name in names if hasattr(graph_object, name))


# AUTO_MAX_EDGE_COUNT_AT_FIRST_LEVEL and AUTO_MAX_EDGE_COUNT_AT_SECOND_LEVEL
# give the value "auto" of `max_edge_count_of_node_to_remove_beaten_edges` at
# the first level and at every higher level. A beaten edge joins two kept nodes,
# and a route of two edges through a third kept node is shorter than the edge
# (`scgraph/cpp/src/graph_reduction.hpp`, BEATEN EDGES). At the first level, the
# removal of the beaten edges makes the build longer and no search faster. No
# kept node of the second level of the released networks marnet,
# north_america_rail, oak_ridge_maritime, us_freeway, world_sea or
# world_highways_and_marnet has more than 256 edges. So the limit keeps every
# removal on these networks. With this limit, on any network, the time of the
# step grows as the edge count.
AUTO_MAX_EDGE_COUNT_AT_FIRST_LEVEL = 0
AUTO_MAX_EDGE_COUNT_AT_SECOND_LEVEL = 256


@dataclass(frozen=True)
class ReductionSettings:
    """Saved arguments of `create_reduction`, kept across edits and `reset_cache()`."""

    iterations: int = -1
    reduction_rule: str = "star_mesh"
    # -1 stands for `level_count="auto"`.
    level_count: int = 1
    # One value for each level, in the order of the levels.
    max_node_count_of_chain_of_each_level: tuple[int | None, ...] = (
        DEFAULT_MAX_NODE_COUNT_OF_CHAIN,
    )
    # One value for each level, in the order of the levels.
    routes_to_the_boundary_of_each_level: tuple[RoutesToTheBoundary, ...] = (
        RoutesToTheBoundary.AUTO,
    )
    # The tuple holds one value for each level. It holds the number that "auto"
    # gives, and not the string "auto".
    max_edge_count_of_node_to_remove_beaten_edges_of_each_level: tuple[
        int | None, ...
    ] = (AUTO_MAX_EDGE_COUNT_AT_FIRST_LEVEL,)

    @property
    def max_node_count_of_chain(self) -> int | None:
        """The chain limit of the first level.
        `max_node_count_of_chain_of_each_level` holds the limit of each level.
        """
        return self.max_node_count_of_chain_of_each_level[0]


# Default value of the parameter `settled_limit` for CH and TNR hierarchies
# (same as `DEFAULT_SETTLED_LIMIT` in `scgraph/cpp/src/graph_utils.hpp`).
DEFAULT_SETTLED_LIMIT = 500
# The hierarchy is built on a higher level of the reduction only when that
# level keeps at least this many nodes. This value keeps a hierarchy from
# shrinking to a few nodes. It does not depend on the size of the graph.
MIN_HIGHER_LEVEL_KEPT_NODES = 32


@dataclass(frozen=True)
class CHSettings:
    """Saved arguments of `create_contraction_hierarchy`, kept across edits and `reset_cache()`."""

    heuristic_fn: Callable | None = None
    settled_limit: int = DEFAULT_SETTLED_LIMIT


@dataclass(frozen=True)
class TNRSettings:
    """Saved arguments of `create_tnr_hierarchy`, kept across edits and `reset_cache()`."""

    num_transit_nodes: int = 100
    settled_limit: int = DEFAULT_SETTLED_LIMIT
    heuristic_fn: Callable | None = None


MAX_INT32 = 2**31 - 1
_UNSET = object()


def _read_hierarchy_count(value: object, name: str) -> int:
    # Accept any integer implementing `__index__` (such as numpy integers),
    # refuse bool, and enforce the 32-bit signed upper bound in both builds.
    if isinstance(value, bool):
        raise TypeError(f"{name} must be an integer, not {value!r}.")
    try:
        count = operator.index(value)
    except TypeError:
        raise TypeError(f"{name} must be an integer, not {value!r}.") from None
    if count < 0 or count > MAX_INT32:
        raise ValueError(
            f"{name} must be between 0 and {MAX_INT32}, not {count}."
        )
    return count


def check_hierarchy_options(
    settled_limit: object = DEFAULT_SETTLED_LIMIT,
    heuristic_fn: object = None,
    lazy: object = False,
    num_transit_nodes: object = _UNSET,
) -> tuple[int, int | None]:
    """Check CH and TNR hierarchy options for both builds and return counts.

    Args:
        settled_limit: Maximum settled nodes per witness search, between 0 and
            2,147,483,647.
        heuristic_fn: Optional callable returning a node's contraction
            importance.
        lazy: Whether building the hierarchy is deferred until first use.
        num_transit_nodes: Optional number of transit nodes for TNR, between 0
            and 2,147,483,647.

    Returns:
        `(settled_limit, num_transit_nodes)` as Python `int` values.
        `num_transit_nodes` is `None` when not passed.

    Raises:
        TypeError: An option has the wrong type.
        ValueError: `settled_limit` or `num_transit_nodes` is below 0 or above
            2,147,483,647.
    """
    limit = _read_hierarchy_count(settled_limit, "settled_limit")
    transit = (
        None
        if num_transit_nodes is _UNSET
        else _read_hierarchy_count(num_transit_nodes, "num_transit_nodes")
    )
    if heuristic_fn is not None and not callable(heuristic_fn):
        raise TypeError("heuristic_fn must be callable or None.")
    if not isinstance(lazy, bool):
        raise TypeError(f"lazy must be a bool, not {lazy!r}.")
    return limit, transit


# SEARCHED_ROUTES_ARE_STORED_IN_PURE_PYTHON is the warning of the pure-Python build
# for the value "searched". The pure-Python `Graph` and `GeoGraph` give it at the
# call of `create_reduction()`.
SEARCHED_ROUTES_ARE_STORED_IN_PURE_PYTHON = (
    "The pure-Python build stores the routes to the boundary of every level."
    " The value 'searched' of routes_to_the_boundary changes nothing. Pass"
    " 'auto' or 'stored'."
)


def _join_choices(choices: Iterable[object]) -> str:
    # This function writes the values that an argument accepts, as 'a', 'b' or 'c'.
    texts = [repr(str(choice)) for choice in choices]
    return ", ".join(texts[:-1]) + " or " + texts[-1]


def _read_count(value: object, name: str, accepted: str = "an int") -> int:
    # A count is an `int`. A bool is an int in Python, but it is not a count.
    if isinstance(value, bool):
        raise TypeError(
            f"{name} must be {accepted}, not {value!r}. A bool is not a count."
        )
    if not isinstance(value, int):
        raise TypeError(f"{name} must be {accepted}, not {value!r}")
    return value


def _read_iterations(iterations: object) -> int:
    """
    Check a count of passes of a reduction rule, and return it as an int.

    Args:
        iterations: -1 for passes until a pass marks no node, 0 for no
            reduction, or a count of passes.

    Returns:
        The count, as an int.

    Raises:
        TypeError: The count is not an integer, or it is a bool.
        ValueError: The count is below -1.
    """
    iterations = _read_count(iterations, "iterations")
    if iterations < -1:
        raise ValueError(f"iterations must be -1 or more, not {iterations}")
    return iterations


def _get_level_name(level_id: int) -> str:
    # The name of a level in the messages and in `reduction_level_statistics`,
    # from its id: 0 for the first level. A reduction has 16 levels or fewer,
    # so every ordinal after "third" ends with "th".
    if level_id < 3:
        return ("first", "second", "third")[level_id] + " level"
    return f"{level_id + 1}th level"


def _get_auto_max_edge_count_of_node_to_remove_beaten_edges(
    level_id: int,
) -> int:
    # Level 1 skips beaten-edge removal (0); levels >= 2 default to 256.
    return (
        AUTO_MAX_EDGE_COUNT_AT_FIRST_LEVEL
        if level_id == 0
        else AUTO_MAX_EDGE_COUNT_AT_SECOND_LEVEL
    )


def _get_auto_max_node_count_of_chain(level_id: int, level_count: int) -> int:
    # One or two levels use 256 per level to condense the network quickly.
    # Three levels use 64 at the first level and 128 above to balance network
    # density across levels and search work at entry and exit.
    # Four or more levels, or automatic levels, use 64 to limit dense cliques
    # and keep density balanced on higher levels.

    if level_count == -1 or level_count >= 4:
        return 64
    if level_count <= 2:
        return DEFAULT_MAX_NODE_COUNT_OF_CHAIN
    return 64 if level_id == 0 else 128


def _read_max_node_count_of_chain(
    value: object, level_count: int
) -> tuple[int | None, ...]:
    # Return one chain limit per level (or 2 entries: level 1 and higher levels
    # when `level_count == -1`), from "auto", a single int/None, or a list/tuple
    # of length `level_count`. Level 1 may be None (unbounded); levels >= 2
    # require an int of 1 or more (or "auto").
    name = "max_node_count_of_chain"
    slot_count = 2 if level_count == -1 else level_count
    is_one_value = not isinstance(value, (list, tuple))
    if is_one_value:
        if isinstance(value, str) and value == "auto":
            return tuple(
                _get_auto_max_node_count_of_chain(level_id, level_count)
                for level_id in range(slot_count)
            )
        if value is None:
            if level_count != 1:
                raise ValueError(
                    f"{name} must be an int when level_count is not 1, not None"
                )
            return (None,)
        count = _read_count(value, name, "an int, None or 'auto'")
        if count < 1:
            raise ValueError(f"{name} must be 1 or more, not {count}")
        return (count,) * slot_count
    if level_count == -1:
        raise ValueError(
            f"{name} cannot be a list or tuple with level_count='auto'. Give one"
            " value for every level, or pass an explicit level_count."
        )
    if len(value) != level_count:
        raise ValueError(
            f"{name} has {len(value)} values, and level_count is {level_count}."
            " Give one value for every level, or one value for each level:"
            f" create_reduction(level_count=3, {name}=[64, 128, 128])"
        )
    limits: list[int | None] = []
    for level_id, item in enumerate(value):
        where = f" for the {_get_level_name(level_id)}"
        if isinstance(item, str) and item == "auto":
            limits.append(
                _get_auto_max_node_count_of_chain(level_id, level_count)
            )
        elif item is None:
            if level_id > 0:
                raise ValueError(f"{name}{where} must be an int, not None")
            limits.append(None)
        else:
            accepted = (
                "an int, None or 'auto'"
                if level_id == 0
                else "an int or 'auto'"
            )
            count = _read_count(item, name + where, accepted)
            if count < 1:
                raise ValueError(
                    f"{name}{where} must be 1 or more, not {count}"
                )
            limits.append(count)
    return tuple(limits)


def _read_routes_to_the_boundary(
    routes_to_the_boundary: object, level_count: int
) -> tuple[RoutesToTheBoundary, ...]:
    # This function returns one value for each level (or 2 entries when
    # `level_count == -1`), from one value or from a list or a tuple of values.
    slot_count = 2 if level_count == -1 else level_count
    is_one_value = isinstance(routes_to_the_boundary, str)
    if (
        not is_one_value
        and level_count == -1
        and isinstance(routes_to_the_boundary, (list, tuple))
    ):
        raise ValueError(
            "routes_to_the_boundary cannot be a list or tuple with"
            " level_count='auto'. Give one value for every level, or pass an"
            " explicit level_count."
        )
    values = (
        [routes_to_the_boundary] * slot_count
        if is_one_value
        else routes_to_the_boundary
    )
    if not isinstance(values, (list, tuple)) or not all(
        isinstance(value, str) for value in values
    ):
        raise TypeError(
            "routes_to_the_boundary must be a str, or a list or a tuple of"
            f" str, not {routes_to_the_boundary!r}"
        )
    if len(values) != slot_count:
        raise ValueError(
            f"routes_to_the_boundary has {len(values)} values, and level_count"
            f" is {level_count}. Give one value for every level, or one value"
            " for each level: create_reduction(level_count=2,"
            " routes_to_the_boundary=['searched', 'stored'])"
        )
    choices = _join_choices(RoutesToTheBoundary)
    for level_id, value in enumerate(values):
        if value not in list(RoutesToTheBoundary):
            raise ValueError(
                f"routes_to_the_boundary must be {choices}, not {value!r}"
                if is_one_value
                else f"routes_to_the_boundary for the {_get_level_name(level_id)}"
                f" must be {choices}, not {value!r}"
            )
    return tuple(RoutesToTheBoundary(value) for value in values)


def _read_max_edge_count_of_node_to_remove_beaten_edges(
    value: object, level_count: int
) -> tuple[int | None, ...]:
    # This function returns one limit for each level (or 2 entries when
    # `level_count == -1`), an int or None, from one value or from a list or a
    # tuple of values. It replaces "auto" by its value at each level.
    name = "max_edge_count_of_node_to_remove_beaten_edges"
    slot_count = 2 if level_count == -1 else level_count
    is_one_value = not isinstance(value, (list, tuple))
    if not is_one_value and level_count == -1:
        raise ValueError(
            f"{name} cannot be a list or tuple with level_count='auto'. Give one"
            " value for every level, or pass an explicit level_count."
        )
    values = [value] * slot_count if is_one_value else value
    if len(values) != slot_count:
        raise ValueError(
            f"{name} has {len(values)} values, and level_count is"
            f" {level_count}. Give one value for every level, or one value for"
            f" each level: create_reduction(level_count=2, {name}=[0, None])"
        )
    limits = []
    for level_id, item in enumerate(values):
        where = "" if is_one_value else f" for the {_get_level_name(level_id)}"
        if isinstance(item, str) and item == "auto":
            item = _get_auto_max_edge_count_of_node_to_remove_beaten_edges(
                level_id
            )
        elif item is not None:
            item = _read_count(item, name + where, "an int, None or 'auto'")
            if item < 0:
                raise ValueError(f"{name}{where} must be 0 or more, not {item}")
        limits.append(item)
    return tuple(limits)


def read_reduction_settings(
    iterations: object,
    reduction_rule: object,
    level_count: object,
    max_node_count_of_chain: object,
    routes_to_the_boundary: object,
    lazy: object,
    max_edge_count_of_node_to_remove_beaten_edges: object = "auto",
) -> ReductionSettings:
    """
    Check the arguments of `create_reduction()`, and return its settings.

    The pure-Python `Graph`, `GeoGraph` and the C++ binding of `Graph` call this
    function. So both builds raise the same errors, with the same messages.
    A message names the argument, the value received and the values accepted.
    `Graph.create_reduction` describes each argument.

    Args:
        iterations: The argument `iterations`.
        reduction_rule: The argument `reduction_rule`.
        level_count: The argument `level_count`.
        max_node_count_of_chain: The argument `max_node_count_of_chain`.
        routes_to_the_boundary: The argument `routes_to_the_boundary`.
        lazy: The argument `lazy`. It is checked, and it is not a setting.
        max_edge_count_of_node_to_remove_beaten_edges: The argument
            `max_edge_count_of_node_to_remove_beaten_edges`.

    Returns:
        The settings, with the integers as `int`, and one chain limit, one
        value of `routes_to_the_boundary`, and one limit of the removal of the
        beaten edges for each level.

    Raises:
        TypeError: An argument has the wrong type.
        ValueError: An argument has a value that it does not accept.
    """
    iterations = _read_iterations(iterations)
    if not isinstance(reduction_rule, str):
        raise TypeError(f"reduction_rule must be a str, not {reduction_rule!r}")
    if reduction_rule not in REDUCTION_RULES:
        raise ValueError(
            f"reduction_rule must be {_join_choices(REDUCTION_RULES)}, not"
            f" {reduction_rule!r}"
        )
    if isinstance(level_count, str) and level_count == "auto":
        level_count = -1
    else:
        message = (
            "level_count must be 'auto' or an int from 1 to"
            f" {MAX_LEVEL_COUNT}, not {level_count!r}"
        )
        if isinstance(level_count, bool) or not isinstance(level_count, int):
            raise TypeError(message)
        if not 1 <= level_count <= MAX_LEVEL_COUNT:
            raise ValueError(message)
    max_node_count_of_chain_of_each_level = _read_max_node_count_of_chain(
        max_node_count_of_chain, level_count
    )
    routes_to_the_boundary_of_each_level = _read_routes_to_the_boundary(
        routes_to_the_boundary, level_count
    )
    check_is_bool(lazy, "lazy")
    return ReductionSettings(
        iterations=iterations,
        reduction_rule=reduction_rule,
        level_count=level_count,
        max_node_count_of_chain_of_each_level=max_node_count_of_chain_of_each_level,
        routes_to_the_boundary_of_each_level=routes_to_the_boundary_of_each_level,
        max_edge_count_of_node_to_remove_beaten_edges_of_each_level=(
            _read_max_edge_count_of_node_to_remove_beaten_edges(
                max_edge_count_of_node_to_remove_beaten_edges, level_count
            )
        ),
    )


def read_target_names(
    targets: Iterable[str] | None,
    allowed_targets: frozenset[str],
) -> frozenset[str]:
    """Validate and normalize the `targets` argument of `prepare()` and `reset_cache()`.

    Args:
        targets: Target names to select, or None for all allowed targets.
        allowed_targets: Target names supported by the caller.

    Returns:
        A frozenset of validated target names.

    Raises:
        TypeError: `targets` is a string, bytes, not iterable, or holds an item
            that is not a string.
        ValueError: `targets` holds a name outside `allowed_targets`.
    """
    if targets is None:
        return allowed_targets
    if isinstance(targets, (str, bytes, bytearray)):
        raise TypeError(
            "targets must be an iterable of target names, not a string or bytes"
        )
    try:
        requested_targets = list(targets)
    except TypeError:
        raise TypeError(
            "targets must be an iterable of target names or None, "
            f"not {targets!r}"
        ) from None
    parsed = set()
    for target in requested_targets:
        if not isinstance(target, str):
            raise TypeError(f"Each target must be a string, not {target!r}")
        if target not in allowed_targets:
            raise ValueError(
                f"Unknown target {target!r}: expected one of "
                f"{sorted(allowed_targets)}"
            )
        parsed.add(target)
    return frozenset(parsed)


# The number of node scans of the last search in each thread (see Graph._get_last_node_scans).
# None means that no search counted its node scans since the last reset.
_last_search_in_thread = threading.local()

# Active kept-graph search state for the current thread in pure Python.
# When `_active_kept_search.graph is self`, `search_graph`,
# `search_inverse_graph`, and `_input_check` read the dense 0..K-1 kept graph.
_active_kept_search = threading.local()


def normalize_node_input(
    node_input: int | set[int] | dict[int, int | float],
) -> dict[int, float]:
    if isinstance(node_input, set):
        return {operator.index(oid): 0.0 for oid in node_input}
    elif isinstance(node_input, dict):
        return {
            operator.index(oid): float(dist) for oid, dist in node_input.items()
        }
    return {operator.index(node_input): 0.0}


def check_node_id(node_id: int, node_count: int, name: str) -> int:
    """Check that a node id is the id of a node of a graph.

    Args:
        node_id: The node id to check: an `int`, or an integer with `__index__`
            such as a numpy integer.
        node_count: The number of nodes of the graph.
        name: The name of the node in the message, such as "Origin node".

    Returns:
        `node_id` as an `int`.

    Raises:
        TypeError: `node_id` is not an integer.
        ValueError: `node_id` is negative, or not below `node_count`.
    """
    try:
        node_id = operator.index(node_id)
    except TypeError:
        raise TypeError(f"{name} ({node_id!r}) is not an integer") from None
    if not 0 <= node_id < node_count:
        raise ValueError(f"{name} ({node_id}) is not in this graph")
    return node_id


def check_number(value: object, name: str) -> None:
    """Check that a value is a number that is not NaN.

    Args:
        value: The value to check.
        name: The name of the value in the message, such as "weight".

    Raises:
        TypeError: `value` is not a real number.
        ValueError: `value` is NaN.
    """
    if not isinstance(value, numbers.Real):
        raise TypeError(f"{name} must be a number, not {value!r}")
    if math.isnan(value):
        raise ValueError(f"{name} must not be NaN")


def check_node_input(
    node_input: object, node_count: int, name: str
) -> dict[int, float]:
    """Check an origin or a destination of a search, and read it.

    Args:
        node_input: A node id, a set of node ids, or a dict of node ids and
            start distances.
        node_count: The number of nodes of the graph.
        name: "Origin" or "Destination", for the message.

    Returns:
        The start distance of each node id, as floats. The distance of a node id
        or of a set is 0.0.

    Raises:
        TypeError: `node_input`, a node id or a distance has a wrong type.
            The C++ extension takes a `frozenset` as a set: pure Python raises
            `TypeError`.
        ValueError: A node id is not in the graph, the set or the dict is
            empty, or a distance is negative or NaN.
    """
    node_name = f"{name} node"
    if isinstance(node_input, set):
        if len(node_input) == 0:
            raise ValueError(f"{name} set cannot be empty")
        return {
            check_node_id(oid, node_count, node_name): 0.0 for oid in node_input
        }
    if isinstance(node_input, dict):
        if len(node_input) == 0:
            raise ValueError(f"{name} dictionary cannot be empty")
        start_distances = {}
        for oid, dist in node_input.items():
            oid = check_node_id(oid, node_count, node_name)
            check_number(dist, f"{name} distance for node ({oid})")
            if dist < 0:
                raise ValueError(
                    f"{name} distance for node ({oid}) must be a non-negative number"
                )
            start_distances[oid] = float(dist)
        return start_distances
    return {check_node_id(node_input, node_count, node_name): 0.0}


def copy_tree_to_arrays(
    origin_id: int | set[int] | dict[int, int | float],
    predecessors: Iterable[int],
    weights: Iterable[int | float],
) -> dict:
    """Return a shortest path tree, as `get_shortest_path_tree` returns it. The tree
    shares nothing with the arguments, so a change of one does not change the other.

    Args:
        origin_id: The origin of the tree, as `get_shortest_path_tree` takes it.
        predecessors: The id of the node before each node, or -1.
        weights: The weight of the shortest path to each node, or infinity.
    """
    return {
        "origin_id": copy(origin_id),
        "predecessors": array("i", predecessors),
        "weights": array("d", weights),
    }


def check_node_count_of_tree(tree_data: dict, node_count: int) -> None:
    """Check that a tree has one predecessor and one weight for each node.

    Raises:
        ValueError: The tree has another count of predecessors or of weights.
    """
    if (
        not len(tree_data["predecessors"])
        == len(tree_data["weights"])
        == node_count
    ):
        raise ValueError(
            "The tree must have one predecessor and one weight for each node "
            "of the graph"
        )


def check_tree(tree_data: dict, node_count: int) -> None:
    """Check that a shortest path tree of the caller gives a path to each node.

    Args:
        tree_data: A tree, as `get_shortest_path_tree` returns it.
        node_count: The number of nodes of the graph.

    Raises:
        TypeError: A predecessor is not an integer.
        ValueError: The tree does not have one predecessor and one weight for
            each node, a predecessor is not in the graph, or the predecessors
            form a cycle.
    """
    check_node_count_of_tree(tree_data, node_count)
    predecessors = tree_data["predecessors"]
    # The destination of the path that first reached each node. A path that
    # comes back to a node of its own is a cycle.
    destination_id_of_node = {}
    for destination_id in range(node_count):
        node_id = destination_id
        while node_id != -1 and node_id not in destination_id_of_node:
            destination_id_of_node[node_id] = destination_id
            node_id = predecessors[node_id]
            if node_id != -1:
                check_node_id(node_id, node_count, "Predecessor")
        if destination_id_of_node.get(node_id) == destination_id:
            raise ValueError(
                f"The predecessors of the tree form a cycle at node {node_id}"
            )


class GraphUtils:
    @property
    def graph(self) -> list[dict[int, int | float]]:
        """The graph as given (or as modified), also after `create_reduction()`."""
        return getattr(self, "_graph", None)

    @graph.setter
    def graph(self, value: list[dict[int, int | float]]) -> None:
        self._graph = value

    @property
    def unreduced_graph(self) -> list[dict[int, int | float]]:
        """Deprecated: the same as `graph`. Release 5.0 removes it."""
        warn_deprecated(
            "`Graph.unreduced_graph`",
            instead="Read `graph`, which is the same. Release 5.0 removes it.",
        )
        return self.graph

    def _get_edge_arrays(
        self, order: list[int] | None = None
    ) -> tuple[array, array, array]:
        """The graph (unreduced) as edges by origin: int32 node_first_edge_ids and edge_destination_node_ids, float64
        weights, in the order in which searches visit the edges (with the C++ extension, the arrays are views of its own memory, not copies). The id of an edge is its position in these arrays.
        With `order`, the rows of the nodes come in that order: the node with new id `i`
        is the node with old id `order[i]`. The edge_destination_node_ids use the new ids. `Graph._from_edge_arrays` builds a graph from the three
        arrays. `GeoGraph` calls this method.
        """
        rows, new_id = self.graph, None
        if order is not None:
            new_id = array("i", [-1]) * len(rows)
            if len(order) != len(rows):
                raise IndexError("order must list every node once")
            for new, old in enumerate(order):
                if not 0 <= old < len(rows) or new_id[old] != -1:
                    raise IndexError("order must list every node once")
                new_id[old] = new
            rows = map(rows.__getitem__, order)
        node_first_edge_ids, edge_destination_node_ids, weights = (
            array("i", [0]),
            array("i"),
            array("d"),
        )
        for row in rows:
            edge_destination_node_ids.extend(
                row if new_id is None else map(new_id.__getitem__, row)
            )
            weights.extend(row.values())
            node_first_edge_ids.append(len(edge_destination_node_ids))
        return node_first_edge_ids, edge_destination_node_ids, weights

    @property
    def inverse_graph(self) -> list[dict[int, int | float]]:
        """The inverse of `graph`: every edge reversed."""
        self._ensure_inverse_graph()
        return self._inverse_graph

    @inverse_graph.setter
    def inverse_graph(self, value: list[dict[int, int | float]] | None) -> None:
        self._inverse_graph = value

    @property
    def search_graph(self) -> list[dict[int, int | float]]:
        """The graph searched by the algorithms: `reduced_graph` after `create_reduction()`, else
        `graph`."""
        if getattr(_active_kept_search, "graph", None) is self:
            return self._kept_graph
        if getattr(self, "reduced_graph", None) is not None:
            return self.reduced_graph
        return self.graph

    @property
    def search_inverse_graph(self) -> list[dict[int, int | float]]:
        """The inverse searched by the bidirectional algorithms: `reduced_inverse_graph`
        after `create_reduction()`, else `inverse_graph`."""
        if getattr(_active_kept_search, "graph", None) is self:
            self._ensure_kept_inverse_graph()
            return self._kept_inverse_graph
        if getattr(self, "reduced_inverse_graph", None) is not None:
            return self.reduced_inverse_graph
        return self.inverse_graph

    def _input_check(
        self,
        origin_id: int | set[int] | dict[int, int | float],
        destination_id: int | set[int] | dict[int, int | float],
    ) -> tuple[dict[int, float], dict[int, float]]:
        """
        Function:

        - Check that the inputs passed to the shortest path algorithm are valid
        - Raises an exception if the inputs passed are not valid

        Required Arguments:

        - `origin_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
        - `destination_id`
            - Type: int | set[int] | dict[int, int | float]
            - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

        Returns:

        - The origin and the destination, each as a dict of node ids and distances
        """
        if getattr(_active_kept_search, "graph", None) is self:
            # `run_with_reduced` checked the origin and the destination of the
            # caller. It replaced each reduced node by kept nodes, at the
            # distance of a route through reduced nodes. With a negative weight,
            # this distance can be negative, as in the C++ build.
            return (
                normalize_node_input(origin_id),
                normalize_node_input(destination_id),
            )
        return (
            check_node_input(origin_id, len(self.graph), "Origin"),
            check_node_input(destination_id, len(self.graph), "Destination"),
        )

    def get_path_weight(self, path: list[int]) -> int | float:
        """
        Function:

        - Sum the graph weights along a sequence of node ids

        Required Arguments:

        - `path`
            - Type: list[int]
            - What: An ordered list of node ids representing a path through the graph

        Returns:

        - The total weight of the path as an int or float

        Raises:

        - `TypeError`: A node id of `path` is not an integer
        - `ValueError`: A node id of `path` is not in the graph, or the graph has no edge between two nodes that follow each other
        """
        for node_id in path:
            check_node_id(node_id, len(self._graph), "Path node")
        total = 0
        for origin, destination in zip(path, path[1:]):
            try:
                total += self._graph[origin][destination]
            except KeyError:
                raise ValueError(
                    f"No edge from node {origin} to node {destination}"
                ) from None
        return total

    @staticmethod
    def _reconstruct_path(
        destination_id: int, predecessor: list[int]
    ) -> list[int]:
        """
        Function:

        - Reconstruct the path from the origin node to the destination node using the predecessor matrix
        - Returns a list of node ids in the order they are visited

        Required Arguments:

        - `destination_id`:
            - Type: int
            - What: The id of the destination node from the graph dictionary to end the shortest path at
        - `predecessor`:
            - Type: list[int]
            - What: A list where the index represents the node id and the value at that index is the predecessor node id

        Optional Arguments:

        - None
        """
        current_id = destination_id
        path = [destination_id]
        while predecessor[current_id] != -1:
            current_id = predecessor[current_id]
            path.append(current_id)
        path.reverse()
        return path

    def _check_predecessor_loop(
        self, predecessor_matrix: list[int], node_id: int
    ) -> None:
        """
        Function:

        - Check if a cycle exists in the predecessor matrix starting from the given node_id
        - Returns None if no cycle is detected
        - Raises a NegativeCycleError if a cycle is detected. The predecessors of a search form a cycle only when the graph has a cycle of negative weight

        Required Arguments:

        - `predecessor_matrix`:
            - Type: list[int]
            - What: A list where the index represents the node id and the value at that index is the predecessor node id
        - `node_id`:
            - Type: int
            - What: The node id to start checking for cycles from

        Optional Arguments:

        - None
        """
        # A walk without a cycle ends after at most one step for each node. The
        # walk can enter a cycle that does not hold its first node.
        cycle_id = node_id
        for _ in predecessor_matrix:
            cycle_id = predecessor_matrix[cycle_id]
            if cycle_id == -1:
                return
        raise NegativeCycleError(
            f"Cycle detected in the graph at node {cycle_id}"
        )

    def _ensure_inverse_graph(self) -> None:
        """
        Function:

        - Ensure the inverse of the graph as self._inverse_graph is computed and stored
            - The inverse of the graph is a graph where all edges are reversed
            - This is useful for checking the connectivity of the graph and for algorithms that require the inverse graph
        """
        if getattr(self, "_inverse_graph", None) is None:
            # The graph gets the inverse graph when it is complete: Ctrl+C or
            # another thread can come in the middle of the loop.
            inverse_graph = [dict() for _ in range(len(self._graph))]
            for origin_id, origin_dict in enumerate(self._graph):
                for destination_id, distance in origin_dict.items():
                    inverse_graph[destination_id][origin_id] = distance
            self._inverse_graph = inverse_graph

    def _connected_check(self, origin_id: int = 0) -> bool:
        """
        Function:

        - Return True if this graph is fully connected and False if it is not

        Optional Arguments:

        - `origin_id`
            - Type: int
            - What: The id of the origin node from which to start the connectivity check
            - Default: 0
        """
        self._ensure_inverse_graph()

        # Every node reaches the origin and is reached from it when a traversal
        # of the graph and a traversal of its inverse both visit every node
        for searched_graph in (self._graph, self._inverse_graph):
            visited = [False] * len(searched_graph)
            visited[origin_id] = True
            open_leaves = [origin_id]
            while open_leaves:
                current_id = open_leaves.pop()
                for connected_id in searched_graph[current_id]:
                    if not visited[connected_id]:
                        visited[connected_id] = True
                        open_leaves.append(connected_id)
            if not all(visited):
                return False
        return True

    def _symmetric_check(self) -> bool:
        """
        Function:

        - Return True if this graph is symmetric and False if it is not
            - A graph is symmetric if for every edge from node A to node B, there is an edge from node B to node A with the same distance
        """
        graph = self._graph
        for origin_id, origin_dict in enumerate(graph):
            for destination_id, distance in origin_dict.items():
                if distance != graph[destination_id].get(origin_id, None):
                    return False
        return True

    def validate(
        self,
        check_symmetry: bool = True,
        check_connected: bool = True,
    ) -> None:
        """
        Function:

        - Validate that this graph object is properly formatted

        Optional Arguments:

        - `check_symmetry`
            - Type: bool
            - What: Whether to check that the graph is symmetric
            - Default: True
        - `check_connected`
            - Type: bool
            - What: Whether to check that the graph is fully connected
            - Default: True

        Raises:

        - `TypeError`: The graph is not a list of dictionaries, a destination id is not an integer, or a distance is not a number
        - `ValueError`: The graph is empty, a destination id is not in the graph, a distance is negative or NaN, or the graph is not symmetric
        - `RuntimeError`: The graph is not fully connected
        """
        graph = self._graph
        if not isinstance(graph, list):
            raise TypeError("Your graph must be a list")
        len_graph = len(graph)
        if len_graph == 0:
            raise ValueError(
                "The provided graph must contain at least one node"
            )
        for origin_id, origin_dict in enumerate(graph):
            if not isinstance(origin_dict, dict):
                raise TypeError(
                    f"Your graph must be a list of dictionaries but the value for origin {origin_id} is not a dictionary"
                )
            for destination_id, distance in origin_dict.items():
                check_node_id(
                    destination_id,
                    len_graph,
                    f"Destination node of graph[{origin_id}]",
                )
                check_number(distance, f"Distance of graph[{origin_id}]")
                if distance < 0:
                    raise ValueError(
                        f"Distances must be non-negative, but graph[{origin_id}] contains a negative distance"
                    )

        if check_symmetry:
            if not self._symmetric_check():
                raise ValueError("The provided graph is not symmetric")
        if check_connected:
            if not self._connected_check():
                raise RuntimeError("The provided graph is not fully connected")

    def reset_cache(self) -> None:
        """
        Function:

        - Reset the cached shortest path trees
            - This is useful if the graph has been modified and the cached shortest path trees are no longer valid
        """
        self._cache = [0] * len(self._graph)

    def get_cache(self) -> list[dict | None]:
        """
        Function:

        - Get the cached shortest path trees
            - This is useful for saving the cache to disk or for inspecting the cache

        Returns:

        - A list of cached shortest path trees, where each tree is represented as a dictionary
            - If a tree is not cached for a specific node, the corresponding entry in the list will be 0
            - The trees are copies: a change of a tree does not change the cache
        """
        return [
            copy_tree_to_arrays(**tree) if isinstance(tree, dict) else 0
            for tree in self._cache
        ]

    def set_cache(self, new_cache: list[dict | Literal[0]]) -> None:
        """
        Function:

        - Set the cached shortest path trees
            - This is useful for loading a cache from disk or for manually setting the cache

        Required Arguments:

        - `new_cache`:
            - Type: list[dict | None]
            - What: A list of cached shortest path trees, where each tree is represented as a dictionary
                - If a tree is not cached for a specific node, the corresponding entry in the list should be 0

        Raises:

        - `TypeError`: The cache is not a list
        - `ValueError`: The cache does not have one entry per node of the graph, or a tree is not a tree of a graph with this count of nodes
        """
        if not isinstance(new_cache, list):
            raise TypeError("Cache must be a list")
        if len(new_cache) != len(self._graph):
            raise ValueError("Cache must be the same length as the graph")
        for tree in new_cache:
            if isinstance(tree, dict):
                check_tree(tree, len(self._graph))
        self._cache = [
            (
                copy_tree_to_arrays(
                    tree["origin_id"], tree["predecessors"], tree["weights"]
                )
                if isinstance(tree, dict)
                else 0
            )
            for tree in new_cache
        ]

    def get(self, node_id: int) -> dict[int, int | float]:
        """
        Function:

        - Get the adjacency dictionary for a specific node in the graph

        Required Arguments:

        - `node_id`:
            - Type: int
            - What: The id of the node to get the adjacency dictionary for

        Returns:

        - The adjacency dictionary for the specified node: the weight of each edge by the id of its destination node
        - Note: The pure-Python build returns the graph's own dictionary, with the weights as they were given; the C++ build returns a copy with float weights. Do not modify the result

        Raises:

        - ValueError if `node_id` is not the id of a node of the graph
        """
        return self._graph[check_node_id(node_id, len(self._graph), "Node")]


class GraphModifiers:
    # The number of calls of `add_node`, `add_edge`, `remove_node` and
    # `remove_edge` that changed the graph. A GeoGraph reads it to know that its
    # graph was edited. An assignment into `graph` does not change it.
    _edit_count = 0

    def _record_edit(self) -> None:
        """Count one more edit, and forget the inverse graph and the cached
        trees. Each edit method calls it after it changed the graph."""
        self._inverse_graph = None
        self._edit_count += 1
        self.reset_cache()

    def add_node(
        self,
        node_dict: dict[int, int | float] | None = None,
        symmetric: bool = False,
    ) -> int:
        """
        Function:

        - Add a node to the graph

        Optional Arguments:

        - `node_dict`:
            - Type: dict[int, int | float]
            - What: Edges leaving this node.
                - A dictionary where the keys are destination node ids and the values are the distances to those nodes
            - Default: An empty dictionary
        - `symmetric`:
            - Type: bool
            - What: Whether to add edges symmetrically (i.e., add edges from the new node to existing nodes and from existing nodes to the new node)
            - Default: False

        Returns:

        - The id of the newly added node

        Raises:

        - `TypeError`: A key of `node_dict` is not an integer, or a weight is not a number. The graph does not change
        - `ValueError`: A key of `node_dict` is not a node of the graph, or a weight is NaN. The graph does not change
        """
        node_dict = node_dict if node_dict is not None else dict()
        # Every edge is checked before the graph changes, so a wrong edge leaves it whole
        for destination_id, weight in node_dict.items():
            check_node_id(destination_id, len(self._graph), "Destination node")
            check_number(weight, "weight")
        # A copy: a later edit of the graph must not change the dict of the caller
        self._graph.append(dict(node_dict))
        new_node_id = len(self._graph) - 1
        if symmetric:
            for dest_id, distance in node_dict.items():
                self._graph[dest_id][new_node_id] = distance
        self._record_edit()
        return new_node_id

    def add_edge(
        self,
        origin_id: int,
        destination_id: int,
        weight: float,
        symmetric: bool = False,
    ) -> None:
        """
        Function:

        - Add an edge to the graph

        Required Arguments:

        - `origin_id`:
            - Type: int
            - What: The id of the origin node
        - `destination_id`:
            - Type: int
            - What: The id of the destination node
        - `weight`:
            - Type: int | float
            - What: The weight of the edge from the origin node to the destination node
        - `symmetric`:
            - Type: bool
            - What: Whether to add the edge symmetrically (i.e., add an edge from destination to origin as well)
            - Default: False

        Raises:

        - `TypeError`: A node id is not an integer, or the weight is not a number
        - `ValueError`: The origin id or the destination id is not in the graph, or the weight is NaN
        """
        origin_id = check_node_id(origin_id, len(self._graph), "Origin node")
        destination_id = check_node_id(
            destination_id, len(self._graph), "Destination node"
        )
        check_number(weight, "weight")
        if origin_id == destination_id:
            return
        self._graph[origin_id][destination_id] = weight
        if symmetric:
            self._graph[destination_id][origin_id] = weight
        self._record_edit()

    def remove_node(self) -> dict[int, int | float]:
        """
        Function:

        - Removes the last node from the graph

        Returns:

        - The dictionary of edges for this node that were removed from the graph

        Raises:

        - `RuntimeError`: The graph has no node
        """
        if len(self._graph) == 0:
            raise RuntimeError("Graph is empty, cannot remove node")
        node_id = len(self._graph) - 1
        for origin_dict in self._graph:
            if node_id in origin_dict:
                origin_dict.pop(node_id)
        removed_node = self._graph.pop()
        self._record_edit()
        return removed_node

    def remove_edge(
        self, origin_id: int, destination_id: int, symmetric: bool = False
    ) -> int | float | None:
        """
        Function:

        - Remove an edge from the graph

        Required Arguments:

        - `origin_id`:
            - Type: int
            - What: The id of the origin node
        - `destination_id`:
            - Type: int
            - What: The id of the destination node
        - `symmetric`:
            - Type: bool
            - What: Whether to remove the edge symmetrically (i.e., remove the edge from destination to origin as well)
            - Default: False

        Returns:

        - The distance of the removed edge from origin to destination, or None if the edge did not exist

        Raises:

        - `ValueError`: The origin id or the destination id is not in the graph
        """
        origin_id = check_node_id(origin_id, len(self._graph), "Origin node")
        destination_id = check_node_id(
            destination_id, len(self._graph), "Destination node"
        )
        reverse_weight = (
            self._graph[destination_id].pop(origin_id, None)
            if symmetric
            else None
        )
        res = self._graph[origin_id].pop(destination_id, None)
        # A removal of an edge that does not exist leaves the graph unchanged.
        if res is not None or reverse_weight is not None:
            self._record_edit()
        return res
