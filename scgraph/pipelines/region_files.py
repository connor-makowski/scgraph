"""Build the network of one region of a larger multimodal network.

`osm_region_multimodal` builds one network from one OpenStreetMap file, and the whole graph is
in memory. The streets of the world need more memory than one computer of a public runner has.
This module cuts such a build in jobs. No pipeline uses it yet: its functions are internal.

`build_region_file` builds the network of one region, from the extract of this region. It writes
a "region file": a network file with the roads and the railways of the region. Each road that
crosses the border ends at a border node (`scgraph.sources.osm.region_cut`). The file holds each
hub near these roads, with its connectors to them. It holds no sea lane and no flight, and it
keeps every component, however small. The jobs of the regions do not depend on each other.

Example: the regions `luxembourg` and `saarland`, each with its extract and its `.poly` file
from Geofabrik, give two region files. A road between the two regions ends at the same border
node in both files.
"""

import os
from collections.abc import Mapping

from scgraph.pipelines import osm_region_multimodal
from scgraph.pipelines.network_builder import write_network
from scgraph.sources.osm.region_cut import RegionCut, read_region_polygon


def build_region_file(
    files: dict[str, str],
    polygon_files: Mapping[str, str | os.PathLike],
    region: str,
    filename: str | os.PathLike,
    metadata: dict,
    **build_options: object,
) -> str:
    """Build the network of one region, and write its region file.

    Args:
        files: The path of each source of `osm_region_multimodal.SOURCE_TABLE`. The source `osm`
            is the extract of the region.
        polygon_files: The path of the `.poly` file of each region of the merge, by the name of
            the region. Every region of the merge takes the same names in the same order: a node
            in two polygons is in the first region.
        region: The name of the region to build.
        filename: The path of the region file.
        metadata: The metadata of the build (`scgraph.pipelines.build_metadata`).
        build_options: The other keywords of `osm_region_multimodal.build`.

    Returns:
        The `content_sha256` of the region file.
    """
    regions = list(polygon_files)
    network = osm_region_multimodal.build(
        files,
        region_cut=RegionCut(
            [read_region_polygon(polygon_files[name]) for name in regions],
            regions.index(region),
        ),
        **build_options,
    )
    return write_network(
        network,
        filename,
        {**metadata, "region": region, "regions_of_merge": regions},
    )
