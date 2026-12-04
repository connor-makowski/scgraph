#pragma once
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <deque>
#include <memory>
#include <optional>
#include <span>
#include <unordered_set>
#include <vector>
#include "csr_graph.hpp"
#include "node_counts_of_chains.hpp"
#include "tasks_on_threads.hpp"

// mark_nodes_to_reduce marks the nodes of a graph that a reduction rule reduces.
// GraphReducer::reduce calls it with the test of the rule that `reduction_rule` names.
// graph_reducer.py explains what the reducer stores for the marked nodes and how a query
// reads it.
//
// WHAT IT ANSWERS
//   The in-neighbors of a node are the nodes with an edge into it, and its out-neighbors are
//   the nodes with an edge from it. To hide a node from a search, the reducer joins each of
//   its in-neighbors to each of its out-neighbors with an edge. The "reduced graph" is the
//   graph where these edges replace each marked node.
//   A reduction rule gives one "test". The test reads the in-neighbors and the out-neighbors
//   of a node in the reduced graph, and tells whether the rule can reduce the node. The
//   three tests are in pass_through_graph_reducer.hpp, star_triangle_graph_reducer.hpp and
//   star_mesh_graph_reducer.hpp. mark_nodes_to_reduce runs the test on the nodes, marks the
//   nodes that pass it, and updates the reduced graph after each mark.
//   A chain is a group of marked nodes that edges of the graph join. mark_nodes_to_reduce
//   limits every chain to max_node_count_of_chain nodes or fewer, with NodeCountsOfChains
//   (node_counts_of_chains.hpp). A node whose mark would make a longer chain stays.
//   Example: the line 0-1-2, with edges both ways, and the pass-through test. Node 0 has one
//   neighbor, so it is marked. Node 1 then has one neighbor, node 2, so it is marked too.
//   Node 2 then has no neighbor, and stays.
//
// HOW THE DATA IS STORED
//   The passes read the edges and not their weights. An edge from a node to itself does not
//   count.
//   - Each node has two "neighbor ids": its in_neighbor_ids and its out_neighbor_ids in the
//     reduced graph. NeighborIds stores one of them. It holds each id once. At the start its
//     ids are in ascending order, and a change puts them in any order.
//   - A short NeighborIds keeps its ids in "slots": consecutive int32 values, with room for
//     `capacity` ids. At the start, the slots of all the nodes are in one array, and the two
//     NeighborIds of a node are side by side. So the test of a node reads one part of the
//     memory, and the start makes no allocation for each node.
//   - A NeighborIds that grows over its capacity moves to new slots, with twice the room.
//   - A long NeighborIds is a hash set. A NeighborIds becomes a hash set when it changes after
//     its capacity passed SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT, or when it gets more ids at once.
//     A search, an addition and a removal in a hash set take a constant time. So the time of a
//     node with many neighbors grows in proportion to their count. A change of short slots
//     searches 32 slots at most for each id.
//   - has_changed_neighbors is 1 for a node whose neighbors changed since the passes last
//     tested it. It is 1 for every node at the start.
//   - Each thread has a context: the memory that only this thread writes. It holds the
//     moved slots and the hash sets that the thread made, and the arrays that it reuses from
//     one node to the next.
//   Example: in the line 0-1-2, the slots at the start are [1 | 1 | 0, 2 | 0, 2 | 1 | 1].
//   They hold, in this order, the in_neighbor_ids and the out_neighbor_ids of nodes 0, 1
//   and 2.
//
// HOW A RUN GOES
//   A pass over a range of node ids tests the nodes with has_changed_neighbors set, in
//   ascending id. For each one:
//   1. The pass clears has_changed_neighbors of the node.
//   2. The pass runs the test of the rule on the node.
//   3. If the node passes, and the chain that it would make stays within the limit, the node
//      is marked. Each in-neighbor loses the node from its out_neighbor_ids and gets the
//      out_neighbor_ids of the node. Each out-neighbor loses it from its in_neighbor_ids and
//      gets the in_neighbor_ids of the node. These neighbors get has_changed_neighbors set.
//   A node that gets has_changed_neighbors set during a pass is tested in the same pass if
//   its id is higher than the id of the marked node, and in the next pass if it is lower.
//   The passes go on until one marks no node, or until `iterations` passes are done.
//
//   The passes run in two stages, so that several threads can share the work.
//   Stage 1. The node ids are cut into windows of NODE_COUNT_OF_WINDOW_OF_PASSES consecutive
//      ids. A node with an edge to or from another window has a neighbor outside its window.
//      Stage 1 does not test such a node. The passes run inside each window, and the windows
//      are the tasks of the threads (tasks_on_threads.hpp).
//   Stage 2. The nodes with a neighbor outside their window get has_changed_neighbors set.
//      The passes then run over all the nodes, on the calling thread, with its context.
//   `iterations` counts the passes of each stage. A node whose neighbors changed in the
//   last pass of stage 1 keeps has_changed_neighbors set, so stage 2 tests it.
//   Example: five nodes in a line, 0-1-2-3-4, with edges both ways, the pass-through test,
//   and windows of 3 nodes in place of NODE_COUNT_OF_WINDOW_OF_PASSES: {0, 1, 2} and {3, 4}.
//   Nodes 2 and 3 have a neighbor outside their window. In the first window, stage 1 marks
//   node 0, then node 1, whose only neighbor is now node 2. In the second window it marks
//   node 4. Stage 2 tests nodes 2 and 3, whose neighbors are now each other. It marks node
//   2, then node 3 has no neighbor left and stays.
//
// WHY THE RESULT IS RIGHT
//   - The reducer gives the right lengths for any marks, because it searches the routes
//     through the reduced nodes (graph_reducer.py). A rule only chooses how many nodes and
//     edges a search reads.
//   - The neighbor ids of a kept node hold its neighbors in the reduced graph. They hold them
//     at the start, and step 3 keeps them so: a route from an in-neighbor through the marked
//     node goes on to an out-neighbor of the node.
//   - The marks do not depend on the count of threads. In stage 1 a thread marks only nodes
//     whose edges all stay inside its window. The neighbors of such a node, at any time, are
//     nodes of the window: neighbors in the graph, or neighbors of marked nodes of the window.
//     So a thread reads and writes the neighbor ids, the marks and the chains of the nodes of
//     its window only. A NeighborIds that moves takes its new memory from the context of the
//     thread. The result of a window is the same in any order of the windows.
//   - A test reads the count of the ids and which ids a NeighborIds holds, never their order.
//     The pure-Python version (passes_of_reduction_rule.py) runs the same two stages, one
//     window after the other, with the same tests in the same order. So both versions give
//     the same marks.
//
// WHY THESE VALUES
//   - A window. The node ids of a network file follow a space-filling curve, so a window of
//     consecutive ids is a compact area, and few of its nodes have a neighbor outside the
//     window. A larger window leaves less work to the one thread of stage 2. A smaller one
//     gives each thread more windows to take. With 4,096 nodes, a network of 500,000 nodes
//     has about 120 windows, and a few nodes in a hundred have a neighbor outside their
//     window. On a graph whose ids follow no order, most nodes have a neighbor outside their
//     window. The marks are as good, and stage 2 does most of the work.
//   - A constant for the window. The marks depend on the window: a node with a neighbor
//     outside its window waits for stage 2, so another window marks a few other nodes. With
//     one value, the same in both builds, a network has the same reduced graph on every
//     machine and with any count of threads. So the window is not computed from the count of
//     threads.
//     The window is not a parameter of reduce() either, because no other value gave a gain
//     that is worth an option. The time of the star-mesh marks was measured with windows of
//     256 to 65,536 nodes, on five networks of 10,000 to 570,000 nodes, with 8 logical
//     processors:
//     - With 4,096, three networks had their shortest time.
//     - One network of 10,000 nodes took 17 % less time with 2,048. The network of 570,000
//       nodes took 7 % less time with 8,192 or 16,384, and its reduce() took the same time.
//     - A window of 256 took 9 to 39 % more time than 4,096: stage 2 has more nodes.
//     - A window of 16,384 took 1.7 to 2 times the time of 4,096 on the networks of 10,000 to
//       15,000 nodes: such a network is then one window, and one thread does all the work.
//     - The best window did not follow the node count of the network, so no rule computes
//       the window from this count.
//     - A build that read the window at each call took the same time as the constant. So the
//       time of a read is not the reason for a constant.
//   - The short slots. A search of 16 slots reads one cache line of 64 bytes, without a branch
//     that depends on the ids. A hash set reads fewer ids for more neighbors.

