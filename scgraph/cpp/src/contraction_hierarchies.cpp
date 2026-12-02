#include "contraction_hierarchies.hpp"
#include <queue>
#include <algorithm>
#include <limits>
#include <cmath>
#include <stdexcept>

// Throws std::invalid_argument (ValueError in Python) for a negative or NaN weight. The
// query stops and prunes on the rule that a longer start cannot give a shorter route,
// which holds only for weights of 0 or more. The pure-Python twin is
// _check_hierarchy_weight in contraction_hierarchies.py.
static void check_hierarchy_weight(double weight) {
    if (!(weight >= 0.0)) {
        throw std::invalid_argument(
            "CHGraph and TNRGraph need edge weights of 0 or more, and a weight is negative or NaN. "
            "For a graph with a negative weight, use Graph.bellman_ford or Graph.dijkstra_negative.");
    }
}

CHGraph::CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
                 int settled_limit,
                 std::function<double(CHGraph*, int)> heuristic_fn,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph)
    : nodes_count(graph.size()), original_graph(graph), contracted_count(0), settled_limit(settled_limit) {
    for (const auto& row : original_graph) {
        for (const auto& [destination_id, weight] : row) {
            check_hierarchy_weight(weight);
        }
    }

    ranks.assign(nodes_count, -1);
    contracted.assign(nodes_count, false);

    contracting_graph = original_graph;
    if (inverse_graph.has_value()) {
        contracting_inverse_graph = inverse_graph.value();
    } else {
        contracting_inverse_graph.assign(nodes_count, {});
        for (int origin_id = 0; origin_id < nodes_count; ++origin_id) {
            for (const auto& [destination_id, weight] : original_graph[origin_id]) {
                contracting_inverse_graph[destination_id][origin_id] = weight;
            }
        }
    }

    witness_distances.assign(nodes_count, std::numeric_limits<double>::infinity());
    witness_targets.assign(nodes_count, std::numeric_limits<double>::infinity());
    witness_resolved.assign(nodes_count, false);

    preprocess(heuristic_fn);
}

CHGraph::CHGraph(int nodes_count,
                 const std::vector<int>& ranks,
                 CsrGraph forward_edges,
                 CsrGraph backward_edges,
                 const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                 int settled_limit)
    : nodes_count(nodes_count), ranks(ranks), forward_edges_(std::move(forward_edges)),
      backward_edges_(std::move(backward_edges)), shortcuts(shortcuts), settled_limit(settled_limit) {
    if (static_cast<int64_t>(this->ranks.size()) != nodes_count || forward_edges_.size() != nodes_count ||
        backward_edges_.size() != nodes_count) {
        throw std::invalid_argument("ranks, forward_graph, and backward_graph must each have nodes_count entries.");
    }
    if (original_graph.has_value()) {
        if (static_cast<int64_t>(original_graph->size()) < nodes_count) {
            throw std::invalid_argument("original_graph must have at least nodes_count entries.");
        }
        this->original_graph = original_graph.value();
    } else {
        this->original_graph.assign(nodes_count, {});
    }
    const int node_count = static_cast<int>(this->original_graph.size());
    auto check_upward_graph = [node_count](const CsrGraph& upward_graph, const std::string& name) {
        const std::string destination_name = "Destination node of " + name;
        const auto destination_ids = upward_graph.all_edge_destination_node_ids();
        const auto weights = upward_graph.all_weights();
        for (size_t edge_id = 0; edge_id < destination_ids.size(); ++edge_id) {
            check_node_id(destination_ids[edge_id], node_count, destination_name);
            check_hierarchy_weight(weights[edge_id]);
        }
    };
    check_upward_graph(forward_edges_, "forward_graph");
    check_upward_graph(backward_edges_, "backward_graph");
    for (const auto& row : this->original_graph) {
        for (const auto& [destination_id, weight] : row) {
            check_node_id(destination_id, node_count, "Destination node of original_graph");
            check_hierarchy_weight(weight);
        }
    }
}

double CHGraph::get_rank(int node_id) const {
    if (node_id >= 0 && node_id < static_cast<int>(ranks.size())) {
        return ranks[node_id] == -1 ? std::numeric_limits<double>::infinity() : static_cast<double>(ranks[node_id]);
    }
    return std::numeric_limits<double>::infinity();
}

