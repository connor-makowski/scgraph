#pragma once
#include <algorithm>
#include <bit>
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
//   - The neighbor ids of a kept node hold its neighbors in the reduced graph. This is true at
//     the start, and each mark keeps it true. After a mark, the reduced graph joins each
//     in-neighbor of the marked node to each out-neighbor of the node.
//
// HOW THE NEIGHBOR IDS ARE STORED
//   - A NeighborIds keeps its ids in "slots", which are consecutive int32 values. The
//     "capacity" of a NeighborIds is the count of its slots. At the start, the slots of all the
//     nodes are in one array, and the two NeighborIds of a node are side by side. So the test
//     of a node reads one part of the memory, and the start makes no allocation for each node.
//     Example: in the line 0-1-2, with edges both ways, the slots at the start are
//     [1 | 1 | 0, 2 | 0, 2 | 1 | 1]. They hold, in this order, the in_neighbor_ids and the
//     out_neighbor_ids of nodes 0, 1 and 2.
//   - A NeighborIds that needs more room than its capacity moves to new slots, with twice the
//     room, or more when it gets more ids at once.
//   - A "short list" is a NeighborIds with a capacity of SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT
//     slots or fewer. A "long list" has a larger capacity.
//   - A long list gets a "table" at its first change. The capacity of the list becomes a power
//     of two, and the table follows its slots in the same memory, with twice as many entries.
//     An entry holds the id of a slot, or -1 when it is empty. The id of a slot is its position
//     in the slots. The table finds the slot of a node id without a read of every slot.
//   - The "first entry" of a node id is the entry where the search of the id starts. A product
//     with a large odd constant spreads the node ids over the table (first_table_entry). The
//     search of an id reads the entries from its first entry, one after the other, up to the
//     id or up to an empty entry. At most half of the entries are full, so the search finds an
//     empty entry.
//     Example: a long list of capacity 32 has a table of 64 entries. The first entries of the
//     node ids 9 and 68 are 5, and the first entry of 58 is 6. The list [9, 68, 58] has its
//     slot ids 0, 1 and 2 in the entries 5, 6 and 7. The search of 58 reads the entries 6 and 7.
//   - mark_reduced_nodes runs on several threads. Each thread has a
//     ThreadContextForNeighborsInTheReducedGraph, which holds the memory that only this thread
//     writes. This memory holds the slots and the tables that the thread moved, and a set of
//     node ids for the count of missing edges of the second level (StampedNodeIdSet).
//
// HOW A CHANGE GOES
//   A change of a NeighborIds removes the marked node and adds the neighbor ids of the marked
//   node. The owner of a NeighborIds is the node whose neighbors it holds. A change does not add
//   the owner, and does not add an id that the NeighborIds already holds.
//   - A change of a short list searches its slots for each added id. A short list that needs
//     more than SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT slots becomes a long list.
//   - A change of a long list, or a change that adds more than SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT
//     ids to a short list, uses the table.
//   - A removal empties the entry of the node. The entries after it, up to an empty entry, move
//     back when their first entry allows it. Then no search stops too early at the emptied
//     entry. The id of the last slot moves into the free slot, and its entry gets the new slot
//     id.
//   - An addition writes the node id after the last slot, and its slot id in the first empty
//     entry from the first entry of the node.
//   Example: the list [9, 68, 58] of the table example loses the node 9. The entry 5 becomes
//   empty. The entry 6 holds 68, whose first entry is 5, so it moves to the entry 5. The entry
//   7 holds 58, whose first entry is 6, so it moves to the entry 6. The entry 7 becomes empty.
//   Then 58, in the last slot, moves into the slot 0, and the entry 6 gets the slot id 0. The
//   list is [58, 68], with the entry 5 for 68 and the entry 6 for 58.
//
// WHY THE RESULT IS RIGHT
//   - A change keeps each id once, and gives the same ids in any order of the slots. The tests
//     read the count of the ids and which ids a list holds, never their order
//     (node_marking.hpp, WHY THE RESULT IS RIGHT).
//   - After a removal, each id in the table is still found from its first entry. An entry
//     moves back only to an entry between its first entry and its old entry. So the search of
//     its id still reads no empty entry before it.
//
// WHY THE SHORT LISTS AND THE TABLES
//   - A search of 16 slots reads one cache line of 64 bytes, without a branch that depends on
//     the ids. So a short list needs no table.
//   - With the table, a removal or a test of an id in a long list takes a time that does not
//     grow with the list. A read of every id of the list still reads slots side by side, as
//     the count of the second level does (reduction_rules.hpp).
//   - The table takes two int32 entries for each slot. So a long list takes 12 bytes for each
//     slot of its capacity: 4 bytes for the slot and 8 bytes for the table.

// SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT is the largest capacity of a short list.
inline constexpr int32_t SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT = 16;
// SLOT_COUNT_OF_BLOCK is the slot count of one block of moved slots of a thread. One block holds
// 4,096 moves to 16 slots, so a thread allocates a block seldom.
inline constexpr int64_t SLOT_COUNT_OF_BLOCK = 1 << 16;

