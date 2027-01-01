"""Cut the ways of OpenStreetMap at the borders of regions.

WHAT IT ANSWERS

A network that is too large for one build is built region by region, then merged
(`scgraph.pipelines.region_files`). Each region has an extract: an OpenStreetMap file with
every way that has a node in the region. A way that crosses a border is whole in the
extracts of both regions. `RegionCut.cut_ways` gives each part of such a way to one region,
so that the merge holds each part once.

WHAT IT READS

A "region" has a polygon, which Geofabrik publishes beside each extract as a `.poly` file.
All the regions of a merge are cut with the same list of polygons, in the same order.

THE RULE OF THE CUT

1. A node of OpenStreetMap is in the first region of the list whose polygon contains it. So
   two polygons may overlap. A node that no polygon contains, such as a node of a ferry in the
   middle of the sea, is in the region of the node before it on the way. The nodes at the start
   of a way take the region of the first node that a polygon contains.
2. Where two consecutive nodes of a way are in two regions, the way is cut in the middle of the
   great circle between them, not on the border itself. So the two parts have the length of the whole. The cut adds a
   "border node" there. The parts of the way on both sides end at this node. It is not the
   "boundary node" of a chain (`scgraph.search.graph_reducer`).
3. The id of a border node is made of the id of its way and of the place of the cut on the
   way (`FIRST_BORDER_NODE_ID`). So the two regions give it the same id, and the merge finds
   it in both files.

Example: the way 7 has the nodes 1, 2 and 3. The nodes 1 and 2 are in the region A, and the
node 3 is in the region B. The border node has the id 2**50 + 7 * 4096 + 2, because the node 3
has the index 2 in the list of the nodes of the way, counted from 0. The region A has the nodes 1 and 2 and the border node. The
region B has the border node and the node 3.

WHY THE RESULT IS RIGHT

The rule reads the way and the polygons only, and both extracts hold the whole way. So the two
regions find the same cuts. A border node is on one line of one way, so it is never a
junction. A junction in a polygon is in one region, whose extract holds all its ways. So this
region alone applies its turn restrictions.

There are four exceptions:
- A junction that no polygon contains. Two of its ways can give it two regions, and the merged
  network does not join these two ways there. The polygons of neighbouring regions leave few
  such places between them.
- A turn restriction between two ways that a third way joins, when this third way crosses a
  border. No region holds the whole restriction, so the merged network allows the turn.
- An extract without some nodes of its ways. The reader splits a way at a missing node, and the
  two parts can then give one id to two cuts. An extract made with the strategy
  `complete_ways` of osmium holds every node.
- Two extracts of different days. When a way gets one more node between the two days, its border
  node can have two ids, one in each region. The merged network then does not join the road at
  the border. Use extracts of the same day, or cut them from one file.
"""

import math
import os
from collections.abc import Iterable, Iterator, Sequence

from scgraph.geometry.coordinates import decode_coordinate, encode_coordinate
from scgraph.network_assembly.assembly import FIRST_BORDER_NODE_ID

# A way of OpenStreetMap has 2,000 nodes at most, so each way has 4,096 ids for its cuts
_BORDER_NODE_IDS_FOR_EACH_WAY = 4096
# The bands of latitude of a polygon. A point is compared with the lines of its band only.
_BAND_COUNT = 1000


class RegionPolygon:
    """The polygon of a region: rings of `(latitude, longitude)` points. A ring inside
    another one is a hole."""

    def __init__(self, rings: Iterable[Sequence[Sequence[float]]]) -> None:
        lines = [
            (*start, *end)
            for ring in rings
            for start, end in zip(ring, [*ring[1:], ring[0]])
        ]
        self._south = min(line[0] for line in lines)
        self._north = max(line[0] for line in lines)
        self._bands_per_degree = _BAND_COUNT / (self._north - self._south)
        self._lines_of_band = [[] for _ in range(_BAND_COUNT + 1)]
        for line in lines:
            first, last = sorted(map(self._find_band, (line[0], line[2])))
            for band in range(first, last + 1):
                self._lines_of_band[band].append(line)

    def _find_band(self, latitude):
        return int((latitude - self._south) * self._bands_per_degree)

    def contains(self, point: Sequence[float]) -> bool:
        """Return whether the polygon contains a point: a line from the point to the west
        crosses the rings an odd number of times."""
        latitude, longitude = point
        if not self._south <= latitude <= self._north:
            return False
        is_inside = False
        for y1, x1, y2, x2 in self._lines_of_band[self._find_band(latitude)]:
            if (y1 > latitude) != (y2 > latitude) and longitude > x1 + (
                latitude - y1
            ) * (x2 - x1) / (y2 - y1):
                is_inside = not is_inside
        return is_inside


