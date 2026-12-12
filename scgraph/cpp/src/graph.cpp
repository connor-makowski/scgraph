#include <queue>
#include <cmath>
#include <algorithm>
#include <stdexcept>
#include <tuple>
#include <limits>
#include <iostream>
#include "graph.hpp"
#include "bucket_ring.hpp"
#include "bmssp.hpp"

void Graph::load_csr(const int32_t* node_first_edge_ids, const int32_t* edge_destination_node_ids, const double* weights, int n, int64_t m,
                     std::shared_ptr<const void> owner) {
    if (n < 0 || node_first_edge_ids[0] != 0 || node_first_edge_ids[n] != m) {
        throw std::invalid_argument("node_first_edge_ids must start at 0 and end at the number of edges");
    }
    // node_first_edge_ids first: edge_destination_node_ids are read only within [0, m)
    for (int u = 0; u < n; ++u) {
        if (node_first_edge_ids[u] > node_first_edge_ids[u + 1]) {
            throw std::invalid_argument("node_first_edge_ids must be non-decreasing");
        }
    }
    for (int u = 0; u < n; ++u) {
        for (int32_t j = node_first_edge_ids[u]; j < node_first_edge_ids[u + 1]; ++j) {
            if (edge_destination_node_ids[j] < 0 || edge_destination_node_ids[j] >= n) {
                throw std::invalid_argument(
                    "Destination id " + std::to_string(edge_destination_node_ids[j]) + " at origin " +
                    std::to_string(u) + " is not in the graph");
            }
        }
    }
    if (owner) {
        this->set_graph(CsrGraph(std::move(owner), node_first_edge_ids, edge_destination_node_ids, weights, n, m));
    } else {
        this->set_graph(CsrGraph(std::vector<int32_t>(node_first_edge_ids, node_first_edge_ids + n + 1),
                                  std::vector<int32_t>(edge_destination_node_ids, edge_destination_node_ids + m),
                                  std::vector<double>(weights, weights + m)));
    }
    this->reset_cache();
}

void Graph::reset_cache() {
    GraphReducer::reset_cache();
    ch_graph_ = nullptr;
    tnr_graph_ = nullptr;
    ch_core_mode_ = HierarchyCoreMode::Full;
    tnr_core_mode_ = HierarchyCoreMode::Full;
    finite_weights_cache_.reset();
}

void Graph::reset_cache_targets(bool reset_reduction, bool reset_hierarchy, bool reset_shortest_path_trees) {
    if (reset_reduction) {
        drop_reduction();
        finite_weights_cache_.reset();
        reset_hierarchy = true;
        reset_shortest_path_trees = true;
    }
    if (reset_hierarchy) {
        ch_graph_ = nullptr;
        tnr_graph_ = nullptr;
        ch_core_mode_ = HierarchyCoreMode::Full;
        tnr_core_mode_ = HierarchyCoreMode::Full;
    }
    if (reset_shortest_path_trees) {
        GraphUtils::reset_cache();
    }
}

// The largest and the median finite weight of the searched graph, which the bucket searches
// read. For a reduced graph they are numbers of its reduction: a search does not read every
// weight of a reduction. Same rule as GraphAlgorithms._get_largest_and_median_finite_weight in
// graph.py.
std::pair<double, double> Graph::get_largest_and_median_finite_weight(const CsrGraph& g) {
    if (&g == &this->reduced_graph) {
        return {reduction_->largest_finite_weights[reduction_metric_id_],
                reduction_->median_finite_weights[reduction_metric_id_]};
    }
    if (!finite_weights_cache_.has_value()) {
        finite_weights_cache_ = find_largest_and_median_finite_weight(g.all_weights());
    }
    return *finite_weights_cache_;
}

template <typename QueryFn>
GraphResult Graph::run_query_with_reducer(
    const NodeIdVariant& origin_id,
    const NodeIdVariant& destination_id,
    QueryFn&& query_fn,
    bool bidirectional,
    bool uses_caller_graph
) {
    ensure_reduction();
    if (!reduction_) {
        return query_fn(*this, this->graph(), origin_id, destination_id);
    }
    if (is_same_chain(origin_id, destination_id)) {
        return query_fn(*this, this->graph(), origin_id, destination_id);
    }
    // With a second level, the search runs on the graph of the second level, which answers the
    // query between kept nodes of this graph in the same way. Its path holds kept nodes of
    // this graph only. A search with uses_caller_graph stays on this graph.
    Graph* const second_level_graph = uses_caller_graph ? nullptr : second_level_graph_.get();
    const auto search_between_kept_nodes = [&](const NodeIdVariant& origin, const NodeIdVariant& destination) {
        return second_level_graph
                   ? second_level_graph->run_query_with_reducer(origin, destination, query_fn, bidirectional)
                   : query_fn(*this, this->reduced_graph, origin, destination);
    };

    // Bidirectional searches must start and end on non-reduced nodes: only there
    // is reduced_inverse_graph exactly the reverse of reduced_graph. Their reduced
    // origins are replaced by the boundary nodes they reach (rows of
    // reduced_graph); reduced destinations are replaced below for every search.
    // One-sided searches keep a reduced origin: they only read reduced_graph.
    // A reduction without routes to the boundary (graph_reduction.hpp) has none to read.
    // Every search then starts from the boundary nodes. A search inside the chain gives the
    // routes to the boundary of a reduced origin or destination.
    // In the graph of the second level, the row of a reduced node of this graph is empty. So with
    // a second level, every search starts from the boundary nodes too.
    const bool has_routes_to_the_boundary = reduction_->has_routes_to_the_boundary();
    int reduced_origin_of_query_fn = -1;
    NodeIdVariant search_origin = origin_id;
    std::unordered_map<int, int> origin_map;
    auto origin_entries = get_node_entries(origin_id);
    // A search with uses_caller_graph keeps a tree for each origin (cached_shortest_path). On a
    // reduction without routes to the boundary, it starts the tree of a reduced origin from the
    // boundary nodes itself, once. So this function does not search the chain of the origin at
    // each query: it only puts the origin back at the start of the path.
    const bool query_fn_finds_the_boundary_of_the_origin = uses_caller_graph && !has_routes_to_the_boundary;
    bool any_reduced_origin = false;
    if (query_fn_finds_the_boundary_of_the_origin) {
        const int oid = origin_entries.front().first;
        if (oid >= 0 && oid < (int)is_reduced.size() && is_reduced[oid]) {
            reduced_origin_of_query_fn = oid;
        }
    } else if (bidirectional || !has_routes_to_the_boundary || second_level_graph) {
        for (const auto& [oid, _] : origin_entries) {
            if (oid >= 0 && oid < (int)is_reduced.size() && is_reduced[oid]) {
                any_reduced_origin = true;
                break;
            }
        }
    }
    if (any_reduced_origin) {
        std::unordered_map<int, double> boundary_origins;
        for (const auto& [oid, o_start] : origin_entries) {
            std::vector<std::pair<int, double>> exits;
            if (oid >= 0 && oid < (int)is_reduced.size() && is_reduced[oid]) {
                if (has_routes_to_the_boundary) {
                    exits = reduced_graph[oid].to_vector();
                } else {
                    for (const RouteToTheBoundary& route :
                         find_routes_to_the_boundary(this->graph(), *reduction_, oid, false)) {
                        exits.emplace_back(route.kept_node_id, route.weight);
                    }
                }
            } else {
                exits.emplace_back(oid, 0.0);
            }
            for (const auto& [exit_u, exit_dist] : exits) {
                double total = o_start + exit_dist;
                auto it = boundary_origins.find(exit_u);
                if (it == boundary_origins.end() || total < it->second) {
                    boundary_origins[exit_u] = total;
                    origin_map[exit_u] = oid;
                }
            }
        }
        if (boundary_origins.empty()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }
        search_origin = boundary_origins;
    }
    auto restore_origin = [&origin_map, reduced_origin_of_query_fn](std::vector<int> path) {
        if (!path.empty()) {
            auto it = origin_map.find(path.front());
            if (it != origin_map.end() && it->second != path.front()) {
                path.insert(path.begin(), it->second);
            } else if (reduced_origin_of_query_fn >= 0 && reduced_origin_of_query_fn != path.front()) {
                path.insert(path.begin(), reduced_origin_of_query_fn);
            }
        }
        return path;
    };

    auto dest_entries = get_node_entries(destination_id);
    bool any_reduced = false;
    for (const auto& [did, _] : dest_entries) {
        if (did >= 0 && did < (int)is_reduced.size() && is_reduced[did]) {
            any_reduced = true;
            break;
        }
    }
    if (!any_reduced) {
        GraphResult res = search_between_kept_nodes(search_origin, destination_id);
        res.path = expand_path(restore_origin(res.path));
        return res;
    }

    std::unordered_map<int, double> boundary_dests;
    std::unordered_map<int, std::pair<int, std::vector<int>>> boundary_reconstruct;

    for (const auto& [did, d_exit] : dest_entries) {
        if (did < 0 || did >= (int)is_reduced.size() || !is_reduced[did]) {
            if (boundary_dests.find(did) == boundary_dests.end() || d_exit < boundary_dests[did]) {
                boundary_dests[did] = d_exit;
                boundary_reconstruct[did] = {did, {}};
            }
        } else if (!has_routes_to_the_boundary) {
            for (RouteToTheBoundary& route : find_routes_to_the_boundary(this->graph(), *reduction_, did, true)) {
                const double total_exit = d_exit + route.weight;
                if (boundary_dests.find(route.kept_node_id) == boundary_dests.end() ||
                    total_exit < boundary_dests[route.kept_node_id]) {
                    boundary_dests[route.kept_node_id] = total_exit;
                    boundary_reconstruct[route.kept_node_id] = {did, std::move(route.hidden_node_ids)};
                }
            }
        } else {
            // Each edge of the row is a route from a boundary node. Of several edges from one
            // boundary node, the one with the smallest weight stays.
            const auto node_first_edge_ids = reduced_inverse_graph.all_node_first_edge_ids();
            const auto edge_destination_node_ids = reduced_inverse_graph.all_edge_destination_node_ids();
            const auto weights = reduced_inverse_graph.all_weights();
            for (int32_t edge_id = node_first_edge_ids[did]; edge_id < node_first_edge_ids[did + 1]; ++edge_id) {
                const int entry_u = edge_destination_node_ids[edge_id];
                double total_exit = d_exit + weights[edge_id];
                if (boundary_dests.find(entry_u) == boundary_dests.end() || total_exit < boundary_dests[entry_u]) {
                    boundary_dests[entry_u] = total_exit;
                    boundary_reconstruct[entry_u] = {did, hidden_nodes_of_edge(edge_id, true)};
                }
            }
        }
    }

    if (boundary_dests.empty()) {
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }

    GraphResult res = search_between_kept_nodes(search_origin, boundary_dests);
    std::vector<int> expanded = expand_path(restore_origin(res.path));
    if (!res.path.empty()) {
        int meeting_bound = res.path.back();
        auto it = boundary_reconstruct.find(meeting_bound);
        if (it != boundary_reconstruct.end()) {
            int orig_did = it->second.first;
            const auto& conn = it->second.second;
            if (!conn.empty()) {
                expanded.insert(expanded.end(), conn.begin(), conn.end());
            }
            if (orig_did != meeting_bound) {
                expanded.push_back(orig_did);
            }
        }
    }
    res.path = expanded;
    return res;
}

