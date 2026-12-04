#pragma once
#include <vector>
#include <unordered_map>
#include <set>
#include <variant>
#include <string>
#include <optional>
#include <memory>
#include <functional>
#include <span>
#include "graph_reduction.hpp"
#include "graph_utils.hpp"

class CHGraph;
class TNRGraph;

class GraphReducer : public GraphUtils {
protected:
    // After reduce(), the graph reads a reduction (graph_reduction.hpp) with the weights of one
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
    // Compact kept-only CSR (nodes 0..K-1 in ascending original-id order), built
    // lazily on first core query or hierarchy build. Kept rows mirror reduced_graph
    // and reduced_inverse_graph with destination ids remapped through node_to_core_id_.
    mutable bool compact_core_built_ = false;
    mutable std::vector<int32_t> kept_node_ids_;
    mutable std::vector<int32_t> node_to_core_id_;
    mutable CsrGraph compact_reduced_graph_;
    mutable CsrGraph compact_reduced_inverse_graph_;
    mutable bool compact_core_hidden_built_ = false;
    mutable std::vector<int32_t> core_hidden_offsets_;
    mutable std::vector<int> core_hidden_nodes_;
    void ensure_compact_core() const;
    void ensure_compact_core_hidden() const;

public:
    virtual ~GraphReducer() = default;

    // Makes the graph read `reduction` with the weights of its metric `metric_id`. The graph
    // keeps the reduction alive. Nothing here reads a whole array of the reduction: the arrays
    // can be the pages of a mapped file. Throws std::invalid_argument when the reduction is not
    // one of a graph of this size, or has no such metric.
    void reduce_with(std::shared_ptr<GraphReduction> reduction, int metric_id);
    const std::shared_ptr<GraphReduction>& get_reduction() const { return reduction_; }

    std::vector<int> expand_path(const std::vector<int>& path) const;
    // The edge of the row of `node_id` to the kept node `kept_node_id` with the smallest weight,
    // the first one of two equal weights, or -1. The row is the one of reduced_inverse_graph if
    // `inverse`: the edge then stands for a route from the kept node.
    int32_t find_reduced_edge(int node_id, int kept_node_id, bool inverse) const;
    // The hidden nodes of an edge of reduced_graph (of reduced_inverse_graph if `inverse`), in
    // the order of the route
    std::vector<int> hidden_nodes_of_edge(int32_t edge_id, bool inverse) const;
    // The hidden nodes of the edge that find_reduced_edge() gives, or no node without this edge
    std::vector<int> hidden_nodes(int node_id, int kept_node_id, bool inverse) const;

    // Getters for python bindings
    bool get_has_reduced_graph() const { return reduction_ != nullptr; }
    const CsrGraph& get_reduced_graph_internal() const { return reduced_graph; }
    const CsrGraph& get_reduced_inverse_graph_internal() const { return reduced_inverse_graph; }
    std::span<const uint8_t> get_is_reduced_internal() const { return is_reduced; }
    std::span<const int32_t> get_reduced_node_chain_ids_internal() const { return reduced_node_chain_ids; }
    // The two reduced graphs as dictionaries, with the smallest weight for each kept node
    std::vector<std::unordered_map<int, double>> get_reduced_graph() const;
    std::vector<std::unordered_map<int, double>> get_reduced_inverse_graph() const;

    // is_same_chain helper
    bool is_same_chain(const NodeIdVariant& origin_id, const std::optional<NodeIdVariant>& destination_id = std::nullopt) const;

    struct InChainSearchResult {
        bool found = false;
        bool has_negative_edge = false;
        GraphResult result;
    };
    // Shortest path strictly inside shared reduced chains (never stepping onto any kept node).
    // When allow_negative is false, stops early on non-negative weights and sets
    // has_negative_edge = true if any scanned reduced edge has negative weight.
    // When allow_negative is true, runs label-correcting Dijkstra with negative-cycle detection
    // (throwing NegativeCycleException on a cycle) strictly inside the shared chains.
    InChainSearchResult search_inside_reduced_chains(
        const NodeIdVariant& origin_id,
        const NodeIdVariant& destination_id,
        bool length_only = false,
        bool allow_negative = false) const;
    // Lower bound (min entry to kept + min exit from kept) on any path visiting a kept node,
    // assuming non-negative weights. Returns +inf if no path can touch a kept node, or -inf
    // if a negative boundary weight is seen.
    double min_core_route_lower_bound(
        const NodeIdVariant& origin_id,
        const NodeIdVariant& destination_id) const;

    // CH / TNR reduction helpers
    std::function<double(CHGraph*, int)> wrap_heuristic(std::function<double(CHGraph*, int)> heuristic_fn = nullptr) const;
    std::shared_ptr<CHGraph> create_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 100) const;
    std::shared_ptr<TNRGraph> create_tnr_graph(int num_transit_nodes = 100, std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 100) const;

    // The marks of the reduction rule `reduction_rule` ("star_triangle", "star_mesh" or
    // "pass_through"), one byte for each node: 1 for a node to reduce. The graph builds no
    // reduction: GeoGraph builds one from the marks. The graph keeps its inverse graph,
    // which build_reduction_from_marks reads, until reset_cache().
    std::vector<uint8_t> mark_reduced_nodes(int iterations, const std::string& reduction_rule,
                                            std::optional<int> max_chain_size = std::nullopt);

    // The reduction of the weights of the graph, as its one metric, from the marks of a reduction
    // rule: one byte for each node, 1 for a reduced node. The kernel reads the edges and the
    // inverse edges that the graph holds, and frees the inverse edges when it has read them. The
    // graph does not read the reduction: GeoGraph calls this method.
    std::shared_ptr<GraphReduction> build_reduction_from_marks(std::span<const uint8_t> node_is_reduced);

    // Marks the nodes with the reduction rule `reduction_rule` ("star_triangle", "star_mesh"
    // or "pass_through"), builds a reduction for the weights of the graph as its one metric,
    // and reads it
    void reduce(int iterations = -1, const std::string& reduction_rule = "star_triangle",
                std::optional<int> max_chain_size = std::nullopt);

    // Override reset_cache to clear reduction data
    void reset_cache() override;
};
