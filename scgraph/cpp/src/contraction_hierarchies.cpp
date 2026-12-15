#include "contraction_hierarchies.hpp"
#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <sstream>
#include <stdexcept>

namespace {

constexpr double kInf = std::numeric_limits<double>::infinity();
// A witness search stops after 6 arcs because longer bypasses are rare.
// Quick trials showed that raising this limit slows contraction with little gain.
constexpr int kWitnessHopLimit = 6;

// Throws std::invalid_argument (ValueError in Python) for a negative or NaN weight, with a
// message that names the edge. The query does not queue a node at the best length or more,
// and it stops when both queue heads reach the best length. This is right only when no weight
// is negative: a route never gets shorter as it goes on. The pure-Python twin is
// _check_hierarchy_weight in contraction_hierarchies.py.
void check_hierarchy_weight(int origin_id, int destination_id, double weight) {
    if (!(weight >= 0.0)) {
        std::ostringstream message;
        message << "CHGraph and TNRGraph need edge weights of 0 or more: the edge from node " << origin_id
                << " to node " << destination_id << " has the weight " << weight
                << ". For a graph with a negative weight, use Graph.bellman_ford or Graph.dijkstra_negative.";
        throw std::invalid_argument(message.str());
    }
}

template <typename EdgeVec>
void remove_edge_to(EdgeVec& edges, int target) {
    for (size_t i = 0; i < edges.size(); ++i) {
        if (edges[i].target == target) {
            edges[i] = edges.back();
            edges.pop_back();
            return;
        }
    }
}

template <typename EdgeVec>
void upsert_edge(EdgeVec& edges, int target, int via, int hops, int orig_eid, double weight) {
    for (auto& e : edges) {
        if (e.target == target) {
            if (weight < e.weight) {
                e.weight = weight;
                e.via = via;
                e.hops = hops;
                e.orig_eid = orig_eid;
            }
            return;
        }
    }
    edges.push_back({target, via, hops, orig_eid, weight});
}

// L1-friendly 4-ary heap operations for witness search (no O(N) position table).
template <typename Item>
inline void heap4_push(std::vector<Item>& h, double dist, int node) {
    int i = static_cast<int>(h.size());
    h.push_back({dist, node});
    while (i > 0) {
        const int p = (i - 1) >> 2;
        if (h[p].dist <= dist) {
            break;
        }
        h[i] = h[p];
        i = p;
    }
    h[i] = {dist, node};
}

template <typename Item>
inline Item heap4_pop(std::vector<Item>& h) {
    const Item top = h[0];
    if (h.size() == 1) {
        h.pop_back();
        return top;
    }
    const Item cur = h.back();
    h.pop_back();
    const int sz = static_cast<int>(h.size());
    int i = 0;
    for (;;) {
        const int first = (i << 2) + 1;
        if (first >= sz) {
            break;
        }
        const int last = std::min(first + 4, sz);
        int best = first;
        double best_d = h[first].dist;
        for (int c = first + 1; c < last; ++c) {
            if (h[c].dist < best_d) {
                best_d = h[c].dist;
                best = c;
            }
        }
        if (cur.dist <= best_d) {
            break;
        }
        h[i] = h[best];
        i = best;
    }
    h[i] = cur;
    return top;
}

}  // namespace

CHGraph::CHGraph(DeferredBuild,
                 const std::vector<std::unordered_map<int, double>>& graph,
                 int settled_limit,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph)
    : nodes_count(static_cast<int>(graph.size())),
      settled_limit(settled_limit),
      orig_map_built_(true),
      original_graph(graph) {
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    const std::string destination_name = "Destination node";
    active_out_.assign(nodes_count, {});
    active_in_.assign(nodes_count, {});
    for (int u = 0; u < nodes_count; ++u) {
        active_out_[u].reserve(graph[u].size());
        for (const auto& [v, w] : graph[u]) {
            check_node_id(v, nodes_count, destination_name);
            check_hierarchy_weight(u, v, w);
            if (u == v || !std::isfinite(w)) {
                continue;
            }
            active_out_[u].push_back({v, -1, 1, -1, w});
        }
    }
    if (inverse_graph.has_value()) {
        if (static_cast<int>(inverse_graph->size()) != nodes_count) {
            throw std::invalid_argument("inverse_graph must have nodes_count entries.");
        }
        const auto& inv = inverse_graph.value();
        for (int u = 0; u < nodes_count; ++u) {
            active_in_[u].reserve(inv[u].size());
            for (const auto& [src, w] : inv[u]) {
                check_node_id(src, nodes_count, destination_name);
                check_hierarchy_weight(src, u, w);
                if (u == src || !std::isfinite(w)) {
                    continue;
                }
                active_in_[u].push_back({src, -1, 1, -1, w});
            }
        }
    } else {
        for (int u = 0; u < nodes_count; ++u) {
            for (const auto& e : active_out_[u]) {
                active_in_[e.target].push_back({u, -1, 1, -1, e.weight});
            }
        }
    }
}

void CHGraph::build_hierarchy(std::function<double(CHGraph*, int)> heuristic_fn) {
    preprocess(std::move(heuristic_fn));
}

CHGraph::CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
                 int settled_limit,
                 std::function<double(CHGraph*, int)> heuristic_fn,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph)
    : CHGraph(DeferredBuild{}, graph, settled_limit, inverse_graph) {
    build_hierarchy(std::move(heuristic_fn));
}

CHGraph::CHGraph(const CsrGraph& graph,
                 int settled_limit,
                 std::function<double(CHGraph*, int)> heuristic_fn,
                 const CsrGraph* inverse_graph)
    : nodes_count(graph.size()),
      settled_limit(settled_limit),
      orig_csr_(graph),
      has_orig_csr_(true) {
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    const std::string destination_name = "Destination node";
    active_out_.assign(nodes_count, {});
    active_in_.assign(nodes_count, {});
    const auto g_off = graph.all_node_first_edge_ids();
    const auto g_dst = graph.all_edge_destination_node_ids();
    const auto g_w = graph.all_weights();
    for (int u = 0; u < nodes_count; ++u) {
        const int32_t begin = g_off[u];
        const int32_t end = g_off[u + 1];
        active_out_[u].reserve(static_cast<size_t>(end - begin));
        for (int32_t e = begin; e < end; ++e) {
            const int v = g_dst[e];
            const double w = g_w[e];
            check_node_id(v, nodes_count, destination_name);
            check_hierarchy_weight(u, v, w);
            if (u == v || !std::isfinite(w)) {
                continue;
            }
            upsert_edge(active_out_[u], v, -1, 1, e, w);
        }
    }
    if (inverse_graph != nullptr) {
        if (inverse_graph->size() != nodes_count) {
            throw std::invalid_argument("inverse_graph must have nodes_count entries.");
        }
        const auto inv_off = inverse_graph->all_node_first_edge_ids();
        const auto inv_dst = inverse_graph->all_edge_destination_node_ids();
        const auto inv_w = inverse_graph->all_weights();
        for (int u = 0; u < nodes_count; ++u) {
            const int32_t begin = inv_off[u];
            const int32_t end = inv_off[u + 1];
            active_in_[u].reserve(static_cast<size_t>(end - begin));
            for (int32_t e = begin; e < end; ++e) {
                const int src = inv_dst[e];
                const double w = inv_w[e];
                check_node_id(src, nodes_count, destination_name);
                check_hierarchy_weight(src, u, w);
                if (u == src || !std::isfinite(w)) {
                    continue;
                }
                upsert_edge(active_in_[u], src, -1, 1, -1, w);
            }
        }
    } else {
        for (int u = 0; u < nodes_count; ++u) {
            for (const auto& e : active_out_[u]) {
                active_in_[e.target].push_back({u, -1, 1, e.orig_eid, e.weight});
            }
        }
    }

    preprocess(std::move(heuristic_fn));
}

