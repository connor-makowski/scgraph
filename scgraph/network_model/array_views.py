"""This module gives list-like views of the arrays of a network file and of a C++
`Graph`.

This module is internal. A network file stores the points of the nodes, the shapes of
the edges and the source ids of the nodes as flat arrays. A flat array holds its
numbers one after the other, with no nested list. `network_file.read` can map these
arrays into memory. The operating system then reads a part of the file only when a
value of this part is asked for. A `GeoGraph` loaded from a file holds `NodePoints`
as its `nodes` and `EdgeShapes` as its `intermediate_nodes`, in place of Python
lists. A `GeoGraph` made from a list of points holds `GivenNodePoints`, a read-only
list. Every
`GeoGraph` holds `ExternalNodeIds` as its `external_node_ids`. Each class reads a
value from the arrays when it is asked for, and behaves as the list that it replaces.
Example: `NodePoints(node_points)[3]` builds the point `(latitude, longitude)` of the
node 3 from its two values in `node_points`, and keeps no copy of it.
A point is a tuple, which no one can change: a route, its legs and the geograph can
share it.
`NodeEdges`, `ReductionMarks` and `ReducedNodeChainIds` do the same for the
attributes of a C++ `Graph` that have one item for each node. `NodeEdges` gives
the edges of each node, such as `graph` and `reduced_graph`. `ReductionMarks`
gives `is_reduced`, and `ReducedNodeChainIds` gives `reduced_node_chain_ids`.

`coordinates` is in the folder `geometry`, which the network model may import
(`utils/check_domain_imports.py`). So `coordinates` does not import this module.
"""

from array import array
from collections.abc import Iterable, Sequence
from math import isfinite
from operator import eq, index
from types import MappingProxyType

from scgraph.geometry.coordinates import get_units_per_degree
from scgraph.infrastructure.read_only_values import ReadOnlyList, refuse_change
from scgraph.network_model.network_file import SHAPE_ARRAYS
from scgraph.network_model.reversed_shapes import find_shape_of_reverse_edge

# The C++ kernels take typed buffers only, so each call chooses its kernel.
try:
    from scgraph.cpp import shape_path as _shape_path
    from scgraph.cpp import take_points as _take_points
except ImportError:
    _shape_path = _take_points = None


