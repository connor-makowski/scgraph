#include <functional>
#include <algorithm>
#include <stdexcept>
#include "graph_reducer.hpp"
#include "star_triangle_graph_reducer.hpp"
#include "star_mesh_graph_reducer.hpp"
#include "pass_through_graph_reducer.hpp"
#include "contraction_hierarchies.hpp"
#include "transit_node_routing.hpp"

namespace {

using MarkNodesFunction = std::vector<uint8_t> (*)(const CsrGraph& graph, const CsrGraph& inverse_graph,
                                                   int iterations, int max_chain_size);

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
// std::invalid_argument for a count of iterations below -1, an unknown reduction rule, or a
// max_chain_size below 1.
MarkNodesFunction find_mark_nodes_function(int iterations, const std::string& reduction_rule,
                                           std::optional<int> max_chain_size) {
    if (iterations < -1) {
        throw std::invalid_argument("iterations must be -1 or more, not " + std::to_string(iterations));
    }
    if (max_chain_size.has_value() && *max_chain_size < 1) {
        throw std::invalid_argument("max_chain_size must be 1 or more, not " + std::to_string(*max_chain_size));
    }
    if (reduction_rule == "star_triangle") {
        return mark_star_triangle_nodes;
    }
    if (reduction_rule == "star_mesh") {
        return [](const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations, int max_chain_size) {
            return mark_star_mesh_nodes(graph, inverse_graph, iterations, max_chain_size, 0);
        };
    }
    if (reduction_rule == "star_mesh_fill") {
        return mark_star_mesh_fill_nodes;
    }
    if (reduction_rule != "pass_through") {
        throw std::invalid_argument(
            "reduction_rule must be 'star_triangle', 'star_mesh', 'star_mesh_fill' or 'pass_through', not '" +
            reduction_rule + "'");
    }
    return mark_pass_through_nodes;
}

}  // namespace

void GraphReducer::reset_cache() {
    GraphUtils::reset_cache();
    // A search on a reduced graph does not read the inverse graph. A search that needs it builds
    // it again (ensure_inverse_graph).
    inverse_graph.clear();
    inverse_graph_computed = false;
    reduction_.reset();
    reduction_metric_id_ = 0;
    is_reduced = {};
    reduced_node_chain_ids = {};
    reduced_graph.clear();
    reduced_inverse_graph.clear();
    compact_core_built_ = false;
    kept_node_ids_.clear();
    node_to_core_id_.clear();
    compact_reduced_graph_.clear();
    compact_reduced_inverse_graph_.clear();
    compact_core_hidden_built_ = false;
    core_hidden_offsets_.clear();
    core_hidden_nodes_.clear();
}

void GraphReducer::ensure_compact_core() const {
    if (compact_core_built_ || !reduction_) {
        return;
    }
    const int n = reduction_->node_count;
    kept_node_ids_.clear();
    kept_node_ids_.reserve(static_cast<size_t>(reduction_->kept_node_count));
    node_to_core_id_.assign(static_cast<size_t>(n), -1);
    for (int u = 0; u < n; ++u) {
        if (!is_reduced[u]) {
            node_to_core_id_[u] = static_cast<int32_t>(kept_node_ids_.size());
            kept_node_ids_.push_back(u);
        }
    }
    const auto build_compact = [&](const CsrGraph& src) -> CsrGraph {
        const int k = static_cast<int>(kept_node_ids_.size());
        const auto src_off = src.all_node_first_edge_ids();
        const auto src_dst = src.all_edge_destination_node_ids();
        const auto src_w = src.all_weights();
        size_t edge_count = 0;
        for (const int32_t u : kept_node_ids_) {
            edge_count += static_cast<size_t>(src_off[u + 1] - src_off[u]);
        }
        std::vector<int32_t> off(static_cast<size_t>(k) + 1, 0);
        std::vector<int32_t> dst;
        std::vector<double> weights;
        dst.reserve(edge_count);
        weights.reserve(edge_count);
        for (int ci = 0; ci < k; ++ci) {
            const int32_t u = kept_node_ids_[ci];
            off[ci] = static_cast<int32_t>(dst.size());
            for (int32_t e = src_off[u]; e < src_off[u + 1]; ++e) {
                dst.push_back(node_to_core_id_[src_dst[e]]);
                weights.push_back(src_w[e]);
            }
        }
        off[k] = static_cast<int32_t>(dst.size());
        return CsrGraph(std::move(off), std::move(dst), std::move(weights));
    };
    compact_reduced_graph_ = build_compact(reduced_graph);
    compact_reduced_inverse_graph_ = build_compact(reduced_inverse_graph);
    compact_core_built_ = true;
}

