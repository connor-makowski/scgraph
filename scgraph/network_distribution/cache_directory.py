"""The layout of the cache directory, where scgraph keeps the networks that it loads
and builds.

The cache directory holds four folders:

| Folder | What it holds | Who writes it |
|---|---|---|
| `networks/` | One folder for each built network, list of regions and set of options, with a `cache.json` and the network file that it names | `build_network_file` |
| `releases/` | One folder for each network release, with the files that `load_geograph` downloaded | `fetch_released_file` |
| `.work/` | The work folder of each build that runs or that failed | `build_network_file` |
| `elevation/` | The elevation tiles that `add_elevations` downloaded, in `elevation/skadi/` | `scgraph.sources.elevation_tiles` |

`cache.json` names the network file of one build, in its own folder. The name of
the file is the digest of its content. Example:
`networks/osm_region_multimodal/europe/denmark/cache.json` holds
`{"file": "3f1c...e2.scgraph", "downloaded": "2026-11-20T08:00:00Z"}`.

A build with options has one more folder, named by a digest of its options
(`get_build_folder`). Example: `networks/osm_extract_ways/options_5d1f0c2a9b7e/`.
A build of several regions has a folder named by a digest of its regions, in place
of the folder of its region. The header of the network file holds the regions and
the options themselves.

The folder `networks/` also holds a `CACHEDIR.TAG` file, so a backup tool can leave
it out. A save refuses a file inside this folder (`check_save_path`). The folder also
holds the lock of each build, an empty file such as
`.scgraph_osm_region_multimodal.europe.denmark.lock` (`build_network_file`).

`resolve_cache_dir` gives the cache directory itself.

This module is internal. `ARCHITECTURE.md`, section 6, describes the cache directory.
"""

import hashlib
import json
import os
import platform
import re
from collections.abc import Sequence
from pathlib import Path

from scgraph.infrastructure import files

NETWORKS_FOLDER = "networks"
RELEASES_FOLDER = "releases"
WORK_FOLDER = ".work"
ELEVATION_FOLDER = "elevation"
CACHE_JSON = "cache.json"
# The record of the build that uses a work folder, in this folder
WORK_JSON = "scgraph_work.json"
# The start of the name of the folder of the options of a build, and of the folder of
# a build of several regions. A part of a region holds no underscore, so these folders
# are never taken for a part of a region.
OPTIONS_FOLDER_PREFIX = "options_"
REGIONS_FOLDER_PREFIX = "regions_"
_CACHEDIR_TAG_NAME = "CACHEDIR.TAG"
# The signature comes from the Cache Directory Tagging Specification
_CACHEDIR_TAG = (
    "Signature: 8a477f597d28d172789f06886806bc55\n"
    "# This file is a cache directory tag created by scgraph."
    " For information about cache directory tags, see https://bford.info/cachedir/\n"
)


def resolve_cache_dir(cache_dir: str | os.PathLike | None = None) -> Path:
    """
    The cache directory of every function that uses the cache: `cache_dir` if given, else the
    `SCGRAPH_CACHE_DIR` environment variable if set, else the platform's cache directory
    (`get_default_cache_path`).

    Raises:
        ValueError: `cache_dir` is an empty text, which would name the current folder.
    """
    if cache_dir == "":
        raise ValueError(
            "cache_dir is an empty text. Give the path of a folder, or None for "
            "the default cache directory"
        )
    if cache_dir is not None:
        return Path(cache_dir)
    from_environment = os.environ.get("SCGRAPH_CACHE_DIR")
    if from_environment:
        return Path(from_environment)
    return get_default_cache_path()


