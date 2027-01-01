"""
Read and write `.scgraph` network files. `ARCHITECTURE.md`, section 7 (*Network File
Format*), specifies the format.

A file has these parts, in this order:

1. the 8 bytes `SCGRAPH1`;
2. the SHA-256 digest of every byte from byte 40 to the end of the file (32 bytes);
3. the length of the JSON header, as a little-endian uint64;
4. the JSON header, then zeros up to a multiple of 64 bytes;
5. the arrays, in little-endian order. The header gives the offset of each array,
   and each array starts at a multiple of 64 bytes.

The edges are stored by origin, in Compressed Sparse Row (CSR) arrays. The edges of
node `u` go to the nodes `edge_destination_node_ids[node_first_edge_ids[u]:node_first_edge_ids[u + 1]]`, in the order that a
search visits them. `metric_length` holds the length of each edge at the same
positions.

The node mode of a node is the kind of place where the node is: road, port, and so on.
The nodes of a file are sorted by node mode, in the order of the rows of
`metadata["node_modes"]`. Each row gives the `node_count` of its node mode. Example: the
rows `road` (3 nodes) and `port` (1 node) give the node mode `road` to the nodes 0 to 2,
and `port` to the node 3.

A metric is one weight for every edge, under a name. The header lists the metrics of
the file in `metadata["metrics"]`, and `length` is the first one. The file holds one
array `metric_<name>` for each metric. Example: a file with the metrics `length` and
`travel_time` holds `metric_length` and `metric_travel_time`. A metric by travel
profile has no array: its row has a `definition`, the arguments of `create_metric`.

This module is internal. Its functions are `read`, `write`, `get_scgraph_info`,
`check_content`, `build_header_metadata` and `list_cited_sources`.
`read_node_mode_table_and_ids` gives the node mode id of each node from the rows of
the header. `ARRAYS` gives the format of each array of a network, and
`get_array_format` gives the format of one array, also for the weights of a metric.
`list_arrays_of_entity` lists the arrays of the nodes, of the edges or of the shape
points.
"""

import hashlib
import json
import mmap
import os
import sys
from array import array
from datetime import datetime
from typing import NamedTuple

from scgraph.infrastructure import files
from scgraph.geometry.coordinates import COORDINATE_DTYPES, get_units_per_degree
from scgraph.geometry.hilbert import NODE_ORDER
from scgraph.network_model.node_modes import (
    build_node_mode_ids,
    check_node_mode_count,
    get_default_node_mode_table,
)
from scgraph.infrastructure.array_checks import is_sorted
from scgraph.network_model.travel_profile_access import (
    OPEN_TO_EVERY_TRAVEL_PROFILE,
    check_travel_profile_table,
    has_valid_travel_profile_access,
)

try:
    from scgraph.cpp import remove_reversed_shapes
except ImportError:
    from scgraph.network_model.reversed_shapes import remove_reversed_shapes

MAGIC = b"SCGRAPH1"
# The coordinate system of every network file: WGS84 latitude and longitude
CRS = "EPSG:4326"
FORMAT_VERSION = 1
# dtype -> array typecode
DTYPES = {
    "int16": "h",
    "int32": "i",
    "int64": "q",
    "float32": "f",
    "float64": "d",
    "uint8": "B",
    "uint16": "H",
}


class ArrayFormat(NamedTuple):
    """The format of one array of a network."""

    # The thing that each value of the array describes: "node", "edge" or
    # "shape_point"
    entity: str
    # The dtypes that the array may have
    dtypes: tuple[str, ...]
    # Whether a network file holds the array. A read of a source also builds
    # arrays that a file does not hold, and `write` leaves them out.
    is_in_file: bool = True
    # Whether every edge of a contracted chain has the same value. The
    # contraction keeps a node where the value changes, and a contracted edge
    # gets the value of its members.
    is_equal_along_chain: bool = False
    # The value of an edge that has no data in this array, such as a flight. A
    # join and a geograph carry the array only with such a value. None for an
    # array with its own rule (the lengths, the elevations), or that no later
    # step reads.
    value_without_data: int | None = None
    # How many values the array holds for each thing. A length of an edge is 1 value. The
    # point of a node is 2 values: its latitude and its longitude
    value_count: int = 1


