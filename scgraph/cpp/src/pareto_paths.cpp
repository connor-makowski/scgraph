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

// A pending label that a new label of its node can still replace (THE TOLERANCE), with the totals
// of its path. label_totals holds its merged totals.
struct MergeableLabel {
    int64_t label_id;
    std::vector<double> path_totals;
};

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

// Whether a path through a label of the node can end below the limits of the gap, in each metric and
// for the weighted sum. Without this test, the search of a small gap would make the labels of the
// whole front. `totals` and `keys` are those of the label.
bool can_end_below_limits(const GapLimits& limits, int32_t node_id, const std::vector<double>& totals,
                     const std::vector<double>& keys) {
    const auto& [total_limits, coefficients, smallest_sums_to_destination] = limits;
    return keys[0] < total_limits[0] && keys[1] < total_limits[1] &&
           coefficients[0] * totals[0] + coefficients[1] * totals[1] + smallest_sums_to_destination[node_id] <
               coefficients[0] * total_limits[0] + coefficients[1] * total_limits[1];
}

}  // namespace

SmallestTotals find_smallest_totals(const std::vector<int64_t>& destination_node_ids, std::span<const double> weights,
                                    const ReversedEdges& reversed) {
    const size_t node_count = reversed.node_first_edge_ids.size() - 1;
    std::vector<double> totals(node_count, INFINITE);
    std::vector<int32_t> next_edge_ids(node_count, -1);
    using Entry = std::pair<double, int32_t>;
    std::priority_queue<Entry, std::vector<Entry>, std::greater<Entry>> queue;
    for (int64_t node_id : destination_node_ids) {
        totals[node_id] = 0.0;
        queue.emplace(0.0, (int32_t)node_id);
    }
    while (!queue.empty()) {
        const auto [total, node_id] = queue.top();
        queue.pop();
        if (total > totals[node_id]) continue;
        for (int32_t reversed_id = reversed.node_first_edge_ids[node_id];
             reversed_id < reversed.node_first_edge_ids[node_id + 1]; ++reversed_id) {
            const int32_t origin_id = reversed.origin_node_ids[reversed_id];
            const double next_total = total + weights[reversed.edge_ids[reversed_id]];
            if (next_total < totals[origin_id]) {
                totals[origin_id] = next_total;
                next_edge_ids[origin_id] = reversed.edge_ids[reversed_id];
                queue.emplace(next_total, origin_id);
            }
        }
    }
    return {std::move(totals), std::move(next_edge_ids)};
}

