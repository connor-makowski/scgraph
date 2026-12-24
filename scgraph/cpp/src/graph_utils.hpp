#pragma once
#include <vector>
#include <set>
#include <variant>
#include <unordered_map>
#include <utility>
#include <optional>
#include <functional>
#include <stdexcept>
#include <string>
#include "csr_graph.hpp"

struct PathNotFoundException : public std::runtime_error {
    using std::runtime_error::runtime_error;
};

struct NegativeCycleException : public std::runtime_error {
    using std::runtime_error::runtime_error;
};

using NodeIdVariant = std::variant<int, std::unordered_map<int, double>, std::set<int>>;

// Default value of the parameter `settled_limit` for CH and TNR hierarchies.
// The six `nb::sig` signature strings in `scgraph/cpp/bindings/graph_bindings.cpp`
// repeat this literal default for Python stub generation.
inline constexpr int DEFAULT_SETTLED_LIMIT = 500;

struct GraphResult {
    std::vector<int> path;
    double weight;
};

struct TreeData {
    NodeIdVariant origin_id;
    std::vector<int> predecessors;
    // The weight of the shortest path from the origin to each node
    std::vector<double> weights;
};

// Custom hash for std::pair<int, int> to use in unordered_map
struct pair_hash {
    inline std::size_t operator()(const std::pair<int, int>& v) const {
        return v.first * 31 + v.second;
    }
};

// The ids of an origin or a destination, each with its start distance
inline std::vector<std::pair<int, double>> get_node_entries(const NodeIdVariant& node_id) {
    if (std::holds_alternative<int>(node_id)) {
        return {{std::get<int>(node_id), 0.0}};
    }
    if (std::holds_alternative<std::set<int>>(node_id)) {
        const auto& origins = std::get<std::set<int>>(node_id);
        std::vector<std::pair<int, double>> res;
        res.reserve(origins.size());
        for (int k : origins) {
            res.emplace_back(k, 0.0);
        }
        return res;
    }
    const auto& node_map = std::get<std::unordered_map<int, double>>(node_id);
    std::vector<std::pair<int, double>> res;
    res.reserve(node_map.size());
    for (const auto& [k, v] : node_map) {
        res.emplace_back(k, v);
    }
    return res;
}
// Throws std::invalid_argument (ValueError in Python) when node_id is not the id of
// one of the node_count nodes of a graph. name names the node in the message, such as
// "Origin node". The pure-Python twin is check_node_id in graph_utils.py.
void check_node_id(int node_id, int node_count, const std::string& name);
// Checks an origin or a destination of a search, as check_node_input in graph_utils.py does,
// and returns its entries as get_node_entries does. name is "Origin" or "Destination".
std::vector<std::pair<int, double>> check_node_input(const NodeIdVariant& node_input, int node_count,
                                                     const std::string& name);
// Throws std::invalid_argument when a tree of the caller is not a tree of a graph of node_count
// nodes. Its pure-Python twin in graph_utils.py describes the check.
void check_tree(const TreeData& tree_data, int node_count);
// Throws std::invalid_argument when a tree does not have one predecessor and one weight for each node
void check_node_count_of_tree(size_t predecessor_count, size_t weight_count, int node_count);

class GraphUtils {
private:
    // CSR graph storage and Copy-on-Write edit buffer.
    // - packed_graph: contiguous CSR arrays
    // - edits: pending row modifications
    // Dynamic updates write into `edits`; graph() packs them on subsequent read queries.
    // Note: graph() const mutates this cache; safe because Python bindings hold the GIL.
    mutable CsrGraph packed_graph;
    mutable RowEdits edits;
    // The number of calls of add_node, add_edge, remove_node and remove_edge that
    // changed the graph. A GeoGraph reads it to know that its graph was edited.
    int64_t edit_count_ = 0;

protected:
    const CsrGraph& graph() const {
        if (edits.has_edits()) {
            packed_graph = edits.apply(packed_graph);
            edits = RowEdits();
        }
        return packed_graph;
    }
    void set_graph(CsrGraph edges) {
        packed_graph = std::move(edges);
        edits = RowEdits();
    }
    // The rows, to edit
    EditableRows rows_to_edit() {
        ++edit_count_;
        inverse_graph_computed = false;
        inverse_graph.clear();
        return EditableRows(packed_graph, edits);
    }
    // Inverse graph (lazily computed)
    CsrGraph inverse_graph;
    bool inverse_graph_computed = false;
    // Cached trees by origin: only computed trees take memory
    std::unordered_map<int, TreeData> cache;

    // Helper methods for conversion
    std::unordered_map<int, double> get_adjacency_dict(int idx) const;

    // Utility methods
    void input_check(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) const;
    std::vector<int> reconstruct_path(int destination_id, const std::vector<int>& predecessor) const;
    void cycle_check(const std::vector<int>& predecessor_matrix, int node_id) const;
    void ensure_inverse_graph();
    bool connected_check(int origin_id = 0);
    bool symmetric_check() const;

public:
    virtual ~GraphUtils() = default;

    // Validation
    void validate(bool check_symmetry = true, bool check_connected = true);

    // Cache management
    virtual void reset_cache();

    // Access
    // The number of nodes, without packing pending edits
    int size() const { return edits.has_edits() ? edits.node_count : packed_graph.size(); }
    int64_t edit_count() const { return edit_count_; }
    const std::vector<std::unordered_map<int, double>> get_graph() const;
    // The edges by origin, pending edits packed
    const CsrGraph& edges() const { return graph(); }
    // get_inverse_graph returns the edges by destination, with every edge reversed. The graph
    // builds them at the first call and keeps them until an edit or Graph::reset_cache().
    const CsrGraph& get_inverse_graph();
    const std::unordered_map<int, TreeData>& get_cache() const { return cache; }
    void set_cache(std::unordered_map<int, TreeData> new_cache) { cache = std::move(new_cache); }
    double get_path_weight(const std::vector<int>& path) const;

    // Graph modification
    // The edges of the new node keep the order of the two vectors
    int add_node(const std::vector<int32_t>& edge_destination_node_ids, const std::vector<double>& weights,
                 bool symmetric = false);
    void add_edge(int origin_id, int destination_id, double weight, bool symmetric = false);
    std::unordered_map<int, double> remove_node();
    std::optional<double> remove_edge(int origin_id, int destination_id, bool symmetric = false);
};
