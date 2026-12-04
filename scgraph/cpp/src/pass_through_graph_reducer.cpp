#include <set>
#include "node_counts_of_chains.hpp"
#include "pass_through_graph_reducer.hpp"

std::vector<uint8_t> mark_pass_through_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                             std::optional<int32_t> max_node_count_of_chain) {
    size_t n = graph.size();
    std::vector<uint8_t> is_reduced(n, false);
    std::optional<NodeCountsOfChains> node_counts_of_chains;
    if (max_node_count_of_chain) {
        node_counts_of_chains.emplace(static_cast<int32_t>(n), *max_node_count_of_chain);
    }
    // The roots of the chains that the node at hand would join
    std::vector<int32_t> chain_root_ids;
    // This function tells whether the chain that node u would make stays within the limit. When
    // it does, the function joins the node to the chains of its neighbors.
    const auto can_join_chains = [&](size_t u) {
        return !node_counts_of_chains || node_counts_of_chains->join_node_to_chains_of_its_neighbors(
                                             static_cast<int32_t>(u), graph, inverse_graph, is_reduced, chain_root_ids);
    };

    int current_iter = 0;
    // Nodes to examine in later passes (never read with one pass)
    std::vector<char> dirty;
    while (true) {
        size_t newly_reduced_count = 0;
        if (current_iter == 0) {
            for (size_t u = 0; u < n; ++u) {
                // Count outflows excluding self-loop
                size_t outflows_len = 0;
                for (const auto& edge : graph[u]) {
                    if (edge.destination_id != (int)u) {
                        outflows_len++;
                    }
                }

                size_t inflows_len = 0;
                for (const auto& edge : inverse_graph[u]) {
                    if (edge.destination_id != (int)u) {
                        inflows_len++;
                    }
                }

                if (outflows_len == 1) {
                    if (inflows_len >= 1 && can_join_chains(u)) {
                        is_reduced[u] = true;
                        newly_reduced_count++;
                    }
                } else if (outflows_len == 2) {
                    if (inflows_len > 0) {
                        // Get set of outflows and inflows
                        std::set<int> outflows;
                        for (const auto& edge : graph[u]) {
                            if (edge.destination_id != (int)u) {
                                outflows.insert(edge.destination_id);
                            }
                        }
                        bool subset = true;
                        for (const auto& edge : inverse_graph[u]) {
                            if (edge.destination_id != (int)u) {
                                if (outflows.find(edge.destination_id) == outflows.end()) {
                                    subset = false;
                                    break;
                                }
                            }
                        }
                        if (subset && can_join_chains(u)) {
                            is_reduced[u] = true;
                            newly_reduced_count++;
                        }
                    }
                }
            }
            // Later passes can only change nodes next to a reduced node
            if (iterations != 1) {
                dirty.assign(n, 0);
                for (size_t u = 0; u < n; ++u) {
                    if (!is_reduced[u]) {
                        continue;
                    }
                    for (const Row& adjacency : {graph[u], inverse_graph[u]}) {
                        for (const auto& edge : adjacency) {
                            int v = edge.destination_id;
                            if (v >= 0 && v < (int)n && !is_reduced[v]) {
                                dirty[v] = 1;
                            }
                        }
                    }
                }
            }
        } else {
            // Subsequent iterations: identify pass-through nodes on current reduced topology
            // Reducing u changes the flows of its own outflows and inflows
            // only, so only those are marked dirty: those after u are
            // examined in this pass, the others in the next one. The scan
            // keeps the increasing order of a scan of every node, so the
            // result is the same.
            // A node is visited in the current search iff visited[node] == stamp
            std::vector<size_t> visited(n, 0);
            size_t stamp = 0;
            for (size_t u = 0; u < n; ++u) {
                if (!dirty[u] || is_reduced[u]) {
                    continue;
                }
                dirty[u] = 0;

                // Outflows from u through is_reduced nodes
                std::set<int> outflows;
                {
                    std::vector<int> q = {(int)u};
                    visited[u] = ++stamp;
                    while (!q.empty()) {
                        int curr = q.back();
                        q.pop_back();
                        if (curr != (int)u && !is_reduced[curr]) {
                            outflows.insert(curr);
                            continue;
                        }
                        for (const auto& edge : graph[curr]) {
                            int v = edge.destination_id;
                            if (v >= 0 && v < (int)n && visited[v] != stamp) {
                                visited[v] = stamp;
                                q.push_back(v);
                            }
                        }
                    }
                }

                // Inflows to u through is_reduced nodes
                std::set<int> inflows;
                {
                    std::vector<int> q = {(int)u};
                    visited[u] = ++stamp;
                    while (!q.empty()) {
                        int curr = q.back();
                        q.pop_back();
                        if (curr != (int)u && !is_reduced[curr]) {
                            inflows.insert(curr);
                            continue;
                        }
                        for (const auto& edge : inverse_graph[curr]) {
                            int v = edge.destination_id;
                            if (v >= 0 && v < (int)n && visited[v] != stamp) {
                                visited[v] = stamp;
                                q.push_back(v);
                            }
                        }
                    }
                }

                size_t outflows_len = outflows.size();
                size_t inflows_len = inflows.size();

                if (outflows_len == 1) {
                    if (inflows_len >= 1 && can_join_chains(u)) {
                        is_reduced[u] = true;
                        newly_reduced_count++;
                    }
                } else if (outflows_len == 2) {
                    if (inflows_len > 0) {
                        bool subset = true;
                        for (int in_v : inflows) {
                            if (outflows.find(in_v) == outflows.end()) {
                                subset = false;
                                break;
                            }
                        }
                        if (subset && can_join_chains(u)) {
                            is_reduced[u] = true;
                            newly_reduced_count++;
                        }
                    }
                }
                if (is_reduced[u]) {
                    for (const std::set<int>* flows : {&outflows, &inflows}) {
                        for (int w : *flows) {
                            dirty[w] = 1;
                        }
                    }
                }
            }
        }

        current_iter++;
        if (newly_reduced_count == 0) {
            break;
        }
        if (iterations != -1 && current_iter >= iterations) {
            break;
        }
    }
    return is_reduced;
}
