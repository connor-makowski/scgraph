#include <algorithm>
#include <cmath>
#include <limits>
#include <tuple>
#include "graph.hpp"
#include "reduced_query.hpp"
#include "search_buffers.hpp"
#include "tasks_on_threads.hpp"

namespace {

// The buffers of this file, one set for each thread. They are not the buffers of the searches
// of graph.cpp: a search that runs on this thread, such as an A* search whose heuristic calls
// find_route_weights, keeps its own.
thread_local StampedBoundaryMap tl_boundary_map;
thread_local ReducedQueryScratch tl_scratch_for_chains;

}  // namespace

// find_route_weights gives the weight of the shortest route from each origin to each
// destination, or infinity when no route joins them. GeoGraph.get_weight_matrix calls it. It
// builds one tree for each origin, and it replaces each end once. One search for each pair
// would replace both ends again at every level. The terms are those of reduced_query.hpp.
//
// WHAT IT ANSWERS
//   An origin is one node id. A destination is a list of node ids, where a route may end, such
//   as the nodes of a junction with turn restrictions. So a destination is one end, whose
//   entries are these nodes at distance 0. When the nodes of a destination hold the origin, the
//   weight of the pair is 0. The result has one row of M weights for each origin.
//
// HOW THE DATA IS STORED
//   On each level, destination_entries_of_each_level holds the entries of all the destinations
//   at reduced nodes, sorted by chain id, then by destination, then by distance. So the entries
//   of one destination in one chain are side by side, and the first one has the smallest
//   distance.
//
// HOW A RUN GOES
//   1. find_entries_on_each_level replaces each end once by its entries on each level, as step 4
//      of run_reduced_entries does, without a search. The entries of one level are the ends of
//      the next level. The entries of the last level are kept ids of its kept graph.
//   2. The call builds the tree of each origin on the last level from the entries of the origin,
//      as cached_shortest_path does. The tree lives until the row of the origin is written: the
//      call reads no tree of kept_cache_ and adds none. The weight of a
//      pair is the smallest sum of a tree distance and the distance of a destination entry with
//      the same kept id.
//   3. On each level, lower_weights_with_routes_in_chains takes each chain that holds an entry of the
//      origin. It skips a destination when the smallest distance of the origin in the chain,
//      plus the smallest distance of the destination in the chain, is not below the weight of
//      the pair. When a destination is left, one Dijkstra runs from the origin entries of the
//      chain, on the edges of the level inside the chain. It stops at the largest value of
//      (weight of the pair - smallest distance of the destination) among the destinations left.
//      The weight of each pair is then the smallest sum of a reached distance and the distance
//      of a destination entry, when this sum is smaller.
//   Steps 2 and 3 of two origins do not depend on each other. So each origin is one task of
//   run_tasks_on_threads (tasks_on_threads.hpp), and the result does not depend on the count
//   of threads.
//   Example: the path of 7 nodes of reduced_query.hpp, with one level. The origin is node 4.
//   Its entries on the last level are {1: 1, 2: 7}, so its tree gives kept ids 0, 1 and 2 the
//   distances 10, 1 and 7. Destination A is node 5, with the entries {1: 3, 2: 5}: step 2 gives
//   min(1 + 3, 7 + 5) = 4. Destination B is the nodes 3 and 5, with the entries {1: 0, 2: 5}:
//   step 2 gives 1. In step 3, chain 1 holds the origin entry 4 and the entry 5 of A and of B,
//   all at distance 0. A and B are left, because 0 + 0 is below 4 and below 1. The Dijkstra
//   stops at max(4 - 0, 1 - 0) = 4. It reaches node 4 at 0 and node 5 at 2. A gets the weight 2,
//   and B keeps the weight 1.
//
// WHY THE RESULT IS RIGHT
//   The proof of run_reduced_entries holds for each pair. A route that passes
//   through a kept node of the last level enters its kept graph at an entry of the origin, and
//   leaves it at an entry of the destination: step 2 gives the shortest such route. A route
//   that passes through no kept node of some level stays inside one chain of this level,
//   between an entry of each end, and step 3 gives the shortest such route. The weights are 0
//   or more, so a route in a chain is not shorter than the sum of the two smallest distances,
//   and the skip of step 3 is right. For the same reason, a node beyond the stop distance gives
//   no destination a route below the weight of its pair.
Graph::EndOnEachLevel Graph::find_entries_on_each_level(std::vector<std::pair<int, double>> entries_of_the_end,
                                                            bool is_destination) const {
    EndOnEachLevel end{{this}, {std::move(entries_of_the_end)}};
    // A new map would allocate one slot for each kept node of each level, for each end. So the
    // call reuses the map of its thread.
    StampedBoundaryMap& boundary_map = tl_boundary_map;
    while (true) {
        const Graph& level = *end.levels.back();
        level.ensure_kept_graph();
        populate_kept_boundary_map(
            level, level.edges(),
            is_destination ? level.get_reduced_inverse_graph_csr() : level.get_reduced_graph_csr(),
            end.entries_on_each_level.back(), is_destination, true, boundary_map);
        end.entries_on_each_level.push_back(boundary_map.entries);
        const auto& next_level = level.get_second_level_graph();
        if (!next_level || !next_level->get_reduction()) {
            return end;
        }
        end.levels.push_back(next_level.get());
    }
}

