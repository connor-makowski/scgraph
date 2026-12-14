"""The checks of the arguments of the public functions.

This module is internal.
"""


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