# The value of `edge_class_ids` for an edge without a class. The id of a class is
# below it: a network holds 255 classes at most.
NO_CLASS_ID = 255
# The format of each array of a network, by name. `write` stores the arrays in the
# order of this table: the graph that a search reads, the class of each edge, the
# nodes, then the edge shapes, if any.
# node_first_edge_ids: the id of the first edge of each node, then the count of the
# edges. edge_first_shape_point_ids: the same for the shape points of each edge.
# metric_length: the length of each edge. The array `metric_<name>` of another metric
# is not listed here: it has the format of metric_length (see `get_array_format`),
# and it is stored after metric_length.
# edge_class_ids (optional): for each edge, the position of its class in
# metadata["classes"], or NO_CLASS_ID for an edge without a class.
# edge_travel_profile_access (optional, with metadata["travel_profiles"]): for each
# edge, the bits of the travel profiles that may take it, or 255 for every travel
# profile (`scgraph.network_model.travel_profile_access`).
# edge_speed_limits_in_hundredths_of_km_per_hour (optional): for each edge, the speed limit
# of the road in the direction of the edge, in hundredths of km/h: 5000 is 50 km/h, and 0 is
# an edge with no known speed limit. Hundredths keep a limit in miles per hour: 30 mph is
# 4828.
# edge_elevation_gains_dm, edge_elevation_losses_dm and node_elevations_m (optional,
# together): the elevation gain and loss of each edge in decimetres, and the
# elevation of each node in metres (`GeoGraph.add_elevations`).
# edge_steepest_grades_permille (optional, only with the three arrays above): the
# steepest grade of each edge in its direction, in permille.
# node_points and shape_points are arrays of points: the latitude of a point, then its
# longitude. Both arrays have the same dtype: float64 degrees, or int32 units of 1e-7
# degree (see `scgraph.geometry.coordinates`).
# external_node_ids (optional): the id of each node in its source.
# edge_has_reversed_shape (with the shapes): 1 for an edge with a reversed shape, which reads
# the shape of its reverse edge backwards (`scgraph/cpp/src/reversed_shapes.hpp`), and 0 for any other edge.
# The arrays outside a file: node_mode_ids, the node mode id of each node (a header
# gives the count of the nodes of each node mode); edge_is_bridge_or_tunnel, 1 for an
# edge on a bridge or in a tunnel (the elevations read it); edge_way_ids, the
# OpenStreetMap way of each edge (the turn restrictions read it).
ARRAYS = {
    "node_first_edge_ids": ArrayFormat("node", ("int32",)),
    "edge_destination_node_ids": ArrayFormat("edge", ("int32",)),
    "metric_length": ArrayFormat("edge", ("float64",)),
    "edge_class_ids": ArrayFormat(
        "edge",
        ("uint8",),
        is_equal_along_chain=True,
        value_without_data=NO_CLASS_ID,
    ),
    "edge_travel_profile_access": ArrayFormat(
        "edge",
        ("uint8",),
        is_equal_along_chain=True,
        value_without_data=OPEN_TO_EVERY_TRAVEL_PROFILE,
    ),
    "edge_speed_limits_in_hundredths_of_km_per_hour": ArrayFormat(
        "edge",
        ("uint16",),
        is_equal_along_chain=True,
        value_without_data=0,  # no known speed limit
    ),
    "edge_elevation_gains_dm": ArrayFormat("edge", ("uint16",)),
    "edge_elevation_losses_dm": ArrayFormat("edge", ("uint16",)),
    "edge_steepest_grades_permille": ArrayFormat("edge", ("uint16",)),
    "node_points": ArrayFormat("node", COORDINATE_DTYPES, value_count=2),
    "external_node_ids": ArrayFormat("node", ("int32", "int64")),
    "node_elevations_m": ArrayFormat("node", ("int16",)),
    "edge_first_shape_point_ids": ArrayFormat("edge", ("int32",)),
    "edge_has_reversed_shape": ArrayFormat(
        "edge", ("uint8",), value_without_data=0
    ),
    "shape_points": ArrayFormat(
        "shape_point", COORDINATE_DTYPES, value_count=2
    ),
    "node_mode_ids": ArrayFormat("node", ("uint8",), is_in_file=False),
    "edge_is_bridge_or_tunnel": ArrayFormat(
        "edge", ("uint8",), is_in_file=False, value_without_data=0
    ),
    "edge_way_ids": ArrayFormat("edge", ("int64",), is_in_file=False),
}
# The arrays whose values are the ids of other entities: the first edge of each
# node, the destination of each edge, the first shape point of each edge. A
# selection of nodes and edges computes them again.
_ARRAYS_OF_IDS_OF_OTHER_ENTITIES = frozenset(
    {
        "node_first_edge_ids",
        "edge_destination_node_ids",
        "edge_first_shape_point_ids",
    }
)
POINT_ARRAYS = tuple(name for name in ARRAYS if ARRAYS[name].value_count == 2)
EDGE_ELEVATION_ARRAYS = (
    "edge_elevation_gains_dm",
    "edge_elevation_losses_dm",
    "edge_steepest_grades_permille",
)
ELEVATION_ARRAYS = (*EDGE_ELEVATION_ARRAYS, "node_elevations_m")
# A file holds the three arrays of the shapes, or none of them
SHAPE_ARRAYS = (
    "edge_first_shape_point_ids",
    "edge_has_reversed_shape",
    "shape_points",
)
_ALIGN = 64
_PREAMBLE = 48  # magic, digest, header length


