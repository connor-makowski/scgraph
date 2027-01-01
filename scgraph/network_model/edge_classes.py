"""The class, the travel profile access and the speed limit of each edge of a
GeoGraph, found by the two nodes of the edge.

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
  arrays above, with `edge_class_ids`: the class id of each of them. A network with
  travel profiles also gives `edge_travel_profile_access`: the travel profiles that
  may take each of them (`scgraph.network_model.travel_profile_access`). A network
  with speed limits also gives `edge_speed_limits_in_hundredths_of_km_per_hour`: the speed
  limit of each of them. 5000 is 50 km/h, and 0 is an edge with no known speed limit.
  Only the removal of a node changes these arrays: it removes the edges of the node.
- The "added edges": a dict `{(origin id, destination id): class id}` of the
  edges that an `add_` method of the geograph added. Every travel profile may take
  an added edge. An added edge has no known speed limit, because no `add_` method takes
  one.

THE IDEA: AN EDGE IS FOUND BY ITS TWO NODES

An edit of the graph changes the id of an edge, but never the ids of its two
nodes. So `find_class` takes the two nodes of an edge. It looks in the added
edges, then in the loaded edges. An edge that is in neither has no class.

A network file and the kernel of the weights per km need one array: the class id
of each edge of the graph as it is now. `list_values_of_edges` computes it node by
node. A node that still has exactly its loaded edges copies their class ids. For
another node, each edge is found by its two nodes, as in `find_class`. The same method
computes the travel profile access and the speed limit of each edge.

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

The graph now has `edge_destination_node_ids = [1, 2, 0, 0]`, and
`list_values_of_edges("edge_class_ids", ...)` gives `[1, 0, 255, 0]`. The node 2
still has its loaded edge, and copies its class id. The nodes 0 and 1 changed, so
each of their edges is found by its two nodes.
"""

from array import array
from collections.abc import Iterable, Sequence

from scgraph.infrastructure.read_only_values import (
    ReadOnlyDict,
    build_read_only_table,
)
from scgraph.network_model.network_file import (
    DTYPES,
    NO_CLASS_ID,
    check_class_count,
    get_array_format,
)

# The classes that scgraph knows, each with its edge mode: one row `{"name",
# "edge_mode"}` for each class (the docstring of `scgraph.pipelines`, *The classes*).
# A reader builds the class table of its network from the classes that it met
# (`build_class_table`).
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
# The classes of the edges that carry vehicles between two road nodes: the ferries, and
# the shuttle trains as in the Channel Tunnel
FERRIES = ("ferry", "shuttle_train")
# The id of each class: the value that `edge_class_ids` holds for an edge of the class
CLASS_IDS = {row["name"]: class_id for class_id, row in enumerate(CLASS_TABLE)}
# The `highway` values of a way that the OpenStreetMap wiki gives for a road or a
# path (https://wiki.openstreetmap.org/wiki/Key:highway). Each one is the name of a
# class of roads. The values `proposed` and `construction` are roads that are planned
# or being built.
HIGHWAY_VALUES = frozenset(
    """motorway motorway_link trunk trunk_link primary primary_link secondary
    secondary_link tertiary tertiary_link unclassified residential living_street
    service track road busway bus_guideway escape raceway cycleway footway
    pedestrian path steps bridleway corridor via_ferrata proposed construction""".split()
)


def build_class_table(class_names: Iterable[str]) -> list[dict]:
    """Return the class table of a network: one row `{"name", "edge_mode"}` for each
    class name, in alphabetical order.

    Every reader builds its class table with this function, so the class ids of
    every network follow one order. A class of `CLASS_TABLE` has the edge mode of
    its row there: a ferry has `road`, and a railway line `rail`. Another name of
    `HIGHWAY_VALUES` has `road`. Any other name, such as the `"river"` of a way
    filter, has None.

    Example: `["river", "residential", "rail_main"]` gives the rows of `rail_main`
    (`rail`), `residential` (`road`) and `river` (None), in this order.

    Args:
        class_names: The names of the classes, each one once.
    """
    edge_mode_of_class = {row["name"]: row["edge_mode"] for row in CLASS_TABLE}
    return [
        {
            "name": name,
            "edge_mode": edge_mode_of_class.get(
                name, "road" if name in HIGHWAY_VALUES else None
            ),
        }
        for name in sorted(class_names)
    ]


