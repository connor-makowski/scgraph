#pragma once
#include <algorithm>
#include <cstdint>
#include <functional>
#include <optional>
#include <span>
#include <string>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>
#include "csr_graph.hpp"
#include "graph_reduction.hpp"
#include "graph_utils.hpp"

// Contraction Hierarchies (CH): fast exact shortest paths on a preprocessed graph.
//
// Preprocessing eliminates nodes in lazy priority order using the level + edge-quotient +
// hop-quotient heuristic over compact active-edge adjacency vectors, running hop-limited
// multi-target witness searches with inline 1-hop checks and relax-time early exit.
// After contraction, internal node IDs are reordered into a cache-friendly topological
// layout (grouping upward search cones contiguously in memory), strictly dominated upward
// arcs are pruned via an upward-triangle pass, and O(1) arc-ID shortcut unpacking tables
// are packed into 8-byte structs separate from the hot search arrays.
//
// Queries run bidirectional upward Dijkstra with a 4-ary indexed priority queue
// (decrease-key in place), 16-bit stamp-reset distance arrays, Stall-on-Demand, and
// template-specialized path tracking so distance-only queries skip all predecessor writes.
class CHGraph {
public:
    struct CHEdge {
        int target;
        int via;  // -1 for an original edge, else the contracted middle node id
        double weight;
    };

    // Packed 8-byte unpacking record stored cold (never touched during distance-only search).
    // When `first >= 0`: shortcut splitting into backward arc `first` and forward arc `second`.
    // When `first < 0`: original base arc with CSR edge id `-1 - first` and external head node `second`.
    struct UnpackArc {
        int32_t first;
        int32_t second;
    };

    // Optional inline expansion context for compact kept-core reduced graphs: expands each
    // base core arc directly from contiguous core-order hidden nodes without intermediate
    // path vectors or binary searches.
    struct CoreExpansionContext {
        const int32_t* core_to_orig = nullptr;
        const int32_t* core_hidden_offsets = nullptr;
        const int* core_hidden_nodes = nullptr;
        int orig_source_node = -1;
        const ReducedGraphArrays* orig_reduced_graph = nullptr;
        const int32_t* orig_entry_core_ids = nullptr;
        const int32_t* orig_entry_edge_ids = nullptr;
        int orig_entry_count = 0;
    };

protected:
    // 4-ary indexed min-heap supporting O(log_4 n) decrease_key and O(remaining) clear.
    class CHMinIDQueue {
    public:
        struct Item {
            int id;
            double key;
        };

        explicit CHMinIDQueue(int n = 0) : pos_(static_cast<size_t>(n), -1) {}

        void ensure_size(int n) {
            if (static_cast<int>(pos_.size()) < n) {
                clear();
                pos_.assign(static_cast<size_t>(n), -1);
            }
        }

        bool empty() const { return heap_.empty(); }
        const Item& peek() const { return heap_[0]; }
        bool contains(int id) const { return pos_[id] != -1; }

        void clear() {
            for (const auto& it : heap_) {
                pos_[it.id] = -1;
            }
            heap_.clear();
        }

        void push(int id, double key) {
            const int idx = static_cast<int>(heap_.size());
            heap_.push_back({id, key});
            pos_[id] = idx;
            sift_up(idx);
        }

        void decrease_key(int id, double key) {
            const int idx = pos_[id];
            heap_[idx].key = key;
            sift_up(idx);
        }

        Item pop() {
            const Item top = heap_[0];
            pos_[top.id] = -1;
            if (heap_.size() == 1) {
                heap_.pop_back();
                return top;
            }
            const Item last = heap_.back();
            heap_.pop_back();
            heap_[0] = last;
            pos_[last.id] = 0;
            sift_down(0);
            return top;
        }

    private:
        std::vector<int> pos_;
        std::vector<Item> heap_;

        void sift_up(int idx) {
            const Item cur = heap_[idx];
            while (idx > 0) {
                const int parent = (idx - 1) >> 2;
                if (heap_[parent].key <= cur.key) {
                    break;
                }
                heap_[idx] = heap_[parent];
                pos_[heap_[idx].id] = idx;
                idx = parent;
            }
            heap_[idx] = cur;
            pos_[cur.id] = idx;
        }