CHGraph::CHGraph(int nodes_count,
                 const std::vector<int>& ranks,
                 CsrGraph forward_graph,
                 CsrGraph backward_graph,
                 const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                 int settled_limit)
    : nodes_count(nodes_count),
      ranks(ranks),
      settled_limit(settled_limit),
      external_views_built_(true),
      forward_graph_(std::move(forward_graph)),
      backward_graph_(std::move(backward_graph)),
      shortcuts(shortcuts),
      orig_map_built_(true) {
    if (settled_limit < 0) {
        throw std::invalid_argument("settled_limit must be 0 or more.");
    }
    if (static_cast<int64_t>(this->ranks.size()) != nodes_count || forward_graph_.size() != nodes_count ||
        backward_graph_.size() != nodes_count) {
        throw std::invalid_argument("ranks, forward_graph, and backward_graph must each have nodes_count entries.");
    }
    if (original_graph.has_value()) {
        if (static_cast<int64_t>(original_graph->size()) != nodes_count) {
            throw std::invalid_argument("original_graph must have nodes_count entries.");
        }
        this->original_graph = original_graph.value();
    } else {
        this->original_graph.assign(nodes_count, {});
    }
    auto check_upward_graph = [nodes_count](const CsrGraph& upward_graph, const std::string& name) {
        const std::string destination_name = "Destination node of " + name;
        for (int origin_id = 0; origin_id < upward_graph.size(); ++origin_id) {
            for (const auto& [destination_id, weight] : upward_graph[origin_id]) {
                check_node_id(destination_id, nodes_count, destination_name);
                check_hierarchy_weight(origin_id, destination_id, weight);
            }
        }
    };
    check_upward_graph(forward_graph_, "forward_graph");
    check_upward_graph(backward_graph_, "backward_graph");
    for (int origin_id = 0; origin_id < nodes_count; ++origin_id) {
        for (const auto& [destination_id, weight] : this->original_graph[origin_id]) {
            check_node_id(destination_id, nodes_count, "Destination node of original_graph");
            check_hierarchy_weight(origin_id, destination_id, weight);
        }
    }
    build_soa_from_csr(forward_graph_, backward_graph_, this->shortcuts);
}

int CHGraph::find_sorted_arc(const std::vector<int>& offsets, const std::vector<int>& targets, int u, int v) {
    int lo = offsets[u];
    int hi = offsets[u + 1];
    while (lo < hi) {
        const int mid = (lo + hi) >> 1;
        if (targets[mid] < v) {
            lo = mid + 1;
        } else {
            hi = mid;
        }
    }
    return (lo < offsets[u + 1] && targets[lo] == v) ? lo : -1;
}

void CHGraph::build_soa_from_csr(const CsrGraph& fwd_csr,
                                 const CsrGraph& bwd_csr,
                                 const std::unordered_map<std::pair<int, int>, int, pair_hash>& sc_map) {
    std::vector<std::vector<UpwardBuildEdge>> upward_fwd(nodes_count);
    std::vector<std::vector<UpwardBuildEdge>> upward_bwd(nodes_count);
    for (int u = 0; u < nodes_count; ++u) {
        const Row f_row = fwd_csr[u];
        upward_fwd[u].reserve(static_cast<size_t>(f_row.size()));
        for (const auto& [v, w] : f_row) {
            if (!std::isfinite(w)) {
                continue;
            }
            const auto it = sc_map.find({u, v});
            const int via = (it != sc_map.end()) ? it->second : -1;
            upward_fwd[u].push_back({v, via, -1, w});
        }
        const Row b_row = bwd_csr[u];
        upward_bwd[u].reserve(static_cast<size_t>(b_row.size()));
        for (const auto& [v, w] : b_row) {
            if (!std::isfinite(w)) {
                continue;
            }
            // backward_graph[u] holds incoming edges v -> u
            const auto it = sc_map.find({v, u});
            const int via = (it != sc_map.end()) ? it->second : -1;
            upward_bwd[u].push_back({v, via, -1, w});
        }
    }
    finalize_hierarchy(upward_fwd, upward_bwd, /*optimize_cache=*/false, /*prune_triangles=*/false);
}

void CHGraph::ensure_external_views_built() const {
    if (external_views_built_) {
        return;
    }
    if (nodes_count > 0 && node_to_int_.size() != static_cast<size_t>(nodes_count)) {
        throw std::runtime_error("The hierarchy is not built yet.");
    }
    std::vector<int32_t> f_off;
    std::vector<int32_t> f_dst;
    std::vector<double> f_w;
    f_off.reserve(static_cast<size_t>(nodes_count) + 1);
    f_off.push_back(0);
    f_dst.reserve(fwd_targets_.size());
    f_w.reserve(fwd_weights_.size());

    std::vector<int32_t> b_off;
    std::vector<int32_t> b_dst;
    std::vector<double> b_w;
    b_off.reserve(static_cast<size_t>(nodes_count) + 1);
    b_off.push_back(0);
    b_dst.reserve(bwd_targets_.size());
    b_w.reserve(bwd_weights_.size());

    shortcuts.clear();
    for (int u = 0; u < nodes_count; ++u) {
        const int iu = node_to_int_[u];
        for (int a = fwd_offsets_[iu]; a < fwd_offsets_[iu + 1]; ++a) {
            const int v = int_to_node_[fwd_targets_[a]];
            f_dst.push_back(v);
            f_w.push_back(fwd_weights_[a]);
            if (fwd_unpack_[a].first >= 0) {
                const int bwd_arc = fwd_unpack_[a].first;
                const int int_mid = static_cast<int>(
                    std::upper_bound(bwd_offsets_.begin(), bwd_offsets_.end(), bwd_arc) - bwd_offsets_.begin() - 1);
                shortcuts[{u, v}] = int_to_node_[int_mid];
            }
        }
        check_edge_count(f_dst.size());
        f_off.push_back(static_cast<int32_t>(f_dst.size()));

        for (int a = bwd_offsets_[iu]; a < bwd_offsets_[iu + 1]; ++a) {
            const int v = int_to_node_[bwd_targets_[a]];
            b_dst.push_back(v);
            b_w.push_back(bwd_weights_[a]);
            if (bwd_unpack_[a].first >= 0) {
                const int bwd_arc = bwd_unpack_[a].first;
                const int int_mid = static_cast<int>(
                    std::upper_bound(bwd_offsets_.begin(), bwd_offsets_.end(), bwd_arc) - bwd_offsets_.begin() - 1);
                shortcuts[{v, u}] = int_to_node_[int_mid];
            }
        }
        check_edge_count(b_dst.size());
        b_off.push_back(static_cast<int32_t>(b_dst.size()));
    }
    forward_graph_ = CsrGraph(std::move(f_off), std::move(f_dst), std::move(f_w));
    backward_graph_ = CsrGraph(std::move(b_off), std::move(b_dst), std::move(b_w));
    external_views_built_ = true;
}

void CHGraph::ensure_original_graph_built() const {
    if (orig_map_built_) {
        return;
    }
    original_graph.assign(nodes_count, {});
    if (has_orig_csr_) {
        const int base_n = std::min(nodes_count, orig_csr_.size());
        for (int u = 0; u < base_n; ++u) {
            for (const auto& [v, w] : orig_csr_[u]) {
                auto it = original_graph[u].find(v);
                if (it == original_graph[u].end() || w < it->second) {
                    original_graph[u][v] = w;
                }
            }
        }
    }
    orig_map_built_ = true;
}

uint16_t CHGraph::next_query_stamp() const {
    if (static_cast<int>(query_fwd_stamp_.size()) < nodes_count) {
        query_fwd_dist_.resize(static_cast<size_t>(nodes_count), 0.0);
        query_bwd_dist_.resize(static_cast<size_t>(nodes_count), 0.0);
        query_fwd_stamp_.resize(static_cast<size_t>(nodes_count), 0);
        query_bwd_stamp_.resize(static_cast<size_t>(nodes_count), 0);
        query_fwd_pred_.resize(static_cast<size_t>(nodes_count));
        query_bwd_pred_.resize(static_cast<size_t>(nodes_count));
        query_fwd_queue_.ensure_size(nodes_count);
        query_bwd_queue_.ensure_size(nodes_count);
    }
    if (++query_stamp_ == 0) {
        std::fill(query_fwd_stamp_.begin(), query_fwd_stamp_.end(), 0);
        std::fill(query_bwd_stamp_.begin(), query_bwd_stamp_.end(), 0);
        query_stamp_ = 1;
    }
    return query_stamp_;
}

