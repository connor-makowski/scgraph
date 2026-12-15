"""The network release that this version of scgraph loads.

A network release is a set of network files that scgraph publishes together, as the
assets of one GitHub release. Its tag names it, for example `networks-2026.11.20`. A
published network release is never changed.

This module pins one network release. `GeoGraph.load_geograph("europe")` loads the
file `europe` of this release, unless the caller passes another `network_release`. The same
version of scgraph therefore loads the same networks on every machine and at any date.
The module also records the digest of each file, so that `load_geograph` refuses a
download that is not the published file.

`utils/pin_network_release.py TAG` writes this module. Do not edit it by hand.
"""

__all__ = ["TAG"]

# The tag of the pinned network release
TAG = "networks-2026.12.14"
# The `content_sha256` of each network file of this release. A key is the name of a
# network. It ends with `.no_shapes` for the file without the shapes of the edges.
# `load_geograph` checks each file that it downloads from this release against its
# value here.
CONTENT_SHA256 = {
    "africa.no_shapes": "c63d3186a490becd81d934c5c9650f380bf85bb657f2faa5fef826bcbf10c895",
    "africa": "6edeb5efbb9057a1fa912d6977064eba5b5e04cff462933765a3d77f21a1a13a",
    "east_southeast_asia.no_shapes": "ea4b8b25987bd2beeb1a44e6e98f28dd4ffbdd2b770cb80be6ccfaab21bbf606",
    "east_southeast_asia": "178b915efbde14a77fcc2ff6fa238461db2a76b72cfe673f3120bdd10b3c4fce",
    "europe.no_shapes": "bc441892c5937e5455a40a5c6ca0c3f6aae66892941bce9cd3166bd741faa066",
    "europe": "9666ea70bbef5acb9246494749201786dff49f50738e2c4e172d88bee7d758e5",
    "north_america.no_shapes": "9e0077ddfc83060c207a8486702f8e2db4e91d25766b32bedf57240f0ec7d89a",
    "north_america": "8ad50792a7c5cababb21c2b5ffd7246c87dde60bfae7e518c62632160d98b298",
    "north_asia.no_shapes": "da05b1d5cfa2bcca7353e9afea402143e8e24689a28cbf1a4f2f5c3cb61a2cf5",
    "north_asia": "39c23526c42dafe0d9457fe16bdeded4344187d4c188c4d1dd0b1fbf76175be9",
    "oceania.no_shapes": "0b7a8d6cf0ade1a6114f711af5f703bbdc9b6575b8812e48d14658b7c631b629",
    "oceania": "72001ee89c7d9f501445ed4f373eb723fb83ec8f8573eb21a2688a7d4553b0a4",
    "south_america.no_shapes": "a0d8cad081df85b234b79a876610a637b8f67bb1011e3cdb41dd368da4ce1df5",
    "south_america": "03fd2fdf5c12ec9a0cade95062ca5af629c8fe61ee5459dc9bfe7bf32f7151e6",
    "west_south_asia.no_shapes": "0ee9bcb793db1a4072258a25e7e3a5cbdc1c1b313aa704b5e8c9c5b65f3f22ae",
    "west_south_asia": "6d1e546b2e89fcb36ae1af6fe54e0c3f1311843072ef517166b8194e6abbde9c",
    "world_multimodal.no_shapes": "c5fb6d2a2cebfe7070142bb5e7ea2ef0113a11c2bd117057b4c48ca6a1c65e02",
    "world_multimodal": "f12cb19ebceb79600a36b912b4f73384e5498fb1a9376f056f0613d095719ecb",
    "world_rail.no_shapes": "a250d38c1f1901a8eccd929c1050afff8f22adc0d2945801a13c5772f47eb5e4",
    "world_rail": "5c148ad06c00c9dd1366e6e04505f383bf5bb6ba017a06e12a5e58d71e0204ee",
    "world_sea.no_shapes": "5117570f72db617b97be374c594d74853c9502f8f2ba6bf8c6b9f38a8c881c84",
    "world_sea": "69e581853ab122a65cd34a842d98134c1d9c1348c5691e7951eee6cfd6096c83",
}
# What `GeoGraph.list_geographs` says of each network of this release: its numbers of
# nodes and of edges, the size in MB of its download with and without the shapes of the
# edges, the time of its newest source data (None when no source gives a time), and its
# description.
NETWORKS = {
    "africa": {
        "nodes": 405832,
        "edges": 801513,
        "download_mb": 20.6,
        "download_mb_without_intermediate_nodes": 12.9,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -35 and 38 and longitudes -18 and 52, with every sea lane, port and airport of the world",
    },
    "east_southeast_asia": {
        "nodes": 897797,
        "edges": 1722385,
        "download_mb": 57.3,
        "download_mb_without_intermediate_nodes": 29.9,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -11 and 55 and longitudes 92 and 150, with every sea lane, port and airport of the world",
    },
    "europe": {
        "nodes": 1466533,
        "edges": 2673038,
        "download_mb": 67.0,
        "download_mb_without_intermediate_nodes": 42.6,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 34 and 72 and longitudes -25 and 45, with every sea lane, port and airport of the world",
    },
    "north_america": {
        "nodes": 874448,
        "edges": 1634107,
        "download_mb": 44.1,
        "download_mb_without_intermediate_nodes": 26.4,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 7 and 84 and longitudes -170 and -50, with every sea lane, port and airport of the world",
    },
    "north_asia": {
        "nodes": 209692,
        "edges": 501799,
        "download_mb": 12.5,
        "download_mb_without_intermediate_nodes": 6.8,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 40 and 78 and longitudes 45 and 180, with every sea lane, port and airport of the world",
    },
    "oceania": {
        "nodes": 147205,
        "edges": 366416,
        "download_mb": 8.3,
        "download_mb_without_intermediate_nodes": 4.5,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -50 and 0 and longitudes 110 and 180, with every sea lane, port and airport of the world",
    },
    "south_america": {
        "nodes": 364165,
        "edges": 710687,
        "download_mb": 17.3,
        "download_mb_without_intermediate_nodes": 10.6,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -57 and 13 and longitudes -82 and -34, with every sea lane, port and airport of the world",
    },
    "west_south_asia": {
        "nodes": 582368,
        "edges": 1140960,
        "download_mb": 31.2,
        "download_mb_without_intermediate_nodes": 18.9,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 5 and 45 and longitudes 25 and 98, with every sea lane, port and airport of the world",
    },
    "world_multimodal": {
        "nodes": 4127093,
        "edges": 7374783,
        "download_mb": 214.0,
        "download_mb_without_intermediate_nodes": 126.8,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "Roads, railways, sea lanes and flights of the world, joined at ports, airports and rail terminals: `osm_region_multimodal` for the OpenStreetMap planet.",
    },
    "world_rail": {
        "nodes": 377188,
        "edges": 994638,
        "download_mb": 28.7,
        "download_mb_without_intermediate_nodes": 14.8,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "Railways and rail terminals of the world",
    },
    "world_sea": {
        "nodes": 43234,
        "edges": 159176,
        "download_mb": 2.4,
        "download_mb_without_intermediate_nodes": 1.2,
        "data_up_to": None,
        "description": "Sea lanes and ports of the world",
    },
}
