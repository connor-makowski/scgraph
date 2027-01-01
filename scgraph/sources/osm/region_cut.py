"""Cut the ways of OpenStreetMap at the borders of regions.

WHICH PROBLEM IT SOLVES

`scgraph.pipelines.region_files` builds a large network region by region, then merges the
networks of the regions. A region is a part of the world that has its own OpenStreetMap file,
such as a country, and a polygon that gives its border. The file of a region is its "extract".
It holds each way that has a node in the region. A road that crosses the border of two regions
is whole in both extracts. If both builds kept it, the merged network would have this road
twice.

So `RegionCut.cut_ways` cuts such a way at the border, and gives each half to one region.

THE RULE OF THE CUT

All the regions of a merge take the same list of polygons, in the same order. Geofabrik publishes
a polygon beside each of its extracts, as a `.poly` file.

A "border node" is a node that the build adds where a road crosses the border of a region. A
railway and a ferry get border nodes too.

1. Each node of a way goes to one region. It is the first region of the list whose polygon
   contains the node. So two polygons may overlap.
2. Where a node and the next one are in two regions, the way is cut between them. The cut is not
   on the border itself. It is in the middle of the line between the two nodes, which is simpler
   to find. The cut adds a border node there. One half ends at the border node, and the other
   half starts there.
3. The id of the border node comes from the id of the way, and from the place of the cut in the
   list of its nodes. So both builds compute the same id, and the merge recognizes the node in
   the two files.

Example: a road is the way 7, with the nodes 2 and 3. The node 2 is in the region `west`, and the
node 3 in the region `east`.

        west              |              east
          2 ------------- b7 ------------- 3

- The border node b7 is halfway between the nodes 2 and 3.
- In the list [2, 3] of the nodes of the way, the node after the cut is 3. Its index is 1. So
  the id of b7 is `FIRST_BORDER_NODE_ID` + 7 * 4096 + 1, which is 2**50 + 28673.
- The build of `west` keeps the half 2-b7. The build of `east` keeps the half b7-3.

A node can be in no polygon, such as a node of a ferry in the middle of the sea. It then goes to
the region of the node before it on the way. At the start of a way, it goes to the region of the
first node that is in a polygon. Example, for a ferry of five nodes:

| Node                  | 1       | 2      | 3       | 4       | 5      |
|-----------------------|---------|--------|---------|---------|--------|
| Polygon around it     | none    | `west` | none    | none    | `east` |
| Region that it goes to| `west`  | `west` | `west`  | `west`  | `east` |

The ferry has one cut, between the nodes 4 and 5.

WHY THE RESULT IS RIGHT

- Both builds find the same cuts. The rule reads only the way and the polygons, and both extracts
  hold the whole way.
- The two halves together have the length of the way, because the border node is on the line
  between its two nodes.
- A junction in a polygon goes to one region, and the extract of this region holds all its ways.
  So the build of this region can apply its turn restrictions, such as "no left turn". A border
  node is never a junction, because it is on one way only.

There are four exceptions:

- A junction that no polygon contains. The rule takes the region from the other nodes of each
  way, so two ways can give the junction to two regions. The merged network then does not join
  these two ways. The polygons of neighbouring regions leave few such places between them.
- A turn restriction that goes through a way that crosses the border. Example: "from the way 10
  to the way 12, through the way 11", where the border cuts the way 11. No region has the three
  ways, so the merged network allows this turn.
- An extract without some nodes of its ways. The reader splits a way at a missing node, and
  counts the nodes of each part from 0. So two cuts of one way can get the same id. An extract
  made with the strategy `complete_ways` of the tool osmium holds every node.
- Two extracts of different days. Example: on Tuesday, a mapper adds a node at the start of the
  way 7. The index of the node 3 becomes 2, so b7 has another id than on Monday. The merge does
  not recognize it, and the road stays cut. Use extracts of the same day, or cut them from
  one file.
"""

import math
import os
from collections.abc import Iterable, Iterator, Sequence

from scgraph.geometry.coordinates import decode_coordinate, encode_coordinate
from scgraph.network_assembly.assembly import FIRST_BORDER_NODE_ID

# The id of a border node is FIRST_BORDER_NODE_ID + way id * 4096 + index of a node in the way.
# A way of OpenStreetMap has 2,000 nodes at most, so the index is always below 4,096. Two ways
# then never give the same id
_BORDER_NODE_IDS_FOR_EACH_WAY = 4096
# The border of a country can have many thousands of lines, and a build tests millions of points.
# So `RegionPolygon` divides the polygon into this many horizontal bands. It compares a point with
# the lines of its own band only
_BAND_COUNT = 1000