def check_class_count(class_count: int) -> None:
    """Refuse more classes than a network holds.

    Raises:
        ValueError: `class_count` is above NO_CLASS_ID. A class id is one byte, and
            NO_CLASS_ID is the id of no class.
    """
    if class_count > NO_CLASS_ID:
        raise ValueError(
            f"A network holds {NO_CLASS_ID} classes at most: got {class_count}"
        )


def list_arrays_of_entity(
    arrays: dict[str, array | memoryview], entity: str
) -> list[str]:
    """Return the names of the arrays whose values describe the nodes, the edges or
    the shape points, in the order of `ARRAYS`.

    The weights of each metric are an array of the edges. The list leaves out
    `node_first_edge_ids`, `edge_destination_node_ids` and
    `edge_first_shape_point_ids`. Their values are the ids of other entities, so a
    selection of nodes and edges computes them again. It copies the values of the
    listed arrays.

    Args:
        arrays: The arrays of a network, by name.
        entity: "node", "edge" or "shape_point".
    """
    return [
        name
        for name in _sort_names(arrays)
        if name not in _ARRAYS_OF_IDS_OF_OTHER_ENTITIES
        and getattr(get_array_format(name), "entity", None) == entity
    ]


def get_coordinate_dtype(arrays: dict[str, array | memoryview]) -> str:
    """Return the dtype of the coordinates in the arrays that `read` returns: "int32"
    or "float64"."""
    return (
        "int32"
        if get_units_per_degree(arrays["node_points"]) != 1
        else "float64"
    )


# The defaults of a `GeoGraph` that its header keeps. `save_as_scgraph` writes them
# and `load_from_scgraph` reads them back (`get_geograph_defaults`). A file without
# them (a file of a pipeline) gives the defaults of the constructor.
GEOGRAPH_DEFAULT_KEYS = (
    "default_off_graph_circuity",
    "default_snap_circuity",
)

# Header keys that scgraph writes or computes itself, which build metadata cannot set
RESERVED_METADATA_KEYS = frozenset(
    {
        *GEOGRAPH_DEFAULT_KEYS,
        "default_node_addition_circuity",
        "crs",
        "metrics",
        "node_modes",
        "classes",
        "travel_profiles",
        "node_order",
        "content_sha256",
        "format_version",
        "nodes",
        "edges",
        "coordinate_dtype",
        "has_shapes",
        "has_elevations",
        "has_speed_limits",
        "has_external_node_ids",
        "attribution",
        "data_up_to",
    }
)


def list_cited_sources(node_mode: dict, key: str) -> list:
    """Return the names of the sources that a row of a node mode table cites.

    A row cites one source by its name. A row of a join of networks cites a list of
    names: the sources of the rows that the join made one (`GeoGraph.join`).

    Args:
        node_mode: The row of the node mode.
        key: "source", the source of the node ids, or "edge_source", the source of
            the edges.

    Returns:
        The names, or an empty list when the row has no such key.
    """
    if key not in node_mode:
        return []
    cited = node_mode[key]
    return cited if isinstance(cited, list) else [cited]