void CHGraph::witness_search(int start_node, int avoid_node, double max_dist, size_t num_targets) const {
    if (++witness_stamp_ == 0) {
        std::fill(witness_seen_stamp_.begin(), witness_seen_stamp_.end(), 0);
        witness_stamp_ = 1;
    }
    const uint32_t stamp = witness_stamp_;
    const uint32_t tgen = witness_target_gen_;
    witness_distances_[start_node] = 0.0;
    witness_seen_stamp_[start_node] = stamp;
    witness_hops_[start_node] = 0;

    auto& heap = witness_heap_;
    heap.clear();

    // Expand start_node (hop 1) inline so direct 1-hop witnesses resolve without touching the heap.
    size_t resolved_count = 0;
    double limit_tol = max_dist * kMaxRatioOfEqualLengths;
    for (const auto& edge : active_out_[start_node]) {
        const int neighbor_id = edge.target;
        if (neighbor_id == avoid_node) {
            continue;
        }
        const double nd = edge.weight;
        if (nd > limit_tol) {
            continue;
        }
        witness_seen_stamp_[neighbor_id] = stamp;
        witness_distances_[neighbor_id] = nd;
        witness_hops_[neighbor_id] = 1;
        if (witness_target_stamp_[neighbor_id] == tgen &&
            !witness_resolved_[neighbor_id] &&
            nd <= witness_targets_[neighbor_id] * kMaxRatioOfEqualLengths) {
            witness_resolved_[neighbor_id] = 1;
            if (++resolved_count >= num_targets) {
                return;
            }
        }
        if (kWitnessHopLimit > 1 && settled_limit > 1) {
            heap4_push(heap, nd, neighbor_id);
        }
    }

    // Tighten the search radius to the farthest still-unresolved target so distant
    // already-witnessed neighbors (e.g. a high-degree hub) are never expanded.
    if (resolved_count > 0 && !heap.empty()) {
        double unresolved_max = 0.0;
        for (const auto& out_edge : active_out_[avoid_node]) {
            const int dst = out_edge.target;
            if (dst != start_node && witness_target_stamp_[dst] == tgen && !witness_resolved_[dst]) {
                if (witness_targets_[dst] > unresolved_max) {
                    unresolved_max = witness_targets_[dst];
                }
            }
        }
        limit_tol = unresolved_max * kMaxRatioOfEqualLengths;
    }

    int settled_count = 1;
    while (!heap.empty() && settled_count < settled_limit) {
        const auto [current_distance, current_id] = heap4_pop(heap);
        if (current_distance > limit_tol) {
            break;
        }
        if (current_distance > witness_distances_[current_id]) {
            continue;
        }
        ++settled_count;
        // Dijkstra pops nodes in non-decreasing distance order, so settling a target
        // determines whether a witness reaches it within its shortcut length.
        if (witness_target_stamp_[current_id] == tgen && !witness_resolved_[current_id]) {
            witness_resolved_[current_id] = 1;
            if (++resolved_count >= num_targets) {
                break;
            }
        }

        const int next_hops = witness_hops_[current_id] + 1;
        for (const auto& edge : active_out_[current_id]) {
            const int neighbor_id = edge.target;
            if (neighbor_id == avoid_node) {
                continue;
            }
            const double nd = current_distance + edge.weight;
            if (nd > limit_tol) {
                continue;
            }
            if (witness_seen_stamp_[neighbor_id] != stamp || nd < witness_distances_[neighbor_id]) {
                witness_seen_stamp_[neighbor_id] = stamp;
                witness_distances_[neighbor_id] = nd;
                witness_hops_[neighbor_id] = next_hops;
                if (witness_target_stamp_[neighbor_id] == tgen &&
                    !witness_resolved_[neighbor_id] &&
                    nd <= witness_targets_[neighbor_id] * kMaxRatioOfEqualLengths) {
                    witness_resolved_[neighbor_id] = 1;
                    if (++resolved_count >= num_targets) {
                        return;
                    }
                }
                if (next_hops < kWitnessHopLimit) {
                    heap4_push(heap, nd, neighbor_id);
                }
            }
        }
    }
}

int CHGraph::evaluate_shortcuts(int node_id) const {
    eval_shortcuts_.clear();
    eval_added_hops_ = 0;
    eval_cached_node_ = node_id;

    const auto& in_neighbors = active_in_[node_id];
    const auto& out_neighbors = active_out_[node_id];
    if (in_neighbors.empty() || out_neighbors.empty()) {
        return 0;
    }

    for (const auto& in_edge : in_neighbors) {
        const int src = in_edge.target;
        const double in_w = in_edge.weight;

        if (++witness_target_gen_ == 0) {
            std::fill(witness_target_stamp_.begin(), witness_target_stamp_.end(), 0);
            witness_target_gen_ = 1;
        }
        const uint32_t tgen = witness_target_gen_;
        size_t num_targets = 0;
        double max_dist = 0.0;

        for (const auto& out_edge : out_neighbors) {
            const int dst = out_edge.target;
            if (dst == src) {
                continue;
            }
            const double sc_dist = in_w + out_edge.weight;
            if (witness_target_stamp_[dst] != tgen) {
                witness_target_stamp_[dst] = tgen;
                witness_targets_[dst] = sc_dist;
                witness_resolved_[dst] = 0;
                ++num_targets;
                if (sc_dist > max_dist) {
                    max_dist = sc_dist;
                }
            } else if (sc_dist < witness_targets_[dst]) {
                witness_targets_[dst] = sc_dist;
            }
        }
        if (num_targets == 0) {
            continue;
        }

        witness_search(src, node_id, max_dist, num_targets);

        for (const auto& out_edge : out_neighbors) {
            const int dst = out_edge.target;
            if (dst == src) {
                continue;
            }
            const double sc_dist = in_w + out_edge.weight;
            if (witness_seen_stamp_[dst] != witness_stamp_ || witness_distances_[dst] > sc_dist * kMaxRatioOfEqualLengths) {
                const int hops = in_edge.hops + out_edge.hops;
                eval_added_hops_ += hops;
                eval_shortcuts_.push_back({src, dst, node_id, hops, sc_dist});
            }
        }
    }
    return static_cast<int>(eval_shortcuts_.size());
}

double CHGraph::default_heuristic(int node_id) const {
    if (!is_building_ || nodes_count == 0 || active_out_.size() != static_cast<size_t>(nodes_count)) {
        throw std::runtime_error("default_heuristic can only be called while building the hierarchy.");
    }
    check_node_id(node_id, nodes_count, "Node");
    const int shortcuts_needed = evaluate_shortcuts(node_id);
    const int in_edges = static_cast<int>(active_in_[node_id].size());
    const int out_edges = static_cast<int>(active_out_[node_id].size());
    // Nodes needing zero shortcuts add no edges and can peel away before any
    // shortcut-adding node, shallowest hierarchy level first.
    if (shortcuts_needed == 0) {
        return -1.0 / (1.0 + static_cast<double>(level_[node_id]));
    }
    const int removed_arcs = 1 + in_edges + out_edges;
    int removed_hops = 1;
    for (const auto& e : active_in_[node_id]) {
        removed_hops += e.hops;
    }
    for (const auto& e : active_out_[node_id]) {
        removed_hops += e.hops;
    }
    return static_cast<double>(level_[node_id]) +
           static_cast<double>(shortcuts_needed) / static_cast<double>(removed_arcs) +
           static_cast<double>(eval_added_hops_) / static_cast<double>(removed_hops);
}

