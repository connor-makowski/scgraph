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

// OriginalNeighbors holds the neighbors of every node along one graph, each once, in ascending
// id, without the node itself. The neighbors of node v are
// neighbor_node_ids[node_first_neighbor_ids[v]] to
// neighbor_node_ids[node_first_neighbor_ids[v + 1] - 1].
struct OriginalNeighbors {
    std::vector<int32_t> node_first_neighbor_ids;
    std::vector<int32_t> neighbor_node_ids;

    std::span<const int32_t> of(int32_t node_id) const {
        return {neighbor_node_ids.data() + node_first_neighbor_ids[node_id],
                static_cast<size_t>(node_first_neighbor_ids[node_id + 1] - node_first_neighbor_ids[node_id])};
    }
};

// StarMeshScratchpad holds the arrays that the passes of one thread reuse from one node to the
// next. Each thread has its own. The threads write their scratchpads at the same time, so each
// scratchpad starts on its own cache line of 64 bytes. A write of one thread then does not slow
// the threads next to it.
struct alignas(64) StarMeshScratchpad {
    // These are the roots of the chains that the node at hand would join.
    std::vector<int32_t> chain_root_ids;
    // These are the neighbor ids that one update of a node merges before it keeps them.
    std::vector<int32_t> merged_neighbor_ids;
};

// Windows gives the windows of consecutive node ids.
struct Windows {
    int32_t node_count;

    int64_t count() const {
        return (static_cast<int64_t>(node_count) + STAR_MESH_WINDOW_NODE_COUNT - 1) / STAR_MESH_WINDOW_NODE_COUNT;
    }
    int32_t first_node_id(int64_t window_id) const {
        return static_cast<int32_t>(window_id * STAR_MESH_WINDOW_NODE_COUNT);
    }
    // This function returns the first node id after the window.
    int32_t end_node_id(int64_t window_id) const {
        return static_cast<int32_t>(std::min<int64_t>(node_count, (window_id + 1) * STAR_MESH_WINDOW_NODE_COUNT));
    }
};

// This function builds the original neighbors of a graph. The rows of a graph are in any order,
// and a row can hold the node itself or one destination twice. So the threads copy each row,
// sort it and remove its repeats, one window for each task. The neighbors are then fewer than
// the edges, and one thread moves them next to each other.
OriginalNeighbors build_original_neighbors(const CsrGraph& rows, const Windows& windows, int thread_count) {
    const int32_t node_count = rows.size();
    const auto node_first_edge_ids = rows.all_node_first_edge_ids();
    const auto edge_destination_node_ids = rows.all_edge_destination_node_ids();
    OriginalNeighbors neighbors{std::vector<int32_t>(node_count + 1, 0),
                                std::vector<int32_t>(edge_destination_node_ids.size())};
    // This array holds the count of the neighbors of each node. The threads write it.
    std::vector<int32_t> neighbor_counts(node_count);
    run_tasks(windows.count(), thread_count, [&](int64_t window_id, int) {
        for (int32_t node_id = windows.first_node_id(window_id); node_id < windows.end_node_id(window_id); ++node_id) {
            int32_t* const first = neighbors.neighbor_node_ids.data() + node_first_edge_ids[node_id];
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
        // The neighbors of a node are never more than its edges, so they move towards the start of
        // the array or stay. Moving them in ascending node id never writes over neighbors that
        // have not moved yet.
        const int32_t* const first = neighbors.neighbor_node_ids.data() + node_first_edge_ids[node_id];
        int32_t* const destination =
            neighbors.neighbor_node_ids.data() + neighbors.node_first_neighbor_ids[node_id];
        if (destination != first) {
            std::copy(first, first + neighbor_counts[node_id], destination);
        }
        neighbors.node_first_neighbor_ids[node_id + 1] =
            neighbors.node_first_neighbor_ids[node_id] + neighbor_counts[node_id];
    }
    neighbors.neighbor_node_ids.resize(neighbors.node_first_neighbor_ids[node_count]);
    return neighbors;
}

// StarMeshRule holds the marks of the star-mesh rule during its passes. The header explains the
// rule. `thread_count` is the count of threads that run the passes inside windows: the rule keeps
// one scratchpad for each of them.
class StarMeshRule {
public:
    StarMeshRule(const OriginalNeighbors& original_out_neighbors, const OriginalNeighbors& original_in_neighbors,
                 int thread_count)
        : is_reduced(original_out_neighbors.node_first_neighbor_ids.size() - 1, 0),
          original_out_neighbors_(original_out_neighbors),
          original_in_neighbors_(original_in_neighbors),
          reduced_neighbors_(is_reduced.size()),
          has_changed_neighbors_(is_reduced.size(), 1),
          has_neighbor_outside_window_(is_reduced.size(), 0),
          chain_parent_ids_(is_reduced.size()),
          chain_node_counts_(is_reduced.size(), 1),
          scratchpad_of_each_thread_(thread_count) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            chain_parent_ids_[node_id] = static_cast<int32_t>(node_id);
        }
    }

    std::vector<uint8_t> is_reduced;

    // This function runs stage 1 of one window. The nodes with a neighbor outside the window
    // stay, and the passes run on its other nodes. `end_node_id` is the first node id after the
    // window. `thread_id` is the id of the thread that runs the window: the passes use its
    // scratchpad.
    void run_passes_inside_window(int32_t first_node_id, int32_t end_node_id, int iterations, int thread_id) {
        const auto is_outside = [=](int32_t node_id) { return node_id < first_node_id || node_id >= end_node_id; };
        for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
            const auto in_neighbor_ids = original_in_neighbors_.of(node_id);
            const auto out_neighbor_ids = original_out_neighbors_.of(node_id);
            // The original neighbors are sorted, so a neighbor outside the window is at one of
            // their ends
            has_neighbor_outside_window_[node_id] =
                (!in_neighbor_ids.empty() &&
                 (is_outside(in_neighbor_ids.front()) || is_outside(in_neighbor_ids.back()))) ||
                (!out_neighbor_ids.empty() &&
                 (is_outside(out_neighbor_ids.front()) || is_outside(out_neighbor_ids.back())));
        }
        run_passes(first_node_id, end_node_id, iterations, scratchpad_of_each_thread_[thread_id]);
    }

    // This function runs stage 2. The nodes with a neighbor outside their window get
    // has_changed_neighbors set, and the passes run over all the nodes. They run on the calling
    // thread, which uses scratchpad 0: run_tasks gives the calling thread the id 0, and stage 2
    // runs after the other threads ended.
    void run_passes_over_all_nodes(int iterations) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            if (has_neighbor_outside_window_[node_id]) {
                has_neighbor_outside_window_[node_id] = 0;
                has_changed_neighbors_[node_id] = 1;
            }
        }
        run_passes(0, static_cast<int32_t>(is_reduced.size()), iterations, scratchpad_of_each_thread_[0]);
    }

