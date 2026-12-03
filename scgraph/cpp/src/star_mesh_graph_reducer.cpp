#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <iterator>
#include <memory>
#include <span>
#include <vector>
#include "star_mesh_graph_reducer.hpp"
#include "thread_tasks.hpp"

namespace {

// The neighbors of every node along one graph, each once, in ascending id, without the node itself:
// the neighbors of node v are node_ids[first_ids[v]] to node_ids[first_ids[v + 1] - 1].
struct NeighborLists {
    std::vector<int32_t> first_ids;
    std::vector<int32_t> node_ids;

    std::span<const int32_t> of(int32_t node_id) const {
        return {node_ids.data() + first_ids[node_id],
                static_cast<size_t>(first_ids[node_id + 1] - first_ids[node_id])};
    }
};

// The windows of consecutive node ids
struct Windows {
    int32_t node_count;

    int64_t count() const { return (static_cast<int64_t>(node_count) + WINDOW_NODE_COUNT - 1) / WINDOW_NODE_COUNT; }
    int32_t first_node_id(int64_t window_id) const { return static_cast<int32_t>(window_id * WINDOW_NODE_COUNT); }
    // The first node id after the window
    int32_t end_node_id(int64_t window_id) const {
        return static_cast<int32_t>(std::min<int64_t>(node_count, (window_id + 1) * WINDOW_NODE_COUNT));
    }
};

// The neighbor lists of a graph. The rows of a graph are in any order, and a row can hold the
// node itself or one destination twice. So the threads copy each row, sort it and remove its
// repeats, one window for each task. The lists are then shorter than the rows, and one thread
// moves them next to each other.
NeighborLists build_neighbor_lists(const CsrGraph& rows, const Windows& windows, int thread_count) {
    const int32_t node_count = rows.size();
    const auto node_first_edge_ids = rows.all_node_first_edge_ids();
    const auto edge_destination_node_ids = rows.all_edge_destination_node_ids();
    NeighborLists lists{std::vector<int32_t>(node_count + 1, 0), std::vector<int32_t>(edge_destination_node_ids.size())};
    // The count of the neighbors of each node, which the threads write
    std::vector<int32_t> neighbor_counts(node_count);
    run_tasks(windows.count(), thread_count, [&](int64_t window_id, int) {
        for (int32_t node_id = windows.first_node_id(window_id); node_id < windows.end_node_id(window_id); ++node_id) {
            int32_t* const first = lists.node_ids.data() + node_first_edge_ids[node_id];
            int32_t* next = first;
            for (int32_t edge_id = node_first_edge_ids[node_id]; edge_id < node_first_edge_ids[node_id + 1]; ++edge_id) {
                if (edge_destination_node_ids[edge_id] != node_id) {
                    *next++ = edge_destination_node_ids[edge_id];
                }
            }
            std::sort(first, next);
            neighbor_counts[node_id] = static_cast<int32_t>(std::unique(first, next) - first);
        }
    });
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        // A list is never longer than its row, so it moves towards the start of the array or
        // stays. Moving the lists in ascending node id never writes over a list that has not
        // moved yet.
        const int32_t* const first = lists.node_ids.data() + node_first_edge_ids[node_id];
        int32_t* const destination = lists.node_ids.data() + lists.first_ids[node_id];
        if (destination != first) {
            std::copy(first, first + neighbor_counts[node_id], destination);
        }
        lists.first_ids[node_id + 1] = lists.first_ids[node_id] + neighbor_counts[node_id];
    }
    lists.node_ids.resize(lists.first_ids[node_count]);
    return lists;
}

