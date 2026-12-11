#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <set>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>

#include "graph_utils.hpp"

// The structures of this file hold the state of one search, for the searches of graph.cpp and for
// run_reduced_entries (reduced_query.hpp). graph.cpp keeps one instance of each structure for each
// thread (thread_local). So a search reuses the memory of the previous search of its thread.
// Two threads never write the same instance. This matters because a search that
// calls a Python function, such as a heuristic_fn, can let the interpreter run another thread.
// - SearchNodeState: the distance and the predecessor of a node in a search in one direction.
//   BidirNodeState holds them for both directions of a bidirectional search.
// - StampedNodeStates: the state of every node. Each search gets a new stamp, and a state with
//   another stamp counts as not visited. So no search clears the array.
// - StampedTargetMap: the exit distance of each destination node. TargetView is a copy of its
//   fields that a search keeps in local variables during its loop.
// - StampedBoundaryMap, with one BoundarySlot for each kept node: the kept nodes that one end of a
//   query reaches (reduced_query.hpp, HOW THE DATA IS STORED).
// - AStarQueueEntry: an item of the queue of A*. AStarBuffers: the node states, the heuristic
//   values, the queue and the destinations of A*.
// - RestoreOnExit and DepthGuard set a flag or a depth, and give it back its value when the scope
//   ends, also after an exception.
// - fill_entries_into gives the entries of an origin or of a destination. build_path_from_states
//   and build_bidir_path_from_states give the path of a search from the states of its nodes.

// The state of a node in a single-sided search. A "stamp" is the number of the search
// that last wrote a state. A search reads a state only when its stamp matches the
// current search stamp, avoiding O(N) clearing between queries.
struct SearchNodeState {
    double dist;         // distance of the best route found from an origin
    int pred;            // predecessor node id on that route, or -1 at an origin
    uint32_t stamp = 0;  // 0 is never used by a search, so a new state is unvisited
};
static_assert(sizeof(SearchNodeState) == 16,
              "SearchNodeState must stay 16 bytes (four per 64-byte cache line)");

// The state of a node in a bidirectional search, with one stamp for each side.
struct BidirNodeState {
    double forward_dist;
    double backward_dist;
    int forward_pred;
    int backward_pred;
    uint32_t forward_stamp = 0;
    uint32_t backward_stamp = 0;
};

template <typename NodeState>
class StampedNodeStates {
    std::vector<NodeState> states_;
    uint32_t current_stamp_ = 0;

public:
    std::pair<NodeState*, uint32_t> acquire(size_t node_count) {
        if (states_.size() < node_count) {
            states_.resize(node_count);
        }
        ++current_stamp_;
        if (current_stamp_ == 0) {
            std::fill(states_.begin(), states_.end(), NodeState{});
            current_stamp_ = 1;
        }
        return {states_.data(), current_stamp_};
    }
};

// Register-friendly snapshot of a StampedTargetMap. Copying this small struct into a
// local variable before a hot relaxation loop avoids repeated thread-local address
// lookups and keeps single-target queries in CPU registers with zero memory reads.
struct TargetView {
    int single_id = -2;  // -2 = empty, >= 0 = single target id, -1 = use stamp table
    double single_dist = 0.0;
    const uint32_t* stamp = nullptr;
    const double* dist = nullptr;
    uint32_t cur_stamp = 0;

    inline bool lookup(int id, double& out_dist) const {
        if (single_id != -1) {
            if (id == single_id) {
                out_dist = single_dist;
                return true;
            }
            return false;
        }
        if (stamp[id] == cur_stamp) {
            out_dist = dist[id];
            return true;
        }
        return false;
    }
};

// Reusable O(1) destination lookup table with a zero-memory-lookup fast path for
// 0 or 1 finite destinations (replaces per-query std::unordered_map<int, double>).
struct StampedTargetMap {
    std::vector<double> dist;
    std::vector<uint32_t> stamp;
    uint32_t cur_stamp = 0;
    double min_dist = std::numeric_limits<double>::infinity();
    int single_id = -2;
    double single_dist = 0.0;

    void reset(size_t n, const std::vector<std::pair<int, double>>& entries) {
        min_dist = std::numeric_limits<double>::infinity();
        single_id = -2;
        single_dist = 0.0;
        if (entries.empty()) {
            return;
        }
        if (entries.size() == 1) {
            if (std::isfinite(entries[0].second)) {
                single_id = entries[0].first;
                single_dist = entries[0].second;
                min_dist = single_dist;
            }
            return;
        }
        if (stamp.size() < n) {
            stamp.resize(n, 0);
            dist.resize(n, 0.0);
        }
        if (++cur_stamp == 0) {
            std::fill(stamp.begin(), stamp.end(), 0);
            cur_stamp = 1;
        }
        size_t count = 0;
        int last_id = -1;
        for (const auto& [id, d] : entries) {
            if (!std::isfinite(d)) {
                continue;
            }
            if (stamp[id] != cur_stamp) {
                stamp[id] = cur_stamp;
                dist[id] = d;
                ++count;
                last_id = id;
                if (d < min_dist) {
                    min_dist = d;
                }
            } else if (d < dist[id]) {
                dist[id] = d;
                if (d < min_dist) {
                    min_dist = d;
                }
            }
        }
        if (count == 1) {
            single_id = last_id;
            single_dist = dist[last_id];
        } else if (count > 1) {
            single_id = -1;
        }
    }

    TargetView view() const {
        return TargetView{single_id, single_dist, stamp.data(), dist.data(), cur_stamp};
    }
};

