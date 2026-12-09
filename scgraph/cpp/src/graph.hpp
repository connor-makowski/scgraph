#pragma once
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

class Graph : public GraphReducer {
private:
    std::shared_ptr<CHGraph> ch_graph_ = nullptr;
    std::shared_ptr<TNRGraph> tnr_graph_ = nullptr;
    // The largest and the median finite weight of the graph that is not reduced, empty until
    // a bucket search computes them
    std::optional<std::pair<double, double>> finite_weights_cache_;
    std::pair<double, double> get_largest_and_median_finite_weight(const CsrGraph& g);
    double resolve_max_edge_weight(const CsrGraph& g, std::optional<double> max_edge_weight);
    double resolve_bucket_width(const CsrGraph& g, std::optional<double> bucket_width, double max_weight);

    // This method answers a query with the search `query_fn`. On a reduced graph, it gives the
    // search the kept nodes around a reduced origin or destination, and it expands the path.
    // query_fn(graph_of_the_level, searched_graph, origin, destination) runs one search.
    // `graph_of_the_level` is the graph object whose rows the search reads. It is this graph, or
    // the graph of its next level. `searched_graph` is the graph or the reduced graph of this
    // object. `bidirectional` is true for a search from the two ends. `uses_caller_graph` is
    // true for a search that reads data of the caller's graph object, as cached_shortest_path
    // reads the trees of its cache. Such a search runs on this graph and never descends into
    // next_level_graph_.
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

    // Override reset_cache to also clear ch_graph and tnr_graph
    void reset_cache() override;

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

    // Contraction Hierarchies
    std::shared_ptr<CHGraph> create_contraction_hierarchy(std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 50);
    GraphResult contraction_hierarchy(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false);

    // Transit Node Routing
    std::shared_ptr<TNRGraph> create_tnr_hierarchy(int num_transit_nodes = 100, std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 50);
    void set_tnr_graph(std::shared_ptr<TNRGraph> tnr_graph);
    GraphResult tnr(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false);
};
