// The search for every Pareto path is explained in pareto_paths.hpp. Read it first.
#include "pareto_paths.hpp"
#include <algorithm>
#include <deque>
#include <functional>
#include <limits>
#include <queue>
#include "csr_graph.hpp"

namespace {

constexpr double INFINITE = std::numeric_limits<double>::infinity();

// Whether a point of `kept_totals` is not above `totals_after_first` times `tolerance_factor` in any
// metric after the first. `kept_totals` holds the last `total_count` totals of each point, point
// after point, in the order of their first total. With two metrics, the last point decides.
bool is_dominated(const std::vector<double>& kept_totals, const double* totals_after_first, size_t total_count,
                  double tolerance_factor) {
    if (kept_totals.empty()) return false;
    if (total_count == 1) return kept_totals.back() <= totals_after_first[0] * tolerance_factor;
    for (size_t first_total_id = 0; first_total_id < kept_totals.size(); first_total_id += total_count) {
        size_t total_id = 0;
        while (total_id < total_count && kept_totals[first_total_id + total_id] <= totals_after_first[total_id] * tolerance_factor) {
            ++total_id;
        }
        if (total_id == total_count) return true;
    }
    return false;
}

// Step 1 for one metric: Dijkstra's algorithm on the reversed edges, from every destination
// node at 0. Writes the smallest total from each node to a destination, or infinity, at
// lower_bounds[node_id * metric_count + metric_id].
void find_lower_bounds(const std::vector<int64_t>& destination_node_ids, std::span<const double> weights,
                       const ReversedEdges& reversed, size_t metric_count, size_t metric_id,
                       std::vector<double>& lower_bounds) {
    const size_t node_count = reversed.node_first_edge_ids.size() - 1;
    std::vector<double> metric_lower_bounds(node_count, INFINITE);
    using Entry = std::pair<double, int32_t>;
    std::priority_queue<Entry, std::vector<Entry>, std::greater<Entry>> queue;
    for (int64_t node_id : destination_node_ids) {
        metric_lower_bounds[node_id] = 0.0;
        queue.emplace(0.0, (int32_t)node_id);
    }
    while (!queue.empty()) {
        const auto [lower_bound, node_id] = queue.top();
        queue.pop();
        if (lower_bound > metric_lower_bounds[node_id]) continue;
        for (int32_t reversed_id = reversed.node_first_edge_ids[node_id];
             reversed_id < reversed.node_first_edge_ids[node_id + 1]; ++reversed_id) {
            const int32_t origin_id = reversed.origin_node_ids[reversed_id];
            const double next_lower_bound = lower_bound + weights[reversed.edge_ids[reversed_id]];
            if (next_lower_bound < metric_lower_bounds[origin_id]) {
                metric_lower_bounds[origin_id] = next_lower_bound;
                queue.emplace(next_lower_bound, origin_id);
            }
        }
    }
    for (size_t node_id = 0; node_id < node_count; ++node_id) {
        lower_bounds[node_id * metric_count + metric_id] = metric_lower_bounds[node_id];
    }
}

}  // namespace

