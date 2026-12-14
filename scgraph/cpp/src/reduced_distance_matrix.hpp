#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <unordered_map>
#include <utility>
#include <vector>

#include "graph.hpp"
#include "searches_in_chain.hpp"
#include "tasks_on_threads.hpp"

// compute_reduced_distance_matrix computes the shortest-path distances from each origin node
// to each destination group on a reduced graph, over any number of reduction levels.
//
// WHAT IT ANSWERS
//   Given `origin_ids` (M_o origin node ids) and `destination_node_groups` (M_d groups of
//   destination node ids; each group is one node id, or every node id of a junction in a
//   network with turn restrictions), the function returns a flat row-major vector of M_o * M_d
//   distances. Entry (i, j) is the length of the shortest directed route from origin_ids[i] to
//   any node in destination_node_groups[j], or infinity when no route connects them.
//   The weights of the graph must be 0 or more, as in Dijkstra and cached_shortest_path.
//
// HOW THE DATA IS STORED
//   A reduction has L levels (level 0 is the caller's graph; level l + 1 is the kept graph of
//   level l; G_L is the kept graph of the deepest level, with K nodes).
//   For each unique origin i and each level l in 0..L:
//     forward_profiles[l][i] holds pairs (node_id, distance) for every node of level l
//     reachable from origin i by going strictly upward through chains of levels 0..l-1.
//   For each unique destination group j and each level l in 0..L:
//     backward_profiles[l][j] holds pairs (node_id, distance) for every node of level l that
//     can reach a node in group j by going strictly downward through chains of levels l-1..0.
//   Example: a directed path 0 -> 1 -> 2 -> 3 with weights 2, 3, 4 and 1 level of reduction
//   hides nodes 1 and 2 in chain 0 (kept nodes 0 and 3 become kept ids 0 and 1).
//   From origin 1: forward_profiles[0] = [(1, 0)], forward_profiles[1] = [(1, 7)] (kept id 1,
//   node 3). To destination [2]: backward_profiles[0] = [(2, 0)], backward_profiles[1] = [(0, 5)]
//   (kept id 0, node 0).
//
// HOW A RUN GOES
//   1. Upward projection (levels 0 to L-1): build forward_profiles[l+1] from
//      forward_profiles[l] (using reduced_graph or find_routes_to_the_boundary forwards) and
//      backward_profiles[l+1] from backward_profiles[l] (using reduced_inverse_graph or
//      find_routes_to_the_boundary backwards). When routes to the boundary are searched, cache
//      each reduced node's routes once per level and direction.
//   2. Top-level matrix solve on G_L: let U be the distinct nodes in forward_profiles[L] and W
//      be the distinct nodes in backward_profiles[L].
//      - When |U| < unique_origin_count and |U| * |W| <= 4,000,000, run |U| single-source
//        Dijkstras on G_L (stopping once all |W| targets are settled), then contract
//        forward_profiles[L][i] and backward_profiles[L][j] against that table.
//      - Otherwise, run one multi-source Dijkstra on G_L per unique origin i (seeded with
//        forward_profiles[L][i], stopping once all |W| targets are settled), then contract
//        against backward_profiles[L][j].
//      When top-level work is large enough, run the independent Dijkstras on threads with
//      run_tasks_on_threads.
//      Set distance 0 wherever an origin id is in a destination group.
//   3. Lower-level intra-chain refinement (levels L-1 down to 0): group reduced entries of
//      forward_profiles[l] and backward_profiles[l] by chain id. For each chain c touched by
//      both an origin i and a destination j, skip (i, j) whenever
//      min_orig_dist(i, c) + min_dest_dist(j, c) >= current_best(i, j). For each origin i with
//      surviving destinations in chain c, run one chain-restricted Dijkstra on level l's edges
//      inside chain c up to max_j(current_best(i, j) - min_dest_dist(j, c)), and update
//      current_best(i, j).
//   Example (continued): from origin 1 to destination [2], G_1 has edge 0 -> 1 of weight 9,
//   so phase 2 finds no route from kept id 1 to kept id 0 (distance inf). Phase 3 sees that
//   origin 1 and destination 2 share chain 0 at level 0, runs Dijkstra inside chain 0 from 1,
//   and finds distance 3.
//
// WHY THE RESULT IS RIGHT
//   Every route P from an origin to a destination has a highest level h in 0..L that it visits.
//   If h = L, P enters G_L at some node u in forward_profiles[L] and leaves at some w in
//   backward_profiles[L], so phase 2 finds its exact length. If h < L, P visits no node of
//   level h + 1, so its subpath in level h stays inside one chain c of level h between a node
//   in forward_profiles[h] and a node in backward_profiles[h]. Because edge weights are 0 or
//   more, the lower-bound test in phase 3 never skips a chain that can improve current_best,
//   and the chain-restricted Dijkstra finds the shortest such route.

