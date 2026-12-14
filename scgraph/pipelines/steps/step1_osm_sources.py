"""Download an OpenStreetMap file, or read it on its server, for the OpenStreetMap
pipelines.

The module needs the optional dependency `osmium` (`pip install scgraph[osm]`). It
imports `osmium` only when it reads a file.

WHAT IT ANSWERS

`download` and `PLANET["download"]` are the download functions of the OpenStreetMap
sources. `get_source` gives the source that `scgraph.sources.osm.reader.build_way_pieces`
reads. The docstring of `scgraph.sources.osm.reader` explains the select functions and the
pieces.

SEVERAL REGIONS

A build of several regions reads one file. `download` downloads the extract of each
region, then merges the extracts into this file (`merge_extracts`). Two neighbouring
extracts hold the nodes and the ways that cross their border. The merged file holds each
of them once, so the roads that cross the border stay joined. Example: a road crosses
the border of two regions at the node 7. Each extract holds the node 7 and the way of
the road. The merged file holds the node 7 once, so the road joins the two regions.

A region that no route joins to the others may keep no node in the network.
`find_regions_without_nodes` finds such a region in its extract.

WHERE THE FILE IS

The file is on disk, or on a server. `StreamedPbf` reads a file on a server by HTTP
byte ranges and never stores it. The planet is read this way.
"""

from contextlib import contextmanager
import heapq
import json
import operator
import os
import subprocess
import sys
import time
from array import array
from pathlib import Path
from collections.abc import Iterator, Sequence
from types import ModuleType
from typing import TYPE_CHECKING, BinaryIO

import requests

from scgraph.infrastructure import files
from scgraph.sources.osm.reader import OPENSTREETMAP_CREDIT, require_osmium
from scgraph.sources.osm.id_filter import (
    find_pbf_layout,
    get_blob_length,
    read_with_id_filter,
    sort_ids,
)

if TYPE_CHECKING:  # annotations only: osmium stays optional at run time
    import osmium

__all__ = [
    "GEOFABRIK",
    "PLANET",
    "download",
    "find_regions_without_nodes",
    "merge_extracts",
]

# The OpenStreetMap extracts of Geofabrik, `{region}` being the path of an extract
GEOFABRIK = {
    "url": "https://download.geofabrik.de/{region}-latest.osm.pbf",
    **OPENSTREETMAP_CREDIT,
}


def download(urls: Sequence[str], filename: str | os.PathLike) -> list[dict]:
    """Download the OSM file at each URL, and write one file that holds them all.

    With one URL, the function writes the downloaded file to `filename`. With several
    URLs, it writes each downloaded file beside `filename`: these are the "extract
    files". It then writes to `filename` the merge of these files (`merge_extracts`).
    It keeps the extract files, because `find_regions_without_nodes` reads them after
    the build.

    Args:
        urls: The URL of each OSM file, such as the extract of each region of a build.
        filename: The path where the function writes the file.

    Returns:
        One record for each URL, in the order of `urls`. A record holds the `sha256`
        and the `bytes` of the downloaded file (`files.identify_file`). It also holds
        `version`, the time that the data of the file is up to, when the header of the
        file gives it (`osmosis_replication_timestamp`, as Geofabrik writes it).

    Raises:
        ValueError: A file is not sorted by kind, then by id (`merge_extracts`).
    """
    # osmium is checked first: without it, a large extract would be downloaded and
    # then not read
    osmium = require_osmium()
    paths = (
        [filename]
        if len(urls) == 1
        else [_get_extract_path(filename, i) for i in range(len(urls))]
    )
    records = []
    for url, path in zip(urls, paths):
        files.download_file(url, path)
        records.append(
            {**files.identify_file(path), **_read_version(osmium, path)}
        )
    if len(urls) > 1:
        merge_extracts(paths, filename)
    return records


def _read_version(osmium: ModuleType, filename: str | os.PathLike) -> dict:
    """Return `{"version": time}` when the header of an OSM file gives the time that
    its data is up to, and `{}` otherwise."""
    try:
        reader = osmium.io.Reader(
            str(filename), osmium.osm.osm_entity_bits.NOTHING
        )
    except RuntimeError:  # not an OSM file: another source of the same network
        return {}
    try:
        version = reader.header().get("osmosis_replication_timestamp")
    finally:
        reader.close()
    return {"version": version} if version else {}


def _get_extract_path(filename: str | os.PathLike, extract_id: int) -> str:
    """Return the path of the extract file of the URL at the position `extract_id`
    in the call to `download`. Example: `sources/osm.osm.pbf` and 1 give
    `sources/osm_extract_1.osm.pbf`. The path keeps the suffixes of `filename`,
    because osmium reads the format of a file from its suffixes."""
    path = Path(filename)
    stem, dot, suffixes = path.name.partition(".")
    return str(path.with_name(f"{stem}_extract_{extract_id}{dot}{suffixes}"))


