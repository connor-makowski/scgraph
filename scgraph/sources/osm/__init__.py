"""The reader of OpenStreetMap files, with the rules that choose the ways of a read.

The package exports the named lists of classes of `classes` and the table of the
travel profiles of `travel_profiles`, for the arguments `classes`,
`travel_profile` and `travel_profile_rules` of `GeoGraph.load_from_osm`. Example:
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
    "TRAVEL_PROFILE_TABLE",
]
