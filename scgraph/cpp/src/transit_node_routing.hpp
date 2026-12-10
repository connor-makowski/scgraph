// Transit Node Routing (TNR): a contraction hierarchy with a table of distances. The
// docstring of scgraph/transit_node_routing.py explains the data and the query, with an
// example: read it first.
//
// Preprocessing selects the top-ranked nodes as transit nodes, computes their exact
// all-pairs distance table (plus meeting nodes and parent/arc pointers) entirely within
// the small transit subgraph of the CH, and computes dominance-pruned forward/backward
// access-node tables alongside 128-bit search-space locality bitmasks and exact sorted
// search-space cones (Arz-Luxen-Sanders, 2013) in parallel via run_tasks_on_threads.
//
// Queries evaluate the flat CSR access-node table in O(|A_f| * |A_b|), skip the local CH
// search whenever the 128-bit masks or sorted cones are disjoint (provably no local path
// exists), and reconstruct global paths directly via the winning transit pair (s -> t_f -> t_b -> t).
#pragma once
#include <cstdint>
#include <functional>
#include <optional>
#include <set>
#include <unordered_map>
#include <utility>
#include <vector>
#include "contraction_hierarchies.hpp"

class TNRGraph : public CHGraph {
private:
    struct SpaceMask {
        uint64_t lo = 0;
        uint64_t hi = 0;
    };

    std::set<int> transit_nodes;
    std::vector<int> transit_nodes_vec_;
    std::vector<int> transit_node_to_local_idx;
    std::vector<int> int_transit_to_local_;
    std::vector<double> distance_table_flat;
    int num_transit = 0;

    // Flat CSR access-node tables storing (local_transit_idx, distance).
    std::vector<int> fwd_access_offsets_;
    std::vector<std::pair<int, double>> fwd_access_entries_;
    std::vector<int> bwd_access_offsets_;
    std::vector<std::pair<int, double>> bwd_access_entries_;

    // 128-bit search-space locality bitmasks + distance-bearing search-space cones
    // (Arz-Luxen-Sanders exact locality filter: bitmask rejects fast, distance-sorted
    // cones eliminate false positives and resolve distance-only local queries directly).
    std::vector<SpaceMask> fwd_space_mask_;
    std::vector<SpaceMask> bwd_space_mask_;
    std::vector<int> fwd_cone_offsets_;
    std::vector<std::pair<int, double>> fwd_cone_entries_;
    std::vector<int> bwd_cone_offsets_;
    std::vector<std::pair<int, double>> bwd_cone_entries_;

    // Precomputed CH transit-subgraph paths for O(hops) global path reconstruction.
    // up_fwd_parent_[i * num_transit + m] = local parent of transit m in upward CH from transit i
    // up_fwd_arc_[i * num_transit + m] = CH forward arc id from parent to m
    // up_bwd_parent_[j * num_transit + m] = local parent of transit m in downward CH to transit j
    // up_bwd_arc_[j * num_transit + m] = CH backward arc id from parent to m
    // transit_meeting_local_[i * num_transit + j] = local index of meeting transit node (-1 if none)
    std::vector<int> up_fwd_parent_;
    std::vector<int> up_fwd_arc_;
    std::vector<int> up_bwd_parent_;
    std::vector<int> up_bwd_arc_;
    std::vector<int> transit_meeting_local_;
    std::vector<double> transit_ch_dist_;

    // Lazy unordered_map caches for serialization and Python properties.
    mutable bool tnr_maps_built_ = false;
    mutable std::unordered_map<std::pair<int, int>, double, pair_hash> distance_table;
    mutable std::vector<std::unordered_map<int, double>> forward_access_nodes;
    mutable std::vector<std::unordered_map<int, double>> backward_access_nodes;

    // Reusable stamp-reset scratch buffers for multi-terminal TNR queries.
    // An object runs one query at a time: the binding holds the GIL during a search.
    struct AccessBest {
        double total = 0.0;
        int endpoint = -1;
        double leg_dist = 0.0;
        uint32_t stamp = 0;
    };
    mutable std::vector<AccessBest> query_f_best_;
    mutable std::vector<AccessBest> query_b_best_;
    mutable std::vector<int> query_f_active_;
    mutable std::vector<int> query_b_active_;
    mutable std::vector<std::pair<double, int>> query_f_sorted_;
    mutable std::vector<std::pair<double, int>> query_b_sorted_;
    mutable uint32_t access_stamp_ = 0;
    uint32_t next_access_stamp() const;
    mutable std::vector<double> query_orig_dist_;
    mutable std::vector<uint32_t> query_orig_stamp_;
    mutable std::vector<double> query_cone_min_fwd_;
    mutable std::vector<uint32_t> query_cone_stamp_;
    mutable uint32_t node_query_stamp_ = 0;
    uint32_t next_node_query_stamp() const;