const std::vector<double>& CHGraph::witness_search(int start_node, int avoid_node, double max_dist, size_t num_targets) const {
    witness_distances[start_node] = 0.0;
    witness_visited.push_back(start_node);

    using PQItem = std::pair<double, int>;
    std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> open_leaves;
    open_leaves.push({0.0, start_node});

    int settled_count = 0;
    size_t resolved_count = 0;

    while (!open_leaves.empty()) {
        auto [current_distance, current_id] = open_leaves.top();
        open_leaves.pop();

        if (current_distance > max_dist) continue;
        if (current_distance > witness_distances[current_id]) continue;

        if (witness_targets[current_id] != std::numeric_limits<double>::infinity() && current_distance <= witness_targets[current_id]) {
            if (!witness_resolved[current_id]) {
                witness_resolved[current_id] = true;
                resolved_count++;
                if (resolved_count == num_targets) {
                    break;
                }
            }
        }

        settled_count++;
        if (settled_count > settled_limit) {
            break;
        }

        for (const auto& [neighbor_id, weight] : contracting_graph[current_id]) {
            if (neighbor_id == avoid_node || (neighbor_id < static_cast<int>(contracted.size()) && contracted[neighbor_id])) continue;

            double possible_distance = current_distance + weight;
            if (possible_distance <= max_dist && possible_distance < witness_distances[neighbor_id]) {
                if (witness_distances[neighbor_id] == std::numeric_limits<double>::infinity()) {
                    witness_visited.push_back(neighbor_id);
                }
                witness_distances[neighbor_id] = possible_distance;
                open_leaves.push({possible_distance, neighbor_id});
            }
        }
    }

    return witness_distances;
}

std::pair<int, std::vector<std::tuple<int, int, double, int>>> CHGraph::count_shortcuts(int node_id) const {
    std::vector<std::tuple<int, int, double, int>> found_shortcuts;
    const auto& in_neighbors = contracting_inverse_graph[node_id];
    const auto& out_neighbors = contracting_graph[node_id];

    for (const auto& [in_neighbor_id, in_weight] : in_neighbors) {
        if (contracted[in_neighbor_id]) continue;

        double max_dist = 0;
        for (const auto& [out_neighbor_id, out_weight] : out_neighbors) {
            if (contracted[out_neighbor_id] || in_neighbor_id == out_neighbor_id) continue;
            double shortcut_distance = in_weight + out_weight;

            // Direct edge check
            auto it = contracting_graph[in_neighbor_id].find(out_neighbor_id);
            if (it != contracting_graph[in_neighbor_id].end() && it->second <= shortcut_distance + 1e-9) {
                continue;
            }

            witness_targets[out_neighbor_id] = shortcut_distance;
            witness_target_ids.push_back(out_neighbor_id);
            max_dist = std::max(max_dist, shortcut_distance);
        }

        if (witness_target_ids.empty()) continue;

        const auto& distances = witness_search(in_neighbor_id, node_id, max_dist, witness_target_ids.size());

        for (int out_neighbor_id : witness_target_ids) {
            double shortcut_distance = witness_targets[out_neighbor_id];
            if (!witness_resolved[out_neighbor_id] || distances[out_neighbor_id] > shortcut_distance + 1e-9) {
                found_shortcuts.emplace_back(in_neighbor_id, out_neighbor_id, shortcut_distance, node_id);
            }
        }

        for (int v : witness_visited) {
            witness_distances[v] = std::numeric_limits<double>::infinity();
        }
        witness_visited.clear();

        for (int t : witness_target_ids) {
            witness_targets[t] = std::numeric_limits<double>::infinity();
            witness_resolved[t] = false;
        }
        witness_target_ids.clear();
    }
    return {static_cast<int>(found_shortcuts.size()), found_shortcuts};
}

double CHGraph::default_heuristic(int node_id) const {
    auto [shortcuts_needed, found_shortcuts] = count_shortcuts(node_id);
    if (node_id >= 0 && node_id < static_cast<int>(shortcuts_cache_table.size())) {
        shortcuts_cache_table[node_id] = std::move(found_shortcuts);
    }

    int in_edges = contracting_inverse_graph[node_id].size();
    int out_edges = contracting_graph[node_id].size();
    int edge_diff = shortcuts_needed - in_edges - out_edges;

    int contracted_neighbors = 0;
    for (const auto& [neighbor, _] : contracting_graph[node_id]) {
        if (contracted[neighbor]) contracted_neighbors++;
    }
    for (const auto& [neighbor, _] : contracting_inverse_graph[node_id]) {
        if (contracted[neighbor]) contracted_neighbors++;
    }

    return static_cast<double>(edge_diff + contracted_neighbors);
}

