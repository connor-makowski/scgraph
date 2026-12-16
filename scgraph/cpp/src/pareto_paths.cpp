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

// Step 1 for one class and one metric: Dijkstra's algorithm on the reversed edges, from every
// destination node at 0, with one layer for each set of split edge modes (THE SPLIT BY EDGE
// MODES). A state of the search is a node and a layer, at state node_id * layer_count + layer.
// Writes the smallest total of a route of the class from each node to a destination, or
// infinity, at bounds[(node_id * class_count + class_id) * metric_count + metric_id].
// layer_distances holds node_count * layer_count values: the caller gives it to each call,
// so that the search of each class does not allocate it again. Without the split, there is
// one layer and no skipped edge: this is Dijkstra's algorithm on the reversed edges.
// next_edge_ids and next_layers are empty, or hold node_count * layer_count values: then the
// search writes, for each state that it reaches, the edge of its route toward the destination
// and the layer at the end of this edge (WITNESS ROUTES). -1 marks a state without such an edge.
void find_class_bounds(const std::vector<int64_t>& destination_node_ids, std::span<const double> weights,
                       const ReversedEdges& reversed, std::span<const uint8_t> edge_split_bits, int split_count,
                       int64_t class_id, size_t metric_count, size_t metric_id, std::vector<double>& layer_distances,
                       std::vector<double>& bounds, std::vector<int32_t>& next_edge_ids,
                       std::vector<uint8_t>& next_layers) {
    const int64_t node_count = (int64_t)reversed.node_first_edge_ids.size() - 1;
    // The layers and the classes are both the sets of split edge modes
    const int64_t layer_count = int64_t{1} << split_count, class_count = layer_count;
    std::fill(layer_distances.begin(), layer_distances.end(), INFINITE);
    std::fill(next_edge_ids.begin(), next_edge_ids.end(), -1);
    const bool has_next_edges = !next_edge_ids.empty();
    using Entry = std::pair<double, int64_t>;
    std::priority_queue<Entry, std::vector<Entry>, std::greater<Entry>> queue;
    // At a destination node, the route to the destination is empty: it uses no split edge mode
    for (int64_t node_id : destination_node_ids) {
        layer_distances[node_id * layer_count] = 0.0;
        queue.emplace(0.0, node_id * layer_count);
    }
    while (!queue.empty()) {
        const auto [distance, state] = queue.top();
        queue.pop();
        if (distance > layer_distances[state]) continue;
        const int64_t node_id = state / layer_count, layer = state % layer_count;
        for (int32_t reversed_id = reversed.node_first_edge_ids[node_id];
             reversed_id < reversed.node_first_edge_ids[node_id + 1]; ++reversed_id) {
            const int32_t edge_id = reversed.edge_ids[reversed_id];
            const int64_t edge_modes = split_count == 0 ? 0 : edge_split_bits[edge_id] & (layer_count - 1);
            // A route of the class never takes a split edge mode outside the class
            if ((edge_modes & ~class_id) != 0) continue;
            const int64_t next_state = reversed.origin_node_ids[reversed_id] * layer_count + (layer | edge_modes);
            const double next_distance = distance + weights[edge_id];
            if (next_distance < layer_distances[next_state]) {
                layer_distances[next_state] = next_distance;
                queue.emplace(next_distance, next_state);
                if (has_next_edges) {
                    next_edge_ids[next_state] = edge_id;
                    next_layers[next_state] = (uint8_t)layer;
                }
            }
        }
    }
    // A route of the class uses each of its split edge modes: the layer of the class itself
    for (int64_t node_id = 0; node_id < node_count; ++node_id) {
        bounds[(node_id * class_count + class_id) * metric_count + metric_id] =
            layer_distances[node_id * layer_count + class_id];
    }
}

}  // namespace

