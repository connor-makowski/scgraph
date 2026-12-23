#include "graph_utils.hpp"
#include <stdexcept>
#include <algorithm>
#include <cmath>
#include <string>

void check_node_id(int node_id, int node_count, const std::string& name) {
    if (node_id < 0 || node_id >= node_count) {
        throw std::invalid_argument(name + " (" + std::to_string(node_id) + ") is not in this graph");
    }
}

void check_node_count_of_tree(size_t predecessor_count, size_t weight_count, int node_count) {
    if (predecessor_count != static_cast<size_t>(node_count) || weight_count != predecessor_count) {
        throw std::invalid_argument("The tree must have one predecessor and one weight for each node of the graph");
    }
}

void check_tree(const TreeData& tree_data, int node_count) {
    const std::vector<int>& predecessors = tree_data.predecessors;
    check_node_count_of_tree(predecessors.size(), tree_data.weights.size(), node_count);
    // The destination of the path that first reached each node, or -1. A path that comes back to
    // a node of its own is a cycle.
    std::vector<int> destination_id_of_node(node_count, -1);
    for (int destination_id = 0; destination_id < node_count; ++destination_id) {
        int node_id = destination_id;
        while (node_id != -1 && destination_id_of_node[node_id] == -1) {
            destination_id_of_node[node_id] = destination_id;
            node_id = predecessors[node_id];
            if (node_id != -1) {
                check_node_id(node_id, node_count, "Predecessor");
            }
        }
        if (node_id != -1 && destination_id_of_node[node_id] == destination_id) {
            throw std::invalid_argument("The predecessors of the tree form a cycle at node " + std::to_string(node_id));
        }
    }
}

std::unordered_map<int, double> GraphUtils::get_adjacency_dict(int idx) const {
    std::unordered_map<int, double> result;
    for (const auto& [dest, dist] : graph()[idx]) {
        result[dest] = dist;
    }
    return result;
}

std::vector<std::pair<int, double>> check_node_input(const NodeIdVariant& node_input, int node_count,
                                                     const std::string& name) {
    auto entries = get_node_entries(node_input);
    if (entries.empty()) {
        throw std::invalid_argument(name + " must not be empty");
    }
    const std::string node_name = name + " node";
    for (const auto& [node, dist] : entries) {
        check_node_id(node, node_count, node_name);
        if (!(dist >= 0.0)) {
            throw std::invalid_argument(name + " distance for node (" + std::to_string(node) + ") must be a non-negative number");
        }
    }
    return entries;
}

void GraphUtils::input_check(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) const {
    const int n = size();
    if (std::holds_alternative<int>(origin_id)) {
        const int s = std::get<int>(origin_id);
        if (s < 0 || s >= n) {
            check_node_id(s, n, "Origin node");
        }
    } else {
        check_node_input(origin_id, n, "Origin");
    }
    if (std::holds_alternative<int>(destination_id)) {
        const int t = std::get<int>(destination_id);
        if (t < 0 || t >= n) {
            check_node_id(t, n, "Destination node");
        }
    } else {
        check_node_input(destination_id, n, "Destination");
    }
}

std::vector<int> GraphUtils::reconstruct_path(int destination_id, const std::vector<int>& predecessor) const {
    std::vector<int> output_path;
    output_path.push_back(destination_id);

    while (predecessor[destination_id] != -1) {
        destination_id = predecessor[destination_id];
        output_path.push_back(destination_id);
    }

    std::reverse(output_path.begin(), output_path.end());
    return output_path;
}

void GraphUtils::cycle_check(const std::vector<int>& predecessor_matrix, int node_id) const {
    // A walk without a cycle ends after at most one step for each node. The walk can enter a cycle
    // that does not hold its first node.
    int cycle_id = node_id;
    for (size_t step = 0; step < predecessor_matrix.size(); ++step) {
        cycle_id = predecessor_matrix[cycle_id];
        if (cycle_id == -1) {
            return;
        }
    }
    throw NegativeCycleException("Cycle detected in the graph at node " + std::to_string(cycle_id));
}