class RegionPolygon:
    """The polygon of a region: rings of `(latitude, longitude)` points. A ring inside
    another one is a hole."""

    def __init__(self, rings: Iterable[Sequence[Sequence[float]]]) -> None:
        # Each line of the border, as (latitude, longitude, latitude, longitude). The last point
        # of a ring joins the first one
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
        """Return the index of the band of a latitude. The band 0 is the southernmost one."""
        return int((latitude - self._south) * self._bands_per_degree)

    def contains(self, point: Sequence[float]) -> bool:
        """Return whether the polygon contains a point.

        The function follows a line from the point to the west, and counts how many times it
        crosses the border. Each crossing goes in or out of the polygon, and the far west is
        outside. So the point is inside when the count is odd. Example: a square goes from the
        longitude 0 to the longitude 10.

        | Longitude of the point | Crossings         | Count | Inside |
        |------------------------|-------------------|-------|--------|
        | 5                      | 0                 | 1     | yes    |
        | 15                     | 10, then 0        | 2     | no     |
        """
        latitude, longitude = point
        if not self._south <= latitude <= self._north:
            return False
        is_inside = False
        # (y1, x1) and (y2, x2) are the two ends of a line: y is a latitude, x a longitude
        for y1, x1, y2, x2 in self._lines_of_band[self._find_band(latitude)]:
            # The line has one end above the point and one end below it, and it passes to the
            # west of the point
            if (y1 > latitude) != (y2 > latitude) and longitude > x1 + (
                latitude - y1
            ) * (x2 - x1) / (y2 - y1):
                is_inside = not is_inside
        return is_inside


def read_region_polygon(filename: str | os.PathLike) -> RegionPolygon:
    """Read the polygon of a region from a `.poly` file.

    Example of a file with one ring, a square. The first line is the name of the file, and `1` is
    the name of the ring. Each point is a longitude, then a latitude. An `END` ends the ring, and
    another one ends the file:

        luxembourg
        1
           0.0 0.0
           0.1 0.0
           0.1 0.1
           0.0 0.1
        END
        END
    """
    rings = []
    with open(filename, encoding="utf-8") as file:
        for line in list(file)[1:]:
            words = line.split()
            if len(words) == 2:  # a point of the present ring
                longitude, latitude = map(float, words)
                rings[-1].append((latitude, longitude))
            elif words and words != ["END"]:  # the name of the next ring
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
            region_id: The region to keep, as the index of its polygon in `polygons`.
        """
        self._polygons, self._region_id = polygons, region_id

    def cut_ways(self, ways: Iterable[tuple]) -> Iterator[tuple]:
        """Yield the parts of the ways that are in the region.

        Args:
            ways: The located ways, as `scgraph.sources.osm.reader.locate_ways` gives them.

        Yields:
            The same tuples, with the nodes of one part in place of the nodes of the way. A way
            inside the region gives one part, itself. A way that leaves the region and comes
            back gives several parts, and a way outside the region gives none.
        """
        # `vertices` lists the nodes of a way, each as (node id, [latitude, longitude])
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
                    # The part before the cut ends at the border node, and the next part
                    # starts there. A part is given only when it is in the region to keep
                    if region_ids[i - 1] == self._region_id:
                        part.append(border_node)
                        yield mode, kind, selection, part, way_id, *others
                    part = [border_node]
                part.append(vertex)
            if region_ids[-1] == self._region_id:
                yield mode, kind, selection, part, way_id, *others

    def _find_region_ids(self, points):
        """Return the region of each point of a way, as an index in the list of the polygons
        (module docstring, rule 1). None for every point when no polygon contains one of them.
        """
        region_ids = []
        for point in points:
            ids_of_regions_around_point = (
                region_id
                for region_id, polygon in enumerate(self._polygons)
                if polygon.contains(point)
            )
            region_ids.append(next(ids_of_regions_around_point, None))
        # A point in no polygon takes the region of the point before it. The points at the start
        # of the way take the first region that is known
        last_region_id = next(
            (region_id for region_id in region_ids if region_id is not None),
            None,
        )
        for i, region_id_of_point in enumerate(region_ids):
            if region_id_of_point is not None:
                last_region_id = region_id_of_point
            region_ids[i] = last_region_id
        return region_ids


def _find_middle(point, other_point):
    """Return the point between two points, on the shortest line between them, at their mean
    longitude.

    The shortest line on the Earth is an arc of a "great circle". It does not pass through the
    mean of the two latitudes. A cut at this mean would make the road longer. Example: two nodes
    of a ferry are at (60, 10) and (60, 12), 111.2 km apart. The arc passes at the latitude
    60.0038 in the middle. With a cut at the latitude 60, the two halves would be 3.2 m longer
    than the ferry."""
    # y is a latitude and x a longitude, in radians
    (y1, x1), (y2, x2) = (map(math.radians, p) for p in (point, other_point))
    # A road can cross the longitude 180. From 179.9 to -179.9, the difference is 0.2 degree, not
    # -359.8 degrees
    x2 = x1 + math.remainder(x2 - x1, math.tau)
    # The latitude of the great circle at the mean longitude
    y = math.atan((math.tan(y1) + math.tan(y2)) / 2 / math.cos((x2 - x1) / 2))
    # A network file stores a point in units of 1e-7 degree. The point is rounded to these units
    # here, so the cut is the same point in the build and in the files
    return [
        decode_coordinate(encode_coordinate(math.degrees(x)))
        for x in (y, math.remainder((x1 + x2) / 2, math.tau))
    ]