// Tree algorithms
TreeData Graph::get_shortest_path_tree(const NodeIdVariant& origin_id) {
    input_check(origin_id, 0);
    return shortest_path_tree(this->graph(), origin_id);
}

TreeData Graph::shortest_path_tree(const CsrGraph& g,
                                   const NodeIdVariant& origin_id) const {
    auto origin_entries = get_node_entries(origin_id);

    const size_t n = g.size();
    std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
    std::vector<int> predecessors(n, -1);

    using PQElement = std::pair<double, int>;
    std::priority_queue<PQElement, std::vector<PQElement>, std::greater<>> open_leaves;

    for (const auto& [oid, odist] : origin_entries) {
        distance_matrix[oid] = odist;
        open_leaves.emplace(odist, oid);
    }

    while (!open_leaves.empty()) {
        auto [current_distance, current_id] = open_leaves.top();
        open_leaves.pop();

        if (current_distance > distance_matrix[current_id]) continue;

        for (const auto& [connected_id, connected_distance] : g[current_id]) {
            const double possible_distance = current_distance + connected_distance;
            if (possible_distance < distance_matrix[connected_id]) {
                distance_matrix[connected_id] = possible_distance;
                predecessors[connected_id] = current_id;
                open_leaves.emplace(possible_distance, connected_id);
            }
        }
    }

    return TreeData{origin_id, predecessors, distance_matrix};
}

GraphResult Graph::get_tree_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, const TreeData& tree_data, bool length_only) {
    auto origin_entries = get_node_entries(origin_id);
    auto tree_origin_entries = get_node_entries(tree_data.origin_id);

    double start_dist = 0.0;
    if (tree_origin_entries.size() == 1) {
        int tree_root = tree_origin_entries[0].first;
        bool found = false;
        for (const auto& [oid, odist] : origin_entries) {
            if (oid == tree_root) {
                start_dist = odist - tree_origin_entries[0].second;
                found = true;
                break;
            }
        }
        if (!found) {
            throw std::runtime_error("The origin node must be the same as the spanning node for this function to work.");
        }
    }

    auto dest_entries = get_node_entries(destination_id);
    double best_dist = std::numeric_limits<double>::infinity();
    int best_target = -1;
    for (const auto& [did, ddist] : dest_entries) {
        if (tree_data.distance_matrix[did] != std::numeric_limits<double>::infinity()) {
            double tot = start_dist + tree_data.distance_matrix[did] + ddist;
            if (tot < best_dist) {
                best_dist = tot;
                best_target = did;
            }
        }
    }

    if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }

    if (length_only) {
        return GraphResult{{}, best_dist};
    }

    std::vector<int> current_path;
    int current_id = best_target;
    current_path.push_back(best_target);

    while (current_id != -1 && tree_data.predecessors[current_id] != -1) {
        current_id = tree_data.predecessors[current_id];
        current_path.push_back(current_id);
    }

    std::reverse(current_path.begin(), current_path.end());
    return GraphResult{current_path, best_dist};
}

namespace {
// The state of a node in a search. A "stamp" is the number of the search that last wrote a
// state. A search reads a state only when its stamp is the stamp of the search, so no search
// has to clear the states of the search before it.
struct SearchNodeState {
    double dist;         // the distance of the best route found from an origin
    int pred;            // the node before this one on that route, or -1 at an origin
    uint32_t stamp = 0;  // a search never uses the stamp 0, so a new state holds no route
};
static_assert(sizeof(SearchNodeState) == 16,
              "SearchNodeState must stay 16 bytes (four per 64-byte cache line)");

// The state of a node in a bidirectional search, with one stamp for each side
struct BidirNodeState {
    double forward_dist;
    double backward_dist;
    int forward_pred;
    int backward_pred;
    uint32_t forward_stamp = 0;   // a search never uses the stamp 0
    uint32_t backward_stamp = 0;  // a search never uses the stamp 0
};

// The states of the nodes, kept from one search to the next
template <typename NodeState>
class StampedNodeStates {
    std::vector<NodeState> states_;
    uint32_t current_stamp_ = 0;

public:
    // Returns the states of at least node_count nodes, and the stamp of a new search. When
    // the 32-bit stamp comes back to 0, every state is reset, so an old stamp cannot match.
    std::pair<NodeState*, uint32_t> acquire(size_t node_count) {
        if (states_.size() < node_count) {
            states_.resize(node_count);
        }
        ++current_stamp_;
        if (current_stamp_ == 0) {
            std::fill(states_.begin(), states_.end(), NodeState{});
            current_stamp_ = 1;
        }
        return {states_.data(), current_stamp_};
    }
};

// The path from an origin to node, read backward along the predecessors of the states of
// the search with this stamp
std::vector<int> build_path_from_states(const SearchNodeState* states, uint32_t stamp, int node) {
    std::vector<int> path{node};
    while (states[node].stamp == stamp && states[node].pred != -1) {
        node = states[node].pred;
        path.push_back(node);
    }
    std::reverse(path.begin(), path.end());
    return path;
}

// An entry of the A* queue. The queue gives the entry with the smallest key
// first; equal keys are ordered by distance, then by node, as in pure Python.
struct AStarQueueEntry {
    double key;       // distance from the origin plus heuristic of the node
    double distance;  // distance from the origin when the node was queued
    int node;

    bool operator>(const AStarQueueEntry& other) const {
        return std::tie(key, distance, node) > std::tie(other.key, other.distance, other.node);
    }
};

// The buffers of an A* search. The heuristic of each node is kept apart from its state, so
// that a state stays 16 bytes. A value is valid when the state of its node has the stamp of
// the search.
struct AStarBuffers {
    StampedNodeStates<SearchNodeState> node_states;
    std::vector<double> node_heuristics;
    std::vector<AStarQueueEntry> queue_entries;
};

// True while an A* search runs on this thread. A heuristic_fn of the caller can call a_star
// again. With the buffers of the thread, this nested search would empty the queue of the
// outer search and overwrite its node states, and the outer search would return a wrong
// length. So a nested search uses buffers of its own.
thread_local bool tl_astar_is_running = false;

// Sets a flag to true, and puts its previous value back when the scope ends, also by an
// exception
struct RestoreOnExit {
    bool& flag;
    const bool previous_value;

    explicit RestoreOnExit(bool& flag_to_set) : flag(flag_to_set), previous_value(flag_to_set) {
        flag = true;
    }
    ~RestoreOnExit() {
        flag = previous_value;
    }
    RestoreOnExit(const RestoreOnExit&) = delete;
    RestoreOnExit& operator=(const RestoreOnExit&) = delete;
};

thread_local StampedNodeStates<SearchNodeState> tl_dijkstra_states;
thread_local std::vector<std::pair<double, int>> tl_dijkstra_open;
thread_local AStarBuffers tl_astar_buffers;
thread_local StampedNodeStates<BidirNodeState> tl_bidir_states;
thread_local std::vector<std::pair<double, int>> tl_bidir_forward_open;
thread_local std::vector<std::pair<double, int>> tl_bidir_backward_open;
// Thread-local rings and batch buffer for bucket searches (see bucket_ring.hpp). Safe per
// thread because no bucket search calls back into caller code.
thread_local std::vector<std::vector<int>> tl_forward_buckets;
thread_local std::vector<std::vector<int>> tl_backward_buckets;
thread_local std::vector<int> tl_bucket_batch;

// The number of node scans of the last search in this thread. A search that counts its
// node scans writes it once, at its end. reset_node_scans empties it
thread_local std::optional<size_t> tl_node_scans;
}

void reset_node_scans() {
    tl_node_scans.reset();
}

std::optional<size_t> get_last_node_scans() {
    return tl_node_scans;
}

