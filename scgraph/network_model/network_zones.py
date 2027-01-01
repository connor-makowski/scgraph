"""Write and read a zones file: a network cut into zones. A load of one area, or a route,
then downloads only the zones that it needs.

WHAT IT ANSWERS

A network file holds the arrays of a whole network (`scgraph.network_model.network_file`).
A user who needs one city would have to download all of it. A "zones file" holds the
same arrays in another order, cut by place. It starts with an index. A reader
downloads the index, finds the zones of its area, then downloads these zones by byte
ranges.

`write_zones_file` writes the file. `read_zones_index`, `find_zones_of_area`,
`find_zones_near_bbox` and `read_block` read it.
`scgraph.network_distribution.released_zones` downloads the parts, and
`scgraph.network_assembly.zone_joining` joins zones into the arrays of one network.

WHAT A ZONE IS

A "zone" is a range of consecutive nodes of one node mode, with the edges that leave
them and the shape points of these edges. The nodes of a network file are in the order
of a Hilbert curve inside each node mode. So the nodes of a zone are near each other.
The edges are sorted by origin, and the shape points by edge. So a zone is also a
range of the edges and a range of the shape points.

Example: a network has 30,000 road nodes, then 500 ports. With zones of 12,000 nodes,
the zones hold the nodes 0 to 11,999, 12,000 to 23,999, 24,000 to 29,999, and 30,000 to
30,499. The last zone holds the ports.

A "group" is a range of consecutive zones of one node mode, 64 at most. With 200 zones of
roads, the groups hold the zones 0 to 63, 64 to 127, 128 to 191, and 192 to 199.

HOW THE FILE IS STORED

| Bytes | Content |
|---|---|
| 0 to 7 | The magic bytes `SCGZONE1` |
| 8 to 39 | The SHA-256 digest of the bytes from 40 to the end of the index |
| 40 to 47 | The length of the index, as a little-endian uint64 |
| from 48 | The index: JSON, compressed with zlib |
| next | The reduced block of each zone, then of each group |
| next | The graph block of each zone, then the shapes block of each zone |

An asset of a GitHub release holds less than 2 GiB. So the blocks of a large network are
in several "parts". The first part is the file above. Each other part is a file of
blocks only, with its number after its name, such as `world_streets.zones.1`. A block is in one
part.

A "block" is a part of the arrays of one zone or of one group, compressed with zlib. The
graph block holds the arrays of the nodes and of the edges. The shapes block holds the
three arrays of the shapes. The reduced block holds the reduced graph of a zone or of a
group, which lets a route cross it without the other blocks
(`scgraph.network_model.zone_reduction`).
One request can read the reduced blocks of all the groups, or those of all the zones of a
group, because they are one after the other. A load without shapes reads no shapes block,
and a load of an area reads no reduced block.

Before the compression, a block is the values of its arrays, one array after the other, in
little-endian order. In a graph block and in a shapes block, the values are those of the
network file: an edge keeps the id of its destination in the whole network.
`node_first_edge_ids` has one value for each node, and `edge_first_shape_point_ids` one for
each edge. The network file has one value more, which a block does not hold. In a reduced
block, `node_first_edge_ids` starts at 0, and the lengths are rounded down to float32
(`scgraph.network_model.zone_reduction`).

The keys of the index:

- `format_version`: the version of this format (`ARCHITECTURE.md`, section 7). A later
  version keeps the magic bytes, the digest, and an index in JSON with zlib. Without them, an
  earlier scgraph says that the file is damaged;
- `metadata`: the header of the network file;
- `classes_of_inner_edges`: for each node mode, one row for each class of the inner edges,
  which the contracted edges stand for. A row gives the `class_id`, and the
  `highest_speed_limit_in_hundredths_of_kmh` of these edges, or 0 when none has a limit.
  The class id of a contracted edge itself is the count of the classes, plus the id of
  its node mode;
- `arrays`: one row for each array. A row gives the `block` of the array ("graph",
  "shapes" or "reduced"), its `name`, the `dtype` of its values (a key of
  `network_file.DTYPES`), the `entity` ("node", "edge", "shape_point", "kept_node" or
  "kept_edge") and the `value_count` of one entity: 2 for the points, else 1;
- `zones`: one row for each zone, in the order of the nodes. A row gives the
  `node_mode_id`, the `node_count`, the `edge_count`, the `shape_point_count`, the
  positions on the Hilbert curve of its first and of its last node (`first_position`,
  `last_position`), and the blocks `graph` and `shapes`. A block has its size in
  `bytes`, its `sha256`, and its `offset`: the count of the bytes of all the blocks
  before it;
- `first_offsets_of_parts`: the `offset` of the first block of each part;
- `reduced_graphs`: one row for the reduced graph of each zone, in the order of `zones`,
  then one row for the reduced graph of each group. A row gives the `first_zone_id` and
  the `zone_count` of the zones that the graph stands for, its `kept_node_count` and its
  `kept_edge_count`, and the block `reduced`.

HOW THE ZONES OF AN AREA ARE FOUND

`find_curve_ranges_that_cover` gives the ranges of the curve that hold a bbox. A zone can
hold a node of the bbox only if the positions from its first node to its last node meet
one of these ranges. Example: the bbox needs the positions 500 to 700. The zones
of the roads go from 0 to 450, from 460 to 620, and from 625 to 9000. The second and the
third zone can hold a node of the bbox. `select_part` uses the same function, with larger squares.

WHY A READER CAN TRUST A BLOCK

For the pinned network release, scgraph records the digest of the index of each network. For
another release, the digest at the start of the file only finds a damaged download. The index
holds the digest of each block, which the reader checks before it decompresses the block. The
counts of the row also give the size of the decompressed block, so the
decompression stops at this size.
"""

