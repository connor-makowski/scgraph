#pragma once
#include <algorithm>
#include <cstdint>
#include <deque>
#include <memory>
#include <span>
#include <unordered_set>
#include <vector>
#include "csr_graph.hpp"

// NeighborsInTheReducedGraph stores the neighbors of every node in the reduced graph, while
// mark_reduced_nodes marks nodes (node_marking.hpp).
//
// WHAT IT STORES
//   node_marking.hpp defines the in-neighbors, the out-neighbors and the reduced
//   graph. The passes read the edges and not their weights. An edge from a node to itself does
//   not count.
//   - Each node has two "neighbor ids": its in_neighbor_ids and its out_neighbor_ids in the
//     reduced graph. NeighborIds stores one of them. It holds each id once. At the start its
//     ids are in ascending order, and a change puts them in any order.
//   - A mark of a node changes the neighbor ids of its neighbors. Each in-neighbor loses the
//     node from its out_neighbor_ids and gets the out_neighbor_ids of the node. Each
//     out-neighbor loses it from its in_neighbor_ids and gets the in_neighbor_ids of the node.
//   - The neighbor ids of a kept node hold its neighbors in the reduced graph. They hold them
//     at the start, and each mark keeps them so: a route from an in-neighbor through the
//     marked node goes on to an out-neighbor of the node.
//
// HOW THE NEIGHBOR IDS ARE STORED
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
//   - Each thread has a ThreadContextForNeighborsInTheReducedGraph: the memory for neighbor
//     ids that only this thread writes. It holds the moved slots and the hash sets that the
//     thread made.
//   Example: in the line 0-1-2, with edges both ways, the slots at the start are
//   [1 | 1 | 0, 2 | 0, 2 | 1 | 1]. They hold, in this order, the in_neighbor_ids and the
//   out_neighbor_ids of nodes 0, 1 and 2.
//
// WHY THE SHORT SLOTS
//   A search of 16 slots reads one cache line of 64 bytes, without a branch that depends on
//   the ids. A hash set reads fewer ids for more neighbors.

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
    int64_t count_common_ids_with(const NeighborIds& other) const {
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

    // This function calls `should_continue(id)` for each id, in no fixed order. It stops and
    // returns false at the first call that returns false, and returns true otherwise.
    template <typename ShouldContinue>
    bool for_each_id_while(ShouldContinue&& should_continue) const {
        if (is_hash_set()) {
            for (const int32_t id : *hash_set) {
                if (!should_continue(id)) {
                    return false;
                }
            }
        } else {
            for (int32_t k = 0; k < count; ++k) {
                if (!should_continue(first_slot[k])) {
                    return false;
                }
            }
        }
        return true;
    }

    // This function writes the ids to `destination`, which has room for `count` ids.
    void copy_ids_to(int32_t* destination) const {
        if (is_hash_set()) {
            std::copy(hash_set->begin(), hash_set->end(), destination);
        } else {
            std::copy_n(first_slot, count, destination);
        }
    }
};

// ThreadContextForNeighborsInTheReducedGraph holds the memory for neighbor ids that the marks of
// one thread write.
struct ThreadContextForNeighborsInTheReducedGraph {
    // These blocks hold the slots of the NeighborIds that this thread moved.
    std::vector<std::unique_ptr<int32_t[]>> blocks_for_moved_slots;
    int32_t* first_free_slot = nullptr;
    int64_t free_slot_count = 0;
    // These are the hash sets that this thread made. A deque keeps each one at its address when
    // it gets more.
    std::deque<std::unordered_set<int32_t>> hash_sets;
    // These are the ids of a marked node that is a hash set. Its mark reads them while it changes
    // the neighbor ids of other nodes.
    std::vector<int32_t> in_neighbor_ids_of_the_marked_node, out_neighbor_ids_of_the_marked_node;

    // This function returns `slot_count` free slots.
    int32_t* take_slots(int32_t slot_count) {
        if (free_slot_count < slot_count) {
            const int64_t block_slot_count = std::max<int64_t>(slot_count, SLOT_COUNT_OF_BLOCK);
            blocks_for_moved_slots.push_back(std::make_unique<int32_t[]>(block_slot_count));
            first_free_slot = blocks_for_moved_slots.back().get();
            free_slot_count = block_slot_count;
        }
        int32_t* const slots = first_free_slot;
        first_free_slot += slot_count;
        free_slot_count -= slot_count;
        return slots;
    }
};

