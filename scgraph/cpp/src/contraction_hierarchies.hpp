// Contraction Hierarchies (CH): shortest paths on a graph prepared once. The docstring of
// scgraph/contraction_hierarchies.py explains the preprocessing and the query, with an
// example: read it first.
//
// Preprocessing contracts nodes in lazy priority order over compact active-edge adjacency
// vectors, using the level + edge-quotient + hop-quotient heuristic and hop-limited
// multi-target witness searches with inline 1-hop checks, relax-time early exit, a 4-ary
// heap, and 32-bit stamp-reset arrays. After contraction, internal node IDs are reordered
// into a cache-friendly topological layout that keeps upward search cones contiguous while
// preserving node_to_int_[u] < node_to_int_[v] for every upward arc u -> v. Strictly
// dominated upward arcs are pruned by a 2-hop triangle pass, and O(1) arc-ID shortcut
// unpacking records are stored cold in 8-byte structs separate from the hot search arrays.
//
// Queries run bidirectional upward Dijkstra with a 4-ary indexed priority queue
// (in-place decrease-key), 16-bit stamp-reset distance arrays, Stall-on-Demand, and
// template-specialized path tracking so length-only queries skip all predecessor writes.
#pragma once
#include <algorithm>
#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <tuple>
#include <unordered_map>
#include <utility>
#include <vector>
#include "csr_graph.hpp"
#include "graph_reduction.hpp"
#include "graph_utils.hpp"

class CHGraph {
public:
    // Optional inline expansion context for compact kept-core reduced graphs: expands each
    // unpacked base core arc directly into original node IDs without intermediate vectors
    // or per-hop binary searches.
    struct CoreExpansionContext {
        const int32_t* core_to_orig = nullptr;
        const int32_t* core_orig_edge_ids = nullptr;
        const ReducedGraphArrays* orig_reduced_graph = nullptr;
        bool has_routes_to_the_boundary = false;
        void (*append_searched_hidden)(const void* reducer, int core_eid, int32_t orig_e, std::vector<int>& out) = nullptr;
        const void* reducer_ptr = nullptr;
        void (*append_origin_leg)(const void* ctx, int first_core, std::vector<int>& out) = nullptr;
        const void* origin_leg_ctx = nullptr;
    };

protected:
    // Packed 8-byte unpacking record stored cold (never read during length-only searches).
    // When `first >= 0`: shortcut splitting into backward arc `first` and forward arc `second`.
    // When `first < 0`: original base arc with CSR edge id `-1 - first` (or -1 if unknown)
    // and external head node `second`.
    struct UnpackArc {
        int32_t first;
        int32_t second;
    };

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
    std::vector<int> ranks;
    int settled_limit = 50;

    // Cache-optimized topological permutation mapping external node id <-> internal CH id.
    // Every upward arc u -> v satisfies node_to_int_[u] < node_to_int_[v].
    std::vector<int> node_to_int_;
    std::vector<int> int_to_node_;

    // Hot Structure-of-Arrays (SoA) CSR upward graphs indexed by internal CH id, with
    // targets sorted in ascending internal id within each row.
    std::vector<int> fwd_offsets_;
    std::vector<int> fwd_targets_;
    std::vector<double> fwd_weights_;
    std::vector<int> bwd_offsets_;
    std::vector<int> bwd_targets_;
    std::vector<double> bwd_weights_;

    // Cold O(1) arc-ID shortcut unpacking tables.
    std::vector<UnpackArc> fwd_unpack_;
    std::vector<UnpackArc> bwd_unpack_;

    // Original graph stored in CSR when built from a CsrGraph (shared view, zero copy).
    CsrGraph orig_csr_;
    bool has_orig_csr_ = false;

    // Lazy views for serialization and Python property access.
    mutable bool external_views_built_ = false;
    mutable CsrGraph forward_graph_;
    mutable CsrGraph backward_graph_;
    mutable std::unordered_map<std::pair<int, int>, int, pair_hash> shortcuts;
    mutable bool orig_map_built_ = false;
    mutable std::vector<std::unordered_map<int, double>> original_graph;

    // Preprocessing scratch state (freed after preprocess() finishes).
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
    std::vector<int> level_;

    mutable std::vector<double> witness_distances_;
    mutable std::vector<uint32_t> witness_seen_stamp_;
    mutable std::vector<int> witness_hops_;
    mutable uint32_t witness_stamp_ = 0;
    mutable std::vector<double> witness_targets_;
    mutable std::vector<uint32_t> witness_target_stamp_;
    mutable std::vector<uint8_t> witness_resolved_;
    mutable uint32_t witness_target_gen_ = 0;
    struct WitnessQueueItem {
        double dist;
        int node;
    };
    mutable std::vector<WitnessQueueItem> witness_heap_;
    mutable std::vector<PendingShortcut> eval_shortcuts_;
    mutable int eval_added_hops_ = 0;
    mutable int eval_cached_node_ = -1;

    // Reusable query scratch buffers (16-bit stamp-reset, O(1) cleanup per query).
    // An object runs one query at a time: the binding holds the GIL during a search.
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

    uint16_t next_query_stamp() const;
    void witness_search(int start_node, int avoid_node, double max_dist, size_t num_targets) const;
    int evaluate_shortcuts(int node_id) const;
    void preprocess(std::function<double(CHGraph*, int)> heuristic_fn);
    void finalize_hierarchy(std::vector<std::vector<UpwardBuildEdge>>& upward_fwd,
                            std::vector<std::vector<UpwardBuildEdge>>& upward_bwd,
                            bool optimize_cache,
                            bool prune_triangles);
    void build_soa_from_csr(const CsrGraph& fwd_csr,
                            const CsrGraph& bwd_csr,
                            const std::unordered_map<std::pair<int, int>, int, pair_hash>& sc_map);
    void ensure_external_views_built() const;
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

    template <bool TrackPath>
    std::pair<double, int> finish_bidirectional_search(uint16_t st, double best_dist, int meeting_int) const;

    template <bool TrackPath>
    std::pair<double, int> run_single_pair_search(int ext_s, int ext_t) const;

    template <bool TrackPath>
    std::pair<double, int> run_bidirectional_search(const std::vector<std::pair<int, double>>& origin_entries,
                                                    const std::vector<std::pair<int, double>>& dest_entries) const;

public:
    double default_heuristic(int node_id) const;

    // Constructor from unordered_map adjacency lists (public Python / C++ API)
    CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
            int settled_limit = 50,
            std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
            const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph = std::nullopt);

    // Internal constructor directly from CsrGraph (avoids map conversion)
    CHGraph(const CsrGraph& graph,
            int settled_limit,
            std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
            const CsrGraph* inverse_graph = nullptr);

    // Constructor for loading from saved state
    CHGraph(int nodes_count,
            const std::vector<int>& ranks,
            CsrGraph forward_graph,
            CsrGraph backward_graph,
            const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
            const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
            int settled_limit = 50);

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

    // Accessors for serialization and Python properties
    int get_nodes_count() const { return nodes_count; }
    const std::vector<int>& get_ranks() const { return ranks; }
    const CsrGraph& get_forward_graph() const {
        ensure_external_views_built();
        return forward_graph_;
    }
    const CsrGraph& get_backward_graph() const {
        ensure_external_views_built();
        return backward_graph_;
    }
    const std::unordered_map<std::pair<int, int>, int, pair_hash>& get_shortcuts() const {
        ensure_external_views_built();
        return shortcuts;
    }
    const std::vector<std::unordered_map<int, double>>& get_original_graph() const {
        ensure_original_graph_built();
        return original_graph;
    }
};