import contextlib
import hashlib
import json
import os
import shutil
import tempfile
import zlib
from array import array
from bisect import bisect_right
from collections.abc import Sequence
from itertools import accumulate, groupby, pairwise

from scgraph.geometry.coordinates import (
    round_to_stored_degrees,
)
from scgraph.geometry.hilbert import (
    find_curve_ranges_that_cover,
    get_key_of_node,
)
from scgraph.infrastructure import files
from scgraph.network_model import network_file
from scgraph.network_model.node_modes import list_node_mode_names
from scgraph.network_model.zone_reduction import (
    ARRAYS_OF_REDUCED_GRAPH,
    build_reduced_graph,
    find_border_nodes,
    join_reduced_graphs,
)

MAGIC = b"SCGZONE1"
FORMAT_VERSION = 1
# The magic bytes, the digest and the length of the index
PREAMBLE_BYTES = 48
# Larger groups make the reduced graphs of the groups smaller. But a route reads the
# reduced graphs of all the zones of each group that it enters, and that costs more.
MAX_ZONE_COUNT_OF_GROUP = 64
# The side, in cells of the Hilbert curve, of the smallest square that a search of zones
# reads: about 5 km by 2.5 km at the equator. A zone of streets has a similar size.
SIDE_OF_SMALLEST_SQUARE_FOR_ZONES = 8
# A reader refuses a longer index, before and after its decompression. The JSON takes about
# 650 bytes for each zone, so this length allows a network of a billion nodes.
MAX_INDEX_BYTES = 64 * 1024 * 1024


