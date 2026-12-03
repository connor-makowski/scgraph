#pragma once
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
#include "graph_utils.hpp"

// Contraction Hierarchies (CH): fast exact shortest paths on a preprocessed graph.
//
// Preprocessing eliminates nodes in priority order (edge difference + contracted-neighbor
// count + hierarchy level) over compact active-edge adjacency vectors, deleting incident
// edges upon contraction and running stamp-reset, hop-limited witness searches.
//
// Queries run bidirectional upward Dijkstra with stale-entry skipping and Stall-on-Demand
// over flat CSR upward graphs with inline shortcut via-node ids, unpacking paths
// iteratively without hash lookups.
class CHGraph {
public:
    struct CHEdge {
        int target;
        int via;  // -1 for an original edge, else the contracted middle node id
        double weight;
    };

protected:
    int nodes_count = 0;
    int total_nodes_count_ = 0;
    std::vector<int> ranks;
    int settled_limit = 50;

    // Flat CSR upward graphs used at query time (and by TNRGraph)
    std::vector<int> fwd_offsets_;
    std::vector<CHEdge> fwd_edges_;
    std::vector<int> bwd_offsets_;
    std::vector<CHEdge> bwd_edges_;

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
        bool operator>(const WitnessQueueItem& other) const { return dist > other.dist; }
    };
    mutable std::vector<WitnessQueueItem> witness_heap_;
    mutable std::vector<std::optional<std::vector<std::tuple<int, int, double, int>>>> shortcuts_cache_table_;

    // Reusable query scratch buffers (stamp-reset, O(1) cleanup per query)
    struct QueryNodeState {
        double dist = 0.0;
        int parent = -1;
        uint32_t stamp = 0;
    };
    mutable std::vector<QueryNodeState> query_fwd_state_;
    mutable std::vector<QueryNodeState> query_bwd_state_;
    mutable uint32_t query_stamp_ = 0;
    struct QueryQueueItem {
        double dist;
        int node;
        bool operator>(const QueryQueueItem& other) const { return dist > other.dist; }
    };
    mutable std::vector<QueryQueueItem> query_fwd_open_;
    mutable std::vector<QueryQueueItem> query_bwd_open_;

    uint32_t next_query_stamp(int min_size) const;
    double get_rank(int node_id) const;
    void witness_search(int start_node, int avoid_node, double max_dist, size_t num_targets) const;
    std::pair<int, std::vector<std::tuple<int, int, double, int>>> count_shortcuts(int node_id) const;
    void preprocess(std::function<double(CHGraph*, int)> heuristic_fn,
                    std::span<const uint8_t> precontracted_mask);
    void build_csr_from_maps(const std::vector<std::unordered_map<int, double>>& fwd_map,
                             const std::vector<std::unordered_map<int, double>>& bwd_map,
                             const std::unordered_map<std::pair<int, int>, int, pair_hash>& sc_map);
    void ensure_maps_built() const;
    void ensure_original_graph_built() const;

    int find_shortcut_via(int u, int v) const;
    void unpack_edge_into(int u, int v, std::vector<int>& out) const;
    std::vector<int> reconstruct_ch_path_from_state(int meeting_node) const;

public:
    double default_heuristic(int node_id) const;

    // Constructor from unordered_map adjacency lists (public Python / C++ API)
    CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
            int settled_limit = 50,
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
            int settled_limit = 50);

    // Graph modification
    int add_node(const std::unordered_map<int, double>& node_dict = {}, bool symmetric = false);

    // Search
    GraphResult search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const;
    GraphResult search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                               const std::vector<std::pair<int, double>>& dest_entries,
                               bool length_only = false) const;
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
