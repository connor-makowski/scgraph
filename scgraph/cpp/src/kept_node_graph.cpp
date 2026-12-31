// The search for the Pareto paths of a reduced geograph is explained in kept_node_graph.hpp.
// Read it first.
#include "kept_node_graph.hpp"
#include <algorithm>
#include <unordered_map>
#include "searches_in_chain.hpp"

std::array<std::vector<int32_t>, 4> build_kept_node_graph(const GraphReduction& reduction) {
    const ReducedGraphArrays& graph = reduction.reduced_graph;
    // 1. The id of each kept node in the graph of the kept nodes, -1 for a reduced node
    std::vector<int32_t> kept_node_ids, node_kept_ids(reduction.node_count, -1);
    for (int32_t node_id = 0; node_id < reduction.node_count; ++node_id) {
        if (!reduction.node_is_reduced[node_id]) {
            node_kept_ids[node_id] = static_cast<int32_t>(kept_node_ids.size());
            kept_node_ids.push_back(node_id);
        }
    }
    // 2. The row of each kept node
    std::vector<int32_t> node_first_edge_ids{0}, edge_destination_node_ids, edge_reduction_edge_ids;
    for (const int32_t node_id : kept_node_ids) {
        for (int32_t edge_id = graph.node_first_edge_ids[node_id]; edge_id < graph.node_first_edge_ids[node_id + 1]; ++edge_id) {
            edge_destination_node_ids.push_back(node_kept_ids[graph.edge_destination_node_ids[edge_id]]);
            edge_reduction_edge_ids.push_back(edge_id);
        }
        node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
    }
    return {std::move(kept_node_ids), std::move(node_first_edge_ids), std::move(edge_destination_node_ids),
            std::move(edge_reduction_edge_ids)};
}

namespace {

// One edge that a query adds: from the node origin_id to the node destination_id, for the
// edge reduction_edge_id of reduced_graph, or of reduced_inverse_graph if is_inverse. An edge
// of the network in the chain of a reduced end has the reduction_edge_id -1 and its
// network_edge_id.
struct AddedEdge {
    int32_t origin_id;
    int32_t destination_id;
    int32_t reduction_edge_id;
    bool is_inverse;
    int32_t network_edge_id;
};

}  // namespace

