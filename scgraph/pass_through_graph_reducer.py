"""The reduction rule of the pass-through nodes: one of the reduction rules that
`Graph.reduce` marks the nodes with. This module is internal. `scgraph/graph_reducer.py`
explains what the reducer stores for the marked nodes and how a query reads it.

WHAT IT ANSWERS

`mark_pass_through_nodes` says which nodes of a graph the reducer hides. A pass-through
node offers no choice. A shortest route that enters it has one way to leave it. A node
is a pass-through node in two cases. In the first case, it has edges to exactly one
other node, and edges from at least one node. In the second case, it has edges to
exactly two other nodes, and every node with an edge into it is one of these two. An
edge from a node to itself does not count. An edge of infinite weight counts: the marks
depend on the edges and not on the weights.

Example: this graph has six nodes, with edges both ways.
    0-4: 2, 4-5: 3, 5-1: 4, 0-2: 6, 0-3: 6, 1-2: 6, 1-3: 6, 2-3: 6
Nodes 4 and 5 have two neighbors each, so they are pass-through nodes. Nodes 0 to 3
have three neighbors each, so they stay.

HOW THE DATA IS STORED

`graph[u]` holds the nodes with an edge from node u, and `inverse_graph[u]` holds the
nodes with an edge into node u. The result has one mark for each node: True for a
pass-through node, a "reduced" node. The other nodes are "kept".

HOW A RUN GOES

1. The first pass marks the pass-through nodes of the graph.
2. Each later pass looks again at the kept nodes next to a reduced node. It counts as
   neighbors the kept nodes that a node reaches through reduced nodes. With
   `iterations=-1` the passes go on until one marks no new node. `iterations=1` runs
   one pass.
A chain is a group of reduced nodes joined by edges. In every pass, a pass-through
node stays kept when its mark would make a chain of more than
`max_node_count_of_chain` nodes (`scgraph/helpers/node_counts_of_chains.py`).

Example of step 2: take the graph 0-1: 2, 1-2: 3, 2-3: 4, 0-3: 10, 0-4: 6, 4-3: 5,
with edges both ways. The first pass reduces nodes 1, 2 and 4. Every route from node 0
through reduced nodes then ends at node 3, so the second pass reduces node 0.

WHY THE RESULT IS RIGHT

The reducer gives the right lengths for any marks, because it searches the routes
through the reduced nodes (`scgraph/graph_reducer.py`). The reduction rule only chooses
how many nodes a search skips. A pass-through node is a sure choice: a route that enters
it goes on to one node, so the reduced graph has no more edges than the graph.
"""

from scgraph.helpers.node_counts_of_chains import NodeCountsOfChains


def mark_pass_through_nodes(
    graph: list[dict[int, int | float]],
    inverse_graph: list[dict[int, int | float]],
    iterations: int,
    max_node_count_of_chain: int | None,
) -> list[bool]:
    """
    Mark the pass-through nodes of a graph.

    Args:
        graph: For each node, the nodes that its edges go to, with their weights.
        inverse_graph: For each node, the nodes that its edges come from, with
            their weights.
        iterations: The largest count of passes, 1 or more, or -1 to run passes
            until one marks no new node.
        max_node_count_of_chain: The largest node count of a chain, 1 or more,
            or None for no limit.

    Returns:
        One mark for each node: True for a node that the reducer hides.
    """
    n = len(graph)
    is_reduced = [False] * n
    node_counts_of_chains = (
        None
        if max_node_count_of_chain is None
        else NodeCountsOfChains(n, max_node_count_of_chain)
    )

    def can_join_chains(u: int) -> bool:
        # Tell whether the chain that node u would make stays within the
        # limit. When it does, join the node to the chains of its neighbors.
        return (
            node_counts_of_chains is None
            or node_counts_of_chains.join_node_to_chains_of_its_neighbors(
                u, graph[u], inverse_graph[u], is_reduced
            )
        )

    current_iter = 0
    # Nodes to examine in later passes (never read with one pass)
    dirty = None
    while True:
        newly_reduced_count = 0
        if current_iter == 0:
            for u in range(n):
                out_dict = graph[u]
                in_dict = inverse_graph[u]

                out_len = len(out_dict) - (1 if u in out_dict else 0)
                if out_len == 1:
                    in_len = len(in_dict) - (1 if u in in_dict else 0)
                    if in_len >= 1 and can_join_chains(u):
                        is_reduced[u] = True
                        newly_reduced_count += 1
                elif out_len == 2:
                    in_len = len(in_dict) - (1 if u in in_dict else 0)
                    if in_len > 0:
                        outflows = {v for v in out_dict if v != u}
                        inflows = {v for v in in_dict if v != u}
                        if inflows.issubset(outflows) and can_join_chains(u):
                            is_reduced[u] = True
                            newly_reduced_count += 1
            # Later passes can only change nodes next to a reduced node
            if iterations != 1:
                dirty = bytearray(n)
                for u in range(n):
                    if is_reduced[u]:
                        for v in graph[u]:
                            if not is_reduced[v]:
                                dirty[v] = 1
                        for v in inverse_graph[u]:
                            if not is_reduced[v]:
                                dirty[v] = 1
        else:
            # Subsequent iterations: find pass-through nodes on current reduced topology
            # Reducing u changes the flows of its own outflows and inflows
            # only, so only those are marked dirty: those after u are
            # examined in this pass, the others in the next one. The scan
            # keeps the increasing order of a scan of every node, so the
            # result is the same.
            u = dirty.find(1)
            while u != -1:
                dirty[u] = 0
                if is_reduced[u]:
                    u = dirty.find(1, u + 1)
                    continue

                # Outflows from u through is_reduced nodes
                outflows = set()
                queue = [u]
                visited = {u}
                while queue:
                    curr = queue.pop()
                    if curr != u and not is_reduced[curr]:
                        outflows.add(curr)
                        continue
                    for v in graph[curr]:
                        if v not in visited:
                            visited.add(v)
                            queue.append(v)

                # Inflows to u through is_reduced nodes
                inflows = set()
                queue = [u]
                visited = {u}
                while queue:
                    curr = queue.pop()
                    if curr != u and not is_reduced[curr]:
                        inflows.add(curr)
                        continue
                    for v in inverse_graph[curr]:
                        if v not in visited:
                            visited.add(v)
                            queue.append(v)

                out_len = len(outflows)
                in_len = len(inflows)
                if out_len == 1:
                    if in_len >= 1 and can_join_chains(u):
                        is_reduced[u] = True
                        newly_reduced_count += 1
                elif out_len == 2:
                    if in_len > 0:
                        if inflows.issubset(outflows) and can_join_chains(u):
                            is_reduced[u] = True
                            newly_reduced_count += 1
                if is_reduced[u]:
                    for w in outflows | inflows:
                        dirty[w] = 1
                u = dirty.find(1, u + 1)

        current_iter += 1

        if newly_reduced_count == 0:
            break
        if iterations != -1 and current_iter >= iterations:
            break

    return is_reduced
