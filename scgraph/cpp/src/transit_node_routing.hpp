// TNRGraph finds shortest routes with Transit Node Routing (TNR). TNR is a contraction
// hierarchy (CH, contraction_hierarchies.hpp) with a table of distances between its
// most important nodes.
//
// WHAT IT ANSWERS
//   search gives the shortest route from an origin to a destination, with the inputs and
//   the result of CHGraph::search. With weight_only, the result holds the weight and an
//   empty path. When no route exists, search throws PathNotFoundException.
//   Example: a ring of four nodes has edges both ways 0-1: 2, 0-3: 3, 1-2: 6 and 2-3: 7.
//   A heuristic_fn that returns the node id gives the ranks 0, 1, 2, 3, and the shortcuts
//   1-3 and 3-1, of length 5. Take 2 transit nodes. From node 0 to node 1, search gives
//   [0, 1], of length 2. From node 0 to node 2, it gives [0, 1, 2], of length 8.
//
// TERMS
//   A "transit node" is one of the num_transit_nodes nodes of highest rank.
//   An "upward search" from a node is the forward search of a CH query, run to the end.
//   It reads the edges to higher ranks and uses the stall rule of the CH query. It does
//   not scan the edges of a transit node.
//   The "access nodes" of a node are the transit nodes that its upward search reaches,
//   with their distances. An access node is dropped when another access node, plus the
//   table, gives a route that is not longer.
//   The "distance table" gives the shortest distance from each transit node to each other.
//   A route is "local" when its highest node is not a transit node. "Locality" is the
//   question whether a local route can be shorter than the routes through the table.
//   The forward "cone" of a node lists the nodes that its upward search settles and does
//   not stall, except the transit nodes. The backward cone does the same on the edges
//   from higher ranks.
//   Example on the ring: the transit nodes are 3 and 2. The forward access nodes of node
//   0 are 3 at 3, and 2 at 8 (through node 1, at 2 + 6). The forward cone of node 0 is
//   node 0 at 0 and node 1 at 2. The backward cone of node 1 is node 1 at 0.
//
// HOW THE DATA IS STORED
//   The access nodes and the cones are flat arrays with an array of offsets: the entries
//   of node u go from offsets[u] to offsets[u + 1]. distance_table_flat holds the table,
//   row by row, by position of the transit node in transit_nodes_vec_.
//   A cone entry is a pair (internal id of the node in the CH, upward distance), 16 bytes.
//   The upward search settles the nodes in order of distance, so a cone is sorted by
//   distance. The distance lets a query compute a local length from two cones alone.
//   A cone holds at most kMaxStoredConeSize (256) entries, so at most 4 KiB. A cone with
//   more nodes is stored as one entry (-1, 0), and a query then runs a local CH search.
//   Each node also has a 128-bit "mask" for each direction. Each node of the cone sets one
//   bit, chosen by a hash of its internal id, also above the cap. A transit node has an
//   empty cone and an empty mask.
//   Example on the ring, with node ids in place of internal ids: fwd_cone_offsets_ is
//   [0, 2, 3, 3, 3], and fwd_cone_entries_ is [(0, 0), (1, 2), (1, 0)].
//
// HOW A BUILD RUNS
//   1. CHGraph builds the hierarchy, and init_tnr selects the transit nodes.
//   2. build_transit_tables runs two Dijkstra searches from each transit node, one on the
//      edges to higher ranks and one on the edges from higher ranks. Both read only the
//      transit nodes. The table gets the smallest sum of two distances at a common node.
//      Transit nodes have the highest ranks, so an upward route from one stays on them.
//   3. build_access_nodes_and_masks runs the two upward searches of every node, on several
//      threads. They give the access nodes, the cones and the masks.
//   A load from saved state reads the transit nodes, the table and the access nodes from
//   the file. It runs steps 2 and 3, and keeps the table and the access nodes of the file.
//   Example on the ring: from node 2, the first search reaches node 3 at 7. From node 3,
//   the second search stays at node 3, at 0. The table gives 7 from node 2 to node 3.
//
// HOW A QUERY RUNS
//   For one origin s and one destination t:
//   1. Table lookup. Each forward access node a of s and backward access node b of t give
//      d(s, a) + table(a, b) + d(b, t). The smallest sum is the "table length".
//   2. Masks. If the forward mask of s and the backward mask of t share no bit, no local
//      route exists, and the table length is the answer.
//   3. Cap. If a cone is above the cap, a local CH search runs, with the table length as
//      its first best length.
//   4. Cones. The query marks each node of the forward cone of s with its distance. It
//      then reads the backward cone of t. A marked node gives a local length, the sum of
//      its two distances. Each scan stops at the first distance that is not below the best
//      length, because the next distances are not lower.
//   5. With weight_only, the smallest length of steps 1 and 4 is the answer. Without it,
//      a local length below the table length starts a local CH search, which gives the
//      path. Otherwise, the path goes through the best pair of access nodes.
//   With several origins or destinations, or start and exit distances, the steps are the
//   same. Each distance then includes the start or exit distance of its node.
//   Example on the ring, from 0 to 1. Step 1 gives 3 + 0 + 5 = 8 through node 3, the
//   smallest of 8, 14, 16 and 20. In step 4, node 1 is in both cones, at 2 and at 0, so
//   the local length is 2. From 0 to 2, node 2 is a transit node: its mask is empty, and
//   step 2 gives 8 + 0 + 0 = 8 through node 2.
//
// WHY THE RESULT IS RIGHT
//   Each length of steps 1 and 4 is the length of a real route, so no answer is too short.
//   The hierarchy has a shortest route that goes up in rank, then down. Its highest node
//   is m.
//   - m is a transit node. The route meets a first transit node a and a last one b. The
//     access nodes and the table give a sum that is not above the length of this route.
//   - m is not a transit node. Every node of the route ranks below m, so no transit node
//     is on it. m is in both cones, and the sum of its distances is the shortest length.
//     A scan stops before m only if one distance of m is already not below the best.
//   A node of both cones sets the same bit in both masks. So masks with no common bit
//   prove that no local route exists. Above the cap, the local CH search replaces step 4.
//
// THE PURE-PYTHON VERSION
//   scgraph/search/transit_node_routing.py stores each cone as a set of node ids, without
//   distances, without a cap and without masks. When a forward cone and a backward cone
//   share a node, it runs the local search, also with weight_only. Both builds give the
//   same lengths. With weight_only and start or exit distances, the C++ cones add the same
//   numbers in another order, so a length may differ in its last bit.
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
    std::vector<int> int_transit_to_local_;
    std::vector<double> distance_table_flat;
    int num_transit = 0;

    // Flat CSR access-node tables storing (local_transit_idx, distance).
    std::vector<int> fwd_access_offsets_;
    std::vector<std::pair<int, double>> fwd_access_entries_;
    std::vector<int> bwd_access_offsets_;
    std::vector<std::pair<int, double>> bwd_access_entries_;

    // 128-bit locality masks and distance-sorted cones. The mask rejects distant pairs fast,
    // and the cones resolve distance-only local queries without a local CH search.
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
    mutable std::vector<int> query_transit_fwd_arcs_;
    mutable std::vector<int> query_transit_bwd_arcs_;
    mutable std::vector<int> query_access_leg_arcs_;

    void init_tnr(int num_transit_nodes);
    void build_transit_tables();
    void build_access_nodes_and_masks(bool compute_access_nodes);
    void build_access_csr_from_maps();
    void ensure_tnr_maps_built() const;

    std::pair<double, int> local_search_meeting(const std::vector<std::pair<int, double>>& origin_entries,
                                                const std::vector<std::pair<int, double>>& dest_entries,
                                                double upper_bound,
                                                bool weight_only) const;
    bool reconstruct_access_leg(int start_node,
                                int target_transit,
                                double target_dist,
                                bool forward,
                                std::vector<int>& out_arcs) const;
    bool collect_transit_arcs(int origin_node,
                              int tf_local,
                              double df,
                              int tb_local,
                              double db,
                              int dest_node,
                              std::vector<int>& out_fwd_arcs,
                              std::vector<int>& out_bwd_arcs) const;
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
                               bool weight_only,
                               bool want_edges,
                               int& out_first,
                               int& out_last,
                               std::vector<int32_t>& out_edges,
                               std::vector<int>& out_nodes) const;

public:
    TNRGraph(DeferredBuild,
             const std::vector<std::unordered_map<int, double>>& graph,
             int settled_limit = DEFAULT_SETTLED_LIMIT,
             int num_transit_nodes = 100,
             const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph = std::nullopt);
    void build_tnr_hierarchy(int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn = nullptr);

    // Constructor for preprocessing from unordered_map adjacency lists
    TNRGraph(const std::vector<std::unordered_map<int, double>>& graph,
             int settled_limit = DEFAULT_SETTLED_LIMIT,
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
             int settled_limit = DEFAULT_SETTLED_LIMIT);

    // Search
    GraphResult search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only = false) const;
    GraphResult search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                               const std::vector<std::pair<int, double>>& dest_entries,
                               bool weight_only = false) const;
    double search_entries_edges(const std::vector<std::pair<int, double>>& origin_entries,
                                const std::vector<std::pair<int, double>>& dest_entries,
                                bool weight_only,
                                int& out_first,
                                int& out_last,
                                std::vector<int32_t>& out_edges,
                                std::vector<int>& out_nodes) const;
    GraphResult get_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only = false) const {
        return search(origin_id, destination_id, weight_only);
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