namespace reduced_distance_matrix_detail {

struct StampedMinMap {
    std::vector<uint32_t> stamps;
    std::vector<double> distances;
    std::vector<int> keys;
    uint32_t current_stamp = 0;

    void reset(size_t size) {
        if (stamps.size() < size) {
            stamps.resize(size, 0);
            distances.resize(size, 0.0);
        }
        if (++current_stamp == 0) {
            std::fill(stamps.begin(), stamps.end(), 0);
            current_stamp = 1;
        }
        keys.clear();
    }

    void relax(int key, double distance) {
        if (stamps[key] != current_stamp) {
            stamps[key] = current_stamp;
            distances[key] = distance;
            keys.push_back(key);
        } else if (distance < distances[key]) {
            distances[key] = distance;
        }
    }

    void export_to(std::vector<std::pair<int, double>>& out) const {
        out.clear();
        out.reserve(keys.size());
        for (int key : keys) {
            out.emplace_back(key, distances[key]);
        }
    }
};

struct DijkstraScratch {
    std::vector<uint32_t> stamps;
    std::vector<double> distances;
    std::vector<std::pair<double, int>> open;
    uint32_t current_stamp = 0;

    void reset(size_t size) {
        if (stamps.size() < size) {
            stamps.resize(size, 0);
            distances.resize(size, 0.0);
        }
        if (++current_stamp == 0) {
            std::fill(stamps.begin(), stamps.end(), 0);
            current_stamp = 1;
        }
        open.clear();
    }
};

struct NodeGroupHash {
    size_t operator()(const std::vector<int>& group) const noexcept {
        size_t hash = group.size();
        for (int node_id : group) {
            hash ^= std::hash<int>{}(node_id) + 0x9e3779b97f4a7c15ULL + (hash << 6) + (hash >> 2);
        }
        return hash;
    }
};

inline void run_dijkstra_to_targets(
    const CsrGraph& graph,
    const std::vector<std::pair<int, double>>& seeds,
    const std::vector<uint8_t>& is_target,
    int target_count,
    DijkstraScratch& scratch
) {
    const size_t node_count = graph.size();
    scratch.reset(node_count);
    if (seeds.empty() || target_count == 0) {
        return;
    }

    const uint32_t stamp = scratch.current_stamp;
    auto& stamps = scratch.stamps;
    auto& distances = scratch.distances;
    auto& open = scratch.open;
    const std::greater<> compare;

    for (const auto& [node_id, distance] : seeds) {
        if (!std::isfinite(distance)) {
            continue;
        }
        if (stamps[node_id] != stamp || distance < distances[node_id]) {
            stamps[node_id] = stamp;
            distances[node_id] = distance;
            open.emplace_back(distance, node_id);
            std::push_heap(open.begin(), open.end(), compare);
        }
    }

    const auto node_first_edge_ids = graph.all_node_first_edge_ids();
    const auto edge_destination_node_ids = graph.all_edge_destination_node_ids();
    const auto weights = graph.all_weights();
    int remaining = target_count;

    while (!open.empty()) {
        std::pop_heap(open.begin(), open.end(), compare);
        const auto [current_distance, node_id] = open.back();
        open.pop_back();
        if (current_distance > distances[node_id]) {
            continue;
        }
        if (is_target[node_id]) {
            if (--remaining == 0) {
                break;
            }
        }
        for (int32_t edge_id = node_first_edge_ids[node_id], end = node_first_edge_ids[node_id + 1];
             edge_id < end; ++edge_id) {
            const double weight = weights[edge_id];
            if (!std::isfinite(weight)) {
                continue;
            }
            const double next_distance = current_distance + weight;
            const int neighbor_id = edge_destination_node_ids[edge_id];
            if (stamps[neighbor_id] != stamp || next_distance < distances[neighbor_id]) {
                stamps[neighbor_id] = stamp;
                distances[neighbor_id] = next_distance;
                open.emplace_back(next_distance, neighbor_id);
                std::push_heap(open.begin(), open.end(), compare);
            }
        }
    }
}

inline void project_profiles_one_level(
    const GraphReducer& level,
    const std::vector<std::vector<std::pair<int, double>>>& input_profiles,
    bool inverse,
    std::vector<std::vector<std::pair<int, double>>>& output_profiles
) {
    const auto is_reduced = level.get_is_reduced_internal();
    const auto& reduction = level.get_reduction();
    const bool has_routes = reduction->has_routes_to_the_boundary();
    const auto& node_to_kept_id = level.get_node_to_kept_id();
    const size_t kept_count = level.get_kept_node_ids().size();
    const CsrGraph& base_graph = level.edges();
    const CsrGraph& reduced_csr =
        inverse ? level.get_reduced_inverse_graph_csr() : level.get_reduced_graph_csr();

    const auto reduced_first_edge_ids =
        has_routes ? reduced_csr.all_node_first_edge_ids() : std::span<const int32_t>{};
    const auto reduced_destination_ids =
        has_routes ? reduced_csr.all_edge_destination_node_ids() : std::span<const int32_t>{};
    const auto reduced_weights =
        has_routes ? reduced_csr.all_weights() : std::span<const double>{};

    // Cache find_routes_to_the_boundary per unique reduced node when routes are searched.
    std::unordered_map<int, std::vector<std::pair<int, double>>> route_cache;

    StampedMinMap min_map;
    output_profiles.resize(input_profiles.size());

    for (size_t profile_index = 0; profile_index < input_profiles.size(); ++profile_index) {
        min_map.reset(kept_count);
        for (const auto& [node_id, start_distance] : input_profiles[profile_index]) {
            if (!std::isfinite(start_distance)) {
                continue;
            }
            if (!is_reduced[node_id]) {
                const int kept_id = node_to_kept_id[node_id];
                if (kept_id >= 0) {
                    min_map.relax(kept_id, start_distance);
                }
            } else if (has_routes) {
                for (int32_t edge_id = reduced_first_edge_ids[node_id];
                     edge_id < reduced_first_edge_ids[node_id + 1]; ++edge_id) {
                    const double weight = reduced_weights[edge_id];
                    if (!std::isfinite(weight)) {
                        continue;
                    }
                    const int kept_id = node_to_kept_id[reduced_destination_ids[edge_id]];
                    if (kept_id >= 0) {
                        min_map.relax(kept_id, start_distance + weight);
                    }
                }
            } else {
                auto it = route_cache.find(node_id);
                if (it == route_cache.end()) {
                    std::vector<std::pair<int, double>> cached;
                    for (const RouteToTheBoundary& route :
                         find_routes_to_the_boundary(base_graph, *reduction, node_id, inverse, false)) {
                        if (!std::isfinite(route.weight)) {
                            continue;
                        }
                        const int kept_id = node_to_kept_id[route.kept_node_id];
                        if (kept_id >= 0) {
                            cached.emplace_back(kept_id, route.weight);
                        }
                    }
                    it = route_cache.emplace(node_id, std::move(cached)).first;
                }
                for (const auto& [kept_id, weight] : it->second) {
                    min_map.relax(kept_id, start_distance + weight);
                }
            }
        }
        min_map.export_to(output_profiles[profile_index]);
    }
}

}  // namespace reduced_distance_matrix_detail