void GraphUtils::ensure_inverse_graph() {
    if (inverse_graph_computed) return;
    // Counting sort of the edges by destination id: each inverse row lists its origins in
    // increasing order
    const CsrGraph& g = graph();
    const int n = g.size();
    std::vector<int32_t> node_first_edge_ids(n + 1, 0);
    for (int origin_id = 0; origin_id < n; ++origin_id) {
        for (const auto& [dest_id, distance] : g[origin_id]) {
            if (dest_id >= 0 && dest_id < n) {
                node_first_edge_ids[dest_id + 1]++;
            }
        }
    }
    for (int i = 0; i < n; ++i) {
        node_first_edge_ids[i + 1] += node_first_edge_ids[i];
    }
    std::vector<int32_t> next(node_first_edge_ids.begin(), node_first_edge_ids.end() - 1);
    std::vector<int32_t> edge_destination_node_ids(node_first_edge_ids[n]);
    std::vector<double> weights(node_first_edge_ids[n]);
    for (int origin_id = 0; origin_id < n; ++origin_id) {
        for (const auto& [dest_id, distance] : g[origin_id]) {
            if (dest_id >= 0 && dest_id < n) {
                edge_destination_node_ids[next[dest_id]] = origin_id;
                weights[next[dest_id]++] = distance;
            }
        }
    }
    inverse_graph = CsrGraph(std::move(node_first_edge_ids), std::move(edge_destination_node_ids), std::move(weights));
    inverse_graph_computed = true;
}

bool GraphUtils::connected_check(int origin_id) {
    ensure_inverse_graph();
    // Every node reaches the origin and is reached from it when a traversal of the graph and a
    // traversal of its inverse both visit every node
    const CsrGraph& forward_graph = this->graph();
    const CsrGraph& backward_graph = inverse_graph;
    for (const CsrGraph* searched_graph : {&forward_graph, &backward_graph}) {
        std::vector<char> visited(searched_graph->size(), 0);
        std::vector<int> open_leaves = {origin_id};
        visited[origin_id] = 1;
        while (!open_leaves.empty()) {
            int current_id = open_leaves.back();
            open_leaves.pop_back();
            for (const auto& [connected_id, _] : (*searched_graph)[current_id]) {
                if (visited[connected_id] == 0) {
                    visited[connected_id] = 1;
                    open_leaves.push_back(connected_id);
                }
            }
        }
        if (std::find(visited.begin(), visited.end(), 0) != visited.end()) {
            return false;
        }
    }
    return true;
}

bool GraphUtils::symmetric_check() const {
    const CsrGraph& graph = this->graph();
    for (size_t origin_id = 0; origin_id < graph.size(); ++origin_id) {
        for (const auto& [dest_id, distance] : graph[origin_id]) {
            bool found = false;
            for (const auto& [rev_dest, rev_dist] : graph[dest_id]) {
                if (rev_dest == static_cast<int>(origin_id)) {
                    if (rev_dist != distance) return false;
                    found = true;
                    break;
                }
            }
            if (!found) return false;
        }
    }
    return true;
}

void GraphUtils::validate(bool check_symmetry, bool check_connected) {
    const CsrGraph& graph = this->graph();
    size_t len_graph = graph.size();
    if (len_graph == 0) {
        throw std::invalid_argument("The provided graph must contain at least one node");
    }
    for (size_t origin_id = 0; origin_id < len_graph; ++origin_id) {
        for (const auto& [dest_id, distance] : graph[origin_id]) {
            // A NaN distance fails this test too.
            if (!(distance >= 0)) {
                throw std::invalid_argument("Distance must be non-negative at origin " +
                    std::to_string(origin_id));
            }
        }
    }

    if (check_symmetry && !symmetric_check()) {
        throw std::invalid_argument("The provided graph is not symmetric");
    }
    if (check_connected && !connected_check()) {
        throw std::runtime_error("The provided graph is not fully connected");
    }
}

void GraphUtils::reset_cache() {
    cache.clear();
}

double GraphUtils::get_path_weight(const std::vector<int>& path) const {
    for (const int node_id : path) {
        check_node_id(node_id, size(), "Path node");
    }
    double total = 0.0;
    for (size_t i = 0; i + 1 < path.size(); ++i) {
        int origin = path[i];
        int dest = path[i + 1];
        bool found = false;
        for (const auto& [d, w] : graph()[origin]) {
            if (d == dest) {
                total += w;
                found = true;
                break;
            }
        }
        if (!found) {
            throw std::invalid_argument(
                "No edge from node " + std::to_string(origin) +
                " to node " + std::to_string(dest)
            );
        }
    }
    return total;
}

