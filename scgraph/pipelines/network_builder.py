"""The runner of the pipelines. `build_network_file` downloads the sources of a network, builds
the network and keeps it in the cache. `GeoGraph.build_geograph` calls it, and its
docstring gives the arguments. `validate_built_network` checks the geograph of a built
network against the validation cases of its pipeline.

The command line is in `scgraph.pipelines.__main__`: `python -m scgraph.pipelines --help`.
"""

import difflib
import importlib
import inspect
import json
import logging
import os
import re
import shutil
import string
import sys
import types
import warnings
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path

import requests

from scgraph import pipelines
from scgraph.network_model import network_file
from scgraph.sources import elevation_tiles
from scgraph.infrastructure.files import (
    download_file,
    identify_file,
    resolve_offline,
)
from scgraph.pipelines.steps.step4_validation_cases import (
    keep_cases_that_can_be_checked,
    load_validation_cases,
    validate_network,
)
from scgraph.network_distribution.cache_directory import (
    CACHE_JSON,
    NETWORKS_FOLDER,
    WORK_FOLDER,
    create_cache_folder,
    find_cached_file,
    get_build_folder,
    resolve_cache_dir,
    resolve_regions,
    write_cache_json,
)

logger = logging.getLogger(__name__)

__all__: list[str] = []


def join_source_values(pipeline, key: str) -> str:
    """Return one field of the sources of a pipeline, such as `credit` or `license`,
    as one string. Each value appears once."""
    return "; ".join(dict.fromkeys(row[key] for row in pipeline.SOURCE_TABLE))


def _clean_work(work: Path, cache: Path) -> None:
    """Remove the work folder, and each folder above it that is then empty, up to the
    cache directory."""
    shutil.rmtree(work, ignore_errors=True)
    parent = work.parent
    while parent != cache and parent.exists() and not any(parent.iterdir()):
        try:
            parent.rmdir()
            parent = parent.parent
        except OSError:
            break


def validate_built_network(
    geograph,
    name: str | None = None,
    regions: Sequence[str] | None = None,
    *,
    pipeline: types.ModuleType | None = None,
    offline: bool | None = None,
) -> None:
    """Check the geograph of a network that a pipeline built against the validation
    cases that the pipeline lists for the regions of the build. A pipeline without
    cases logs a warning and passes.

    Args:
        geograph: The `GeoGraph` of the network file, as `validate_network` takes it.
        name: The name of a pipeline of scgraph. Give `name` or `pipeline`.
        regions: The regions of the build, as `build_network_file` takes them.
        pipeline: A pipeline module of the caller, in place of `name`.
        offline: True leaves out a case that needs a download, and warns. None takes
            True from the environment variable `SCGRAPH_OFFLINE`.

    Raises:
        ValueError: As `build_network_file`, for `name`, `pipeline` and `regions`.
        RuntimeError: The network fails a case.
    """
    pipeline, name = _resolve_pipeline(name, pipeline)
    regions = _resolve_regions(pipeline, name, regions)
    validation = getattr(pipeline, "VALIDATION", None)
    if not validation:
        logger.warning("Pipeline %s has no validation cases", name)
        return
    cases = keep_cases_that_can_be_checked(
        load_validation_cases(validation, regions=regions),
        geograph.travel_profiles,
        geograph.intermediate_nodes is not None,
        offline,
    )
    if not cases:
        logger.warning(
            "Pipeline %s has no validation cases for regions %s", name, regions
        )
        return
    logger.info("Validating %s against %d case(s)", name, len(cases))
    result = validate_network(geograph, cases, offline=offline)
    if not result.is_success:
        raise RuntimeError(
            f"Pipeline validation failed for {name}: {result.summary()}"
        )
    logger.info("Validation %s", result.summary())


_OFFLINE = "offline=True (or SCGRAPH_OFFLINE=1)"


