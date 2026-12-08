#pragma once
#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <new>
#include <span>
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
//   - A NeighborIds keeps its ids in "slots": consecutive int32 values, with room for
//     `capacity` ids. At the start, the slots of all the nodes are in one array, and the two
//     NeighborIds of a node are side by side. So the test of a node reads one part of the
//     memory, and the start makes no allocation for each node.
//     Example: in the line 0-1-2, with edges both ways, the slots at the start are
//     [1 | 1 | 0, 2 | 0, 2 | 1 | 1]. They hold, in this order, the in_neighbor_ids and the
//     out_neighbor_ids of nodes 0, 1 and 2.
//   - A NeighborIds that needs more room than its capacity moves to new slots, with twice the
//     room, or more when it gets more ids at once.
//   - A "short list" is a NeighborIds with a capacity of SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT
//     slots or fewer. A "long list" has a larger capacity.
//   - Each thread has a ThreadContextForNeighborsInTheReducedGraph: the memory that only this
//     thread writes. It holds the slots that the thread moved, and the stamps of the thread.
//   - A "stamp" is the number of the change, or of the count, that last read a node id. Each
//     thread has one stamp for each node, in stamp_of_each_node, and the number of its current
//     change or count, current_stamp. To give a list the stamp, the thread writes
//     current_stamp for each id of the list. Then "is the id x in the list?" is one read:
//     stamp_of_each_node[x] == current_stamp. graph.cpp gives the word "stamp" the same meaning
//     for the states of a search.
//     The stamps take 4 bytes for each node: 2.3 MB for the 572,009 nodes of
//     world_highways_and_marnet, and 18.3 MB for 8 threads. A thread allocates its stamps with
//     std::calloc at its first change of a long list or its first count. The system gives such
//     memory at the first write to each page, and a thread writes only the stamps of the nodes
//     that it reads. So a thread of stage 1 (node_marking.hpp) uses the pages of its window only.
//
// HOW A CHANGE GOES
//   A change of a NeighborIds removes the marked node and adds the neighbor ids of the marked
//   node, without the owner of the NeighborIds and without an id that is already there.
//   - A change of a short list searches its slots for each added id.
//   - A change of a long list takes a new stamp, gives this stamp to each id of the list and to
//     the owner, and adds each added id that does not have the stamp. Each added id then gets
//     the stamp, so a node that is twice in the added ids is added once.
//   Example: node 9 has the out_neighbor_ids [4, 7, 2] in a long list (a long list has more
//   than 16 ids, but the rule does not depend on the count). Node 7 is marked, and its
//   out_neighbor_ids are [2, 5, 9]. The change removes 7: [4, 2]. It takes the stamp 12, and
//   writes 12 for the nodes 4, 2 and 9. Of the added ids, 2 and 9 have the stamp 12, and 5 does
//   not. So the list becomes [4, 2, 5].
//
// WHY THE RESULT IS RIGHT
//   A change keeps each id once, and gives the same ids in any order of the slots. The tests
//   read the count of the ids and which ids a list holds, never their order
//   (node_marking.hpp, WHY THE RESULT IS RIGHT).
//
// WHY THE SHORT LISTS AND THE STAMPS
//   - A search of 16 slots reads one cache line of 64 bytes, without a branch that depends on
//     the ids. So a short list needs no stamp.
//   - A search of a long list would read all its slots for each added id. The stamps read each
//     slot once, and each added id once.
//   - A hash set would also find an id in a constant time. But one search in a hash set of
//     the standard library reads two places of the memory, which took 17 to 21 ns on
//     world_highways_and_marnet. A stamp is one read in an array. The count of the next level
//     (reduction_rules.hpp) also reads each list of slots in order, which is faster than the
//     items of a hash set. The tests of the next level made 88 million searches of an id on
//     this network: with hash sets, its marks took 2.5 s, and with the stamps 0.4 s.

// SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT is the largest capacity of a short list.
inline constexpr int32_t SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT = 16;
// SLOT_COUNT_OF_BLOCK is the slot count of one block of moved slots of a thread. One block holds
// 4,096 moves to 16 slots, so a thread allocates a block seldom.
inline constexpr int64_t SLOT_COUNT_OF_BLOCK = 1 << 16;

