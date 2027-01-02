"""Write and read a zones file: the file of a network, cut into small pieces called "zones".
A user who needs one city, or one route, then downloads a few zones, and not the whole
network.

WHAT IT ANSWERS

A user needs the roads around Paris, and the network holds the roads of Europe. The network
file (`scgraph.network_model.network_file`) has one array for each kind of data: the points
of all the nodes, then the lengths of all the edges, and so on. Each array holds a few
values for Paris, at a different place. So the user would have to download the whole file.

A "zones file" holds the same values, sorted by area first. It starts with an "index", which
says where each zone is on the map and in the file. A reader downloads the index, finds the
zones of its area in it, and asks the server only for the bytes of these zones.

- `write_zones_file` writes the file, once for each network release.
- `read_zones_index` reads the index. `find_zones_of_area` finds the zones of an area, and
  `find_zones_near_bbox` the zones around a point. `read_block` reads the arrays of a zone.
- `scgraph.network_distribution.released_zones` downloads the bytes.
- `scgraph.network_assembly.zone_joining` joins some zones into the arrays of one network.

THE EXAMPLE

All the examples below use this small network. The nodes 0 to 11 are on a road, and the node
12 is a port. Each edge is 1 km long, except the two edges at the node 6, which are 2 km
long. Each line of the drawing is two edges, one in each direction.

        zone 0              zone 1               zone 2           zone 3
    0 - 1 - 2 - 3  ----  4 -- 5 -- 7  ----  8 - 9 - 10 - 11  ----  12
                         |         |
                         +--- 6 ---+

WHAT A ZONE IS

A "zone" is a range of consecutive nodes, with the edges that leave them and the shape
points of these edges. A shape point is a point that draws an edge on a map. All the nodes
of a zone have the same node mode: the kind of place where a node is, such as `road` or
`port`.

A zone is a small area of the map. The reason is the order of the nodes in a network file:
inside one node mode, they follow a Hilbert curve, and nodes with close ids are close on the
map (`scgraph.geometry.hilbert`).

Example, with 4 nodes at most in a zone. A real file has 12,000:

| Zone | Node mode | Nodes | Edges, by id |
|---|---|---|---|
| 0 | road | 0 to 3 | 0 to 6 |
| 1 | road | 4 to 7 | 7 to 16 |
| 2 | road | 8 to 11 | 17 to 24 |
| 3 | port | 12 | 25 |

An edge is in the zone of its origin: the edge 3 -> 4 is in the zone 0, and the edge 4 -> 3
is in the zone 1. A network file sorts the edges by origin, and the shape points by edge. So
the edges of a zone also have consecutive ids, and so do its shape points.

A "group" is a range of consecutive zones of one node mode, 64 at most. A search uses a
group far from its route as if it were one large zone. In the example, the zones 0 to 2 form
one group of roads, and the zone 3 forms a group of ports. In a network with 200 zones of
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

GitHub accepts a file of less than 2 GiB in a release. So the blocks of a large network are in
several files, the "parts". The first part is the file above, such as `world_streets.zones`.
Each other part holds only blocks, and has its number after its name: `world_streets.zones.1`,
then `world_streets.zones.2`. Each block is whole in one part.

A "block" holds some arrays of one zone, compressed with zlib. Each zone has two blocks:

- the graph block: the arrays of the nodes and of the edges;
- the shapes block: the three arrays of the shapes of the edges. A load without shapes does
  not read it.

A "reduced graph" is a small graph that stands for a zone, or for a group of zones. A search
uses it to cross zones whose graph blocks are not loaded
(`scgraph.network_model.zone_reduction`). Each reduced graph has one block, the reduced
block. A load of an area does not read it. The reduced blocks of all the groups follow each
other in the file, and so do those of the zones of one group. So a few requests read all the
reduced blocks of a route.

Before the compression, a block is the values of its arrays, one array after the other, in
little-endian order. In a graph block and in a shapes block, the values are those of the
network file, without a change. Example: in the graph block of the zone 1,
`edge_destination_node_ids` is [3, 5, 6, 4, 7, 4, 7, 5, 6, 8]. The values 3 and 8 are nodes
of other zones: an edge keeps the id of its destination in the whole network.

`node_first_edge_ids` has one value for each node, and `edge_first_shape_point_ids` has one
for each edge. In the zone 1, `node_first_edge_ids` is [7, 10, 12, 14]. The network file has
one value more at the end of these two arrays. A block does not hold it, because the count
of the edges of the zone gives the same information.

The reduced block of the zone 1 has two nodes, 4 and 7, and four edges:

| Array | Values | Meaning |
|---|---|---|
| `kept_node_ids` | [4, 7] | The nodes, with their ids in the whole network |
| `node_first_edge_ids` | [0, 2] | The edges 0 and 1 leave the node 4, the edges 2 and 3 leave the node 7 |
| `edge_destination_node_ids` | [7, 3, 4, 8] | The destination of each edge |
| `metric_length` | [2, 1, 2, 1] | The length of each edge, in km. The file rounds it down a little |

The keys of the index:

- `format_version`: the version of this format. An old version of scgraph refuses a file
  with a later version, and the error gives the two versions (`ARCHITECTURE.md`, section 7).
  For this, a later format must keep the magic bytes, the digest and an index in JSON with
  zlib. Otherwise, an old version of scgraph cannot read the index, and says that the file
  is damaged;
- `metadata`: the header of the network file;
- `classes_of_inner_edges`: the classes that a route through a zone can take. An edge of a
  reduced graph can stand for such a route: it is then a "contracted edge". A metric needs
  these classes to give it a weight (`scgraph.metrics.metric.set_weights_of_contracted_edges`).
  The list has one item for each node mode. The item lists the classes of the edges inside
  the zones of this node mode, with one row for each class. A row gives the `class_id`, and
  the `highest_speed_limit_in_hundredths_of_km_per_hour` of the edges of this class: 9000 is
  90 km/h, and 0 says that no edge has a known speed limit. In the example, the roads have
  the class 0, and the edges between the road and the port have the class 1. These edges
  join two zones, so they are inside none of them. The item of the node mode `road` then has
  one row, with the `class_id` 0, and the item of the node mode `port` has none. One more
  item, the last one, is for the whole network: it has a row for each class with an edge.
  In the example, its rows have the `class_id` 0 and 1;
- `arrays`: one row for each array. A row gives the `block` of the array ("graph", "shapes"
  or "reduced"), its `name`, the `dtype` of its values (a key of `network_file.DTYPES`),
  the `entity` that the array describes ("node", "edge", "shape_point", and for a reduced
  graph "kept_node" or "kept_edge") and the `value_count`, the count of the values for each
  entity: 2 for the points, which have a latitude and a longitude, else 1;
- `zones`: one row for each zone, in the order of the nodes. A row gives the `node_mode_id`,
  the `node_count`, the `edge_count`, the `shape_point_count`, the positions on the Hilbert
  curve of its first and of its last node (`first_position`, `last_position`), and the
  blocks `graph` and `shapes`. A block has its `offset`, its size in `bytes`, and its
  `sha256`. The `offset` is the count of the bytes of all the blocks before this one, in all
  the parts;
- `first_offsets_of_parts`: the `offset` of the first block of each part. A file of one part
  has [0]. With [0, 2000], the block at the offset 2100 is at the byte 100 of the part 1;
- `reduced_graphs`: one row for the reduced graph of each zone, in the order of `zones`,
  then one row for the reduced graph of each group. The id of a reduced graph is the place
  of its row. A row gives the zones that the reduced graph stands for (`first_zone_id`,
  `zone_count`), the counts of its nodes and of its edges (`kept_node_count`,
  `kept_edge_count`), and the block `reduced`;
- `km_between_groups`: the shortest length from each group to each other group, in km, as
  `zone_reduction.measure_km_between_groups` returns it. The value at the row 2 and the
  column 5 is the length from the third group to the sixth one. A search leaves out the
  groups that are too far from its route.

In the example, the reduced graphs 0 to 3 stand for the zones 0 to 3. The reduced graph 4
stands for the group of the zones 0 to 2: its `first_zone_id` is 0 and its `zone_count` is
3. The reduced graph 5 stands for the group of the zone 3.

The contracted edges have a class of their own, which is not in the header of the network.
Its id is the count of the classes, plus the id of the node mode. In the example, there are
2 classes and `road` is the node mode 0, so a contracted edge of the roads has the class id
2.

HOW THE ZONES OF AN AREA ARE FOUND

The user gives a bbox: a box `(south, west, north, east)`. `find_curve_ranges_that_cover`
gives the ranges of the Hilbert curve that hold the box. The nodes of a zone follow the
curve, so they are between the positions of its first and of its last node. When these
positions meet no range of the box, the zone has no node in the box, and the user does not
need it.

Example: the box needs the positions 500 to 700 of the curve.

| Positions of the zone | Can it hold a node of the box? |
|---|---|
| 0 to 450 | No: the zone ends before 500 |
| 460 to 620 | Yes: it can have a node between 500 and 620 |
| 625 to 9000 | Yes: it can have a node between 625 and 700 |

WHY A READER CAN TRUST A BLOCK

A download can be damaged, or another person can change a file on the server. A "digest" is
a short text computed from some bytes. It changes when one of these bytes changes. So the
reader computes the digest again, and compares it with the recorded one:

- scgraph records the digest of each index, for the network release that it loads by
  default. For another release, the reader only has the digest at the start of the file.
  This digest finds a damaged download, but not a changed file.
- The index holds the digest of each block. The reader checks it before it decompresses the
  block.
- The index also gives the counts of the nodes and of the edges, so the reader knows the
  size of the decompressed block. It stops the decompression at this size. Otherwise, a
  small wrong block could fill the memory.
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
    find_nodes_with_edges_to_other_zones,
    join_reduced_graphs,
    measure_km_between_groups,
)

# The first bytes of each zones file
MAGIC = b"SCGZONE1"
# The version of the format of the file (module docstring, `format_version`)
FORMAT_VERSION = 1
# The count of the bytes before the index: 8 magic bytes, 32 bytes for the digest and 8
# bytes for the length of the index
PREAMBLE_BYTES = 48
# A group stands for many zones with one small graph, so a route far from them reads less.
# But when a route enters a group, the object reads the reduced graph of each zone of this
# group. With larger groups, this costs more than the other groups save
MAX_ZONE_COUNT_OF_GROUP = 64
# The value that a search of zones gives to `find_curve_ranges_that_cover`. The search does
# not cut a square of this side, in cells of the Hilbert curve: about 5 km by 2.5 km at the
# equator. A zone in a city has a similar size. With larger squares, a route would download
# zones that are only near the point
SIDE_OF_SMALLEST_SQUARE_FOR_ZONES = 8
# A reader refuses a longer index, so that a wrong file cannot fill the memory. The limit is
# for the index before and after its decompression. It is large enough for a network of a
# billion nodes: 1,000,000,000 / 12,000 = 83,333 zones, with about 650 bytes of JSON for
# each zone, take about 54 MB.
MAX_INDEX_BYTES = 64 * 1024 * 1024


def write_zones_file(
    network_filename: str | os.PathLike,
    zones_filename: str | os.PathLike,
    *,
    max_node_count_of_zone: int = 12_000,
    max_bytes_of_blocks_in_part: int = 2_000_000_000,
) -> str:
    """Write the zones file of a network. The module docstring gives its format.

    The function holds one zone and all the reduced graphs in memory. The index comes first
    in the file, but it holds the digests of the blocks. So the function writes the blocks
    to a temporary file, then the index, and then copies the blocks after the index. It runs
    on a little-endian computer only, because it copies the values of the network file as
    they are.

    Args:
        network_filename: The network file, with the node modes, the classes and the
            shapes of the edges. Its points are int32, as in every file of a pipeline.
        zones_filename: The path of the zones file to write.
        max_node_count_of_zone: The count of the nodes of a zone, except the last zone of
            a node mode, which can be smaller. With the default, the arrays of a zone
            take about 1 MiB. With smaller zones, a reader makes more requests for the
            same area. With larger zones, it downloads more nodes outside its area.
        max_bytes_of_blocks_in_part: The largest count of the bytes of the blocks in one
            part. The limit of GitHub is 2 GiB, about 2,147,000,000 bytes. The default is
            lower, because the first part also holds the index.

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
    # The external id of a node is its id in the source of the network. `select_part` gives
    # the ids 0, 1, 2... to a network without them. So the zones hold the same ids
    arrays.setdefault(
        "external_node_ids", memoryview(array("q", range(node_count)))
    )
    zones = _cut_into_zones(
        arrays, metadata["node_modes"], max_node_count_of_zone
    )
    reduced_graphs, rows_of_reduced_graphs, classes_of_inner_edges = (
        _reduce_zones(arrays, zones, metadata)
    )
    # The list has the reduced graph of each zone, then the one of each group
    reduced_graphs_of_groups = reduced_graphs[len(zones) :]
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
        "km_between_groups": measure_km_between_groups(
            reduced_graphs_of_groups
        ),
        "first_offsets_of_parts": [0],
    }
    folder = os.path.dirname(os.path.abspath(zones_filename))
    # The count of the bytes of the blocks written so far, in all the parts
    offset = 0
    first_offsets_of_parts = index["first_offsets_of_parts"]
    # The count of the parts is not known before the last block, so an `ExitStack` closes
    # the files of all the parts at the end, as a `with` does for one file
    with contextlib.ExitStack() as open_files:
        # The first part starts with the index, which gives the place of every block. So its
        # blocks wait in a temporary file until the index is complete. The other parts hold
        # only blocks, which go at once into their own file
        blocks_of_first_part = open_files.enter_context(
            tempfile.TemporaryFile(dir=folder)
        )
        file_of_current_part = blocks_of_first_part
        for block_name in ("reduced", "graph", "shapes"):
            # The ids of the first node, edge and shape point of the zone that the loop
            # writes. The next zone starts where this one ends. The reduced blocks do not
            # use these ids
            first_ids_of_zone = {"node": 0, "edge": 0, "shape_point": 0}
            for zone_or_graph_id, zone_or_graph in enumerate(
                get_rows_with_block(index, block_name)
            ):
                compressor = zlib.compressobj()
                content = bytearray()
                for row in _list_arrays_of_block(index, block_name):
                    if block_name == "reduced":
                        values = reduced_graphs[zone_or_graph_id][row["name"]]
                    else:
                        start = (
                            row["value_count"]
                            * first_ids_of_zone[row["entity"]]
                        )
                        end = start + _count_values_of_array(row, zone_or_graph)
                        values = arrays[row["name"]][start:end]
                    content += compressor.compress(values)
                content += compressor.flush()
                byte_count_with_this_block = (
                    offset + len(content) - first_offsets_of_parts[-1]
                )
                if byte_count_with_this_block > max_bytes_of_blocks_in_part:
                    # The block has no room in the current part, so it starts a new part
                    name_of_part = get_name_of_part(
                        zones_filename, len(first_offsets_of_parts)
                    )
                    first_offsets_of_parts.append(offset)
                    temporary = open_files.enter_context(
                        files.write_atomically(name_of_part, "saving")
                    )
                    file_of_current_part = open_files.enter_context(
                        open(temporary, "xb")
                    )
                zone_or_graph[block_name] = {
                    "offset": offset,
                    "bytes": len(content),
                    "sha256": hashlib.sha256(content).hexdigest(),
                }
                file_of_current_part.write(content)
                offset += len(content)
                for entity in first_ids_of_zone:
                    first_ids_of_zone[entity] += zone_or_graph.get(
                        f"{entity}_count", 0
                    )
        length_and_index = zlib.compress(
            json.dumps(index, sort_keys=True).encode()
        )
        # The digest also covers the length of the index
        length_and_index = (
            len(length_and_index).to_bytes(8, "little") + length_and_index
        )
        digest = hashlib.sha256(length_and_index)
        blocks_of_first_part.seek(0)
        with (
            files.write_atomically(zones_filename, "saving") as temporary,
            open(temporary, "xb") as file,
        ):
            file.write(MAGIC + digest.digest() + length_and_index)
            shutil.copyfileobj(blocks_of_first_part, file)
    return digest.hexdigest()