def _resolve_pipeline(
    name: str | None, pipeline: types.ModuleType | None
) -> tuple[types.ModuleType, str]:
    """Return the pipeline module and its name. The caller gives one of the two:
    `name`, the name of a pipeline of scgraph, or `pipeline`, a pipeline module.
    """
    if pipeline is not None and name is None:
        module_name = pipeline.__name__.rpartition(".")[2]
        # A module named like a pipeline of scgraph would share its cache entry,
        # and each would load the network of the other. A name with other
        # characters could give a path outside the cache.
        if not re.fullmatch(r"\w+", module_name) or (
            module_name in pipelines.BUILDABLE_NETWORKS
            and pipeline.__name__ != f"scgraph.pipelines.{module_name}"
        ):
            raise ValueError(
                f"Invalid pipeline module name '{pipeline.__name__}'"
            )
        return pipeline, module_name
    if name is None or pipeline is not None:
        raise ValueError(
            "Give one of name, a network of scgraph, and pipeline, a pipeline "
            "module of your own"
        )
    if name not in pipelines.BUILDABLE_NETWORKS:
        # `str`: a caller may give a module as the name
        close = difflib.get_close_matches(
            str(name), pipelines.BUILDABLE_NETWORKS, n=3
        )
        hint = f" Did you mean {', '.join(map(repr, close))}?" if close else ""
        raise ValueError(
            f"Unknown network {name!r}.{hint} Available: "
            f"{', '.join(pipelines.BUILDABLE_NETWORKS)}. Pass a pipeline module of your own "
            "as pipeline=<module>"
        )
    return importlib.import_module(f"scgraph.pipelines.{name}"), name


def find_url_names(pipeline: types.ModuleType) -> list[str]:
    """Return the names between braces in the source URLs of the pipeline, sorted, each
    once. A pipeline declares with `region` that it needs regions, and with another
    name that it has a required option (`scgraph.pipelines`).

    Example: the URLs `https://host/{region}.pbf` and `{url}` give `["region", "url"]`.
    """
    return sorted(
        {
            name
            for source in pipeline.SOURCE_TABLE
            for _, name, _, _ in string.Formatter().parse(source["url"])
            if name
        }
    )


def _get_download(pipeline: types.ModuleType, source: dict) -> Callable:
    """Return the download function of a source: its own, or the one of its
    pipeline, or `download_file`."""
    return source.get("download") or getattr(
        pipeline, "download", download_file
    )


def _can_take_several_urls(download: Callable) -> bool:
    """Return True for a download function that takes a list of URLs. Its first
    parameter is `urls` (`scgraph.pipelines`, *The download functions*)."""
    return next(iter(inspect.signature(download).parameters)) == "urls"


def _resolve_regions(
    pipeline: types.ModuleType, name: str, regions: Sequence[str] | None
) -> list[str] | None:
    """Return the regions of a build, sorted and each once, or None for a pipeline
    without regions.

    Raises:
        TypeError: `regions` is a string.
        ValueError: The regions do not fit what the pipeline declares, or a region is
            not valid. Or the download of a source with `{region}` takes one URL,
            and the build has several regions.
    """
    if regions is not None:
        regions = resolve_regions(regions)
    needs_regions = "region" in find_url_names(pipeline)
    if needs_regions and not regions:
        raise ValueError(
            f"The pipeline '{name}' needs regions: each one is a value of "
            "{region} in a URL of its sources"
        )
    if not needs_regions and regions is not None:
        raise ValueError(
            f"The pipeline '{name}' takes no region: no URL of its sources "
            "holds {region}"
        )
    for source in pipeline.SOURCE_TABLE:
        if (
            regions
            and len(regions) > 1
            and "{region}" in source["url"]
            and not _can_take_several_urls(_get_download(pipeline, source))
        ):
            raise ValueError(
                f"The pipeline '{name}' builds one region at a time: the download "
                f"function of its source '{source['name']}' takes one URL. A "
                "download function that takes several URLs names its first "
                "parameter `urls`"
            )
    return regions


