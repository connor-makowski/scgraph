// Transit Node Routing (TNR): a contraction hierarchy with a table of distances. The
// docstring of scgraph/transit_node_routing.py explains the data and the query, with an
// example: read it first. This class follows its names and its steps.
#pragma once
#include <vector>
#include <unordered_map>
#include <utility>
#include <set>
#include <optional>
#include <functional>
#include "contraction_hierarchies.hpp"

class TNRGraph : public CHGraph {
private:
    std::set<int> transit_nodes;
    std::unordered_map<std::pair<int, int>, double, pair_hash> distance_table;
    std::vector<std::unordered_map<int, double>> forward_access_nodes;
    std::vector<std::unordered_map<int, double>> backward_access_nodes;

    // Fast lookup cache for queries
    std::vector<int> transit_node_to_local_idx;
    std::vector<double> distance_table_flat;
    int num_transit = 0;
    // The transit id of a transit node is its position in transit_nodes, read from
    // transit_node_to_local_idx. In one query, query_forward_access_[transit_id] is the
    // shortest distance from the origin to this transit node through the access nodes.
    // query_backward_access_ holds the distances from the transit nodes to the destination.
    // Between two queries, every entry is infinity. The two *_transit_ids_ lists hold the
    // transit ids whose entries the query wrote, so that the reset sets only these entries back to infinity. An
    // object runs one query at a time: the binding keeps the interpreter lock during a search.
    mutable std::vector<double> query_forward_access_;
    mutable std::vector<double> query_backward_access_;
    mutable std::vector<int> query_forward_transit_ids_;
    mutable std::vector<int> query_backward_transit_ids_;

    // Helper methods
    void initialize_fast_lookup();
    std::optional<GraphResult> local_search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, double upper_bound, bool length_only) const;

public:
    // Constructor for preprocessing
    TNRGraph(const std::vector<std::unordered_map<int, double>>& graph,
             int settled_limit = 50,
             int num_transit_nodes = 100,
             std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
             const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph = std::nullopt);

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
             int settled_limit = 50);

    // Search
    GraphResult search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const;
    GraphResult get_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const {
        return search(origin_id, destination_id, length_only);
    }
    
    // Accessors for serialization (optional, but good to have)
    const std::set<int>& get_transit_nodes() const { return transit_nodes; }
    const std::unordered_map<std::pair<int, int>, double, pair_hash>& get_distance_table() const { return distance_table; }
    const std::vector<std::unordered_map<int, double>>& get_forward_access_nodes() const { return forward_access_nodes; }
    const std::vector<std::unordered_map<int, double>>& get_backward_access_nodes() const { return backward_access_nodes; }
};
