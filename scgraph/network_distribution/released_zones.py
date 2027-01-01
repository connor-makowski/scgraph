"""The zones of a network release: the download into the cache of the zones of a call.

This module is internal. A network release may publish a zones file beside the files of
each network, such as `europe.zones` (`scgraph.network_model.network_zones`).
`ReleasedZones` downloads the index of this file and the blocks that a call needs.
`load_geograph` uses it for a `bbox`, and `GeoGraphByZones` for each route.

HOW THE CACHE KEEPS THE ZONES

The folder `releases/networks-2026.11.20/europe.zones/` holds the file `index`, and one
file for each block, such as `12.graph` for the zone 12 and `12.reduced` for the reduced
graph 12. A block enters the cache once its digest is checked, with an atomic rename. So a
download that stops keeps the blocks that it received, and two processes can fill the same
folder. Each load checks the digest of the blocks that it reads. A damaged block is
downloaded again.

HOW MANY REQUESTS A LOAD MAKES

Two requests read the index: its length, then its text. Then one request reads each run of
consecutive blocks that the cache does not hold. The zones of an area are often
neighbors in the file, so a few requests read many blocks.
"""

import hashlib
import logging
from array import array
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NoReturn

import requests

from scgraph.infrastructure import files
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_distribution import (
    network_release as pinned_network_release,
)
from scgraph.network_distribution.cache_directory import (
    RELEASES_FOLDER,
    create_cache_folder,
    get_zones_file_name,
)
from scgraph.network_distribution.released_files import RELEASE_URL, resolve_tag
from scgraph.network_model import network_zones

logger = logging.getLogger(__name__)


class UnknownFormatVersionError(ValueError):
    """This version of scgraph does not read the format version of a zones file."""


class ReleasedZones:
    """The zones of a network of a network release. `fetch` downloads the blocks that the
    cache does not hold. `read` calls `fetch`, then reads the blocks from the cache.

    `index` is the index of the zones file (`scgraph.network_model.network_zones`).
    """

    def __init__(
        self,
        name: str,
        tag: str | None,
        has_shapes: bool,
        cache_path: Path,
        offline: bool,
    ) -> None:
        """Read the index, from the cache or from the network release.

        Args:
            name: The name of a network of `RELEASED_GEOGRAPHS`.
            tag: The tag of the network release, or None for `network_release.TAG`.
            has_shapes: False for the zones without the shapes of the edges.
            cache_path: The cache directory.
            offline: If True, the object never downloads.

        Raises:
            FileNotFoundError: The network release has no zones file for this network,
                the server does not answer byte ranges, or `offline` is True and the
                cache does not hold the index.
            UnknownFormatVersionError: This version of scgraph does not read the format
                version of the zones file.
            ValueError: `tag` is not a tag, or the index is damaged.
            ConnectionError: The server answers with another error status.
            requests.RequestException: The download stops before its end.
        """
        self._offline = offline
        self._blocks_of_zone = ("graph", "shapes") if has_shapes else ("graph",)
        is_pinned = tag in (None, pinned_network_release.TAG)
        recorded = pinned_network_release.ZONES_INDEX_SHA256.get(name)
        tag = resolve_tag(tag)
        if is_pinned and recorded is None:
            raise FileNotFoundError(f"{tag} has no zones file of {name!r}")
        # Absolute: the object reads it again after a change of the current folder
        self._folder = cache_path.absolute().joinpath(
            RELEASES_FOLDER, tag, get_zones_file_name(name)
        )
        self._url = f"{RELEASE_URL}/{tag}/{self._folder.name}"
        self.index, self._index_bytes = _fetch_index(
            self._url, self._folder, recorded if is_pinned else None, offline
        )
        format_version = self.index.get("format_version")
        if format_version != network_zones.FORMAT_VERSION:
            raise UnknownFormatVersionError(
                f"{self._url} has format version {format_version}; this version of "
                f"scgraph reads version {network_zones.FORMAT_VERSION}"
            )

    def fetch(self, ids: Iterable[int], *, reduced: bool = False) -> None:
        """Put in the cache the blocks of some zones, or some reduced graphs.

        Args:
            ids: The ids of the zones, or of the reduced graphs, in increasing order.
            reduced: True for reduced graphs, False for zones.

        Raises:
            FileNotFoundError: `offline` is True and the cache does not hold a block, or
                the server does not answer byte ranges.
            ValueError: A block is damaged.
            ConnectionError: The server answers with another error status.
            requests.RequestException: The download stops before its end. The cache
                keeps the blocks received.
        """
        _fetch_blocks(
            self._url,
            self.index,
            self._index_bytes,
            [
                (
                    self._folder.joinpath(f"{zone_or_graph_id}.{block_name}"),
                    network_zones.get_rows_with_block(self.index, block_name)[
                        zone_or_graph_id
                    ][block_name],
                )
                for block_name in self._list_block_names(reduced)
                for zone_or_graph_id in ids
            ],
            self._offline,
        )

    def read(
        self, ids: Iterable[int], *, reduced: bool = False
    ) -> Iterator[dict[str, array]]:
        """Yield the arrays of each zone, or of each reduced graph, by name. The arguments
        and the errors are those of `fetch`, which the first step calls. The method
        reads one zone at a time, so the memory never holds all the blocks."""
        self.fetch(ids, reduced=reduced)
        for zone_or_graph_id in ids:
            arrays = {}
            for block_name in self._list_block_names(reduced):
                content = self._folder.joinpath(
                    f"{zone_or_graph_id}.{block_name}"
                ).read_bytes()
                arrays |= network_zones.read_block(
                    self.index, zone_or_graph_id, block_name, content
                )
            yield arrays

    def _list_block_names(self, reduced):
        return ("reduced",) if reduced else self._blocks_of_zone


