// Read graph_reducer.hpp and scgraph/graph_reducer.py first.
// reduction_rules.hpp defines the reduction rules and their node tests.
#include <functional>
#include <algorithm>
#include <cmath>
#include <sstream>
#include <stdexcept>
#include "graph_reducer.hpp"
#include "graph.hpp"
#include "reduction_rules.hpp"
#include "contraction_hierarchies.hpp"
#include "transit_node_routing.hpp"
#include "tasks_on_threads.hpp"

namespace {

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

// This function returns the edge of the row of `node_id` to the kept node `kept_node_id` with
// the smallest weight, the first one of two equal weights, or -1. `reduced_graph` is one of the
// two reduced graphs of a reduction, and `weights` are its weights in one metric.
int32_t find_reduced_edge(const ReducedGraphArrays& reduced_graph, std::span<const double> weights, int node_id,
                          int kept_node_id) {
    const auto node_first_edge_ids = reduced_graph.node_first_edge_ids;
    const auto edge_destination_node_ids = reduced_graph.edge_destination_node_ids;
    if (node_id < 0 || static_cast<size_t>(node_id) + 1 >= node_first_edge_ids.size()) {
        return -1;
    }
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

}  // namespace

const GraphReduction& GraphReducer::get_or_build_reduction_with_routes_to_the_boundary() const {
    if (reduction_->has_routes_to_the_boundary()) {
        return *reduction_;
    }
    if (!reduction_with_routes_to_the_boundary_) {
        // The reduction with routes to the boundary removes beaten edges with the same limit as
        // the first one. A user algorithm that reads search_graph on the graph of a second level
        // then reads the edges that the searches read.
        const CsrGraph& rows = this->graph();
        reduction_with_routes_to_the_boundary_ = build_graph_reduction(
            GraphEdgeArrays{rows.all_node_first_edge_ids(), rows.all_edge_destination_node_ids(), {rows.all_weights()}},
            is_reduced, RoutesToTheBoundary::STORED, false, reduction_->max_edge_count_of_node_to_remove_beaten_edges);
    }
    return *reduction_with_routes_to_the_boundary_;
}

CsrGraph GraphReducer::get_or_build_reduced_graph_with_routes_to_the_boundary(bool inverse) const {
    if (reduction_->has_routes_to_the_boundary()) {
        return inverse ? reduced_inverse_graph : reduced_graph;
    }
    get_or_build_reduction_with_routes_to_the_boundary();
    const GraphReduction& reduction = *reduction_with_routes_to_the_boundary_;
    const ReducedGraphArrays& arrays = inverse ? reduction.reduced_inverse_graph : reduction.reduced_graph;
    return CsrGraph(reduction_with_routes_to_the_boundary_, arrays.node_first_edge_ids.data(),
                    arrays.edge_destination_node_ids.data(), arrays.weights_of_metrics[0].data(),
                    reduction_with_routes_to_the_boundary_->node_count,
                    static_cast<int64_t>(arrays.edge_destination_node_ids.size()));
}

void GraphReducer::drop_reduction() {
    ++change_count_;
    reduction_.reset();
    reduction_with_routes_to_the_boundary_.reset();
    second_level_graph_.reset();
    reduction_metric_id_ = 0;
    is_reduced = {};
    reduced_node_chain_ids = {};
    reduced_graph.clear();
    reduced_inverse_graph.clear();
    kept_graph_built_ = false;
    kept_node_ids_.clear();
    node_to_kept_id_.clear();
    kept_graph_.clear();
    kept_edge_reduction_edge_ids_.clear();
    kept_inverse_graph_built_ = false;
    kept_inverse_graph_.clear();
    kept_finite_weights_ready_.store(false, std::memory_order_release);
    kept_hidden_start_.clear();
    kept_hidden_len_.clear();
    kept_hidden_pool_.clear();
    second_level_marks_expanded_.clear();
}

void GraphReducer::ensure_kept_graph() const {
    if (kept_graph_built_ || !reduction_) {
        return;
    }
    std::lock_guard<std::mutex> lock(kept_cache_mutex_);
    if (kept_graph_built_ || !reduction_) {
        return;
    }
    const int n = static_cast<int>(is_reduced.size());
    kept_node_ids_.clear();
    node_to_kept_id_.assign(static_cast<size_t>(n), -1);
    kept_node_ids_.reserve(static_cast<size_t>(std::max(0, reduction_->kept_node_count)));
    for (int u = 0; u < n; ++u) {
        if (!is_reduced[u]) {
            node_to_kept_id_[u] = static_cast<int32_t>(kept_node_ids_.size());
            kept_node_ids_.push_back(u);
        }
    }

    const int k = static_cast<int>(kept_node_ids_.size());
    const auto f_off = reduced_graph.all_node_first_edge_ids();
    const auto f_dst = reduced_graph.all_edge_destination_node_ids();
    const auto f_w = reduced_graph.all_weights();

    std::vector<int32_t> kept_off;
    std::vector<int32_t> kept_dst;
    std::vector<double> kept_w;
    kept_edge_reduction_edge_ids_.clear();
    kept_off.reserve(static_cast<size_t>(k) + 1);
    kept_off.push_back(0);

    size_t est_edges = 0;
    for (int cu = 0; cu < k; ++cu) {
        const int u = kept_node_ids_[cu];
        est_edges += static_cast<size_t>(f_off[u + 1] - f_off[u]);
    }
    kept_dst.reserve(est_edges);
    kept_w.reserve(est_edges);
    kept_edge_reduction_edge_ids_.reserve(est_edges);

    for (int cu = 0; cu < k; ++cu) {
        const int u = kept_node_ids_[cu];
        const size_t row_start = kept_dst.size();
        for (int32_t e = f_off[u]; e < f_off[u + 1]; ++e) {
            const int32_t cv = node_to_kept_id_[f_dst[e]];
            if (cv < 0) {
                continue;
            }
            const double w = f_w[e];
            if (kept_dst.size() > row_start && kept_dst.back() == cv) {
                if (w < kept_w.back() || std::isnan(w)) {
                    kept_w.back() = w;
                    kept_edge_reduction_edge_ids_.back() = e;
                }
            } else {
                kept_dst.push_back(cv);
                kept_w.push_back(w);
                kept_edge_reduction_edge_ids_.push_back(e);
            }
        }
        check_edge_count(kept_dst.size());
        kept_off.push_back(static_cast<int32_t>(kept_dst.size()));
    }

    kept_graph_ = CsrGraph(std::move(kept_off), std::move(kept_dst), std::move(kept_w));
    kept_inverse_graph_built_ = false;
    kept_inverse_graph_.clear();
    kept_finite_weights_ready_.store(false, std::memory_order_release);
    kept_hidden_start_.clear();
    kept_hidden_len_.clear();
    kept_hidden_pool_.clear();
    kept_graph_built_ = true;
}

void GraphReducer::ensure_kept_inverse_graph() const {
    ensure_kept_graph();
    if (kept_inverse_graph_built_ || !kept_graph_built_) {
        return;
    }
    std::lock_guard<std::mutex> lock(kept_cache_mutex_);
    if (kept_inverse_graph_built_ || !kept_graph_built_) {
        return;
    }
    const int k = kept_graph_.size();
    const auto f_off = kept_graph_.all_node_first_edge_ids();
    const auto f_dst = kept_graph_.all_edge_destination_node_ids();
    const auto f_w = kept_graph_.all_weights();
    const size_t m = f_dst.size();

    std::vector<int32_t> inv_off(static_cast<size_t>(k) + 1, 0);
    for (size_t e = 0; e < m; ++e) {
        ++inv_off[static_cast<size_t>(f_dst[e]) + 1];
    }
    for (int v = 0; v < k; ++v) {
        inv_off[v + 1] += inv_off[v];
    }
    std::vector<int32_t> inv_dst(m);
    std::vector<double> inv_w(m);
    std::vector<int32_t> cursor = inv_off;
    for (int u = 0; u < k; ++u) {
        for (int32_t e = f_off[u]; e < f_off[u + 1]; ++e) {
            const int32_t pos = cursor[f_dst[e]]++;
            inv_dst[pos] = u;
            inv_w[pos] = f_w[e];
        }
    }
    kept_inverse_graph_ = CsrGraph(std::move(inv_off), std::move(inv_dst), std::move(inv_w));
    kept_inverse_graph_built_ = true;
}

void GraphReducer::append_kept_edge_hidden(int32_t kept_edge_id, std::vector<int>& out) const {
    const int32_t orig_e = kept_edge_reduction_edge_ids_[kept_edge_id];
    const auto& arr = reduction_->reduced_graph;
    const int nearest = arr.edge_nearest_hidden_node_ids[orig_e];
    if (nearest == -1) {
        return;
    }
    if (reduction_->has_routes_to_the_boundary()) {
        append_hidden_nodes(arr, orig_e, out);
        return;
    }
    std::lock_guard<std::mutex> lock(kept_cache_mutex_);
    if (kept_hidden_start_.empty()) {
        kept_hidden_start_.assign(kept_edge_reduction_edge_ids_.size(), -1);
        kept_hidden_len_.assign(kept_edge_reduction_edge_ids_.size(), 0);
    }
    if (kept_hidden_start_[kept_edge_id] < 0) {
        const int kept_v = arr.edge_destination_node_ids[orig_e];
        const int32_t chain_id = reduced_node_chain_ids[nearest];
        std::vector<int> rest = find_hidden_nodes_between(this->graph(), *reduction_, nearest, kept_v, chain_id);
        const int32_t start = static_cast<int32_t>(kept_hidden_pool_.size());
        kept_hidden_pool_.push_back(nearest);
        kept_hidden_pool_.insert(kept_hidden_pool_.end(), rest.begin(), rest.end());
        kept_hidden_start_[kept_edge_id] = start;
        kept_hidden_len_[kept_edge_id] = static_cast<int32_t>(rest.size()) + 1;
    }
    const int32_t start = kept_hidden_start_[kept_edge_id];
    const int32_t len = kept_hidden_len_[kept_edge_id];
    out.insert(out.end(), kept_hidden_pool_.data() + start, kept_hidden_pool_.data() + start + len);
}

void GraphReducer::append_expanded_kept_edges(int first_kept, const std::vector<int32_t>& kept_edge_ids,
                                              std::vector<int>& out) const {
    if (first_kept < 0) {
        return;
    }
    const auto kept_dst = kept_graph_.all_edge_destination_node_ids();
    out.push_back(kept_node_ids_[first_kept]);
    for (const int32_t kept_eid : kept_edge_ids) {
        append_kept_edge_hidden(kept_eid, out);
        out.push_back(kept_node_ids_[kept_dst[kept_eid]]);
    }
}

void GraphReducer::append_expanded_kept_nodes(const std::vector<int>& kept_nodes, std::vector<int>& out) const {
    if (kept_nodes.empty()) {
        return;
    }
    const auto k_off = kept_graph_.all_node_first_edge_ids();
    const auto k_dst = kept_graph_.all_edge_destination_node_ids();
    out.push_back(kept_node_ids_[kept_nodes[0]]);
    for (size_t i = 0; i + 1 < kept_nodes.size(); ++i) {
        const int cu = kept_nodes[i];
        const int cv = kept_nodes[i + 1];
        const auto row_begin = k_dst.begin() + k_off[cu];
        const auto row_end = k_dst.begin() + k_off[cu + 1];
        const auto it = std::lower_bound(row_begin, row_end, cv);
        if (it != row_end && *it == cv) {
            append_kept_edge_hidden(static_cast<int32_t>(it - k_dst.begin()), out);
        }
        out.push_back(kept_node_ids_[cv]);
    }
}

void GraphReducer::validate_non_negative_weights() const {
    const CsrGraph& g = this->graph();
    const auto off = g.all_node_first_edge_ids();
    const auto dst = g.all_edge_destination_node_ids();
    const auto w = g.all_weights();
    const int n = g.size();
    for (int u = 0; u < n; ++u) {
        for (int32_t e = off[u]; e < off[u + 1]; ++e) {
            if (!(w[e] >= 0.0)) {
                std::ostringstream message;
                message << "CHGraph and TNRGraph need edge weights of 0 or more: the edge from node " << u
                        << " to node " << dst[e] << " has the weight " << w[e]
                        << ". For a graph with a negative weight, use Graph.bellman_ford or Graph.dijkstra_negative.";
                throw std::invalid_argument(message.str());
            }
        }
    }
}

void GraphReducer::reset_cache() {
    GraphUtils::reset_cache();
    // A search on a reduced graph does not read the inverse graph. A search that needs it builds
    // it again (ensure_inverse_graph).
    inverse_graph.clear();
    inverse_graph_computed = false;
    drop_reduction();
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
                                                      std::optional<int32_t> max_node_count_of_chain) {
    const MarkNodesFunction mark_nodes =
        find_reduction_rule(reduction_rule).mark_nodes_of_the_first_level;
    this->ensure_inverse_graph();
    return mark_nodes(this->graph(), inverse_graph, iterations, max_node_count_of_chain);
}

void GraphReducer::add_second_level(int iterations, int32_t max_node_count_of_chain,
                                  RoutesToTheBoundary routes_to_the_boundary,
                                  std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges,
                                  int min_reduction_percent) {
    if (!reduction_ || !should_add_second_level(reduction_->kept_node_count, max_node_count_of_chain)) {
        return;
    }
    add_second_level_marked_by(
        [&](Graph& second_level_graph) {
            second_level_graph.ensure_inverse_graph();
            return mark_nodes_of_the_second_level(second_level_graph.graph(), second_level_graph.inverse_graph, iterations,
                                                max_node_count_of_chain);
        },
        routes_to_the_boundary, max_edge_count_of_node_to_remove_beaten_edges, true, min_reduction_percent);
}

void GraphReducer::add_second_level_from_marks(std::span<const uint8_t> node_is_reduced,
                                             RoutesToTheBoundary routes_to_the_boundary,
                                             std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges) {
    if (!reduction_) {
        return;
    }
    ensure_kept_graph();
    const size_t k = kept_node_ids_.size();
    add_second_level_marked_by(
        [&](Graph&) {
            if (node_is_reduced.size() == k) {
                return std::vector<uint8_t>(node_is_reduced.begin(), node_is_reduced.end());
            }
            std::vector<uint8_t> compact_marks(k, 0);
            for (size_t c = 0; c < k; ++c) {
                compact_marks[c] = node_is_reduced[kept_node_ids_[c]];
            }
            return compact_marks;
        },
        routes_to_the_boundary, max_edge_count_of_node_to_remove_beaten_edges, false);
}

std::optional<std::span<const uint8_t>> GraphReducer::get_second_level_marks() const {
    if (!reduction_ || !second_level_graph_ || !second_level_graph_->reduction_) {
        return std::nullopt;
    }
    std::lock_guard<std::mutex> lock(kept_cache_mutex_);
    const size_t n = static_cast<size_t>(reduction_->node_count);
    if (second_level_marks_expanded_.size() != n) {
        second_level_marks_expanded_.assign(n, 0);
        const auto l2_marks = second_level_graph_->is_reduced;
        for (size_t c = 0; c < kept_node_ids_.size(); ++c) {
            second_level_marks_expanded_[kept_node_ids_[c]] = l2_marks[c];
        }
    }
    return std::span<const uint8_t>(second_level_marks_expanded_);
}

std::optional<int> GraphReducer::get_second_level_kept_node_count() const {
    if (!reduction_ || !second_level_graph_ || !second_level_graph_->reduction_) {
        return std::nullopt;
    }
    return second_level_graph_->reduction_->kept_node_count;
}

void GraphReducer::add_second_level_marked_by(const std::function<std::vector<uint8_t>(Graph&)>& mark_nodes,
                                            RoutesToTheBoundary routes_to_the_boundary,
                                            std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges,
                                            bool skip_if_empty_marks,
                                            int min_reduction_percent) {
    try {
        ensure_kept_graph();
        auto second_level_graph = std::make_shared<Graph>();
        second_level_graph->set_graph(kept_graph_);
        const std::vector<uint8_t> node_is_reduced = mark_nodes(*second_level_graph);
        if (skip_if_empty_marks || min_reduction_percent > 0) {
            const size_t marked_count = static_cast<size_t>(
                std::count_if(node_is_reduced.begin(), node_is_reduced.end(), [](uint8_t m) { return m != 0; }));
            if (marked_count == 0) {
                return;
            }
            if (min_reduction_percent > 0 &&
                marked_count * 100 < node_is_reduced.size() * static_cast<size_t>(min_reduction_percent)) {
                return;
            }
        }
        second_level_graph->reduce_with(
            second_level_graph->build_reduction_from_marks(node_is_reduced, routes_to_the_boundary, true,
                                                         max_edge_count_of_node_to_remove_beaten_edges),
            0);
        second_level_graph_ = std::move(second_level_graph);
        second_level_marks_expanded_.clear();
    } catch (...) {
        // An error of a higher level leaves the graph not reduced, as an error of the first
        // level does.
        this->reset_cache();
        throw;
    }
}

void GraphReducer::build_configured_reduction() {
    const ReductionSettings settings = *reduction_settings_;
    try {
        reduce_with(build_reduction_from_marks(
                        mark_reduced_nodes(settings.iterations, settings.reduction_rule,
                                           settings.max_node_count_of_chain_of_each_level[0]),
                        settings.routes_to_the_boundary_of_each_level[0], false,
                        settings.max_edge_count_of_node_to_remove_beaten_edges_of_each_level[0]),
                    0);
        const bool auto_levels = (settings.level_count == -1);
        const int max_levels = auto_levels ? MAX_AUTO_LEVEL_COUNT : settings.level_count;
        const int min_pct = auto_levels ? MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL : 0;
        Graph* current = static_cast<Graph*>(this);
        for (int level_idx = 1; level_idx < max_levels; ++level_idx) {
            const int slot = auto_levels ? 1 : level_idx;
            const int32_t chain_limit = *settings.max_node_count_of_chain_of_each_level[slot];
            if (auto_levels && (!current->get_reduction() ||
                                !should_add_auto_level(current->get_reduction()->kept_node_count, chain_limit))) {
                break;
            }
            current->add_second_level(
                settings.iterations,
                chain_limit,
                settings.routes_to_the_boundary_of_each_level[slot],
                settings.max_edge_count_of_node_to_remove_beaten_edges_of_each_level[slot],
                min_pct);
            if (!current->get_second_level_graph()) {
                break;
            }
            current = current->get_second_level_graph().get();
        }
    } catch (...) {
        reduction_settings_.reset();
        this->reset_cache();
        throw;
    }
}

void GraphReducer::create_reduction(const ReductionSettings& new_settings, bool lazy) {
    // count_threads_for_tasks throws for a wrong value of SCGRAPH_MAX_THREADS. It runs here,
    // before the graph drops its reduction, so a wrong value leaves the graph unchanged.
    count_threads_for_tasks(1);
    if (new_settings.iterations == 0) {
        remove_reduction();
        return;
    }
    if (!reduction_settings_ || *reduction_settings_ != new_settings) {
        reduction_settings_ = new_settings;
        this->reset_cache();
    }
    if (!lazy) {
        ensure_reduction();
    }
}

void GraphReducer::remove_reduction() {
    const bool had_reduction = (reduction_ != nullptr);
    reduction_settings_.reset();
    if (had_reduction) {
        this->reset_cache();
    }
}

std::shared_ptr<GraphReduction> GraphReducer::build_reduction_from_marks(
    std::span<const uint8_t> node_is_reduced, RoutesToTheBoundary routes_to_the_boundary, bool is_higher_level,
    std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges) {
    this->ensure_inverse_graph();
    const auto view = [](const CsrGraph& rows) {
        return GraphEdgeArrays{rows.all_node_first_edge_ids(), rows.all_edge_destination_node_ids(), {rows.all_weights()}};
    };
    // A search on the reduced graphs does not read the inverse graph, so the kernel frees it
    // when it has read it. A search that needs it builds it again (ensure_inverse_graph).
    return build_graph_reduction(
        view(this->graph()), view(inverse_graph), node_is_reduced,
        [this] {
            inverse_graph.clear();
            inverse_graph_computed = false;
        },
        routes_to_the_boundary, is_higher_level, max_edge_count_of_node_to_remove_beaten_edges);
}

std::vector<int> GraphReducer::expand_path(const std::vector<int>& path) const {
    return reduction_ ? expand_path(path, *reduction_) : path;
}

std::vector<int> GraphReducer::expand_path(const std::vector<int>& path, const GraphReduction& reduction) const {
    std::vector<int> new_path;
    for (size_t i = 0; i + 1 < path.size(); ++i) {
        int u = path[i];
        int v = path[i + 1];
        new_path.push_back(u);
        std::vector<int> hidden = find_hidden_nodes(u, v, false, reduction);
        if (hidden.empty()) {
            hidden = find_hidden_nodes(v, u, true, reduction);
        }
        new_path.insert(new_path.end(), hidden.begin(), hidden.end());
    }
    if (!path.empty()) {
        new_path.push_back(path.back());
    }
    return new_path;
}

std::vector<int> GraphReducer::hidden_nodes_of_edge(int32_t edge_id, bool inverse) const {
    std::vector<int> path;
    append_hidden_nodes(inverse ? reduction_->reduced_inverse_graph : reduction_->reduced_graph, edge_id, path);
    if (inverse) {
        std::reverse(path.begin(), path.end());
    }
    return path;
}

std::vector<int> GraphReducer::find_hidden_nodes(int node_id, int kept_node_id, bool inverse,
                                                 const GraphReduction& reduction) const {
    const ReducedGraphArrays& reduced_graph_arrays = inverse ? reduction.reduced_inverse_graph : reduction.reduced_graph;
    // A reduction holds one weight for each edge in each of its metrics. The graph reads its
    // reduction with the weights of its metric reduction_metric_id_. The second reduction has one
    // metric, with the id 0, and this metric holds the weights of the graph.
    const std::span<const double> weights =
        reduced_graph_arrays.weights_of_metrics[&reduction == reduction_.get() ? reduction_metric_id_ : 0];
    if (reduction.has_routes_to_the_boundary()) {
        const int32_t edge_id = find_reduced_edge(reduced_graph_arrays, weights, node_id, kept_node_id);
        std::vector<int> hidden_node_ids;
        if (edge_id != -1) {
            append_hidden_nodes(reduced_graph_arrays, edge_id, hidden_node_ids);
            if (inverse) {
                std::reverse(hidden_node_ids.begin(), hidden_node_ids.end());
            }
        }
        return hidden_node_ids;
    }
    // Without routes to the boundary, a search inside the chain finds the route again. Only the
    // reduction that the graph reads can have no routes to the boundary.
    const CsrGraph& edges = this->graph();
    if (is_reduced[node_id]) {
        const int32_t chain_id = reduced_node_chain_ids[node_id];
        return inverse ? find_hidden_nodes_between(edges, *reduction_, kept_node_id, node_id, chain_id)
                       : find_hidden_nodes_between(edges, *reduction_, node_id, kept_node_id, chain_id);
    }
    const int32_t edge_id = find_reduced_edge(reduced_graph_arrays, weights, node_id, kept_node_id);
    if (edge_id == -1) {
        return {};
    }
    const int nearest_hidden_node_id = reduced_graph_arrays.edge_nearest_hidden_node_ids[edge_id];
    if (nearest_hidden_node_id == -1) {
        return {};
    }
    // The hidden nodes are the nearest hidden node of the edge, and the rest of the route on its
    // other side.
    const int32_t chain_id = reduced_node_chain_ids[nearest_hidden_node_id];
    std::vector<int> hidden_node_ids =
        inverse ? find_hidden_nodes_between(edges, *reduction_, kept_node_id, nearest_hidden_node_id, chain_id)
                : find_hidden_nodes_between(edges, *reduction_, nearest_hidden_node_id, kept_node_id, chain_id);
    hidden_node_ids.insert(inverse ? hidden_node_ids.end() : hidden_node_ids.begin(), nearest_hidden_node_id);
    return hidden_node_ids;
}

std::vector<std::pair<int, double>> GraphReducer::get_reduced_row(int node_id, bool inverse) const {
    std::vector<std::pair<int, double>> row;
    if (is_reduced[node_id] && !reduction_->has_routes_to_the_boundary()) {
        for (const RouteToTheBoundary& route : find_routes_to_the_boundary(this->graph(), *reduction_, node_id, inverse)) {
            row.emplace_back(route.kept_node_id, route.weight);
        }
        return row;
    }
    // The edges to one kept node follow each other in a row, when the reduction has several metrics.
    for (const auto& [kept_node_id, weight] : (inverse ? reduced_inverse_graph : reduced_graph)[node_id]) {
        if (!row.empty() && row.back().first == kept_node_id) {
            row.back().second = std::min(row.back().second, weight);
        } else {
            row.emplace_back(kept_node_id, weight);
        }
    }
    return row;
}

std::vector<std::unordered_map<int, double>> GraphReducer::get_reduced_graph() const {
    return rows_to_dictionaries(get_or_build_reduced_graph_with_routes_to_the_boundary(false));
}

std::vector<std::unordered_map<int, double>> GraphReducer::get_reduced_inverse_graph() const {
    return rows_to_dictionaries(get_or_build_reduced_graph_with_routes_to_the_boundary(true));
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

std::shared_ptr<CHGraph> GraphReducer::create_kept_ch_graph(
    std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit,
    const std::vector<int32_t>* to_orig) const {
    std::function<double(CHGraph*, int)> kept_heuristic = nullptr;
    if (heuristic_fn) {
        const std::vector<int32_t> map = to_orig ? *to_orig : kept_node_ids_;
        kept_heuristic = [map, heuristic_fn](CHGraph* ch, int kept_id) {
            return heuristic_fn(ch, map[kept_id]);
        };
    }
    return std::make_shared<CHGraph>(kept_graph_, settled_limit, std::move(kept_heuristic));
}

std::shared_ptr<TNRGraph> GraphReducer::create_kept_tnr_graph(
    int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit,
    const std::vector<int32_t>* to_orig) const {
    const int k = static_cast<int>(kept_node_ids_.size());
    const int n_transit = std::min(num_transit_nodes, std::max(1, k));
    std::function<double(CHGraph*, int)> kept_heuristic = nullptr;
    if (heuristic_fn) {
        const std::vector<int32_t> map = to_orig ? *to_orig : kept_node_ids_;
        kept_heuristic = [map, heuristic_fn](CHGraph* ch, int kept_id) {
            return heuristic_fn(ch, map[kept_id]);
        };
    }
    return std::make_shared<TNRGraph>(kept_graph_, settled_limit, n_transit, std::move(kept_heuristic));
}

std::shared_ptr<CHGraph> GraphReducer::create_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (reduction_) {
        const CsrGraph fwd = get_or_build_reduced_graph_with_routes_to_the_boundary(false);
        const CsrGraph bwd = get_or_build_reduced_graph_with_routes_to_the_boundary(true);
        return std::make_shared<CHGraph>(fwd, settled_limit, wrap_heuristic(heuristic_fn), &bwd);
    }
    return std::make_shared<CHGraph>(this->graph(), settled_limit, heuristic_fn);
}

std::shared_ptr<TNRGraph> GraphReducer::create_tnr_graph(int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (reduction_) {
        // Transit nodes are the last contracted, and reduced nodes are contracted
        // first: no more transit nodes than nodes left
        const int n_transit = std::min(num_transit_nodes, std::max(1, reduction_->kept_node_count));
        const CsrGraph fwd = get_or_build_reduced_graph_with_routes_to_the_boundary(false);
        const CsrGraph bwd = get_or_build_reduced_graph_with_routes_to_the_boundary(true);
        return std::make_shared<TNRGraph>(fwd, settled_limit, n_transit, wrap_heuristic(heuristic_fn), &bwd);
    }
    return std::make_shared<TNRGraph>(this->graph(), settled_limit, num_transit_nodes, heuristic_fn);
}