// NeighborsInTheReducedGraph holds the in_neighbor_ids and the out_neighbor_ids of every node in
// the reduced graph.
class NeighborsInTheReducedGraph {
public:
    // The constructor makes room for the neighbor ids. write_neighbor_ids_of_nodes then writes
    // them.
    NeighborsInTheReducedGraph(const CsrGraph& graph, const CsrGraph& inverse_graph)
        : graph_(graph),
          inverse_graph_(inverse_graph),
          slots_(static_cast<size_t>(graph.edges() + inverse_graph.edges())),
          neighbor_ids_(2 * static_cast<size_t>(graph.size())) {}

    // This function writes the neighbor ids of the nodes from `first_node_id` to `end_node_id`, the
    // first node id after the range. Several threads can write ranges that do not overlap.
    void write_neighbor_ids_of_nodes(int32_t first_node_id, int32_t end_node_id) {
        const auto node_first_edge_ids = graph_.all_node_first_edge_ids();
        const auto inverse_node_first_edge_ids = inverse_graph_.all_node_first_edge_ids();
        for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
            // The slots of a node start after the edges of the nodes before it, in both graphs.
            int32_t* const first_slot = slots_.data() + static_cast<size_t>(node_first_edge_ids[node_id]) +
                                        static_cast<size_t>(inverse_node_first_edge_ids[node_id]);
            int32_t* const next_slot = write_ids(inverse_graph_, node_id, first_slot, in_neighbor_ids(node_id));
            write_ids(graph_, node_id, next_slot, out_neighbor_ids(node_id));
        }
    }

    const NeighborIds& in_neighbor_ids_of(int32_t node_id) const { return neighbor_ids_[2 * static_cast<size_t>(node_id)]; }
    const NeighborIds& out_neighbor_ids_of(int32_t node_id) const {
        return neighbor_ids_[2 * static_cast<size_t>(node_id) + 1];
    }

    // This function changes the neighbor ids of the neighbors of `marked_node_id`, as WHAT IT
    // STORES says. It calls `on_changed_neighbors` for each neighbor of the node. The neighbor ids
    // of the marked node do not change during the call, because a node is never its own neighbor.
    template <typename OnChangedNeighbors>
    void replace_marked_node_by_its_neighbors(int32_t marked_node_id,
                                              ThreadContextForNeighborsInTheReducedGraph& context,
                                              OnChangedNeighbors on_changed_neighbors) {
        const std::span<const int32_t> in_ids =
            list_ids(in_neighbor_ids(marked_node_id), context.in_neighbor_ids_of_the_marked_node);
        const std::span<const int32_t> out_ids =
            list_ids(out_neighbor_ids(marked_node_id), context.out_neighbor_ids_of_the_marked_node);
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
            // The ids are not in strictly ascending order, so the row may hold one node twice.
            // The sort puts equal ids side by side, and std::unique keeps one of them.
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
                                                   ThreadContextForNeighborsInTheReducedGraph& context) {
        // A search of the slots for each added id would take a time in proportion to the square
        // of their count.
        if (neighbor_ids.is_long() || added_ids.size() > static_cast<size_t>(SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT)) {
            replace_marked_node_in_hash_set(neighbor_ids, marked_node_id, added_ids, owner_id, context);
            return;
        }
        // `marked_node_id` is in the slots, because an edge is in the neighbor ids of its two ends.
        // The loop finds the slot of `marked_node_id`. The loop keeps a pointer to the slot, which
        // was measured faster than its index.
        int32_t* marked_slot = neighbor_ids.first_slot;
        for (int32_t k = 0; k < neighbor_ids.count; ++k) {
            marked_slot = neighbor_ids.first_slot[k] == marked_node_id ? neighbor_ids.first_slot + k : marked_slot;
        }
        // The id of the last slot moves into the slot of `marked_node_id`, and the count goes down
        // by one.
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
                                                ThreadContextForNeighborsInTheReducedGraph& context) {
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

    const CsrGraph& graph_;
    const CsrGraph& inverse_graph_;
    // These are the slots at the start. The array never grows, so the slots stay in place.
    std::vector<int32_t> slots_;
    // The in_neighbor_ids of a node are neighbor_ids_[2 * node_id], and its out_neighbor_ids are
    // neighbor_ids_[2 * node_id + 1].
    std::vector<NeighborIds> neighbor_ids_;
};
