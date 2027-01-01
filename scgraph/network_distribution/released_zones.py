"""Download zones from a network release, and keep them in the cache.

This module is internal. The file of a large network is cut into small pieces, the "zones"
(`scgraph.network_model.network_zones`). A network release can publish such a zones file
beside the files of each network: `europe.zones` beside `europe.scgraph.gz`. Two calls use
it:

- `load_geograph("europe", bbox=...)` loads the roads around one city;
- `load_geograph("europe", load_zones_when_needed=True)` loads the zones that each route
  needs (`scgraph.geographs.geograph_by_zones`).

`ReleasedZones` downloads two things from `europe.zones`:

- the index, which says where each zone is on the map and in the file;
- the "blocks" of the zones that the call needs. A block holds some arrays of one zone.

HOW THE CACHE KEEPS THE ZONES

Each block is one file in the cache, so a later call downloads only the blocks that are
missing. Example: after a load of Paris in the network release `networks-2026.11.20`, which
needs the zones 12 and 13, the folder `releases/networks-2026.11.20/europe.zones/` holds:

| File | Content |
|---|---|
| `index` | The index of the zones file |
| `12.graph`, `13.graph` | The nodes and the edges of each zone |
| `12.shapes`, `13.shapes` | The shapes of the edges of each zone. A load without shapes does not download them |

A call for a route also downloads files such as `12.reduced`: a reduced graph, which is a
small graph that stands for a zone or for a group of zones
(`scgraph.network_model.zone_reduction`). The number is the id of the reduced graph.

The code checks the digest of a block, then writes the file under another name, then gives
it its name in one step. So each file of the folder is whole:

- When a download stops, the cache keeps the blocks received before. The next call downloads
  the missing ones only.
- Two programs can fill the same folder at the same time.

Each load checks the digests of the blocks that it reads, and downloads a damaged block
again.

HOW MANY REQUESTS A LOAD MAKES

A request asks the server for a range of bytes of the file. Two requests read the index: the
first one reads its length, and the second one reads its text. Then the code groups the
missing blocks that follow each other in the file, and makes one request for each group.
Example: a load needs the graph blocks of the zones 12, 13 and 40. It makes two requests:
one for 12 and 13, and one for 40. The zones of an area are often side by side in the file,
so a few requests read many blocks.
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
    """The zones file has a format version that this version of scgraph cannot read.
    Example: a user keeps an old scgraph, and asks it for a new network release.
    """


class ReleasedZones:
    """The zones of one network of a network release, for a reader that does not care where
    the bytes come from.

    `fetch` downloads the blocks that the cache does not hold. `read` calls `fetch`, then
    reads the blocks from the files of the cache. `index` is the index of the zones file
    (`scgraph.network_model.network_zones`): the caller finds in it the zones that it needs.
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
                the server sends the whole file when the code asks for a range of bytes,
                or `offline` is True and the cache does not hold the index.
            UnknownFormatVersionError: This version of scgraph does not read the format
                version of the zones file.
            ValueError: `tag` is not a tag, or the index is damaged.
            ConnectionError: The server answers with another error status.
            requests.RequestException: The download stops before its end.
        """
        self._offline = offline
        self._block_names_of_zone = (
            ("graph", "shapes") if has_shapes else ("graph",)
        )
        is_pinned = tag in (None, pinned_network_release.TAG)
        # The pinned network release is the one that this version of scgraph loads by
        # default. Only for this one, scgraph knows the digest of the index before the
        # download
        recorded_index_sha256 = pinned_network_release.ZONES_INDEX_SHA256.get(
            name
        )
        tag = resolve_tag(tag)
        if is_pinned and recorded_index_sha256 is None:
            raise FileNotFoundError(f"{tag} has no zones file of {name!r}")
        # The program can change its current folder between two routes. With an absolute
        # path, the object still finds its folder in the cache
        self._folder = cache_path.absolute().joinpath(
            RELEASES_FOLDER, tag, get_zones_file_name(name)
        )
        self._url = f"{RELEASE_URL}/{tag}/{self._folder.name}"
        self.index, self._byte_count_before_the_blocks = _fetch_index(
            self._url,
            self._folder,
            recorded_index_sha256 if is_pinned else None,
            offline,
        )
        format_version = self.index.get("format_version")
        if format_version != network_zones.FORMAT_VERSION:
            raise UnknownFormatVersionError(
                f"{self._url} has format version {format_version}; this version of "
                f"scgraph reads version {network_zones.FORMAT_VERSION}"
            )

    def fetch(self, ids: Iterable[int], *, reduced: bool = False) -> None:
        """Download the blocks of some zones, or of some reduced graphs, that the cache does
        not hold, and put them in the cache.

        Args:
            ids: The ids of the zones, or the ids of the reduced graphs, in increasing
                order.
            reduced: False to download zones, with their nodes and their edges. True to
                download reduced graphs, which stand for zones that are not loaded.

        Raises:
            FileNotFoundError: `offline` is True and the cache does not hold a block, or
                the server sends the whole file when the code asks for a range of bytes.
            ValueError: A block is damaged.
            ConnectionError: The server answers with another error status.
            requests.RequestException: The download stops before its end. The cache
                keeps the blocks received.
        """
        _fetch_blocks(
            self._url,
            self.index,
            self._byte_count_before_the_blocks,
            # Each block: its file in the cache, and its row in the index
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
        """Yield the arrays of each zone, or of each reduced graph, by name. The method
        calls `fetch` first, with the same arguments and the same errors. It reads a block
        only when the caller takes it, so the memory never holds all the blocks.
        """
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
        return ("reduced",) if reduced else self._block_names_of_zone


def _fetch_index(url, folder, recorded_index_sha256, offline):
    """Return the index of a zones file, from the cache or from the server, and the count
    of the bytes before the blocks. The first block starts right after the index.

    `recorded_index_sha256` is the digest that the index must have, or None when scgraph
    does not know it."""

    def read(content):
        index, index_sha256 = network_zones.read_zones_index(content)
        if recorded_index_sha256 not in (None, index_sha256):
            raise ValueError(
                f"scgraph records the sha256 {recorded_index_sha256}"
            )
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


def _fetch_blocks(
    zones_url, index, byte_count_before_the_blocks, blocks, offline
):
    """Put in the cache each block that it does not hold.

    `blocks` lists `(file, block)`: the file of the block in the cache, and its row in the
    index. The list is in the order of the zones file.

    A large zones file has several parts, each at its own URL. The index counts the `offset`
    of a block as if all the blocks were in one file. A request counts from the start of one
    part. The first part starts with the index, and `byte_count_before_the_blocks` is the size
    of this index. Example: the index takes the first 300 bytes of `x.zones`, and the blocks
    from the offset 2000 are in `x.zones.1`.

    | Offset of the block | First byte to ask for |
    |---|---|
    | 50 | the byte 300 + 50 = 350 of `x.zones` |
    | 2100 | the byte 2100 - 2000 = 100 of `x.zones.1` |
    """
    # A "run" is a list of missing blocks that follow each other in one part, so one request
    # can read them all. Example: a block of 100 bytes at the offset 0, and a block at the
    # offset 100, are one run. A block at the offset 900 starts another run
    runs, end_of_run = [], None
    first_offsets_of_parts = index["first_offsets_of_parts"]
    for file, block in blocks:
        if file.is_file() and _has_digest(file.read_bytes(), block["sha256"]):
            continue
        if offline:
            _refuse_download(file)
        # A block that starts a new part is in another file, so it also starts a run
        if (
            block["offset"] != end_of_run
            or end_of_run in first_offsets_of_parts
        ):
            runs.append([])
        runs[-1].append((file, block))
        end_of_run = block["offset"] + block["bytes"]
    for run in runs:
        offset = run[0][1]["offset"]
        # The last part that starts at this offset or before
        part_id = bisect_right(first_offsets_of_parts, offset) - 1
        url = network_zones.get_name_of_part(zones_url, part_id)
        start = offset - first_offsets_of_parts[part_id]
        if part_id == 0:
            start += byte_count_before_the_blocks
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
    """Download a range of bytes of the file at `url` with one request, and yield it in
    pieces. Example: with `start=100` and `sizes=[50, 20]`, the pieces are the bytes 100 to
    149, then the bytes 150 to 169."""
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
    else:
        # Some networks are too large to publish as one file. They have only their zones, so
        # do not advise to load the whole network
        advice = (
            f"With a connection, load_geograph({name!r}, load_zones_when_needed=True) "
            f"and load_geograph({name!r}, bbox=(south, west, north, east)) keep in the "
            "cache the zones that they load"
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
        # Two programs can load the same area. On Windows, this program cannot replace a
        # file that the other one reads. When the file already has the right content, there
        # is nothing to do. Otherwise, the folder can be read-only: the user gets the error
        if not file.is_file() or file.read_bytes() != content:
            raise
