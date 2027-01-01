"""The selection of a part of a network: the arrays of the nodes and edges that a use
keeps.

WHAT IT ANSWERS

A network can hold more than a use needs. An example is the roads, the railways and
the sea lanes of a continent, when a study needs the roads of one country.
`select_part` takes the network arrays and the header of a network. It returns the
arrays and the header of a part of the network, in the same form. `GeoGraph.select`,
`GeoGraph.load_geograph` and `derive_network_file` call it. A part keeps:

- the nodes of the node modes of `node_modes`. The node mode of a node is the kind
  of place where the node is, such as `road` or `port`;
- the edges of the classes of `classes`. The class of an edge is its kind, such as
  `motorway`;
- the paths that join the hubs and the ferries to the roads of these classes, on
  roads of any class. A port often joins a small road, and a part of the main roads
  would cut it from them (`scgraph.network_assembly.paths_to_hubs_and_ferries`);
- the edges that a travel profile of `travel_profiles` may take, such as `foot`
  (`scgraph.network_model.travel_profile_access`);
- the nodes inside a bbox. A bbox is a rectangle of latitudes and longitudes:
  `(south, west, north, east)`, in degrees. A bbox whose west is larger than its
  east crosses longitude 180. The bbox cuts only the node modes of
  `node_modes_cut_by_bbox`. The nodes of the other node modes all stay;
- the strongly connected components of at least `min_node_count_of_component` nodes.
  In such a component, every node can reach every other node.

Each route of the part is a route of the network, with the same length.

HOW THE ARRAYS ARE STORED

The arrays have the names of a network file (`scgraph.network_model.network_file`).
The nodes are in the order of a network file: by node mode, then along a Hilbert
curve. The header gives the count of the nodes of each node mode, in the rows of
`metadata["node_modes"]`. The arrays may be views of a mapped file.

HOW A RUN GOES

Steps 1 to 3 flag the kept nodes and edges, with one byte for each node and each
edge of the network. Step 4 then takes the part in one pass.

1. Keep the node modes. A node of a kept node mode is flagged.
2. Cut by the bbox, by the classes and by the travel profiles. A node of a node mode
   that the bbox cuts stays flagged when it is inside the bbox. To read the point of
   every node would take seconds on a world network. The order of the nodes avoids it:
   inside one node mode, the nodes are sorted along the Hilbert curve, so the nodes of
   a small area have close ids (`scgraph.geometry.hilbert`). `find_nodes_inside_bbox`
   uses this order, and `GeoGraph.get_nodes` calls it too:
   - `find_curve_ranges_that_cover` gives the ranges of the curve that hold the bbox.
   - A binary search gives the range of node ids of each of these ranges.
   - These nodes are inside the bbox, or just outside it. So the point of each of them
     is compared with the bbox.
   An edge is flagged when its class is one of `classes`, and a travel profile of
   `travel_profiles` may take it. The access of each edge then names the kept travel
   profiles only. When the classes drop roads, `keep_paths_to_hubs_and_ferries` also
   flags the paths to the hubs and to the ferries. The connector of the hub must have
   a kept class: without `road_connector`, the ports join no road.
3. Keep each strongly connected component of at least `min_node_count_of_component`
   nodes, as a read of a source does. `select_edges` gives the graph of the flagged
   nodes and edges, and `keep_strongly_connected_components` finds its components.
   An edge between two components is dropped. None keeps the largest component
   only, and 0 keeps every node and every edge. With two travel profiles or more,
   each travel profile keeps the components of its own edges, in place of the
   components of all the edges (`assembly.keep_components_of_each_travel_profile`):
   a search of one travel profile must find a route between two nodes that this
   profile can take. A junction that lost a road in step 2 stays as a node, even when
   a route can only go straight on there. `derive_network_file` removes such nodes after
   the selection (`scgraph.pipelines.derived_networks`).
4. Select the part. `select_edges` keeps the flagged nodes, and each flagged edge
   between two of them in one component (`scgraph/cpp/src/edge_selection.hpp`). An
   array that keeps one range of positions of a mapped file stays a view of the file,
   without a copy. An edge with a reversed shape reads the shape of its reverse edge
   (`scgraph/cpp/src/reversed_shapes.hpp`). When the classes drop the reverse edge,
   the kept edge gets its own shape points: the points of the reverse edge, read
   backwards.
5. Build the header. The node mode table holds the kept node modes, each with the
   count of its nodes, and the travel profile table the kept travel profiles. A
   travel profile is the rules of one kind of traffic on the roads. So a part that
   holds only railways, sea lanes and flights, such as `world_rail`, has no travel
   profile table and no access. The class table and the metric table stay whole. Each
   node keeps its id in the network as its external node id.

The nodes and the edges of each node keep their order. So a search visits the edges of
the part in the order of the network, and two routes of the same length give the same
choice.

Example: a two-way road joins the nodes 1, 2 and 3 along the equator, with 3 km
between two nodes. A second two-way road goes from node 2 to node 4, which is two
degrees north. Node 10 is a port, 1 km from node 3 and 11 km from the sea node 20. A
sea lane of 5550 km joins node 20 to the sea node 21, at 50 degrees east. The call
gives the bbox (-1, -1, 1, 1), `node_modes_cut_by_bbox=["road"]` and
`min_node_count_of_component=1`.

- Step 1 keeps every node: `node_modes` is None.
- Step 2 keeps the nodes 1, 2 and 3: they are road nodes inside the bbox. It keeps
  the nodes 10, 20 and 21: the bbox does not cut their node modes. It drops node 4, a
  road node outside the bbox, and the two edges between the nodes 2 and 4.
- Step 3 keeps the six nodes. Every edge has an edge back, so they are one component.
  Node 2 stays between the nodes 1 and 3.

The part has 6 nodes and 10 edges. Its route from node 1 to node 21 is
3 + 3 + 1 + 11 + 5550 = 5568 km long, as in the network.

WHY THE RESULT IS RIGHT

The steps only remove nodes and edges. Each edge of the part is an edge of the
network, with its weight in each metric. So each route of the part is a route of the
network, with the same length. The network can hold a shorter route between the same
two nodes. Such a route uses a node or an edge that the part does not hold: for
example an edge between two kept components, which step 3 drops.

WHAT THE HEADER OF A PART RECORDS

- `sources`: the sources of the network that serve the part. A node mode uses the
  source of its node ids, which its row names in `source`. It also uses the source of
  its edges, which its row names in `edge_source`. For example, the node mode
  `airport` uses the source `flights`, because a flight joins two airports. A source
  is removed when only removed node modes use it. A source that no node mode names is
  kept, because the header does not record what uses it. For example, the land mask
  of the connectors uses Natural Earth;
- `selection`: the `node_modes`, the `classes`, the `bbox`, the
  `node_modes_cut_by_bbox` and the `min_node_count_of_component` of the call, and
  the `travel_profiles` when the call gives them. For a network of a file, it also
  gives `parent_file_name`, the name of this file. The selection of a part of a part
  records the last selection only;
- the other keys of the header of the network, except `description`. The description
  of a network names things that the part may not hold.
"""

