"""Download the zones of one area from a network release, and keep them in the cache.

This module is internal. The file of a large network is cut into small pieces, the "zones"
(`scgraph.network_model.network_zones`). A network release can publish such a zones file beside
the files of each network: `europe.zones` beside `europe.scgraph.gz`. A user calls
`load_geograph("europe", bbox=...)` for the roads around Paris. `fetch_zones_of_area` then
downloads two things from `europe.zones`:

- the index, which says where each zone is on the map and in the file;
- the "blocks" of the zones that the area needs. A block holds some arrays of one zone.

HOW THE CACHE KEEPS THE ZONES

Each block is one file in the cache, so a later call for an area near the first one downloads
only the blocks that are missing. Example: after a load of Paris in the network release
`networks-2026.11.20`, which needs the zones 12 and 13, the folder
`releases/networks-2026.11.20/europe.zones/` holds:

| File | Content |
|---|---|
| `index` | The index of the zones file |
| `12.graph`, `13.graph` | The nodes and the edges of each zone |
| `12.shapes`, `13.shapes` | The shapes of the edges of each zone. A load without shapes does not download them |

The code checks the digest of a block, then writes the file under another name, then gives it
its name in one step. So each file of the folder is whole:

- When a download stops, the cache keeps the blocks received before. The next call downloads
  the missing ones only.
- Two programs can fill the same folder at the same time.

Each load checks the digests of the blocks that it reads, and downloads a damaged block again.

HOW MANY REQUESTS A LOAD MAKES

A request asks the server for a range of bytes of the file. Two requests read the index: the
first one reads its length, and the second one reads its text. Then the code groups the
missing blocks that follow each other in the file, and makes one request for each group.
Example: a load needs the graph blocks of the zones 12, 13 and 40. It makes two requests: one
for 12 and 13, and one for 40. The zones of an area are often side by side in the file, so a
few requests read many blocks.
"""

import hashlib
import logging
from collections.abc import Iterator
from pathlib import Path

import requests

from scgraph.infrastructure import files
from scgraph.infrastructure.step_logs import log_step
from scgraph.network_distribution import (
    network_release as pinned_network_release,
)
from scgraph.network_distribution.cache_directory import (
    RELEASES_FOLDER,
    create_cache_folder,
    get_released_file_name,
    get_zones_file_name,
)
from scgraph.network_distribution.released_files import RELEASE_URL, resolve_tag
from scgraph.network_model import network_zones

logger = logging.getLogger(__name__)


