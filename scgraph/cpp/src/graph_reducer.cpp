#include <functional>
#include <algorithm>
#include <stdexcept>
#include "graph_reducer.hpp"
#include "edge_difference_graph_reducer.hpp"
#include "pass_through_graph_reducer.hpp"
#include "contraction_hierarchies.hpp"
#include "transit_node_routing.hpp"

namespace {

using MarkNodesFunction = std::vector<uint8_t> (*)(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations);

// The rows of a reduced graph as dictionaries. Of several edges to one kept node, a
// dictionary keeps the smallest weight.
std::vector<std::unordered_map<int, double>> rows_to_dictionaries(const CsrGraph& rows) {
    std::vector<std::unordered_map<int, double>> result(rows.size());
    for (int node_id = 0; node_id < rows.size(); ++node_id) {
        for (const auto& [kept_node_id, weight] : rows[node_id]) {
            const auto [entry, is_new] = result[node_id].try_emplace(kept_node_id, weight);
            if (!is_new && weight < entry->second) {
                entry->second = weight;
            }
        }
    }
    return result;
}

// The function of the reduction rule `reduction_rule`, which marks the nodes to reduce. Throws
// std::invalid_argument for a count of iterations below -1 or an unknown reduction rule.
MarkNodesFunction find_mark_nodes_function(int iterations, const std::string& reduction_rule) {
    if (iterations < -1) {
        throw std::invalid_argument("iterations must be -1 or more, not " + std::to_string(iterations));
    }
    if (reduction_rule == "edge_difference") {
        return mark_edge_difference_nodes;
    }
    if (reduction_rule != "pass_through") {
        throw std::invalid_argument("reduction_rule must be 'edge_difference' or 'pass_through', not '" + reduction_rule + "'");
    }
    return mark_pass_through_nodes;
}

}  // namespace

void GraphReducer::reset_cache() {
    GraphUtils::reset_cache();
    has_reduced_graph = false;
    reduction_.reset();
    reduction_metric_id_ = 0;
    is_reduced = {};
    reduced_node_chain_ids = {};
    reduced_graph.clear();
    reduced_inverse_graph.clear();
    reduced_max_edge_weight = 0.0;
    reduced_median_edge_weight = 0.0;
}

void GraphReducer::reduce_with(std::shared_ptr<GraphReduction> reduction, int metric_id) {
    if (!reduction || reduction->node_count != this->graph().size()) {
        throw std::invalid_argument("the reduction must be the reduction of a graph with the same count of nodes");
    }
    if (metric_id < 0 || static_cast<size_t>(metric_id) >= reduction->largest_finite_weights.size()) {
        throw std::invalid_argument("the reduction has no metric " + std::to_string(metric_id));
    }
    this->reset_cache();
    // Each CsrGraph reads the arrays of the reduction in place, and holds the reduction as the
    // owner of these arrays
    const auto view = [&reduction, metric_id](const ReducedGraphArrays& arrays) {
        return CsrGraph(reduction, arrays.node_first_edge_ids.data(), arrays.edge_destination_node_ids.data(),
                        arrays.weights_of_metrics[metric_id].data(), reduction->node_count,
                        static_cast<int64_t>(arrays.edge_destination_node_ids.size()));
    };
    reduced_graph = view(reduction->reduced_graph);
    reduced_inverse_graph = view(reduction->reduced_inverse_graph);
    is_reduced = reduction->node_is_reduced;
    reduced_node_chain_ids = reduction->node_chain_ids;
    reduced_max_edge_weight = reduction->largest_finite_weights[metric_id];
    reduced_median_edge_weight = reduction->median_finite_weights[metric_id];
    reduction_metric_id_ = metric_id;
    reduction_ = std::move(reduction);
    has_reduced_graph = true;
}

std::vector<uint8_t> GraphReducer::mark_reduced_nodes(int iterations, const std::string& reduction_rule) {
    const MarkNodesFunction mark_nodes = find_mark_nodes_function(iterations, reduction_rule);
    this->ensure_inverse_graph();
    std::vector<uint8_t> node_is_reduced = mark_nodes(this->graph(), inverse_graph, iterations);
    // The caller builds a reduction from the marks, and a search on a reduced graph does not
    // read the inverse graph. A search that needs it builds it again (ensure_inverse_graph).
    inverse_graph.clear();
    inverse_graph_computed = false;
    return node_is_reduced;
}

void GraphReducer::reduce(int iterations, const std::string& reduction_rule) {
    const MarkNodesFunction mark_nodes = find_mark_nodes_function(iterations, reduction_rule);
    this->reset_cache();
    if (iterations == 0) {
        return;
    }
    this->ensure_inverse_graph();
    const CsrGraph& graph = this->graph();
    const std::vector<uint8_t> node_is_reduced = mark_nodes(graph, inverse_graph, iterations);

    const auto view = [](const CsrGraph& rows) {
        return GraphEdgeArrays{rows.all_node_first_edge_ids(), rows.all_edge_destination_node_ids(), {rows.all_weights()}};
    };
    // A search on the reduced graphs does not read the inverse graph, so the kernel frees it
    // when it has read it. A search that needs it builds it again (ensure_inverse_graph).
    reduce_with(build_graph_reduction(view(graph), view(inverse_graph), node_is_reduced,
                                        [this] {
                                            inverse_graph.clear();
                                            inverse_graph_computed = false;
                                        }),
                  0);
}

