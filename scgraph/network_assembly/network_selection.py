"""The selection of a part of a network: the arrays of the nodes and edges that a use
keeps.

WHAT IT ANSWERS

A network can hold more than a use needs. An example is the roads, the railways and
the sea lanes of a continent, when a study needs the roads of one country.
`select_part` takes the network arrays and the header of a network. It returns the
arrays and the header of a part of the network, in the same form. `GeoGraph.select`
and `derive_network_file` call it. A part keeps:

- the nodes of the node modes of `node_modes`. The node mode of a node is the kind
  of place where the node is, such as `road` or `port`;
- the edges of the classes of `classes`. The class of an edge is its kind, such as
  `motorway`;
- the nodes inside a bbox. A bbox is a rectangle of latitudes and longitudes:
  `(south, west, north, east)`, in degrees. The bbox cuts only the node modes of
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

1. Keep the node modes. `select_edges` finds the nodes of the kept node modes, and
   the edges between them. An array that keeps one range of positions of a mapped
   file stays a view of the file, without a copy.
2. Cut by the bbox and by the classes. A node of a node mode that the bbox cuts stays
   when it is inside the bbox. An edge stays when its two ends stay and its class is
   one of `classes`.
3. Keep each strongly connected component of at least `min_node_count_of_component`
   nodes, as a read of a source does. An edge between two components is dropped.
   None keeps the largest component only, and 0 keeps every node and every edge. The
   chains are not contracted again: a junction that lost a road in step 2 stays as a
   node.
4. Build the header. The node mode table holds the kept node modes, each with the
   count of its nodes. The class table and the metric table stay whole. Each node
   keeps its id in the network as its external node id.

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
  `node_modes_cut_by_bbox` and the `min_node_count_of_component` of the call. The
  selection of a part of a part records the last selection only;
- the other keys of the header of the network, except `description`. The description
  of a network names things that the part may not hold.
"""

import logging
from array import array
from collections.abc import Iterable, Sequence

