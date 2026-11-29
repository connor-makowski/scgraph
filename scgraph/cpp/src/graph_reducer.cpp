#include <queue>
#include <functional>
#include <algorithm>
#include <cmath>
#include <tuple>
#include "graph_reducer.hpp"
#include "edge_difference_graph_reducer.hpp"
#include "pass_through_graph_reducer.hpp"
#include "contraction_hierarchies.hpp"
#include "transit_node_routing.hpp"

namespace {

// One edge of a reduced graph, as a search of reduce() finds it: the node of its row, its
// destination, its weight and its nearest hidden node, or -1 (see graph_reducer.hpp). In
// reduced_inverse_graph, the destination of an edge is the kept node where its route starts.
struct EdgeRecord {
    double weight;
    int32_t row_node_id, destination_node_id, hidden_node_id;
};

// The nearest hidden node of an edge between two kept nodes. The search from the node of the row
// finds the edge, but not its nearest hidden node. The search from the destination of the edge,
// on the graph of the other direction, finds this hidden node and writes this record.
// pack_reduced_graph() then puts the hidden node in place of the -1 of the edge.
struct KeptEdgeHiddenNode {
    int32_t row_node_id, destination_node_id, hidden_node_id;
};

// The edges of one reduced graph while the searches of reduce() run. A row of the reduced graph
// gets its edges from several searches, so each search adds records, and pack_reduced_graph()
// sorts them by row. Each kind of record has one array: the system gets the memory of a large
// array back when the array is freed, and it does not for many small arrays.
struct ReducedGraphRecords {
    std::vector<EdgeRecord> edges;
    std::vector<KeptEdgeHiddenNode> kept_edge_hidden_nodes;
};

// Runs one Dijkstra search from each kept node on `searched_graph`, in ascending node id. A search
// goes through reduced nodes and stops at kept nodes. `searched_graph` is the original graph or
// its inverse. `records` gets the edges of the rows of the kept nodes, for the reduced graph of
// the direction of `searched_graph`. `other_records` gets what the search finds for the other
// reduced graph: the edges of the rows of the reduced nodes, and the nearest hidden nodes of the
// edges between two kept nodes. The row of a reduced node comes from these searches too: a
// search from each reduced node would cross its whole chain again.
// Example, on the graph of graph_reducer.py: the search from node 0 on the original graph reaches
// node 4 at 2, node 5 at 5 through node 4, and node 1 at 9 through node 5. It adds the edge to
// node 1 to the row of node 0 in reduced_graph, with the weight 9. In reduced_inverse_graph, it
// adds an edge from node 0 to the rows of nodes 4 and 5, and node 5 is the nearest hidden node
// of the edge from node 0 in the row of node 1.
void search_from_kept_nodes(const CsrGraph& searched_graph, const std::vector<bool>& is_reduced,
                            ReducedGraphRecords& records, ReducedGraphRecords& other_records) {
    const int32_t node_count = searched_graph.size();
    // best_distances[node_id] and previous_node_ids[node_id] belong to the current search when
    // last_search_ids[node_id] is the id of this search. So no array is reset between two searches.
    std::vector<double> best_distances(node_count);
    std::vector<int32_t> previous_node_ids(node_count);
    std::vector<int32_t> last_search_ids(node_count, -1);
    using QueueItem = std::pair<double, int32_t>;
    std::priority_queue<QueueItem, std::vector<QueueItem>, std::greater<QueueItem>> queue;

    for (int32_t kept_node_id = 0; kept_node_id < node_count; ++kept_node_id) {
        if (is_reduced[kept_node_id]) {
            continue;
        }
        last_search_ids[kept_node_id] = kept_node_id;
        best_distances[kept_node_id] = 0.0;
        queue.push({0.0, kept_node_id});

        while (!queue.empty()) {
            auto [distance, node_id] = queue.top();
            queue.pop();
            if (distance > best_distances[node_id]) {
                continue;
            }
            if (node_id != kept_node_id) {
                // The node before node_id on its route is a hidden node, or the kept node of the search
                const int32_t previous_node_id = previous_node_ids[node_id];
                const int32_t hidden_node_id = previous_node_id != kept_node_id ? previous_node_id : -1;
                if (is_reduced[node_id]) {
                    other_records.edges.push_back({distance, node_id, kept_node_id, hidden_node_id});
                } else {
                    records.edges.push_back({distance, kept_node_id, node_id, -1});
                    if (hidden_node_id != -1) {
                        other_records.kept_edge_hidden_nodes.push_back({node_id, kept_node_id, hidden_node_id});
                    }
                    continue;
                }
            }
            for (const auto& edge : searched_graph[node_id]) {
                const int32_t next_node_id = edge.destination_id;
                const double next_distance = distance + edge.weight;
                if (last_search_ids[next_node_id] != kept_node_id || next_distance < best_distances[next_node_id]) {
                    last_search_ids[next_node_id] = kept_node_id;
                    best_distances[next_node_id] = next_distance;
                    previous_node_ids[next_node_id] = node_id;
                    queue.push({next_distance, next_node_id});
                }
            }
        }
    }
}

// Builds one reduced graph from its records, and frees them. `edge_hidden_node_ids` gets the
// nearest hidden node of each edge, by edge id. The records are sorted by the node of their row
// with a counting sort, which keeps the order of the records of one row. A search reads the edges
// of a row in this order, so the order decides which path it returns among paths of equal length.
// Example: the records of the rows of nodes 4, 0, 4 become the row of node 0, then the row of
// node 4 with its two edges in the order of their records.
CsrGraph pack_reduced_graph(ReducedGraphRecords& records, size_t node_count,
                            std::vector<int32_t>& edge_hidden_node_ids) {
    const size_t edge_count = records.edges.size();
    if (edge_count > INT32_MAX) {
        throw std::length_error("a graph holds at most 2^31 - 1 edges");
    }
    std::vector<int32_t> node_first_edge_ids(node_count + 1, 0);
    for (const EdgeRecord& record : records.edges) {
        node_first_edge_ids[record.row_node_id + 1]++;
    }
    for (size_t node_id = 0; node_id < node_count; ++node_id) {
        node_first_edge_ids[node_id + 1] += node_first_edge_ids[node_id];
    }
    std::vector<int32_t> edge_destination_node_ids(edge_count);
    std::vector<double> weights(edge_count);
    edge_hidden_node_ids = std::vector<int32_t>(edge_count);
    {
        // The edge id that the next record of each node gets
        std::vector<int32_t> next_edge_ids(node_first_edge_ids.begin(), node_first_edge_ids.end() - 1);
        for (const EdgeRecord& record : records.edges) {
            const int32_t edge_id = next_edge_ids[record.row_node_id]++;
            edge_destination_node_ids[edge_id] = record.destination_node_id;
            weights[edge_id] = record.weight;
            edge_hidden_node_ids[edge_id] = record.hidden_node_id;
        }
    }
    records.edges = std::vector<EdgeRecord>();

    // This step writes the nearest hidden nodes of the edges between two kept nodes. It goes node
    // by node. `previous_record_ids` links the records of one node. `destination_edge_ids` gives
    // the edge id of each destination of the row of this node. It is not reset between two nodes:
    // each record has its edge in the row, so the step reads only values of this row. The time
    // grows with the count of edges, even when one row is very long.
    const std::vector<KeptEdgeHiddenNode>& kept_edge_hidden_nodes = records.kept_edge_hidden_nodes;
    std::vector<int32_t> last_record_ids(node_count, -1);
    std::vector<int32_t> previous_record_ids(kept_edge_hidden_nodes.size());
    for (size_t record_id = 0; record_id < kept_edge_hidden_nodes.size(); ++record_id) {
        const int32_t node_id = kept_edge_hidden_nodes[record_id].row_node_id;
        previous_record_ids[record_id] = last_record_ids[node_id];
        last_record_ids[node_id] = static_cast<int32_t>(record_id);
    }
    std::vector<int32_t> destination_edge_ids(node_count);
    for (size_t node_id = 0; node_id < node_count; ++node_id) {
        if (last_record_ids[node_id] == -1) {
            continue;
        }
        for (int32_t edge_id = node_first_edge_ids[node_id]; edge_id < node_first_edge_ids[node_id + 1]; ++edge_id) {
            destination_edge_ids[edge_destination_node_ids[edge_id]] = edge_id;
        }
        for (int32_t record_id = last_record_ids[node_id]; record_id != -1; record_id = previous_record_ids[record_id]) {
            const KeptEdgeHiddenNode& record = kept_edge_hidden_nodes[record_id];
            edge_hidden_node_ids[destination_edge_ids[record.destination_node_id]] = record.hidden_node_id;
        }
    }
    records.kept_edge_hidden_nodes = std::vector<KeptEdgeHiddenNode>();
    return CsrGraph(std::move(node_first_edge_ids), std::move(edge_destination_node_ids), std::move(weights));
}

}  // namespace

