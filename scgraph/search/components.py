"""Find the strongly connected components of a graph, and choose the ones to keep.

In a strongly connected component, every node can reach every other node along the
edges. `GeoGraph.load_from_osm` and the pipelines call these functions through
`scgraph.network_assembly.assembly`.

`find_strongly_connected_components` has a C++ version
(`cpp/src/network_assembly.hpp`). The module uses it when the extension is built, and
it takes `array` or `memoryview` buffers then.
"""

from array import array
from collections.abc import Sequence
from itertools import accumulate, compress

from scgraph.infrastructure.array_checks import is_sorted_from_zero


def find_strongly_connected_components_python(
    node_first_edge_ids: Sequence[int],
    edge_destination_node_ids: Sequence[int],
    is_edge_flagged: bytes | None = None,
) -> tuple[array, array]:
    """Find the strongly connected components of a graph, with Kosaraju's algorithm.

    In a strongly connected component, every node can reach every other node along the
    edges.

    Args:
        node_first_edge_ids: For each node, the id of its first edge, and one more
            value at the end: the count of the edges (int32).
        edge_destination_node_ids: The destination id of each edge (int32).
        is_edge_flagged: One byte for each edge: 1 for an edge that the search may
            follow, 0 for an edge that it ignores. Example: a footpath gets 0 when the
            caller wants the components of the roads for a car. With None, the search
            follows every edge.

    Returns:
        `(labels, sizes)`. `labels[u]` is the number of the component of node `u`. The
        components are numbered in the order of their lowest node. `sizes[c]` is the
        number of nodes of component `c`.
    """
    n = len(node_first_edge_ids) - 1
    if (
        n < 0
        or node_first_edge_ids[n] != len(edge_destination_node_ids)
        or not is_sorted_from_zero(node_first_edge_ids)
    ):
        raise ValueError(
            "node_first_edge_ids must rise from 0 to the number of items"
        )
    if is_edge_flagged is not None:
        if len(is_edge_flagged) != len(edge_destination_node_ids):
            raise ValueError("expected one flag per edge")
        node_first_edge_ids, edge_destination_node_ids = (
            build_graph_of_flagged_edges(
                node_first_edge_ids, edge_destination_node_ids, is_edge_flagged
            )
        )
    if edge_destination_node_ids and not (
        0 <= min(edge_destination_node_ids)
        and max(edge_destination_node_ids) < n
    ):
        raise IndexError("destination id out of range")

    def successors(node):
        return iter(
            edge_destination_node_ids[
                node_first_edge_ids[node] : node_first_edge_ids[node + 1]
            ]
        )

    # Kosaraju: order the nodes by the end of a depth-first search, then search the
    # reverse graph from the last one finished
    finished, seen = [], [False] * n
    for first in range(n):
        if seen[first]:
            continue
        seen[first] = True
        stack = [(first, successors(first))]
        while stack:
            node, ahead = stack[-1]
            successor = next(ahead, None)
            if successor is None:
                stack.pop()
                finished.append(node)
            elif not seen[successor]:
                seen[successor] = True
                stack.append((successor, successors(successor)))
    reverse = [[] for _ in range(n)]
    for origin in range(n):
        for destination in successors(origin):
            reverse[destination].append(origin)
    component, count = [-1] * n, 0
    for first in reversed(finished):
        if component[first] != -1:
            continue
        component[first], stack = count, [first]
        while stack:
            for predecessor in reverse[stack.pop()]:
                if component[predecessor] == -1:
                    component[predecessor] = count
                    stack.append(predecessor)
        count += 1
    # Number the components in the order of their smallest node
    number, labels, sizes = [-1] * count, array("i", bytes(4 * n)), array("i")
    for node in range(n):
        if number[component[node]] == -1:
            number[component[node]] = len(sizes)
            sizes.append(0)
        labels[node] = number[component[node]]
        sizes[labels[node]] += 1
    return labels, sizes


# The pure-Python function is in this module, so the choice follows its definition.
try:
    from scgraph.cpp import find_strongly_connected_components
except ImportError:
    find_strongly_connected_components = (
        find_strongly_connected_components_python
    )


def build_graph_of_flagged_edges(
    node_first_edge_ids: Sequence[int],
    edge_destination_node_ids: Sequence[int],
    is_edge_flagged: bytes,
) -> tuple[array, array]:
    """Return the graph of all the nodes and of some of the edges, such as the edges
    that one travel profile may take. The nodes keep their ids.

    Args:
        node_first_edge_ids: For each node, the id of its first edge, and one more
            value at the end: the count of the edges.
        edge_destination_node_ids: The destination id of each edge.
        is_edge_flagged: One byte for each edge: 1 for an edge of the new graph.

    Returns:
        `(node_first_edge_ids, edge_destination_node_ids)` of the new graph.
    """
    # The id in the new graph of an edge is the count of the flagged edges before it
    new_edge_ids = array("i", accumulate(is_edge_flagged, initial=0))
    return (
        array("i", map(new_edge_ids.__getitem__, node_first_edge_ids)),
        array("i", compress(edge_destination_node_ids, is_edge_flagged)),
    )


def keep_strongly_connected_components(
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    min_node_count_of_component: int | None = None,
    is_edge_flagged: bytes | None = None,
) -> tuple[bytes, array | memoryview]:
    """Choose the nodes to keep, by strongly connected component.

    A node outside the kept components is a one-way dead end, a place that no route can
    enter, or a fragment that the border of an extract cut off.

    Args:
        node_first_edge_ids: For each node, the id of its first edge, and one more
            value at the end: the count of the edges (int32).
        edge_destination_node_ids: The destination id of each edge (int32).
        min_node_count_of_component: The smallest number of nodes of a kept
            component. None keeps only the largest component. Example:
            `osm_world_multimodal` gives 1000, so that an island with roads of its
            own stays in the network.
        is_edge_flagged: One byte for each edge: 1 for an edge that the search may
            follow, 0 for an edge that it ignores. With None, it follows every edge.

    Returns:
        `(is_node_kept, labels)`. `is_node_kept` holds one byte for each node: 1 for a
        kept node, 0 for another node. `labels[u]` is the number of the component of
        node `u`, kept or not.
    """
    labels, sizes = find_strongly_connected_components(
        node_first_edge_ids, edge_destination_node_ids, is_edge_flagged
    )
    if min_node_count_of_component is None:
        largest = max(range(len(sizes)), key=sizes.__getitem__, default=-1)
        wanted = [c == largest for c in range(len(sizes))]
    else:
        wanted = [size >= min_node_count_of_component for size in sizes]
    # `map` reads the labels in C, without a loop in Python
    return bytes(map(wanted.__getitem__, labels)), labels
