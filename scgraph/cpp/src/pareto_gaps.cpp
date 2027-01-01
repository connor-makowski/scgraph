// The search gap by gap is explained in pareto_gaps.hpp. Read it first.
#include "pareto_gaps.hpp"
#include <algorithm>
#include <array>
#include <limits>
#include <numeric>
#include <tuple>
#include "csr_graph.hpp"

namespace {

constexpr double INFINITE = std::numeric_limits<double>::infinity();

// A part of the network: some of its edges, and the nodes that they join. The nodes and the
// edges have ids of their own in the part. network_node_ids and network_edge_ids give their
// ids in the network.
struct NetworkPart {
    std::vector<int32_t> node_first_edge_ids, edge_destination_node_ids;
    std::array<std::vector<double>, 2> weights_of_metrics;
    std::vector<int32_t> network_node_ids, network_edge_ids;
    std::vector<int64_t> origin_node_ids, destination_node_ids;
};

struct Gap {
    double least_first_total;
    std::array<double, 2> total_limits;
    NetworkPart part;
};

// The two totals of a path, and the path in the network
using KnownPath = std::pair<std::array<double, 2>, ParetoPath>;

// Returns the part with the edges below the limits of a gap: is_kept(origin id, edge id,
// destination id) is true for them
template <typename IsKept>
NetworkPart keep_edges_below_limits(const NetworkPart& part, const IsKept& is_kept) {
    const size_t node_count = part.network_node_ids.size();
    std::vector<char> edge_is_kept(part.network_edge_ids.size(), 0);
    // The id of each node in the new part, or -1 for a node without a kept edge
    std::vector<int32_t> new_node_ids(node_count, -1);
    for (size_t node_id = 0; node_id < node_count; ++node_id) {
        for (int32_t edge_id = part.node_first_edge_ids[node_id]; edge_id < part.node_first_edge_ids[node_id + 1]; ++edge_id) {
            const int32_t destination_id = part.edge_destination_node_ids[edge_id];
            if (!is_kept(node_id, edge_id, destination_id)) continue;
            edge_is_kept[edge_id] = 1;
            new_node_ids[node_id] = new_node_ids[destination_id] = 0;
        }
    }
    NetworkPart kept;
    for (size_t node_id = 0; node_id < node_count; ++node_id) {
        if (new_node_ids[node_id] == -1) continue;
        new_node_ids[node_id] = static_cast<int32_t>(kept.network_node_ids.size());
        kept.network_node_ids.push_back(part.network_node_ids[node_id]);
    }
    kept.node_first_edge_ids.push_back(0);
    for (size_t node_id = 0; node_id < node_count; ++node_id) {
        if (new_node_ids[node_id] == -1) continue;
        for (int32_t edge_id = part.node_first_edge_ids[node_id]; edge_id < part.node_first_edge_ids[node_id + 1]; ++edge_id) {
            if (!edge_is_kept[edge_id]) continue;
            kept.edge_destination_node_ids.push_back(new_node_ids[part.edge_destination_node_ids[edge_id]]);
            kept.network_edge_ids.push_back(part.network_edge_ids[edge_id]);
            for (const int metric_id : {0, 1}) {
                kept.weights_of_metrics[metric_id].push_back(part.weights_of_metrics[metric_id][edge_id]);
            }
        }
        kept.node_first_edge_ids.push_back(static_cast<int32_t>(kept.network_edge_ids.size()));
    }
    for (const int64_t node_id : part.origin_node_ids) {
        if (new_node_ids[node_id] != -1) kept.origin_node_ids.push_back(new_node_ids[node_id]);
    }
    for (const int64_t node_id : part.destination_node_ids) {
        if (new_node_ids[node_id] != -1) kept.destination_node_ids.push_back(new_node_ids[node_id]);
    }
    return kept;
}

}  // namespace

