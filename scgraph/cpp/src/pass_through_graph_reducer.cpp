#include <set>
#include "pass_through_graph_reducer.hpp"
#include "reduction_sets.hpp"

std::vector<uint8_t> mark_pass_through_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                             int max_chain_size) {
    size_t n = graph.size();
    std::vector<uint8_t> is_reduced(n, false);
    ChainSizeTracker chain_tracker(static_cast<int>(n), max_chain_size);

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
                    if (inflows_len >= 1 &&
                        chain_tracker.try_reduce(static_cast<int>(u), graph, inverse_graph, is_reduced)) {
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
                        if (subset &&
                            chain_tracker.try_reduce(static_cast<int>(u), graph, inverse_graph, is_reduced)) {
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
                    if (inflows_len >= 1 &&
                        chain_tracker.try_reduce(static_cast<int>(u), graph, inverse_graph, is_reduced)) {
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
                        if (subset &&
                            chain_tracker.try_reduce(static_cast<int>(u), graph, inverse_graph, is_reduced)) {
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
