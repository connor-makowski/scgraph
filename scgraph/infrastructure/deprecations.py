"""The warning of a deprecated name, such as a function or a value.

The warning says what to use in its place: by default, the logging module, which
replaces the former printing. This module is internal.
"""

import warnings


def warn_deprecated(
    name: str,
    stacklevel: int = 3,
    instead: str = "scgraph reports its messages through the logging module "
    "(guides/routing.md, section Logging)",
) -> None:
    """
    Warns that a name is deprecated.

    - `name`: the deprecated name, as the message writes it
    - `stacklevel`: the default points the warning at the caller of the function that
      calls this one
    - `instead`: the sentence that says what to use in its place
    """
    warnings.warn(
        f"{name} is deprecated. {instead}",
        DeprecationWarning,
        stacklevel=stacklevel,
    )
