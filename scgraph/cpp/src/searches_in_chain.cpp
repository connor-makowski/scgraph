#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <stdexcept>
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

std::vector<RouteToTheBoundary> find_routes_to_the_boundary(
    const CsrGraph& edges, const GraphReduction& reduction, int node_id, bool inverse) {
    const double infinity = std::numeric_limits<double>::infinity();
    const int32_t chain_id = reduction.node_chain_ids[node_id];
    // The reduced nodes of the chain, in ascending id. An index is a place in this list.
    const std::span<const int32_t> reduced_node_ids =
        get_nodes_of_the_chain(reduction.index_of_the_first_reduced_node_of_each_chain,
                               reduction.reduced_node_ids_of_all_chains, chain_id);
    // True for a reduced node of the chain.
    const auto is_in_chain = [&](int other_id) { return reduction.node_chain_ids[other_id] == chain_id; };
    // The kept nodes at the other end of the routes. For a row of reduced_inverse_graph they
    // are the inbound nodes of the chain. For a row of reduced_graph the search finds them.
    std::vector<int32_t> kept_node_ids;
    if (inverse) {
        // The inbound nodes of the chain, in ascending id.
        const std::span<const int32_t> inbound_node_ids =
            get_nodes_of_the_chain(reduction.index_of_the_first_inbound_node_of_each_chain,
                                   reduction.inbound_node_ids_of_all_chains, chain_id);
        kept_node_ids.assign(inbound_node_ids.begin(), inbound_node_ids.end());
    }
    // SearchedEdge holds an edge that the search follows from a reduced node. Its field `index`
    // is the place in reduced_node_ids of the reduced node that the search leaves. The other end
    // is a reduced node or a kept node. Its field `other_index` is the place of the other end in
    // reduced_node_ids, or -1 when it is a kept node. `kept_index` is the place of the other end
    // in kept_node_ids, or -1 when it is a reduced node. So exactly one of the two is -1. The
    // search of a row of reduced_graph follows the edges forwards: the reduced node of `index` is
    // the origin of the edge and the other end is its destination. The search of a row of
    // reduced_inverse_graph follows the edges backwards. It follows the edges into each reduced
    // node, from the reduced nodes and from the inbound nodes of the chain. There the reduced
    // node of `index` is the destination of the edge and the other end is its origin.
    struct SearchedEdge {
        int32_t index, other_index, kept_index;
        double weight;
    };
    std::vector<SearchedEdge> searched_edges;
    // The origin is a reduced node when `origin_kept_index` is -1, and a kept node when
    // `origin_index` is -1.
    const auto add_edges_of = [&](int origin_node_id, int32_t origin_index, int32_t origin_kept_index) {
        for (const auto& [destination_node_id, weight] : edges[origin_node_id]) {
            if (is_in_chain(destination_node_id)) {
                const int32_t destination_index =
                    find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, destination_node_id);
                if (inverse) {
                    searched_edges.push_back({destination_index, origin_index, origin_kept_index, weight});
                } else {
                    searched_edges.push_back({origin_index, destination_index, -1, weight});
                }
            } else if (!inverse) {
                // The origin is a reduced node and the destination is not: the destination is kept
                auto found = std::find(kept_node_ids.begin(), kept_node_ids.end(), destination_node_id);
                if (found == kept_node_ids.end()) {
                    found = kept_node_ids.insert(found, destination_node_id);
                }
                searched_edges.push_back(
                    {origin_index, -1, static_cast<int32_t>(found - kept_node_ids.begin()), weight});
            }
        }
    };
    for (size_t index = 0; index < reduced_node_ids.size(); ++index) {
        add_edges_of(reduced_node_ids[index], static_cast<int32_t>(index), -1);
    }
    if (inverse) {
        for (size_t kept_index = 0; kept_index < kept_node_ids.size(); ++kept_index) {
            add_edges_of(kept_node_ids[kept_index], -1, static_cast<int32_t>(kept_index));
        }
    }
    std::stable_sort(searched_edges.begin(), searched_edges.end(),
                     [](const SearchedEdge& a, const SearchedEdge& b) { return a.index < b.index; });
    // first_edge_index[i] is the place in searched_edges of the first edge that leaves the reduced
    // node of index i. first_edge_index[i + 1] ends them.
    std::vector<int32_t> first_edge_index(reduced_node_ids.size() + 1, 0);
    for (const SearchedEdge& edge : searched_edges) {
        ++first_edge_index[edge.index + 1];
    }
    for (size_t index = 0; index < reduced_node_ids.size(); ++index) {
        first_edge_index[index + 1] += first_edge_index[index];
    }

    // This is one Dijkstra search from the node, inside its chain. It keeps for each reduced node
    // and each kept node its distance, and the index of the reduced node before it in the search.
    // By index: the distance between the node and each reduced node.
    std::vector<double> distances(reduced_node_ids.size(), infinity);
    // By index: the index of the reduced node before each reduced node in the search, -1 when
    // unreached (or for the starting node itself), and `node_index` for a neighbor of the start.
    std::vector<int32_t> previous_indexes(reduced_node_ids.size(), -1);
    // By kept_index: the distance between the node and each kept node.
    std::vector<double> kept_distances(kept_node_ids.size(), infinity);
    // By kept_index: the index of the reduced node before each kept node in the search.
    std::vector<int32_t> kept_previous_indexes(kept_node_ids.size(), -1);
    // The reduced nodes to visit, as (distance, index), the smallest distance first.
    ReducedNodesToVisit to_visit;
    // The index of the node itself.
    const int32_t node_index = find_index_in_the_reduced_node_ids_of_the_chain(reduced_node_ids, node_id);
    distances[node_index] = 0.0;
    to_visit.emplace(0.0, node_index);
    while (!to_visit.empty()) {
        const auto [distance, index] = to_visit.top();
        to_visit.pop();
        if (distance > distances[index]) {
            continue;
        }
        for (int32_t edge_index = first_edge_index[index]; edge_index < first_edge_index[index + 1];
             ++edge_index) {
            const SearchedEdge& edge = searched_edges[edge_index];
            const double candidate = distance + edge.weight;
            if (edge.other_index >= 0) {
                if (candidate < distances[edge.other_index]) {
                    distances[edge.other_index] = candidate;
                    previous_indexes[edge.other_index] = index;
                    to_visit.emplace(candidate, edge.other_index);
                }
            } else if (candidate < kept_distances[edge.kept_index]) {
                kept_distances[edge.kept_index] = candidate;
                kept_previous_indexes[edge.kept_index] = index;
            }
        }
    }

    std::vector<RouteToTheBoundary> routes;
    for (size_t kept_index = 0; kept_index < kept_node_ids.size(); ++kept_index) {
        if (kept_distances[kept_index] == infinity) {
            continue;
        }
        RouteToTheBoundary& route = routes.emplace_back(
            RouteToTheBoundary{kept_node_ids[kept_index], kept_distances[kept_index], {}});
        if (inverse) {
            // This loop collects the reduced nodes from the kept node towards the node, without
            // the node itself.
            for (int32_t index = kept_previous_indexes[kept_index]; index != node_index;
                 index = previous_indexes[index]) {
                route.hidden_node_ids.push_back(reduced_node_ids[index]);
            }
        }
    }
    // A row is in ascending id of its kept nodes
    std::sort(routes.begin(), routes.end(), [](const RouteToTheBoundary& a, const RouteToTheBoundary& b) {
        return a.kept_node_id < b.kept_node_id;
    });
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
                                                            {origin_index}, {origin_index + 1}, 0, 0.0, 0)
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
