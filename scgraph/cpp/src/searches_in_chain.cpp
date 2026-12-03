#include <algorithm>
#include <limits>
#include <queue>
#include "searches_in_chain.hpp"

namespace {

using ReducedNodeToVisit = std::pair<double, int32_t>;
using ReducedNodesToVisit = std::priority_queue<ReducedNodeToVisit, std::vector<ReducedNodeToVisit>, std::greater<ReducedNodeToVisit>>;

}  // namespace

int32_t find_index_in_reduced_node_ids_of_chain(std::span<const int32_t> reduced_node_ids_of_chain,
                                                int32_t node_id) {
    return static_cast<int32_t>(
        std::lower_bound(reduced_node_ids_of_chain.begin(), reduced_node_ids_of_chain.end(), node_id) -
        reduced_node_ids_of_chain.begin());
}

void find_contracted_edges_of_chain(
    const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges, const GraphReduction& reduction,
    std::span<const int32_t> index_of_each_node_in_reduced_node_ids_of_its_chain, int32_t chain_id,
    ThreadContextForSearchInChain& context, std::vector<ContractedEdge>& contracted_edges) {
    const std::span<const uint8_t> node_is_reduced = reduction.node_is_reduced;
    const std::span<const int32_t> reduced_node_ids_of_chain =
        get_nodes_of_chain(reduction.start_of_each_chain_in_reduced_node_ids, reduction.chain_reduced_node_ids, chain_id);
    const std::span<const int32_t> inbound_node_ids_of_chain =
        get_nodes_of_chain(reduction.start_of_each_chain_in_inbound_node_ids, reduction.chain_inbound_node_ids, chain_id);
    const std::span<const double> inverse_weights = inverse_edges.weights_of_metrics[0];
    context.outbound_node_ids_of_chain.clear();
    for (const int32_t reduced_node_id : reduced_node_ids_of_chain) {
        for (int32_t edge_id = edges.node_first_edge_ids[reduced_node_id];
             edge_id < edges.node_first_edge_ids[reduced_node_id + 1]; ++edge_id) {
            if (!node_is_reduced[edges.edge_destination_node_ids[edge_id]]) {
                context.outbound_node_ids_of_chain.push_back(edges.edge_destination_node_ids[edge_id]);
            }
        }
    }
    std::sort(context.outbound_node_ids_of_chain.begin(), context.outbound_node_ids_of_chain.end());
    context.outbound_node_ids_of_chain.erase(std::unique(context.outbound_node_ids_of_chain.begin(), context.outbound_node_ids_of_chain.end()),
                             context.outbound_node_ids_of_chain.end());

    const auto is_farther = [](const std::pair<double, int32_t>& a, const std::pair<double, int32_t>& b) {
        return a > b;
    };
    for (const int32_t outbound_node_id : context.outbound_node_ids_of_chain) {
        context.distance_from_each_reduced_node_to_outbound_node.assign(reduced_node_ids_of_chain.size(), std::numeric_limits<double>::infinity());
        context.last_hidden_node_id_from_each_reduced_node.assign(reduced_node_ids_of_chain.size(), -1);
        context.weight_from_each_inbound_node_to_outbound_node.assign(inbound_node_ids_of_chain.size(), std::numeric_limits<double>::infinity());
        context.first_hidden_node_id_from_each_inbound_node.assign(inbound_node_ids_of_chain.size(), -1);
        context.last_hidden_node_id_from_each_inbound_node.assign(inbound_node_ids_of_chain.size(), -1);
        context.reduced_nodes_to_visit.clear();
        // This function takes a shorter route to a reduced node. It stores the distance and the
        // last hidden node of the route.
        const auto reach_reduced_node = [&](int32_t reduced_node_id, double distance, int32_t last_hidden_node_id) {
            const int32_t index_in_reduced_node_ids_of_chain =
                index_of_each_node_in_reduced_node_ids_of_its_chain[reduced_node_id];
            if (distance <
                context.distance_from_each_reduced_node_to_outbound_node[
                    index_in_reduced_node_ids_of_chain]) {
                context.distance_from_each_reduced_node_to_outbound_node[
                    index_in_reduced_node_ids_of_chain] = distance;
                context.last_hidden_node_id_from_each_reduced_node[index_in_reduced_node_ids_of_chain] =
                    last_hidden_node_id;
                context.reduced_nodes_to_visit.emplace_back(distance, index_in_reduced_node_ids_of_chain);
                std::push_heap(context.reduced_nodes_to_visit.begin(), context.reduced_nodes_to_visit.end(), is_farther);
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
            std::pop_heap(context.reduced_nodes_to_visit.begin(), context.reduced_nodes_to_visit.end(), is_farther);
            const auto [distance, index_in_reduced_node_ids_of_chain] = context.reduced_nodes_to_visit.back();
            context.reduced_nodes_to_visit.pop_back();
            if (distance >
                context.distance_from_each_reduced_node_to_outbound_node[
                    index_in_reduced_node_ids_of_chain]) {
                continue;
            }
            const int32_t reduced_node_id = reduced_node_ids_of_chain[index_in_reduced_node_ids_of_chain];
            const int32_t last_hidden_node_id =
                context.last_hidden_node_id_from_each_reduced_node[index_in_reduced_node_ids_of_chain];
            for (int32_t edge_id = inverse_edges.node_first_edge_ids[reduced_node_id];
                 edge_id < inverse_edges.node_first_edge_ids[reduced_node_id + 1]; ++edge_id) {
                const int32_t origin_node_id = inverse_edges.edge_destination_node_ids[edge_id];
                const double candidate = distance + inverse_weights[edge_id];
                if (node_is_reduced[origin_node_id]) {
                    reach_reduced_node(origin_node_id, candidate, last_hidden_node_id);
                } else if (origin_node_id != outbound_node_id) {
                    const size_t index_in_inbound_node_ids_of_chain =
                        std::lower_bound(inbound_node_ids_of_chain.begin(), inbound_node_ids_of_chain.end(), origin_node_id) -
                        inbound_node_ids_of_chain.begin();
                    if (candidate <
                        context.weight_from_each_inbound_node_to_outbound_node[
                            index_in_inbound_node_ids_of_chain]) {
                        context.weight_from_each_inbound_node_to_outbound_node[
                            index_in_inbound_node_ids_of_chain] = candidate;
                        context.first_hidden_node_id_from_each_inbound_node[
                            index_in_inbound_node_ids_of_chain] = reduced_node_id;
                        context.last_hidden_node_id_from_each_inbound_node[
                            index_in_inbound_node_ids_of_chain] = last_hidden_node_id;
                    }
                }
            }
        }
        for (size_t index_in_inbound_node_ids_of_chain = 0;
             index_in_inbound_node_ids_of_chain < inbound_node_ids_of_chain.size();
             ++index_in_inbound_node_ids_of_chain) {
            if (context.weight_from_each_inbound_node_to_outbound_node[index_in_inbound_node_ids_of_chain] !=
                std::numeric_limits<double>::infinity()) {
                contracted_edges.push_back(
                    {inbound_node_ids_of_chain[index_in_inbound_node_ids_of_chain], outbound_node_id,
                     context.first_hidden_node_id_from_each_inbound_node[index_in_inbound_node_ids_of_chain],
                     context.last_hidden_node_id_from_each_inbound_node[index_in_inbound_node_ids_of_chain],
                     context.weight_from_each_inbound_node_to_outbound_node[
                         index_in_inbound_node_ids_of_chain]});
            }
        }
    }
}

std::vector<RouteToBoundary> search_routes_to_boundary(const CsrGraph& edges,
                                                       const GraphReduction& reduction, int node_id,
                                                       bool inverse) {
    const double infinity = std::numeric_limits<double>::infinity();
    const int32_t chain_id = reduction.node_chain_ids[node_id];
    const std::span<const int32_t> reduced_node_ids_of_chain =
        get_nodes_of_chain(reduction.start_of_each_chain_in_reduced_node_ids, reduction.chain_reduced_node_ids, chain_id);
    const auto is_reduced_node_of_chain = [&](int other_id) { return reduction.node_chain_ids[other_id] == chain_id; };
    // The kept nodes at the other end of the routes. For a row of reduced_inverse_graph they
    // are the inbound nodes of the chain. For a row of reduced_graph the search finds them.
    std::vector<int32_t> kept_node_ids;
    if (inverse) {
        const std::span<const int32_t> inbound_node_ids_of_chain =
            get_nodes_of_chain(reduction.start_of_each_chain_in_inbound_node_ids, reduction.chain_inbound_node_ids, chain_id);
        kept_node_ids.assign(inbound_node_ids_of_chain.begin(), inbound_node_ids_of_chain.end());
    }
    // SearchedEdge holds an edge that the search follows from a reduced node.
    // Its field `index_in_reduced_node_ids_of_chain` is the index of the reduced node that the
    // search leaves. The other end is a reduced node or a kept node. Its field
    // `other_index_in_reduced_node_ids_of_chain` is the index of the other end in
    // `reduced_node_ids_of_chain`, or -1 when it is a kept node.
    // `kept_id` is its place in kept_node_ids, or -1 when it is a reduced node. So exactly one of
    // the two is -1. The search of a row of reduced_graph follows the edges forwards: the reduced
    // node of `index_in_reduced_node_ids_of_chain` is the origin of the edge and the other end
    // is its destination. The search of a row of reduced_inverse_graph follows the edges backwards. It
    // follows the edges into each reduced node, from the reduced nodes and from the inbound nodes
    // of the chain. There the reduced node of `index_in_reduced_node_ids_of_chain` is the
    // destination of the edge and the other end is its origin.
    struct SearchedEdge {
        int32_t index_in_reduced_node_ids_of_chain, other_index_in_reduced_node_ids_of_chain, kept_id;
        double weight;
    };
    std::vector<SearchedEdge> searched_edges;
    // The origin is a reduced node when `origin_kept_id` is -1, and a kept node when
    // `origin_index_in_reduced_node_ids_of_chain` is -1.
    const auto add_edges_of = [&](int origin_node_id, int32_t origin_index_in_reduced_node_ids_of_chain,
                                  int32_t origin_kept_id) {
        for (const auto& [destination_node_id, weight] : edges[origin_node_id]) {
            if (is_reduced_node_of_chain(destination_node_id)) {
                const int32_t destination_index_in_reduced_node_ids_of_chain =
                    find_index_in_reduced_node_ids_of_chain(reduced_node_ids_of_chain, destination_node_id);
                if (inverse) {
                    searched_edges.push_back(
                        {destination_index_in_reduced_node_ids_of_chain,
                         origin_index_in_reduced_node_ids_of_chain, origin_kept_id,
                         weight});
                } else {
                    searched_edges.push_back(
                        {origin_index_in_reduced_node_ids_of_chain,
                         destination_index_in_reduced_node_ids_of_chain, -1, weight});
                }
            } else if (!inverse) {
                // The origin is a reduced node and the destination is not: the destination is kept
                auto kept = std::find(kept_node_ids.begin(), kept_node_ids.end(), destination_node_id);
                if (kept == kept_node_ids.end()) {
                    kept = kept_node_ids.insert(kept, destination_node_id);
                }
                searched_edges.push_back(
                    {origin_index_in_reduced_node_ids_of_chain, -1,
                     static_cast<int32_t>(kept - kept_node_ids.begin()), weight});
            }
        }
    };
    for (size_t index_in_reduced_node_ids_of_chain = 0;
         index_in_reduced_node_ids_of_chain < reduced_node_ids_of_chain.size();
         ++index_in_reduced_node_ids_of_chain) {
        add_edges_of(reduced_node_ids_of_chain[index_in_reduced_node_ids_of_chain],
                     static_cast<int32_t>(index_in_reduced_node_ids_of_chain), -1);
    }
    if (inverse) {
        for (size_t kept_id = 0; kept_id < kept_node_ids.size(); ++kept_id) {
            add_edges_of(kept_node_ids[kept_id], -1, static_cast<int32_t>(kept_id));
        }
    }
    std::stable_sort(searched_edges.begin(), searched_edges.end(), [](const SearchedEdge& a, const SearchedEdge& b) {
        return a.index_in_reduced_node_ids_of_chain < b.index_in_reduced_node_ids_of_chain;
    });
    std::vector<int32_t> first_searched_edge_id_of_each_reduced_node(reduced_node_ids_of_chain.size() + 1, 0);
    for (const SearchedEdge& edge : searched_edges) {
        ++first_searched_edge_id_of_each_reduced_node[edge.index_in_reduced_node_ids_of_chain + 1];
    }
    for (size_t index_in_reduced_node_ids_of_chain = 0;
         index_in_reduced_node_ids_of_chain < reduced_node_ids_of_chain.size();
         ++index_in_reduced_node_ids_of_chain) {
        first_searched_edge_id_of_each_reduced_node[index_in_reduced_node_ids_of_chain + 1] +=
            first_searched_edge_id_of_each_reduced_node[index_in_reduced_node_ids_of_chain];
    }

    // This is one Dijkstra search from the node, inside its chain. It keeps for each reduced node
    // and each kept node its distance, and the index of the reduced node next to it on its route
    // towards the node. This index is -1 when the node itself is next to it.
    std::vector<double> distance_to_each_reduced_node(reduced_node_ids_of_chain.size(), infinity);
    std::vector<int32_t> index_of_next_reduced_node_of_each_reduced_node(
        reduced_node_ids_of_chain.size(), -1);
    std::vector<double> distance_to_each_kept_node(kept_node_ids.size(), infinity);
    std::vector<int32_t> index_of_next_reduced_node_of_each_kept_node(kept_node_ids.size(), -1);
    ReducedNodesToVisit reduced_nodes_to_visit;
    const int32_t node_index_in_reduced_node_ids_of_chain =
        find_index_in_reduced_node_ids_of_chain(reduced_node_ids_of_chain, node_id);
    distance_to_each_reduced_node[node_index_in_reduced_node_ids_of_chain] = 0.0;
    reduced_nodes_to_visit.emplace(0.0, node_index_in_reduced_node_ids_of_chain);
    while (!reduced_nodes_to_visit.empty()) {
        const auto [distance, index_in_reduced_node_ids_of_chain] = reduced_nodes_to_visit.top();
        reduced_nodes_to_visit.pop();
        if (distance > distance_to_each_reduced_node[index_in_reduced_node_ids_of_chain]) {
            continue;
        }
        for (int32_t edge_id =
                 first_searched_edge_id_of_each_reduced_node[index_in_reduced_node_ids_of_chain];
             edge_id <
             first_searched_edge_id_of_each_reduced_node[index_in_reduced_node_ids_of_chain + 1];
             ++edge_id) {
            const SearchedEdge& edge = searched_edges[edge_id];
            const double candidate = distance + edge.weight;
            if (edge.other_index_in_reduced_node_ids_of_chain >= 0) {
                if (candidate <
                    distance_to_each_reduced_node[edge.other_index_in_reduced_node_ids_of_chain]) {
                    distance_to_each_reduced_node[edge.other_index_in_reduced_node_ids_of_chain] = candidate;
                    index_of_next_reduced_node_of_each_reduced_node[
                        edge.other_index_in_reduced_node_ids_of_chain] = index_in_reduced_node_ids_of_chain;
                    reduced_nodes_to_visit.emplace(candidate, edge.other_index_in_reduced_node_ids_of_chain);
                }
            } else if (candidate < distance_to_each_kept_node[edge.kept_id]) {
                distance_to_each_kept_node[edge.kept_id] = candidate;
                index_of_next_reduced_node_of_each_kept_node[edge.kept_id] =
                    index_in_reduced_node_ids_of_chain;
            }
        }
    }

    std::vector<RouteToBoundary> routes;
    for (size_t kept_id = 0; kept_id < kept_node_ids.size(); ++kept_id) {
        if (distance_to_each_kept_node[kept_id] == infinity) {
            continue;
        }
        RouteToBoundary& route = routes.emplace_back(RouteToBoundary{kept_node_ids[kept_id], distance_to_each_kept_node[kept_id], {}});
        if (inverse) {
            // This loop collects the reduced nodes from the kept node towards the node, without
            // the node itself.
            for (int32_t index_in_reduced_node_ids_of_chain =
                     index_of_next_reduced_node_of_each_kept_node[kept_id];
                 index_in_reduced_node_ids_of_chain != node_index_in_reduced_node_ids_of_chain;
                 index_in_reduced_node_ids_of_chain =
                     index_of_next_reduced_node_of_each_reduced_node[index_in_reduced_node_ids_of_chain]) {
                route.hidden_node_ids.push_back(
                    reduced_node_ids_of_chain[index_in_reduced_node_ids_of_chain]);
            }
        }
    }
    // A row is in ascending id of its kept nodes
    std::sort(routes.begin(), routes.end(),
              [](const RouteToBoundary& a, const RouteToBoundary& b) { return a.kept_node_id < b.kept_node_id; });
    return routes;
}

std::vector<int> find_hidden_nodes_between(const CsrGraph& edges, const GraphReduction& reduction, int origin_node_id,
                                     int destination_node_id, int32_t chain_id) {
    const double infinity = std::numeric_limits<double>::infinity();
    const std::span<const int32_t> reduced_node_ids_of_chain =
        get_nodes_of_chain(reduction.start_of_each_chain_in_reduced_node_ids, reduction.chain_reduced_node_ids, chain_id);
    const auto is_reduced_node_of_chain = [&](int node_id) { return reduction.node_chain_ids[node_id] == chain_id; };
    // These two arrays have one value for each reduced node, by index in
    // `reduced_node_ids_of_chain`. They hold its distance from the origin, and the index of the
    // reduced node before it on its route. This index is -1 when the origin is before it.
    std::vector<double> distances(reduced_node_ids_of_chain.size(), infinity);
    std::vector<int32_t> index_of_previous_reduced_node_of_each_reduced_node(
        reduced_node_ids_of_chain.size(), -1);
    ReducedNodesToVisit reduced_nodes_to_visit;
    // These two variables hold the same two values for the destination when it is a kept node.
    double destination_distance = infinity;
    int32_t destination_previous_index_in_reduced_node_ids_of_chain = -1;
    const auto follow_edges = [&](int node_id, double distance, int32_t index_in_reduced_node_ids_of_chain) {
        for (const auto& [next_node_id, weight] : edges[node_id]) {
            const double candidate = distance + weight;
            if (is_reduced_node_of_chain(next_node_id)) {
                const int32_t next_index_in_reduced_node_ids_of_chain =
                    find_index_in_reduced_node_ids_of_chain(reduced_node_ids_of_chain, next_node_id);
                if (candidate < distances[next_index_in_reduced_node_ids_of_chain]) {
                    distances[next_index_in_reduced_node_ids_of_chain] = candidate;
                    index_of_previous_reduced_node_of_each_reduced_node[
                        next_index_in_reduced_node_ids_of_chain] = index_in_reduced_node_ids_of_chain;
                    reduced_nodes_to_visit.emplace(candidate, next_index_in_reduced_node_ids_of_chain);
                }
            } else if (next_node_id == destination_node_id && candidate < destination_distance) {
                destination_distance = candidate;
                destination_previous_index_in_reduced_node_ids_of_chain = index_in_reduced_node_ids_of_chain;
            }
        }
    };
    const int32_t origin_index_in_reduced_node_ids_of_chain =
        is_reduced_node_of_chain(origin_node_id)
            ? find_index_in_reduced_node_ids_of_chain(reduced_node_ids_of_chain, origin_node_id)
            : -1;
    const int32_t destination_index_in_reduced_node_ids_of_chain =
        is_reduced_node_of_chain(destination_node_id)
            ? find_index_in_reduced_node_ids_of_chain(reduced_node_ids_of_chain, destination_node_id)
            : -1;
    if (origin_index_in_reduced_node_ids_of_chain != -1) {
        distances[origin_index_in_reduced_node_ids_of_chain] = 0.0;
        reduced_nodes_to_visit.emplace(0.0, origin_index_in_reduced_node_ids_of_chain);
    } else {
        follow_edges(origin_node_id, 0.0, -1);
    }
    while (!reduced_nodes_to_visit.empty()) {
        const auto [distance, index_in_reduced_node_ids_of_chain] = reduced_nodes_to_visit.top();
        reduced_nodes_to_visit.pop();
        // No shorter route to the destination is left
        if (index_in_reduced_node_ids_of_chain == destination_index_in_reduced_node_ids_of_chain ||
            distance >= destination_distance) {
            break;
        }
        if (distance == distances[index_in_reduced_node_ids_of_chain]) {
            follow_edges(reduced_node_ids_of_chain[index_in_reduced_node_ids_of_chain], distance,
                         index_in_reduced_node_ids_of_chain);
        }
    }
    if (destination_index_in_reduced_node_ids_of_chain != -1) {
        if (distances[destination_index_in_reduced_node_ids_of_chain] == infinity) {
            return {};
        }
        destination_previous_index_in_reduced_node_ids_of_chain =
            index_of_previous_reduced_node_of_each_reduced_node
                [destination_index_in_reduced_node_ids_of_chain];
    } else if (destination_distance == infinity) {
        return {};
    }
    std::vector<int> hidden_node_ids;
    for (int32_t index_in_reduced_node_ids_of_chain =
             destination_previous_index_in_reduced_node_ids_of_chain;
         index_in_reduced_node_ids_of_chain != -1 &&
         index_in_reduced_node_ids_of_chain != origin_index_in_reduced_node_ids_of_chain;
         index_in_reduced_node_ids_of_chain =
             index_of_previous_reduced_node_of_each_reduced_node[index_in_reduced_node_ids_of_chain]) {
        hidden_node_ids.push_back(reduced_node_ids_of_chain[index_in_reduced_node_ids_of_chain]);
    }
    std::reverse(hidden_node_ids.begin(), hidden_node_ids.end());
    return hidden_node_ids;
}
