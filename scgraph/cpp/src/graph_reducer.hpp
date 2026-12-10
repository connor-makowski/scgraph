#pragma once
#include <vector>
#include <unordered_map>
#include <variant>
#include <string>
#include <optional>
#include <memory>
#include <atomic>
#include <mutex>
#include <functional>
#include <span>
#include "searches_in_chain.hpp"
#include "graph_reduction.hpp"
#include "graph_utils.hpp"
#include "node_counts_of_chains.hpp"

class CHGraph;
class TNRGraph;
class Graph;

struct ReductionSettings {
    int iterations = -1;
    std::string reduction_rule = "star_mesh";
    int level_count = 1;
    // max_node_count_of_chain_of_each_level holds the chain limit of each level, in order.
    std::vector<std::optional<int32_t>> max_node_count_of_chain_of_each_level = {DEFAULT_MAX_NODE_COUNT_OF_CHAIN};
    // routes_to_the_boundary_of_each_level holds the setting routes_to_the_boundary of each
    // level, in the order of the levels. It has level_count values.
    std::vector<RoutesToTheBoundary> routes_to_the_boundary_of_each_level = {RoutesToTheBoundary::AUTO};
    // max_edge_count_of_node_to_remove_beaten_edges_of_each_level holds the limit of the removal
    // of the beaten edges of each level (graph_reduction.hpp, BEATEN EDGES).
    std::vector<std::optional<int32_t>> max_edge_count_of_node_to_remove_beaten_edges_of_each_level = {0};

    bool operator==(const ReductionSettings&) const = default;
};

// GraphReducer manages the reduction of a Graph: marking nodes with a reduction rule
// (reduction_rules.hpp), reading a GraphReduction (graph_reduction.hpp), maintaining an
// optional second level, and expanding reduced paths back to original nodes.
// scgraph/graph_reducer.py explains the full reduction model and the second level, with examples.
class GraphReducer : public GraphUtils {
protected:
    // Saved settings of create_reduction(), kept across edits and reset_cache().
    // Empty when no reduction is configured, or after remove_reduction().
    std::optional<ReductionSettings> reduction_settings_;

    // After create_reduction(), the graph reads a reduction (graph_reduction.hpp) with the weights of one
    // of its metrics. The reduction is shared: several graphs can read it, each with its metric,
    // and no array is copied.
    // - reduced_graph and reduced_inverse_graph are the two reduced graphs of the reduction with
    //   the weights of the metric `reduction_metric_id_`. A search reads them as it reads any
    //   graph.
    // - is_reduced and reduced_node_chain_ids are the arrays node_is_reduced and node_chain_ids
    //   of the reduction.
    // A row of a reduced graph can hold several edges to one kept node, when the reduction has
    // several metrics. A search reads every edge of a row, so it finds the smallest weight by
    // itself. The code that needs "the edge from a node to a kept node" calls
    // find_reduced_edge(), which takes the edge with the smallest weight of the metric of the
    // graph.
    // Example, on the reduction of graph_reduction.hpp: the row of node 0 has the edges 0 and 1
    // to node 1. A graph that reads the hours (1 and 2) takes edge 0, whose hidden node is
    // node 2. A graph that reads the kg (5 and 3) takes edge 1, whose hidden node is node 3.
    std::shared_ptr<GraphReduction> reduction_;
    int reduction_metric_id_ = 0;
    std::span<const uint8_t> is_reduced;
    std::span<const int32_t> reduced_node_chain_ids;
    CsrGraph reduced_graph;
    CsrGraph reduced_inverse_graph;

    // A chain is a group of reduced nodes joined by edges. A route to the boundary joins a
    // reduced node to a boundary node of its chain, through reduced nodes only.
    // graph_reduction.hpp defines both terms. Some reductions do not contain routes to the
    // boundary. These routes are most of the edges of a reduction. A query uses the routes to
    // the boundary of two nodes at most, its origin and its destination. As a result, a
    // reduction without them uses less memory. A query then finds the necessary routes with a
    // search in a chain (searches_in_chain.hpp). Two calls run such a search:
    // - find_routes_to_the_boundary gives the routes to the boundary of a reduced origin or
    //   destination;
    // - find_hidden_nodes gives the hidden nodes of an edge, with find_hidden_nodes_between.
    // Two readers use the routes to the boundary of all the reduced nodes. They are the
    // connections of the reduced graphs (reduced_graph_connections), and the hierarchies. These
    // readers call get_or_build_reduction_with_routes_to_the_boundary. At its first call, the
    // kernel makes a reduction with routes to the boundary from the same marks, for every
    // reduced node. The graph keeps this reduction in
    // reduction_with_routes_to_the_boundary_ until reset_cache(). The graph then contains two
    // reductions. It uses more memory than a graph with one reduction with routes to the
    // boundary. On a reduction without routes to the boundary, a hierarchy is built on the
    // reduction with routes to the boundary. The path of a hierarchy query then takes its hidden
    // nodes from this reduction too (expand_path).
    // Example: a graph has the edges 0->2 of weight 1, 2->3 of weight 2 and 3->1 of weight 4.
    // Nodes 2 and 3 are reduced, and the reduction has no routes to the boundary. The reduction
    // holds the edge 0->1 of weight 7, whose nearest hidden node is 2. The search from node 2
    // to node 1 inside the chain returns the nodes between its two ends, here node 3.
    // find_hidden_nodes puts node 2 before them. So the hidden nodes of the edge are 2, then 3.
    mutable std::shared_ptr<GraphReduction> reduction_with_routes_to_the_boundary_;

