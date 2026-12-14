"""The backend of the graph classes: the C++ extension when it is built, pure Python
otherwise.

This module chooses `Graph`, `CHGraph` and `TNRGraph` once, at its first import. With the
C++ extension, the three classes come from `scgraph.cpp`. Without it, they come from
`scgraph.search.graph`, `scgraph.search.contraction_hierarchies` and
`scgraph.search.transit_node_routing`. A module that needs one of these classes imports it
from here, and so has no branch on the build. `has_cpp` tells which backend is in use.

`scgraph` imports the three classes from this module and exports them.
"""

import logging

from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.search.bmssp_search import bmssp as _bmssp
from scgraph.search.graph_reducer import algorithm

__all__ = ["CHGraph", "Graph", "TNRGraph", "cpp_check", "has_cpp"]

logger = logging.getLogger(__name__)

try:
    from scgraph.cpp import Graph, CHGraph, TNRGraph

    # Assign python methods to the cpp graph class
    Graph.algorithm = staticmethod(algorithm)
except ImportError:
    # The message goes through logging, not through warnings.warn. A warning is
    # for what the caller can avoid, and a user of PyPy cannot avoid the
    # pure-Python build.
    # This line runs before the NullHandler of `scgraph` is added. So with no
    # logging setup, Python prints the message on the standard error.
    logger.warning(
        "scgraph runs without its C++ extension. Searches and "
        "create_reduction() take more time. The section Installation of the README tells how to get "
        "the extension. To hide this message, call "
        'logging.getLogger("scgraph").setLevel(logging.ERROR) before the '
        "import of scgraph."
    )
    from scgraph.search.graph import Graph
    from scgraph.search.contraction_hierarchies import CHGraph
    from scgraph.search.transit_node_routing import TNRGraph

# Both builds run `bmssp` with the library bmsspy: the C++ extension has no
# search of its own for it. The pure-Python `Graph` already has this method.
Graph.bmssp = _bmssp


def has_cpp() -> bool:
    """Return whether the C++ extension is built."""
    try:
        from scgraph.cpp import Graph  # noqa: F401 (the import is the check)

        return True
    except ImportError:
        return False


def cpp_check() -> None:
    """
    Deprecated. Logs at INFO which build is installed. `has_cpp()` gives the same
    answer as a boolean.
    """
    warn_deprecated(
        "scgraph.utils.cpp_check",
        instead="scgraph.utils.has_cpp() gives the same answer as a boolean",
    )
    if has_cpp():
        logger.info("Using C++ & Python implementation of SCGraph.")
    else:
        logger.info("Using Pure Python implementation of SCGraph.")
