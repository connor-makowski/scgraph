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

# The motorways, with the links that join them to the other roads
MOTORWAYS = ("motorway", "motorway_link")
# The roads between large towns, with their links
MAIN_ROADS = (*MOTORWAYS, "trunk", "trunk_link", "primary", "primary_link")
# The roads that "often link towns" (secondary) and the roads that link
# "smaller towns and villages" (tertiary), with their links
_SECONDARY_ROADS = ("secondary", "secondary_link")
_REGIONAL_ROADS = (*_SECONDARY_ROADS, "tertiary", "tertiary_link")
# For a trip between two towns, without the streets of the towns
ROADS_BETWEEN_TOWNS = MAIN_ROADS + _REGIONAL_ROADS
# The streets of a town. An `unclassified` road is one of "the least important
# through roads". A `residential` road gives "access to housing". On a
# `living_street`, "pedestrians have legal priority over cars".
_LOCAL_STREETS = ("unclassified", "residential", "living_street")
# Every class of road and street for motor vehicles, without cycleways,
# footways or ferries
ALL_ROADS = ROADS_BETWEEN_TOWNS + _LOCAL_STREETS
# The ways made for bicycles or for persons on foot, and the paths without a
# stated user. Give them with `ALL_ROADS` to keep streets, cycleways and
# footways without ferries.
BIKE_AND_FOOT_WAYS = ("cycleway", "footway", "pedestrian", "path", "steps")
# The ferries, and the shuttle trains that carry vehicles as in the Channel Tunnel.
# The travel profile of the read says which are open. Their `route` values are
# their classes. Give them together with classes of roads: a ferry joins two road
# nodes.
FERRIES = ("ferry", "shuttle_train")
# Every class of railway line: high-speed, main, branch and other lines.
# No class holds yards, sidings and spurs (`select_rail`). One read keeps roads
# and ferries, or railway lines.
RAILWAY_LINES = ("rail_highspeed", "rail_main", "rail_branch", "rail_other")