import logging
import os
import warnings
from array import array
from bisect import bisect_left
from collections.abc import Iterable, Iterator, Sequence
from functools import partial
from itertools import compress, repeat
from math import inf, isnan
from operator import add, and_

from scgraph.geometry.coordinates import (
    get_units_per_degree,
    round_to_stored_degrees,
)
from scgraph.geometry.hilbert import (
    find_curve_ranges_that_cover,
    get_key_of_node,
)
from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_assembly import assembly
from scgraph.network_assembly.network_joining import HUB_NODE_MODES
from scgraph.network_assembly.paths_to_hubs_and_ferries import (
    intersect_flags,
    keep_paths_to_hubs_and_ferries,
)
from scgraph.network_model import network_file
from scgraph.network_model.travel_profile_access import select_travel_profiles
from scgraph.search.components import keep_strongly_connected_components
from scgraph.network_model.node_modes import (
    build_node_mode_ids,
    list_node_mode_names,
)

try:
    from scgraph.cpp import select_edges
except ImportError:
    from scgraph.network_assembly.edge_selection import select_edges

logger = logging.getLogger(__name__)

# The smallest strongly connected component that a part keeps by default. A bbox
# leaves small fragments of roads at its border, and 10 nodes drops them. A network
# can also hold networks that no road joins, such as the roads of an island, and 10
# nodes keeps them.
MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART = 10


