"""The elevation gain and loss of each edge of a network, before the contraction of
its chains, and the elevation of each node.

`osm_region_multimodal` and `osm_world_multimodal` call `add_elevations` on the graph
of the network, before `scgraph.network_assembly.assembly.assemble_network`. Before the
contraction, the flag of a bridge or a tunnel is exact for each edge. The function
reads the graph as a geograph, and `GeoGraph.create_elevation_metrics` gives the
rules. The contraction then adds up the values of each chain, as it adds up the
lengths. A node of the sea lanes gets 0. A port gets the elevation of the land node
that its connector joins. The shapes of these pipelines are simplified to within 50 m,
so the samples follow the simplified line.

A file stores a value in decimetres, as an unsigned 16-bit integer: from 0 to
6,553.5 m. Example: a climb of 24.8 m is stored as 248.
"""

import os
from array import array

from scgraph.search.graph_backend import Graph
from scgraph.network_model import array_views
from scgraph.network_model.edge_classes import CLASS_TABLE
from scgraph.geographs.geograph import GeoGraph


def add_elevations(
    graph: dict,
    edge_is_bridge_or_tunnel: array | None,
    node_mode_table: list[dict],
    cache_dir: str | os.PathLike | None,
    keep_tiles: bool,
) -> None:
    """Add the elevation gain and loss of each edge and the elevation of each node to
    the arrays of a graph.

    Args:
        graph: The graph of the network, as `assembly.forbid_turns` returns
            it, with int32 points and `edge_class_ids` of
            `scgraph.pipelines.CLASS_TABLE`, and `node_mode_ids`. The geograph reads
            its arrays in place.
        edge_is_bridge_or_tunnel: 1 for each edge on a bridge or in a tunnel, as
            `assembly.build_graph_from_pieces` gives it, or None.
        node_mode_table: The node modes that `node_mode_ids` gives. A node of the
            node mode `sea` gets 0.
        cache_dir: The cache directory that keeps the tiles.
        keep_tiles: As in `create_elevation_metrics`. The world build gives False.

    Raises:
        ValueError: An edge climbs or descends more than 6,553.5 m.
    """
    edge_arrays = (
        graph["node_first_edge_ids"],
        graph["edge_destination_node_ids"],
        graph["metric_length"],
    )
    geograph = GeoGraph._build_from_edge_arrays(
        edge_arrays,
        graph["edge_class_ids"],
        class_table=CLASS_TABLE,
        edge_is_bridge_or_tunnel=edge_is_bridge_or_tunnel,
        graph=Graph._from_edge_arrays(*edge_arrays),
        nodes=array_views.NodePoints(graph["node_points"]),
        intermediate_nodes=array_views.EdgeShapes(graph),
        coordinate_dtype="int32",
        node_mode_table=node_mode_table,
        node_mode_ids=graph["node_mode_ids"],
    )
    gains_dm, losses_dm, node_elevations_m = geograph._read_elevations(
        cache_dir, keep_tiles
    )
    graph["edge_elevation_gains_dm"] = gains_dm
    graph["edge_elevation_losses_dm"] = losses_dm
    graph["node_elevations_m"] = node_elevations_m
