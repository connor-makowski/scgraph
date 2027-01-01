"""The files of a network release: their download into the cache and the check of their digest.

This module is internal. A network release publishes the built networks as the assets of a
GitHub release. `fetch_released_file` gives the path, in the cache directory, of one of
these files, and downloads it when the cache does not hold it. `load_geograph` calls it.
`scgraph.network_distribution.network_release` pins the network release that scgraph loads,
and `scgraph.network_distribution.cache_directory` gives the layout of the cache.
"""

import gzip
import logging
import re
import shutil
import zlib
from pathlib import Path

from scgraph.infrastructure import files
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_distribution import (
    network_release as pinned_network_release,
)
from scgraph.network_distribution.cache_directory import (
    RELEASES_FOLDER,
    create_cache_folder,
    get_released_file_name,
)
from scgraph.network_model import network_file

logger = logging.getLogger(__name__)

RELEASE_URL = "https://github.com/connor-makowski/scgraph/releases/download"


def resolve_tag(tag: str | None) -> str:
    """Return the tag of the network release to load: the one that the user gives, or the
    release that this version of scgraph loads by default when `tag` is None.

    Raises:
        ValueError: `tag` is not a valid tag. The tag becomes a part of a path and of a URL,
            so a text such as `../other` must not pass.
    """
    tag = pinned_network_release.TAG if tag is None else tag
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tag):
        raise ValueError(
            f"Invalid network_release '{tag}': a network release is named by its tag, "
            f"such as '{pinned_network_release.TAG}'"
        )
    return tag


def is_published_as_zones_only(name: str) -> bool:
    """Return whether the pinned network release holds only the zones file of a network.
    Example: `world_streets` is too large to load whole, so the release does not hold a file of
    the whole network."""
    return (
        name in pinned_network_release.ZONES_INDEX_SHA256
        and name not in pinned_network_release.CONTENT_SHA256
    )


def fetch_released_file(
    name: str,
    tag: str | None,
    has_shapes: bool,
    content_sha256: str | None,
    cache_path: Path,
    offline: bool,
) -> Path:
    """Return the path, in the cache, of a network file of a network release. Download
    the file if the cache does not hold it.

    Example: `name="europe"` and `has_shapes=False`, for the network release
    `networks-2026.11.20`.

    1. The cache keeps the file as
       `releases/networks-2026.11.20/europe.no_shapes.scgraph`. If the file is there,
       the function makes no request and goes to step 6.
    2. The function downloads `europe.no_shapes.scgraph.gz` from the network release
       into `releases/`. A file of a network release is compressed with gzip.
    3. It decompresses the download, also into `releases/`.
    4. It checks the decompressed file. `network_file.check_content` computes the
       digest of the content, and compares it with the digest in the header of the
       file. For the pinned network release, the digest must also equal the digest that
       `network_release` records for this file.
    5. It renames the checked file to the path of step 1. The rename is atomic.
    6. If the caller gave `content_sha256`, the digest in the header must equal it.

    A file of the cache is therefore always whole, and a later load does not compute
    its digest again. A download that fails step 4 leaves no file in the cache. A file
    that fails step 6 stays in the cache, because it is a whole file of the network
    release: the caller asked for another content.

    Args:
        name: The name of a network of `RELEASED_GEOGRAPHS`.
        tag: The tag of the network release, or None for `network_release.TAG`.
        has_shapes: False for the file without the shapes of the edges.
        content_sha256: The digest that the file must have, or None.
        cache_path: The cache directory.
        offline: If True, the function never downloads.

    Raises:
        ValueError: `tag` is not a tag, or a step 4 or 6 fails.
        FileNotFoundError: The file is not in the cache and `offline` is
            True, or the network release does not have the file.
        ConnectionError: The server answers the download with another error status.
    """
    tag = resolve_tag(tag)
    file_name = get_released_file_name(name, has_shapes)
    # `network_release` lists the digest of a file under its name without `.scgraph`
    stem = file_name.removesuffix(".scgraph")
    file = cache_path.joinpath(RELEASES_FOLDER, tag, file_name)
    if tag == pinned_network_release.TAG and is_published_as_zones_only(name):
        raise FileNotFoundError(f"{tag} publishes {name!r} as zones only")
    if not file.is_file():
        if offline:
            raise FileNotFoundError(
                f"The whole network '{stem}' of the network release '{tag}' is not in the "
                f"cache ({cache_path}) and offline=True (or "
                "SCGRAPH_OFFLINE=1) forbids downloading it"
            )
        url = f"{RELEASE_URL}/{tag}/{stem}.scgraph.gz"
        releases = cache_path.joinpath(RELEASES_FOLDER)
        create_cache_folder(releases)
        compressed = None
        try:
            with files.write_atomically(
                file, "download", folder=releases
            ) as download:
                compressed = download.with_name(f"{download.name}.gz")
                with log_step(
                    logger, "download the released network", {"url": url}
                ):
                    files.download_published_file(url, compressed)
                    logger.info("Decompressing %s.scgraph.gz", stem)
                    try:
                        with (
                            gzip.open(compressed) as source,
                            open(download, "wb") as target,
                        ):
                            shutil.copyfileobj(source, target)
                    except (EOFError, gzip.BadGzipFile, zlib.error) as error:
                        raise ValueError(
                            f"{url}: damaged download ({error})"
                        ) from error
                    compressed.unlink()  # frees the disk before the check
                    logger.info("Checking the content_sha256 of %s", file.name)
                    found = network_file.check_content(download)
                if tag == pinned_network_release.TAG:
                    recorded = pinned_network_release.CONTENT_SHA256[stem]
                    if found != recorded:
                        raise ValueError(
                            f"{url} has the content_sha256 {found}, and scgraph "
                            f"records {recorded} for this file"
                        )
        except PermissionError:
            # Windows does not replace a file that a process has mapped. Another
            # process then downloaded the same file first, and the cache has it.
            if not file.is_file():
                raise
        finally:
            if compressed is not None:
                compressed.unlink(missing_ok=True)
    if content_sha256 is not None:
        found = network_file.get_scgraph_info(file)["content_sha256"]
        if found != content_sha256:
            raise ValueError(
                f"{file} has the content_sha256 {found}, not {content_sha256}"
            )
    return file