def check_bbox(bbox: Sequence[float]) -> None:
    """Refuse a bbox that is not four numbers, whose south is above its north, or with a
    longitude outside -180 to 180.

    Why the longitudes have limits: Fiji is on both sides of longitude 180. A web map can
    give a box from 177 to 182 for it. But the nodes at 182 have the longitude -178 in a
    network. So this box would lose the islands on the other side of 180, without an error.
    The right box is `(-20, 177, -16, -178)`. Its west is larger than its east, which means
    that it crosses longitude 180 (RFC 7946, section 5.2).

    Args:
        bbox: `(south, west, north, east)`, in degrees.

    Raises:
        ValueError: The bbox has not four values, or a value is not a number (NaN). Or
            its south is above its north. Or its west or its east is outside -180 to
            180. An infinite value is accepted: it sets no limit on its side.
    """
    # A NaN west or east would make every longitude fall outside the bbox
    if len(bbox) != 4 or any(map(isnan, bbox)) or bbox[0] > bbox[2]:
        raise ValueError(
            f"bbox {bbox} is not four numbers, or has its south above its north: "
            "a bbox is (south, west, north, east)"
        )
    # An infinite west or east sets no limit
    if any(180 < abs(longitude) < inf for longitude in (bbox[1], bbox[3])):
        raise ValueError(
            f"bbox {bbox} has a west or an east outside -180 to 180. A bbox is (south, "
            "west, north, east). Its west is larger than its east when it crosses "
            "longitude 180, such as (-20, 177, -16, -178) for Fiji"
        )


def check_bbox_and_node_modes_cut_by_bbox(
    bbox: Sequence[float] | None, node_modes_cut_by_bbox: list[str] | None
) -> None:
    """Check these two arguments before the load of a network. So a user who makes a
    mistake gets the error at once, and not after the download of a large file.

    Args:
        bbox: `(south, west, north, east)`, in degrees, or None.
        node_modes_cut_by_bbox: The names of the node modes that the bbox cuts, or
            None.

    Raises:
        TypeError: `node_modes_cut_by_bbox` is a string.
        ValueError: The bbox is not valid (`check_bbox`), or
            `node_modes_cut_by_bbox` is given without a bbox.
    """
    check_is_not_string(node_modes_cut_by_bbox, "node_modes_cut_by_bbox")
    if bbox is not None:
        check_bbox(bbox)
    elif node_modes_cut_by_bbox is not None:
        raise ValueError(
            "node_modes_cut_by_bbox names the node modes that a bbox cuts: pass a "
            "bbox with it"
        )


def is_inside_bbox(
    latitude: float, longitude: float, bbox: Sequence[float]
) -> bool:
    """Return whether a point is inside a bbox, or on its border.

    Args:
        latitude, longitude: The point, in the unit of the bbox.
        bbox: `(south, west, north, east)`. A bbox whose west is larger than its
            east crosses longitude 180: it holds the longitudes from the west up to
            180 and from -180 up to the east.
    """
    south, west, north, east = bbox
    if west <= east:
        is_in_longitudes = west <= longitude <= east
    else:
        is_in_longitudes = longitude >= west or longitude <= east
    return south <= latitude <= north and is_in_longitudes


