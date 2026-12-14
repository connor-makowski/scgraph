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

`derive_network_file` maps the parent file, and copies into memory only the nodes and
the edges that it keeps. The `selection` of the header of the derived file also
records the `parent_content_sha256`.

HOW A DERIVED FILE IS VALIDATED

`validate_derived_network_file` reads the validation cases of the pipeline of the parent
file. It selects a case when two conditions hold. The two ends of the case are inside
the bbox. The derived file holds the node modes on which the kind of the case searches
its routes (`RULES` of `step4_validation_cases`). Some kinds search on every node mode:
the derived file must then hold every node mode of the parent file.

The derived file passes when it fails no selected case that the parent file passes.
A case that fails in both files does not show a defect of the derivation.

Example: `world_multimodal` has no road route from Kota Kinabalu to Pontianak, so it
fails the case `kota_kinabalu_mys`. The derived network `east_southeast_asia` fails
this case too, and it passes its validation.

THE COMMAND LINE

`python -m scgraph.pipelines.derived_networks WORLD_FILE OUTPUT_DIR` writes the derived files
of a network release into `OUTPUT_DIR`, and prints their paths. With names after
`OUTPUT_DIR`, it writes these derived networks only, for example `oceania`.
`--help` lists the options.
"""

import argparse
import importlib
import logging
import os
from collections.abc import Iterable, Sequence

from scgraph.network_assembly import network_selection
from scgraph.network_assembly.network_selection import (
    MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART,
)
from scgraph.network_model import network_file
from scgraph.network_distribution.cache_directory import get_released_file_name
from scgraph.pipelines.steps.step4_validation_cases import (
    RULES,
    load_validation_cases,
    validate_network,
)

logger = logging.getLogger(__name__)

__all__ = ["derive_network_file"]

# The bbox of a call without a bbox: every point is inside it.
_WHOLE_GLOBE = (-90, -180, 90, 180)
# The node modes that the bbox of a derived network cuts. The nodes of the other node
# modes (`sea`, `port`, `airport`) all stay. A route can then leave the bbox by sea or
# by air, and reach a port or an airport outside it.
_LAND_NODE_MODES = ["road", "rail", "rail_terminal"]
# The networks that a network release derives from the file of `world_multimodal`.
# An entry gives the arguments of `derive_network_file` for one network. `node_modes`
# names the node modes to keep. `bbox` is the rectangle that cuts the nodes of
# `node_modes_cut_by_bbox`, as (south, west, north, east) in degrees.
DERIVED_NETWORKS: dict[str, dict] = {
    "world_sea": {"node_modes": ["sea", "port"]},
    "world_rail": {"node_modes": ["rail", "rail_terminal"]},
    **{
        name: {"bbox": bbox, "node_modes_cut_by_bbox": _LAND_NODE_MODES}
        for name, bbox in {
            "europe": (34, -25, 72, 45),
            "north_america": (7, -170, 84, -50),
            "south_america": (-57, -82, 13, -34),
            "africa": (-35, -18, 38, 52),
            "west_south_asia": (5, 25, 45, 98),
            "east_southeast_asia": (-11, 92, 55, 150),
            "north_asia": (40, 45, 78, 180),
            "oceania": (-50, 110, 0, 180),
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
    return (
        f"The part of world_multimodal between latitudes {south} and {north} and "
        f"longitudes {west} and {east}, with every sea lane, port and airport of "
        "the world"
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
    save_shapes: bool = True,
) -> str:
    """Write a part of the network of a network file as a new network file, without a
    `GeoGraph`. The arguments of the part are those of `GeoGraph.select`, with the same
    meaning, and `select_part` of `scgraph.network_assembly.network_selection` gives
    the steps.

    Args:
        parent_file: The network file to derive from.
        derived_file: The path of the network file to write.
        node_modes: The names of the node modes to keep. None keeps every node mode.
        classes: The names of the classes of the edges to keep. None keeps every
            edge.
        bbox: `(south, west, north, east)`, in degrees. A node of a node mode that
            the bbox cuts is kept when it is inside the bbox. None cuts no node.
        node_modes_cut_by_bbox: The names of the node modes that the bbox cuts. None
            lets the bbox cut every node mode. Example: `["road", "rail"]` keeps every
            sea node of a network that has sea lanes, wherever it is.
        min_node_count_of_component: The smallest number of nodes of a kept strongly
            connected component. The default removes the small fragments that a bbox
            cuts at its border, and keeps the roads of a small island. None keeps the
            largest component only. 0 keeps every node and every edge.
        save_shapes: Whether the derived file holds the shapes of the edges.

    Returns:
        The `content_sha256` of the derived file.

    Raises:
        TypeError: `node_modes`, `classes` or `node_modes_cut_by_bbox` is a string.
        ValueError: The bbox has its south above its north, or its west beyond its
            east. Or a name of the arguments is not in the parent file, or the
            derived file would hold no node.
    """
    parent_arrays, parent_metadata = network_file.read(parent_file, mapped=True)
    try:
        arrays, metadata = network_selection.select_part(
            parent_arrays,
            parent_metadata,
            node_modes=node_modes,
            classes=classes,
            bbox=bbox,
            node_modes_cut_by_bbox=node_modes_cut_by_bbox,
            min_node_count_of_component=min_node_count_of_component,
        )
    except ValueError as error:
        raise ValueError(f"{parent_file}: {error}") from error
    metadata["selection"]["parent_content_sha256"] = parent_metadata[
        "content_sha256"
    ]
    if not save_shapes:
        for name in network_file.SHAPE_ARRAYS:
            arrays.pop(name, None)
    return network_file.write(derived_file, arrays, metadata)


def validate_derived_network_file(
    derived_file: str | os.PathLike, parent_file: str | os.PathLike
) -> None:
    """Check that a derived file fails no validation case that its parent file
    passes. The `selection` of the header of the derived file gives the node modes and
    the bbox, and its `pipeline` the cases. The module docstring gives the rule that
    selects a case.

    Args:
        derived_file: A network file that `derive_network_file` wrote.
        parent_file: The network file that `derived_file` was derived from.

    Raises:
        ValueError: The header of `derived_file` has no `selection`.
        ModuleNotFoundError: This version of scgraph does not have the pipeline
            that built the parent file.
        RuntimeError: The derived file fails a case that the parent file passes.
    """
    info = network_file.get_scgraph_info(derived_file)
    if "selection" not in info:
        raise ValueError(
            f"{derived_file} has no selection in its header: "
            "validate_derived_network_file needs a file that derive_network_file wrote"
        )
    parent_pipeline, selection = info["pipeline"], info["selection"]
    node_modes = selection["node_modes"]
    south, west, north, east = selection["bbox"] or _WHOLE_GLOBE

    def is_selected(case):
        # A kind without node modes searches its routes on every node mode
        case_modes = RULES[case["kind"]][0]
        has_the_modes = node_modes is None or (
            bool(case_modes) and set(case_modes) <= set(node_modes)
        )
        is_inside_the_bbox = all(
            (south <= latitude <= north) and (west <= longitude <= east)
            for latitude, longitude in (case["origin"], case["destination"])
        )
        return has_the_modes and is_inside_the_bbox

    # The cases of a file are those of the pipeline that built its parent file.
    # `derive_network_file` refuses a parent file of an unknown pipeline.
    pipeline = importlib.import_module(
        f"scgraph.pipelines.{parent_pipeline['name']}"
    )
    cases = [
        case
        for case in load_validation_cases(
            pipeline.VALIDATION, parent_pipeline["regions"]
        )
        if is_selected(case)
    ]

    def find_failed_cases(file):
        return {
            failure["id"] for failure in validate_network(file, cases).failures
        }

    failed = find_failed_cases(derived_file)
    if failed:  # the parent file can be the world file: it is loaded only then
        failed -= find_failed_cases(parent_file)
    logger.info(
        "%s: %d selected case(s), %d failed in this file only",
        derived_file,
        len(cases),
        len(failed),
    )
    if failed:
        raise RuntimeError(
            f"{derived_file} fails {len(failed)} case(s) that its parent file "
            f"passes: {', '.join(sorted(failed))}"
        )


def derive_network_release_files(
    world_file: str | os.PathLike,
    output_dir: str | os.PathLike,
    names: Sequence[str] | None = None,
    *,
    run_validation_cases: bool = True,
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
        run_validation_cases: Check each derived network with `validate_derived_network_file`. The two
            files of a network hold the same network, so the function checks only
            the file with shapes.

    Returns:
        The paths of the written files, in the order of their writing.

    Raises:
        ValueError: A name is not in `DERIVED_NETWORKS`, or a derived network is
            empty. Or this version of scgraph does not have the pipeline that built
            the world file, with or without `run_validation_cases`.
        RuntimeError: A derived network fails a validation case that the world
            file passes.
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
        if run_validation_cases:
            validate_derived_network_file(with_shapes, world_file)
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


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="python -m scgraph.pipelines.derived_networks",
        description="Write the derived files of a network release from the file "
        "of osm_world_multimodal, with no download, and print their paths.",
    )
    parser.add_argument(
        "world_file", help="the network file of osm_world_multimodal"
    )
    parser.add_argument("output_dir", help="the folder of the derived files")
    parser.add_argument(
        "names",
        nargs="*",
        metavar="NAME",
        help="a derived network to write, for example oceania; without a name, "
        "every derived network and the world file without shapes",
    )
    parser.add_argument(
        "--no-validate",
        action="store_true",
        help="do not check that each derived network fails no validation case "
        "that the world file passes",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO)  # the count of validation cases
    try:
        paths = derive_network_release_files(
            args.world_file,
            args.output_dir,
            args.names or None,
            run_validation_cases=not args.no_validate,
        )
    except (
        ValueError,
        FileNotFoundError,
        RuntimeError,
    ) as error:  # the message says what to change: no traceback
        parser.exit(2, f"{error}\n")
    print("\n".join(paths))  # noqa: T201 (the output of the command)


if __name__ == "__main__":
    main()
