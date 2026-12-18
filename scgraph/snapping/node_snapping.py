"""The snapping of a query point to its closest node in a GeoGraph.

Each `GeoGraph` has one `SnapIndexes`, in `GeoGraph._snap_indexes`. The public
name of this module is `SnapIndex`. The other names of this module are
internal.

WORDS

- A "query point" is the origin or the destination of a query. It "snaps" to a
  node: the route starts or ends at this node.
- A "node mode" is the kind of place where a node is, such as `road` or `rail`. A
  "road node" is a node of the node mode `road`. A node that `add_coord_node`
  added without `node_mode` has the node mode None.
- A "snapping index" finds the node closest to a point, among its own nodes. Each
  snapping index of this module has `closest_idx(point)` and
  `closest_idx_per_quadrant(point)`. Each index of a geograph also has
  `list_nodes()`: each of its nodes, as `(node id, point)`.
- An `OrderedSnapIndex` (`scgraph/cpp/src/snap_index.hpp`) is the snapping index
  of a list of points. It answers with a position in this list. It is the C++ class
  when the extension is installed, and the pure-Python class otherwise. It raises
  `NodeOrderError` when the points are scattered in the order of the list.
- A `SnapIndex` is the snapping index of the points of a caller. It uses
  an `OrderedSnapIndex`, and it also takes scattered points.

WHAT IT HOLDS

- The index of every node: the `OrderedSnapIndex` of `GeoGraph.nodes`. `GeoGraph.snap_index`
  reads it.
- The index of each node mode, by the name of the node mode and the travel profile of
  the query.

Each index is built at its first use. When the nodes change, the geograph sets
`snap_index` to None: a new, empty `SnapIndexes` replaces this one. When the edges
change, the geograph drops the indexes of the queries of a travel profile
(`drop_indexes_of_travel_profiles`).

THE DEFAULT RULE

By default, a query point snaps to its closest road node when the geograph has
roads, and to its closest node otherwise. A geograph has roads when one of its
nodes is a road node. With roads, a query point also snaps to a node of the node
mode None: a default query can start at a node that the caller added.

A query can also name the node modes that its points may snap to
(`snap_to_node_modes`). A point then snaps to its closest node of these node modes.

A query on a geograph of two travel profiles or more names one travel profile. Each
of its points snaps to a node with an edge that leaves it and is open to the travel
profile. Each node mode then has one index for each travel profile. Example: a
footway runs beside a road, closer to the point of a query. The query of a car snaps
to the road, and the query of a person on foot snaps to the footway.

THE IDEA: ONE INDEX FOR EACH NODE MODE

`get_index` gives one snapping index for the nodes that a query point may snap to:

- for one node mode, the index of this node mode;
- for several node modes, a `_CombinedSnapIndex`: the index of each node mode
  gives its closest node, and the answer is the closest of these nodes;
- for a geograph without a road node, by default, a `LazyEveryNodeSnapIndex`.

The nodes of a network file are sorted by node mode. So the nodes of one node mode
are a range of node ids, and their `OrderedSnapIndex` reads their points in the
file.

EXAMPLE

A geograph has four nodes on the equator:

    node id      0         1         2           3
    node mode    road      road      rail        rail
    point        [0, 0]    [0, 1]    [0, 0.4]    [0, 3]

The query point `[0, 0.45]` is 50.0 km from the node 0 and 5.6 km from the node 2:

    get_index(geograph, None).closest_idx([0, 0.45])               gives 0
    get_index(geograph, ["road", "rail"]).closest_idx([0, 0.45])   gives 2

The geograph has roads, so the first index is the index of the road nodes, with
`node_ids = range(0, 2)`. The second one asks the index of the road nodes (the
node 0) and the index of the rail nodes (the node 2), and keeps the closest of the
two.

A second geograph has the two rail nodes alone. It has no road node, so the same
point snaps to its closest node, with the ids of this geograph:

    get_index(rail_geograph, None).closest_idx([0, 0.45])          gives 0

THE NODES THAT A QUERY POINT JOINS

`get_connected_node_distances` gives the nodes that a query point joins and its distance
to each: the closest node, the closest node of each quadrant, or every node in a box.
With turn restrictions, a junction has several nodes at one point, and the point joins
each of them. The distance is in the units of the geograph, times a circuity.

In the geograph above, the point `[0, 0.45]` joins the node 0 when the snap type
is 'closest'. Its distance is 50.04 km with a circuity of 1, and 200.15 km with a circuity
of 4 (two decimals shown):

    get_connected_node_distances(geograph, [0, 0.45], "closest", 4, 5, index)
        gives {0: 200.15}
"""

