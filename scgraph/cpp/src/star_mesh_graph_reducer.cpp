#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <iterator>
#include <memory>
#include <span>
#include <vector>
#include "star_mesh_graph_reducer.hpp"
#include "tasks_on_threads.hpp"

namespace {

// NeighborsInGraph holds the neighbors of every node in one graph, each once, in ascending
// id, without the node itself. The neighbors of node v are
// neighbor_node_ids_of_all_nodes[index_of_the_first_neighbor_of_each_node[v]] to
// neighbor_node_ids_of_all_nodes[index_of_the_first_neighbor_of_each_node[v + 1] - 1].
struct NeighborsInGraph {
    std::vector<int32_t> index_of_the_first_neighbor_of_each_node;
    std::vector<int32_t> neighbor_node_ids_of_all_nodes;

    std::span<const int32_t> of(int32_t node_id) const {
        const int32_t first_index = index_of_the_first_neighbor_of_each_node[node_id];
        const int32_t end_index = index_of_the_first_neighbor_of_each_node[node_id + 1];
        return {neighbor_node_ids_of_all_nodes.data() + first_index, static_cast<size_t>(end_index - first_index)};
    }
};

// ThreadContextForPasses holds the arrays that the passes of one thread reuse from one node
// to the next. Each thread has its own. The threads write their contexts at the same time, so each
// context starts on its own cache line of 64 bytes. A write of one thread then does not slow
// the threads next to it.
struct alignas(64) ThreadContextForPasses {
    // These are the roots of the chains that the node at hand would join.
    std::vector<int32_t> chain_root_ids;
    // These are the neighbor ids that one update of a node merges before it keeps them.
    std::vector<int32_t> merged_neighbor_ids;
};

// Windows gives the windows of consecutive node ids.
struct Windows {
    int32_t node_count;