void GraphReducer::reset_cache() {
    GraphUtils::reset_cache();
    has_reduced_graph = false;
    // clear() of a std::vector keeps its memory, so each vector is replaced by an empty one
    is_reduced = std::vector<bool>();
    reduced_node_chain_ids = std::vector<int>();
    reduced_graph.clear();
    reduced_inverse_graph.clear();
    reduced_edge_next_hidden_node_ids = std::vector<int32_t>();
    reduced_inverse_edge_previous_hidden_node_ids = std::vector<int32_t>();
    reduced_max_edge_weight = 0.0;
}

void GraphReducer::reduce(int iterations, const std::string& rule) {
    if (iterations < -1) {
        throw std::invalid_argument("iterations must be -1 or more, not " + std::to_string(iterations));
    }
    const bool is_edge_difference = rule == "edge_difference";
    if (!is_edge_difference && rule != "pass_through") {
        throw std::invalid_argument("rule must be 'edge_difference' or 'pass_through', not '" + rule + "'");
    }
    this->reset_cache();
    if (iterations == 0) {
        return;
    }
    this->ensure_inverse_graph();
    const CsrGraph& graph = this->graph();

    size_t n = graph.size();
    is_reduced = is_edge_difference ? mark_edge_difference_nodes(graph, inverse_graph, iterations)
                                    : mark_pass_through_nodes(graph, inverse_graph, iterations);

    // Assign chain IDs to connected components of reduced nodes
    reduced_node_chain_ids.assign(n, -1);
    int current_chain_id = 0;
    for (size_t u = 0; u < n; ++u) {
        if (is_reduced[u] && reduced_node_chain_ids[u] == -1) {
            std::vector<int> q = {(int)u};
            reduced_node_chain_ids[u] = current_chain_id;
            while (!q.empty()) {
                int curr = q.back();
                q.pop_back();
                for (const auto& edge : graph[curr]) {
                    int v = edge.destination_id;
                    if (v != curr && v >= 0 && v < (int)n && is_reduced[v] && reduced_node_chain_ids[v] == -1) {
                        reduced_node_chain_ids[v] = current_chain_id;
                        q.push_back(v);
                    }
                }
                for (const auto& edge : inverse_graph[curr]) {
                    int v = edge.destination_id;
                    if (v != curr && v >= 0 && v < (int)n && is_reduced[v] && reduced_node_chain_ids[v] == -1) {
                        reduced_node_chain_ids[v] = current_chain_id;
                        q.push_back(v);
                    }
                }
            }
            current_chain_id++;
        }
    }

    // reduce() searches from each kept node on the graph, then on the inverse graph. The first
    // round finds the routes that start at a kept node, and the second round the routes that end
    // at one.
    ReducedGraphRecords records, inverse_records;
    search_from_kept_nodes(graph, is_reduced, records, inverse_records);
    search_from_kept_nodes(inverse_graph, is_reduced, inverse_records, records);

    // A search on the reduced graphs does not read the inverse graph. A search that needs it
    // builds it again (ensure_inverse_graph).
    inverse_graph.clear();
    inverse_graph_computed = false;

    // The edges of each reduced graph are then sorted by row
    this->reduced_graph = pack_reduced_graph(records, n, reduced_edge_next_hidden_node_ids);
    this->reduced_inverse_graph =
        pack_reduced_graph(inverse_records, n, reduced_inverse_edge_previous_hidden_node_ids);
    has_reduced_graph = true;
    // The maximum reads the finite weights only, as GraphUtils::get_max_edge_weight does
    for (double weight : this->reduced_graph.all_weights()) {
        if (std::isfinite(weight) && weight > reduced_max_edge_weight) {
            reduced_max_edge_weight = weight;
        }
    }
}