void CHGraph::preprocess(std::function<double(CHGraph*, int)> heuristic_fn) {
    struct BuildingGuard {
        bool& flag;
        explicit BuildingGuard(bool& f) : flag(f) { flag = true; }
        ~BuildingGuard() { flag = false; }
    } building_guard(is_building_);
    ranks.assign(nodes_count, -1);
    contracted.assign(nodes_count, 0);
    level_.assign(nodes_count, 0);

    witness_distances_.assign(nodes_count, kInf);
    witness_seen_stamp_.assign(nodes_count, 0);
    witness_hops_.assign(nodes_count, 0);
    witness_stamp_ = 0;
    witness_targets_.assign(nodes_count, kInf);
    witness_target_stamp_.assign(nodes_count, 0);
    witness_resolved_.assign(nodes_count, 0);
    witness_target_gen_ = 0;
    eval_shortcuts_.clear();
    eval_shortcuts_.reserve(64);
    eval_cached_node_ = -1;

    std::vector<std::vector<UpwardBuildEdge>> upward_fwd(nodes_count);
    std::vector<std::vector<UpwardBuildEdge>> upward_bwd(nodes_count);

    int rank = 0;
    std::vector<uint8_t> up_to_date(nodes_count, 0);
    std::vector<int> pushed_level(nodes_count, 0);
    using PQItem = std::pair<double, int>;
    std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> open_leaves;
    // Start each node at 0.05 times its arc count (a value chosen from quick trials) so
    // low-degree nodes are evaluated first.
    for (int node_id = 0; node_id < nodes_count; ++node_id) {
        const double initial_val =
            static_cast<double>(active_out_[node_id].size() + active_in_[node_id].size()) * 0.05;
        open_leaves.push({initial_val, node_id});
    }

    while (!open_leaves.empty()) {
        const auto [heuristic_value, node_id] = open_leaves.top();
        open_leaves.pop();

        if (contracted[node_id]) {
            continue;
        }

        double current_heuristic = heuristic_value;
        bool evaluated_now = false;
        if (!up_to_date[node_id]) {
            eval_cached_node_ = -1;
            current_heuristic = heuristic_fn ? heuristic_fn(this, node_id) : default_heuristic(node_id);
            up_to_date[node_id] = 1;
            evaluated_now = true;
            if (!open_leaves.empty()) {
                const auto [top_val, top_id] = open_leaves.top();
                double top_est = top_val;
                // For a node that needs shortcuts, `default_heuristic` grows with the level.
                // So the build adds the level increase of a stale next node as a quick estimate.
                if (!heuristic_fn && !up_to_date[top_id]) {
                    top_est += static_cast<double>(level_[top_id] - pushed_level[top_id]);
                }
                if (current_heuristic > top_est) {
                    pushed_level[node_id] = level_[node_id];
                    open_leaves.push({current_heuristic, node_id});
                    continue;
                }
            }
        }

        // Only reuse eval_shortcuts_ when node_id was evaluated on this exact pop;
        // recomputing otherwise ensures non-adjacent mutual witnesses never drop a shortcut.
        if (!(evaluated_now && eval_cached_node_ == node_id)) {
            evaluate_shortcuts(node_id);
        }

        // Contract node_id
        ranks[node_id] = rank++;
        contracted[node_id] = 1;

        const int next_level = level_[node_id] + 1;

        upward_fwd[node_id].reserve(active_out_[node_id].size());
        for (const auto& e : active_out_[node_id]) {
            const int v = e.target;
            upward_fwd[node_id].push_back({v, e.via, e.orig_eid, e.weight});
            remove_edge_to(active_in_[v], node_id);
            if (next_level > level_[v]) {
                level_[v] = next_level;
            }
            up_to_date[v] = 0;
        }

        upward_bwd[node_id].reserve(active_in_[node_id].size());
        for (const auto& e : active_in_[node_id]) {
            const int u = e.target;
            upward_bwd[node_id].push_back({u, e.via, e.orig_eid, e.weight});
            remove_edge_to(active_out_[u], node_id);
            if (next_level > level_[u]) {
                level_[u] = next_level;
            }
            up_to_date[u] = 0;
        }

        std::vector<ActiveEdge>().swap(active_out_[node_id]);
        std::vector<ActiveEdge>().swap(active_in_[node_id]);

        for (const auto& sc : eval_shortcuts_) {
            upsert_edge(active_out_[sc.src], sc.dst, sc.via, sc.hops, -1, sc.weight);
            upsert_edge(active_in_[sc.dst], sc.src, sc.via, sc.hops, -1, sc.weight);
            up_to_date[sc.src] = 0;
            up_to_date[sc.dst] = 0;
        }
    }

    // Release preprocessing-only scratch memory before packing final SoA CSR tables.
    std::vector<std::vector<ActiveEdge>>().swap(active_out_);
    std::vector<std::vector<ActiveEdge>>().swap(active_in_);
    std::vector<uint8_t>().swap(contracted);
    std::vector<int>().swap(level_);
    std::vector<double>().swap(witness_distances_);
    std::vector<uint32_t>().swap(witness_seen_stamp_);
    std::vector<int>().swap(witness_hops_);
    std::vector<double>().swap(witness_targets_);
    std::vector<uint32_t>().swap(witness_target_stamp_);
    std::vector<uint8_t>().swap(witness_resolved_);
    std::vector<WitnessQueueItem>().swap(witness_heap_);
    std::vector<PendingShortcut>().swap(eval_shortcuts_);

    // With settled_limit below 5, the build does not remove beaten arcs. Such a small limit asks
    // for a fast build, and this removal takes time. The value 5 comes from quick trials.
    finalize_hierarchy(upward_fwd, upward_bwd, /*optimize_cache=*/true, /*prune_triangles=*/settled_limit >= 5);
}

