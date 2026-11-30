"""Read the objects of some ids from an OpenStreetMap file, with a memory that follows
the count of the ids, not the size of the file.

`scgraph.helpers.osm.locate_ways` reads the nodes of the kept ways, then the kept ways,
with `read_with_id_filter`.

WHY

osmium keeps the objects of some ids with `osmium.filter.IdFilter`. pyosmium stores
these ids in a dense set (libosmium `IdSetDense`): 4 MiB for each range of 2**25 ids
that holds one of them. OpenStreetMap numbers its nodes by date, for the whole world,
so the nodes of one city fall in almost every range up to the largest id, about 13
billion. Example: the 628,493 nodes of the streets of the extract of Cambridge
(Massachusetts, 85 MB) fall in about 390 ranges, so one filter takes 1.6 GB.
libosmium has a set of 8 bytes per id (`IdSetSmall`), but pyosmium does not offer it.

HOW

The ids are sorted (`SortedIds`). Each read gives osmium the ids of `RANGES_PER_READ`
ranges at most, so its filter takes 32 MiB at most.

- A PBF file whose header declares the order `Type_then_ID`, as the files of Geofabrik,
  BBBike and the planet do, lists the nodes by increasing id, then the ways. Its
  objects come in blobs, blocks of about 8,000 objects. The objects of a blob have ids
  from the first id of the blob to the first id of the next one. The function cuts the
  blobs of the nodes, or of the ways, into groups of `GROUP_BYTES` at most, and decodes
  the first object of each group. It cuts in two, at its middle blob, a group whose ids
  span more ranges, and so on. osmium reads each group from memory, once for each
  part of its ids.
- Another file (XML, or PBF in another order) is read whole, once for each part of the
  ids. The ids of a small file, as in the tests, are one part.

Example: osmium reads the 989 blobs of nodes of the Cambridge file in 91 reads, each
with a filter of 8 ranges at most.

Each object of a section is in one group, and each id of the interval of the group is
in one part. So osmium keeps each object of the list once, in the order of the file.

Memory: 8 bytes per id, 32 MiB for a filter, and the bytes of one group. Time: osmium
decodes each blob in its group, and the first blob of each group once more.
"""

import heapq
import os
import struct
from array import array
from bisect import bisect_left
from collections.abc import Callable, Iterator
from types import ModuleType
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # annotations only: osmium stays optional at run time
    import osmium

# osmium's id set takes 4 MiB for each range of 2**ID_RANGE_BITS ids that holds an id
ID_RANGE_BITS = 25
# A read gives osmium the ids of 8 ranges at most: its filter takes 32 MiB at most
RANGES_PER_READ = 8
# osmium reads a group of blobs from memory: 32 MiB at most
GROUP_BYTES = 32 * 2**20
# A sort holds 2**20 ids in a Python list at once: about 36 MB
_SORT_PART = 2**20
# In bytes. Below this distance, `find_pbf_layout` reads the blobs one by one.
_SCAN = 1 << 23


class SortedIds:
    """Ids, sorted and each once, in an `array("q")`: 8 bytes per id. `id in ids` finds
    an id by bisection."""

    def __init__(self, ids: array):
        self.ids = ids

    def __contains__(self, ref: int) -> bool:
        i = bisect_left(self.ids, ref)
        return i < len(self.ids) and self.ids[i] == ref

    def between(self, low: int, high: int | None) -> array:
        """Return the ids from `low` to `high` excluded (None: to the end)."""
        end = len(self.ids) if high is None else bisect_left(self.ids, high)
        return self.ids[bisect_left(self.ids, low) : end]