std::pair<std::vector<ParetoPath>, double> find_pareto_paths(std::span<const int32_t> node_first_edge_ids,
                                                             std::span<const int32_t> edge_destination_node_ids,
                                                             const std::vector<std::span<const double>>& weights_of_metrics,
                                                             const std::vector<int64_t>& origin_node_ids,
                                                             const std::vector<int64_t>& destination_node_ids,
                                                             int64_t max_paths, double dominance_tolerance,
                                                             int64_t max_search_labels,
                                                             const std::function<void()>& raise_if_interrupted,
                                                             const GapLimits* limits) {
    const int64_t node_count = (int64_t)node_first_edge_ids.size() - 1;
    const size_t edge_count = edge_destination_node_ids.size();
    const size_t metric_count = weights_of_metrics.size();

    // 1. The lower bound of each node in each metric, from the edges sorted by the node that
    // they go to, then by edge id
    const ReversedEdges reversed = reverse_edges(node_first_edge_ids, edge_destination_node_ids);
    std::vector<double> lower_bounds(node_count * metric_count);
    for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
        raise_if_interrupted();
        const std::vector<double> metric_lower_bounds =
            find_smallest_totals(destination_node_ids, weights_of_metrics[metric_id], reversed).totals;
        for (int64_t node_id = 0; node_id < node_count; ++node_id) {
            lower_bounds[node_id * metric_count + metric_id] = metric_lower_bounds[node_id];
        }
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
    // With a tolerance above 0, two labels of one node with nearly the same totals merge into one
    // (THE TOLERANCE). label_totals then holds the merged totals of each label, and
    // mergeable_labels holds, by node id, the pending labels that no other label replaced.
    const double tolerance_factor = 1.0 + dominance_tolerance;
    const bool merges_close_labels = tolerance_factor > 1.0;
    std::vector<std::vector<MergeableLabel>> mergeable_labels(merges_close_labels ? node_count : 0);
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
    auto add_label = [&](int32_t node_id, int64_t predecessor_id, int32_t edge_id, const double* totals,
                         const std::vector<double>& path_totals) {
        if (merges_close_labels) mergeable_labels[node_id].push_back({(int64_t)label_node_ids.size(), path_totals});
        label_node_ids.push_back(node_id);
        label_predecessor_ids.push_back(predecessor_id);
        label_edge_ids.push_back(edge_id);
        label_totals.insert(label_totals.end(), totals, totals + metric_count);
        queue.emplace(totals[0] + lower_bounds[node_id * metric_count], (int64_t)label_node_ids.size() - 1);
    };

    // Before the search creates a label at a node, this function merges into it each mergeable
    // label of the node that is close to it, and removes this label from the list of the node. The
    // four arguments after the node describe the new label, and a merge changes them. Returns false
    // when the new label adds nothing: the merged totals of a mergeable label are not above its
    // own. Example: the label of Y meets the label of X in THE TOLERANCE.
    auto merge_into_new_label = [&](int32_t node_id, int64_t& predecessor_id, int32_t& edge_id,
                                    std::vector<double>& totals, std::vector<double>& path_totals) {
        std::vector<MergeableLabel>& labels_at_node = mergeable_labels[node_id];
        for (auto pending_label = labels_at_node.begin(); pending_label != labels_at_node.end();) {
            bool new_label_adds_nothing = true, new_path_can_stand_for_both = true,
                 pending_path_can_stand_for_both = true;
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                const double pending_total = label_totals[pending_label->label_id * metric_count + metric_id];
                const double highest_accepted_total = std::min(totals[metric_id], pending_total) * tolerance_factor;
                new_label_adds_nothing &= pending_total <= totals[metric_id];
                new_path_can_stand_for_both &= path_totals[metric_id] <= highest_accepted_total;
                pending_path_can_stand_for_both &= pending_label->path_totals[metric_id] <= highest_accepted_total;
            }
            if (new_label_adds_nothing) return false;
            if (!new_path_can_stand_for_both && !pending_path_can_stand_for_both) {
                ++pending_label;
                continue;
            }
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                totals[metric_id] = std::min(
                    totals[metric_id], label_totals[pending_label->label_id * metric_count + metric_id]);
            }
            if (!new_path_can_stand_for_both) {
                path_totals = pending_label->path_totals;
                predecessor_id = label_predecessor_ids[pending_label->label_id];
                edge_id = label_edge_ids[pending_label->label_id];
            }
            pending_label = labels_at_node.erase(pending_label);
        }
        return true;
    };

    // 2. One label at each origin node, with zero totals
    const std::vector<double> zero_totals(metric_count, 0.0);
    for (int64_t node_id : origin_node_ids) {
        const double* keys = &lower_bounds[node_id * metric_count];
        bool is_reached = true;
        for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) is_reached = is_reached && keys[metric_id] != INFINITE;
        if (is_reached) add_label((int32_t)node_id, -1, -1, zero_totals.data(), zero_totals);
    }

    // 3. to 5. Take the smallest keys, make the label permanent, extend it
    std::vector<char> is_destination(node_count, 0);
    for (int64_t node_id : destination_node_ids) is_destination[node_id] = 1;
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
    // labels_of_found_paths holds all the totals of each of these paths, and the id of its label.
    std::vector<std::pair<std::vector<double>, int64_t>> labels_of_found_paths;
    std::vector<double> totals(metric_count), keys(metric_count), next_totals(metric_count), next_keys(metric_count);
    std::vector<double> path_totals(metric_count), next_path_totals(metric_count);
    double first_key_at_stop = INFINITE;
    for (size_t taken_label_count = 1; !queue.empty(); ++taken_label_count) {
        if (taken_label_count % 1024 == 0) raise_if_interrupted();
        const auto [first_key, label_id] = queue.top();
        // The stop of step 5, between two labels: every pending label is in the queue
        if (max_search_labels > 0 && (int64_t)label_node_ids.size() > max_search_labels) {
            first_key_at_stop = first_key;
            break;
        }
        queue.pop();
        const int32_t node_id = label_node_ids[label_id];
        if (merges_close_labels) {
            std::vector<MergeableLabel>& labels_at_node = mergeable_labels[node_id];
            const auto taken_label = std::ranges::find(labels_at_node, label_id, &MergeableLabel::label_id);
            if (taken_label == labels_at_node.end()) continue;  // Another label replaced this one
            path_totals = std::move(taken_label->path_totals);
            labels_at_node.erase(taken_label);
        }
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
            if (merges_close_labels) {
                // The queue compares the merged totals, and not the totals of the paths. So the
                // path of this label can dominate a path found before it
                std::erase_if(labels_of_found_paths, [&](const auto& found_path) {
                    return std::ranges::equal(path_totals, found_path.first, std::less_equal());
                });
            } else {
                path_totals = totals;
            }
            labels_of_found_paths.emplace_back(path_totals, label_id);
            found_totals.insert(found_totals.end(), path_totals.begin() + 1, path_totals.end());
            if ((int64_t)labels_of_found_paths.size() == max_paths) break;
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
            // A closed edge, a node from which no path reaches a destination, or a label that no
            // path of the gap can continue
            if (!is_open || (limits != nullptr && !can_end_below_limits(*limits, next_node_id, next_totals, next_keys)))
                continue;
            if (is_dominated_at_node(next_node_id, &next_totals[1])) continue;
            if (is_dominated(found_totals, &next_keys[1], metric_count - 1, tolerance_factor)) continue;
            int64_t next_predecessor_id = label_id;
            int32_t next_edge_id = edge_id;
            if (merges_close_labels) {
                for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                    next_path_totals[metric_id] = path_totals[metric_id] + edge_weights[edge_id * metric_count + metric_id];
                }
                if (!merge_into_new_label(next_node_id, next_predecessor_id, next_edge_id, next_totals, next_path_totals)) {
                    continue;
                }
            }
            add_label(next_node_id, next_predecessor_id, next_edge_id, next_totals.data(), next_path_totals);
        }
    }

    // 6. The node ids and the edge ids of each path, from its predecessor labels. The queue
    // returned the merged labels in the order of their merged totals, so sort them by the totals
    // of their paths.
    std::sort(labels_of_found_paths.begin(), labels_of_found_paths.end());
    std::vector<ParetoPath> paths;
    for (const auto& [found_path_totals, label_id] : labels_of_found_paths) {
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
