#pragma once
#include <cstdint>
#include <optional>
#include <vector>
#include "csr_graph.hpp"

// mark_star_triangle_nodes says which nodes of a graph the reducer reduces, with the
// star-triangle reduction rule. GraphReducer::reduce calls it for
// reduction_rule = "star_triangle". graph_reducer.py explains what the reducer stores
// for the marked nodes and how a query reads it.
//
// WHAT IT ANSWERS
//   The in-neighbors of a node are the nodes with an edge into it. Its out-neighbors are
//   the nodes with an edge from it. A neighbor of the node is one of these nodes.
//   The reducer may hide a node from a search when it joins the neighbors of the node with
//   new edges: one edge from each in-neighbor to each out-neighbor. The new edges keep
//   every route that went through the node. The reduction rule marks the node when these
//   new edges are not more than the edges of the node, which leave the graph with it. So
//   the graph that a search reads never gets more edges, and it gets fewer nodes.
//   The words of the literature on contraction hierarchies: to hide a node this way is the
//   "contraction" of the node, a new edge is a "shortcut", and the number of edges added
//   minus the number of edges removed is the "edge difference" of the node. The
//   reduction rule contracts the nodes whose edge difference is zero or less.
//   The name of the rule gives its image. A node and its edges form a star. On a two-way
//   network, the rule marks a node with three neighbors or fewer: its star of three
//   two-way edges becomes a triangle of three two-way edges between its neighbors, as in
//   the star-triangle transformation of electrical networks. With one-way edges, a node
//   with more neighbors can pass: one edge in and four edges out give four new edges for
//   five edges removed.
//   Example, used in every part: seven nodes, with edges both ways.
//     0-1, 0-2, 0-3, 0-4, and one edge between each pair of the nodes 1, 2, 3, 5 and 6
//   The reduction rule marks nodes 0 and 4, and keeps the five other nodes.
//
// HOW THE DATA IS STORED
//   The reduction rule reads the edges and not their weights. An edge of infinite weight
//   counts, and an edge from a node to itself does not.
//   Each kept node has two sets of node ids. `in_ids` holds its in-neighbors that are
//   kept, and `out_ids` holds its out-neighbors that are kept. An edge is an edge of the
//   graph or a new edge.
//   A short set is stored in one array for the whole graph, where the two sets of a node
//   are side by side (NeighborSets, in the .cpp file). A set that grows over its room
//   moves to the end of the array, with twice the room. A long set is a hash set. A set
//   becomes one when it changes after its room passed 16 ids, or when it gets more than
//   16 ids at once. So a node with very many neighbors costs a time in proportion to
//   their count.
//   A node is dirty when its sets changed since the reduction rule last looked at it.
//   `is_dirty` is true for a dirty node. Every node is dirty at the start.
//   Example: at the start, the two sets of node 0 are {1, 2, 3, 4}, and the two sets of
//   node 4 are {0}.
//
// HOW A RUN GOES
//   A pass looks at the dirty nodes in ascending id. For each node:
//   1. The node is not dirty any more.
//   2. The pass counts the edges that leave the graph with the node:
//      removed = size of in_ids + size of out_ids.
//   3. The pass counts the new edges. A node of both sets gets no edge to itself:
//      added = size of in_ids * size of out_ids - count of the nodes in both sets.
//   4. If removed is 0, or added is above removed, the node stays. It stays too when the
//      chain that it would make has more than max_node_count_of_chain nodes
//      (node_counts_of_chains.hpp). If not, the node is marked. Each in-neighbor loses the
//      node from its out_ids, and gets every out-neighbor of the node but itself. Each out-neighbor loses the node from its
//      in_ids, and gets every in-neighbor of the node but itself. These neighbors become
//      dirty.
//   A node marked in a pass changes the sets at once. A dirty node with a higher id is
//   looked at in the same pass, and a dirty node with a lower id in the next pass. The
//   passes go on until one marks no node, or until `iterations` passes are done.
//   Example, first pass. Node 0 has 4 nodes in each set: added = 4 * 4 - 4 = 12 and
//   removed = 8, so it stays. Nodes 1, 2 and 3 have 5 nodes in each set, so they stay.
//   Node 4 has 1 node in each set: added = 1 * 1 - 1 = 0 and removed = 2, so it is marked.
//   Node 0 loses node 4 from its two sets and gets no node, and it becomes dirty. Nodes 5
//   and 6 have 4 nodes in each set, so they stay.
//   Second pass. Node 0 has 3 nodes in each set: added = 3 * 3 - 3 = 6 and removed = 6, so
//   it is marked. Nodes 1, 2 and 3 lose node 0 and become dirty. Each one now has 4 nodes
//   in each set, so it stays. The third pass has no dirty node, and the run ends. With
//   iterations = 1, node 4 alone is marked.
//
// WHY THE RESULT IS RIGHT
//   The reducer gives the right lengths for any marks, because it searches the routes
//   through the reduced nodes (graph_reducer.py). The reduction rule only chooses how
//   many nodes and edges a search reads.
//   The sets of a kept node hold the kept nodes that it reaches through reduced nodes
//   only, which are its neighbors in the reduced graph. The sets hold them at the start,
//   when no node is reduced, and step 4 keeps them so: a route from an in-neighbor through
//   the node goes on to an out-neighbor of the node. So `added` and `removed` count edges
//   of the reduced graph, and the reduced graph never has more edges between kept nodes
//   than the graph has.
//   The pure-Python version (star_triangle_graph_reducer.py) looks at the nodes in the
//   same order, and the test of a node reads only the sizes of its sets and the count of
//   the nodes in both. Both versions then join the node to the chains of its neighbors in
//   the same way. So both versions give the same marks.
//
// Returns one mark for each node, as a byte: 1 for a node that the reduction rule marks.
// `inverse_graph` holds the edges of `graph` reversed. `iterations` is the largest count
// of passes, 1 or more, or -1 to run passes until one marks no node.
// `max_node_count_of_chain` is the largest node count of a chain, 1 or more, or no value for no
// limit.
std::vector<uint8_t> mark_star_triangle_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                              std::optional<int32_t> max_node_count_of_chain);