std::vector<int> GraphReducer::expand_path(const std::vector<int>& path) const {
    if (!has_reduced_graph) {
        return path;
    }
    std::vector<int> new_path;
    for (size_t i = 0; i + 1 < path.size(); ++i) {
        int u = path[i];
        int v = path[i + 1];
        new_path.push_back(u);
        std::vector<int> hidden = hidden_nodes(u, v, false);
        if (hidden.empty()) {
            hidden = hidden_nodes(v, u, true);
        }
        new_path.insert(new_path.end(), hidden.begin(), hidden.end());
    }
    if (!path.empty()) {
        new_path.push_back(path.back());
    }
    return new_path;
}

std::vector<int> GraphReducer::hidden_nodes(int node, int root, bool inverse) const {
    const CsrGraph& rows = inverse ? reduced_inverse_graph : reduced_graph;
    const std::vector<int32_t>& edge_hidden_node_ids =
        inverse ? reduced_inverse_edge_previous_hidden_node_ids : reduced_edge_next_hidden_node_ids;
    const auto node_first_edge_ids = rows.all_node_first_edge_ids();
    const auto edge_destination_node_ids = rows.all_edge_destination_node_ids();
    std::vector<int> path;
    if (node < 0 || node >= rows.size()) {
        return path;
    }
    // Follow the hidden nodes toward root: they come from one shortest path tree. In each row,
    // find the edge for root and read its nearest hidden node. The search of a row reads its
    // edges one by one, also for an edge with no hidden node.
    int32_t node_id = node;
    while (node_id != -1) {
        const auto row_begin = edge_destination_node_ids.begin() + node_first_edge_ids[node_id];
        const auto row_end = edge_destination_node_ids.begin() + node_first_edge_ids[node_id + 1];
        const auto edge = std::find(row_begin, row_end, root);
        if (edge == row_end) {
            break;
        }
        node_id = edge_hidden_node_ids[edge - edge_destination_node_ids.begin()];
        if (node_id != -1) {
            path.push_back(node_id);
        }
    }
    if (inverse) {
        std::reverse(path.begin(), path.end());
    }
    return path;
}

