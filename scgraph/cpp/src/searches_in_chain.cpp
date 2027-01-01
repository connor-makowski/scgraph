#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <stdexcept>
#include <string>
#include "pareto_paths.hpp"
#include "searches_in_chain.hpp"

namespace {

using ReducedNodeToVisit = std::pair<double, int32_t>;
using ReducedNodesToVisit =
    std::priority_queue<ReducedNodeToVisit, std::vector<ReducedNodeToVisit>, std::greater<ReducedNodeToVisit>>;

// This function returns the index of the reduced node `node_id` in `reduced_node_ids_of_the_chain`.
// `reduced_node_ids_of_the_chain` lists the reduced nodes of its chain.
int32_t find_index_in_the_reduced_node_ids_of_the_chain(
    std::span<const int32_t> reduced_node_ids_of_the_chain, int32_t node_id) {
    const auto found = std::lower_bound(reduced_node_ids_of_the_chain.begin(),
                                        reduced_node_ids_of_the_chain.end(), node_id);
    return static_cast<int32_t>(found - reduced_node_ids_of_the_chain.begin());
}

}  // namespace

void find_contracted_edges_of_the_chain(
    const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges, const GraphReduction& reduction,
    std::span<const int32_t> index_of_each_node_in_the_reduced_node_ids_of_its_chain, int32_t chain_id,
    ThreadContextForSearchInChain& context, std::vector<ContractedEdge>& contracted_edges) {
    const std::span<const uint8_t> node_is_reduced = reduction.node_is_reduced;
    // The reduced nodes of the chain, in ascending id. An index is a place in this list.
    const std::span<const int32_t> reduced_node_ids =
        get_nodes_of_the_chain(reduction.index_of_the_first_reduced_node_of_each_chain,
                               reduction.reduced_node_ids_of_all_chains, chain_id);
    // The inbound nodes of the chain, in ascending id.
    const std::span<const int32_t> inbound_node_ids =
        get_nodes_of_the_chain(reduction.index_of_the_first_inbound_node_of_each_chain,
                               reduction.inbound_node_ids_of_all_chains, chain_id);
    const std::span<const double> inverse_weights = inverse_edges.weights_of_metrics[0];
    // Short names for the arrays of the context, for the chain at hand.
    std::vector<int32_t>& outbound_node_ids = context.outbound_node_ids_of_the_chain;
    std::vector<double>& distances = context.distance_from_each_reduced_node_to_the_outbound_node;
    std::vector<int32_t>& last_hidden_node_ids = context.last_hidden_node_id_from_each_reduced_node;
    std::vector<double>& inbound_weights = context.weight_from_each_inbound_node_to_the_outbound_node;
    std::vector<int32_t>& inbound_first_hidden_node_ids = context.first_hidden_node_id_from_each_inbound_node;
    std::vector<int32_t>& inbound_last_hidden_node_ids = context.last_hidden_node_id_from_each_inbound_node;
    outbound_node_ids.clear();
    for (const int32_t reduced_node_id : reduced_node_ids) {
        for (int32_t edge_id = edges.node_first_edge_ids[reduced_node_id];
             edge_id < edges.node_first_edge_ids[reduced_node_id + 1]; ++edge_id) {
            if (!node_is_reduced[edges.edge_destination_node_ids[edge_id]]) {
                outbound_node_ids.push_back(edges.edge_destination_node_ids[edge_id]);
            }
        }
    }
    std::sort(outbound_node_ids.begin(), outbound_node_ids.end());
    outbound_node_ids.erase(std::unique(outbound_node_ids.begin(), outbound_node_ids.end()),
                            outbound_node_ids.end());

    const auto is_farther = [](const std::pair<double, int32_t>& a, const std::pair<double, int32_t>& b) {
        return a > b;
    };
    for (const int32_t outbound_node_id : outbound_node_ids) {
        distances.assign(reduced_node_ids.size(), std::numeric_limits<double>::infinity());
        last_hidden_node_ids.assign(reduced_node_ids.size(), -1);
        inbound_weights.assign(inbound_node_ids.size(), std::numeric_limits<double>::infinity());
        inbound_first_hidden_node_ids.assign(inbound_node_ids.size(), -1);
        inbound_last_hidden_node_ids.assign(inbound_node_ids.size(), -1);
        context.reduced_nodes_to_visit.clear();
        // This function takes a shorter route to a reduced node. It stores the distance and the
        // last hidden node of the route.
        const auto reach_reduced_node = [&](int32_t reduced_node_id, double distance,
                                            int32_t last_hidden_node_id) {
            // The place of the reduced node in reduced_node_ids.
            const int32_t index = index_of_each_node_in_the_reduced_node_ids_of_its_chain[reduced_node_id];
            if (distance < distances[index]) {
                distances[index] = distance;
                last_hidden_node_ids[index] = last_hidden_node_id;
                context.reduced_nodes_to_visit.emplace_back(distance, index);
                std::push_heap(context.reduced_nodes_to_visit.begin(), context.reduced_nodes_to_visit.end(),
                               is_farther);
            }
        };
        for (int32_t edge_id = inverse_edges.node_first_edge_ids[outbound_node_id];
             edge_id < inverse_edges.node_first_edge_ids[outbound_node_id + 1]; ++edge_id) {
            const int32_t reduced_node_id = inverse_edges.edge_destination_node_ids[edge_id];
            if (reduction.node_chain_ids[reduced_node_id] == chain_id) {
                // The reduced node is the last hidden node of every route that it starts
                reach_reduced_node(reduced_node_id, inverse_weights[edge_id], reduced_node_id);
            }
        }
        while (!context.reduced_nodes_to_visit.empty()) {
            std::pop_heap(context.reduced_nodes_to_visit.begin(), context.reduced_nodes_to_visit.end(),
                          is_farther);
            const auto [distance, index] = context.reduced_nodes_to_visit.back();
            context.reduced_nodes_to_visit.pop_back();
            if (distance > distances[index]) {
                continue;
            }
            const int32_t reduced_node_id = reduced_node_ids[index];
            const int32_t last_hidden_node_id = last_hidden_node_ids[index];
            for (int32_t edge_id = inverse_edges.node_first_edge_ids[reduced_node_id];
                 edge_id < inverse_edges.node_first_edge_ids[reduced_node_id + 1]; ++edge_id) {
                const int32_t origin_node_id = inverse_edges.edge_destination_node_ids[edge_id];
                const double candidate = distance + inverse_weights[edge_id];
                if (node_is_reduced[origin_node_id]) {
                    reach_reduced_node(origin_node_id, candidate, last_hidden_node_id);
                } else if (origin_node_id != outbound_node_id) {
                    // The place of the inbound node in inbound_node_ids.
                    const size_t inbound_index =
                        std::lower_bound(inbound_node_ids.begin(), inbound_node_ids.end(), origin_node_id) -
                        inbound_node_ids.begin();
                    if (candidate < inbound_weights[inbound_index]) {
                        inbound_weights[inbound_index] = candidate;
                        inbound_first_hidden_node_ids[inbound_index] = reduced_node_id;
                        inbound_last_hidden_node_ids[inbound_index] = last_hidden_node_id;
                    }
                }
            }
        }
        for (size_t inbound_index = 0; inbound_index < inbound_node_ids.size(); ++inbound_index) {
            if (inbound_weights[inbound_index] != std::numeric_limits<double>::infinity()) {
                contracted_edges.push_back({inbound_node_ids[inbound_index], outbound_node_id,
                                            inbound_first_hidden_node_ids[inbound_index],
                                            inbound_last_hidden_node_ids[inbound_index],
                                            inbound_weights[inbound_index]});
            }
        }
    }
}