# What `find_class` gives for an edge without a class
_NO_CLASS_ROW = ReadOnlyDict(name=None, edge_mode=None)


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


def _list_class_names(class_table: Iterable[dict]) -> list[str | None]:
    return [class_row["name"] for class_row in class_table]


class EdgeClasses:
    """The class, the travel profile access and the speed limit of each edge of one
    geograph (see the module docstring)."""

    def __init__(
        self,
        class_table: Iterable[dict] = (),
        node_first_edge_ids: array | memoryview | None = None,
        edge_destination_node_ids: array | memoryview | None = None,
        edge_class_ids: array | memoryview | None = None,
        edge_travel_profile_access: array | memoryview | None = None,
        edge_speed_limits_in_hundredths_of_km_per_hour: (
            array | memoryview | None
        ) = None,
    ) -> None:
        """
        Args:
            class_table: The row `{"name", "edge_mode"}` of each class that a loader
                read. Empty for a geograph without classes.
            node_first_edge_ids: The id of the first loaded edge of each node, then
                the count of the loaded edges. None for a geograph without loaded
                classes, travel profile access or speed limits.
            edge_destination_node_ids: The destination of each loaded edge, or None.
            edge_class_ids: The class id of each loaded edge (uint8), 255 for an
                edge without a class, or None.
            edge_travel_profile_access: The travel profile access of each loaded
                edge (uint8), or None.
            edge_speed_limits_in_hundredths_of_km_per_hour: The speed limit of each loaded
                edge (uint16), such as 5000 for 50 km/h, 0 for an edge with no known
                speed limit. None for a network without speed limits. The arrays are
                kept without a copy.

        Raises:
            ValueError: `class_table` has more than 255 rows.
        """
        self.class_table = build_read_only_table(class_table)
        check_class_count(len(self.class_table))
        # The row of each class id, also of the id of an edge without a class
        self.class_rows_by_id = {
            **dict(enumerate(self.class_table)),
            NO_CLASS_ID: _NO_CLASS_ROW,
        }
        if node_first_edge_ids is None:
            # Such a geograph has no loaded edge.
            node_first_edge_ids, edge_destination_node_ids = array(
                "i", [0]
            ), array("i")
        (
            self._loaded_node_first_edge_ids,
            self._loaded_edge_destination_node_ids,
        ) = (
            node_first_edge_ids,
            edge_destination_node_ids,
        )
        # {"edge_class_ids": the class id of each loaded edge, ...}. An array that the
        # loader did not give has no key here. With an empty class table, the geograph
        # has no classes, so the class ids have no key either.
        self._values_of_loaded_edges = {
            name: values
            for name, values in (
                (
                    "edge_class_ids",
                    edge_class_ids if self.class_table else None,
                ),
                ("edge_travel_profile_access", edge_travel_profile_access),
                (
                    "edge_speed_limits_in_hundredths_of_km_per_hour",
                    edge_speed_limits_in_hundredths_of_km_per_hour,
                ),
            )
            if values is not None
        }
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
        return self.class_rows_by_id[
            self.find_value("edge_class_ids", origin_id, destination_id)
        ]

    def has_array(self, array_name: str) -> bool:
        """Return True when the loader gave the array `array_name`. For example, a
        geograph has speed limits when it has the array
        `edge_speed_limits_in_hundredths_of_km_per_hour`."""
        return array_name in self._values_of_loaded_edges

    def find_value(
        self, array_name: str, origin_id: int, destination_id: int
    ) -> int:
        """Return the value of the edge from one node to another in one of the three
        arrays of values that the constructor takes, such as `edge_class_ids`.

        The value is that of the added edge of these nodes, else that of their
        loaded edge. An added edge has the class that its `add_` method gave, and
        every travel profile. An edge without a value has the `value_without_data`
        of the array (`network_file.ArrayFormat`): 255 for no class, 255 for every
        travel profile, or 0 for no known speed limit.
        """
        edge = (origin_id, destination_id)
        value_without_data = get_array_format(array_name).value_without_data
        if edge in self._class_ids_of_added_edges:
            if array_name == "edge_class_ids":
                return self._class_ids_of_added_edges[edge]
            return value_without_data
        values = self._values_of_loaded_edges.get(array_name)
        if values is not None:
            edge_id = find_edge_id(
                self._loaded_node_first_edge_ids,
                self._loaded_edge_destination_node_ids,
                origin_id,
                destination_id,
            )
            if edge_id is not None:
                return values[edge_id]
        return value_without_data

    def list_values_of_edges(
        self,
        array_name: str,
        node_first_edge_ids: array | memoryview,
        edge_destination_node_ids: array | memoryview,
    ) -> array:
        """Return the value of each edge of a graph in one of the three arrays of values
        that the constructor takes, such as `edge_class_ids`, as a network file stores it.

        Args:
            array_name: The name of the array.
            node_first_edge_ids: The id of the first edge of each node of the graph,
                then the count of its edges.
            edge_destination_node_ids: The destination of each edge.

        Returns:
            An array with the value of each edge at the id of the edge, as
            `find_value` gives it. It has the dtype of the array in a network file.
        """
        (dtype,) = get_array_format(array_name).dtypes
        values = array(DTYPES[dtype])
        loaded_values = self._values_of_loaded_edges.get(array_name)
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
            # the values of these edges, so that an edit of a few nodes of a
            # large graph does not read each edge in Python.
            if (
                loaded_values is not None
                and origin_id not in origins_of_added_edges
                and destination_ids
                == loaded_edge_destination_node_ids[loaded_edges]
            ):
                values.frombytes(loaded_values[loaded_edges].tobytes())
            else:
                for destination_id in destination_ids:
                    values.append(
                        self.find_value(array_name, origin_id, destination_id)
                    )
        return values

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
        node_first_edge_ids = array("i", [0])
        edge_destination_node_ids = array("i")
        values_of_loaded_edges = {
            name: array(memoryview(values).format)
            for name, values in self._values_of_loaded_edges.items()
        }
        for origin_id in range(node_id):
            for edge_id in range(
                self._loaded_node_first_edge_ids[origin_id],
                self._loaded_node_first_edge_ids[origin_id + 1],
            ):
                if self._loaded_edge_destination_node_ids[edge_id] != node_id:
                    edge_destination_node_ids.append(
                        self._loaded_edge_destination_node_ids[edge_id]
                    )
                    for name, values in values_of_loaded_edges.items():
                        values.append(
                            self._values_of_loaded_edges[name][edge_id]
                        )
            node_first_edge_ids.append(len(edge_destination_node_ids))
        (
            self._loaded_node_first_edge_ids,
            self._loaded_edge_destination_node_ids,
        ) = (node_first_edge_ids, edge_destination_node_ids)
        self._values_of_loaded_edges = values_of_loaded_edges