def write_zones_file(
    network_filename: str | os.PathLike,
    zones_filename: str | os.PathLike,
    *,
    max_node_count_of_zone: int = 12_000,
    max_bytes_of_blocks_in_part: int = 2_000_000_000,
) -> str:
    """Write the zones file of a network. The module docstring gives its format.

    The function maps the network file. It holds one zone and all the reduced graphs in
    memory. It writes the blocks to a temporary file first, because the index comes
    before the blocks and holds their digests. It runs on a little-endian computer:
    the blocks are copies of the mapped values.

    Args:
        network_filename: The network file, with the node modes, the classes and the
            shapes of the edges. Its points are int32, as in every file of a pipeline.
        zones_filename: The path of the zones file to write.
        max_node_count_of_zone: The count of the nodes of a zone, except the last zone of
            a node mode, which can be smaller. With the default, the arrays of a zone
            take about 1 MiB. A smaller zone makes more requests for the same area, and
            a larger zone reads more nodes outside the area.
        max_bytes_of_blocks_in_part: The largest size of the blocks of one part. With the
            default, the first part has room for the longest index below 2 GiB.

    Returns:
        The SHA-256 digest of the index, in hexadecimal.

    Raises:
        ValueError: The network file is not valid, or it has no node modes, no classes
            or no shapes.
    """
    arrays, metadata = network_file.read(network_filename, mapped=True)
    if (
        "node_modes" not in metadata
        or not {"edge_class_ids", "shape_points"} <= arrays.keys()
    ):
        raise ValueError(
            f"{network_filename}: a zones file needs a network with node modes, classes "
            "and shapes"
        )
    node_count = len(arrays["node_first_edge_ids"]) - 1
    # `select_part` gives these ids to a network without external node ids
    arrays.setdefault(
        "external_node_ids", memoryview(array("q", range(node_count)))
    )
    zones = _cut_into_zones(
        arrays, metadata["node_modes"], max_node_count_of_zone
    )
    reduced_graphs, rows_of_reduced_graphs, classes_of_inner_edges = (
        _reduce_zones(arrays, zones, metadata)
    )
    dtype_of_each_typecode = {
        typecode: dtype for dtype, typecode in network_file.DTYPES.items()
    }
    index = {
        "format_version": FORMAT_VERSION,
        "metadata": metadata,
        "classes_of_inner_edges": classes_of_inner_edges,
        "arrays": [
            {
                "block": (
                    "shapes" if name in network_file.SHAPE_ARRAYS else "graph"
                ),
                "name": name,
                "dtype": dtype_of_each_typecode[values.format],
                "entity": network_file.get_array_format(name).entity,
                "value_count": network_file.get_array_format(name).value_count,
            }
            for name, values in arrays.items()
        ]
        + [
            {
                "block": "reduced",
                "name": name,
                "dtype": dtype_of_each_typecode[typecode],
                "entity": entity,
                "value_count": 1,
            }
            for name, (typecode, entity) in ARRAYS_OF_REDUCED_GRAPH.items()
        ],
        "zones": zones,
        "reduced_graphs": rows_of_reduced_graphs,
        "first_offsets_of_parts": [0],
    }
    folder = os.path.dirname(os.path.abspath(zones_filename))
    offset, first_offsets = 0, index["first_offsets_of_parts"]
    with contextlib.ExitStack() as open_files:
        blocks = part = open_files.enter_context(
            tempfile.TemporaryFile(dir=folder)
        )
        for block_name in ("reduced", "graph", "shapes"):
            # The first node, edge and shape point of the zone
            first = {"node": 0, "edge": 0, "shape_point": 0}
            for zone_or_graph_id, zone_or_graph in enumerate(
                get_rows_with_block(index, block_name)
            ):
                compressor = zlib.compressobj()
                content = bytearray()
                for row in _list_arrays_of_block(index, block_name):
                    if block_name == "reduced":
                        values = reduced_graphs[zone_or_graph_id][row["name"]]
                    else:
                        start = row["value_count"] * first[row["entity"]]
                        end = start + _count_values(row, zone_or_graph)
                        values = arrays[row["name"]][start:end]
                    content += compressor.compress(values)
                content += compressor.flush()
                end = offset + len(content)
                if end - first_offsets[-1] > max_bytes_of_blocks_in_part:
                    name = get_name_of_part(zones_filename, len(first_offsets))
                    first_offsets.append(offset)
                    temporary = open_files.enter_context(
                        files.write_atomically(name, "saving")
                    )
                    part = open_files.enter_context(open(temporary, "xb"))
                zone_or_graph[block_name] = {
                    "offset": offset,
                    "bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
                part.write(content)
                offset += len(content)
                for entity in first:
                    first[entity] += zone_or_graph.get(f"{entity}_count", 0)
        text = zlib.compress(json.dumps(index, sort_keys=True).encode())
        text = len(text).to_bytes(8, "little") + text
        digest = hashlib.sha256(text)
        blocks.seek(0)
        with (
            files.write_atomically(zones_filename, "saving") as temporary,
            open(temporary, "xb") as file,
        ):
            file.write(MAGIC + digest.digest() + text)
            shutil.copyfileobj(blocks, file)
    return digest.hexdigest()


def get_name_of_part(zones_filename: str | os.PathLike, part_id: int) -> str:
    """Return the name, or the URL, of a part of a zones file. The part 0 begins with the
    index."""
    return f"{zones_filename}.{part_id}" if part_id else str(zones_filename)


def _cut_into_zones(arrays, node_mode_table, max_node_count_of_zone):
    """The row of each zone, without its blocks."""
    first_edge_ids = arrays["node_first_edge_ids"]
    first_shape_point_ids = arrays["edge_first_shape_point_ids"]
    zones, end_of_node_mode = [], 0
    for node_mode_id, node_mode in enumerate(node_mode_table):
        start_of_node_mode = end_of_node_mode
        end_of_node_mode += node_mode["node_count"]
        for start in range(
            start_of_node_mode, end_of_node_mode, max_node_count_of_zone
        ):
            end = min(start + max_node_count_of_zone, end_of_node_mode)
            first_edge, end_edge = first_edge_ids[start], first_edge_ids[end]
            zones.append(
                {
                    "node_mode_id": node_mode_id,
                    "node_count": end - start,
                    "edge_count": end_edge - first_edge,
                    "shape_point_count": first_shape_point_ids[end_edge]
                    - first_shape_point_ids[first_edge],
                    "first_position": get_key_of_node(
                        arrays["node_points"], start
                    ),
                    "last_position": get_key_of_node(
                        arrays["node_points"], end - 1
                    ),
                }
            )
    return zones


def _reduce_zones(arrays, zones, metadata):
    """`(reduced_graphs, rows, classes_of_inner_edges)`: the reduced graph of each
    zone, then of each group, their rows of the index without the blocks, and the list
    of the same name of the index."""
    first_node_ids = list_first_node_ids(zones)
    first_zone_ids_of_groups = []
    for _, zone_ids in groupby(
        range(len(zones)), lambda zone_id: zones[zone_id]["node_mode_id"]
    ):
        first_zone_ids_of_groups += list(zone_ids)[::MAX_ZONE_COUNT_OF_GROUP]
    reduced_graphs, rows = [], []
    # The highest speed limit of each class, by class id, for each node mode
    highest_limits_of_node_modes = [{} for _ in metadata["node_modes"]]
    for are_groups, first_zone_ids in (
        (False, range(len(zones) + 1)),
        (True, [*first_zone_ids_of_groups, len(zones)]),
    ):
        is_border_node = find_border_nodes(
            arrays, [first_node_ids[zone_id] for zone_id in first_zone_ids]
        )
        for first_zone_id, end_zone_id in pairwise(first_zone_ids):
            if are_groups:
                graph = join_reduced_graphs(
                    reduced_graphs[first_zone_id:end_zone_id]
                )
                node_ids = graph["kept_node_ids"]
            else:
                first = first_node_ids[first_zone_id]
                end = first_node_ids[end_zone_id]
                graph = {
                    **arrays,
                    "node_first_edge_ids": arrays["node_first_edge_ids"][
                        first : end + 1
                    ],
                }
                node_ids = range(first, end)
            node_mode_id = zones[first_zone_id]["node_mode_id"]
            reduced_graph, highest_limits = build_reduced_graph(
                graph,
                node_ids,
                is_border_node,
                len(metadata["classes"]) + node_mode_id,
            )
            reduced_graphs.append(reduced_graph)
            rows.append(
                {
                    "first_zone_id": first_zone_id,
                    "zone_count": end_zone_id - first_zone_id,
                    "kept_node_count": len(reduced_graph["kept_node_ids"]),
                    "kept_edge_count": len(reduced_graph["metric_length"]),
                }
            )
            highest_of_node_mode = highest_limits_of_node_modes[node_mode_id]
            for class_id, limit in highest_limits.items():
                highest_of_node_mode[class_id] = max(
                    limit, highest_of_node_mode.get(class_id, 0)
                )
    classes_of_inner_edges = [
        [
            {
                "class_id": class_id,
                "highest_speed_limit_in_hundredths_of_kmh": limit,
            }
            for class_id, limit in sorted(highest_limits.items())
        ]
        for highest_limits in highest_limits_of_node_modes
    ]
    return reduced_graphs, rows, classes_of_inner_edges


def get_rows_with_block(index: dict, block_name: str) -> list[dict]:
    """Return the rows of the index that have a block of this name: the reduced graphs for
    "reduced", else the zones."""
    return index["reduced_graphs" if block_name == "reduced" else "zones"]


def list_first_node_ids(zones: list[dict]) -> list[int]:
    """Return the id of the first node of each zone, then the count of the nodes of the
    network. `zones` holds the rows of the index."""
    return list(accumulate((zone["node_count"] for zone in zones), initial=0))


def _list_arrays_of_block(index, block_name):
    """The rows of `arrays` that a block holds, in its order."""
    return [row for row in index["arrays"] if row["block"] == block_name]


def _count_values(row, zone_or_graph):
    """The count of the values of an array in a zone or in a reduced graph."""
    return row["value_count"] * zone_or_graph[f"{row['entity']}_count"]


def read_index_length(preamble: bytes) -> int:
    """Return the length of the index of a zones file.

    Args:
        preamble: The first `PREAMBLE_BYTES` bytes of the file.

    Raises:
        ValueError: The bytes are not the start of a zones file, or the index is
            longer than `MAX_INDEX_BYTES`.
    """
    length = int.from_bytes(preamble[40:48], "little")
    if preamble[:8] != MAGIC or length > MAX_INDEX_BYTES:
        raise ValueError("not the start of a zones file of scgraph")
    return length


def read_zones_index(content: bytes) -> tuple[dict, str]:
    """Read the index of a zones file, and check its digest.

    Args:
        content: The start of the file, up to the end of the index.

    Returns:
        `(index, sha256)`: the index, and its digest in hexadecimal. The caller checks
        the `format_version` of the index.

    Raises:
        ValueError: The bytes are not the start of a zones file, the index does not
            have the recorded digest, or it is longer than `MAX_INDEX_BYTES`.
    """
    end = PREAMBLE_BYTES + read_index_length(content)
    digest = hashlib.sha256(content[40:end])
    if digest.digest() != content[8:40] or len(content) != end:
        raise ValueError("the index does not have the recorded sha256")
    decompressor = zlib.decompressobj()
    text = decompressor.decompress(content[PREAMBLE_BYTES:], MAX_INDEX_BYTES)
    if not decompressor.eof:
        raise ValueError("the index is too long, or it is not whole")
    return json.loads(text), digest.hexdigest()


def find_zones_of_area(
    index: dict,
    bbox: Sequence[float],
    node_modes_cut_by_bbox: Sequence[str] | None = None,
) -> list[int]:
    """Return the ids of the zones that can hold a node of an area, in increasing
    order. The id of a zone is its position in `index["zones"]`.

    A zone of a node mode that the bbox cuts is one of them when its positions on the
    Hilbert curve meet the bbox (module docstring). Every zone of another node mode is
    one of them. When no zone can hold a node of the area, the list holds the zone 0.

    Args:
        index: The index of a zones file.
        bbox: `(south, west, north, east)`, in degrees. A west larger than the east
            crosses longitude 180.
        node_modes_cut_by_bbox: The names of the node modes that the bbox cuts. None
            lets the bbox cut every node mode.

    Raises:
        ValueError: A name of `node_modes_cut_by_bbox` is not a node mode of the
            network.
    """
    node_mode_names = list_node_mode_names(
        index["metadata"]["node_modes"],
        node_modes_cut_by_bbox or (),
        "node_modes_cut_by_bbox",
    )
    is_node_mode_cut = [
        node_modes_cut_by_bbox is None or name in node_modes_cut_by_bbox
        for name in node_mode_names
    ]
    ids_of_zones_near_bbox = find_zones_near_bbox(index, bbox)
    zone_ids = [
        zone_id
        for zone_id, zone in enumerate(index["zones"])
        if not is_node_mode_cut[zone["node_mode_id"]]
        or zone_id in ids_of_zones_near_bbox
    ]
    # `select_part` needs a network, and raises the error of an area without a node
    return zone_ids or [0]


def find_zones_near_bbox(index: dict, bbox: Sequence[float]) -> set[int]:
    """Return the ids of the zones that can hold a node inside a bbox: their positions on
    the Hilbert curve meet the bbox (module docstring).

    Args:
        index: The index of a zones file.
        bbox: As in `find_zones_of_area`.
    """
    # A network file of a pipeline has int32 points, and `select_part` gives the bbox
    # their precision. So this search does too
    curve_ranges = find_curve_ranges_that_cover(
        list(map(round_to_stored_degrees, bbox)),
        SIDE_OF_SMALLEST_SQUARE_FOR_ZONES,
    )
    starts = [start for start, _ in curve_ranges]
    zone_ids = set()
    for zone_id, zone in enumerate(index["zones"]):
        # The last range that starts before the end of the zone
        range_index = bisect_right(starts, zone["last_position"]) - 1
        if (
            range_index >= 0
            and zone["first_position"] < curve_ranges[range_index][1]
        ):
            zone_ids.add(zone_id)
    return zone_ids


def read_block(
    index: dict, zone_or_graph_id: int, block_name: str, content: bytes
) -> dict[str, array]:
    """Return the arrays of a block, by name, with the values of the network file. An array
    whose name this version of scgraph does not know is left out, as in a network file.

    Args:
        index: The index of the zones file.
        zone_or_graph_id: The id of the zone, or of the reduced graph: its position in
            `get_rows_with_block(index, block_name)`.
        block_name: "graph", "shapes" or "reduced".
        content: The compressed block. The caller has checked its digest.

    Raises:
        ValueError: The block does not have the size that the counts of its row give, or
            an array has a dtype that `network_file.DTYPES` does not hold.
    """
    zone_or_graph = get_rows_with_block(index, block_name)[zone_or_graph_id]
    arrays, bytes_of_each_array = {}, {}
    for row in _list_arrays_of_block(index, block_name):
        if row["dtype"] not in network_file.DTYPES:
            raise ValueError(
                f"the array {row['name']} has the unknown dtype {row['dtype']}"
            )
        values = array(network_file.DTYPES[row["dtype"]])
        arrays[row["name"]] = values
        bytes_of_each_array[row["name"]] = values.itemsize * _count_values(
            row, zone_or_graph
        )
    size = sum(bytes_of_each_array.values())
    # One byte more shows a block that is too long. zlib takes a limit of 0 for none
    values_of_block = zlib.decompressobj().decompress(content, size + 1)
    if len(values_of_block) != size:
        raise ValueError(
            f"the block {zone_or_graph_id}.{block_name} does not have the size that "
            "the index gives"
        )
    start = 0
    for name, values in arrays.items():
        end = start + bytes_of_each_array[name]
        values.frombytes(memoryview(values_of_block)[start:end])
        network_file.to_little_endian(values)
        start = end
    return {
        name: values
        for name, values in arrays.items()
        if name in ARRAYS_OF_REDUCED_GRAPH
        or network_file.get_array_format(name) is not None
    }