def sort_ids(ids: array) -> tuple[SortedIds, SortedIds]:
    """Return every id of `ids` once, and the ids that `ids` holds twice or more.
    Example: `[7, 3, 7, 9]` gives `[3, 7, 9]` and `[7]`.

    The function sorts parts of 2**20 ids, then merges them, so that the memory stays
    about 8 bytes per id. It empties `ids`.
    """
    parts = []
    while ids:
        parts.append(array("q", sorted(ids[-_SORT_PART:])))
        del ids[-_SORT_PART:]
    once, repeated = array("q"), array("q")
    for ref in heapq.merge(*parts):
        if not once or once[-1] != ref:
            once.append(ref)
        elif not repeated or repeated[-1] != ref:
            repeated.append(ref)
    return SortedIds(once), SortedIds(repeated)


def read_with_id_filter(
    osmium: ModuleType,
    source: "str | os.PathLike | object",
    entities: "osmium.osm.osm_entity_bits",
    ids: SortedIds,
) -> Iterator[tuple["str | osmium.io.FileBuffer", "osmium.filter.IdFilter"]]:
    """Yield `(input, id_filter)` pairs. Read through its filter, each input gives some
    objects of `ids`, and together they give every object of `ids` of the section of
    `entities` (`osmium.osm.NODE` or `WAY`). The module docstring explains how.

    `source` is the path of an OSM file, or a source object with the methods
    `stream(entities)` and `close(stop)`, such as `StreamedPbf`. An input is the bytes
    of a group of blobs, or the path of the file.
    """
    blobs = _open_sorted_section(osmium, source, entities)
    if blobs is None:
        for part in _split_into_parts(ids.ids):
            yield os.fspath(source), osmium.filter.IdFilter(part)
        return
    header = next(blobs)
    group, group_bytes, low = [], 0, None
    for blob in blobs:
        if low is None:
            low = get_first_object(osmium, header, blob)[1]
        elif group_bytes + len(blob) > GROUP_BYTES:
            high = get_first_object(osmium, header, blob)[1]
            yield from _read_group(osmium, header, group, ids, low, high)
            group, group_bytes, low = [], 0, high
        group.append(blob)
        group_bytes += len(blob)
    if group:
        yield from _read_group(osmium, header, group, ids, low, None)


def _read_group(osmium, header, group, ids, low, high):
    """Yield the reads of a group of blobs whose objects have ids from `low` to `high`
    (None: no end)."""
    group_ids = ids.between(low, high)
    if not group_ids:
        return
    span = (group_ids[-1] >> ID_RANGE_BITS) - (group_ids[0] >> ID_RANGE_BITS)
    if len(group) > 1 and span >= RANGES_PER_READ:
        middle = len(group) // 2
        split = get_first_object(osmium, header, group[middle])[1]
        yield from _read_group(osmium, header, group[:middle], ids, low, split)
        yield from _read_group(osmium, header, group[middle:], ids, split, high)
        return
    data = header + b"".join(group)  # once, for all the parts of the group
    for part in _split_into_parts(group_ids):
        yield osmium.io.FileBuffer(data, "pbf"), osmium.filter.IdFilter(part)


def _split_into_parts(ids: array) -> Iterator[array]:
    """Yield the sorted `ids` in parts that span `RANGES_PER_READ` ranges at most."""
    first = 0
    while first < len(ids):
        first_range = ids[first] >> ID_RANGE_BITS
        end = bisect_left(
            ids, (first_range + RANGES_PER_READ) << ID_RANGE_BITS, first
        )
        yield ids[first:end]
        first = end


def _open_sorted_section(osmium, source, entities):
    """Return an iterator of the header blob, then of the blobs of the section of
    `entities`, or None for a file that is not a sorted PBF file."""
    if not isinstance(source, (str, os.PathLike)):
        return _read_source_object(source, entities)
    with open(source, "rb") as file:
        head = file.read(1 << 16)
    if head[4:15] != b"\x0a\x09OSMHeader":
        return None
    header = head[: get_blob_length(head)]
    blob = osmium.io.FileBuffer(header, "pbf")
    if osmium.FileProcessor(blob).header.get("sorting") != "Type_then_ID":
        return None
    return _read_file_section(osmium, source, entities, header)