// NeighborIds stores the in_neighbor_ids or the out_neighbor_ids of one node.
struct NeighborIds {
    int32_t* first_slot;
    int32_t count;
    // This is the count of the slots.
    int32_t capacity;

    bool is_long() const { return capacity > SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT; }

    // This function returns 1 when the ids hold `id`, and 0 when they do not.
    int64_t count_id(int32_t id) const {
        // The loop has no early exit, because the slots of a short list are few and a branch that
        // depends on the ids takes more time than the slots left.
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
        for (int32_t k = 0; k < read.count; ++k) {
            common_count += searched.count_id(read.first_slot[k]);
        }
        return common_count;
    }

    std::span<const int32_t> ids() const { return {first_slot, static_cast<size_t>(count)}; }

    // This function writes the ids to `destination`, which has room for `count` ids.
    void copy_ids_to(int32_t* destination) const { std::copy_n(first_slot, count, destination); }
};

// FreeStamps gives the stamps of a thread back to std::free, because std::calloc allocated them.
struct FreeStamps {
    void operator()(uint32_t* stamps) const { std::free(stamps); }
};

// ThreadContextForNeighborsInTheReducedGraph holds the memory for neighbor ids that the marks of
// one thread write, and the stamps of the thread.
struct ThreadContextForNeighborsInTheReducedGraph {
    // These blocks hold the slots of the NeighborIds that this thread moved.
    std::vector<std::unique_ptr<int32_t[]>> blocks_for_moved_slots;
    int32_t* first_free_slot = nullptr;
    int64_t free_slot_count = 0;
    // The stamp of each node id. The thread never uses the stamp 0, so a new stamp of a node
    // matches no change.
    std::unique_ptr<uint32_t[], FreeStamps> stamp_of_each_node;
    int32_t stamp_count = 0;
    uint32_t current_stamp = 0;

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