// NODE_COUNT_OF_WINDOW_OF_PASSES is the node count of a window of stage 1. WHY THESE VALUES
// says why it is a constant and why it has this value. passes_of_reduction_rule.py holds the
// same value, because the two builds give the same marks only with the same window.
inline constexpr int32_t NODE_COUNT_OF_WINDOW_OF_PASSES = 4096;
// SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT is the largest capacity of a short NeighborIds that changes.
inline constexpr int32_t SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT = 16;
// SLOT_COUNT_OF_BLOCK is the slot count of one block of moved slots of a thread. One block holds
// 4,096 moves to 16 slots, so a thread allocates a block seldom.
inline constexpr int64_t SLOT_COUNT_OF_BLOCK = 1 << 16;

// NeighborIds stores the in_neighbor_ids or the out_neighbor_ids of one node.
struct NeighborIds {
    // A short NeighborIds points to its first slot, and a long one to its hash set. The
    // capacity says which member holds the pointer.
    union {
        int32_t* first_slot;
        std::unordered_set<int32_t>* hash_set;
    };
    int32_t count;
    // This is the count of the slots, or -1 for a hash set.
    int32_t capacity;

    bool is_hash_set() const { return capacity < 0; }
    // This function returns true for a hash set, and for slots that become a hash set at their
    // next change. As an unsigned number, -1 is above every capacity.
    bool is_long() const { return static_cast<uint32_t>(capacity) > SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT; }

