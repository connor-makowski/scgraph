#include <queue>
#include <cmath>
#include <algorithm>
#include <stdexcept>
#include <limits>
#include <set>
#include <tuple>
#include "graph.hpp"
#include "bucket_ring.hpp"
#include "search_buffers.hpp"
#include "reduced_query.hpp"
#include "tasks_on_threads.hpp"

namespace {

thread_local bool tl_astar_is_running = false;
thread_local StampedNodeStates<SearchNodeState> tl_dijkstra_states;
thread_local std::vector<std::pair<double, int>> tl_dijkstra_open;
thread_local StampedTargetMap tl_dest_targets;
thread_local AStarBuffers tl_astar_buffers;
thread_local StampedNodeStates<BidirNodeState> tl_bidir_states;
thread_local std::vector<std::pair<double, int>> tl_bidir_forward_open;
thread_local std::vector<std::pair<double, int>> tl_bidir_backward_open;
thread_local std::vector<std::vector<int>> tl_forward_buckets;
thread_local std::vector<std::vector<int>> tl_backward_buckets;
thread_local std::vector<int> tl_bucket_batch;
thread_local std::optional<size_t> tl_node_scans;
thread_local ReducedQueryScratch tl_reduced_scratch;

}  // namespace

void reset_node_scans() {
    tl_node_scans.reset();
}

std::optional<size_t> get_last_node_scans() {
    return tl_node_scans;
}

void Graph::load_csr(const int32_t* node_first_edge_ids, const int32_t* edge_destination_node_ids, const double* weights,
                     int n, int64_t m, std::shared_ptr<const void> owner) {
    if (n < 0 || node_first_edge_ids[0] != 0 || node_first_edge_ids[n] != m) {
        throw std::invalid_argument("node_first_edge_ids must start at 0 and end at the number of edges");
    }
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
    ch_hierarchy_level_ = 0;
    tnr_hierarchy_level_ = 0;
    kept_cache_.clear();
    kept_to_root_orig_ready_.store(false, std::memory_order_release);
    kept_to_root_orig_.clear();
    finite_weights_cache_.reset();
}

void Graph::reset_cache_targets(bool reset_reduction, bool reset_hierarchy, bool reset_shortest_path_trees) {
    if (reset_reduction) {
        drop_reduction();
        kept_to_root_orig_ready_.store(false, std::memory_order_release);
        kept_to_root_orig_.clear();
        finite_weights_cache_.reset();
        reset_hierarchy = true;
        reset_shortest_path_trees = true;
    }
    if (reset_hierarchy) {
        ch_graph_ = nullptr;
        tnr_graph_ = nullptr;
        ch_hierarchy_level_ = 0;
        tnr_hierarchy_level_ = 0;
    }
    if (reset_shortest_path_trees) {
        kept_cache_.clear();
        GraphUtils::reset_cache();
    }
}

const std::vector<int32_t>& Graph::get_kept_to_root_orig(const int32_t* parent_to_orig) const {
    if (parent_to_orig == nullptr) {
        return kept_node_ids_;
    }
    if (kept_to_root_orig_ready_.load(std::memory_order_acquire)) {
        return kept_to_root_orig_;
    }
    std::lock_guard<std::mutex> lock(kept_cache_mutex_);
    if (!kept_to_root_orig_ready_.load(std::memory_order_relaxed)) {
        kept_to_root_orig_.resize(kept_node_ids_.size());
        for (size_t i = 0; i < kept_node_ids_.size(); ++i) {
            kept_to_root_orig_[i] = parent_to_orig[kept_node_ids_[i]];
        }
        kept_to_root_orig_ready_.store(true, std::memory_order_release);
    }
    return kept_to_root_orig_;
}

std::pair<double, double> Graph::get_largest_and_median_finite_weight(const CsrGraph& g) const {
    if (&g == &this->kept_graph_) {
        if (kept_finite_weights_ready_.load(std::memory_order_acquire)) {
            return kept_finite_weights_cache_;
        }
        std::lock_guard<std::mutex> lock(kept_cache_mutex_);
        if (!kept_finite_weights_ready_.load(std::memory_order_relaxed)) {
            kept_finite_weights_cache_ = find_largest_and_median_finite_weight(g.all_weights());
            kept_finite_weights_ready_.store(true, std::memory_order_release);
        }
        return kept_finite_weights_cache_;
    }
    if (!finite_weights_cache_.has_value()) {
        finite_weights_cache_ = find_largest_and_median_finite_weight(g.all_weights());
    }
    return *finite_weights_cache_;
}

std::unordered_map<int, TreeData> Graph::materialize_cache() const {
    if (kept_cache_.empty() || !reduction_) {
        return cache;
    }
    // The trees hold the kept ids of the last level. kept_ids gives the node id of each of
    // them, as run_reduced_entries builds it.
    const Graph* level = this;
    level->ensure_kept_graph();
    const std::vector<int32_t>* kept_ids = &kept_node_ids_;
    while (level->get_second_level_graph() && level->get_second_level_graph()->get_reduction()) {
        level = level->get_second_level_graph().get();
        level->ensure_kept_graph();
        kept_ids = &level->get_kept_to_root_orig(kept_ids->data());
    }
    std::unordered_map<int, TreeData> out = cache;
    const int n = this->size();
    const double inf = std::numeric_limits<double>::infinity();
    for (const auto& [orig, kt] : kept_cache_) {
        std::vector<double> dists(static_cast<size_t>(n), inf);
        std::vector<int> preds(static_cast<size_t>(n), -1);
        for (size_t c = 0; c < kept_ids->size(); ++c) {
            const int v = (*kept_ids)[c];
            dists[v] = kt.distances[c];
            if (kt.predecessors[c] >= 0) {
                preds[v] = (*kept_ids)[kt.predecessors[c]];
            } else if (std::isfinite(kt.distances[c]) && v != orig) {
                preds[v] = orig;
            }
        }
        dists[orig] = 0.0;
        preds[orig] = -1;
        out[orig] = TreeData{orig, std::move(preds), std::move(dists)};
    }
    return out;
}

template <typename SearchFn>
GraphResult Graph::run_on_reduced_graph(
    const NodeIdVariant& origin_id,
    const NodeIdVariant& destination_id,
    const ReducedQueryOptions& options,
    SearchFn&& search_fn
) {
    ensure_reduction();
    // The entries are local: a search started by an A* heuristic on this
    // thread must not overwrite the entries that the outer search reads.
    auto input_orig = get_node_entries(origin_id);
    auto input_dest = get_node_entries(destination_id);
    return run_reduced_entries(
        *this, input_orig, input_dest, options, options.max_descent_levels, nullptr,
        tl_reduced_scratch, tl_node_scans, std::forward<SearchFn>(search_fn));
}

// Tree algorithms
TreeData Graph::get_shortest_path_tree(const NodeIdVariant& origin_id) {
    input_check(origin_id, 0);
    return shortest_path_tree(this->graph(), origin_id);
}

