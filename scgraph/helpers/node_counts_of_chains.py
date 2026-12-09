"""
This module is the pure-Python version of `NodeCountsOfChains`, which limits the
node count of each chain while `mark_reduced_nodes` marks nodes.
`scgraph/helpers/node_marking.py` calls it. This module is internal.
`scgraph/cpp/src/node_counts_of_chains.hpp` explains it, with examples. Read it
first.

A chain is a group of marked nodes that edges of the graph join. `mark_reduced_nodes`
calls `try_to_join_node_to_chains_of_its_neighbors` when a node passes the test of the
rule. The node joins the chains of its marked neighbors when the chain that they
make has `max_node_count_of_chain` nodes or fewer. Otherwise the rule keeps the
node. A union-find stores the chains, as in the C++ version, so both versions
give the same answers.
"""

from collections.abc import Iterable

# This value is the same as in scgraph/cpp/src/node_counts_of_chains.hpp, which
# gives its reason.
DEFAULT_MAX_NODE_COUNT_OF_CHAIN = 256


class NodeCountsOfChains:
    """The chains of the marked nodes, with the node count of each chain."""

    def __init__(self, node_count: int, max_node_count_of_chain: int) -> None:
        self._max_node_count_of_chain = max_node_count_of_chain
        self._parent_ids = list(range(node_count))
        # `_node_counts[root_id]` is the node count of the chain of this root.
        self._node_counts = [1] * node_count

    def _find_root_id_of(self, node_id: int) -> int:
        parent_ids = self._parent_ids
        root_id = node_id
        while parent_ids[root_id] != root_id:
            root_id = parent_ids[root_id]
        # Each node of the walk then points to the root, so that the next walk
        # is short.
        while parent_ids[node_id] != root_id:
            parent_ids[node_id], node_id = root_id, parent_ids[node_id]
        return root_id

    def try_to_join_node_to_chains_of_its_neighbors(
        self,
        node_id: int,
        out_neighbor_ids: Iterable[int],
        in_neighbor_ids: Iterable[int],
        is_reduced: list[bool],
    ) -> bool:
        """
        Join the node to the chains of its marked neighbors, when the chain that
        they make stays within the limit.

        Args:
            node_id: The node that passed the test of the reduction rule.
            out_neighbor_ids: The nodes that the edges of the node go to, in the
                graph. They may hold the node itself.
            in_neighbor_ids: The nodes that the edges of the node come from, in
                the graph. They may hold the node itself.
            is_reduced: One mark for each node: True for a marked node.

        Returns:
            True when the node joined the chains. False when the chain would
            have more than `max_node_count_of_chain` nodes. Nothing changes then.
        """
        root_ids = set()
        chain_node_count = 1
        for neighbor_ids in (out_neighbor_ids, in_neighbor_ids):
            for neighbor_id in neighbor_ids:
                if not is_reduced[neighbor_id]:
                    continue
                root_id = self._find_root_id_of(neighbor_id)
                if root_id in root_ids:
                    continue
                chain_node_count += self._node_counts[root_id]
                if chain_node_count > self._max_node_count_of_chain:
                    return False
                root_ids.add(root_id)
        for root_id in root_ids:
            self._parent_ids[root_id] = node_id
        self._node_counts[node_id] = chain_node_count
        return True
