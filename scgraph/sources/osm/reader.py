"""Read the ways of an OpenStreetMap file and cut them into pieces, for
`GeoGraph.load_from_osm` and for the OpenStreetMap pipelines.

`build_way_pieces` calls `locate_ways`, then cuts the ways into pieces.
`read_network_arrays` reads a file into the arrays of a network, for
`GeoGraph.load_from_osm` and for the pipeline `osm_extract_ways`.

The module needs the optional dependency `osmium` (`pip install scgraph[osm]`). It
imports `osmium` only when it reads a file.

WHAT IT ANSWERS

`locate_ways` gives the ways of a file that select functions keep, each with the
positions of its nodes. A select function takes the tags of a way. It returns
the direction of the way: 1 (one way, in the order of its nodes), -1 (one way, against
that order) or 0 (both ways). It returns None to exclude the way. In place of the
direction, it may return a pair: the direction and the name of the class of the way.
The way filters of `scgraph.sources.osm.way_filter.build_way_filter` return a
`WaySelection` with the access of the way in each direction, which each piece of the
way keeps.

A pipeline gives its select functions as `{node mode: {kind: select}}`. A node mode is
the kind of place where a node is, such as `road` or `rail`. The ways of one node mode
are cut and joined together: their nodes get this node mode. A node mode has one select
function for each kind of way. `load_from_osm` gives one select function for its
ways, and one for its ferries.

`build_way_pieces` gives the pieces of the kept ways
(`scgraph.network_assembly.polylines.PieceArrays`). It takes the select functions of the
ferries in their own argument, `ferry_selects`. It does not cut a ferry by length, and
attaches it to the nodes of its node mode.

A select function may return the direction with the class of the way (docstring of
`scgraph.pipelines`, *The classes*). Example: for a one-way trunk road, the way filter
of `scgraph.sources.osm.way_filter.build_way_filter` returns `(1, "trunk")`. That
function builds the select functions of `load_from_osm` and of the pipelines, from
the names of some classes and a travel profile.

HOW A FILE IS READ

An OpenStreetMap file lists the nodes, then the ways. A way lists the ids of its
nodes, not their positions. So `locate_ways` reads the file in three passes:

1. It reads the ways. It notes the ids of the nodes of the kept ways. In the ways of
   each node mode, a node met a second time is a junction of that node mode.
2. It reads the nodes, and stores the position of each noted node.
3. It reads the ways again, and gives each kept way with the positions of its nodes.

Passes 2 and 3 give osmium the noted ids in parts, so that the memory follows the count
of these ids, not the size of the file (`scgraph.sources.osm.id_filter`).

These three passes are one read of the file.

`cut_polylines` then cuts each way into pieces: at each junction of its node mode, and
at the first point where a piece reaches `max_km_between_nodes`.

Example: two roads share node 7, and no other node. Pass 1 meets node 7 twice, so node
7 is a junction, and each road is cut there.

HOW A TURN RESTRICTION IS READ

A "turn restriction" says which turn a driver may not make at a junction, or the only
turn that the driver may make. OpenStreetMap stores it as a relation with the tag
`type=restriction`. Its members have three roles:

- `from`: the way by which the driver arrives;
- `via`: the node where the driver turns, or one or more ways that the driver follows
  between the `from` way and the `to` way;
- `to`: the way by which the driver leaves.

Its tag `restriction` gives its kind. A value that starts with `no_`, such as
`no_left_turn`, forbids the turn from the `from` way to the `to` way. A value that
starts with `only_`, such as `only_straight_on`, forbids every other turn from the
`from` way.

`read_turn_restrictions` reads the turn restrictions of the travel profiles of a
table. The tag `except` of a relation lists the kinds of traffic that may make the
turn, with `;` between them. A tag such as `restriction:hgv` gives the kind of the
relation for one kind of traffic. Rule 4 of `scgraph.sources.osm.travel_profiles`
gives the kind of a relation for a profile. A turn restriction holds the bits of the
travel profiles that it applies to, as an access: its `closed_access`.

`read_turn_restrictions` reads a relation for a profile when all of these are true:

1. Its kind for the profile starts with `no_` or `only_`. So a relation that holds
   for some hours only (`restriction:conditional`) is not read.
2. Its tag `except` does not name an access tag key of the profile, such as
   `motorcar` for a car. Example: `except=psv; motorcar` excepts buses and cars, so
   the relation is not read for a car.
3. It has one `from` way, one `to` way, and one `via` node or some `via` ways.

Example: a relation with `restriction=no_left_turn` has the way 10 as `from`, the
node 3 as `via` and the way 11 as `to`. With the rows car and foot, it is read as
`TurnRestriction(is_only=False, from_way_id=10, via_node_id=3, via_way_ids=[],
to_way_id=11, closed_access=0b01)`: a person on foot does not follow it. A relation
whose kind starts with `no_` for one profile and with `only_` for another gives two
turn restrictions.

A turn restriction names its ways by their ids. `list_forbidden_turns` finds the
edges of these ways in a graph, and gives each turn restriction as forbidden turns. A
"forbidden turn" is a list of node ids that no route of some travel profiles may
follow in this order. Each forbidden turn gets the `closed_access` of its turn
restrictions.
`scgraph/network_model/turn_restrictions.py` explains what a build does with a forbidden turn.

The graph is a dict of arrays, as `assembly.build_graph_from_pieces` returns
it. `edge_way_ids` gives the id of the way of each edge, and `external_node_ids`
gives the OpenStreetMap id of each node. A way is cut at each junction, and at some
other nodes when it is long. So a way is one edge or more, one after the other.

A forbidden turn is built in four steps:

1. The "turn nodes" are the nodes where the driver turns. With a `via` node, it is
   this node alone. With `via` ways, they are the nodes of these ways, from the node
   where the driver leaves the `from` way to the node where the driver enters the
   `to` way.
2. The "node before the turn" is the origin of the edge of the `from` way that ends
   at the first turn node.
3. The "node after the turn" is the destination of the edge of the `to` way that
   leaves the last turn node.
4. The forbidden turn is the node before the turn, the turn nodes, then the node
   after the turn.

Example: the way 10 goes through the nodes 1, 2 and 3 of OpenStreetMap, and the way 11
goes from node 3 to node 4. Node 2 is a shape point, so the graph has the nodes 1, 3
and 4. A relation forbids the turn from the way 10 to the way 11 at node 3. The turn
node is node 3. The node before the turn is node 1: the edge from node 1 to node 3 is
the edge of the way 10 that ends at node 3. The node after the turn is node 4. The
forbidden turn is the nodes 1, 3 and 4, given by their ids in the graph.

An `only_` restriction gives one forbidden turn for each other edge that leaves the
last turn node. In the example, with `only_left_turn` and one more edge from node 3
to a node 5, the forbidden turn is the nodes 1, 3 and 5.

A relation with the same way as `from` and as `to`, and a `via` node, forbids a
U-turn at this node: the driver arrives along the way and may not go back along it.
Each edge of the way that ends at the `via` node gives one forbidden turn: back to
the node that the edge comes from. Example: the two-way way 10 goes through the
nodes 1, 3 and 6, and the `via` node is node 3. The forbidden turns are the nodes
1, 3, 1 and the nodes 6, 3, 6. A one-way way has no edge back, so no route can make
its forbidden turn. A driver may still go straight on along the way.

A turn restriction gives no forbidden turn in these cases:

- The graph does not have one of its edges. Example: the graph does not keep the `to`
  way, or the `from` way is a one-way street that leaves the `via` node.
- A step above has two answers or more. Example: the `via` node is in the middle of
  the `from` way, so two edges of this way end there.
- Its `via` ways do not follow each other. The `from` way and the first `via` way
  meet at one node only. From there, each `via` way is followed edge after edge to
  its other end, where the next `via` way or the `to` way leaves.
- It is an `only_` restriction with the same way as `from` and as `to`.

When the read keeps the local streets, `list_forbidden_turns` also forbids the U-turns
in the middle of the streets that leave a junction with a forbidden turn
(`forbid_u_turns_in_streets`). The class `residential` among the classes of the read
says that it keeps them. In a network of main roads, the next junction can be many km
away. A real car turns back before it, in a side street that the network does not
hold. So a route in such a network may turn back at any node. The same holds for a
read with a way filter of the caller, because scgraph does not know what it keeps.

HOW THE WAYS OF TWO NODE MODES ARE KEPT SEPARATE

One read is used for every node mode. Each node mode has its own junctions and its own
pieces. So a piece of a road is never joined to a piece of a railway.

Example: a road and a railway share node 9, at a level crossing. Pass 1 meets node 9
once in the ways of `road` and once in the ways of `rail`. Node 9 is a junction of
neither node mode, and neither way is cut there.

Example: a way with the tags `railway=rail` and `route=shuttle_train` is a railway and
a ferry, so both node modes keep it. In the ways of each node mode, pass 1 meets
each node of this way once. No node of the way is a junction for that reason. With one
set of met nodes for the two node modes, pass 1 would meet the way twice: each of its
nodes would be a junction, and the way would be cut at every node.
"""