void GraphReducer::ensure_compact_core_hidden() const {
    if (compact_core_hidden_built_ || !reduction_) {
        return;
    }
    ensure_compact_core();
    const auto f_off = reduced_graph.all_node_first_edge_ids();
    core_hidden_offsets_.clear();
    core_hidden_nodes_.clear();
    core_hidden_offsets_.reserve(static_cast<size_t>(compact_reduced_graph_.edges()) + 1);
    core_hidden_offsets_.push_back(0);
    for (const int32_t u : kept_node_ids_) {
        for (int32_t e = f_off[u]; e < f_off[u + 1]; ++e) {
            append_hidden_nodes(reduction_->reduced_graph, e, core_hidden_nodes_);
            core_hidden_offsets_.push_back(static_cast<int32_t>(core_hidden_nodes_.size()));
        }
    }
    compact_core_hidden_built_ = true;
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
    reduction_metric_id_ = metric_id;
    reduction_ = std::move(reduction);
}

std::vector<uint8_t> GraphReducer::mark_reduced_nodes(int iterations, const std::string& reduction_rule,
                                                      std::optional<int> max_chain_size) {
    const MarkNodesFunction mark_nodes = find_mark_nodes_function(iterations, reduction_rule, max_chain_size);
    this->ensure_inverse_graph();
    return mark_nodes(this->graph(), inverse_graph, iterations, max_chain_size.value_or(-1));
}

void GraphReducer::reduce(int iterations, const std::string& reduction_rule, std::optional<int> max_chain_size) {
    // The arguments are checked before the graph drops its reduction
    find_mark_nodes_function(iterations, reduction_rule, max_chain_size);
    this->reset_cache();
    if (iterations != 0) {
        reduce_with(build_reduction_from_marks(mark_reduced_nodes(iterations, reduction_rule, max_chain_size)), 0);
    }
}

std::shared_ptr<GraphReduction> GraphReducer::build_reduction_from_marks(std::span<const uint8_t> node_is_reduced) {
    this->ensure_inverse_graph();
    const auto view = [](const CsrGraph& rows) {
        return GraphEdgeArrays{rows.all_node_first_edge_ids(), rows.all_edge_destination_node_ids(), {rows.all_weights()}};
    };
    // A search on the reduced graphs does not read the inverse graph, so the kernel frees it
    // when it has read it. A search that needs it builds it again (ensure_inverse_graph).
    return build_graph_reduction(view(this->graph()), view(inverse_graph), node_is_reduced, [this] {
        inverse_graph.clear();
        inverse_graph_computed = false;
    });
}