        void sift_down(int idx) {
            const int sz = static_cast<int>(heap_.size());
            const Item cur = heap_[idx];
            for (;;) {
                const int first = (idx << 2) + 1;
                if (first >= sz) {
                    break;
                }
                const int last = std::min(first + 4, sz);
                int best = first;
                double best_key = heap_[first].key;
                for (int c = first + 1; c < last; ++c) {
                    if (heap_[c].key < best_key) {
                        best_key = heap_[c].key;
                        best = c;
                    }
                }
                if (cur.key <= best_key) {
                    break;
                }
                heap_[idx] = heap_[best];
                pos_[heap_[idx].id] = idx;
                idx = best;
            }
            heap_[idx] = cur;
            pos_[cur.id] = idx;
        }
    };

    struct QueryPred {
        int32_t node = -1;
        int32_t arc = -1;
    };

    int nodes_count = 0;
    int total_nodes_count_ = 0;
    std::vector<int> ranks;
    int settled_limit = 100;

    // Cache-optimized topological permutation mapping external node id <-> internal CH id
    // (preserves node_to_int_[u] < node_to_int_[v] for every upward arc u -> v).
    // Dynamically added nodes (id >= nodes_count) keep their external id unchanged.
    std::vector<int> node_to_int_;
    std::vector<int> int_to_node_;

    // Hot Structure-of-Arrays (SoA) CSR upward graphs indexed by internal CH id
    std::vector<int> fwd_offsets_;
    std::vector<int> fwd_targets_;
    std::vector<double> fwd_weights_;
    std::vector<int> bwd_offsets_;
    std::vector<int> bwd_targets_;
    std::vector<double> bwd_weights_;

    // Cold O(1) arc-ID shortcut unpacking tables
    std::vector<UnpackArc> fwd_unpack_;
    std::vector<UnpackArc> bwd_unpack_;

    // Original graph stored in CSR (empty when loaded without original_graph),
    // plus dynamic nodes added via add_node() (node id >= nodes_count).
    CsrGraph orig_csr_;
    bool has_orig_csr_ = false;
    std::vector<std::vector<std::pair<int, double>>> added_out_;
    // Symmetric reverse edges added onto base nodes (< nodes_count) by add_node()
    std::vector<std::tuple<int, int, double>> added_base_edges_;

    // Lazy unordered_map views for serialization and Python property compatibility
    mutable bool maps_built_ = false;
    mutable std::vector<std::unordered_map<int, double>> forward_graph;
    mutable std::vector<std::unordered_map<int, double>> backward_graph;
    mutable std::unordered_map<std::pair<int, int>, int, pair_hash> shortcuts;
    mutable bool orig_map_built_ = false;
    mutable std::vector<std::unordered_map<int, double>> original_graph;

    // Preprocessing scratch state (cleared after preprocess() finishes)
    struct ActiveEdge {
        int target;
        int via;
        int hops;
        int orig_eid;
        double weight;
    };
    struct PendingShortcut {
        int src;
        int dst;
        int via;
        int hops;
        double weight;
    };
    struct UpwardBuildEdge {
        int target;
        int via;
        int orig_eid;
        double weight;
    };
    std::vector<std::vector<ActiveEdge>> active_out_;
    std::vector<std::vector<ActiveEdge>> active_in_;
    std::vector<uint8_t> contracted;
    std::vector<int> contracted_neighbors_;
    std::vector<int> level_;
    int contracted_count = 0;

    mutable std::vector<double> witness_distances_;
    mutable std::vector<uint32_t> witness_seen_stamp_;
    mutable std::vector<int> witness_hops_;
    mutable uint32_t witness_stamp_ = 0;
    mutable std::vector<double> witness_targets_;
    mutable std::vector<uint32_t> witness_target_stamp_;
    mutable std::vector<uint8_t> witness_resolved_;
    mutable uint32_t witness_target_gen_ = 0;
    mutable std::vector<int> witness_target_ids_;
    struct WitnessQueueItem {
        double dist;
        int node;
    };
    mutable std::vector<WitnessQueueItem> witness_heap_;
    mutable std::vector<PendingShortcut> eval_shortcuts_;
    mutable int eval_added_hops_ = 0;
    mutable int eval_cached_node_ = -1;

    // Reusable query scratch buffers (16-bit stamp-reset, O(1) cleanup per query)
    mutable std::vector<double> query_fwd_dist_;
    mutable std::vector<double> query_bwd_dist_;
    mutable std::vector<uint16_t> query_fwd_stamp_;
    mutable std::vector<uint16_t> query_bwd_stamp_;
    mutable std::vector<QueryPred> query_fwd_pred_;
    mutable std::vector<QueryPred> query_bwd_pred_;
    mutable std::vector<int> query_up_arcs_;
    mutable uint16_t query_stamp_ = 0;
    mutable CHMinIDQueue query_fwd_queue_;
    mutable CHMinIDQueue query_bwd_queue_;

