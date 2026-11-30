// The search for the Pareto paths of a reduced geograph is explained in kept_node_graph.hpp.
// Read it first.
#include "kept_node_graph.hpp"
#include <algorithm>
#include <stdexcept>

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
    const int32_t kept_node_count = static_cast<int32_t>(kept_node_ids.size());
    // 2. The row of each kept node. A parallel edge goes to a new parallel edge node.
    // parallel_edge_node_destination_ids gives the kept node at the end of the second half of
    // each parallel edge, by parallel edge node, from the id kept_node_count.
    std::vector<int32_t> node_first_edge_ids{0}, edge_destination_node_ids, edge_reduction_edge_ids,
        parallel_edge_node_destination_ids;
    for (const int32_t node_id : kept_node_ids) {
        const int32_t first_edge_id = graph.node_first_edge_ids[node_id];
        for (int32_t edge_id = first_edge_id; edge_id < graph.node_first_edge_ids[node_id + 1]; ++edge_id) {
            const int32_t destination_id = node_kept_ids[graph.edge_destination_node_ids[edge_id]];
            if (destination_id == -1) throw std::invalid_argument("an edge of reduced_graph goes to a reduced node");
            if (edge_id > first_edge_id && graph.edge_destination_node_ids[edge_id - 1] == graph.edge_destination_node_ids[edge_id]) {
                edge_destination_node_ids.push_back(kept_node_count + static_cast<int32_t>(parallel_edge_node_destination_ids.size()));
                parallel_edge_node_destination_ids.push_back(destination_id);
            } else {
                edge_destination_node_ids.push_back(destination_id);
            }
            edge_reduction_edge_ids.push_back(edge_id);
        }
        node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
    }
    // 3. The row of each parallel edge node: the second half of its parallel edge, with no
    // edge of the reduction
    for (const int32_t destination_id : parallel_edge_node_destination_ids) {
        edge_destination_node_ids.push_back(destination_id);
        edge_reduction_edge_ids.push_back(-1);
        node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
    }
    return {std::move(kept_node_ids), std::move(node_first_edge_ids), std::move(edge_destination_node_ids),
            std::move(edge_reduction_edge_ids)};
}

namespace {

// One edge that a query adds: from the node origin_id to the node destination_id, for the
// edge reduction_edge_id of reduced_graph, or of reduced_inverse_graph if is_inverse, or for
// no edge of the reduction (-1, the second half of a parallel edge)
struct AddedEdge {
    int32_t origin_id;
    int32_t destination_id;
    int32_t reduction_edge_id;
    bool is_inverse;
};

// The hidden nodes of the edge edge_id of one reduced graph, in the order of its route from
// the node of its row
void append_hidden_nodes(const ReducedGraphArrays& graph, int32_t edge_id, std::vector<int32_t>& node_ids) {
    for (int32_t hidden_node_id = graph.edge_nearest_hidden_node_ids[edge_id]; hidden_node_id != -1;
         hidden_node_id = graph.edge_nearest_hidden_node_ids[edge_id]) {
        node_ids.push_back(hidden_node_id);
        edge_id = graph.edge_next_expanded_edge_ids[edge_id];
    }
}

}  // namespace