def build_header_metadata(
    build_metadata: dict,
    *,
    node_mode_table: list[dict],
    node_mode_ids: bytes | array | memoryview,
    metric_table: list[dict] | None = None,
    class_table: list[dict] | None = None,
    travel_profile_table: list[dict] | None = None,
    geograph_defaults: dict | None = None,
) -> dict:
    """Return the metadata that `write` takes, for a network whose nodes are in the
    order of a network file: by node mode, then along a Hilbert curve
    (`geometry.hilbert`). `read_node_mode_table_and_ids` and
    `get_geograph_defaults` read this metadata back.

    Args:
        build_metadata: What built the network: the pipeline, the sources and the
            software (docstring of `scgraph.pipelines`).
        node_mode_table: The rows of the node modes: one dict for each node mode, with
            its `name` and, if a source gave the node ids of the node mode, the name
            of that `source`, or a list of names (`list_cited_sources`).
        node_mode_ids: The node mode id of each node: the position of its row in
            `node_mode_table`. The ids must not decrease. The header gives the count of
            the nodes of each node mode, and not these ids.
        metric_table: The info of each metric of the network, `length` first: the `name`
            of the metric, its `units` and its `description`. The info of a metric
            other than `length` also has `off_graph_weight_per_km`: the weight of
            1 km of an off-graph leg, the straight line between a query point and
            its node. A metric by travel profile has a `definition` in its place.
            The default, None, is the info of lengths in km, without a description,
            as every reader and `save_as_scgraph` write it.
        class_table: One row for each class, for a network with `edge_class_ids`. A row
            gives the `name` of the class and the `edge_mode` of its edges.
        travel_profile_table: One row for each travel profile, for a network with
            `edge_travel_profile_access`. A row gives the `name` of the travel
            profile.
        geograph_defaults: A dict that holds the defaults of a geograph, such as the
            attributes of a geograph or the header of another network. The header
            keeps the keys of `GEOGRAPH_DEFAULT_KEYS` that the dict has. None keeps
            no default.

    Returns:
        The keys that scgraph sets itself (`crs`, `metrics`, `node_modes`, `classes`,
        `travel_profiles`, `node_order`), then the keys of `build_metadata`, then the defaults of the
        geograph.

    Raises:
        ValueError: `build_metadata` sets a key that scgraph writes itself, a node
            mode names a source that is not in the `sources` of `build_metadata`, or
            `node_mode_ids` is not sorted or holds an id that is not a row.
    """
    if RESERVED_METADATA_KEYS & set(build_metadata):
        raise ValueError(
            f"metadata may not set {sorted(RESERVED_METADATA_KEYS & set(build_metadata))}"
        )
    # A node mode cites the source of its node ids by name
    names = {source.get("name") for source in build_metadata.get("sources", [])}
    for mode in node_mode_table:
        if not set(list_cited_sources(mode, "source")) <= names:
            raise ValueError(
                f"Node mode {mode} names no source: pass metadata with a source of "
                f"that name in its 'sources'"
            )
    node_mode_ids = bytes(node_mode_ids)
    node_mode_table_with_counts = [
        {**row, "node_count": node_mode_ids.count(node_mode_id)}
        for node_mode_id, row in enumerate(node_mode_table)
    ]
    # The counts describe the nodes only when the nodes are sorted by node mode. To check it,
    # build the ids again from the counts, and compare. Example: the ids [0, 1, 0] have the
    # counts 2 and 1. These counts give [0, 0, 1], so the nodes are not sorted
    if node_mode_ids != bytes(build_node_mode_ids(node_mode_table_with_counts)):
        raise ValueError(
            "node_mode_ids must give each node a row of node_mode_table, and the nodes "
            "must be sorted by node mode"
        )
    return {
        "crs": CRS,
        "metrics": metric_table or [{"name": "length", "units": "km"}],
        **(
            {"node_modes": node_mode_table_with_counts}
            if node_mode_table != get_default_node_mode_table()
            else {}
        ),
        **({"classes": class_table} if class_table is not None else {}),
        **(
            {"travel_profiles": travel_profile_table}
            if travel_profile_table is not None
            else {}
        ),
        "node_order": NODE_ORDER,
        **build_metadata,
        **get_geograph_defaults(geograph_defaults or {}),
    }


def get_geograph_defaults(header_or_attributes: dict) -> dict:
    """Return the defaults of a geograph that a dict holds: its keys of
    `GEOGRAPH_DEFAULT_KEYS`, with their values.

    Args:
        header_or_attributes: A header, the attributes of a geograph, or the content
            of a graphjson file.
    """
    defaults = {
        key: header_or_attributes[key]
        for key in GEOGRAPH_DEFAULT_KEYS
        if key in header_or_attributes
    }
    # The conversions of the built-in networks in the cache of a user, written before
    # the rename of this key, name `default_snap_circuity` by its name of 3.6.0.
    if "default_node_addition_circuity" in header_or_attributes:
        defaults.setdefault(
            "default_snap_circuity",
            header_or_attributes["default_node_addition_circuity"],
        )
    return defaults


def read_node_mode_table_and_ids(
    metadata: dict, node_count: int
) -> tuple[list[dict], array]:
    """Return the node mode table of a header, and the node mode id of each node.

    The header gives the `node_count` of each node mode, in place of the ids. The
    returned table has no `node_count`: a count is wrong after an edit. A header
    without node modes gives the table of one node mode without a name.

    Args:
        metadata: The header, as `read` or `build_header_metadata` returns it.
        node_count: The count of the nodes of the network.

    Returns:
        `(node_mode_table, node_mode_ids)`. `node_mode_ids` is an array of uint8:
        for each node, the position of its row in `node_mode_table`.
    """
    if "node_modes" not in metadata:
        return get_default_node_mode_table(), array("B", bytes(node_count))
    node_mode_table = [
        {key: value for key, value in row.items() if key != "node_count"}
        for row in metadata["node_modes"]
    ]
    return node_mode_table, build_node_mode_ids(metadata["node_modes"])