import logging
import warnings
from array import array
from collections.abc import Iterable, Iterator, Sequence
from itertools import chain
from typing import TYPE_CHECKING

from scgraph.network_model import array_views
from scgraph.infrastructure.step_logs import log_step
from scgraph.geometry.hilbert import get_hilbert_order
from scgraph.network_model.node_modes import (
    ROAD_NODE_MODE,
    list_node_mode_names,
)
from scgraph.network_model.turn_restrictions import (
    connect_to_nodes_of_junctions,
)
from scgraph.geometry.distances import haversine

try:
    from scgraph.cpp import NodeOrderError, OrderedSnapIndex
except ImportError:
    from scgraph.snapping.snap_index import NodeOrderError, OrderedSnapIndex

if TYPE_CHECKING:  # Only for an annotation
    from scgraph.geographs.geograph import GeoGraph

__all__ = ["SnapIndex"]

logger = logging.getLogger(__name__)


class NodeIdSnapIndex:
    """
    A snapping index that answers with node ids. It covers either every node in
    Hilbert order (an exact tie between two places goes to the node earlier on the
    curve, not to the lower id), or the nodes of one node mode.
    """

    def __init__(
        self, node_ids: array | range, index: OrderedSnapIndex, nodes: Sequence
    ):
        # node_ids[position in the index] = node id. An array or a range, not a list:
        # the garbage collector never walks it (a list of 572,009 ids cost a 16 ms pause)
        self.node_ids, self.index = node_ids, index
        # `nodes` are the nodes of the geograph, or the points of a caller of
        # `SnapIndex`
        self.nodes = nodes

    def list_nodes(self) -> Iterator[tuple[int, Sequence[float]]]:
        return ((node_id, self.nodes[node_id]) for node_id in self.node_ids)

    def closest_idx(self, point) -> int:
        return self.node_ids[self.index.closest_idx(point)]

    def closest_idx_per_quadrant(self, point) -> dict[str, int | None]:
        # Changes the index's dict in place and creates no object the garbage collector
        # tracks, so that queries don't make it run more often
        found = self.index.closest_idx_per_quadrant(point)
        for quadrant in ("ne", "nw", "se", "sw"):
            p = found[quadrant]
            if p is not None:
                found[quadrant] = self.node_ids[p]
        return found


