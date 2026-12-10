#include <queue>
#include <deque>
#include <cmath>
#include <algorithm>
#include <stdexcept>
#include <tuple>
#include <limits>
#include <iostream>
#include "graph.hpp"
#include "bucket_ring.hpp"
#include "bmssp.hpp"

namespace {

// The state of a node in a search. A "stamp" is the number of the search that last wrote a
// state. A search reads a state only when its stamp is the stamp of the search, so no search
// has to clear the states of the search before it.
struct SearchNodeState {
    double dist;         // the distance of the best route found from an origin
    int pred;            // the node before this one on that route, or -1 at an origin
    uint32_t stamp = 0;  // a search never uses the stamp 0, so a new state holds no route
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

// Reusable O(1) target lookup table with zero-memory-lookup fast path for 0 or 1 targets.
struct StampedTargetMap {
    std::vector<double> dist;
    std::vector<uint32_t> stamp;
    uint32_t cur_stamp = 0;
    double min_dist = std::numeric_limits<double>::infinity();
    int single_id = -2;  // -2 = empty, >= 0 = single target id, -1 = use stamp table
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

struct BoundarySlot {
    double dist;
    int orig_node;
    int32_t edge_id;
    int32_t entry_index;
    int32_t hidden_index;
    uint32_t stamp = 0;
};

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

thread_local bool tl_astar_is_running = false;
thread_local StampedNodeStates<SearchNodeState> tl_dijkstra_states;
thread_local std::vector<std::pair<double, int>> tl_dijkstra_open;
thread_local StampedTargetMap tl_dest_targets;
thread_local AStarBuffers tl_astar_buffers;
thread_local StampedNodeStates<BidirNodeState> tl_bidir_states;
thread_local std::vector<std::pair<double, int>> tl_bidir_forward_open;
thread_local std::vector<std::pair<double, int>> tl_bidir_backward_open;
thread_local std::vector<std::vector<int>> tl_forward_buckets;
thread_local std::vector<std::vector<int>> tl_backward_buckets;
thread_local std::vector<int> tl_bucket_batch;
thread_local std::optional<size_t> tl_node_scans;

// Per-recursion-depth reusable boundary maps (depth 0 = L1, depth 1 = L2, depth 2+ = nested A*).
// std::deque guarantees reference stability across resize() during recursive descent.
thread_local std::deque<std::pair<StampedBoundaryMap, StampedBoundaryMap>> tl_boundary_stack;
thread_local size_t tl_reducer_depth = 0;

// Reusable scratch for search_same_chain_intra.
thread_local std::vector<uint32_t> tl_dest_chain_stamp;
thread_local std::vector<uint32_t> tl_shared_chain_stamp;
thread_local uint32_t tl_chain_stamp_val = 0;
thread_local std::vector<std::pair<int, double>> tl_sc_orig;
thread_local std::vector<std::pair<int, double>> tl_sc_dest;
thread_local std::vector<double> tl_sc_dest_dist;
thread_local std::vector<uint32_t> tl_sc_dest_stamp;
thread_local uint32_t tl_sc_dest_stamp_val = 0;

void fill_entries_into(const NodeIdVariant& id, std::vector<std::pair<int, double>>& out) {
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

std::vector<int> build_path_from_states(const SearchNodeState* states, uint32_t stamp, int node) {
    std::vector<int> path{node};
    while (states[node].stamp == stamp && states[node].pred != -1) {
        node = states[node].pred;
        path.push_back(node);
    }
    std::reverse(path.begin(), path.end());
    return path;
}

std::vector<int> build_bidir_path_from_states(const BidirNodeState* states, uint32_t stamp, int meeting_node) {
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

bool entries_share_chain(std::span<const int32_t> chain_ids,
                         const std::vector<std::pair<int, double>>& orig_entries,
                         const std::vector<std::pair<int, double>>& dest_entries) {
    if (chain_ids.empty() || orig_entries.empty() || dest_entries.empty()) {
        return false;
    }
    const int n = static_cast<int>(chain_ids.size());
    for (const auto& [oid, _] : orig_entries) {
        if (oid < 0 || oid >= n) {
            continue;
        }
        const int32_t oc = chain_ids[oid];
        if (oc < 0) {
            continue;
        }
        for (const auto& [did, __] : dest_entries) {
            if (did >= 0 && did < n && chain_ids[did] == oc) {
                return true;
            }
        }
    }
    return false;
}

void populate_kept_boundary_map(const Graph& level,
                                const CsrGraph& base_graph,
                                const CsrGraph& reduced_csr,
                                const std::vector<std::pair<int, double>>& input_entries,
                                bool inverse,
                                bool length_only,
                                StampedBoundaryMap& out_map) {
    const auto is_red = level.get_is_reduced_internal();
    const auto& reduction = level.get_reduction();
    const bool has_routes = reduction->has_routes_to_the_boundary();
    const auto& node_to_kept = level.get_node_to_kept_id();
    out_map.reset(level.get_kept_node_ids().size());

    const auto r_off = has_routes ? reduced_csr.all_node_first_edge_ids() : std::span<const int32_t>{};
    const auto r_dst = has_routes ? reduced_csr.all_edge_destination_node_ids() : std::span<const int32_t>{};
    const auto r_w = has_routes ? reduced_csr.all_weights() : std::span<const double>{};

    for (const auto& [nid, start_d] : input_entries) {
        if (!std::isfinite(start_d)) {
            continue;
        }
        if (!is_red[nid]) {
            const int key = node_to_kept[nid];
            if (key >= 0) {
                out_map.relax(key, start_d, nid, -1);
            }
        } else if (has_routes) {
            for (int32_t e = r_off[nid]; e < r_off[nid + 1]; ++e) {
                const double w = r_w[e];
                if (!std::isfinite(w)) {
                    continue;
                }
                const int key = node_to_kept[r_dst[e]];
                if (key >= 0) {
                    out_map.relax(key, start_d + w, nid, e);
                }
            }
        } else {
            for (RouteToTheBoundary& route :
                 find_routes_to_the_boundary(base_graph, *reduction, nid, inverse)) {
                if (!std::isfinite(route.weight)) {
                    continue;
                }
                const int key = node_to_kept[route.kept_node_id];
                if (key >= 0) {
                    if (inverse && !length_only) {
                        out_map.relax_with_hidden(key, start_d + route.weight, nid, std::move(route.hidden_node_ids));
                    } else {
                        out_map.relax(key, start_d + route.weight, nid, -1);
                    }
                }
            }
        }
    }
}

void append_origin_leg_from_slot(const CsrGraph& base_graph,
                                 const GraphReduction& reduction,
                                 const BoundarySlot* slot,
                                 int kept_orig_node,
                                 std::vector<int>& out) {
    if (slot == nullptr || slot->orig_node == kept_orig_node) {
        return;
    }
    const int orig_src = slot->orig_node;
    out.push_back(orig_src);
    if (reduction.has_routes_to_the_boundary()) {
        if (slot->edge_id != -1) {
            append_hidden_nodes(reduction.reduced_graph, slot->edge_id, out);
        }
    } else {
        const int32_t chain_id = reduction.node_chain_ids[orig_src];
        std::vector<int> hidden = find_hidden_nodes_between(base_graph, reduction, orig_src, kept_orig_node, chain_id);
        out.insert(out.end(), hidden.begin(), hidden.end());
    }
}

void append_dest_leg_from_slot(const GraphReduction& reduction,
                               const StampedBoundaryMap& dest_map,
                               const BoundarySlot* slot,
                               int kept_orig_node,
                               std::vector<int>& out) {
    if (slot == nullptr || slot->orig_node == kept_orig_node) {
        return;
    }
    if (reduction.has_routes_to_the_boundary()) {
        if (slot->edge_id != -1) {
            const size_t before = out.size();
            append_hidden_nodes(reduction.reduced_inverse_graph, slot->edge_id, out);
            std::reverse(out.begin() + static_cast<std::ptrdiff_t>(before), out.end());
        }
    } else if (slot->hidden_index >= 0) {
        const auto& hidden = dest_map.hidden_vecs[slot->hidden_index];
        out.insert(out.end(), hidden.begin(), hidden.end());
    }
    out.push_back(slot->orig_node);
}

}  // namespace

void reset_node_scans() {
    tl_node_scans.reset();
}

std::optional<size_t> get_last_node_scans() {
    return tl_node_scans;
}

void Graph::load_csr(const int32_t* node_first_edge_ids, const int32_t* edge_destination_node_ids, const double* weights,
                     int n, int64_t m, std::shared_ptr<const void> owner) {
    if (n < 0 || node_first_edge_ids[0] != 0 || node_first_edge_ids[n] != m) {
        throw std::invalid_argument("node_first_edge_ids must start at 0 and end at the number of edges");
    }
    for (int u = 0; u < n; ++u) {
        if (node_first_edge_ids[u] > node_first_edge_ids[u + 1]) {
            throw std::invalid_argument("node_first_edge_ids must be non-decreasing");
        }
    }
    for (int u = 0; u < n; ++u) {
        for (int32_t j = node_first_edge_ids[u]; j < node_first_edge_ids[u + 1]; ++j) {
            if (edge_destination_node_ids[j] < 0 || edge_destination_node_ids[j] >= n) {
                throw std::invalid_argument(
                    "Destination id " + std::to_string(edge_destination_node_ids[j]) + " at origin " +
                    std::to_string(u) + " is not in the graph");
            }
        }
    }
    if (owner) {
        this->set_graph(CsrGraph(std::move(owner), node_first_edge_ids, edge_destination_node_ids, weights, n, m));
    } else {
        this->set_graph(CsrGraph(std::vector<int32_t>(node_first_edge_ids, node_first_edge_ids + n + 1),
                                 std::vector<int32_t>(edge_destination_node_ids, edge_destination_node_ids + m),
                                 std::vector<double>(weights, weights + m)));
    }
    this->reset_cache();
}

void Graph::reset_cache() {
    GraphReducer::reset_cache();
    ch_graph_ = nullptr;
    tnr_graph_ = nullptr;
    ch_core_mode_ = HierarchyCoreMode::Full;
    tnr_core_mode_ = HierarchyCoreMode::Full;
    kept_cache_.clear();
    l2_kept_to_orig_.clear();
    finite_weights_cache_.reset();
}

void Graph::reset_cache_targets(bool reset_reduction, bool reset_hierarchy, bool reset_shortest_path_trees) {
    if (reset_reduction) {
        drop_reduction();
        l2_kept_to_orig_.clear();
        finite_weights_cache_.reset();
        reset_hierarchy = true;
        reset_shortest_path_trees = true;
    }
    if (reset_hierarchy) {
        ch_graph_ = nullptr;
        tnr_graph_ = nullptr;
        ch_core_mode_ = HierarchyCoreMode::Full;
        tnr_core_mode_ = HierarchyCoreMode::Full;
    }
    if (reset_shortest_path_trees) {
        kept_cache_.clear();
        GraphUtils::reset_cache();
    }
}

const std::vector<int32_t>& Graph::get_l2_kept_to_orig() const {
    std::lock_guard<std::mutex> lock(kept_cache_mutex_);
    if (l2_kept_to_orig_.empty() && second_level_graph_ && second_level_graph_->reduction_) {
        second_level_graph_->ensure_kept_graph();
        const auto& l2_kept = second_level_graph_->get_kept_node_ids();
        l2_kept_to_orig_.resize(l2_kept.size());
        for (size_t i = 0; i < l2_kept.size(); ++i) {
            l2_kept_to_orig_[i] = kept_node_ids_[l2_kept[i]];
        }
    }
    return l2_kept_to_orig_;
}

std::pair<double, double> Graph::get_largest_and_median_finite_weight(const CsrGraph& g) const {
    if (&g == &this->kept_graph_) {
        std::lock_guard<std::mutex> lock(kept_cache_mutex_);
        if (!kept_finite_weights_cache_.has_value()) {
            kept_finite_weights_cache_ = find_largest_and_median_finite_weight(g.all_weights());
        }
        return *kept_finite_weights_cache_;
    }
    if (&g == &this->reduced_graph) {
        return {reduction_->largest_finite_weights[reduction_metric_id_],
                reduction_->median_finite_weights[reduction_metric_id_]};
    }
    if (!finite_weights_cache_.has_value()) {
        finite_weights_cache_ = find_largest_and_median_finite_weight(g.all_weights());
    }
    return *finite_weights_cache_;
}

std::unordered_map<int, TreeData> Graph::materialize_cache() const {
    if (kept_cache_.empty() || !reduction_) {
        return cache;
    }
    std::unordered_map<int, TreeData> out = cache;
    const int n = this->size();
    const double inf = std::numeric_limits<double>::infinity();
    for (const auto& [orig, kt] : kept_cache_) {
        std::vector<double> dists(static_cast<size_t>(n), inf);
        std::vector<int> preds(static_cast<size_t>(n), -1);
        for (size_t c = 0; c < kept_node_ids_.size(); ++c) {
            const int v = kept_node_ids_[c];
            dists[v] = kt.distances[c];
            if (kt.predecessors[c] >= 0) {
                preds[v] = kept_node_ids_[kt.predecessors[c]];
            } else if (std::isfinite(kt.distances[c]) && v != orig) {
                preds[v] = orig;
            }
        }
        dists[orig] = 0.0;
        preds[orig] = -1;
        out[orig] = TreeData{orig, std::move(preds), std::move(dists)};
    }
    return out;
}

std::optional<GraphResult> Graph::search_same_chain_intra(
    const Graph& level,
    const std::vector<std::pair<int, double>>& orig_entries,
    const std::vector<std::pair<int, double>>& dest_entries,
    bool length_only,
    size_t* out_scans
) {
    if (out_scans != nullptr) {
        *out_scans = 0;
    }
    const auto chain_ids = level.reduced_node_chain_ids;
    if (chain_ids.empty() || orig_entries.empty() || dest_entries.empty()) {
        return std::nullopt;
    }
    const size_t n = chain_ids.size();

    tl_sc_orig.clear();
    tl_sc_dest.clear();

    if (orig_entries.size() == 1 && dest_entries.size() == 1) {
        const auto [s, d_s] = orig_entries[0];
        const auto [t, d_t] = dest_entries[0];
        if (!std::isfinite(d_s) || !std::isfinite(d_t)) {
            return std::nullopt;
        }
        const int32_t cs = chain_ids[s];
        if (cs < 0 || cs != chain_ids[t]) {
            return std::nullopt;
        }
        if (s == t) {
            return GraphResult{length_only ? std::vector<int>{} : std::vector<int>{s}, d_s + d_t};
        }
        tl_sc_orig.emplace_back(s, d_s);
        tl_sc_dest.emplace_back(t, d_t);
    } else {
        if (tl_dest_chain_stamp.size() < n) {
            tl_dest_chain_stamp.resize(n, 0);
            tl_shared_chain_stamp.resize(n, 0);
        }
        if (++tl_chain_stamp_val == 0) {
            std::fill(tl_dest_chain_stamp.begin(), tl_dest_chain_stamp.end(), 0);
            std::fill(tl_shared_chain_stamp.begin(), tl_shared_chain_stamp.end(), 0);
            tl_chain_stamp_val = 1;
        }
        const uint32_t cstamp = tl_chain_stamp_val;

        for (const auto& [did, ddist] : dest_entries) {
            if (!std::isfinite(ddist)) {
                continue;
            }
            const int32_t c = chain_ids[did];
            if (c >= 0) {
                tl_dest_chain_stamp[c] = cstamp;
            }
        }
        for (const auto& [oid, odist] : orig_entries) {
            if (!std::isfinite(odist)) {
                continue;
            }
            const int32_t c = chain_ids[oid];
            if (c >= 0 && tl_dest_chain_stamp[c] == cstamp) {
                tl_sc_orig.emplace_back(oid, odist);
                tl_shared_chain_stamp[c] = cstamp;
            }
        }
        if (tl_sc_orig.empty()) {
            return std::nullopt;
        }
        for (const auto& [did, ddist] : dest_entries) {
            if (!std::isfinite(ddist)) {
                continue;
            }
            const int32_t c = chain_ids[did];
            if (c >= 0 && tl_shared_chain_stamp[c] == cstamp) {
                tl_sc_dest.emplace_back(did, ddist);
            }
        }
    }

    // Chain-restricted Dijkstra (touches only reduced nodes in shared chains).
    const CsrGraph& fwd_g = level.graph();
    const auto off = fwd_g.all_node_first_edge_ids();
    const auto dst = fwd_g.all_edge_destination_node_ids();
    const auto wts = fwd_g.all_weights();
    const std::greater<> compare;
    if (tl_sc_dest_stamp.size() < n) {
        tl_sc_dest_stamp.resize(n, 0);
        tl_sc_dest_dist.resize(n, 0.0);
    }
    if (++tl_sc_dest_stamp_val == 0) {
        std::fill(tl_sc_dest_stamp.begin(), tl_sc_dest_stamp.end(), 0);
        tl_sc_dest_stamp_val = 1;
    }
    const uint32_t dst_stamp = tl_sc_dest_stamp_val;
    double min_dest_d = std::numeric_limits<double>::infinity();
    for (const auto& [did, ddist] : tl_sc_dest) {
        if (tl_sc_dest_stamp[did] != dst_stamp || ddist < tl_sc_dest_dist[did]) {
            tl_sc_dest_stamp[did] = dst_stamp;
            tl_sc_dest_dist[did] = ddist;
            if (ddist < min_dest_d) {
                min_dest_d = ddist;
            }
        }
    }

    const auto [state, stamp] = tl_dijkstra_states.acquire(n);
    auto& open_leaves = tl_dijkstra_open;
    open_leaves.clear();

    double best_dist = std::numeric_limits<double>::infinity();
    int best_target = -1;

    for (const auto& [oid, odist] : tl_sc_orig) {
        if (state[oid].stamp != stamp || odist < state[oid].dist) {
            state[oid].dist = odist;
            state[oid].pred = -1;
            state[oid].stamp = stamp;
            open_leaves.emplace_back(odist, oid);
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
        }
        if (tl_sc_dest_stamp[oid] == dst_stamp) {
            const double direct = state[oid].dist + tl_sc_dest_dist[oid];
            if (direct < best_dist) {
                best_dist = direct;
                best_target = oid;
            }
        }
    }

    size_t scans = 0;
    while (!open_leaves.empty()) {
        std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
        const auto [cur_d, u] = open_leaves.back();
        open_leaves.pop_back();
        if (cur_d > state[u].dist) {
            continue;
        }
        if (cur_d + min_dest_d >= best_dist) {
            break;
        }
        ++scans;
        const int32_t u_chain = chain_ids[u];
        for (int32_t e = off[u], end = off[u + 1]; e < end; ++e) {
            const int v = dst[e];
            if (chain_ids[v] != u_chain) {
                continue;
            }
            const double w = wts[e];
            if (!std::isfinite(w)) {
                continue;
            }
            const double new_d = cur_d + w;
            if (state[v].stamp != stamp || new_d < state[v].dist) {
                state[v].dist = new_d;
                state[v].pred = u;
                state[v].stamp = stamp;
                if (tl_sc_dest_stamp[v] == dst_stamp) {
                    const double tot = new_d + tl_sc_dest_dist[v];
                    if (tot < best_dist) {
                        best_dist = tot;
                        best_target = v;
                    }
                }
                if (new_d + min_dest_d < best_dist) {
                    open_leaves.emplace_back(new_d, v);
                    std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                }
            }
        }
    }
    if (out_scans != nullptr) {
        *out_scans = scans;
    }

    if (best_target == -1 || !std::isfinite(best_dist)) {
        return std::nullopt;
    }
    if (length_only) {
        return GraphResult{{}, best_dist};
    }
    return GraphResult{build_path_from_states(state, stamp, best_target), best_dist};
}

template <typename SearchFn>
GraphResult Graph::run_on_reduced_entries(
    const std::vector<std::pair<int, double>>& input_orig,
    const std::vector<std::pair<int, double>>& input_dest,
    const ReducedQueryOptions& options,
    const int32_t* parent_to_orig,
    SearchFn&& search_fn
) {
    if (!reduction_) {
        SearchOutput out = search_fn(*this, this->graph(), parent_to_orig, false, input_orig, input_dest);
        return {options.length_only ? std::vector<int>{} : std::move(out.node_path), out.length};
    }

    // Negative-weight engines cannot prune via Dijkstra intra-chain or lower bounds.
    if (options.allow_negative_weights && entries_share_chain(reduced_node_chain_ids, input_orig, input_dest)) {
        SearchOutput out = search_fn(*this, this->graph(), parent_to_orig, false, input_orig, input_dest);
        return {options.length_only ? std::vector<int>{} : std::move(out.node_path), out.length};
    }

    ensure_kept_graph();

    size_t intra_scans = 0;
    std::optional<GraphResult> intra_res;
    if (!options.allow_negative_weights) {
        intra_res = search_same_chain_intra(*this, input_orig, input_dest, options.length_only, &intra_scans);
    }

    // Acquire per-depth reusable boundary maps (handles L1 -> L2 recursion and nested A* cleanly).
    const size_t depth = tl_reducer_depth;
    DepthGuard depth_guard{tl_reducer_depth};
    if (tl_boundary_stack.size() <= depth) {
        tl_boundary_stack.resize(depth + 1);
    }
    StampedBoundaryMap& orig_map = tl_boundary_stack[depth].first;
    StampedBoundaryMap& dest_map = tl_boundary_stack[depth].second;

    populate_kept_boundary_map(*this, this->graph(), reduced_graph, input_orig, false, options.length_only, orig_map);
    populate_kept_boundary_map(*this, this->graph(), reduced_inverse_graph, input_dest, true, options.length_only, dest_map);

    if (orig_map.entries.empty() || dest_map.entries.empty()) {
        if (intra_res.has_value()) {
            tl_node_scans = intra_scans;
            return std::move(*intra_res);
        }
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }

    if (!options.allow_negative_weights && intra_res.has_value() &&
        intra_res->length <= orig_map.min_dist + dest_map.min_dist) {
        tl_node_scans = intra_scans;
        return std::move(*intra_res);
    }

    const bool descend_to_l2 =
        options.allow_second_level &&
        second_level_graph_ != nullptr &&
        second_level_graph_->reduction_ != nullptr &&
        static_cast<size_t>(second_level_graph_->reduction_->kept_node_count) >= options.min_second_level_kept_nodes;

    double core_dist = std::numeric_limits<double>::infinity();
    int first_kept = -1;
    int last_kept = -1;
    std::vector<int32_t> kept_edges;
    std::vector<int> kept_nodes;

    try {
        if (descend_to_l2) {
            const int32_t* l2_to_orig = parent_to_orig ? parent_to_orig : get_l2_kept_to_orig().data();
            GraphResult l2_res = second_level_graph_->run_on_reduced_entries(
                orig_map.entries, dest_map.entries, options, l2_to_orig, search_fn);
            core_dist = l2_res.length;
            if (!options.length_only && !l2_res.path.empty()) {
                first_kept = l2_res.path.front();
                last_kept = l2_res.path.back();
                kept_nodes = std::move(l2_res.path);
            }
        } else {
            const int32_t* to_orig = parent_to_orig ? parent_to_orig : kept_node_ids_.data();
            SearchOutput out = search_fn(*this, kept_graph_, to_orig, !options.length_only, orig_map.entries, dest_map.entries);
            core_dist = out.length;
            first_kept = out.first_node;
            last_kept = out.last_node;
            kept_edges = std::move(out.edge_ids);
            kept_nodes = std::move(out.node_path);
            if (!options.length_only && first_kept < 0 && !kept_nodes.empty()) {
                first_kept = kept_nodes.front();
                last_kept = kept_nodes.back();
            }
        }
    } catch (const PathNotFoundException&) {
        if (intra_res.has_value()) {
            tl_node_scans = intra_scans;
            return std::move(*intra_res);
        }
        throw;
    }

    if (intra_scans > 0 && tl_node_scans.has_value()) {
        *tl_node_scans += intra_scans;
    }

    if (intra_res.has_value() && intra_res->length <= core_dist) {
        return std::move(*intra_res);
    }

    if (options.length_only) {
        return {{}, core_dist};
    }

    std::vector<int> path;
    path.reserve(std::max<size_t>(64, (kept_edges.size() + kept_nodes.size() + 4) * 4));
    if (first_kept >= 0) {
        append_origin_leg_from_slot(this->graph(), *reduction_, orig_map.find(first_kept), kept_node_ids_[first_kept], path);
    }
    if (!kept_edges.empty() || (kept_nodes.empty() && first_kept >= 0)) {
        append_expanded_kept_edges(first_kept, kept_edges, path);
    } else if (!kept_nodes.empty()) {
        append_expanded_kept_nodes(kept_nodes, path);
    }
    if (last_kept >= 0) {
        append_dest_leg_from_slot(*reduction_, dest_map, dest_map.find(last_kept), kept_node_ids_[last_kept], path);
    }
    return {std::move(path), core_dist};
}

template <typename SearchFn>
GraphResult Graph::run_on_reduced_graph(
    const NodeIdVariant& origin_id,
    const NodeIdVariant& destination_id,
    const ReducedQueryOptions& options,
    SearchFn&& search_fn
) {
    ensure_reduction();
    std::vector<std::pair<int, double>> input_orig;
    std::vector<std::pair<int, double>> input_dest;
    fill_entries_into(origin_id, input_orig);
    fill_entries_into(destination_id, input_dest);
    return run_on_reduced_entries(input_orig, input_dest, options, nullptr, std::forward<SearchFn>(search_fn));
}

// Tree algorithms
TreeData Graph::get_shortest_path_tree(const NodeIdVariant& origin_id) {
    input_check(origin_id, 0);
    return shortest_path_tree(this->graph(), origin_id);
}

TreeData Graph::shortest_path_tree(const CsrGraph& g, const NodeIdVariant& origin_id) const {
    auto origin_entries = get_node_entries(origin_id);

    const size_t n = g.size();
    std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
    std::vector<int> predecessors(n, -1);

    using PQElement = std::pair<double, int>;
    std::priority_queue<PQElement, std::vector<PQElement>, std::greater<>> open_leaves;

    for (const auto& [oid, odist] : origin_entries) {
        if (odist < distance_matrix[oid]) {
            distance_matrix[oid] = odist;
            open_leaves.emplace(odist, oid);
        }
    }

    const auto off = g.all_node_first_edge_ids();
    const auto dst = g.all_edge_destination_node_ids();
    const auto wts = g.all_weights();

    while (!open_leaves.empty()) {
        auto [current_distance, current_id] = open_leaves.top();
        open_leaves.pop();

        if (current_distance > distance_matrix[current_id]) continue;

        for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
            const int connected_id = dst[e];
            const double possible_distance = current_distance + wts[e];
            if (possible_distance < distance_matrix[connected_id]) {
                distance_matrix[connected_id] = possible_distance;
                predecessors[connected_id] = current_id;
                open_leaves.emplace(possible_distance, connected_id);
            }
        }
    }

    return TreeData{origin_id, std::move(predecessors), std::move(distance_matrix)};
}

Graph::KeptTreeData Graph::kept_shortest_path_tree(
    const CsrGraph& g,
    const std::vector<std::pair<int, double>>& origin_entries,
    double offset_to_subtract
) {
    const size_t k = g.size();
    KeptTreeData tree;
    tree.distances.assign(k, std::numeric_limits<double>::infinity());
    tree.predecessors.assign(k, -1);
    tree.pred_edges.assign(k, -1);

    auto& open_leaves = tl_dijkstra_open;
    open_leaves.clear();
    const std::greater<> compare;

    for (const auto& [oid, odist] : origin_entries) {
        const double d = odist - offset_to_subtract;
        if (d < tree.distances[oid]) {
            tree.distances[oid] = d;
            open_leaves.emplace_back(d, oid);
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
        }
    }

    const auto off = g.all_node_first_edge_ids();
    const auto dst = g.all_edge_destination_node_ids();
    const auto wts = g.all_weights();

    while (!open_leaves.empty()) {
        std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
        const auto [cur_d, u] = open_leaves.back();
        open_leaves.pop_back();
        if (cur_d > tree.distances[u]) {
            continue;
        }
        for (int32_t e = off[u], end = off[u + 1]; e < end; ++e) {
            const double nd = cur_d + wts[e];
            const int v = dst[e];
            if (nd < tree.distances[v]) {
                tree.distances[v] = nd;
                tree.predecessors[v] = u;
                tree.pred_edges[v] = e;
                open_leaves.emplace_back(nd, v);
                std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
            }
        }
    }
    return tree;
}

GraphResult Graph::get_tree_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                 const TreeData& tree_data, bool length_only) {
    auto origin_entries = get_node_entries(origin_id);
    auto tree_origin_entries = get_node_entries(tree_data.origin_id);

    double start_dist = 0.0;
    if (tree_origin_entries.size() == 1) {
        int tree_root = tree_origin_entries[0].first;
        bool found = false;
        for (const auto& [oid, odist] : origin_entries) {
            if (oid == tree_root) {
                start_dist = odist - tree_origin_entries[0].second;
                found = true;
                break;
            }
        }
        if (!found) {
            throw std::runtime_error("The origin node must be the same as the spanning node for this function to work.");
        }
    }

    auto dest_entries = get_node_entries(destination_id);
    double best_dist = std::numeric_limits<double>::infinity();
    int best_target = -1;
    for (const auto& [did, ddist] : dest_entries) {
        if (tree_data.distance_matrix[did] != std::numeric_limits<double>::infinity()) {
            double tot = start_dist + tree_data.distance_matrix[did] + ddist;
            if (tot < best_dist) {
                best_dist = tot;
                best_target = did;
            }
        }
    }

    if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }

    if (length_only) {
        return GraphResult{{}, best_dist};
    }

    std::vector<int> current_path;
    int current_id = best_target;
    current_path.push_back(best_target);

    while (current_id != -1 && tree_data.predecessors[current_id] != -1) {
        current_id = tree_data.predecessors[current_id];
        current_path.push_back(current_id);
    }

    std::reverse(current_path.begin(), current_path.end());
    return GraphResult{std::move(current_path), best_dist};
}

// Shortest path algorithms
GraphResult Graph::dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_dijkstra = [](const Graph&, const CsrGraph& g, const int32_t*, bool,
                           const std::vector<std::pair<int, double>>& origin_entries,
                           const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        tl_dest_targets.reset(n, dest_entries);
        const double min_dest_d = tl_dest_targets.min_dist;
        const double inf = std::numeric_limits<double>::infinity();

        const auto [state, stamp] = tl_dijkstra_states.acquire(n);
        auto& open_leaves = tl_dijkstra_open;
        open_leaves.clear();
        const std::greater<> compare;

        double best_dist = inf;
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].stamp == stamp) ? state[oid].dist : inf;
            if (odist < prev_d) {
                state[oid].dist = odist;
                state[oid].pred = -1;
                state[oid].stamp = stamp;
                open_leaves.emplace_back(odist, oid);
                std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
            }
            double target_d = 0.0;
            if (state[oid].stamp == stamp && tl_dest_targets.lookup(oid, target_d)) {
                const double direct = state[oid].dist + target_d;
                if (direct < best_dist) {
                    best_dist = direct;
                    best_target = oid;
                }
            }
        }

        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        size_t node_scans = 0;
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            const auto [current_distance, current_id] = open_leaves.back();
            open_leaves.pop_back();

            if (current_distance > state[current_id].dist) continue;
            if (current_distance + min_dest_d >= best_dist) break;

            ++node_scans;
            for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                const int connected_id = dst[e];
                const double possible_distance = current_distance + wts[e];
                const double prev_d = (state[connected_id].stamp == stamp) ? state[connected_id].dist : inf;
                if (possible_distance < prev_d) {
                    state[connected_id].dist = possible_distance;
                    state[connected_id].pred = current_id;
                    state[connected_id].stamp = stamp;
                    double target_d = 0.0;
                    if (tl_dest_targets.lookup(connected_id, target_d)) {
                        const double total_d = possible_distance + target_d;
                        if (total_d < best_dist) {
                            best_dist = total_d;
                            best_target = connected_id;
                        }
                    }
                    if (possible_distance + min_dest_d < best_dist) {
                        open_leaves.emplace_back(possible_distance, connected_id);
                        std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.length = best_dist;
        out.node_path = build_path_from_states(state, stamp, best_target);
        return out;
    };

    return run_on_reduced_graph(origin_id, destination_id, {}, run_dijkstra);
}

