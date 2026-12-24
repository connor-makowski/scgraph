#pragma once
#include <cstdint>
#include <vector>
#include <unordered_map>
#include <set>
#include <functional>
#include <optional>
#include <span>
#include <variant>
#include <memory>
#include "graph_utils.hpp"
#include "graph_reducer.hpp"
#include "reduced_query.hpp"

#include "contraction_hierarchies.hpp"
#include "transit_node_routing.hpp"

// Number of node scans of the last search in this thread. A node scan is one pass over the
// edges of one node. Dijkstra, A* and bucket searches count them. Empty if no such search
// ran since reset_node_scans.
void reset_node_scans();
std::optional<size_t> get_last_node_scans();

// Optional callback for CH and TNR contraction ordering. A binding layer uses `handle`
// to trace Python callables during cyclic garbage collection. It uses `equals` to
// compare them with Python equality without including Python headers in graph.hpp.
// `call` gives the heuristic a raw pointer to the hierarchy that is being built, and the
// heuristic may keep the Python object of that pointer. The Graph calls
// `share_built_hierarchy` once the hierarchy is built: that object then owns a share of the
// hierarchy, and stays valid after the Graph drops the hierarchy.
struct HeuristicCallback {
    std::function<double(CHGraph*, int)> call = nullptr;
    void* handle = nullptr;
    std::function<bool(void*, void*)> equals = nullptr;
    std::function<void(const std::shared_ptr<CHGraph>&)> share_built_hierarchy = nullptr;

    bool matches(const HeuristicCallback& other) const {
        if (!call && !other.call) {
            return true;
        }
        if (!call || !other.call) {
            return false;
        }
        if (handle != nullptr && other.handle != nullptr && equals) {
            return equals(handle, other.handle);
        }
        return false;
    }
};

struct CHSettings {
    HeuristicCallback heuristic_fn;
    int settled_limit = DEFAULT_SETTLED_LIMIT;

    bool matches(const CHSettings& other) const {
        return settled_limit == other.settled_limit && heuristic_fn.matches(other.heuristic_fn);
    }
};

struct TNRSettings {
    int num_transit_nodes = 100;
    int settled_limit = DEFAULT_SETTLED_LIMIT;
    HeuristicCallback heuristic_fn;

    bool matches(const TNRSettings& other) const {
        return num_transit_nodes == other.num_transit_nodes &&
               settled_limit == other.settled_limit &&
               heuristic_fn.matches(other.heuristic_fn);
    }
};

class Graph : public GraphReducer {
private:
    struct KeptTreeData {
        std::vector<int> predecessors;
        std::vector<int32_t> pred_edges;
        std::vector<double> distances;
    };

    std::shared_ptr<CHGraph> ch_graph_ = nullptr;
    std::shared_ptr<TNRGraph> tnr_graph_ = nullptr;
    // 0 = full/unreduced graph, 1 = level 1 kept graph, 2 = level 2 kept graph, ...
    int ch_hierarchy_level_ = 0;
    int tnr_hierarchy_level_ = 0;
    std::optional<CHSettings> ch_settings_;
    std::optional<TNRSettings> tnr_settings_;
    std::unordered_map<int, KeptTreeData> kept_cache_;
    // Composed kept_id -> root original node_id mapping for higher levels (built lazily once).
    mutable std::atomic<bool> kept_to_root_orig_ready_{false};
    mutable std::vector<int32_t> kept_to_root_orig_;

    std::pair<const Graph*, int> select_hierarchy_owner();
    std::shared_ptr<CHGraph> build_ch_hierarchy();
    std::shared_ptr<TNRGraph> build_tnr_hierarchy();
    // The largest and the median finite weight of the graph that is not reduced, empty until
    // a bucket search computes them
    mutable std::optional<std::pair<double, double>> finite_weights_cache_;
    std::pair<double, double> get_largest_and_median_finite_weight(const CsrGraph& g) const;

    // Unified outer reducer wrapper (implemented via reduced_query.hpp).
    template <typename SearchFn>
    GraphResult run_on_reduced_graph(
        const NodeIdVariant& origin_id,
        const NodeIdVariant& destination_id,
        const ReducedQueryOptions& options,
        SearchFn&& search_fn
    );
    // The A* search of a_star and a_star_great_circle. It calls
    // estimate_to_destination(node) only when destination_node_count is at most
    // MAX_DESTINATION_NODES_WITH_HEURISTIC (graph.cpp).
    template <typename EstimateFn>
    GraphResult run_a_star(
        const NodeIdVariant& origin_id,
        const NodeIdVariant& destination_id,
        size_t destination_node_count,
        EstimateFn&& estimate_to_destination,
        bool weight_only = false
    );
    // Shortest path tree of get_shortest_path_tree, on the graph g
    TreeData shortest_path_tree(const CsrGraph& g,
                                const NodeIdVariant& origin_id) const;
    // One end of a query, with its entries on each level (find_route_weights explains them).
    // entries_on_each_level[i] holds node ids of levels[i]. Its last item holds the kept ids of
    // the last level, so it has one item more than levels.
    struct EndOnEachLevel {
        std::vector<const Graph*> levels;
        std::vector<std::vector<std::pair<int, double>>> entries_on_each_level;
    };
    EndOnEachLevel find_entries_on_each_level(std::vector<std::pair<int, double>> entries_of_the_end,
                                                  bool is_destination) const;
    // The route of cached_shortest_path, with the trees of the two maps given: the call reads
    // the tree of the origin there, and adds it when it is missing. trees holds the trees of a
    // graph without a reduction. kept_trees holds the trees of a reduced graph, on the kept
    // graph of the level that max_descent_levels gives: 0 gives level 1, and -1 gives the last
    // level (ReducedQueryOptions). Every call with one map gives the same max_descent_levels.
    GraphResult find_route_with_trees(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                      bool weight_only, int max_descent_levels,
                                      std::unordered_map<int, KeptTreeData>& kept_trees,
                                      std::unordered_map<int, TreeData>& trees);
    static KeptTreeData kept_shortest_path_tree(
        const CsrGraph& g,
        const std::vector<std::pair<int, double>>& origin_entries,
        double offset_to_subtract
    );

public:
    // A graph without nodes: load_csr gives it its edges
    Graph() = default;
    // Replace the adjacency with edges stored by origin (CSR), as in a .scgraph file, each
    // node with its edges in the order a search visits them. The edges are read in place if an
    // owner keeps them alive, else copied. Throws std::invalid_argument for arrays that are not
    // edges by origin, or an edge to a node outside the graph
    void load_csr(const int32_t* node_first_edge_ids, const int32_t* edge_destination_node_ids, const double* weights, int n, int64_t m,
                  std::shared_ptr<const void> owner = nullptr);