    // Dense kept-node CSR (only the K kept nodes of this level, numbered 0..K-1) used by all
    // reduced-graph searches, hierarchies, and level-2 construction.
    mutable std::mutex kept_cache_mutex_;
    mutable bool kept_graph_built_ = false;
    mutable std::vector<int32_t> kept_node_ids_;
    mutable std::vector<int32_t> node_to_kept_id_;
    mutable CsrGraph kept_graph_;
    mutable std::vector<int32_t> kept_edge_reduction_edge_ids_;
    mutable bool kept_inverse_graph_built_ = false;
    mutable CsrGraph kept_inverse_graph_;
    mutable std::atomic<bool> kept_finite_weights_ready_{false};
    mutable std::pair<double, double> kept_finite_weights_cache_{0.0, 0.0};
    // Lazy per-kept-edge hidden-node cache used when !reduction_->has_routes_to_the_boundary().
    mutable std::vector<int32_t> kept_hidden_start_;
    mutable std::vector<int32_t> kept_hidden_len_;
    mutable std::vector<int> kept_hidden_pool_;
    // Cached N-length second-level marks expanded from second_level_graph_ (which has K_1 nodes).
    mutable std::vector<uint8_t> second_level_marks_expanded_;

    // change_count_ grows at each call of drop_reduction(). Every edit, reset_cache(),
    // reduce_with(), create_reduction() with new settings and remove_reduction() call
    // drop_reduction(), through reset_cache() or directly. So the edges and the reduction of the
    // graph can change only when change_count_ grows. A view of scgraph/array_views.py keeps
    // the last item that it read until change_count_ changes.
    int64_t change_count_ = 0;

    // A reduction can have two levels (scgraph/graph_reducer.py, THE SECOND LEVEL).
    // second_level_graph_ is the graph of the second level, or null for a reduction of one level.
    // - Its nodes keep the node ids of this graph, so searches, A* heuristics and path
    //   expansion work across levels without renumbering nodes. Its edges are the edges of
    //   reduced_graph between kept nodes. The row of a reduced node of this graph is empty.
    // - It reads its own reduction. A search then runs on its reduced graph, and this graph
    //   gives the search its kept nodes around a reduced origin or destination.
    // Example: this graph has 6 nodes, and nodes 4 and 5 are reduced. second_level_graph_ has 6
    // rows. Rows 4 and 5 are empty. Its own reduction can reduce the nodes 0 to 3 only.
    std::shared_ptr<Graph> second_level_graph_;

    // This method builds the graph of the second level and keeps it in second_level_graph_.
    // mark_nodes(second_level_graph) returns the marks of the second level, and the graph of the
    // second level reads the reduction of these marks. `routes_to_the_boundary` and
    // `max_edge_count_of_node_to_remove_beaten_edges` are the settings of the second level. An
    // error leaves this graph not reduced, as an error of the first level does.
    void add_second_level_marked_by(const std::function<std::vector<uint8_t>(Graph&)>& mark_nodes,
                                  RoutesToTheBoundary routes_to_the_boundary,
                                  std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges,
                                  bool skip_if_empty_marks = false,
                                  int min_reduction_percent = 0);

    // Builds the reduction saved in reduction_settings_. On error, forgets reduction_settings_
    // and leaves the graph unreduced.
    void build_configured_reduction();

    // Drops built reduction data without clearing inverse_graph or cached shortest path trees.
    void drop_reduction();

public:
    virtual ~GraphReducer() = default;

    // Makes the graph read `reduction` with the weights of its metric `metric_id`. The graph
    // keeps the reduction alive. Nothing here reads a whole array of the reduction: the arrays
    // can be the pages of a mapped file. Throws std::invalid_argument when the reduction is not
    // one of a graph of this size, or has no such metric.
    void reduce_with(std::shared_ptr<GraphReduction> reduction, int metric_id);
    const std::shared_ptr<GraphReduction>& get_reduction() const { return reduction_; }