    // This function returns 1 when the ids hold `id`, and 0 when they do not.
    int64_t count_id(int32_t id) const {
        if (is_hash_set()) {
            return hash_set->contains(id);
        }
        // The loop has no early exit, because the slots are few and a branch that depends on the
        // ids takes more time than the slots left.
        int64_t found = 0;
        for (int32_t k = 0; k < count; ++k) {
            found += first_slot[k] == id;
        }
        return found;
    }
    bool has_id(int32_t id) const { return count_id(id) != 0; }

    // This function returns the count of the ids that are in both NeighborIds. It reads each id
    // of the one with fewer ids, and searches it in the other one.
    int64_t count_common_ids(const NeighborIds& other) const {
        const NeighborIds& read = count <= other.count ? *this : other;
        const NeighborIds& searched = count <= other.count ? other : *this;
        int64_t common_count = 0;
        if (read.is_hash_set()) {
            for (const int32_t id : *read.hash_set) {
                common_count += searched.count_id(id);
            }
        } else {
            for (int32_t k = 0; k < read.count; ++k) {
                common_count += searched.count_id(read.first_slot[k]);
            }
        }
        return common_count;
    }

    // This function writes the ids to `destination`, which has room for `count` ids.
    void copy_ids(int32_t* destination) const {
        if (is_hash_set()) {
            std::copy(hash_set->begin(), hash_set->end(), destination);
        } else {
            std::copy_n(first_slot, count, destination);
        }
    }
};

// ThreadContextForPasses holds the memory that the passes of one thread write. The threads write
// their contexts at the same time, so each context starts on its own cache line of 64 bytes. A
// write of one thread then does not slow the threads next to it.
struct alignas(64) ThreadContextForPasses {
    // These blocks hold the slots of the NeighborIds that this thread moved.
    std::vector<std::unique_ptr<int32_t[]>> blocks_of_moved_slots;
    int32_t* first_free_slot = nullptr;
    int64_t free_slot_count = 0;
    // These are the hash sets that this thread made. A deque keeps each one at its address when
    // it gets more.
    std::deque<std::unordered_set<int32_t>> hash_sets;
    // These are the roots of the chains that the node at hand would join.
    std::vector<int32_t> chain_root_ids;
    // These are the ids of a marked node that is a hash set. Its mark reads them while it changes
    // the neighbor ids of other nodes.
    std::vector<int32_t> listed_in_neighbor_ids, listed_out_neighbor_ids;

