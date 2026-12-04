#include <functional>
#include <algorithm>
#include <stdexcept>
#include "graph_reducer.hpp"
#include "star_triangle_graph_reducer.hpp"
#include "star_mesh_graph_reducer.hpp"
#include "pass_through_graph_reducer.hpp"
#include "contraction_hierarchies.hpp"
#include "transit_node_routing.hpp"
#include "tasks_on_threads.hpp"

namespace {

using MarkNodesFunction = std::vector<uint8_t> (*)(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                                   std::optional<int32_t> max_node_count_of_chain);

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
// std::invalid_argument for a count of iterations below -1 or an unknown reduction rule. The
// binding checks max_node_count_of_chain (graph_bindings.cpp).
MarkNodesFunction find_mark_nodes_function(int iterations, const std::string& reduction_rule) {
    if (iterations < -1) {
        throw std::invalid_argument("iterations must be -1 or more, not " + std::to_string(iterations));
    }
    if (reduction_rule == "star_triangle") {
        return mark_nodes_to_reduce<has_no_more_new_edges_than_edges>;
    }
    if (reduction_rule == "star_mesh") {
        return mark_nodes_to_reduce<has_no_more_missing_edges_than_edges>;
    }
    if (reduction_rule != "pass_through") {
        throw std::invalid_argument("reduction_rule must be 'star_triangle', 'star_mesh' or 'pass_through', not '" +
                                    reduction_rule + "'");
    }
    return mark_nodes_to_reduce<is_pass_through_node>;
}

// MIN_GRAPH_NODE_COUNT_TO_OMIT_ROUTES_TO_THE_BOUNDARY is the smallest node count of a graph whose
// reduction omits its routes to the boundary (graph_reduction.hpp). A query on such a reduction
// does a search in the chain of its origin and of its destination. On a large graph, this search
// is fast in relation to the search of the query, and the omitted routes are most of the memory
// of the reduction. On a small graph, a query reads stored routes faster than it does a search
// in a chain.
constexpr int MIN_GRAPH_NODE_COUNT_TO_OMIT_ROUTES_TO_THE_BOUNDARY = 1 << 18;

// MAX_NODE_COUNT_OF_CHAIN_TO_OMIT_ROUTES_TO_THE_BOUNDARY is the largest limit of a chain for which
// a reduction omits its routes to the boundary. A query searches a chain of this size quickly
// (searches_in_chain.hpp). It is the default limit, so that the default reduction of a large
// graph omits these routes.
constexpr int32_t MAX_NODE_COUNT_OF_CHAIN_TO_OMIT_ROUTES_TO_THE_BOUNDARY = DEFAULT_MAX_NODE_COUNT_OF_CHAIN;

// This function tells whether a reduction can omit its routes to the boundary.
// `max_node_count_of_chain` is the limit of the chains of the marks, or no value when the chains
// have no known limit. `node_count` is the node count of the graph.
bool can_omit_routes_to_the_boundary(std::optional<int32_t> max_node_count_of_chain, int node_count) {
    return max_node_count_of_chain && *max_node_count_of_chain <= MAX_NODE_COUNT_OF_CHAIN_TO_OMIT_ROUTES_TO_THE_BOUNDARY &&
           node_count >= MIN_GRAPH_NODE_COUNT_TO_OMIT_ROUTES_TO_THE_BOUNDARY;
}

}  // namespace