// Shortest path algorithms
GraphResult Graph::dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_dijkstra = [](Graph&, const CsrGraph& g,
                               const NodeIdVariant& orig,
                               const NodeIdVariant& dest) -> GraphResult {
        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);
        std::unordered_map<int, double> dest_map;
        for (const auto& [did, ddist] : dest_entries) {
            dest_map[did] = ddist;
        }

        const size_t n = g.size();
        const auto [state, stamp] = tl_dijkstra_states.acquire(n);

        auto& open_leaves = tl_dijkstra_open;
        open_leaves.clear();
        const std::greater<> compare;

        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            state[oid].dist = odist;
            state[oid].pred = -1;
            state[oid].stamp = stamp;
            open_leaves.emplace_back(odist, oid);
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);

            auto it = dest_map.find(oid);
            if (it != dest_map.end()) {
                double direct = odist + it->second;
                if (direct < best_dist) {
                    best_dist = direct;
                    best_target = oid;
                }
            }
        }

        size_t node_scans = 0;
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            auto [current_distance, current_id] = open_leaves.back();
            open_leaves.pop_back();

            if (state[current_id].stamp == stamp && current_distance > state[current_id].dist) continue;
            if (current_distance >= best_dist) break;

            ++node_scans;
            for (const auto& [connected_id, connected_distance] : g[current_id]) {
                const double possible_distance = current_distance + connected_distance;
                if (state[connected_id].stamp != stamp || possible_distance < state[connected_id].dist) {
                    state[connected_id].dist = possible_distance;
                    state[connected_id].pred = current_id;
                    state[connected_id].stamp = stamp;
                    open_leaves.emplace_back(possible_distance, connected_id);
                    std::push_heap(open_leaves.begin(), open_leaves.end(), compare);

                    auto it = dest_map.find(connected_id);
                    if (it != dest_map.end()) {
                        double total_d = possible_distance + it->second;
                        if (total_d < best_dist) {
                            best_dist = total_d;
                            best_target = connected_id;
                        }
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        return GraphResult{
            build_path_from_states(state, stamp, best_target),
            best_dist
        };
    };

    return run_query_with_reducer(origin_id, destination_id, run_dijkstra);
}

GraphResult Graph::bidirectional_dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_bidir = [](
        Graph& graph_of_the_level,
        const CsrGraph& fwd_g,
        const NodeIdVariant& orig,
        const NodeIdVariant& dest
    ) -> GraphResult {
        bool is_reduced_g = (&fwd_g == &graph_of_the_level.reduced_graph);
        const auto& inv_g =
            is_reduced_g ? graph_of_the_level.reduced_inverse_graph
                         : (graph_of_the_level.ensure_inverse_graph(), graph_of_the_level.inverse_graph);

        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);
        std::unordered_map<int, double> orig_map(origin_entries.begin(), origin_entries.end());
        std::unordered_map<int, double> dest_map(dest_entries.begin(), dest_entries.end());

        const size_t n = fwd_g.size();
        const auto [state, stamp] = tl_bidir_states.acquire(n);

        auto& forward_open = tl_bidir_forward_open;
        auto& backward_open = tl_bidir_backward_open;
        forward_open.clear();
        backward_open.clear();
        const std::greater<> compare;

        double best_dist = std::numeric_limits<double>::infinity();
        int meeting_node = -1;

        for (const auto& [oid, odist] : origin_entries) {
            state[oid].forward_dist = odist;
            state[oid].forward_pred = -1;
            state[oid].forward_stamp = stamp;
            forward_open.emplace_back(odist, oid);
            std::push_heap(forward_open.begin(), forward_open.end(), compare);
        }

        for (const auto& [did, ddist] : dest_entries) {
            state[did].backward_dist = ddist;
            state[did].backward_pred = -1;
            state[did].backward_stamp = stamp;
            backward_open.emplace_back(ddist, did);
            std::push_heap(backward_open.begin(), backward_open.end(), compare);

            auto it = orig_map.find(did);
            if (it != orig_map.end()) {
                double cand = it->second + ddist;
                if (cand < best_dist) {
                    best_dist = cand;
                    meeting_node = did;
                }
            }
        }

        size_t node_scans = 0;
        while (!forward_open.empty() && !backward_open.empty()) {
            const double top_fwd = forward_open.front().first;
            const double top_bwd = backward_open.front().first;
            if (top_fwd + top_bwd >= best_dist) {
                break;
            }

            if (top_fwd <= top_bwd) {
                std::pop_heap(forward_open.begin(), forward_open.end(), compare);
                auto [cur_d, u] = forward_open.back();
                forward_open.pop_back();

                if (state[u].forward_stamp == stamp && cur_d == state[u].forward_dist) {
                    ++node_scans;
                    for (const auto& [v, w] : fwd_g[u]) {
                        const double new_d = cur_d + w;
                        if (state[v].forward_stamp != stamp || new_d < state[v].forward_dist) {
                            state[v].forward_dist = new_d;
                            state[v].forward_pred = u;
                            state[v].forward_stamp = stamp;
                            if (state[v].backward_stamp == stamp) {
                                const double total_d = new_d + state[v].backward_dist;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = v;
                                }
                            }
                            if (new_d + top_bwd < best_dist) {
                                forward_open.emplace_back(new_d, v);
                                std::push_heap(forward_open.begin(), forward_open.end(), compare);
                            }
                        }
                    }
                }
            } else {
                std::pop_heap(backward_open.begin(), backward_open.end(), compare);
                auto [cur_d, v] = backward_open.back();
                backward_open.pop_back();

                if (state[v].backward_stamp == stamp && cur_d == state[v].backward_dist) {
                    ++node_scans;
                    for (const auto& [u, w] : inv_g[v]) {
                        const double new_d = cur_d + w;
                        if (state[u].backward_stamp != stamp || new_d < state[u].backward_dist) {
                            state[u].backward_dist = new_d;
                            state[u].backward_pred = v;
                            state[u].backward_stamp = stamp;
                            if (state[u].forward_stamp == stamp) {
                                const double total_d = state[u].forward_dist + new_d;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = u;
                                }
                            }
                            if (new_d + top_fwd < best_dist) {
                                backward_open.emplace_back(new_d, u);
                                std::push_heap(backward_open.begin(), backward_open.end(), compare);
                            }
                        }
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (meeting_node == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        std::vector<int> forward_path;
        int curr = meeting_node;
        while (curr != -1) {
            forward_path.push_back(curr);
            if (orig_map.find(curr) != orig_map.end() && (state[curr].forward_stamp != stamp || state[curr].forward_pred == -1)) {
                break;
            }
            curr = (state[curr].forward_stamp == stamp) ? state[curr].forward_pred : -1;
        }
        std::reverse(forward_path.begin(), forward_path.end());

        std::vector<int> backward_path;
        curr = meeting_node;
        while (curr != -1) {
            if (dest_map.find(curr) != dest_map.end() && (state[curr].backward_stamp != stamp || state[curr].backward_pred == -1)) {
                break;
            }
            curr = (state[curr].backward_stamp == stamp) ? state[curr].backward_pred : -1;
            if (curr != -1) {
                backward_path.push_back(curr);
            }
        }

        forward_path.insert(forward_path.end(), backward_path.begin(), backward_path.end());
        return GraphResult{forward_path, best_dist};
    };

    return run_query_with_reducer(origin_id, destination_id, run_bidir, true);
}

// Bucket searches (Dial's algorithm). bucket_ring.hpp explains the bucket width, the ring
// size, the search steps and why the result is right.
GraphResult Graph::dijkstra_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                     std::optional<double> max_edge_weight,
                                     std::optional<double> bucket_width) {
    input_check(origin_id, destination_id);

    auto run_buckets = [max_edge_weight, bucket_width](
        Graph& graph_of_the_level,
        const CsrGraph& g,
        const NodeIdVariant& orig,
        const NodeIdVariant& dest
    ) -> GraphResult {
        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);
        // A node at an infinite distance has no bucket. On a reduced graph, a boundary node
        // gets this distance when its path to the node of the query takes an edge whose
        // weight is infinite. A caller can also give this distance.
        auto is_at_infinite_distance = [](const std::pair<int, double>& entry) {
            return !std::isfinite(entry.second);
        };
        std::erase_if(origin_entries, is_at_infinite_distance);
        std::erase_if(dest_entries, is_at_infinite_distance);
        std::unordered_map<int, double> dest_map(dest_entries.begin(), dest_entries.end());

        const auto [largest_finite_weight, median_finite_weight] =
            graph_of_the_level.get_largest_and_median_finite_weight(g);
        const auto [width, ring_size, ring_mask] = get_bucket_ring_parameters(
            largest_finite_weight, median_finite_weight, max_edge_weight, bucket_width);

        const size_t n = g.size();
        const auto [state, stamp] = tl_dijkstra_states.acquire(n);

        auto& buckets = tl_forward_buckets;
        BucketRingForOneSearch ring_for_search{buckets, ring_size};

        int64_t min_orig_dist = std::numeric_limits<int64_t>::max();
        for (const auto& [oid, odist] : origin_entries) {
            state[oid].dist = odist;
            state[oid].pred = -1;
            state[oid].stamp = stamp;
            int64_t ob = get_start_bucket_number(odist, width);
            buckets[ob & ring_mask].push_back(oid);
            if (ob < min_orig_dist) {
                min_orig_dist = ob;
            }
        }

        int64_t current_bucket_number = origin_entries.empty() ? 0 : min_orig_dist;
        size_t nodes_in_buckets = origin_entries.size();

        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;

        for (const auto& [did, ddist] : dest_entries) {
            if (state[did].stamp == stamp) {
                double direct = state[did].dist + ddist;
                if (direct < best_dist) {
                    best_dist = direct;
                    best_target = did;
                }
            }
        }

        // The current bucket is relaxed as one batch; nodes re-inserted into it wait for the
        // next batch
        auto& batch = tl_bucket_batch;
        batch.clear();
        size_t node_scans = 0;
        while (nodes_in_buckets > 0) {
            int bucket_idx = static_cast<int>(current_bucket_number & ring_mask);
            while (buckets[bucket_idx].empty()) {
                current_bucket_number++;
                bucket_idx = static_cast<int>(current_bucket_number & ring_mask);
                if (nodes_in_buckets == 0) break;
                if (best_dist < static_cast<double>(current_bucket_number) * width) break;
            }

            if (nodes_in_buckets == 0 || best_dist < static_cast<double>(current_bucket_number) * width) break;

            batch.swap(buckets[bucket_idx]);
            nodes_in_buckets -= batch.size();

            for (int current_id : batch) {
                const double node_distance = state[current_id].dist;
                if (static_cast<int64_t>(node_distance / width) < current_bucket_number) {
                    continue;
                }

                ++node_scans;
                for (const auto& [connected_id, connected_distance] : g[current_id]) {
                    double possible_distance = node_distance + connected_distance;
                    if (state[connected_id].stamp != stamp || possible_distance < state[connected_id].dist) {
                        state[connected_id].dist = possible_distance;
                        state[connected_id].pred = current_id;
                        state[connected_id].stamp = stamp;

                        auto it = dest_map.find(connected_id);
                        if (it != dest_map.end()) {
                            double tot = possible_distance + it->second;
                            if (tot < best_dist) {
                                best_dist = tot;
                                best_target = connected_id;
                            }
                        }

                        if (possible_distance < best_dist) {
                            buckets[static_cast<int64_t>(possible_distance / width) & ring_mask].push_back(connected_id);
                            nodes_in_buckets++;
                        }
                    }
                }
            }
            batch.clear();
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        return GraphResult{build_path_from_states(state, stamp, best_target), best_dist};
    };

    return run_query_with_reducer(origin_id, destination_id, run_buckets);
}

GraphResult Graph::bidirectional_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                         std::optional<double> max_edge_weight,
                                         std::optional<double> bucket_width) {
    input_check(origin_id, destination_id);

    auto run_bidir_buckets = [max_edge_weight, bucket_width](
        Graph& graph_of_the_level,
        const CsrGraph& fwd_g,
        const NodeIdVariant& orig,
        const NodeIdVariant& dest
    ) -> GraphResult {
        bool is_reduced_g = (&fwd_g == &graph_of_the_level.reduced_graph);
        const auto& inv_g =
            is_reduced_g ? graph_of_the_level.reduced_inverse_graph
                         : (graph_of_the_level.ensure_inverse_graph(), graph_of_the_level.inverse_graph);

        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);
        // A node at an infinite distance has no bucket. On a reduced graph, a boundary node
        // gets this distance when its path to the node of the query takes an edge whose
        // weight is infinite. A caller can also give this distance.
        auto is_at_infinite_distance = [](const std::pair<int, double>& entry) {
            return !std::isfinite(entry.second);
        };
        std::erase_if(origin_entries, is_at_infinite_distance);
        std::erase_if(dest_entries, is_at_infinite_distance);
        std::unordered_map<int, double> orig_map(origin_entries.begin(), origin_entries.end());
        std::unordered_map<int, double> dest_map(dest_entries.begin(), dest_entries.end());

        const auto [largest_finite_weight, median_finite_weight] =
            graph_of_the_level.get_largest_and_median_finite_weight(fwd_g);
        const auto [width, ring_size, ring_mask] = get_bucket_ring_parameters(
            largest_finite_weight, median_finite_weight, max_edge_weight, bucket_width);

        const size_t n = fwd_g.size();
        const auto [state, stamp] = tl_bidir_states.acquire(n);

        auto& forward_buckets = tl_forward_buckets;
        auto& backward_buckets = tl_backward_buckets;
        BucketRingForOneSearch forward_ring_for_search{forward_buckets, ring_size};
        BucketRingForOneSearch backward_ring_for_search{backward_buckets, ring_size};

        double best_dist = std::numeric_limits<double>::infinity();
        int meeting_node = -1;

        int64_t min_fwd = std::numeric_limits<int64_t>::max();
        for (const auto& [oid, odist] : origin_entries) {
            state[oid].forward_dist = odist;
            state[oid].forward_pred = -1;
            state[oid].forward_stamp = stamp;
            int64_t ob = get_start_bucket_number(odist, width);
            forward_buckets[ob & ring_mask].push_back(oid);
            if (ob < min_fwd) {
                min_fwd = ob;
            }
        }

        int64_t min_bwd = std::numeric_limits<int64_t>::max();
        for (const auto& [did, ddist] : dest_entries) {
            state[did].backward_dist = ddist;
            state[did].backward_pred = -1;
            state[did].backward_stamp = stamp;
            int64_t db = get_start_bucket_number(ddist, width);
            backward_buckets[db & ring_mask].push_back(did);
            if (db < min_bwd) {
                min_bwd = db;
            }

            auto it = orig_map.find(did);
            if (it != orig_map.end()) {
                double cand = it->second + ddist;
                if (cand < best_dist) {
                    best_dist = cand;
                    meeting_node = did;
                }
            }
        }

        int64_t forward_bucket_number = origin_entries.empty() ? 0 : min_fwd;
        int64_t backward_bucket_number = dest_entries.empty() ? 0 : min_bwd;
        size_t fwd_nodes_in_buckets = origin_entries.size();
        size_t bwd_nodes_in_buckets = dest_entries.size();

        auto& batch = tl_bucket_batch;
        batch.clear();
        size_t node_scans = 0;
        while (fwd_nodes_in_buckets > 0 && bwd_nodes_in_buckets > 0) {
            int fwd_bucket_idx = static_cast<int>(forward_bucket_number & ring_mask);
            while (forward_buckets[fwd_bucket_idx].empty()) {
                forward_bucket_number++;
                fwd_bucket_idx = static_cast<int>(forward_bucket_number & ring_mask);
                if (fwd_nodes_in_buckets == 0) break;
                if (static_cast<double>(forward_bucket_number + backward_bucket_number) * width >= best_dist) break;
            }

            int bwd_bucket_idx = static_cast<int>(backward_bucket_number & ring_mask);
            while (backward_buckets[bwd_bucket_idx].empty()) {
                backward_bucket_number++;
                bwd_bucket_idx = static_cast<int>(backward_bucket_number & ring_mask);
                if (bwd_nodes_in_buckets == 0) break;
                if (static_cast<double>(forward_bucket_number + backward_bucket_number) * width >= best_dist) break;
            }

            if (fwd_nodes_in_buckets == 0 || bwd_nodes_in_buckets == 0 ||
                static_cast<double>(forward_bucket_number + backward_bucket_number) * width >= best_dist) {
                break;
            }

            // The current bucket of the side with the lower cursor is relaxed as one batch;
            // nodes re-inserted into it wait for the next batch
            if (forward_bucket_number <= backward_bucket_number) {
                batch.swap(forward_buckets[fwd_bucket_idx]);
                fwd_nodes_in_buckets -= batch.size();

                for (int u : batch) {
                    if (state[u].forward_stamp == stamp && static_cast<int64_t>(state[u].forward_dist / width) < forward_bucket_number) {
                        continue;
                    }

                    double cur_d = state[u].forward_dist;
                    ++node_scans;
                    for (const auto& [v, w] : fwd_g[u]) {
                        double new_d = cur_d + w;
                        if (state[v].forward_stamp != stamp || new_d < state[v].forward_dist) {
                            state[v].forward_dist = new_d;
                            state[v].forward_pred = u;
                            state[v].forward_stamp = stamp;
                            if (state[v].backward_stamp == stamp) {
                                double total_d = new_d + state[v].backward_dist;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = v;
                                }
                            }
                            if (new_d + static_cast<double>(backward_bucket_number) * width < best_dist) {
                                forward_buckets[static_cast<int64_t>(new_d / width) & ring_mask].push_back(v);
                                fwd_nodes_in_buckets++;
                            }
                        }
                    }
                }
            } else {
                batch.swap(backward_buckets[bwd_bucket_idx]);
                bwd_nodes_in_buckets -= batch.size();

                for (int v : batch) {
                    if (state[v].backward_stamp == stamp && static_cast<int64_t>(state[v].backward_dist / width) < backward_bucket_number) {
                        continue;
                    }

                    double cur_d = state[v].backward_dist;
                    ++node_scans;
                    for (const auto& [u, w] : inv_g[v]) {
                        double new_d = cur_d + w;
                        if (state[u].backward_stamp != stamp || new_d < state[u].backward_dist) {
                            state[u].backward_dist = new_d;
                            state[u].backward_pred = v;
                            state[u].backward_stamp = stamp;
                            if (state[u].forward_stamp == stamp) {
                                double total_d = state[u].forward_dist + new_d;
                                if (total_d < best_dist) {
                                    best_dist = total_d;
                                    meeting_node = u;
                                }
                            }
                            if (new_d + static_cast<double>(forward_bucket_number) * width < best_dist) {
                                backward_buckets[static_cast<int64_t>(new_d / width) & ring_mask].push_back(u);
                                bwd_nodes_in_buckets++;
                            }
                        }
                    }
                }
            }
            batch.clear();
        }

        tl_node_scans = node_scans;
        if (meeting_node == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        std::vector<int> forward_path;
        int curr = meeting_node;
        while (curr != -1) {
            forward_path.push_back(curr);
            if (orig_map.find(curr) != orig_map.end() && (state[curr].forward_stamp != stamp || state[curr].forward_pred == -1)) {
                break;
            }
            curr = (state[curr].forward_stamp == stamp) ? state[curr].forward_pred : -1;
        }
        std::reverse(forward_path.begin(), forward_path.end());

        std::vector<int> backward_path;
        curr = meeting_node;
        while (curr != -1) {
            if (dest_map.find(curr) != dest_map.end() && (state[curr].backward_stamp != stamp || state[curr].backward_pred == -1)) {
                break;
            }
            curr = (state[curr].backward_stamp == stamp) ? state[curr].backward_pred : -1;
            if (curr != -1) {
                backward_path.push_back(curr);
            }
        }

        forward_path.insert(forward_path.end(), backward_path.begin(), backward_path.end());
        return GraphResult{forward_path, best_dist};
    };

    return run_query_with_reducer(origin_id, destination_id, run_bidir_buckets, true);
}