std::vector<std::unordered_map<int, double>> GraphReducer::get_reduced_graph() const {
    std::vector<std::unordered_map<int, double>> result;
    result.reserve(reduced_graph.size());
    for (size_t i = 0; i < reduced_graph.size(); ++i) {
        std::unordered_map<int, double> adj;
        for (const auto& [v, w] : reduced_graph[i]) {
            adj[v] = w;
        }
        result.push_back(std::move(adj));
    }
    return result;
}

std::vector<std::unordered_map<int, double>> GraphReducer::get_reduced_inverse_graph() const {
    std::vector<std::unordered_map<int, double>> result;
    result.reserve(reduced_inverse_graph.size());
    for (size_t i = 0; i < reduced_inverse_graph.size(); ++i) {
        std::unordered_map<int, double> adj;
        for (const auto& [v, w] : reduced_inverse_graph[i]) {
            adj[v] = w;
        }
        result.push_back(std::move(adj));
    }
    return result;
}

bool GraphReducer::is_same_chain(const NodeIdVariant& origin_id, const std::optional<NodeIdVariant>& destination_id) const {
    if (!destination_id.has_value() || reduced_node_chain_ids.empty()) {
        return false;
    }
    auto orig_ids = get_node_ids(origin_id);
    auto dest_ids = get_node_ids(destination_id.value());

    for (int orig : orig_ids) {
        if (orig < 0 || orig >= (int)reduced_node_chain_ids.size()) {
            continue;
        }
        int orig_chain = reduced_node_chain_ids[orig];
        if (orig_chain == -1) {
            continue;
        }
        for (int dest : dest_ids) {
            if (dest >= 0 && dest < (int)reduced_node_chain_ids.size() && reduced_node_chain_ids[dest] == orig_chain) {
                return true;
            }
        }
    }
    return false;
}

std::function<double(CHGraph*, int)> GraphReducer::wrap_heuristic(std::function<double(CHGraph*, int)> heuristic_fn) const {
    if (!has_reduced_graph) {
        return heuristic_fn;
    }
    if (!heuristic_fn) {
        return [this](CHGraph* ch, int node_id) {
            return (is_reduced[node_id] ? 0.0 : 1000000.0) + ch->default_heuristic(node_id);
        };
    }
    return [this, heuristic_fn](CHGraph* ch, int node_id) {
        return (is_reduced[node_id] ? 0.0 : 1000000.0) + heuristic_fn(ch, node_id);
    };
}

std::shared_ptr<CHGraph> GraphReducer::create_ch_graph(std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (has_reduced_graph) {
        return std::make_shared<CHGraph>(get_reduced_graph(), settled_limit, wrap_heuristic(heuristic_fn), get_reduced_inverse_graph());
    }
    return std::make_shared<CHGraph>(get_graph(), settled_limit, heuristic_fn);
}

std::shared_ptr<TNRGraph> GraphReducer::create_tnr_graph(int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn, int settled_limit) const {
    if (has_reduced_graph) {
        // Transit nodes are the last contracted, and reduced nodes are contracted
        // first: no more transit nodes than nodes left
        int kept = (int)std::count(is_reduced.begin(), is_reduced.end(), false);
        int n_transit = std::min(num_transit_nodes, std::max(1, kept));
        return std::make_shared<TNRGraph>(get_reduced_graph(), settled_limit, n_transit, wrap_heuristic(heuristic_fn), get_reduced_inverse_graph());
    }
    return std::make_shared<TNRGraph>(get_graph(), settled_limit, num_transit_nodes, heuristic_fn);
}