GraphResult Graph::bidirectional_dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_bidir = [](Graph& level, const CsrGraph& fwd_g, const int32_t*, bool,
                        const std::vector<std::pair<int, double>>& origin_entries,
                        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const bool is_kept = (&fwd_g == &level.get_kept_graph());
        if (is_kept) {
            level.ensure_kept_inverse_graph();
        } else {
            level.ensure_inverse_graph();
        }
        const CsrGraph& inv_g = is_kept ? level.get_kept_inverse_graph() : level.inverse_graph;

        const size_t n = fwd_g.size();
        const double inf = std::numeric_limits<double>::infinity();
        const auto [state, stamp] = tl_bidir_states.acquire(n);

        auto& forward_open = tl_bidir_forward_open;
        auto& backward_open = tl_bidir_backward_open;
        forward_open.clear();
        backward_open.clear();
        const std::greater<> compare;

        double best_dist = inf;
        int meeting_node = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].forward_stamp == stamp) ? state[oid].forward_dist : inf;
            if (odist < prev_d) {
                state[oid].forward_dist = odist;
                state[oid].forward_pred = -1;
                state[oid].forward_stamp = stamp;
                forward_open.emplace_back(odist, oid);
                std::push_heap(forward_open.begin(), forward_open.end(), compare);
            }
        }

        for (const auto& [did, ddist] : dest_entries) {
            const double prev_d = (state[did].backward_stamp == stamp) ? state[did].backward_dist : inf;
            if (ddist < prev_d) {
                state[did].backward_dist = ddist;
                state[did].backward_pred = -1;
                state[did].backward_stamp = stamp;
                backward_open.emplace_back(ddist, did);
                std::push_heap(backward_open.begin(), backward_open.end(), compare);
            }
            if (state[did].forward_stamp == stamp && state[did].backward_stamp == stamp) {
                const double cand = state[did].forward_dist + state[did].backward_dist;
                if (cand < best_dist) {
                    best_dist = cand;
                    meeting_node = did;
                }
            }
        }

        const auto f_off = fwd_g.all_node_first_edge_ids();
        const auto f_dst = fwd_g.all_edge_destination_node_ids();
        const auto f_wts = fwd_g.all_weights();
        const auto b_off = inv_g.all_node_first_edge_ids();
        const auto b_dst = inv_g.all_edge_destination_node_ids();
        const auto b_wts = inv_g.all_weights();

        size_t node_scans = 0;
        while (!forward_open.empty() && !backward_open.empty()) {
            const double top_fwd = forward_open.front().first;
            const double top_bwd = backward_open.front().first;
            if (top_fwd + top_bwd >= best_dist) {
                break;
            }

            if (top_fwd <= top_bwd) {
                std::pop_heap(forward_open.begin(), forward_open.end(), compare);
                const auto [cur_d, u] = forward_open.back();
                forward_open.pop_back();

                if (cur_d == state[u].forward_dist) {
                    ++node_scans;
                    for (int32_t e = f_off[u], end = f_off[u + 1]; e < end; ++e) {
                        const int v = f_dst[e];
                        const double new_d = cur_d + f_wts[e];
                        const double prev_d = (state[v].forward_stamp == stamp) ? state[v].forward_dist : inf;
                        if (new_d < prev_d) {
                            state[v].forward_dist = new_d;
                            state[v].forward_pred = u;
                            state[v].forward_stamp = stamp;
                            if (state[v].backward_stamp == stamp) {
                                const double total_d = new_d + state[v].backward_dist;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = v;
                                }
                            }
                            if (new_d + top_bwd < best_dist) {
                                forward_open.emplace_back(new_d, v);
                                std::push_heap(forward_open.begin(), forward_open.end(), compare);
                            }
                        }
                    }
                }
            } else {
                std::pop_heap(backward_open.begin(), backward_open.end(), compare);
                const auto [cur_d, v] = backward_open.back();
                backward_open.pop_back();

                if (cur_d == state[v].backward_dist) {
                    ++node_scans;
                    for (int32_t e = b_off[v], end = b_off[v + 1]; e < end; ++e) {
                        const int u = b_dst[e];
                        const double new_d = cur_d + b_wts[e];
                        const double prev_d = (state[u].backward_stamp == stamp) ? state[u].backward_dist : inf;
                        if (new_d < prev_d) {
                            state[u].backward_dist = new_d;
                            state[u].backward_pred = v;
                            state[u].backward_stamp = stamp;
                            if (state[u].forward_stamp == stamp) {
                                const double total_d = state[u].forward_dist + new_d;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = u;
                                }
                            }
                            if (new_d + top_fwd < best_dist) {
                                backward_open.emplace_back(new_d, u);
                                std::push_heap(backward_open.begin(), backward_open.end(), compare);
                            }
                        }
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (meeting_node == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.length = best_dist;
        out.node_path = build_bidir_path_from_states(state, stamp, meeting_node);
        return out;
    };

    return run_on_reduced_graph(origin_id, destination_id, {}, run_bidir);
}

// Bucket searches (Dial's algorithm). bucket_ring.hpp explains the bucket width, the ring
// size, the search steps and why the result is right.
GraphResult Graph::dijkstra_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                    std::optional<double> max_edge_weight,
                                    std::optional<double> bucket_width) {
    input_check(origin_id, destination_id);

    auto run_buckets = [max_edge_weight, bucket_width](
        const Graph& level, const CsrGraph& g, const int32_t*, bool,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const auto [largest_finite_weight, median_finite_weight] =
            level.get_largest_and_median_finite_weight(g);
        const auto [width, ring_size, ring_mask] = get_bucket_ring_parameters(
            largest_finite_weight, median_finite_weight, max_edge_weight, bucket_width);

        const size_t n = g.size();
        const double inf = std::numeric_limits<double>::infinity();
        tl_dest_targets.reset(n, dest_entries);
        const auto [state, stamp] = tl_dijkstra_states.acquire(n);

        auto& buckets = tl_forward_buckets;
        BucketRingForOneSearch ring_for_search{buckets, ring_size};

        int64_t min_orig_dist = std::numeric_limits<int64_t>::max();
        size_t nodes_in_buckets = 0;
        double best_dist = inf;
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].stamp == stamp) ? state[oid].dist : inf;
            if (odist < prev_d) {
                state[oid].dist = odist;
                state[oid].pred = -1;
                state[oid].stamp = stamp;
                const int64_t ob = get_start_bucket_number(odist, width);
                buckets[ob & ring_mask].push_back(oid);
                ++nodes_in_buckets;
                if (ob < min_orig_dist) {
                    min_orig_dist = ob;
                }
            }
            double target_d = 0.0;
            if (state[oid].stamp == stamp && tl_dest_targets.lookup(oid, target_d)) {
                const double direct = state[oid].dist + target_d;
                if (direct < best_dist) {
                    best_dist = direct;
                    best_target = oid;
                }
            }
        }

        int64_t current_bucket_number = (nodes_in_buckets == 0) ? 0 : min_orig_dist;
        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        auto& batch = tl_bucket_batch;
        batch.clear();
        size_t node_scans = 0;
        while (nodes_in_buckets > 0) {
            int bucket_idx = static_cast<int>(current_bucket_number & ring_mask);
            while (buckets[bucket_idx].empty()) {
                current_bucket_number++;
                bucket_idx = static_cast<int>(current_bucket_number & ring_mask);
                if (nodes_in_buckets == 0) break;
                if (best_dist < static_cast<double>(current_bucket_number) * width) break;
            }

            if (nodes_in_buckets == 0 || best_dist < static_cast<double>(current_bucket_number) * width) break;

            batch.swap(buckets[bucket_idx]);
            nodes_in_buckets -= batch.size();

            for (int current_id : batch) {
                const double node_distance = state[current_id].dist;
                if (static_cast<int64_t>(node_distance / width) < current_bucket_number) {
                    continue;
                }

                ++node_scans;
                for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                    const int connected_id = dst[e];
                    const double possible_distance = node_distance + wts[e];
                    const double prev_d = (state[connected_id].stamp == stamp) ? state[connected_id].dist : inf;
                    if (possible_distance < prev_d) {
                        state[connected_id].dist = possible_distance;
                        state[connected_id].pred = current_id;
                        state[connected_id].stamp = stamp;
                        double target_d = 0.0;
                        if (tl_dest_targets.lookup(connected_id, target_d)) {
                            const double tot = possible_distance + target_d;
                            if (tot < best_dist) {
                                best_dist = tot;
                                best_target = connected_id;
                            }
                        }
                        if (possible_distance < best_dist) {
                            buckets[static_cast<int64_t>(possible_distance / width) & ring_mask].push_back(connected_id);
                            nodes_in_buckets++;
                        }
                    }
                }
            }
            batch.clear();
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.length = best_dist;
        out.node_path = build_path_from_states(state, stamp, best_target);
        return out;
    };

    return run_on_reduced_graph(origin_id, destination_id, {}, run_buckets);
}

