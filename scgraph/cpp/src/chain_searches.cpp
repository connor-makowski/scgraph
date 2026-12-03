#include <algorithm>
#include <limits>
#include <queue>
#include "chain_searches.hpp"

namespace {

using MemberToVisit = std::pair<double, int32_t>;
using MembersToVisit = std::priority_queue<MemberToVisit, std::vector<MemberToVisit>, std::greater<MemberToVisit>>;

}  // namespace

int32_t find_member_id(std::span<const int32_t> member_node_ids, int32_t node_id) {
    return static_cast<int32_t>(std::lower_bound(member_node_ids.begin(), member_node_ids.end(), node_id) -
                                member_node_ids.begin());
}

void find_contracted_edges_of_chain(const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges,
                                    const GraphReduction& reduction, std::span<const int32_t> node_member_ids,
                                    int32_t chain_id, ChainSearchScratchpad& scratchpad,
                                    std::vector<ContractedEdge>& contracted_edges) {
    const std::span<const uint8_t> node_is_reduced = reduction.node_is_reduced;
    const std::span<const int32_t> member_node_ids =
        get_nodes_of_chain(reduction.chain_first_member_ids, reduction.member_node_ids, chain_id);
    const std::span<const int32_t> entry_node_ids =
        get_nodes_of_chain(reduction.chain_first_entry_ids, reduction.entry_node_ids, chain_id);
    const std::span<const double> inverse_weights = inverse_edges.weights_of_metrics[0];
    scratchpad.exit_node_ids.clear();
    for (const int32_t member_node_id : member_node_ids) {
        for (int32_t edge_id = edges.node_first_edge_ids[member_node_id];
             edge_id < edges.node_first_edge_ids[member_node_id + 1]; ++edge_id) {
            if (!node_is_reduced[edges.edge_destination_node_ids[edge_id]]) {
                scratchpad.exit_node_ids.push_back(edges.edge_destination_node_ids[edge_id]);
            }
        }
    }
    std::sort(scratchpad.exit_node_ids.begin(), scratchpad.exit_node_ids.end());
    scratchpad.exit_node_ids.erase(std::unique(scratchpad.exit_node_ids.begin(), scratchpad.exit_node_ids.end()),
                             scratchpad.exit_node_ids.end());

    const auto is_farther = [](const std::pair<double, int32_t>& a, const std::pair<double, int32_t>& b) {
        return a > b;
    };
    for (const int32_t exit_node_id : scratchpad.exit_node_ids) {
        scratchpad.member_distances.assign(member_node_ids.size(), std::numeric_limits<double>::infinity());
        scratchpad.member_last_hidden_node_ids.assign(member_node_ids.size(), -1);
        scratchpad.entry_weights.assign(entry_node_ids.size(), std::numeric_limits<double>::infinity());
        scratchpad.entry_first_hidden_node_ids.assign(entry_node_ids.size(), -1);
        scratchpad.entry_last_hidden_node_ids.assign(entry_node_ids.size(), -1);
        scratchpad.members_to_visit.clear();
        // This function takes a shorter route to a member. It stores the distance and the last
        // hidden node of the route.
        const auto reach_member = [&](int32_t member_node_id, double distance, int32_t last_hidden_node_id) {
            const int32_t member_id = node_member_ids[member_node_id];
            if (distance < scratchpad.member_distances[member_id]) {
                scratchpad.member_distances[member_id] = distance;
                scratchpad.member_last_hidden_node_ids[member_id] = last_hidden_node_id;
                scratchpad.members_to_visit.emplace_back(distance, member_id);
                std::push_heap(scratchpad.members_to_visit.begin(), scratchpad.members_to_visit.end(), is_farther);
            }
        };
        for (int32_t edge_id = inverse_edges.node_first_edge_ids[exit_node_id];
             edge_id < inverse_edges.node_first_edge_ids[exit_node_id + 1]; ++edge_id) {
            const int32_t member_node_id = inverse_edges.edge_destination_node_ids[edge_id];
            if (reduction.node_chain_ids[member_node_id] == chain_id) {
                // The member is the last hidden node of every route that it starts
                reach_member(member_node_id, inverse_weights[edge_id], member_node_id);
            }
        }
        while (!scratchpad.members_to_visit.empty()) {
            std::pop_heap(scratchpad.members_to_visit.begin(), scratchpad.members_to_visit.end(), is_farther);
            const auto [distance, member_id] = scratchpad.members_to_visit.back();
            scratchpad.members_to_visit.pop_back();
            if (distance > scratchpad.member_distances[member_id]) {
                continue;
            }
            const int32_t member_node_id = member_node_ids[member_id];
            const int32_t last_hidden_node_id = scratchpad.member_last_hidden_node_ids[member_id];
            for (int32_t edge_id = inverse_edges.node_first_edge_ids[member_node_id];
                 edge_id < inverse_edges.node_first_edge_ids[member_node_id + 1]; ++edge_id) {
                const int32_t origin_node_id = inverse_edges.edge_destination_node_ids[edge_id];
                const double candidate = distance + inverse_weights[edge_id];
                if (node_is_reduced[origin_node_id]) {
                    reach_member(origin_node_id, candidate, last_hidden_node_id);
                } else if (origin_node_id != exit_node_id) {
                    const size_t entry_id =
                        std::lower_bound(entry_node_ids.begin(), entry_node_ids.end(), origin_node_id) -
                        entry_node_ids.begin();
                    if (candidate < scratchpad.entry_weights[entry_id]) {
                        scratchpad.entry_weights[entry_id] = candidate;
                        scratchpad.entry_first_hidden_node_ids[entry_id] = member_node_id;
                        scratchpad.entry_last_hidden_node_ids[entry_id] = last_hidden_node_id;
                    }
                }
            }
        }
        for (size_t entry_id = 0; entry_id < entry_node_ids.size(); ++entry_id) {
            if (scratchpad.entry_weights[entry_id] != std::numeric_limits<double>::infinity()) {
                contracted_edges.push_back(
                    {entry_node_ids[entry_id], exit_node_id, scratchpad.entry_first_hidden_node_ids[entry_id],
                     scratchpad.entry_last_hidden_node_ids[entry_id], scratchpad.entry_weights[entry_id]});
            }
        }
    }
}

