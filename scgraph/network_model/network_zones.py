"""Write and read a zones file: a network cut into zones. A load of one area then downloads
only the zones that it needs.

WHAT IT ANSWERS

A network file holds the arrays of a whole network (`scgraph.network_model.network_file`).
A user who needs one city would have to download all of it. A "zones file" holds the
same arrays in another order, cut by place. It starts with an index. A reader
downloads the index, finds the zones of its area, then downloads these zones by byte
ranges.

`write_zones_file` writes the file. `read_zones_index`, `find_zones_of_area` and
`read_block` read it. `scgraph.network_distribution.released_zones` downloads the parts,
and `scgraph.network_assembly.zone_joining` joins zones into the arrays of one network.

WHAT A ZONE IS

A "zone" is a range of consecutive nodes of one node mode, with the edges that leave
them and the shape points of these edges. The nodes of a network file are in the order
of a Hilbert curve inside each node mode. So the nodes of a zone are near each other.
The edges are sorted by origin, and the shape points by edge. So a zone is also a
range of the edges and a range of the shape points.

Example: a network has 30,000 road nodes, then 500 ports. With zones of 12,000 nodes,
the zones hold the nodes 0 to 11,999, 12,000 to 23,999, 24,000 to 29,999, and 30,000 to
30,499. The last zone holds the ports.

HOW THE FILE IS STORED

| Bytes | Content |
|---|---|
| 0 to 7 | The magic bytes `SCGZONE1` |
| 8 to 39 | The SHA-256 digest of the bytes from 40 to the end of the index |
| 40 to 47 | The length of the index, as a little-endian uint64 |
| from 48 | The index: JSON, compressed with zlib |
| next | The graph block of each zone, then the shapes block of each zone |

A "block" is a part of the arrays of one zone, compressed with zlib. The graph block
holds the arrays of the nodes and of the edges. The shapes block holds the three arrays
of the shapes. A load without shapes reads the graph blocks only.

Before the compression, a block is the values of its arrays, one array after the other, in
little-endian order. The values are those of the network file: an edge keeps the id of its
destination in the whole network. `node_first_edge_ids` has one value for each node, and
`edge_first_shape_point_ids` one for each edge. The network file has one value more, which a
block does not hold.

The keys of the index:

- `metadata`: the header of the network file;
- `arrays`: one row for each array, in the order of the blocks. A row gives the `block`
  of the array ("graph" or "shapes"), its `name`, the `typecode` of its values (as in the
  Python module `array`), the `entity` ("node", "edge" or "shape_point") and the
  `value_count` of one entity: 2 for the points, else 1;
- `zones`: one row for each zone, in the order of the nodes. A row gives the
  `node_mode_id`, the `node_count`, the `edge_count`, the `shape_point_count`, the
  positions on the Hilbert curve of its first and of its last node (`first_position`,
  `last_position`), and the blocks `graph` and `shapes`. A block has its `offset` after
  the index, its size in `bytes`, and its `sha256`.

HOW THE ZONES OF AN AREA ARE FOUND

`find_curve_ranges_that_cover` gives the ranges of the curve that hold a bbox. A zone can
hold a node of the bbox only if the positions from its first node to its last node meet
one of these ranges. Example: the bbox needs the positions 500 to 700. The zones
of the roads go from 0 to 450, from 460 to 620, and from 625 to 9000. The second and the
third zone can hold a node of the bbox. The search of `select_part` uses the same ranges.

WHY A READER CAN TRUST A BLOCK

For the pinned network release, scgraph records the digest of the index of each network. For
another release, the digest at the start of the file only finds a damaged download. The index
holds the digest of each block, which the reader checks before it decompresses the block. The
counts of the row also give the size of the decompressed block, so the
decompression stops at this size.
"""

import hashlib
import json
import os
import shutil
import tempfile
import zlib
from array import array
from collections.abc import Sequence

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

# The last digit is the version of the format
MAGIC = b"SCGZONE1"
# The magic bytes, the digest and the length of the index
PREAMBLE_BYTES = 48
# A reader refuses a longer index, before and after its decompression. The JSON takes about
# 500 bytes for each zone, so this length allows a network of a billion nodes.
MAX_INDEX_BYTES = 64 * 1024 * 1024