std::vector<int> GraphReducer::expand_path(const std::vector<int>& path) const {
    if (!reduction_ || path.size() < 2) {
        return path;
    }
    std::vector<int> new_path;
    new_path.reserve(path.size() * 2);
    for (size_t i = 0; i + 1 < path.size(); ++i) {
        const int u = path[i];
        const int v = path[i + 1];
        new_path.push_back(u);
        const int32_t fwd_edge_id = find_reduced_edge(u, v, false);
        if (fwd_edge_id != -1) {
            append_hidden_nodes(reduction_->reduced_graph, fwd_edge_id, new_path);
        } else {
            const int32_t inv_edge_id = find_reduced_edge(v, u, true);
            if (inv_edge_id != -1) {
                const size_t before = new_path.size();
                append_hidden_nodes(reduction_->reduced_inverse_graph, inv_edge_id, new_path);
                std::reverse(new_path.begin() + static_cast<std::ptrdiff_t>(before), new_path.end());
            }
        }
    }
    new_path.push_back(path.back());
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
    std::vector<int> path;
    append_hidden_nodes(inverse ? reduction_->reduced_inverse_graph : reduction_->reduced_graph, edge_id, path);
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
    if (std::holds_alternative<int>(origin_id) && std::holds_alternative<int>(destination_id.value())) {
        const int s = std::get<int>(origin_id);
        const int t = std::get<int>(destination_id.value());
        const int n = static_cast<int>(reduced_node_chain_ids.size());
        if (s >= 0 && s < n && t >= 0 && t < n) {
            const int sc = reduced_node_chain_ids[s];
            return sc != -1 && sc == reduced_node_chain_ids[t];
        }
        return false;
    }
    auto orig_entries = get_node_entries(origin_id);
    auto dest_entries = get_node_entries(destination_id.value());

    for (const auto& [orig, orig_distance] : orig_entries) {
        if (orig < 0 || orig >= (int)reduced_node_chain_ids.size()) {
            continue;
        }
        int orig_chain = reduced_node_chain_ids[orig];
        if (orig_chain == -1) {
            continue;
        }
        for (const auto& [dest, dest_distance] : dest_entries) {
            if (dest >= 0 && dest < (int)reduced_node_chain_ids.size() && reduced_node_chain_ids[dest] == orig_chain) {
                return true;
            }
        }
    }
    return false;
}

std::function<double(CHGraph*, int)> GraphReducer::wrap_heuristic(std::function<double(CHGraph*, int)> heuristic_fn) const {
    if (!reduction_) {
        return heuristic_fn;
    }
    return [this, heuristic_fn](CHGraph* ch, int node_id) {
        return (is_reduced[node_id] ? 0.0 : 1000000.0) +
               (heuristic_fn ? heuristic_fn(ch, node_id) : ch->default_heuristic(node_id));
    };
}

std::shared_ptr<CHGraph> GraphReducer::create_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (reduction_) {
        ensure_compact_core();
        if (!kept_node_ids_.empty()) {
            ensure_compact_core_hidden();
            std::function<double(CHGraph*, int)> core_heuristic = nullptr;
            if (heuristic_fn) {
                core_heuristic = [this, heuristic_fn](CHGraph* ch, int core_id) {
                    return heuristic_fn(ch, kept_node_ids_[core_id]);
                };
            }
            return std::make_shared<CHGraph>(
                compact_reduced_graph_, settled_limit, core_heuristic, &compact_reduced_inverse_graph_);
        }
    }
    return std::make_shared<CHGraph>(graph(), settled_limit, heuristic_fn, nullptr);
}

std::shared_ptr<TNRGraph> GraphReducer::create_tnr_graph(int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (reduction_) {
        ensure_compact_core();
        if (!kept_node_ids_.empty()) {
            const int n_transit = std::min(num_transit_nodes, std::max(1, static_cast<int>(kept_node_ids_.size())));
            std::function<double(CHGraph*, int)> core_heuristic = nullptr;
            if (heuristic_fn) {
                core_heuristic = [this, heuristic_fn](CHGraph* ch, int core_id) {
                    return heuristic_fn(ch, kept_node_ids_[core_id]);
                };
            }
            return std::make_shared<TNRGraph>(
                compact_reduced_graph_, settled_limit, n_transit, core_heuristic, &compact_reduced_inverse_graph_);
        }
    }
    return std::make_shared<TNRGraph>(graph(), settled_limit, num_transit_nodes, heuristic_fn, nullptr);
}