const std::vector<std::unordered_map<int, double>> GraphUtils::get_graph() const {
    std::vector<std::unordered_map<int, double>> result;
    result.reserve(size());

    for (int i = 0; i < size(); ++i) {
        result.push_back(get_adjacency_dict(i));
    }

    return result;
}

const CsrGraph& GraphUtils::get_inverse_graph() {
    ensure_inverse_graph();
    return inverse_graph;
}

static void check_weight(double weight) {
    if (std::isnan(weight)) {
        throw std::invalid_argument("weight must not be NaN");
    }
}

int GraphUtils::add_node(const std::vector<int32_t>& edge_destination_node_ids, const std::vector<double>& weights,
                         bool symmetric) {
    // Every edge is checked before the graph changes, so a wrong edge leaves it whole
    for (int32_t destination_id : edge_destination_node_ids) {
        check_node_id(destination_id, size(), "Destination node");
    }
    for (double weight : weights) {
        check_weight(weight);
    }
    std::vector<std::pair<int, double>> edges;
    edges.reserve(edge_destination_node_ids.size());
    for (size_t i = 0; i < edge_destination_node_ids.size(); ++i) {
        edges.emplace_back(edge_destination_node_ids[i], weights[i]);
    }

    auto graph = rows_to_edit();
    graph.push_back(edges);
    int new_node_id = graph.size() - 1;

    if (symmetric) {
        for (const auto& [dest_id, distance] : edges) {
            graph[dest_id].emplace_back(new_node_id, distance);
        }
    }

    reset_cache();
    return new_node_id;
}

void GraphUtils::add_edge(int origin_id, int destination_id, double weight, bool symmetric) {
    check_node_id(origin_id, size(), "Origin node");
    check_node_id(destination_id, size(), "Destination node");
    check_weight(weight);
    if (origin_id == destination_id) {
        return;
    }
    auto graph = rows_to_edit();

    bool found = false;
    for (auto& [dest, dist] : graph[origin_id]) {
        if (dest == destination_id) {
            dist = weight;
            found = true;
            break;
        }
    }
    if (!found) {
        graph[origin_id].emplace_back(destination_id, weight);
    }

    if (symmetric) {
        found = false;
        for (auto& [dest, dist] : graph[destination_id]) {
            if (dest == origin_id) {
                dist = weight;
                found = true;
                break;
            }
        }
        if (!found) {
            graph[destination_id].emplace_back(origin_id, weight);
        }
    }

    reset_cache();
}

std::unordered_map<int, double> GraphUtils::remove_node() {
    if (size() == 0) {
        throw std::runtime_error("Graph is empty, cannot remove node");
    }
    auto graph = rows_to_edit();

    int node_id = graph.size() - 1;

    for (int u = 0; u < graph.size(); ++u) {
        if (!graph.has_edge(u, node_id)) {
            continue;
        }
        auto& node_edges = graph[u];
        node_edges.erase(
            std::remove_if(node_edges.begin(), node_edges.end(),
                [node_id](const std::pair<int, double>& edge) {
                    return edge.first == node_id;
                }),
            node_edges.end()
        );
    }

    std::unordered_map<int, double> removed_dict;
    for (const auto& [dest, dist] : graph[node_id]) {
        removed_dict[dest] = dist;
    }

    graph.pop_back();
    reset_cache();

    return removed_dict;
}

std::optional<double> GraphUtils::remove_edge(int origin_id, int destination_id, bool symmetric) {
    check_node_id(origin_id, size(), "Origin node");
    check_node_id(destination_id, size(), "Destination node");
    // A removal of an edge that does not exist leaves the graph unchanged: it
    // does not count as an edit.
    if (!edits.has_edge(packed_graph, origin_id, destination_id) &&
        !(symmetric && edits.has_edge(packed_graph, destination_id, origin_id))) {
        return std::nullopt;
    }
    auto graph = rows_to_edit();

    std::optional<double> result;

    auto& origin_edges = graph[origin_id];
    for (auto it = origin_edges.begin(); it != origin_edges.end(); ++it) {
        if (it->first == destination_id) {
            result = it->second;
            origin_edges.erase(it);
            break;
        }
    }

    if (symmetric) {
        auto& dest_edges = graph[destination_id];
        dest_edges.erase(
            std::remove_if(dest_edges.begin(), dest_edges.end(),
                [origin_id](const std::pair<int, double>& edge) {
                    return edge.first == origin_id;
                }),
            dest_edges.end()
        );
    }

    reset_cache();
    return result;
}
