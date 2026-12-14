"""The class of each edge of a GeoGraph, found by the two nodes of the edge.

This module is internal. Each `GeoGraph` has one `EdgeClasses`.

WORDS

- A "class" is the category of an edge, such as `motorway`. `class_table` holds one
  row `{"name", "edge_mode"}` for each class.
- A "class id" is the position of a class in `class_table`. The class id 255 means
  "no class", so a geograph holds 255 classes at most.
- An "edge id" is the position of an edge in the arrays of a graph. The node `u`
  has the edges of ids `node_first_edge_ids[u]` to `node_first_edge_ids[u + 1] - 1`,
  and `edge_destination_node_ids[edge_id]` is the node that the edge goes to.

WHAT IT HOLDS

- The "loaded edges": the edges that a loader or the constructor gave, as the two
  arrays above, with `edge_class_ids`: the class id of each of them. Only the
  removal of a node changes these three arrays: it removes the edges of the node.
- The "added edges": a dict `{(origin id, destination id): class id}` of the
  edges that an `add_` method of the geograph added.

THE IDEA: AN EDGE IS FOUND BY ITS TWO NODES

An edit of the graph changes the id of an edge, but never the ids of its two
nodes. So `find_class` takes the two nodes of an edge. It looks in the added
edges, then in the loaded edges. An edge that is in neither has no class.

A network file and the kernel of the weights per km need one array: the class id
of each edge of the graph as it is now. `list_edge_class_ids` computes it node by
node. A node that still has exactly its loaded edges copies their class ids. For
another node, each edge is found by its two nodes, as in `find_class`.

EXAMPLE

A loader reads three nodes, with the edges 0 -> 1, 0 -> 2 and 2 -> 0:

    class_table          = [motorway, primary]    the class ids 0 and 1
    node_first_edge_ids  = [0, 2, 2, 3]
    edge_destination_node_ids = [1, 2, 0]
    edge_class_ids       = [1, 1, 0]

`find_class(2, 0)` gives the row of `motorway`: the edge 2 -> 0 has the edge id 2,
and its class id is 0.

Then the edge 0 -> 2 is removed, `add_edge` adds 1 -> 2 as a `motorway`, and the
caller adds 1 -> 0 on `graph_object` directly. The loaded edges stay as they are,
and the added edges are `{(1, 2): 0}`:

    find_class(0, 1) gives the row of primary     a loaded edge
    find_class(1, 2) gives the row of motorway    an added edge
    find_class(1, 0) gives the row of no class    not loaded, not added

The graph now has `edge_destination_node_ids = [1, 2, 0, 0]`, and `list_edge_class_ids`
gives `[1, 0, 255, 0]`. The node 2 still has its loaded edge, and copies its class
id. The nodes 0 and 1 changed, so each of their edges is found by its two nodes.
"""

from array import array
from collections.abc import Iterable

from scgraph.network_model.network_file import NO_CLASS_ID

