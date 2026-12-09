#include <queue>
#include <cmath>
#include <algorithm>
#include <stdexcept>
#include <tuple>
#include <limits>
#include <iostream>
#include "graph.hpp"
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

// The larger of the given weight and the largest finite weight of the searched graph. The
// search never uses a given weight below the largest one: on a reduced graph, it reads edges
// longer than any edge of the caller, and a value that is too small would give bucket numbers
// above 2^63. Same rule as GraphAlgorithms._get_max_edge_weight in graph.py.
double Graph::resolve_max_edge_weight(const CsrGraph& g, std::optional<double> max_edge_weight) {
    if (max_edge_weight.has_value()
        && !(std::isfinite(max_edge_weight.value()) && max_edge_weight.value() >= 0.0)) {
        throw std::invalid_argument("max_edge_weight must be a finite number of 0 or more.");
    }
    const double largest_finite_weight = get_largest_and_median_finite_weight(g).first;
    return std::max(max_edge_weight.value_or(largest_finite_weight), largest_finite_weight);
}

// Width of the buckets of dijkstra_buckets and bidirectional_buckets: the given width, else
// 4 times the median finite edge weight of the searched graph (1 if that median is 0), and
// never so small that a bucket ring would exceed 2^16 + 1 buckets. Same rule as
// GraphAlgorithms._get_bucket_width in graph.py.
double Graph::resolve_bucket_width(const CsrGraph& g,
                                   std::optional<double> bucket_width, double max_weight) {
    double width;
    if (bucket_width.has_value()) {
        width = bucket_width.value();
        if (!(std::isfinite(width) && width > 0.0)) {
            throw std::invalid_argument("bucket_width must be a finite number greater than 0.");
        }
    } else {
        const double median = get_largest_and_median_finite_weight(g).second;
        // A narrower bucket holds fewer nodes, so the search scans fewer nodes twice. A much
        // narrower one leaves many empty buckets to step over.
        width = median > 0.0 ? 4.0 * median : 1.0;
    }
    return std::max(width, std::ceil(max_weight) / 65536.0);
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
// A "ring" is the list of buckets of a bucket search: the search reuses its buckets in turn.
// Each thread keeps its rings and the vectors of their buckets after a query, so the next
// bucket search does not allocate them again. A ring for each thread is safe, because no
// bucket search calls the code of the caller.
thread_local std::vector<std::vector<int>> tl_forward_buckets;
thread_local std::vector<std::vector<int>> tl_backward_buckets;
thread_local std::vector<int> tl_bucket_batch;

// Empties the first num_buckets buckets of a ring when the search ends, also by an
// exception. The next search then finds the ring empty, without a list of the buckets
// that this search filled.
struct BucketRingCleaner {
    std::vector<std::vector<int>>& buckets;
    int num_buckets;
    ~BucketRingCleaner() {
        for (int i = 0; i < num_buckets; ++i) {
            buckets[i].clear();
        }
    }
};

// The bucket number of a distance is the distance divided by the bucket width. It has 64
// bits, because a start distance can be far above the largest edge weight. The width is
// never below the largest finite weight / 65536 (resolve_bucket_width), so an edge adds at
// most 2^16 + 1 to a bucket number. A shortest path visits a node once, and a graph has fewer
// than 2^31 nodes, so a path adds less than 2^48 to the number of its start distance. With start and exit numbers below 2^61, each side
// of bidirectional_buckets stays below 2^62, and the sum of the two sides stays below 2^63.
// Same limit as _MAX_START_BUCKET_NUMBER in graph.py.
constexpr double MAX_START_BUCKET_NUMBER = 0x1p61;

// The number of the bucket of a start distance, or of an exit distance of
// bidirectional_buckets. Throws std::invalid_argument when it is MAX_START_BUCKET_NUMBER or
// more.
int64_t get_start_bucket_number(double distance, double width) {
    const double bucket_number = distance / width;
    if (bucket_number >= MAX_START_BUCKET_NUMBER) {
        throw std::invalid_argument(
            "A start or exit distance of a bucket search must be below 2^61 times bucket_width.");
    }
    return static_cast<int64_t>(bucket_number);
}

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

        const double max_weight = graph_of_the_level.resolve_max_edge_weight(g, max_edge_weight);
        const double width = graph_of_the_level.resolve_bucket_width(g, bucket_width, max_weight);
        int num_buckets = static_cast<int>(std::ceil(max_weight / width)) + 1;

        const size_t n = g.size();
        const auto [state, stamp] = tl_dijkstra_states.acquire(n);

        auto& buckets = tl_forward_buckets;
        if (static_cast<int>(buckets.size()) < num_buckets) {
            buckets.resize(num_buckets);
        }
        BucketRingCleaner cleaner{buckets, num_buckets};

        int64_t min_orig_dist = std::numeric_limits<int64_t>::max();
        for (const auto& [oid, odist] : origin_entries) {
            state[oid].dist = odist;
            state[oid].pred = -1;
            state[oid].stamp = stamp;
            int64_t ob = get_start_bucket_number(odist, width);
            buckets[ob % num_buckets].push_back(oid);
            if (ob < min_orig_dist) {
                min_orig_dist = ob;
            }
        }

        int64_t current_dist = origin_entries.empty() ? 0 : min_orig_dist;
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
            int bucket_idx = static_cast<int>(current_dist % num_buckets);
            while (buckets[bucket_idx].empty()) {
                current_dist++;
                bucket_idx = static_cast<int>(current_dist % num_buckets);
                if (nodes_in_buckets == 0) break;
                if (best_dist < static_cast<double>(current_dist) * width) break;
            }

            if (nodes_in_buckets == 0 || best_dist < static_cast<double>(current_dist) * width) break;

            batch.swap(buckets[bucket_idx]);
            nodes_in_buckets -= batch.size();

            for (int current_id : batch) {
                const double node_distance = state[current_id].dist;
                if (static_cast<int64_t>(node_distance / width) < current_dist) {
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
                            buckets[static_cast<int64_t>(possible_distance / width) % num_buckets].push_back(connected_id);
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

        const double max_weight = graph_of_the_level.resolve_max_edge_weight(fwd_g, max_edge_weight);
        const double width = graph_of_the_level.resolve_bucket_width(fwd_g, bucket_width, max_weight);
        int num_buckets = static_cast<int>(std::ceil(max_weight / width)) + 1;

        const size_t n = fwd_g.size();
        const auto [state, stamp] = tl_bidir_states.acquire(n);

        auto& forward_buckets = tl_forward_buckets;
        auto& backward_buckets = tl_backward_buckets;
        if (static_cast<int>(forward_buckets.size()) < num_buckets) {
            forward_buckets.resize(num_buckets);
        }
        if (static_cast<int>(backward_buckets.size()) < num_buckets) {
            backward_buckets.resize(num_buckets);
        }
        BucketRingCleaner forward_ring_cleaner{forward_buckets, num_buckets};
        BucketRingCleaner backward_ring_cleaner{backward_buckets, num_buckets};

        double best_dist = std::numeric_limits<double>::infinity();
        int meeting_node = -1;

        int64_t min_fwd = std::numeric_limits<int64_t>::max();
        for (const auto& [oid, odist] : origin_entries) {
            state[oid].forward_dist = odist;
            state[oid].forward_pred = -1;
            state[oid].forward_stamp = stamp;
            int64_t ob = get_start_bucket_number(odist, width);
            forward_buckets[ob % num_buckets].push_back(oid);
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
            backward_buckets[db % num_buckets].push_back(did);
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

        int64_t fwd_current_dist = origin_entries.empty() ? 0 : min_fwd;
        int64_t bwd_current_dist = dest_entries.empty() ? 0 : min_bwd;
        size_t fwd_nodes_in_buckets = origin_entries.size();
        size_t bwd_nodes_in_buckets = dest_entries.size();

        auto& batch = tl_bucket_batch;
        batch.clear();
        size_t node_scans = 0;
        while (fwd_nodes_in_buckets > 0 && bwd_nodes_in_buckets > 0) {
            int fwd_bucket_idx = static_cast<int>(fwd_current_dist % num_buckets);
            while (forward_buckets[fwd_bucket_idx].empty()) {
                fwd_current_dist++;
                fwd_bucket_idx = static_cast<int>(fwd_current_dist % num_buckets);
                if (fwd_nodes_in_buckets == 0) break;
                if (static_cast<double>(fwd_current_dist + bwd_current_dist) * width >= best_dist) break;
            }

            int bwd_bucket_idx = static_cast<int>(bwd_current_dist % num_buckets);
            while (backward_buckets[bwd_bucket_idx].empty()) {
                bwd_current_dist++;
                bwd_bucket_idx = static_cast<int>(bwd_current_dist % num_buckets);
                if (bwd_nodes_in_buckets == 0) break;
                if (static_cast<double>(fwd_current_dist + bwd_current_dist) * width >= best_dist) break;
            }

            if (fwd_nodes_in_buckets == 0 || bwd_nodes_in_buckets == 0 ||
                static_cast<double>(fwd_current_dist + bwd_current_dist) * width >= best_dist) {
                break;
            }

            // The current bucket of the side with the lower cursor is relaxed as one batch;
            // nodes re-inserted into it wait for the next batch
            if (fwd_current_dist <= bwd_current_dist) {
                batch.swap(forward_buckets[fwd_bucket_idx]);
                fwd_nodes_in_buckets -= batch.size();

                for (int u : batch) {
                    if (state[u].forward_stamp == stamp && static_cast<int64_t>(state[u].forward_dist / width) < fwd_current_dist) {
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
                            if (new_d + static_cast<double>(bwd_current_dist) * width < best_dist) {
                                forward_buckets[static_cast<int64_t>(new_d / width) % num_buckets].push_back(v);
                                fwd_nodes_in_buckets++;
                            }
                        }
                    }
                }
            } else {
                batch.swap(backward_buckets[bwd_bucket_idx]);
                bwd_nodes_in_buckets -= batch.size();

                for (int v : batch) {
                    if (state[v].backward_stamp == stamp && static_cast<int64_t>(state[v].backward_dist / width) < bwd_current_dist) {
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
                            if (new_d + static_cast<double>(fwd_current_dist) * width < best_dist) {
                                backward_buckets[static_cast<int64_t>(new_d / width) % num_buckets].push_back(u);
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
                // this tree, so a later query from the same origin does not search the chain
                // again. The start distance of the query is added to the length of each route.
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

std::shared_ptr<CHGraph> Graph::build_ch_hierarchy() {
    ensure_reduction();
    const CHHierarchySettings settings = *ch_settings_;
    try {
        ch_graph_ = create_ch_graph(settings.heuristic.call, settings.settled_limit);
    } catch (...) {
        auto old_settings = std::move(ch_settings_);
        ch_settings_.reset();
        ch_graph_ = nullptr;
        throw;
    }
    return ch_graph_;
}

std::shared_ptr<TNRGraph> Graph::build_tnr_hierarchy() {
    ensure_reduction();
    const TNRHierarchySettings settings = *tnr_settings_;
    try {
        tnr_graph_ = create_tnr_graph(settings.num_transit_nodes, settings.heuristic.call, settings.settled_limit);
    } catch (...) {
        auto old_settings = std::move(tnr_settings_);
        tnr_settings_.reset();
        tnr_graph_ = nullptr;
        throw;
    }
    return tnr_graph_;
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

std::shared_ptr<CHGraph> Graph::create_contraction_hierarchy(HeuristicCallback heuristic,
                                                             int settled_limit,
                                                             bool lazy) {
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    CHHierarchySettings new_settings{std::move(heuristic), settled_limit};
    if (!ch_settings_ || !ch_settings_->matches(new_settings)) {
        ch_settings_ = std::move(new_settings);
        ch_graph_ = nullptr;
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
}

GraphResult Graph::contraction_hierarchy(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (is_same_chain(origin_id, destination_id)) {
        auto res = dijkstra(origin_id, destination_id);
        if (length_only) {
            res.path = {};
        }
        return res;
    }
    if (ch_graph_ == nullptr) {
        if (!ch_settings_) {
            ch_settings_ = CHHierarchySettings{};
        }
        build_ch_hierarchy();
    }
    auto res = ch_graph_->search(origin_id, destination_id, length_only);
    if (reduction_ && !length_only) {
        res.path = expand_path(res.path, get_or_build_reduction_with_routes_to_the_boundary());
    }
    return res;
}

std::shared_ptr<TNRGraph> Graph::create_tnr_hierarchy(int num_transit_nodes,
                                                      HeuristicCallback heuristic,
                                                      int settled_limit,
                                                      bool lazy) {
    if (num_transit_nodes < 0) {
        throw std::invalid_argument("num_transit_nodes must be 0 or more.");
    }
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    TNRHierarchySettings new_settings{num_transit_nodes, settled_limit, std::move(heuristic)};
    if (!tnr_settings_ || !tnr_settings_->matches(new_settings)) {
        tnr_settings_ = std::move(new_settings);
        tnr_graph_ = nullptr;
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
}

void Graph::set_tnr_graph(std::shared_ptr<TNRGraph> tnr_graph) {
    auto old_settings = std::move(tnr_settings_);
    tnr_settings_.reset();
    tnr_graph_ = tnr_graph;
}

GraphResult Graph::tnr(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (is_same_chain(origin_id, destination_id)) {
        auto res = dijkstra(origin_id, destination_id);
        if (length_only) {
            res.path = {};
        }
        return res;
    }
    if (tnr_graph_ == nullptr) {
        if (!tnr_settings_) {
            tnr_settings_ = TNRHierarchySettings{};
        }
        build_tnr_hierarchy();
    }
    auto res = tnr_graph_->search(origin_id, destination_id, length_only);
    if (reduction_ && !length_only) {
        res.path = expand_path(res.path, get_or_build_reduction_with_routes_to_the_boundary());
    }
    return res;
}

