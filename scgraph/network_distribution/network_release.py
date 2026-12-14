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
TAG = "networks-2026.12.01-dev.3"
# The `content_sha256` of each network file of this release. A key is the name of a
# network. It ends with `.no_shapes` for the file without the shapes of the edges.
# `load_geograph` checks each file that it downloads from this release against its
# value here.
CONTENT_SHA256 = {
    "africa.no_shapes": "3530fd28c06171f6c0d4b2e06dbed6215ecc7f4a29ef3668fbf269c5fdb77f23",
    "africa": "81d8b2a3baf2edd683218a64135a179941e488589cb4b5788ae266e9ea1cd7fb",
    "east_southeast_asia.no_shapes": "d91e49c9919c85caf85e54c6804e5392fd56fde021153fa60919e90e6bc22b3a",
    "east_southeast_asia": "1b057551e363a0d94559a34b803b366f17befe3f3a6f421f1638387f1e0c04e0",
    "europe.no_shapes": "886992150d5d319bbaf675670579e42211543530fadc43c06c98440f8190f9dd",
    "europe": "65aa6224e92350830bd4c585129895f0577e49a4b2b195c3a5bd27adfc5761d0",
    "north_america.no_shapes": "37938b4ac2d6bbb3986d431a5a6cb067bb271ab00669e4f9062e2df5edfa6677",
    "north_america": "a4cfc2bc073dc8f5e494f9103959863314866df044b8ed981b49a6bb21c541ec",
    "north_asia.no_shapes": "94ff135aea32f1ea03ff48186a894f598365eeef85014fb64b356c2d7b75a5f3",
    "north_asia": "49a076e9efc2e802369b9c36f75bf21790f2f794d441c5769d44efe1c4241e8a",
    "oceania.no_shapes": "2e27a263524892294cdfaaa152a18460e46b66c332631fc1927c44112ce84cd1",
    "oceania": "27f9087d3b851b0bdab6996209ccf0c301c75be2af98b3b355cde398a47da777",
    "south_america.no_shapes": "0af1c47bb7041b578c6a4722909f2a9dee1b42615310b4bee4b45ce92264aba3",
    "south_america": "ac2a4915d66aa79034c69e087366a28fd93dc7742daa7e50957baf523abeec59",
    "west_south_asia.no_shapes": "1fa6e49dd75593ec93d22f9ec21e307e1d04d9e3434cbaf46f0400cda4d5c3c4",
    "west_south_asia": "2a77abfbc94c095a1f9f52cd9e9367327c5eb054e43fd655e6e92b37e6a7280b",
    "world_multimodal.no_shapes": "77461db15c14c3f6a9da1bd836de68e3c902f3a2ded6df16f5c58662d15e673c",
    "world_multimodal": "7f42ea0d5165764d1e372ad39af9e04607b9d4a1dac720403270eba26ad0603c",
    "world_rail.no_shapes": "6aa6f98c9f3fc19585acda2de997e065ec3345c94d33ffbe84fa1e67642c900f",
    "world_rail": "5bd5bfba2dbdc914653a8ecfc9bcd50f5be6e437fc3c57540ade69c14953222b",
    "world_sea.no_shapes": "9e1a65c9872f4c66be9a7b41bdd257ee612b40943f303a8e2dc5b81b59994210",
    "world_sea": "2be7b43f6e8a3de5238d19159c65a4f6809ab8b5cf87bd3a698da9e4c565d9d4",
}
# What `GeoGraph.list_geographs` says of each network of this release: its numbers of
# nodes and of edges, the size in MB of its download with and without the shapes of the
# edges, the time of its newest source data (None when no source gives a time), and its
# description.
NETWORKS = {
    "africa": {
        "nodes": 407122,
        "edges": 803768,
        "download_mb": 20.0,
        "download_mb_without_intermediate_nodes": 12.2,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -35 and 38 and longitudes -18 and 52, with every sea lane, port and airport of the world",
    },
    "east_southeast_asia": {
        "nodes": 902345,
        "edges": 1730587,
        "download_mb": 55.7,
        "download_mb_without_intermediate_nodes": 28.2,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -11 and 55 and longitudes 92 and 150, with every sea lane, port and airport of the world",
    },
    "europe": {
        "nodes": 1470300,
        "edges": 2679561,
        "download_mb": 64.6,
        "download_mb_without_intermediate_nodes": 40.2,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 34 and 72 and longitudes -25 and 45, with every sea lane, port and airport of the world",
    },
    "north_america": {
        "nodes": 878416,
        "edges": 1640909,
        "download_mb": 42.8,
        "download_mb_without_intermediate_nodes": 25.0,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 7 and 84 and longitudes -170 and -50, with every sea lane, port and airport of the world",
    },
    "north_asia": {
        "nodes": 210048,
        "edges": 502460,
        "download_mb": 12.1,
        "download_mb_without_intermediate_nodes": 6.4,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 40 and 78 and longitudes 45 and 180, with every sea lane, port and airport of the world",
    },
    "oceania": {
        "nodes": 147799,
        "edges": 367548,
        "download_mb": 8.1,
        "download_mb_without_intermediate_nodes": 4.3,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -50 and 0 and longitudes 110 and 180, with every sea lane, port and airport of the world",
    },
    "south_america": {
        "nodes": 365007,
        "edges": 712125,
        "download_mb": 16.7,
        "download_mb_without_intermediate_nodes": 10.1,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes -57 and 13 and longitudes -82 and -34, with every sea lane, port and airport of the world",
    },
    "west_south_asia": {
        "nodes": 584431,
        "edges": 1144682,
        "download_mb": 30.2,
        "download_mb_without_intermediate_nodes": 17.9,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "The part of world_multimodal between latitudes 5 and 45 and longitudes 25 and 98, with every sea lane, port and airport of the world",
    },
    "world_multimodal": {
        "nodes": 4142680,
        "edges": 7402173,
        "download_mb": 207.0,
        "download_mb_without_intermediate_nodes": 119.6,
        "data_up_to": "2026-11-02T00:59:53Z",
        "description": "Roads, railways, sea lanes and flights of the world, joined at ports, airports and rail terminals: `osm_region_multimodal` for the OpenStreetMap planet.",
    },
    "world_rail": {
        "nodes": 377188,
        "edges": 994638,
        "download_mb": 27.6,
        "download_mb_without_intermediate_nodes": 13.7,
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