import gc
import logging
import math
import os
from array import array
from collections.abc import Callable, Container, Iterable, Iterator, Sequence
from typing import NamedTuple
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from types import ModuleType

from scgraph.geometry.coordinates import decode_coordinate
from scgraph.network_assembly import assembly
from scgraph.network_model.edge_classes import CLASS_IDS, build_class_table
from scgraph.network_model.network_file import NO_CLASS_ID, check_class_count
from scgraph.network_model.node_modes import build_node_mode_table_from_classes
from scgraph.network_model.turn_restrictions import forbid_u_turns_in_streets
from scgraph.geometry.near_nodes import NearNodes
from scgraph.network_assembly.assembly import FIRST_BORDER_NODE_ID
from scgraph.sources.osm.region_cut import RegionCut
from scgraph.sources.osm.travel_profiles import (
    get_turn_restriction_kind,
    read_number_with_unit,
)
from scgraph.sources.osm.way_filter import (
    WaySelection,
    build_way_filter,
    resolve_classes,
    warn_of_closed_classes,
)
from scgraph.sources.osm.id_filter import (
    SortedIds,
    read_with_id_filter,
    sort_ids,
)
from scgraph.network_assembly.polylines import (
    PieceArrays,
    cut_polylines,
)
from scgraph.infrastructure.step_logs import log_step

logger = logging.getLogger(__name__)


# The fields of a source record that give the credit of the data of OpenStreetMap and
# its license. The record of each source of OpenStreetMap in the header of a network
# file holds these three fields, after its name.
OPENSTREETMAP_CREDIT = {
    "credit": "© OpenStreetMap contributors",
    "license": "ODbL-1.0",
    "license_url": "https://www.openstreetmap.org/copyright",
}
# The km/h in each unit that the tag `maxspeed` can have. A number alone is in km/h:
# `maxspeed=50` is 50 km/h, and `maxspeed=30 mph` is 48.28 km/h.
_KM_PER_HOUR_IN_UNIT = {"": 1, "mph": 1.609344}
# The farthest that an end of a ferry may be from the road node that it joins, in km
FERRY_END_KM = 2


def require_osmium() -> ModuleType:
    """Return the module `osmium`. Raise an ImportError that says how to install it
    when it is missing."""
    try:
        import osmium
    except ImportError as error:
        raise ImportError(
            "Reading OSM files needs the optional dependency osmium: pip install scgraph[osm]"
        ) from error
    return osmium


@contextmanager
def _open_source(source, entities):
    # `source` is a path, an osmium input, or a source object. A source object gives
    # a new stream for each pass (see `locate_ways`).
    if not hasattr(source, "stream"):
        yield source
        return
    with source.stream(entities) as stream:
        yield require_osmium().io.File(f"/dev/fd/{stream.fileno()}", "pbf")


def _select_ways(osmium, source, selects, tag_keys, *filters, class_names=()):
    """Yield `(node mode, kind, selection, way)` for each way, once for each node
    mode that keeps it. In a node mode, a way goes to the first select function that
    keeps it, in the order of the dict. `selection` is the `WaySelection` that the
    select function gives, or that its direction or its pair (direction, class)
    gives. Its class is None or one of `class_names`.
    osmium drops the ways that have none of `tag_keys`, and the ways that `filters`
    refuse, before Python sees them.
    """
    with _open_source(source, osmium.osm.WAY) as file:
        ways = osmium.FileProcessor(file, osmium.osm.WAY)
        if tag_keys:
            ways = ways.with_filter(osmium.filter.KeyFilter(*tag_keys))
        for osmium_filter in filters:
            ways = ways.with_filter(osmium_filter)
        for way in ways:
            for mode, kinds in selects.items():
                for kind, select in kinds.items():
                    selected = select(way.tags)
                    if selected is None:
                        continue
                    # Only the way filters of scgraph give a `WaySelection`, so the
                    # function of a caller gives no access
                    selection = (
                        selected
                        if isinstance(selected, WaySelection)
                        else (
                            WaySelection(*selected)
                            if type(selected) is tuple and len(selected) == 2
                            else WaySelection(selected)
                        )
                    )
                    if (
                        type(selection.direction) is not int
                        or not -1 <= selection.direction <= 1
                        or selection.class_name not in (None, *class_names)
                    ):
                        raise ValueError(
                            f"select returned {selected!r}: 1, -1, 0, a pair "
                            "(direction, name of a class of the read) or None"
                        )
                    yield mode, kind, selection, way
                    break


