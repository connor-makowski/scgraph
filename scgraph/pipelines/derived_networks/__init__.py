"""Derive a network file from another network file, with no download.

WHAT IT ANSWERS

The network `world_multimodal` holds the roads, the railways, the sea lanes and the
flights of the world. `derive_network_file` takes a network file, the "parent file". It
writes a part of its network as a new network file, the "derived file", with
`scgraph.network_assembly.network_selection.select_part`. The docstring of that module
gives the steps of a selection, and what the header of a part records. A network
release publishes `world_multimodal` and the networks derived from it.
`DERIVED_NETWORKS` names each derived network, with its node modes or its bbox: a
rectangle `(south, west, north, east)`, in degrees. `derive_network_release_files`
writes all the derived files of a network release.

Each route of the derived file is a route of the parent file, with the same length.

WHY THE DERIVED FILE LOSES SOME JUNCTIONS

A user can ask for the main roads only, with `classes`. In the parent file, a main road
crosses many streets, and each junction is a node. Without the streets, a vehicle that
arrives at such a junction can only go on along the main road. The node is then useless: it
makes the file larger, and it offers no choice to a route.

So `derive_network_file` removes these nodes when the call gives `classes` or
`travel_profiles`. A "chain" is a row of edges that such nodes separate. "To contract" a
chain is to replace its edges by one edge, with the sum of their lengths. A build does the
same (`scgraph.network_assembly.assembly`, stages 3 and 4).

A contracted edge must not be too long. A route starts at the node that is the closest to
the point of the user. With 10 km between two nodes, this node could be 5 km away. So a
contracted edge ends at the first node where it is 2 km long or more
(`MAX_KM_BETWEEN_NODES`).

Example: a main road has the nodes A, B, C and D, with 1 km between two neighbors. One
street crosses it at B, and another street at C. The user keeps the class of the main road.
The function walks along the road from the end with the lower node id, here A.

| Node | Length of the edge that arrives there | What happens                          |
|------|---------------------------------------|---------------------------------------|
| B    | 1 km, from A                          | B is removed, and the edge goes on    |
| C    | 1 + 1 = 2 km, from A                  | C stays, and a new edge starts there  |
| D    | 1 km, from C                          | D stays: it is the end of the road    |

The derived file has the nodes A, C and D. The route from A to D is still 2 + 1 = 3 km long.

Some nodes stay, even with two neighbors only:

- A "hub": a port, an airport or a rail terminal. An airport with two flights is a place
  where a traveller can stop, not a point in the middle of one long flight.
- The nodes of a junction with a turn restriction, such as "no left turn". The network has
  several nodes at the place of this junction (`scgraph.network_model.turn_restrictions`).
- A node where the road changes its class, or its travel profiles.

Three more rules:

- The parent file can have a limit of its own, `max_km_between_nodes`. The smaller of this
  limit and 2 km counts. The world network has 10 km, so its derived files take 2 km.
- `min_node_count_of_component` counts the nodes before the chains are contracted.
- With the other arguments only, no chain is contracted. A bbox removes roads at its border
  only, so few junctions lose their streets. `DERIVED_NETWORKS` uses these arguments only.

`GeoGraph.select` never contracts a chain: each node of its part is a node of the geograph.

WHAT THE HEADER RECORDS

`derive_network_file` maps the parent file, and copies into memory only the nodes and
the edges that it keeps. The `selection` of the header of the derived file also
records the parent file: its `parent_content_sha256`, the digest that identifies it,
and its `parent_file_name`, such as `world_multimodal.scgraph`.

HOW A DERIVED FILE IS VALIDATED

`list_validation_cases_of_derived_file` calls `find_validation_cases_of_metadata`
on the header of the derived file to select the cases of the parent pipeline
that match its node modes and its bbox.

The derived file passes when it fails no selected case that the parent file passes.
A case that fails in both files does not show a defect of the derivation. The command
line checks this rule (`__main__.validate_derived_network_file`).

Example: `world_multimodal` has no road route from Kota Kinabalu to Pontianak, so it
fails the case `kota_kinabalu_mys`. The derived network `east_southeast_asia` fails
this case too, and it passes its validation.

THE COMMAND LINE

`python -m scgraph.pipelines.derived_networks WORLD_FILE OUTPUT_DIR` writes the derived files
of a network release into `OUTPUT_DIR`, checks them, and prints their paths. With names
after `OUTPUT_DIR`, it writes these derived networks only, for example `oceania`.
`--help` lists the options. The command is in `__main__.py`, because it opens the files
as geographs.
"""