void CHGraph::finalize_hierarchy(std::vector<std::vector<UpwardBuildEdge>>& upward_fwd,
                                 std::vector<std::vector<UpwardBuildEdge>>& upward_bwd,
                                 bool optimize_cache,
                                 bool prune_triangles) {
    const int n = nodes_count;
    int_to_node_.assign(static_cast<size_t>(n), 0);
    node_to_int_.assign(static_cast<size_t>(n), 0);

    if (n == 0) {
        fwd_offsets_.assign(1, 0);
        bwd_offsets_.assign(1, 0);
        fwd_targets_.clear();
        fwd_weights_.clear();
        bwd_targets_.clear();
        bwd_weights_.clear();
        fwd_unpack_.clear();
        bwd_unpack_.clear();
        return;
    }

    if (optimize_cache) {
        // Group upward search cones contiguously in memory while preserving the strict
        // topological upward-arc invariant node_to_int_[u] < node_to_int_[v].
        std::vector<uint8_t> is_bottom(static_cast<size_t>(n), 1);
        for (int u = 0; u < n; ++u) {
            for (const auto& e : upward_fwd[u]) {
                is_bottom[e.target] = 0;
            }
            for (const auto& e : upward_bwd[u]) {
                is_bottom[e.target] = 0;
            }
        }
        int end_pos = n;
        std::vector<uint8_t> seen(static_cast<size_t>(n), 0);
        CHMinIDQueue cq(n);
        for (int r = 0; r < n; ++r) {
            if (!is_bottom[r]) {
                continue;
            }
            const int seg_end = end_pos;
            cq.push(r, static_cast<double>(ranks[r]));
            seen[r] = 1;
            while (!cq.empty()) {
                const int x = cq.pop().id;
                int_to_node_[--end_pos] = x;
                for (const auto& e : upward_fwd[x]) {
                    if (!seen[e.target]) {
                        seen[e.target] = 1;
                        cq.push(e.target, static_cast<double>(ranks[e.target]));
                    }
                }
                for (const auto& e : upward_bwd[x]) {
                    if (!seen[e.target]) {
                        seen[e.target] = 1;
                        cq.push(e.target, static_cast<double>(ranks[e.target]));
                    }
                }
            }
            std::reverse(int_to_node_.begin() + end_pos, int_to_node_.begin() + seg_end);
        }
        for (int r = 0; r < n; ++r) {
            if (!seen[r]) {
                int_to_node_[--end_pos] = r;
            }
        }
    } else {
        for (int i = 0; i < n; ++i) {
            int_to_node_[i] = i;
        }
        if (static_cast<int>(ranks.size()) == n) {
            std::sort(int_to_node_.begin(), int_to_node_.end(), [this](int a, int b) {
                return ranks[a] != ranks[b] ? ranks[a] < ranks[b] : a < b;
            });
        }
    }

    for (int i = 0; i < n; ++i) {
        node_to_int_[int_to_node_[i]] = i;
    }

    // Pack rank-ordered SoA CSR with sorted targets per row.
    fwd_offsets_.assign(static_cast<size_t>(n + 1), 0);
    bwd_offsets_.assign(static_cast<size_t>(n + 1), 0);
    size_t total_fwd = 0;
    size_t total_bwd = 0;
    for (int i = 0; i < n; ++i) {
        total_fwd += upward_fwd[int_to_node_[i]].size();
        total_bwd += upward_bwd[int_to_node_[i]].size();
    }
    fwd_targets_.clear();
    fwd_weights_.clear();
    bwd_targets_.clear();
    bwd_weights_.clear();
    fwd_targets_.reserve(total_fwd);
    fwd_weights_.reserve(total_fwd);
    bwd_targets_.reserve(total_bwd);
    bwd_weights_.reserve(total_bwd);

    std::vector<int> fwd_mid_int;
    std::vector<int> fwd_oeid;
    std::vector<int> bwd_mid_int;
    std::vector<int> bwd_oeid;
    fwd_mid_int.reserve(total_fwd);
    fwd_oeid.reserve(total_fwd);
    bwd_mid_int.reserve(total_bwd);
    bwd_oeid.reserve(total_bwd);

    struct TmpArc {
        int head;
        int mid;
        int oeid;
        double weight;
    };
    std::vector<TmpArc> tmp_arcs;

    for (int iu = 0; iu < n; ++iu) {
        const int orig_u = int_to_node_[iu];

        fwd_offsets_[iu] = static_cast<int>(fwd_targets_.size());
        tmp_arcs.clear();
        for (const auto& e : upward_fwd[orig_u]) {
            if (e.target < 0 || e.target >= n) {
                continue;
            }
            const int mid = (e.via >= 0 && e.via < n) ? node_to_int_[e.via] : -1;
            tmp_arcs.push_back({node_to_int_[e.target], mid, e.orig_eid, e.weight});
        }
        std::sort(tmp_arcs.begin(), tmp_arcs.end(), [](const TmpArc& a, const TmpArc& b) {
            return a.head != b.head ? a.head < b.head : a.weight < b.weight;
        });
        for (size_t k = 0; k < tmp_arcs.size(); ++k) {
            if (k > 0 && tmp_arcs[k].head == tmp_arcs[k - 1].head) {
                continue;
            }
            fwd_targets_.push_back(tmp_arcs[k].head);
            fwd_weights_.push_back(tmp_arcs[k].weight);
            fwd_mid_int.push_back(tmp_arcs[k].mid);
            fwd_oeid.push_back(tmp_arcs[k].oeid);
        }

        bwd_offsets_[iu] = static_cast<int>(bwd_targets_.size());
        tmp_arcs.clear();
        for (const auto& e : upward_bwd[orig_u]) {
            if (e.target < 0 || e.target >= n) {
                continue;
            }
            const int mid = (e.via >= 0 && e.via < n) ? node_to_int_[e.via] : -1;
            tmp_arcs.push_back({node_to_int_[e.target], mid, e.orig_eid, e.weight});
        }
        std::sort(tmp_arcs.begin(), tmp_arcs.end(), [](const TmpArc& a, const TmpArc& b) {
            return a.head != b.head ? a.head < b.head : a.weight < b.weight;
        });
        for (size_t k = 0; k < tmp_arcs.size(); ++k) {
            if (k > 0 && tmp_arcs[k].head == tmp_arcs[k - 1].head) {
                continue;
            }
            bwd_targets_.push_back(tmp_arcs[k].head);
            bwd_weights_.push_back(tmp_arcs[k].weight);
            bwd_mid_int.push_back(tmp_arcs[k].mid);
            bwd_oeid.push_back(tmp_arcs[k].oeid);
        }
    }
    check_edge_count(fwd_targets_.size());
    check_edge_count(bwd_targets_.size());
    fwd_offsets_[n] = static_cast<int>(fwd_targets_.size());
    bwd_offsets_[n] = static_cast<int>(bwd_targets_.size());

    // Prune strictly dominated upward arcs missed by hop-limited witness searches.
    // An upward arc (u -> v) is strictly redundant if a 2-hop CH path u -> x -> v (either
    // upward-upward or upward-downward) is strictly shorter. Any arc referenced by a kept
    // shortcut is protected top-down so shortcut unpacking stays self-contained.
    if (prune_triangles && !fwd_targets_.empty()) {
        std::vector<uint8_t> keep_f(fwd_targets_.size(), 1);
        std::vector<uint8_t> keep_b(bwd_targets_.size(), 1);
        std::vector<int> f_arc_of(static_cast<size_t>(n), -1);
        std::vector<int> b_arc_of(static_cast<size_t>(n), -1);
        std::vector<uint32_t> f_st(static_cast<size_t>(n), 0);
        std::vector<uint32_t> b_st(static_cast<size_t>(n), 0);
        uint32_t tst = 0;

        for (int u = 0; u < n; ++u) {
            if (++tst == 0) {
                std::fill(f_st.begin(), f_st.end(), 0);
                std::fill(b_st.begin(), b_st.end(), 0);
                tst = 1;
            }
            const int f0 = fwd_offsets_[u];
            const int f1 = fwd_offsets_[u + 1];
            const int b0 = bwd_offsets_[u];
            const int b1 = bwd_offsets_[u + 1];
            for (int a = f0; a < f1; ++a) {
                f_st[fwd_targets_[a]] = tst;
                f_arc_of[fwd_targets_[a]] = a;
            }
            for (int a = b0; a < b1; ++a) {
                b_st[bwd_targets_[a]] = tst;
                b_arc_of[bwd_targets_[a]] = a;
            }

            for (int a = f0; a < f1; ++a) {
                const int x = fwd_targets_[a];
                const double ux = fwd_weights_[a];
                for (int c = fwd_offsets_[x], ce = fwd_offsets_[x + 1]; c < ce; ++c) {
                    const int v = fwd_targets_[c];
                    if (f_st[v] == tst) {
                        const int uv = f_arc_of[v];
                        if ((ux + fwd_weights_[c]) * kMaxRatioOfEqualLengths < fwd_weights_[uv]) {
                            keep_f[uv] = 0;
                        }
                    }
                }
                for (int c = bwd_offsets_[x], ce = bwd_offsets_[x + 1]; c < ce; ++c) {
                    const int y = bwd_targets_[c];
                    if (f_st[y] == tst && (fwd_weights_[f_arc_of[y]] + bwd_weights_[c]) * kMaxRatioOfEqualLengths < ux) {
                        keep_f[a] = 0;
                        break;
                    }
                }
            }

            for (int a = b0; a < b1; ++a) {
                const int x = bwd_targets_[a];
                const double xu = bwd_weights_[a];
                for (int c = bwd_offsets_[x], ce = bwd_offsets_[x + 1]; c < ce; ++c) {
                    const int v = bwd_targets_[c];
                    if (b_st[v] == tst) {
                        const int vu = b_arc_of[v];
                        if ((xu + bwd_weights_[c]) * kMaxRatioOfEqualLengths < bwd_weights_[vu]) {
                            keep_b[vu] = 0;
                        }
                    }
                }
                for (int c = fwd_offsets_[x], ce = fwd_offsets_[x + 1]; c < ce; ++c) {
                    const int y = fwd_targets_[c];
                    if (b_st[y] == tst && (bwd_weights_[b_arc_of[y]] + fwd_weights_[c]) * kMaxRatioOfEqualLengths < xu) {
                        keep_b[a] = 0;
                        break;
                    }
                }
            }
        }

        std::vector<int> f_a1(fwd_targets_.size(), -1);
        std::vector<int> f_a2(fwd_targets_.size(), -1);
        std::vector<int> b_a1(bwd_targets_.size(), -1);
        std::vector<int> b_a2(bwd_targets_.size(), -1);
        for (int u = 0; u < n; ++u) {
            for (int a = fwd_offsets_[u]; a < fwd_offsets_[u + 1]; ++a) {
                if (fwd_mid_int[a] >= 0) {
                    f_a1[a] = find_sorted_arc(bwd_offsets_, bwd_targets_, fwd_mid_int[a], u);
                    f_a2[a] = find_sorted_arc(fwd_offsets_, fwd_targets_, fwd_mid_int[a], fwd_targets_[a]);
                }
            }
            for (int a = bwd_offsets_[u]; a < bwd_offsets_[u + 1]; ++a) {
                if (bwd_mid_int[a] >= 0) {
                    b_a1[a] = find_sorted_arc(bwd_offsets_, bwd_targets_, bwd_mid_int[a], bwd_targets_[a]);
                    b_a2[a] = find_sorted_arc(fwd_offsets_, fwd_targets_, bwd_mid_int[a], u);
                }
            }
        }
        for (int u = n - 1; u >= 0; --u) {
            for (int a = fwd_offsets_[u]; a < fwd_offsets_[u + 1]; ++a) {
                if (keep_f[a] && f_a1[a] >= 0 && f_a2[a] >= 0) {
                    keep_b[f_a1[a]] = 1;
                    keep_f[f_a2[a]] = 1;
                }
            }
            for (int a = bwd_offsets_[u]; a < bwd_offsets_[u + 1]; ++a) {
                if (keep_b[a] && b_a1[a] >= 0 && b_a2[a] >= 0) {
                    keep_b[b_a1[a]] = 1;
                    keep_f[b_a2[a]] = 1;
                }
            }
        }

        std::vector<int> nf_off(static_cast<size_t>(n + 1), 0);
        std::vector<int> nf_head;
        std::vector<double> nf_w;
        std::vector<int> nf_mid;
        std::vector<int> nf_oeid;
        std::vector<int> nb_off(static_cast<size_t>(n + 1), 0);
        std::vector<int> nb_head;
        std::vector<double> nb_w;
        std::vector<int> nb_mid;
        std::vector<int> nb_oeid;
        nf_head.reserve(fwd_targets_.size());
        nf_w.reserve(fwd_weights_.size());
        nf_mid.reserve(fwd_mid_int.size());
        nf_oeid.reserve(fwd_oeid.size());
        nb_head.reserve(bwd_targets_.size());
        nb_w.reserve(bwd_weights_.size());
        nb_mid.reserve(bwd_mid_int.size());
        nb_oeid.reserve(bwd_oeid.size());

        for (int u = 0; u < n; ++u) {
            nf_off[u] = static_cast<int>(nf_head.size());
            for (int a = fwd_offsets_[u]; a < fwd_offsets_[u + 1]; ++a) {
                if (keep_f[a]) {
                    nf_head.push_back(fwd_targets_[a]);
                    nf_w.push_back(fwd_weights_[a]);
                    nf_mid.push_back(fwd_mid_int[a]);
                    nf_oeid.push_back(fwd_oeid[a]);
                }
            }
            nb_off[u] = static_cast<int>(nb_head.size());
            for (int a = bwd_offsets_[u]; a < bwd_offsets_[u + 1]; ++a) {
                if (keep_b[a]) {
                    nb_head.push_back(bwd_targets_[a]);
                    nb_w.push_back(bwd_weights_[a]);
                    nb_mid.push_back(bwd_mid_int[a]);
                    nb_oeid.push_back(bwd_oeid[a]);
                }
            }
        }
        nf_off[n] = static_cast<int>(nf_head.size());
        nb_off[n] = static_cast<int>(nb_head.size());
        fwd_offsets_.swap(nf_off);
        fwd_targets_.swap(nf_head);
        fwd_weights_.swap(nf_w);
        fwd_mid_int.swap(nf_mid);
        fwd_oeid.swap(nf_oeid);
        bwd_offsets_.swap(nb_off);
        bwd_targets_.swap(nb_head);
        bwd_weights_.swap(nb_w);
        bwd_mid_int.swap(nb_mid);
        bwd_oeid.swap(nb_oeid);
    }

    // Build packed 8-byte O(1) arc-ID unpacking tables.
    fwd_unpack_.resize(fwd_targets_.size());
    for (int u = 0; u < n; ++u) {
        for (int a = fwd_offsets_[u]; a < fwd_offsets_[u + 1]; ++a) {
            const int mid = fwd_mid_int[a];
            int a1 = -1;
            int a2 = -1;
            if (mid >= 0) {
                a1 = find_sorted_arc(bwd_offsets_, bwd_targets_, mid, u);
                a2 = find_sorted_arc(fwd_offsets_, fwd_targets_, mid, fwd_targets_[a]);
            }
            if (a1 >= 0 && a2 >= 0) {
                fwd_unpack_[a] = {a1, a2};
            } else {
                const int oe = fwd_oeid[a] >= 0 ? (-2 - fwd_oeid[a]) : -1;
                fwd_unpack_[a] = {oe, int_to_node_[fwd_targets_[a]]};
            }
        }
    }

    bwd_unpack_.resize(bwd_targets_.size());
    for (int u = 0; u < n; ++u) {
        for (int a = bwd_offsets_[u]; a < bwd_offsets_[u + 1]; ++a) {
            const int mid = bwd_mid_int[a];
            int a1 = -1;
            int a2 = -1;
            if (mid >= 0) {
                a1 = find_sorted_arc(bwd_offsets_, bwd_targets_, mid, bwd_targets_[a]);
                a2 = find_sorted_arc(fwd_offsets_, fwd_targets_, mid, u);
            }
            if (a1 >= 0 && a2 >= 0) {
                bwd_unpack_[a] = {a1, a2};
            } else {
                const int oe = bwd_oeid[a] >= 0 ? (-2 - bwd_oeid[a]) : -1;
                bwd_unpack_[a] = {oe, int_to_node_[u]};
            }
        }
    }
}