// NeighborIds stores the in_neighbor_ids or the out_neighbor_ids of one node.
struct NeighborIds {
    int32_t* first_slot;
    int32_t count;
    // The capacity is the count of the slots of a list without a table. It is minus the count of
    // the slots of a list with a table.
    int32_t capacity;

    int32_t slot_count() const { return capacity < 0 ? -capacity : capacity; }
    bool has_table() const { return capacity < 0; }
    bool is_long() const { return slot_count() > SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT; }
    int32_t* table() const { return first_slot + slot_count(); }
    uint32_t table_mask() const { return 2u * static_cast<uint32_t>(slot_count()) - 1u; }

    // This function returns the first entry of `node_id` in a table with the mask `mask`.
    static uint32_t first_table_entry(int32_t node_id, uint32_t mask) {
        return static_cast<uint32_t>((uint64_t{static_cast<uint32_t>(node_id)} * 0x9E3779B97F4A7C15ull) >> 32) & mask;
    }

    // This function returns the slot id of `node_id` in a list with a table, or -1.
    int32_t find_slot_id(int32_t node_id) const {
        const int32_t* const entries = table();
        const uint32_t mask = table_mask();
        for (uint32_t entry = first_table_entry(node_id, mask);; entry = (entry + 1) & mask) {
            const int32_t slot_id = entries[entry];
            if (slot_id < 0 || first_slot[slot_id] == node_id) {
                return slot_id;
            }
        }
    }

    // This function returns 1 when the ids hold `id`, and 0 when they do not.
    int64_t count_id(int32_t id) const {
        if (has_table()) {
            return find_slot_id(id) >= 0;
        }
        // A list without a table is a short list, or a long list that has not changed yet. The
        // loop has no early exit, because a branch that depends on the ids takes more time than
        // the few slots of a short list.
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
};

// StampedNodeIdSet holds a set of node ids, and a caller empties it in a constant time.
// The set stores one stamp for each node id. A stamp is a positive number, and 0 means that no
// call wrote the id. Each call of clear takes a new stamp, one more than the stamp before it.
// add_id writes the stamp at a node id. The set holds the node ids with the current stamp.
// An older stamp is never equal to the new stamp, so clear needs no reset of the array.
// has_no_more_extra_edges_than in reduction_rules.hpp fills a set with the out-neighbors of the
// node that it tests.
// Example: the set held the ids 1 and 3 with the stamp 6. clear takes the stamp 7, and
// add_id writes it at the ids 2, 4 and 5. For the node ids 0 to 6, the array then holds
// [0, 6, 7, 6, 7, 7, 0]. The ids 2, 4 and 5 hold 7, so has_id is true for them. The ids 1 and
// 3 hold 6, so has_id is false for them.
// A page is the block of memory that the operating system gives at one time. std::calloc fills
// the array with zeros. The system gives each page of the array at its first write.
class StampedNodeIdSet {
public:
    // This function empties the set. The set can then hold the node ids from 0 to
    // `node_count` - 1. A set serves one graph, so the array is allocated at the first call.
    // When the 32-bit stamp comes back to 0, every stamp is reset. StampedNodeStates in
    // graph.cpp follows the same rule.
    void clear(int32_t node_count) {
        if (!stamp_of_each_node_) {
            stamp_of_each_node_.reset(static_cast<uint32_t*>(std::calloc(node_count, sizeof(uint32_t))));
            if (!stamp_of_each_node_) {
                throw std::bad_alloc();
            }
        }
        ++current_stamp_;
        if (current_stamp_ == 0) {
            std::memset(stamp_of_each_node_.get(), 0, sizeof(uint32_t) * static_cast<size_t>(node_count));
            current_stamp_ = 1;
        }
    }
    void add_id(int32_t node_id) { stamp_of_each_node_[node_id] = current_stamp_; }
    bool has_id(int32_t node_id) const { return stamp_of_each_node_[node_id] == current_stamp_; }

private:
    std::unique_ptr<uint32_t[], decltype(&std::free)> stamp_of_each_node_{nullptr, &std::free};
    // current_stamp_ is the stamp of the last call of clear. The set never uses the stamp 0.
    uint32_t current_stamp_ = 0;
};

// ThreadContextForNeighborsInTheReducedGraph holds the memory for neighbor ids that the marks of
// one thread write.
struct ThreadContextForNeighborsInTheReducedGraph {
    // These blocks hold the slots and the tables of the NeighborIds that this thread moved.
    std::vector<std::unique_ptr<int32_t[]>> blocks_for_moved_slots;
    int32_t* first_free_slot = nullptr;
    int64_t free_slot_count = 0;
    // node_id_set is the set of node ids of the count of missing edges of the second level
    // (has_no_more_extra_edges_than in reduction_rules.hpp).
    StampedNodeIdSet node_id_set;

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
    // more. A long list gets its table there.
    static void make_room(NeighborIds& neighbor_ids, int64_t id_count,
                          ThreadContextForNeighborsInTheReducedGraph& context) {
        int64_t capacity = std::max<int64_t>({4, 2 * int64_t{neighbor_ids.slot_count()}, id_count});
        const bool is_long = capacity > SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT;
        capacity = is_long ? static_cast<int64_t>(std::bit_ceil(static_cast<uint64_t>(capacity))) : capacity;
        int32_t* const first_slot = context.take_slots(static_cast<int32_t>(is_long ? 3 * capacity : capacity));
        std::copy_n(neighbor_ids.first_slot, neighbor_ids.count, first_slot);
        neighbor_ids.first_slot = first_slot;
        neighbor_ids.capacity = static_cast<int32_t>(is_long ? -capacity : capacity);
        if (!is_long) {
            return;
        }
        std::fill_n(neighbor_ids.table(), 2 * capacity, -1);
        for (int32_t slot_id = 0; slot_id < neighbor_ids.count; ++slot_id) {
            add_to_table(neighbor_ids, slot_id);
        }
    }