def find_pipeline_options(
    pipeline: types.ModuleType,
) -> tuple[list[str], dict[str, object]]:
    """Return the options of a pipeline: the choices of a caller that change the network.

    A pipeline declares its options in two places (`scgraph.pipelines`, *The options*):

    - a name between braces in a source URL, such as `{url}`. The caller must give
      this option. `{region}` is not an option: the argument `regions` gives it;
    - a name of `OPTIONS`. It is a keyword parameter of `build`, whose default is the
      default of the option. The caller may give this option.

    Example: `osm_extract_ways` has the source URL `{url}` and
    `OPTIONS = ("classes", "add_elevations", ...)`. Its required option is `url`,
    and the defaults of `classes` and `add_elevations` are None and False, as in its
    `build`.

    Returns:
        `(required, defaults)`: the names of the options that a caller must give, and
        the default of each option that a caller may give.

    Raises:
        ValueError: A name of `OPTIONS` is not a parameter of `build` with a default.
    """
    required = [name for name in find_url_names(pipeline) if name != "region"]
    parameters = inspect.signature(pipeline.build).parameters
    declared = getattr(pipeline, "OPTIONS", ())
    without_default = [
        option
        for option in declared
        if option not in parameters
        or parameters[option].default is inspect.Parameter.empty
    ]
    if without_default:
        raise ValueError(
            f"`OPTIONS` names {without_default}: each name must be a parameter "
            "of `build` with a default"
        )
    # The JSON form gives each caller its own copy of a default, in the form that
    # `_resolve_options` compares
    return required, {
        option: json.loads(json.dumps(parameters[option].default))
        for option in declared
    }


def _resolve_options(
    pipeline: types.ModuleType, name: str, options: dict | None
) -> tuple[dict, dict]:
    """Return the options of a build in one form, so that two calls for the same
    network find the same build.

    The function takes four steps, in this order:

    - It checks the names: each one is an option of the pipeline, and each required
      option is given, as a string.
    - It calls `resolve_options` of the pipeline, if there is one. That function
      reads the values as the caller wrote them, such as a tuple or a set.
    - The options take their JSON form, so a tuple becomes a list.
    - It drops each option that has its default value.

    Example: for `osm_extract_ways`, `{"url": ..., "classes": ("trunk", "primary"),
    "add_elevations": False}` gives `{"url": ..., "classes": ["primary",
    "trunk"]}`. `build` receives `{"classes": ["primary", "trunk"]}`.

    Returns:
        `(options, build_options)`: all the options of the build, and the options
        that `build` receives. These are the options that fill no source URL.

    Raises:
        ValueError: An option is unknown to the pipeline, or a required option is
            missing or is not a string. `resolve_options` of the pipeline refuses
            a value.
    """
    options = dict(options or {})
    required, defaults = find_pipeline_options(pipeline)
    known = [*required, *defaults]
    unknown = sorted(set(options) - set(known))
    if unknown:
        raise ValueError(
            f"The pipeline '{name}' has no option {unknown}. Its options: "
            f"{known or 'none'}"
        )
    missing = [option for option in required if option not in options]
    if missing:
        raise ValueError(
            f"The pipeline '{name}' needs the options {missing}: each one fills "
            "its place in a source URL"
        )
    not_text = [
        option for option in required if not isinstance(options[option], str)
    ]
    if not_text:
        raise ValueError(
            f"The options {not_text} of the pipeline '{name}' fill a source URL: "
            "each one must be a string"
        )
    if hasattr(pipeline, "resolve_options"):
        options = pipeline.resolve_options(options)
    # The record of a build stores the options as JSON. This form makes a tuple
    # and a list with the same values one value.
    options = json.loads(json.dumps(options))
    options = {
        option: value
        for option, value in options.items()
        if option in required or value != defaults[option]
    }
    build_options = {
        option: value
        for option, value in options.items()
        if option not in required
    }
    return options, build_options


def _should_build(
    pipeline: types.ModuleType,
    name: str,
    folder: Path,
    cached_file: Path | None,
    rebuild: bool,
    offline: bool,
) -> bool:
    """Return True when the network must be built.

    There are four cases: the cache does not hold the network; another version of the
    pipeline built the cached file; scgraph cannot read the cached file; the caller asks
    for a rebuild.

    With `offline`, the function never returns True. It raises when `rebuild`
    is true, when the cache does not hold the network, or when scgraph cannot read the
    cached file. It warns when another version of the pipeline built the file.
    """
    cached, built_by = cached_file is not None, None
    if cached:
        try:
            built_by = network_file.get_scgraph_info(cached_file)["pipeline"][
                "version"
            ]
        except (ValueError, KeyError, TypeError):
            pass  # the file is damaged, or it has another format
    stale = cached and built_by != pipeline.PIPELINE_VERSION
    if offline:
        if rebuild:
            raise ValueError(f"rebuild=True downloads: not with {_OFFLINE}")
        if not cached:
            raise FileNotFoundError(
                f"{name} is not in the cache ({folder}) and {_OFFLINE} "
                "forbids building it"
            )
        if built_by is None:
            raise ValueError(
                f"The cached {name} can't be read (damaged, or a file format other "
                f"than {network_file.FORMAT_VERSION}): build it again without {_OFFLINE}"
            )
        if stale:
            warnings.warn(
                f"The cached {name} was built with pipeline version "
                f"{built_by}, now {pipeline.PIPELINE_VERSION}; loading it as {_OFFLINE}",
                stacklevel=4,  # the line that called GeoGraph.build_geograph
            )
        return False
    if stale:
        logger.warning(
            "The cached %s was built by another version of its pipeline or "
            "of the file format; building it again",
            name,
        )
    return rebuild or not cached or stale


