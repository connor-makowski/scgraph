"""
Pure-Python version of the C++ `select_edges` and `flag_edges_between_flagged_nodes`, with
the same results. `scgraph/cpp/src/edge_selection.hpp` describes them. Read it first.

`select_edges` has the same steps, checks and messages as in C++. Its step 1 lists the kept
nodes with `itertools.compress`, which is faster than a Python loop.

`flag_edges_between_flagged_nodes` differs from the C++ version in two ways:

- It visits the edges with `map`, because a Python loop over each edge is slower.
- It makes fewer checks of a damaged file.
"""

from array import array
from itertools import chain, compress, islice, repeat
from operator import eq, sub

# The highest value of an int32, the type of `node_first_edge_ids` in a network file
INT32_MAX = 2**31 - 1


def select_edges(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    is_node_kept: bytes | array | memoryview,
    is_edge_kept: bytes | array | memoryview | None = None,
    labels: array | memoryview | None = None,
    edge_first_shape_point_ids: array | memoryview | None = None,
    edge_has_reversed_shape: array | memoryview | None = None,
) -> tuple:
    """
    Select the flagged nodes of a network, and the edges between them.

    A "position" is the rank of a node, of an edge or of a shape point in the arrays of
    the network. A "run" (first, last) is the range of positions from first to last - 1.

    Args:
        node_first_edge_ids: The edges of node u are at the positions node_first_edge_ids[u] to
            node_first_edge_ids[u + 1] - 1 (int32).
        edge_destination_node_ids: The destination id of each edge, as the position of a node (int32).
        is_node_kept: One byte for each node: 1 when the part keeps the node.
        is_edge_kept: One byte for each edge: 0 drops the edge. None drops no edge.
        labels: The number of the strongly connected component of each node (int32).
            An edge between two labels is dropped. None drops no edge.
        edge_first_shape_point_ids: The shape of edge a is the shape points at the positions
            edge_first_shape_point_ids[a] to edge_first_shape_point_ids[a + 1] - 1 (int32). None for a network
            without edge shapes.
        edge_has_reversed_shape: One byte for each edge: 1 for an edge that reads the
            shape of its reverse edge backwards. None for a network without such edges.

    Returns:
        A tuple (node_first_edge_ids, edge_destination_node_ids, edge_first_shape_point_ids, node_runs, edge_runs,
        shape_point_runs, edges_with_dropped_reverse_edge). The first three are the arrays of the part, where a
        position counts only the kept nodes, edges and shape points. `edge_first_shape_point_ids`
        is None without edge shapes. The next three are lists of runs: the positions
        in the network of the kept nodes, of the kept edges and of their shape points.
        The last one lists each kept edge with a reversed shape whose reverse edge the
        part drops, as (its position in the part, the position of its reverse edge in
        the network).

    Raises:
        ValueError: If a value of the arrays cannot be used as a position, or if
            an array does not have one value for each node or each edge.
    """
    node_count, edge_count = len(node_first_edge_ids) - 1, len(
        edge_destination_node_ids
    )
    if (
        node_count < 0
        or len(is_node_kept) != node_count
        or (labels is not None and len(labels) != node_count)
    ):
        raise ValueError("one flag and one label per node expected")
    if (is_edge_kept is not None and len(is_edge_kept) != edge_count) or (
        edge_has_reversed_shape is not None
        and len(edge_has_reversed_shape) != edge_count
    ):
        raise ValueError("one flag per edge expected")
    if (
        edge_first_shape_point_ids is not None
        and len(edge_first_shape_point_ids) != edge_count + 1
    ):
        raise ValueError("invalid edge_first_shape_point_ids")

    # 1. Give their positions to the kept nodes
    kept_node_ids = list(compress(range(node_count), is_node_kept))
    new_node_ids = array("i", [-1]) * node_count
    node_runs = []
    for new_node_id, node in enumerate(kept_node_ids):
        # Step 2 uses the first edge ids of this node as positions in `edge_destination_node_ids`
        if (
            not 0
            <= node_first_edge_ids[node]
            <= node_first_edge_ids[node + 1]
            <= edge_count
        ):
            raise ValueError("invalid node_first_edge_ids")
        new_node_ids[node] = new_node_id
        _add_run(node_runs, node, node + 1)

    # 2. Visit the edges of each kept node
    new_node_first_edge_ids, new_edge_destination_node_ids = array(
        "i", [0]
    ), array("i")
    new_edge_first_shape_point_ids = (
        None if edge_first_shape_point_ids is None else array("i", [0])
    )
    edge_runs, shape_point_runs, edges_with_dropped_reverse_edge = [], [], []
    kept_shape_points = 0
    for node in kept_node_ids:
        for edge in range(
            node_first_edge_ids[node], node_first_edge_ids[node + 1]
        ):
            destination_id = edge_destination_node_ids[edge]
            if not 0 <= destination_id < node_count:
                raise ValueError("edge to a missing node")
            if (
                new_node_ids[destination_id] < 0
                or (is_edge_kept is not None and not is_edge_kept[edge])
                or (
                    labels is not None
                    and labels[node] != labels[destination_id]
                )
            ):
                continue
            # Only the flag of the reverse edge can drop it: its two ends are the ends
            # of the edge
            if (
                is_edge_kept is not None
                and edge_has_reversed_shape is not None
                and edge_has_reversed_shape[edge]
            ):
                reverse_edge = next(
                    (
                        reverse_edge
                        for reverse_edge in range(
                            node_first_edge_ids[destination_id],
                            node_first_edge_ids[destination_id + 1],
                        )
                        if edge_destination_node_ids[reverse_edge] == node
                    ),
                    None,
                )
                if reverse_edge is not None and not is_edge_kept[reverse_edge]:
                    edges_with_dropped_reverse_edge.append(
                        (len(new_edge_destination_node_ids), reverse_edge)
                    )
            new_edge_destination_node_ids.append(new_node_ids[destination_id])
            _add_run(edge_runs, edge, edge + 1)
            if edge_first_shape_point_ids is None:
                continue
            first_point, last_point = (
                edge_first_shape_point_ids[edge],
                edge_first_shape_point_ids[edge + 1],
            )
            if (
                not 0
                <= first_point
                <= last_point
                <= edge_first_shape_point_ids[-1]
            ):
                raise ValueError("invalid edge_first_shape_point_ids")
            _add_run(shape_point_runs, first_point, last_point)
            kept_shape_points += last_point - first_point
            # A damaged file can count a shape point twice in `edge_first_shape_point_ids`
            if kept_shape_points > INT32_MAX:
                raise ValueError("invalid edge_first_shape_point_ids")
            new_edge_first_shape_point_ids.append(kept_shape_points)
        new_node_first_edge_ids.append(len(new_edge_destination_node_ids))
    return (
        new_node_first_edge_ids,
        new_edge_destination_node_ids,
        new_edge_first_shape_point_ids,
        node_runs,
        edge_runs,
        shape_point_runs,
        edges_with_dropped_reverse_edge,
    )