def copy_ways_with_their_nodes(
    source: "str | os.PathLike | object",
    filename: str | os.PathLike,
    selects: Sequence[Callable],
    select_ferries: Callable,
    select_ways_to_ferries: Callable,
    tag_keys: tuple[str, ...],
) -> None:
    """Write an OpenStreetMap file that holds only some ways of `source`, with the nodes of these
    ways and the turn restrictions.

    The build of a network of all the streets reads each region of the world in turn
    (`scgraph.pipelines.osm_world_streets`). The file of the planet is too large to read once for
    each region. So this function reads it once, and writes the streets, the railways and the
    ferries into a file about five times smaller. A build of these ways gives the same network
    from the copy as from `source`.

    The planet has very many service ways, such as private drives and the lanes of car parks. The
    copy leaves them out, with one exception. A quay is the place of a port where a ship stops.
    Only service ways join some quays to their town, as in Devonport, in Tasmania. So the copy
    keeps the service ways that lead from a ferry to a street. `_find_ways_to_ferries` finds them
    among the ways of `select_ways_to_ferries`.

    The planet has more than ten billion nodes, so Python must not look at each of them. Python tests only the ways that have one of `tag_keys`. osmium, a library in C++,
    copies the nodes and the turn restrictions. The function keeps one bit for each possible node
    id, so its memory depends on the largest id, not on the count of the ways. For the planet, it
    takes about 4 GB.

    Args:
        source: The path of a sorted OSM file, or a source object, as `locate_ways` takes.
        filename: The path of the copy, which ends with `.osm.pbf`. The function also writes two
            temporary files beside it, because the nodes come before the ways in such a file.
        selects: The way filters of the roads and of the railways. The copy holds each way that
            one of them keeps.
        select_ferries: The way filter of the ferries. The copy holds all of them.
        select_ways_to_ferries: The way filter of the service ways. The copy holds only those
            that lead to a ferry.
        tag_keys: The tag keys of all these ways, as `locate_ways` takes.
    """
    osmium = require_osmium()
    # The names of the three kinds of objects of a file: NODE, WAY and RELATION
    kinds = osmium.osm
    ways_file = f"{filename}.ways.osm.pbf"
    service_ways_file = f"{filename}.service_ways.osm.pbf"
    # An `IdTracker` of osmium is a set of ids of nodes, of ways and of relations.
    # `ids_of_the_copy` holds the ids to write to the copy. `start_nodes` holds the nodes where a
    # way to a ferry can start
    ids_of_the_copy, start_nodes = osmium.IdTracker(), osmium.IdTracker()
    with (
        osmium.SimpleWriter(ways_file, overwrite=True) as writer,
        osmium.SimpleWriter(
            service_ways_file, overwrite=True
        ) as writer_of_service_ways,
    ):
        with _open_source(source, kinds.WAY) as file:
            for way in osmium.FileProcessor(file, kinds.WAY).with_filter(
                osmium.filter.KeyFilter(*tag_keys)
            ):
                is_ferry = select_ferries(way.tags) is not None
                if is_ferry:
                    start_nodes.add_references(way)
                if is_ferry or any(
                    select(way.tags) is not None for select in selects
                ):
                    ids_of_the_copy.add_way(way.id)
                    ids_of_the_copy.add_references(way)
                elif select_ways_to_ferries(way.tags) is not None:
                    writer_of_service_ways.add(way)
                else:
                    continue
                # The file `source` gives its ways in the order of their ids, and the copy must
                # keep this order. A service way cannot be added at its place later. So
                # `ways_file` gets all of them now. At the end, the filter `id_filter` leaves
                # out those that lead to no ferry
                writer.add(way)
        with _open_source(source, kinds.RELATION) as file:
            osmium.apply(
                osmium.io.Reader(file, kinds.RELATION),
                osmium.filter.TagFilter(("type", "restriction")),
                writer,
            )
    with log_step(logger, "find the ways to the ferries", {}) as counts:
        node_ids_of_ways_to_ferries = _find_ways_to_ferries(
            osmium, ways_file, service_ways_file, ids_of_the_copy, start_nodes
        )
        counts["ways"] = len(node_ids_of_ways_to_ferries)
    for way_id, node_ids in node_ids_of_ways_to_ferries.items():
        ids_of_the_copy.add_way(way_id)
        for node_id in node_ids:
            ids_of_the_copy.add_node(node_id)
    # Write the nodes, then the ways and the turn restrictions
    header = osmium.io.Header()
    header.set("sorting", "Type_then_ID")
    with osmium.SimpleWriter(
        str(filename), header=header, overwrite=True
    ) as writer:
        with _open_source(source, kinds.NODE) as file:
            osmium.apply(
                osmium.io.Reader(file, kinds.NODE),
                ids_of_the_copy.id_filter(),
                writer,
            )
        osmium.apply(
            osmium.io.Reader(ways_file),
            ids_of_the_copy.id_filter().enable_for(kinds.WAY),
            writer,
        )
    os.remove(ways_file)
    os.remove(service_ways_file)


def _find_ways_to_ferries(
    osmium, ways_file, service_ways_file, ids_of_the_copy, start_nodes
):
    """Return the service ways that lead from a ferry to a road, as `{way id: node ids}`.

    The caller puts the nodes of each ferry in `start_nodes`, and the search adds other nodes.
    All the nodes of a ferry count, and not only its two ends, because one ferry of OpenStreetMap
    can stop at several quays. `ids_of_the_copy` holds the ferries, the roads and the railways.
    They are in `ways_file`, with all the service ways. The file `service_ways_file` holds the
    service ways only, so it is faster to read.

    The search goes from one service way to the next by the nodes that they share. It never uses
    a distance. So it cannot join a quay to a road on the other side of the water.

    Example: a ferry ends at the node 1. The cars leave it by the ramp 1-2, which is a street in
    OpenStreetMap. The service ways 2-3 and 3-4 join this ramp to the street 4-5.

    | Step | What happens | Start nodes |
    |---|---|---|
    | | The caller gives the node of the ferry | 1 |
    | 1 | The street 1-2 touches the ferry. Add its nodes, to go on after the ramp | 1, 2 |
    | 2 | The service way 2-3 has the start node 2. Keep it, and add the node 3 | 1, 2, 3 |
    | 2 | The service way 3-4 has the start node 3. Keep it. The node 4 is on a street, so the search stops there | 1, 2, 3 |

    The result has the ways 2-3 and 3-4."""
    way_kind = osmium.osm.WAY
    way_ids_of_the_copy = ids_of_the_copy.way_ids()
    node_ids_of_the_copy = ids_of_the_copy.node_ids()
    # 1. Find each street that touches a ferry, such as the ramp of the example, and list its
    # nodes. Add them to `start_nodes` only after this loop. The filter of the loop reads
    # `start_nodes` again for each way. So a node added now would also bring the next street,
    # then the one after it, and so on through the town
    ramp_node_ids = [
        node.ref
        for way in osmium.FileProcessor(ways_file, way_kind).with_filter(
            start_nodes.contains_filter()
        )
        if way_ids_of_the_copy.get(way.id)
        for node in way.nodes
    ]
    for node_id in ramp_node_ids:
        start_nodes.add_node(node_id)
    # 2. Read the service ways again and again, until a read finds no new way. One read is not
    # enough. Example: the way 20 starts where the way 21 ends. The file gives the way 20 first,
    # before the way 21 has added its nodes
    node_ids_of_ways_to_ferries, has_new_way = {}, True
    while has_new_way:
        has_new_way = False
        for way in osmium.FileProcessor(
            service_ways_file, way_kind
        ).with_filter(start_nodes.contains_filter()):
            if way.id in node_ids_of_ways_to_ferries:
                continue
            has_new_way = True
            node_ids = [node.ref for node in way.nodes]
            node_ids_of_ways_to_ferries[way.id] = node_ids
            for node_id in node_ids:
                if not node_ids_of_the_copy.get(node_id):
                    start_nodes.add_node(node_id)
    return node_ids_of_ways_to_ferries


def _is_bridge_or_tunnel(tags):
    """Return True when the tag `bridge` or `tunnel` has a value other than `no`."""
    return tags.get("bridge", "no") != "no" or tags.get("tunnel", "no") != "no"


def _read_speed_limits(tags):
    """Return the speed limit of a way in each of its two directions: forward, which is
    the order of its nodes in OpenStreetMap, then backward.

    The two limits are in hundredths of km/h, as a network file holds them: 5000 is
    50 km/h. 0 is a road with no known speed limit: the user then gives the speed.

    | Tags of the road                          | Result       | Reason                   |
    |-------------------------------------------|--------------|--------------------------|
    | `maxspeed=50`                             | (5000, 5000) | One tag, two directions  |
    | `maxspeed=30 mph`, `maxspeed:backward=50` | (4828, 5000) | The tag of a direction   |
    |                                           |              | replaces `maxspeed`      |
    | `maxspeed=none`, `signals` or `FR:urban`  | (0, 0)       | The value has no number  |
    | `maxspeed=700`                            | (0, 0)       | Two bytes hold 655.35 at |
    |                                           |              | most                     |

    A way without the tag `highway`, such as a ferry, is not a road, so the result is
    (0, 0). A railway line in a street has the tag `highway` too. Its `maxspeed` can be the
    limit of the trains, so the result is (0, 0) too.
    """
    if "highway" not in tags or tags.get("railway") == "rail":
        return 0, 0
    limits = []
    for key in ("maxspeed:forward", "maxspeed:backward"):
        km_per_hour = read_number_with_unit(
            tags.get(key, tags.get("maxspeed")), _KM_PER_HOUR_IN_UNIT
        )
        # A limit of two bytes is below 1 << 16, which is 65536. A wrong tag can hold a
        # number of 400 digits, which Python reads as infinity. `round` refuses infinity,
        # so `min` comes first
        limit = round(min(100 * (km_per_hour or 0), 1 << 16))
        limits.append(limit if limit < 1 << 16 else 0)
    return limits[0], limits[1]


