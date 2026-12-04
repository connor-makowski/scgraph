#pragma once
#include "passes_of_reduction_rule.hpp"

// is_pass_through_node is the test of the pass-through reduction rule. GraphReducer::reduce runs
// it with mark_nodes_to_reduce for reduction_rule = "pass_through". passes_of_reduction_rule.hpp
// explains the passes, and scgraph/pass_through_graph_reducer.py is the pure-Python version.
//
// A pass-through node offers no choice: a shortest route that enters it has one way to leave
// it. A node is a pass-through node in the reduced graph in two cases. In the first case, it
// has one out-neighbor, and one in-neighbor or more. In the second case, it has two
// out-neighbors, and every in-neighbor is one of them.
// Example: this graph has six nodes, with edges both ways.
//   0-4, 4-5, 5-1, 0-2, 0-3, 1-2, 1-3, 2-3
// Node 4 has the neighbors 0 and 5, so it is a pass-through node. Once node 4 is marked, node
// 5 has the neighbors 0 and 1, so it is marked too. Nodes 0 to 3 have three neighbors each,
// so they stay.
inline bool is_pass_through_node(const NeighborIds& in_neighbor_ids, const NeighborIds& out_neighbor_ids,
                                 const NeighborsInTheReducedGraph&) {
    return in_neighbor_ids.count >= 1 &&
           (out_neighbor_ids.count == 1 ||
            (out_neighbor_ids.count == 2 && in_neighbor_ids.count_common_ids(out_neighbor_ids) == in_neighbor_ids.count));
}