def write(
    filename: str | os.PathLike,
    arrays: dict[str, array | memoryview],
    metadata: dict,
) -> str:
    """Write the arrays and the metadata of a network to a `.scgraph` file.

    Args:
        filename: The path of the `.scgraph` file to write.
        arrays: The arrays of the network, by name (`node_first_edge_ids`, `edge_destination_node_ids`,
            `metric_length`, `node_points`, ...). `ARRAYS` gives the names and the
            dtypes of the arrays, and `write` leaves out the arrays that a file does
            not hold. The file may also hold one array
            `metric_<name>` for each other metric. Without `edge_has_reversed_shape`,
            each edge holds its own shape, and `write` stores the shape of an edge
            with a reversed shape once, in its reverse edge. With it, the shapes are stored as `read`
            returns them.
        metadata: The metadata of the network (metrics, node modes, sources, ...), as
            `build_header_metadata` returns it. It must be serializable as JSON.

    Returns:
        The `content_sha256` of the file: the SHA-256 digest of its content, in
        hexadecimal.

    Raises:
        TypeError: The values of an array do not have a dtype that the array may have.
        ValueError: `read` would refuse the file: the arrays do not fit together,
            or the metadata does not describe them. Or `ARRAYS` has no array of a
            name of `arrays`.
        PermissionError: On Windows, a process has mapped the file at `filename`, so
            the file cannot be replaced.
    """
    header = {
        "format_version": FORMAT_VERSION,
        "arrays": {},
        "metadata": dict(metadata),
    }
    # Shapes without flags are a file without edges with a reversed shape
    has_full_shapes = (
        "edge_first_shape_point_ids" in arrays
        and "edge_has_reversed_shape" not in arrays
    )
    if has_full_shapes:
        arrays = {
            **arrays,
            "edge_has_reversed_shape": bytes(
                len(arrays.get("edge_destination_node_ids", ()))
            ),
        }
    arrays = {
        name: arrays[name]
        for name in _sort_names(arrays)
        if getattr(get_array_format(name), "is_in_file", True)
    }
    dtype_of_array = {}
    for name, values in arrays.items():
        size = memoryview(values).itemsize
        array_format = get_array_format(name)
        if array_format is None:
            raise ValueError(f"A network file holds no array named '{name}'")
        dtypes = array_format.dtypes
        dtype = next(
            (d for d in dtypes if array(DTYPES[d]).itemsize == size), None
        )
        if dtype is None:
            raise TypeError(
                f"Array '{name}' must hold {' or '.join(dtypes)} values"
            )
        dtype_of_array[name] = dtype
    # The checks of `read`, so that `read` accepts every file that `write` writes
    try:
        _check(filename, arrays, header["metadata"])
    except (AttributeError, KeyError, OverflowError, TypeError) as error:
        raise ValueError(f"{filename}: invalid metadata ({error!r})") from error
    if has_full_shapes:
        arrays.update(
            zip(
                SHAPE_ARRAYS,
                remove_reversed_shapes(
                    arrays["node_first_edge_ids"],
                    arrays["edge_destination_node_ids"],
                    arrays["edge_first_shape_point_ids"],
                    arrays["shape_points"],
                ),
            )
        )
    position = 0
    for name, values in arrays.items():
        shape = [len(values) // 2, 2] if name in POINT_ARRAYS else [len(values)]
        header["arrays"][name] = {
            "dtype": dtype_of_array[name],
            "shape": shape,
            "offset": position,
        }
        position = _align(position + len(values) * values.itemsize)
    # Sorted, so that in one build the same network and metadata give the same file
    text = json.dumps(header, sort_keys=True).encode()
    start = _align(_PREAMBLE + len(text))
    # Written next to the target, then moved onto it: a failed save leaves the previous
    # file whole, and the file is never rewritten in place
    try:
        with files.write_atomically(filename, "saving") as temporary:
            with open(temporary, "xb") as file:
                content = hashlib.sha256()

                def put(chunk):
                    file.write(chunk)
                    content.update(chunk)

                file.write(MAGIC + bytes(32))  # the digest, written last
                put(len(text).to_bytes(8, "little") + text)
                for name, values in arrays.items():
                    at = start + header["arrays"][name]["offset"]
                    put(bytes(at - file.tell()))
                    # The arrays may be the graph's own: swapped in a copy (big-endian)
                    if sys.byteorder == "big":
                        values = array(
                            DTYPES[header["arrays"][name]["dtype"]], values
                        )
                    put(memoryview(to_little_endian(values)).cast("B"))
                file.seek(len(MAGIC))
                file.write(content.digest())
    except PermissionError as error:
        if os.name != "nt":
            raise
        # Windows does not replace a file that a process has mapped
        raise PermissionError(
            f"{filename} is open in a graph (its file is mapped): save to another "
            "name, or release every graph read from it first"
        ) from error
    return content.hexdigest()


def check_filename_is_not_none(filename: object) -> None:
    """Refuse a `filename` of None, with a message that tells where None comes from.

    A geograph that was not loaded from a `.scgraph` file has no file, so its
    attribute `scgraph_file` is None. A caller who passes this attribute to a
    function that reads a file gets this error, not an error about the header.
    `read` and `check_content` call this function, so every function that opens
    a network file gives the same message.

    Example: `GeoGraph.get_scgraph_info(part.scgraph_file)`, where `part` is the
    result of `select`, raises this TypeError.

    Args:
        filename: The value that the caller gave as the path of the file.

    Raises:
        TypeError: `filename` is None.
    """
    if filename is None:
        raise TypeError(
            "filename must be the path of a .scgraph file, not None. A geograph "
            "that was not loaded from a .scgraph file has no file: its "
            "scgraph_file is None. Call save_as_scgraph, then pass the path of "
            "the file that it wrote."
        )


def read(
    filename: str | os.PathLike,
    mapped: bool = False,
) -> tuple[dict[str, array | memoryview], dict]:
    """Read the arrays and the metadata of a network from a `.scgraph` file.

    Args:
        filename: The path of the `.scgraph` file to read.
        mapped: If True, on a little-endian computer, the arrays are views of the
            file mapped into memory, not copies. The default is False.
            `scgraph.network_assembly.network_selection` selects a part of the
            arrays after the read.

    Returns:
        `(arrays, metadata)`. `arrays` holds the arrays of the network by name
        (`node_first_edge_ids`, `edge_destination_node_ids`, `metric_length`, ...), with the array `metric_<name>`
        of each other metric. `metadata` holds the metadata of the header, and the
        `content_sha256` of the file. `node_modes.build_node_mode_ids` gives the node
        mode of each node from the rows of `metadata["node_modes"]`.

    Raises:
        ValueError: The header or the layout of the arrays is not valid. `read`
            does not check the digest (see `check_content`).
        FileNotFoundError: The file does not exist.
        TypeError: `filename` is None.
    """
    check_filename_is_not_none(filename)
    mapped = mapped and sys.byteorder == "little"
    try:
        with open(filename, "rb") as file:
            arrays, metadata = _read(filename, file, mapped)
        _check(filename, arrays, metadata, should_check_values=not mapped)
    except ValueError:
        raise
    except (AttributeError, KeyError, OverflowError, TypeError) as error:
        raise ValueError(f"{filename}: invalid header ({error!r})") from error
    return arrays, metadata


def get_scgraph_info(filename: str | os.PathLike) -> dict:
    """Return what a `.scgraph` file holds, without loading its arrays.

    Args:
        filename: The path of the `.scgraph` file.

    Returns:
        The dict that `GeoGraph.get_scgraph_info` returns: its docstring gives the
        keys.

    Raises:
        ValueError: The header of the file is not valid.
        TypeError: `filename` is None.
    """
    arrays, metadata = read(filename, mapped=True)
    info = {
        **metadata,
        "format_version": FORMAT_VERSION,
        "nodes": len(arrays["node_points"]) // 2,
        "edges": len(arrays["edge_destination_node_ids"]),
        "coordinate_dtype": get_coordinate_dtype(arrays),
        "has_shapes": "shape_points" in arrays,
        "has_elevations": ELEVATION_ARRAYS[0] in arrays,
        "has_speed_limits": "edge_speed_limits_in_hundredths_of_km_per_hour"
        in arrays,
        "has_external_node_ids": "external_node_ids" in arrays,
    }
    if "sources" in info:
        sources = info["sources"]
        credits = dict.fromkeys(
            f"{s['credit']} ({s.get('license', 'NOASSERTION')})"
            for s in sources
            if "credit" in s
        )
        if credits:
            info["attribution"] = "; ".join(credits)
        # ISO 8601 times in UTC (as Geofabrik gives them) sort as text
        dates = [s["version"] for s in sources if _is_date(s.get("version"))]
        info["data_up_to"] = max(dates, default=None)
    return info


def _is_date(text):
    try:
        datetime.fromisoformat(text)
        return True
    except (TypeError, ValueError):
        return False


def check_content(filename: str | os.PathLike) -> str:
    """Check that the content of a network file has the digest that its writer
    recorded. Return that digest.

    The first 40 bytes of a file hold the magic number and `content_sha256`. This
    digest is the SHA-256 of the bytes from byte 40 to the end of the file. `read`
    does not check it. This function reads the whole file and computes the digest
    again. A file that was cut or changed after it was written has another digest.

    Args:
        filename: The path of the `.scgraph` file.

    Returns:
        The `content_sha256` of the file.

    Raises:
        ValueError: The content does not have the recorded digest. A file that is
            not a network file raises it too.
        TypeError: `filename` is None.
    """
    check_filename_is_not_none(filename)
    with open(filename, "rb") as file:
        file.seek(len(MAGIC))
        recorded = file.read(32)
        if hashlib.file_digest(file, "sha256").digest() != recorded:
            raise ValueError(
                f"{filename}: the content does not have the recorded "
                "content_sha256 (the file was cut or changed)"
            )
    return recorded.hex()


def _read(filename, file, mapped):
    """The arrays of the whole file and its metadata."""
    if file.read(8) != MAGIC:
        raise ValueError(f"{filename} is not a scgraph network file")
    digest = file.read(32)
    length = int.from_bytes(file.read(8), "little")
    file_size = os.fstat(file.fileno()).st_size
    if length > file_size - _PREAMBLE:
        raise ValueError(f"{filename}: invalid header length")
    header = json.loads(file.read(length))
    base = _align(_PREAMBLE + length)
    if header.get("format_version") != FORMAT_VERSION:
        raise ValueError(
            f"{filename} has format version {header.get('format_version')}; "
            f"this version of scgraph reads version {FORMAT_VERSION}"
        )
    view = None
    if mapped:
        view = memoryview(mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ))
    arrays = {}
    for name, entry in header["arrays"].items():
        array_format = get_array_format(name)
        if array_format is None:
            continue  # added by a later version, not needed to read the graph
        dtypes = array_format.dtypes
        if _is_weights_array(name) and entry["dtype"] not in dtypes:
            raise ValueError(
                f"{filename}: the metric '{name.removeprefix('metric_')}' has "
                f"{entry['dtype']} weights; this version of scgraph reads "
                f"{' or '.join(dtypes)} weights only"
            )
        if entry["dtype"] not in dtypes:
            raise ValueError(f"{filename}: invalid array '{name}'")
        typecode = DTYPES[entry["dtype"]]
        values, count, start = (
            array(typecode),
            _count_values(entry["shape"]),
            base + entry["offset"],
        )
        if (
            entry["offset"] < 0
            or start % _ALIGN
            or start + count * values.itemsize > file_size
        ):
            raise ValueError(f"{filename}: invalid array '{name}'")
        if view is not None:
            end = start + count * values.itemsize
            arrays[name] = view[start:end].cast(typecode)
            continue
        file.seek(start)
        values.fromfile(file, count)
        arrays[name] = to_little_endian(values)
    metadata = dict(header["metadata"])
    metadata["content_sha256"] = digest.hex()
    return arrays, metadata