def _download_sources(
    pipeline: types.ModuleType,
    regions: list[str] | None,
    options: dict,
    sources_dir: Path,
) -> tuple[dict[str, str], list[dict]]:
    """Download the sources of the pipeline into `sources_dir`. A source that an earlier
    build left there with its records is not downloaded again. `regions` and `options`
    fill the names between braces of the source URLs.

    A source URL with `{region}` gives one URL for each region. The download function
    of the source receives the list of these URLs when its first parameter is `urls`,
    and returns one record for each URL. It then writes one file for all of them.

    Returns:
        `(files, records)`. `files` maps the name of each source to the path of its
        file. `records` lists the record of each source, or of each URL of a source,
        which goes into the header of the network file.

    Raises:
        ValueError: The server has no file for a region.
    """
    sources_dir.mkdir(parents=True, exist_ok=True)
    files, records = {}, []
    for about in pipeline.SOURCE_TABLE:
        source = about["name"]
        urls = [
            about["url"].format(region=region, **options)
            for region in (
                regions if regions and "{region}" in about["url"] else [None]
            )
        ]
        source_path = sources_dir.joinpath(
            source + "".join(Path(urls[0]).suffixes)
        )
        # The records of a source, as a list, so that a build resumes with them
        record_path = sources_dir.joinpath(f"{source}.meta.json")
        files[source] = str(source_path)
        if source_path.is_file() and record_path.is_file():
            try:
                records += json.loads(record_path.read_text())
                continue
            except (json.JSONDecodeError, OSError):
                pass
        download = _get_download(pipeline, about)
        credit_and_version = {
            "credit": about["credit"],
            "license": about["license"],
            "license_url": about["license_url"],
            **({"version": about["version"]} if "version" in about else {}),
        }
        try:
            if _can_take_several_urls(download):
                learnt = download(urls, str(source_path))
                # The download identifies each file that it downloaded
                source_records = [
                    {
                        "name": source,
                        "url": url,
                        **credit_and_version,
                        **learnt_of_url,
                    }
                    for url, learnt_of_url in zip(urls, learnt)
                ]
            else:
                learnt = download(urls[0], str(source_path))
                # A source may have a download function of its own. When that
                # function returns a dict, the dict identifies the source.
                # Otherwise the runner identifies the file by its digest and its
                # size.
                is_identified = "download" in about and isinstance(learnt, dict)
                source_records = [
                    {
                        "name": source,
                        "url": urls[0],
                        **({} if is_identified else identify_file(source_path)),
                        **credit_and_version,
                        **(learnt if isinstance(learnt, dict) else {}),
                    }
                ]
        except requests.HTTPError as error:
            missing_url = getattr(error.response, "url", None)
            if (
                regions
                and "{region}" in about["url"]
                and getattr(error.response, "status_code", None) == 404
            ):
                region = dict(zip(urls, regions)).get(
                    missing_url, ", ".join(regions)
                )
                raise ValueError(
                    f"The region '{region}' has no source: {missing_url} does not "
                    "exist"
                ) from error
            raise
        records += source_records
        try:
            record_path.write_text(json.dumps(source_records))
        except OSError:
            pass
    return files, records