def merge_extracts(
    extract_paths: Sequence[str | os.PathLike], filename: str | os.PathLike
) -> None:
    """Write the objects of several OSM files into one OSM file.

    Each file lists its nodes, then its ways, then its relations, each kind by
    increasing id, as a Geofabrik extract does. The merged file has the same order.
    The header of a PBF file declares it (`Type_then_ID`), so that a build reads it by
    groups of ids. An object that two files hold, such as a way across their border, is
    written once. The function holds one object of each file in memory, whatever the
    size of the files.

    Args:
        extract_paths: The OSM files to merge.
        filename: The path of the merged file. Its suffixes give its format.

    Raises:
        ValueError: A file is not sorted by kind, then by id.
    """
    osmium = require_osmium()
    # The nodes come first, then the ways, then the relations
    kind_ranks = {"n": 0, "w": 1, "r": 2}

    def read_in_order(path):
        last_key = None
        for item in osmium.FileProcessor(str(path)):
            key = (kind_ranks[item.type_str()], item.id)
            if last_key is not None and key <= last_key:
                raise ValueError(
                    f"{path} is not sorted by kind, then by id. osmium-tool sorts "
                    "a file: osmium sort FILE -o SORTED_FILE"
                )
            last_key = key
            yield key, item

    header = osmium.io.Header()
    header.set("sorting", "Type_then_ID")
    written_key = None
    with osmium.SimpleWriter(
        str(filename), header=header, overwrite=True
    ) as writer:
        # pyosmium keeps an object valid until its file gives the next one.
        # `heapq.merge` takes the next object of a file only after the loop wrote
        # the object before it.
        for key, item in heapq.merge(
            *map(read_in_order, extract_paths), key=operator.itemgetter(0)
        ):
            if key != written_key:
                writer.add(item)
                written_key = key


def find_regions_without_nodes(
    filename: str | os.PathLike,
    regions: Sequence[str],
    node_ids: Sequence[int],
) -> list[str]:
    """Return the regions whose extract holds no node of a network.

    Example: no road, ferry or hub joins the two regions of a build, and the build
    keeps the largest component of its network. The network then holds the nodes of
    the larger region only, and the function returns the other region.

    Args:
        filename: The merged file that `download` wrote for the extracts of these
            regions. The extract files are beside it.
        regions: The regions, in the order of the URLs that `download` received.
        node_ids: The OpenStreetMap ids of the nodes of the network.

    Returns:
        The regions whose extract file holds none of `node_ids`, in the order of
        `regions`.
    """
    osmium = require_osmium()
    sorted_node_ids, _ = sort_ids(array("q", node_ids))

    def holds_a_node(path):
        for source, id_filter in read_with_id_filter(
            osmium, path, osmium.osm.NODE, sorted_node_ids
        ):
            for _ in osmium.FileProcessor(source, osmium.osm.NODE).with_filter(
                id_filter
            ):
                return True
        return False

    return [
        region
        for extract_id, region in enumerate(regions)
        if not holds_a_node(_get_extract_path(filename, extract_id))
    ]


class StreamedPbf:
    """An OSM PBF file on a server, read by HTTP byte ranges and never stored.

    The planet is read this way. Linux and macOS only.

    A PBF file is a header, then blobs (blocks of data). The blobs of the nodes come
    first, then the blobs of the ways, then the blobs of the relations. The layout of a
    file is the byte offset where each of these three sections starts.

    - `PLANET["download"]` is the download function of a source. It finds the layout
      and writes it to a small JSON file: the layout file.
    - `StreamedPbf(filename)` is a source object for `locate_ways`. For each pass,
      `stream(entities)` starts a child process. The child downloads the header and the
      section that the pass needs, and writes them to a pipe that osmium reads.

    The file on the server must not change during a build. The download notes the size of
    the file and its ETag, or its Last-Modified date. A later answer with another size or
    tag stops the build. A dated file never changes. The server replaces a `latest` file
    when it publishes new data. A build that is reading the file at that time stops
    with an error.
    """

    def __init__(self, filename):
        with open(filename) as file:
            self.about = json.load(file)

    @contextmanager
    def stream(
        self, entities: "osmium.osm.osm_entity_bits"
    ) -> Iterator[BinaryIO]:
        """Start the child process of one pass, and give the bytes of the header and of
        one section of the file: the nodes for `osmium.osm.NODE`, the ways for
        `osmium.osm.WAY`, and the relations otherwise. At the end of the `with` block,
        the function waits for the child. It stops the child if the block raised an
        exception.

        Raises:
            RuntimeError: The child failed, so osmium read only a part of the section
                and did not report it. If the block raised an exception too, this
                error replaces it.
        """
        if sys.platform == "win32":
            raise NotImplementedError(
                "StreamedPbf via /dev/fd pipe is only supported on POSIX systems (Linux, macOS)."
            )
        osmium = require_osmium()
        header, ways, relations = self.about["layout"]
        if entities & osmium.osm.NODE:
            section = [header, ways]
        elif entities & osmium.osm.WAY:
            section = [ways, relations]
        else:
            section = [relations, self.about["size"]]
        job = json.dumps({**self.about, "ranges": [[0, header], section]})
        read_end, write_end = os.pipe()
        # -P: not the modules of the current folder. The child imports scgraph, so
        # scgraph must be installed or on PYTHONPATH.
        command = [sys.executable, "-P", _RANGE_STREAMER_SCRIPT, job]
        child = subprocess.Popen(command, stdout=write_end)
        os.close(write_end)
        stopped = False
        try:
            with os.fdopen(read_end, "rb") as stream:
                yield stream
        except BaseException:
            stopped = True
            child.terminate()
            raise
        finally:
            # A child that failed explains an error of the reader, so its error
            # replaces the one of the reader.
            failed = child.wait()
            if failed > 0 or failed and not stopped:
                raise RuntimeError(
                    f"Reading {self.about['url']} failed (see above)"
                )