void CHGraph::preprocess(std::function<double(CHGraph*, int)> heuristic_fn) {
    shortcuts_cache_table.assign(nodes_count, std::nullopt);

    if (!heuristic_fn) {
        heuristic_fn = [](CHGraph* g, int node_id) { return g->default_heuristic(node_id); };
    }

    std::vector<bool> up_to_date(nodes_count, false);

    using PQItem = std::pair<double, int>;
    std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> open_leaves;
    for (int node_id = 0; node_id < nodes_count; ++node_id) {
        double initial_val = contracting_graph[node_id].size() + contracting_inverse_graph[node_id].size();
        open_leaves.push({initial_val, node_id});
    }

    int rank = 0;
    while (!open_leaves.empty()) {
        auto [heuristic_value, node_id] = open_leaves.top();
        open_leaves.pop();

        if (contracted[node_id]) continue;

        double current_heuristic = heuristic_value;
        bool evaluated_now = false;
        if (!up_to_date[node_id]) {
            shortcuts_cache_table[node_id].reset();
            current_heuristic = heuristic_fn(this, node_id);
            up_to_date[node_id] = true;
            evaluated_now = true;
            if (!open_leaves.empty() && current_heuristic > open_leaves.top().first + 1e-9) {
                open_leaves.push({current_heuristic, node_id});
                continue;
            }
        }

        // Contract node_id
        ranks[node_id] = rank++;
        contracted[node_id] = true;
        contracted_count++;

        std::vector<std::tuple<int, int, double, int>> found_shortcuts;
        // Reuse the shortcuts that default_heuristic counted for this node during the
        // heuristic call above. A list counted earlier can be out of date, as other nodes
        // were contracted since.
        if (evaluated_now && shortcuts_cache_table[node_id].has_value()) {
            found_shortcuts = std::move(*shortcuts_cache_table[node_id]);
        } else {
            found_shortcuts = count_shortcuts(node_id).second;
        }

        for (const auto& [origin_id, destination_id, distance, via_node_id] : found_shortcuts) {
            if (contracting_graph[origin_id].find(destination_id) == contracting_graph[origin_id].end() || distance < contracting_graph[origin_id][destination_id]) {
                contracting_graph[origin_id][destination_id] = distance;
                contracting_inverse_graph[destination_id][origin_id] = distance;
                shortcuts[{origin_id, destination_id}] = via_node_id;
            }
        }

        // Mark remaining neighbors as dirty
        for (const auto& [neighbor_id, _] : contracting_graph[node_id]) {
            if (neighbor_id < nodes_count && !contracted[neighbor_id]) {
                up_to_date[neighbor_id] = false;
            }
        }
        for (const auto& [neighbor_id, _] : contracting_inverse_graph[node_id]) {
            if (neighbor_id < nodes_count && !contracted[neighbor_id]) {
                up_to_date[neighbor_id] = false;
            }
        }
    }

    // Pack upward edges into CSR arrays in one pass, then free preprocessing tables.
    auto build_upward_csr = [this](const std::vector<std::unordered_map<int, double>>& source) {
        std::vector<int32_t> node_first_edge_ids;
        node_first_edge_ids.reserve(static_cast<size_t>(nodes_count) + 1);
        node_first_edge_ids.push_back(0);
        std::vector<int32_t> edge_destination_node_ids;
        std::vector<double> weights;
        for (int origin_id = 0; origin_id < nodes_count; ++origin_id) {
            for (const auto& [destination_id, weight] : source[origin_id]) {
                if (ranks[origin_id] < ranks[destination_id]) {
                    if (edge_destination_node_ids.size() == INT32_MAX) {
                        throw std::length_error("a graph holds at most 2^31 - 1 edges");
                    }
                    edge_destination_node_ids.push_back(destination_id);
                    weights.push_back(weight);
                }
            }
            node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
        }
        return CsrGraph(std::move(node_first_edge_ids), std::move(edge_destination_node_ids), std::move(weights));
    };
    forward_edges_ = build_upward_csr(contracting_graph);
    backward_edges_ = build_upward_csr(contracting_inverse_graph);

    contracting_graph = {};
    contracting_inverse_graph = {};
    contracted = {};
    witness_distances = {};
    witness_visited = {};
    witness_targets = {};
    witness_target_ids = {};
    witness_resolved = {};
    shortcuts_cache_table = {};
}

int CHGraph::add_node(const std::unordered_map<int, double>& node_dict, bool symmetric) {
    // Every key is checked before the graph changes, so a wrong key leaves it whole
    for (const auto& [dest_id, distance] : node_dict) {
        check_node_id(dest_id, static_cast<int>(original_graph.size()), "Destination node");
    }
    original_graph.push_back(node_dict);
    int new_node_id = static_cast<int>(original_graph.size()) - 1;
    if (symmetric) {
        for (const auto& [dest_id, distance] : node_dict) {
            original_graph[dest_id][new_node_id] = distance;
        }
    }
    return new_node_id;
}