def get_default_cache_path() -> Path:
    system = platform.system()
    if system == "Windows":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (
            Path(local_app_data)
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base.joinpath("scgraph")
    elif system == "Darwin":
        return Path.home().joinpath("Library", "Caches", "scgraph")
    else:
        return Path.home().joinpath(".cache", "scgraph")


def get_released_file_name(name: str, has_shapes: bool) -> str:
    """Return the name of a file of a network release. A network release publishes
    each network as two files: `europe.scgraph`, and `europe.no_shapes.scgraph`
    without the shapes of the edges.

    Args:
        name: The name of the network, such as `europe`.
        has_shapes: False for the file without the shapes of the edges.
    """
    return f"{name}.scgraph" if has_shapes else f"{name}.no_shapes.scgraph"


def resolve_regions(regions: Sequence[str]) -> list[str]:
    """Return the regions of a build sorted, each once, so that the same regions in
    another order give the same build.

    A region becomes a part of the path of its build folder, such as `europe/denmark`
    in `networks/osm_region_multimodal/europe/denmark/`. So it holds nothing else.

    Args:
        regions: The regions of a build, such as `["europe/denmark"]`.

    Raises:
        TypeError: `regions` is a string, and not a list of regions.
        ValueError: A region holds a character other than a lowercase letter, a
            digit, a hyphen, or a `/` between two parts.
    """
    if isinstance(regions, str):
        raise TypeError(
            f"regions must be a list of regions, such as ['{regions}'], not a string"
        )
    for region in regions:
        if not re.fullmatch(r"[a-z0-9-]+(/[a-z0-9-]+)*", region):
            raise ValueError(
                f"Invalid region '{region}': lowercase letters, digits and hyphens, "
                "in parts joined by '/'"
            )
    return sorted(set(regions))


def create_networks_folder(cache_path: Path) -> None:
    """Create the folder `networks/` of a cache directory, with its `CACHEDIR.TAG`.

    The tag goes in `networks/`, the own folder of scgraph: a `cache_dir` of the
    user may hold other files, which a backup must not leave out. The tag also
    tells `check_save_path` that the folder holds built networks.
    """
    cache_path.joinpath(NETWORKS_FOLDER).mkdir(parents=True, exist_ok=True)
    cache_path.joinpath(NETWORKS_FOLDER, _CACHEDIR_TAG_NAME).write_text(
        _CACHEDIR_TAG
    )


def get_build_folder(
    name: str, regions: list[str] | None, options: dict
) -> Path:
    """Return the folder of a build, as a path inside `networks/` or `.work/`.

    The cache keeps one folder for each name, list of regions and set of options. The
    folder of one region is the path of the region. The folder of several regions is
    `regions_`, then the first 12 hexadecimal digits of the SHA-256 of the regions,
    written as JSON. A build with options has one more part: `options_`, then the
    digits of the options, written as JSON with sorted keys. So the same options give
    the same folder, in whatever order the caller wrote their names.

    Example: `osm_region_multimodal`, the regions `["europe/denmark"]` and no option
    give `osm_region_multimodal/europe/denmark`. The regions `["europe/denmark",
    "europe/sweden"]` give `osm_region_multimodal/regions_16308396eada`.
    `osm_extract_ways`, no region and the options `{"classes": ["primary"], "url":
    ...}` give a path such as `osm_extract_ways/options_5d1f0c2a9b7e`.

    Args:
        name: The name of the network.
        regions: The regions of the build, as `resolve_regions` returns them, or None.
        options: The options of the build, as `{name: value}`, where each value is a
            JSON value. An empty dict for a build without options.
    """
    folder = Path(name, *(regions or []))
    if regions and len(regions) > 1:
        digest = hashlib.sha256(json.dumps(regions).encode()).hexdigest()
        folder = Path(name, REGIONS_FOLDER_PREFIX + digest[:12])
    if not options:
        return folder
    text = json.dumps(options, sort_keys=True)
    digest = hashlib.sha256(text.encode()).hexdigest()
    return folder.joinpath(OPTIONS_FOLDER_PREFIX + digest[:12])


def find_build_region(parts: tuple[str, ...]) -> str | None:
    """Return the region of a build folder, or None for a build without a region or
    with several regions.

    Args:
        parts: The parts of the path of the folder, after the name of its network.
            The folder of the options is not a part of the region. Example:
            `("europe", "denmark")` gives `europe/denmark`, and
            `("regions_16308396eada", "options_5d1f0c2a9b7e")` gives None.
    """
    if parts and parts[-1].startswith(OPTIONS_FOLDER_PREFIX):
        parts = parts[:-1]
    if parts and parts[-1].startswith(REGIONS_FOLDER_PREFIX):
        return None
    return "/".join(parts) or None


def find_cached_file(cache_json_path: Path) -> Path | None:
    """Return the network file that a `cache.json` names, or None if it is not there.

    Args:
        cache_json_path: The path of a `cache.json`. It names a file of its own folder. The
            function keeps only the name, so it never returns a file of another
            folder.
    """
    try:
        file = cache_json_path.parent.joinpath(
            Path(json.loads(cache_json_path.read_text())["file"]).name
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return file if file.is_file() else None


def _is_written_by_a_build(cache_json_path: Path) -> bool:
    """Return False for a `cache.json` of another program, or one that is not valid."""
    try:
        record = json.loads(cache_json_path.read_text())
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and {"file", "downloaded"} <= record.keys()


def find_built_files(folder: Path) -> list[Path]:
    """Return the files that builds wrote in `folder` and below it, with their locks
    and the `CACHEDIR.TAG` of `networks/`. A file may appear twice.

    The folder of a built network holds a `cache.json` that `write_cache_json` wrote.
    When a build was killed before it wrote this file, the folder holds a network file
    named by its digest. The function leaves out the files of every other folder,
    because scgraph did not write them.

    Args:
        folder: The folder `networks/` of a cache directory, or a folder inside it.
    """
    return [
        file
        for path in [
            *filter(_is_written_by_a_build, folder.rglob(CACHE_JSON)),
            *folder.rglob("[0-9a-f]" * 64 + ".scgraph*"),
        ]
        for file in path.parent.iterdir()
        if file.name == CACHE_JSON or file.suffix in (".scgraph", ".part")
    ] + [*folder.glob(".scgraph_*.lock"), *folder.glob(_CACHEDIR_TAG_NAME)]


def remove_empty_folders(folder: Path, cache_path: Path) -> None:
    """Remove `folder` if it is empty, then each folder above it that is then empty, up
    to the cache directory, which stays."""
    while folder != cache_path:
        try:
            folder.rmdir()
        except OSError:  # it holds a file, or it is not there
            break
        folder = folder.parent


def write_cache_json(folder: Path, file_name: str, downloaded: str) -> None:
    """Write the `cache.json` of a build folder in one step, so that it always
    names a whole file.

    Args:
        folder: The build folder, which holds the network file.
        file_name: The name of the network file.
        downloaded: The time of the download of the sources, in UTC.
    """
    with files.write_atomically(folder / CACHE_JSON, "part") as written:
        written.write_text(
            json.dumps({"file": file_name, "downloaded": downloaded}, indent=2)
        )


def check_save_path(filename: str | os.PathLike) -> None:
    """Refuse a save into the folder `networks/` of a cache directory.

    A built network must stay the file that its `cache.json` names, and
    `clear_geograph_cache` removes the files of the builds. A save does not know the
    `cache_dir` of a build. So it refuses a file under the folder `networks/` of
    the default cache directory, or under a folder `networks/` that holds a
    `CACHEDIR.TAG`, which every build writes.

    Raises:
        ValueError: `filename` is inside such a folder.
    """
    path = Path(filename).resolve()
    default = resolve_cache_dir().joinpath(NETWORKS_FOLDER).resolve()
    for folder in path.parents:
        if folder == default or (
            folder.name == NETWORKS_FOLDER
            and folder.joinpath(_CACHEDIR_TAG_NAME).is_file()
        ):
            raise ValueError(
                f"{filename} is in scgraph's cache ({folder}); save it elsewhere"
            )