GraphResult Graph::bidirectional_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                         std::optional<double> max_edge_weight,
                                         std::optional<double> bucket_width) {
    input_check(origin_id, destination_id);

    auto run_bidir_buckets = [max_edge_weight, bucket_width](
        Graph& level, const CsrGraph& fwd_g, const int32_t*, bool,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const bool is_kept = (&fwd_g == &level.get_kept_graph());
        if (is_kept) {
            level.ensure_kept_inverse_graph();
        } else {
            level.ensure_inverse_graph();
        }
        const CsrGraph& inv_g = is_kept ? level.get_kept_inverse_graph() : level.inverse_graph;

        const auto [largest_finite_weight, median_finite_weight] =
            level.get_largest_and_median_finite_weight(fwd_g);
        const auto [width, ring_size, ring_mask] = get_bucket_ring_parameters(
            largest_finite_weight, median_finite_weight, max_edge_weight, bucket_width);

        const size_t n = fwd_g.size();
        const double inf = std::numeric_limits<double>::infinity();
        const auto [state, stamp] = tl_bidir_states.acquire(n);

        auto& forward_buckets = tl_forward_buckets;
        auto& backward_buckets = tl_backward_buckets;
        BucketRingForOneSearch forward_ring_for_search{forward_buckets, ring_size};
        BucketRingForOneSearch backward_ring_for_search{backward_buckets, ring_size};

        double best_dist = inf;
        int meeting_node = -1;

        int64_t min_fwd = std::numeric_limits<int64_t>::max();
        size_t fwd_nodes_in_buckets = 0;
        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].forward_stamp == stamp) ? state[oid].forward_dist : inf;
            if (odist < prev_d) {
                state[oid].forward_dist = odist;
                state[oid].forward_pred = -1;
                state[oid].forward_stamp = stamp;
                const int64_t ob = get_start_bucket_number(odist, width);
                forward_buckets[ob & ring_mask].push_back(oid);
                ++fwd_nodes_in_buckets;
                if (ob < min_fwd) {
                    min_fwd = ob;
                }
            }
        }

        int64_t min_bwd = std::numeric_limits<int64_t>::max();
        size_t bwd_nodes_in_buckets = 0;
        for (const auto& [did, ddist] : dest_entries) {
            const double prev_d = (state[did].backward_stamp == stamp) ? state[did].backward_dist : inf;
            if (ddist < prev_d) {
                state[did].backward_dist = ddist;
                state[did].backward_pred = -1;
                state[did].backward_stamp = stamp;
                const int64_t db = get_start_bucket_number(ddist, width);
                backward_buckets[db & ring_mask].push_back(did);
                ++bwd_nodes_in_buckets;
                if (db < min_bwd) {
                    min_bwd = db;
                }
            }
            if (state[did].forward_stamp == stamp && state[did].backward_stamp == stamp) {
                const double cand = state[did].forward_dist + state[did].backward_dist;
                if (cand < best_dist) {
                    best_dist = cand;
                    meeting_node = did;
                }
            }
        }

        int64_t forward_bucket_number = (fwd_nodes_in_buckets == 0) ? 0 : min_fwd;
        int64_t backward_bucket_number = (bwd_nodes_in_buckets == 0) ? 0 : min_bwd;

        const auto f_off = fwd_g.all_node_first_edge_ids();
        const auto f_dst = fwd_g.all_edge_destination_node_ids();
        const auto f_wts = fwd_g.all_weights();
        const auto b_off = inv_g.all_node_first_edge_ids();
        const auto b_dst = inv_g.all_edge_destination_node_ids();
        const auto b_wts = inv_g.all_weights();

        auto& batch = tl_bucket_batch;
        batch.clear();
        size_t node_scans = 0;
        while (fwd_nodes_in_buckets > 0 && bwd_nodes_in_buckets > 0) {
            int fwd_bucket_idx = static_cast<int>(forward_bucket_number & ring_mask);
            while (forward_buckets[fwd_bucket_idx].empty()) {
                forward_bucket_number++;
                fwd_bucket_idx = static_cast<int>(forward_bucket_number & ring_mask);
                if (fwd_nodes_in_buckets == 0) break;
                if (static_cast<double>(forward_bucket_number + backward_bucket_number) * width >= best_dist) break;
            }

            int bwd_bucket_idx = static_cast<int>(backward_bucket_number & ring_mask);
            while (backward_buckets[bwd_bucket_idx].empty()) {
                backward_bucket_number++;
                bwd_bucket_idx = static_cast<int>(backward_bucket_number & ring_mask);
                if (bwd_nodes_in_buckets == 0) break;
                if (static_cast<double>(forward_bucket_number + backward_bucket_number) * width >= best_dist) break;
            }

            if (fwd_nodes_in_buckets == 0 || bwd_nodes_in_buckets == 0 ||
                static_cast<double>(forward_bucket_number + backward_bucket_number) * width >= best_dist) {
                break;
            }

            if (forward_bucket_number <= backward_bucket_number) {
                batch.swap(forward_buckets[fwd_bucket_idx]);
                fwd_nodes_in_buckets -= batch.size();

                for (int u : batch) {
                    if (static_cast<int64_t>(state[u].forward_dist / width) < forward_bucket_number) {
                        continue;
                    }
                    const double cur_d = state[u].forward_dist;
                    ++node_scans;
                    for (int32_t e = f_off[u], end = f_off[u + 1]; e < end; ++e) {
                        const int v = f_dst[e];
                        const double new_d = cur_d + f_wts[e];
                        const double prev_d = (state[v].forward_stamp == stamp) ? state[v].forward_dist : inf;
                        if (new_d < prev_d) {
                            state[v].forward_dist = new_d;
                            state[v].forward_pred = u;
                            state[v].forward_stamp = stamp;
                            if (state[v].backward_stamp == stamp) {
                                const double total_d = new_d + state[v].backward_dist;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = v;
                                }
                            }
                            if (new_d + static_cast<double>(backward_bucket_number) * width < best_dist) {
                                forward_buckets[static_cast<int64_t>(new_d / width) & ring_mask].push_back(v);
                                fwd_nodes_in_buckets++;
                            }
                        }
                    }
                }
            } else {
                batch.swap(backward_buckets[bwd_bucket_idx]);
                bwd_nodes_in_buckets -= batch.size();

                for (int v : batch) {
                    if (static_cast<int64_t>(state[v].backward_dist / width) < backward_bucket_number) {
                        continue;
                    }
                    const double cur_d = state[v].backward_dist;
                    ++node_scans;
                    for (int32_t e = b_off[v], end = b_off[v + 1]; e < end; ++e) {
                        const int u = b_dst[e];
                        const double new_d = cur_d + b_wts[e];
                        const double prev_d = (state[u].backward_stamp == stamp) ? state[u].backward_dist : inf;
                        if (new_d < prev_d) {
                            state[u].backward_dist = new_d;
                            state[u].backward_pred = v;
                            state[u].backward_stamp = stamp;
                            if (state[u].forward_stamp == stamp) {
                                const double total_d = state[u].forward_dist + new_d;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = u;
                                }
                            }
                            if (new_d + static_cast<double>(forward_bucket_number) * width < best_dist) {
                                backward_buckets[static_cast<int64_t>(new_d / width) & ring_mask].push_back(u);
                                bwd_nodes_in_buckets++;
                            }
                        }
                    }
                }
            }
            batch.clear();
        }

        tl_node_scans = node_scans;
        if (meeting_node == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.length = best_dist;
        out.node_path = build_bidir_path_from_states(state, stamp, meeting_node);
        return out;
    };

    return run_on_reduced_graph(origin_id, destination_id, {}, run_bidir_buckets);
}