const GraphReduction& GraphReducer::get_or_build_reduction_with_routes_to_the_boundary() const {
    if (reduction_->has_routes_to_the_boundary()) {
        return *reduction_;
    }
    if (!reduction_with_routes_to_the_boundary_) {
        const CsrGraph& rows = this->graph();
        reduction_with_routes_to_the_boundary_ = build_graph_reduction(
            GraphEdgeArrays{rows.all_node_first_edge_ids(), rows.all_edge_destination_node_ids(), {rows.all_weights()}},
            is_reduced);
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

void GraphReducer::reset_cache() {
    GraphUtils::reset_cache();
    // A search on a reduced graph does not read the inverse graph. A search that needs it builds
    // it again (ensure_inverse_graph).
    inverse_graph.clear();
    inverse_graph_computed = false;
    reduction_.reset();
    reduction_with_routes_to_the_boundary_.reset();
    reduction_metric_id_ = 0;
    is_reduced = {};
    reduced_node_chain_ids = {};
    reduced_graph.clear();
    reduced_inverse_graph.clear();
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
    const MarkNodesFunction mark_nodes = find_mark_nodes_function(iterations, reduction_rule);
    this->ensure_inverse_graph();
    return mark_nodes(this->graph(), inverse_graph, iterations, max_node_count_of_chain);
}

void GraphReducer::reduce(int iterations, const std::string& reduction_rule,
                          std::optional<int32_t> max_node_count_of_chain) {
    // The arguments are checked before the graph drops its reduction
    find_mark_nodes_function(iterations, reduction_rule);
    // count_threads_for_tasks throws for a wrong value of SCGRAPH_MAX_THREADS. It runs here, before the
    // graph drops its reduction, so that a wrong value leaves the graph as it was.
    count_threads_for_tasks(1);
    this->reset_cache();
    if (iterations != 0) {
        reduce_with(build_reduction_from_marks(mark_reduced_nodes(iterations, reduction_rule, max_node_count_of_chain),
                                               max_node_count_of_chain),
                    0);
    }
}

std::shared_ptr<GraphReduction> GraphReducer::build_reduction_from_marks(std::span<const uint8_t> node_is_reduced,
                                                                         std::optional<int32_t> max_node_count_of_chain) {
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
        can_omit_routes_to_the_boundary(max_node_count_of_chain, this->graph().size()));
}

std::vector<int> GraphReducer::expand_path(const std::vector<int>& path) const {
    if (!reduction_) {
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
    std::vector<int> path;
    append_hidden_nodes(inverse ? reduction_->reduced_inverse_graph : reduction_->reduced_graph, edge_id, path);
    if (inverse) {
        std::reverse(path.begin(), path.end());
    }
    return path;
}

std::vector<int> GraphReducer::hidden_nodes(int node_id, int kept_node_id, bool inverse) const {
    if (reduction_->has_routes_to_the_boundary()) {
        const int32_t edge_id = find_reduced_edge(node_id, kept_node_id, inverse);
        return edge_id == -1 ? std::vector<int>() : hidden_nodes_of_edge(edge_id, inverse);
    }
    // Without routes to the boundary, a search inside the chain finds the route again
    const CsrGraph& edges = this->graph();
    if (is_reduced[node_id]) {
        const int32_t chain_id = reduced_node_chain_ids[node_id];
        return inverse ? find_hidden_nodes_between(edges, *reduction_, kept_node_id, node_id, chain_id)
                       : find_hidden_nodes_between(edges, *reduction_, node_id, kept_node_id, chain_id);
    }
    const int32_t edge_id = find_reduced_edge(node_id, kept_node_id, inverse);
    if (edge_id == -1) {
        return {};
    }
    const int nearest_hidden_node_id =
        (inverse ? reduction_->reduced_inverse_graph : reduction_->reduced_graph).edge_nearest_hidden_node_ids[edge_id];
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
        return std::make_shared<CHGraph>(get_reduced_graph(), settled_limit, wrap_heuristic(heuristic_fn), get_reduced_inverse_graph());
    }
    return std::make_shared<CHGraph>(get_graph(), settled_limit, heuristic_fn);
}

std::shared_ptr<TNRGraph> GraphReducer::create_tnr_graph(int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (reduction_) {
        // Transit nodes are the last contracted, and reduced nodes are contracted
        // first: no more transit nodes than nodes left
        int n_transit = std::min(num_transit_nodes, std::max(1, reduction_->kept_node_count));
        return std::make_shared<TNRGraph>(get_reduced_graph(), settled_limit, n_transit, wrap_heuristic(heuristic_fn), get_reduced_inverse_graph());
    }
    return std::make_shared<TNRGraph>(get_graph(), settled_limit, num_transit_nodes, heuristic_fn);
}
