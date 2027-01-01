"""The command line of the pipelines.

`python -m scgraph.pipelines NAME [--region R] [--option NAME=VALUE] [--cache-dir D]
[--validate]` builds a network without loading it, and prints the path of its file. The
command takes `--region` once for each region, and `--option` once for each option. With
`--validate`, the network enters the cache only if it passes the validation cases of the
pipeline. `--help` lists the other options.
"""

import argparse
import json
import logging

from scgraph.geographs.geograph import GeoGraph
from scgraph.pipelines.network_builder import (
    build_network_file,
    validate_built_network,
)


def _parse_option_argument(text: str) -> tuple[str, object]:
    """Return `(name, value)` for the command-line option `NAME=VALUE`. The value is
    read as JSON, and as a string when it is not JSON. Example: `classes=["primary"]`
    gives a list, and `url=https://example.org/a.osm.pbf` gives a string.
    """
    name, separator, value = text.partition("=")
    if not separator:
        raise argparse.ArgumentTypeError(f"'{text}' is not NAME=VALUE")
    try:
        return name, json.loads(value)
    except ValueError:
        return name, value


def main(argv: list[str] | None = None) -> None:

    parser = argparse.ArgumentParser(
        prog="python -m scgraph.pipelines",
        description="Build a network from its online sources into the cache, without "
        "loading it, and print the path of its network file.",
    )
    parser.add_argument(
        "name", help="a name of GeoGraph.list_buildable_geographs()"
    )
    parser.add_argument(
        "--region",
        action="append",
        dest="regions",
        help="a region, for a network with regions; give the argument once for "
        "each region",
    )
    parser.add_argument(
        "--option",
        action="append",
        default=[],
        type=_parse_option_argument,
        metavar="NAME=VALUE",
        help="an option of the pipeline; the value is read as JSON, or as a "
        "string when it is not JSON; give the argument once for each option",
    )
    parser.add_argument("--cache-dir", help="the cache directory")
    parser.add_argument(
        "--work-dir",
        help="the work folder, kept after the build (default: a folder in the "
        "cache directory, removed after a build that succeeds)",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="download the sources and build again; the work folder is emptied "
        "first, also a --work-dir",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="use the cache only and download nothing; with --validate, check "
        "the cached network",
    )
    parser.add_argument(
        "--validate",
        action="store_true",
        help="check the built network against its validation cases; the "
        "network enters the cache only if it passes",
    )
    args = parser.parse_args(argv)

    def check_built_file_fn(file):
        # The geograph is released when the function returns, so that the runner
        # can move the file into the cache
        validate_built_network(
            GeoGraph.load_from_scgraph(file),
            args.name,
            args.regions,
            offline=args.offline or None,
        )

    logging.basicConfig(
        level=logging.INFO
    )  # each download, and the credit to cite
    try:
        print(  # noqa: T201 (the output of the command)
            build_network_file(
                args.name,
                args.regions,
                args.cache_dir,
                pipeline_options=dict(args.option),
                work_dir=args.work_dir,
                rebuild=args.rebuild,
                # None lets SCGRAPH_OFFLINE decide
                offline=args.offline or None,
                check_built_file_fn=(
                    check_built_file_fn if args.validate else None
                ),
            )
        )
    except KeyboardInterrupt:
        parser.exit(
            130,
            "\nInterrupted. A work folder that holds files is kept, and the next "
            "build resumes from it.\n",
        )
    except (
        ValueError,
        FileNotFoundError,
        RuntimeError,
    ) as error:  # the message says what to change: no traceback
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
