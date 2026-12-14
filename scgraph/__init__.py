"""Shortest paths on geographic and supply chain networks.

The README of the project is the entry page of this package. It is at
https://github.com/connor-makowski/scgraph#readme. The documentation site shows it
on this page: pdoc reads the line below and puts the README in its place. Each guide
of the folder `guides/` has a page of its own on the site.

.. include:: ../README.md
"""

import logging

from scgraph.search.errors import NegativeCycleError, PathNotFoundError
from scgraph.search.graph_backend import Graph, CHGraph, TNRGraph
from scgraph.geographs.geograph import GeoGraph
from scgraph.search.grid import GridGraph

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
