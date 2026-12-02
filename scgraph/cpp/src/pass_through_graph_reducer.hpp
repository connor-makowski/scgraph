#pragma once
#include <vector>
#include "csr_graph.hpp"

// The reduction rule of the pass-through nodes, one of the reduction rules that
// GraphReducer::reduce marks the nodes with. A pass-through node offers no choice: a
// shortest route that enters it has one way to leave it.
// scgraph/pass_through_graph_reducer.py gives this reduction rule, its passes and an
// example of each. Both versions give the same marks.
//
// Returns one mark for each node, as a byte: 1 for a node that the reducer hides. `inverse_graph`
// holds the edges of `graph` reversed. `iterations` is the largest count of passes, 1 or
// more, or -1 to run passes until one marks no new node. `max_chain_size` is the largest
// node count of one chain, 1 or more, or -1 for no limit.
std::vector<uint8_t> mark_pass_through_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                             int max_chain_size = -1);