std::pair<std::vector<ParetoPath>, double> find_pareto_paths(std::span<const int32_t> node_first_edge_ids,
                                                             std::span<const int32_t> edge_destination_node_ids,
                                                             const std::vector<std::span<const double>>& weights_of_metrics,
                                                             const std::vector<int64_t>& origin_node_ids,
                                                             const std::vector<int64_t>& destination_node_ids,
                                                             int64_t max_paths, double dominance_tolerance,
                                                             int64_t max_search_labels) {
    const int64_t node_count = (int64_t)node_first_edge_ids.size() - 1;
    const size_t edge_count = edge_destination_node_ids.size();
    const size_t metric_count = weights_of_metrics.size();

    // 1. The lower bound of each node in each metric, from the edges sorted by the node that
    // they go to, then by edge id
    const ReversedEdges reversed = reverse_edges(node_first_edge_ids, edge_destination_node_ids);
    std::vector<double> lower_bounds(node_count * metric_count);
    for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
        find_lower_bounds(destination_node_ids, weights_of_metrics[metric_id], reversed, metric_count, metric_id,
                          lower_bounds);
    }
    // The weights of each edge together, one for each metric
    std::vector<double> edge_weights(edge_count * metric_count);
    for (size_t edge_id = 0; edge_id < edge_count; ++edge_id) {
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
            edge_weights[edge_id * metric_count + metric_id] = weights_of_metrics[metric_id][edge_id];
        }
    }

    // The label arrays hold the labels, by label id. A deque grows without a copy of the labels.
    std::deque<int32_t> label_node_ids, label_edge_ids;
    std::deque<int64_t> label_predecessor_ids;
    std::deque<double> label_totals;
    // A QueueEntry holds the first key and the label id of one pending label. The queue returns
    // the entry with the smallest first key. For two equal first keys, it compares the keys of the
    // next metrics, then the label ids. Most comparisons read the first keys alone, in the queue.
    // The keys of the next metrics are computed from the totals of the two labels. A key is
    // always the sum of the same total and the same lower bound. So each computation of a key
    // gives the same float64 value.
    using QueueEntry = std::pair<double, int64_t>;
    auto comes_after = [&](const QueueEntry& entry, const QueueEntry& other) {
        if (entry.first != other.first) return entry.first > other.first;
        const int64_t label_id = entry.second, other_id = other.second;
        const double* node_lower_bounds = &lower_bounds[label_node_ids[label_id] * metric_count];
        const double* other_lower_bounds = &lower_bounds[label_node_ids[other_id] * metric_count];
        for (size_t metric_id = 1; metric_id < metric_count; ++metric_id) {
            const double key = label_totals[label_id * metric_count + metric_id] + node_lower_bounds[metric_id];
            const double other_key = label_totals[other_id * metric_count + metric_id] + other_lower_bounds[metric_id];
            if (key != other_key) return key > other_key;
        }
        return label_id > other_id;
    };
    std::priority_queue<QueueEntry, std::vector<QueueEntry>, decltype(comes_after)> queue(comes_after);
    auto add_label = [&](int32_t node_id, int64_t predecessor_id, int32_t edge_id, const double* totals) {
        label_node_ids.push_back(node_id);
        label_predecessor_ids.push_back(predecessor_id);
        label_edge_ids.push_back(edge_id);
        label_totals.insert(label_totals.end(), totals, totals + metric_count);
        queue.emplace(totals[0] + lower_bounds[node_id * metric_count], (int64_t)label_node_ids.size() - 1);
    };

    // 2. One label at each origin node, with zero totals
    const std::vector<double> zero_totals(metric_count, 0.0);
    for (int64_t node_id : origin_node_ids) {
        const double* keys = &lower_bounds[node_id * metric_count];
        bool is_reached = true;
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) is_reached = is_reached && keys[metric_id] != INFINITE;
        if (is_reached) add_label((int32_t)node_id, -1, -1, zero_totals.data());
    }

    // 3. to 5. Take the smallest keys, make the label permanent, extend it
    std::vector<char> is_destination(node_count, 0);
    for (int64_t node_id : destination_node_ids) is_destination[node_id] = 1;
    const double tolerance_factor = 1.0 + dominance_tolerance;
    // permanent_totals holds the totals of the permanent labels of each node, without their
    // first total. With two metrics, last_second_totals holds only the last second total of each
    // node, because the test at a node reads no other total. A last second total is infinity
    // before the first permanent label of its node.
    const bool has_two_metrics = metric_count == 2;
    std::vector<double> last_second_totals(has_two_metrics ? node_count : 0, INFINITE);
    std::vector<std::vector<double>> permanent_totals(has_two_metrics ? 0 : node_count);
    auto is_dominated_at_node = [&](int32_t node_id, const double* totals_after_first) {
        if (has_two_metrics) return last_second_totals[node_id] <= totals_after_first[0];
        return is_dominated(permanent_totals[node_id], totals_after_first, metric_count - 1, 1.0);
    };
    // found_totals holds the totals of the Pareto paths found so far, without their first total.
    std::vector<double> found_totals;
    std::vector<int64_t> found_label_ids;
    std::vector<double> totals(metric_count), keys(metric_count), next_totals(metric_count), next_keys(metric_count);
    double first_key_at_stop = INFINITE;
    while (!queue.empty()) {
        const auto [first_key, label_id] = queue.top();
        // The stop of step 5, between two labels: every pending label is in the queue
        if (max_search_labels > 0 && (int64_t)label_node_ids.size() > max_search_labels) {
            first_key_at_stop = first_key;
            break;
        }
        queue.pop();
        const int32_t node_id = label_node_ids[label_id];
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
            totals[metric_id] = label_totals[label_id * metric_count + metric_id];
            keys[metric_id] = totals[metric_id] + lower_bounds[node_id * metric_count + metric_id];
        }
        if (is_dominated_at_node(node_id, &totals[1])) continue;
        if (is_dominated(found_totals, &keys[1], metric_count - 1, tolerance_factor)) continue;
        if (has_two_metrics) {
            last_second_totals[node_id] = totals[1];
        } else {
            permanent_totals[node_id].insert(permanent_totals[node_id].end(), totals.begin() + 1, totals.end());
        }
        if (is_destination[node_id]) {
            found_label_ids.push_back(label_id);
            found_totals.insert(found_totals.end(), totals.begin() + 1, totals.end());
            if ((int64_t)found_label_ids.size() == max_paths) break;
            continue;
        }
        for (int32_t edge_id = node_first_edge_ids[node_id]; edge_id < node_first_edge_ids[node_id + 1]; ++edge_id) {
            const int32_t next_node_id = edge_destination_node_ids[edge_id];
            bool is_open = true;
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                next_totals[metric_id] = totals[metric_id] + edge_weights[edge_id * metric_count + metric_id];
                next_keys[metric_id] = next_totals[metric_id] + lower_bounds[next_node_id * metric_count + metric_id];
                is_open = is_open && next_keys[metric_id] != INFINITE;
            }
            // A closed edge, or a node from which no path reaches a destination
            if (!is_open) continue;
            if (is_dominated_at_node(next_node_id, &next_totals[1])) continue;
            if (is_dominated(found_totals, &next_keys[1], metric_count - 1, tolerance_factor)) continue;
            add_label(next_node_id, label_id, edge_id, next_totals.data());
        }
    }

    // 6. The node ids and the edge ids of each path, from its predecessor labels
    std::vector<ParetoPath> paths;
    for (int64_t label_id : found_label_ids) {
        ParetoPath path;
        for (int64_t id = label_id; id != -1; id = label_predecessor_ids[id]) {
            path.first.push_back(label_node_ids[id]);
            if (label_edge_ids[id] != -1) path.second.push_back(label_edge_ids[id]);
        }
        std::reverse(path.first.begin(), path.first.end());
        std::reverse(path.second.begin(), path.second.end());
        paths.push_back(std::move(path));
    }
    return {std::move(paths), first_key_at_stop};
}