std::vector<BoundaryRoute> search_boundary_routes(const CsrGraph& edges, const GraphReduction& reduction,
                                                   int node_id, bool inverse) {
    const double infinity = std::numeric_limits<double>::infinity();
    const int32_t chain_id = reduction.node_chain_ids[node_id];
    const std::span<const int32_t> member_node_ids =
        get_nodes_of_chain(reduction.chain_first_member_ids, reduction.member_node_ids, chain_id);
    const auto is_member = [&](int other_id) { return reduction.node_chain_ids[other_id] == chain_id; };
    // The kept nodes at the other end of the routes. For a row of reduced_inverse_graph they
    // are the entry nodes of the chain. For a row of reduced_graph the search finds them.
    std::vector<int32_t> kept_node_ids;
    if (inverse) {
        const std::span<const int32_t> entry_node_ids =
            get_nodes_of_chain(reduction.chain_first_entry_ids, reduction.entry_node_ids, chain_id);
        kept_node_ids.assign(entry_node_ids.begin(), entry_node_ids.end());
    }
    // SearchedEdge holds an edge that the search follows from a member. `member_id` is the member
    // that the search leaves. The other end is a member or a kept node. `other_member_id` is its
    // member id, or -1 when it is a kept node. `kept_id` is its place in kept_node_ids, or -1
    // when it is a member. So exactly one of the two is -1. The search of a row of reduced_graph
    // follows the edges forwards: `member_id` is the origin of the edge and the other end is its
    // destination. The search of a row of reduced_inverse_graph follows the edges backwards. It
    // follows the edges into each member, from the members and from the entry nodes of the
    // chain. There `member_id` is the destination of the edge and the other end is its origin.
    struct SearchedEdge {
        int32_t member_id, other_member_id, kept_id;
        double weight;
    };
    std::vector<SearchedEdge> searched_edges;
    // The origin is a member when `origin_kept_id` is -1, and a kept node when `origin_member_id`
    // is -1.
    const auto add_edges_of = [&](int origin_node_id, int32_t origin_member_id, int32_t origin_kept_id) {
        for (const auto& [destination_node_id, weight] : edges[origin_node_id]) {
            if (is_member(destination_node_id)) {
                const int32_t destination_member_id = find_member_id(member_node_ids, destination_node_id);
                if (inverse) {
                    searched_edges.push_back({destination_member_id, origin_member_id, origin_kept_id, weight});
                } else {
                    searched_edges.push_back({origin_member_id, destination_member_id, -1, weight});
                }
            } else if (!inverse) {
                // The origin is a member and the destination is not: the destination is kept
                auto kept = std::find(kept_node_ids.begin(), kept_node_ids.end(), destination_node_id);
                if (kept == kept_node_ids.end()) {
                    kept = kept_node_ids.insert(kept, destination_node_id);
                }
                searched_edges.push_back(
                    {origin_member_id, -1, static_cast<int32_t>(kept - kept_node_ids.begin()), weight});
            }
        }
    };
    for (size_t member_id = 0; member_id < member_node_ids.size(); ++member_id) {
        add_edges_of(member_node_ids[member_id], static_cast<int32_t>(member_id), -1);
    }
    if (inverse) {
        for (size_t kept_id = 0; kept_id < kept_node_ids.size(); ++kept_id) {
            add_edges_of(kept_node_ids[kept_id], -1, static_cast<int32_t>(kept_id));
        }
    }
    std::stable_sort(searched_edges.begin(), searched_edges.end(), [](const SearchedEdge& a, const SearchedEdge& b) {
        return a.member_id < b.member_id;
    });
    std::vector<int32_t> member_first_edge_ids(member_node_ids.size() + 1, 0);
    for (const SearchedEdge& edge : searched_edges) {
        ++member_first_edge_ids[edge.member_id + 1];
    }
    for (size_t member_id = 0; member_id < member_node_ids.size(); ++member_id) {
        member_first_edge_ids[member_id + 1] += member_first_edge_ids[member_id];
    }

    // This is one Dijkstra search from the node, inside its chain. It keeps for each member and
    // each kept node its distance, and the member next to it on its route towards the node. This
    // member is -1 when the node itself is next to it.
    std::vector<double> member_distances(member_node_ids.size(), infinity);
    std::vector<int32_t> member_next_member_ids(member_node_ids.size(), -1);
    std::vector<double> kept_distances(kept_node_ids.size(), infinity);
    std::vector<int32_t> kept_next_member_ids(kept_node_ids.size(), -1);
    MembersToVisit members_to_visit;
    const int32_t node_member_id = find_member_id(member_node_ids, node_id);
    member_distances[node_member_id] = 0.0;
    members_to_visit.emplace(0.0, node_member_id);
    while (!members_to_visit.empty()) {
        const auto [distance, member_id] = members_to_visit.top();
        members_to_visit.pop();
        if (distance > member_distances[member_id]) {
            continue;
        }
        for (int32_t edge_id = member_first_edge_ids[member_id]; edge_id < member_first_edge_ids[member_id + 1]; ++edge_id) {
            const SearchedEdge& edge = searched_edges[edge_id];
            const double candidate = distance + edge.weight;
            if (edge.other_member_id >= 0) {
                if (candidate < member_distances[edge.other_member_id]) {
                    member_distances[edge.other_member_id] = candidate;
                    member_next_member_ids[edge.other_member_id] = member_id;
                    members_to_visit.emplace(candidate, edge.other_member_id);
                }
            } else if (candidate < kept_distances[edge.kept_id]) {
                kept_distances[edge.kept_id] = candidate;
                kept_next_member_ids[edge.kept_id] = member_id;
            }
        }
    }

    std::vector<BoundaryRoute> routes;
    for (size_t kept_id = 0; kept_id < kept_node_ids.size(); ++kept_id) {
        if (kept_distances[kept_id] == infinity) {
            continue;
        }
        BoundaryRoute& route = routes.emplace_back(BoundaryRoute{kept_node_ids[kept_id], kept_distances[kept_id], {}});
        if (inverse) {
            // This loop collects the members from the kept node towards the node, without the
            // node itself.
            for (int32_t member_id = kept_next_member_ids[kept_id]; member_id != node_member_id;
                 member_id = member_next_member_ids[member_id]) {
                route.hidden_node_ids.push_back(member_node_ids[member_id]);
            }
        }
    }
    // A row is in ascending id of its kept nodes
    std::sort(routes.begin(), routes.end(),
              [](const BoundaryRoute& a, const BoundaryRoute& b) { return a.kept_node_id < b.kept_node_id; });
    return routes;
}