    // This function returns `slot_count` free slots.
    int32_t* take_slots(int32_t slot_count) {
        if (free_slot_count < slot_count) {
            const int64_t block_slot_count = std::max<int64_t>(slot_count, SLOT_COUNT_OF_BLOCK);
            blocks_of_moved_slots.push_back(std::make_unique<int32_t[]>(block_slot_count));
            first_free_slot = blocks_of_moved_slots.back().get();
            free_slot_count = block_slot_count;
        }
        int32_t* const slots = first_free_slot;
        first_free_slot += slot_count;
        free_slot_count -= slot_count;
        return slots;
    }
};

// Windows gives the windows of consecutive node ids.
struct Windows {
    int32_t node_count;

    int64_t count() const {
        return (static_cast<int64_t>(node_count) + NODE_COUNT_OF_WINDOW_OF_PASSES - 1) / NODE_COUNT_OF_WINDOW_OF_PASSES;
    }
    int32_t first_node_id(int64_t window_id) const {
        return static_cast<int32_t>(window_id * NODE_COUNT_OF_WINDOW_OF_PASSES);
    }
    // This function returns the first node id after the window.
    int32_t end_node_id(int64_t window_id) const {
        return static_cast<int32_t>(std::min<int64_t>(node_count, (window_id + 1) * NODE_COUNT_OF_WINDOW_OF_PASSES));
    }
};

// NeighborsInTheReducedGraph holds the in_neighbor_ids and the out_neighbor_ids of every node in
// the reduced graph.
class NeighborsInTheReducedGraph {
public:
    // The threads write the neighbor ids of the nodes, one window for each task.
    NeighborsInTheReducedGraph(const CsrGraph& graph, const CsrGraph& inverse_graph, const Windows& windows,
                               int thread_count)
        : slots_(static_cast<size_t>(graph.edges() + inverse_graph.edges())),
          neighbor_ids_(2 * static_cast<size_t>(graph.size())) {
        const auto node_first_edge_ids = graph.all_node_first_edge_ids();
        const auto inverse_node_first_edge_ids = inverse_graph.all_node_first_edge_ids();
        run_tasks_on_threads(windows.count(), thread_count, [&](int64_t window_id, int) {
            for (int32_t node_id = windows.first_node_id(window_id); node_id < windows.end_node_id(window_id);
                 ++node_id) {
                // The slots of a node start after the edges of the nodes before it, in both graphs.
                int32_t* const first_slot = slots_.data() + static_cast<size_t>(node_first_edge_ids[node_id]) +
                                            static_cast<size_t>(inverse_node_first_edge_ids[node_id]);
                int32_t* const next_slot = write_ids(inverse_graph, node_id, first_slot, in_neighbor_ids(node_id));
                write_ids(graph, node_id, next_slot, out_neighbor_ids(node_id));
            }
        });
    }

    const NeighborIds& in_neighbor_ids_of(int32_t node_id) const { return neighbor_ids_[2 * static_cast<size_t>(node_id)]; }
    const NeighborIds& out_neighbor_ids_of(int32_t node_id) const {
        return neighbor_ids_[2 * static_cast<size_t>(node_id) + 1];
    }