namespace {

// An edge that the inverse search follows backwards. The search leaves the reduced node of
// `index`, the destination of the edge, and reaches its origin: a reduced node or an inbound node.
struct BoundarySearchedEdge {
    // The place in reduced_node_ids of the reduced node that the search leaves.
    int32_t index;
    // The place in reduced_node_ids of the other end, or -1 when it is a kept node.
    int32_t other_index;
    // The place in inbound_node_ids of the other end, or -1 when it is a reduced node.
    int32_t kept_index;
    // The weight of the edge.
    double weight;
};

// The arrays of find_routes_to_the_boundary. Each thread keeps them between two searches, so
// that a search does not allocate them again.
struct BoundarySearchScratch {
    // Forward search: the kept nodes that the search reaches, in the order of the search.
    std::vector<int32_t> kept_node_ids;
    // Inverse search: the edges into the reduced nodes of the chain, in the order of the graph.
    std::vector<BoundarySearchedEdge> raw_edges;
    // Inverse search: the edges of raw_edges in ascending `index`, after a bucket sort.
    std::vector<BoundarySearchedEdge> sorted_edges;
    // first_edge_index[i] is the place in sorted_edges of the first edge that leaves the reduced
    // node of index i. first_edge_index[i + 1] ends them.
    std::vector<int32_t> first_edge_index;
    // During the bucket sort: the next free place in sorted_edges for the edges of each index.
    std::vector<int32_t> bucket_pos;
    // By index: the distance between the node and each reduced node.
    std::vector<double> distances;
    // By index: the index of the reduced node before each reduced node in the search, -1 when
    // unreached or for the node itself. The search fills it only when need_hidden is true.
    std::vector<int32_t> previous_indexes;
    // By place in kept_node_ids (forward) or in inbound_node_ids (inverse): the distance
    // between the node and each kept node.
    std::vector<double> kept_distances;
    // By place in inbound_node_ids: the index of the reduced node before each kept node in the
    // search. The search fills it only when need_hidden is true.
    std::vector<int32_t> kept_previous_indexes;
    // The reduced nodes to visit, as (distance, index), in a heap with the smallest distance first.
    std::vector<std::pair<double, int32_t>> to_visit;
};

thread_local BoundarySearchScratch tl_boundary_scratch;

}  // namespace