TreeData Graph::shortest_path_tree(const CsrGraph& g, const NodeIdVariant& origin_id) const {
    auto origin_entries = get_node_entries(origin_id);

    const size_t n = g.size();
    std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
    std::vector<int> predecessors(n, -1);

    using PQElement = std::pair<double, int>;
    std::priority_queue<PQElement, std::vector<PQElement>, std::greater<>> open_leaves;

    for (const auto& [oid, odist] : origin_entries) {
        if (odist < distance_matrix[oid]) {
            distance_matrix[oid] = odist;
            open_leaves.emplace(odist, oid);
        }
    }

    const auto off = g.all_node_first_edge_ids();
    const auto dst = g.all_edge_destination_node_ids();
    const auto wts = g.all_weights();

    while (!open_leaves.empty()) {
        auto [current_distance, current_id] = open_leaves.top();
        open_leaves.pop();

        if (current_distance > distance_matrix[current_id]) continue;

        for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
            const int connected_id = dst[e];
            const double possible_distance = current_distance + wts[e];
            if (possible_distance < distance_matrix[connected_id]) {
                distance_matrix[connected_id] = possible_distance;
                predecessors[connected_id] = current_id;
                open_leaves.emplace(possible_distance, connected_id);
            }
        }
    }

    return TreeData{origin_id, std::move(predecessors), std::move(distance_matrix)};
}

Graph::KeptTreeData Graph::kept_shortest_path_tree(
    const CsrGraph& g,
    const std::vector<std::pair<int, double>>& origin_entries,
    double offset_to_subtract
) {
    const size_t k = g.size();
    KeptTreeData tree;
    tree.distances.assign(k, std::numeric_limits<double>::infinity());
    tree.predecessors.assign(k, -1);
    tree.pred_edges.assign(k, -1);

    auto& open_leaves = tl_dijkstra_open;
    open_leaves.clear();
    const std::greater<> compare;

    for (const auto& [oid, odist] : origin_entries) {
        const double d = odist - offset_to_subtract;
        if (d < tree.distances[oid]) {
            tree.distances[oid] = d;
            open_leaves.emplace_back(d, oid);
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
        }
    }

    const auto off = g.all_node_first_edge_ids();
    const auto dst = g.all_edge_destination_node_ids();
    const auto wts = g.all_weights();

    while (!open_leaves.empty()) {
        std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
        const auto [cur_d, u] = open_leaves.back();
        open_leaves.pop_back();
        if (cur_d > tree.distances[u]) {
            continue;
        }
        for (int32_t e = off[u], end = off[u + 1]; e < end; ++e) {
            const double nd = cur_d + wts[e];
            const int v = dst[e];
            if (nd < tree.distances[v]) {
                tree.distances[v] = nd;
                tree.predecessors[v] = u;
                tree.pred_edges[v] = e;
                open_leaves.emplace_back(nd, v);
                std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
            }
        }
    }
    return tree;
}

