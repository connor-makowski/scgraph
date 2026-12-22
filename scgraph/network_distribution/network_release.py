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
TAG = "networks-2026.12.21"
# The `content_sha256` of each network file of this release. A key is the name of a
# network. It ends with `.no_shapes` for the file without the shapes of the edges.
# `load_geograph` checks each file that it downloads from this release against its
# value here.
CONTENT_SHA256 = {
    "africa.no_shapes": "47ed9c7839f55cadc6b7d5cb23a92b4a0ee44c2e1fbd0ca926220e0543b1fdfe",
    "africa": "126cfd2af09d1e082010d34f15f100567695ae92a9384b3f1ad135f8d2dd9e50",
    "east_southeast_asia.no_shapes": "3d6e41ad1a19a7da4086f4eea71a46f16f6d6e1962b581441a80e40b1f190e6b",
    "east_southeast_asia": "457696016e456e5f525dc2fe4a961bb415e400439ae295811a9edb5ad876640f",
    "europe.no_shapes": "c6db2a246dd65c0c975437cc5339428d0d1df013622eff1bb38008de9c6cac2d",
    "europe": "440ea57bda8a74da800dc4f8f2f76642a0977d62c1f559ba8adfd0a21b05af13",
    "north_america.no_shapes": "2d047f97e5484497468f934e12f01f27fcccd454fe94bdbfa25b18e001f6500c",
    "north_america": "9f00f1fa168c4e29263e692305a5edf88f0a70d0042ebf6ceea259bc0228d861",
    "north_asia.no_shapes": "386b968ad1d525e24a52d0baefc69bd08ace166c3a8ee5a4a2eb38f16c43b06d",
    "north_asia": "c4499092bc4840e0faa4524204fedf1a7b2c6b3bc466d54473e1647b9a40bfb5",
    "oceania.no_shapes": "ff5c708a54e78a8355e7fb48894ac70d908caa9373e6d649ed32b37319978e0d",
    "oceania": "222650e51928250cc5a2c80fc23b0f379434fb7c41a629983498c5d402afdfa7",
    "south_america.no_shapes": "34aae21f77dd64fe1fb240342ba9165c2f8d95a21845e7e6fab54f1a6990fbfb",
    "south_america": "845989ca12ca19ef87930aa3bc8524d5a7aff5e663266eb5ba56457fe9447f79",
    "west_south_asia.no_shapes": "cd3ded5131e14ea4264591857c06d3d2d9c2108c7cd262e230d4c3479d9e5b9e",
    "west_south_asia": "4924b24c5d05b080afd05f2b592323d2dad2bfa5b45efa7ee29307fd6f1b94f8",
    "world_multimodal.no_shapes": "40585b5463f12d4e52e87c38ff9b8f507029415d9c4eba6a528f9ccf265218c9",
    "world_multimodal": "265e84c923f58b61d674eb94b0611f62cf87a2b2b6008881529b487c33352d94",
    "world_rail.no_shapes": "8850df4c6612247d93b8a2088c43ae2a5fadd7d20bbd712d55f70ea1471bad73",
    "world_rail": "e02f606899190d89bc1f8b69ac0141ce3b5fc45bd459106ac1b048fc91acc244",
    "world_sea.no_shapes": "499575b46c6481039f411f64c86fa7873a4abcebab820f53163a83485c1f14e0",
    "world_sea": "643a3ecbf5df14bcaf3c83f5536ebf825aacfd69aac9a5a175582feea64d3ca8",
}
# What `GeoGraph.list_geographs` says of each network of this release: its numbers of
# nodes and of edges, the size in MB of its download with and without the shapes of the
# edges, the time of its newest source data (None when no source gives a time), and its
# description.
NETWORKS = {
    "africa": {
        "nodes": 841994,
        "edges": 1572560,
        "download_mb": 40.4,
        "download_mb_without_shapes": 26.8,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -35 and 38 and longitudes -26 and 58, with every sea lane, port and airport of the world",
    },
    "east_southeast_asia": {
        "nodes": 1623109,
        "edges": 3188234,
        "download_mb": 94.0,
        "download_mb_without_shapes": 55.2,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -11 and 55 and longitudes 92 and 150, with every sea lane, port and airport of the world",
    },
    "europe": {
        "nodes": 2710942,
        "edges": 4907911,
        "download_mb": 121.3,
        "download_mb_without_shapes": 79.5,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 34 and 72 and longitudes -32 and 45, with every sea lane, port and airport of the world",
    },
    "north_america": {
        "nodes": 1643936,
        "edges": 3155202,
        "download_mb": 77.7,
        "download_mb_without_shapes": 50.1,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 7 and 84 and longitudes 172 and -50, going east from 172 across longitude 180, with every sea lane, port and airport of the world",
    },
    "north_asia": {
        "nodes": 324547,
        "edges": 732752,
        "download_mb": 18.1,
        "download_mb_without_shapes": 10.6,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 40 and 78 and longitudes 45 and -169, going east from 45 across longitude 180, with every sea lane, port and airport of the world",
    },
    "oceania": {
        "nodes": 250861,
        "edges": 555369,
        "download_mb": 13.0,
        "download_mb_without_shapes": 7.6,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -50 and 0 and longitudes 110 and -134, going east from 110 across longitude 180, with every sea lane, port and airport of the world",
    },
    "south_america": {
        "nodes": 678219,
        "edges": 1270055,
        "download_mb": 30.4,
        "download_mb_without_shapes": 20.3,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -57 and 13 and longitudes -82 and -34, with every sea lane, port and airport of the world",
    },
    "west_south_asia": {
        "nodes": 1043171,
        "edges": 2010930,
        "download_mb": 53.6,
        "download_mb_without_shapes": 34.4,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -1 and 45 and longitudes 25 and 98, with every sea lane, port and airport of the world",
    },
    "world_multimodal": {
        "nodes": 7748101,
        "edges": 14228713,
        "download_mb": 379.4,
        "download_mb_without_shapes": 241.2,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "Roads, railways, sea lanes and flights of the world, joined at ports, airports and rail terminals: `osm_region_multimodal` for the OpenStreetMap planet.",
    },
    "world_rail": {
        "nodes": 377193,
        "edges": 994648,
        "download_mb": 28.7,
        "download_mb_without_shapes": 14.8,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "Railways and rail terminals of the world",
    },
    "world_sea": {
        "nodes": 43430,
        "edges": 159568,
        "download_mb": 2.5,
        "download_mb_without_shapes": 1.2,
        "data_up_to": None,
        "description": "Sea lanes and ports of the world",
    },
}