import os
from collections.abc import Iterable, Sequence

from scgraph.network_assembly import assembly, network_selection
from scgraph.network_assembly.network_selection import (
    MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART,
)
from scgraph.network_assembly.network_joining import HUB_NODE_MODES
from scgraph.network_assembly.polylines import MAX_KM_BETWEEN_NODES
from scgraph.network_model import network_file
from scgraph.network_distribution.cache_directory import get_released_file_name
from scgraph.pipelines.steps.step4_validation_cases import (
    find_validation_cases_of_metadata,
    keep_cases_that_can_be_checked,
)

# The node modes that the bbox of a derived network cuts. The nodes of the other node
# modes (`sea`, `port`, `airport`) all stay. A route can then leave the bbox by sea or
# by air, and reach a port or an airport outside it.
_LAND_NODE_MODES = ["road", "rail", "rail_terminal"]
# The networks that a network release derives from the file of `world_multimodal`.
# An entry gives the arguments of `derive_network_file` for one network. `node_modes`
# names the node modes to keep. `bbox` is the rectangle that cuts the nodes of
# `node_modes_cut_by_bbox`, as (south, west, north, east) in degrees. A west larger
# than the east crosses longitude 180: `oceania` goes east from 110 to -134. The
# bboxes hold whole these lands at their edges: the Azores in `europe`, the Aleutian
# Islands in `north_america`, the Canary Islands, Cape Verde, Réunion and
# Mauritius in `africa`, the Maldives in `west_south_asia`, Chukotka in `north_asia`,
# and Samoa, Tonga, the Cook Islands and French Polynesia in `oceania`.
DERIVED_NETWORKS: dict[str, dict] = {
    "world_sea": {"node_modes": ["sea", "port"]},
    "world_rail": {"node_modes": ["rail", "rail_terminal"]},
    **{
        name: {"bbox": bbox, "node_modes_cut_by_bbox": _LAND_NODE_MODES}
        for name, bbox in {
            "europe": (34, -32, 72, 45),
            "north_america": (7, 172, 84, -50),
            "south_america": (-57, -82, 13, -34),
            "africa": (-35, -26, 38, 58),
            "west_south_asia": (-1, 25, 45, 98),
            "east_southeast_asia": (-11, 92, 55, 150),
            "north_asia": (40, 45, 78, -169),
            "oceania": (-50, 110, 0, -134),
        }.items()
    },
}
# The description of each derived network that keeps some node modes of the world.
# `describe_derived_network` writes the sentence of a network with a bbox.
_MODE_NETWORK_DESCRIPTIONS = {
    "world_sea": "Sea lanes and ports of the world",
    "world_rail": "Railways and rail terminals of the world",
}


def describe_derived_network(name: str) -> str:
    """Return the sentence that describes a derived network in a network release.

    `GeoGraph.list_geographs` shows this sentence. It comes from the entry of the
    network in `DERIVED_NETWORKS`, so it always gives the bbox that cut the network.

    Args:
        name: The name of a network of `DERIVED_NETWORKS`.

    Returns:
        The description of the network, in one sentence.
    """
    bbox = DERIVED_NETWORKS[name].get("bbox")
    if bbox is None:
        return _MODE_NETWORK_DESCRIPTIONS[name]
    south, west, north, east = bbox
    # A west larger than the east crosses longitude 180: the two longitudes alone
    # would describe the other side of the world
    crossing = (
        f", going east from {west} across longitude 180" if west > east else ""
    )
    return (
        f"The part of world_multimodal between latitudes {south} and {north} and "
        f"longitudes {west} and {east}{crossing}, with every sea lane, port and "
        "airport of the world"
    )