def get_name_of_part(zones_filename: str | os.PathLike, part_id: int) -> str:
    """Return the name of a part of a zones file, or its URL when `zones_filename` is a URL.
    Example: the part 0 of `europe.zones` is `europe.zones`, which starts with the index. The
    part 1 is `europe.zones.1`."""
    return f"{zones_filename}.{part_id}" if part_id else str(zones_filename)


def _cut_into_zones(arrays, node_mode_table, max_node_count_of_zone):
    """Cut each node mode into ranges of `max_node_count_of_zone` nodes. Return the row of
    each zone in the index, without its blocks.

    The nodes of a node mode have consecutive ids. Each name `end_...` is the id after the
    last one."""
    first_edge_ids = arrays["node_first_edge_ids"]
    first_shape_point_ids = arrays["edge_first_shape_point_ids"]
    zones, end_node_id_of_node_mode = [], 0
    for node_mode_id, node_mode in enumerate(node_mode_table):
        first_node_id_of_node_mode = end_node_id_of_node_mode
        end_node_id_of_node_mode += node_mode["node_count"]
        for first_node_id in range(
            first_node_id_of_node_mode,
            end_node_id_of_node_mode,
            max_node_count_of_zone,
        ):
            end_node_id = min(
                first_node_id + max_node_count_of_zone, end_node_id_of_node_mode
            )
            first_edge_id, end_edge_id = (
                first_edge_ids[first_node_id],
                first_edge_ids[end_node_id],
            )
            zones.append(
                {
                    "node_mode_id": node_mode_id,
                    "node_count": end_node_id - first_node_id,
                    "edge_count": end_edge_id - first_edge_id,
                    "shape_point_count": first_shape_point_ids[end_edge_id]
                    - first_shape_point_ids[first_edge_id],
                    "first_position": get_key_of_node(
                        arrays["node_points"], first_node_id
                    ),
                    "last_position": get_key_of_node(
                        arrays["node_points"], end_node_id - 1
                    ),
                }
            )
    return zones