class SnapIndex:
    """
    The snapping index of a list of points. It finds the point closest to a query
    point, by great-circle distance, and answers with the position of this point in
    the list.

    The index is made for points in an order that keeps nearby points together, as
    the order along a Hilbert curve does. It reads such points in the order given.

    The index also takes points in a scattered order. For such points, it warns, and
    it indexes a copy of the points that it sorts along a Hilbert curve. It still
    answers with the positions of the order given. The sort takes most of the build
    time. Each query also reads the position of its answer in a table. To avoid
    both, sort the points once before the call, and keep them in this order:

        order = scgraph.geometry.hilbert.get_hilbert_order(points)
        points = [points[i] for i in order]

    The answers are then the positions in the sorted list.

    When two points have the same coordinates, a query answers with the lowest
    position. When two places are at the same distance, it answers with the lowest
    position for points in the order given. For points that the index sorted, it
    answers with the first point along the Hilbert curve.

    Args:
        points: The points, as a sequence of `[latitude, longitude]` in degrees.

    Raises:
        TypeError: `points` is not a sequence of pairs of numbers.
        ValueError: `points` is empty, or a coordinate is not a finite number.
    """

    def __init__(self, points: Sequence[Sequence[float]]):
        try:
            self._index = OrderedSnapIndex(points)
        except NodeOrderError:
            _warn_of_scattered_points()
            self._index = _build_snap_index_in_hilbert_order(points)

    @classmethod
    def from_array(cls, node_points: array | memoryview) -> "SnapIndex":
        """Return the index of the points of one array.

        Args:
            node_points: The latitude then the longitude of each point, as network
                files store them: float64 degrees, or int32 units of 1e-7 degree.
                For points in a spatial order, the index may read the array in
                place and keep it. Do not change its values afterwards: build a
                new index.

        Raises:
            TypeError: The array holds neither float64 nor int32 values.
            ValueError: The array holds an odd count of values or no value, or a
                coordinate is not a finite number.
        """
        index = cls.__new__(cls)
        try:
            index._index = OrderedSnapIndex.from_array(node_points)
        except NodeOrderError:
            _warn_of_scattered_points()
            index._index = _build_snap_index_in_hilbert_order(
                array_views.NodePoints(node_points)
            )
        return index

    def closest_idx(self, point: Sequence[float]) -> int:
        """Return the position of the point closest to `point`, a
        `[latitude, longitude]` pair in degrees."""
        return self._index.closest_idx(point)

    def closest_idx_per_quadrant(
        self, point: Sequence[float]
    ) -> dict[str, int | None]:
        """Return the position of the closest point in each quadrant around `point`.

        A point is north of `point` if its latitude is the same or higher, and south
        if it is the same or lower. It is east if it lies within 180 degrees of
        longitude eastwards, and west likewise.

        Returns:
            A dict with the keys 'ne', 'nw', 'se' and 'sw'. A value is None when the
            quadrant holds no point.
        """
        return self._index.closest_idx_per_quadrant(point)


def _warn_of_scattered_points():
    """Warns the caller of `SnapIndex` that its points are scattered in the
    order given, and says how to sort them."""
    warnings.warn(
        "The points are scattered in the order given. SnapIndex indexed "
        "a copy that it sorted along a Hilbert curve, and it answers with the "
        "positions of the order given. Sort the points once before the call to avoid "
        "the sort and the copy at each build: "
        "order = scgraph.geometry.hilbert.get_hilbert_order(points); "
        "points = [points[i] for i in order]. "
        "The answers are then the positions in the sorted list.",
        # The warning names the line that called `SnapIndex` or `from_array`
        stacklevel=3,
    )


class _CombinedSnapIndex:
    """
    The snapping indexes of several node modes, used as one index. Each index gives
    its closest node, and the answer is the closest of these nodes.

    Of two nodes at the same distance, the answer is the lowest id, as in one index.
    """

    def __init__(self, indexes: list[NodeIdSnapIndex], nodes: Sequence):
        # `nodes` are the nodes of the geograph: an answer of an index is a node id
        self.indexes, self.nodes = indexes, nodes

    def list_nodes(self) -> Iterator[tuple[int, Sequence[float]]]:
        return chain.from_iterable(index.list_nodes() for index in self.indexes)

    def _find_closest(self, point, node_ids: list[int | None]) -> int | None:
        # The node closest to `point` among the answers of the indexes. An index
        # answers None for a quadrant without a node.
        return min(
            (node_id for node_id in node_ids if node_id is not None),
            key=lambda node_id: (
                haversine(point, self.nodes[node_id]),
                node_id,
            ),
            default=None,
        )

    def closest_idx(self, point) -> int:
        return self._find_closest(
            point, [index.closest_idx(point) for index in self.indexes]
        )

    def closest_idx_per_quadrant(self, point) -> dict[str, int | None]:
        answers = [
            index.closest_idx_per_quadrant(point) for index in self.indexes
        ]
        return {
            quadrant: self._find_closest(
                point, [answer[quadrant] for answer in answers]
            )
            for quadrant in ("ne", "nw", "se", "sw")
        }


