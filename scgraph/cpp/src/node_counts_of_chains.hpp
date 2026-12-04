#pragma once
#include <algorithm>
#include <cstdint>
#include <span>
#include <vector>
#include "csr_graph.hpp"

// NodeCountsOfChains limits the node count of each chain while a reduction rule marks nodes.
// The node marking of the reduction rules uses it (node_marking.hpp).
// scgraph/helpers/node_counts_of_chains.py is its pure-Python version.
//
// WHAT IT ANSWERS
//   A chain is a group of marked nodes that edges of the graph join, in either direction. A
//   reduction rule calls try_to_join_node_to_chains_of_its_neighbors when a node passes the test of the
//   rule. The call adds the node counts of the chains of the marked neighbors of the node, and 1
//   for the node itself. When this sum is above max_node_count_of_chain, the call returns false,
//   and the rule keeps the node. Otherwise the node joins these chains, and the rule marks it.
//   Example: max_node_count_of_chain is 3, and the graph is the line 0-1-2-3-4-5, with edges both
//   ways. The rule marks nodes 0, 1 and 2, which make a chain of 3 nodes. Node 3 would make a
//   chain of 4 nodes, so it stays. Node 4 has no marked neighbor, so it starts a chain of 1 node.
//   Node 5 joins the chain of node 4.
//
// HOW THE DATA IS STORED
//   A union-find stores the chains. Each marked node points to a marked node of its chain, its
//   parent. The pointers end at the root of the chain: a node that points to itself. The root
//   holds the node count of the chain. A node that joins chains becomes their new root.
//   Example: after the mark of node 2 in the line above, node 0 points to node 1, and node 1
//   points to node 2. Node 2 is the root, with the node count 3.
//   The caller gives the array root_ids. It holds the roots of the chains of the node during one
//   call. A rule that runs on several threads gives one such array for each thread.
//
// WHY THE RESULT IS RIGHT
//   - The answer of a call does not depend on the order of the neighbors. The sum only grows, so
//     it passes the limit for one order exactly when it passes it for every order.
//   - A call reads and writes the union-find entries of the node and of the chains of its
//     neighbors only. In stage 1 of the passes, a thread marks only nodes whose neighbors
//     are all in its window. So two threads never write the same entry, and the marks do not
//     depend on the count of threads.
//
// WHY THIS VALUE
//   A query that starts or ends at a reduced node searches its chain, so a chain must stay much
//   smaller than the reduced graph. On the networks of the benchmark, no search was slower with
//   chains of 256 nodes than with no limit, and smaller chains slowed the searches of the
//   smallest networks.

// DEFAULT_MAX_NODE_COUNT_OF_CHAIN is the default of max_node_count_of_chain, the largest node
// count of a chain. scgraph/helpers/node_counts_of_chains.py has the same value.
inline constexpr int32_t DEFAULT_MAX_NODE_COUNT_OF_CHAIN = 256;

class NodeCountsOfChains {
public:
    NodeCountsOfChains(int32_t node_count, int32_t max_node_count_of_chain)
        : max_node_count_of_chain_(max_node_count_of_chain), parent_ids_(node_count), node_counts_(node_count, 1) {
        for (int32_t node_id = 0; node_id < node_count; ++node_id) {
            parent_ids_[node_id] = node_id;
        }
    }

    // This function joins the node to the chains of its marked neighbors, when the chain that
    // they make stays within the limit. It returns false, and changes nothing, when it does not.
    // `out_neighbor_ids` and `in_neighbor_ids` are the neighbors of the node in the graph, in any
    // order. They may hold a node twice, or the node itself.
    bool try_to_join_node_to_chains_of_its_neighbors(int32_t node_id, std::span<const int32_t> out_neighbor_ids,
                                                     std::span<const int32_t> in_neighbor_ids,
                                                     std::span<const uint8_t> is_reduced, std::vector<int32_t>& root_ids) {
        root_ids.clear();
        // The node count of the chain that the node would make with the chains of its neighbors.
        int32_t chain_node_count = 1;
        for (const std::span<const int32_t> neighbor_ids : {out_neighbor_ids, in_neighbor_ids}) {
            for (const int32_t neighbor_id : neighbor_ids) {
                if (!is_reduced[neighbor_id]) {
                    continue;
                }
                const int32_t root_id = find_root_id_of(neighbor_id);
                if (std::find(root_ids.begin(), root_ids.end(), root_id) != root_ids.end()) {
                    continue;
                }
                chain_node_count += node_counts_[root_id];
                if (chain_node_count > max_node_count_of_chain_) {
                    return false;
                }
                root_ids.push_back(root_id);
            }
        }
        for (const int32_t root_id : root_ids) {
            parent_ids_[root_id] = node_id;
        }
        node_counts_[node_id] = chain_node_count;
        return true;
    }

    // This function does the same for the neighbors of the node in `graph` and `inverse_graph`.
    bool try_to_join_node_to_chains_of_its_neighbors(int32_t node_id, const CsrGraph& graph,
                                                     const CsrGraph& inverse_graph,
                                                     std::span<const uint8_t> is_reduced, std::vector<int32_t>& root_ids) {
        const auto get_neighbor_ids = [node_id](const CsrGraph& edges) {
            const auto node_first_edge_ids = edges.all_node_first_edge_ids();
            return edges.all_edge_destination_node_ids().subspan(
                node_first_edge_ids[node_id], node_first_edge_ids[node_id + 1] - node_first_edge_ids[node_id]);
        };
        return try_to_join_node_to_chains_of_its_neighbors(node_id, get_neighbor_ids(graph),
                                                           get_neighbor_ids(inverse_graph), is_reduced, root_ids);
    }

private:
    int32_t find_root_id_of(int32_t node_id) {
        int32_t root_id = node_id;
        while (parent_ids_[root_id] != root_id) {
            root_id = parent_ids_[root_id];
        }
        // Each node of the walk then points to the root, so that the next walk is short.
        while (parent_ids_[node_id] != root_id) {
            const int32_t parent_id = parent_ids_[node_id];
            parent_ids_[node_id] = root_id;
            node_id = parent_id;
        }
        return root_id;
    }

    int32_t max_node_count_of_chain_;
    std::vector<int32_t> parent_ids_;
    // node_counts_[root_id] is the node count of the chain of this root.
    std::vector<int32_t> node_counts_;
};