template <bool TrackPath>
std::pair<double, int> CHGraph::run_single_pair_search(int ext_s, int ext_t) const {
    const int s = node_to_int_[ext_s];
    const int t = node_to_int_[ext_t];
    if (s == t) {
        if constexpr (TrackPath) {
            const uint16_t st = next_query_stamp();
            query_fwd_stamp_[s] = st;
            query_bwd_stamp_[s] = st;
            query_fwd_pred_[s] = {-1, -1};
            query_bwd_pred_[s] = {-1, -1};
        }
        return {0.0, s};
    }

    const uint16_t st = next_query_stamp();
    auto& fq = query_fwd_queue_;
    auto& bq = query_bwd_queue_;
    fq.clear();
    bq.clear();

    double* fd = query_fwd_dist_.data();
    double* bd = query_bwd_dist_.data();
    uint16_t* fst = query_fwd_stamp_.data();
    uint16_t* bst = query_bwd_stamp_.data();
    QueryPred* fp = query_fwd_pred_.data();
    QueryPred* bp = query_bwd_pred_.data();

    fst[s] = st;
    fd[s] = 0.0;
    if constexpr (TrackPath) {
        fp[s] = {-1, -1};
    }
    fq.push(s, 0.0);

    bst[t] = st;
    bd[t] = 0.0;
    if constexpr (TrackPath) {
        bp[t] = {-1, -1};
    }
    bq.push(t, 0.0);

    return finish_bidirectional_search<TrackPath>(st, kInf, -1, 0.0, 0.0);
}