GraphResult CHGraph::search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) const {
    const int node_count = static_cast<int>(original_graph.size());
    auto origin_entries = check_node_input(origin_id, node_count, "Origin");
    auto dest_entries = check_node_input(destination_id, node_count, "Destination");

    int max_node_id = 0;
    for (const auto& [oid, _] : origin_entries) max_node_id = std::max(max_node_id, oid);
    for (const auto& [did, _] : dest_entries) max_node_id = std::max(max_node_id, did);

    int current_sz = static_cast<int>(query_f_distances.size());
    if (max_node_id >= current_sz) {
        int new_sz = max_node_id + 1;
        query_f_distances.resize(new_sz, std::numeric_limits<double>::infinity());
        query_b_distances.resize(new_sz, std::numeric_limits<double>::infinity());
        query_f_parents.resize(new_sz, -1);
        query_b_parents.resize(new_sz, -1);
    }

    auto& forward_open_leaves = query_forward_open;
    auto& backward_open_leaves = query_backward_open;
    forward_open_leaves.clear();
    backward_open_leaves.clear();

    for (const auto& [oid, odist] : origin_entries) {
        if (odist < query_f_distances[oid]) {
            if (query_f_distances[oid] == std::numeric_limits<double>::infinity() &&
                query_b_distances[oid] == std::numeric_limits<double>::infinity()) {
                query_visited.push_back(oid);
            }
            query_f_distances[oid] = odist;
            query_f_parents[oid] = -1;
            forward_open_leaves.push({odist, oid});
        }
    }

    for (const auto& [did, ddist] : dest_entries) {
        if (ddist < query_b_distances[did]) {
            if (query_f_distances[did] == std::numeric_limits<double>::infinity() &&
                query_b_distances[did] == std::numeric_limits<double>::infinity()) {
                query_visited.push_back(did);
            }
            query_b_distances[did] = ddist;
            query_b_parents[did] = -1;
            backward_open_leaves.push({ddist, did});
        }
    }

    double best_dist = std::numeric_limits<double>::infinity();
    int meeting_node = -1;

    for (const auto& [oid, odist] : origin_entries) {
        for (const auto& [did, ddist] : dest_entries) {
            if (oid == did && odist + ddist < best_dist) {
                best_dist = odist + ddist;
                meeting_node = oid;
            }
        }
    }

    const double inf = std::numeric_limits<double>::infinity();
    while (!forward_open_leaves.empty() || !backward_open_leaves.empty()) {
        double forward_min = forward_open_leaves.empty() ? inf : forward_open_leaves.top().first;
        double backward_min = backward_open_leaves.empty() ? inf : backward_open_leaves.top().first;
        if (forward_min >= best_dist && backward_min >= best_dist) break;

        if (!forward_open_leaves.empty() && (backward_open_leaves.empty() || forward_min <= backward_min)) {
            auto [current_distance, current_id] = forward_open_leaves.top();
            forward_open_leaves.pop();

            if (current_distance > query_f_distances[current_id]) continue;

            auto relax_fwd = [&](int neighbor_id, double weight) {
                double new_dist = current_distance + weight;
                if (neighbor_id >= static_cast<int>(query_f_distances.size())) {
                    int new_sz = neighbor_id + 1;
                    query_f_distances.resize(new_sz, inf);
                    query_b_distances.resize(new_sz, inf);
                    query_f_parents.resize(new_sz, -1);
                    query_b_parents.resize(new_sz, -1);
                }
                if (new_dist < query_f_distances[neighbor_id]) {
                    if (query_f_distances[neighbor_id] == inf && query_b_distances[neighbor_id] == inf) {
                        query_visited.push_back(neighbor_id);
                    }
                    query_f_distances[neighbor_id] = new_dist;
                    query_f_parents[neighbor_id] = current_id;
                    if (query_b_distances[neighbor_id] != inf && new_dist + query_b_distances[neighbor_id] < best_dist) {
                        best_dist = new_dist + query_b_distances[neighbor_id];
                        meeting_node = neighbor_id;
                    }
                    if (new_dist < best_dist) {
                        forward_open_leaves.push({new_dist, neighbor_id});
                    }
                }
            };
            if (current_id < nodes_count) {
                for (const auto& [neighbor_id, weight] : forward_edges_[current_id]) {
                    relax_fwd(neighbor_id, weight);
                }
            } else {
                for (const auto& [neighbor_id, weight] : original_graph[current_id]) {
                    relax_fwd(neighbor_id, weight);
                }
            }
        } else {
            auto [current_distance, current_id] = backward_open_leaves.top();
            backward_open_leaves.pop();

            if (current_distance > query_b_distances[current_id]) continue;

            auto relax_bwd = [&](int neighbor_id, double weight) {
                double new_dist = current_distance + weight;
                if (neighbor_id >= static_cast<int>(query_f_distances.size())) {
                    int new_sz = neighbor_id + 1;
                    query_f_distances.resize(new_sz, inf);
                    query_b_distances.resize(new_sz, inf);
                    query_f_parents.resize(new_sz, -1);
                    query_b_parents.resize(new_sz, -1);
                }
                if (new_dist < query_b_distances[neighbor_id]) {
                    if (query_b_distances[neighbor_id] == inf && query_f_distances[neighbor_id] == inf) {
                        query_visited.push_back(neighbor_id);
                    }
                    query_b_distances[neighbor_id] = new_dist;
                    query_b_parents[neighbor_id] = current_id;
                    if (query_f_distances[neighbor_id] != inf && new_dist + query_f_distances[neighbor_id] < best_dist) {
                        best_dist = new_dist + query_f_distances[neighbor_id];
                        meeting_node = neighbor_id;
                    }
                    if (new_dist < best_dist) {
                        backward_open_leaves.push({new_dist, neighbor_id});
                    }
                }
            };
            if (current_id < nodes_count) {
                for (const auto& [neighbor_id, weight] : backward_edges_[current_id]) {
                    relax_bwd(neighbor_id, weight);
                }
            } else {
                for (const auto& [neighbor_id, weight] : original_graph[current_id]) {
                    relax_bwd(neighbor_id, weight);
                }
            }
        }
    }

    if (meeting_node == -1) {
        for (int v : query_visited) {
            query_f_distances[v] = std::numeric_limits<double>::infinity();
            query_b_distances[v] = std::numeric_limits<double>::infinity();
            query_f_parents[v] = -1;
            query_b_parents[v] = -1;
        }
        query_visited.clear();
        throw PathNotFoundException("No path found between origin and destination");
    }

    std::vector<int> path;
    if (!length_only) {
        path = reconstruct_ch_path(0, 0, meeting_node, query_f_parents, query_b_parents);
    }

    for (int v : query_visited) {
        query_f_distances[v] = std::numeric_limits<double>::infinity();
        query_b_distances[v] = std::numeric_limits<double>::infinity();
        query_f_parents[v] = -1;
        query_b_parents[v] = -1;
    }
    query_visited.clear();

    return {path, best_dist};
}