class LazyEveryNodeSnapIndex:
    """
    The snapping index of every node of a geograph: `GeoGraph.snap_index`, read at
    each answer. So a point that connects to all the nodes of a box builds no index.
    """

    def __init__(self, geograph: "GeoGraph"):
        self.geograph = geograph

    def list_nodes(self) -> Iterator[tuple[int, Sequence[float]]]:
        return enumerate(self.geograph.nodes)

    def closest_idx(self, point) -> int:
        return self.geograph.snap_index.closest_idx(point)

    def closest_idx_per_quadrant(self, point) -> dict[str, int | None]:
        return self.geograph.snap_index.closest_idx_per_quadrant(point)


QuerySnapIndex = NodeIdSnapIndex | _CombinedSnapIndex | LazyEveryNodeSnapIndex


_USE_EVERY_NODE = object()


class SnapIndexes:
    """The snapping indexes of a geograph: of every node, and of each node mode.

    A `SnapIndexes` does not keep its geograph: each call receives it. So a
    geograph that the caller drops is freed at once.
    """

    def __init__(self, index_of_every_node=None):
        # An `OrderedSnapIndex`, a `NodeIdSnapIndex`, or the `GeoKDTree` that the caller set
        self._index_of_every_node = index_of_every_node
        # {(name of a node mode, id of a travel profile or None): its index, or
        # None when no node of the node mode is open to the travel profile}
        self._index_of_each_node_mode = {}
        # Cached result of `get_index(geograph, None)`, by the id of the travel
        # profile or None, or `_USE_EVERY_NODE` to avoid keeping a reference to
        # `geograph` via `LazyEveryNodeSnapIndex`.
        self._default_index_of_each_travel_profile = {}

    def drop_indexes_of_travel_profiles(self) -> None:
        """Forget the indexes of the queries of a travel profile. Such an index
        keeps each node with an edge that leaves it and is open to the travel
        profile, so an edit of the edges changes it. The other indexes read the
        nodes only."""
        self._index_of_each_node_mode = {
            (node_mode, travel_profile_id): index
            for (node_mode, travel_profile_id), index in (
                self._index_of_each_node_mode.items()
            )
            if travel_profile_id is None
        }
        self._default_index_of_each_travel_profile = {
            travel_profile_id: index
            for travel_profile_id, index in (
                self._default_index_of_each_travel_profile.items()
            )
            if travel_profile_id is None
        }

    def get_index_of_every_node(self, geograph: "GeoGraph"):
        """Return the snapping index of every node, built at the first call."""
        if self._index_of_every_node is None:
            with log_step(
                logger,
                "build the snapping index",
                {"nodes": len(geograph.nodes)},
            ) as values:
                self._index_of_every_node = _build_snap_index(geograph.nodes)
                values["sorted_for_the_index"] = isinstance(
                    self._index_of_every_node, NodeIdSnapIndex
                )
        return self._index_of_every_node

    def get_index(
        self,
        geograph: "GeoGraph",
        snap_to_node_modes: list[str] | None,
        argument: str = "snap_to_node_modes",
        travel_profile_id: int | None = None,
    ) -> QuerySnapIndex:
        """
        Return the snapping index of the nodes that a query point may snap to.

        Args:
            geograph: The geograph of the query.
            snap_to_node_modes: The argument of the query: names of
                `geograph.node_modes`, or None for the default rule (see the
                module docstring).
            argument: The name of this argument in the public method, for the
                messages of the errors.
            travel_profile_id: The id of the travel profile of the query in
                `travel_profile_table`, or None for every node. A query of a
                travel profile snaps to a node with an edge that leaves it and is
                open to the travel profile.

        Raises:
            ValueError: A name of the list is not in `node_modes`, or no node has a
                node mode of the list. An empty list is such a list. Or no node
                has an edge that leaves it and is open to the travel profile.
        """
        if snap_to_node_modes is None:
            cached = self._default_index_of_each_travel_profile.get(
                travel_profile_id
            )
            if cached is not None:
                return (
                    LazyEveryNodeSnapIndex(geograph)
                    if cached is _USE_EVERY_NODE
                    else cached
                )
            indexes = self._list_indexes(
                geograph, [ROAD_NODE_MODE], travel_profile_id
            )
            if not indexes and travel_profile_id is None:
                self._default_index_of_each_travel_profile[None] = (
                    _USE_EVERY_NODE
                )
                return LazyEveryNodeSnapIndex(geograph)
            # Without a road node open to the travel profile, a point snaps to
            # its closest node open to it
            indexes += self._list_indexes(
                geograph,
                (
                    [None]
                    if indexes
                    else [row.get("name") for row in geograph.node_mode_table]
                ),
                travel_profile_id,
            )
            if not indexes:
                raise ValueError(
                    "No node of this geograph has an edge open to the travel "
                    f"profile {geograph.travel_profiles[travel_profile_id]!r}"
                )
            result = (
                indexes[0]
                if len(indexes) == 1
                else _CombinedSnapIndex(indexes, geograph.nodes)
            )
            self._default_index_of_each_travel_profile[travel_profile_id] = (
                result
            )
            return result
        else:
            # A query cannot name the node mode without a name
            list_node_mode_names(
                [
                    row
                    for row in geograph.node_mode_table
                    if row.get("name") is not None
                ],
                snap_to_node_modes,
                argument,
            )
            indexes = self._list_indexes(
                geograph, snap_to_node_modes, travel_profile_id
            )
            if not indexes:
                raise ValueError(
                    f"{argument} names no node mode that a node of this geograph "
                    "has"
                    + (
                        ""
                        if travel_profile_id is None
                        else ", among the nodes with an edge open to the "
                        "travel profile "
                        f"{geograph.travel_profiles[travel_profile_id]!r}"
                    )
                    + f": got {snap_to_node_modes!r}"
                )
        if len(indexes) == 1:
            return indexes[0]
        return _CombinedSnapIndex(indexes, geograph.nodes)

    def _list_indexes(
        self,
        geograph: "GeoGraph",
        node_modes: Iterable[str | None],
        travel_profile_id: int | None,
    ) -> list[NodeIdSnapIndex]:
        # The index of each of these node modes that has a node open to the
        # travel profile, built at its first use. A name given twice counts once.
        indexes = []
        for node_mode in dict.fromkeys(node_modes):
            key = (node_mode, travel_profile_id)
            if key not in self._index_of_each_node_mode:
                self._index_of_each_node_mode[key] = _build_index_of_node_mode(
                    geograph, node_mode, travel_profile_id
                )
            index = self._index_of_each_node_mode[key]
            if index is not None:
                indexes.append(index)
        return indexes