# The classes of a network, in the order of their ids: one row `{"name",
# "edge_mode"}` for each class (the docstring of `scgraph.pipelines`, *The classes*)
CLASS_TABLE = [
    # Roads: the `highway` value of the way, or the `route` value of a vehicle ferry
    {"name": "motorway", "edge_mode": "road"},
    {"name": "motorway_link", "edge_mode": "road"},
    {"name": "trunk", "edge_mode": "road"},
    {"name": "trunk_link", "edge_mode": "road"},
    {"name": "primary", "edge_mode": "road"},
    {"name": "primary_link", "edge_mode": "road"},
    {"name": "ferry", "edge_mode": "road"},
    {"name": "shuttle_train", "edge_mode": "road"},
    {"name": "road_connector", "edge_mode": "road"},
    # A high-speed line is `rail_highspeed`. Another line takes its class from its
    # `usage` value.
    {"name": "rail_highspeed", "edge_mode": "rail"},
    {"name": "rail_main", "edge_mode": "rail"},
    {"name": "rail_branch", "edge_mode": "rail"},
    {"name": "rail_other", "edge_mode": "rail"},
    {"name": "rail_connector", "edge_mode": "rail"},
    # Sea lanes: `open_sea` outside a passage, then the passages of the source
    {"name": "open_sea", "edge_mode": "sea"},
    {"name": "babelmandeb", "edge_mode": "sea"},
    {"name": "bering", "edge_mode": "sea"},
    {"name": "corinth", "edge_mode": "sea"},
    {"name": "dover", "edge_mode": "sea"},
    {"name": "gibraltar", "edge_mode": "sea"},
    {"name": "kiel", "edge_mode": "sea"},
    {"name": "magellan", "edge_mode": "sea"},
    {"name": "malacca", "edge_mode": "sea"},
    {"name": "panama", "edge_mode": "sea"},
    {"name": "suez", "edge_mode": "sea"},
    {"name": "sea_connector", "edge_mode": "sea"},
    {"name": "flight", "edge_mode": "air"},
]
# The classes whose edges climb nothing, as the edge modes `sea` and `air`: a
# vehicle ferry floats above the sea floor that the elevation tiles give
CLASSES_WITHOUT_ELEVATION = frozenset({"ferry"})
# The classes whose edges take the elevations of their two ends only. A connector is
# a straight line that a pipeline draws between a hub and a road or a railway.
CLASSES_READ_AT_TWO_ENDS = frozenset({"road_connector", "rail_connector"})
# The id of each class: the value that `edge_class_ids` holds for an edge of the class
CLASS_IDS = {row["name"]: class_id for class_id, row in enumerate(CLASS_TABLE)}


def find_class_ids_without_elevation(class_rows: list[dict]) -> set[int]:
    """Return the ids of the classes whose edges get 0 gain and 0 loss: a class of
    the edge mode `sea` or `air`, and each class of `CLASSES_WITHOUT_ELEVATION`.

    Args:
        class_rows: The classes, as rows `{"name": ..., "edge_mode": ...}`. The id
            of a class is the position of its row.
    """
    return {
        class_id
        for class_id, row in enumerate(class_rows)
        if row["edge_mode"] in ("sea", "air")
        or row["name"] in CLASSES_WITHOUT_ELEVATION
    }


def find_class_ids_read_at_two_ends(class_rows: list[dict]) -> set[int]:
    """Return the ids of the classes of `CLASSES_READ_AT_TWO_ENDS`: their edges take
    the elevations of their two ends only."""
    names = CLASSES_READ_AT_TWO_ENDS
    return {i for i, row in enumerate(class_rows) if row["name"] in names}


# What `find_class` gives for an edge without a class
_NO_CLASS_ROW = {"name": None, "edge_mode": None}


def find_edge_id(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    origin_id: int,
    destination_id: int,
) -> int | None:
    """Return the id of the edge from one node to another: its position in
    `edge_destination_node_ids`. Return None without such an edge or such an origin.
    """
    if not 0 <= origin_id < len(node_first_edge_ids) - 1:
        return None
    for edge_id in range(
        node_first_edge_ids[origin_id], node_first_edge_ids[origin_id + 1]
    ):
        if edge_destination_node_ids[edge_id] == destination_id:
            return edge_id
    return None


def _check_class_count(class_count: int) -> None:
    # A class id is one byte, and NO_CLASS_ID is the id of no class.
    if class_count > NO_CLASS_ID:
        raise ValueError(
            f"A geograph holds {NO_CLASS_ID} classes at most: got {class_count}"
        )


def _list_class_names(class_table: Iterable[dict]) -> list[str | None]:
    return [class_row["name"] for class_row in class_table]