GraphResult Graph::dijkstra_negative(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                     std::optional<int> cycle_check_iterations) {
    input_check(origin_id, destination_id);

    auto run_negative = [cycle_check_iterations](
        Graph& graph_of_the_level,
        const CsrGraph& g,
        const NodeIdVariant& orig,
        const NodeIdVariant& dest
    ) -> GraphResult {
        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);

        size_t n = g.size();
        std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
        std::vector<int> predecessor(n, -1);

        using PQElement = std::pair<double, int>;
        std::priority_queue<PQElement, std::vector<PQElement>, std::greater<PQElement>> open_leaves;

        for (const auto& [oid, odist] : origin_entries) {
            distance_matrix[oid] = odist;
            open_leaves.push({odist, oid});
        }

        int cycle_iteration = 0;
        int check_iterations = cycle_check_iterations.value_or(n);

        while (!open_leaves.empty()) {
            auto [current_distance, current_id] = open_leaves.top();
            open_leaves.pop();

            if (current_distance == distance_matrix[current_id]) {
                cycle_iteration++;
                if (cycle_iteration >= check_iterations) {
                    cycle_iteration = 0;
                    graph_of_the_level.cycle_check(predecessor, current_id);
                }

                for (const auto& [connected_id, connected_distance] : g[current_id]) {
                    double possible_distance = current_distance + connected_distance;
                    if (possible_distance < distance_matrix[connected_id]) {
                        distance_matrix[connected_id] = possible_distance;
                        predecessor[connected_id] = current_id;
                        open_leaves.push({possible_distance, connected_id});
                    }
                }
            }
        }

        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;
        for (const auto& [did, ddist] : dest_entries) {
            if (distance_matrix[did] != std::numeric_limits<double>::infinity()) {
                double tot = distance_matrix[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        return GraphResult{
            graph_of_the_level.reconstruct_path(best_target, predecessor),
            best_dist
        };
    };

    return run_query_with_reducer(origin_id, destination_id, run_negative);
}

// A* computes the heuristic of a node with one call of heuristic_fn per
// destination node. Above this number of destination nodes, A* is slower than
// Dijkstra on the built-in networks. The heuristic is then the smallest exit
// distance, and the search scans the nodes in the order of Dijkstra.
constexpr size_t MAX_DESTINATION_NODES_WITH_HEURISTIC = 4;

template <typename EstimateFn>
GraphResult Graph::run_a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                               size_t destination_node_count, EstimateFn&& estimate_to_destination) {
    const bool calls_heuristic = destination_node_count <= MAX_DESTINATION_NODES_WITH_HEURISTIC;
    auto run_astar = [calls_heuristic, &estimate_to_destination](
        Graph&,
        const CsrGraph& g,
        const NodeIdVariant& orig,
        const NodeIdVariant& dest
    ) -> GraphResult {
        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);
        std::unordered_map<int, double> dest_map(dest_entries.begin(), dest_entries.end());

        size_t n = g.size();
        // A search called from heuristic_fn uses buffers of its own. The buffers grow before
        // the flag is set, so a failed allocation leaves the flag as it was.
        AStarBuffers nested_buffers;
        AStarBuffers& buffers = tl_astar_is_running ? nested_buffers : tl_astar_buffers;
        const auto [state, stamp] = buffers.node_states.acquire(n);
        if (buffers.node_heuristics.size() < n) {
            buffers.node_heuristics.resize(n);
        }
        buffers.queue_entries.clear();
        RestoreOnExit restore{tl_astar_is_running};
        auto* node_heuristics = buffers.node_heuristics.data();
        auto& open_leaves = buffers.queue_entries;
        const std::greater<> compare;

        // Every route ends with an exit distance, so this distance is a lower
        // bound on every graph. The explanation of graph.py gives the example.
        double smallest_exit_distance = std::numeric_limits<double>::infinity();
        for (const auto& [did, ddist] : dest_entries) {
            smallest_exit_distance = std::min(smallest_exit_distance, ddist);
        }
        auto h_to_dest = [&](int u) -> double {
            if (!calls_heuristic) {
                return smallest_exit_distance;
            }
            return std::max(smallest_exit_distance, estimate_to_destination(u));
        };

        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            state[oid].dist = odist;
            state[oid].pred = -1;
            state[oid].stamp = stamp;
            node_heuristics[oid] = h_to_dest(oid);
            open_leaves.push_back({odist + node_heuristics[oid], odist, oid});
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);

            auto it = dest_map.find(oid);
            if (it != dest_map.end()) {
                double cand = odist + it->second;
                if (cand < best_dist) {
                    best_dist = cand;
                    best_target = oid;
                }
            }
        }

        size_t node_scans = 0;
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            const auto [key, current_distance, current_id] = open_leaves.back();
            open_leaves.pop_back();

            // No route through a node left in the queue is shorter than its key.
            if (key >= best_dist) {
                break;
            }
            // A shorter distance to this node was found after this entry.
            if (current_distance > state[current_id].dist) {
                continue;
            }

            ++node_scans;
            for (const auto& [connected_id, connected_distance] : g[current_id]) {
                double possible_distance = current_distance + connected_distance;
                const bool was_reached = (state[connected_id].stamp == stamp);
                if (!was_reached || possible_distance < state[connected_id].dist) {
                    state[connected_id].dist = possible_distance;
                    state[connected_id].pred = current_id;
                    state[connected_id].stamp = stamp;
                    // A node reached again keeps its heuristic.
                    if (!was_reached) {
                        node_heuristics[connected_id] = h_to_dest(connected_id);
                    }

                    auto it = dest_map.find(connected_id);
                    if (it != dest_map.end()) {
                        double tot = possible_distance + it->second;
                        if (tot < best_dist) {
                            best_dist = tot;
                            best_target = connected_id;
                        }
                    }

                    double connected_key = possible_distance + node_heuristics[connected_id];
                    if (connected_key < best_dist) {
                        open_leaves.push_back({connected_key, possible_distance, connected_id});
                        std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        return GraphResult{build_path_from_states(state, stamp, best_target), best_dist};
    };

    return run_query_with_reducer(origin_id, destination_id, run_astar);
}

GraphResult Graph::a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                          std::function<double(int, int)> heuristic_fn) {
    if (!heuristic_fn) {
        return dijkstra(origin_id, destination_id);
    }

    input_check(origin_id, destination_id);

    // The estimate reads the destination nodes of this call. On a reduced
    // graph, the search gets boundary nodes in their place.
    const auto destination_entries = get_node_entries(destination_id);
    auto estimate_to_destination = [&heuristic_fn, &destination_entries](int node) -> double {
        double smallest_estimate = std::numeric_limits<double>::infinity();
        for (const auto& [did, ddist] : destination_entries) {
            smallest_estimate = std::min(smallest_estimate, heuristic_fn(node, did) + ddist);
        }
        return smallest_estimate;
    };
    return run_a_star(origin_id, destination_id, destination_entries.size(), estimate_to_destination);
}