    int64_t count() const {
        return (static_cast<int64_t>(node_count) + STAR_MESH_NODE_COUNT_OF_WINDOW - 1) / STAR_MESH_NODE_COUNT_OF_WINDOW;
    }
    int32_t first_node_id(int64_t window_id) const {
        return static_cast<int32_t>(window_id * STAR_MESH_NODE_COUNT_OF_WINDOW);
    }
    // This function returns the first node id after the window.
    int32_t end_node_id(int64_t window_id) const {
        return static_cast<int32_t>(std::min<int64_t>(node_count, (window_id + 1) * STAR_MESH_NODE_COUNT_OF_WINDOW));
    }
};

// This function builds the neighbors in a graph. The rows of a graph are in any order,
// and a row can hold the node itself or one destination twice. So the threads copy each row,
// sort it and remove its repeats, one window for each task. The neighbors are then fewer than
// the edges, and one thread moves them next to each other.
NeighborsInGraph build_neighbors_in_graph(const CsrGraph& graph, const Windows& windows, int thread_count) {
    const int32_t node_count = graph.size();
    const auto node_first_edge_ids = graph.all_node_first_edge_ids();
    const auto edge_destination_node_ids = graph.all_edge_destination_node_ids();
    NeighborsInGraph neighbors{std::vector<int32_t>(node_count + 1, 0),
                                std::vector<int32_t>(edge_destination_node_ids.size())};
    // This array holds the count of the neighbors of each node. The threads write it.
    std::vector<int32_t> neighbor_counts(node_count);
    run_tasks_on_threads(windows.count(), thread_count, [&](int64_t window_id, int) {
        for (int32_t node_id = windows.first_node_id(window_id); node_id < windows.end_node_id(window_id); ++node_id) {
            int32_t* const first = neighbors.neighbor_node_ids_of_all_nodes.data() + node_first_edge_ids[node_id];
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
        const int32_t* const first = neighbors.neighbor_node_ids_of_all_nodes.data() + node_first_edge_ids[node_id];
        // Where the neighbors of the node start after the move.
        int32_t* const new_first = neighbors.neighbor_node_ids_of_all_nodes.data() +
                                   neighbors.index_of_the_first_neighbor_of_each_node[node_id];
        if (new_first != first) {
            std::copy(first, first + neighbor_counts[node_id], new_first);
        }
        neighbors.index_of_the_first_neighbor_of_each_node[node_id + 1] =
            neighbors.index_of_the_first_neighbor_of_each_node[node_id] + neighbor_counts[node_id];
    }
    neighbors.neighbor_node_ids_of_all_nodes.resize(
        neighbors.index_of_the_first_neighbor_of_each_node[node_count]);
    return neighbors;
}

// StarMeshRule holds the marks of the star-mesh rule during its passes. The header explains the
// rule. `thread_count` is the count of threads that run the passes inside windows: the rule keeps
// one context for each of them.
class StarMeshRule {
public:
    StarMeshRule(const NeighborsInGraph& out_neighbors_in_the_graph,
                 const NeighborsInGraph& in_neighbors_in_the_graph, int thread_count)
        : is_reduced(out_neighbors_in_the_graph.index_of_the_first_neighbor_of_each_node.size() - 1, 0),
          out_neighbors_in_the_graph_(out_neighbors_in_the_graph),
          in_neighbors_in_the_graph_(in_neighbors_in_the_graph),
          neighbors_in_the_reduced_graph_(is_reduced.size()),
          has_changed_neighbors_(is_reduced.size(), 1),
          has_neighbor_outside_its_window_(is_reduced.size(), 0),
          chain_parent_ids_(is_reduced.size()),
          chain_node_counts_(is_reduced.size(), 1),
          context_of_each_thread_(thread_count) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            chain_parent_ids_[node_id] = static_cast<int32_t>(node_id);
        }
    }

    std::vector<uint8_t> is_reduced;

    // This function runs stage 1 of one window. The nodes with a neighbor outside the window
    // stay, and the passes run on its other nodes. `end_node_id` is the first node id after the
    // window. `thread_id` is the id of the thread that runs the window: the passes use its
    // context.
    void run_passes_inside_the_window(int32_t first_node_id, int32_t end_node_id, int iterations, int thread_id) {
        const auto is_outside = [=](int32_t node_id) { return node_id < first_node_id || node_id >= end_node_id; };
        for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
            const auto in_neighbor_ids = in_neighbors_in_the_graph_.of(node_id);
            const auto out_neighbor_ids = out_neighbors_in_the_graph_.of(node_id);
            // The neighbors in the graph are sorted, so a neighbor outside the window is at one of
            // their ends
            has_neighbor_outside_its_window_[node_id] =
                (!in_neighbor_ids.empty() &&
                 (is_outside(in_neighbor_ids.front()) || is_outside(in_neighbor_ids.back()))) ||
                (!out_neighbor_ids.empty() &&
                 (is_outside(out_neighbor_ids.front()) || is_outside(out_neighbor_ids.back())));
        }
        run_passes(first_node_id, end_node_id, iterations, context_of_each_thread_[thread_id]);
    }

    // This function runs stage 2. The nodes with a neighbor outside their window get
    // has_changed_neighbors set, and the passes run over all the nodes. They run on the calling
    // thread, which uses context 0: run_tasks_on_threads gives the calling thread the id 0, and
    // stage 2 runs after the other threads ended.
    void run_passes_over_all_nodes(int iterations) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            if (has_neighbor_outside_its_window_[node_id]) {
                has_neighbor_outside_its_window_[node_id] = 0;
                has_changed_neighbors_[node_id] = 1;
            }
        }
        run_passes(0, static_cast<int32_t>(is_reduced.size()), iterations, context_of_each_thread_[0]);
    }