GraphResult Graph::dijkstra_negative(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                     std::optional<int> cycle_check_iterations) {
    input_check(origin_id, destination_id);

    auto run_negative = [cycle_check_iterations](
        const Graph& level, const CsrGraph& g, const int32_t*, bool,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
        std::vector<int> predecessor(n, -1);

        using PQElement = std::pair<double, int>;
        std::priority_queue<PQElement, std::vector<PQElement>, std::greater<PQElement>> open_leaves;

        for (const auto& [oid, odist] : origin_entries) {
            if (odist < distance_matrix[oid]) {
                distance_matrix[oid] = odist;
                open_leaves.push({odist, oid});
            }
        }

        int cycle_iteration = 0;
        const int check_iterations = std::max(1, cycle_check_iterations.value_or(static_cast<int>(n)));
        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        while (!open_leaves.empty()) {
            const auto [current_distance, current_id] = open_leaves.top();
            open_leaves.pop();

            if (current_distance == distance_matrix[current_id]) {
                cycle_iteration++;
                if (cycle_iteration >= check_iterations) {
                    cycle_iteration = 0;
                    level.cycle_check(predecessor, current_id);
                }

                for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                    const int connected_id = dst[e];
                    const double possible_distance = current_distance + wts[e];
                    if (possible_distance < distance_matrix[connected_id]) {
                        distance_matrix[connected_id] = possible_distance;
                        predecessor[connected_id] = current_id;
                        open_leaves.push({possible_distance, connected_id});
                    }
                }
            }
        }

        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;
        for (const auto& [did, ddist] : dest_entries) {
            if (distance_matrix[did] != std::numeric_limits<double>::infinity()) {
                const double tot = distance_matrix[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.length = best_dist;
        out.node_path = level.reconstruct_path(best_target, predecessor);
        return out;
    };

    ReducedQueryOptions opts;
    opts.allow_negative_weights = true;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_negative);
}

// A* computes the heuristic of a node with one call of heuristic_fn per
// destination node. Above this number of destination nodes, A* is slower than
// Dijkstra on the built-in networks.
constexpr size_t MAX_DESTINATION_NODES_WITH_HEURISTIC = 4;

template <typename EstimateFn>
GraphResult Graph::run_a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                              size_t destination_node_count, EstimateFn&& estimate_to_destination) {
    const bool calls_heuristic = destination_node_count <= MAX_DESTINATION_NODES_WITH_HEURISTIC;
    auto run_astar = [calls_heuristic, &estimate_to_destination](
        const Graph&, const CsrGraph& g, const int32_t* to_orig, bool,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        const double inf = std::numeric_limits<double>::infinity();
        AStarBuffers nested_buffers;
        AStarBuffers& buffers = tl_astar_is_running ? nested_buffers : tl_astar_buffers;
        const auto [state, stamp] = buffers.node_states.acquire(n);
        if (buffers.node_heuristics.size() < n) {
            buffers.node_heuristics.resize(n);
        }
        buffers.queue_entries.clear();
        buffers.dest_targets.reset(n, dest_entries);
        RestoreOnExit restore{tl_astar_is_running};

        auto* node_heuristics = buffers.node_heuristics.data();
        auto& open_leaves = buffers.queue_entries;
        const std::greater<> compare;

        const double smallest_exit_distance = buffers.dest_targets.min_dist;
        auto h_to_dest = [&](int u) -> double {
            if (!calls_heuristic) {
                return smallest_exit_distance;
            }
            const int orig_u = to_orig ? to_orig[u] : u;
            return std::max(smallest_exit_distance, estimate_to_destination(orig_u));
        };

        double best_dist = inf;
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const bool was_reached = (state[oid].stamp == stamp);
            const double prev_d = was_reached ? state[oid].dist : inf;
            if (odist < prev_d) {
                state[oid].dist = odist;
                state[oid].pred = -1;
                state[oid].stamp = stamp;
                if (!was_reached) {
                    node_heuristics[oid] = h_to_dest(oid);
                }
                open_leaves.push_back({odist + node_heuristics[oid], odist, oid});
                std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
            }
            double target_d = 0.0;
            if (state[oid].stamp == stamp && buffers.dest_targets.lookup(oid, target_d)) {
                const double cand = state[oid].dist + target_d;
                if (cand < best_dist) {
                    best_dist = cand;
                    best_target = oid;
                }
            }
        }

        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        size_t node_scans = 0;
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            const auto [key, current_distance, current_id] = open_leaves.back();
            open_leaves.pop_back();

            if (key >= best_dist) {
                break;
            }
            if (current_distance > state[current_id].dist) {
                continue;
            }

            ++node_scans;
            for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                const int connected_id = dst[e];
                const double possible_distance = current_distance + wts[e];
                const bool was_reached = (state[connected_id].stamp == stamp);
                const double prev_d = was_reached ? state[connected_id].dist : inf;
                if (possible_distance < prev_d) {
                    state[connected_id].dist = possible_distance;
                    state[connected_id].pred = current_id;
                    state[connected_id].stamp = stamp;
                    if (!was_reached) {
                        node_heuristics[connected_id] = h_to_dest(connected_id);
                    }

                    double target_d = 0.0;
                    if (buffers.dest_targets.lookup(connected_id, target_d)) {
                        const double tot = possible_distance + target_d;
                        if (tot < best_dist) {
                            best_dist = tot;
                            best_target = connected_id;
                        }
                    }

                    const double connected_key = possible_distance + node_heuristics[connected_id];
                    if (connected_key < best_dist) {
                        open_leaves.push_back({connected_key, possible_distance, connected_id});
                        std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.length = best_dist;
        out.node_path = build_path_from_states(state, stamp, best_target);
        return out;
    };

    return run_on_reduced_graph(origin_id, destination_id, {}, run_astar);
}

GraphResult Graph::a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                          std::function<double(int, int)> heuristic_fn) {
    if (!heuristic_fn) {
        return dijkstra(origin_id, destination_id);
    }

    input_check(origin_id, destination_id);
    const auto destination_entries = get_node_entries(destination_id);
    auto estimate_to_destination = [&heuristic_fn, &destination_entries](int node) -> double {
        double smallest_estimate = std::numeric_limits<double>::infinity();
        for (const auto& [did, ddist] : destination_entries) {
            smallest_estimate = std::min(smallest_estimate, heuristic_fn(node, did) + ddist);
        }
        return smallest_estimate;
    };
    return run_a_star(origin_id, destination_id, destination_entries.size(), estimate_to_destination);
}

