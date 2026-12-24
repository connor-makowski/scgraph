"""The table of the node modes of a network, and the node mode id of each node.

The node mode of a node is the kind of place where the node is: road, port, and so
on. The table of the node modes has one row for each node mode: a dict with its
`name` and, if a source gave the node ids of the node mode, the name of that
`source`. The node mode id of a node is the position of its row in the table.

A `GeoGraph` holds this table in its attribute `node_mode_table`, and a network file
stores it in its header. A network with one node mode without a name has the table
of `get_default_node_mode_table`. The header of its file holds no table.

A loader of lines (`load_from_osm`, `load_from_osmnx_graph`, `load_from_geojson`)
gives every node one node mode. `build_node_mode_table_from_classes` names this
node mode by the classes of the network. The argument `node_mode` of the loader
gives another name: `check_node_mode_name` checks it before the read, and
`set_node_mode_name` writes it into the table.

This module is internal.

Example: the table `[{"name": "road"}, {"name": "port"}]` gives the node mode id 0
to a road node and 1 to a port node.
"""

from array import array
from collections.abc import Iterable, Sequence

from scgraph.infrastructure.argument_checks import check_is_not_string

# The node mode that a query point snaps to by default. A journey of a person or of
# goods starts and ends on a road. The pipelines of scgraph use this constant as
# the name of the node mode of their road nodes.
ROAD_NODE_MODE = "road"


def get_default_node_mode_table() -> list[dict]:
    """Return the table of a network with one node mode without a name:
    `[{"name": None}]`. Each call returns a new list, so a caller may change it.
    """
    return [{"name": None}]


def build_node_mode_table_from_classes(
    class_table: list[dict] | None,
) -> list[dict]:
    """Return the table of a network of one node mode, named by its classes.

    A reader of lines, such as the reader of OpenStreetMap, gives every node one
    node mode. When all the classes of the network have the same edge mode, the
    node mode takes the name of this edge mode, as in the multimodal networks. So
    `GeoGraph.join`, `select(node_modes=...)` and `snap_to_node_modes` can name
    the node mode. Otherwise, the node mode has no name.

    Example: the classes `primary` and `ferry`, both of the edge mode `road`,
    give `[{"name": "road"}]`. The classes `rail_main` and `rail_branch` give
    `[{"name": "rail"}]`. A network without classes gives `[{"name": None}]`.

    Args:
        class_table: The class table of the network, or None for a network
            without classes. Each row has its `edge_mode`.

    Returns:
        A new table of one row.
    """
    edge_modes = {row["edge_mode"] for row in class_table or ()}
    return [{"name": edge_modes.pop() if len(edge_modes) == 1 else None}]


def check_node_mode_name(node_mode: object) -> None:
    """Refuse a `node_mode` argument that cannot name a node mode.

    Example: `"rail"` and None pass. `1` raises a TypeError, and `""` raises a
    ValueError.

    Args:
        node_mode: The value of the argument `node_mode` of a loader or of
            `add_coord_node`. None is accepted: it is the node mode without a
            name, or the request that a loader names the node mode by its rule.

    Raises:
        TypeError: `node_mode` is not a string or None.
        ValueError: `node_mode` is an empty string.
    """
    if node_mode is not None and not isinstance(node_mode, str):
        raise TypeError(f"node_mode must be a str or None, not {node_mode!r}")
    if node_mode == "":
        raise ValueError(
            "node_mode must be the name of a node mode, such as 'rail', not an "
            "empty string"
        )


def check_node_mode_count(node_mode_count: int) -> None:
    """Refuse more node modes than a network holds.

    Raises:
        ValueError: `node_mode_count` is above 256. A node mode id is one byte.
    """
    if node_mode_count > 256:
        raise ValueError(
            f"A network holds at most 256 node modes: got {node_mode_count}"
        )


def check_node_mode_ids(
    node_mode_ids: array, node_count: int, node_mode_table: Sequence[dict]
) -> None:
    """Refuse node mode ids that do not fit the nodes of a geograph.

    Args:
        node_mode_ids: The node mode id of each node.
        node_count: The count of nodes of the geograph.
        node_mode_table: One row for each node mode. The id of a node mode is its
            position in this table.

    Raises:
        ValueError: `node_mode_ids` does not hold one id for each node, or an id has
            no row in `node_mode_table`.
    """
    if len(node_mode_ids) != node_count or max(node_mode_ids, default=0) >= len(
        node_mode_table
    ):
        raise ValueError(
            "node_mode_ids must give each node the position of a row of "
            "node_mode_table"
        )


def list_node_mode_names(
    node_mode_table: list[dict],
    names: Iterable[str | None] = (),
    argument: str = "node_modes",
) -> list[str | None]:
    """Return the name of each node mode of a table, and refuse a name that is not
    in the table.

    Args:
        node_mode_table: The table of the node modes.
        names: The names that an argument of the caller gives.
        argument: The name of that argument, for the message of the error.

    Returns:
        The name of each row of `node_mode_table`, in the order of the rows.

    Raises:
        TypeError: `names` is a string: a list of names is expected.
        ValueError: A name of `names` is not the name of a row of `node_mode_table`.
    """
    check_is_not_string(names, argument)
    node_mode_names = [row.get("name") for row in node_mode_table]
    unknown = [name for name in names if name not in node_mode_names]
    if unknown:
        raise ValueError(
            f"{argument} names unknown node modes {unknown}: the node modes "
            f"are {node_mode_names}"
        )
    return node_mode_names


def build_node_mode_ids(node_mode_table: list[dict]) -> array:
    """Return the node mode id of each node of a file, from the rows of its header.

    Args:
        node_mode_table: The rows of `metadata["node_modes"]` that `network_file.read`
            returns, each with its `node_count`.

    Returns:
        An array of uint8: for each node, in the order of the file, the position of its
        row in `node_mode_table`. Example: the rows `road` (2 nodes), `port` (1 node) and
        `sea` (2 nodes) give [0, 0, 1, 2, 2].
    """
    return array(
        "B",
        b"".join(
            bytes([node_mode_id]) * row["node_count"]
            for node_mode_id, row in enumerate(node_mode_table)
        ),
    )


def set_node_mode_name(
    node_mode_table: list[dict], node_mode: str | None
) -> None:
    """Write the name that a caller gave into the table of one node mode.

    A loader of lines builds a table of one row, then calls this function with
    its argument `node_mode`. The name replaces the name of the row. The other
    keys of the row stay, such as `has_turn_restrictions`.

    Example: the table `[{"name": None, "has_turn_restrictions": True}]` and the
    name `"road"` give `[{"name": "road", "has_turn_restrictions": True}]`.

    Args:
        node_mode_table: The table of one row that the loader has just built. The
            function changes it in place.
        node_mode: The name, already checked by `check_node_mode_name`. With
            None, the table does not change.
    """
    if node_mode is not None:
        (row,) = node_mode_table
        row["name"] = node_mode