def _write_network(
    network: tuple[dict, list[dict], list[dict] | None, list[dict] | None],
    filename: Path,
    metadata: dict,
) -> str:
    """Write the network that a `build` returned to `filename`, with the metadata of
    the build in its header. Return the digest of the file.

    Args:
        network: `(arrays, node_mode_table, class_table, travel_profile_table)`, as
            the docstring of `scgraph.pipelines` gives them. The nodes of `arrays` are already in the
            order of a network file.
        filename: The path of the network file.
        metadata: The metadata of the build (`pipelines.build_metadata`). The
            sources of a network with elevations also get the record of the
            elevation tiles.
    """
    arrays, node_mode_table, class_table, travel_profile_table = network
    if network_file.ELEVATION_ARRAYS[0] in arrays:
        # A network with elevations credits the tiles in its sources
        metadata = elevation_tiles.add_credit_of_elevation_tiles(metadata)
    # A file gives the count of the nodes of each node mode, and `write` leaves out
    # the node mode id of each node
    return network_file.write(
        str(filename),
        arrays,
        network_file.build_header_metadata(
            metadata,
            node_mode_table=node_mode_table,
            node_mode_ids=arrays.get(
                "node_mode_ids", bytes(len(arrays["node_first_edge_ids"]) - 1)
            ),
            class_table=class_table if "edge_class_ids" in arrays else None,
            travel_profile_table=travel_profile_table,
        ),
    )


def _move_into_cache(
    building: Path,
    digest: str,
    folder: Path,
    downloaded: str,
    earlier_file: Path | None,
) -> Path:
    """Move the network file `building` into `folder` of the cache, under the name of
    its digest. Write the `cache.json` that names it, and remove the file of the
    earlier build. Return the new path of the file.
    """
    built_file = folder.joinpath(f"{digest}.scgraph")
    folder.mkdir(parents=True, exist_ok=True)
    # The file arrives beside its final place, then takes its name in one step. A
    # work folder may be on another disk than the cache. A move between two disks
    # is a copy, and an interruption would leave a cut file under the final name.
    arriving = built_file.with_name(built_file.name + ".part")
    shutil.move(building, arriving)
    try:
        arriving.replace(built_file)
    # On Windows, the rename fails when a process holds a file of that name open.
    # That file is whole and has the same content: its name is its digest.
    except PermissionError:
        arriving.unlink()
    # cache.json appears last, and the same way, so that it always names a whole
    # file.
    write_cache_json(folder, built_file.name, downloaded)
    if earlier_file is not None and earlier_file != built_file:
        try:
            earlier_file.unlink(missing_ok=True)
        except OSError:  # still open (Windows): left as an orphan
            pass
    return built_file