def _build_index_of_node_mode(
    geograph: "GeoGraph", node_mode: str | None, travel_profile_id: int | None
) -> NodeIdSnapIndex | None:
    # The snapping index of the nodes of one node mode, or None when no node has
    # it. With a travel profile, the index keeps each node with an edge that
    # leaves it and is open to the travel profile. A build with
    # `min_node_count_of_component` above 0 keeps the strongly connected
    # components of each travel profile, so a route of this profile can then
    # leave such a node and reach it.
    node_ids = _find_node_ids(geograph, node_mode)
    if travel_profile_id is not None:
        edge_is_open = geograph._read_edge_is_open_to_travel_profile(
            travel_profile_id
        )
        node_first_edge_ids = geograph._read_edge_arrays()[0]
        node_ids = array(
            "q",
            [
                node_id
                for node_id in node_ids
                if edge_is_open.find(
                    1,
                    node_first_edge_ids[node_id],
                    node_first_edge_ids[node_id + 1],
                )
                != -1
            ],
        )
    if not node_ids:
        return None
    with log_step(
        logger,
        "build the snapping index",
        {"nodes": len(node_ids), "node_mode": node_mode},
    ) as values:
        index = _build_snap_index(geograph.nodes, node_ids)
        values["sorted_for_the_index"] = index.node_ids is not node_ids
    return index


