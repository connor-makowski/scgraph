"""Shortest paths on geographic and supply chain networks.

The README of the project is the entry page of this package. It is at
https://github.com/connor-makowski/scgraph#readme. The documentation site shows it
on this page: pdoc reads the line below and puts the README in its place. Each guide
of the folder `guides/` has a page of its own on the site.

.. include:: ../README.md
"""

import logging

from scgraph.search.errors import NegativeCycleError, PathNotFoundError
from scgraph.search.graph_reducer import algorithm

try:
    from scgraph.cpp import Graph, CHGraph, TNRGraph

    # Assign python methods to the cpp graph class
    Graph.algorithm = staticmethod(algorithm)
except ImportError:
    # The message goes through logging, not through warnings.warn. A warning is
    # for what the caller can avoid, and a user of PyPy cannot avoid the
    # pure-Python build.
    # This line runs before the NullHandler of the end of this module is added.
    # So with no logging setup, Python prints the message on the standard error.
    logging.getLogger(__name__).warning(
        "scgraph runs without its C++ extension. Searches and reduce() take "
        "more time. The section Installation of the README tells how to get "
        "the extension. To hide this message, call "
        'logging.getLogger("scgraph").setLevel(logging.ERROR) before the '
        "import of scgraph."
    )
    from scgraph.search.graph import Graph
    from scgraph.search.contraction_hierarchies import CHGraph
    from scgraph.search.transit_node_routing import TNRGraph

from scgraph.geographs.geograph import GeoGraph
from scgraph.search.grid import GridGraph

# Both builds run `bmssp` with the library bmsspy: the C++ extension has no
# search of its own for it. The pure-Python `Graph` already has this method.
from scgraph.search.bmssp_search import bmssp as _bmssp

Graph.bmssp = _bmssp

# The public names of the package (README, *Public API*)
__all__ = [
    "CHGraph",
    "GeoGraph",
    "Graph",
    "GridGraph",
    "NegativeCycleError",
    "PathNotFoundError",
    "TNRGraph",
]

# Messages go through logging; the application decides what is shown (Python Logging HOWTO)
logging.getLogger(__name__).addHandler(logging.NullHandler())