def select_part(
    arrays: dict[str, array | memoryview],
    metadata: dict,
    *,
    node_modes: list[str] | None = None,
    classes: Iterable[str] | None = None,
    bbox: Sequence[float] | None = None,
    node_modes_cut_by_bbox: list[str] | None = None,
    min_node_count_of_component: int | None = (
        MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART
    ),
    travel_profiles: list[str] | None = None,
    parent_file: str | os.PathLike | None = None,
) -> tuple[dict[str, array | memoryview], dict]:
    """Return the network arrays and the header of a part of a network. The module
    docstring gives the steps.

    Args:
        arrays: The network arrays, in the order of a network file, as
            `network_file.read` or `GeoGraph._get_network_arrays` returns them. The
            function does not change them.
        metadata: The header of the network, from the same call.
        node_modes: The names of the node modes to keep. None keeps every node mode.
        classes: The names of the classes of the edges to keep. None keeps every
            edge.
        bbox: `(south, west, north, east)`, in degrees. A west larger than the east
            crosses longitude 180. A node of a node mode that the bbox cuts is kept
            when it is inside the bbox. None cuts no node.
        node_modes_cut_by_bbox: The names of the node modes that the bbox cuts. None
            lets the bbox cut every node mode.
        min_node_count_of_component: The smallest number of nodes of a kept strongly
            connected component. None keeps the largest component only. 0 keeps every
            node and every edge.
        travel_profiles: The names of the travel profiles to keep. None keeps every
            travel profile.
        parent_file: The path of the network file that the arrays come from, or None
            when they come from no file. The header of the part records the name of this
            file, so that a reader of the part knows which network it was cut from.

    Returns:
        `(arrays, metadata)` of the part, as `network_file.write` and
        `GeoGraph._from_network_arrays` take them. An array of the part may be an
        array of the network, or a view of it.

    Raises:
        TypeError: `node_modes`, `classes`, `node_modes_cut_by_bbox` or
            `travel_profiles` is a string.
        ValueError: The bbox is not valid (`check_bbox`), or
            `node_modes_cut_by_bbox` is given without a bbox. A name of `node_modes`,
            `node_modes_cut_by_bbox`, `classes` or `travel_profiles` is not in the
            network, or `travel_profiles` is empty. Or the part holds no node.
    """
    check_is_not_string(classes, "classes")
    if classes is not None:
        classes = list(classes)  # an iterator would be read once only
    is_class_kept = _flag_kept_classes(metadata, classes)
    check_is_not_string(travel_profiles, "travel_profiles")
    travel_profile_table = metadata.get("travel_profiles")
    if travel_profiles is not None:
        travel_profiles = list(travel_profiles)  # an iterator is read once only
        travel_profile_table, access_translation = select_travel_profiles(
            travel_profile_table, travel_profiles
        )
    check_bbox_and_node_modes_cut_by_bbox(bbox, node_modes_cut_by_bbox)
    node_count = len(arrays["node_first_edge_ids"]) - 1
    node_mode_table, node_mode_ids = network_file.read_node_mode_table_and_ids(
        metadata, node_count
    )
    node_mode_names = list_node_mode_names(
        node_mode_table, node_modes or (), "node_modes"
    )
    list_node_mode_names(  # only to refuse a name that the network lacks
        node_mode_table, node_modes_cut_by_bbox or (), "node_modes_cut_by_bbox"
    )
    is_node_mode_kept = [
        node_modes is None or name in node_modes for name in node_mode_names
    ]
    kept_node_mode_table = [
        row
        for row, is_kept in zip(node_mode_table, is_node_mode_kept)
        if is_kept
    ]
    part = dict(arrays)
    # The id of a node in the network, which the node keeps in the part. The
    # junctions of step 3 also read it.
    if "external_node_ids" not in part:
        part["external_node_ids"] = array("q", range(node_count))
    # The id of the node mode of each node, in the rows of `node_mode_table`
    part["node_mode_ids"] = node_mode_ids
    with log_step(
        logger,
        "select the nodes and the edges of the part",
        assembly.count_nodes_and_edges(part),
    ) as counts:
        # 1. and 2. Flag the node modes, and cut by the bbox and by the classes
        is_node_kept = _flag_nodes_by_node_mode_and_bbox(
            part,
            bbox,
            is_node_mode_kept,
            [
                node_modes_cut_by_bbox is None or name in node_modes_cut_by_bbox
                for name in node_mode_names
            ],
        )
        # An edge without a class has the id NO_CLASS_ID, which no name gives
        is_edge_kept = (
            None
            if is_class_kept is None
            else bytes(part["edge_class_ids"]).translate(is_class_kept)
        )
        if travel_profiles is not None:
            access = bytes(part["edge_travel_profile_access"]).translate(
                access_translation
            )
            part["edge_travel_profile_access"] = array("B", access)
            # An edge of the access 0 is open to no travel profile of the part
            is_open = access.translate(bytes([0]) + bytes([1]) * 255)
            is_edge_kept = (
                is_open
                if is_edge_kept is None
                else intersect_flags(is_edge_kept, is_open)
            )
        travel_profile_count = len(travel_profile_table or ())
        if is_class_kept is not None:
            kept_node_mode_ids = set(compress(node_mode_ids, is_node_kept))
            _warn_when_classes_drop_the_road_connectors(
                metadata["classes"],
                classes,
                [
                    node_mode_names[node_mode_id]
                    for node_mode_id in sorted(kept_node_mode_ids)
                ],
            )
            is_edge_kept = keep_paths_to_hubs_and_ferries(
                part,
                metadata,
                node_mode_table,
                travel_profile_count,
                is_node_kept,
                is_edge_kept,
                min_node_count_of_component,
            )
        # 3. Keep the strongly connected components. 0 keeps every node and edge.
        labels = None
        if min_node_count_of_component != 0 and travel_profile_count > 1:
            (
                part["edge_travel_profile_access"],
                is_node_kept,
                is_edge_kept,
            ) = _keep_components_of_each_travel_profile(
                part,
                is_node_kept,
                is_edge_kept,
                travel_profile_count,
                min_node_count_of_component,
            )
        elif min_node_count_of_component != 0:
            is_node_kept, labels = _flag_nodes_of_kept_components(
                part, is_node_kept, is_edge_kept, min_node_count_of_component
            )
        # 4. Select the part
        part = select_nodes_and_edges(part, is_node_kept, is_edge_kept, labels)
        counts.update(assembly.count_nodes_and_edges(part, "kept_"))
    if len(part["node_first_edge_ids"]) == 1:
        raise ValueError(
            f"The part holds no node: no component of "
            f"{min_node_count_of_component} nodes or more has these node modes "
            "and classes"
            + (f" inside the bbox {bbox}" if bbox is not None else "")
            + ". A bbox is (south, west, north, east)"
        )
    # 5. Build the header
    if travel_profile_table and _has_no_road(
        part, metadata.get("classes") or []
    ):
        travel_profile_table = None
        del part["edge_travel_profile_access"]
    # Some metrics have no meaning in the part:
    # - A part for cars only leaves out the hours of a truck, whose row has the key
    #   `travel_profile`.
    # - A part without roads has no travel profiles. So it leaves out a metric that has
    #   one weight for a car and another one for a bike. Only the row of such a metric has
    #   the key `definition`.
    metric_table = list(metadata.get("metrics") or ())
    travel_profiles_of_part = {r["name"] for r in travel_profile_table or ()}
    for row in list(metric_table):
        if (
            row.get("travel_profile") not in {None, *travel_profiles_of_part}
            if travel_profiles_of_part
            else "definition" in row
        ):
            metric_table.remove(row)
            part.pop(f"metric_{row['name']}", None)
    node_mode_ids = bytes(part.pop("node_mode_ids"))
    removed_sources = _find_used_sources(node_mode_table) - _find_used_sources(
        kept_node_mode_table
    )
    build_metadata = {
        key: value
        for key, value in metadata.items()
        if key not in network_file.RESERVED_METADATA_KEYS
        and key != "description"
    }
    if "sources" in build_metadata:
        build_metadata["sources"] = [
            source
            for source in build_metadata["sources"]
            if source.get("name") not in removed_sources
        ]
    build_metadata["selection"] = {
        "node_modes": None if node_modes is None else list(node_modes),
        "classes": classes,
        "bbox": None if bbox is None else list(bbox),
        "node_modes_cut_by_bbox": (
            None
            if node_modes_cut_by_bbox is None
            else list(node_modes_cut_by_bbox)
        ),
        "min_node_count_of_component": min_node_count_of_component,
    }
    # A selection without `travel_profiles` gives the record that a network
    # without travel profiles gives, so its part has the same file
    if travel_profiles is not None:
        build_metadata["selection"]["travel_profiles"] = list(travel_profiles)
    if parent_file is not None:
        build_metadata["selection"]["parent_file_name"] = os.path.basename(
            parent_file
        )
    return part, network_file.build_header_metadata(
        build_metadata,
        node_mode_table=kept_node_mode_table,
        # The ids of the node modes in the rows of the kept node mode table
        node_mode_ids=build_node_mode_ids(
            [
                {"node_count": node_mode_ids.count(node_mode_id)}
                for node_mode_id, is_kept in enumerate(is_node_mode_kept)
                if is_kept
            ]
        ),
        metric_table=metric_table,
        class_table=metadata.get("classes"),
        travel_profile_table=travel_profile_table,
        geograph_defaults=metadata,
    )


