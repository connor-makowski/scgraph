#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <optional>
#include <span>
#include <stdexcept>
#include <unordered_set>
#include "node_counts_of_chains.hpp"
#include "star_triangle_graph_reducer.hpp"

namespace {

// The in_ids and the out_ids of every node (see the header).
//
// A short set is stored in `slots_`, one array for all these sets, so that a run makes no
// allocation for such a set. A slot holds one node id, and the id of a slot is its position
// in the array. A set has `capacity` slots in a row from `first_slot_id`, and its ids are
// in the first `count` of them, in any order. A search of the set reads these slots one by
// one. The two sets of a node are side by side in the array at the start, and their two
// records are side by side too: the test of a node then reads one part of the memory.
//
// A long set is a hash set. A search, an addition and a removal then take a constant time,
// so a node with very many neighbors costs a time in proportion to their count. A set
// becomes a hash set when it loses a reduced node and its slots have room for more than
// 16 ids, or when it gets more than 16 ids in one call. It stays a hash set. So a change
// of a set in the array searches 32 slots at most for each id.
class NeighborSets {
    // A short set has this count of slots at most. A set with more slots is a long set
    static constexpr uint32_t SHORT_SET_MAX_SLOT_COUNT = 16;

    struct SetRecord {
        // For a set that is stored in slots_, the id of its first slot. For a hash set, the
        // id of the set in hash_sets_: hash_set_id() reads it
        uint32_t first_slot_id;
        int32_t count;
        // The count of the slots of the set, or -1 for a hash set
        int32_t capacity;

        bool is_hash_set() const { return capacity < 0; }
        uint32_t hash_set_id() const { return first_slot_id; }
        void become_hash_set(uint32_t hash_set_id) {
            first_slot_id = hash_set_id;
            capacity = -1;
        }
        // True for a hash set, and for a set that becomes one at its next change. One
        // comparison answers both: as an unsigned number, -1 is above every capacity
        bool is_long() const { return static_cast<uint32_t>(capacity) > SHORT_SET_MAX_SLOT_COUNT; }
    };
    std::vector<int32_t> slots_;
    std::vector<std::unordered_set<int32_t>> hash_sets_;
    // The in_ids of a node are records_[2 * node_id], and its out_ids are
    // records_[2 * node_id + 1]
    std::vector<SetRecord> records_;

    // The ids of one set, for a loop that changes other sets: `count` slots of slots_ from
    // `first_slot_id`. The loop reads each id by the id of its slot, because a set that
    // grows can move the array
    struct IdList {
        size_t first_slot_id;
        int32_t count;
    };

    // The ids of a hash set are first copied to new slots at the end of the array
    IdList list_ids(const SetRecord& record) {
        if (!record.is_hash_set()) {
            return {record.first_slot_id, record.count};
        }
        const std::unordered_set<int32_t>& hash_set = hash_sets_[record.hash_set_id()];
        const size_t first_slot_id = slots_.size();
        slots_.insert(slots_.end(), hash_set.begin(), hash_set.end());
        return {first_slot_id, record.count};
    }

    uint32_t add_hash_set(const int32_t* set_ids, int32_t count) {
        hash_sets_.emplace_back(set_ids, set_ids + count);
        return static_cast<uint32_t>(hash_sets_.size() - 1);
    }

    // Writes one set of `node_id` to the slots from `first_slot_id`: the nodes of its row
    // of `graph`, without the node itself and without a node twice. Returns the id of the
    // first slot after the set
    size_t write_set(const CsrGraph& graph, int node_id, size_t first_slot_id, SetRecord& record) {
        const std::span<const int32_t> first_edge_ids = graph.all_node_first_edge_ids();
        const int32_t* row = graph.all_edge_destination_node_ids().data() + first_edge_ids[node_id];
        const int32_t row_size = first_edge_ids[node_id + 1] - first_edge_ids[node_id];
        int32_t* set_ids = slots_.data() + first_slot_id;
        int32_t count = 0;
        bool is_ascending = true;
        for (int32_t k = 0; k < row_size; ++k) {
            const int32_t neighbor_id = row[k];
            if (neighbor_id != node_id) {
                is_ascending &= count == 0 || set_ids[count - 1] < neighbor_id;
                set_ids[count++] = neighbor_id;
            }
        }
        if (!is_ascending) {
            // The row can hold a node twice: only a sorted row shows it at a low cost
            std::sort(set_ids, set_ids + count);
            count = static_cast<int32_t>(std::unique(set_ids, set_ids + count) - set_ids);
        }
        record = {static_cast<uint32_t>(first_slot_id), count, count};
        return first_slot_id + count;
    }

    // Counts the ids of `count` slots that are `id`: 0 or 1. The loop has no early exit,
    // because the slots are few and a branch that depends on the ids costs more than the
    // slots left
    static int32_t count_id(const int32_t* set_ids, int32_t count, int32_t id) {
        int32_t found = 0;
        for (int32_t k = 0; k < count; ++k) {
            found += set_ids[k] == id;
        }
        return found;
    }