// The marks of the star-mesh rule while its passes run (see the header)
class StarMeshRule {
public:
    StarMeshRule(const NeighborLists& out_lists, const NeighborLists& in_lists)
        : is_reduced(out_lists.first_ids.size() - 1, 0),
          out_lists_(out_lists),
          in_lists_(in_lists),
          sets_(is_reduced.size()),
          is_dirty_(is_reduced.size(), 1),
          is_border_(is_reduced.size(), 0),
          chain_parent_ids_(is_reduced.size()),
          chain_node_counts_(is_reduced.size(), 1) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            chain_parent_ids_[node_id] = static_cast<int32_t>(node_id);
        }
    }

    std::vector<uint8_t> is_reduced;

    // Stage 1 of one window: its border nodes stay, and the passes run on its other nodes.
    // `end_node_id` is the first node id after the window.
    void run_passes_inside_window(int32_t first_node_id, int32_t end_node_id, int iterations) {
        const auto is_outside = [=](int32_t node_id) { return node_id < first_node_id || node_id >= end_node_id; };
        for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
            const auto ins = in_lists_.of(node_id);
            const auto outs = out_lists_.of(node_id);
            // The lists are sorted, so a neighbor outside the window is at one of their ends
            is_border_[node_id] = (!ins.empty() && (is_outside(ins.front()) || is_outside(ins.back()))) ||
                                  (!outs.empty() && (is_outside(outs.front()) || is_outside(outs.back())));
        }
        run_passes(first_node_id, end_node_id, iterations);
    }

    // Stage 2: the border nodes become dirty, and the passes run over all the nodes
    void run_passes_over_all_nodes(int iterations) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            if (is_border_[node_id]) {
                is_border_[node_id] = 0;
                is_dirty_[node_id] = 1;
            }
        }
        run_passes(0, static_cast<int32_t>(is_reduced.size()), iterations);
    }