std::vector<int> CHGraph::reconstruct_ch_path(int origin_id, int destination_id, int meeting_node,
                                            const std::vector<int>& forward_parent,
                                            const std::vector<int>& backward_parent) const {
    std::vector<int> forward_path;
    int current_id = meeting_node;
    while (current_id != -1) {
        forward_path.push_back(current_id);
        current_id = (current_id < static_cast<int>(forward_parent.size())) ? forward_parent[current_id] : -1;
    }
    std::reverse(forward_path.begin(), forward_path.end());

    std::vector<int> backward_path;
    current_id = (meeting_node < static_cast<int>(backward_parent.size())) ? backward_parent[meeting_node] : -1;
    while (current_id != -1) {
        backward_path.push_back(current_id);
        current_id = (current_id < static_cast<int>(backward_parent.size())) ? backward_parent[current_id] : -1;
    }

    std::vector<int> contracted_path = forward_path;
    contracted_path.insert(contracted_path.end(), backward_path.begin(), backward_path.end());

    std::vector<int> path;
    for (size_t i = 0; i < contracted_path.size() - 1; ++i) {
        std::vector<int> unpacked = unpack_shortcut(contracted_path[i], contracted_path[i + 1]);
        path.insert(path.end(), unpacked.begin(), unpacked.end());
    }
    path.push_back(contracted_path.back());
    return path;
}

std::vector<int> CHGraph::unpack_shortcut(int origin_id, int destination_id) const {
    auto it = shortcuts.find({origin_id, destination_id});
    if (it != shortcuts.end()) {
        int via_node_id = it->second;
        std::vector<int> left = unpack_shortcut(origin_id, via_node_id);
        std::vector<int> right = unpack_shortcut(via_node_id, destination_id);
        left.insert(left.end(), right.begin(), right.end());
        return left;
    } else {
        return {origin_id};
    }
}
