"""Build a multimodal network region by region, then merge the files of the regions.

`osm_region_multimodal` builds one network from one OpenStreetMap file, and the whole graph is
in memory. The streets of the world need more memory than one machine of GitHub has.
This module cuts such a build in jobs. `scgraph.pipelines.osm_world_streets` runs them.

THE TWO STEPS

1. `build_region_file` builds the network of one region, from the extract of this region. It
   writes a "region file": a network file with the roads and the railways of the region. Each
   road that crosses the border ends at a border node (`scgraph.sources.osm.region_cut`). The
   file holds each hub near these roads, with its connectors to them. It holds no sea lane and
   no flight, and it keeps every component, however small. The jobs of the regions do not
   depend on each other.
2. `merge_region_files` merges the region files into one network file
   (`scgraph.network_assembly.region_merging`). It adds the sea lanes and the flights, and
   keeps the components of the whole network.

Example: the regions `luxembourg` and `saarland`, each with its extract and its `.poly` file
from Geofabrik, give two region files. Their merge has the routes of one build from both
extracts.

WHAT EACH STEP NEEDS

Build every region first, in any order. Then merge.

- Both steps take the eight sources of `osm_region_multimodal.SOURCE_TABLE` other than `osm`.
- `build_region_file` also takes the extract of its region, and the `.poly` file of every region.
  Give these files in the same order for each region. Leave out a region without a road: it
  cannot be built.
- Use extracts of the same day. A way that changed between two days can lose its crossing of the
  border (`scgraph.sources.osm.region_cut`).
- Each region needs the same options. `build_region_file` ignores `min_node_count_of_component`:
  give it to `merge_region_files`.
- `merge_region_files` needs the files of all the regions.

WHAT DIFFERS FROM ONE BUILD

- A road that crosses a border has a node more in the middle of the edge that crosses it, or up
  to three nodes in one place (`region_merging`, *How a route passes a border node*).
- `min_node_count_of_component` counts the nodes of the merged network. One build counts the
  nodes before the contraction of the chains.
- The sea lanes keep each of their nodes.
- A hub near a border can join another road or another railway than in one build. A region
  chooses the connectors with the components of its own roads, and the merge keeps the shortest
  one of each travel profile.
- The merge removes the small components after the contraction. A node where one of them joined
  a road can stay in the middle of this road, so a place can snap to another node.
- A dead end whose only road crosses a border can lose its node. In its region, this road comes
  from the border node and goes back to it. So the contraction removes the dead end, as a node in
  the middle of a road.
- A ferry near a border can join another road, or lose its road: its closest road can be across
  the border.
- The merged network allows a turn that OpenStreetMap forbids when the restriction goes through a
  way that crosses a border (`scgraph.sources.osm.region_cut`).
- Two roads that meet at a junction outside every polygon are not joined there.
- A street that a border cuts can be lost, or closed to a vehicle, when a turn restriction
  closes its only way in or its only way on. One build sees the whole street, and lets a
  vehicle turn back at its end.
- A border node on the ground is one more sample of the elevations, so the climb of a road that
  crosses a border can change by a few metres.
"""

import hashlib
import os
import tempfile
from array import array
from collections import defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path

from scgraph.geometry.coordinates import encode_coordinate
from scgraph.network_assembly.region_merging import merge_networks
from scgraph.network_model import network_file
from scgraph.network_model.node_modes import build_node_mode_ids
from scgraph.network_model.travel_profile_access import (
    OPEN_TO_EVERY_TRAVEL_PROFILE,
)
from scgraph.pipelines import osm_region_multimodal
from scgraph.pipelines.network_builder import write_network
from scgraph.pipelines.steps import step1_hub_tables, step2_hub_connectors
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
    # The merge compares them, except the name of the region
    record = {
        "region": region,
        "regions_of_merge": regions,
        "sha256_of_polygons": hashlib.sha256(
            b"".join(Path(polygon_files[name]).read_bytes() for name in regions)
        ).hexdigest(),
        "pipeline_version": osm_region_multimodal.PIPELINE_VERSION,
        # Without the folders and `offline`, which do not change the network
        "build_options": {
            name: value
            for name, value in build_options.items()
            if name in osm_region_multimodal.OPTIONS
        },
    }
    return write_network(network, filename, {**metadata, **record})