private:
    // The in_ids and the out_ids of a node, once a neighbor of the node was marked
    struct NodeSets {
        std::vector<int32_t> in_ids, out_ids;
    };

    std::span<const int32_t> in_ids(int32_t node_id) const {
        return sets_[node_id] ? std::span<const int32_t>(sets_[node_id]->in_ids) : in_lists_.of(node_id);
    }

    std::span<const int32_t> out_ids(int32_t node_id) const {
        return sets_[node_id] ? std::span<const int32_t>(sets_[node_id]->out_ids) : out_lists_.of(node_id);
    }

    NodeSets& get_own_sets(int32_t node_id) {
        if (!sets_[node_id]) {
            const auto ins = in_lists_.of(node_id);
            const auto outs = out_lists_.of(node_id);
            sets_[node_id] = std::make_unique<NodeSets>(
                NodeSets{std::vector<int32_t>(ins.begin(), ins.end()), std::vector<int32_t>(outs.begin(), outs.end())});
        }
        return *sets_[node_id];
    }

    // The passes over the dirty nodes from `first_node_id` to `end_node_id`, the first node id
    // after the range
    void run_passes(int32_t first_node_id, int32_t end_node_id, int iterations) {
        for (int pass_count = 0; pass_count != iterations; ++pass_count) {
            bool has_marked = false;
            for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
                if (!is_dirty_[node_id]) {
                    continue;
                }
                is_dirty_[node_id] = 0;
                if (!is_border_[node_id] && has_few_missing_edges(node_id) && join_chain(node_id)) {
                    mark(node_id);
                    has_marked = true;
                }
            }
            if (!has_marked) {
                return;
            }
        }
    }

    // Steps 2 and 3 of the header: whether the missing edges between the neighbors of the
    // node are not more than its edges
    bool has_few_missing_edges(int32_t node_id) const {
        const auto ins = in_ids(node_id);
        const auto outs = out_ids(node_id);
        const int64_t in_count = static_cast<int64_t>(ins.size());
        const int64_t out_count = static_cast<int64_t>(outs.size());
        const int64_t removed = in_count + out_count;
        if (removed == 0) {
            return false;
        }
        // The pairs of a node with itself are not edges: the nodes in both sets
        if (in_count * out_count <= removed + std::min(in_count, out_count)) {
            int64_t both_count = 0;
            for (size_t i = 0, j = 0; i < ins.size() && j < outs.size();) {
                if (ins[i] < outs[j]) {
                    ++i;
                } else if (outs[j] < ins[i]) {
                    ++j;
                } else {
                    ++both_count, ++i, ++j;
                }
            }
            if (in_count * out_count - both_count <= removed) {
                return true;
            }
        }
        if (in_count > MAX_COUNTED_NEIGHBOR_COUNT || out_count > MAX_COUNTED_NEIGHBOR_COUNT) {
            return false;
        }
        int64_t missing = 0;
        for (const int32_t in_id : ins) {
            const auto out_ids_of_in_id = out_ids(in_id);
            for (const int32_t out_id : outs) {
                if (out_id != in_id &&
                    !std::binary_search(out_ids_of_in_id.begin(), out_ids_of_in_id.end(), out_id) &&
                    ++missing > removed) {
                    return false;
                }
            }
        }
        return true;
    }

    int32_t find_chain_root_id(int32_t node_id) {
        int32_t root_id = node_id;
        while (chain_parent_ids_[root_id] != root_id) {
            root_id = chain_parent_ids_[root_id];
        }
        while (chain_parent_ids_[node_id] != root_id) {
            const int32_t next_id = chain_parent_ids_[node_id];
            chain_parent_ids_[node_id] = root_id;
            node_id = next_id;
        }
        return root_id;
    }

    // Joins the node to the chains of its marked neighbors in the graph, when the chain that
    // they make stays within the limit. Returns false, and changes nothing, when it does not.
    bool join_chain(int32_t node_id) {
        thread_local std::vector<int32_t> root_ids;
        root_ids.clear();
        int32_t node_count = 1;
        for (const NeighborLists* lists : {&out_lists_, &in_lists_}) {
            for (const int32_t neighbor_id : lists->of(node_id)) {
                if (!is_reduced[neighbor_id]) {
                    continue;
                }
                const int32_t root_id = find_chain_root_id(neighbor_id);
                if (std::find(root_ids.begin(), root_ids.end(), root_id) != root_ids.end()) {
                    continue;
                }
                node_count += chain_node_counts_[root_id];
                if (node_count > MAX_CHAIN_NODE_COUNT) {
                    return false;
                }
                root_ids.push_back(root_id);
            }
        }
        for (const int32_t root_id : root_ids) {
            chain_parent_ids_[root_id] = node_id;
        }
        chain_node_counts_[node_id] = node_count;
        return true;
    }

    // Removes `marked_id` from a set, adds the nodes of `added_ids`, and leaves out `own_id`,
    // the node of the set
    static void replace_marked_node(std::vector<int32_t>& ids, int32_t marked_id, std::span<const int32_t> added_ids,
                               int32_t own_id) {
        thread_local std::vector<int32_t> merged_ids;
        merged_ids.clear();
        std::set_union(ids.begin(), ids.end(), added_ids.begin(), added_ids.end(), std::back_inserter(merged_ids));
        ids.clear();
        for (const int32_t id : merged_ids) {
            if (id != marked_id && id != own_id) {
                ids.push_back(id);
            }
        }
    }

    // Step 4 of the header
    void mark(int32_t node_id) {
        is_reduced[node_id] = 1;
        // A neighbor is never the node itself, so the sets of the node stay as they are
        // while the sets of its neighbors change
        const auto ins = in_ids(node_id);
        const auto outs = out_ids(node_id);
        for (const int32_t in_id : ins) {
            replace_marked_node(get_own_sets(in_id).out_ids, node_id, outs, in_id);
            is_dirty_[in_id] = 1;
        }
        for (const int32_t out_id : outs) {
            replace_marked_node(get_own_sets(out_id).in_ids, node_id, ins, out_id);
            is_dirty_[out_id] = 1;
        }
        sets_[node_id].reset();
    }

    const NeighborLists& out_lists_;
    const NeighborLists& in_lists_;
    std::vector<std::unique_ptr<NodeSets>> sets_;
    std::vector<uint8_t> is_dirty_;
    std::vector<uint8_t> is_border_;
    std::vector<int32_t> chain_parent_ids_;
    std::vector<int32_t> chain_node_counts_;
};

}  // namespace

std::vector<uint8_t> mark_star_mesh_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations) {
    const Windows windows{graph.size()};
    const int thread_count = count_threads(windows.count());
    const NeighborLists out_lists = build_neighbor_lists(graph, windows, thread_count);
    const NeighborLists in_lists = build_neighbor_lists(inverse_graph, windows, thread_count);
    StarMeshRule rule(out_lists, in_lists);
    run_tasks(windows.count(), thread_count, [&](int64_t window_id, int) {
        rule.run_passes_inside_window(windows.first_node_id(window_id), windows.end_node_id(window_id), iterations);
    });
    rule.run_passes_over_all_nodes(iterations);
    return std::move(rule.is_reduced);
}