namespace {

// An entry of a destination at a reduced node of one level. destination_index is the place of
// the destination in node_ids_of_each_destination.
struct DestinationEntryInChain {
    int32_t chain_id;
    size_t destination_index;
    int node_id;
    double distance;
};

// Step 3 of find_route_weights, for one origin on one level: it lowers the weights of
// weight_to_each_destination. search_same_chain_intra (reduced_query.hpp) serves one pair: it
// keeps one best target and stops at one bound. This search serves every destination of a
// chain, so it has its own loop. origin_entries are the entries of the origin on this level. destination_entries are the entries of all the destinations on this
// level, sorted by chain id, then by destination, then by distance.
void lower_weights_with_routes_in_chains(const GraphReducer& level,
                                   const std::vector<std::pair<int, double>>& origin_entries,
                                   const std::vector<DestinationEntryInChain>& destination_entries,
                                   std::vector<double>& weight_to_each_destination, ReducedQueryScratch& scratch) {
    const auto chain_ids = level.get_reduced_node_chain_ids_internal();
    const auto off = level.edges().all_node_first_edge_ids();
    const auto dst = level.edges().all_edge_destination_node_ids();
    const auto wts = level.edges().all_weights();
    const std::greater<> compare;
    // The origin entries at reduced nodes, sorted by chain id, then by distance
    auto& entries = scratch.sc_orig;
    entries.clear();
    for (const auto& [node_id, distance] : origin_entries) {
        if (chain_ids[node_id] >= 0 && std::isfinite(distance)) {
            entries.emplace_back(node_id, distance);
        }
    }
    std::sort(entries.begin(), entries.end(), [&](const auto& a, const auto& b) {
        return std::pair(chain_ids[a.first], a.second) < std::pair(chain_ids[b.first], b.second);
    });
    size_t last = 0;
    for (size_t first = 0; first < entries.size(); first = last) {
        const int32_t chain_id = chain_ids[entries[first].first];
        for (last = first + 1; last < entries.size() && chain_ids[entries[last].first] == chain_id; ++last) {
        }
        const auto chain_begin = std::lower_bound(destination_entries.begin(), destination_entries.end(), chain_id,
                                                  [](const auto& entry, int32_t id) { return entry.chain_id < id; });
        const auto chain_end = std::upper_bound(chain_begin, destination_entries.end(), chain_id,
                                                [](int32_t id, const auto& entry) { return id < entry.chain_id; });
        double stop_distance = -std::numeric_limits<double>::infinity();
        for (auto entry = chain_begin; entry != chain_end; ++entry) {
            const bool has_smallest_distance =
                entry == chain_begin || (entry - 1)->destination_index != entry->destination_index;
            const double weight = weight_to_each_destination[entry->destination_index];
            if (has_smallest_distance && entries[first].second + entry->distance < weight) {
                stop_distance = std::max(stop_distance, weight - entry->distance);
            }
        }
        if (stop_distance == -std::numeric_limits<double>::infinity()) {
            continue;
        }
        const auto [state, stamp] = scratch.sc_states.acquire(chain_ids.size());
        auto& open_leaves = scratch.sc_open;
        open_leaves.clear();
        for (size_t k = first; k < last; ++k) {
            state[entries[k].first] = {entries[k].second, -1, stamp};
            open_leaves.emplace_back(entries[k].second, entries[k].first);
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
        }
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            const auto [distance, u] = open_leaves.back();
            open_leaves.pop_back();
            if (distance >= stop_distance) {
                break;
            }
            if (distance > state[u].dist) {
                continue;
            }
            for (int32_t e = off[u]; e < off[u + 1]; ++e) {
                const int v = dst[e];
                const double new_distance = distance + wts[e];
                if (chain_ids[v] == chain_id && new_distance < stop_distance &&
                    (state[v].stamp != stamp || new_distance < state[v].dist)) {
                    state[v] = {new_distance, u, stamp};
                    open_leaves.emplace_back(new_distance, v);
                    std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                }
            }
        }
        // Each reached distance is the weight of a real route. So the minimum is right for every
        // destination of the chain, also for a destination that the test above skipped.
        for (auto entry = chain_begin; entry != chain_end; ++entry) {
            if (state[entry->node_id].stamp == stamp) {
                double& weight = weight_to_each_destination[entry->destination_index];
                weight = std::min(weight, state[entry->node_id].dist + entry->distance);
            }
        }
    }
}

}  // namespace