    // Override reset_cache to clear all built caches in memory while keeping saved settings.
    void reset_cache() override;
    // Clear selected built caches in memory while keeping saved settings.
    // Clearing `reduction` also clears `hierarchy` and `shortest_path_trees`.
    void reset_cache_targets(bool reset_reduction, bool reset_hierarchy, bool reset_shortest_path_trees);
    std::unordered_map<int, TreeData> materialize_cache() const;
    void set_cache(std::unordered_map<int, TreeData> new_cache) {
        kept_cache_.clear();
        GraphUtils::set_cache(std::move(new_cache));
    }
    const std::vector<int32_t>& get_kept_to_root_orig(const int32_t* parent_to_orig) const;

    // Tree algorithms
    TreeData get_shortest_path_tree(const NodeIdVariant& origin_id);
    // The path of a tree, given as its origin, its predecessors and its weights. The two arrays
    // are read in place, and only on the nodes of the path. A predecessor that is not in the
    // graph, or a cycle, throws std::invalid_argument.
    GraphResult get_tree_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                              const NodeIdVariant& tree_origin_id, std::span<const int> predecessors,
                              std::span<const double> weights, bool weight_only = false) const;

    // Shortest path algorithms
    GraphResult dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only = false);
    GraphResult bidirectional_dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                       bool weight_only = false);
    GraphResult dijkstra_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                 std::optional<double> max_edge_weight = std::nullopt,
                                 std::optional<double> bucket_width = std::nullopt,
                                 bool weight_only = false);
    GraphResult bidirectional_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                      std::optional<double> max_edge_weight = std::nullopt,
                                      std::optional<double> bucket_width = std::nullopt,
                                      bool weight_only = false);
    GraphResult dijkstra_negative(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                  std::optional<int> cycle_check_iterations = std::nullopt,
                                  bool weight_only = false);
    GraphResult a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                      std::function<double(int, int)> heuristic_fn = nullptr,
                      bool weight_only = false);
    // A* with the great-circle distance as its heuristic, for
    // GeoGraph.haversine. The compiler inlines the formula, so the search does
    // not call a std::function for each node. The template run_a_star is
    // defined in graph.cpp, which holds its thread-local buffers.
    GraphResult a_star_great_circle(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                    const double* latitudes, const double* longitudes, double radius,
                                    bool weight_only = false);
    GraphResult bellman_ford(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                             bool weight_only = false);

    // Cached shortest path
    GraphResult cached_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only = false);
    // The weight of the shortest route from each origin to each destination, or infinity. A
    // route to a destination may end at any of its node ids. Each destination holds one valid
    // node id or more. route_weights.cpp explains the algorithm.
    std::vector<std::vector<double>> find_route_weights(
        const std::vector<int>& origin_ids, const std::vector<std::vector<int>>& node_ids_of_each_destination);
    // The path of the shortest route from the origin to each destination, or an empty path
    // when no route joins them. The call builds its own tree of the origin: it reads no tree of
    // the cache and adds none.
    std::vector<std::vector<int>> find_paths_from_origin(
        int origin_id, const std::vector<std::vector<int>>& node_ids_of_each_destination);

    // Build configured derived structures that are not yet built.
    void prepare(bool prepare_reduction = true, bool prepare_hierarchy = true);

    // Contraction Hierarchies
    std::shared_ptr<CHGraph> create_contraction_hierarchy(HeuristicCallback heuristic_fn = {},
                                                          int settled_limit = DEFAULT_SETTLED_LIMIT,
                                                          bool lazy = false);
    void remove_contraction_hierarchy();
    std::shared_ptr<CHGraph> get_ch_graph() const { return ch_graph_; }
    bool has_ch_settings() const { return ch_settings_.has_value(); }
    void* get_ch_heuristic_handle() const { return ch_settings_ ? ch_settings_->heuristic_fn.handle : nullptr; }
    GraphResult contraction_hierarchy(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only = false);

    // Transit Node Routing
    std::shared_ptr<TNRGraph> create_tnr_hierarchy(int num_transit_nodes = 100,
                                                   HeuristicCallback heuristic_fn = {},
                                                   int settled_limit = DEFAULT_SETTLED_LIMIT,
                                                   bool lazy = false);
    void remove_tnr_hierarchy();
    std::shared_ptr<TNRGraph> get_tnr_graph() const { return tnr_graph_; }
    bool has_tnr_settings() const { return tnr_settings_.has_value(); }
    void* get_tnr_heuristic_handle() const { return tnr_settings_ ? tnr_settings_->heuristic_fn.handle : nullptr; }
    GraphResult tnr(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only = false);
};