GraphResult Graph::a_star_great_circle(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                       const double* latitudes, const double* longitudes, double radius) {
    input_check(origin_id, destination_id);

    struct DestinationPoint {
        double latitude;
        double longitude;
        double cos_latitude;
        double exit_distance;
    };
    std::vector<DestinationPoint> destinations;
    for (const auto& [did, ddist] : get_node_entries(destination_id)) {
        destinations.push_back({latitudes[did], longitudes[did], std::cos(latitudes[did]), ddist});
    }
    auto estimate_to_destination = [latitudes, longitudes, radius, &destinations](int node) -> double {
        const double node_latitude = latitudes[node];
        const double node_longitude = longitudes[node];
        const double cos_node_latitude = std::cos(node_latitude);
        double smallest_estimate = std::numeric_limits<double>::infinity();
        for (const auto& destination : destinations) {
            const double sin_half_latitude_difference = std::sin((destination.latitude - node_latitude) / 2);
            const double sin_half_longitude_difference = std::sin((destination.longitude - node_longitude) / 2);
            const double a = sin_half_latitude_difference * sin_half_latitude_difference
                + cos_node_latitude * destination.cos_latitude
                * (sin_half_longitude_difference * sin_half_longitude_difference);
            const double estimate = 2 * std::asin(std::sqrt(a)) * radius + destination.exit_distance;
            smallest_estimate = std::min(smallest_estimate, estimate);
        }
        return smallest_estimate;
    };
    return run_a_star(origin_id, destination_id, destinations.size(), estimate_to_destination);
}