def _flag_nodes_by_node_mode_and_bbox(
    part, bbox, is_node_mode_kept, is_node_mode_cut
):
    """One byte for each node of steps 1 and 2: 1 for a node of a kept node mode
    that the bbox keeps, 0 for another node. The bbox keeps each node of a node mode
    that it does not cut, and each node inside it."""
    node_mode_ids = bytes(part["node_mode_ids"])
    is_node_mode_kept_whole = [
        is_kept and (bbox is None or not is_cut)
        for is_kept, is_cut in zip(is_node_mode_kept, is_node_mode_cut)
    ]
    # First flag the nodes that the bbox does not cut. `bytes.translate` gives each node the
    # byte of its node mode, in C. The search below then adds the nodes inside the bbox
    is_node_kept = bytearray(
        node_mode_ids.translate(
            bytes(is_node_mode_kept_whole).ljust(256, b"\0")
        )
    )
    if bbox is None:
        return is_node_kept
    is_node_mode_searched = list(map(and_, is_node_mode_kept, is_node_mode_cut))
    for node_id in find_nodes_inside_bbox(
        part["node_points"], node_mode_ids, is_node_mode_searched, bbox
    ):
        is_node_kept[node_id] = 1
    return is_node_kept


def find_nodes_inside_bbox(
    node_points: array | memoryview,
    node_mode_ids: bytes,
    is_node_mode_searched: Sequence[bool],
    bbox: Sequence[float],
) -> Iterator[int]:
    """Yield the ids of the nodes that are inside a bbox, from the lowest to the highest.
    The search reads only the nodes near the bbox. Step 2 of the module docstring
    explains how.

    Args:
        node_points: The latitude, then the longitude, of each node, as a network file
            stores them. The nodes must be in the order of a network file.
        node_mode_ids: The node mode id of each node.
        is_node_mode_searched: One value for each node mode. With False, the function
            yields no node of this node mode. Example: `[True, False]` searches the
            roads, and not the ports, when the node modes are `road` and `port`.
        bbox: `(south, west, north, east)`, in degrees, as in `is_inside_bbox`.
    """
    node_points = memoryview(node_points)
    latitudes, longitudes = node_points[0::2], node_points[1::2]
    units_per_degree = get_units_per_degree(node_points)
    # Points in int32 are rounded to 1e-7 degree. The sides of the bbox are rounded in the
    # same way, so that a node on a side is inside
    if units_per_degree != 1:
        bbox = list(map(round_to_stored_degrees, bbox))
    curve_ranges = find_curve_ranges_that_cover(bbox)
    first_node_id = 0
    for node_mode_id, is_searched in enumerate(is_node_mode_searched):
        end_node_id = first_node_id + node_mode_ids.count(node_mode_id)
        if is_searched:
            for node_ids in _find_ranges_of_node_ids(
                node_points, range(first_node_id, end_node_id), curve_ranges
            ):
                for node_id in node_ids:
                    if is_inside_bbox(
                        latitudes[node_id] / units_per_degree,
                        longitudes[node_id] / units_per_degree,
                        bbox,
                    ):
                        yield node_id
        first_node_id = end_node_id


