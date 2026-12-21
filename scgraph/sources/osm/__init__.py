"""The code that loads OpenStreetMap files, with the rules that choose the ways of the
network.

An OpenStreetMap file holds nodes, ways and relations. A way is a line of nodes, such
as a road, a railway line or a river. A relation links other objects, such as the ways
that meet at a junction with a turn restriction. Each object has tags, which are pairs
of a key and a value.

The package exports the named lists of classes for the argument `classes` of
`GeoGraph.load_from_osm` and of the OpenStreetMap pipelines. Example:
`from scgraph.sources.osm import MAIN_ROADS, FERRIES`.
"""

from scgraph.sources.osm.classes import (
    ALL_ROADS,
    BIKE_AND_FOOT_WAYS,
    FERRIES,
    MAIN_ROADS,
    MOTORWAYS,
    RAILWAY_LINES,
    ROADS_BETWEEN_TOWNS,
)

__all__ = [
    "ALL_ROADS",
    "BIKE_AND_FOOT_WAYS",
    "FERRIES",
    "MAIN_ROADS",
    "MOTORWAYS",
    "RAILWAY_LINES",
    "ROADS_BETWEEN_TOWNS",
]