GraphResult Graph::a_star_great_circle(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                       const double* latitudes, const double* longitudes, double radius) {
    input_check(origin_id, destination_id);

    // A destination node of the call, with the values that the formula reads
    struct DestinationPoint {
        double latitude;
        double longitude;
        double cos_latitude;
        double exit_distance;
    };
    std::vector<DestinationPoint> destinations;
    for (const auto& [did, ddist] : get_node_entries(destination_id)) {
        destinations.push_back({latitudes[did], longitudes[did], std::cos(latitudes[did]), ddist});
    }
    // The formula and the order of its operations are those of
    // _a_star_great_circle in graph.py. A square is x * x and a root is
    // std::sqrt: both are correctly rounded IEEE operations, so both builds compute the
    // same values. std::pow can differ in the last bit.
    auto estimate_to_destination = [latitudes, longitudes, radius, &destinations](int node) -> double {
        const double node_latitude = latitudes[node];
        const double node_longitude = longitudes[node];
        const double cos_node_latitude = std::cos(node_latitude);
        double smallest_estimate = std::numeric_limits<double>::infinity();
        for (const auto& destination : destinations) {
            const double sin_half_latitude_difference = std::sin((destination.latitude - node_latitude) / 2);
            const double sin_half_longitude_difference = std::sin((destination.longitude - node_longitude) / 2);
            const double a = sin_half_latitude_difference * sin_half_latitude_difference
                + cos_node_latitude * destination.cos_latitude
                * (sin_half_longitude_difference * sin_half_longitude_difference);
            const double estimate = 2 * std::asin(std::sqrt(a)) * radius + destination.exit_distance;
            smallest_estimate = std::min(smallest_estimate, estimate);
        }
        return smallest_estimate;
    };
    return run_a_star(origin_id, destination_id, destinations.size(), estimate_to_destination);
}