def _find_ranges_of_node_ids(node_points, node_ids, curve_ranges):
    """Yield the ranges of node ids that `curve_ranges` can hold. `node_ids` is the range
    of the ids of one node mode, whose nodes are sorted along the Hilbert curve.

    Example: the nodes 0 to 5 have the positions 0, 1, 5, 13, 13 and 15 on the curve. The
    curve ranges (1, 3) and (13, 15) hold the positions 1 to 2 and 13 to 14. They give the
    node ids `range(1, 2)` and `range(3, 5)`."""
    # A binary search has a cost too: for one curve range, the two searches compute about
    # 30 positions on the curve. In this time, the caller can compare about 500 nodes with
    # the bbox. So with few nodes, the caller compares all of them
    if len(node_ids) < 500 * len(curve_ranges):
        yield node_ids
        return
    find_position_of_node = partial(get_key_of_node, node_points)
    for first_position, end_position in curve_ranges:
        # Two indexes in `node_ids`
        first = bisect_left(node_ids, first_position, key=find_position_of_node)
        end = bisect_left(
            node_ids, end_position, first, key=find_position_of_node
        )
        yield node_ids[first:end]


def _flag_nodes_of_kept_components(
    part, is_node_kept, is_edge_kept, min_node_count_of_component
):
    """Step 3: `(is_node_kept, labels)`, one value for each node of the network.
    The components are the components of the graph of the flagged nodes and edges.
    `labels` gives the number of the component of each kept node."""
    node_first_edge_ids, edge_destination_node_ids, _, node_runs, *_ = (
        select_edges(
            part["node_first_edge_ids"],
            part["edge_destination_node_ids"],
            is_node_kept,
            is_edge_kept,
        )
    )
    is_kept_in_graph, labels_in_graph = keep_strongly_connected_components(
        node_first_edge_ids,
        edge_destination_node_ids,
        min_node_count_of_component,
    )
    labels_in_graph = memoryview(labels_in_graph).cast("B").cast("i")
    # The node runs give the position in the network of each node of the graph
    is_node_kept = bytearray(len(is_node_kept))
    labels = array("i", bytes(4 * len(is_node_kept)))
    graph_node_id = 0
    for first, last in node_runs:
        next_graph_node_id = graph_node_id + last - first
        is_node_kept[first:last] = is_kept_in_graph[
            graph_node_id:next_graph_node_id
        ]
        memoryview(labels)[first:last] = labels_in_graph[
            graph_node_id:next_graph_node_id
        ]
        graph_node_id = next_graph_node_id
    return assembly.keep_junctions_whole(
        part["external_node_ids"], part["node_mode_ids"], is_node_kept, labels
    )