std::pair<std::vector<ParetoPath>, double> find_pareto_paths_on_reduction(
    const KeptNodeGraph& kept_node_graph, const GraphReduction& reduction,
    const std::vector<std::span<const double>>& weights_of_metrics,
    const std::vector<std::span<const double>>& inverse_weights_of_metrics,
    const std::vector<int64_t>& origin_node_ids, const std::vector<int64_t>& destination_node_ids, int64_t max_paths,
    double dominance_tolerance, int64_t max_search_labels) {
    const ReducedGraphArrays& graph = reduction.reduced_graph;
    const ReducedGraphArrays& inverse_graph = reduction.reduced_inverse_graph;
    const std::span<const int32_t> kept_node_ids = kept_node_graph.kept_node_ids;
    const size_t metric_count = weights_of_metrics.size();
    // The checks of the Python version, in the same order and with the same messages
    bool is_valid = inverse_weights_of_metrics.size() == metric_count &&
                    graph.edge_next_expanded_edge_ids.size() == graph.edge_destination_node_ids.size() &&
                    inverse_graph.edge_next_expanded_edge_ids.size() == inverse_graph.edge_destination_node_ids.size();
    for (size_t metric_id = 0; is_valid && metric_id < metric_count; ++metric_id) {
        is_valid = weights_of_metrics[metric_id].size() == graph.edge_destination_node_ids.size() &&
                   inverse_weights_of_metrics[metric_id].size() == inverse_graph.edge_destination_node_ids.size();
    }
    if (!is_valid) {
        throw std::invalid_argument("expected a reduction of two metrics or more, and one weight per edge of each reduced graph");
    }
    const int32_t graph_node_count = static_cast<int32_t>(kept_node_graph.node_first_edge_ids.size()) - 1;
    const size_t graph_edge_count = kept_node_graph.edge_destination_node_ids.size();
    if (graph_node_count < 0 || graph_node_count < static_cast<int32_t>(kept_node_ids.size()) ||
        kept_node_graph.edge_reduction_edge_ids.size() != graph_edge_count ||
        static_cast<size_t>(kept_node_graph.node_first_edge_ids[graph_node_count]) != graph_edge_count) {
        throw std::invalid_argument("invalid graph of the kept nodes");
    }
    for (const auto* node_ids : {&origin_node_ids, &destination_node_ids}) {
        for (const int64_t node_id : *node_ids) {
            if (node_id < 0 || node_id >= reduction.node_count) throw std::invalid_argument("an origin or a destination id is not a node");
        }
    }

    // 1. The node of each end, and the edges that the reduced ends add. The query adds end
    // nodes and parallel edge nodes after the graph of the kept nodes. added_node_ids[k] is the
    // node of the network of the node graph_node_count + k: the reduced end of an end node, or
    // -1 for a parallel edge node.
    std::vector<int32_t> added_node_ids;
    std::vector<AddedEdge> added_edges;
    const auto add_node = [&](int32_t node_id) {
        added_node_ids.push_back(node_id);
        return graph_node_count + static_cast<int32_t>(added_node_ids.size()) - 1;
    };
    const auto find_kept_id = [&](int32_t node_id) {
        return static_cast<int32_t>(std::lower_bound(kept_node_ids.begin(), kept_node_ids.end(), node_id) - kept_node_ids.begin());
    };
    // The edges of the row of a reduced end, in one reduced graph. A parallel edge is split in
    // two halves, with a parallel edge node between them.
    const auto add_row = [&](const ReducedGraphArrays& row_graph, int32_t node_id, int32_t end_id, bool is_inverse) {
        const int32_t first_edge_id = row_graph.node_first_edge_ids[node_id];
        for (int32_t edge_id = first_edge_id; edge_id < row_graph.node_first_edge_ids[node_id + 1]; ++edge_id) {
            const int32_t kept_id = find_kept_id(row_graph.edge_destination_node_ids[edge_id]);
            int32_t origin_id = is_inverse ? kept_id : end_id, destination_id = is_inverse ? end_id : kept_id;
            if (edge_id > first_edge_id &&
                row_graph.edge_destination_node_ids[edge_id - 1] == row_graph.edge_destination_node_ids[edge_id]) {
                const int32_t parallel_edge_node_id = add_node(-1);
                added_edges.push_back({parallel_edge_node_id, destination_id, -1, is_inverse});
                destination_id = parallel_edge_node_id;
            }
            added_edges.push_back({origin_id, destination_id, edge_id, is_inverse});
        }
    };
    std::vector<int64_t> query_origin_ids, query_destination_ids;
    for (const int64_t node_id : origin_node_ids) {
        if (!reduction.node_is_reduced[node_id]) {
            query_origin_ids.push_back(find_kept_id(static_cast<int32_t>(node_id)));
        } else {
            const int32_t end_id = add_node(static_cast<int32_t>(node_id));
            query_origin_ids.push_back(end_id);
            add_row(graph, static_cast<int32_t>(node_id), end_id, false);
        }
    }
    for (const int64_t node_id : destination_node_ids) {
        if (!reduction.node_is_reduced[node_id]) {
            query_destination_ids.push_back(find_kept_id(static_cast<int32_t>(node_id)));
        } else {
            const int32_t end_id = add_node(static_cast<int32_t>(node_id));
            query_destination_ids.push_back(end_id);
            add_row(inverse_graph, static_cast<int32_t>(node_id), end_id, true);
        }
    }

    // 2. The arrays of the query: each row of the graph of the kept nodes, then the edges that
    // the query adds to it, in the order in which they were added, then the rows of the added
    // nodes. With no reduced end, the query reads the arrays of the graph of the kept nodes. An
    // end node can have no edge, so the test reads the added nodes, not the added edges.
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
    const auto append_edge = [&](int32_t destination_id, int32_t reduction_edge_id, bool is_inverse) {
        query_destination_ids_of_edges.push_back(destination_id);
        query_reduction_edge_ids.push_back(reduction_edge_id);
        query_edge_is_inverse.push_back(is_inverse);
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
            const auto& weights = is_inverse ? inverse_weights_of_metrics[metric_id] : weights_of_metrics[metric_id];
            query_weights[metric_id].push_back(reduction_edge_id == -1 ? 0.0 : weights[reduction_edge_id]);
        }
    };
    if (!has_reduced_end) {
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
            for (const int32_t reduction_edge_id : kept_node_graph.edge_reduction_edge_ids) {
                query_weights[metric_id].push_back(reduction_edge_id == -1 ? 0.0 : weights_of_metrics[metric_id][reduction_edge_id]);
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
                    append_edge(edge_destination_node_ids[edge_id], kept_node_graph.edge_reduction_edge_ids[edge_id], false);
                }
            }
            for (int32_t id = added_edge_counts[node_id]; id < added_edge_counts[node_id + 1]; ++id) {
                const AddedEdge& edge = added_edges[added_edge_ids[id]];
                append_edge(edge.destination_id, edge.reduction_edge_id, edge.is_inverse);
            }
            query_first_edge_ids.push_back(static_cast<int32_t>(query_destination_ids_of_edges.size()));
        }
        node_first_edge_ids = query_first_edge_ids;
        edge_destination_node_ids = query_destination_ids_of_edges;
    }

    // 3. The search
    std::vector<std::span<const double>> query_weight_spans(query_weights.begin(), query_weights.end());
    auto [paths, first_key_at_stop] =
        find_pareto_paths(node_first_edge_ids, edge_destination_node_ids, query_weight_spans, query_origin_ids,
                          query_destination_ids, max_paths, dominance_tolerance, max_search_labels);

    // 4. The nodes of the network of each path
    const int32_t kept_node_count = static_cast<int32_t>(kept_node_ids.size());
    const auto append_node = [&](int32_t node_id, std::vector<int32_t>& node_ids) {
        if (node_id < kept_node_count) {
            node_ids.push_back(kept_node_ids[node_id]);
        } else if (node_id >= graph_node_count && added_node_ids[node_id - graph_node_count] != -1) {
            node_ids.push_back(added_node_ids[node_id - graph_node_count]);
        }
    };
    for (ParetoPath& path : paths) {
        std::vector<int32_t> node_ids;
        append_node(path.first[0], node_ids);
        for (size_t step = 1; step < path.first.size(); ++step) {
            const int32_t origin_id = path.first[step - 1], destination_id = path.first[step];
            int32_t edge_id = node_first_edge_ids[origin_id];
            while (edge_destination_node_ids[edge_id] != destination_id) ++edge_id;
            const int32_t reduction_edge_id =
                has_reduced_end ? query_reduction_edge_ids[edge_id] : kept_node_graph.edge_reduction_edge_ids[edge_id];
            if (reduction_edge_id != -1) {
                if (has_reduced_end && query_edge_is_inverse[edge_id]) {
                    const size_t first_hidden = node_ids.size();
                    append_hidden_nodes(inverse_graph, reduction_edge_id, node_ids);
                    std::reverse(node_ids.begin() + first_hidden, node_ids.end());
                } else {
                    append_hidden_nodes(graph, reduction_edge_id, node_ids);
                }
            }
            append_node(destination_id, node_ids);
        }
        path.first = std::move(node_ids);
    }
    return {std::move(paths), first_key_at_stop};
}
