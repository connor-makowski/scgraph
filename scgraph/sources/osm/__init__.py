"""The code that loads OpenStreetMap files, with the rules that choose the ways of the
network.

An OpenStreetMap file holds nodes, ways and relations. A way is a line of nodes, such
as a road, a railway line or a river. A relation links other objects, such as the ways
that meet at a junction with a turn restriction. Each object has tags, which are pairs
of a key and a value.

The package exports the named lists of classes, for the argument `classes` of
`GeoGraph.load_from_osm`. It also exports `TRAVEL_PROFILE_TABLE`, the table of the
travel profiles of `travel_profiles`, which the arguments `travel_profiles` and
`travel_profile_rules` of `GeoGraph.load_from_osm` use. Example:
`from scgraph.sources.osm import MAIN_ROADS, FERRIES`.
"""

from scgraph.sources.osm.classes import (
    CYCLEWAYS,
    FERRIES,
    FOOTWAYS,
    LOCAL_STREETS,
    MAIN_RAILWAY_LINES,
    MAIN_ROADS,
    MOTORWAYS,
    RAILWAY_LINES,
    REGIONAL_ROADS,
    ROADS_AND_PATHS,
    ROADS_BETWEEN_TOWNS,
    SECONDARY_ROADS,
)
from scgraph.sources.osm.travel_profiles import TRAVEL_PROFILE_TABLE

# The network model owns the `highway` values, because they give a class its edge
# mode
from scgraph.network_model.edge_classes import HIGHWAY_VALUES

__all__ = [
    "CYCLEWAYS",
    "FERRIES",
    "FOOTWAYS",
    "HIGHWAY_VALUES",
    "LOCAL_STREETS",
    "MAIN_RAILWAY_LINES",
    "MAIN_ROADS",
    "MOTORWAYS",
    "RAILWAY_LINES",
    "REGIONAL_ROADS",
    "ROADS_AND_PATHS",
    "ROADS_BETWEEN_TOWNS",
    "SECONDARY_ROADS",
    "TRAVEL_PROFILE_TABLE",
]
