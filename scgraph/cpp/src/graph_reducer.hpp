#pragma once
#include <vector>
#include <unordered_map>
#include <set>
#include <variant>
#include <string>
#include <optional>
#include <memory>
#include <functional>
#include "graph_utils.hpp"

class CHGraph;
class TNRGraph;

class GraphReducer : public GraphUtils {
protected:
    bool has_reduced_graph = false;
    std::vector<bool> is_reduced;
    std::vector<int> reduced_node_chain_ids;
    CsrGraph reduced_graph;
    CsrGraph reduced_inverse_graph;
    // The hidden nodes of the edges of the two reduced graphs. Each array has one number for each
    // edge, by edge id: the nearest hidden node of the edge, which is the hidden node of its route
    // next to the node of its row.
    // - reduced_edge_next_hidden_node_ids: for an edge of the row of node a in reduced_graph, to the
    //   kept node b, the node after a on the route from a to b.
    // - reduced_inverse_edge_previous_hidden_node_ids: for an edge of the row of node b in
    //   reduced_inverse_graph, from the kept node a, the node before b on the route from a to b.
    // The number is -1 when the route has no hidden node: it is one edge of the original graph.
    // A hidden node is a reduced node, and its row has an edge to the same kept node (from it, in
    // reduced_inverse_graph). So hidden_nodes() reads the number of an edge, goes to the row of
    // this node, and stops at -1.
    // Example, on the graph of graph_reducer.py, where nodes 4 and 5 are reduced: the path [4, 1]
    // uses the edge to node 1 of the row of node 4 in reduced_graph. The number of this edge is 5.
    // In the row of node 5, the number of the edge to node 1 is -1. So the edge hides [5]. In
    // reduced_inverse_graph, the row of node 5 has an edge from node 0 with the number 4, and the
    // row of node 4 has an edge from node 0 with the number -1. So the route from 0 to 5 hides [4].
    std::vector<int32_t> reduced_edge_next_hidden_node_ids;
    std::vector<int32_t> reduced_inverse_edge_previous_hidden_node_ids;
    double reduced_max_edge_weight = 0.0;

public:
    virtual ~GraphReducer() = default;

    std::vector<int> expand_path(const std::vector<int>& path) const;
    // Hidden nodes of the reduced edge node -> root, or root -> node if inverse
    std::vector<int> hidden_nodes(int node, int root, bool inverse) const;

    // Getters for python bindings
    bool get_has_reduced_graph() const { return has_reduced_graph; }
    const CsrGraph& get_reduced_graph_internal() const { return reduced_graph; }
    const CsrGraph& get_reduced_inverse_graph_internal() const { return reduced_inverse_graph; }
    const std::vector<bool>& get_is_reduced_internal() const { return is_reduced; }
    const std::vector<int>& get_reduced_node_chain_ids_internal() const { return reduced_node_chain_ids; }
    const std::vector<int32_t>& get_reduced_edge_next_hidden_node_ids_internal() const { return reduced_edge_next_hidden_node_ids; }
    const std::vector<int32_t>& get_reduced_inverse_edge_previous_hidden_node_ids_internal() const { return reduced_inverse_edge_previous_hidden_node_ids; }
    std::vector<std::unordered_map<int, double>> get_reduced_graph() const;
    std::vector<std::unordered_map<int, double>> get_reduced_inverse_graph() const;

    // is_same_chain helper
    bool is_same_chain(const NodeIdVariant& origin_id, const std::optional<NodeIdVariant>& destination_id = std::nullopt) const;

    // CH / TNR reduction helpers
    std::function<double(CHGraph*, int)> wrap_heuristic(std::function<double(CHGraph*, int)> heuristic_fn = nullptr) const;
    std::shared_ptr<CHGraph> create_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 50) const;
    std::shared_ptr<TNRGraph> create_tnr_graph(int num_transit_nodes = 100, std::function<double(CHGraph*, int)> heuristic_fn = nullptr, int settled_limit = 50) const;

    // reduce method. `rule` names the function that marks the nodes to reduce:
    // "edge_difference" or "pass_through"
    void reduce(int iterations = -1, const std::string& rule = "edge_difference");

    // Override reset_cache to clear reduction data
    void reset_cache() override;
};