    void init_tnr(int num_transit_nodes);
    void build_transit_tables();
    void build_access_nodes_and_masks(bool compute_access_nodes);
    void build_access_csr_from_maps();
    void ensure_tnr_maps_built() const;

    std::pair<double, int> local_search_meeting(const std::vector<std::pair<int, double>>& origin_entries,
                                                const std::vector<std::pair<int, double>>& dest_entries,
                                                double upper_bound,
                                                bool length_only) const;
    std::optional<GraphResult> local_search(const std::vector<std::pair<int, double>>& origin_entries,
                                            const std::vector<std::pair<int, double>>& dest_entries,
                                            double upper_bound,
                                            bool length_only) const;
    bool reconstruct_access_leg(int start_node,
                                int target_transit,
                                double target_dist,
                                bool forward,
                                std::vector<int>& out_arcs) const;
    std::optional<std::vector<int>> reconstruct_transit_path(int origin_node,
                                                             int tf_local,
                                                             double df,
                                                             int tb_local,
                                                             double db,
                                                             int dest_node) const;
    bool reconstruct_transit_edges(int origin_node,
                                   int tf_local,
                                   double df,
                                   int tb_local,
                                   double db,
                                   int dest_node,
                                   std::vector<int32_t>& out_edges,
                                   std::vector<int>& out_nodes) const;
    double search_entries_core(const std::vector<std::pair<int, double>>& origin_entries,
                               const std::vector<std::pair<int, double>>& dest_entries,
                               bool length_only,
                               bool want_edges,
                               int& out_first,
                               int& out_last,
                               std::vector<int32_t>& out_edges,
                               std::vector<int>& out_nodes) const;

public:
    // Constructor for preprocessing from unordered_map adjacency lists
    TNRGraph(const std::vector<std::unordered_map<int, double>>& graph,
             int settled_limit = 500,
             int num_transit_nodes = 100,
             std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
             const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph = std::nullopt);

    // Internal constructor directly from CsrGraph
    TNRGraph(const CsrGraph& graph,
             int settled_limit,
             int num_transit_nodes,
             std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
             const CsrGraph* inverse_graph = nullptr);

    // Constructor for loading from saved state
    TNRGraph(int nodes_count,
             const std::vector<int>& ranks,
             CsrGraph forward_graph,
             CsrGraph backward_graph,
             const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
             const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
             const std::set<int>& transit_nodes,
             const std::unordered_map<std::pair<int, int>, double, pair_hash>& distance_table,
             const std::vector<std::unordered_map<int, double>>& forward_access_nodes,
             const std::vector<std::unordered_map<int, double>>& backward_access_nodes,
             int settled_limit = 500);

    // Search
    GraphResult search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const;
    GraphResult search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                               const std::vector<std::pair<int, double>>& dest_entries,
                               bool length_only = false) const;
    double search_entries_edges(const std::vector<std::pair<int, double>>& origin_entries,
                                const std::vector<std::pair<int, double>>& dest_entries,
                                bool length_only,
                                int& out_first,
                                int& out_last,
                                std::vector<int32_t>& out_edges,
                                std::vector<int>& out_nodes) const;
    GraphResult get_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const {
        return search(origin_id, destination_id, length_only);
    }

    // Accessors for serialization and Python properties
    const std::set<int>& get_transit_nodes() const { return transit_nodes; }
    const std::unordered_map<std::pair<int, int>, double, pair_hash>& get_distance_table() const {
        ensure_tnr_maps_built();
        return distance_table;
    }
    const std::vector<std::unordered_map<int, double>>& get_forward_access_nodes() const {
        ensure_tnr_maps_built();
        return forward_access_nodes;
    }
    const std::vector<std::unordered_map<int, double>>& get_backward_access_nodes() const {
        ensure_tnr_maps_built();
        return backward_access_nodes;
    }
};