    bool has_id(const SetRecord& record, int32_t id) const {
        if (record.is_hash_set()) {
            return hash_sets_[record.hash_set_id()].contains(id);
        }
        return count_id(slots_.data() + record.first_slot_id, record.count, id) != 0;
    }

    // Moves a set whose slots are full to the end of the array, with twice the slots
    void move_to_more_room(SetRecord& record) {
        const size_t new_first_slot_id = slots_.size();
        record.capacity = std::max(4, 2 * record.capacity);
        // The id of a slot is a 32-bit number, so that the record of a set stays small.
        // The two graphs hold 2^32 - 2 edges at most, so only a set that moves can pass it
        if (new_first_slot_id + record.capacity > UINT32_MAX) {
            throw std::length_error("the graph has too many edges for the star-triangle reduction rule");
        }
        slots_.resize(new_first_slot_id + record.capacity);
        std::copy_n(slots_.data() + record.first_slot_id, record.count, slots_.data() + new_first_slot_id);
        record.first_slot_id = static_cast<uint32_t>(new_first_slot_id);
    }

    // The same as replace_reduced_id, for a long set. A set that is stored in slots_
    // becomes a hash set first
    void replace_in_hash_set(SetRecord& record, int32_t reduced_id, const IdList added_ids, int32_t skipped_id) {
        if (!record.is_hash_set()) {
            record.become_hash_set(add_hash_set(slots_.data() + record.first_slot_id, record.count));
        }
        std::unordered_set<int32_t>& hash_set = hash_sets_[record.hash_set_id()];
        hash_set.erase(reduced_id);
        for (int32_t k = 0; k < added_ids.count; ++k) {
            if (slots_[added_ids.first_slot_id + k] != skipped_id) {
                hash_set.insert(slots_[added_ids.first_slot_id + k]);
            }
        }
        record.count = static_cast<int32_t>(hash_set.size());
    }

    // The set loses `reduced_id`, a node that was just marked, and gets each id of
    // `added_ids` but `skipped_id`. `added_ids` holds 16 ids at most
    SCGRAPH_INLINE void replace_reduced_id(SetRecord& record, int32_t reduced_id, const IdList added_ids,
                                           int32_t skipped_id) {
        if (record.is_long()) {
            replace_in_hash_set(record, reduced_id, added_ids, skipped_id);
            return;
        }
        // `reduced_id` is in the set: an edge is in the sets of its two ends. Its slot gets
        // the id of the last slot of the set. The loop keeps a pointer to the slot, which
        // was measured faster than its id
        int32_t* set_ids = slots_.data() + record.first_slot_id;
        int32_t* reduced_slot = set_ids;
        for (int32_t k = 0; k < record.count; ++k) {
            reduced_slot = set_ids[k] == reduced_id ? set_ids + k : reduced_slot;
        }
        *reduced_slot = set_ids[--record.count];
        for (int32_t k = 0; k < added_ids.count; ++k) {
            const int32_t id = slots_[added_ids.first_slot_id + k];
            if (id == skipped_id || count_id(slots_.data() + record.first_slot_id, record.count, id)) {
                continue;
            }
            if (record.count == record.capacity) {
                move_to_more_room(record);
            }
            slots_[record.first_slot_id + record.count++] = id;
        }
    }

public:
    NeighborSets(const CsrGraph& graph, const CsrGraph& inverse_graph) {
        const int node_count = graph.size();
        const size_t edge_count = static_cast<size_t>(graph.edges() + inverse_graph.edges());
        // Room for the sets that grow and move, so that the array itself seldom moves
        slots_.reserve(2 * edge_count);
        slots_.resize(edge_count);
        records_.resize(2 * static_cast<size_t>(node_count));
        size_t first_slot_id = 0;
        for (int node_id = 0; node_id < node_count; ++node_id) {
            first_slot_id = write_set(inverse_graph, node_id, first_slot_id, records_[2 * static_cast<size_t>(node_id)]);
            first_slot_id = write_set(graph, node_id, first_slot_id, records_[2 * static_cast<size_t>(node_id) + 1]);
        }
        slots_.resize(first_slot_id);
    }

    int64_t in_count(int node_id) const { return records_[2 * static_cast<size_t>(node_id)].count; }
    int64_t out_count(int node_id) const { return records_[2 * static_cast<size_t>(node_id) + 1].count; }