std::vector<RouteToTheBoundary> find_routes_to_the_boundary(
    const CsrGraph& edges, const GraphReduction& reduction, int node_id, bool inverse, bool need_hidden) {
    const double infinity = std::numeric_limits<double>::infinity();
    const int32_t chain_id = reduction.node_chain_ids[node_id];
    // The reduced nodes of the chain, in ascending id. An index is a place in this list.
    const std::span<const int32_t> reduced_node_ids =
        get_nodes_of_the_chain(reduction.index_of_the_first_reduced_node_of_each_chain,
                               reduction.reduced_node_ids_of_all_chains, chain_id);
    const size_t chain_size = reduced_node_ids.size();
    const int32_t* chain_ids_ptr = reduction.node_chain_ids.data();

    const auto off = edges.all_node_first_edge_ids();
    const auto dst = edges.all_edge_destination_node_ids();
    const auto wts = edges.all_weights();

    auto& s = tl_boundary_scratch;
    s.kept_node_ids.clear();
    s.distances.assign(chain_size, infinity);
    s.to_visit.clear();
    const std::greater<std::pair<double, int32_t>> compare;

    const int32_t node_index = find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, node_id);
    s.distances[node_index] = 0.0;
    s.to_visit.emplace_back(0.0, node_index);

    if (!inverse) {
        // Forward boundary search: read CSR rows directly without copying or sorting edges.
        s.kept_distances.clear();
        while (!s.to_visit.empty()) {
            std::pop_heap(s.to_visit.begin(), s.to_visit.end(), compare);
            const auto [distance, index] = s.to_visit.back();
            s.to_visit.pop_back();
            if (distance > s.distances[index]) {
                continue;
            }
            const int32_t u = reduced_node_ids[index];
            for (int32_t e = off[u], end = off[u + 1]; e < end; ++e) {
                const int32_t v = dst[e];
                const double candidate = distance + wts[e];
                if (chain_ids_ptr[v] == chain_id) {
                    const int32_t other_index =
                        find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, v);
                    if (candidate < s.distances[other_index]) {
                        s.distances[other_index] = candidate;
                        s.to_visit.emplace_back(candidate, other_index);
                        std::push_heap(s.to_visit.begin(), s.to_visit.end(), compare);
                    }
                } else {
                    auto found = std::find(s.kept_node_ids.begin(), s.kept_node_ids.end(), v);
                    size_t kept_index;
                    if (found == s.kept_node_ids.end()) {
                        kept_index = s.kept_node_ids.size();
                        s.kept_node_ids.push_back(v);
                        s.kept_distances.push_back(candidate);
                    } else {
                        kept_index = static_cast<size_t>(found - s.kept_node_ids.begin());
                        if (candidate < s.kept_distances[kept_index]) {
                            s.kept_distances[kept_index] = candidate;
                        }
                    }
                }
            }
        }

        std::vector<RouteToTheBoundary> routes;
        routes.reserve(s.kept_node_ids.size());
        for (size_t kept_index = 0; kept_index < s.kept_node_ids.size(); ++kept_index) {
            if (s.kept_distances[kept_index] != infinity) {
                routes.push_back(RouteToTheBoundary{s.kept_node_ids[kept_index], s.kept_distances[kept_index], {}});
            }
        }
        std::sort(routes.begin(), routes.end(), [](const RouteToTheBoundary& a, const RouteToTheBoundary& b) {
            return a.kept_node_id < b.kept_node_id;
        });
        return routes;
    }

    // Inverse boundary search: collect incoming edges into the chain and bucket-sort in O(E).
    const std::span<const int32_t> inbound_node_ids =
        get_nodes_of_the_chain(reduction.index_of_the_first_inbound_node_of_each_chain,
                               reduction.inbound_node_ids_of_all_chains, chain_id);
    const size_t kept_count = inbound_node_ids.size();

    s.raw_edges.clear();
    s.first_edge_index.assign(chain_size + 1, 0);

    for (size_t index = 0; index < chain_size; ++index) {
        const int32_t u = reduced_node_ids[index];
        for (int32_t e = off[u], end = off[u + 1]; e < end; ++e) {
            const int32_t v = dst[e];
            if (chain_ids_ptr[v] == chain_id) {
                const int32_t dest_index =
                    find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, v);
                s.raw_edges.push_back({dest_index, static_cast<int32_t>(index), -1, wts[e]});
                ++s.first_edge_index[dest_index + 1];
            }
        }
    }
    for (size_t kept_index = 0; kept_index < kept_count; ++kept_index) {
        const int32_t u = inbound_node_ids[kept_index];
        for (int32_t e = off[u], end = off[u + 1]; e < end; ++e) {
            const int32_t v = dst[e];
            if (chain_ids_ptr[v] == chain_id) {
                const int32_t dest_index =
                    find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, v);
                s.raw_edges.push_back({dest_index, -1, static_cast<int32_t>(kept_index), wts[e]});
                ++s.first_edge_index[dest_index + 1];
            }
        }
    }
    for (size_t index = 0; index < chain_size; ++index) {
        s.first_edge_index[index + 1] += s.first_edge_index[index];
    }
    s.sorted_edges.resize(s.raw_edges.size());
    s.bucket_pos.assign(s.first_edge_index.begin(), s.first_edge_index.begin() + chain_size);
    for (const BoundarySearchedEdge& edge : s.raw_edges) {
        s.sorted_edges[s.bucket_pos[edge.index]++] = edge;
    }

    s.kept_distances.assign(kept_count, infinity);
    if (need_hidden) {
        s.previous_indexes.assign(chain_size, -1);
        s.kept_previous_indexes.assign(kept_count, -1);
    }

    while (!s.to_visit.empty()) {
        std::pop_heap(s.to_visit.begin(), s.to_visit.end(), compare);
        const auto [distance, index] = s.to_visit.back();
        s.to_visit.pop_back();
        if (distance > s.distances[index]) {
            continue;
        }
        for (int32_t edge_index = s.first_edge_index[index], end = s.first_edge_index[index + 1];
             edge_index < end; ++edge_index) {
            const BoundarySearchedEdge& edge = s.sorted_edges[edge_index];
            const double candidate = distance + edge.weight;
            if (edge.other_index >= 0) {
                if (candidate < s.distances[edge.other_index]) {
                    s.distances[edge.other_index] = candidate;
                    if (need_hidden) {
                        s.previous_indexes[edge.other_index] = index;
                    }
                    s.to_visit.emplace_back(candidate, edge.other_index);
                    std::push_heap(s.to_visit.begin(), s.to_visit.end(), compare);
                }
            } else if (candidate < s.kept_distances[edge.kept_index]) {
                s.kept_distances[edge.kept_index] = candidate;
                if (need_hidden) {
                    s.kept_previous_indexes[edge.kept_index] = index;
                }
            }
        }
    }

    // inbound_node_ids is already sorted in ascending node id order.
    std::vector<RouteToTheBoundary> routes;
    routes.reserve(kept_count);
    for (size_t kept_index = 0; kept_index < kept_count; ++kept_index) {
        if (s.kept_distances[kept_index] == infinity) {
            continue;
        }
        RouteToTheBoundary& route = routes.emplace_back(
            RouteToTheBoundary{inbound_node_ids[kept_index], s.kept_distances[kept_index], {}});
        if (need_hidden) {
            // This loop collects the reduced nodes from the kept node towards the node, without
            // the node itself.
            for (int32_t index = s.kept_previous_indexes[kept_index]; index != node_index;
                 index = s.previous_indexes[index]) {
                route.hidden_node_ids.push_back(reduced_node_ids[index]);
            }
        }
    }
    return routes;
}