    // This method adds the second level of a reduction with level_count = 2. It does nothing when
    // one chain can contain every kept node of the graph. should_add_second_level in
    // reduction_rules.hpp gives the reason. `routes_to_the_boundary` and
    // `max_edge_count_of_node_to_remove_beaten_edges` are the settings of the second level. An error
    // leaves the graph not reduced.
    void add_second_level(int iterations, int32_t max_node_count_of_chain, RoutesToTheBoundary routes_to_the_boundary,
                        std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges,
                        int min_reduction_percent = 0);
    // This method adds a second level from marks, and runs no test. `node_is_reduced` holds the
    // marks of the second level of another graph. That graph has the same kept nodes as this
    // graph, and the same edges between them. `node_is_reduced` has one byte for each node, 1
    // for a node that the second level reduces. The tests of a
    // second level read the edges and not the weights, so these marks fit this graph too.
    // `routes_to_the_boundary` and `max_edge_count_of_node_to_remove_beaten_edges` are the
    // settings of the second level. GeoGraph calls this method for the graph of each metric.
    void add_second_level_from_marks(std::span<const uint8_t> node_is_reduced, RoutesToTheBoundary routes_to_the_boundary,
                                   std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges);
    const std::shared_ptr<Graph>& get_second_level_graph() const { return second_level_graph_; }
    // This method returns the marks of the second level (one byte for each node, 1 for a node
    // that the second level reduces), or no value when this graph has no second level.
    std::optional<std::span<const uint8_t>> get_second_level_marks() const;
    // This method returns the count of the nodes that both levels keep, or no value when this
    // graph has no second level.
    std::optional<int> get_second_level_kept_node_count() const;

    // This method puts the hidden nodes back between each pair of nodes of a path. It takes them
    // from the reduction that the graph reads.
    std::vector<int> expand_path(const std::vector<int>& path) const;
    // This method puts the hidden nodes back between each pair of nodes of a path. It takes them
    // from `reduction`. `reduction` is the reduction that the graph reads, or the second
    // reduction with routes to the boundary. For the path of a hierarchy query, `reduction` is
    // the reduction on which the hierarchy was built
    // (get_or_build_reduction_with_routes_to_the_boundary). So an edge of the path gets the
    // hidden nodes of the route that the hierarchy used.
    std::vector<int> expand_path(const std::vector<int>& path, const GraphReduction& reduction) const;
    // The hidden nodes of an edge of reduced_graph (of reduced_inverse_graph if `inverse`), in
    // the order of the route. The reduction must store routes to the boundary.
    std::vector<int> hidden_nodes_of_edge(int32_t edge_id, bool inverse) const;
    // This method returns the hidden nodes of the edge from `node_id` to the kept node
    // `kept_node_id`. It returns no node when the reduction has no such edge. When `inverse` is
    // true, the edge is an edge of reduced_inverse_graph, and it stands for a route from the kept
    // node to `node_id`. When several edges join the two nodes, the method uses the edge with the
    // smallest weight. `reduction` is the argument of expand_path. On a reduction without routes
    // to the boundary, a search inside a chain gives the hidden nodes.
    std::vector<int> find_hidden_nodes(int node_id, int kept_node_id, bool inverse, const GraphReduction& reduction) const;

    // Getters for python bindings
    bool get_has_reduced_graph() const { return reduction_ != nullptr; }
    int64_t get_change_count() const { return change_count_; }
    // This method returns the reduction that the graph reads, when it has routes to the
    // boundary. Otherwise it returns a reduction with routes to the boundary. The kernel builds
    // this reduction from the same marks at the first call, and the graph keeps it in
    // reduction_with_routes_to_the_boundary_.
    const GraphReduction& get_or_build_reduction_with_routes_to_the_boundary() const;
    // This method returns reduced_graph (reduced_inverse_graph if `inverse`) with the routes to
    // the boundary of every reduced node. Its first call builds the reduction with routes to the
    // boundary when the graph reads a reduction without them, and the graph keeps it.
    CsrGraph get_or_build_reduced_graph_with_routes_to_the_boundary(bool inverse) const;
    std::span<const uint8_t> get_is_reduced_internal() const { return is_reduced; }
    std::span<const int32_t> get_reduced_node_chain_ids_internal() const { return reduced_node_chain_ids; }
    // This method returns the row of `node_id` in reduced_graph. The row is the list of the edges
    // from this node. When `inverse` is true, the method returns the row in reduced_inverse_graph,
    // which is the list of the edges to this node. The row has one edge for each kept node, with
    // the smallest weight. On a reduction without routes to the boundary, the row of a reduced
    // node comes from find_routes_to_the_boundary. So the graph builds no second reduction. The
    // graph must have a reduction.
    std::vector<std::pair<int, double>> get_reduced_row(int node_id, bool inverse) const;
    // The two reduced graphs as dictionaries, with the smallest weight for each kept node
    std::vector<std::unordered_map<int, double>> get_reduced_graph() const;
    std::vector<std::unordered_map<int, double>> get_reduced_inverse_graph() const;