    // The count of the nodes that are in both sets of `node_id`
    int64_t count_common_ids(int node_id) {
        const SetRecord& in_record = records_[2 * static_cast<size_t>(node_id)];
        const SetRecord& out_record = records_[2 * static_cast<size_t>(node_id) + 1];
        int64_t count = 0;
        if (!in_record.is_hash_set() && !out_record.is_hash_set()) {
            for (int32_t k = 0; k < in_record.count; ++k) {
                count += count_id(slots_.data() + out_record.first_slot_id, out_record.count,
                                  slots_[in_record.first_slot_id + k]);
            }
            return count;
        }
        // Each id of the set with fewer ids is searched in the other set
        const bool has_in_fewer_ids = in_record.count <= out_record.count;
        const SetRecord& read_record = has_in_fewer_ids ? in_record : out_record;
        const SetRecord& searched_record = has_in_fewer_ids ? out_record : in_record;
        if (read_record.is_hash_set()) {
            for (const int32_t id : hash_sets_[read_record.hash_set_id()]) {
                count += has_id(searched_record, id);
            }
        } else {
            for (int32_t k = 0; k < read_record.count; ++k) {
                count += has_id(searched_record, slots_[read_record.first_slot_id + k]);
            }
        }
        return count;
    }

    // Reduces `node_id`, already marked: each node of its in_ids loses it from its out_ids
    // and gets the out_ids of the node but itself, and each node of its out_ids loses it
    // from its in_ids and gets the in_ids of the node but itself. Calls `mark_dirty` for
    // each of these nodes. The two sets of the node do not change during the call: the
    // node is in neither. A neighbor that gets more than 16 ids gets them as a hash set:
    // a search of its slots for each of them would cost the square of their count
    template <typename MarkDirty>
    void reduce_node(int node_id, MarkDirty mark_dirty) {
        const IdList in_ids = list_ids(records_[2 * static_cast<size_t>(node_id)]);
        const IdList out_ids = list_ids(records_[2 * static_cast<size_t>(node_id) + 1]);
        for (int32_t k = 0; k < in_ids.count; ++k) {
            const int32_t in_id = slots_[in_ids.first_slot_id + k];
            if (static_cast<uint32_t>(out_ids.count) > SHORT_SET_MAX_SLOT_COUNT) {
                replace_in_hash_set(records_[2 * static_cast<size_t>(in_id) + 1], node_id, out_ids, in_id);
            } else {
                replace_reduced_id(records_[2 * static_cast<size_t>(in_id) + 1], node_id, out_ids, in_id);
            }
            mark_dirty(in_id);
        }
        for (int32_t k = 0; k < out_ids.count; ++k) {
            const int32_t out_id = slots_[out_ids.first_slot_id + k];
            if (static_cast<uint32_t>(in_ids.count) > SHORT_SET_MAX_SLOT_COUNT) {
                replace_in_hash_set(records_[2 * static_cast<size_t>(out_id)], node_id, in_ids, out_id);
            } else {
                replace_reduced_id(records_[2 * static_cast<size_t>(out_id)], node_id, in_ids, out_id);
            }
            mark_dirty(out_id);
        }
    }
};

}  // namespace

std::vector<uint8_t> mark_star_triangle_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                              std::optional<int32_t> max_node_count_of_chain) {
    const int node_count = graph.size();
    std::vector<uint8_t> is_reduced(node_count, false);
    NeighborSets sets(graph, inverse_graph);
    std::vector<char> is_dirty(node_count, 1);
    std::optional<NodeCountsOfChains> node_counts_of_chains;
    if (max_node_count_of_chain) {
        node_counts_of_chains.emplace(node_count, *max_node_count_of_chain);
    }
    // The roots of the chains that the node at hand would join
    std::vector<int32_t> chain_root_ids;

    int pass_count = 0;
    while (true) {
        size_t marked_count = 0;
        for (int node_id = 0; node_id < node_count; ++node_id) {
            if (!is_dirty[node_id]) {
                // The next dirty node, found a block of bytes at a time
                const void* dirty = std::memchr(is_dirty.data() + node_id, 1, node_count - node_id);
                if (dirty == nullptr) {
                    break;
                }
                node_id = static_cast<int>(static_cast<const char*>(dirty) - is_dirty.data());
            }
            is_dirty[node_id] = 0;
            const int64_t in_count = sets.in_count(node_id);
            const int64_t out_count = sets.out_count(node_id);
            const int64_t removed = in_count + out_count;
            const int64_t pair_count = in_count * out_count;
            // The nodes in both sets are not more than the smaller set: most nodes that
            // stay are known here, before the count of these nodes
            if (removed == 0 || pair_count > removed + std::min(in_count, out_count)) {
                continue;
            }
            if (pair_count - sets.count_common_ids(node_id) > removed) {
                continue;
            }
            if (node_counts_of_chains && !node_counts_of_chains->join_node_to_chains_of_its_neighbors(
                                             node_id, graph, inverse_graph, is_reduced, chain_root_ids)) {
                continue;
            }
            is_reduced[node_id] = true;
            ++marked_count;
            sets.reduce_node(node_id, [&is_dirty](int32_t neighbor_id) { is_dirty[neighbor_id] = 1; });
        }
        ++pass_count;
        if (marked_count == 0 || pass_count == iterations) {
            break;
        }
    }
    return is_reduced;
}