    // This function returns the stamps of `node_count` nodes or more, after it takes a new
    // stamp in current_stamp. When the 32-bit stamp comes back to 0, every stamp is reset, so an
    // old stamp cannot match. StampedNodeStates in graph.cpp follows the same rule.
    uint32_t* take_new_stamp(int32_t node_count) {
        if (stamp_count < node_count) {
            stamp_of_each_node.reset(static_cast<uint32_t*>(std::calloc(node_count, sizeof(uint32_t))));
            if (!stamp_of_each_node) {
                throw std::bad_alloc();
            }
            stamp_count = node_count;
            current_stamp = 0;
        }
        ++current_stamp;
        if (current_stamp == 0) {
            std::memset(stamp_of_each_node.get(), 0, sizeof(uint32_t) * static_cast<size_t>(stamp_count));
            current_stamp = 1;
        }
        return stamp_of_each_node.get();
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

    int32_t node_count() const { return static_cast<int32_t>(neighbor_ids_.size() / 2); }
    const NeighborIds& in_neighbor_ids_of(int32_t node_id) const { return neighbor_ids_[2 * static_cast<size_t>(node_id)]; }
    const NeighborIds& out_neighbor_ids_of(int32_t node_id) const {
        return neighbor_ids_[2 * static_cast<size_t>(node_id) + 1];
    }

    // This function changes the neighbor ids of the neighbors of `marked_node_id`, as WHAT IT
    // STORES says. It calls `on_changed_neighbors` for each neighbor of the node. The neighbor ids
    // of the marked node do not change during the call, because a node is never its own neighbor.
    // So the slots of the marked node stay in place, and the call reads them in place.
    template <typename OnChangedNeighbors>
    void replace_marked_node_by_its_neighbors(int32_t marked_node_id,
                                              ThreadContextForNeighborsInTheReducedGraph& context,
                                              OnChangedNeighbors on_changed_neighbors) {
        const std::span<const int32_t> in_ids = in_neighbor_ids(marked_node_id).ids();
        const std::span<const int32_t> out_ids = out_neighbor_ids(marked_node_id).ids();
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

    // This function moves the ids to new slots of the thread, with room for `id_count` ids or
    // more.
    static void make_room(NeighborIds& neighbor_ids, int64_t id_count,
                          ThreadContextForNeighborsInTheReducedGraph& context) {
        const int64_t capacity = std::max<int64_t>({4, 2 * int64_t{neighbor_ids.capacity}, id_count});
        int32_t* const first_slot = context.take_slots(static_cast<int32_t>(capacity));
        std::copy_n(neighbor_ids.first_slot, neighbor_ids.count, first_slot);
        neighbor_ids.first_slot = first_slot;
        neighbor_ids.capacity = static_cast<int32_t>(capacity);
    }

    // The NeighborIds loses `marked_node_id` and gets each id of `added_ids` but `owner_id`, the
    // node that owns the NeighborIds.
    SCGRAPH_INLINE void replace_marked_node(NeighborIds& neighbor_ids, int32_t marked_node_id,
                                            std::span<const int32_t> added_ids, int32_t owner_id,
                                            ThreadContextForNeighborsInTheReducedGraph& context) {
        // A search of the slots for each added id would take a time in proportion to the square
        // of their count.
        if (neighbor_ids.is_long() || added_ids.size() > static_cast<size_t>(SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT)) {
            replace_marked_node_in_long_list(neighbor_ids, marked_node_id, added_ids, owner_id, context);
            return;
        }
        remove_marked_node(neighbor_ids, marked_node_id);
        for (const int32_t id : added_ids) {
            if (id == owner_id || neighbor_ids.has_id(id)) {
                continue;
            }
            if (neighbor_ids.count == neighbor_ids.capacity) {
                make_room(neighbor_ids, neighbor_ids.count + 1, context);
            }
            neighbor_ids.first_slot[neighbor_ids.count++] = id;
        }
    }

    // This function does the same as replace_marked_node, for a long list, with the stamps of
    // the thread (HOW A CHANGE GOES).
    void replace_marked_node_in_long_list(NeighborIds& neighbor_ids, int32_t marked_node_id,
                                          std::span<const int32_t> added_ids, int32_t owner_id,
                                          ThreadContextForNeighborsInTheReducedGraph& context) {
        remove_marked_node(neighbor_ids, marked_node_id);
        uint32_t* const stamp_of_each_node = context.take_new_stamp(node_count());
        const uint32_t stamp = context.current_stamp;
        for (const int32_t id : neighbor_ids.ids()) {
            stamp_of_each_node[id] = stamp;
        }
        stamp_of_each_node[owner_id] = stamp;
        // The room for every added id is made once, before the ids are added.
        const int64_t largest_count = int64_t{neighbor_ids.count} + static_cast<int64_t>(added_ids.size());
        if (largest_count > neighbor_ids.capacity) {
            make_room(neighbor_ids, largest_count, context);
        }
        for (const int32_t id : added_ids) {
            if (stamp_of_each_node[id] != stamp) {
                stamp_of_each_node[id] = stamp;
                neighbor_ids.first_slot[neighbor_ids.count++] = id;
            }
        }
    }

    // The id of the last slot moves into the slot of `marked_node_id`, and the count goes down by
    // one. `marked_node_id` is in the slots, because an edge is in the neighbor ids of its two
    // ends.
    static SCGRAPH_INLINE void remove_marked_node(NeighborIds& neighbor_ids, int32_t marked_node_id) {
        // The loop keeps a pointer to the slot, which was measured faster than its index.
        int32_t* marked_slot = neighbor_ids.first_slot;
        for (int32_t k = 0; k < neighbor_ids.count; ++k) {
            marked_slot = neighbor_ids.first_slot[k] == marked_node_id ? neighbor_ids.first_slot + k : marked_slot;
        }
        *marked_slot = neighbor_ids.first_slot[--neighbor_ids.count];
    }

    const CsrGraph& graph_;
    const CsrGraph& inverse_graph_;
    // These are the slots at the start. The array never grows, so the slots stay in place.
    std::vector<int32_t> slots_;
    // The in_neighbor_ids of a node are neighbor_ids_[2 * node_id], and its out_neighbor_ids are
    // neighbor_ids_[2 * node_id + 1].
    std::vector<NeighborIds> neighbor_ids_;
};