GraphResult Graph::get_tree_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                 const TreeData& tree_data, bool weight_only) {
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

    if (weight_only) {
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
    return GraphResult{std::move(current_path), best_dist};
}

// Shortest path algorithms
GraphResult Graph::dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) {
    input_check(origin_id, destination_id);

    auto run_dijkstra = [](const Graph&, const CsrGraph& g, const int32_t*, bool need_path,
                           const std::vector<std::pair<int, double>>& origin_entries,
                           const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        tl_dest_targets.reset(n, dest_entries);
        const TargetView targets = tl_dest_targets.view();
        const double min_dest_d = tl_dest_targets.min_dist;
        const double inf = std::numeric_limits<double>::infinity();

        const auto [state, stamp] = tl_dijkstra_states.acquire(n);
        auto& open_leaves = tl_dijkstra_open;
        open_leaves.clear();
        const std::greater<> compare;

        double best_dist = inf;
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].stamp == stamp) ? state[oid].dist : inf;
            if (odist < prev_d) {
                state[oid].dist = odist;
                state[oid].pred = -1;
                state[oid].stamp = stamp;
                open_leaves.emplace_back(odist, oid);
                std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
            }
            double target_d = 0.0;
            if (state[oid].stamp == stamp && targets.lookup(oid, target_d)) {
                const double direct = state[oid].dist + target_d;
                if (direct < best_dist) {
                    best_dist = direct;
                    best_target = oid;
                }
            }
        }

        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        size_t node_scans = 0;
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            const auto [current_distance, current_id] = open_leaves.back();
            open_leaves.pop_back();

            if (current_distance > state[current_id].dist) continue;
            if (current_distance + min_dest_d >= best_dist) break;

            ++node_scans;
            for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                const int connected_id = dst[e];
                const double possible_distance = current_distance + wts[e];
                const double prev_d = (state[connected_id].stamp == stamp) ? state[connected_id].dist : inf;
                if (possible_distance < prev_d) {
                    state[connected_id].dist = possible_distance;
                    state[connected_id].pred = current_id;
                    state[connected_id].stamp = stamp;
                    double target_d = 0.0;
                    if (targets.lookup(connected_id, target_d)) {
                        const double total_d = possible_distance + target_d;
                        if (total_d < best_dist) {
                            best_dist = total_d;
                            best_target = connected_id;
                        }
                    }
                    if (possible_distance + min_dest_d < best_dist) {
                        open_leaves.emplace_back(possible_distance, connected_id);
                        std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.weight = best_dist;
        if (need_path) {
            out.node_path = build_path_from_states(state, stamp, best_target);
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_dijkstra);
}

GraphResult Graph::bidirectional_dijkstra(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                          bool weight_only) {
    input_check(origin_id, destination_id);

    auto run_bidir = [](Graph& level, const CsrGraph& fwd_g, const int32_t*, bool need_path,
                        const std::vector<std::pair<int, double>>& origin_entries,
                        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const bool is_kept = (&fwd_g == &level.get_kept_graph());
        if (is_kept) {
            level.ensure_kept_inverse_graph();
        } else {
            level.ensure_inverse_graph();
        }
        const CsrGraph& inv_g = is_kept ? level.get_kept_inverse_graph() : level.inverse_graph;

        const size_t n = fwd_g.size();
        const double inf = std::numeric_limits<double>::infinity();
        const auto [state, stamp] = tl_bidir_states.acquire(n);

        auto& forward_open = tl_bidir_forward_open;
        auto& backward_open = tl_bidir_backward_open;
        forward_open.clear();
        backward_open.clear();
        const std::greater<> compare;

        double best_dist = inf;
        int meeting_node = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].forward_stamp == stamp) ? state[oid].forward_dist : inf;
            if (odist < prev_d) {
                state[oid].forward_dist = odist;
                state[oid].forward_pred = -1;
                state[oid].forward_stamp = stamp;
                forward_open.emplace_back(odist, oid);
                std::push_heap(forward_open.begin(), forward_open.end(), compare);
            }
        }

        for (const auto& [did, ddist] : dest_entries) {
            const double prev_d = (state[did].backward_stamp == stamp) ? state[did].backward_dist : inf;
            if (ddist < prev_d) {
                state[did].backward_dist = ddist;
                state[did].backward_pred = -1;
                state[did].backward_stamp = stamp;
                backward_open.emplace_back(ddist, did);
                std::push_heap(backward_open.begin(), backward_open.end(), compare);
            }
            if (state[did].forward_stamp == stamp && state[did].backward_stamp == stamp) {
                const double cand = state[did].forward_dist + state[did].backward_dist;
                if (cand < best_dist) {
                    best_dist = cand;
                    meeting_node = did;
                }
            }
        }

        const auto f_off = fwd_g.all_node_first_edge_ids();
        const auto f_dst = fwd_g.all_edge_destination_node_ids();
        const auto f_wts = fwd_g.all_weights();
        const auto b_off = inv_g.all_node_first_edge_ids();
        const auto b_dst = inv_g.all_edge_destination_node_ids();
        const auto b_wts = inv_g.all_weights();

        size_t node_scans = 0;
        while (!forward_open.empty() && !backward_open.empty()) {
            const double top_fwd = forward_open.front().first;
            const double top_bwd = backward_open.front().first;
            if (top_fwd + top_bwd >= best_dist) {
                break;
            }

            if (top_fwd <= top_bwd) {
                std::pop_heap(forward_open.begin(), forward_open.end(), compare);
                const auto [cur_d, u] = forward_open.back();
                forward_open.pop_back();

                if (cur_d == state[u].forward_dist) {
                    ++node_scans;
                    for (int32_t e = f_off[u], end = f_off[u + 1]; e < end; ++e) {
                        const int v = f_dst[e];
                        const double new_d = cur_d + f_wts[e];
                        const double prev_d = (state[v].forward_stamp == stamp) ? state[v].forward_dist : inf;
                        if (new_d < prev_d) {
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
                const auto [cur_d, v] = backward_open.back();
                backward_open.pop_back();

                if (cur_d == state[v].backward_dist) {
                    ++node_scans;
                    for (int32_t e = b_off[v], end = b_off[v + 1]; e < end; ++e) {
                        const int u = b_dst[e];
                        const double new_d = cur_d + b_wts[e];
                        const double prev_d = (state[u].backward_stamp == stamp) ? state[u].backward_dist : inf;
                        if (new_d < prev_d) {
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
        if (meeting_node == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.weight = best_dist;
        if (need_path) {
            out.node_path = build_bidir_path_from_states(state, stamp, meeting_node);
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_bidir);
}

// Bucket searches (Dial's algorithm). bucket_ring.hpp explains the bucket width, the ring
// size, the search steps and why the result is right.
GraphResult Graph::dijkstra_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                    std::optional<double> max_edge_weight,
                                    std::optional<double> bucket_width,
                                    bool weight_only) {
    input_check(origin_id, destination_id);

    auto run_buckets = [max_edge_weight, bucket_width](
        const Graph& level, const CsrGraph& g, const int32_t*, bool need_path,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const auto [largest_finite_weight, median_finite_weight] =
            level.get_largest_and_median_finite_weight(g);
        const auto [width, ring_size, ring_mask] = get_bucket_ring_parameters(
            largest_finite_weight, median_finite_weight, max_edge_weight, bucket_width);

        const size_t n = g.size();
        const double inf = std::numeric_limits<double>::infinity();
        tl_dest_targets.reset(n, dest_entries);
        const TargetView targets = tl_dest_targets.view();
        const auto [state, stamp] = tl_dijkstra_states.acquire(n);

        auto& buckets = tl_forward_buckets;
        BucketRingForOneSearch ring_for_search{buckets, ring_size};

        int64_t min_orig_dist = std::numeric_limits<int64_t>::max();
        size_t nodes_in_buckets = 0;
        double best_dist = inf;
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].stamp == stamp) ? state[oid].dist : inf;
            if (odist < prev_d) {
                state[oid].dist = odist;
                state[oid].pred = -1;
                state[oid].stamp = stamp;
                const int64_t ob = get_start_bucket_number(odist, width);
                buckets[ob & ring_mask].push_back(oid);
                ++nodes_in_buckets;
                if (ob < min_orig_dist) {
                    min_orig_dist = ob;
                }
            }
            double target_d = 0.0;
            if (state[oid].stamp == stamp && targets.lookup(oid, target_d)) {
                const double direct = state[oid].dist + target_d;
                if (direct < best_dist) {
                    best_dist = direct;
                    best_target = oid;
                }
            }
        }

        int64_t current_bucket_number = (nodes_in_buckets == 0) ? 0 : min_orig_dist;
        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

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
                for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                    const int connected_id = dst[e];
                    const double possible_distance = node_distance + wts[e];
                    const double prev_d = (state[connected_id].stamp == stamp) ? state[connected_id].dist : inf;
                    if (possible_distance < prev_d) {
                        state[connected_id].dist = possible_distance;
                        state[connected_id].pred = current_id;
                        state[connected_id].stamp = stamp;
                        double target_d = 0.0;
                        if (targets.lookup(connected_id, target_d)) {
                            const double tot = possible_distance + target_d;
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
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.weight = best_dist;
        if (need_path) {
            out.node_path = build_path_from_states(state, stamp, best_target);
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_buckets);
}

GraphResult Graph::bidirectional_buckets(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                         std::optional<double> max_edge_weight,
                                         std::optional<double> bucket_width,
                                         bool weight_only) {
    input_check(origin_id, destination_id);

    auto run_bidir_buckets = [max_edge_weight, bucket_width](
        Graph& level, const CsrGraph& fwd_g, const int32_t*, bool need_path,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const bool is_kept = (&fwd_g == &level.get_kept_graph());
        if (is_kept) {
            level.ensure_kept_inverse_graph();
        } else {
            level.ensure_inverse_graph();
        }
        const CsrGraph& inv_g = is_kept ? level.get_kept_inverse_graph() : level.inverse_graph;

        const auto [largest_finite_weight, median_finite_weight] =
            level.get_largest_and_median_finite_weight(fwd_g);
        const auto [width, ring_size, ring_mask] = get_bucket_ring_parameters(
            largest_finite_weight, median_finite_weight, max_edge_weight, bucket_width);

        const size_t n = fwd_g.size();
        const double inf = std::numeric_limits<double>::infinity();
        const auto [state, stamp] = tl_bidir_states.acquire(n);

        auto& forward_buckets = tl_forward_buckets;
        auto& backward_buckets = tl_backward_buckets;
        BucketRingForOneSearch forward_ring_for_search{forward_buckets, ring_size};
        BucketRingForOneSearch backward_ring_for_search{backward_buckets, ring_size};

        double best_dist = inf;
        int meeting_node = -1;

        int64_t min_fwd = std::numeric_limits<int64_t>::max();
        size_t fwd_nodes_in_buckets = 0;
        for (const auto& [oid, odist] : origin_entries) {
            const double prev_d = (state[oid].forward_stamp == stamp) ? state[oid].forward_dist : inf;
            if (odist < prev_d) {
                state[oid].forward_dist = odist;
                state[oid].forward_pred = -1;
                state[oid].forward_stamp = stamp;
                const int64_t ob = get_start_bucket_number(odist, width);
                forward_buckets[ob & ring_mask].push_back(oid);
                ++fwd_nodes_in_buckets;
                if (ob < min_fwd) {
                    min_fwd = ob;
                }
            }
        }

        int64_t min_bwd = std::numeric_limits<int64_t>::max();
        size_t bwd_nodes_in_buckets = 0;
        for (const auto& [did, ddist] : dest_entries) {
            const double prev_d = (state[did].backward_stamp == stamp) ? state[did].backward_dist : inf;
            if (ddist < prev_d) {
                state[did].backward_dist = ddist;
                state[did].backward_pred = -1;
                state[did].backward_stamp = stamp;
                const int64_t db = get_start_bucket_number(ddist, width);
                backward_buckets[db & ring_mask].push_back(did);
                ++bwd_nodes_in_buckets;
                if (db < min_bwd) {
                    min_bwd = db;
                }
            }
            if (state[did].forward_stamp == stamp && state[did].backward_stamp == stamp) {
                const double cand = state[did].forward_dist + state[did].backward_dist;
                if (cand < best_dist) {
                    best_dist = cand;
                    meeting_node = did;
                }
            }
        }

        int64_t forward_bucket_number = (fwd_nodes_in_buckets == 0) ? 0 : min_fwd;
        int64_t backward_bucket_number = (bwd_nodes_in_buckets == 0) ? 0 : min_bwd;

        const auto f_off = fwd_g.all_node_first_edge_ids();
        const auto f_dst = fwd_g.all_edge_destination_node_ids();
        const auto f_wts = fwd_g.all_weights();
        const auto b_off = inv_g.all_node_first_edge_ids();
        const auto b_dst = inv_g.all_edge_destination_node_ids();
        const auto b_wts = inv_g.all_weights();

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

            if (forward_bucket_number <= backward_bucket_number) {
                batch.swap(forward_buckets[fwd_bucket_idx]);
                fwd_nodes_in_buckets -= batch.size();

                for (int u : batch) {
                    if (static_cast<int64_t>(state[u].forward_dist / width) < forward_bucket_number) {
                        continue;
                    }
                    const double cur_d = state[u].forward_dist;
                    ++node_scans;
                    for (int32_t e = f_off[u], end = f_off[u + 1]; e < end; ++e) {
                        const int v = f_dst[e];
                        const double new_d = cur_d + f_wts[e];
                        const double prev_d = (state[v].forward_stamp == stamp) ? state[v].forward_dist : inf;
                        if (new_d < prev_d) {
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
                    if (static_cast<int64_t>(state[v].backward_dist / width) < backward_bucket_number) {
                        continue;
                    }
                    const double cur_d = state[v].backward_dist;
                    ++node_scans;
                    for (int32_t e = b_off[v], end = b_off[v + 1]; e < end; ++e) {
                        const int u = b_dst[e];
                        const double new_d = cur_d + b_wts[e];
                        const double prev_d = (state[u].backward_stamp == stamp) ? state[u].backward_dist : inf;
                        if (new_d < prev_d) {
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
        if (meeting_node == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.weight = best_dist;
        if (need_path) {
            out.node_path = build_bidir_path_from_states(state, stamp, meeting_node);
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_bidir_buckets);
}

GraphResult Graph::dijkstra_negative(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                     std::optional<int> cycle_check_iterations,
                                     bool weight_only) {
    input_check(origin_id, destination_id);

    auto run_negative = [cycle_check_iterations](
        const Graph& level, const CsrGraph& g, const int32_t*, bool need_path,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
        std::vector<int> predecessor(n, -1);

        using PQElement = std::pair<double, int>;
        std::priority_queue<PQElement, std::vector<PQElement>, std::greater<PQElement>> open_leaves;

        for (const auto& [oid, odist] : origin_entries) {
            if (odist < distance_matrix[oid]) {
                distance_matrix[oid] = odist;
                open_leaves.push({odist, oid});
            }
        }

        int cycle_iteration = 0;
        const int check_iterations = std::max(1, cycle_check_iterations.value_or(static_cast<int>(n)));
        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        while (!open_leaves.empty()) {
            const auto [current_distance, current_id] = open_leaves.top();
            open_leaves.pop();

            if (current_distance == distance_matrix[current_id]) {
                cycle_iteration++;
                if (cycle_iteration >= check_iterations) {
                    cycle_iteration = 0;
                    level.cycle_check(predecessor, current_id);
                }

                for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                    const int connected_id = dst[e];
                    const double possible_distance = current_distance + wts[e];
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
                const double tot = distance_matrix[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.weight = best_dist;
        if (need_path) {
            out.node_path = level.reconstruct_path(best_target, predecessor);
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.allow_negative_weights = true;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_negative);
}

// A* computes the heuristic of a node with one call of heuristic_fn per
// destination node. Above this number of destination nodes, A* is slower than
// Dijkstra on the built-in networks.
constexpr size_t MAX_DESTINATION_NODES_WITH_HEURISTIC = 4;

template <typename EstimateFn>
GraphResult Graph::run_a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                              size_t destination_node_count, EstimateFn&& estimate_to_destination,
                              bool weight_only) {
    const bool calls_heuristic = destination_node_count <= MAX_DESTINATION_NODES_WITH_HEURISTIC;
    auto run_astar = [calls_heuristic, &estimate_to_destination](
        const Graph&, const CsrGraph& g, const int32_t* to_orig, bool need_path,
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        const double inf = std::numeric_limits<double>::infinity();
        AStarBuffers nested_buffers;
        AStarBuffers& buffers = tl_astar_is_running ? nested_buffers : tl_astar_buffers;
        const auto [state, stamp] = buffers.node_states.acquire(n);
        if (buffers.node_heuristics.size() < n) {
            buffers.node_heuristics.resize(n);
        }
        buffers.queue_entries.clear();
        buffers.dest_targets.reset(n, dest_entries);
        const TargetView targets = buffers.dest_targets.view();
        RestoreOnExit restore{tl_astar_is_running};

        auto* node_heuristics = buffers.node_heuristics.data();
        auto& open_leaves = buffers.queue_entries;
        const std::greater<> compare;

        const double smallest_exit_distance = buffers.dest_targets.min_dist;
        auto h_to_dest = [&](int u) -> double {
            if (!calls_heuristic) {
                return smallest_exit_distance;
            }
            const int orig_u = to_orig ? to_orig[u] : u;
            return std::max(smallest_exit_distance, estimate_to_destination(orig_u));
        };

        double best_dist = inf;
        int best_target = -1;

        for (const auto& [oid, odist] : origin_entries) {
            const bool was_reached = (state[oid].stamp == stamp);
            const double prev_d = was_reached ? state[oid].dist : inf;
            if (odist < prev_d) {
                state[oid].dist = odist;
                state[oid].pred = -1;
                state[oid].stamp = stamp;
                if (!was_reached) {
                    node_heuristics[oid] = h_to_dest(oid);
                }
                open_leaves.push_back({odist + node_heuristics[oid], odist, oid});
                std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
            }
            double target_d = 0.0;
            if (state[oid].stamp == stamp && targets.lookup(oid, target_d)) {
                const double cand = state[oid].dist + target_d;
                if (cand < best_dist) {
                    best_dist = cand;
                    best_target = oid;
                }
            }
        }

        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        size_t node_scans = 0;
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            const auto [key, current_distance, current_id] = open_leaves.back();
            open_leaves.pop_back();

            if (key >= best_dist) {
                break;
            }
            if (current_distance > state[current_id].dist) {
                continue;
            }

            ++node_scans;
            for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                const int connected_id = dst[e];
                const double possible_distance = current_distance + wts[e];
                const bool was_reached = (state[connected_id].stamp == stamp);
                const double prev_d = was_reached ? state[connected_id].dist : inf;
                if (possible_distance < prev_d) {
                    state[connected_id].dist = possible_distance;
                    state[connected_id].pred = current_id;
                    state[connected_id].stamp = stamp;
                    if (!was_reached) {
                        node_heuristics[connected_id] = h_to_dest(connected_id);
                    }

                    double target_d = 0.0;
                    if (targets.lookup(connected_id, target_d)) {
                        const double tot = possible_distance + target_d;
                        if (tot < best_dist) {
                            best_dist = tot;
                            best_target = connected_id;
                        }
                    }

                    const double connected_key = possible_distance + node_heuristics[connected_id];
                    if (connected_key < best_dist) {
                        open_leaves.push_back({connected_key, possible_distance, connected_id});
                        std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                    }
                }
            }
        }

        tl_node_scans = node_scans;
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.weight = best_dist;
        if (need_path) {
            out.node_path = build_path_from_states(state, stamp, best_target);
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_astar);
}

GraphResult Graph::a_star(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                          std::function<double(int, int)> heuristic_fn, bool weight_only) {
    if (!heuristic_fn) {
        return dijkstra(origin_id, destination_id, weight_only);
    }

    input_check(origin_id, destination_id);
    const auto destination_entries = get_node_entries(destination_id);
    auto estimate_to_destination = [&heuristic_fn, &destination_entries](int node) -> double {
        double smallest_estimate = std::numeric_limits<double>::infinity();
        for (const auto& [did, ddist] : destination_entries) {
            smallest_estimate = std::min(smallest_estimate, heuristic_fn(node, did) + ddist);
        }
        return smallest_estimate;
    };
    return run_a_star(origin_id, destination_id, destination_entries.size(), estimate_to_destination, weight_only);
}

GraphResult Graph::a_star_great_circle(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id,
                                       const double* latitudes, const double* longitudes, double radius,
                                       bool weight_only) {
    input_check(origin_id, destination_id);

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
    return run_a_star(origin_id, destination_id, destinations.size(), estimate_to_destination, weight_only);
}

GraphResult Graph::bellman_ford(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) {
    input_check(origin_id, destination_id);

    auto run_bf = [](const Graph& level, const CsrGraph& g, const int32_t*, bool need_path,
                     const std::vector<std::pair<int, double>>& origin_entries,
                     const std::vector<std::pair<int, double>>& dest_entries) -> SearchOutput {
        const size_t n = g.size();
        std::vector<double> distance_matrix(n, std::numeric_limits<double>::infinity());
        std::vector<int> predecessor(n, -1);

        for (const auto& [oid, odist] : origin_entries) {
            if (odist < distance_matrix[oid]) {
                distance_matrix[oid] = odist;
            }
        }

        const auto off = g.all_node_first_edge_ids();
        const auto dst = g.all_edge_destination_node_ids();
        const auto wts = g.all_weights();

        for (size_t i = 0; i < n; ++i) {
            bool updated = false;
            for (size_t current_id = 0; current_id < n; ++current_id) {
                const double current_distance = distance_matrix[current_id];
                if (current_distance == std::numeric_limits<double>::infinity()) {
                    continue;
                }
                for (int32_t e = off[current_id], end = off[current_id + 1]; e < end; ++e) {
                    const int connected_id = dst[e];
                    const double possible_distance = current_distance + wts[e];
                    if (possible_distance < distance_matrix[connected_id]) {
                        distance_matrix[connected_id] = possible_distance;
                        predecessor[connected_id] = static_cast<int>(current_id);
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
                const double tot = distance_matrix[did] + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }

        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }

        SearchOutput out;
        out.weight = best_dist;
        if (need_path) {
            out.node_path = level.reconstruct_path(best_target, predecessor);
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.allow_negative_weights = true;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_bf);
}

GraphResult Graph::cached_shortest_path(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();

    int orig = -1;
    double orig_offset = 0.0;
    bool is_single_origin = false;
    if (std::holds_alternative<int>(origin_id)) {
        orig = std::get<int>(origin_id);
        is_single_origin = true;
    } else if (std::holds_alternative<std::unordered_map<int, double>>(origin_id)) {
        const auto& map = std::get<std::unordered_map<int, double>>(origin_id);
        if (map.size() == 1) {
            orig = map.begin()->first;
            orig_offset = map.begin()->second;
            is_single_origin = true;
        }
    } else if (std::holds_alternative<std::set<int>>(origin_id)) {
        const auto& s = std::get<std::set<int>>(origin_id);
        if (s.size() == 1) {
            orig = *s.begin();
            is_single_origin = true;
        }
    }

    if (!is_single_origin) {
        return dijkstra(origin_id, destination_id, weight_only);
    }

    if (!reduction_) {
        if (cache[orig].predecessors.empty()) {
            cache[orig] = shortest_path_tree(this->graph(), orig);
        }
        return get_tree_path(origin_id, destination_id, cache[orig], weight_only);
    }

    auto run_cached = [this, orig, orig_offset, weight_only](
        const Graph&, const CsrGraph& g, const int32_t*, bool want_edges,
        const std::vector<std::pair<int, double>>& kept_orig,
        const std::vector<std::pair<int, double>>& kept_dest) -> SearchOutput {
        auto it = kept_cache_.find(orig);
        if (it == kept_cache_.end()) {
            it = kept_cache_.emplace(orig, kept_shortest_path_tree(g, kept_orig, orig_offset)).first;
        }
        const KeptTreeData& tree = it->second;
        double best_dist = std::numeric_limits<double>::infinity();
        int best_target = -1;
        for (const auto& [did, ddist] : kept_dest) {
            const double td = tree.distances[did];
            if (std::isfinite(td) && std::isfinite(ddist)) {
                const double tot = orig_offset + td + ddist;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_target = did;
                }
            }
        }
        if (best_target == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("The origin and destination nodes are not connected.");
        }
        SearchOutput out;
        out.weight = best_dist;
        if (!weight_only) {
            out.last_node = best_target;
            int cur = best_target;
            while (tree.predecessors[cur] != -1) {
                out.edge_ids.push_back(tree.pred_edges[cur]);
                cur = tree.predecessors[cur];
            }
            out.first_node = cur;
            std::reverse(out.edge_ids.begin(), out.edge_ids.end());
        }
        return out;
    };

    ReducedQueryOptions opts;
    opts.weight_only = weight_only;
    return run_on_reduced_graph(origin_id, destination_id, opts, run_cached);
}

// find_route_weights gives the weight of the shortest route from each origin to each
// destination, as cached_shortest_path(origin_id, destination_id, true) gives it, or infinity
// when no route joins them. GeoGraph.distance_matrix calls it. It builds one tree for each
// origin, and it replaces each end once. One call of cached_shortest_path for each pair would
// replace both ends again at every level. The terms are those of reduced_query.hpp.
//
// WHAT IT ANSWERS
//   An origin is one node id. A destination is a list of node ids, where a route may end, such
//   as the nodes of a junction with turn restrictions. So a destination is one end, whose
//   entries are these nodes at distance 0. When the nodes of a destination hold the origin, the
//   weight of the pair is 0. The result has one row of M weights for each origin.
//
// HOW THE DATA IS STORED
//   On each level, destination_entries_of_each_level holds the entries of all the destinations
//   at reduced nodes, sorted by chain id, then by destination, then by distance. So the entries
//   of one destination in one chain are side by side, and the first one has the smallest
//   distance.
//
// HOW A RUN GOES
//   1. find_entries_on_each_level replaces each end once by its entries on each level, as step 4
//      of run_reduced_entries does, without a search. The entries of one level are the ends of
//      the next level. The entries of the last level are kept ids of its kept graph.
//   2. The tree of each origin on the last level is the tree of cached_shortest_path: the call
//      builds it from the entries of the origin, or reads it from kept_cache_. The weight of a
//      pair is the smallest sum of a tree distance and the distance of a destination entry with
//      the same kept id.
//   3. On each level, lower_weights_with_routes_in_chains takes each chain that holds an entry of the
//      origin. It skips a destination when the smallest distance of the origin in the chain,
//      plus the smallest distance of the destination in the chain, is not below the weight of
//      the pair. When a destination is left, one Dijkstra runs from the origin entries of the
//      chain, on the edges of the level inside the chain. It stops at the largest value of
//      (weight of the pair - smallest distance of the destination) among the destinations left.
//      The weight of each pair is then the smallest sum of a reached distance and the distance
//      of a destination entry, when this sum is smaller.
//   Steps 2 and 3 of two origins do not depend on each other. So each origin is one task of
//   run_tasks_on_threads (tasks_on_threads.hpp), and the result does not depend on the count
//   of threads.
//   Example: the path of 7 nodes of reduced_query.hpp, with one level. The origin is node 4.
//   Its entries on the last level are {1: 1, 2: 7}, so its tree gives kept ids 0, 1 and 2 the
//   distances 10, 1 and 7. Destination A is node 5, with the entries {1: 3, 2: 5}: step 2 gives
//   min(1 + 3, 7 + 5) = 4. Destination B is the nodes 3 and 5, with the entries {1: 0, 2: 5}:
//   step 2 gives 1. In step 3, chain 1 holds the origin entry 4 and the entry 5 of A and of B,
//   all at distance 0. A and B are left, because 0 + 0 is below 4 and below 1. The Dijkstra
//   stops at max(4 - 0, 1 - 0) = 4. It reaches node 4 at 0 and node 5 at 2. A gets the weight 2,
//   and B keeps the weight 1.
//
// WHY THE RESULT IS RIGHT
//   The proof of run_reduced_entries holds for each pair. A route that passes
//   through a kept node of the last level enters its kept graph at an entry of the origin, and
//   leaves it at an entry of the destination: step 2 gives the shortest such route. A route
//   that passes through no kept node of some level stays inside one chain of this level,
//   between an entry of each end, and step 3 gives the shortest such route. The weights are 0
//   or more, so a route in a chain is not shorter than the sum of the two smallest distances,
//   and the skip of step 3 is right. For the same reason, a node beyond the stop distance gives
//   no destination a route below the weight of its pair.
Graph::EndOnEachLevel Graph::find_entries_on_each_level(std::vector<std::pair<int, double>> entries_of_the_end,
                                                            bool is_destination) const {
    EndOnEachLevel end{{this}, {std::move(entries_of_the_end)}};
    // A new map would allocate one slot for each kept node of each level, for each end. The call
    // takes the map of the thread at the depth that no query uses: a query that runs on this
    // thread, such as an A* search whose heuristic calls find_route_weights, holds the maps of
    // the depths below (run_reduced_entries).
    auto& boundary_stack = tl_reduced_scratch.boundary_stack;
    if (boundary_stack.size() <= tl_reduced_scratch.depth) {
        boundary_stack.resize(tl_reduced_scratch.depth + 1);
    }
    StampedBoundaryMap& boundary_map = boundary_stack[tl_reduced_scratch.depth].first;
    while (true) {
        const Graph& level = *end.levels.back();
        level.ensure_kept_graph();
        populate_kept_boundary_map(
            level, level.edges(),
            is_destination ? level.get_reduced_inverse_graph_csr() : level.get_reduced_graph_csr(),
            end.entries_on_each_level.back(), is_destination, true, boundary_map);
        end.entries_on_each_level.push_back(boundary_map.entries);
        const auto& next_level = level.get_second_level_graph();
        if (!next_level || !next_level->get_reduction()) {
            return end;
        }
        end.levels.push_back(next_level.get());
    }
}

namespace {

// An entry of a destination at a reduced node of one level. destination_index is the place of
// the destination in node_ids_of_each_destination.
struct DestinationEntryInChain {
    int32_t chain_id;
    size_t destination_index;
    int node_id;
    double distance;
};

// Step 3 of find_route_weights, for one origin on one level: it lowers the weights of
// weight_to_each_destination. search_same_chain_intra (reduced_query.hpp) serves one pair: it
// keeps one best target and stops at one bound. This search serves every destination of a
// chain, so it has its own loop. origin_entries are the entries of the origin on this level. destination_entries are the entries of all the destinations on this
// level, sorted by chain id, then by destination, then by distance.
void lower_weights_with_routes_in_chains(const GraphReducer& level,
                                   const std::vector<std::pair<int, double>>& origin_entries,
                                   const std::vector<DestinationEntryInChain>& destination_entries,
                                   std::vector<double>& weight_to_each_destination, ReducedQueryScratch& scratch) {
    const auto chain_ids = level.get_reduced_node_chain_ids_internal();
    const auto off = level.edges().all_node_first_edge_ids();
    const auto dst = level.edges().all_edge_destination_node_ids();
    const auto wts = level.edges().all_weights();
    const std::greater<> compare;
    // The origin entries at reduced nodes, sorted by chain id, then by distance
    auto& entries = scratch.sc_orig;
    entries.clear();
    for (const auto& [node_id, distance] : origin_entries) {
        if (chain_ids[node_id] >= 0 && std::isfinite(distance)) {
            entries.emplace_back(node_id, distance);
        }
    }
    std::sort(entries.begin(), entries.end(), [&](const auto& a, const auto& b) {
        return std::pair(chain_ids[a.first], a.second) < std::pair(chain_ids[b.first], b.second);
    });
    size_t last = 0;
    for (size_t first = 0; first < entries.size(); first = last) {
        const int32_t chain_id = chain_ids[entries[first].first];
        for (last = first + 1; last < entries.size() && chain_ids[entries[last].first] == chain_id; ++last) {
        }
        const auto chain_begin = std::lower_bound(destination_entries.begin(), destination_entries.end(), chain_id,
                                                  [](const auto& entry, int32_t id) { return entry.chain_id < id; });
        const auto chain_end = std::upper_bound(chain_begin, destination_entries.end(), chain_id,
                                                [](int32_t id, const auto& entry) { return id < entry.chain_id; });
        double stop_distance = -std::numeric_limits<double>::infinity();
        for (auto entry = chain_begin; entry != chain_end; ++entry) {
            const bool has_smallest_distance =
                entry == chain_begin || (entry - 1)->destination_index != entry->destination_index;
            const double weight = weight_to_each_destination[entry->destination_index];
            if (has_smallest_distance && entries[first].second + entry->distance < weight) {
                stop_distance = std::max(stop_distance, weight - entry->distance);
            }
        }
        if (stop_distance == -std::numeric_limits<double>::infinity()) {
            continue;
        }
        const auto [state, stamp] = scratch.sc_states.acquire(chain_ids.size());
        auto& open_leaves = scratch.sc_open;
        open_leaves.clear();
        for (size_t k = first; k < last; ++k) {
            state[entries[k].first] = {entries[k].second, -1, stamp};
            open_leaves.emplace_back(entries[k].second, entries[k].first);
            std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
        }
        while (!open_leaves.empty()) {
            std::pop_heap(open_leaves.begin(), open_leaves.end(), compare);
            const auto [distance, u] = open_leaves.back();
            open_leaves.pop_back();
            if (distance >= stop_distance) {
                break;
            }
            if (distance > state[u].dist) {
                continue;
            }
            for (int32_t e = off[u]; e < off[u + 1]; ++e) {
                const int v = dst[e];
                const double new_distance = distance + wts[e];
                if (chain_ids[v] == chain_id && new_distance < stop_distance &&
                    (state[v].stamp != stamp || new_distance < state[v].dist)) {
                    state[v] = {new_distance, u, stamp};
                    open_leaves.emplace_back(new_distance, v);
                    std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
                }
            }
        }
        // Each reached distance is the weight of a real route. So the minimum is right for every
        // destination of the chain, also for a destination that the test above skipped.
        for (auto entry = chain_begin; entry != chain_end; ++entry) {
            if (state[entry->node_id].stamp == stamp) {
                double& weight = weight_to_each_destination[entry->destination_index];
                weight = std::min(weight, state[entry->node_id].dist + entry->distance);
            }
        }
    }
}

}  // namespace

std::vector<std::vector<double>> Graph::find_route_weights(
    const std::vector<int>& origin_ids, const std::vector<std::vector<int>>& node_ids_of_each_destination) {
    ensure_reduction();
    const double inf = std::numeric_limits<double>::infinity();
    std::vector<std::vector<double>> weights(origin_ids.size(),
                                             std::vector<double>(node_ids_of_each_destination.size(), inf));
    if (!reduction_) {
        std::vector<NodeIdVariant> destinations;
        for (const auto& node_ids : node_ids_of_each_destination) {
            destinations.emplace_back(std::set<int>(node_ids.begin(), node_ids.end()));
        }
        for (size_t i = 0; i < origin_ids.size(); ++i) {
            for (size_t j = 0; j < destinations.size(); ++j) {
                try {
                    weights[i][j] = cached_shortest_path(origin_ids[i], destinations[j], true).weight;
                } catch (const PathNotFoundException&) {
                }
            }
        }
        return weights;
    }
    std::vector<EndOnEachLevel> destinations;
    for (const auto& node_ids : node_ids_of_each_destination) {
        std::vector<std::pair<int, double>> entries;
        for (const int node_id : node_ids) {
            input_check(node_id, node_id);
            entries.emplace_back(node_id, 0.0);
        }
        destinations.push_back(find_entries_on_each_level(std::move(entries), true));
    }
    if (destinations.empty()) {
        return weights;
    }
    const std::vector<const Graph*>& levels = destinations.front().levels;
    std::vector<std::vector<DestinationEntryInChain>> destination_entries_of_each_level(levels.size());
    for (size_t level_index = 0; level_index < levels.size(); ++level_index) {
        const auto chain_ids = levels[level_index]->get_reduced_node_chain_ids_internal();
        auto& destination_entries = destination_entries_of_each_level[level_index];
        for (size_t j = 0; j < destinations.size(); ++j) {
            for (const auto& [node_id, distance] : destinations[j].entries_on_each_level[level_index]) {
                if (chain_ids[node_id] >= 0 && std::isfinite(distance)) {
                    destination_entries.push_back({chain_ids[node_id], j, node_id, distance});
                }
            }
        }
        std::sort(destination_entries.begin(), destination_entries.end(), [](const auto& a, const auto& b) {
            return std::tie(a.chain_id, a.destination_index, a.distance) <
                   std::tie(b.chain_id, b.destination_index, b.distance);
        });
    }
    for (const int origin_id : origin_ids) {
        input_check(origin_id, origin_id);
    }
    // The origins do not depend on each other, so each origin is one task. A task reads the
    // trees of kept_cache_ and writes its row of weights, and its thread has its own buffers. A
    // tree that kept_cache_ does not hold goes to new_trees, and joins kept_cache_ after the
    // tasks. One origin takes about as long as the start of one thread, so the call starts one
    // thread for each 4 origins.
    const int64_t origin_count = static_cast<int64_t>(origin_ids.size());
    const int thread_count = count_threads_for_tasks(std::max<int64_t>(1, origin_count / 4));
    std::vector<std::optional<KeptTreeData>> new_trees(origin_ids.size());
    run_tasks_on_threads(origin_count, thread_count, [&](int64_t i, int) {
        const EndOnEachLevel origin = find_entries_on_each_level({{origin_ids[i], 0.0}}, false);
        const auto cached_tree = kept_cache_.find(origin_ids[i]);
        if (cached_tree == kept_cache_.end()) {
            new_trees[i] = kept_shortest_path_tree(origin.levels.back()->get_kept_graph(),
                                                   origin.entries_on_each_level.back(), 0.0);
        }
        const KeptTreeData& tree = new_trees[i] ? *new_trees[i] : cached_tree->second;
        for (size_t j = 0; j < destinations.size(); ++j) {
            for (const auto& [kept_id, distance] : destinations[j].entries_on_each_level.back()) {
                weights[i][j] = std::min(weights[i][j], tree.distances[kept_id] + distance);
            }
        }
        for (size_t level_index = 0; level_index < levels.size(); ++level_index) {
            lower_weights_with_routes_in_chains(*levels[level_index], origin.entries_on_each_level[level_index],
                                                destination_entries_of_each_level[level_index], weights[i],
                                                tl_reduced_scratch);
        }
    });
    for (size_t i = 0; i < origin_ids.size(); ++i) {
        if (new_trees[i]) {
            kept_cache_.emplace(origin_ids[i], std::move(*new_trees[i]));
        }
    }
    return weights;
}

std::pair<const Graph*, int> Graph::select_hierarchy_owner() {
    if (!reduction_) {
        return {nullptr, 0};
    }
    validate_non_negative_weights();
    // Same threshold as MIN_HIGHER_LEVEL_KEPT_NODES in scgraph/search/graph_utils.py,
    // which states its reason.
    constexpr size_t MIN_HIGHER_LEVEL_KEPT_NODES = 32;
    ensure_kept_graph();
    if (get_kept_node_ids().empty()) {
        return {nullptr, 0};
    }
    const Graph* best_owner = this;
    int best_level = 1;

    const Graph* cur = this;
    int cur_level = 1;
    while (cur->get_second_level_graph() && cur->get_second_level_graph()->get_reduction()) {
        const Graph* next = cur->get_second_level_graph().get();
        next->ensure_kept_graph();
        ++cur_level;
        if (next->get_kept_node_ids().size() < MIN_HIGHER_LEVEL_KEPT_NODES) {
            break;
        }
        best_owner = next;
        best_level = cur_level;
        cur = next;
    }
    return {best_owner, best_level};
}

std::shared_ptr<CHGraph> Graph::build_ch_hierarchy() {
    ensure_reduction();
    const CHSettings settings = *ch_settings_;
    try {
        const auto [owner, level] = select_hierarchy_owner();
        ch_hierarchy_level_ = level;
        if (owner != nullptr) {
            ch_graph_ = owner->create_kept_ch_graph(settings.heuristic_fn.call, settings.settled_limit);
        } else {
            ch_graph_ = create_ch_graph(settings.heuristic_fn.call, settings.settled_limit);
        }
        if (settings.heuristic_fn.share_built_hierarchy) {
            settings.heuristic_fn.share_built_hierarchy(ch_graph_);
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
        const auto [owner, level] = select_hierarchy_owner();
        tnr_hierarchy_level_ = level;
        if (owner != nullptr) {
            tnr_graph_ = owner->create_kept_tnr_graph(
                settings.num_transit_nodes, settings.heuristic_fn.call, settings.settled_limit);
        } else {
            tnr_graph_ = create_tnr_graph(
                settings.num_transit_nodes, settings.heuristic_fn.call, settings.settled_limit);
        }
        if (settings.heuristic_fn.share_built_hierarchy) {
            settings.heuristic_fn.share_built_hierarchy(tnr_graph_);
        }
    } catch (...) {
        remove_tnr_hierarchy();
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
        ch_hierarchy_level_ = 0;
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
    auto old_settings = std::move(ch_settings_);
    ch_settings_.reset();
    ch_graph_ = nullptr;
    ch_hierarchy_level_ = 0;
}

GraphResult Graph::contraction_hierarchy(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (ch_graph_ == nullptr) {
        if (!ch_settings_) {
            ch_settings_ = CHSettings{};
        }
        build_ch_hierarchy();
    }
    if (ch_hierarchy_level_ > 0) {
        ReducedQueryOptions opts;
        opts.weight_only = weight_only;
        opts.max_descent_levels = ch_hierarchy_level_ - 1;
        auto run_ch = [ch = ch_graph_.get(), weight_only](
            const Graph&, const CsrGraph&, const int32_t*, bool,
            const std::vector<std::pair<int, double>>& orig,
            const std::vector<std::pair<int, double>>& dest) -> SearchOutput {
            SearchOutput out;
            out.weight = ch->search_entries_edges(
                orig, dest, weight_only, out.first_node, out.last_node, out.edge_ids, out.node_path);
            return out;
        };
        return run_on_reduced_graph(origin_id, destination_id, opts, run_ch);
    }
    if (is_same_chain(origin_id, destination_id)) {
        return dijkstra(origin_id, destination_id, weight_only);
    }
    auto res = ch_graph_->search(origin_id, destination_id, weight_only);
    if (reduction_ && !weight_only) {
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
        tnr_hierarchy_level_ = 0;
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
    tnr_hierarchy_level_ = 0;
}

GraphResult Graph::tnr(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) {
    input_check(origin_id, destination_id);
    ensure_reduction();
    if (tnr_graph_ == nullptr) {
        if (!tnr_settings_) {
            tnr_settings_ = TNRSettings{};
        }
        build_tnr_hierarchy();
    }
    if (tnr_hierarchy_level_ > 0) {
        ReducedQueryOptions opts;
        opts.weight_only = weight_only;
        opts.max_descent_levels = tnr_hierarchy_level_ - 1;
        auto run_tnr = [tnr = tnr_graph_.get(), weight_only](
            const Graph&, const CsrGraph&, const int32_t*, bool,
            const std::vector<std::pair<int, double>>& orig,
            const std::vector<std::pair<int, double>>& dest) -> SearchOutput {
            SearchOutput out;
            out.weight = tnr->search_entries_edges(
                orig, dest, weight_only, out.first_node, out.last_node, out.edge_ids, out.node_path);
            return out;
        };
        return run_on_reduced_graph(origin_id, destination_id, opts, run_tnr);
    }
    if (is_same_chain(origin_id, destination_id)) {
        return dijkstra(origin_id, destination_id, weight_only);
    }
    auto res = tnr_graph_->search(origin_id, destination_id, weight_only);
    if (reduction_ && !weight_only) {
        res.path = expand_path(res.path, get_or_build_reduction_with_routes_to_the_boundary());
    }
    return res;
}