def fetch_zones_of_area(
    name: str,
    tag: str | None,
    bbox: tuple[float, ...],
    node_modes_cut_by_bbox: tuple[str, ...] | None,
    has_shapes: bool,
    cache_path: Path,
    offline: bool,
) -> tuple[dict, list[int], Iterator[dict]] | None:
    """Return the zones that an area of a released network needs. Download the ones that the
    cache does not hold.

    Args:
        name: The name of a network of `RELEASED_GEOGRAPHS`.
        tag: The tag of the network release, or None for `network_release.TAG`.
        bbox: `(south, west, north, east)`, in degrees.
        node_modes_cut_by_bbox: The names of the node modes that the bbox cuts, or None
            for every node mode.
        has_shapes: False for the zones without the shapes of the edges.
        cache_path: The cache directory.
        offline: If True, the function never downloads.

    Returns:
        `(index, zone_ids, arrays_of_zones)`, as `zone_joining.join_zones` takes them. Or
        None, which tells the caller to load the whole network file. There are four cases:

        - the cache already holds the whole file, so no download is needed;
        - the network release has no zones file for this network;
        - the server sends the whole file when the code asks for a range of bytes;
        - `offline` is True, and the cache does not hold every block.

    Raises:
        ValueError: `tag` is not a tag, or the index or a block is damaged.
        ConnectionError: The server answers with another error status.
        requests.RequestException: The download stops before its end.
    """
    is_pinned = tag in (None, pinned_network_release.TAG)
    # The pinned network release is the one that this version of scgraph loads by default. Only
    # for this one, scgraph knows the digest of the index before the download
    recorded_index_sha256 = pinned_network_release.ZONES_INDEX_SHA256.get(name)
    tag = resolve_tag(tag)
    release_folder = cache_path.joinpath(RELEASES_FOLDER, tag)
    if (is_pinned and recorded_index_sha256 is None) or release_folder.joinpath(
        get_released_file_name(name, has_shapes)
    ).is_file():
        return None
    folder = release_folder.joinpath(get_zones_file_name(name))
    url = f"{RELEASE_URL}/{tag}/{folder.name}"
    block_names = ("graph", "shapes") if has_shapes else ("graph",)
    try:
        index, byte_count_before_the_blocks = _fetch_index(
            url, folder, recorded_index_sha256 if is_pinned else None, offline
        )
        zone_ids = network_zones.find_zones_of_area(
            index, bbox, node_modes_cut_by_bbox
        )
        # Each block: its file in the cache, and its row in the index
        blocks = [
            (
                folder.joinpath(f"{zone_id}.{block_name}"),
                index["zones"][zone_id][block_name],
            )
            for block_name in block_names
            for zone_id in zone_ids
        ]
        _fetch_blocks(url, byte_count_before_the_blocks, blocks, offline)
    except FileNotFoundError as error:
        logger.info("Loading the whole file of %s: %s", name, error)
        return None

    def read_zone(zone_id):
        arrays = {}
        for block_name in block_names:
            content = folder.joinpath(f"{zone_id}.{block_name}").read_bytes()
            arrays |= network_zones.read_block(
                index, zone_id, block_name, content
            )
        return arrays

    # `map` reads a zone only when the caller takes it. So the memory never holds all the blocks
    return index, zone_ids, map(read_zone, zone_ids)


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
            raise FileNotFoundError(f"No whole index in {folder}") from None
    try:
        [preamble] = _download_pieces(url, 0, [network_zones.PREAMBLE_BYTES])
        length = network_zones.read_index_length(preamble)
        [text] = _download_pieces(url, len(preamble), [length])
        fetched = read(preamble + text)
    except ValueError as error:
        raise ValueError(f"{url}: damaged download ({error})") from error
    _keep_in_cache(file, preamble + text)
    return fetched


def _fetch_blocks(url, byte_count_before_the_blocks, blocks, offline):
    """Put in the cache each block that it does not hold.

    `blocks` lists `(file, block)`: the file of the block in the cache, and its row in the
    index. The list is in the order of the zones file. The index counts the `offset` of a
    block from the end of the index, and a request counts from the start of the file. The
    difference is `byte_count_before_the_blocks`."""
    # A "run" is a list of missing blocks that follow each other in the file, so one request
    # can read them all. Example: a block at the bytes 0 to 99 and a block at the bytes 100 to
    # 250 are one run. A next block at the byte 900 starts another run
    runs, end_of_run = [], None
    for file, block in blocks:
        if file.is_file() and _has_digest(file.read_bytes(), block["sha256"]):
            continue
        if offline:
            raise FileNotFoundError(f"No whole block {file}")
        if block["offset"] != end_of_run:
            runs.append([])
        runs[-1].append((file, block))
        end_of_run = block["offset"] + block["bytes"]
    for run in runs:
        start = byte_count_before_the_blocks + run[0][1]["offset"]
        sizes = [block["bytes"] for _, block in run]
        counts = {"url": url, "blocks": len(run), "bytes": sum(sizes)}
        with log_step(logger, "download the zones", counts):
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
        # Two programs can load the same area. On Windows, this program cannot replace a file
        # that the other one reads. When the file already has the right content, there is
        # nothing to do. Otherwise, the folder can be read-only: the user gets the error
        if not file.is_file() or file.read_bytes() != content:
            raise