def _read_file_section(osmium, path, entities, header):
    size = os.path.getsize(path)
    with open(path, "rb") as file:

        def get(start, end):
            file.seek(start)
            return file.read(min(end, size) - start)

        starts = [*find_pbf_layout(osmium, get, size), size]
        section = 0 if entities & osmium.osm.NODE else 1
        file.seek(starts[section])
        yield header
        yield from _read_blobs(file, starts[section + 1] - starts[section])


def _read_source_object(source, entities):
    # The source writes the header blob, then the section
    stream = source.stream(entities)
    try:
        yield from _read_blobs(stream)
    except BaseException:
        source.close(stop=True)
        raise
    source.close()


def _read_blobs(stream, size=None):
    """Yield the bytes of each blob of `stream`, until its end or `size` bytes."""
    while size is None or size > 0:
        head = stream.read(4)
        if len(head) < 4:
            return
        head += stream.read(int.from_bytes(head, "big"))
        blob = head + stream.read(get_blob_length(head) - len(head))
        size = None if size is None else size - len(blob)
        yield blob


def get_blob_length(data: bytes) -> int:
    """Return the length of the PBF blob that `data` starts with, headers included. Its
    BlobHeader holds a type, then a datasize, as osmium and the planet files write it
    (no index).
    """
    (length,) = struct.unpack(">I", data[:4])
    i, size, shift = 7 + data[5], 0, 0  # past the type
    while True:  # the datasize, a varint
        size |= (data[i] & 127) << shift
        if data[i] < 128:
            return 4 + length + size
        i, shift = i + 1, shift + 7


def get_first_object(
    osmium: ModuleType, header: bytes, blob: bytes
) -> tuple[str, int]:
    """Return the kind (`n`, `w` or `r`) and the id of the first object of a blob, that
    osmium decodes from memory after the header blob of its file."""
    for first in osmium.FileProcessor(
        osmium.io.FileBuffer(header + blob, "pbf")
    ):
        return first.type_str(), first.id
    raise ValueError("A blob of the file holds no object")


def find_pbf_layout(
    osmium: ModuleType, get: Callable[[int, int], bytes], size: int
) -> list[int]:
    """Return where the sections of a sorted PBF file start, in bytes: `[nodes, ways,
    relations]`. `get(start, end)` returns bytes of the file, and `size` is its length.
    A section that the file does not have starts at `size`. The function bisects, so it
    decodes a few dozen blobs, and serves a file read by HTTP byte ranges.
    """
    header = get(0, get_blob_length(get(0, 1 << 16)))

    # Return `(start, end, rank)` of the first blob at or after `offset`. `rank` is
    # 0 for a blob of nodes, 1 for ways, 2 for relations, and 3 when no blob
    # follows.
    def kind(offset):
        while offset < size:
            window = get(offset, offset + (1 << 20))
            found = window.find(b"\x0a\x07OSMData")
            if found >= 0:
                start = offset + found - 4
                end = start + get_blob_length(get(start, start + 64))
                first_kind, _ = get_first_object(
                    osmium, header, get(start, end)
                )
                return start, end, "nwr".index(first_kind)
            if offset + len(window) >= size:
                break
            offset += len(window) - 8  # a signature may straddle windows
        return size, size, 3

    # Return the start of the first blob whose rank is `rank` or higher. The ranks
    # never decrease along the file, so the function bisects between `low` and
    # `high`. Below `_SCAN` bytes, it reads the blobs one by one from `low`.
    def section(rank, low, high):
        while high - low > _SCAN:
            middle = (low + high) // 2
            start, end, found = kind(middle)
            low, high = (low, middle) if found >= rank else (end, high)
        while (blob := kind(low))[2] < rank:
            low = blob[1]
        return blob[0]

    ways = section(1, len(header), size)
    return [len(header), ways, section(2, ways, size)]