std::vector<int> find_hidden_nodes_between(const CsrGraph& edges, const GraphReduction& reduction,
                                           int origin_node_id, int destination_node_id, int32_t chain_id) {
    const double infinity = std::numeric_limits<double>::infinity();
    // The reduced nodes of the chain, in ascending id. An index is a place in this list.
    const std::span<const int32_t> reduced_node_ids =
        get_nodes_of_the_chain(reduction.index_of_the_first_reduced_node_of_each_chain,
                               reduction.reduced_node_ids_of_all_chains, chain_id);
    // True for a reduced node of the chain.
    const auto is_in_chain = [&](int node_id) { return reduction.node_chain_ids[node_id] == chain_id; };
    // These two arrays have one value for each reduced node, by index. They hold its distance
    // from the origin, and the index of the reduced node before it on its route. This index is -1
    // when the origin is before it.
    std::vector<double> distances(reduced_node_ids.size(), infinity);
    std::vector<int32_t> previous_indexes(reduced_node_ids.size(), -1);
    // The reduced nodes to visit, as (distance, index), the smallest distance first.
    ReducedNodesToVisit to_visit;
    // These two variables hold the same two values for the destination when it is a kept node.
    double destination_distance = infinity;
    int32_t destination_previous_index = -1;
    const auto follow_edges = [&](int node_id, double distance, int32_t index) {
        for (const auto& [next_node_id, weight] : edges[node_id]) {
            const double candidate = distance + weight;
            if (is_in_chain(next_node_id)) {
                // The place of the other end of the edge in reduced_node_ids.
                const int32_t next_index =
                    find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, next_node_id);
                if (candidate < distances[next_index]) {
                    distances[next_index] = candidate;
                    previous_indexes[next_index] = index;
                    to_visit.emplace(candidate, next_index);
                }
            } else if (next_node_id == destination_node_id && candidate < destination_distance) {
                destination_distance = candidate;
                destination_previous_index = index;
            }
        }
    };
    // The indexes of the origin and of the destination, -1 for a kept node.
    const int32_t origin_index =
        is_in_chain(origin_node_id)
            ? find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, origin_node_id)
            : -1;
    const int32_t destination_index =
        is_in_chain(destination_node_id)
            ? find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, destination_node_id)
            : -1;
    if (origin_index != -1) {
        distances[origin_index] = 0.0;
        to_visit.emplace(0.0, origin_index);
    } else {
        follow_edges(origin_node_id, 0.0, -1);
    }
    while (!to_visit.empty()) {
        const auto [distance, index] = to_visit.top();
        to_visit.pop();
        // No shorter route to the destination is left
        if (index == destination_index || distance >= destination_distance) {
            break;
        }
        if (distance == distances[index]) {
            follow_edges(reduced_node_ids[index], distance, index);
        }
    }
    if (destination_index != -1) {
        if (distances[destination_index] == infinity) {
            return {};
        }
        destination_previous_index = previous_indexes[destination_index];
    } else if (destination_distance == infinity) {
        return {};
    }
    std::vector<int> hidden_node_ids;
    for (int32_t index = destination_previous_index; index != -1 && index != origin_index;
         index = previous_indexes[index]) {
        hidden_node_ids.push_back(reduced_node_ids[index]);
    }
    std::reverse(hidden_node_ids.begin(), hidden_node_ids.end());
    return hidden_node_ids;
}