def _reduce_zones(arrays, zones, metadata):
    """Build the reduced graph of each zone, then of each group. Return
    three values: the list of these graphs, the row of each one in the index, without its
    block, and the key `classes_of_inner_edges` of the index (module docstring).
    """
    first_node_ids = list_first_node_ids(zones)
    # Cut the zones of each node mode into groups of 64 zones. Example: the zones 0 to 199
    # are on roads, and the zones 200 to 210 are ports. The groups start at the zones 0, 64,
    # 128, 192 and 200
    first_zone_ids_of_groups = []
    for _, zone_ids in groupby(
        range(len(zones)), lambda zone_id: zones[zone_id]["node_mode_id"]
    ):
        first_zone_ids_of_groups += list(zone_ids)[::MAX_ZONE_COUNT_OF_GROUP]
    reduced_graphs, rows_of_reduced_graphs = [], []
    # For each node mode, {class id: highest speed limit of the edges of this class}
    highest_limits_of_node_modes = [{} for _ in metadata["node_modes"]]
    # The first turn builds the reduced graphs of the zones. The second turn builds
    # those of the groups, and reads the graphs of the first turn. `first_zone_ids`
    # gives the first zone of each part, then the count of the zones
    for are_groups, first_zone_ids in (
        (False, range(len(zones) + 1)),
        (True, [*first_zone_ids_of_groups, len(zones)]),
    ):
        # A zone keeps its nodes with an edge to another zone. In the second turn, "zone"
        # means group: a group keeps its nodes with an edge to another group
        has_edge_to_other_zone = find_nodes_with_edges_to_other_zones(
            arrays, [first_node_ids[zone_id] for zone_id in first_zone_ids]
        )
        for first_zone_id, end_zone_id in pairwise(first_zone_ids):
            if are_groups:
                graph = join_reduced_graphs(
                    reduced_graphs[first_zone_id:end_zone_id]
                )
                node_ids = graph["kept_node_ids"]
            else:
                first_node_id = first_node_ids[first_zone_id]
                end_node_id = first_node_ids[end_zone_id]
                # `build_reduced_graph` takes the edges of the nodes of the zone only. The
                # value after the last node gives the end of its edges
                graph = {
                    **arrays,
                    "node_first_edge_ids": arrays["node_first_edge_ids"][
                        first_node_id : end_node_id + 1
                    ],
                }
                node_ids = range(first_node_id, end_node_id)
            node_mode_id = zones[first_zone_id]["node_mode_id"]
            reduced_graph, highest_limits = build_reduced_graph(
                graph,
                node_ids,
                has_edge_to_other_zone,
                # The class id of the contracted edges of this node mode
                len(metadata["classes"]) + node_mode_id,
            )
            reduced_graphs.append(reduced_graph)
            rows_of_reduced_graphs.append(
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
    # The last item of the list is for the whole network. Its edges are those inside the
    # groups, and those between two groups. The reduced graphs of the groups have the second
    # ones, which are not contracted edges. The pairs are in increasing order, so `dict` keeps
    # the highest limit of each class
    pairs = [
        pair
        for highest_limits in highest_limits_of_node_modes
        for pair in highest_limits.items()
    ]
    for graph in reduced_graphs[len(zones) :]:
        pairs += {
            (class_id, limit)
            for class_id, limit in zip(
                graph["edge_class_ids"],
                graph["edge_speed_limits_in_hundredths_of_km_per_hour"],
            )
            if class_id < len(metadata["classes"])
        }
    highest_limits_of_node_modes.append(dict(sorted(pairs)))
    classes_of_inner_edges = [
        [
            {
                "class_id": class_id,
                "highest_speed_limit_in_hundredths_of_km_per_hour": limit,
            }
            for class_id, limit in sorted(highest_limits.items())
        ]
        for highest_limits in highest_limits_of_node_modes
    ]
    return reduced_graphs, rows_of_reduced_graphs, classes_of_inner_edges


def get_rows_with_block(index: dict, block_name: str) -> list[dict]:
    """Return the rows of the index that have a block of this name: the rows of the reduced
    graphs for "reduced", and the rows of the zones for "graph" and "shapes"."""
    return index["reduced_graphs" if block_name == "reduced" else "zones"]


def list_first_node_ids(zones: list[dict]) -> list[int]:
    """Return the id of the first node of each zone, then the count of the nodes of the
    network. So the nodes of the zone 1 are between the values 1 and 2 of the list. Example,
    for the network of the module docstring: [0, 4, 8, 12, 13]. `zones` is the key `zones`
    of the index."""
    return list(accumulate((zone["node_count"] for zone in zones), initial=0))


def _list_arrays_of_block(index, block_name):
    """Return the rows of `index["arrays"]` that describe the arrays of a block, in the
    order of the arrays in this block."""
    return [row for row in index["arrays"] if row["block"] == block_name]


def _count_values_of_array(row, zone_or_graph):
    """Return how many values an array has in a zone or in a reduced graph. `row` is the row
    of the array in the index, and `zone_or_graph` is the row of the zone or of the reduced
    graph. Example: `node_points` has 2 values for each node, a latitude and a longitude. In
    a zone of 4 nodes, it has 2 x 4 = 8 values."""
    return row["value_count"] * zone_or_graph[f"{row['entity']}_count"]


def read_index_length(preamble: bytes) -> int:
    """Return the length of the index of a zones file, in bytes. A reader downloads the
    first bytes of the file, then knows how many bytes to ask for the index.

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
    """Return the ids of the zones that a load of an area needs, in increasing order. The id
    of a zone is the place of its row in `index["zones"]`, from 0.

    A zone is needed in two cases:

    - The bbox cuts its node mode, and the zone can hold a node inside the bbox. The module
      docstring explains this search.
    - The bbox does not cut its node mode. Example: with
      `node_modes_cut_by_bbox=["road"]`, the user wants every port of the world. So each
      zone of ports is needed.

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
    # The area can be empty, such as a box in the middle of a desert. The list then holds
    # the zone 0, because `select_part` needs a network to read. It finds no node of the
    # area in this zone, and raises the error for the user
    return zone_ids or [0]


def find_zones_near_bbox(index: dict, bbox: Sequence[float]) -> set[int]:
    """Return the ids of the zones that can hold a node inside a bbox, of every node mode.
    The module docstring explains this search (*How the zones of an area are found*).

    Args:
        index: The index of a zones file.
        bbox: As in `find_zones_of_area`.
    """
    # After the download, `select_part` rounds the sides of the bbox to the precision of the
    # points, 1e-7 degree. This search must find the zones of the same bbox
    curve_ranges = find_curve_ranges_that_cover(
        list(map(round_to_stored_degrees, bbox)),
        SIDE_OF_SMALLEST_SQUARE_FOR_ZONES,
    )
    # Two ranges never touch, and they are in increasing order. So one comparison is enough
    # for each zone: with the last range that starts at the end of the zone or before it.
    # Example: the ranges are 0 to 99 and 500 to 699, and the zone goes from 460 to 620.
    # This range is the second one. It ends after 460, so it meets the zone. For a zone from
    # 300 to 400, it is the first one. It ends before 300, so no range meets the zone
    first_positions = [first_position for first_position, _ in curve_ranges]
    zone_ids = set()
    for zone_id, zone in enumerate(index["zones"]):
        range_index = bisect_right(first_positions, zone["last_position"]) - 1
        if (
            range_index >= 0
            and zone["first_position"] < curve_ranges[range_index][1]
        ):
            zone_ids.add(zone_id)
    return zone_ids


def read_block(
    index: dict, zone_or_graph_id: int, block_name: str, content: bytes
) -> dict[str, array]:
    """Return the arrays of a block, by name. A later version of scgraph can write an array
    that this version does not know. The function then leaves this array out, as
    `network_file.read` does.

    Args:
        index: The index of the zones file.
        zone_or_graph_id: The id of the zone, or the id of the reduced graph for the block
            "reduced". It is the place of its row in the list that `get_rows_with_block`
            returns.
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
        bytes_of_each_array[row["name"]] = (
            values.itemsize * _count_values_of_array(row, zone_or_graph)
        )
    size = sum(bytes_of_each_array.values())
    # Ask for one byte more than the right size. When zlib gives it, the block is too long.
    # The limit is also never 0, which means "no limit" for zlib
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
    if block_name == "reduced":
        # The file holds these lengths in float32, to be smaller. A network has its lengths
        # in float64, so that the two kinds can go into one array
        arrays["metric_length"] = array("d", arrays["metric_length"])
    return {
        name: values
        for name, values in arrays.items()
        if name in ARRAYS_OF_REDUCED_GRAPH
        or network_file.get_array_format(name) is not None
    }