std::vector<std::vector<double>> Graph::find_route_weights(
    const std::vector<int>& origin_ids, const std::vector<std::vector<int>>& node_ids_of_each_destination) {
    ensure_reduction();
    const double inf = std::numeric_limits<double>::infinity();
    std::vector<std::vector<double>> weights(origin_ids.size(),
                                             std::vector<double>(node_ids_of_each_destination.size(), inf));
    for (const int origin_id : origin_ids) {
        input_check(origin_id, origin_id);
    }
    for (const auto& node_ids : node_ids_of_each_destination) {
        for (const int node_id : node_ids) {
            input_check(node_id, node_id);
        }
    }
    // The origins do not depend on each other, so each origin is one task: it builds the tree
    // of its origin and writes its row of weights.
    const int64_t origin_count = static_cast<int64_t>(origin_ids.size());
    const int thread_count = count_threads_for_tasks(origin_count);
    if (!reduction_) {
        // The first call of graph() builds the arrays of the graph, so it comes before the threads
        const CsrGraph& graph = this->graph();
        run_tasks_on_threads(origin_count, thread_count, [&](int64_t i, int) {
            const TreeData tree = shortest_path_tree(graph, origin_ids[i]);
            for (size_t j = 0; j < node_ids_of_each_destination.size(); ++j) {
                for (const int node_id : node_ids_of_each_destination[j]) {
                    weights[i][j] = std::min(weights[i][j], tree.weights[node_id]);
                }
            }
        });
        return weights;
    }
    std::vector<EndOnEachLevel> destinations;
    for (const auto& node_ids : node_ids_of_each_destination) {
        std::vector<std::pair<int, double>> entries;
        for (const int node_id : node_ids) {
            entries.emplace_back(node_id, 0.0);
        }
        destinations.push_back(find_entries_on_each_level(std::move(entries), true));
    }
    if (destinations.empty()) {
        return weights;
    }
    const std::vector<const Graph*>& levels = destinations.front().levels;
    std::vector<std::vector<DestinationEntryInChain>> destination_entries_of_each_level(levels.size());
    for (size_t level_index = 0; level_index < levels.size(); ++level_index) {
        const auto chain_ids = levels[level_index]->get_reduced_node_chain_ids_internal();
        auto& destination_entries = destination_entries_of_each_level[level_index];
        for (size_t j = 0; j < destinations.size(); ++j) {
            for (const auto& [node_id, distance] : destinations[j].entries_on_each_level[level_index]) {
                if (chain_ids[node_id] >= 0 && std::isfinite(distance)) {
                    destination_entries.push_back({chain_ids[node_id], j, node_id, distance});
                }
            }
        }
        std::sort(destination_entries.begin(), destination_entries.end(), [](const auto& a, const auto& b) {
            return std::tie(a.chain_id, a.destination_index, a.distance) <
                   std::tie(b.chain_id, b.destination_index, b.distance);
        });
    }
    // The thread of a task has its own buffers
    run_tasks_on_threads(origin_count, thread_count, [&](int64_t i, int) {
        const EndOnEachLevel origin = find_entries_on_each_level({{origin_ids[i], 0.0}}, false);
        const KeptTreeData tree = kept_shortest_path_tree(origin.levels.back()->get_kept_graph(),
                                                          origin.entries_on_each_level.back(), 0.0);
        for (size_t j = 0; j < destinations.size(); ++j) {
            for (const auto& [kept_id, distance] : destinations[j].entries_on_each_level.back()) {
                weights[i][j] = std::min(weights[i][j], tree.distances[kept_id] + distance);
            }
        }
        for (size_t level_index = 0; level_index < levels.size(); ++level_index) {
            lower_weights_with_routes_in_chains(*levels[level_index], origin.entries_on_each_level[level_index],
                                                destination_entries_of_each_level[level_index], weights[i],
                                                tl_scratch_for_chains);
        }
    });
    return weights;
}
