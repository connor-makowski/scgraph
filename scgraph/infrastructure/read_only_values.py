"""A list and a dict that refuse every change: `ReadOnlyList` and `ReadOnlyDict`.

This module is internal. A geograph and a graph use them for the values that they share
with the caller, such as the rows of `travel_profile_table`. With a plain dict, a change
of a row by the caller would change the table of the geograph.

Each class is a subclass, so a value is equal to the plain list or dict with the same
items, and `json` writes it. The protection covers one level: an item that is a plain
list can still change.
"""

from collections.abc import Iterable, Mapping
from typing import NoReturn


def refuse_change(self, *_args: object, **_kwargs: object) -> NoReturn:
    """Raise the error of a change. A class uses it as each method that changes a
    list or a dict. Its attribute `_how_to_change` replaces the advice of the
    message."""
    plain_type = "dict" if isinstance(self, dict) else "list"
    advice = getattr(
        self, "_how_to_change", f"Change a copy of it: {plain_type}(value)"
    )
    raise TypeError(
        f"This {plain_type} is read-only, because a graph or a geograph uses it. "
        f"{advice}"
    )


class ReadOnlyList(list):
    """A list that refuses every change."""

    __slots__ = ()

    __setitem__ = __delitem__ = __iadd__ = __imul__ = refuse_change
    append = extend = insert = remove = pop = clear = refuse_change
    sort = reverse = refuse_change

    def __reduce__(self) -> tuple:
        # The default pickle of a list subclass calls `extend`
        return ReadOnlyList, (list(self),)


class ReadOnlyDict(dict):
    """A dict that refuses every change."""

    __slots__ = ()

    __setitem__ = __delitem__ = __ior__ = refuse_change
    update = setdefault = pop = popitem = clear = refuse_change

    def __reduce__(self) -> tuple:
        # The default pickle of a dict subclass sets each item
        return ReadOnlyDict, (dict(self),)


def build_read_only_table(rows: Iterable[Mapping]) -> ReadOnlyList:
    """Return a table, a list of rows, that refuses every change, also in its rows."""
    return ReadOnlyList(map(ReadOnlyDict, rows))