def write_zones_file(
    network_filename: str | os.PathLike,
    zones_filename: str | os.PathLike,
    *,
    max_node_count_of_zone: int = 12_000,
) -> str:
    """Write the zones file of a network. The module docstring gives its format.

    The function maps the network file and holds one zone in memory at a time. It
    writes the blocks to a temporary file first, because the index comes before the
    blocks and holds their digests. It runs on a little-endian computer: the blocks are
    copies of the mapped values.

    Args:
        network_filename: The network file, with the node modes, the classes and the
            shapes of the edges. Its points are int32, as in every file of a pipeline.
        zones_filename: The path of the zones file to write.
        max_node_count_of_zone: The count of the nodes of a zone, except the last zone of
            a node mode, which can be smaller. With the default, the arrays of a zone
            take about 1 MiB. A smaller zone makes more requests for the same area, and
            a larger zone reads more nodes outside the area.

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
    index = {
        "metadata": metadata,
        "arrays": [
            {
                "block": (
                    "shapes" if name in network_file.SHAPE_ARRAYS else "graph"
                ),
                "name": name,
                "typecode": values.format,
                "entity": network_file.get_array_format(name).entity,
                "value_count": network_file.get_array_format(name).value_count,
            }
            for name, values in arrays.items()
        ],
        "zones": _cut_into_zones(
            arrays, metadata["node_modes"], max_node_count_of_zone
        ),
    }
    folder = os.path.dirname(os.path.abspath(zones_filename))
    with tempfile.TemporaryFile(dir=folder) as blocks:
        for block_name in ("graph", "shapes"):
            # The first node, edge and shape point of the zone
            first = {"node": 0, "edge": 0, "shape_point": 0}
            for zone in index["zones"]:
                compressor = zlib.compressobj()
                content = bytearray()
                for row in _list_arrays_of_block(index, block_name):
                    start = row["value_count"] * first[row["entity"]]
                    end = start + _count_values(row, zone)
                    content += compressor.compress(
                        arrays[row["name"]][start:end]
                    )
                content += compressor.flush()
                zone[block_name] = {
                    "offset": blocks.tell(),
                    "bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
                blocks.write(content)
                for entity in first:
                    first[entity] += zone[f"{entity}_count"]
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


def _list_arrays_of_block(index, block_name):
    """The rows of `arrays` that a block holds, in its order."""
    return [row for row in index["arrays"] if row["block"] == block_name]


def _count_values(row, zone):
    """The count of the values of an array in a zone."""
    return row["value_count"] * zone[f"{row['entity']}_count"]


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
        `(index, sha256)`: the index, and its digest in hexadecimal.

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
    # A network file of a pipeline has int32 points, and `select_part` gives the bbox
    # their precision. So this search does too
    curve_ranges = find_curve_ranges_that_cover(
        list(map(round_to_stored_degrees, bbox))
    )
    is_node_mode_cut = [
        node_modes_cut_by_bbox is None or name in node_modes_cut_by_bbox
        for name in node_mode_names
    ]
    zone_ids = [
        zone_id
        for zone_id, zone in enumerate(index["zones"])
        if not is_node_mode_cut[zone["node_mode_id"]]
        or any(
            zone["first_position"] < end and first <= zone["last_position"]
            for first, end in curve_ranges
        )
    ]
    # `select_part` needs a network, and raises the error of an area without a node
    return zone_ids or [0]


def read_block(
    index: dict, zone_id: int, block_name: str, content: bytes
) -> dict[str, array]:
    """Return the arrays of a block, by name, with the values of the network file.

    Args:
        index: The index of the zones file.
        zone_id: The id of the zone.
        block_name: "graph" or "shapes".
        content: The compressed block. The caller has checked its digest.

    Raises:
        ValueError: The block does not have the size that the counts of the zone give.
    """
    zone = index["zones"][zone_id]
    arrays, bytes_of_each_array = {}, {}
    for row in _list_arrays_of_block(index, block_name):
        values = array(row["typecode"])
        arrays[row["name"]] = values
        bytes_of_each_array[row["name"]] = values.itemsize * _count_values(
            row, zone
        )
    size = sum(bytes_of_each_array.values())
    # One byte more shows a block that is too long. zlib takes a limit of 0 for none
    values_of_block = zlib.decompressobj().decompress(content, size + 1)
    if len(values_of_block) != size:
        raise ValueError(
            f"the {block_name} block of the zone {zone_id} does not have the size "
            "that the index gives"
        )
    start = 0
    for name, values in arrays.items():
        end = start + bytes_of_each_array[name]
        values.frombytes(memoryview(values_of_block)[start:end])
        network_file.to_little_endian(values)
        start = end
    return arrays