private:
    // ReducedNeighbors holds the in-neighbors and the out-neighbors of a node in the reduced
    // graph. A node gets it once a neighbor of the node was marked.
    struct ReducedNeighbors {
        std::vector<int32_t> in_neighbor_ids, out_neighbor_ids;
    };

    std::span<const int32_t> get_in_neighbor_ids(int32_t node_id) const {
        return reduced_neighbors_[node_id] ? std::span<const int32_t>(reduced_neighbors_[node_id]->in_neighbor_ids)
                                           : original_in_neighbors_.of(node_id);
    }

    std::span<const int32_t> get_out_neighbor_ids(int32_t node_id) const {
        return reduced_neighbors_[node_id] ? std::span<const int32_t>(reduced_neighbors_[node_id]->out_neighbor_ids)
                                           : original_out_neighbors_.of(node_id);
    }

    ReducedNeighbors& get_own_neighbors(int32_t node_id) {
        if (!reduced_neighbors_[node_id]) {
            const auto in_neighbor_ids = original_in_neighbors_.of(node_id);
            const auto out_neighbor_ids = original_out_neighbors_.of(node_id);
            reduced_neighbors_[node_id] = std::make_unique<ReducedNeighbors>(
                ReducedNeighbors{std::vector<int32_t>(in_neighbor_ids.begin(), in_neighbor_ids.end()),
                                 std::vector<int32_t>(out_neighbor_ids.begin(), out_neighbor_ids.end())});
        }
        return *reduced_neighbors_[node_id];
    }

    // This function runs the passes over the nodes with has_changed_neighbors set, from
    // `first_node_id` to `end_node_id`. `end_node_id` is the first node id after the range.
    // `scratchpad` is the scratchpad of the thread that runs the passes.
    void run_passes(int32_t first_node_id, int32_t end_node_id, int iterations, StarMeshScratchpad& scratchpad) {
        for (int pass_count = 0; pass_count != iterations; ++pass_count) {
            bool has_marked = false;
            for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
                if (!has_changed_neighbors_[node_id]) {
                    continue;
                }
                has_changed_neighbors_[node_id] = 0;
                if (!has_neighbor_outside_window_[node_id] && has_no_more_missing_edges_than_edges(node_id) &&
                    join_chain(node_id, scratchpad)) {
                    mark(node_id, scratchpad);
                    has_marked = true;
                }
            }
            if (!has_marked) {
                return;
            }
        }
    }

    // This function does steps 2 and 3 of the header. It returns true when the missing edges
    // between the neighbors of the node are not more than its edges.
    bool has_no_more_missing_edges_than_edges(int32_t node_id) const {
        const auto in_neighbor_ids = get_in_neighbor_ids(node_id);
        const auto out_neighbor_ids = get_out_neighbor_ids(node_id);
        const int64_t in_count = static_cast<int64_t>(in_neighbor_ids.size());
        const int64_t out_count = static_cast<int64_t>(out_neighbor_ids.size());
        const int64_t removed = in_count + out_count;
        if (removed == 0) {
            return false;
        }
        // The pairs of a node with itself are not edges. They come from the nodes that are in both
        // in_neighbor_ids and out_neighbor_ids.
        if (in_count * out_count <= removed + std::min(in_count, out_count)) {
            int64_t both_count = 0;
            for (size_t i = 0, j = 0; i < in_neighbor_ids.size() && j < out_neighbor_ids.size();) {
                if (in_neighbor_ids[i] < out_neighbor_ids[j]) {
                    ++i;
                } else if (out_neighbor_ids[j] < in_neighbor_ids[i]) {
                    ++j;
                } else {
                    ++both_count, ++i, ++j;
                }
            }
            if (in_count * out_count - both_count <= removed) {
                return true;
            }
        }
        if (in_count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES ||
            out_count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES) {
            return false;
        }
        int64_t missing = 0;
        for (const int32_t in_id : in_neighbor_ids) {
            const auto out_neighbor_ids_of_in_id = get_out_neighbor_ids(in_id);
            for (const int32_t out_id : out_neighbor_ids) {
                if (out_id != in_id &&
                    !std::binary_search(out_neighbor_ids_of_in_id.begin(), out_neighbor_ids_of_in_id.end(),
                                        out_id) &&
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

    // This function joins the node to the chains of its marked neighbors in the graph, when the
    // chain that they make stays within the limit. It returns false, and changes nothing, when
    // it does not. The scratchpad holds the chain roots during the call.
    bool join_chain(int32_t node_id, StarMeshScratchpad& scratchpad) {
        std::vector<int32_t>& root_ids = scratchpad.chain_root_ids;
        root_ids.clear();
        int32_t node_count = 1;
        for (const OriginalNeighbors* original_neighbors : {&original_out_neighbors_, &original_in_neighbors_}) {
            for (const int32_t neighbor_id : original_neighbors->of(node_id)) {
                if (!is_reduced[neighbor_id]) {
                    continue;
                }
                const int32_t root_id = find_chain_root_id(neighbor_id);
                if (std::find(root_ids.begin(), root_ids.end(), root_id) != root_ids.end()) {
                    continue;
                }
                node_count += chain_node_counts_[root_id];
                if (node_count > STAR_MESH_MAX_CHAIN_NODE_COUNT) {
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

    // This function removes `marked_id` from a list of neighbor ids, adds the nodes of
    // `added_ids`, and leaves out `own_id`, the node that owns the list. The scratchpad holds the
    // merged ids during the call.
    static void replace_marked_node(std::vector<int32_t>& ids, int32_t marked_id, std::span<const int32_t> added_ids,
                                    int32_t own_id, StarMeshScratchpad& scratchpad) {
        std::vector<int32_t>& merged_ids = scratchpad.merged_neighbor_ids;
        merged_ids.clear();
        std::set_union(ids.begin(), ids.end(), added_ids.begin(), added_ids.end(), std::back_inserter(merged_ids));
        ids.clear();
        for (const int32_t id : merged_ids) {
            if (id != marked_id && id != own_id) {
                ids.push_back(id);
            }
        }
    }

    // This function does step 4 of the header.
    void mark(int32_t node_id, StarMeshScratchpad& scratchpad) {
        is_reduced[node_id] = 1;
        // A neighbor is never the node itself, so the neighbor ids of the node stay as they are
        // while the neighbor ids of its neighbors change
        const auto in_neighbor_ids = get_in_neighbor_ids(node_id);
        const auto out_neighbor_ids = get_out_neighbor_ids(node_id);
        for (const int32_t in_id : in_neighbor_ids) {
            replace_marked_node(get_own_neighbors(in_id).out_neighbor_ids, node_id, out_neighbor_ids, in_id, scratchpad);
            has_changed_neighbors_[in_id] = 1;
        }
        for (const int32_t out_id : out_neighbor_ids) {
            replace_marked_node(get_own_neighbors(out_id).in_neighbor_ids, node_id, in_neighbor_ids, out_id, scratchpad);
            has_changed_neighbors_[out_id] = 1;
        }
        reduced_neighbors_[node_id].reset();
    }

    const OriginalNeighbors& original_out_neighbors_;
    const OriginalNeighbors& original_in_neighbors_;
    std::vector<std::unique_ptr<ReducedNeighbors>> reduced_neighbors_;
    std::vector<uint8_t> has_changed_neighbors_;
    std::vector<uint8_t> has_neighbor_outside_window_;
    std::vector<int32_t> chain_parent_ids_;
    std::vector<int32_t> chain_node_counts_;
    std::vector<StarMeshScratchpad> scratchpad_of_each_thread_;
};

}  // namespace

std::vector<uint8_t> mark_star_mesh_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations) {
    const Windows windows{graph.size()};
    const int thread_count = count_threads(windows.count());
    const OriginalNeighbors original_out_neighbors = build_original_neighbors(graph, windows, thread_count);
    const OriginalNeighbors original_in_neighbors = build_original_neighbors(inverse_graph, windows, thread_count);
    StarMeshRule rule(original_out_neighbors, original_in_neighbors, thread_count);
    run_tasks(windows.count(), thread_count, [&](int64_t window_id, int thread_id) {
        rule.run_passes_inside_window(windows.first_node_id(window_id), windows.end_node_id(window_id), iterations,
                                      thread_id);
    });
    rule.run_passes_over_all_nodes(iterations);
    return std::move(rule.is_reduced);
}