std::vector<int> GraphReducer::expand_path(const std::vector<int>& path) const {
    if (!has_reduced_graph) {
        return path;
    }
    std::vector<int> new_path;
    for (size_t i = 0; i + 1 < path.size(); ++i) {
        int u = path[i];
        int v = path[i + 1];
        new_path.push_back(u);
        std::vector<int> hidden = hidden_nodes(u, v, false);
        if (hidden.empty()) {
            hidden = hidden_nodes(v, u, true);
        }
        new_path.insert(new_path.end(), hidden.begin(), hidden.end());
    }
    if (!path.empty()) {
        new_path.push_back(path.back());
    }
    return new_path;
}

int32_t GraphReducer::find_reduced_edge(int node_id, int kept_node_id, bool inverse) const {
    const CsrGraph& rows = inverse ? reduced_inverse_graph : reduced_graph;
    if (node_id < 0 || node_id >= rows.size()) {
        return -1;
    }
    const auto node_first_edge_ids = rows.all_node_first_edge_ids();
    const auto edge_destination_node_ids = rows.all_edge_destination_node_ids();
    const auto weights = rows.all_weights();
    // The edges of a row are sorted by their kept node
    const auto row_end = edge_destination_node_ids.begin() + node_first_edge_ids[node_id + 1];
    const auto first_edge =
        std::lower_bound(edge_destination_node_ids.begin() + node_first_edge_ids[node_id], row_end, kept_node_id);
    if (first_edge == row_end || *first_edge != kept_node_id) {
        return -1;
    }
    int32_t best_edge_id = static_cast<int32_t>(first_edge - edge_destination_node_ids.begin());
    for (int32_t edge_id = best_edge_id + 1;
         edge_id < node_first_edge_ids[node_id + 1] && edge_destination_node_ids[edge_id] == kept_node_id; ++edge_id) {
        if (weights[edge_id] < weights[best_edge_id]) {
            best_edge_id = edge_id;
        }
    }
    return best_edge_id;
}

std::vector<int> GraphReducer::hidden_nodes_of_edge(int32_t edge_id, bool inverse) const {
    const ReducedGraphArrays& arrays = inverse ? reduction_->reduced_inverse_graph : reduction_->reduced_graph;
    const int32_t kept_node_id = arrays.edge_destination_node_ids[edge_id];
    std::vector<int> path;
    while (true) {
        const int32_t hidden_node_id = arrays.edge_nearest_hidden_node_ids[edge_id];
        if (hidden_node_id == -1) {
            break;
        }
        path.push_back(hidden_node_id);
        // A reduction of one metric has no array of the next edges: the row of the hidden node
        // has one edge to the kept node
        edge_id = arrays.edge_next_expanded_edge_ids.empty() ? find_reduced_edge(hidden_node_id, kept_node_id, inverse)
                                                    : arrays.edge_next_expanded_edge_ids[edge_id];
    }
    if (inverse) {
        std::reverse(path.begin(), path.end());
    }
    return path;
}

std::vector<int> GraphReducer::hidden_nodes(int node_id, int kept_node_id, bool inverse) const {
    const int32_t edge_id = find_reduced_edge(node_id, kept_node_id, inverse);
    return edge_id == -1 ? std::vector<int>() : hidden_nodes_of_edge(edge_id, inverse);
}

std::vector<std::unordered_map<int, double>> GraphReducer::get_reduced_graph() const {
    return rows_to_dictionaries(reduced_graph);
}

std::vector<std::unordered_map<int, double>> GraphReducer::get_reduced_inverse_graph() const {
    return rows_to_dictionaries(reduced_inverse_graph);
}

bool GraphReducer::is_same_chain(const NodeIdVariant& origin_id, const std::optional<NodeIdVariant>& destination_id) const {
    if (!destination_id.has_value() || reduced_node_chain_ids.empty()) {
        return false;
    }
    auto orig_ids = get_node_ids(origin_id);
    auto dest_ids = get_node_ids(destination_id.value());

    for (int orig : orig_ids) {
        if (orig < 0 || orig >= (int)reduced_node_chain_ids.size()) {
            continue;
        }
        int orig_chain = reduced_node_chain_ids[orig];
        if (orig_chain == -1) {
            continue;
        }
        for (int dest : dest_ids) {
            if (dest >= 0 && dest < (int)reduced_node_chain_ids.size() && reduced_node_chain_ids[dest] == orig_chain) {
                return true;
            }
        }
    }
    return false;
}

std::function<double(CHGraph*, int)> GraphReducer::wrap_heuristic(std::function<double(CHGraph*, int)> heuristic_fn) const {
    if (!has_reduced_graph) {
        return heuristic_fn;
    }
    if (!heuristic_fn) {
        return [this](CHGraph* ch, int node_id) {
            return (is_reduced[node_id] ? 0.0 : 1000000.0) + ch->default_heuristic(node_id);
        };
    }
    return [this, heuristic_fn](CHGraph* ch, int node_id) {
        return (is_reduced[node_id] ? 0.0 : 1000000.0) + heuristic_fn(ch, node_id);
    };
}

std::shared_ptr<CHGraph> GraphReducer::create_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (has_reduced_graph) {
        return std::make_shared<CHGraph>(get_reduced_graph(), settled_limit, wrap_heuristic(heuristic_fn), get_reduced_inverse_graph());
    }
    return std::make_shared<CHGraph>(get_graph(), settled_limit, heuristic_fn);
}

std::shared_ptr<TNRGraph> GraphReducer::create_tnr_graph(int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (has_reduced_graph) {
        // Transit nodes are the last contracted, and reduced nodes are contracted
        // first: no more transit nodes than nodes left
        int n_transit = std::min(num_transit_nodes, std::max(1, reduction_->kept_node_count));
        return std::make_shared<TNRGraph>(get_reduced_graph(), settled_limit, n_transit, wrap_heuristic(heuristic_fn), get_reduced_inverse_graph());
    }
    return std::make_shared<TNRGraph>(get_graph(), settled_limit, num_transit_nodes, heuristic_fn);
}