def join_class_tables(
    class_tables: Sequence[Sequence[dict]],
) -> tuple[list[dict], list[bytes]]:
    """Return the class table of a join of networks, and the joined class id of
    each class id of each table. Rows of the same name are one class.

    Example: the tables `[motorway]` and `[ferry, motorway]` give the joined table
    `[motorway, ferry]`. The class ids of the second table become 1 and 0.

    Args:
        class_tables: The class table of each network, in the order of the join.
            A network without classes gives an empty table.

    Returns:
        `(class_table, joined_class_ids_of_each_table)`. For each table, 256
        bytes give the joined class id of each class id, for `bytes.translate`.
        The id of no class, NO_CLASS_ID, stays NO_CLASS_ID.

    Raises:
        ValueError: One name has two edge modes, or the joined table has more
            than 255 classes.
    """
    joined = {}  # the row of each class name, in the order of the first row
    for class_table in class_tables:
        for class_row in class_table:
            first_row = joined.setdefault(class_row["name"], dict(class_row))
            if first_row["edge_mode"] != class_row["edge_mode"]:
                raise ValueError(
                    f"The class {class_row['name']!r} has two edge modes: "
                    f"{first_row['edge_mode']!r} and {class_row['edge_mode']!r}"
                )
    check_class_count(len(joined))
    class_names = list(joined)
    joined_class_ids_of_each_table = [
        bytes(
            class_names.index(class_row["name"]) for class_row in class_table
        ).ljust(NO_CLASS_ID, b"\0")
        + bytes([NO_CLASS_ID])
        for class_table in class_tables
    ]
    return list(joined.values()), joined_class_ids_of_each_table
