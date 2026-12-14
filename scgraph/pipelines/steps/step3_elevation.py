"""The elevation gain, the elevation loss and the steepest grade of each edge of a
network, before the contraction of its chains, and the elevation of each node.

`osm_region_multimodal` and `osm_world_multimodal` call `add_elevations` on the graph
of the network, before `scgraph.network_assembly.assembly.assemble_network`. Before the
contraction, the flag of a bridge or a tunnel is exact for each edge.
`scgraph.sources.elevation_tiles.compute_edge_elevations` gives the rules. The
contraction then adds up the gains and the losses of each chain, as it adds up the
lengths, and keeps the steepest grade of the chain. A node of the sea lanes gets 0. A
port gets the elevation of the land node that its connector joins. The shapes of these
pipelines are simplified to within 50 m, so the samples follow the simplified line.
`osm_extract_ways` calls `add_elevations` on the arrays of its read, which contracts no
chain and keeps every shape point.

A file stores a gain or a loss in decimetres, as an unsigned 16-bit integer: from 0 to
6,553.5 m. Example: a climb of 24.8 m is stored as 248.
"""

import os
from array import array

from scgraph.sources.elevation_tiles import compute_edge_elevations


def add_elevations(
    graph: dict,
    edge_is_bridge_or_tunnel: array | None,
    node_mode_table: list[dict],
    class_table: list[dict] | None,
    cache_dir: str | os.PathLike | None,
    offline: bool | None,
    keep_tiles: bool,
) -> None:
    """Add the elevation arrays of a network file to the arrays of a graph: the
    elevation of each node, and the elevation gain, the elevation loss and the
    steepest grade of each edge.

    Args:
        graph: The graph of the network, as `assembly.forbid_turns` returns
            it, with int32 points, and with `node_mode_ids` if it has several node
            modes.
        edge_is_bridge_or_tunnel: 1 for each edge on a bridge or in a tunnel, as
            `assembly.build_graph_from_pieces` gives it, or None.
        node_mode_table: The node modes that `node_mode_ids` gives. A node of the
            node mode `sea` gets 0.
        class_table: The classes that `edge_class_ids` gives, or None for a graph
            without classes. A ferry, a sea lane or a flight climbs nothing.
        cache_dir: The cache directory that keeps the tiles.
        offline: As in `GeoGraph.add_elevations`.
        keep_tiles: As in `GeoGraph.add_elevations`. The world build gives False.

    Raises:
        ValueError: An edge climbs or descends more than 6,553.5 m.
    """
    arrays = dict(graph)
    if edge_is_bridge_or_tunnel is not None:
        arrays["edge_is_bridge_or_tunnel"] = edge_is_bridge_or_tunnel
    graph.update(
        compute_edge_elevations(
            arrays,
            node_mode_table=node_mode_table,
            class_table=class_table,
            cache_dir=cache_dir,
            offline=offline,
            keep_tiles=keep_tiles,
        )
    )