def _check(filename, arrays, metadata, should_check_values=True):
    def require(condition, what):
        if not condition:
            raise ValueError(f"{filename}: {what}")

    required = {
        "node_first_edge_ids",
        "edge_destination_node_ids",
        "metric_length",
        "node_points",
    }
    require(required <= set(arrays), "missing arrays")
    require(
        len({name in arrays for name in SHAPE_ARRAYS}) == 1,
        "missing shape arrays",
    )
    node_first_edge_ids, edge_destination_node_ids = (
        arrays["node_first_edge_ids"],
        arrays["edge_destination_node_ids"],
    )
    n, m = len(node_first_edge_ids) - 1, len(edge_destination_node_ids)
    require(
        n >= 0 and node_first_edge_ids[0] == 0 and node_first_edge_ids[-1] == m,
        "invalid node_first_edge_ids",
    )
    # scgraph writes one coordinate system and one order of the nodes. In another
    # coordinate system, the distances would be wrong.
    for key, value in (("crs", CRS), ("node_order", NODE_ORDER)):
        require(
            metadata.get(key) == value,
            f"{key} must be {value!r}, not {metadata.get(key)!r}",
        )
    # Each metric has its info in the header, and one array of weights or a `definition`
    metric_table = metadata["metrics"]
    require(
        metric_table
        and metric_table[0]["name"] == "length"
        and "units" in metric_table[0],
        "the first metric must be length, with its units",
    )
    weights_array_names = sorted(filter(_is_weights_array, arrays))
    require(
        sorted(
            f"metric_{row['name']}"
            for row in metric_table
            if "definition" not in row
        )
        == weights_array_names,
        "one array of weights per metric expected",
    )
    # Almost every array has one value for each node, or one for each edge. Two arrays have
    # one value more: the count that follows their last id. The arrays of points have two
    # values for each point. Other checks of this function read the sizes of these arrays
    arrays_with_one_more_value = {
        "node_first_edge_ids",
        "edge_first_shape_point_ids",
    }
    for name in sorted(
        arrays.keys() - arrays_with_one_more_value - {*POINT_ARRAYS}
    ):
        entity = get_array_format(name).entity
        require(
            len(arrays[name]) == {"node": n, "edge": m}[entity],
            f"one value of {name} for each {entity} expected",
        )
    require(
        all(
            {"off_graph_weight_per_km", "definition"} & row.keys()
            for row in metric_table[1:]
        ),
        "a metric after length must give off_graph_weight_per_km or definition",
    )
    if should_check_values:
        # The loops over the edges run in C (map, min, max), not in Python
        require(is_sorted(node_first_edge_ids), "invalid node_first_edge_ids")
        require(
            not m
            or (
                min(edge_destination_node_ids) >= 0
                and max(edge_destination_node_ids) < n
            ),
            "edge to a missing node",
        )
    require(len(arrays["node_points"]) == 2 * n, "one point per node expected")
    require(
        len(
            {
                memoryview(arrays[name]).format
                for name in POINT_ARRAYS
                if name in arrays
            }
        )
        == 1,
        "coordinates of two dtypes",
    )
    if "edge_first_shape_point_ids" in arrays:
        shapes = arrays["edge_first_shape_point_ids"]
        require(
            len(shapes) == m + 1
            and shapes[0] == 0
            and shapes[-1] == len(arrays["shape_points"]) // 2,
            "invalid edge_first_shape_point_ids",
        )
        # Mapped, each shape's edge_first_shape_point_ids are checked where it is read (`scgraph.network_model.array_views.EdgeShapes`)
        require(
            not should_check_values or is_sorted(shapes),
            "invalid edge_first_shape_point_ids",
        )
    # The nodes of each node mode are a range of node ids (module docstring)
    node_mode_table = metadata.get("node_modes", [{"node_count": n}])
    require(
        isinstance(node_mode_table, list)
        and all(
            isinstance(row, dict)
            and isinstance(row.get("node_count"), int)
            and row["node_count"] >= 0
            for row in node_mode_table
        )
        and sum(row["node_count"] for row in node_mode_table) == n,
        "the node_count of the node modes must add up to the count of the nodes",
    )
    # The steepest grades are optional beside the three other elevation arrays
    elevation_names = {name for name in ELEVATION_ARRAYS if name in arrays}
    require(
        elevation_names
        in (
            set(),
            set(ELEVATION_ARRAYS),
            set(ELEVATION_ARRAYS) - {"edge_steepest_grades_permille"},
        ),
        "the elevation arrays come together: the gains, the losses, the elevations "
        "of the nodes and, if the file has them, the steepest grades",
    )
    # Each value of `edge_class_ids` is the position of a row of the list
    # `metadata["classes"]`, or NO_CLASS_ID.
    if "edge_class_ids" in arrays:
        rows = metadata.get("classes")
        require(
            isinstance(rows, list), "edge classes without a list of classes"
        )
        # A mapped read does not check the values: it does not read the arrays
        require(
            not should_check_values
            or _has_valid_class_ids(arrays["edge_class_ids"], len(rows)),
            "invalid edge classes",
        )
    require(
        "edge_class_ids" not in arrays
        or all(
            isinstance(row, dict)
            and isinstance(row.get("name"), str)
            and "edge_mode" in row
            for row in metadata["classes"]
        ),
        "each class must be a row with a name and an edge mode",
    )
    require(
        "classes" not in metadata or "edge_class_ids" in arrays,
        "the header has classes, and the file has no array `edge_class_ids`",
    )
    # Each value of `edge_travel_profile_access` names rows of the list
    # `metadata["travel_profiles"]`
    has_travel_profiles = "edge_travel_profile_access" in arrays
    require(
        has_travel_profiles == ("travel_profiles" in metadata),
        "the header has travel_profiles exactly when the file has the array "
        "`edge_travel_profile_access`",
    )
    try:
        check_node_mode_count(len(node_mode_table))
        if "edge_class_ids" in arrays:
            check_class_count(len(metadata["classes"]))
        if has_travel_profiles:
            check_travel_profile_table(metadata["travel_profiles"])
    except ValueError as error:
        raise ValueError(f"{filename}: {error}") from None
    # A mapped read does not check the values: it does not read the arrays
    require(
        not should_check_values
        or not has_travel_profiles
        or has_valid_travel_profile_access(
            arrays["edge_travel_profile_access"],
            len(metadata["travel_profiles"]),
        ),
        "invalid travel profile access: an access of 0, or a bit of a travel "
        "profile that the header does not have",
    )


