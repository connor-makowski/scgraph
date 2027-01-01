// The selection of a part of a network is explained in edge_selection.hpp. Read it first.
#include "edge_selection.hpp"
#include <stdexcept>

namespace {

// Adds the positions first to last - 1 to `runs`. They extend the last run when they start
// where it ends.
void add_run(Runs& runs, int64_t first, int64_t last) {
    if (first == last) return;
    if (!runs.empty() && runs.back().second == first) {
        runs.back().second = last;
    } else {
        runs.emplace_back(first, last);
    }
}

}  // namespace

EdgeSelection select_edges(std::span<const int32_t> node_first_edge_ids,
                           std::span<const int32_t> edge_destination_node_ids,
                           std::span<const uint8_t> is_node_kept,
                           std::span<const uint8_t> is_edge_kept,
                           std::span<const int32_t> labels,
                           std::span<const int32_t> edge_first_shape_point_ids,
                           std::span<const uint8_t> edge_has_reversed_shape) {
    const int64_t node_count = (int64_t)node_first_edge_ids.size() - 1;
    const int64_t edge_count = (int64_t)edge_destination_node_ids.size();
    const bool has_shapes = !edge_first_shape_point_ids.empty();
    const bool has_labels = !labels.empty();
    if (node_count < 0 || (int64_t)is_node_kept.size() != node_count ||
        (has_labels && (int64_t)labels.size() != node_count)) {
        throw std::invalid_argument("one flag and one label per node expected");
    }
    if ((!is_edge_kept.empty() && (int64_t)is_edge_kept.size() != edge_count) ||
        (!edge_has_reversed_shape.empty() && (int64_t)edge_has_reversed_shape.size() != edge_count)) {
        throw std::invalid_argument("one flag per edge expected");
    }
    if (has_shapes && (int64_t)edge_first_shape_point_ids.size() != edge_count + 1) {
        throw std::invalid_argument("invalid edge_first_shape_point_ids");
    }

    // The steps fill local vectors, and the result takes them at the end. Step 2 is slower
    // when it fills the fields of the result directly.
    Runs node_runs, edge_runs, shape_point_runs;
    std::vector<int32_t> new_node_first_edge_ids, new_edge_destination_node_ids,
        new_edge_first_shape_point_ids;
    std::vector<std::pair<int64_t, int64_t>> edges_with_dropped_reverse_edge;

    // 1. Give their positions to the kept nodes
    std::vector<int32_t> new_node_ids(node_count, -1);
    int32_t kept_nodes = 0;
    // The edges of the kept nodes: no part keeps more edges
    int64_t most_edges = 0;
    for (int64_t node = 0; node < node_count; ++node) {
        if (!is_node_kept[node]) continue;
        // Step 2 uses the first edge ids of this node as positions in `edge_destination_node_ids`
        if (node_first_edge_ids[node] < 0 || node_first_edge_ids[node] > node_first_edge_ids[node + 1] ||
            node_first_edge_ids[node + 1] > edge_count) {
            throw std::invalid_argument("invalid node_first_edge_ids");
        }
        new_node_ids[node] = kept_nodes++;
        add_run(node_runs, node, node + 1);
        most_edges += node_first_edge_ids[node + 1] - node_first_edge_ids[node];
    }

    // 2. Visit the edges of each kept node
    new_node_first_edge_ids.reserve(kept_nodes + 1);
    new_node_first_edge_ids.push_back(0);
    new_edge_destination_node_ids.reserve(most_edges);
    int64_t kept_shape_points = 0;
    if (has_shapes) {
        new_edge_first_shape_point_ids.reserve(most_edges + 1);
        new_edge_first_shape_point_ids.push_back(0);
    }
    for (const auto& [first, last] : node_runs) {
        for (int64_t node = first; node < last; ++node) {
            for (int64_t edge = node_first_edge_ids[node]; edge < node_first_edge_ids[node + 1]; ++edge) {
                const int32_t destination_id = edge_destination_node_ids[edge];
                if (destination_id < 0 || destination_id >= node_count) {
                    throw std::invalid_argument("edge to a missing node");
                }
                if (new_node_ids[destination_id] < 0 || (!is_edge_kept.empty() && !is_edge_kept[edge]) ||
                    (has_labels && labels[node] != labels[destination_id])) {
                    continue;
                }
                // Only the flag of the reverse edge can drop it: its two ends are the ends of the edge
                if (!is_edge_kept.empty() && !edge_has_reversed_shape.empty() && edge_has_reversed_shape[edge]) {
                    for (int64_t reverse_edge = node_first_edge_ids[destination_id];
                         reverse_edge < node_first_edge_ids[destination_id + 1]; ++reverse_edge) {
                        if (edge_destination_node_ids[reverse_edge] != node) continue;
                        if (!is_edge_kept[reverse_edge]) {
                            edges_with_dropped_reverse_edge.emplace_back(
                                (int64_t)new_edge_destination_node_ids.size(), reverse_edge);
                        }
                        break;
                    }
                }
                new_edge_destination_node_ids.push_back(new_node_ids[destination_id]);
                add_run(edge_runs, edge, edge + 1);
                if (!has_shapes) continue;
                const int32_t first_point = edge_first_shape_point_ids[edge];
                const int32_t last_point = edge_first_shape_point_ids[edge + 1];
                if (first_point < 0 || first_point > last_point ||
                    last_point > edge_first_shape_point_ids[edge_count]) {
                    throw std::invalid_argument("invalid edge_first_shape_point_ids");
                }
                add_run(shape_point_runs, first_point, last_point);
                kept_shape_points += last_point - first_point;
                // A damaged file can count a shape point twice in `edge_first_shape_point_ids`
                if (kept_shape_points > INT32_MAX)
                    throw std::invalid_argument("invalid edge_first_shape_point_ids");
                new_edge_first_shape_point_ids.push_back((int32_t)kept_shape_points);
            }
            new_node_first_edge_ids.push_back((int32_t)new_edge_destination_node_ids.size());
        }
    }
    return {std::move(new_node_first_edge_ids), std::move(new_edge_destination_node_ids),
            std::move(new_edge_first_shape_point_ids),
            std::move(node_runs), std::move(edge_runs), std::move(shape_point_runs),
            std::move(edges_with_dropped_reverse_edge)};
}