def _read_sorted_ids(filename):
    """Return the sorted ids that a file of the work folder holds, 8 bytes each."""
    ids = array("q")
    with open(filename, "rb") as file:
        ids.fromfile(file, os.path.getsize(filename) // 8)
    return SortedIds(ids)


def locate_ways(
    source: "str | os.PathLike | object",
    selects: dict[str, dict[str, Callable]],
    tag_keys: tuple[str, ...] = (),
    work_dir: str | os.PathLike | None = None,
    class_names: Container[str] = (),
    load_speed_limits: bool = False,
) -> tuple[
    dict[str, SortedIds],
    Iterator[
        tuple[
            str,
            str,
            WaySelection,
            list[tuple[int, list[float]]],
            int,
            bool,
            tuple[int, int] | None,
        ]
    ],
]:
    """Locate the ways of `source` that the select functions keep.

    The function reads the file in three passes (ways, nodes, ways again), as the module
    docstring explains. One call reads the ways of every node mode. Example: the node
    modes `road` and `rail`, and the kinds `ways` and `ferries` of the node mode `road`.

    Args:
        source: The path of an OSM file, or a source object such as `StreamedPbf`. A
            source object has a method `stream(entities)`. It returns a context manager
            that gives the bytes of a new input for `osmium.FileProcessor`: one per pass,
            for the entities that the pass reads (`osmium.osm.WAY` or `NODE`). The context
            manager ends the input when the pass ends, and stops it when the pass ended on
            an exception.
        selects: The select functions, as `{node mode: {kind: select}}`. In a node
            mode, a way goes to the first function that keeps it, in the order of the
            dict. A way that two node modes keep goes to each of them.
        tag_keys: If given, osmium drops the ways that have none of these tag keys,
            before a select function sees them.
        work_dir: A folder for the files of the function. Without it, the positions of
            the nodes are in memory (osmium index `flex_mem`). With it, they are in the
            file `nodes` of the folder (`sparse_file_array`), which a planet file needs.
            The folder also keeps the junctions and the ids of the kept ways. When its
            marker `pass2.done` is there, the function reuses these files and skips
            passes 1 and 2. Otherwise it empties `nodes` first. The caller deletes the
            folder.
        class_names: The class names that a select function may give with the direction
            of a way. A pipeline gives the names of
            `scgraph.network_model.edge_classes.CLASS_TABLE`. Empty
            by default: a select function then gives the direction alone.
        load_speed_limits: Whether to read the speed limits of each way, from its tag
            `maxspeed`.

    Returns:
        `(junctions, polylines)`. `junctions[mode]` holds the OSM ids of the nodes
        where kept ways of the node mode `mode` meet, or where one of them crosses
        itself. `id in junctions[mode]` tests one id. `polylines` is a generator of
        `(node mode, kind, selection, vertices, way_id, flag, speed_limits)`.
        `selection` is the `WaySelection` of the way: its direction, its class or
        None, and its access or None. `vertices` is a list of `(id, [latitude, longitude])`. The pair
        `(selection.direction, vertices)` is a polyline, in the form that
        `cut_polylines` takes. `way_id` is
        the id of the way in the file. `flag` is true for a way on a bridge or in a
        tunnel. `speed_limits` gives the limits of the way forward, then backward, in
        hundredths of km/h, or None without `load_speed_limits`. A way is split where
        one of its nodes is missing from the file.

    Memory: 8 bytes for each node of each kept way while pass 1 sorts them, then 8
    bytes for each node id that pass 2 looks for, 16 bytes for each node position in
    the index of osmium, and 8 bytes for each kept way. An id filter of osmium takes 32
    MiB at most (`scgraph.sources.osm.id_filter`). None of this depends on the size of
    the file.
    """
    osmium = require_osmium()
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
    pass2_done = os.path.join(work_dir, "pass2.done") if work_dir else None
    junction_files = (
        {
            mode: os.path.join(work_dir, f"pass1_junctions_{mode}.bin")
            for mode in selects
        }
        if work_dir
        else {}
    )
    ways_file = os.path.join(work_dir, "pass1_ways.bin") if work_dir else None
    nodes_file = os.path.join(work_dir, "nodes") if work_dir else None
    node_store = "sparse_file_array," + nodes_file if nodes_file else "flex_mem"

    # Resume: if pass 2 was already completed, reload junctions and kept ways from disk
    if (
        work_dir
        and pass2_done
        and os.path.isfile(pass2_done)
        and all(map(os.path.isfile, junction_files.values()))
        and os.path.isfile(ways_file)
        and nodes_file
        and os.path.isfile(nodes_file)
        and os.path.getsize(nodes_file) > 0
    ):
        junctions = {
            mode: _read_sorted_ids(junction_file)
            for mode, junction_file in junction_files.items()
        }
        kept_ways = _read_sorted_ids(ways_file)
        store = osmium.index.create_map(node_store)
    else:
        # First pass: the nodes of the kept ways, for each node mode. In the ways of
        # one node mode, a node met a second time is a junction of that node mode.
        refs = {mode: array("q") for mode in selects}
        kept_way_ids = array("q")
        for mode, *_, way in _select_ways(
            osmium, source, selects, tag_keys, class_names=class_names
        ):
            kept_way_ids.append(way.id)
            refs[mode].extend(node.ref for node in way.nodes)
        junctions, node_ids = {}, array("q")
        for mode, mode_refs in refs.items():
            mode_node_ids, junctions[mode] = sort_ids(mode_refs)
            node_ids.extend(mode_node_ids.ids)
        node_ids, _ = sort_ids(node_ids)
        kept_ways, _ = sort_ids(kept_way_ids)
        del refs
        gc.collect()

        if work_dir and ways_file:
            for mode, junction_file in junction_files.items():
                with open(junction_file, "wb") as f:
                    junctions[mode].ids.tofile(f)
            with open(ways_file, "wb") as f:
                kept_ways.ids.tofile(f)

        # Second pass: the positions of the nodes of the kept ways, into `store`
        if nodes_file:
            open(nodes_file, "wb").close()
        store = osmium.index.create_map(node_store)
        for nodes, id_filter in read_with_id_filter(
            osmium, source, osmium.osm.NODE, node_ids
        ):
            with osmium.io.Reader(nodes, osmium.osm.NODE) as reader:
                osmium.apply(
                    reader, id_filter, osmium.NodeLocationsForWays(store)
                )
        del node_ids
        gc.collect()

        # Drop OS page cache to avoid memory pressure on large extracts
        if nodes_file and hasattr(os, "posix_fadvise"):
            try:
                fd = os.open(nodes_file, os.O_RDONLY)
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                os.close(fd)
            except OSError:
                pass

        if work_dir and pass2_done:
            Path(pass2_done).write_text("done\n")

    # Third pass, as the polylines are read: the located pieces of the kept ways
    def polylines(locations):
        locations.ignore_errors()
        for ways, id_filter in read_with_id_filter(
            osmium, source, osmium.osm.WAY, kept_ways
        ):
            for mode, kind, selection, way in _select_ways(
                osmium,
                ways,
                selects,
                tag_keys,
                id_filter,
                locations,
                class_names=class_names,
            ):
                flag = _is_bridge_or_tunnel(way.tags)
                limits = (
                    _read_speed_limits(way.tags) if load_speed_limits else None
                )
                for piece in _split_at_unlocated_nodes(way.nodes):
                    yield mode, kind, selection, piece, way.id, flag, limits

    return junctions, polylines(osmium.NodeLocationsForWays(store))


def build_way_pieces(
    source: "str | os.PathLike | object",
    selects: dict[str, Callable],
    tag_keys: tuple[str, ...],
    max_km_between_nodes: float,
    work_dir: str | os.PathLike | None = None,
    optional_modes: tuple[str, ...] = (),
    shape_tolerance_meters: float | None = 50,
    ferry_selects: dict[str, Callable] | None = None,
    class_ids: dict[str, int] | None = None,
    load_speed_limits: bool = False,
    region_cut: RegionCut | None = None,
) -> dict[str, PieceArrays]:
    """Read the ways of `source` that the select functions keep, and cut them into pieces.

    `selects` gives the select function of the ways of each node mode, as
    `{mode: select}`. One call reads the file once for all the node modes.
    A way is cut at the junctions of its node mode, and at the first point where a piece
    reaches `max_km_between_nodes` (`cut_polylines`). `ferry_selects` gives the
    select function of the ferries of a node mode, as `{mode: select}`. The
    function reads them as the kind `ferries` of the node mode. A ferry is cut at
    its junctions only, not by length. Each end of a ferry joins the closest node
    within FERRY_END_KM. A travel profile that cannot arrive at this node to board,
    or leave it after the ferry, takes the closest node where it can, among the
    nodes that a road joins to it within FERRY_END_KM (`_find_road_nodes_near`,
    `build_ferry_edges`). A ferry joins nodes of its own node mode: the ends of
    the pieces of that node mode. A piece has the class that the select function
    gave to its way, if it gave one. `class_ids` gives the id of each class that
    a select function may give, as `{name: id}`. None takes the ids of
    `scgraph.network_model.edge_classes.CLASS_TABLE`. A piece keeps the access of its way forward
    and backward, if the select function gave it. With `load_speed_limits`, a piece
    also keeps the speed limits of its way forward and backward (`_read_speed_limits`).
    The pieces of a ferry have the value 0: a vehicle does not drive there. The shape of a
    piece is
    simplified to within `shape_tolerance_meters`, and None keeps every shape
    point. With `region_cut`, the function keeps the roads of one region of a larger
    network. It cuts each way at the border of the region, and keeps the parts inside
    (`scgraph.sources.osm.region_cut`). A "border node" is a node that the build adds
    where a road crosses the border of a region. A ferry that crosses the border ends at
    a border node too, and joins no road there, because it goes on in the other region.
    With `work_dir`, the
    positions of the nodes and the pieces are kept in files of that folder, and a
    later call reuses them. A folder serves one set of arguments: the caller empties it
    before a call with other arguments. Each step logs its counts at DEBUG.

    Returns:
        The pieces of each node mode, by name (`scgraph.network_assembly.polylines.PieceArrays`).

    Raises:
        ValueError: The select functions of a node mode keep no way, and the node mode
            is not in `optional_modes`. The message names the node mode. An optional
            node mode without a way has no piece.
    """
    if class_ids is None:
        class_ids = CLASS_IDS
    # One read of the file gives the ways and the ferries, as two kinds of each node
    # mode
    kinds = {mode: {"ways": select} for mode, select in selects.items()}
    for mode, select in (ferry_selects or {}).items():
        kinds.setdefault(mode, {})["ferries"] = select
    # `PieceArrays` names its files by column, so two node modes cannot share a folder.
    pieces_dirs = {
        mode: os.path.join(work_dir, f"pieces_{mode}") if work_dir else None
        for mode in kinds
    }
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
        done_marker = os.path.join(work_dir, "ways.done")
        if os.path.isfile(done_marker):
            return {
                mode: PieceArrays(work_dir=pieces_dirs[mode], truncate=False)
                for mode in kinds
            }
    with log_step(logger, "read and cut the ways", {}) as counts:
        junctions, ways = locate_ways(
            source,
            kinds,
            tag_keys,
            work_dir=work_dir,
            class_names=class_ids,
            load_speed_limits=load_speed_limits,
        )
        if region_cut is not None:
            ways = region_cut.cut_ways(ways)
        pieces = {
            mode: PieceArrays(shape_tolerance_meters, pieces_dirs[mode])
            for mode in kinds
        }
        # The ferries of each node mode, as (class id, flag of a bridge or a
        # tunnel, selection, vertices)
        ferries = {mode: [] for mode in kinds}
        for mode, kind, selection, vertices, way_id, flag, speed_limits in ways:
            # A way without a class has no row
            class_id = class_ids.get(selection.class_name)
            if kind == "ferries":
                ferries[mode].append((class_id, flag, selection, vertices))
                continue
            vertex_points = dict(vertices)
            # A bridge or a tunnel is cut only where it meets another way. A node
            # inside a tunnel would read the mountain above it, and the elevation
            # of a bridge or a tunnel comes from its two ends.
            cut_km = math.inf if flag else max_km_between_nodes
            for origin_id, destination_id, km, _, shape in cut_polylines(
                (selection.direction, vertices), junctions[mode], cut_km
            ):
                ends = vertex_points[origin_id], vertex_points[destination_id]
                pieces[mode].append(
                    origin_id,
                    destination_id,
                    km,
                    selection.direction,
                    ends,
                    shape,
                    class_id,
                    way_id,
                    flag,
                    travel_profile_access=selection.travel_profile_access,
                    speed_limits=speed_limits,
                )
        for mode_pieces in pieces.values():
            mode_pieces.flush()
        counts["pieces"] = sum(
            len(mode_pieces.km) for mode_pieces in pieces.values()
        )
    for mode, mode_pieces in pieces.items():
        if not len(mode_pieces.km) and mode not in optional_modes:
            raise ValueError(
                f"No way of {source} is kept for the node mode {mode}"
            )
    for mode, mode_pieces in pieces.items():
        if mode not in (ferry_selects or {}):
            continue
        with log_step(logger, "attach the ferries", {}) as counts:
            # The road nodes are the ends of the pieces, in units of 1e-7 degree. They
            # are read in place. Each piece has two ends, and the ends are numbered in
            # a row: end `2 * i` is the origin of piece `i`, and end `2 * i + 1` is
            # its destination. When two ends are as near, the first one is taken.
            latitudes = mode_pieces.ends[0::2]
            longitudes = mode_pieces.ends[1::2]
            near = NearNodes(latitudes, longitudes)
            # In a build of one region, a ferry that crosses the border ends at a border
            # node (`scgraph.sources.osm.region_cut`). No road has an end there, so the
            # numbers above do not name this place. It gets a negative number: -1, then
            # -2... The dict gives the (id, point) of each of them
            border_nodes = {}
            # A ferry is cut at its junctions only. Each piece gives edges of its class.
            edges = []
            for class_id, flag, selection, vertices in ferries[mode]:
                vertex_points = dict(vertices)
                # A ferry has one access in both directions. Without travel
                # profiles, bit 0 stands for every vehicle.
                access = selection.travel_profile_access
                ferry_access = access[0] | access[1] if access else 1
                for origin_id, destination_id, km, _, shape in cut_polylines(
                    (selection.direction, vertices), junctions[mode], math.inf
                ):
                    ends = (
                        vertex_points[origin_id],
                        vertex_points[destination_id],
                    )
                    road_nodes_near_ends = {}
                    for end_id, end in zip((origin_id, destination_id), ends):
                        if end_id < FIRST_BORDER_NODE_ID:
                            nodes = _find_road_nodes_near(
                                near, mode_pieces, end
                            )
                        else:
                            # The ferry goes on in the other region, so it joins the
                            # border node itself: at 0 km, and open to every travel
                            # profile (255) in both directions
                            number_of_border_node = -1 - len(border_nodes)
                            border_nodes[number_of_border_node] = end_id, end
                            nodes = [(0, number_of_border_node, 255, 255)]
                        road_nodes_near_ends[tuple(end)] = nodes
                    nodes_near_origin, nodes_near_destination = (
                        road_nodes_near_ends[tuple(point)] for point in ends
                    )
                    # When both ends of the ferry have the same closest node, the
                    # ferry joins no two places. The closest node comes first.
                    if (
                        nodes_near_origin
                        and nodes_near_destination
                        and nodes_near_origin[0][1]
                        == nodes_near_destination[0][1]
                    ):
                        continue
                    # For each travel profile, an edge starts at a node where
                    # the profile can arrive, and ends at a node where it can
                    # leave. Otherwise a ferry that ends beside the start of a
                    # one-way road carries cars one way only. The profiles that
                    # take the same two nodes share one edge.
                    piece_edges = {}
                    for travel_profile_bit in (1 << i for i in range(8)):
                        if not ferry_access & travel_profile_bit:
                            continue
                        find_node = partial(
                            _find_closest_road_node,
                            road_nodes_near_ends,
                            travel_profile_bit,
                        )
                        for u, v, edge_km, drawing in build_ferry_edges(
                            *ends, km, selection.direction, shape, find_node
                        ):
                            edge = piece_edges.setdefault(
                                (u, v), [u, v, edge_km, drawing, 0]
                            )
                            edge[-1] |= travel_profile_bit
                    for u, v, edge_km, drawing, bits in piece_edges.values():
                        edge_access = (bits, bits) if access else None
                        edges.append(
                            (
                                u,
                                v,
                                edge_km,
                                drawing,
                                class_id,
                                flag,
                                edge_access,
                            )
                        )
            for u, v, km, shape, class_id, flag, access in edges:
                (origin_id, origin), (destination_id, destination) = (
                    border_nodes.get(w) or _get_id_and_point(mode_pieces, w)
                    for w in (u, v)
                )
                # A ferry edge joins two road nodes: it is the piece of no way
                mode_pieces.append(
                    origin_id,
                    destination_id,
                    km,
                    1,
                    [origin, destination],
                    shape,
                    class_id,
                    0,
                    flag,
                    travel_profile_access=access,
                    speed_limits=(0, 0) if load_speed_limits else None,
                )
            mode_pieces.flush()
            counts["edges"] = len(edges)
    if work_dir:
        # The marker is written after the last flush: it says that every piece is on
        # disk
        Path(done_marker).write_text("done\n")
    return pieces


def _get_id_and_point(pieces: PieceArrays, end: int) -> tuple[int, list[float]]:
    """Return the id and the `[latitude, longitude]` of the node at one end of a piece.
    The ends are numbered in a row, as in `build_way_pieces`: the piece `i` starts at the
    end `2 * i` and stops at the end `2 * i + 1`. Example: the end 7 is the
    destination of the piece 3."""
    ids = (pieces.origins, pieces.destinations)[end % 2]
    return ids[end // 2], [
        decode_coordinate(x) for x in pieces.ends[2 * end : 2 * end + 2]
    ]


def _find_road_nodes_near(
    near: NearNodes, pieces: PieceArrays, point: list[float]
) -> list[tuple[float, int, int, int]]:
    """Return `(km, end, arrive_access, leave_access)` for the road nodes near
    `point`, an end of a ferry, the closest first. The first node is the closest
    road node within FERRY_END_KM. The others are the nodes within FERRY_END_KM
    that a road joins to it, inside this distance: a node on the other bank is not
    one of them. `end` is the lowest end of a piece at the node, numbered as in
    `build_way_pieces`. Bit i of `arrive_access` is set when the travel profile of
    row i can arrive at the node on a road. Bit i of `leave_access` is set when it
    can leave the node on a road. A piece without access is open to every travel
    profile in its direction.

    Example: a one-way road starts at node 7, and no other road meets node 7. A car
    can leave node 7, but cannot arrive at it.
    """
    nodes, roads = {}, {}
    ends_of_pieces = (pieces.origins, pieces.destinations)
    for km, end in near.find_within(point, FERRY_END_KM):
        piece_id, is_destination = divmod(end, 2)
        node_id = ends_of_pieces[is_destination][piece_id]
        other_node_id = ends_of_pieces[1 - is_destination][piece_id]
        roads.setdefault(node_id, []).append(other_node_id)
        if len(pieces.travel_profile_access):
            forward, backward = pieces.travel_profile_access[
                2 * piece_id : 2 * piece_id + 2
            ]
        else:
            direction = pieces.directions[piece_id]
            forward, backward = 255 * (direction >= 0), 255 * (direction <= 0)
        # A piece taken forward leaves its origin and arrives at its destination
        if is_destination:
            arrive, leave = forward, backward
        else:
            arrive, leave = backward, forward
        closest, arrives, leaves = nodes.get(node_id, ((km, end), 0, 0))
        nodes[node_id] = (
            min(closest, (km, end)),
            arrives | arrive,
            leaves | leave,
        )
    if not nodes:
        return []
    # The nodes that a road joins to the closest node, in either direction
    joined = {min(nodes, key=lambda node_id: nodes[node_id][0])}
    to_visit = list(joined)
    while to_visit:
        for other_node_id in roads[to_visit.pop()]:
            if other_node_id in nodes and other_node_id not in joined:
                joined.add(other_node_id)
                to_visit.append(other_node_id)
    return sorted(
        (*nodes[node_id][0], *nodes[node_id][1:]) for node_id in joined
    )


def _find_closest_road_node(
    road_nodes_near_ends: dict[tuple, list],
    travel_profile_bit: int,
    point: list[float],
    is_start: bool,
) -> tuple[float, int | None]:
    """Return `(km, end)` for the closest node of `road_nodes_near_ends[point]`
    that a ferry edge may start or end at, for the travel profile of
    `travel_profile_bit`. With `is_start`, the profile must be able to arrive at
    the node, to board the ferry there. Otherwise, it must be able to leave the
    node, after the ferry. Return `(inf, None)` when no node fits.
    """
    for km, end, arrive_access, leave_access in road_nodes_near_ends[
        tuple(point)
    ]:
        if (arrive_access if is_start else leave_access) & travel_profile_bit:
            return km, end
    return math.inf, None


def build_ferry_edges(
    origin: list[float],
    destination: list[float],
    km: float,
    direction: int,
    shape: list[list[float]],
    find_node: Callable,
) -> Iterator[tuple[int, int, float, list[list[float]]]]:
    """Yield `(u, v, km, shape)` for each ferry edge that a piece of a ferry gives.

    `origin`, `destination`, `km`, `direction` and `shape` are one piece, as
    `cut_polylines` returns it, with the points of its two ends. The piece gives
    the edge from its origin to its destination if `direction` is 0 or 1, and the
    edge back if `direction` is 0 or -1. `find_node(point, is_start)` returns
    `(km, road node)`: the road node near an end of the ferry where an edge may
    start (`is_start` true) or end. An edge exists only when both its nodes are
    within FERRY_END_KM, and they differ. `shape` starts and ends with the ends of
    the ferry, unless they are the road nodes themselves. `km` is the length of
    this drawing: the ferry route, and the straight line from each of its ends to
    its road node. So the edge is never shorter than the straight line between its
    two nodes, which the heuristics of an A* search rely on.

    Example: a ferry route of 5 km starts 0.6 km from the road node `u` and ends at
    the road node `v`. Its edge from `u` to `v` has 5.6 km.
    """
    for start_point, end_point, line, edge_direction in (
        (origin, destination, shape, 1),
        (destination, origin, shape[::-1], -1),
    ):
        if direction not in (0, edge_direction):
            continue
        to_u, u = find_node(start_point, True)
        to_v, v = find_node(end_point, False)
        if u == v or max(to_u, to_v) > FERRY_END_KM:
            continue
        drawing = [start_point] * (to_u > 0) + line + [end_point] * (to_v > 0)
        yield u, v, to_u + km + to_v, drawing


def _split_at_unlocated_nodes(way_nodes):
    """Split a way where a node has no position: the node is missing from the file, for
    example outside an extract.
    """
    piece = []
    for node in way_nodes:
        if node.location.valid():
            piece.append((node.ref, [node.lat, node.lon]))
            continue
        if len(piece) > 1:
            yield piece
        piece = []
    if len(piece) > 1:
        yield piece


class TurnRestriction(NamedTuple):
    """A turn restriction of an OpenStreetMap file (module docstring, *How a turn
    restriction is read*)."""

    # True when the restriction gives the only turn that is allowed
    is_only: bool
    from_way_id: int
    # The node where the driver turns, or None when the relation has `via` ways
    via_node_id: int | None
    # The ways between the `from` way and the `to` way, in the order of the relation
    via_way_ids: list[int]
    to_way_id: int
    # Bit i is set when the restriction applies to the travel profile of row i
    closed_access: int


def read_turn_restrictions(
    source: "str | os.PathLike | object", travel_profile_table: Sequence[dict]
) -> list[TurnRestriction]:
    """Read the turn restrictions of an OpenStreetMap file for the travel profiles
    of a table.

    Args:
        source: The path of an OSM file, or a source object, as `locate_ways`
            takes. The function calls `source.stream(osmium.osm.RELATION)` once.
        travel_profile_table: The rows of the travel profiles, as
            `scgraph.sources.osm.travel_profiles.read_travel_profile_table`
            returns them.

    Returns:
        The turn restrictions that the rules of the module docstring keep.
    """
    osmium = require_osmium()
    restrictions = []
    with _open_source(source, osmium.osm.RELATION) as file:
        for relation in osmium.FileProcessor(
            file, osmium.osm.RELATION
        ).with_filter(osmium.filter.TagFilter(("type", "restriction"))):
            # The travel profiles of each kind, "no_" or "only_", as an access
            closed_access_of_kind = {}
            for travel_profile_id, travel_profile in enumerate(
                travel_profile_table
            ):
                kind = (
                    get_turn_restriction_kind(relation.tags, travel_profile)
                    or ""
                )
                if kind.startswith(("no_", "only_")):
                    kind = kind[: kind.index("_") + 1]
                    closed_access_of_kind[kind] = (
                        closed_access_of_kind.get(kind, 0)
                        | 1 << travel_profile_id
                    )
            if not closed_access_of_kind:
                continue
            # The ids of the members of each role, by the type of the member:
            # "n" for a node, "w" for a way
            members = {"from": {}, "via": {}, "to": {}}
            for member in relation.members:
                if member.role in members:
                    members[member.role].setdefault(member.type, []).append(
                        member.ref
                    )
            from_way_ids = members["from"].get("w", [])
            to_way_ids = members["to"].get("w", [])
            via_node_ids = members["via"].get("n", [])
            via_way_ids = members["via"].get("w", [])
            if (
                len(from_way_ids) == len(to_way_ids) == 1
                and len(members["from"]) == len(members["to"]) == 1
                and len(members["via"]) == 1
                and (len(via_node_ids) == 1 or via_way_ids)
            ):
                restrictions.extend(
                    TurnRestriction(
                        kind == "only_",
                        from_way_ids[0],
                        via_node_ids[0] if via_node_ids else None,
                        via_way_ids,
                        to_way_ids[0],
                        closed_access,
                    )
                    for kind, closed_access in closed_access_of_kind.items()
                )
    return restrictions


def list_forbidden_turns(
    graph: dict,
    restrictions: Sequence[TurnRestriction],
    class_names: Iterable[str] | None,
) -> dict[tuple[int, ...], int]:
    """Give turn restrictions as the forbidden turns of a graph (the docstring of
    this module, *How a turn restriction is read*).

    Args:
        graph: The graph, as a dict of arrays with `edge_way_ids` and
            `external_node_ids`. A graph without `edge_way_ids` gives no forbidden
            turn. The function removes `edge_way_ids` from the dict, because no later
            step reads it.
        restrictions: The turn restrictions, as `read_turn_restrictions` returns
            them.
        class_names: The names of the classes that the read keeps, or None for a
            read with a way filter of the caller.

    Returns:
        The forbidden turns, each as a tuple of node ids of the graph, with the
        `closed_access` of its turn restrictions: the bits of their travel
        profiles together. With the class `residential` in `class_names`, the
        U-turns that `forbid_u_turns_in_streets` adds are among them.
    """
    edge_way_ids = graph.pop("edge_way_ids", None)
    if edge_way_ids is None or not restrictions:
        return {}
    node_first_edge_ids = graph["node_first_edge_ids"]
    edge_destination_node_ids = graph["edge_destination_node_ids"]
    named_way_ids, via_node_ids = set(), set()
    for restriction in restrictions:
        named_way_ids.update(
            (
                restriction.from_way_id,
                *restriction.via_way_ids,
                restriction.to_way_id,
            )
        )
        via_node_ids.add(restriction.via_node_id)
    # The edges of each named way, as (origin id, destination id)
    edges_of_way = {way_id: [] for way_id in named_way_ids}
    for origin_id in range(len(node_first_edge_ids) - 1):
        for edge_id in range(
            node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
        ):
            if edge_way_ids[edge_id] in edges_of_way:
                edges_of_way[edge_way_ids[edge_id]].append(
                    (origin_id, edge_destination_node_ids[edge_id])
                )
    node_id_of_via = {
        external_id: node_id
        for node_id, external_id in enumerate(graph["external_node_ids"])
        if external_id in via_node_ids
    }

    forbidden_turns = {}

    def forbid(turns, closed_access):
        for turn in map(tuple, turns):
            forbidden_turns[turn] = forbidden_turns.get(turn, 0) | closed_access

    for restriction in restrictions:
        from_edges = edges_of_way[restriction.from_way_id]
        if (
            restriction.via_node_id is not None
            and restriction.from_way_id == restriction.to_way_id
        ):
            # A U-turn at the `via` node: the node after the turn is the node
            # before the turn. The steps below would take the next node of the
            # way as the node after the turn, and forbid to go straight on.
            via_id = node_id_of_via.get(restriction.via_node_id)
            if not restriction.is_only:
                forbid(
                    (
                        [before_id, via_id, before_id]
                        for before_id, destination_id in from_edges
                        if destination_id == via_id
                    ),
                    restriction.closed_access,
                )
            continue
        # 1. The turn nodes
        if restriction.via_node_id is not None:
            turn_node_ids = [node_id_of_via.get(restriction.via_node_id)]
        else:
            turn_node_ids = _follow_via_ways(
                from_edges,
                [edges_of_way[way_id] for way_id in restriction.via_way_ids],
            )
        if turn_node_ids is None or turn_node_ids[0] is None:
            continue
        # 2. The node before the turn. 3. The node after the turn. The driver
        # does not come back along the first `via` way, nor go on along the last
        # one.
        before_node_ids = [
            origin_id
            for origin_id, destination_id in from_edges
            if destination_id == turn_node_ids[0]
            and origin_id not in turn_node_ids[1:2]
        ]
        after_node_ids = [
            destination_id
            for origin_id, destination_id in edges_of_way[restriction.to_way_id]
            if origin_id == turn_node_ids[-1]
            and destination_id not in turn_node_ids[-2:-1]
        ]
        if len(before_node_ids) != 1 or len(after_node_ids) != 1:
            continue
        # 4. The forbidden turn, or one for each other edge of the last turn node
        first_node_ids = before_node_ids + turn_node_ids
        if not restriction.is_only:
            forbid([first_node_ids + after_node_ids], restriction.closed_access)
            continue
        last = turn_node_ids[-1]
        forbid(
            (
                first_node_ids + [destination_id]
                for destination_id in edge_destination_node_ids[
                    node_first_edge_ids[last] : node_first_edge_ids[last + 1]
                ]
                if destination_id != after_node_ids[0]
            ),
            restriction.closed_access,
        )
    if class_names is None or "residential" not in class_names:
        return forbidden_turns
    return forbid_u_turns_in_streets(
        node_first_edge_ids,
        edge_destination_node_ids,
        forbidden_turns,
        graph.get("edge_travel_profile_access"),
    )


def _follow_via_ways(from_edges, edges_of_via_ways):
    """Return the turn nodes of a restriction with `via` ways, or None when the ways
    do not follow each other in one way only.

    `from_edges` are the edges of the `from` way, and `edges_of_via_ways` are the
    edges of each `via` way, in the order of travel. An edge is
    `(origin id, destination id)`.
    """
    # The node where the `from` way meets the first `via` way
    meeting_node_ids = {destination_id for _, destination_id in from_edges} & {
        origin_id for origin_id, _ in edges_of_via_ways[0]
    }
    if len(meeting_node_ids) != 1:
        return None
    turn_node_ids = [meeting_node_ids.pop()]
    for via_edges in edges_of_via_ways:
        # Follow the way from the last turn node to its other end, edge after
        # edge, without turning back
        previous_id = None
        while True:
            next_ids = [
                destination_id
                for origin_id, destination_id in via_edges
                if origin_id == turn_node_ids[-1]
                and destination_id != previous_id
            ]
            if len(next_ids) != 1 or next_ids[0] in turn_node_ids:
                break
            previous_id = turn_node_ids[-1]
            turn_node_ids.append(next_ids[0])
        if previous_id is None:  # the way does not leave the last turn node
            return None
    return turn_node_ids


def read_network_arrays(
    filename: str | os.PathLike,
    travel_profile_table: Sequence[dict],
    *,
    classes: Iterable[str] | None,
    way_filter_fn: Callable | None = None,
    way_filter_tag_keys: tuple[str, ...] | None = None,
    max_km_between_nodes: float,
    min_node_count_of_component: int | None,
    load_speed_limits: bool = False,
) -> tuple[dict, list[dict], list[dict] | None, list[dict] | None]:
    """Read the ways of an OpenStreetMap file into the arrays of a network with one
    node mode.

    `GeoGraph.load_from_osm` and the pipeline `osm_extract_ways` call this function,
    so they build the same network from the same arguments. The docstring of
    `GeoGraph.load_from_osm` describes this network. The function takes the steps
    of `scgraph.network_assembly.assembly`: it reads and cuts the ways, builds the
    graph, adds the nodes of the turn restrictions, keeps the strongly connected
    components and orders the nodes. It neither contracts the chains nor
    simplifies the shapes.

    The function warns when every class of road in `classes` is closed by default
    to every travel profile (`warn_of_closed_classes`). It logs at INFO each name of
    `classes` that no edge of the network has.

    Example: `read_network_arrays("monaco.osm.pbf",
    read_travel_profile_table(["car"]), classes=["trunk", "primary"],
    max_km_between_nodes=2, min_node_count_of_component=None)` gives the primary
    roads and the trunk roads that a car may take, and the class table of
    `primary` and `trunk`.

    Args:
        filename: The path of the OpenStreetMap file.
        travel_profile_table: The rows of the travel profiles, as
            `read_travel_profile_table` returns them. With `way_filter_fn`, the
            table has one row, which chooses the turn restrictions only.
        classes, way_filter_fn, way_filter_tag_keys, max_km_between_nodes,
            min_node_count_of_component, load_speed_limits: The arguments of
            `GeoGraph.load_from_osm`, which checks them first.

    Returns:
        `(arrays, node_mode_table, class_table, travel_profile_table)`. `arrays`
        are the arrays of a network file, with `edge_is_bridge_or_tunnel`. The node
        mode table has one row, with `has_turn_restrictions` when the read added
        nodes for a forbidden turn. The class table lists the classes in
        alphabetical order (`build_class_table`). It is None when the way filter
        gives no class. The travel profile table holds the `name` of each travel
        profile, for `edge_travel_profile_access` of a read of roads. It is None
        for a read of railway lines, or with `way_filter_fn`.

    Raises:
        TypeError, ValueError: `resolve_classes` refuses `classes`.
        ValueError: No way of the file is kept. `way_filter_fn` gives more than
            255 classes, a wrong value, or a class to some of the kept ways only.
    """
    if way_filter_fn is None:
        class_names, edge_mode = resolve_classes(classes)
        if classes is not None and edge_mode == "road":
            warn_of_closed_classes(class_names, travel_profile_table)
        select, select_ferries, tag_keys = build_way_filter(
            class_names, travel_profile_table
        )
        class_ids = {
            name: class_id for class_id, name in enumerate(class_names)
        }
    else:
        class_names, class_ids = None, {}
        select = _give_ids_to_classes(way_filter_fn, class_ids)
        select_ferries = None
        tag_keys = (
            ("highway",) if way_filter_tag_keys is None else way_filter_tag_keys
        )
    pieces = build_way_pieces(
        filename,
        {"ways": select},
        tag_keys,
        max_km_between_nodes,
        optional_modes=("ways",),
        shape_tolerance_meters=None,
        ferry_selects={"ways": select_ferries} if select_ferries else None,
        class_ids=class_ids,
        load_speed_limits=load_speed_limits,
    )["ways"]
    if not len(pieces.km):
        raise ValueError(
            f"No way of {filename} has one of the tag keys {tag_keys} and "
            + (
                "is kept by way_filter_fn"
                if way_filter_fn
                else f"one of the classes {class_names}"
            )
        )
    arrays = assembly.build_graph_from_pieces(pieces)
    network_travel_profile_table = None
    if "edge_travel_profile_access" in arrays:
        network_travel_profile_table = [
            {"name": row["name"]} for row in travel_profile_table
        ]
    forbidden_turns = list_forbidden_turns(
        arrays,
        read_turn_restrictions(filename, travel_profile_table),
        class_names,
    )
    arrays = assembly.forbid_turns(arrays, forbidden_turns)
    arrays = assembly.keep_components(
        arrays,
        min_node_count_of_component,
        travel_profile_count=len(network_travel_profile_table or ()),
    )
    class_table = None
    if "edge_class_ids" in arrays:
        class_table = build_class_table(class_ids)
        # The read numbers the classes of `way_filter_fn` in the order of the file.
        # The class table lists them in alphabetical order, so the ids change.
        translation = bytearray(range(NO_CLASS_ID + 1))
        for class_id, class_row in enumerate(class_table):
            translation[class_ids[class_row["name"]]] = class_id
        arrays["edge_class_ids"] = array(
            "B", bytes(arrays["edge_class_ids"]).translate(translation)
        )
    if classes is not None:
        kept_class_ids = set(arrays["edge_class_ids"])
        names_without_an_edge = [
            class_row["name"]
            for class_id, class_row in enumerate(class_table)
            if class_id not in kept_class_ids
        ]
        if names_without_an_edge:
            logger.info(
                "The network of %s has no edge of the classes %s",
                filename,
                names_without_an_edge,
            )
    arrays = assembly.order_nodes(arrays)
    node_mode_table = build_node_mode_table_from_classes(class_table)
    # A junction has several nodes only when the read added nodes for a forbidden
    # turn
    if forbidden_turns:
        node_mode_table[0]["has_turn_restrictions"] = True
    return arrays, node_mode_table, class_table, network_travel_profile_table


def _give_ids_to_classes(way_filter_fn: Callable, class_ids: dict) -> Callable:
    """Return a way filter that gives what `way_filter_fn` gives, and that adds each
    class that `way_filter_fn` gives to `class_ids`, with the next id.

    The ids follow the order of the first way of each class in the file. Example: a
    filter that gives `"river"`, then `"canal"`, gives `{"river": 0, "canal": 1}`.

    Raises:
        ValueError: `way_filter_fn` gives more classes than a network holds.
    """

    def way_filter(tags):
        selected = way_filter_fn(tags)
        if (
            isinstance(selected, tuple)
            and len(selected) == 2
            and isinstance(selected[1], str)
            and selected[1] not in class_ids
        ):
            check_class_count(len(class_ids) + 1)
            class_ids[selected[1]] = len(class_ids)
        return selected

    return way_filter