std::pair<std::vector<ParetoPath>, double> find_pareto_paths_gap_by_gap(
    std::span<const int32_t> node_first_edge_ids, std::span<const int32_t> edge_destination_node_ids,
    const std::vector<std::span<const double>>& weights_of_metrics, const std::vector<int64_t>& origin_node_ids,
    const std::vector<int64_t>& destination_node_ids, int64_t max_paths, double dominance_tolerance,
    int64_t max_search_labels, const std::function<void()>& raise_if_interrupted) {
    // 1. One label search of the whole front
    auto [paths, first_key_at_stop] =
        find_pareto_paths(node_first_edge_ids, edge_destination_node_ids, weights_of_metrics, origin_node_ids,
                          destination_node_ids, max_paths, dominance_tolerance, max_search_labels, raise_if_interrupted);
    const double tolerance_factor = 1.0 + dominance_tolerance;
    if (first_key_at_stop == INFINITE || weights_of_metrics.size() != 2 || max_paths != 0 || tolerance_factor == 1.0) {
        return {std::move(paths), first_key_at_stop};
    }

    // 2. The first gap holds the paths from the first key where the search stopped. Its part is
    // the whole network. An edge that one metric closes is closed in both.
    std::vector<Gap> gaps(1);
    gaps[0].least_first_total = first_key_at_stop;
    gaps[0].total_limits = {INFINITE, INFINITE};
    NetworkPart& network = gaps[0].part;
    network.node_first_edge_ids.assign(node_first_edge_ids.begin(), node_first_edge_ids.end());
    network.edge_destination_node_ids.assign(edge_destination_node_ids.begin(), edge_destination_node_ids.end());
    for (const int metric_id : {0, 1}) {
        for (size_t edge_id = 0; edge_id < edge_destination_node_ids.size(); ++edge_id) {
            const bool is_closed = weights_of_metrics[1 - metric_id][edge_id] == INFINITE;
            network.weights_of_metrics[metric_id].push_back(is_closed ? INFINITE : weights_of_metrics[metric_id][edge_id]);
        }
    }
    network.network_node_ids.resize(node_first_edge_ids.size() - 1);
    network.network_edge_ids.resize(edge_destination_node_ids.size());
    std::iota(network.network_node_ids.begin(), network.network_node_ids.end(), 0);
    std::iota(network.network_edge_ids.begin(), network.network_edge_ids.end(), 0);
    network.origin_node_ids = origin_node_ids;
    network.destination_node_ids = destination_node_ids;

    std::vector<KnownPath> known_paths;
    const auto add_known_path = [&](const NetworkPart& part, const ParetoPath& path) {
        KnownPath known_path{{0.0, 0.0}, {}};
        for (const int32_t node_id : path.first) known_path.second.first.push_back(part.network_node_ids[node_id]);
        for (const int32_t edge_id : path.second) {
            known_path.second.second.push_back(part.network_edge_ids[edge_id]);
            for (const int id : {0, 1}) known_path.first[id] += part.weights_of_metrics[id][edge_id];
        }
        known_paths.push_back(std::move(known_path));
    };
    for (const ParetoPath& path : paths) add_known_path(network, path);

    // The last gap of the list holds the paths with the smallest first totals
    first_key_at_stop = INFINITE;
    while (!gaps.empty()) {
        // 3. Take the last gap, and lower its limits
        Gap gap = std::move(gaps.back());
        gaps.pop_back();
        const NetworkPart& part = gap.part;
        std::array<double, 2>& total_limits = gap.total_limits;
        for (const auto& [totals, path] : known_paths) {
            // A known path that is close in the first metric to every path of the gap
            if (totals[0] <= tolerance_factor * gap.least_first_total) {
                total_limits[1] = std::min(total_limits[1], totals[1] / tolerance_factor);
            }
        }
        const ReversedEdges reversed = reverse_edges(part.node_first_edge_ids, part.edge_destination_node_ids);
        // The edges as they are, in the form that find_smallest_totals reads
        ReversedEdges forward{part.node_first_edge_ids, part.edge_destination_node_ids,
                              std::vector<int32_t>(part.network_edge_ids.size())};
        std::iota(forward.edge_ids.begin(), forward.edge_ids.end(), 0);
        // The two metrics have the ids 0 and 1. The weighted sum has the id 2.
        std::vector<double> sums(part.network_edge_ids.size());
        const std::array<std::span<const double>, 3> weights{part.weights_of_metrics[0], part.weights_of_metrics[1], sums};
        std::array<SmallestTotals, 3> from_origin, to_destination;
        // Finds the path with the smallest total of weights[id], and adds it to the known paths
        // if it is in the gap. Returns this total, and whether the path is in the gap.
        const auto find_path = [&](int id) {
            raise_if_interrupted();
            from_origin[id] = find_smallest_totals(part.origin_node_ids, weights[id], forward);
            to_destination[id] = find_smallest_totals(part.destination_node_ids, weights[id], reversed);
            const std::vector<double>& totals = to_destination[id].totals;
            const int64_t node_id =
                *std::ranges::min_element(part.origin_node_ids, {}, [&](int64_t origin_id) { return totals[origin_id]; });
            if (totals[node_id] == INFINITE) return std::pair(INFINITE, false);
            ParetoPath path{{static_cast<int32_t>(node_id)}, {}};
            for (int32_t edge_id; (edge_id = to_destination[id].edge_ids[path.first.back()]) != -1;) {
                path.first.push_back(part.edge_destination_node_ids[edge_id]);
                path.second.push_back(edge_id);
            }
            add_known_path(part, path);
            const std::array<double, 2>& path_totals = known_paths.back().first;
            const bool is_in_gap = path_totals[0] < total_limits[0] && path_totals[1] < total_limits[1];
            if (!is_in_gap) known_paths.pop_back();
            return std::pair(totals[node_id], is_in_gap);
        };
        std::array<double, 2> smallest_totals;
        for (const int id : {0, 1}) {
            const auto [smallest_total, is_in_gap] = find_path(id);
            smallest_totals[id] = smallest_total;
            if (is_in_gap) total_limits[1 - id] = known_paths.back().first[1 - id] / tolerance_factor;
        }
        if (total_limits[0] <= std::max(smallest_totals[0], gap.least_first_total) ||
            total_limits[1] <= smallest_totals[1]) {
            continue;  // The gap has no path
        }

        // 4. Divide the gap at the path with the smallest weighted sum
        const std::array coefficients{total_limits[1] - smallest_totals[1], total_limits[0] - smallest_totals[0]};
        for (size_t edge_id = 0; edge_id < sums.size(); ++edge_id) {
            sums[edge_id] = coefficients[0] * weights[0][edge_id] + coefficients[1] * weights[1][edge_id];
        }
        const auto add_gap = [&](double least_first_total, const std::array<double, 2>& limits) {
            const std::array path_limits{limits[0], limits[1], coefficients[0] * limits[0] + coefficients[1] * limits[1]};
            const auto is_below_limits = [&](size_t node_id, int32_t edge_id, int32_t next_node_id) {
                return std::ranges::all_of(std::array{0, 1, 2}, [&](int id) {
                    return from_origin[id].totals[node_id] + weights[id][edge_id] + to_destination[id].totals[next_node_id] <
                           path_limits[id];
                });
            };
            NetworkPart kept_part = keep_edges_below_limits(part, is_below_limits);
            if (!kept_part.origin_node_ids.empty()) gaps.push_back({least_first_total, limits, std::move(kept_part)});
        };
        if (find_path(2).second) {
            const std::array<double, 2> totals = known_paths.back().first;
            add_gap(std::max(gap.least_first_total, totals[0]), {total_limits[0], totals[1] / tolerance_factor});
            add_gap(gap.least_first_total, {totals[0] / tolerance_factor, total_limits[1]});
            continue;
        }

        // 5. One label search of the gap. If it stops, divide the gap in the middle.
        const GapLimits limits{total_limits, coefficients, to_destination[2].totals};
        std::tie(paths, first_key_at_stop) = find_pareto_paths(
            part.node_first_edge_ids, part.edge_destination_node_ids, {weights[0], weights[1]}, part.origin_node_ids,
            part.destination_node_ids, 0, dominance_tolerance, max_search_labels, raise_if_interrupted, &limits);
        for (const ParetoPath& path : paths) add_known_path(part, path);
        if (first_key_at_stop == INFINITE) continue;
        const bool is_too_narrow = total_limits[0] <= tolerance_factor * gap.least_first_total;
        first_key_at_stop = std::max(first_key_at_stop, gap.least_first_total);
        if (is_too_narrow) break;
        const double middle = (first_key_at_stop + total_limits[0]) / 2;
        add_gap(middle, total_limits);
        add_gap(first_key_at_stop, {middle, total_limits[1]});
        first_key_at_stop = INFINITE;
    }

    // 6. The known paths that no other known path dominates, in the order of their totals
    std::sort(known_paths.begin(), known_paths.end());
    paths.clear();
    double last_second_total = INFINITE;
    for (auto& [totals, path] : known_paths) {
        if (totals[1] >= last_second_total) continue;
        last_second_total = totals[1];
        paths.push_back(std::move(path));
    }
    return {std::move(paths), first_key_at_stop};
}