    // This function does the update of step 3 for `marked_node_id`, and calls
    // `on_changed_neighbors` for each neighbor of the node. The neighbor ids of the marked node
    // do not change during the call, because a node is never its own neighbor.
    template <typename OnChangedNeighbors>
    void replace_marked_node_by_its_neighbors(int32_t marked_node_id, ThreadContextForPasses& context,
                                              OnChangedNeighbors on_changed_neighbors) {
        const std::span<const int32_t> in_ids =
            list_ids(in_neighbor_ids(marked_node_id), context.listed_in_neighbor_ids);
        const std::span<const int32_t> out_ids =
            list_ids(out_neighbor_ids(marked_node_id), context.listed_out_neighbor_ids);
        for (const int32_t in_id : in_ids) {
            replace_marked_node(out_neighbor_ids(in_id), marked_node_id, out_ids, in_id, context);
            on_changed_neighbors(in_id);
        }
        for (const int32_t out_id : out_ids) {
            replace_marked_node(in_neighbor_ids(out_id), marked_node_id, in_ids, out_id, context);
            on_changed_neighbors(out_id);
        }
    }

private:
    NeighborIds& in_neighbor_ids(int32_t node_id) { return neighbor_ids_[2 * static_cast<size_t>(node_id)]; }
    NeighborIds& out_neighbor_ids(int32_t node_id) { return neighbor_ids_[2 * static_cast<size_t>(node_id) + 1]; }

    // This function writes the ids of the row of `node_id` in `edges` to the slots from
    // `first_slot`: without the node itself, and without a node twice. It returns the first slot
    // after the ids.
    static int32_t* write_ids(const CsrGraph& edges, int32_t node_id, int32_t* first_slot,
                              NeighborIds& neighbor_ids) {
        const auto node_first_edge_ids = edges.all_node_first_edge_ids();
        const auto edge_destination_node_ids = edges.all_edge_destination_node_ids();
        int32_t count = 0;
        bool is_ascending = true;
        for (int32_t edge_id = node_first_edge_ids[node_id]; edge_id < node_first_edge_ids[node_id + 1]; ++edge_id) {
            const int32_t neighbor_id = edge_destination_node_ids[edge_id];
            if (neighbor_id != node_id) {
                is_ascending &= count == 0 || first_slot[count - 1] < neighbor_id;
                first_slot[count++] = neighbor_id;
            }
        }
        if (!is_ascending) {
            // A row can hold a node twice, and only a sorted row shows it at a low cost.
            std::sort(first_slot, first_slot + count);
            count = static_cast<int32_t>(std::unique(first_slot, first_slot + count) - first_slot);
        }
        neighbor_ids.first_slot = first_slot;
        neighbor_ids.count = count;
        neighbor_ids.capacity = count;
        return first_slot + count;
    }

    // This function returns the ids of a marked node. It copies the ids of a hash set to `copy`.
    // The slots of a short NeighborIds stay in place during the mark.
    static std::span<const int32_t> list_ids(const NeighborIds& neighbor_ids, std::vector<int32_t>& copy) {
        if (!neighbor_ids.is_hash_set()) {
            return {neighbor_ids.first_slot, static_cast<size_t>(neighbor_ids.count)};
        }
        copy.assign(neighbor_ids.hash_set->begin(), neighbor_ids.hash_set->end());
        return copy;
    }

    // The NeighborIds loses `marked_node_id` and gets each id of `added_ids` but `owner_id`, the
    // node that owns the NeighborIds.
    static SCGRAPH_INLINE void replace_marked_node(NeighborIds& neighbor_ids, int32_t marked_node_id,
                                                   std::span<const int32_t> added_ids, int32_t owner_id,
                                                   ThreadContextForPasses& context) {
        // A search of the slots for each added id would take a time in proportion to the square
        // of their count.
        if (neighbor_ids.is_long() || added_ids.size() > static_cast<size_t>(SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT)) {
            replace_marked_node_in_hash_set(neighbor_ids, marked_node_id, added_ids, owner_id, context);
            return;
        }
        // `marked_node_id` is in the slots, because an edge is in the neighbor ids of its two ends.
        // Its slot gets the id of the last slot. The loop keeps a pointer to the slot, which was
        // measured faster than its index.
        int32_t* marked_slot = neighbor_ids.first_slot;
        for (int32_t k = 0; k < neighbor_ids.count; ++k) {
            marked_slot = neighbor_ids.first_slot[k] == marked_node_id ? neighbor_ids.first_slot + k : marked_slot;
        }
        *marked_slot = neighbor_ids.first_slot[--neighbor_ids.count];
        for (const int32_t id : added_ids) {
            if (id == owner_id || neighbor_ids.has_id(id)) {
                continue;
            }
            if (neighbor_ids.count == neighbor_ids.capacity) {
                // The ids move to new slots of the thread, with twice the room.
                const int32_t capacity = std::max(4, 2 * neighbor_ids.capacity);
                int32_t* const first_slot = context.take_slots(capacity);
                std::copy_n(neighbor_ids.first_slot, neighbor_ids.count, first_slot);
                neighbor_ids.first_slot = first_slot;
                neighbor_ids.capacity = capacity;
            }
            neighbor_ids.first_slot[neighbor_ids.count++] = id;
        }
    }