def merge_region_files(
    region_files: Sequence[str | os.PathLike],
    files: dict[str, str],
    filename: str | os.PathLike,
    metadata: dict,
    min_node_count_of_component: int | None = None,
) -> str:
    """Merge the files of all the regions into one network file. The result does not depend on
    the order of `region_files`.

    Args:
        region_files: The path of each region file.
        files: The path of each source of `osm_region_multimodal.SOURCE_TABLE`, without `osm`.
        filename: The path of the merged file. Its folder needs
            free space: about 3.5 times the size of the region files, with the merged file.
        metadata: The metadata of the merged network (`scgraph.pipelines.build_metadata`).
        min_node_count_of_component: The smallest number of nodes of a kept component. None
            keeps only the largest component.

    Returns:
        The `content_sha256` of the merged file.

    Raises:
        ValueError: A file is not a region file, or the files are not those of all the regions
            of one merge. Or two files have different options, polygons or versions of the
            pipeline. The merge does not compare the sources of the regions.
    """
    # 1. The regions, in one order
    regions = [network_file.read(path, mapped=True) for path in region_files]
    for path, (_, own_header) in zip(region_files, regions):
        if "region" not in own_header:
            raise ValueError(f"{path} is not a region file")
    regions.sort(key=lambda region: region[1]["region"])
    networks, headers = zip(*regions)
    header = headers[0]
    _check_regions_of_one_merge(headers)
    folder = os.path.dirname(os.path.abspath(filename))
    for network, own_header in regions:
        network["node_mode_ids"] = build_node_mode_ids(own_header["node_modes"])
    # 2. The sea lanes, the hubs that a region joins to its roads, and the flights
    sea_network, hub_node_mode_ids = _join_sea_lanes_at_hubs(
        networks, headers, files
    )
    # 3. The merge
    with tempfile.TemporaryDirectory(
        dir=folder, prefix="merge_", ignore_cleanup_errors=True
    ) as work_folder:
        arrays = merge_networks(
            networks,
            sea_network,
            hub_node_mode_ids=hub_node_mode_ids,
            travel_profile_count=len(header["travel_profiles"]),
            min_node_count_of_component=min_node_count_of_component,
            folder=work_folder,
        )
        node_mode_table = osm_region_multimodal.NODE_MODE_TABLE
        tables = node_mode_table, header["classes"], header["travel_profiles"]
        return write_network((arrays, *tables), filename, metadata)


def _check_regions_of_one_merge(headers):
    first = headers[0]
    names = [header["region"] for header in headers]
    regions = sorted(first["regions_of_merge"])
    if names != regions:
        raise ValueError(
            f"The merge needs one file for each of the regions {regions}: got the files of "
            f"{names}"
        )
    for header in headers:
        for key in (
            "regions_of_merge",
            "sha256_of_polygons",
            "classes",
            "travel_profiles",
            "pipeline_version",
            "build_options",
        ):
            if header[key] != first[key]:
                raise ValueError(
                    f"The files of a merge need the same {key}: {first['region']!r} has "
                    f"{first[key]}, and {header['region']!r} has {header[key]}"
                )


def _join_sea_lanes_at_hubs(networks, headers, files):
    """Return the network of the sea lanes, of the flights and of the hubs that a region joins
    to its roads, and the node mode ids of the hubs."""
    node_modes = [row["name"] for row in osm_region_multimodal.NODE_MODE_TABLE]
    hubs = osm_region_multimodal.read_hubs(files)
    hub_node_mode_ids = {node_modes.index(hub.node_mode) for hub in hubs}
    # The networks that the connectors of each hub join, in all the regions. Two ports can
    # have one number, so the point of a hub is a part of its key
    joined_modes = defaultdict(set)
    for network in networks:
        modes = network["node_mode_ids"]
        for u, mode in enumerate(modes):
            if mode in hub_node_mode_ids:
                point = network["node_points"][2 * u : 2 * u + 2]
                hub = node_modes[mode], network["external_node_ids"][u], *point
                for e in range(*network["node_first_edge_ids"][u : u + 2]):
                    destination_id = network["edge_destination_node_ids"][e]
                    joined_modes[hub].add(modes[destination_id])
    joined_hubs, network_counts = [], []
    for hub in hubs:
        point = map(encode_coordinate, hub.point)
        modes = joined_modes.get((hub.node_mode, hub.id, *point))
        if modes:
            joined_hubs.append(hub)
            network_counts.append(len(modes))
    class_table = headers[0]["classes"]
    sea = osm_region_multimodal.read_sea_lanes(
        files, {row["name"]: i for i, row in enumerate(class_table)}
    )
    sea["edge_travel_profile_access"] = array(
        "B", [OPEN_TO_EVERY_TRAVEL_PROFILE]
    ) * len(sea["edge_destination_node_ids"])
    # The road nodes come first in a file
    points_of_roads = [
        network["node_points"][: 2 * header["node_modes"][0]["node_count"]]
        for network, header in zip(networks, headers)
    ]
    mask = osm_region_multimodal.build_land_mask(
        files, filter(len, points_of_roads)
    )
    sea_network, _ = step2_hub_connectors.join_networks_at_hubs(
        {"sea": sea},
        joined_hubs,
        mask,
        node_modes,
        class_table,
        len(headers[0]["travel_profiles"]),
        flights=step1_hub_tables.read_flights(files["flights"]),
        network_counts_elsewhere=network_counts,
    )
    return sea_network, hub_node_mode_ids
