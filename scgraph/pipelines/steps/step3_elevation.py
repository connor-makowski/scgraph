"""The elevation gain and loss of each edge of an assembled network, for its file.

`osm_region_multimodal` and `osm_world_multimodal` call `add_elevations` on the
arrays that `scgraph.network_assembly.assemble_network` returns. The function reads
these arrays as a geograph and calls `GeoGraph.create_elevation_metrics`, which gives
the rules. The shapes of these pipelines are simplified to within 50 m, so the samples
follow the simplified line. A file stores a value in decimetres, as an unsigned 16-bit
integer: from 0 to 6,553.5 m. Example: a climb of 24.8 m is stored as 248.
"""

import os
from array import array

from scgraph import Graph, array_views, network_file
from scgraph.edge_classes import CLASSES
from scgraph.geograph import GeoGraph
from scgraph.helpers import elevation_tiles

# The record of the tiles in the header of a network file. The step reads the tiles
# itself, so the download of the runner only writes the empty file that the runner
# keeps for each source.
SOURCES = {
    "elevation": {
        **elevation_tiles.SOURCE,
        "url": "https://s3.amazonaws.com/elevation-tiles-prod/skadi/",
        "download": lambda url, filename: _record_tiles(filename),
    }
}


def _record_tiles(filename):
    # The dict identifies the tiles in the header, in place of a digest of the file
    open(filename, "w").close()
    return {"format": elevation_tiles.TILE_FORMAT}


def add_elevations(
    arrays: dict,
    cache_dir: str | os.PathLike | None = None,
    keep_tiles: bool = True,
) -> None:
    """Add the elevation gain and loss of each edge to the arrays of a network file,
    and remove `edge_is_bridge_or_tunnel`, which a file does not hold.

    Args:
        arrays: The arrays of the network, as `assemble_network` returns them with
            `keep_bridge_or_tunnel_flags=True`. `edge_class_ids` gives the classes
            of `scgraph.pipelines.CLASSES`. The geograph reads the arrays in place.
        cache_dir: The cache directory that keeps the tiles.
        keep_tiles: As in `create_elevation_metrics`. The world build gives False.

    Raises:
        ValueError: An edge climbs or descends more than 6,553.5 m.
    """
    edge_arrays = (
        arrays["node_first_edge_ids"],
        arrays["edge_destination_node_ids"],
        arrays["metric_length"],
    )
    geograph = GeoGraph._build_from_edge_arrays(
        edge_arrays,
        arrays["edge_class_ids"],
        classes=[
            {"name": name, "edge_mode": mode} for name, mode in CLASSES.items()
        ],
        edge_is_bridge_or_tunnel=arrays.pop("edge_is_bridge_or_tunnel", None),
        graph=Graph.from_edge_arrays(*edge_arrays, copy=False),
        nodes=array_views.NodePoints(arrays["node_points"]),
        intermediate_nodes=array_views.EdgeShapes(arrays),
        coordinate_dtype="int32",
    )
    geograph.create_elevation_metrics(
        cache_dir=cache_dir, keep_tiles=keep_tiles
    )
    for name, metric in zip(
        network_file.ELEVATION_ARRAYS, ("elevation_gain", "elevation_loss")
    ):
        metres = geograph._read_metric_weights(metric)
        try:
            arrays[name] = array("H", (round(10 * value) for value in metres))
        except OverflowError:
            raise ValueError(
                f"An edge climbs or descends {max(metres):.1f} m: a network file "
                "stores 6,553.5 m at most"
            ) from None