private:
    // NeighborsInTheReducedGraph holds the in-neighbors and the out-neighbors of a node in the
    // reduced graph. A node gets it once a neighbor of the node was marked.
    struct NeighborsInTheReducedGraph {
        std::vector<int32_t> in_neighbor_ids, out_neighbor_ids;
    };

    std::span<const int32_t> get_in_neighbor_ids(int32_t node_id) const {
        return neighbors_in_the_reduced_graph_[node_id]
                   ? std::span<const int32_t>(neighbors_in_the_reduced_graph_[node_id]->in_neighbor_ids)
                   : in_neighbors_in_the_graph_.of(node_id);
    }

    std::span<const int32_t> get_out_neighbor_ids(int32_t node_id) const {
        return neighbors_in_the_reduced_graph_[node_id]
                   ? std::span<const int32_t>(neighbors_in_the_reduced_graph_[node_id]->out_neighbor_ids)
                   : out_neighbors_in_the_graph_.of(node_id);
    }

    NeighborsInTheReducedGraph& get_or_copy_neighbors_in_the_reduced_graph(int32_t node_id) {
        if (!neighbors_in_the_reduced_graph_[node_id]) {
            const auto in_neighbor_ids = in_neighbors_in_the_graph_.of(node_id);
            const auto out_neighbor_ids = out_neighbors_in_the_graph_.of(node_id);
            neighbors_in_the_reduced_graph_[node_id] = std::make_unique<NeighborsInTheReducedGraph>(
                NeighborsInTheReducedGraph{std::vector<int32_t>(in_neighbor_ids.begin(), in_neighbor_ids.end()),
                                 std::vector<int32_t>(out_neighbor_ids.begin(), out_neighbor_ids.end())});
        }
        return *neighbors_in_the_reduced_graph_[node_id];
    }

    // This function runs the passes over the nodes with has_changed_neighbors set, from
    // `first_node_id` to `end_node_id`. `end_node_id` is the first node id after the range.
    // `context` is the context of the thread that runs the passes.
    void run_passes(int32_t first_node_id, int32_t end_node_id, int iterations, ThreadContextForPasses& context) {
        for (int pass_count = 0; pass_count != iterations; ++pass_count) {
            bool has_marked = false;
            for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
                if (!has_changed_neighbors_[node_id]) {
                    continue;
                }
                has_changed_neighbors_[node_id] = 0;
                if (!has_neighbor_outside_its_window_[node_id] && has_no_more_missing_edges_than_edges(node_id) &&
                    join_node_to_chains_of_its_neighbors(node_id, context)) {
                    mark(node_id, context);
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
            const int32_t parent_id = chain_parent_ids_[node_id];
            chain_parent_ids_[node_id] = root_id;
            node_id = parent_id;
        }
        return root_id;
    }

    // This function joins the node to the chains of its marked neighbors in the graph, when the
    // chain that they make stays within the limit. It returns false, and changes nothing, when
    // it does not. The context holds the chain roots during the call.
    bool join_node_to_chains_of_its_neighbors(int32_t node_id, ThreadContextForPasses& context) {
        std::vector<int32_t>& root_ids = context.chain_root_ids;
        root_ids.clear();
        // The node count of the chain that the node would make with the chains of its neighbors.
        int32_t chain_node_count = 1;
        for (const NeighborsInGraph* neighbors_in_graph :
             {&out_neighbors_in_the_graph_, &in_neighbors_in_the_graph_}) {
            for (const int32_t neighbor_id : neighbors_in_graph->of(node_id)) {
                if (!is_reduced[neighbor_id]) {
                    continue;
                }
                const int32_t root_id = find_chain_root_id(neighbor_id);
                if (std::find(root_ids.begin(), root_ids.end(), root_id) != root_ids.end()) {
                    continue;
                }
                chain_node_count += chain_node_counts_[root_id];
                if (chain_node_count > STAR_MESH_MAX_NODE_COUNT_OF_CHAIN) {
                    return false;
                }
                root_ids.push_back(root_id);
            }
        }
        for (const int32_t root_id : root_ids) {
            chain_parent_ids_[root_id] = node_id;
        }
        chain_node_counts_[node_id] = chain_node_count;
        return true;
    }

    // This function removes `marked_node_id` from a list of neighbor ids, adds the nodes of
    // `added_neighbor_ids`, and omits `node_id`, the node that owns the list. The context holds
    // the merged ids during the call.
    static void replace_marked_node_by_its_neighbors(std::vector<int32_t>& neighbor_ids, int32_t marked_node_id,
                                                     std::span<const int32_t> added_neighbor_ids, int32_t node_id,
                                                     ThreadContextForPasses& context) {
        // The union of the two lists, before the marked node and `node_id` leave it.
        std::vector<int32_t>& merged = context.merged_neighbor_ids;
        merged.clear();
        std::set_union(neighbor_ids.begin(), neighbor_ids.end(), added_neighbor_ids.begin(),
                       added_neighbor_ids.end(), std::back_inserter(merged));
        neighbor_ids.clear();
        for (const int32_t neighbor_id : merged) {
            if (neighbor_id != marked_node_id && neighbor_id != node_id) {
                neighbor_ids.push_back(neighbor_id);
            }
        }
    }

    // This function does step 4 of the header.
    void mark(int32_t node_id, ThreadContextForPasses& context) {
        is_reduced[node_id] = 1;
        // A neighbor is never the node itself, so the neighbor ids of the node stay as they are
        // while the neighbor ids of its neighbors change
        const auto in_neighbor_ids = get_in_neighbor_ids(node_id);
        const auto out_neighbor_ids = get_out_neighbor_ids(node_id);
        for (const int32_t in_id : in_neighbor_ids) {
            replace_marked_node_by_its_neighbors(get_or_copy_neighbors_in_the_reduced_graph(in_id).out_neighbor_ids,
                                                 node_id, out_neighbor_ids, in_id, context);
            has_changed_neighbors_[in_id] = 1;
        }
        for (const int32_t out_id : out_neighbor_ids) {
            replace_marked_node_by_its_neighbors(get_or_copy_neighbors_in_the_reduced_graph(out_id).in_neighbor_ids,
                                                 node_id, in_neighbor_ids, out_id, context);
            has_changed_neighbors_[out_id] = 1;
        }
        neighbors_in_the_reduced_graph_[node_id].reset();
    }

    const NeighborsInGraph& out_neighbors_in_the_graph_;
    const NeighborsInGraph& in_neighbors_in_the_graph_;
    std::vector<std::unique_ptr<NeighborsInTheReducedGraph>> neighbors_in_the_reduced_graph_;
    std::vector<uint8_t> has_changed_neighbors_;
    std::vector<uint8_t> has_neighbor_outside_its_window_;
    std::vector<int32_t> chain_parent_ids_;
    std::vector<int32_t> chain_node_counts_;
    std::vector<ThreadContextForPasses> context_of_each_thread_;
};

}  // namespace

std::vector<uint8_t> mark_star_mesh_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations) {
    const Windows windows{graph.size()};
    const int thread_count = count_threads_for_tasks(windows.count());
    const NeighborsInGraph out_neighbors_in_the_graph = build_neighbors_in_graph(graph, windows, thread_count);
    const NeighborsInGraph in_neighbors_in_the_graph =
        build_neighbors_in_graph(inverse_graph, windows, thread_count);
    StarMeshRule rule(out_neighbors_in_the_graph, in_neighbors_in_the_graph, thread_count);
    run_tasks_on_threads(windows.count(), thread_count, [&](int64_t window_id, int thread_id) {
        rule.run_passes_inside_the_window(windows.first_node_id(window_id), windows.end_node_id(window_id),
                                          iterations, thread_id);
    });
    rule.run_passes_over_all_nodes(iterations);
    return std::move(rule.is_reduced);
}