def get_source(
    filename: str | os.PathLike,
) -> "str | os.PathLike | StreamedPbf":
    """Return the source that `scgraph.sources.osm.reader.build_way_pieces` reads for the file
    that a download function wrote: a `StreamedPbf` for a layout file, and `filename`
    for an OSM file.
    """
    # The download function of `PLANET` writes a layout file in place of an OSM file that is
    # read by byte ranges. A layout file is JSON, so it starts with "{". An OSM
    # file starts with "<" (XML) or with a zero byte (PBF).
    with open(filename, "rb") as file:
        if file.read(1) == b"{":
            return StreamedPbf(filename)
    return filename


def _write_pbf_layout_file(
    url: str, filename: str | os.PathLike
) -> dict[str, str | int]:
    """Write the layout file of an OSM PBF file, so that a build reads the file by HTTP
    byte ranges (`StreamedPbf`). The layout file holds the layout of the PBF file at
    `url`, the `size` of the file, its `tag`, its `md5` and its `version`. The `md5` is
    the one that the server publishes: the function does not compute it.

    Args:
        url: The URL of the PBF file. The server must answer byte ranges.
        filename: The path where the function writes the layout file.

    Returns:
        `{version, bytes, md5}`, without the values that the server does not give.

    Raises:
        ValueError: The header of the file does not declare the order
            `Type_then_ID`. A build reads such a file by groups of blobs, which
            needs the nodes, then the ways, each by increasing id
            (`scgraph.sources.osm.id_filter`).
    """
    osmium = require_osmium()
    session = files.create_retry_session()
    head = session.head(url, allow_redirects=True, timeout=(10.0, 60.0))
    head.raise_for_status()
    url = head.url
    size = int(head.headers["Content-Length"])
    tag = head.headers.get("ETag") or head.headers["Last-Modified"]

    def get(start, end):  # bytes [start, end) of the same file
        ask = {"Range": f"bytes={start}-{min(end, size) - 1}"}
        # A request is tried again: one slow answer must not stop a build that
        # takes hours
        for attempt in range(files.MAX_RETRIES + 1):
            try:
                answer = session.get(url, headers=ask, timeout=(10.0, 60.0))
                answer.raise_for_status()
                content = answer.content
                break
            except (
                requests.RequestException,
                OSError,
                TimeoutError,
            ) as error:
                if (
                    attempt == files.MAX_RETRIES
                    or not files.should_retry_request(error)
                ):
                    raise
                time.sleep(min(60, 2**attempt))
        files.check_byte_range_answer(answer, tag, size)
        return content

    header = get(0, get_blob_length(get(0, 1 << 16)))
    about_file = osmium.FileProcessor(
        osmium.io.FileBuffer(header, "pbf")
    ).header
    version = about_file.get("osmosis_replication_timestamp")

    try:
        if about_file.get("sorting") != "Type_then_ID":
            raise ValueError(
                f"{url} does not declare the order Type_then_ID in its header: "
                "scgraph reads by byte ranges only a file sorted by kind, then "
                "by id. osmium-tool sorts a file: osmium sort FILE -o SORTED_FILE"
            )
        layout = find_pbf_layout(osmium, get, size)
        md5_val = None
        try:
            md5 = session.get(
                url + ".md5", allow_redirects=True, timeout=(10.0, 60.0)
            )
            if md5.ok:
                md5_val = md5.text.split()[0]
        except (requests.RequestException, OSError, IndexError):
            md5_val = None
        about = {"url": url, "size": size, "tag": tag, "layout": layout}
        if md5_val:
            about["md5"] = md5_val
        if version:
            about["version"] = version
        with open(filename, "w") as file:
            json.dump(about, file)
        return {
            **({"version": version} if version else {}),
            "bytes": size,
            **({"md5": md5_val} if md5_val else {}),
        }
    finally:
        session.close()


# The planet file of one date. A dated file never changes, so a build can read it by
# byte ranges. Change the URL to take newer data. This mirror serves byte ranges.
PLANET = {
    **GEOFABRIK,
    "url": "https://osm-planet-eu-central-1.s3.dualstack.eu-central-1.amazonaws.com/planet/pbf/2026/planet-261102.osm.pbf",
    "download": _write_pbf_layout_file,
}
_RANGE_STREAMER_SCRIPT = str(
    Path(__file__).resolve().parent / "step1_osm_range_streamer.py"
)