template <bool TrackPath, bool StopAtTransit>
std::pair<double, int> CHGraph::finish_bidirectional_search(uint16_t st, double best_dist, int meeting_int,
                                                            double min_orig_d, double min_dest_d,
                                                            const int* stop_at_transit) const {
    auto& fq = query_fwd_queue_;
    auto& bq = query_bwd_queue_;
    double* fd = query_fwd_dist_.data();
    double* bd = query_bwd_dist_.data();
    uint16_t* fst = query_fwd_stamp_.data();
    uint16_t* bst = query_bwd_stamp_.data();
    QueryPred* fp = query_fwd_pred_.data();
    QueryPred* bp = query_bwd_pred_.data();

    const int* fo = fwd_offsets_.data();
    const int* fh = fwd_targets_.data();
    const double* fw = fwd_weights_.data();
    const int* bo = bwd_offsets_.data();
    const int* bh = bwd_targets_.data();
    const double* bw = bwd_weights_.data();

    bool fwd_next = true;
    for (;;) {
        const bool ff = fq.empty() || fq.peek().key + min_dest_d >= best_dist;
        const bool bf = bq.empty() || bq.peek().key + min_orig_d >= best_dist;
        if (ff && bf) {
            break;
        }
        if (ff) {
            fwd_next = false;
        }
        if (bf) {
            fwd_next = true;
        }

        if (fwd_next) {
            const auto [u, cd] = fq.pop();
            if (bst[u] == st) {
                const double tot = cd + bd[u];
                if (tot < best_dist) {
                    best_dist = tot;
                    meeting_int = u;
                }
            }
            bool should_expand = true;
            if constexpr (StopAtTransit) {
                should_expand = (stop_at_transit[u] == -1);
            }
            if (should_expand) {
                bool stalled = false;
                for (int a = bo[u], end = bo[u + 1]; a < end; ++a) {
                    const int x = bh[a];
                    if (fst[x] == st && fd[x] + bw[a] <= cd && fd[x] < cd) {
                        stalled = true;
                        break;
                    }
                }
                if (!stalled) {
                    for (int a = fo[u], end = fo[u + 1]; a < end; ++a) {
                        const double nd = cd + fw[a];
                        if (nd + min_dest_d >= best_dist) {
                            continue;
                        }
                        const int v = fh[a];
                        if (fst[v] == st) {
                            if (nd < fd[v]) {
                                fd[v] = nd;
                                if (fq.contains(v)) {
                                    fq.decrease_key(v, nd);
                                } else {
                                    fq.push(v, nd);
                                }
                                if constexpr (TrackPath) {
                                    fp[v] = {u, a};
                                }
                            }
                        } else {
                            fst[v] = st;
                            fd[v] = nd;
                            fq.push(v, nd);
                            if constexpr (TrackPath) {
                                fp[v] = {u, a};
                            }
                        }
                    }
                }
            }
            fwd_next = false;
        } else {
            const auto [u, cd] = bq.pop();
            if (fst[u] == st) {
                const double tot = fd[u] + cd;
                if (tot < best_dist) {
                    best_dist = tot;
                    meeting_int = u;
                }
            }
            bool should_expand = true;
            if constexpr (StopAtTransit) {
                should_expand = (stop_at_transit[u] == -1);
            }
            if (should_expand) {
                bool stalled = false;
                for (int a = fo[u], end = fo[u + 1]; a < end; ++a) {
                    const int x = fh[a];
                    if (bst[x] == st && bd[x] + fw[a] <= cd && bd[x] < cd) {
                        stalled = true;
                        break;
                    }
                }
                if (!stalled) {
                    for (int a = bo[u], end = bo[u + 1]; a < end; ++a) {
                        const double nd = cd + bw[a];
                        if (nd + min_orig_d >= best_dist) {
                            continue;
                        }
                        const int v = bh[a];
                        if (bst[v] == st) {
                            if (nd < bd[v]) {
                                bd[v] = nd;
                                if (bq.contains(v)) {
                                    bq.decrease_key(v, nd);
                                } else {
                                    bq.push(v, nd);
                                }
                                if constexpr (TrackPath) {
                                    bp[v] = {u, a};
                                }
                            }
                        } else {
                            bst[v] = st;
                            bd[v] = nd;
                            bq.push(v, nd);
                            if constexpr (TrackPath) {
                                bp[v] = {u, a};
                            }
                        }
                    }
                }
            }
            fwd_next = true;
        }
    }

    return {best_dist, meeting_int};
}

template std::pair<double, int> CHGraph::finish_bidirectional_search<false, true>(
    uint16_t, double, int, double, double, const int*) const;
template std::pair<double, int> CHGraph::finish_bidirectional_search<true, true>(
    uint16_t, double, int, double, double, const int*) const;

template <bool TrackPath>
std::pair<double, int> CHGraph::run_bidirectional_search(
    const std::vector<std::pair<int, double>>& origin_entries,
    const std::vector<std::pair<int, double>>& dest_entries) const {
    const uint16_t st = next_query_stamp();
    auto& fq = query_fwd_queue_;
    auto& bq = query_bwd_queue_;
    fq.clear();
    bq.clear();

    double* fd = query_fwd_dist_.data();
    double* bd = query_bwd_dist_.data();
    uint16_t* fst = query_fwd_stamp_.data();
    uint16_t* bst = query_bwd_stamp_.data();
    QueryPred* fp = query_fwd_pred_.data();
    QueryPred* bp = query_bwd_pred_.data();

    double best_dist = kInf;
    int meeting_int = -1;
    double min_orig_d = kInf;
    double min_dest_d = kInf;

    for (const auto& [oid, odist] : origin_entries) {
        if (!std::isfinite(odist)) {
            continue;
        }
        if (odist < min_orig_d) {
            min_orig_d = odist;
        }
        const int s = node_to_int_[oid];
        if (fst[s] != st || odist < fd[s]) {
            fst[s] = st;
            fd[s] = odist;
            if constexpr (TrackPath) {
                fp[s] = {-1, -1};
            }
        }
    }

    for (const auto& [did, ddist] : dest_entries) {
        if (!std::isfinite(ddist)) {
            continue;
        }
        if (ddist < min_dest_d) {
            min_dest_d = ddist;
        }
        const int t = node_to_int_[did];
        if (bst[t] != st || ddist < bd[t]) {
            bst[t] = st;
            bd[t] = ddist;
            if constexpr (TrackPath) {
                bp[t] = {-1, -1};
            }
        }
        if (fst[t] == st) {
            const double tot = fd[t] + bd[t];
            if (tot < best_dist) {
                best_dist = tot;
                meeting_int = t;
            }
        }
    }

    if (!std::isfinite(min_orig_d) || !std::isfinite(min_dest_d) || min_orig_d + min_dest_d >= best_dist) {
        return {best_dist, meeting_int};
    }

    for (const auto& [oid, odist] : origin_entries) {
        if (!std::isfinite(odist)) {
            continue;
        }
        const int s = node_to_int_[oid];
        if (fd[s] + min_dest_d < best_dist && !fq.contains(s)) {
            fq.push(s, fd[s]);
        }
    }

    for (const auto& [did, ddist] : dest_entries) {
        if (!std::isfinite(ddist)) {
            continue;
        }
        const int t = node_to_int_[did];
        if (bd[t] + min_orig_d < best_dist && !bq.contains(t)) {
            bq.push(t, bd[t]);
        }
    }

    return finish_bidirectional_search<TrackPath>(st, best_dist, meeting_int, min_orig_d, min_dest_d);
}

