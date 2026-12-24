"""The named lists of classes of OpenStreetMap ways.

Each named list is a tuple of names of classes, for the argument `classes` of
`GeoGraph.load_from_osm` and of the OpenStreetMap pipelines. `+` joins two named
lists. A read accepts a name that is there twice.

The class of a road is its `highway` value. The class of a ferry is its `route`
value. A named list names ways. The travel profile of a read says which of these
ways are open (`scgraph.sources.osm.travel_profiles`). The quoted definitions come
from two pages of the OpenStreetMap wiki, `Key:highway` and
`Tag:highway=unclassified` (https://wiki.openstreetmap.org/wiki/Key:highway).
"""

from scgraph.network_model import edge_classes

# The motorways, with the links that join them to the other roads
MOTORWAYS = ("motorway", "motorway_link")
# The main roads between towns, with their links: motorway, trunk, primary,
# and secondary ("roads that often link towns"). The released multimodal
# networks keep these roads and the ferries by default.
MAIN_ROADS = (
    *MOTORWAYS,
    "trunk",
    "trunk_link",
    "primary",
    "primary_link",
    "secondary",
    "secondary_link",
)
# The roads between towns and villages, without the streets of the towns.
# Tertiary roads link "smaller towns and villages".
ROADS_BETWEEN_TOWNS = (*MAIN_ROADS, "tertiary", "tertiary_link")
# Every class of road and street for motor vehicles, without cycleways,
# footways or ferries. An `unclassified` road is one of "the least important
# through roads". A `residential` road gives "access to housing". On a
# `living_street`, "pedestrians have legal priority over cars".
ALL_ROADS = (
    *ROADS_BETWEEN_TOWNS,
    "unclassified",
    "residential",
    "living_street",
)
# The ways made for bicycles or for persons on foot, and the paths without a
# stated user. Give them with `ALL_ROADS` to keep streets, cycleways and
# footways without ferries.
BIKE_AND_FOOT_WAYS = ("cycleway", "footway", "pedestrian", "path", "steps")
# The ferries, and the shuttle trains that carry vehicles as in the Channel Tunnel.
# The travel profile of the read says which are open. Their `route` values are
# their classes. Give them together with classes of roads: a ferry joins two road
# nodes.
FERRIES = edge_classes.FERRIES
# Every class of railway line: high-speed, main, branch and other lines.
# No class holds yards, sidings and spurs (`select_rail`). One read keeps roads
# and ferries, or railway lines.
RAILWAY_LINES = ("rail_highspeed", "rail_main", "rail_branch", "rail_other")