from scgraph.geometry.coordinates import encode_coordinate, get_units_per_degree
from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_assembly import assembly
from scgraph.network_model import network_file
from scgraph.network_model.node_modes import (
    build_node_mode_ids,
    get_default_node_mode_table,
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
    """Refuse a bbox whose south is above its north, or whose west is beyond its
    east.

    Args:
        bbox: `(south, west, north, east)`, in degrees.

    Raises:
        ValueError: The bbox does not hold its four values in this order. A value
            that is not a number (NaN) also raises it.
    """
    south, west, north, east = bbox
    # A NaN fails each comparison, so it fails this test too
    if not (south <= north and west <= east):
        raise ValueError(
            f"bbox {bbox} has its south above its north, or its west beyond "
            "its east: a bbox is (south, west, north, east)"
        )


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
        bbox: `(south, west, north, east)`, in degrees. A node of a node mode that
            the bbox cuts is kept when it is inside the bbox. None cuts no node.
        node_modes_cut_by_bbox: The names of the node modes that the bbox cuts. None
            lets the bbox cut every node mode.
        min_node_count_of_component: The smallest number of nodes of a kept strongly
            connected component. None keeps the largest component only. 0 keeps every
            node and every edge.

    Returns:
        `(arrays, metadata)` of the part, as `network_file.write` and
        `GeoGraph._from_network_arrays` take them. An array of the part may be an
        array of the network, or a view of it.

    Raises:
        TypeError: `node_modes`, `classes` or `node_modes_cut_by_bbox` is a string.
        ValueError: The bbox is not valid (`check_bbox`), or
            `node_modes_cut_by_bbox` is given without a bbox. A name of `node_modes`,
            `node_modes_cut_by_bbox` or `classes` is not in the network. Or the
            part holds no node.
    """
    check_is_not_string(classes, "classes")
    if classes is not None:
        classes = list(classes)  # an iterator would be read once only
    is_class_kept = _flag_kept_classes(metadata, classes)
    if bbox is not None:
        check_bbox(bbox)
    elif node_modes_cut_by_bbox is not None:
        raise ValueError(
            "node_modes_cut_by_bbox names the node modes that a bbox cuts: pass a "
            "bbox with it"
        )
    node_count = len(arrays["node_first_edge_ids"]) - 1
    node_mode_table = metadata.get("node_modes") or [
        {**get_default_node_mode_table()[0], "node_count": node_count}
    ]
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
    # components of step 3 also read it, to keep each junction whole.
    part.setdefault("external_node_ids", array("q", range(node_count)))
    with log_step(
        logger,
        "select the nodes and the edges of the part",
        assembly.count_nodes_and_edges(part),
    ) as counts:
        # 1. Keep the node modes
        if not all(is_node_mode_kept):
            part = _select_node_modes(
                part, build_node_mode_ids(node_mode_table), is_node_mode_kept
            )
        # The id of the node mode of each node in the part
        part["node_mode_ids"] = build_node_mode_ids(kept_node_mode_table)
        # 2. Cut by the bbox and by the classes
        if bbox is not None or classes is not None:
            part = assembly.renumber_nodes(
                part,
                _list_nodes_that_the_bbox_keeps(
                    part,
                    bbox,
                    {
                        node_mode_id
                        for node_mode_id, row in enumerate(kept_node_mode_table)
                        if node_modes_cut_by_bbox is None
                        or row.get("name") in node_modes_cut_by_bbox
                    },
                ),
                keeps_edge_order=True,
                # An edge without a class has the id NO_CLASS_ID, which no name
                # gives
                is_edge_kept=(
                    None
                    if is_class_kept is None
                    else bytes(part["edge_class_ids"]).translate(is_class_kept)
                ),
            )
        counts.update(assembly.count_nodes_and_edges(part, "kept_"))
    # 3. Keep the strongly connected components
    part = assembly.keep_components(
        part, min_node_count_of_component, keeps_edge_order=True
    )
    if len(part["node_first_edge_ids"]) == 1:
        raise ValueError(
            f"The part holds no node: no component of "
            f"{min_node_count_of_component} nodes or more has these node modes "
            "and classes inside the bbox"
        )
    # 4. Build the header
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
    header = network_file.build_header_metadata(
        build_metadata,
        node_mode_table=[
            {key: value for key, value in row.items() if key != "node_count"}
            for row in kept_node_mode_table
        ],
        node_mode_ids=part.pop("node_mode_ids"),
        metric_table=metadata.get("metrics"),
        class_table=metadata.get("classes"),
    )
    header.update(
        (key, metadata[key])
        for key in network_file.GEOGRAPH_DEFAULT_KEYS
        if key in metadata
    )
    return part, header


def _list_nodes_that_the_bbox_keeps(part, bbox, cut_node_mode_ids):
    """The ids of the kept nodes of step 2, in rising order: each node of a node mode
    that the bbox does not cut, and each node inside the bbox. Without a bbox, every
    node."""
    node_points = memoryview(part["node_points"])
    latitudes, longitudes = node_points[0::2], node_points[1::2]
    if bbox is None:
        return array("i", range(len(latitudes)))
    # The bbox takes the unit of the points: degrees, or int32 units of 1e-7 degree
    if get_units_per_degree(node_points) != 1:
        bbox = [encode_coordinate(degrees) for degrees in bbox]
    south, west, north, east = bbox
    return array(
        "i",
        (
            node_id
            for node_id, node_mode_id in enumerate(part["node_mode_ids"])
            if node_mode_id not in cut_node_mode_ids
            or (
                south <= latitudes[node_id] <= north
                and west <= longitudes[node_id] <= east
            )
        ),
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


def _find_used_sources(node_mode_table):
    """The names of the sources that the rows of a node mode table name."""
    return {row.get("source") for row in node_mode_table} | {
        row.get("edge_source") for row in node_mode_table
    }


def _select_node_modes(arrays, node_mode_ids, is_node_mode_kept):
    """The arrays of the nodes of the kept node modes, and of the edges between them.

    `node_mode_ids` gives the node mode id of each node, and `is_node_mode_kept` is
    True for each node mode that the part keeps. `select_edges` computes the arrays
    whose values change. For the other arrays, it gives runs: the ranges of positions
    of the network that the part keeps (`scgraph/cpp/src/edge_selection.hpp` explains
    them). An array that keeps one run is a slice of the array of the network.
    """
    (
        node_first_edge_ids,
        edge_destination_node_ids,
        edge_first_shape_point_ids,
        node_runs,
        edge_runs,
        shape_point_runs,
    ) = select_edges(
        arrays["node_first_edge_ids"],
        arrays["edge_destination_node_ids"],
        node_mode_ids,
        is_node_mode_kept,
        arrays.get("edge_first_shape_point_ids"),
    )
    selected = {
        "node_first_edge_ids": node_first_edge_ids,
        "edge_destination_node_ids": edge_destination_node_ids,
    }
    if edge_first_shape_point_ids is not None:
        selected["edge_first_shape_point_ids"] = edge_first_shape_point_ids
    # Each other array, the runs that it follows, and its values per position
    for name, runs, width in (
        *(
            (name, edge_runs, 1)
            for name in arrays
            if name.startswith("metric_")
        ),
        ("edge_class_ids", edge_runs, 1),
        *((name, edge_runs, 1) for name in network_file.EDGE_ELEVATION_ARRAYS),
        ("node_points", node_runs, 2),
        ("external_node_ids", node_runs, 1),
        ("node_elevations_m", node_runs, 1),
        ("edge_has_reversed_shape", edge_runs, 1),
        ("shape_points", shape_point_runs, 2),
    ):
        if name in arrays:
            selected[name] = _take_runs(arrays[name], runs, width)
    return selected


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