def build_network_file(
    name: str | None = None,
    regions: Sequence[str] | None = None,
    cache_dir: str | os.PathLike | None = None,
    *,
    pipeline: types.ModuleType | None = None,
    pipeline_options: dict | None = None,
    work_dir: str | os.PathLike | None = None,
    rebuild: bool = False,
    offline: bool | None = None,
    check_built_file_fn: Callable[[str], None] | None = None,
) -> str:
    """Build a network into the local cache and return the path of its file.

    When the cache holds the network, built by the same `PIPELINE_VERSION`, the
    function builds nothing and returns the cached file. The cache keeps one network
    for each name, list of regions and set of options.

    Args:
        name: The name of a pipeline of scgraph. Give `name` or `pipeline`.
        regions: The regions, for a pipeline with regions: each one is a value of
            `{region}` in its source URLs, for example `["europe/denmark"]`. The
            function sorts them and keeps each one once.
        cache_dir: The cache directory. None takes `SCGRAPH_CACHE_DIR`, then the
            cache directory of the platform.
        pipeline: A pipeline module of the caller, in place of `name`.
        pipeline_options: The options of the pipeline, as `{name: value}`:
            `find_pipeline_options` gives the names that the pipeline declares. A
            value is a string, a number, a boolean, None, a list or a dict. An option
            with its default value counts as an option that is not given.
        work_dir: The work folder, where the build keeps the downloaded sources and
            the files of its steps. None takes a folder in the cache directory, which
            the function removes after a build that succeeds. The function does not
            remove a folder that the caller gives. A build that fails keeps its work
            folder, and the next call resumes from it. An earlier build of another
            `PIPELINE_VERSION`, list of regions, set of options or version of scgraph may have
            left the folder:
            the function then empties its own folder first, and refuses a folder
            that the caller gives.
        rebuild: Download the sources and build again, even if the cache holds a
            current network. The function empties the work folder first, also a
            `work_dir` that the caller gives.
        offline: Use the cache only, and download nothing. None takes True
            when the environment variable `SCGRAPH_OFFLINE` is `1`.
        check_built_file_fn: A function that takes the path of a network file, and raises
            an error when the network is not valid. The function checks a network that
            is built before it enters the cache. If the check raises, the cache stays
            unchanged. It also checks a network that the cache already holds, as it is.
            The function must release the file before it returns: Windows cannot move
            a file that is open. `validate_built_network` is such a check, once the
            file is open as a geograph. None checks nothing.

    Returns:
        The path of the network file in the cache.

    Raises:
        TypeError: `regions` is a string.
        ValueError: Not one of `name` and `pipeline`. The name is unknown, or the
            module has the name of a pipeline of scgraph. The regions are missing for
            a pipeline with regions, given to another pipeline, not valid, or one has
            no source. Several regions are given to a pipeline whose download takes
            one URL. An option is unknown to the pipeline, or a required one is
            missing. `work_dir` holds the cache directory. With `offline`: `rebuild`
            is true, or scgraph cannot read the cached file.
        FileNotFoundError: The network is not in the cache, with `offline`.
        RuntimeError: `work_dir` holds the files of a build of another version, and
            `rebuild` is false. `work_dir` holds files but no `scgraph_work.json`.
            Another call builds the same network, or uses the same `work_dir`, at the
            same time.
        Exception: The error that `check_built_file_fn` raises.
        requests.HTTPError: A source cannot be downloaded.
    """
    offline = resolve_offline(offline)
    pipeline, name = _resolve_pipeline(name, pipeline)
    regions = _resolve_regions(pipeline, name, regions)
    options, build_options = _resolve_options(pipeline, name, pipeline_options)
    cache = resolve_cache_dir(cache_dir)
    if work_dir:
        # A link to another disk stays: the build empties the folder behind it
        work_dir = Path(work_dir).resolve()
        if cache.resolve().is_relative_to(work_dir):
            raise ValueError(
                f"work_dir ({work_dir}) holds the cache directory ({cache}), and a "
                "build may empty its work folder. Give another folder as work_dir"
            )
    build_folder = get_build_folder(name, regions, options)
    folder = cache.joinpath(NETWORKS_FOLDER, build_folder)
    # cache.json names the network file, which is named by its content
    cached_file = find_cached_file(folder.joinpath(CACHE_JSON))
    if not _should_build(pipeline, name, folder, cached_file, rebuild, offline):
        if check_built_file_fn:
            check_built_file_fn(str(cached_file))
        return str(cached_file)

    create_cache_folder(cache.joinpath(NETWORKS_FOLDER))
    work_lock = nullcontext()
    if work_dir:
        work_dir.mkdir(parents=True, exist_ok=True)
        names = {path.name for path in work_dir.iterdir()} - {_WORK_LOCK}
        if names and _WORK_JSON not in names:
            raise RuntimeError(
                f"{work_dir} holds files, but no {_WORK_JSON} of an earlier build. "
                "Give an empty folder as work_dir"
            )
        work_lock = _lock_file(
            work_dir.joinpath(_WORK_LOCK),
            "Another build uses this work_dir now. Wait for its end, or give "
            "another work_dir",
        )
    lock_name = f".{'.'.join(build_folder.parts)}.lock"
    network_lock = _lock_file(
        cache.joinpath(NETWORKS_FOLDER, lock_name),
        "Another call builds this network now. Wait for its end, then call again: "
        "the cache then holds the network",
    )
    with network_lock, work_lock:
        return _build_into_cache(
            pipeline,
            name,
            regions,
            options,
            build_options,
            cache,
            build_folder,
            cached_file,
            work_dir,
            rebuild,
            offline,
            check_built_file_fn,
        )


# The file that says which build left a work folder, and the file that the running
# build locks in a `work_dir` of the caller
_WORK_JSON = "scgraph_work.json"
_WORK_LOCK = "scgraph_work.lock"


@contextmanager
def _lock_file(path: Path, refusal: str) -> Iterator[None]:
    """Hold the lock of a file during a build. The system frees the lock of a process
    that dies. The empty file stays, because another call may have opened it.

    Args:
        path: The path of the file. The function creates it.
        refusal: The message of the error.

    Raises:
        RuntimeError: Another call holds the lock.
    """
    with open(path, "ab") as file:
        try:
            # Each of the two modules exists on one platform only
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, PermissionError):  # Linux and Mac, Windows
            raise RuntimeError(f"{refusal} (lock: {path})") from None
        yield