def derive_network_file(
    parent_file: str | os.PathLike,
    derived_file: str | os.PathLike,
    *,
    node_modes: list[str] | None = None,
    classes: Iterable[str] | None = None,
    bbox: Sequence[float] | None = None,
    node_modes_cut_by_bbox: list[str] | None = None,
    min_node_count_of_component: int | None = (
        MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART
    ),
    travel_profiles: list[str] | None = None,
    save_shapes: bool = True,
) -> str:
    """Write a part of the network of a network file as a new network file, without a
    `GeoGraph`. The arguments of the part are those of `GeoGraph.select`, with the same
    meaning, and `select_part` of `scgraph.network_assembly.network_selection` gives
    the steps.

    `classes` and `travel_profiles` can remove the streets that cross a kept road. With one
    of them, the function also removes most of the junctions that lost their streets. One
    edge then replaces the edges on both sides of the junction. The module docstring gives
    the rule and an example. Without shapes, this edge is a straight line, which does not
    pass through the removed junction. To keep each junction, save the part of
    `GeoGraph.select` with `save_as_scgraph`.

    Args:
        parent_file: The network file to derive from.
        derived_file: The path of the network file to write.
        node_modes: The names of the node modes to keep. None keeps every node mode.
        classes: The names of the classes of the edges to keep. None keeps every
            edge.
        bbox: `(south, west, north, east)`, in degrees. A west larger than the east
            crosses longitude 180. A node of a node mode that the bbox cuts is kept
            when it is inside the bbox. None cuts no node.
        node_modes_cut_by_bbox: The names of the node modes that the bbox cuts. None
            lets the bbox cut every node mode. Example: `["road", "rail"]` keeps every
            sea node of a network that has sea lanes, wherever it is.
        min_node_count_of_component: The smallest number of nodes of a kept strongly
            connected component. The default removes the small fragments that a bbox
            cuts at its border, and keeps the roads of a small island. None keeps the
            largest component only. 0 keeps every node and every edge.
        travel_profiles: The names of the travel profiles to keep. None keeps every
            travel profile.
        save_shapes: Whether the derived file holds the shapes of the edges.

    Returns:
        The `content_sha256` of the derived file.

    Raises:
        TypeError: `node_modes`, `classes`, `node_modes_cut_by_bbox` or
            `travel_profiles` is a string.
        ValueError: The parent file has no `pipeline` in its header, so no
            validation case applies to the derived file. Or the bbox is not valid,
            as in `GeoGraph.select`. Or a name of the arguments is not in the
            parent file, or the derived file would hold no node.
    """
    parent_arrays, parent_metadata = network_file.read(parent_file, mapped=True)
    if parent_metadata.get("pipeline") is None:
        raise ValueError(
            f"{parent_file} has no pipeline in its header: a pipeline did not "
            "build it, so no validation case would check the derived file"
        )
    try:
        arrays, metadata = network_selection.select_part(
            parent_arrays,
            parent_metadata,
            node_modes=node_modes,
            classes=classes,
            bbox=bbox,
            node_modes_cut_by_bbox=node_modes_cut_by_bbox,
            min_node_count_of_component=min_node_count_of_component,
            travel_profiles=travel_profiles,
            # The header records the name of the parent file, for a human reader. The
            # digest that the code adds below identifies its exact content
            parent_file=parent_file,
        )
    except ValueError as error:
        raise ValueError(f"{parent_file}: {error}") from error
    metadata["selection"]["parent_content_sha256"] = parent_metadata[
        "content_sha256"
    ]
    if not save_shapes:
        for name in network_file.SHAPE_ARRAYS:
            arrays.pop(name, None)
    # These two arguments can remove the streets that cross a kept road. The junctions are
    # then useless nodes. The other arguments leave few of them
    if classes is not None or travel_profiles is not None:
        arrays = _contract_chains_of_part(arrays, metadata)
    return network_file.write(derived_file, arrays, metadata)


