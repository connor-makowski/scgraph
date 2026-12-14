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
    get_released_file_name,
)
from scgraph.network_model import network_file

logger = logging.getLogger(__name__)

_RELEASE_URL = "https://github.com/connor-makowski/scgraph/releases/download"


def fetch_released_file(
    name: str,
    tag: str | None,
    load_intermediate_nodes: bool,
    content_sha256: str | None,
    cache_path: Path,
    local_files_only: bool,
) -> Path:
    """Return the path, in the cache, of a network file of a network release. Download
    the file if the cache does not hold it.

    Example: `name="europe"` and `load_intermediate_nodes=False`, for the network release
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
        load_intermediate_nodes: False for the file without the intermediate nodes
            of the edges.
        content_sha256: The digest that the file must have, or None.
        cache_path: The cache directory.
        local_files_only: If True, the function never downloads.

    Raises:
        ValueError: `tag` is not a tag, or a step 4 or 6 fails.
        FileNotFoundError: The file is not in the cache and `local_files_only` is
            True, or the network release does not have the file.
        ConnectionError: The server answers the download with another error status.
    """
    tag = pinned_network_release.TAG if tag is None else tag
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", tag):
        raise ValueError(
            f"Invalid network_release '{tag}': a network release is named by its tag, "
            f"such as '{pinned_network_release.TAG}'"
        )
    file_name = get_released_file_name(name, load_intermediate_nodes)
    # `network_release` lists the digest of a file under its name without `.scgraph`
    stem = file_name.removesuffix(".scgraph")
    file = cache_path.joinpath(RELEASES_FOLDER, tag, file_name)
    if not file.is_file():
        if local_files_only:
            raise FileNotFoundError(
                f"The network '{stem}' of the network release '{tag}' is not in the "
                f"cache ({cache_path}) and local_files_only=True (or "
                "SCGRAPH_OFFLINE=1) forbids downloading it"
            )
        url = f"{_RELEASE_URL}/{tag}/{stem}.scgraph.gz"
        releases = cache_path.joinpath(RELEASES_FOLDER)
        releases.mkdir(parents=True, exist_ok=True)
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