def get_coordinate_path(
    intermediate_nodes: "Sequence[dict] | EdgeShapes | None",
    path: Sequence[int],
    coordinates: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Return `coordinates` with the shape of each edge of `path` between them.

    Args:
        intermediate_nodes: The shapes of a geograph: for each origin id, a mapping
            {destination id: shape} (a list of dicts, or `EdgeShapes`). None if the
            geograph has no shapes. A node added after the load has no shape.
        path: The node ids of the path.
        coordinates: One (latitude, longitude) for each node of `path`.

    Returns:
        A new list of points: each node, with the points of the shape of the edge
        that leaves it, in the order of the path. `coordinates` itself if there are
        no shapes or `path` is empty.
    """
    if intermediate_nodes is None or not path:
        return coordinates
    if isinstance(intermediate_nodes, EdgeShapes):
        return intermediate_nodes.coordinate_path(path, coordinates)
    result = [coordinates[0]]
    for i in range(len(path) - 1):
        if path[i] < len(intermediate_nodes):
            shape = intermediate_nodes[path[i]].get(path[i + 1], ())
            result += map(tuple, shape)
        result.append(coordinates[i + 1])
    return result


def build_shape_arrays(
    intermediate_nodes: "Sequence[dict] | EdgeShapes",
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
) -> dict[str, array]:
    """Return the shapes of the edges of a graph as the shape arrays of a network file.

    Args:
        intermediate_nodes: The shapes of a geograph: for each origin id, a mapping
            {destination id: shape}. A node added after the load has no shape.
        node_first_edge_ids, edge_destination_node_ids: The edges of the graph.

    Returns:
        `edge_first_shape_point_ids`, and `shape_points` in float64 degrees. Each edge
        holds its own shape, in the order of the edges.

    Raises:
        ValueError: A point of a shape is not a finite number.
    """
    starts, points = array("i", [0]), array("d")
    for origin_id in range(len(node_first_edge_ids) - 1):
        shapes_of_origin = (
            intermediate_nodes[origin_id]
            if origin_id < len(intermediate_nodes)
            else {}
        )
        for edge_id in range(
            node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
        ):
            destination_id = edge_destination_node_ids[edge_id]
            for latitude, longitude in shapes_of_origin.get(destination_id, ()):
                if not (isfinite(latitude) and isfinite(longitude)):
                    raise ValueError(
                        f"The shape of edge {origin_id} -> {destination_id} has "
                        "a point that is not a finite number"
                    )
                points.append(latitude)
                points.append(longitude)
            starts.append(len(points) // 2)
    return {"edge_first_shape_point_ids": starts, "shape_points": points}


def get_shape_from_line(
    line: list[list[float]],
    origin_point: list[float],
    destination_point: list[float],
) -> list[list[float]]:
    """Return the shape of an edge from the line that a source draws for it.

    A shape holds the points between the two nodes of its edge, from the origin to
    the destination. A source may draw the line from the destination, and may repeat
    the points of the nodes. The function reverses a line that starts at the
    destination and ends at the origin, when the two nodes are at two places. It then
    removes the points equal to the origin at its start, and equal to the destination
    at its end.

    Example: the line `[[0, 0.01], [0.002, 0.005], [0, 0]]` of an edge from `[0, 0]`
    to `[0, 0.01]` gives the shape `[[0.002, 0.005]]`.

    Args:
        line: The points of the line, as `[latitude, longitude]` lists.
        origin_point, destination_point: The points of the two nodes of the edge.

    Returns:
        A new list of the points of the shape, empty when the line has no point
        between the nodes.
    """
    shape = list(line)
    if shape and shape[0] == destination_point and shape[-1] == origin_point:
        if origin_point != destination_point:
            shape.reverse()
    while shape and shape[-1] == destination_point:
        del shape[-1]
    first = 0
    while first < len(shape) and shape[first] == origin_point:
        first += 1
    return shape[first:]


class _ListView:
    """The comparison and the text that the views of this module share with the list that
    each one replaces: equal to a list or a view with the same items."""

    def __eq__(self, other):
        if not isinstance(other, (list, type(self))):
            return NotImplemented
        return len(self) == len(other) and all(map(eq, self, other))

    def __repr__(self):
        return repr(list(self))


class EdgeShapes(_ListView, Sequence):
    """
    The `intermediate_nodes` of a GeoGraph read from a network file: for each origin, a
    read-only mapping {destination: shape}, read from the file's arrays when asked for
    instead of one Python tuple per point. A shape is a new list of (latitude, longitude)
    each time. An edge with a reversed shape reads the shape of its
    reverse edge backwards (`scgraph/cpp/src/reversed_shapes.hpp`).
    """

    def __init__(self, arrays):
        self._node_first_edge_ids, self._edge_destination_node_ids = (
            arrays["node_first_edge_ids"],
            arrays["edge_destination_node_ids"],
        )
        self._starts, self._points = (
            arrays["edge_first_shape_point_ids"],
            arrays["shape_points"],
        )
        # `load_from_osm` builds shapes without flags: no edge has a reversed shape
        self._has_reversed_shape = arrays.get(
            "edge_has_reversed_shape"
        ) or bytes(len(self._edge_destination_node_ids))
        self._scale = get_units_per_degree(self._points)
        # The shape arrays as the caller gave them, for `get_shape_arrays`
        self._shape_arrays = {
            name: arrays[name] for name in SHAPE_ARRAYS if name in arrays
        }

    def get_shape_arrays(
        self, node_first_edge_ids: array | memoryview
    ) -> dict[str, array | memoryview] | None:
        """Return the shape arrays that the shapes read, as a network file holds them,
        without a copy. Return None when `node_first_edge_ids` is not the array of the
        edges that the shapes describe: the edges of the geograph changed since.
        """
        if node_first_edge_ids is not self._node_first_edge_ids:
            return None
        return self._shape_arrays

    def __len__(self):
        return len(self._node_first_edge_ids) - 1

    def __getitem__(self, origin):
        if isinstance(origin, slice):
            return [self[i] for i in range(*origin.indices(len(self)))]
        origin = index(origin)
        if origin < 0:
            origin += len(self)
        if not 0 <= origin < len(self):
            raise IndexError("node index out of range")
        edge_destination_node_ids, starts, has_reversed_shape = (
            self._edge_destination_node_ids,
            self._starts,
            self._has_reversed_shape,
        )
        return MappingProxyType(
            {
                edge_destination_node_ids[edge]: self._read_shape(origin, edge)
                for edge in range(
                    self._node_first_edge_ids[origin],
                    self._node_first_edge_ids[origin + 1],
                )
                if starts[edge + 1] != starts[edge] or has_reversed_shape[edge]
            }
        )

    def _read_shape(self, origin_id, edge_id):
        first, last = self._starts[edge_id], self._starts[edge_id + 1]
        if self._has_reversed_shape[edge_id]:
            first, last = find_shape_of_reverse_edge(
                self._node_first_edge_ids,
                self._edge_destination_node_ids,
                self._starts,
                origin_id,
                edge_id,
            )
        # A mapped file's `edge_first_shape_point_ids` are checked here, where they are
        # read
        if not 0 <= first <= last <= len(self._points) // 2:
            raise ValueError("invalid edge_first_shape_point_ids")
        flat, scale = self._points[2 * first : 2 * last].tolist(), self._scale
        shape = [
            (flat[i] / scale, flat[i + 1] / scale)
            for i in range(0, len(flat), 2)
        ]
        if self._has_reversed_shape[edge_id]:
            shape.reverse()
        return shape

    def coordinate_path(
        self, path: Sequence[int], coordinates: list[tuple[float, float]]
    ) -> list[tuple[float, float]]:
        """`coordinates` (one (latitude, longitude) per node of `path`) with the shape of
        each edge of the path between them; in one C loop in the C++ build"""
        if _shape_path is not None:
            return _shape_path(
                self._node_first_edge_ids,
                self._edge_destination_node_ids,
                self._starts,
                self._has_reversed_shape,
                self._points,
                path if type(path) is list else list(path),
                coordinates,
            )
        node_first_edge_ids, edge_destination_node_ids, count = (
            self._node_first_edge_ids,
            self._edge_destination_node_ids,
            len(self),
        )
        result = [coordinates[0]]
        for i in range(len(path) - 1):
            origin, destination = path[i], path[i + 1]
            # Nodes added after loading (add_coord_node) have no shapes
            if origin < count:
                for edge in range(
                    node_first_edge_ids[origin], node_first_edge_ids[origin + 1]
                ):
                    if edge_destination_node_ids[edge] == destination:
                        result += self._read_shape(origin, edge)
                        break
            result.append(coordinates[i + 1])
        return result

    def __repr__(self):
        return repr([dict(row) for row in self])

    def __reduce__(self):
        # Copied and pickled as a list of dicts (the file's mapping can't be)
        return list, ([dict(row) for row in self],)


class ExternalNodeIds(_ListView, Sequence):
    """
    The `external_node_ids` of a GeoGraph: the stable id of each node (its id in the
    source it came from, or its position if it has none), then, for each node added
    since, a negative id below all the others. Read-only; pickled with its ids as a
    list.
    """

    def __init__(self, ids, nodes, id_count=None):
        # `nodes` gives the count: nodes past the first `_id_count` ids were added
        # since. `_id_count` falls when `GeoGraph.remove_node` removes a node of the
        # ids: the ids may be a view of a mapped file, which cannot be cut. A copy
        # passes `id_count`, so that it keeps the added nodes of the original.
        self._ids, self._nodes, self._first_added_id = ids, nodes, None
        self._id_count = len(ids) if id_count is None else id_count

    @staticmethod
    def get_first_added_id(lowest_id: int) -> int:
        """Return the external id of the first added node: below zero and below
        every other id. The next added nodes get the ids below it. Example: with
        the lowest id -3, the added nodes get -4, then -5.

        Args:
            lowest_id: The lowest external id of the nodes, or 0 without nodes.
        """
        return min(0, lowest_id) - 1

    def has_added_nodes(self) -> bool:
        """Return True when the last node was added after the ids were given,
        by `add_coord_node`."""
        return len(self._nodes) > self._id_count

    def forget_removed_nodes(self) -> None:
        """Forget the ids of the nodes that left the end of `nodes`. The next
        added node then gets a new id below zero, not the id of a removed node.
        `GeoGraph.remove_node` calls it after it removes the last node."""
        self._id_count = min(self._id_count, len(self._nodes))

    def __len__(self):
        return len(self._nodes)

    def __getitem__(self, i):
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        count, i = len(self), index(i)
        if i < 0:
            i += count
        if not 0 <= i < count:
            raise IndexError("node index out of range")
        ids = self._ids
        if i < self._id_count:
            return ids[i]
        # Computed once: the ids of a large network are long to scan
        if self._first_added_id is None:
            low = ids.start if type(ids) is range else min(ids, default=0)
            self._first_added_id = self.get_first_added_id(low)
        return self._first_added_id - (i - self._id_count)

    def __reduce__(self):
        # Every id, also the forgotten ones: the lowest id sets the ids of the
        # added nodes
        return ExternalNodeIds, (list(self._ids), self._nodes, self._id_count)

    def take(self, node_ids: Iterable[int]) -> array:
        """The external ids of the nodes `node_ids`, as an int64 array."""
        ids = self._ids
        if self._id_count < len(self):  # nodes were added since
            return array("q", (self[i] for i in node_ids))
        if ids == range(len(ids)):
            return array("q", node_ids)
        return array("q", (ids[i] for i in node_ids))

    def array(
        self, order: Iterable[int] | None = None
    ) -> array | memoryview | None:
        """The ids (in `order`, `order[new] = old`, if given) as an int64 array, int32
        if every id fits, or None if every node's id is its position. Without `order`,
        when no node was added or removed since the ids were given, the result is
        the array of these ids itself: a view of a mapped file is not copied."""
        ids, count = self._ids, len(self)
        if order is not None:
            result = self.take(order)
        elif count <= self._id_count and ids == range(len(ids)):
            return None
        elif (
            count == self._id_count == len(ids)
            and isinstance(ids, (array, memoryview))
            and memoryview(ids).format in ("i", "q")
        ):
            return ids
        else:
            result = array("q", ids[: min(count, self._id_count)])
            result.extend(self[i] for i in range(len(result), count))
        try:  # half the size when every id fits, as those of the built-in networks
            return array("i", result)
        except OverflowError:
            return result


_HOW_TO_CHANGE_THE_NODES = (
    "Call `add_coord_node` or `remove_node` of the geograph, or create a geograph "
    "with other nodes"
)


class GivenNodePoints(ReadOnlyList):
    """
    The `nodes` of a GeoGraph when the caller gives the points in a list: a read-only
    list of (latitude, longitude). Only the methods of the geograph that add or remove
    a node call `_add_point` and `_remove_last_point`.
    """

    __slots__ = ()
    _how_to_change = _HOW_TO_CHANGE_THE_NODES

    def _add_point(self, point: Sequence[float]) -> None:
        list.append(self, tuple(point))

    def _remove_last_point(self) -> None:
        list.pop(self)

    def __reduce__(self) -> tuple:
        return GivenNodePoints, (list(self),)


class NodePoints(_ListView, Sequence):
    """
    The `nodes` of a GeoGraph read from a network file: a read-only list of (latitude,
    longitude), read from the file's points instead of one Python tuple per node, then
    the nodes added since. The geograph changes it as it changes `GivenNodePoints`.
    """

    _how_to_change = _HOW_TO_CHANGE_THE_NODES
    __setitem__ = __delitem__ = __iadd__ = __imul__ = refuse_change
    append = extend = insert = remove = pop = clear = refuse_change
    sort = reverse = refuse_change

    def __init__(self, node_points):
        # The C++ kernels read the points directly. The Python loops read two views of
        # the points: one holds the latitudes, the other the longitudes. Reading a value
        # from a view is as fast as reading it from an array. It is faster than computing
        # 2 * i and 2 * i + 1 for each node.
        self._set_points(memoryview(node_points))
        self._added = []
        self._scale = get_units_per_degree(node_points)

    def _set_points(self, points: memoryview) -> None:
        self._points = points
        self._latitudes = points[0::2]
        self._longitudes = points[1::2]

    def __len__(self):
        return len(self._latitudes) + len(self._added)

    def __getitem__(self, i):
        if type(i) is int and 0 <= i < len(self._latitudes):
            return (
                self._latitudes[i] / self._scale,
                self._longitudes[i] / self._scale,
            )
        if isinstance(i, slice):
            return [self[j] for j in range(*i.indices(len(self)))]
        count, i = len(self), index(i)
        if not -count <= i < count:
            raise IndexError("node index out of range")
        j = i % count - len(self._latitudes)
        if j < 0:  # a node of the file, given from the end
            return (
                self._latitudes[j] / self._scale,
                self._longitudes[j] / self._scale,
            )
        return self._added[j]

    def _add_point(self, point: Sequence[float]) -> None:
        self._added.append(tuple(point))

    def _remove_last_point(self) -> None:
        if self._added:
            self._added.pop()
        else:
            self._set_points(self._points[:-2])

    def take(self, ids: Iterable[int]) -> list[tuple[float, float]]:
        """`[nodes[i] for i in ids]` (a route's path), without a method call per node: in one
        C loop in the C++ build when no node was added"""
        if _take_points is not None and not self._added:
            return _take_points(
                self._points, ids if type(ids) is list else list(ids)
            )
        latitudes, longitudes = self._latitudes, self._longitudes
        count, scale = len(latitudes), self._scale
        return [
            (
                (latitudes[i] / scale, longitudes[i] / scale)
                if 0 <= i < count
                else self[i]
            )
            for i in ids
        ]

    def __iter__(self):
        scale = self._scale
        for latitude, longitude in zip(self._latitudes, self._longitudes):
            yield (latitude / scale, longitude / scale)
        yield from self._added

    def __reduce__(self):
        # Copied and pickled as a list (the file's mapping can't be)
        return GivenNodePoints, (list(self),)

    def points(self) -> array | memoryview:
        """The latitude then the longitude of each node, in one array: the file's array
        (int32 in 1e-7 degree or float64 degrees) if no node was added, else a float64
        array."""
        if not self._added:
            return self._points
        scale = self._scale
        result = array("d", (value / scale for value in self._points))
        result.extend(value for node in self._added for value in node[:2])
        return result


class _GraphListView(_ListView, Sequence):
    """
    This class is the base of `NodeEdges`, `ReductionMarks` and
    `ReducedNodeChainIds`. Each of them is a view of one attribute of a C++ `Graph`
    that has one item for each node. A view behaves as a list and copies nothing
    when the attribute is read. `view[u]` asks the graph for the item of node u,
    and the graph builds it at this read. So a view shows the graph as it is now.

    A read of `view[u]` first builds a reduction that an edit or `reset_cache()`
    removed, as a search does. After `remove_reduction()`, a read on
    `reduced_graph`, `reduced_inverse_graph`, `is_reduced` or
    `reduced_node_chain_ids` raises `ValueError`.

    The pure-Python `Graph` stores these attributes as lists, and returns the
    lists themselves.
    """

    def __init__(self, graph, attribute_id: int):
        # `attribute_id` names the attribute for the method `_read_item` of the
        # C++ `Graph`. Only the C++ binding gives its values.
        self._graph = graph
        self._attribute_id = attribute_id
        # These three attributes hold the last item that the view built. They
        # hold its node id, the item, and the count `_change_count` of the graph
        # at that read.
        self._last_node_id = self._last_item = self._last_change_count = None

    def __len__(self):
        return self._graph.size()

    def __getitem__(self, node_id):
        if isinstance(node_id, slice):
            return [self[i] for i in range(*node_id.indices(len(self)))]
        graph = self._graph
        if (
            node_id != self._last_node_id
            or graph._change_count != self._last_change_count
        ):
            self._last_item = graph._read_item(self._attribute_id, node_id)
            # The view reads the count after the item, because a read of the
            # item can build a reduction.
            self._last_node_id, self._last_change_count = (
                node_id,
                graph._change_count,
            )
        return self._last_item

    def __reduce__(self):
        # A copy and a pickle hold the items as a list.
        return list, (list(self),)


class NodeEdges(_GraphListView):
    """
    This class gives the edges of each node of a C++ `Graph`. Item u is a dict
    {node id: weight}. Six attributes of the graph return an object of this class:

    | Attribute | Item of node u |
    |---|---|
    | `graph`, `inverse_graph` | The edges from u (to u) |
    | `search_graph`, `search_inverse_graph` | The same, in the reduced graph after `create_reduction()` |
    | `reduced_graph`, `reduced_inverse_graph` | The edges of u in the reduced graph |

    A read of one of these attributes copies no edge. `view[u]` reads the edges of
    node u from the arrays of the graph, and builds their dict at this read.
    Example: the graph has the edges 0 -> 1 (5), 0 -> 2 (1), 2 -> 0 (1) and 2 -> 3 (2).
    `graph.graph[2]` reads the two edges of node 2 and returns the dict
    `{0: 1.0, 3: 2.0}`.

    The object shows the graph as it is now. A caller reads `rows = graph.graph`,
    then calls `graph.add_edge(2, 3, 9)`. `rows[2]` is then `{0: 1.0, 3: 9.0}`.

    The object keeps the last dict that it built. Two reads of the same node, one
    after the other, return the same dict, until the graph changes. So a loop that
    reads `rows[u][v]` for each edge of u builds the dict of u once. A caller does
    not write into this dict. A write into this dict does not change the graph, so
    no search reads it. But the next read of the same node can return the changed
    dict.

    On a level that searches its routes to the boundary, the dict of a reduced node
    comes from a search inside its chain. Such a dict has no route of infinite
    weight. The search inside the chain adds the weights of the edges in another
    order than the build of the stored routes. So a weight of this dict can differ
    in its last digits from the weight of a stored route.
    """


class ReductionMarks(_GraphListView):
    """
    This class gives the marks of the reduction of a C++ `Graph`: its attribute
    `is_reduced`. A reduction rule marks the nodes that the reduction hides. Item u
    is True for a reduced node and False for a kept node. Example:
    `graph.is_reduced[5]` is True when the reduction hides node 5, and
    `sum(graph.is_reduced)` is the count of the reduced nodes.
    """


class ReducedNodeChainIds(_GraphListView):
    """
    This class gives the chain of each reduced node of a C++ `Graph`: its attribute
    `reduced_node_chain_ids`. Item u is the id of the chain of a reduced node, and
    None for a kept node.
    """