    // This function writes the slot id `slot_id` into the first empty entry of the table, from
    // the first entry of the id of the slot.
    static void add_to_table(NeighborIds& neighbor_ids, int32_t slot_id) {
        int32_t* const entries = neighbor_ids.table();
        const uint32_t mask = neighbor_ids.table_mask();
        uint32_t entry = NeighborIds::first_table_entry(neighbor_ids.first_slot[slot_id], mask);
        while (entries[entry] >= 0) {
            entry = (entry + 1) & mask;
        }
        entries[entry] = slot_id;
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
            if (neighbor_ids.count == neighbor_ids.slot_count()) {
                make_room(neighbor_ids, neighbor_ids.count + 1, context);
            }
            neighbor_ids.first_slot[neighbor_ids.count] = id;
            // A short list that needs more than 16 slots gets its table in make_room.
            if (neighbor_ids.has_table()) {
                add_to_table(neighbor_ids, neighbor_ids.count);
            }
            ++neighbor_ids.count;
        }
    }

    // This function does the same as replace_marked_node with the table of the list (HOW A
    // CHANGE GOES).
    void replace_marked_node_in_long_list(NeighborIds& neighbor_ids, int32_t marked_node_id,
                                          std::span<const int32_t> added_ids, int32_t owner_id,
                                          ThreadContextForNeighborsInTheReducedGraph& context) {
        if (!neighbor_ids.has_table()) {
            make_room(neighbor_ids, std::max(neighbor_ids.count, SHORT_NEIGHBOR_IDS_MAX_SLOT_COUNT + 1), context);
        }
        remove_with_table(neighbor_ids, marked_node_id);
        for (const int32_t id : added_ids) {
            if (id == owner_id || neighbor_ids.find_slot_id(id) >= 0) {
                continue;
            }
            if (neighbor_ids.count == neighbor_ids.slot_count()) {
                make_room(neighbor_ids, int64_t{neighbor_ids.count} + 1, context);
            }
            neighbor_ids.first_slot[neighbor_ids.count] = id;
            add_to_table(neighbor_ids, neighbor_ids.count++);
        }
    }

    // This function removes `marked_node_id` from a list with a table (HOW A CHANGE GOES).
    static void remove_with_table(NeighborIds& neighbor_ids, int32_t marked_node_id) {
        int32_t* const entries = neighbor_ids.table();
        int32_t* const slots = neighbor_ids.first_slot;
        const uint32_t mask = neighbor_ids.table_mask();
        uint32_t empty_entry = NeighborIds::first_table_entry(marked_node_id, mask);
        while (slots[entries[empty_entry]] != marked_node_id) {
            empty_entry = (empty_entry + 1) & mask;
        }
        const int32_t slot_id = entries[empty_entry];
        // An entry moves to the empty entry unless its first entry comes after the empty entry,
        // up to the entry itself.
        for (uint32_t entry = (empty_entry + 1) & mask; entries[entry] >= 0; entry = (entry + 1) & mask) {
            const uint32_t first_entry = NeighborIds::first_table_entry(slots[entries[entry]], mask);
            if (((entry - first_entry) & mask) >= ((entry - empty_entry) & mask)) {
                entries[empty_entry] = entries[entry];
                empty_entry = entry;
            }
        }
        entries[empty_entry] = -1;
        const int32_t last_slot_id = --neighbor_ids.count;
        if (slot_id != last_slot_id) {
            const int32_t moved_id = slots[last_slot_id];
            slots[slot_id] = moved_id;
            uint32_t entry = NeighborIds::first_table_entry(moved_id, mask);
            while (entries[entry] != last_slot_id) {
                entry = (entry + 1) & mask;
            }
            entries[entry] = slot_id;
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
