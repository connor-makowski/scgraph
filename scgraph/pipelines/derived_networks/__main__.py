"""The command line of the derived networks.

`python -m scgraph.pipelines.derived_networks WORLD_FILE OUTPUT_DIR` writes the derived
files of a network release, checks each derived network against the validation cases
of the pipeline of the world file, and prints the paths of the files. The docstring of
`scgraph.pipelines.derived_networks` gives the rule of the check.
"""

import argparse
import logging
import os

from scgraph.geographs.geograph import GeoGraph
from scgraph.network_distribution.cache_directory import get_released_file_name
from scgraph.pipelines.derived_networks import (
    DERIVED_NETWORKS,
    derive_network_release_files,
    list_validation_cases_of_derived_file,
)
from scgraph.pipelines.steps.step4_validation_cases import validate_network

logger = logging.getLogger(__name__)


def validate_derived_network_file(
    derived_file: str | os.PathLike, parent_file: str | os.PathLike
) -> None:
    """Check that a derived file fails no validation case that its parent file
    passes. `list_validation_cases_of_derived_file` gives the cases. The function
    opens the parent file only when the derived file fails a case.

    Args:
        derived_file: A network file that `derive_network_file` wrote.
        parent_file: The network file that `derived_file` was derived from.

    Raises:
        ValueError: The header of `derived_file` has no `selection`, or no
            `pipeline`.
        ModuleNotFoundError: This version of scgraph does not have the pipeline
            that built the parent file.
        RuntimeError: The derived file fails a case that the parent file passes.
    """
    cases = list_validation_cases_of_derived_file(derived_file)

    def find_failed_cases(file):
        result = validate_network(GeoGraph.load_from_scgraph(file), cases)
        return {failure["id"] for failure in result.failures}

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
            args.world_file, args.output_dir, args.names or None
        )
        if not args.no_validate:
            # The two files of a network hold the same network: the check reads
            # the file with shapes only
            for name in args.names or DERIVED_NETWORKS:
                validate_derived_network_file(
                    os.path.join(
                        args.output_dir,
                        get_released_file_name(name, has_shapes=True),
                    ),
                    args.world_file,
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
