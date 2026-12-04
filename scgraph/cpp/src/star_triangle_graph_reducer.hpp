#pragma once
#include <algorithm>
#include <cstdint>
#include "passes_of_reduction_rule.hpp"

// has_no_more_new_edges_than_edges is the test of the star-triangle reduction rule.
// GraphReducer::reduce runs it with mark_nodes_to_reduce for reduction_rule = "star_triangle".
// passes_of_reduction_rule.hpp explains the passes, and scgraph/star_triangle_graph_reducer.py is
// the pure-Python version.
//
// WHAT IT ANSWERS
//   The reducer hides a node with new edges: one edge from each in-neighbor to each
//   out-neighbor. The new edges keep every route that went through the node. The test passes
//   when these new edges are not more than the edges of the node, which leave the graph with
//   it. So the graph that a search reads never gets more edges, and it gets fewer nodes.
//   The words of the literature on contraction hierarchies: to hide a node this way is the
//   "contraction" of the node, a new edge is a "shortcut", and the number of edges added
//   minus the number of edges removed is the "edge difference" of the node. The reduction
//   rule contracts the nodes whose edge difference is zero or less.
//   The name of the rule gives its image. A node and its edges form a star. On a two-way
//   network, the rule marks a node with three neighbors or fewer: its star of three two-way
//   edges becomes a triangle of three two-way edges between its neighbors, as in the
//   star-triangle transformation of electrical networks. With one-way edges, a node with
//   more neighbors can pass: one edge in and four edges out give four new edges for five
//   edges removed.
//
// HOW THE TEST GOES
//   1. removed = count of in_neighbor_ids + count of out_neighbor_ids. With no neighbor, the
//      node stays.
//   2. added = count of in_neighbor_ids * count of out_neighbor_ids - count of the nodes in
//      both, because a node of both gets no edge to itself.
//   3. The node passes when added is not above removed.
//   Example: seven nodes, with edges both ways: 0-1, 0-2, 0-3, 0-4, and one edge between each
//   pair of the nodes 1, 2, 3, 5 and 6. Node 4 has 1 neighbor: added = 1 * 1 - 1 = 0 and
//   removed = 2, so it passes. Node 0 has 4 neighbors: added = 4 * 4 - 4 = 12 and removed = 8,
//   so it stays. Once node 4 is marked, node 0 has 3 neighbors: added = 3 * 3 - 3 = 6 and
//   removed = 6, so it passes.
inline bool has_no_more_new_edges_than_edges(const NeighborIds& in_neighbor_ids, const NeighborIds& out_neighbor_ids,
                                             const NeighborsInTheReducedGraph&) {
    const int64_t in_count = in_neighbor_ids.count;
    const int64_t out_count = out_neighbor_ids.count;
    const int64_t removed = in_count + out_count;
    const int64_t pair_count = in_count * out_count;
    // The nodes in both are not more than the smaller count. So most nodes that stay are known
    // before the count of these nodes.
    return removed != 0 && pair_count <= removed + std::min(in_count, out_count) &&
           pair_count - in_neighbor_ids.count_common_ids(out_neighbor_ids) <= removed;
}