def _build_snap_index(
    nodes: Sequence, node_ids: range | array | None = None
) -> OrderedSnapIndex | NodeIdSnapIndex:
    """
    Builds the snapping index of the nodes, or of the nodes `node_ids` alone: a
    range, or an array of ids in rising order (see `_find_node_ids`). Nodes too
    scattered for an `OrderedSnapIndex` are indexed in Hilbert order, and keep their ids.
    """
    try:
        if node_ids is None:
            return (
                OrderedSnapIndex.from_array(nodes.points())
                if isinstance(nodes, array_views.NodePoints)
                else OrderedSnapIndex(nodes)
            )
        if isinstance(node_ids, range) and isinstance(
            nodes, array_views.NodePoints
        ):
            # The index reads the points of the range in place, as the index of
            # every node does
            points = memoryview(nodes.points())
            return NodeIdSnapIndex(
                node_ids,
                OrderedSnapIndex.from_array(
                    points[2 * node_ids.start : 2 * node_ids.stop]
                ),
                nodes,
            )
        return NodeIdSnapIndex(
            node_ids, OrderedSnapIndex([nodes[i] for i in node_ids]), nodes
        )
    except NodeOrderError:
        # A graph built from a list, or one with many added nodes, does not keep
        # nearby nodes together
        return _build_snap_index_in_hilbert_order(nodes, node_ids)


def _build_snap_index_in_hilbert_order(
    nodes: Sequence, node_ids: range | array | None = None
) -> NodeIdSnapIndex:
    """
    Builds the snapping index of the nodes, or of the nodes `node_ids` alone, from a
    copy of their points in Hilbert order. The index answers with the ids of the nodes.
    """
    points = list(nodes) if node_ids is None else [nodes[i] for i in node_ids]
    order = array("q", get_hilbert_order(points))
    index = OrderedSnapIndex([points[i] for i in order])
    if node_ids is not None:
        # A position in `points` becomes the id of its node
        order = array("q", [node_ids[i] for i in order])
    return NodeIdSnapIndex(order, index, nodes)


def _find_node_ids(
    geograph: "GeoGraph", node_mode: str | None
) -> range | array:
    """
    Returns the ids of the nodes of one node mode, in rising order. `node_mode` is
    a name of `node_modes`, or None.

    - A merge or an added node changes the order of a network file: the ids are
      then an array. A merge can also give the same name to two rows of
      `node_mode_table`, and a geograph may have no row for a name
    - A node appended to `nodes` directly is in the first node mode
    """
    wanted_node_mode_ids = [
        node_mode_id
        for node_mode_id, row in enumerate(geograph.node_mode_table)
        if row.get("name") == node_mode
    ]
    if not wanted_node_mode_ids:
        return range(0)
    node_mode_ids = geograph._read_node_mode_ids()
    if len(wanted_node_mode_ids) == 1:
        # `bytes` searches a value in C: a search in the array costs as much as
        # the build of the index
        node_mode_ids = bytes(node_mode_ids)
        node_mode_id = wanted_node_mode_ids[0]
        first = node_mode_ids.find(node_mode_id)
        last = node_mode_ids.rfind(node_mode_id)
        if node_mode_ids.count(node_mode_id) == last - first + 1:
            return range(first, last + 1)
    return array(
        "q",
        [
            node_id
            for node_id, node_mode_id in enumerate(node_mode_ids)
            if node_mode_id in wanted_node_mode_ids
        ],
    )


