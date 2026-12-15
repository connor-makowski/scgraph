// CHGraph finds shortest routes with Contraction Hierarchies (CH). A build prepares the graph
// once. Then each query searches only upward from its origin and from its destination.
//
// WORDS
//   ARCHITECTURE.md calls a CHGraph or a TNRGraph a "hierarchy". This class adds four words.
//   The "rank" of a node is its place in the order of contraction, from 0. The "level" of a
//   node (level_) is its depth in the hierarchy, not a level of a reduction. A contraction
//   raises the level of each neighbor above the level of the contracted node. An "arc" is an
//   edge of the hierarchy: a shortcut or an input edge. A "hop" is an input edge that an arc
//   stands for, so an input edge is 1 hop.
//
// WHAT IT ANSWERS
//   search returns the shortest route between an origin and a destination, and its weight.
//   An origin or a destination is a node id, a set of node ids, or start or exit distances.
//   On a reduced graph, Graph builds the hierarchy on the kept nodes only (ARCHITECTURE.md,
//   section 4). The hierarchy numbers them from 0 in the order of their node ids, and Graph
//   translates the node ids of each query and of its path.
//   Example for every part: a ring of five nodes has edges both ways, 0-1: 1, 1-2: 2,
//   2-3: 2, 3-4: 2 and 4-0: 2. The shortest route from node 0 to node 3 is [0, 4, 3]. In the
//   parts below, "a-b" is the arc from node a to node b.
//
// HOW A BUILD GOES
//   1. Order. A priority queue holds the nodes that are not contracted, by importance. A node
//      starts at 0.05 times its count of arcs. The node at the head gets a new importance
//      from heuristic_fn or default_heuristic. With default_heuristic, the build first adds to
//      the value of the next node the rise of its level since the node entered the queue. This
//      sum is a quick estimate of its new importance. If the new value of the head node is above
//      this estimate, the node returns to the queue. Else the node gets the next rank.
//      default_heuristic gives -1 / (1 + level) to a node that needs no shortcut. Else it
//      gives level + shortcuts / (1 + arcs) + hops of the shortcuts / (1 + hops of the arcs),
//      for the arcs into and from the node.
//   2. Contraction. To contract a node v is to remove it from the graph that is left. For arcs
//      u-v and v-w, the build adds a shortcut u-w with the weight of the route u, v, w. It adds
//      no shortcut when a "witness" exists: another route from u to w that is not longer. The
//      arcs of v to the nodes that are left become the upward arcs of v.
//   3. Witness search. A Dijkstra search from u avoids v and the contracted nodes. It stops
//      when each w has a witness, at the weight of the longest route u, v, w, or after it
//      settles settled_limit nodes. It follows no route of more than 6 arcs (kWitnessHopLimit
//      counts arcs, not hops). An early stop can only add a shortcut that is not needed.
//   4. Beaten arcs, in the C++ build only, when settled_limit is 5 or more. An upward arc u-v
//      is "beaten" when a route of two arcs is shorter: up to x and up to v, or up to x and
//      down to v. Such an arc can come from the input graph, or from a witness search that
//      stopped at a limit. The build removes it, but keeps the two arcs of each kept shortcut.
//      Example: upward arcs u-x: 1, x-v: 2 and u-v: 5. The build removes u-v, as 1 + 2 < 5.
//   Example: all nodes start at 0.05 * 4 = 0.2. Each node needs 2 shortcuts and gets
//   0 + 2 / 5 + 4 / 5 = 1.2. Nodes 0 to 3 return to the queue, because 1.2 is above 0.2.
//   Node 4 gets rank 0, because its 1.2 is not above the 1.2 of node 0. Its witness search
//   from node 3 stops at the weight 4, before the route 3, 2, 1, 0 of weight 5. So the build
//   adds the shortcuts 3-0 and 0-3, of weight 4. Then the route 1, 2, 3 (4) is a witness for
//   1, 0, 3 (5). Nodes 0, 1, 2 and 3 need no shortcut and get ranks 1 to 4. No arc is beaten.
//
// HOW THE DATA IS STORED
//   Internal ids. A walk starts at each node that no arc from a lower node reaches. It follows
//   the upward arcs, the node of lowest rank first. The nodes of one walk get consecutive
//   internal ids, so the nodes of one search are near each other in memory. Each arc leads to
//   a higher internal id. node_to_int_ and int_to_node_ convert node ids and internal ids.
//   Rows. The forward arcs of a node lead to nodes of higher rank. The forward arcs of the
//   internal id i are in fwd_targets_ and fwd_weights_, from fwd_offsets_[i] to
//   fwd_offsets_[i + 1] - 1, by increasing target. The backward arcs of a node come from nodes
//   of higher rank, in bwd_* of the same form. fwd_unpack_ and bwd_unpack_ hold the record of
//   each arc: the ids of the two arcs of a shortcut, or the end node of an input edge.
//   Example: here the internal ids are the ranks. fwd_offsets_ is [0, 2, 4, 5, 6, 6],
//   fwd_targets_ is [1, 4, 2, 4, 3, 4] and fwd_weights_ is [2, 2, 1, 4, 2, 2]. Forward arc 3
//   is the shortcut 0-3. Its record holds backward arc 0 (0-4) and forward arc 1 (4-3).
//
// HOW A QUERY GOES
//   1. Two searches. The forward search starts at the origin and follows forward arcs. The
//      backward search starts at the destination and follows backward arcs. Each side keeps
//      a 4-ary heap of nodes by distance, and queues a node only below the best weight.
//   2. Turns. The two sides take turns. A side stops when its heap is empty, or when its head
//      is at the best weight or more. The query ends when both sides stop.
//   3. Meeting. When a side takes a node that the other side has reached, the sum of the two
//      distances is a candidate. The best weight is the smallest candidate.
//   4. Stall test. A side holds the node u at d(u). It reads each arc that its search would
//      follow from a higher node x to u. If d(x) < d(u), and d(x) plus the weight is not
//      above d(u), then u is "stalled": the side does not follow the arcs of u.
//   5. Path. The query follows the parents from the meeting node to both ends, and unpacks
//      each shortcut into its two arcs. On a reduced graph, run_reduced_entries then adds the
//      hidden nodes of each edge of the path (reduced_query.hpp, step 8).
//   Example: from node 0 to node 3. The forward search takes node 0. It reaches node 1 at 1,
//   and node 3 at 4 through the shortcut. The backward search takes node 3: the best weight
//   is 4. The forward search takes node 1, and reaches node 2 at 3. At node 2, the arc 3-2
//   gives 4 + 2 = 6, above 3: node 2 is not stalled. Its arc to node 3 gives 5, not below 4.
//   Both sides stop, and the path [0, 3] unpacks to [0, 4, 3].
//
// WHY THE RESULT IS RIGHT
//   Each arc stands for a route of the input graph with the same weight. So no candidate is
//   below the smallest weight. Each contraction gives each route u, v, w a shortcut or a
//   witness, and so keeps the distances between the nodes that are left. So each pair of
//   nodes joined by a route has a shortest route that goes up in rank, then down. The forward
//   search finds its upward part, and the backward search finds its downward part. No weight
//   is negative, so a side takes its nodes by increasing distance and can stop at the best
//   weight.
//   A beaten arc is on no shortest route, because a shorter route joins its two ends.
//   If d(x) + weight < d(u), d(u) is not the shortest distance to u. A side holds each node of
//   the upward part of a shortest route at its shortest distance. So u is not on this part.
//   If d(x) + weight = d(u), the route through x, a node of higher rank, is as short.
//   A witness can be longer than the route through v by the ratio kMaxRatioOfEqualLengths.
//   So a weight can differ from the weight of a Dijkstra search in its last digits.
//
// THE PURE-PYTHON VERSION
//   scgraph/search/contraction_hierarchies.py follows steps 1 to 3 of HOW A BUILD GOES. It has no
//   internal ids, and it removes no beaten arc. Its query takes the side with the smaller heap
//   head, in place of turns. So the two builds can hold other arcs, but give the same weights.
#pragma once
#include <algorithm>
#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>
#include "csr_graph.hpp"
#include "graph_utils.hpp"