def _contract_chains_of_part(arrays, metadata):
    """Remove the junctions that lost their streets from a part of a network (module
    docstring, *Why the derived file loses some junctions*).

    Args:
        arrays: The arrays of the part, as `select_part` returns them. The function
            empties this dict, to free the memory.
        metadata: The header of the derived file. The function writes the new count of
            nodes of each node mode into it.

    Returns:
        The arrays of the smaller part.
    """
    node_count = len(arrays["node_first_edge_ids"]) - 1
    _, arrays["node_mode_ids"] = network_file.read_node_mode_table_and_ids(
        metadata, node_count
    )
    # A file stores the shape of a two-way road once, for one direction. The contraction
    # needs a shape for each direction, and the edges of each node sorted by destination.
    # `renumber_nodes` gives both. The nodes keep their ids
    graph = assembly.renumber_nodes(arrays, range(node_count))
    arrays.clear()  # `graph` is a copy: the memory holds the part once again
    parent_build_options = (metadata.get("pipeline") or {}).get("options", {})
    node_modes = metadata.get("node_modes", ())
    graph = assembly.contract_chains_of_graph(
        graph,
        max_km_between_nodes=min(
            parent_build_options.get(
                "max_km_between_nodes", MAX_KM_BETWEEN_NODES
            ),
            MAX_KM_BETWEEN_NODES,
        ),
        # An airport with two flights has two neighbors, as a useless junction has. But a
        # traveller can stop there. So the ports, the airports and the rail terminals stay
        node_mode_ids_to_keep={
            node_mode_id
            for node_mode_id, row in enumerate(node_modes)
            if row["name"] in HUB_NODE_MODES
        },
    )
    node_mode_ids = bytes(graph.pop("node_mode_ids"))
    for node_mode_id, row in enumerate(node_modes):
        row["node_count"] = node_mode_ids.count(node_mode_id)
    return graph


def list_validation_cases_of_derived_file(
    derived_file: str | os.PathLike,
) -> list[dict]:
    """Return the validation cases that a derived file must pass as its parent file
    does. The `selection` of the header of the derived file gives the node modes and
    the bbox, and its `pipeline` the cases. The module docstring gives the rule that
    selects a case.

    Args:
        derived_file: A network file that `derive_network_file` wrote.

    Returns:
        The cases, as `load_validation_cases` returns them.

    Raises:
        ValueError: The header of `derived_file` has no `selection`, or no
            `pipeline`.
        ModuleNotFoundError: This version of scgraph does not have the pipeline
            that built the parent file.
    """
    info = network_file.get_scgraph_info(derived_file)
    if "selection" not in info or info.get("pipeline") is None:
        raise ValueError(
            f"{derived_file} has no selection or no pipeline in its header: "
            "it is not a file that derive_network_file wrote"
        )
    return keep_cases_that_can_be_checked(
        find_validation_cases_of_metadata(info),
        [row["name"] for row in info.get("travel_profiles") or ()],
        info["has_shapes"],
    )


def derive_network_release_files(
    world_file: str | os.PathLike,
    output_dir: str | os.PathLike,
    names: Sequence[str] | None = None,
) -> list[str]:
    """Write the derived files of a network release into `output_dir`.

    A network release publishes each network as two files: `<name>.scgraph`, and
    `<name>.no_shapes.scgraph` without the shapes of the edges. The function writes
    these two files for each derived network. Without `names`, it also writes
    `world_multimodal.no_shapes.scgraph`, the world file without its shapes.

    Args:
        world_file: The network file of `world_multimodal`, with the shapes of its
            edges.
        output_dir: The folder of the derived files. It must exist.
        names: The names of the derived networks to write, among `DERIVED_NETWORKS`.
            None writes every derived network.

    Returns:
        The paths of the written files, in the order of their writing.

    Raises:
        ValueError: A name is not in `DERIVED_NETWORKS`, or a derived network is
            empty.
    """
    selected = list(DERIVED_NETWORKS) if names is None else list(names)
    unknown = [name for name in selected if name not in DERIVED_NETWORKS]
    if unknown:
        raise ValueError(
            f"Unknown derived network {unknown[0]!r}: the derived networks are "
            f"{', '.join(DERIVED_NETWORKS)}"
        )
    written = []
    for name in selected:
        with_shapes = os.path.join(
            output_dir, get_released_file_name(name, has_shapes=True)
        )
        derive_network_file(world_file, with_shapes, **DERIVED_NETWORKS[name])
        without_shapes = os.path.join(
            output_dir, get_released_file_name(name, has_shapes=False)
        )
        derive_network_file(
            world_file,
            without_shapes,
            **DERIVED_NETWORKS[name],
            save_shapes=False,
        )
        written += [with_shapes, without_shapes]
    if names is None:
        world_without_shapes = os.path.join(
            output_dir,
            get_released_file_name("world_multimodal", has_shapes=False),
        )
        derive_network_file(world_file, world_without_shapes, save_shapes=False)
        written.append(world_without_shapes)
    return written