class EdgeClasses:
    """The class of each edge of one geograph (see the module docstring)."""

    def __init__(
        self,
        class_table: Iterable[dict] = (),
        node_first_edge_ids: array | memoryview | None = None,
        edge_destination_node_ids: array | memoryview | None = None,
        edge_class_ids: array | memoryview | None = None,
    ) -> None:
        """
        Args:
            class_table: The row `{"name", "edge_mode"}` of each class that a loader
                read. Empty for a geograph without classes.
            node_first_edge_ids: The id of the first loaded edge of each node, then
                the count of the loaded edges. None for a geograph without classes.
            edge_destination_node_ids: The destination of each loaded edge, or None.
            edge_class_ids: The class id of each loaded edge (uint8), 255 for an
                edge without a class. The three arrays are kept without a copy.

        Raises:
            ValueError: `class_table` has more than 255 rows.
        """
        self.class_table = [dict(class_row) for class_row in class_table]
        _check_class_count(len(self.class_table))
        if node_first_edge_ids is None:
            # A geograph without classes has no loaded edge.
            node_first_edge_ids, edge_destination_node_ids = array(
                "i", [0]
            ), array("i")
            edge_class_ids = array("B")
        (
            self._loaded_node_first_edge_ids,
            self._loaded_edge_destination_node_ids,
        ) = (
            node_first_edge_ids,
            edge_destination_node_ids,
        )
        self._loaded_edge_class_ids = edge_class_ids
        # The class id of each added edge, by (origin id, destination id)
        self._class_ids_of_added_edges = {}

    @classmethod
    def build_from_class_names(
        cls,
        class_table: list[dict] | None,
        edge_classes: list[dict[int, str]] | None,
        node_first_edge_ids: array | memoryview,
        edge_destination_node_ids: array | memoryview,
    ) -> "EdgeClasses":
        """Return the `EdgeClasses` of a geograph whose constructor received the class
        of each edge as a name. The edges of the graph become the loaded edges.

        Args:
            class_table: The argument `class_table` of `GeoGraph`: the row
                `{"name", "edge_mode"}` of each class.
            edge_classes: The argument `edge_classes` of `GeoGraph`: for each
                node, a dict from the destination of an edge of this node to the
                name of the class of the edge. An edge that is not in its dict has no
                class. None gives a class to no edge.
            node_first_edge_ids: The id of the first edge of each node of the graph,
                then the count of its edges.
            edge_destination_node_ids: The destination of each edge.

        Raises:
            ValueError: `class_table` is None, has more than 255 rows, or has a row
                without a name or without an edge mode. `edge_classes` does not
                have one dict for each node, or names a destination that is no
                edge of the graph, or a class that is not in `class_table`.
        """
        if class_table is None:
            raise ValueError(
                "edge_classes needs class_table: the row {'name': ..., 'edge_mode': "
                "...} of each class"
            )
        for class_row in class_table:
            if not (
                isinstance(class_row, dict)
                and isinstance(class_row.get("name"), str)
                and "edge_mode" in class_row
            ):
                raise ValueError(
                    "class_table must give each class as a row {'name': ..., "
                    f"'edge_mode': ...}}, with a string as name: got {class_row!r}"
                )
        node_count = len(node_first_edge_ids) - 1
        if edge_classes is None:
            edge_classes = [{}] * node_count
        if len(edge_classes) != node_count:
            raise ValueError(
                "edge_classes must give one dict for each node: got "
                f"{len(edge_classes)} dicts for {node_count} nodes"
            )
        class_names = _list_class_names(class_table)
        edge_class_ids = array("B")
        for origin_id, class_names_of_origin in enumerate(edge_classes):
            destination_ids = edge_destination_node_ids[
                node_first_edge_ids[origin_id] : node_first_edge_ids[
                    origin_id + 1
                ]
            ]
            for destination_id in class_names_of_origin:
                if destination_id not in destination_ids:
                    raise ValueError(
                        f"edge_classes gives a class to the edge from node "
                        f"{origin_id} to node {destination_id}, which is no "
                        "edge of the graph"
                    )
            for destination_id in destination_ids:
                class_name = class_names_of_origin.get(destination_id)
                if class_name is None:
                    edge_class_ids.append(NO_CLASS_ID)
                elif class_name in class_names:
                    edge_class_ids.append(class_names.index(class_name))
                else:
                    raise ValueError(
                        f"edge_classes gives the class {class_name!r} to the "
                        f"edge from node {origin_id} to node {destination_id}"
                        ": class_table has no row with this name"
                    )
        # The loaded edges are copies: the graph may change its own arrays at
        # an edit.
        return cls(
            class_table,
            array("i", node_first_edge_ids),
            array("i", edge_destination_node_ids),
            edge_class_ids,
        )

    def find_class(self, origin_id: int, destination_id: int) -> dict:
        """Return the row `{"name", "edge_mode"}` of the class of the edge from one
        node to another. Both values are None for an edge without a class."""
        class_id = self._find_class_id(origin_id, destination_id)
        return (
            _NO_CLASS_ROW
            if class_id == NO_CLASS_ID
            else self.class_table[class_id]
        )

    def _find_class_id(self, origin_id: int, destination_id: int) -> int:
        # Return the class id of the edge from one node to another: of the added
        # edge of these nodes, else of their loaded edge, else NO_CLASS_ID.
        edge = (origin_id, destination_id)
        if edge in self._class_ids_of_added_edges:
            return self._class_ids_of_added_edges[edge]
        edge_id = find_edge_id(
            self._loaded_node_first_edge_ids,
            self._loaded_edge_destination_node_ids,
            origin_id,
            destination_id,
        )
        if edge_id is None:
            return NO_CLASS_ID
        return self._loaded_edge_class_ids[edge_id]

    def list_edge_class_ids(
        self,
        node_first_edge_ids: array | memoryview,
        edge_destination_node_ids: array | memoryview,
    ) -> array | memoryview | None:
        """Return the class id of each edge of a graph, as a network file stores
        it.

        Args:
            node_first_edge_ids: The id of the first edge of each node of the graph,
                then the count of its edges.
            edge_destination_node_ids: The destination of each edge.

        Returns:
            An array with the class id of each edge at the id of the edge (uint8),
            255 for an edge without a class. None for a geograph without classes.
        """
        if not self.class_table:
            return None
        edge_class_ids = array("B")
        # A slice of a memoryview makes no copy, and two slices compare by their
        # values, in C.
        edge_destination_node_ids = memoryview(edge_destination_node_ids)
        loaded_node_first_edge_ids = self._loaded_node_first_edge_ids
        loaded_edge_destination_node_ids = memoryview(
            self._loaded_edge_destination_node_ids
        )
        loaded_node_count = len(loaded_node_first_edge_ids) - 1
        origins_of_added_edges = {
            origin_id for origin_id, _ in self._class_ids_of_added_edges
        }
        for origin_id in range(len(node_first_edge_ids) - 1):
            destination_ids = edge_destination_node_ids[
                node_first_edge_ids[origin_id] : node_first_edge_ids[
                    origin_id + 1
                ]
            ]
            # A node after the last loaded node has no loaded edge.
            first_loaded_edge_id = last_loaded_edge_id = 0
            if origin_id < loaded_node_count:
                first_loaded_edge_id = loaded_node_first_edge_ids[origin_id]
                last_loaded_edge_id = loaded_node_first_edge_ids[origin_id + 1]
            loaded_edges = slice(first_loaded_edge_id, last_loaded_edge_id)
            # Most nodes have their loaded edges, in the same order. They take
            # the class ids of these edges, so that an edit of a few nodes of a
            # large graph does not read each edge in Python.
            if (
                origin_id not in origins_of_added_edges
                and destination_ids
                == loaded_edge_destination_node_ids[loaded_edges]
            ):
                edge_class_ids.frombytes(
                    self._loaded_edge_class_ids[loaded_edges]
                )
            else:
                for destination_id in destination_ids:
                    edge_class_ids.append(
                        self._find_class_id(origin_id, destination_id)
                    )
        return edge_class_ids

    def check_class(self, edge_class: str | None) -> None:
        """Check the class that a caller names.

        Raises:
            ValueError: `edge_class` is not None and not the name of a class.
        """
        if edge_class is None:
            return
        class_names = _list_class_names(self.class_table)
        if edge_class not in class_names:
            raise ValueError(
                f"Unknown class {edge_class!r}: the classes of this geograph are "
                f"{class_names}"
            )

    def set_class(
        self, edges: Iterable[tuple[int, int]], edge_class: str | None
    ) -> None:
        """Store the class that an `add_` method gives to its new edges, each one an
        (origin id, destination id). `edge_class` is the name of a class, or None
        for no class. It replaces the class of a loaded edge of the same nodes.
        """
        class_id = NO_CLASS_ID
        if edge_class is not None:
            class_id = _list_class_names(self.class_table).index(edge_class)
        self._class_ids_of_added_edges.update(dict.fromkeys(edges, class_id))

    def forget_added_edges(self, edges: Iterable[tuple[int, int]]) -> None:
        """Remove the class of the added edges that the graph no longer has, each
        one an (origin id, destination id)."""
        for edge in edges:
            self._class_ids_of_added_edges.pop(edge, None)

    def forget_node(self, node_id: int) -> None:
        """Forget the class of each edge from or to the last node, which the graph
        removed. A node that the graph adds later gets the same id, and none of
        these classes."""
        self._class_ids_of_added_edges = {
            edge: class_id
            for edge, class_id in self._class_ids_of_added_edges.items()
            if node_id not in edge
        }
        if node_id >= len(self._loaded_node_first_edge_ids) - 1:
            # A loaded edge goes from a loaded node to a loaded node.
            return
        node_first_edge_ids, edge_destination_node_ids, edge_class_ids = (
            array("i", [0]),
            array("i"),
            array("B"),
        )
        for origin_id in range(node_id):
            for edge_id in range(
                self._loaded_node_first_edge_ids[origin_id],
                self._loaded_node_first_edge_ids[origin_id + 1],
            ):
                if self._loaded_edge_destination_node_ids[edge_id] != node_id:
                    edge_destination_node_ids.append(
                        self._loaded_edge_destination_node_ids[edge_id]
                    )
                    edge_class_ids.append(self._loaded_edge_class_ids[edge_id])
            node_first_edge_ids.append(len(edge_destination_node_ids))
        (
            self._loaded_node_first_edge_ids,
            self._loaded_edge_destination_node_ids,
        ) = (node_first_edge_ids, edge_destination_node_ids)
        self._loaded_edge_class_ids = edge_class_ids

    def merge(self, other: "EdgeClasses", first_node_id: int) -> None:
        """Take the classes of the edges of another geograph, for a merge. A class
        of the other geograph is added to `class_table`, unless a class has its name.
        The loaded edges of the other geograph follow the loaded edges of this
        geograph. Its added edges are added to the added edges of this geograph.

        Args:
            other: The `EdgeClasses` of the other geograph.
            first_node_id: The id that the node 0 of the other geograph gets in the
                merged graph. Each next node gets the next id.

        Raises:
            ValueError: The two geographs have more than 255 classes together. This
                geograph is not changed.
        """
        if not other.class_table:
            return
        class_names = _list_class_names(self.class_table)
        class_table = self.class_table + [
            dict(class_row)
            for class_row in other.class_table
            if class_row["name"] not in class_names
        ]
        _check_class_count(len(class_table))
        # The class id in the merged classes of each class id of the other
        # geograph. The id of no class stays the id of no class.
        merged_class_names = _list_class_names(class_table)
        merged_class_ids = bytes(
            merged_class_names.index(class_row["name"])
            for class_row in other.class_table
        ).ljust(NO_CLASS_ID, b"\0") + bytes([NO_CLASS_ID])
        # The loaded edges of the other geograph start at the node
        # `first_node_id`. A node of this geograph without loaded edges, such as
        # an added node, has none in the new arrays.
        node_first_edge_ids = array(
            "i", self._loaded_node_first_edge_ids[: first_node_id + 1]
        )
        edge_count = node_first_edge_ids[-1]
        node_first_edge_ids.extend(
            [edge_count] * (first_node_id + 1 - len(node_first_edge_ids))
        )
        node_first_edge_ids.extend(
            edge_count + other_offset
            for other_offset in other._loaded_node_first_edge_ids[1:]
        )
        edge_destination_node_ids = array(
            "i", self._loaded_edge_destination_node_ids[:edge_count]
        )
        edge_destination_node_ids.extend(
            first_node_id + destination_id
            for destination_id in other._loaded_edge_destination_node_ids
        )
        edge_class_ids = array("B")
        edge_class_ids.frombytes(self._loaded_edge_class_ids[:edge_count])
        edge_class_ids.frombytes(
            bytes(other._loaded_edge_class_ids).translate(merged_class_ids)
        )
        self.class_table = class_table
        (
            self._loaded_node_first_edge_ids,
            self._loaded_edge_destination_node_ids,
        ) = (
            node_first_edge_ids,
            edge_destination_node_ids,
        )
        self._loaded_edge_class_ids = edge_class_ids
        for edge, class_id in other._class_ids_of_added_edges.items():
            origin_id, destination_id = edge
            self._class_ids_of_added_edges[
                (first_node_id + origin_id, first_node_id + destination_id)
            ] = merged_class_ids[class_id]