GraphResult Graph::bellman_ford(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_bf = [](const Graph& level, const CsrGraph& g, const int32_t*, bool,
                     const std::vector<std::pair<int, double>>& origin_entries,
                     const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
        std::vector<int> predecessor(n, -1);

        for (const auto& [oid, odist] : origin_entries) {
            if (odist < distance_matrix[oid]) {
                distance_matrix[oid] = odist;
            }
        }

        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        for (size_t i = 0; i < n; ++i) {
            bool updated = false;
            for (size_t current_id = 0; current_id < n; ++current_id) {
                const double current_distance = distance_matrix[current_id];
                if (current_distance == std::numeric_limits<double>::infinity()) {
                    continue;
                }
                for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                    const int connected_id = dst[e];
                    const double possible_distance = current_distance + wts[e];
                    if (possible_distance < distance_matrix[connected_id]) {
                        distance_matrix[connected_id] = possible_distance;
                        predecessor[connected_id] = static_cast<int>(current_id);
                        updated = true;
                        if (i == n - 1) {
                            throw NegativeCycleException("Graph contains a negative weight cycle");
                        }
                    }
                }
            }
            if (!updated) {
                break;
            }
        }

        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;
        for (const auto& [did, ddist] : dest_entries) {
            if (distance_matrix[did] != std::numeric_limits<double>::infinity()) {
                const double tot = distance_matrix[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.length = best_dist;
        out.node_path = level.reconstruct_path(best_target, predecessor);
        return out;
    };

    ReducedQueryOptions opts;
    opts.allow_negative_weights = true;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_bf);
}

GraphResult Graph::bmssp(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_bmssp = [](const Graph&, const CsrGraph& g, const int32_t*, bool,
                        const std::vector<std::pair<int, double>>& origin_entries,
                        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        // spp_expected::bmssp requires at least 2 nodes; handle trivial 0/1-node cores directly.
        if (n < 2) {
            double best_o = std::numeric_limits<double>::infinity();
            for (const auto& [oid, odist] : origin_entries) {
                if (oid == 0 && odist < best_o) best_o = odist;
            }
            double best_d = std::numeric_limits<double>::infinity();
            for (const auto& [did, ddist] : dest_entries) {
                if (did == 0 && ddist < best_d) best_d = ddist;
            }
            const double tot = best_o + best_d;
            if (!std::isfinite(tot)) {
                throw PathNotFoundException("The origin and destination nodes are not connected.");
            }
            SearchOutput out;
            out.length = tot;
            out.node_path = {0};
            return out;
        }
        const bool multi_source =
            (origin_entries.size() > 1 || (!origin_entries.empty() && origin_entries.front().second != 0.0));

        std::vector<double> distances;
        std::vector<int> preds;

        if (!multi_source && origin_entries.size() == 1) {
            spp_expected::bmssp<double> solver(g.to_rows());
            solver.prepare_graph(false);

            const int src = origin_entries.front().first;
            auto [dist, pred] = solver.execute(src);
            distances = std::move(dist);
            preds = std::move(pred);
        } else {
            std::vector<std::vector<std::pair<int, double>>> augmented = g.to_rows();
            std::vector<std::pair<int, double>> super_edges;
            super_edges.reserve(origin_entries.size());
            for (const auto& [oid, odist] : origin_entries) {
                super_edges.emplace_back(oid, odist);
            }
            augmented.push_back(std::move(super_edges));

            spp_expected::bmssp<double> aug_solver(augmented);
            aug_solver.prepare_graph(false);

            const int super_src = static_cast<int>(augmented.size()) - 1;
            auto [dist, pred] = aug_solver.execute(super_src);

            dist.resize(n);
            pred.resize(n);
            for (size_t i = 0; i < n; ++i) {
                if (pred[i] == super_src) {
                    pred[i] = -1;
                }
            }
            distances = std::move(dist);
            preds = std::move(pred);
        }

        const double solver_inf = std::numeric_limits<double>::max() / 10.0;
        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;

        for (const auto& [did, ddist] : dest_entries) {
            if (distances[did] < solver_inf) {
                const double tot = distances[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        std::vector<int> path;
        int cur = best_target;
        while (true) {
            path.push_back(cur);
            const int p = preds[cur];
            if (p == cur || p == -1) break;
            cur = p;
        }
        std::reverse(path.begin(), path.end());

        SearchOutput out;
        out.length = best_dist;
        out.node_path = std::move(path);
        return out;
    };

    return run_on_reduced_graph(origin_id, destination_id, {}, run_bmssp);
}

GraphResult Graph::cached_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();

    int orig = -1;
    double orig_offset = 0.0;
    bool is_single_origin = false;
    if (std::holds_alternative<int>(origin_id)) {
        orig = std::get<int>(origin_id);
        is_single_origin = true;
    } else if (std::holds_alternative<std::unordered_map<int, double>>(origin_id)) {
        const auto& map = std::get<std::unordered_map<int, double>>(origin_id);
        if (map.size() == 1) {
            orig = map.begin()->first;
            orig_offset = map.begin()->second;
            is_single_origin = true;
        }
    } else if (std::holds_alternative<std::set<int>>(origin_id)) {
        const auto& s = std::get<std::set<int>>(origin_id);
        if (s.size() == 1) {
            orig = *s.begin();
            is_single_origin = true;
        }
    }

    if (!is_single_origin) {
        auto res = dijkstra(origin_id, destination_id);
        if (length_only) {
            res.path.clear();
        }
        return res;
    }

    if (!reduction_) {
        if (cache[orig].predecessors.empty()) {
            cache[orig] = shortest_path_tree(this->graph(), orig);
        }
        return get_tree_path(origin_id, destination_id, cache[orig], length_only);
    }

    // If an external tree was loaded via set_cache(), use it directly.
    if (kept_cache_.find(orig) == kept_cache_.end()) {
        auto it = cache.find(orig);
        if (it != cache.end() && !it->second.predecessors.empty()) {
            if (is_same_chain(origin_id, destination_id)) {
                auto res = dijkstra(origin_id, destination_id);
                if (length_only) {
                    res.path.clear();
                }
                return res;
            }
            return get_tree_path(origin_id, destination_id, it->second, length_only);
        }
    }

    auto run_cached = [this, orig, orig_offset, length_only](
        const Graph&, const CsrGraph& g, const int32_t*, bool want_edges,
        const std::vector<std::pair<int, double>>& kept_orig,
        const std::vector<std::pair<int, double>>& kept_dest) -> SearchOutput {
        auto it = kept_cache_.find(orig);
        if (it == kept_cache_.end()) {
            it = kept_cache_.emplace(orig, kept_shortest_path_tree(g, kept_orig, orig_offset)).first;
        }
        const KeptTreeData& tree = it->second;
        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;
        for (const auto& [did, ddist] : kept_dest) {
            const double td = tree.distances[did];
            if (std::isfinite(td) && std::isfinite(ddist)) {
                const double tot = orig_offset + td + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }
        SearchOutput out;
        out.length = best_dist;
        if (!length_only) {
            out.last_node = best_target;
            if (want_edges) {
                int cur = best_target;
                while (tree.predecessors[cur] != -1) {
                    out.edge_ids.push_back(tree.pred_edges[cur]);
                    cur = tree.predecessors[cur];
                }
                out.first_node = cur;
                std::reverse(out.edge_ids.begin(), out.edge_ids.end());
            } else {
                int cur = best_target;
                while (cur != -1) {
                    out.node_path.push_back(cur);
                    cur = tree.predecessors[cur];
                }
                std::reverse(out.node_path.begin(), out.node_path.end());
            }
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.length_only = length_only;
    opts.allow_second_level = false;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_cached);
}

std::pair<const Graph*, Graph::HierarchyCoreMode> Graph::select_hierarchy_owner() {
    if (!reduction_) {
        return {nullptr, HierarchyCoreMode::Full};
    }
    validate_non_negative_weights();
    // Only build the hierarchy on level 2 when level 2 keeps enough nodes to form a
    // routing skeleton; if level 2 collapses almost the entire level-1 core into one
    // chain, level 1's kept graph is already tiny and avoids chain-wide Dijkstra.
    constexpr size_t MIN_SECOND_LEVEL_KEPT_NODES = 32;
    if (second_level_graph_ && second_level_graph_->reduction_) {
        second_level_graph_->ensure_kept_graph();
        if (second_level_graph_->get_kept_node_ids().size() >= MIN_SECOND_LEVEL_KEPT_NODES) {
            return {second_level_graph_.get(), HierarchyCoreMode::Level2};
        }
    }
    ensure_kept_graph();
    if (!get_kept_node_ids().empty()) {
        return {this, HierarchyCoreMode::Level1};
    }
    return {nullptr, HierarchyCoreMode::Full};
}

std::shared_ptr<CHGraph> Graph::build_ch_hierarchy() {
    ensure_reduction();
    const CHSettings settings = *ch_settings_;
    try {
        const auto [owner, mode] = select_hierarchy_owner();
        ch_core_mode_ = mode;
        if (owner != nullptr) {
            const std::vector<int32_t>* to_orig =
                (mode == HierarchyCoreMode::Level2) ? &get_l2_kept_to_orig() : nullptr;
            ch_graph_ = owner->create_kept_ch_graph(settings.heuristic_fn.call, settings.settled_limit, to_orig);
        } else {
            ch_graph_ = create_ch_graph(settings.heuristic_fn.call, settings.settled_limit);
        }
    } catch (...) {
        remove_contraction_hierarchy();
        throw;
    }
    return ch_graph_;
}

std::shared_ptr<TNRGraph> Graph::build_tnr_hierarchy() {
    ensure_reduction();
    const TNRSettings settings = *tnr_settings_;
    try {
        const auto [owner, mode] = select_hierarchy_owner();
        tnr_core_mode_ = mode;
        if (owner != nullptr) {
            const std::vector<int32_t>* to_orig =
                (mode == HierarchyCoreMode::Level2) ? &get_l2_kept_to_orig() : nullptr;
            tnr_graph_ = owner->create_kept_tnr_graph(
                settings.num_transit_nodes, settings.heuristic_fn.call, settings.settled_limit, to_orig);
        } else {
            tnr_graph_ = create_tnr_graph(
                settings.num_transit_nodes, settings.heuristic_fn.call, settings.settled_limit);
        }
    } catch (...) {
        remove_tnr_hierarchy();
        throw;
    }
    return tnr_graph_;
}

void Graph::prepare(bool prepare_reduction, bool prepare_hierarchy) {
    if (prepare_reduction || prepare_hierarchy) {
        ensure_reduction();
    }
    if (prepare_hierarchy) {
        if (ch_settings_ && ch_graph_ == nullptr) {
            build_ch_hierarchy();
        }
        if (tnr_settings_ && tnr_graph_ == nullptr) {
            build_tnr_hierarchy();
        }
    }
}

std::shared_ptr<CHGraph> Graph::create_contraction_hierarchy(HeuristicCallback heuristic_fn,
                                                             int settled_limit,
                                                             bool lazy) {
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    CHSettings new_settings{std::move(heuristic_fn), settled_limit};
    if (!ch_settings_ || !ch_settings_->matches(new_settings)) {
        ch_settings_ = std::move(new_settings);
        ch_graph_ = nullptr;
        ch_core_mode_ = HierarchyCoreMode::Full;
    }
    if (lazy) {
        return nullptr;
    }
    if (ch_graph_ == nullptr) {
        return build_ch_hierarchy();
    }
    return ch_graph_;
}

void Graph::remove_contraction_hierarchy() {
    auto old_settings = std::move(ch_settings_);
    ch_settings_.reset();
    ch_graph_ = nullptr;
    ch_core_mode_ = HierarchyCoreMode::Full;
}

GraphResult Graph::contraction_hierarchy(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (ch_graph_ == nullptr) {
        if (!ch_settings_) {
            ch_settings_ = CHSettings{};
        }
        build_ch_hierarchy();
    }
    if (ch_core_mode_ != HierarchyCoreMode::Full) {
        ReducedQueryOptions opts;
        opts.length_only = length_only;
        opts.allow_second_level = (ch_core_mode_ == HierarchyCoreMode::Level2);
        auto run_ch = [ch = ch_graph_.get(), length_only](
            const Graph&, const CsrGraph&, const int32_t*, bool,
            const std::vector<std::pair<int, double>>& orig,
            const std::vector<std::pair<int, double>>& dest) -> SearchOutput {
            SearchOutput out;
            out.length = ch->search_entries_edges(
                orig, dest, length_only, out.first_node, out.last_node, out.edge_ids, out.node_path);
            return out;
        };
        return run_on_reduced_graph(origin_id, destination_id, opts, run_ch);
    }
    if (is_same_chain(origin_id, destination_id)) {
        auto res = dijkstra(origin_id, destination_id);
        if (length_only) {
            res.path.clear();
        }
        return res;
    }
    auto res = ch_graph_->search(origin_id, destination_id, length_only);
    if (reduction_ && !length_only) {
        res.path = expand_path(res.path, get_or_build_reduction_with_routes_to_the_boundary());
    }
    return res;
}

std::shared_ptr<TNRGraph> Graph::create_tnr_hierarchy(int num_transit_nodes,
                                                      HeuristicCallback heuristic_fn,
                                                      int settled_limit,
                                                      bool lazy) {
    if (num_transit_nodes < 0) {
        throw std::invalid_argument("num_transit_nodes must be 0 or more.");
    }
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    TNRSettings new_settings{num_transit_nodes, settled_limit, std::move(heuristic_fn)};
    if (!tnr_settings_ || !tnr_settings_->matches(new_settings)) {
        tnr_settings_ = std::move(new_settings);
        tnr_graph_ = nullptr;
        tnr_core_mode_ = HierarchyCoreMode::Full;
    }
    if (lazy) {
        return nullptr;
    }
    if (tnr_graph_ == nullptr) {
        return build_tnr_hierarchy();
    }
    return tnr_graph_;
}

void Graph::remove_tnr_hierarchy() {
    auto old_settings = std::move(tnr_settings_);
    tnr_settings_.reset();
    tnr_graph_ = nullptr;
    tnr_core_mode_ = HierarchyCoreMode::Full;
}

void Graph::set_tnr_graph(std::shared_ptr<TNRGraph> tnr_graph) {
    auto old_settings = std::move(tnr_settings_);
    tnr_settings_.reset();
    tnr_graph_ = tnr_graph;
    tnr_core_mode_ = HierarchyCoreMode::Full;
}

GraphResult Graph::tnr(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (tnr_graph_ == nullptr) {
        if (!tnr_settings_) {
            tnr_settings_ = TNRSettings{};
        }
        build_tnr_hierarchy();
    }
    if (tnr_core_mode_ != HierarchyCoreMode::Full) {
        ReducedQueryOptions opts;
        opts.length_only = length_only;
        opts.allow_second_level = (tnr_core_mode_ == HierarchyCoreMode::Level2);
        auto run_tnr = [tnr = tnr_graph_.get(), length_only](
            const Graph&, const CsrGraph&, const int32_t*, bool,
            const std::vector<std::pair<int, double>>& orig,
            const std::vector<std::pair<int, double>>& dest) -> SearchOutput {
            SearchOutput out;
            out.length = tnr->search_entries_edges(
                orig, dest, length_only, out.first_node, out.last_node, out.edge_ids, out.node_path);
            return out;
        };
        return run_on_reduced_graph(origin_id, destination_id, opts, run_tnr);
    }
    if (is_same_chain(origin_id, destination_id)) {
        auto res = dijkstra(origin_id, destination_id);
        if (length_only) {
            res.path.clear();
        }
        return res;
    }
    auto res = tnr_graph_->search(origin_id, destination_id, length_only);
    if (reduction_ && !length_only) {
        res.path = expand_path(res.path, get_or_build_reduction_with_routes_to_the_boundary());
    }
    return res;
}