inline std::vector<double> compute_reduced_distance_matrix(
    Graph& root,
    const std::vector<int>& origin_ids,
    const std::vector<std::vector<int>>& destination_node_groups
) {
    root.ensure_reduction();
    if (!root.get_has_reduced_graph()) {
        throw std::invalid_argument("Graph has no reduction.");
    }

    const int root_node_count = root.size();
    for (int node_id : origin_ids) {
        if (node_id < 0 || node_id >= root_node_count) {
            throw std::out_of_range("Origin node id out of range.");
        }
    }
    for (const auto& group : destination_node_groups) {
        for (int node_id : group) {
            if (node_id < 0 || node_id >= root_node_count) {
                throw std::out_of_range("Destination node id out of range.");
            }
        }
    }

    const size_t origin_count = origin_ids.size();
    const size_t destination_count = destination_node_groups.size();
    if (origin_count == 0 || destination_count == 0) {
        return {};
    }

    // Collect reduction levels: levels[0] = root, levels[1] = level 2, ..., levels[L-1] = deepest.
    std::vector<const GraphReducer*> levels;
    {
        const Graph* current = &root;
        while (current != nullptr && current->get_has_reduced_graph()) {
            current->ensure_kept_graph();
            levels.push_back(current);
            current = current->get_second_level_graph().get();
        }
    }
    const size_t level_count = levels.size();
    const CsrGraph& top_graph = levels.back()->get_kept_graph();
    const size_t top_node_count = top_graph.size();

    // Deduplicate origins and destination groups.
    std::vector<int> unique_origin_ids;
    std::vector<int> origin_index_in_unique(origin_count);
    {
        std::unordered_map<int, int> seen;
        seen.reserve(origin_count);
        for (size_t i = 0; i < origin_count; ++i) {
            auto [it, inserted] =
                seen.emplace(origin_ids[i], static_cast<int>(unique_origin_ids.size()));
            if (inserted) {
                unique_origin_ids.push_back(origin_ids[i]);
            }
            origin_index_in_unique[i] = it->second;
        }
    }

    std::vector<std::vector<int>> unique_destination_groups;
    std::vector<int> destination_index_in_unique(destination_count);
    {
        std::unordered_map<std::vector<int>, int, reduced_distance_matrix_detail::NodeGroupHash> seen;
        seen.reserve(destination_count);
        for (size_t j = 0; j < destination_count; ++j) {
            std::vector<int> key = destination_node_groups[j];
            if (key.size() > 1) {
                std::sort(key.begin(), key.end());
                key.erase(std::unique(key.begin(), key.end()), key.end());
            }
            auto [it, inserted] =
                seen.emplace(std::move(key), static_cast<int>(unique_destination_groups.size()));
            if (inserted) {
                unique_destination_groups.push_back(it->first);
            }
            destination_index_in_unique[j] = it->second;
        }
    }

    const size_t unique_origin_count = unique_origin_ids.size();
    const size_t unique_destination_count = unique_destination_groups.size();
    const double inf = std::numeric_limits<double>::infinity();

    // Phase 1: Upward projection from level 0 to top level L.
    std::vector<std::vector<std::vector<std::pair<int, double>>>> forward_profiles(level_count + 1);
    std::vector<std::vector<std::vector<std::pair<int, double>>>> backward_profiles(level_count + 1);

    forward_profiles[0].resize(unique_origin_count);
    for (size_t i = 0; i < unique_origin_count; ++i) {
        forward_profiles[0][i] = {{unique_origin_ids[i], 0.0}};
    }
    backward_profiles[0].resize(unique_destination_count);
    for (size_t j = 0; j < unique_destination_count; ++j) {
        const auto& group = unique_destination_groups[j];
        backward_profiles[0][j].reserve(group.size());
        for (int node_id : group) {
            backward_profiles[0][j].emplace_back(node_id, 0.0);
        }
    }

    for (size_t level_index = 0; level_index < level_count; ++level_index) {
        reduced_distance_matrix_detail::project_profiles_one_level(
            *levels[level_index], forward_profiles[level_index], false,
            forward_profiles[level_index + 1]);
        reduced_distance_matrix_detail::project_profiles_one_level(
            *levels[level_index], backward_profiles[level_index], true,
            backward_profiles[level_index + 1]);
    }

    // Sort top-level backward profiles by ascending distance for early break in contraction.
    for (size_t j = 0; j < unique_destination_count; ++j) {
        auto& profile = backward_profiles[level_count][j];
        std::sort(profile.begin(), profile.end(),
                  [](const auto& a, const auto& b) { return a.second < b.second; });
    }

    // Phase 2: Solve top-level matrix on G_L.
    std::vector<double> unique_distances(unique_origin_count * unique_destination_count, inf);

    std::vector<int> top_origin_node_ids;
    std::vector<int> index_in_top_origins(top_node_count, -1);
    for (size_t i = 0; i < unique_origin_count; ++i) {
        for (const auto& [node_id, _] : forward_profiles[level_count][i]) {
            if (index_in_top_origins[node_id] < 0) {
                index_in_top_origins[node_id] = static_cast<int>(top_origin_node_ids.size());
                top_origin_node_ids.push_back(node_id);
            }
        }
    }

    std::vector<int> top_destination_node_ids;
    std::vector<int> index_in_top_destinations(top_node_count, -1);
    std::vector<uint8_t> is_top_destination(top_node_count, 0);
    for (size_t j = 0; j < unique_destination_count; ++j) {
        for (const auto& [node_id, _] : backward_profiles[level_count][j]) {
            if (index_in_top_destinations[node_id] < 0) {
                index_in_top_destinations[node_id] =
                    static_cast<int>(top_destination_node_ids.size());
                top_destination_node_ids.push_back(node_id);
                is_top_destination[node_id] = 1;
            }
        }
    }

    const size_t top_origin_count = top_origin_node_ids.size();
    const size_t top_destination_count = top_destination_node_ids.size();

    if (top_node_count > 0 && top_origin_count > 0 && top_destination_count > 0) {
        const size_t top_edge_count = top_graph.all_edge_destination_node_ids().size();
        const bool use_top_node_table =
            (top_origin_count < unique_origin_count) &&
            (top_origin_count * top_destination_count <= 4000000ULL);

        if (use_top_node_table) {
            std::vector<double> top_table(top_origin_count * top_destination_count, inf);
            const bool parallel_dijkstra =
                (top_origin_count * top_edge_count >= 200000ULL) && (top_origin_count >= 8);
            const int threads =
                parallel_dijkstra ? count_threads_for_tasks(static_cast<int64_t>(top_origin_count)) : 1;
            std::vector<reduced_distance_matrix_detail::DijkstraScratch> scratches(
                static_cast<size_t>(threads));

            auto run_top_origin = [&](int64_t task_id, int thread_id) {
                const int node_id = top_origin_node_ids[static_cast<size_t>(task_id)];
                auto& scratch = scratches[static_cast<size_t>(thread_id)];
                std::vector<std::pair<int, double>> seed = {{node_id, 0.0}};
                reduced_distance_matrix_detail::run_dijkstra_to_targets(
                    top_graph, seed, is_top_destination, static_cast<int>(top_destination_count),
                    scratch);
                double* row =
                    top_table.data() + static_cast<size_t>(task_id) * top_destination_count;
                const uint32_t stamp = scratch.current_stamp;
                for (size_t target_index = 0; target_index < top_destination_count; ++target_index) {
                    const int target_id = top_destination_node_ids[target_index];
                    if (scratch.stamps[target_id] == stamp) {
                        row[target_index] = scratch.distances[target_id];
                    }
                }
            };
            if (threads > 1) {
                run_tasks_on_threads(static_cast<int64_t>(top_origin_count), threads, run_top_origin);
            } else {
                for (size_t i = 0; i < top_origin_count; ++i) {
                    run_top_origin(static_cast<int64_t>(i), 0);
                }
            }

            std::vector<std::vector<std::pair<int, double>>> backward_indexed(
                unique_destination_count);
            for (size_t j = 0; j < unique_destination_count; ++j) {
                backward_indexed[j].reserve(backward_profiles[level_count][j].size());
                for (const auto& [node_id, distance] : backward_profiles[level_count][j]) {
                    backward_indexed[j].emplace_back(index_in_top_destinations[node_id], distance);
                }
            }

            const bool parallel_contract =
                (unique_origin_count * unique_destination_count >= 500000ULL) &&
                (unique_origin_count >= 16);
            const int contract_threads =
                parallel_contract ? count_threads_for_tasks(static_cast<int64_t>(unique_origin_count)) : 1;
            std::vector<std::vector<double>> origin_to_target_buffers(
                static_cast<size_t>(contract_threads),
                std::vector<double>(top_destination_count, inf));

            auto contract_origin = [&](int64_t task_id, int thread_id) {
                const size_t i = static_cast<size_t>(task_id);
                const auto& forward = forward_profiles[level_count][i];
                if (forward.empty()) {
                    return;
                }
                auto& origin_to_target = origin_to_target_buffers[static_cast<size_t>(thread_id)];
                std::fill(origin_to_target.begin(), origin_to_target.end(), inf);
                for (const auto& [node_id, origin_distance] : forward) {
                    const int top_origin_index = index_in_top_origins[node_id];
                    const double* row = top_table.data() +
                                        static_cast<size_t>(top_origin_index) * top_destination_count;
                    for (size_t target_index = 0; target_index < top_destination_count;
                         ++target_index) {
                        const double candidate = origin_distance + row[target_index];
                        if (candidate < origin_to_target[target_index]) {
                            origin_to_target[target_index] = candidate;
                        }
                    }
                }
                double* output_row = unique_distances.data() + i * unique_destination_count;
                for (size_t j = 0; j < unique_destination_count; ++j) {
                    double best = inf;
                    for (const auto& [target_index, destination_distance] : backward_indexed[j]) {
                        if (destination_distance >= best) {
                            break;
                        }
                        const double candidate =
                            origin_to_target[target_index] + destination_distance;
                        if (candidate < best) {
                            best = candidate;
                        }
                    }
                    output_row[j] = best;
                }
            };
            if (contract_threads > 1) {
                run_tasks_on_threads(static_cast<int64_t>(unique_origin_count), contract_threads,
                                     contract_origin);
            } else {
                for (size_t i = 0; i < unique_origin_count; ++i) {
                    contract_origin(static_cast<int64_t>(i), 0);
                }
            }
        } else {
            const bool parallel_dijkstra =
                (unique_origin_count * top_edge_count >= 200000ULL) && (unique_origin_count >= 8);
            const int threads =
                parallel_dijkstra ? count_threads_for_tasks(static_cast<int64_t>(unique_origin_count)) : 1;
            std::vector<reduced_distance_matrix_detail::DijkstraScratch> scratches(
                static_cast<size_t>(threads));

            auto run_origin = [&](int64_t task_id, int thread_id) {
                const size_t i = static_cast<size_t>(task_id);
                const auto& forward = forward_profiles[level_count][i];
                if (forward.empty()) {
                    return;
                }
                auto& scratch = scratches[static_cast<size_t>(thread_id)];
                reduced_distance_matrix_detail::run_dijkstra_to_targets(
                    top_graph, forward, is_top_destination,
                    static_cast<int>(top_destination_count), scratch);
                const uint32_t stamp = scratch.current_stamp;
                double* output_row = unique_distances.data() + i * unique_destination_count;
                for (size_t j = 0; j < unique_destination_count; ++j) {
                    double best = inf;
                    for (const auto& [node_id, destination_distance] :
                         backward_profiles[level_count][j]) {
                        if (destination_distance >= best) {
                            break;
                        }
                        if (scratch.stamps[node_id] == stamp) {
                            const double candidate =
                                scratch.distances[node_id] + destination_distance;
                            if (candidate < best) {
                                best = candidate;
                            }
                        }
                    }
                    output_row[j] = best;
                }
            };
            if (threads > 1) {
                run_tasks_on_threads(static_cast<int64_t>(unique_origin_count), threads, run_origin);
            } else {
                for (size_t i = 0; i < unique_origin_count; ++i) {
                    run_origin(static_cast<int64_t>(i), 0);
                }
            }
        }
    }

    // Any pair where the origin node is already in the destination group has graph distance 0.
    for (size_t i = 0; i < unique_origin_count; ++i) {
        const int origin_id = unique_origin_ids[i];
        double* output_row = unique_distances.data() + i * unique_destination_count;
        for (size_t j = 0; j < unique_destination_count; ++j) {
            const auto& group = unique_destination_groups[j];
            if (std::binary_search(group.begin(), group.end(), origin_id)) {
                output_row[j] = 0.0;
            }
        }
    }

    // Phase 3: Lower-level intra-chain refinement (levels L-1 down to 0).
    reduced_distance_matrix_detail::DijkstraScratch chain_scratch;
    const std::greater<> compare;

    struct ChainBucketEntry {
        int query_index;
        double min_distance;
        std::vector<std::pair<int, double>> entries;
    };

    for (int level_index = static_cast<int>(level_count) - 1; level_index >= 0; --level_index) {
        const GraphReducer& level = *levels[static_cast<size_t>(level_index)];
        const auto chain_ids = level.get_reduced_node_chain_ids_internal();
        if (chain_ids.empty()) {
            continue;
        }
        const CsrGraph& level_graph = level.edges();
        const auto node_first_edge_ids = level_graph.all_node_first_edge_ids();
        const auto edge_destination_node_ids = level_graph.all_edge_destination_node_ids();
        const auto weights = level_graph.all_weights();
        const size_t level_node_count = level_graph.size();

        std::unordered_map<int32_t, std::vector<ChainBucketEntry>> destinations_by_chain;
        for (size_t j = 0; j < unique_destination_count; ++j) {
            const auto& backward = backward_profiles[static_cast<size_t>(level_index)][j];
            if (backward.size() == 1) {
                const int node_id = backward[0].first;
                const int32_t chain_id = chain_ids[node_id];
                if (chain_id >= 0 && std::isfinite(backward[0].second)) {
                    destinations_by_chain[chain_id].push_back(
                        {static_cast<int>(j), backward[0].second, {{node_id, backward[0].second}}});
                }
            } else {
                std::unordered_map<int32_t, size_t> index_in_chain_bucket;
                for (const auto& [node_id, distance] : backward) {
                    if (!std::isfinite(distance)) {
                        continue;
                    }
                    const int32_t chain_id = chain_ids[node_id];
                    if (chain_id < 0) {
                        continue;
                    }
                    auto& bucket = destinations_by_chain[chain_id];
                    auto [it, inserted] = index_in_chain_bucket.emplace(chain_id, bucket.size());
                    if (inserted) {
                        bucket.push_back(
                            {static_cast<int>(j), distance, {{node_id, distance}}});
                    } else {
                        auto& entry = bucket[it->second];
                        if (distance < entry.min_distance) {
                            entry.min_distance = distance;
                        }
                        entry.entries.emplace_back(node_id, distance);
                    }
                }
            }
        }
        if (destinations_by_chain.empty()) {
            continue;
        }

        std::unordered_map<int32_t, std::vector<ChainBucketEntry>> origins_by_chain;
        for (size_t i = 0; i < unique_origin_count; ++i) {
            const auto& forward = forward_profiles[static_cast<size_t>(level_index)][i];
            if (forward.size() == 1) {
                const int node_id = forward[0].first;
                const int32_t chain_id = chain_ids[node_id];
                if (chain_id >= 0 && std::isfinite(forward[0].second) &&
                    destinations_by_chain.count(chain_id)) {
                    origins_by_chain[chain_id].push_back(
                        {static_cast<int>(i), forward[0].second, {{node_id, forward[0].second}}});
                }
            } else {
                std::unordered_map<int32_t, size_t> index_in_chain_bucket;
                for (const auto& [node_id, distance] : forward) {
                    if (!std::isfinite(distance)) {
                        continue;
                    }
                    const int32_t chain_id = chain_ids[node_id];
                    if (chain_id < 0 || !destinations_by_chain.count(chain_id)) {
                        continue;
                    }
                    auto& bucket = origins_by_chain[chain_id];
                    auto [it, inserted] = index_in_chain_bucket.emplace(chain_id, bucket.size());
                    if (inserted) {
                        bucket.push_back(
                            {static_cast<int>(i), distance, {{node_id, distance}}});
                    } else {
                        auto& entry = bucket[it->second];
                        if (distance < entry.min_distance) {
                            entry.min_distance = distance;
                        }
                        entry.entries.emplace_back(node_id, distance);
                    }
                }
            }
        }

        std::vector<const ChainBucketEntry*> surviving_destinations;
        for (const auto& [chain_id, origin_bucket] : origins_by_chain) {
            const auto& destination_bucket = destinations_by_chain[chain_id];
            for (const auto& origin_entry : origin_bucket) {
                const int i = origin_entry.query_index;
                surviving_destinations.clear();
                double max_limit = -inf;
                for (const auto& destination_entry : destination_bucket) {
                    const int j = destination_entry.query_index;
                    const double current_best =
                        unique_distances[static_cast<size_t>(i) * unique_destination_count +
                                         static_cast<size_t>(j)];
                    if (origin_entry.min_distance + destination_entry.min_distance < current_best) {
                        surviving_destinations.push_back(&destination_entry);
                        const double needed = current_best - destination_entry.min_distance;
                        if (needed > max_limit) {
                            max_limit = needed;
                        }
                    }
                }
                if (surviving_destinations.empty()) {
                    continue;
                }

                chain_scratch.reset(level_node_count);
                const uint32_t stamp = chain_scratch.current_stamp;
                auto& stamps = chain_scratch.stamps;
                auto& distances = chain_scratch.distances;
                auto& open = chain_scratch.open;

                for (const auto& [node_id, distance] : origin_entry.entries) {
                    if (distance < max_limit &&
                        (stamps[node_id] != stamp || distance < distances[node_id])) {
                        stamps[node_id] = stamp;
                        distances[node_id] = distance;
                        open.emplace_back(distance, node_id);
                        std::push_heap(open.begin(), open.end(), compare);
                    }
                }

                while (!open.empty()) {
                    std::pop_heap(open.begin(), open.end(), compare);
                    const auto [current_distance, node_id] = open.back();
                    open.pop_back();
                    if (current_distance > distances[node_id]) {
                        continue;
                    }
                    if (current_distance >= max_limit) {
                        break;
                    }
                    for (int32_t edge_id = node_first_edge_ids[node_id],
                                 end = node_first_edge_ids[node_id + 1];
                         edge_id < end; ++edge_id) {
                        const int neighbor_id = edge_destination_node_ids[edge_id];
                        if (chain_ids[neighbor_id] != chain_id) {
                            continue;
                        }
                        const double weight = weights[edge_id];
                        if (!std::isfinite(weight)) {
                            continue;
                        }
                        const double next_distance = current_distance + weight;
                        if (next_distance < max_limit &&
                            (stamps[neighbor_id] != stamp ||
                             next_distance < distances[neighbor_id])) {
                            stamps[neighbor_id] = stamp;
                            distances[neighbor_id] = next_distance;
                            open.emplace_back(next_distance, neighbor_id);
                            std::push_heap(open.begin(), open.end(), compare);
                        }
                    }
                }

                double* row =
                    unique_distances.data() + static_cast<size_t>(i) * unique_destination_count;
                for (const ChainBucketEntry* destination_entry : surviving_destinations) {
                    const int j = destination_entry->query_index;
                    double best = row[j];
                    for (const auto& [node_id, destination_distance] : destination_entry->entries) {
                        if (stamps[node_id] == stamp) {
                            const double candidate = distances[node_id] + destination_distance;
                            if (candidate < best) {
                                best = candidate;
                            }
                        }
                    }
                    row[j] = best;
                }
            }
        }
    }

    // Expand unique matrix to full origin_count x destination_count matrix.
    std::vector<double> result(origin_count * destination_count);
    for (size_t i = 0; i < origin_count; ++i) {
        const size_t unique_i = static_cast<size_t>(origin_index_in_unique[i]);
        const double* source_row = unique_distances.data() + unique_i * unique_destination_count;
        double* target_row = result.data() + i * destination_count;
        for (size_t j = 0; j < destination_count; ++j) {
            target_row[j] = source_row[static_cast<size_t>(destination_index_in_unique[j])];
        }
    }
    return result;
}