void CHGraph::unpack_arc_nodes(int arc_id, bool is_fwd, std::vector<int>& out) const {
    auto& stack = query_unpack_stack_;
    stack.clear();
    stack.push_back({arc_id, static_cast<uint8_t>(is_fwd ? 1 : 0)});
    const UnpackArc* fwd = fwd_unpack_.data();
    const UnpackArc* bwd = bwd_unpack_.data();
    while (!stack.empty()) {
        const UnpackTask task = stack.back();
        stack.pop_back();
        const UnpackArc u = task.is_fwd ? fwd[task.arc_id] : bwd[task.arc_id];
        if (u.first < 0) {
            out.push_back(u.second);
        } else {
            stack.push_back({u.second, 1});
            stack.push_back({u.first, 0});
        }
    }
}

bool CHGraph::unpack_arc_edges(int arc_id, bool is_fwd, std::vector<int32_t>& out_edges) const {
    auto& stack = query_unpack_stack_;
    stack.clear();
    stack.push_back({arc_id, static_cast<uint8_t>(is_fwd ? 1 : 0)});
    const UnpackArc* fwd = fwd_unpack_.data();
    const UnpackArc* bwd = bwd_unpack_.data();
    while (!stack.empty()) {
        const UnpackTask task = stack.back();
        stack.pop_back();
        const UnpackArc u = task.is_fwd ? fwd[task.arc_id] : bwd[task.arc_id];
        if (u.first < 0) {
            if (u.first == -1) {
                return false;
            }
            out_edges.push_back(-2 - u.first);
        } else {
            stack.push_back({u.second, 1});
            stack.push_back({u.first, 0});
        }
    }
    return true;
}

void CHGraph::unpack_fwd_arc(int arc_id, std::vector<int>& out) const {
    const UnpackArc u = fwd_unpack_[arc_id];
    if (u.first < 0) {
        out.push_back(u.second);
        return;
    }
    unpack_arc_nodes(arc_id, true, out);
}

void CHGraph::unpack_bwd_arc(int arc_id, std::vector<int>& out) const {
    const UnpackArc u = bwd_unpack_[arc_id];
    if (u.first < 0) {
        out.push_back(u.second);
        return;
    }
    unpack_arc_nodes(arc_id, false, out);
}

bool CHGraph::unpack_fwd_arc_edges(int arc_id, std::vector<int32_t>& out_edges) const {
    const UnpackArc u = fwd_unpack_[arc_id];
    if (u.first < 0) {
        if (u.first == -1) {
            return false;
        }
        out_edges.push_back(-2 - u.first);
        return true;
    }
    return unpack_arc_edges(arc_id, true, out_edges);
}

bool CHGraph::unpack_bwd_arc_edges(int arc_id, std::vector<int32_t>& out_edges) const {
    const UnpackArc u = bwd_unpack_[arc_id];
    if (u.first < 0) {
        if (u.first == -1) {
            return false;
        }
        out_edges.push_back(-2 - u.first);
        return true;
    }
    return unpack_arc_edges(arc_id, false, out_edges);
}

std::vector<int> CHGraph::reconstruct_ch_path_from_state(int meeting_int) const {
    query_up_arcs_.clear();
    int x = meeting_int;
    while (query_fwd_pred_[x].node != -1) {
        query_up_arcs_.push_back(query_fwd_pred_[x].arc);
        x = query_fwd_pred_[x].node;
    }

    std::vector<int> path;
    path.reserve(std::max<size_t>(64, query_up_arcs_.size() * 4));
    path.push_back(int_to_node_[x]);
    for (int i = static_cast<int>(query_up_arcs_.size()) - 1; i >= 0; --i) {
        unpack_fwd_arc(query_up_arcs_[i], path);
    }

    x = meeting_int;
    while (query_bwd_pred_[x].node != -1) {
        unpack_bwd_arc(query_bwd_pred_[x].arc, path);
        x = query_bwd_pred_[x].node;
    }
    return path;
}

void CHGraph::reconstruct_ch_edges_from_state(int meeting_int,
                                              int& out_first,
                                              int& out_last,
                                              std::vector<int32_t>& out_edges,
                                              std::vector<int>& out_nodes) const {
    query_up_arcs_.clear();
    int x = meeting_int;
    while (query_fwd_pred_[x].node != -1) {
        query_up_arcs_.push_back(query_fwd_pred_[x].arc);
        x = query_fwd_pred_[x].node;
    }
    out_first = int_to_node_[x];

    out_edges.clear();
    out_nodes.clear();
    bool ok = true;
    for (int i = static_cast<int>(query_up_arcs_.size()) - 1; i >= 0; --i) {
        if (!unpack_fwd_arc_edges(query_up_arcs_[i], out_edges)) {
            ok = false;
            break;
        }
    }
    x = meeting_int;
    while (query_bwd_pred_[x].node != -1) {
        if (ok && !unpack_bwd_arc_edges(query_bwd_pred_[x].arc, out_edges)) {
            ok = false;
        }
        x = query_bwd_pred_[x].node;
    }
    out_last = int_to_node_[x];
    if (!ok) {
        out_edges.clear();
        out_nodes = reconstruct_ch_path_from_state(meeting_int);
    }
}

GraphResult CHGraph::search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool weight_only) const {
    if (nodes_count > 0 && node_to_int_.size() != static_cast<size_t>(nodes_count)) {
        throw std::runtime_error("The hierarchy is not built yet.");
    }
    if (std::holds_alternative<int>(origin_id) && std::holds_alternative<int>(destination_id)) {
        const int s = std::get<int>(origin_id);
        const int t = std::get<int>(destination_id);
        if (s < 0 || s >= nodes_count) {
            check_node_id(s, nodes_count, "Origin node");
        }
        if (t < 0 || t >= nodes_count) {
            check_node_id(t, nodes_count, "Destination node");
        }
        const auto [best_dist, meeting_int] = weight_only
            ? run_single_pair_search<false>(s, t)
            : run_single_pair_search<true>(s, t);
        if (meeting_int == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("No path found between origin and destination");
        }
        if (weight_only) {
            return {{}, best_dist};
        }
        return {reconstruct_ch_path_from_state(meeting_int), best_dist};
    }

    auto origin_entries = check_node_input(origin_id, nodes_count, "Origin");
    auto dest_entries = check_node_input(destination_id, nodes_count, "Destination");
    return search_entries(origin_entries, dest_entries, weight_only);
}

GraphResult CHGraph::search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                                    const std::vector<std::pair<int, double>>& dest_entries,
                                    bool weight_only) const {
    if (nodes_count > 0 && node_to_int_.size() != static_cast<size_t>(nodes_count)) {
        throw std::runtime_error("The hierarchy is not built yet.");
    }
    const auto [best_dist, meeting_int] = weight_only
        ? run_bidirectional_search<false>(origin_entries, dest_entries)
        : run_bidirectional_search<true>(origin_entries, dest_entries);

    if (meeting_int == -1 || !std::isfinite(best_dist)) {
        throw PathNotFoundException("No path found between origin and destination");
    }
    if (weight_only) {
        return {{}, best_dist};
    }
    return {reconstruct_ch_path_from_state(meeting_int), best_dist};
}

double CHGraph::search_entries_edges(const std::vector<std::pair<int, double>>& origin_entries,
                                     const std::vector<std::pair<int, double>>& dest_entries,
                                     bool weight_only,
                                     int& out_first,
                                     int& out_last,
                                     std::vector<int32_t>& out_edges,
                                     std::vector<int>& out_nodes) const {
    if (nodes_count > 0 && node_to_int_.size() != static_cast<size_t>(nodes_count)) {
        throw std::runtime_error("The hierarchy is not built yet.");
    }
    const auto [best_dist, meeting_int] = weight_only
        ? run_bidirectional_search<false>(origin_entries, dest_entries)
        : run_bidirectional_search<true>(origin_entries, dest_entries);

    if (meeting_int == -1 || !std::isfinite(best_dist)) {
        throw PathNotFoundException("No path found between origin and destination");
    }
    out_edges.clear();
    out_nodes.clear();
    if (weight_only) {
        out_first = -1;
        out_last = -1;
        return best_dist;
    }
    reconstruct_ch_edges_from_state(meeting_int, out_first, out_last, out_edges, out_nodes);
    return best_dist;
}