def _has_valid_class_ids(edge_class_ids, class_count):
    """Whether each value of `edge_class_ids` is the id of one of `class_count`
    classes, or NO_CLASS_ID. `translate` deletes the valid ids in one pass in C: a
    byte that is left is not valid. `_check` refuses more than NO_CLASS_ID
    classes after this check, so the valid ids here stop at NO_CLASS_ID."""
    valid = bytes([*range(min(class_count, NO_CLASS_ID)), NO_CLASS_ID])
    return not bytes(edge_class_ids).translate(None, valid)


def _is_weights_array(name):
    # Whether `name` is the array of the weights of a metric
    return name.startswith("metric_")


def _sort_names(arrays):
    # The names of the arrays in the order of `ARRAYS`. The weights of the other
    # metrics come after metric_length, in the order that the caller gave them. The
    # names that `ARRAYS` does not know come last.
    names = list(ARRAYS)
    at = names.index("metric_length") + 1
    names[at:at] = [
        name
        for name in arrays
        if _is_weights_array(name) and name != "metric_length"
    ]
    names += [name for name in arrays if name not in names]
    return [name for name in names if name in arrays]


def get_array_format(name: str) -> ArrayFormat | None:
    """Return the format of the array `name`, or None for an array that this
    version of scgraph does not know. The weights of every metric have the format
    of `metric_length`."""
    return ARRAYS.get("metric_length" if _is_weights_array(name) else name)


def _count_values(shape):
    count = 1
    for size in shape:
        count *= size
    return count


def _align(position):
    return -(-position // _ALIGN) * _ALIGN


def to_little_endian(values: array) -> array:
    """Change the byte order of an array between the one of the computer and the one of a
    file, which is always little-endian. The same call works in both directions. On most
    computers, the two orders are the same, and the array does not change. On a big-endian
    computer, the function swaps the bytes of the array itself."""
    if sys.byteorder == "big":
        values.byteswap()
    return values