def _keep_components_of_each_travel_profile(
    part,
    is_node_kept,
    is_edge_kept,
    travel_profile_count,
    min_node_count_of_component,
):
    """Step 3 with two travel profiles or more: `(edge_travel_profile_access,
    is_node_kept, is_edge_kept)`, one value for each edge or node of the network.
    The search runs on the graph of the flagged nodes and edges, so its time follows
    the size of the part and not the size of the network."""
    (
        node_first_edge_ids,
        edge_destination_node_ids,
        _,
        node_runs,
        edge_runs,
        *_,
    ) = select_edges(
        part["node_first_edge_ids"],
        part["edge_destination_node_ids"],
        is_node_kept,
        is_edge_kept,
    )
    access_in_graph, is_node_kept_in_graph, is_edge_kept_in_graph = (
        assembly.keep_components_of_each_travel_profile(
            node_first_edge_ids,
            edge_destination_node_ids,
            _take_runs(part["external_node_ids"], node_runs),
            _take_runs(part["node_mode_ids"], node_runs),
            _take_runs(part["edge_travel_profile_access"], edge_runs),
            travel_profile_count,
            min_node_count_of_component,
        )
    )
    node_count = len(is_node_kept)
    edge_count = len(part["edge_destination_node_ids"])
    return (
        array("B", _put_runs(access_in_graph, edge_runs, edge_count)),
        _put_runs(is_node_kept_in_graph, node_runs, node_count),
        _put_runs(is_edge_kept_in_graph, edge_runs, edge_count),
    )


def _flag_kept_classes(metadata, classes):
    """One byte for each class id from 0 to 255: 1 when `classes` names the class, and
    0 otherwise. `bytes.translate` then flags the kept edges in one pass in C. None
    when `classes` is None: every edge stays."""
    if classes is None:
        return None
    class_names = [row["name"] for row in metadata.get("classes") or ()]
    unknown = [name for name in classes if name not in class_names]
    if unknown:
        raise ValueError(
            f"classes names unknown classes {unknown}: the classes of the network "
            f"are {class_names}"
        )
    return bytes(
        class_id < len(class_names) and class_names[class_id] in classes
        for class_id in range(256)
    )


def _warn_when_classes_drop_the_road_connectors(
    class_table, classes, node_mode_names_of_part
):
    """Warn a user who lists the classes of roads to keep, and forgets the class
    `road_connector`.

    A "hub" is a port, an airport or a rail terminal. The edges between the hubs and the
    roads have the class `road_connector`. With `classes=["motorway", "primary"]`, the part
    has its roads and its ports, but no edge between them. A route from a road to a port
    would then fail, far from the mistake.

    Args:
        class_table: The row of each class of the network.
        classes: The names of the classes to keep, from the call of the user.
        node_mode_names_of_part: The names of the node modes that the part has. Without a
            hub among them, the part needs no connector, and there is no warning.
    """
    hub_node_modes = [
        name for name in node_mode_names_of_part if name in HUB_NODE_MODES
    ]
    edge_mode_of_each_class = {
        row["name"]: row["edge_mode"] for row in class_table
    }
    if (
        hub_node_modes
        and "road_connector" in edge_mode_of_each_class
        and "road_connector" not in classes
        and any(edge_mode_of_each_class[name] == "road" for name in classes)
    ):
        warnings.warn(
            "`classes` has no 'road_connector', the class of the edges between the "
            f"roads and the hubs ({', '.join(hub_node_modes)}). So no route can go from "
            "a road to a hub. Start from all the classes, and leave "
            "out the roads that you do not want: classes=[name for name in "
            "network.classes if name not in (...)]. For a part without hubs, give "
            "`node_modes` without them, such as node_modes=['road'].",
            stacklevel=4,  # the line where the user calls `select`
        )


def _has_no_road(part, class_table):
    """Whether every edge of the part is a railway, a sea lane or a flight. An edge
    without a class can be a road."""
    edge_modes = {
        class_id: row["edge_mode"] for class_id, row in enumerate(class_table)
    }
    return "edge_class_ids" in part and all(
        edge_modes.get(class_id) in ("rail", "sea", "air")
        for class_id in set(bytes(part["edge_class_ids"]))
    )


def _find_used_sources(node_mode_table):
    """The names of the sources that the rows of a node mode table name."""
    return {
        name
        for row in node_mode_table
        for key in ("source", "edge_source")
        for name in network_file.list_cited_sources(row, key)
    }