def read_region_polygon(filename: str | os.PathLike) -> RegionPolygon:
    """Read the polygon of a region from a `.poly` file.

    The first line of the file is a name. Each ring is a line with its name, one line with the
    longitude and the latitude of each point, then the line `END`. A last `END` ends the file.
    """
    rings = []
    with open(filename, encoding="utf-8") as file:
        for line in list(file)[1:]:
            words = line.split()
            if len(words) == 2:
                longitude, latitude = map(float, words)
                rings[-1].append((latitude, longitude))
            elif words and words != ["END"]:
                rings.append([])
    return RegionPolygon(rings)


class RegionCut:
    """The cut of the ways at the borders of one region (module docstring)."""

    def __init__(
        self, polygons: Sequence[RegionPolygon], region_id: int
    ) -> None:
        """
        Args:
            polygons: The polygon of each region of the merge. Every region of the merge takes
                the same list.
            region_id: The position in `polygons` of the region to keep.
        """
        self._polygons, self._region_id = polygons, region_id

    def cut_ways(self, ways: Iterable[tuple]) -> Iterator[tuple]:
        """Yield the parts of the ways that are in the region.

        Args:
            ways: The located ways, as `scgraph.sources.osm.reader.locate_ways` gives them.

        Yields:
            The same tuples, with the vertices of one part in place of the vertices of the way.
            A way that leaves the region and comes back gives several parts.
        """
        for mode, kind, selection, vertices, way_id, *others in ways:
            region_ids = self._find_region_ids(point for _, point in vertices)
            part = []
            for i, vertex in enumerate(vertices):
                if i and region_ids[i] != region_ids[i - 1]:
                    border_node = (
                        FIRST_BORDER_NODE_ID
                        + way_id * _BORDER_NODE_IDS_FOR_EACH_WAY
                        + i,
                        _find_middle(vertices[i - 1][1], vertex[1]),
                    )
                    if region_ids[i - 1] == self._region_id:
                        part.append(border_node)
                        yield mode, kind, selection, part, way_id, *others
                    part = [border_node]
                part.append(vertex)
            if region_ids[-1] == self._region_id:
                yield mode, kind, selection, part, way_id, *others

    def _find_region_ids(self, points):
        """Return the id of the region of each point of a way (rule 1)."""
        region_ids = []
        for point in points:
            containing = (
                i for i, p in enumerate(self._polygons) if p.contains(point)
            )
            region_ids.append(next(containing, None))
        region_id = next((i for i in region_ids if i is not None), None)
        for i, own_region_id in enumerate(region_ids):
            if own_region_id is not None:
                region_id = own_region_id
            region_ids[i] = region_id
        return region_ids


def _find_middle(point, other_point):
    """Return the point of the great circle between two points at their mean longitude. The
    mean of the latitudes is beside the great circle, and would make the line longer: by 0.5 m
    for 64 km between two nodes of a ferry (Frederikshavn to Goteborg), and by 21 m for 288 km
    (Copenhagen to Oslo)."""
    (y1, x1), (y2, x2) = (map(math.radians, p) for p in (point, other_point))
    # The short way round: from 179.9 to -179.9, the difference is 0.2 degree
    x2 = x1 + math.remainder(x2 - x1, math.tau)
    y = math.atan((math.tan(y1) + math.tan(y2)) / 2 / math.cos((x2 - x1) / 2))
    # Rounded as a network file stores a point, so that both regions store the same one
    return [
        decode_coordinate(encode_coordinate(math.degrees(x)))
        for x in (y, math.remainder((x1 + x2) / 2, math.tau))
    ]