    // This function does the same as replace_marked_node, for a long NeighborIds. Slots become a
    // hash set of the thread first.
    static void replace_marked_node_in_hash_set(NeighborIds& neighbor_ids, int32_t marked_node_id,
                                                std::span<const int32_t> added_ids, int32_t owner_id,
                                                ThreadContextForPasses& context) {
        if (!neighbor_ids.is_hash_set()) {
            neighbor_ids.hash_set =
                &context.hash_sets.emplace_back(neighbor_ids.first_slot, neighbor_ids.first_slot + neighbor_ids.count);
            neighbor_ids.capacity = -1;
        }
        neighbor_ids.hash_set->erase(marked_node_id);
        for (const int32_t id : added_ids) {
            if (id != owner_id) {
                neighbor_ids.hash_set->insert(id);
            }
        }
        neighbor_ids.count = static_cast<int32_t>(neighbor_ids.hash_set->size());
    }

    // These are the slots at the start. The array never grows, so the slots stay in place.
    std::vector<int32_t> slots_;
    // The in_neighbor_ids of a node are neighbor_ids_[2 * node_id], and its out_neighbor_ids are
    // neighbor_ids_[2 * node_id + 1].
    std::vector<NeighborIds> neighbor_ids_;
};

// CanReduceNode is the type of the test of a reduction rule. The test reads the in-neighbors and
// the out-neighbors of a node in the reduced graph. It may read the neighbor ids of other nodes
// in `neighbors_in_the_reduced_graph`.
using CanReduceNode = bool (*)(const NeighborIds& in_neighbor_ids, const NeighborIds& out_neighbor_ids,
                               const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph);

// PassesOfReductionRule holds the marks during the passes. `thread_count` is the count of threads
// that run the passes inside windows: the passes keep one context for each of them.
// `max_node_count_of_chain` is the limit of a chain, or no value for no limit.
template <CanReduceNode can_reduce_node>
class PassesOfReductionRule {
public:
    PassesOfReductionRule(const CsrGraph& graph, const CsrGraph& inverse_graph, const Windows& windows,
                          int thread_count, std::optional<int32_t> max_node_count_of_chain)
        : is_reduced(graph.size(), 0),
          graph_(graph),
          inverse_graph_(inverse_graph),
          neighbors_in_the_reduced_graph_(graph, inverse_graph, windows, thread_count),
          has_changed_neighbors_(graph.size(), 1),
          has_neighbor_outside_its_window_(graph.size(), 0),
          context_of_each_thread_(thread_count) {
        if (max_node_count_of_chain) {
            node_counts_of_chains_.emplace(graph.size(), *max_node_count_of_chain);
        }
    }

    std::vector<uint8_t> is_reduced;