def get_quadrant_node_ids(
    snap_index: "QuerySnapIndex", point: Sequence[float]
) -> set[int]:
    """Return the ids of the closest node of each quadrant around `point`, or the id of
    the closest node if no quadrant has a node.

    Args:
        snap_index: The snapping index of the nodes that may be selected.
        point: The [latitude, longitude] of the query point.
    """
    node_ids = {
        node_id
        for node_id in snap_index.closest_idx_per_quadrant(point=point).values()
        if node_id is not None
    }
    return node_ids or {snap_index.closest_idx(point=point)}


def get_node_distances(
    geograph: "GeoGraph",
    point: Sequence[float],
    circuity: float,
    snap_type: str,
    snap_lat_lon_bound: float,
    snap_index: "QuerySnapIndex",
) -> dict[int, float]:
    """Return the distance from a query point to each node that it may join, by node
    id, in the units of the geograph and times `circuity`.

    Args:
        geograph: The geograph whose nodes the point joins.
        point: The [latitude, longitude] of the query point.
        circuity: The multiplier of each distance. A high value keeps a search from
            leaving the network on a straight line over land, in a maritime network.
        snap_type: 'closest' or 'kdclosest' joins the closest node.
            'quadrant' or 'kdquadrant' joins the closest node of each quadrant.
            'all' joins every node inside the box of `snap_lat_lon_bound`, or the
            closest node if the box holds none.
        snap_lat_lon_bound: The half side of the box around `point`, in degrees. Only
            'all' reads it: the snapping index searches the whole network.
        snap_index: The snapping index of the nodes that may be selected.

    Raises:
        ValueError: `snap_type` is not one of the five names.
    """
    if snap_type in ("kdclosest", "closest"):
        closest_id = snap_index.closest_idx(point=point)
        return {
            closest_id: haversine(
                point,
                geograph.nodes[closest_id],
                circuity=circuity,
                units=geograph.geograph_units,
            )
        }
    if snap_type in ("kdquadrant", "quadrant"):
        nodes = geograph.nodes
        units = geograph.geograph_units
        return {
            node_id: haversine(
                point,
                nodes[node_id],
                circuity=circuity,
                units=units,
            )
            for node_id in get_quadrant_node_ids(snap_index, point)
        }
    if not (snap_type == "all"):
        raise ValueError(f"Invalid snap type provided ({snap_type})")
    top_lat = point[0] + snap_lat_lon_bound
    bottom_lat = point[0] - snap_lat_lon_bound
    top_lon = point[1] + snap_lat_lon_bound
    bottom_lon = point[1] - snap_lat_lon_bound
    nodes = {
        node_id: node
        for node_id, node in snap_index.list_nodes()
        if bottom_lat <= node[0] <= top_lat and bottom_lon <= node[1] <= top_lon
    }
    if not nodes:
        logger.debug(
            "No node within %s degrees of %s; the closest node is used",
            snap_lat_lon_bound,
            point,
        )
        closest_id = snap_index.closest_idx(point=point)
        nodes = {closest_id: geograph.nodes[closest_id]}
    return {
        node_id: haversine(
            point,
            node,
            circuity=circuity,
            units=geograph.geograph_units,
        )
        for node_id, node in nodes.items()
    }


def get_connected_node_distances(
    geograph: "GeoGraph",
    point: Sequence[float],
    snap_type: str,
    circuity: float,
    snap_lat_lon_bound: float,
    snap_index: "QuerySnapIndex",
) -> dict[int, float]:
    """Return the distance from a query point to each node that it joins, by node id,
    times `circuity`. These are the nodes of `get_node_distances`, and the other nodes
    of their junctions. The arguments are those of `get_node_distances`."""
    return connect_to_nodes_of_junctions(
        geograph,
        get_node_distances(
            geograph,
            point,
            circuity,
            snap_type,
            snap_lat_lon_bound,
            snap_index,
        ),
    )