    // is_same_chain helper
    bool is_same_chain(const NodeIdVariant& origin_id, const std::optional<NodeIdVariant>& destination_id = std::nullopt) const;

    // Kept-node CSR helpers used by every reduced-graph search and hierarchy.
    void ensure_kept_graph() const;
    void ensure_kept_inverse_graph() const;
    const CsrGraph& get_reduced_graph_csr() const { return reduced_graph; }
    const CsrGraph& get_reduced_inverse_graph_csr() const { return reduced_inverse_graph; }
    const CsrGraph& get_kept_graph() const { return kept_graph_; }
    const CsrGraph& get_kept_inverse_graph() const { return kept_inverse_graph_; }
    const std::vector<int32_t>& get_kept_node_ids() const { return kept_node_ids_; }
    const std::vector<int32_t>& get_node_to_kept_id() const { return node_to_kept_id_; }
    const std::vector<int32_t>& get_kept_edge_reduction_edge_ids() const { return kept_edge_reduction_edge_ids_; }
    void append_kept_edge_hidden(int32_t kept_edge_id, std::vector<int>& out) const;
    void append_expanded_kept_edges(int first_kept, const std::vector<int32_t>& kept_edge_ids, std::vector<int>& out) const;
    void append_expanded_kept_nodes(const std::vector<int>& kept_nodes, std::vector<int>& out) const;
    void validate_non_negative_weights() const;
    std::function<double(CHGraph*, int)> wrap_heuristic(std::function<double(CHGraph*, int)> heuristic_fn = nullptr) const;
    std::shared_ptr<CHGraph> create_kept_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 500,
                                                  const std::vector<int32_t>* to_orig = nullptr) const;
    std::shared_ptr<TNRGraph> create_kept_tnr_graph(int num_transit_nodes = 100, std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
                                                    int settled_limit = 500, const std::vector<int32_t>* to_orig = nullptr) const;
    std::shared_ptr<CHGraph> create_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 500) const;
    std::shared_ptr<TNRGraph> create_tnr_graph(int num_transit_nodes = 100, std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 500) const;

    // This method returns the marks of the first level of the reduction rule `reduction_rule`
    // ("star_triangle", "star_mesh" or "pass_through"), one byte for each node: 1
    // for a node to reduce. No chain of the marks has more than `max_node_count_of_chain` nodes,
    // when it has a value. The graph builds no reduction: GeoGraph builds one from the marks. The
    // graph keeps its inverse graph, which build_reduction_from_marks reads, until reset_cache().
    std::vector<uint8_t> mark_reduced_nodes(int iterations, const std::string& reduction_rule,
                                            std::optional<int32_t> max_node_count_of_chain);

    // This method builds a reduction from the marks of a reduction rule. The marks are one byte
    // for each node, 1 for a reduced node. The reduction has one metric: the weights of the
    // graph. The kernel build_graph_reduction (graph_reduction.hpp) reads the edges and the
    // inverse edges that the graph holds, and frees the inverse edges when it has read them.
    // `routes_to_the_boundary` and `is_higher_level` are the arguments of
    // build_graph_reduction, which chooses with them whether the reduction has routes to the
    // boundary. `max_edge_count_of_node_to_remove_beaten_edges` is the limit of the removal of
    // the beaten edges (graph_reduction.hpp, BEATEN EDGES). The graph does not read the
    // reduction. GeoGraph calls this method.
    std::shared_ptr<GraphReduction> build_reduction_from_marks(
        std::span<const uint8_t> node_is_reduced, RoutesToTheBoundary routes_to_the_boundary,
        bool is_higher_level, std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges);

    // Configures a reduction and builds it now unless `lazy` is true. Saved settings survive
    // edits and reset_cache() until remove_reduction() is called. The binding checks the settings
    // (read_reduction_settings in graph_bindings.cpp).
    void create_reduction(const ReductionSettings& new_settings = {}, bool lazy = false);

    // Disables the reduction and clears any built reduction and dependent caches.
    void remove_reduction();

    // Builds the configured reduction if it is not yet built. Returns at once when the
    // reduction is already built or not configured.
    void ensure_reduction() {
        if (reduction_ || !reduction_settings_) {
            return;
        }
        build_configured_reduction();
    }

    bool has_reduction_settings() const { return reduction_settings_.has_value(); }
    void clear_reduction_settings() { reduction_settings_.reset(); }

    // Override reset_cache to clear built reduction data while keeping reduction_settings_.
    void reset_cache() override;
};