def flag_edges_between_flagged_nodes(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    is_node_flagged: bytes | bytearray | memoryview,
    labels: array | memoryview | None = None,
) -> bytes:
    """
    Find the edges that stay inside a set of nodes, such as the edges between two road
    nodes. The caller gives the byte 1 to each node of the set: this node is "flagged".

    Example: the street 0 - 1 - 2 has the edges 0 -> 1, 1 -> 0, 1 -> 2 and 2 -> 1. With
    `is_node_flagged = bytes([1, 1, 0])`, the result is `bytes([1, 1, 0, 0])`: the node 2
    is not flagged, so its two edges get 0.

    Args:
        node_first_edge_ids, edge_destination_node_ids: As in `select_edges`.
        is_node_flagged: One byte for each node: 1 for a flagged node, 0 for another one.
        labels: The number of the strongly connected component of each node (int32). The
            two ends of an edge must then also have the same label. With None, the
            function does not read the components.

    Returns:
        One byte for each edge: 1 when its origin and its destination are flagged and
        have the same label, 0 otherwise.

    Raises:
        ValueError: If an array does not have one value for each node.
        IndexError: If the network does not have the destination of an edge.
    """
    node_count = len(node_first_edge_ids) - 1
    if len(is_node_flagged) != node_count or (
        labels is not None and len(labels) != node_count
    ):
        raise ValueError("one flag and one label per node expected")
    if min(edge_destination_node_ids, default=0) < 0:
        raise IndexError("destination id out of range")

    if labels is None:
        # The flagged nodes often follow each other in a long "run". For example, all the
        # road nodes of a network have consecutive ids. The edges are stored by origin, so
        # the edges that leave the nodes of a run are also consecutive: one slice holds
        # them. Their origin is flagged, so only their destination needs a test.
        # `first_node_id` is the first node of the run. `end_node_id` is the node after
        # its last one.
        is_flagged = bytes(is_node_flagged)
        is_edge_flagged = bytearray(len(edge_destination_node_ids))
        end_node_id = 0
        while (first_node_id := is_flagged.find(1, end_node_id)) >= 0:
            end_node_id = is_flagged.find(0, first_node_id)
            end_node_id = node_count if end_node_id < 0 else end_node_id
            edges_of_run = slice(
                node_first_edge_ids[first_node_id],
                node_first_edge_ids[end_node_id],
            )
            is_edge_flagged[edges_of_run] = map(
                is_flagged.__getitem__, edge_destination_node_ids[edges_of_run]
            )
        return bytes(is_edge_flagged)
    # One comparison for each edge must test both the labels and the flags. So a node that
    # is not flagged gets a false label: -1 as an origin and -2 as a destination. The real
    # labels are 0 or more. Then the two ends of an edge have the same label only when both
    # nodes are flagged and are in one component.
    label_of_each_origin, label_of_each_destination = (
        [
            label if is_flagged else unflagged_label
            for label, is_flagged in zip(labels, is_node_flagged)
        ]
        for unflagged_label in (-1, -2)
    )
    edge_count_of_each_node = map(
        sub, islice(node_first_edge_ids, 1, None), node_first_edge_ids
    )
    return bytes(
        map(
            eq,
            chain.from_iterable(
                map(repeat, label_of_each_origin, edge_count_of_each_node)
            ),
            map(
                label_of_each_destination.__getitem__, edge_destination_node_ids
            ),
        )
    )


def _add_run(runs, first, last):
    # Adds the positions first to last - 1 to `runs`. They extend the last run when
    # they start where it ends.
    if first == last:
        return
    if runs and runs[-1][1] == first:
        runs[-1] = (runs[-1][0], last)
    else:
        runs.append((first, last))
