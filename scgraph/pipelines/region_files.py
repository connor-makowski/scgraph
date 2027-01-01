"""Build a large multimodal network region by region, then merge the files of the regions.

WHICH PROBLEM IT SOLVES

`osm_region_multimodal` builds a network in one build, with its whole graph in memory. The
streets of the world need more memory than one computer of a public runner has. (A public runner
is a computer that GitHub lends to run the workflows of a project.) This module builds one
smaller network for each region, then merges them. So each step fits in a small computer.
`scgraph.pipelines.osm_world_streets` runs these steps for the streets of the world.

WHAT A REGION IS

A region is a part of the world that has its own OpenStreetMap file. The regions of
`GeoGraph.build_geograph(regions=[...])` are regions too, but the build uses them in another way:

| Question               | `build_geograph(regions=[...])` | This module                         |
|------------------------|---------------------------------|-------------------------------------|
| What can be a region?  | An extract of Geofabrik, such   | The same, or a rectangle of the     |
|                        | as `europe/denmark`             | world cut out of the planet file    |
| Does it need a border? | No                              | Yes: a polygon, in a `.poly` file   |
| How many builds?       | One, which reads the files of   | One for each region, then a merge   |
|                        | all the regions together        |                                     |

THE TWO STEPS

1. `build_region_file` builds the network of one region, and writes it to a "region file". The
   regions do not depend on each other, so several computers can build them at the same time.
2. `merge_region_files` merges all the region files into one network file.

AN EXAMPLE, FROM THE SOURCES TO THE MERGED NETWORK

The region `west` has the longitudes below 0, and the region `east` the longitudes above 0.
OpenStreetMap has four nodes and four ways:

          west            |            east

        1 ~ ~ ~ ~ ~ ~ ~ ~ | ~ ~ ~ ~ ~ ~ ~ ~ ~ 4        way 8: a ferry from 1 to 4, 2.2 km
        |                 |                  |
        | way 5, 1.1 km   |                  | way 9, 1.1 km
        |                 |                  |
        2 --------------- | ---------------- 3        way 7: a road from 2 to 3, 2.2 km

*The sources.* The OpenStreetMap file of a region is its "extract". It holds each way that has a
node in the region. The ways 7 and 8 have one node in each region. So both extracts
hold them whole.

*The cut.* If both files kept the whole ways 7 and 8, the merged network would have them
twice. So each region cuts them in their middle, and keeps its own half
(`scgraph.sources.osm.region_cut`). A "border node" is a node that the build adds where a road
crosses the border of a region. It is b7 on the way 7. A ferry is a way of OpenStreetMap too, so
it is cut in the same way, at b8.

*The region files.* Each build gives one file:

| File   | Its roads and ferries, in both directions            |
|--------|------------------------------------------------------|
| `west` | 1-2 (1.1 km), 2-b7 (1.1 km), 1-b8 (1.1 km, ferry)    |
| `east` | 3-4 (1.1 km), 3-b7 (1.1 km), 4-b8 (1.1 km, ferry)    |

*The merge.* Both files give the same id to b7. So the merge joins the two halves there, and the
two halves of the ferry at b8 (`scgraph.network_assembly.region_merging`).

*A route.* From 2 to 4, one build gives 2, 3, 4: 2.2 + 1.1 = 3.3 km. The merged network gives
2, b7, 3, 4: 1.1 + 1.1 + 1.1 = 3.3 km.

WHAT HAPPENS TO THE HUBS AND TO THE SEA LANES

A "hub" is a port, an airport or a rail terminal. "Connectors" are the edges that join it to the
roads, to the railways and to the sea lanes.

- A region file holds each hub near its roads, with its connectors to the roads and to the
  railways.
- The sea lanes and the flights go from one region to another, and they come from files of their
  own. They need little memory. So the merge reads them once, and adds them.

WHY THE RESULT IS THE NETWORK OF ONE BUILD

- Each half of a cut way is in one region file, and the two halves have the length of the way.
- A route cannot turn back at a border node, so the cut adds no new route.
- A region file keeps every road, even a road that nothing joins to the others inside the
  region. Another region can join it to the rest. Only the merge sees the whole network, so only
  the merge removes the roads that stay alone.

WHAT EACH STEP NEEDS

Build every region first, in any order. Then merge.

- Both steps take the eight sources of `osm_region_multimodal.SOURCE_TABLE` other than `osm`.
- `build_region_file` also takes the extract of its region, and the `.poly` file of every
  region. A `.poly` file gives the border of a region as a polygon. Geofabrik publishes one
  beside each of its extracts. Give these files in the same order for each region. Leave out a
  region without a road: it cannot be built.
- Use extracts of the same day. A way that changed between two days can lose its crossing of the
  border (`scgraph.sources.osm.region_cut`).
- Each region needs the same options. `build_region_file` ignores `min_node_count_of_component`:
  give it to `merge_region_files`.
- `merge_region_files` needs the files of all the regions.

WHAT DIFFERS FROM ONE BUILD

The nodes:

- A way that crosses a border has one to three more nodes, all at the place of the cut
  (`region_merging`, *Why a border node becomes several nodes*).
- A dead end whose only road crosses a border can lose its node. Example: without the way 9, the
  road ends at 3. In `east`, a route can then only go from b7 to 3, and back to the border. So
  the build takes 3 for a point in the middle of a road, and removes it.
- The sea lanes keep each of their nodes. One build removes those where a route can only go
  straight on.
- `min_node_count_of_component` counts the nodes of the merged network. One build counts them
  before it removes the nodes in the middle of the roads.
- One build removes the small groups of roads that no route can enter or leave. Then it removes
  the nodes in the middle of the roads. Here, each region removes these nodes, and only the
  merge removes the small groups. So the node where such a group met a road stays in the middle
  of this road. A place can have this node as its closest node.

The hubs and the ferries near a border:

- A hub can join another road or another railway than in one build. Each region chooses the
  connectors of a hub without the roads of the other regions. Then the merge keeps the shortest
  connector for each travel profile, such as car or bike.
- A ferry can join another road, or no road. Each end of a ferry joins the closest road, and this
  road can be on the other side of the border.

The junctions near a border:

- A turn restriction, such as "no left turn", is lost when it goes through a way that crosses the
  border. The merged network allows this turn (`scgraph.sources.osm.region_cut`).
- A street that a border cuts can be lost, or closed to a vehicle, when a turn restriction
  closes its only way in or its only way on. One build sees the whole street, and lets a
  vehicle turn back at its end.
- Two roads that meet at a junction outside every polygon are not joined there.

The elevations:

- A build reads the elevation of the ground at each node. A border node on the ground is one more
  reading, so the climb of a road that crosses a border can change by a few metres.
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
            the region. Give the same names in the same order for every region. Two polygons can
            overlap, and a node in both goes to the first region of this order.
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
    # The merge reads these facts in the header of the file. All but the name of the region must
    # be the same in all the files (`_check_regions_of_one_merge`)
    facts_about_the_region_build = {
        "region": region,
        "regions_of_merge": regions,
        "sha256_of_polygons": hashlib.sha256(
            b"".join(Path(polygon_files[name]).read_bytes() for name in regions)
        ).hexdigest(),
        "pipeline_version": osm_region_multimodal.PIPELINE_VERSION,
        # The options that change the network. A folder or `offline` can differ
        "build_options": {
            name: value
            for name, value in build_options.items()
            if name in osm_region_multimodal.OPTIONS
        },
    }
    return write_network(
        network, filename, {**metadata, **facts_about_the_region_build}
    )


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
    # 1. The (arrays, header) of each region, sorted by name. So the order of the arguments does
    # not change the result
    regions = [network_file.read(path, mapped=True) for path in region_files]
    for path, (_, header_of_region) in zip(region_files, regions):
        if "region" not in header_of_region:
            raise ValueError(f"{path} is not a region file")
    regions.sort(key=lambda region: region[1]["region"])
    networks, headers = zip(*regions)
    first_header = headers[0]
    _check_regions_of_one_merge(headers)
    folder = os.path.dirname(os.path.abspath(filename))
    for network, header_of_region in regions:
        # A file gives only the count of the nodes of each node mode. The merge needs the node
        # mode of each node
        network["node_mode_ids"] = build_node_mode_ids(
            header_of_region["node_modes"]
        )
    # 2. The network that belongs to no region: the sea lanes, the flights and the hubs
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
            travel_profile_count=len(first_header["travel_profiles"]),
            min_node_count_of_component=min_node_count_of_component,
            folder=work_folder,
        )
        node_mode_table = osm_region_multimodal.NODE_MODE_TABLE
        tables = (
            node_mode_table,
            first_header["classes"],
            first_header["travel_profiles"],
        )
        return write_network((arrays, *tables), filename, metadata)


def _check_regions_of_one_merge(headers):
    """Raise a `ValueError` when the files cannot be merged: a region is missing or is there
    twice, or two files come from different borders, options or versions of the pipeline. With
    two different borders, for example, a road could be in no file, or in two files.
    """
    first_header = headers[0]
    given_regions = [header["region"] for header in headers]
    expected_regions = sorted(first_header["regions_of_merge"])
    if given_regions != expected_regions:
        raise ValueError(
            f"The merge needs one file for each of the regions {expected_regions}: got the "
            f"files of {given_regions}"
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
            if header[key] != first_header[key]:
                raise ValueError(
                    f"The files of a merge need the same {key}: "
                    f"{first_header['region']!r} has {first_header[key]}, and "
                    f"{header['region']!r} has {header[key]}"
                )


def _join_sea_lanes_at_hubs(networks, headers, files):
    """Build the network that belongs to no region: the sea lanes, the flights, and
    each hub that a region file holds, with its connector to the sea lanes.

    A hub must join two networks at least. Otherwise no route passes through it, and the network
    leaves it out. The roads of a hub are in the region files, so the function first counts the
    networks that the hub joins there. Example: a port joins the roads of `west`, and the roads
    and the railways of `east`. It joins two networks in the region files, road and rail. The sea
    lanes are its third one.

    Returns:
        The arrays of this network, and the node mode ids of the hubs.
    """
    node_mode_names = [
        row["name"] for row in osm_region_multimodal.NODE_MODE_TABLE
    ]
    hubs = osm_region_multimodal.read_hubs(files)
    hub_node_mode_ids = {node_mode_names.index(hub.node_mode) for hub in hubs}
    # {hub: the node modes that its connectors reach, in all the region files}. Two ports of the
    # table can have one number, so the key of a hub also holds its point
    node_mode_ids_joined_by_hub = defaultdict(set)
    for network in networks:
        node_mode_ids = network["node_mode_ids"]
        for node_id, node_mode_id in enumerate(node_mode_ids):
            if node_mode_id in hub_node_mode_ids:
                point = network["node_points"][2 * node_id : 2 * node_id + 2]
                hub_key = (
                    node_mode_names[node_mode_id],
                    network["external_node_ids"][node_id],
                    *point,
                )
                for edge_id in range(
                    *network["node_first_edge_ids"][node_id : node_id + 2]
                ):
                    destination_id = network["edge_destination_node_ids"][
                        edge_id
                    ]
                    node_mode_ids_joined_by_hub[hub_key].add(
                        node_mode_ids[destination_id]
                    )
    hubs_in_region_files, network_count_of_each_hub = [], []
    for hub in hubs:
        point = map(encode_coordinate, hub.point)
        joined_node_mode_ids = node_mode_ids_joined_by_hub.get(
            (hub.node_mode, hub.id, *point)
        )
        if joined_node_mode_ids:
            hubs_in_region_files.append(hub)
            network_count_of_each_hub.append(len(joined_node_mode_ids))
    class_table = headers[0]["classes"]
    sea = osm_region_multimodal.read_sea_lanes(
        files, {row["name"]: i for i, row in enumerate(class_table)}
    )
    sea["edge_travel_profile_access"] = array(
        "B", [OPEN_TO_EVERY_TRAVEL_PROFILE]
    ) * len(sea["edge_destination_node_ids"])
    # The land mask tells the land from the water around the roads. The path of a port to the sea
    # lanes stays on the water. In a file, the road nodes come first
    points_of_road_nodes_of_each_region = [
        network["node_points"][: 2 * header["node_modes"][0]["node_count"]]
        for network, header in zip(networks, headers)
    ]
    mask = osm_region_multimodal.build_land_mask(
        files, filter(len, points_of_road_nodes_of_each_region)
    )
    sea_network, _ = step2_hub_connectors.join_networks_at_hubs(
        {"sea": sea},
        hubs_in_region_files,
        mask,
        node_mode_names,
        class_table,
        len(headers[0]["travel_profiles"]),
        flights=step1_hub_tables.read_flights(files["flights"]),
        network_count_of_each_hub_elsewhere=network_count_of_each_hub,
    )
    return sea_network, hub_node_mode_ids