std::pair<std::vector<std::vector<int32_t>>, double> find_pareto_paths_on_reduction(
    const KeptNodeGraph& kept_node_graph, const GraphReduction& reduction,
    const std::vector<std::span<const double>>& weights_of_metrics,
    const std::vector<std::span<const double>>& inverse_weights_of_metrics, const GraphEdgeArrays& network_edges,
    const std::vector<int64_t>& origin_node_ids, const std::vector<int64_t>& destination_node_ids, int64_t max_paths,
    double dominance_tolerance, int64_t max_search_labels, const std::function<void()>& raise_if_interrupted) {
    const ReducedGraphArrays& graph = reduction.reduced_graph;
    const ReducedGraphArrays& inverse_graph = reduction.reduced_inverse_graph;
    const std::span<const int32_t> kept_node_ids = kept_node_graph.kept_node_ids;
    const size_t metric_count = weights_of_metrics.size();
    const int32_t graph_node_count = static_cast<int32_t>(kept_node_graph.node_first_edge_ids.size()) - 1;
    const size_t graph_edge_count = kept_node_graph.edge_destination_node_ids.size();

    // 1. The node of each end, and the edges that the reduced ends add. The query adds its
    // added nodes after the graph of the kept nodes. added_node_ids[k] is the node id of the
    // added node graph_node_count + k.
    std::vector<int32_t> added_node_ids;
    std::vector<AddedEdge> added_edges;
    const auto add_node = [&](int32_t node_id) {
        added_node_ids.push_back(node_id);
        return graph_node_count + static_cast<int32_t>(added_node_ids.size()) - 1;
    };
    const auto find_kept_id = [&](int32_t node_id) {
        return static_cast<int32_t>(std::lower_bound(kept_node_ids.begin(), kept_node_ids.end(), node_id) - kept_node_ids.begin());
    };
    // The edges of the row of a reduced end, in one reduced graph
    const auto add_row = [&](const ReducedGraphArrays& row_graph, int32_t node_id, int32_t added_node_id,
                             bool is_inverse) {
        for (int32_t edge_id = row_graph.node_first_edge_ids[node_id]; edge_id < row_graph.node_first_edge_ids[node_id + 1];
             ++edge_id) {
            const int32_t kept_id = find_kept_id(row_graph.edge_destination_node_ids[edge_id]);
            added_edges.push_back(
                {is_inverse ? kept_id : added_node_id, is_inverse ? added_node_id : kept_id, edge_id, is_inverse, -1});
        }
    };
    // added_node_id_of_each_reduced_node gives the id in the query of each added node, by its
    // node id. Without routes to the boundary, every reduced node of the chain of a reduced end
    // is an added node (THE ENDS OF A REDUCTION WITHOUT ROUTES TO THE BOUNDARY).
    std::unordered_map<int32_t, int32_t> added_node_id_of_each_reduced_node;
    const auto find_query_id = [&](int32_t node_id) {
        return reduction.node_is_reduced[node_id] ? added_node_id_of_each_reduced_node.at(node_id)
                                                  : find_kept_id(node_id);
    };
    const auto add_chain = [&](int32_t node_id, bool is_destination) {
        // A reduced end that is already an added node is in a chain that the query holds
        if (added_node_id_of_each_reduced_node.contains(node_id)) {
            return;
        }
        const int32_t chain_id = reduction.node_chain_ids[node_id];
        const std::span<const int32_t> reduced_node_ids = get_nodes_of_the_chain(
            reduction.index_of_the_first_reduced_node_of_each_chain, reduction.reduced_node_ids_of_all_chains, chain_id);
        for (const int32_t reduced_node_id : reduced_node_ids) {
            added_node_id_of_each_reduced_node[reduced_node_id] = add_node(reduced_node_id);
        }
        const auto is_in_the_chain = [&](int32_t node_id) {
            return reduction.node_is_reduced[node_id] && reduction.node_chain_ids[node_id] == chain_id;
        };
        // A route from a reduced origin leaves the chain at a kept node. A route to a reduced
        // destination enters the chain from a kept node. An edge to a reduced node of another
        // chain is closed to the travel profile of the reduction: the query leaves it out.
        const auto add_edges_from = [&](int32_t from_node_id) {
            for (int32_t edge_id = network_edges.node_first_edge_ids[from_node_id];
                 edge_id < network_edges.node_first_edge_ids[from_node_id + 1]; ++edge_id) {
                const int32_t to_node_id = network_edges.edge_destination_node_ids[edge_id];
                if (is_in_the_chain(to_node_id) || (!is_destination && !reduction.node_is_reduced[to_node_id])) {
                    added_edges.push_back(
                        {find_query_id(from_node_id), find_query_id(to_node_id), -1, false, edge_id});
                }
            }
        };
        for (const int32_t reduced_node_id : reduced_node_ids) {
            add_edges_from(reduced_node_id);
        }
        for (const int32_t inbound_node_id :
             is_destination ? get_nodes_of_the_chain(reduction.index_of_the_first_inbound_node_of_each_chain,
                                                     reduction.inbound_node_ids_of_all_chains, chain_id)
                            : std::span<const int32_t>{}) {
            add_edges_from(inbound_node_id);
        }
    };
    // add_query_end gives one end of the query its id, and adds what this end needs
    const auto add_query_end = [&](int64_t node_id, bool is_destination, std::vector<int64_t>& query_end_ids) {
        if (!reduction.node_is_reduced[node_id]) {
            query_end_ids.push_back(find_kept_id(static_cast<int32_t>(node_id)));
        } else if (!reduction.has_routes_to_the_boundary()) {
            add_chain(static_cast<int32_t>(node_id), is_destination);
            query_end_ids.push_back(added_node_id_of_each_reduced_node.at(static_cast<int32_t>(node_id)));
        } else {
            const int32_t added_node_id = add_node(static_cast<int32_t>(node_id));
            query_end_ids.push_back(added_node_id);
            add_row(is_destination ? inverse_graph : graph, static_cast<int32_t>(node_id), added_node_id, is_destination);
        }
    };
    std::vector<int64_t> query_origin_ids, query_destination_ids;
    for (const int64_t node_id : origin_node_ids) {
        add_query_end(node_id, false, query_origin_ids);
    }
    for (const int64_t node_id : destination_node_ids) {
        add_query_end(node_id, true, query_destination_ids);
    }

    // 2. The arrays of the query. They hold each row of the graph of the kept nodes, followed by
    // the edges that the query adds to this row, in the order in which they were added. The
    // rows of the added nodes come last. With no reduced end, the query reads the arrays of the
    // graph of the kept nodes. An added node can have no edge in the query. So has_reduced_end
    // reads the added nodes, not the added edges.
    const bool has_reduced_end = !added_node_ids.empty();
    const int32_t query_node_count = graph_node_count + static_cast<int32_t>(added_node_ids.size());
    std::vector<int32_t> added_edge_counts(query_node_count + 1, 0), added_edge_ids(added_edges.size());
    for (const AddedEdge& edge : added_edges) ++added_edge_counts[edge.origin_id + 1];
    for (int32_t node_id = 0; node_id < query_node_count; ++node_id) added_edge_counts[node_id + 1] += added_edge_counts[node_id];
    std::vector<int32_t> next_added_ids(added_edge_counts.begin(), added_edge_counts.end() - 1);
    for (size_t added_id = 0; added_id < added_edges.size(); ++added_id) {
        added_edge_ids[next_added_ids[added_edges[added_id].origin_id]++] = static_cast<int32_t>(added_id);
    }
    std::span<const int32_t> node_first_edge_ids = kept_node_graph.node_first_edge_ids;
    std::span<const int32_t> edge_destination_node_ids = kept_node_graph.edge_destination_node_ids;
    std::vector<int32_t> query_first_edge_ids, query_destination_ids_of_edges;
    // The edge of the reduction of each edge of the query and whether it is an edge of
    // reduced_inverse_graph; the graph of the kept nodes gives them for its own edges
    std::vector<int32_t> query_reduction_edge_ids;
    std::vector<char> query_edge_is_inverse;
    std::vector<std::vector<double>> query_weights(metric_count);
    const size_t query_edge_count = graph_edge_count + added_edges.size();
    for (std::vector<double>& weights : query_weights) weights.reserve(query_edge_count);
    const auto append_edge = [&](int32_t destination_id, int32_t reduction_edge_id, bool is_inverse,
                                 int32_t network_edge_id) {
        query_destination_ids_of_edges.push_back(destination_id);
        query_reduction_edge_ids.push_back(reduction_edge_id);
        query_edge_is_inverse.push_back(is_inverse);
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
            const auto& weights = is_inverse ? inverse_weights_of_metrics[metric_id] : weights_of_metrics[metric_id];
            query_weights[metric_id].push_back(network_edge_id == -1 ? weights[reduction_edge_id]
                                                                     : network_edges.weights_of_metrics[metric_id][network_edge_id]);
        }
    };
    if (!has_reduced_end) {
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
            for (const int32_t reduction_edge_id : kept_node_graph.edge_reduction_edge_ids) {
                query_weights[metric_id].push_back(weights_of_metrics[metric_id][reduction_edge_id]);
            }
        }
    } else {
        query_first_edge_ids.reserve(query_node_count + 1);
        query_destination_ids_of_edges.reserve(query_edge_count);
        query_reduction_edge_ids.reserve(query_edge_count);
        query_edge_is_inverse.reserve(query_edge_count);
        query_first_edge_ids.push_back(0);
        for (int32_t node_id = 0; node_id < query_node_count; ++node_id) {
            if (node_id < graph_node_count) {
                for (int32_t edge_id = node_first_edge_ids[node_id]; edge_id < node_first_edge_ids[node_id + 1]; ++edge_id) {
                    append_edge(edge_destination_node_ids[edge_id], kept_node_graph.edge_reduction_edge_ids[edge_id], false,
                                -1);
                }
            }
            for (int32_t id = added_edge_counts[node_id]; id < added_edge_counts[node_id + 1]; ++id) {
                const AddedEdge& edge = added_edges[added_edge_ids[id]];
                append_edge(edge.destination_id, edge.reduction_edge_id, edge.is_inverse, edge.network_edge_id);
            }
            query_first_edge_ids.push_back(static_cast<int32_t>(query_destination_ids_of_edges.size()));
        }
        node_first_edge_ids = query_first_edge_ids;
        edge_destination_node_ids = query_destination_ids_of_edges;
    }

    // 3. The search
    std::vector<std::span<const double>> query_weight_spans(query_weights.begin(), query_weights.end());
    auto [paths, first_key_at_stop] =
        find_pareto_paths_gap_by_gap(node_first_edge_ids, edge_destination_node_ids, query_weight_spans, query_origin_ids,
                                     query_destination_ids, max_paths, dominance_tolerance, max_search_labels,
                                     raise_if_interrupted);

    // 4. The nodes of the network of each path. Each edge of the reduction that the path
    // takes gives its hidden nodes.
    const auto get_network_node_id = [&](int32_t node_id) {
        return node_id < graph_node_count ? kept_node_ids[node_id] : added_node_ids[node_id - graph_node_count];
    };
    // hidden_node_ids_of_each_contracted_edge holds the hidden nodes of each contracted edge
    // that a path takes, without routes to the boundary. So an edge of several paths is
    // expanded once.
    std::unordered_map<int32_t, std::vector<int32_t>> hidden_node_ids_of_each_contracted_edge;
    std::vector<double> weights_of_the_edge(metric_count);
    std::vector<std::vector<int32_t>> network_paths;
    for (const auto& [query_node_ids, edge_ids] : paths) {
        std::vector<int32_t> node_ids{get_network_node_id(query_node_ids[0])};
        for (const int32_t edge_id : edge_ids) {
            const int32_t reduction_edge_id =
                has_reduced_end ? query_reduction_edge_ids[edge_id] : kept_node_graph.edge_reduction_edge_ids[edge_id];
            if (reduction_edge_id == -1) {
                // An edge of the network in the chain of a reduced end has no hidden node
            } else if (!reduction.has_routes_to_the_boundary() && graph.edge_nearest_hidden_node_ids[reduction_edge_id] != -1) {
                const auto [found, is_new] = hidden_node_ids_of_each_contracted_edge.try_emplace(reduction_edge_id);
                if (is_new) {
                    for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                        weights_of_the_edge[metric_id] = weights_of_metrics[metric_id][reduction_edge_id];
                    }
                    found->second = find_hidden_nodes_of_contracted_edge(
                        network_edges, reduction,
                        reduction.node_chain_ids[graph.edge_nearest_hidden_node_ids[reduction_edge_id]], node_ids.back(),
                        get_network_node_id(edge_destination_node_ids[edge_id]), weights_of_the_edge);
                }
                node_ids.insert(node_ids.end(), found->second.begin(), found->second.end());
            } else if (has_reduced_end && query_edge_is_inverse[edge_id]) {
                const size_t first_hidden = node_ids.size();
                append_hidden_nodes(inverse_graph, reduction_edge_id, node_ids);
                std::reverse(node_ids.begin() + first_hidden, node_ids.end());
            } else {
                append_hidden_nodes(graph, reduction_edge_id, node_ids);
            }
            node_ids.push_back(get_network_node_id(edge_destination_node_ids[edge_id]));
        }
        network_paths.push_back(std::move(node_ids));
    }
    return {std::move(network_paths), first_key_at_stop};
}
