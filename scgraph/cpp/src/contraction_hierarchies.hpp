// Contraction Hierarchies (CH): shortest paths on a graph prepared once. The docstring of
// scgraph/contraction_hierarchies.py explains the preprocessing and the query, with an
// example: read it first. This class follows its names and its steps.
#pragma once
#include <vector>
#include <unordered_map>
#include <utility>
#include <string>
#include <functional>
#include <optional>
#include <tuple>
#include <queue>
#include "graph_utils.hpp"

class CHGraph {
protected:
    int nodes_count;
    std::vector<int> ranks;
    // forward_graph_[u] holds the edges from u to the nodes of higher rank, and
    // backward_graph_[w] holds the edges into w from the nodes of higher rank, as in
    // contraction_hierarchies.py. Each is a CsrGraph (csr_graph.hpp): the compressed sparse
    // rows (CSR) of a graph, which store the edges of all its rows one after the other in one
    // array. A CHGraph is read-only after construction.
    CsrGraph forward_graph_;
    CsrGraph backward_graph_;
    std::unordered_map<std::pair<int, int>, int, pair_hash> shortcuts;
    std::vector<std::unordered_map<int, double>> original_graph;

    // Preprocessing state
    std::vector<std::unordered_map<int, double>> contracting_graph;
    std::vector<std::unordered_map<int, double>> contracting_inverse_graph;
    std::vector<bool> contracted;
    // contracted_edge_count_of_each_node_ and hierarchy_depth_of_each_node_ hold two terms of
    // default_heuristic. The contraction of a neighbor changes them. The docstring of
    // CHGraphPreprocessing.default_heuristic in contraction_hierarchies.py defines them.
    std::vector<int> contracted_edge_count_of_each_node_;
    std::vector<int> hierarchy_depth_of_each_node_;
    int settled_limit;
    mutable std::vector<double> witness_distances;
    mutable std::vector<int> witness_visited;
    // witness_targets holds the length of the shortcut to each target of a witness search,
    // and -1 for a node that is not a target. A shortcut can have an infinite length, so
    // infinity cannot also mean "not a target".
    mutable std::vector<double> witness_targets;
    mutable std::vector<int> witness_target_ids;
    mutable std::vector<bool> witness_resolved;
    // std::nullopt: default_heuristic has not counted the shortcuts of the node
    mutable std::vector<std::optional<std::vector<std::tuple<int, int, double, int>>>> shortcuts_cache_table;
    // The buffers of a query. An object runs one query at a time: the binding keeps the
    // interpreter lock during a search, so two Python threads never write them at once.
    mutable std::vector<double> query_f_distances;
    mutable std::vector<double> query_b_distances;
    mutable std::vector<int> query_f_parents;
    mutable std::vector<int> query_b_parents;
    mutable std::vector<int> query_visited;
    struct ReusablePriorityQueue : std::priority_queue<
        std::pair<double, int>,
        std::vector<std::pair<double, int>>,
        std::greater<std::pair<double, int>>
    > {
        void clear() { this->c.clear(); }
    };
    mutable ReusablePriorityQueue query_forward_open;
    mutable ReusablePriorityQueue query_backward_open;

    // Helper methods
    const std::vector<double>& witness_search(int start_node, int avoid_node, double max_dist, size_t num_targets) const;
    std::pair<int, std::vector<std::tuple<int, int, double, int>>> count_shortcuts(int node_id) const;
    void preprocess(std::function<double(CHGraph*, int)> heuristic_fn = nullptr);
    std::vector<int> reconstruct_ch_path(int origin_id, int destination_id, int meeting_node,
                                        const std::vector<int>& forward_parent,
                                        const std::vector<int>& backward_parent) const;
    std::vector<int> unpack_shortcut(int origin_id, int destination_id) const;

public:
    double default_heuristic(int node_id) const;

    // Constructors
    CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
            int settled_limit = 50,
            std::function<double(CHGraph*, int)> heuristic_fn = nullptr,
            const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph = std::nullopt);

    // Constructor for loading from saved state
    CHGraph(int nodes_count,
            const std::vector<int>& ranks,
            CsrGraph forward_graph,
            CsrGraph backward_graph,
            const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
            const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
            int settled_limit = 50);

    // Search
    GraphResult search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const;
    GraphResult get_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only = false) const {
        return search(origin_id, destination_id, length_only);
    }

    // Accessors for serialization
    int get_nodes_count() const { return nodes_count; }
    const std::vector<int>& get_ranks() const { return ranks; }
    const CsrGraph& get_forward_graph() const { return forward_graph_; }
    const CsrGraph& get_backward_graph() const { return backward_graph_; }
    const std::unordered_map<std::pair<int, int>, int, pair_hash>& get_shortcuts() const { return shortcuts; }
    const std::vector<std::unordered_map<int, double>>& get_original_graph() const { return original_graph; }
};
