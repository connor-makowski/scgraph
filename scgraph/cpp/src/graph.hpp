#pragma once
#include <cstdint>
#include <vector>
#include <unordered_map>
#include <set>
#include <functional>
#include <optional>
#include <variant>
#include <memory>
#include "graph_utils.hpp"
#include "graph_reducer.hpp"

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
struct HeuristicCallback {
    std::function<double(CHGraph*, int)> call = nullptr;
    void* handle = nullptr;
    std::function<bool(void*, void*)> equals = nullptr;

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
    int settled_limit = 50;

    bool matches(const CHSettings& other) const {
        return settled_limit == other.settled_limit && heuristic_fn.matches(other.heuristic_fn);
    }
};

struct TNRSettings {
    int num_transit_nodes = 100;
    int settled_limit = 50;
    HeuristicCallback heuristic_fn;

    bool matches(const TNRSettings& other) const {
        return num_transit_nodes == other.num_transit_nodes &&
               settled_limit == other.settled_limit &&
               heuristic_fn.matches(other.heuristic_fn);
    }
};

class Graph : public GraphReducer {
private:
    enum class HierarchyCoreMode : uint8_t { Full, Level1, Level2 };
    std::shared_ptr<CHGraph> ch_graph_ = nullptr;
    std::shared_ptr<TNRGraph> tnr_graph_ = nullptr;
    HierarchyCoreMode ch_core_mode_ = HierarchyCoreMode::Full;
    HierarchyCoreMode tnr_core_mode_ = HierarchyCoreMode::Full;
    std::optional<CHSettings> ch_settings_;
    std::optional<TNRSettings> tnr_settings_;
    std::pair<const Graph*, HierarchyCoreMode> select_compact_core_owner();
    std::shared_ptr<CHGraph> build_ch_hierarchy();
    std::shared_ptr<TNRGraph> build_tnr_hierarchy();
    static std::optional<GraphResult> search_same_chain_intra(
        const Graph& level,
        const std::vector<std::pair<int, double>>& orig_entries,
        const std::vector<std::pair<int, double>>& dest_entries,
        bool length_only
    );
    template <typename Hierarchy>
    GraphResult run_single_level_compact_hierarchy(
        const Graph& level,
        const std::vector<std::pair<int, double>>& input_orig,
        const std::vector<std::pair<int, double>>& input_dest,
        bool length_only,
        const Hierarchy& hierarchy
    );
    template <typename Hierarchy>
    GraphResult run_compact_core_hierarchy(
        const NodeIdVariant& origin_id,
        const NodeIdVariant& destination_id,
        bool length_only,
        const Hierarchy& hierarchy,
        bool on_second_level
    );
    // The largest and the median finite weight of the graph that is not reduced, empty until
    // a bucket search computes them
    std::optional<std::pair<double, double>> finite_weights_cache_;
    std::pair<double, double> get_largest_and_median_finite_weight(const CsrGraph& g);

    // This method answers a query with the search `query_fn`. On a reduced graph, it gives the
    // search the kept nodes around a reduced origin or destination, and it expands the path.
    // query_fn(graph_of_the_level, searched_graph, origin, destination) runs one search.
    // `graph_of_the_level` is the graph object whose rows the search reads. It is this graph, or
    // the graph of its second level. `searched_graph` is the graph or the reduced graph of this
    // object. `bidirectional` is true for a search from the two ends. `uses_caller_graph` is
    // true for a search that reads data of the caller's graph object, as cached_shortest_path
    // reads the trees of its cache. Such a search runs on this graph and never descends into
    // second_level_graph_.
    template <typename QueryFn>
    GraphResult run_query_with_reducer(
        const NodeIdVariant& origin_id,
        const NodeIdVariant& destination_id,
        QueryFn&& query_fn,
        bool bidirectional = false,
        bool uses_caller_graph = false
    );
    // The A* search of a_star and a_star_great_circle. It calls
    // estimate_to_destination(node) only when destination_node_count is at most
    // MAX_DESTINATION_NODES_WITH_HEURISTIC (graph.cpp).
    template <typename EstimateFn>
    GraphResult run_a_star(
        const NodeIdVariant& origin_id,
        const NodeIdVariant& destination_id,
        size_t destination_node_count,
        EstimateFn&& estimate_to_destination
    );
    // Shortest path tree of get_shortest_path_tree, on the graph g
    TreeData shortest_path_tree(const CsrGraph& g,
                                const NodeIdVariant& origin_id) const;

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

    // Tree algorithms
    TreeData get_shortest_path_tree(const NodeIdVariant& origin_id);
    GraphResult get_tree_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, const TreeData& tree_data, bool length_only = false);

    // Shortest path algorithms
    GraphResult dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id);
    GraphResult bidirectional_dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id);
    GraphResult dijkstra_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                 std::optional<double> max_edge_weight = std::nullopt,
                                 std::optional<double> bucket_width = std::nullopt);
    GraphResult bidirectional_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                      std::optional<double> max_edge_weight = std::nullopt,
                                      std::optional<double> bucket_width = std::nullopt);
    GraphResult dijkstra_negative(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                  std::optional<int> cycle_check_iterations = std::nullopt);
    GraphResult a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                      std::function<double(int, int)> heuristic_fn = nullptr);
    // A* with the great-circle distance as its heuristic, for
    // GeoGraph.haversine. The compiler inlines the formula, so the search does
    // not call a std::function for each node. The template run_a_star is
    // defined in graph.cpp, which holds its thread-local buffers.
    GraphResult a_star_great_circle(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                    const double* latitudes, const double* longitudes, double radius);
    GraphResult bellman_ford(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id);
    GraphResult bmssp(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id);

    // Cached shortest path
    GraphResult cached_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false);

    // Build configured derived structures that are not yet built.
    void prepare(bool prepare_reduction = true, bool prepare_hierarchy = true);

    // Contraction Hierarchies
    std::shared_ptr<CHGraph> create_contraction_hierarchy(HeuristicCallback heuristic_fn = {},
                                                          int settled_limit = 50,
                                                          bool lazy = false);
    void remove_contraction_hierarchy();
    std::shared_ptr<CHGraph> get_ch_graph() const { return ch_graph_; }
    bool has_ch_settings() const { return ch_settings_.has_value(); }
    void* get_ch_heuristic_handle() const { return ch_settings_ ? ch_settings_->heuristic_fn.handle : nullptr; }
    GraphResult contraction_hierarchy(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false);

    // Transit Node Routing
    std::shared_ptr<TNRGraph> create_tnr_hierarchy(int num_transit_nodes = 100,
                                                   HeuristicCallback heuristic_fn = {},
                                                   int settled_limit = 50,
                                                   bool lazy = false);
    void remove_tnr_hierarchy();
    std::shared_ptr<TNRGraph> get_tnr_graph() const { return tnr_graph_; }
    bool has_tnr_settings() const { return tnr_settings_.has_value(); }
    void* get_tnr_heuristic_handle() const { return tnr_settings_ ? tnr_settings_->heuristic_fn.handle : nullptr; }
    void set_tnr_graph(std::shared_ptr<TNRGraph> tnr_graph);
    GraphResult tnr(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false);
};
