"""Chain-size tracking for graph reduction rules.

This module is internal. `ChainSizeTracker` tracks the connected components of reduced
nodes in the original graph, in either direction, so that a reduction rule keeps every
chain at `max_chain_size` nodes or fewer. `scgraph/cpp/src/reduction_sets.hpp` holds the
C++ version, which makes the same decisions.
"""


class ChainSizeTracker:
    """Union-find tracker for the node count of each chain of reduced nodes."""

    def __init__(self, node_count: int, max_chain_size: int | None) -> None:
        self._max_chain_size = max_chain_size
        if max_chain_size is not None:
            self._parent = list(range(node_count))
            self._component_size = [1] * node_count
        else:
            self._parent = []
            self._component_size = []

    def _find_root(self, node_id: int) -> int:
        parent = self._parent
        root = node_id
        while parent[root] != root:
            root = parent[root]
        while parent[node_id] != root:
            next_id = parent[node_id]
            parent[node_id] = root
            node_id = next_id
        return root

    def try_reduce(
        self,
        node_id: int,
        graph: list[dict[int, int | float]],
        inverse_graph: list[dict[int, int | float]],
        is_reduced: list[bool],
    ) -> bool:
        """
        Check whether reducing `node_id` keeps its merged chain at
        `max_chain_size` nodes or fewer. Record the merged chain and return True
        when it does; leave the chains unchanged and return False otherwise.
        """
        max_chain_size = self._max_chain_size
        if max_chain_size is None:
            return True
        roots: set[int] = set()
        merged_size = 1
        component_size = self._component_size
        for adjacency in (graph[node_id], inverse_graph[node_id]):
            for neighbor_id in adjacency:
                if neighbor_id == node_id or not is_reduced[neighbor_id]:
                    continue
                root = self._find_root(neighbor_id)
                if root in roots:
                    continue
                merged_size += component_size[root]
                if merged_size > max_chain_size:
                    return False
                roots.add(root)
        parent = self._parent
        for root in roots:
            parent[root] = node_id
        component_size[node_id] = merged_size
        return True