// One projected kept-node boundary entry for a reduced origin or destination.
struct BoundarySlot {
    double dist;
    int orig_node;
    int32_t edge_id;
    int32_t entry_index;
    int32_t hidden_index;
    uint32_t stamp = 0;
};

// Reusable O(1) table mapping dense kept node ids 0..K-1 to their best projected
// distance and provenance (original endpoint + reduction edge or searched hidden nodes).
struct StampedBoundaryMap {
    std::vector<BoundarySlot> slots;
    std::vector<std::pair<int, double>> entries;
    std::vector<std::vector<int>> hidden_vecs;
    uint32_t current_stamp = 0;
    double min_dist = std::numeric_limits<double>::infinity();

    void reset(size_t capacity) {
        if (slots.size() < capacity) {
            slots.resize(capacity);
        }
        if (++current_stamp == 0) {
            std::fill(slots.begin(), slots.end(), BoundarySlot{});
            current_stamp = 1;
        }
        entries.clear();
        hidden_vecs.clear();
        min_dist = std::numeric_limits<double>::infinity();
    }

    bool relax(int key, double dist, int orig_node, int32_t edge_id) {
        BoundarySlot& s = slots[key];
        if (s.stamp != current_stamp) {
            s.stamp = current_stamp;
            s.dist = dist;
            s.orig_node = orig_node;
            s.edge_id = edge_id;
            s.entry_index = static_cast<int32_t>(entries.size());
            s.hidden_index = -1;
            entries.emplace_back(key, dist);
            if (dist < min_dist) {
                min_dist = dist;
            }
            return true;
        }
        if (dist < s.dist) {
            s.dist = dist;
            s.orig_node = orig_node;
            s.edge_id = edge_id;
            s.hidden_index = -1;
            entries[s.entry_index].second = dist;
            if (dist < min_dist) {
                min_dist = dist;
            }
            return true;
        }
        return false;
    }

    bool relax_with_hidden(int key, double dist, int orig_node, std::vector<int>&& hidden) {
        if (!relax(key, dist, orig_node, -1)) {
            return false;
        }
        if (!hidden.empty()) {
            slots[key].hidden_index = static_cast<int32_t>(hidden_vecs.size());
            hidden_vecs.push_back(std::move(hidden));
        }
        return true;
    }

    const BoundarySlot* find(int key) const {
        if (key < 0 || static_cast<size_t>(key) >= slots.size()) {
            return nullptr;
        }
        const BoundarySlot& s = slots[key];
        return (s.stamp == current_stamp) ? &s : nullptr;
    }
};

struct AStarQueueEntry {
    double key;       // distance from the origin plus heuristic of the node
    double distance;  // distance from the origin when the node was queued
    int node;

    bool operator>(const AStarQueueEntry& other) const {
        return std::tie(key, distance, node) > std::tie(other.key, other.distance, other.node);
    }
};

struct AStarBuffers {
    StampedNodeStates<SearchNodeState> node_states;
    std::vector<double> node_heuristics;
    std::vector<AStarQueueEntry> queue_entries;
    StampedTargetMap dest_targets;
};

struct RestoreOnExit {
    bool& flag;
    const bool previous_value;

    explicit RestoreOnExit(bool& flag_to_set) : flag(flag_to_set), previous_value(flag_to_set) {
        flag = true;
    }
    ~RestoreOnExit() { flag = previous_value; }
    RestoreOnExit(const RestoreOnExit&) = delete;
    RestoreOnExit& operator=(const RestoreOnExit&) = delete;
};

struct DepthGuard {
    size_t& depth;
    explicit DepthGuard(size_t& d) : depth(d) { ++depth; }
    ~DepthGuard() { --depth; }
    DepthGuard(const DepthGuard&) = delete;
    DepthGuard& operator=(const DepthGuard&) = delete;
};

inline void fill_entries_into(const NodeIdVariant& id, std::vector<std::pair<int, double>>& out) {
    out.clear();
    if (std::holds_alternative<int>(id)) {
        out.emplace_back(std::get<int>(id), 0.0);
    } else if (std::holds_alternative<std::unordered_map<int, double>>(id)) {
        const auto& m = std::get<std::unordered_map<int, double>>(id);
        out.reserve(m.size());
        for (const auto& [nid, dist] : m) {
            out.emplace_back(nid, dist);
        }
    } else if (std::holds_alternative<std::set<int>>(id)) {
        const auto& s = std::get<std::set<int>>(id);
        out.reserve(s.size());
        for (int nid : s) {
            out.emplace_back(nid, 0.0);
        }
    }
}

inline std::vector<int> build_path_from_states(const SearchNodeState* states, uint32_t stamp, int node) {
    std::vector<int> path{node};
    while (states[node].stamp == stamp && states[node].pred != -1) {
        node = states[node].pred;
        path.push_back(node);
    }
    std::reverse(path.begin(), path.end());
    return path;
}

inline std::vector<int> build_bidir_path_from_states(const BidirNodeState* states, uint32_t stamp, int meeting_node) {
    std::vector<int> path;
    int curr = meeting_node;
    while (curr != -1) {
        path.push_back(curr);
        curr = (states[curr].forward_stamp == stamp) ? states[curr].forward_pred : -1;
    }
    std::reverse(path.begin(), path.end());
    curr = meeting_node;
    while (curr != -1) {
        curr = (states[curr].backward_stamp == stamp) ? states[curr].backward_pred : -1;
        if (curr != -1) {
            path.push_back(curr);
        }
    }
    return path;
}