// Two sums of the same weights in another order can differ in their last digits. The
// contraction and the TNR build count a route that is longer by this ratio or less as
// equally long, whatever the scale of the weights. The pure-Python twin is
// _MAX_RATIO_OF_EQUAL_LENGTHS in contraction_hierarchies.py.
inline constexpr double kMaxRatioOfEqualLengths = 1.0 + 1e-12;

class CHGraph {
protected:
    // Packed 8-byte unpacking record stored cold (never read during weight-only searches).
    // When `first >= 0`: shortcut splitting into backward arc `first` and forward arc `second`.
    // When `first <= -2`: original base arc with CSR edge id `-2 - first` and external head `second`.
    // When `first == -1`: original base arc with unknown CSR edge id and external head `second`.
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
    int settled_limit = DEFAULT_SETTLED_LIMIT;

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
    struct UnpackTask {
        int arc_id;
        uint8_t is_fwd;
    };
    mutable std::vector<int> query_up_arcs_;
    mutable std::vector<UnpackTask> query_unpack_stack_;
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
    void unpack_arc_nodes(int arc_id, bool is_fwd, std::vector<int>& out) const;
    bool unpack_arc_edges(int arc_id, bool is_fwd, std::vector<int32_t>& out_edges) const;
    void unpack_fwd_arc(int arc_id, std::vector<int>& out) const;
    void unpack_bwd_arc(int arc_id, std::vector<int>& out) const;
    bool unpack_fwd_arc_edges(int arc_id, std::vector<int32_t>& out_edges) const;
    bool unpack_bwd_arc_edges(int arc_id, std::vector<int32_t>& out_edges) const;
    std::vector<int> reconstruct_ch_path_from_state(int meeting_int) const;
    void reconstruct_ch_edges_from_state(int meeting_int,
                                         int& out_first,
                                         int& out_last,
                                         std::vector<int32_t>& out_edges,
                                         std::vector<int>& out_nodes) const;

    bool is_building_ = false;

    template <bool TrackPath, bool StopAtTransit = false>
    std::pair<double, int> finish_bidirectional_search(uint16_t st, double best_dist, int meeting_int,
                                                       double min_orig_d, double min_dest_d,
                                                       const int* stop_at_transit = nullptr) const;

    template <bool TrackPath>
    std::pair<double, int> run_single_pair_search(int ext_s, int ext_t) const;

    template <bool TrackPath>
    std::pair<double, int> run_bidirectional_search(const std::vector<std::pair<int, double>>& origin_entries,
                                                    const std::vector<std::pair<int, double>>& dest_entries) const;

public:
    // Tag for two-step construction: bindings initialize `self`, mark the Python
    // wrapper ready, then call `build_hierarchy()` so `heuristic_fn` receives `self`.
    struct DeferredBuild {};

    double default_heuristic(int node_id) const;

    CHGraph(DeferredBuild,
            const std::vector<std::unordered_map<int, double>>& graph,
            int settled_limit = DEFAULT_SETTLED_LIMIT,
            const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph = std::nullopt);
    void build_hierarchy(std::function<double(CHGraph*, int)> heuristic_fn = nullptr);

    // Constructor from unordered_map adjacency lists (public Python / C++ API)
    CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
            int settled_limit = DEFAULT_SETTLED_LIMIT,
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