std::vector<int32_t> find_hidden_nodes_of_contracted_edge(const GraphEdgeArrays& edges, const GraphReduction& reduction,
                                                          int32_t chain_id, int32_t origin_node_id,
                                                          int32_t destination_node_id, std::span<const double> weights) {
    const std::span<const int32_t> reduced_node_ids = get_nodes_of_the_chain(
        reduction.index_of_the_first_reduced_node_of_each_chain, reduction.reduced_node_ids_of_all_chains, chain_id);
    // The graph of the search holds the reduced nodes of the chain, by their index in the chain,
    // then the origin, then the destination. It holds no other kept node, because a route
    // through another kept node is not the route of the contracted edge.
    const int32_t origin_index = static_cast<int32_t>(reduced_node_ids.size());
    const auto find_search_node_id = [&](int32_t node_id) -> int32_t {
        if (node_id == destination_node_id) {
            return origin_index + 1;
        }
        const bool is_in_the_chain = reduction.node_is_reduced[node_id] && reduction.node_chain_ids[node_id] == chain_id;
        return is_in_the_chain ? find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, node_id) : -1;
    };
    std::vector<int32_t> node_first_edge_ids{0}, edge_destination_node_ids;
    std::vector<std::vector<double>> weights_of_metrics(weights.size());
    for (int32_t index = 0; index <= origin_index; ++index) {
        const int32_t node_id = index < origin_index ? reduced_node_ids[index] : origin_node_id;
        for (int32_t edge_id = edges.node_first_edge_ids[node_id]; edge_id < edges.node_first_edge_ids[node_id + 1];
             ++edge_id) {
            const int32_t search_node_id = find_search_node_id(edges.edge_destination_node_ids[edge_id]);
            // An edge of the graph from the origin to the destination is not a route through the
            // chain.
            if (search_node_id != -1 && !(index == origin_index && search_node_id == origin_index + 1)) {
                edge_destination_node_ids.push_back(search_node_id);
                for (size_t metric_id = 0; metric_id < weights.size(); ++metric_id) {
                    weights_of_metrics[metric_id].push_back(edges.weights_of_metrics[metric_id][edge_id]);
                }
            }
        }
        node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
    }
    node_first_edge_ids.push_back(static_cast<int32_t>(edge_destination_node_ids.size()));
    const std::vector<std::span<const double>> weight_spans(weights_of_metrics.begin(), weights_of_metrics.end());
    const std::vector<ParetoPath> paths = find_pareto_paths(node_first_edge_ids, edge_destination_node_ids, weight_spans,
                                                            {origin_index}, {origin_index + 1}, 0, 0.0, 0, [] {})
                                              .first;
    // closest_path is the route with the smallest difference to `weights`. kept_node_graph.hpp
    // defines the difference (THE EXPANSION OF A CONTRACTED EDGE).
    const ParetoPath* closest_path = nullptr;
    double closest_difference = std::numeric_limits<double>::infinity();
    for (const ParetoPath& path : paths) {
        double difference = 0.0;
        for (size_t metric_id = 0; metric_id < weights.size(); ++metric_id) {
            double total = 0.0;
            for (const int32_t edge_id : path.second) {
                total += weights_of_metrics[metric_id][edge_id];
            }
            difference = std::max(difference, std::abs(total - weights[metric_id]) /
                                                  std::max(std::abs(weights[metric_id]), std::numeric_limits<double>::min()));
        }
        if (difference < closest_difference) {
            closest_difference = difference;
            closest_path = &path;
        }
    }
    if (closest_path == nullptr) {
        throw std::logic_error("no route of chain " + std::to_string(chain_id) + " joins the ends of a contracted edge");
    }
    std::vector<int32_t> hidden_node_ids;
    if (closest_path->first.size() > 2) {
        for (const int32_t chain_node_id :
             std::span(closest_path->first).subspan(1, closest_path->first.size() - 2)) {
            hidden_node_ids.push_back(reduced_node_ids[chain_node_id]);
        }
    }
    return hidden_node_ids;
}