std::vector<uint8_t> flag_edges_between_flagged_nodes(std::span<const int32_t> node_first_edge_ids,
                                                      std::span<const int32_t> edge_destination_node_ids,
                                                      std::span<const uint8_t> is_node_flagged,
                                                      std::span<const int32_t> labels) {
    const int64_t node_count = (int64_t)node_first_edge_ids.size() - 1;
    const int64_t edge_count = (int64_t)edge_destination_node_ids.size();
    if (node_count < 0 || (int64_t)is_node_flagged.size() != node_count ||
        (!labels.empty() && (int64_t)labels.size() != node_count)) {
        throw std::invalid_argument("one flag and one label per node expected");
    }
    std::vector<uint8_t> is_edge_flagged(edge_count, 0);
    for (int64_t node = 0; node < node_count; ++node) {
        if (!is_node_flagged[node]) continue;
        const int64_t first = node_first_edge_ids[node], last = node_first_edge_ids[node + 1];
        if (first < 0 || first > last || last > edge_count) {
            throw std::invalid_argument("invalid node_first_edge_ids");
        }
        for (int64_t edge = first; edge < last; ++edge) {
            const int32_t destination_id = edge_destination_node_ids[edge];
            if (destination_id < 0 || destination_id >= node_count) {
                throw std::out_of_range("destination id out of range");
            }
            is_edge_flagged[edge] =
                is_node_flagged[destination_id] && (labels.empty() || labels[node] == labels[destination_id]);
        }
    }
    return is_edge_flagged;
}

std::vector<uint8_t> flag_nodes_with_an_open_edge(std::span<const int32_t> node_first_edge_ids,
                                                  std::span<const uint8_t> edge_is_open) {
    if (node_first_edge_ids.empty()) throw std::invalid_argument("invalid node_first_edge_ids");
    std::vector<uint8_t> has_open_edge(node_first_edge_ids.size() - 1, 0);
    for (size_t node = 0; node < has_open_edge.size(); ++node) {
        const int64_t first = node_first_edge_ids[node], last = node_first_edge_ids[node + 1];
        if (first < 0 || first > last || last > (int64_t)edge_is_open.size()) {
            throw std::invalid_argument("invalid node_first_edge_ids");
        }
        for (int64_t edge = first; edge < last && !has_open_edge[node]; ++edge) has_open_edge[node] = edge_is_open[edge];
    }
    return has_open_edge;
}
