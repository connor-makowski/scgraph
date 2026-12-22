"""A list and a dict that refuse every change: `ReadOnlyList` and `ReadOnlyDict`.

This module is internal. A geograph and a graph use them for the values that they share
with the caller, such as the points of `nodes`. A route gives these points without a
copy. With a plain list, a change of the route would move the nodes of the network.

Each class is a subclass, so a value is equal to the plain list or dict with the same
items, and `json` writes it. A tuple is not equal to such a list. The protection covers
one level: an item that is a plain list can still change.
"""

from collections.abc import Iterable, Mapping
from typing import NoReturn


def _refuse_change(self, *_args: object, **_kwargs: object) -> NoReturn:
    plain_type = "list" if isinstance(self, list) else "dict"
    raise TypeError(
        f"This {plain_type} is read-only, because a graph or a geograph uses it. "
        f"Change a copy of it: {plain_type}(value)"
    )


class ReadOnlyList(list):
    """A list that refuses every change."""

    __slots__ = ()

    __setitem__ = __delitem__ = __iadd__ = __imul__ = _refuse_change
    append = extend = insert = remove = pop = clear = _refuse_change
    sort = reverse = _refuse_change

    def __reduce__(self) -> tuple:
        # The default pickle of a list subclass calls `extend`
        return ReadOnlyList, (list(self),)


class ReadOnlyDict(dict):
    """A dict that refuses every change."""

    __slots__ = ()

    __setitem__ = __delitem__ = __ior__ = _refuse_change
    update = setdefault = pop = popitem = clear = _refuse_change

    def __reduce__(self) -> tuple:
        # The default pickle of a dict subclass sets each item
        return ReadOnlyDict, (dict(self),)


def build_read_only_table(rows: Iterable[Mapping]) -> ReadOnlyList:
    """Return a table, a list of rows, that refuses every change, also in its rows."""
    return ReadOnlyList(map(ReadOnlyDict, rows))