def _fetch_index(url, folder, recorded, offline):
    """`(index, index_bytes)`: the index, and its length in the file with the bytes
    before it. `recorded` is the digest that the index must have, or None."""

    def read(content):
        index, found = network_zones.read_zones_index(content)
        if recorded not in (None, found):
            raise ValueError(f"scgraph records the sha256 {recorded}")
        return index, len(content)

    file = folder.joinpath("index")
    try:
        return read(file.read_bytes())
    except (FileNotFoundError, ValueError):
        if offline:
            _refuse_download(file)
    try:
        [preamble] = _download_pieces(url, 0, [network_zones.PREAMBLE_BYTES])
        length = network_zones.read_index_length(preamble)
        [text] = _download_pieces(url, len(preamble), [length])
        fetched = read(preamble + text)
    except ValueError as error:
        raise ValueError(f"{url}: damaged download ({error})") from error
    _keep_in_cache(file, preamble + text)
    return fetched


def _fetch_blocks(zones_url, index, index_bytes, blocks, offline):
    """Put in the cache each block that it does not hold. `blocks` gives the file of
    each block in the cache, and its row in the index."""
    # The missing blocks: one list for each range of consecutive bytes of a part
    runs, end_of_run = [], None
    first_offsets = index["first_offsets_of_parts"]
    for file, block in blocks:  # in the order of the zones file
        if file.is_file() and _has_digest(file.read_bytes(), block["sha256"]):
            continue
        if offline:
            _refuse_download(file)
        if block["offset"] != end_of_run or end_of_run in first_offsets:
            runs.append([])
        runs[-1].append((file, block))
        end_of_run = block["offset"] + block["bytes"]
    for run in runs:
        offset = run[0][1]["offset"]
        part_id = bisect_right(first_offsets, offset) - 1
        url = network_zones.get_name_of_part(zones_url, part_id)
        # The part 0 begins with the index
        start = (
            offset - first_offsets[part_id] + (0 if part_id else index_bytes)
        )
        sizes = [block["bytes"] for _, block in run]
        counts = {"url": url, "blocks": len(run), "bytes": sum(sizes)}
        with log_step(logger, "download the zones", counts, logging.INFO):
            pieces = _download_pieces(url, start, sizes)
            for content, (file, block) in zip(pieces, run):
                if not _has_digest(content, block["sha256"]):
                    raise ValueError(
                        f"{url}: damaged download (the block {file.name})"
                    )
                _keep_in_cache(file, content)


def _download_pieces(url, start, sizes) -> Iterator[bytes]:
    """Yield consecutive pieces of the file at `url`, from the byte `start`, with one
    request. `sizes` gives the size of each piece."""
    end = start + sum(sizes)
    with requests.get(
        url,
        headers={"Range": f"bytes={start}-{end - 1}"},
        stream=True,
        timeout=60,
    ) as response:
        status_code = response.status_code
        if status_code == 404:
            raise FileNotFoundError(f"The server has no file {url}")
        if status_code == 200:  # the whole file, not a range
            raise FileNotFoundError(f"The server has no byte ranges of {url}")
        if status_code != 206:
            raise ConnectionError(
                f"Failed to download '{url}'. HTTP status: {status_code}."
            )
        chunks = response.iter_content(chunk_size=1 << 20)
        received = bytearray()
        for size in sizes:
            while len(received) < size:
                chunk = next(chunks, None)
                if chunk is None:
                    raise requests.ConnectionError(
                        f"The download of {url} stopped before the byte {end}"
                    )
                received += chunk
            yield bytes(received[:size])
            del received[:size]


def _refuse_download(file) -> NoReturn:
    """Raise the error of a block, or of the index, that an offline call needs."""
    name = file.parent.stem
    if file.parent.with_suffix(".scgraph").is_file():
        advice = (
            f"The cache holds the whole network: load_geograph({name!r}, "
            "offline=True) loads it"
        )
    else:  # some networks are published as zones only
        advice = (
            f"With a connection, load_geograph({name!r}, load_zones_when_needed=True) "
            f"and load_geograph({name!r}, bbox=(south, west, north, east)) keep in the "
            "cache the zones that they read"
        )
    raise FileNotFoundError(
        f"The cache does not hold {file}, and offline=True (or SCGRAPH_OFFLINE=1) "
        f"forbids downloading it. {advice}"
    ) from None


def _has_digest(content, sha256):
    return hashlib.sha256(content).hexdigest() == sha256


def _keep_in_cache(file, content):
    releases = file.parent.parent.parent
    create_cache_folder(releases)
    try:
        with files.write_atomically(
            file, "download", folder=releases
        ) as download:
            download.write_bytes(content)
    except PermissionError:
        # Windows does not replace a file that another process reads. That process
        # has the same block. A damaged block in a folder without the right to write stays
        if not file.is_file() or file.read_bytes() != content:
            raise