def select_nodes_and_edges(
    arrays: dict[str, array | memoryview],
    is_node_kept: bytes | bytearray,
    is_edge_kept: bytes | bytearray | None,
    labels: array | None = None,
) -> dict[str, array | memoryview]:
    """Return the arrays of a part of a network: the kept nodes, and the kept edges
    between two kept nodes.

    `select_edges` computes the arrays whose values change, such as the destination of
    each edge, because the nodes get new ids. For the other arrays, it gives "runs": the
    ranges of positions of the network that the part keeps
    (`scgraph/cpp/src/edge_selection.hpp` explains them). An array that keeps one run
    is a slice of the array of the network.

    Args:
        arrays: The arrays of the network, by name.
        is_node_kept: One byte for each node: 1 for a kept node, else 0.
        is_edge_kept: One byte for each edge: 1 for a kept edge, else 0. None keeps
            every edge between two kept nodes.
        labels: The number of the strongly connected component of each node, to drop
            the edges between two components. None keeps these edges.
    """
    (
        node_first_edge_ids,
        edge_destination_node_ids,
        edge_first_shape_point_ids,
        node_runs,
        edge_runs,
        shape_point_runs,
        edges_with_dropped_reverse_edge,
    ) = select_edges(
        arrays["node_first_edge_ids"],
        arrays["edge_destination_node_ids"],
        is_node_kept,
        is_edge_kept,
        labels,
        arrays.get("edge_first_shape_point_ids"),
        arrays.get("edge_has_reversed_shape"),
    )
    selected = {
        "node_first_edge_ids": node_first_edge_ids,
        "edge_destination_node_ids": edge_destination_node_ids,
    }
    if edge_first_shape_point_ids is not None:
        selected["edge_first_shape_point_ids"] = edge_first_shape_point_ids
    # Each other array follows the runs of its entity. A point is two values.
    for entity, runs in (
        ("node", node_runs),
        ("edge", edge_runs),
        ("shape_point", shape_point_runs),
    ):
        for name in network_file.list_arrays_of_entity(arrays, entity):
            selected[name] = _take_runs(
                arrays[name],
                runs,
                network_file.get_array_format(name).value_count,
            )
    if edges_with_dropped_reverse_edge:
        _copy_shapes_of_dropped_reverse_edges(
            selected, arrays, edges_with_dropped_reverse_edge
        )
    return selected


def _copy_shapes_of_dropped_reverse_edges(
    part, arrays, edges_with_dropped_reverse_edge
):
    """Give each kept edge whose reverse edge the part drops its own shape points:
    the points of the reverse edge, read backwards. The edge then has no reversed
    shape. The loop visits these edges only, and copies the other values in slices.
    """
    starts, points = part["edge_first_shape_point_ids"], memoryview(
        part["shape_points"]
    )
    network_starts = arrays["edge_first_shape_point_ids"]
    network_points = memoryview(arrays["shape_points"])
    new_starts, new_points = array("i"), array(points.format)
    has_reversed_shape = array("B", part["edge_has_reversed_shape"])
    # The first edge of the part not copied yet, and the points added before it
    next_edge, added_points = 0, 0
    for edge, reverse_edge in edges_with_dropped_reverse_edge:
        new_starts.extend(
            map(add, starts[next_edge : edge + 1], repeat(added_points))
        )
        new_points.frombytes(
            points[2 * starts[next_edge] : 2 * starts[edge]].cast("B")
        )
        first, last = network_starts[reverse_edge : reverse_edge + 2]
        for point_id in range(last - 1, first - 1, -1):
            new_points.extend(network_points[2 * point_id : 2 * point_id + 2])
        added_points += last - first
        has_reversed_shape[edge] = 0
        next_edge = edge + 1
    new_starts.extend(map(add, starts[next_edge:], repeat(added_points)))
    new_points.frombytes(points[2 * starts[next_edge] :].cast("B"))
    part["edge_first_shape_point_ids"] = new_starts
    part["shape_points"] = new_points
    part["edge_has_reversed_shape"] = has_reversed_shape


def _put_runs(taken, runs, count):
    """The reverse of `_take_runs`, for arrays of bytes: `count` bytes, with the
    values of `taken` at the positions of `runs` and 0 at the other positions.
    """
    values = bytearray(count)
    index_in_taken = 0
    for first, last in runs:
        next_index = index_in_taken + last - first
        values[first:last] = taken[index_in_taken:next_index]
        index_in_taken = next_index
    return values


def _take_runs(values, runs, width=1):
    """The values of `values` at the positions of `runs`, in order. A run
    (first, last) holds the positions first to last - 1, and a position holds
    `width` values (2 in an array of points). One run is a slice of `values`: a view
    of a memoryview, and a copy of an array. Otherwise, the runs are copied one after
    the other into a new array.
    """
    if len(runs) == 1:
        first, last = runs[0]
        return values[width * first : width * last]
    values = memoryview(values)
    taken = array(values.format)
    for first, last in runs:
        taken.frombytes(values[width * first : width * last].cast("B"))
    return taken