    inline int ext_to_int(int ext_id) const {
        return ext_id < nodes_count ? node_to_int_[ext_id] : ext_id;
    }
    inline int int_to_ext(int int_id) const {
        return int_id < nodes_count ? int_to_node_[int_id] : int_id;
    }

    uint16_t next_query_stamp(int min_size) const;
    double get_rank(int node_id) const;
    void witness_search(int start_node, int avoid_node, double max_dist, size_t num_targets) const;
    int evaluate_shortcuts(int node_id) const;
    void preprocess(std::function<double(CHGraph*, int)> heuristic_fn,
                    std::span<const uint8_t> precontracted_mask);
    void finalize_hierarchy(std::vector<std::vector<UpwardBuildEdge>>& upward_fwd,
                            std::vector<std::vector<UpwardBuildEdge>>& upward_bwd,
                            bool optimize_cache,
                            bool prune_triangles);
    void build_csr_from_maps(const std::vector<std::unordered_map<int, double>>& fwd_map,
                             const std::vector<std::unordered_map<int, double>>& bwd_map,
                             const std::unordered_map<std::pair<int, int>, int, pair_hash>& sc_map);
    void ensure_maps_built() const;
    void ensure_original_graph_built() const;

    static int find_sorted_arc(const std::vector<int>& offsets, const std::vector<int>& targets, int u, int v);
    void unpack_fwd_arc(int arc_id, std::vector<int>& out) const;
    void unpack_bwd_arc(int arc_id, std::vector<int>& out) const;
    void unpack_fwd_arc_expanded(int arc_id, const CoreExpansionContext& ctx, std::vector<int>& out) const;
    void unpack_bwd_arc_expanded(int arc_id, const CoreExpansionContext& ctx, std::vector<int>& out) const;
    std::vector<int> reconstruct_ch_path_from_state(int meeting_int) const;
    std::vector<int> reconstruct_core_expanded_path(int meeting_int,
                                                    const CoreExpansionContext& ctx,
                                                    int& out_first_core,
                                                    int& out_last_core) const;

    template <bool TrackPath, bool HasAddedNodes>
    std::pair<double, int> run_bidirectional_search(const std::vector<std::pair<int, double>>& origin_entries,
                                                    const std::vector<std::pair<int, double>>& dest_entries) const;

    template <bool TrackPath>
    std::pair<double, int> run_single_pair_search(int ext_s, int ext_t) const;

public:
    double default_heuristic(int node_id) const;

    // Constructor from unordered_map adjacency lists (public Python / C++ API)
    CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
            int settled_limit = 100,
            std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
            const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph = std::nullopt);

    // Fast internal constructor directly from CsrGraph (avoids map conversion)
    CHGraph(const CsrGraph& graph,
            int settled_limit,
            std::function<double(CHGraph*, int)> heuristic_fn,
            const CsrGraph* inverse_graph,
            std::span<const uint8_t> precontracted_mask = {});

    // Constructor for loading from saved state
    CHGraph(int nodes_count,
            const std::vector<int>& ranks,
            const std::vector<std::unordered_map<int, double>>& forward_graph,
            const std::vector<std::unordered_map<int, double>>& backward_graph,
            const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
            const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
            int settled_limit = 100);

    // Graph modification
    int add_node(const std::unordered_map<int, double>& node_dict = {}, bool symmetric = false);

    // Search
    GraphResult search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const;
    GraphResult search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                               const std::vector<std::pair<int, double>>& dest_entries,
                               bool length_only = false) const;
    GraphResult search_entries_core_expanded(const std::vector<std::pair<int, double>>& origin_entries,
                                             const std::vector<std::pair<int, double>>& dest_entries,
                                             bool length_only,
                                             const CoreExpansionContext& ctx,
                                             int& out_first_core,
                                             int& out_last_core) const;
    GraphResult get_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const {
        return search(origin_id, destination_id, length_only);
    }

    // Accessors for serialization and Python API
    int get_nodes_count() const { return nodes_count; }
    const std::vector<int>& get_ranks() const { return ranks; }
    const std::vector<std::unordered_map<int, double>>& get_forward_graph() const {
        ensure_maps_built();
        return forward_graph;
    }
    const std::vector<std::unordered_map<int, double>>& get_backward_graph() const {
        ensure_maps_built();
        return backward_graph;
    }
    const std::unordered_map<std::pair<int, int>, int, pair_hash>& get_shortcuts() const {
        ensure_maps_built();
        return shortcuts;
    }
    const std::vector<std::unordered_map<int, double>>& get_original_graph() const {
        ensure_original_graph_built();
        return original_graph;
    }
};