def _build_into_cache(
    pipeline: types.ModuleType,
    name: str,
    regions: list[str] | None,
    options: dict,
    build_options: dict,
    cache: Path,
    build_folder: Path,
    cached_file: Path | None,
    work_dir: Path | None,
    rebuild: bool,
    offline: bool,
    check_built_file_fn: Callable[[str], None] | None,
) -> str:
    """Build a network and store it in the cache, for `build_network_file`, which
    resolves the arguments and holds the lock of the network."""
    # The time of the download is the only clock time of a build. It goes into
    # cache.json, not into the network file.
    downloaded = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    # One folder for each build, never inside the folder of another build
    work = work_dir or cache.joinpath(WORK_FOLDER, ".".join(build_folder.parts))
    # A work folder serves one pipeline, version, list of regions, set of options and
    # scgraph version. After an upgrade, its files may follow old rules, so the
    # build does not resume from them. It empties its own folder. A folder of the
    # caller may hold other files: the caller empties it with `rebuild`.
    stamp = work.joinpath(_WORK_JSON)
    built_by = pipelines.build_metadata(
        name, regions, pipeline.PIPELINE_VERSION, [], options=options
    )
    built_by = {
        **built_by["pipeline"],
        "scgraph": built_by["software"]["scgraph"],
    }
    try:
        is_stale = json.loads(stamp.read_text()) != built_by
    except (OSError, ValueError):
        # An empty `work_dir` has no stamp yet
        is_stale = work_dir is None or stamp.exists()
    if is_stale and work_dir and not rebuild:
        raise RuntimeError(
            f"{work} holds the files of another build (see {stamp.name}). Pass "
            "rebuild=True to empty this folder, or give another work_dir"
        )
    work.mkdir(parents=True, exist_ok=True)
    if rebuild or is_stale:
        # The folder itself stays: it can be the root of a disk
        for path in list(work.iterdir()):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            elif path.name != _WORK_LOCK:
                path.unlink()
    stamp.write_text(json.dumps(built_by))
    building = work.joinpath(f"{name}.scgraph")
    try:
        files, sources = _download_sources(
            pipeline, regions, options, work.joinpath("sources")
        )
        logger.info("Building %s", name)
        parameters = inspect.signature(pipeline.build).parameters
        network = pipeline.build(
            files,
            **build_options,
            **({"regions": regions} if "regions" in parameters else {}),
            **({"work_dir": str(work)} if "work_dir" in parameters else {}),
            **({"cache_dir": str(cache)} if "cache_dir" in parameters else {}),
            **({"offline": offline} if "offline" in parameters else {}),
        )
        # Everything that describes the network, except clock times, so that
        # the same rules, sources and software give the same file
        metadata = pipelines.build_metadata(
            name,
            regions,
            pipeline.PIPELINE_VERSION,
            sources,
            pipeline.__doc__,
            options,
        )
        digest = _write_network(network, building, metadata)
        if check_built_file_fn:
            check_built_file_fn(str(building))
        built_file = _move_into_cache(
            building,
            digest,
            cache.joinpath(NETWORKS_FOLDER, build_folder),
            downloaded,
            cached_file,
        )
        logger.info(
            "Built %s. Credit: %s (%s)",
            name,
            join_source_values(pipeline, "credit"),
            join_source_values(pipeline, "license"),
        )
    except (Exception, KeyboardInterrupt) as error:
        if work_dir is None and not any(
            path.is_file() and path != stamp for path in work.rglob("*")
        ):
            # The build stopped before it wrote a file, for example on an
            # unknown region. There is nothing to resume from.
            _clean_work(work, cache)
        else:
            # The work folder is kept. It holds the downloaded sources and
            # the files that the steps saved.
            logger.warning(
                "The build of %s did not finish. Its work folder %s is kept, "
                "and the next build resumes from it. "
                "GeoGraph.clear_geograph_cache() removes a work folder that "
                "is in the cache",
                name,
                work,
            )
        if cached_file is not None and isinstance(error, OSError):
            error.add_note(
                f"The cache still holds {name}: build_geograph(..., "
                "offline=True) loads it"
            )
        raise
    if work_dir is None:
        _clean_work(work, cache)
    return str(built_file)