    // This function runs stage 1 of one window. The nodes with a neighbor outside the window
    // stay, and the passes run on its other nodes. `end_node_id` is the first node id after the
    // window. `thread_id` is the id of the thread that runs the window: the passes use its
    // context.
    void run_passes_inside_the_window(int32_t first_node_id, int32_t end_node_id, int iterations, int thread_id) {
        // Only the thread of the window changes the neighbor ids of its nodes, and it has not started.
        // So these neighbor ids are the slots of the start, in ascending id, and a neighbor outside
        // the window is at one of their ends.
        const auto has_id_outside = [=](const NeighborIds& neighbor_ids) {
            return neighbor_ids.count != 0 &&
                   (neighbor_ids.first_slot[0] < first_node_id ||
                    neighbor_ids.first_slot[neighbor_ids.count - 1] >= end_node_id);
        };
        for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
            has_neighbor_outside_its_window_[node_id] =
                has_id_outside(neighbors_in_the_reduced_graph_.in_neighbor_ids_of(node_id)) ||
                has_id_outside(neighbors_in_the_reduced_graph_.out_neighbor_ids_of(node_id));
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
    // This function runs the passes over the nodes with has_changed_neighbors set, from
    // `first_node_id` to `end_node_id`. `end_node_id` is the first node id after the range.
    // `context` is the context of the thread that runs the passes.
    void run_passes(int32_t first_node_id, int32_t end_node_id, int iterations, ThreadContextForPasses& context) {
        for (int pass_count = 0; pass_count != iterations; ++pass_count) {
            bool has_marked = false;
            for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
                if (!has_changed_neighbors_[node_id]) {
                    // memchr finds the next node with changed neighbors, a block of bytes at a time.
                    const void* const next = std::memchr(has_changed_neighbors_.data() + node_id, 1,
                                                         static_cast<size_t>(end_node_id - node_id));
                    if (next == nullptr) {
                        break;
                    }
                    node_id = static_cast<int32_t>(static_cast<const uint8_t*>(next) - has_changed_neighbors_.data());
                }
                // 1. The pass clears has_changed_neighbors of the node.
                has_changed_neighbors_[node_id] = 0;
                // 2. and 3. The test of the rule, then the limit of the chain.
                if (!has_neighbor_outside_its_window_[node_id] &&
                    can_reduce_node(neighbors_in_the_reduced_graph_.in_neighbor_ids_of(node_id),
                                    neighbors_in_the_reduced_graph_.out_neighbor_ids_of(node_id),
                                    neighbors_in_the_reduced_graph_) &&
                    (!node_counts_of_chains_ ||
                     node_counts_of_chains_->join_node_to_chains_of_its_neighbors(node_id, graph_, inverse_graph_,
                                                                                  is_reduced, context.chain_root_ids))) {
                    is_reduced[node_id] = 1;
                    neighbors_in_the_reduced_graph_.replace_marked_node_by_its_neighbors(
                        node_id, context, [this](int32_t neighbor_id) { has_changed_neighbors_[neighbor_id] = 1; });
                    has_marked = true;
                }
            }
            if (!has_marked) {
                return;
            }
        }
    }

    const CsrGraph& graph_;
    const CsrGraph& inverse_graph_;
    NeighborsInTheReducedGraph neighbors_in_the_reduced_graph_;
    std::vector<uint8_t> has_changed_neighbors_;
    std::vector<uint8_t> has_neighbor_outside_its_window_;
    std::optional<NodeCountsOfChains> node_counts_of_chains_;
    std::vector<ThreadContextForPasses> context_of_each_thread_;
};

// This function returns one mark for each node, as a byte: 1 for a node that passes the test
// `can_reduce_node` of a reduction rule. `inverse_graph` holds the edges of `graph` reversed.
// `iterations` is the largest count of passes of each stage, 1 or more, or -1 to run passes until
// one marks no node. `max_node_count_of_chain` is the largest node count of a chain, 1 or more,
// or no value for no limit.
template <CanReduceNode can_reduce_node>
std::vector<uint8_t> mark_nodes_to_reduce(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                          std::optional<int32_t> max_node_count_of_chain) {
    const Windows windows{graph.size()};
    const int thread_count = count_threads_for_tasks(windows.count());
    PassesOfReductionRule<can_reduce_node> passes(graph, inverse_graph, windows, thread_count,
                                                  max_node_count_of_chain);
    run_tasks_on_threads(windows.count(), thread_count, [&](int64_t window_id, int thread_id) {
        passes.run_passes_inside_the_window(windows.first_node_id(window_id), windows.end_node_id(window_id),
                                            iterations, thread_id);
    });
    passes.run_passes_over_all_nodes(iterations);
    return std::move(passes.is_reduced);
}