GraphResult Graph::bellman_ford(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_bf = [](
        Graph& graph_of_the_level,
        const CsrGraph& g,
        const NodeIdVariant& orig,
        const NodeIdVariant& dest
    ) -> GraphResult {
        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);

        size_t n = g.size();
        std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
        std::vector<int> predecessor(n, -1);

        for (const auto& [oid, odist] : origin_entries) {
            distance_matrix[oid] = odist;
        }

        for (size_t i = 0; i < n; ++i) {
            bool updated = false;
            for (size_t current_id = 0; current_id < n; ++current_id) {
                double current_distance = distance_matrix[current_id];
                if (current_distance == std::numeric_limits<double>::infinity()) {
                    continue;
                }

                for (const auto& [connected_id, connected_distance] : g[current_id]) {
                    double possible_distance = current_distance + connected_distance;
                    if (possible_distance < distance_matrix[connected_id]) {
                        distance_matrix[connected_id] = possible_distance;
                        predecessor[connected_id] = current_id;
                        updated = true;
                        if (i == n - 1) {
                            throw NegativeCycleException("Graph contains a negative weight cycle");
                        }
                    }
                }
            }
            if (!updated) {
                break;
            }
        }

        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;
        for (const auto& [did, ddist] : dest_entries) {
            if (distance_matrix[did] != std::numeric_limits<double>::infinity()) {
                double tot = distance_matrix[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        return GraphResult{
            graph_of_the_level.reconstruct_path(best_target, predecessor),
            best_dist
        };
    };

    return run_query_with_reducer(origin_id, destination_id, run_bf);
}

GraphResult Graph::bmssp(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id) {
    input_check(origin_id, destination_id);

    auto run_bmssp = [](
        Graph&,
        const CsrGraph& g,
        const NodeIdVariant& orig,
        const NodeIdVariant& dest
    ) -> GraphResult {
        auto origin_entries = get_node_entries(orig);
        auto dest_entries = get_node_entries(dest);
        const size_t n = g.size();

        const bool multi_source = (origin_entries.size() > 1 || (!origin_entries.empty() && origin_entries.front().second != 0.0));

        std::vector<double> distances;
        std::vector<int>    preds;

        if (!multi_source && origin_entries.size() == 1) {
            spp_expected::bmssp<double> solver(g.to_rows());
            solver.prepare_graph(false);

            int src = origin_entries.front().first;
            auto [dist, pred] = solver.execute(src);
            distances = std::move(dist);
            preds     = std::move(pred);
        } else {
            std::vector<std::vector<std::pair<int, double>>> augmented = g.to_rows();
            std::vector<std::pair<int, double>> super_edges;
            super_edges.reserve(origin_entries.size());
            for (const auto& [oid, odist] : origin_entries) {
                super_edges.emplace_back(oid, odist);
            }
            augmented.push_back(std::move(super_edges));

            spp_expected::bmssp<double> aug_solver(augmented);
            aug_solver.prepare_graph(false);

            int super_src = static_cast<int>(augmented.size()) - 1;
            auto [dist, pred] = aug_solver.execute(super_src);

            dist.resize(n);
            pred.resize(n);

            for (size_t i = 0; i < n; ++i) {
                if (pred[i] == super_src) {
                    pred[i] = -1;
                }
            }

            distances = std::move(dist);
            preds     = std::move(pred);
        }

        const double solver_inf = std::numeric_limits<double>::max() / 10.0;
        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;

        for (const auto& [did, ddist] : dest_entries) {
            if (distances[did] < solver_inf) {
                double tot = distances[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || best_dist == std::numeric_limits<double>::infinity()) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        std::vector<int> path;
        {
            int cur = best_target;
            while (true) {
                path.push_back(cur);
                int p = preds[cur];
                if (p == cur || p == -1) break;
                cur = p;
            }
            std::reverse(path.begin(), path.end());
        }

        return GraphResult{path, best_dist};
    };

    return run_query_with_reducer(origin_id, destination_id, run_bmssp);
}

GraphResult Graph::cached_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    int orig = -1;
    bool is_single_origin = false;

    if (std::holds_alternative<int>(origin_id)) {
        orig = std::get<int>(origin_id);
        is_single_origin = true;
    } else if (std::holds_alternative<std::unordered_map<int, double>>(origin_id)) {
        const auto& map = std::get<std::unordered_map<int, double>>(origin_id);
        if (map.size() == 1) {
            orig = map.begin()->first;
            is_single_origin = true;
        }
    } else if (std::holds_alternative<std::set<int>>(origin_id)) {
        const auto& s = std::get<std::set<int>>(origin_id);
        if (s.size() == 1) {
            orig = *s.begin();
            is_single_origin = true;
        }
    }

    if (is_single_origin) {
        // After create_reduction(), this method builds its shortest path tree on the reduced
        // graph. The other searches also run on the reduced graph.
        auto run_cached = [this, orig, length_only, &origin_id, &destination_id](
                              Graph&,
                              const CsrGraph& g,
                              const NodeIdVariant& orig_v,
                              const NodeIdVariant& dest) -> GraphResult {
            if (reduction_ && is_same_chain(origin_id, destination_id)) {
                // Same chain: solved on the original graph, not cached
                auto res = dijkstra(orig_v, dest);
                if (length_only) {
                    res.path = {};
                }
                return res;
            }
            if (reduction_ && !reduction_->has_routes_to_the_boundary() && is_reduced[orig]) {
                // The reduction has no routes to the boundary for this origin. Its tree starts at
                // the boundary nodes of its chain, with the weights of its routes. The cache keeps
                // this tree, so a later query from the same origin avoids rebuilding the tree.
                // The start distance of the query is added to the length of each route.
                if (cache[orig].predecessors.empty()) {
                    std::unordered_map<int, double> tree_origin;
                    for (const RouteToTheBoundary& route :
                         find_routes_to_the_boundary(this->graph(), *reduction_, orig, false)) {
                        tree_origin[route.kept_node_id] = route.weight;
                    }
                    if (tree_origin.empty()) {
                        throw PathNotFoundException("The origin and destination nodes are not connected.");
                    }
                    cache[orig] = shortest_path_tree(g, tree_origin);
                    // The tree holds the distance of the origin to itself, as the tree of a
                    // reduction with routes to the boundary does.
                    cache[orig].distance_matrix[orig] = 0.0;
                }
                GraphResult res = get_tree_path(cache[orig].origin_id, dest, cache[orig], length_only);
                res.length += get_node_entries(origin_id).front().second;
                return res;
            }
            if (cache[orig].predecessors.empty()) {
                cache[orig] = shortest_path_tree(g, orig);
            }
            return get_tree_path(orig_v, dest, cache[orig], length_only);
        };
        // The cached trees belong to this graph object, so the search keeps the caller's graph
        // and stays on the first level.
        return run_query_with_reducer(origin_id, destination_id, run_cached, false, true);
    }

    auto res = dijkstra(origin_id, destination_id);
    if (length_only) {
        res.path = {};
    }
    return res;
}

std::pair<const Graph*, Graph::HierarchyCoreMode> Graph::select_compact_core_owner() {
    if (!reduction_) {
        return {nullptr, HierarchyCoreMode::Full};
    }
    validate_non_negative_weights();
    // Only build the hierarchy on level 2 when level 2 keeps enough nodes to form a
    // routing skeleton; if level 2 collapses almost the entire level-1 core into one
    // chain, level 1's compact core is already tiny and avoids chain-wide Dijkstra.
    constexpr size_t MIN_SECOND_LEVEL_KEPT_NODES = 32;
    if (second_level_graph_ && second_level_graph_->reduction_) {
        second_level_graph_->ensure_compact_core(is_reduced);
        if (second_level_graph_->get_kept_node_ids().size() >= MIN_SECOND_LEVEL_KEPT_NODES) {
            return {second_level_graph_.get(), HierarchyCoreMode::Level2};
        }
    }
    ensure_compact_core();
    if (!get_kept_node_ids().empty()) {
        return {this, HierarchyCoreMode::Level1};
    }
    return {nullptr, HierarchyCoreMode::Full};
}

std::shared_ptr<CHGraph> Graph::build_ch_hierarchy() {
    ensure_reduction();
    const CHSettings settings = *ch_settings_;
    try {
        const auto [owner, mode] = select_compact_core_owner();
        ch_core_mode_ = mode;
        if (owner != nullptr) {
            ch_graph_ = owner->create_compact_ch_graph(settings.heuristic_fn.call, settings.settled_limit);
        } else {
            ch_graph_ = create_ch_graph(settings.heuristic_fn.call, settings.settled_limit);
        }
    } catch (...) {
        remove_contraction_hierarchy();
        throw;
    }
    return ch_graph_;
}

std::shared_ptr<TNRGraph> Graph::build_tnr_hierarchy() {
    ensure_reduction();
    const TNRSettings settings = *tnr_settings_;
    try {
        const auto [owner, mode] = select_compact_core_owner();
        tnr_core_mode_ = mode;
        if (owner != nullptr) {
            tnr_graph_ = owner->create_compact_tnr_graph(
                settings.num_transit_nodes, settings.heuristic_fn.call, settings.settled_limit);
        } else {
            tnr_graph_ = create_tnr_graph(
                settings.num_transit_nodes, settings.heuristic_fn.call, settings.settled_limit);
        }
    } catch (...) {
        remove_tnr_hierarchy();
        throw;
    }
    return tnr_graph_;
}

namespace {

struct BoundarySlot {
    double dist;
    int orig_node;
    int32_t edge_id;
    int32_t entry_index;
    int32_t hidden_index;
    uint32_t stamp = 0;
};

struct StampedBoundaryMap {
    std::vector<BoundarySlot> slots;
    std::vector<std::pair<int, double>> entries;
    std::vector<std::vector<int>> hidden_vecs;
    uint32_t current_stamp = 0;
    double min_dist = std::numeric_limits<double>::infinity();

    void reset(size_t capacity) {
        if (slots.size() < capacity) {
            slots.resize(capacity);
        }
        ++current_stamp;
        if (current_stamp == 0) {
            std::fill(slots.begin(), slots.end(), BoundarySlot{});
            current_stamp = 1;
        }
        entries.clear();
        hidden_vecs.clear();
        min_dist = std::numeric_limits<double>::infinity();
    }

    bool relax(int key, double dist, int orig_node, int32_t edge_id) {
        BoundarySlot& s = slots[key];
        if (s.stamp != current_stamp) {
            s.stamp = current_stamp;
            s.dist = dist;
            s.orig_node = orig_node;
            s.edge_id = edge_id;
            s.entry_index = static_cast<int32_t>(entries.size());
            s.hidden_index = -1;
            entries.emplace_back(key, dist);
            if (dist < min_dist) {
                min_dist = dist;
            }
            return true;
        }
        if (dist < s.dist) {
            s.dist = dist;
            s.orig_node = orig_node;
            s.edge_id = edge_id;
            s.hidden_index = -1;
            entries[s.entry_index].second = dist;
            if (dist < min_dist) {
                min_dist = dist;
            }
            return true;
        }
        return false;
    }

    bool relax_with_hidden(int key, double dist, int orig_node, std::vector<int>&& hidden) {
        if (!relax(key, dist, orig_node, -1)) {
            return false;
        }
        if (!hidden.empty()) {
            slots[key].hidden_index = static_cast<int32_t>(hidden_vecs.size());
            hidden_vecs.push_back(std::move(hidden));
        }
        return true;
    }

    const BoundarySlot* find(int key) const {
        if (key < 0 || static_cast<size_t>(key) >= slots.size()) {
            return nullptr;
        }
        const BoundarySlot& s = slots[key];
        return (s.stamp == current_stamp) ? &s : nullptr;
    }
};

void fill_entries_into(const NodeIdVariant& id, std::vector<std::pair<int, double>>& out) {
    out.clear();
    if (std::holds_alternative<int>(id)) {
        out.emplace_back(std::get<int>(id), 0.0);
    } else if (std::holds_alternative<std::unordered_map<int, double>>(id)) {
        const auto& m = std::get<std::unordered_map<int, double>>(id);
        out.reserve(m.size());
        for (const auto& [nid, dist] : m) {
            out.emplace_back(nid, dist);
        }
    } else if (std::holds_alternative<std::set<int>>(id)) {
        const auto& s = std::get<std::set<int>>(id);
        out.reserve(s.size());
        for (int nid : s) {
            out.emplace_back(nid, 0.0);
        }
    }
}

void populate_boundary_map(
    const Graph& level,
    const CsrGraph& base_graph,
    const CsrGraph& reduced_csr,
    const std::vector<std::pair<int, double>>& input_entries,
    bool inverse,
    bool use_core_ids,
    bool length_only,
    StampedBoundaryMap& out_map
) {
    const auto is_red = level.get_is_reduced_internal();
    const auto& reduction = level.get_reduction();
    const bool has_routes = reduction->has_routes_to_the_boundary();
    const auto& node_to_core = level.get_node_to_core_id();
    const size_t capacity = use_core_ids ? level.get_kept_node_ids().size() : static_cast<size_t>(base_graph.size());
    out_map.reset(capacity);

    const auto r_off = has_routes ? reduced_csr.all_node_first_edge_ids() : std::span<const int32_t>{};
    const auto r_dst = has_routes ? reduced_csr.all_edge_destination_node_ids() : std::span<const int32_t>{};
    const auto r_w = has_routes ? reduced_csr.all_weights() : std::span<const double>{};

    for (const auto& [nid, start_d] : input_entries) {
        if (!std::isfinite(start_d)) {
            continue;
        }
        if (!is_red[nid]) {
            const int key = use_core_ids ? node_to_core[nid] : nid;
            if (key >= 0) {
                out_map.relax(key, start_d, nid, -1);
            }
        } else if (has_routes) {
            for (int32_t e = r_off[nid]; e < r_off[nid + 1]; ++e) {
                const double w = r_w[e];
                if (!std::isfinite(w)) {
                    continue;
                }
                const int kept_u = r_dst[e];
                const int key = use_core_ids ? node_to_core[kept_u] : kept_u;
                if (key >= 0) {
                    out_map.relax(key, start_d + w, nid, e);
                }
            }
        } else {
            for (RouteToTheBoundary& route :
                 find_routes_to_the_boundary(base_graph, *reduction, nid, inverse)) {
                if (!std::isfinite(route.weight)) {
                    continue;
                }
                const int key = use_core_ids ? node_to_core[route.kept_node_id] : route.kept_node_id;
                if (key >= 0) {
                    if (inverse && !length_only) {
                        out_map.relax_with_hidden(key, start_d + route.weight, nid, std::move(route.hidden_node_ids));
                    } else {
                        out_map.relax(key, start_d + route.weight, nid, -1);
                    }
                }
            }
        }
    }
}

void append_origin_leg_from_slot(
    const CsrGraph& base_graph,
    const GraphReduction& reduction,
    const BoundarySlot* slot,
    int kept_node,
    std::vector<int>& out
) {
    if (slot == nullptr || slot->orig_node == kept_node) {
        return;
    }
    const int orig_src = slot->orig_node;
    out.push_back(orig_src);
    if (reduction.has_routes_to_the_boundary()) {
        if (slot->edge_id != -1) {
            append_hidden_nodes(reduction.reduced_graph, slot->edge_id, out);
        }
    } else {
        const int32_t chain_id = reduction.node_chain_ids[orig_src];
        std::vector<int> hidden = find_hidden_nodes_between(base_graph, reduction, orig_src, kept_node, chain_id);
        out.insert(out.end(), hidden.begin(), hidden.end());
    }
}

void append_dest_leg_from_slot(
    const GraphReduction& reduction,
    const StampedBoundaryMap& dest_map,
    const BoundarySlot* slot,
    int kept_node,
    std::vector<int>& out
) {
    if (slot == nullptr || slot->orig_node == kept_node) {
        return;
    }
    if (reduction.has_routes_to_the_boundary()) {
        if (slot->edge_id != -1) {
            const size_t before = out.size();
            append_hidden_nodes(reduction.reduced_inverse_graph, slot->edge_id, out);
            std::reverse(out.begin() + static_cast<std::ptrdiff_t>(before), out.end());
        }
    } else if (slot->hidden_index >= 0) {
        const auto& hidden = dest_map.hidden_vecs[slot->hidden_index];
        out.insert(out.end(), hidden.begin(), hidden.end());
    }
    out.push_back(slot->orig_node);
}

thread_local std::vector<std::pair<int, double>> tl_input_orig;
thread_local std::vector<std::pair<int, double>> tl_input_dest;
thread_local StampedBoundaryMap tl_l1_orig_map;
thread_local StampedBoundaryMap tl_l1_dest_map;
thread_local StampedBoundaryMap tl_core_orig_map;
thread_local StampedBoundaryMap tl_core_dest_map;

thread_local std::vector<uint32_t> tl_dest_chain_stamp;
thread_local std::vector<uint32_t> tl_shared_chain_stamp;
thread_local uint32_t tl_chain_stamp_val = 0;
thread_local std::vector<std::pair<int, double>> tl_sc_orig;
thread_local std::vector<std::pair<int, double>> tl_sc_dest;
thread_local std::vector<double> tl_sc_dest_dist;
thread_local std::vector<uint32_t> tl_sc_dest_stamp;
thread_local uint32_t tl_sc_dest_stamp_val = 0;

}  // namespace

std::optional<GraphResult> Graph::search_same_chain_intra(
    const Graph& level,
    const std::vector<std::pair<int, double>>& orig_entries,
    const std::vector<std::pair<int, double>>& dest_entries,
    bool length_only
) {
    const auto chain_ids = level.reduced_node_chain_ids;
    if (chain_ids.empty() || orig_entries.empty() || dest_entries.empty()) {
        return std::nullopt;
    }
    const size_t n = chain_ids.size();

    tl_sc_orig.clear();
    tl_sc_dest.clear();

    if (orig_entries.size() == 1 && dest_entries.size() == 1) {
        const auto [s, d_s] = orig_entries[0];
        const auto [t, d_t] = dest_entries[0];
        if (!std::isfinite(d_s) || !std::isfinite(d_t)) {
            return std::nullopt;
        }
        const int32_t cs = chain_ids[s];
        if (cs < 0 || cs != chain_ids[t]) {
            return std::nullopt;
        }
        if (s == t) {
            return GraphResult{length_only ? std::vector<int>{} : std::vector<int>{s}, d_s + d_t};
        }
        tl_sc_orig.emplace_back(s, d_s);
        tl_sc_dest.emplace_back(t, d_t);
    } else {
        if (tl_dest_chain_stamp.size() < n) {
            tl_dest_chain_stamp.resize(n, 0);
            tl_shared_chain_stamp.resize(n, 0);
        }
        if (++tl_chain_stamp_val == 0) {
            std::fill(tl_dest_chain_stamp.begin(), tl_dest_chain_stamp.end(), 0);
            std::fill(tl_shared_chain_stamp.begin(), tl_shared_chain_stamp.end(), 0);
            tl_chain_stamp_val = 1;
        }
        const uint32_t cstamp = tl_chain_stamp_val;

        for (const auto& [did, ddist] : dest_entries) {
            if (!std::isfinite(ddist)) {
                continue;
            }
            const int32_t c = chain_ids[did];
            if (c >= 0) {
                tl_dest_chain_stamp[c] = cstamp;
            }
        }
        for (const auto& [oid, odist] : orig_entries) {
            if (!std::isfinite(odist)) {
                continue;
            }
            const int32_t c = chain_ids[oid];
            if (c >= 0 && tl_dest_chain_stamp[c] == cstamp) {
                tl_sc_orig.emplace_back(oid, odist);
                tl_shared_chain_stamp[c] = cstamp;
            }
        }
        if (tl_sc_orig.empty()) {
            return std::nullopt;
        }
        for (const auto& [did, ddist] : dest_entries) {
            if (!std::isfinite(ddist)) {
                continue;
            }
            const int32_t c = chain_ids[did];
            if (c >= 0 && tl_shared_chain_stamp[c] == cstamp) {
                tl_sc_dest.emplace_back(did, ddist);
            }
        }
    }

    // Chain-restricted Dijkstra (touches only reduced nodes in shared chains).
    const CsrGraph& fwd_g = level.graph();
    const std::greater<> compare;
    if (tl_sc_dest_stamp.size() < n) {
        tl_sc_dest_stamp.resize(n, 0);
        tl_sc_dest_dist.resize(n, 0.0);
    }
    if (++tl_sc_dest_stamp_val == 0) {
        std::fill(tl_sc_dest_stamp.begin(), tl_sc_dest_stamp.end(), 0);
        tl_sc_dest_stamp_val = 1;
    }
    const uint32_t dst_stamp = tl_sc_dest_stamp_val;
    double min_dest_d = std::numeric_limits<double>::infinity();
    for (const auto& [did, ddist] : tl_sc_dest) {
        if (tl_sc_dest_stamp[did] != dst_stamp || ddist < tl_sc_dest_dist[did]) {
            tl_sc_dest_stamp[did] = dst_stamp;
            tl_sc_dest_dist[did] = ddist;
            if (ddist < min_dest_d) {
                min_dest_d = ddist;
            }
        }
    }

    const auto [state, stamp] = tl_dijkstra_states.acquire(n);
    auto& open_leaves = tl_dijkstra_open;
    open_leaves.clear();

    double best_dist = std::numeric_limits<double>::infinity();
    int best_target = -1;

    for (const auto& [oid, odist] : tl_sc_orig) {
        if (state[oid].stamp != stamp || odist < state[oid].dist) {
            state[oid].dist = odist;
            state[oid].pred = -1;
            state[oid].stamp = stamp;
            open_leaves.emplace_back(odist, oid);
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
        }
        if (tl_sc_dest_stamp[oid] == dst_stamp) {
            const double direct = state[oid].dist + tl_sc_dest_dist[oid];
            if (direct < best_dist) {
                best_dist = direct;
                best_target = oid;
            }
        }
    }

    while (!open_leaves.empty()) {
        std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
        const auto [cur_d, u] = open_leaves.back();
        open_leaves.pop_back();
        if (cur_d > state[u].dist) {
            continue;
        }
        if (cur_d + min_dest_d >= best_dist) {
            break;
        }
        const int32_t u_chain = chain_ids[u];
        for (const auto& [v, w] : fwd_g[u]) {
            if (chain_ids[v] != u_chain || !std::isfinite(w)) {
                continue;
            }
            const double new_d = cur_d + w;
            if (state[v].stamp != stamp || new_d < state[v].dist) {
                state[v].dist = new_d;
                state[v].pred = u;
                state[v].stamp = stamp;
                if (tl_sc_dest_stamp[v] == dst_stamp) {
                    const double tot = new_d + tl_sc_dest_dist[v];
                    if (tot < best_dist) {
                        best_dist = tot;
                        best_target = v;
                    }
                }
                if (new_d + min_dest_d < best_dist) {
                    open_leaves.emplace_back(new_d, v);
                    std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                }
            }
        }
    }

    if (best_target == -1 || !std::isfinite(best_dist)) {
        return std::nullopt;
    }
    if (length_only) {
        return GraphResult{{}, best_dist};
    }
    return GraphResult{build_path_from_states(state, stamp, best_target), best_dist};
}

template <typename Hierarchy>
GraphResult Graph::run_single_level_compact_hierarchy(
    const Graph& level,
    const std::vector<std::pair<int, double>>& input_orig,
    const std::vector<std::pair<int, double>>& input_dest,
    bool length_only,
    const Hierarchy& hierarchy
) {
    // Any path between endpoints sharing a chain either stays strictly inside that chain
    // (handled by search_same_chain_intra) or visits at least one kept node (handled by
    // the compact-core hierarchy below).
    std::optional<GraphResult> intra_res =
        search_same_chain_intra(level, input_orig, input_dest, length_only);

    const auto& kept_ids = level.get_kept_node_ids();
    const auto& core_orig_eids = level.get_compact_core_orig_edge_ids();
    const bool has_routes = level.reduction_->has_routes_to_the_boundary();

    populate_boundary_map(level, level.graph(), level.reduced_graph, input_orig, false, true, length_only, tl_core_orig_map);
    populate_boundary_map(level, level.graph(), level.reduced_inverse_graph, input_dest, true, true, length_only, tl_core_dest_map);

    if (tl_core_orig_map.entries.empty() || tl_core_dest_map.entries.empty()) {
        if (intra_res.has_value()) {
            return std::move(*intra_res);
        }
        throw PathNotFoundException("No path found between origin and destination");
    }

    // All edge weights in the hierarchy are non-negative, so any path through the kept core
    // has length at least min_orig + min_dest.
    if (intra_res.has_value() && intra_res->length <= tl_core_orig_map.min_dist + tl_core_dest_map.min_dist) {
        return std::move(*intra_res);
    }

    struct CoreOriginLegCtx {
        const Graph* level;
        const StampedBoundaryMap* orig_map;
    };
    CoreOriginLegCtx origin_leg_ctx{&level, &tl_core_orig_map};

    CHGraph::CoreExpansionContext ctx;
    if (!length_only) {
        ctx.core_to_orig = kept_ids.data();
        ctx.core_orig_edge_ids = core_orig_eids.data();
        ctx.orig_reduced_graph = &level.reduction_->reduced_graph;
        ctx.has_routes_to_the_boundary = has_routes;
        ctx.append_searched_hidden = &GraphReducer::append_searched_core_hidden_cb;
        ctx.reducer_ptr = static_cast<const GraphReducer*>(&level);
        ctx.origin_leg_ctx = &origin_leg_ctx;
        ctx.append_origin_leg = [](const void* raw, int first_core, std::vector<int>& out) {
            const auto* lc = static_cast<const CoreOriginLegCtx*>(raw);
            append_origin_leg_from_slot(
                lc->level->graph(),
                *lc->level->reduction_,
                lc->orig_map->find(first_core),
                lc->level->get_kept_node_ids()[first_core],
                out);
        };
    }

    int first_core = -1;
    int last_core = -1;
    GraphResult res;
    try {
        res = hierarchy.search_entries_core_expanded(
            tl_core_orig_map.entries, tl_core_dest_map.entries, length_only, ctx, first_core, last_core);
    } catch (const PathNotFoundException&) {
        if (intra_res.has_value()) {
            return std::move(*intra_res);
        }
        throw;
    }

    if (intra_res.has_value() && intra_res->length <= res.length) {
        return std::move(*intra_res);
    }

    if (!length_only && last_core != -1) {
        append_dest_leg_from_slot(
            *level.reduction_, tl_core_dest_map, tl_core_dest_map.find(last_core), kept_ids[last_core], res.path);
    }
    return res;
}

template <typename Hierarchy>
GraphResult Graph::run_compact_core_hierarchy(
    const NodeIdVariant& origin_id,
    const NodeIdVariant& destination_id,
    bool length_only,
    const Hierarchy& hierarchy,
    bool on_second_level
) {
    fill_entries_into(origin_id, tl_input_orig);
    fill_entries_into(destination_id, tl_input_dest);

    if (!on_second_level) {
        return run_single_level_compact_hierarchy(*this, tl_input_orig, tl_input_dest, length_only, hierarchy);
    }

    // Two-level reduction: handle intra-chain level-1 routes locally, map endpoints to
    // level-1 kept nodes via zero-allocation stamped maps, query level 2, then expand.
    std::optional<GraphResult> intra_l1 =
        search_same_chain_intra(*this, tl_input_orig, tl_input_dest, length_only);

    populate_boundary_map(*this, this->graph(), reduced_graph, tl_input_orig, false, false, length_only, tl_l1_orig_map);
    populate_boundary_map(*this, this->graph(), reduced_inverse_graph, tl_input_dest, true, false, length_only, tl_l1_dest_map);

    if (tl_l1_orig_map.entries.empty() || tl_l1_dest_map.entries.empty()) {
        if (intra_l1.has_value()) {
            return std::move(*intra_l1);
        }
        throw PathNotFoundException("No path found between origin and destination");
    }

    if (intra_l1.has_value() && intra_l1->length <= tl_l1_orig_map.min_dist + tl_l1_dest_map.min_dist) {
        return std::move(*intra_l1);
    }

    GraphResult res;
    try {
        res = run_single_level_compact_hierarchy(
            *second_level_graph_, tl_l1_orig_map.entries, tl_l1_dest_map.entries, length_only, hierarchy);
    } catch (const PathNotFoundException&) {
        if (intra_l1.has_value()) {
            return std::move(*intra_l1);
        }
        throw;
    }

    if (intra_l1.has_value() && intra_l1->length <= res.length) {
        return std::move(*intra_l1);
    }

    if (length_only || res.path.empty()) {
        return res;
    }

    const int first_kept = res.path.front();
    const int last_kept = res.path.back();
    std::vector<int> expanded;
    expanded.reserve(res.path.size() * 4);
    append_origin_leg_from_slot(this->graph(), *reduction_, tl_l1_orig_map.find(first_kept), first_kept, expanded);
    append_expanded_kept_path(res.path, expanded);
    append_dest_leg_from_slot(*reduction_, tl_l1_dest_map, tl_l1_dest_map.find(last_kept), last_kept, expanded);
    res.path = std::move(expanded);
    return res;
}

void Graph::prepare(bool prepare_reduction, bool prepare_hierarchy) {
    if (prepare_reduction || prepare_hierarchy) {
        ensure_reduction();
    }
    if (prepare_hierarchy) {
        if (ch_settings_ && ch_graph_ == nullptr) {
            build_ch_hierarchy();
        }
        if (tnr_settings_ && tnr_graph_ == nullptr) {
            build_tnr_hierarchy();
        }
    }
}

std::shared_ptr<CHGraph> Graph::create_contraction_hierarchy(HeuristicCallback heuristic_fn,
                                                             int settled_limit,
                                                             bool lazy) {
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    CHSettings new_settings{std::move(heuristic_fn), settled_limit};
    if (!ch_settings_ || !ch_settings_->matches(new_settings)) {
        ch_settings_ = std::move(new_settings);
        ch_graph_ = nullptr;
        ch_core_mode_ = HierarchyCoreMode::Full;
    }
    if (lazy) {
        return nullptr;
    }
    if (ch_graph_ == nullptr) {
        return build_ch_hierarchy();
    }
    return ch_graph_;
}

void Graph::remove_contraction_hierarchy() {
    // Move settings out before destruction so releasing a Python callable cannot
    // observe a half-cleared Graph during cyclic GC tp_clear.
    auto old_settings = std::move(ch_settings_);
    ch_settings_.reset();
    ch_graph_ = nullptr;
    ch_core_mode_ = HierarchyCoreMode::Full;
}

GraphResult Graph::contraction_hierarchy(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (ch_graph_ == nullptr) {
        if (!ch_settings_) {
            ch_settings_ = CHSettings{};
        }
        build_ch_hierarchy();
    }
    if (ch_core_mode_ != HierarchyCoreMode::Full) {
        return run_compact_core_hierarchy(
            origin_id, destination_id, length_only, *ch_graph_, ch_core_mode_ == HierarchyCoreMode::Level2);
    }
    if (is_same_chain(origin_id, destination_id)) {
        auto res = dijkstra(origin_id, destination_id);
        if (length_only) {
            res.path = {};
        }
        return res;
    }
    auto res = ch_graph_->search(origin_id, destination_id, length_only);
    if (reduction_ && !length_only) {
        res.path = expand_path(res.path, get_or_build_reduction_with_routes_to_the_boundary());
    }
    return res;
}

std::shared_ptr<TNRGraph> Graph::create_tnr_hierarchy(int num_transit_nodes,
                                                      HeuristicCallback heuristic_fn,
                                                      int settled_limit,
                                                      bool lazy) {
    if (num_transit_nodes < 0) {
        throw std::invalid_argument("num_transit_nodes must be 0 or more.");
    }
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    TNRSettings new_settings{num_transit_nodes, settled_limit, std::move(heuristic_fn)};
    if (!tnr_settings_ || !tnr_settings_->matches(new_settings)) {
        tnr_settings_ = std::move(new_settings);
        tnr_graph_ = nullptr;
        tnr_core_mode_ = HierarchyCoreMode::Full;
    }
    if (lazy) {
        return nullptr;
    }
    if (tnr_graph_ == nullptr) {
        return build_tnr_hierarchy();
    }
    return tnr_graph_;
}

void Graph::remove_tnr_hierarchy() {
    auto old_settings = std::move(tnr_settings_);
    tnr_settings_.reset();
    tnr_graph_ = nullptr;
    tnr_core_mode_ = HierarchyCoreMode::Full;
}

void Graph::set_tnr_graph(std::shared_ptr<TNRGraph> tnr_graph) {
    auto old_settings = std::move(tnr_settings_);
    tnr_settings_.reset();
    tnr_graph_ = tnr_graph;
    tnr_core_mode_ = HierarchyCoreMode::Full;
}

GraphResult Graph::tnr(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (tnr_graph_ == nullptr) {
        if (!tnr_settings_) {
            tnr_settings_ = TNRSettings{};
        }
        build_tnr_hierarchy();
    }
    if (tnr_core_mode_ != HierarchyCoreMode::Full) {
        return run_compact_core_hierarchy(
            origin_id, destination_id, length_only, *tnr_graph_, tnr_core_mode_ == HierarchyCoreMode::Level2);
    }
    if (is_same_chain(origin_id, destination_id)) {
        auto res = dijkstra(origin_id, destination_id);
        if (length_only) {
            res.path = {};
        }
        return res;
    }
    auto res = tnr_graph_->search(origin_id, destination_id, length_only);
    if (reduction_ && !length_only) {
        res.path = expand_path(res.path, get_or_build_reduction_with_routes_to_the_boundary());
    }
    return res;
}

