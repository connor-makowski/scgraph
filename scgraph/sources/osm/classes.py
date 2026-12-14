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

# The first group names the ways by what they are.

# The motorways, with the links that join them to the other roads
MOTORWAYS = ("motorway", "motorway_link")
# The roads between large towns, with their links: the roads of the released networks
MAIN_ROADS = (*MOTORWAYS, "trunk", "trunk_link", "primary", "primary_link")
# The roads that "often link towns" (secondary) and "smaller towns and villages"
# (tertiary), with their links
REGIONAL_ROADS = ("secondary", "secondary_link", "tertiary", "tertiary_link")
# The streets of a town. An `unclassified` road is one of "the least important
# through roads". A `residential` road gives "access to housing". On a
# `living_street`, "pedestrians have legal priority over cars".
LOCAL_STREETS = ("unclassified", "residential", "living_street")
# The ways made for bicycles
CYCLEWAYS = ("cycleway",)
# The ways made for persons on foot, and the paths without a stated user
FOOTWAYS = ("footway", "pedestrian", "path", "steps")
# The ferries, and the shuttle trains that carry vehicles as in the Channel Tunnel.
# The travel profile of the read says which are open. Their `route` values are
# their classes. Give them together with classes of roads: a ferry joins two road
# nodes.
FERRIES = ("ferry", "shuttle_train")
# The high-speed lines and the main lines. One read keeps roads and ferries, or
# railway lines.
MAIN_RAILWAY_LINES = ("rail_highspeed", "rail_main")
# Every railway line: the branch lines and the other lines too
RAILWAY_LINES = (*MAIN_RAILWAY_LINES, "rail_branch", "rail_other")

# The second group names the roads and the paths of one scale. None of its named
# lists holds the ferries.

# For a trip between two towns, without the streets of the towns
ROADS_BETWEEN_TOWNS = MAIN_ROADS + REGIONAL_ROADS
# Every class of road, street, cycleway and footway that one traffic or another may
# use. A travel profile keeps the classes that are open to it. A read that names no
# classes keeps these classes and the ferries.
ROADS_AND_PATHS = ROADS_BETWEEN_TOWNS + LOCAL_STREETS + CYCLEWAYS + FOOTWAYS

# The `highway` values of a way that the OpenStreetMap wiki gives for a road or a
# path (https://wiki.openstreetmap.org/wiki/Key:highway). Each one is the name of a
# class of roads. The values `proposed` and `construction` are roads that are planned
# or being built. Another name is most often a typing mistake, so a read refuses it.
HIGHWAY_VALUES = set(ROADS_AND_PATHS) | {
    "service",
    "track",
    "bus_guideway",
    "escape",
    "raceway",
    "road",
    "busway",
    "bridleway",
    "corridor",
    "via_ferrata",
    "proposed",
    "construction",
}