std::vector<int> search_hidden_nodes(const CsrGraph& edges, const GraphReduction& reduction, int origin_node_id,
                                     int destination_node_id, int32_t chain_id) {
    const double infinity = std::numeric_limits<double>::infinity();
    const std::span<const int32_t> member_node_ids =
        get_nodes_of_chain(reduction.chain_first_member_ids, reduction.member_node_ids, chain_id);
    const auto is_member = [&](int node_id) { return reduction.node_chain_ids[node_id] == chain_id; };
    // These two arrays have one value for each member, by member id. They hold its distance from
    // the origin, and the member before it on its route. This member is -1 when the origin is
    // before it.
    std::vector<double> distances(member_node_ids.size(), infinity);
    std::vector<int32_t> previous_member_ids(member_node_ids.size(), -1);
    MembersToVisit members_to_visit;
    // These two variables hold the same two values for the destination when it is a kept node.
    double destination_distance = infinity;
    int32_t destination_previous_member_id = -1;
    const auto follow_edges = [&](int node_id, double distance, int32_t member_id) {
        for (const auto& [next_node_id, weight] : edges[node_id]) {
            const double candidate = distance + weight;
            if (is_member(next_node_id)) {
                const int32_t next_member_id = find_member_id(member_node_ids, next_node_id);
                if (candidate < distances[next_member_id]) {
                    distances[next_member_id] = candidate;
                    previous_member_ids[next_member_id] = member_id;
                    members_to_visit.emplace(candidate, next_member_id);
                }
            } else if (next_node_id == destination_node_id && candidate < destination_distance) {
                destination_distance = candidate;
                destination_previous_member_id = member_id;
            }
        }
    };
    const int32_t origin_member_id = is_member(origin_node_id) ? find_member_id(member_node_ids, origin_node_id) : -1;
    const int32_t destination_member_id =
        is_member(destination_node_id) ? find_member_id(member_node_ids, destination_node_id) : -1;
    if (origin_member_id != -1) {
        distances[origin_member_id] = 0.0;
        members_to_visit.emplace(0.0, origin_member_id);
    } else {
        follow_edges(origin_node_id, 0.0, -1);
    }
    while (!members_to_visit.empty()) {
        const auto [distance, member_id] = members_to_visit.top();
        members_to_visit.pop();
        // No shorter route to the destination is left
        if (member_id == destination_member_id || distance >= destination_distance) {
            break;
        }
        if (distance == distances[member_id]) {
            follow_edges(member_node_ids[member_id], distance, member_id);
        }
    }
    if (destination_member_id != -1) {
        if (distances[destination_member_id] == infinity) {
            return {};
        }
        destination_previous_member_id = previous_member_ids[destination_member_id];
    } else if (destination_distance == infinity) {
        return {};
    }
    std::vector<int> hidden_node_ids;
    for (int32_t member_id = destination_previous_member_id; member_id != -1 && member_id != origin_member_id;
         member_id = previous_member_ids[member_id]) {
        hidden_node_ids.push_back(member_node_ids[member_id]);
    }
    std::reverse(hidden_node_ids.begin(), hidden_node_ids.end());
    return hidden_node_ids;
}
