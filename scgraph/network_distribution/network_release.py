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
TAG = "networks-2026.12.22"
# The `content_sha256` of each network file of this release. A key is the name of a
# network. It ends with `.no_shapes` for the file without the shapes of the edges.
# `load_geograph` checks each file that it downloads from this release against its
# value here.
CONTENT_SHA256 = {
    "africa.no_shapes": "1d2e3c5e82a651a0acebd4286c6db78240633c9555ceb7f0d5260b032626fce2",
    "africa": "1051b5d773bfc7dc477005df5b1a8b280ff16043cc19de43c3c5964f973538fc",
    "east_southeast_asia.no_shapes": "7f4d7f117ed3a11659c37e310c369c99b1549143f7f8649260a7a56043c1af13",
    "east_southeast_asia": "949ff1ec6aa68e657d117f5bf4c8bdafd1f9f0b37f001960736f0db651932d0a",
    "europe.no_shapes": "a3015e0dfbb29d34aba0d7b9c32024a0662002f6da7fba428668706190aa7aeb",
    "europe": "c2f4b173bcb095c91d089f49878b4c68696aad2d0f4d4824fba710c43305bd39",
    "north_america.no_shapes": "c74f9f9d446df118729f7d4ec74789995e2af86c4a3ae7f51d6792c6987f7dcb",
    "north_america": "a6825f8c25d62dfe0d6d9a4f475b3c77f49ff8f9db8413769ab5d73d1a7c6d79",
    "north_asia.no_shapes": "ed68234aa6c77f4d7b26c09305c26b5ce07917c34be4372c645da946c9a05502",
    "north_asia": "7d5af974ef5e34e5cef1b4671db3890051fcb127c1033f3d9163b0279d3d89dd",
    "oceania.no_shapes": "cf6cc969b48aaa7d3bc0f64dfe48ed93246972b0b272bd578892e726ee680916",
    "oceania": "232fb11b23293c2693b5279a81af7bb23f796f6dad025e7fbf1052ab63f3149e",
    "south_america.no_shapes": "75f43a5227ef1b53837ac7b58787841f6de8afd5b7f9b3e884c82cd593ecce0c",
    "south_america": "986de4e1bd2eee76dc0aa4d146b369c644a0f2eb51ddde1af2c2abf6f7982ea0",
    "west_south_asia.no_shapes": "834350d3dfeb4a74d6735537a929aa05e8ae7c3f434e976ad24fb11b972bccb6",
    "west_south_asia": "0a714b7d559db3bffd01974921576d83b28185aed6d4f1b4ecb227b27695bc90",
    "world_multimodal.no_shapes": "a89d8bd6592325c1c6624c6aec5574dc021a6d80c1d05a27c27f70ec3af8f25c",
    "world_multimodal": "94c1fdabca1833c38a2dd04e34556000c0d0e6272aef059c15883eb519ac322b",
    "world_rail.no_shapes": "0a60fca2eb9c21c33e493056104d5dea7e6c73317acd6ef3edb28282f993a505",
    "world_rail": "c4179e3b7d211c73d8ee2bc6f8f2aed1e372b7550bb95d5a69989b7b8416098c",
    "world_sea.no_shapes": "5ece34bcfda869858ef5d0b61078fb9ad2cdd09166204358a7e7fd90263c8de5",
    "world_sea": "03ae6620a1eb5e855f38ad1bc224e5865c9d4fb8cb4ed51c33e3fe0f07cc9b5d",
}
# A zones file holds a network cut into small pieces, the "zones", so that a user downloads
# only the zones of one area or of one route (`scgraph.network_model.network_zones`). It starts with an
# index. This table gives the digest of the index for each network of this release:
# `load_geograph` checks the index that it downloads against this value. A network without a
# zones file is not listed.
ZONES_INDEX_SHA256 = {}
# What `GeoGraph.list_geographs` says of each network of this release: its numbers of
# nodes and of edges, the size in MB of its download with and without the shapes of the
# edges, the time of its newest source data (None when no source gives a time), and its
# description.
NETWORKS = {
    "africa": {
        "nodes": 842042,
        "edges": 1573109,
        "download_mb": 40.4,
        "download_mb_without_shapes": 26.9,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -35 and 38 and longitudes -26 and 58, with every sea lane, port and airport of the world",
    },
    "east_southeast_asia": {
        "nodes": 1623187,
        "edges": 3189103,
        "download_mb": 94.0,
        "download_mb_without_shapes": 55.2,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -11 and 55 and longitudes 92 and 150, with every sea lane, port and airport of the world",
    },
    "europe": {
        "nodes": 2711120,
        "edges": 4909760,
        "download_mb": 121.3,
        "download_mb_without_shapes": 79.5,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 34 and 72 and longitudes -32 and 45, with every sea lane, port and airport of the world",
    },
    "north_america": {
        "nodes": 1644071,
        "edges": 3156512,
        "download_mb": 77.7,
        "download_mb_without_shapes": 50.1,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 7 and 84 and longitudes 172 and -50, going east from 172 across longitude 180, with every sea lane, port and airport of the world",
    },
    "north_asia": {
        "nodes": 324554,
        "edges": 732858,
        "download_mb": 18.1,
        "download_mb_without_shapes": 10.6,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 40 and 78 and longitudes 45 and -169, going east from 45 across longitude 180, with every sea lane, port and airport of the world",
    },
    "oceania": {
        "nodes": 250892,
        "edges": 555645,
        "download_mb": 13.0,
        "download_mb_without_shapes": 7.6,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -50 and 0 and longitudes 110 and -134, going east from 110 across longitude 180, with every sea lane, port and airport of the world",
    },
    "south_america": {
        "nodes": 678241,
        "edges": 1270311,
        "download_mb": 30.4,
        "download_mb_without_shapes": 20.3,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -57 and 13 and longitudes -82 and -34, with every sea lane, port and airport of the world",
    },
    "west_south_asia": {
        "nodes": 1043221,
        "edges": 2011476,
        "download_mb": 53.6,
        "download_mb_without_shapes": 34.4,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -1 and 45 and longitudes 25 and 98, with every sea lane, port and airport of the world",
    },
    "world_multimodal": {
        "nodes": 7748576,
        "edges": 14233639,
        "download_mb": 379.5,
        "download_mb_without_shapes": 241.3,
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