std::tuple<std::vector<ParetoPath>, double, int64_t> find_pareto_paths(
    std::span<const int32_t> node_first_edge_ids, std::span<const int32_t> edge_destination_node_ids,
    const std::vector<std::span<const double>>& weights_of_metrics, const std::vector<int64_t>& origin_node_ids,
    const std::vector<int64_t>& destination_node_ids, int64_t max_paths, double dominance_tolerance,
    int64_t max_search_labels, std::span<const uint8_t> edge_split_bits, int split_count, bool use_witness_routes,
    ParetoDiagnostics* diagnostics) {
    const int64_t node_count = (int64_t)node_first_edge_ids.size() - 1;
    const size_t edge_count = edge_destination_node_ids.size();
    const size_t metric_count = weights_of_metrics.size();
    if (edge_split_bits.empty()) split_count = 0;
    const int64_t class_count = int64_t{1} << split_count;

    // 1. The bound of each node in each class and each metric, from the edges sorted by the
    // node that they go to, then by edge id. Without the split, the one class gives the lower
    // bounds.
    const ReversedEdges reversed = reverse_edges(node_first_edge_ids, edge_destination_node_ids);
    std::vector<char> is_destination(node_count, 0);
    for (int64_t node_id : destination_node_ids) is_destination[node_id] = 1;
    std::vector<double> bounds(node_count * class_count * metric_count);
    // The witness routes (WITNESS ROUTES): the origin node, the edge ids and the totals in every
    // metric of each one. witness_totals holds the totals of each route, route after route.
    std::vector<int64_t> witness_origin_ids;
    std::vector<std::vector<int32_t>> witness_edge_ids;
    std::vector<double> witness_totals;
    {
        std::vector<double> layer_distances(node_count * class_count);
        std::vector<int32_t> next_edge_ids(use_witness_routes ? node_count * class_count : 0);
        std::vector<uint8_t> next_layers(use_witness_routes ? node_count * class_count : 0);
        for (int64_t class_id = 0; class_id < class_count; ++class_id) {
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                find_class_bounds(destination_node_ids, weights_of_metrics[metric_id], reversed, edge_split_bits,
                                  split_count, class_id, metric_count, metric_id, layer_distances, bounds,
                                  next_edge_ids, next_layers);
                if (!use_witness_routes) continue;
                // The witness route of the class and the metric starts at the origin node with the
                // smallest bound, since each label of an origin node starts at zero totals
                int64_t origin_id = -1;
                for (int64_t node_id : origin_node_ids) {
                    const double distance = layer_distances[node_id * class_count + class_id];
                    if (distance != INFINITE &&
                        (origin_id == -1 || distance < layer_distances[origin_id * class_count + class_id])) {
                        origin_id = node_id;
                    }
                }
                if (origin_id == -1) continue;
                // Follow the edges of the search to the first destination node. The route may end at
                // a destination node before the layer of no mode: it is still a route of the graph.
                std::vector<int32_t> edge_ids;
                std::vector<double> route_totals(metric_count, 0.0);
                for (int64_t node_id = origin_id, state = origin_id * class_count + class_id; !is_destination[node_id];) {
                    const int32_t edge_id = next_edge_ids[state];
                    edge_ids.push_back(edge_id);
                    for (size_t total_id = 0; total_id < metric_count; ++total_id) {
                        route_totals[total_id] += weights_of_metrics[total_id][edge_id];
                    }
                    node_id = edge_destination_node_ids[edge_id];
                    state = node_id * class_count + next_layers[state];
                }
                // A route closed in another metric is no route of the search
                if (std::find(route_totals.begin(), route_totals.end(), INFINITE) != route_totals.end()) continue;
                bool is_new = true;
                for (size_t witness_id = 0; witness_id < witness_edge_ids.size(); ++witness_id) {
                    is_new = is_new && !(witness_origin_ids[witness_id] == origin_id && witness_edge_ids[witness_id] == edge_ids);
                }
                if (!is_new) continue;
                witness_origin_ids.push_back(origin_id);
                witness_edge_ids.push_back(std::move(edge_ids));
                witness_totals.insert(witness_totals.end(), route_totals.begin(), route_totals.end());
                if (diagnostics != nullptr) {
                    diagnostics->witness_totals.insert(diagnostics->witness_totals.end(), route_totals.begin(),
                                                       route_totals.end());
                    diagnostics->witness_class_ids.push_back((int32_t)class_id);
                    diagnostics->witness_metric_ids.push_back((int32_t)metric_id);
                }
            }
        }
    }
    auto get_class_bounds = [&](int64_t node_id, int64_t class_id) {
        return &bounds[(node_id * class_count + class_id) * metric_count];
    };
    // The queue class of a node: its class with a finite bound in every metric and the smallest
    // bound in the first metric, the first such class on a tie. class_count when no class of
    // the node has a finite bound in every metric: no open route reaches a destination.
    auto find_queue_class = [&](int64_t node_id) {
        int64_t queue_class_id = class_count;
        for (int64_t class_id = 0; class_id < class_count; ++class_id) {
            const double* class_bounds = get_class_bounds(node_id, class_id);
            if (std::find(class_bounds, class_bounds + metric_count, INFINITE) != class_bounds + metric_count) continue;
            if (queue_class_id == class_count || class_bounds[0] < get_class_bounds(node_id, queue_class_id)[0]) {
                queue_class_id = class_id;
            }
        }
        return queue_class_id;
    };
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
        const int64_t node_id = label_node_ids[label_id], other_node_id = label_node_ids[other_id];
        const double* node_bounds = get_class_bounds(node_id, find_queue_class(node_id));
        const double* other_bounds = get_class_bounds(other_node_id, find_queue_class(other_node_id));
        for (size_t metric_id = 1; metric_id < metric_count; ++metric_id) {
            const double key = label_totals[label_id * metric_count + metric_id] + node_bounds[metric_id];
            const double other_key = label_totals[other_id * metric_count + metric_id] + other_bounds[metric_id];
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
        queue.emplace(totals[0] + get_class_bounds(node_id, find_queue_class(node_id))[0],
                      (int64_t)label_node_ids.size() - 1);
    };

    // 2. One label at each origin node, with zero totals
    const std::vector<double> zero_totals(metric_count, 0.0);
    for (int64_t node_id : origin_node_ids) {
        if (find_queue_class(node_id) != class_count) add_label((int32_t)node_id, -1, -1, zero_totals.data());
    }

    // 3. to 5. Take the smallest keys, make the label permanent, extend it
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
    // The test against the Pareto paths found so far and the witness routes, for a label with
    // these totals at this node. Each class of the node with a finite bound in every metric gives
    // the label one key in each metric. The label is dropped only when the keys of each such class
    // are dominated. A class with an infinite bound has no open route to a destination, so it
    // keeps no label. A witness route can have any first total, so its test reads every metric.
    // find_kept_classes returns the classes whose keys are not dominated, as one bit for each
    // class id. With stop_at_first, it returns at the first such class: the test of a label needs
    // no more, and only the diagnostics need every class.
    std::vector<double> class_keys(metric_count);
    auto find_kept_classes = [&](int64_t node_id, const double* label_totals_at_node, bool stop_at_first) {
        uint32_t kept_class_bits = 0;
        for (int64_t class_id = 0; class_id < class_count; ++class_id) {
            const double* class_bounds = get_class_bounds(node_id, class_id);
            bool is_finite = true;
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                class_keys[metric_id] = label_totals_at_node[metric_id] + class_bounds[metric_id];
                is_finite = is_finite && class_keys[metric_id] != INFINITE;
            }
            if (is_finite && !is_dominated(found_totals, &class_keys[1], metric_count - 1, tolerance_factor) &&
                !is_dominated(witness_totals, class_keys.data(), metric_count, tolerance_factor)) {
                kept_class_bits |= uint32_t{1} << class_id;
                if (stop_at_first) break;
            }
        }
        return kept_class_bits;
    };
    // The diagnostics of each origin label, at its creation: no path is found yet
    const bool has_diagnostics = diagnostics != nullptr;
    for (int64_t label_id = 0; has_diagnostics && label_id < (int64_t)label_node_ids.size(); ++label_id) {
        diagnostics->label_node_ids.push_back(label_node_ids[label_id]);
        diagnostics->label_class_bits.push_back((uint8_t)find_kept_classes(label_node_ids[label_id], zero_totals.data(), false));
    }
    std::vector<double> totals(metric_count), next_totals(metric_count);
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
        }
        if (is_dominated_at_node(node_id, &totals[1])) continue;
        if (find_kept_classes(node_id, totals.data(), true) == 0) continue;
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
                is_open = is_open && next_totals[metric_id] != INFINITE;
            }
            // A closed edge. A node from which no path reaches a destination has no class with
            // finite bounds, so the test against the found paths drops its label.
            if (!is_open) continue;
            if (is_dominated_at_node(next_node_id, &next_totals[1])) continue;
            const uint32_t kept_class_bits = find_kept_classes(next_node_id, next_totals.data(), !has_diagnostics);
            if (kept_class_bits == 0) continue;
            add_label(next_node_id, label_id, edge_id, next_totals.data());
            if (has_diagnostics) {
                diagnostics->label_node_ids.push_back(next_node_id);
                diagnostics->label_class_bits.push_back((uint8_t)kept_class_bits);
            }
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
    if (use_witness_routes) {
        // The found paths and the witness routes, in the order of their totals, a found path
        // first on equal totals. A route is kept when no route kept before it has a total not
        // above its total times the tolerance factor in every metric, as the search keeps its
        // Pareto paths. A search that ended early keeps the witness routes whose first total is
        // below the first key of its next label: the search has found every Pareto path below
        // this key, so the test of a witness route there is complete.
        const double witness_bound = queue.empty() ? INFINITE : queue.top().first;
        struct Candidate {
            std::vector<double> totals;
            bool is_witness;
            ParetoPath path;
        };
        std::vector<Candidate> candidates;
        for (size_t path_id = 0; path_id < paths.size(); ++path_id) {
            // The label arrays are deques: the totals of one label can span two blocks
            std::vector<double> path_totals(metric_count);
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                path_totals[metric_id] = label_totals[found_label_ids[path_id] * metric_count + metric_id];
            }
            candidates.push_back({std::move(path_totals), false, std::move(paths[path_id])});
        }
        for (size_t witness_id = 0; witness_id < witness_edge_ids.size(); ++witness_id) {
            const double* route_totals = &witness_totals[witness_id * metric_count];
            if (!(route_totals[0] < witness_bound)) continue;
            ParetoPath path{{(int32_t)witness_origin_ids[witness_id]}, witness_edge_ids[witness_id]};
            for (int32_t edge_id : path.second) path.first.push_back(edge_destination_node_ids[edge_id]);
            candidates.push_back({{route_totals, route_totals + metric_count}, true, std::move(path)});
        }
        std::stable_sort(candidates.begin(), candidates.end(), [](const Candidate& a, const Candidate& b) {
            if (a.totals != b.totals) return a.totals < b.totals;
            return !a.is_witness && b.is_witness;
        });
        paths.clear();
        std::vector<double> kept_totals;
        for (Candidate& candidate : candidates) {
            if (is_dominated(kept_totals, candidate.totals.data(), metric_count, tolerance_factor)) continue;
            if (max_paths > 0 && (int64_t)paths.size() == max_paths) break;
            kept_totals.insert(kept_totals.end(), candidate.totals.begin(), candidate.totals.end());
            paths.push_back(std::move(candidate.path));
        }
    }
    return {std::move(paths), first_key_at_stop, (int64_t)label_node_ids.size()};
}
