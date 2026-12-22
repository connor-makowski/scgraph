"""The lock of the structures that a query builds: `BuildLock` and `run_under_build_lock`.

This module is internal. A graph and a geograph build some structures at the first query
that needs them, such as the reduction. Two threads can send this query at the same time.
The first thread takes the lock and builds the structure. The second thread waits, then
finds the structure.
"""

import threading
from collections.abc import Callable
from functools import wraps


class BuildLock:
    """A lock for the builds of one object. One thread can take it several times.

    Python cannot copy or pickle a lock. A copy of the object must have a lock of its
    own, so a copy of a `BuildLock` is a new lock that no thread holds.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def __enter__(self) -> None:
        self._lock.acquire()

    def __exit__(self, *exception_details: object) -> None:
        self._lock.release()

    def __reduce__(self) -> tuple:
        return BuildLock, ()


def run_under_build_lock(method: Callable) -> Callable:
    """Return the method with a lock around each call: `_build_lock`, the `BuildLock` of
    its object."""

    @wraps(method)
    def run(self, *args, **kwargs):
        # The lock of Python itself: each query passes here, and the two methods of
        # `BuildLock` would add time to it
        with self._build_lock._lock:
            return method(self, *args, **kwargs)

    return run
