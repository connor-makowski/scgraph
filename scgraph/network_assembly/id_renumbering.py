"""Pure-Python version of two C++ kernels that give new ids to the nodes and to the edges of
a network made of several parts: `find_indexes_of_ids` and `join_first_ids`. This module is
internal.

`scgraph.network_assembly.zone_joining` puts the arrays of some parts of a network one after
the other. The ids in these arrays are then wrong, because each part starts at another place.
The two functions compute the right ones. The C++ version is in
`scgraph/cpp/src/network_assembly.hpp`, and returns the same values.
"""

from array import array
from collections.abc import Sequence
from itertools import count, repeat
from operator import add


def find_indexes_of_ids(
    ids: array | memoryview, searched_ids: array | memoryview
) -> tuple[array, int]:
    """Return the index in `ids` of each searched id, and the count of the searched ids that
    `ids` does not hold. Each of these absent ids gets an index of its own, after those of
    `ids`.

    Example: a new network has the nodes 8, 9, 4 and 7 of another network, in this order. Its
    edges go to the nodes 9, 4, 5 and 5. With `ids` [8, 9, 4, 7] and `searched_ids`
    [9, 4, 5, 5], the function returns ([1, 2, 4, 5], 2). The first two indexes are
    destinations in the new network. It does not have the node 5, and the indexes of its own
    nodes end at 3. So the next indexes, 4 and 5, go to the last two edges.

    Args:
        ids: The ids, each one once, in any order.
        searched_ids: The ids to look for.
    """
    index_of_each_id = dict(zip(ids, count()))
    indexes = array("i", map(index_of_each_id.get, searched_ids, repeat(-1)))
    absent_count = 0
    for i, index in enumerate(indexes):
        if index < 0:
            indexes[i] = len(ids) + absent_count
            absent_count += 1
    return indexes, absent_count


def join_first_ids(
    first_ids_of_parts: Sequence[array | memoryview],
    counts_of_parts: Sequence[int],
) -> array:
    """Join the arrays `node_first_edge_ids` of several parts of a network into the one of the
    new network. The array `edge_first_shape_point_ids` of the parts is joined in the same way.

    Example: the first part has two nodes, and the 5 edges 7 to 11 of the whole network: its
    `node_first_edge_ids` is [7, 10]. The second part has two nodes too, and 4 edges: its
    `node_first_edge_ids` is [0, 1]. In the new network, the edges of the first part are 0 to
    4, and those of the second part are 5 to 8. The function returns [0, 3, 5, 6, 9]. The
    last value is the count of all the edges.

    Args:
        first_ids_of_parts: For each part, the id of the first edge of each node, in
            increasing order.
        counts_of_parts: For each part, the count of its edges.
    """
    joined, new_first_id = array("i"), 0
    for first_ids, part_count in zip(
        first_ids_of_parts, counts_of_parts, strict=True
    ):
        if first_ids:
            joined.extend(
                map(add, first_ids, repeat(new_first_id - first_ids[0]))
            )
        new_first_id += part_count
    joined.append(new_first_id)
    return joined
