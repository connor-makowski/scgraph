"""The checks of the arguments of the public functions.

This module is internal.
"""

from collections.abc import Sequence


def check_is_not_string(names: object, argument: str) -> None:
    """Refuse a string where a list of names is expected: a loop over a string
    would read its characters, and `"road"` would name the four node modes
    `r`, `o`, `a` and `d`.

    Args:
        names: The value of the argument.
        argument: The name of the argument, for the message of the error.

    Raises:
        TypeError: `names` is a string.
    """
    if isinstance(names, str):
        raise TypeError(
            f"{argument} must be a list of names, not the string {names!r}"
        )


def check_is_bool(value: object, argument: str) -> None:
    """Refuse a flag that is not True or False. A flag such as `lazy` that gets
    `"no"` or `0` would read as a choice that the caller did not make.

    Args:
        value: The value of the argument.
        argument: The name of the argument, for the message of the error.

    Raises:
        TypeError: `value` is not a bool.
    """
    if not isinstance(value, bool):
        raise TypeError(f"{argument} must be a bool, not {value!r}")


def check_has_one_row_for_each_node(graph: list, nodes: Sequence) -> None:
    """Refuse a graph and nodes of two different networks: the id of a node is its
    place in both lists.

    Args:
        graph: The edges, one dict for each origin node.
        nodes: The points of the nodes.

    Raises:
        ValueError: `graph` and `nodes` do not have the same length.
    """
    if len(graph) != len(nodes):
        raise ValueError(
            f"graph must have one row for each node: it has {len(graph)} rows for "
            f"{len(nodes)} nodes"
        )
