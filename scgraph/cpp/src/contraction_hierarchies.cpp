#include "contraction_hierarchies.hpp"
#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <stdexcept>

namespace {

constexpr double kInf = std::numeric_limits<double>::infinity();
constexpr int kWitnessHopLimit = 6;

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
void upsert_edge(EdgeVec& edges, int target, int via, int hops, double weight) {
    for (auto& e : edges) {
        if (e.target == target) {
            if (weight < e.weight) {
                e.weight = weight;
                e.via = via;
                e.hops = hops;
                e.orig_eid = -1;
            }
            return;
        }
    }
    edges.push_back({target, via, hops, -1, weight});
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

CHGraph::CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
                 int settled_limit,
                 std::function<double(CHGraph*, int)> heuristic_fn,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& /*inverse_graph*/)
    : nodes_count(static_cast<int>(graph.size())),
      total_nodes_count_(static_cast<int>(graph.size())),
      settled_limit(settled_limit),
      orig_map_built_(true),
      original_graph(graph) {
    active_out_.assign(nodes_count, {});
    active_in_.assign(nodes_count, {});
    for (int u = 0; u < nodes_count; ++u) {
        active_out_[u].reserve(graph[u].size());
        for (const auto& [v, w] : graph[u]) {
            if (u == v || !std::isfinite(w)) {
                continue;
            }
            active_out_[u].push_back({v, -1, 1, -1, w});
        }
    }
    for (int u = 0; u < nodes_count; ++u) {
        for (const auto& e : active_out_[u]) {
            active_in_[e.target].push_back({u, -1, 1, -1, e.weight});
        }
    }

    preprocess(std::move(heuristic_fn), {});
}

CHGraph::CHGraph(const CsrGraph& graph,
                 int settled_limit,
                 std::function<double(CHGraph*, int)> heuristic_fn,
                 const CsrGraph* /*inverse_graph*/,
                 std::span<const uint8_t> precontracted_mask)
    : nodes_count(graph.size()),
      total_nodes_count_(graph.size()),
      settled_limit(settled_limit),
      orig_csr_(graph),
      has_orig_csr_(true) {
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
            if (u == v || !std::isfinite(w)) {
                continue;
            }
            bool dup = false;
            for (auto& ae : active_out_[u]) {
                if (ae.target == v) {
                    if (w < ae.weight) {
                        ae.weight = w;
                        ae.orig_eid = e;
                    }
                    dup = true;
                    break;
                }
            }
            if (!dup) {
                active_out_[u].push_back({v, -1, 1, e, w});
            }
        }
    }
    for (int u = 0; u < nodes_count; ++u) {
        for (const auto& e : active_out_[u]) {
            active_in_[e.target].push_back({u, -1, 1, e.orig_eid, e.weight});
        }
    }

    preprocess(std::move(heuristic_fn), precontracted_mask);
}

CHGraph::CHGraph(int nodes_count,
                 const std::vector<int>& ranks,
                 const std::vector<std::unordered_map<int, double>>& forward_graph,
                 const std::vector<std::unordered_map<int, double>>& backward_graph,
                 const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                 int settled_limit)
    : nodes_count(nodes_count),
      total_nodes_count_(nodes_count),
      ranks(ranks),
      settled_limit(settled_limit),
      maps_built_(true),
      forward_graph(forward_graph),
      backward_graph(backward_graph),
      shortcuts(shortcuts),
      orig_map_built_(true) {
    if (original_graph.has_value()) {
        this->original_graph = original_graph.value();
        total_nodes_count_ = std::max(nodes_count, static_cast<int>(this->original_graph.size()));
        if (total_nodes_count_ > nodes_count) {
            added_out_.resize(static_cast<size_t>(total_nodes_count_ - nodes_count));
            for (int u = nodes_count; u < total_nodes_count_; ++u) {
                for (const auto& [v, w] : this->original_graph[u]) {
                    added_out_[u - nodes_count].emplace_back(v, w);
                }
            }
        }
    } else {
        this->original_graph.assign(nodes_count, {});
    }
    build_csr_from_maps(this->forward_graph, this->backward_graph, this->shortcuts);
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

void CHGraph::build_csr_from_maps(const std::vector<std::unordered_map<int, double>>& fwd_map,
                                  const std::vector<std::unordered_map<int, double>>& bwd_map,
                                  const std::unordered_map<std::pair<int, int>, int, pair_hash>& sc_map) {
    std::vector<std::vector<UpwardBuildEdge>> upward_fwd(nodes_count);
    std::vector<std::vector<UpwardBuildEdge>> upward_bwd(nodes_count);
    for (int u = 0; u < nodes_count; ++u) {
        if (u < static_cast<int>(fwd_map.size())) {
            upward_fwd[u].reserve(fwd_map[u].size());
            for (const auto& [v, w] : fwd_map[u]) {
                auto it = sc_map.find({u, v});
                const int via = (it != sc_map.end()) ? it->second : -1;
                upward_fwd[u].push_back({v, via, -1, w});
            }
        }
        if (u < static_cast<int>(bwd_map.size())) {
            upward_bwd[u].reserve(bwd_map[u].size());
            for (const auto& [v, w] : bwd_map[u]) {
                // backward_graph[u] holds incoming edges v -> u
                auto it = sc_map.find({v, u});
                const int via = (it != sc_map.end()) ? it->second : -1;
                upward_bwd[u].push_back({v, via, -1, w});
            }
        }
    }
    finalize_hierarchy(upward_fwd, upward_bwd, /*optimize_cache=*/false, /*prune_triangles=*/false);
}

void CHGraph::ensure_maps_built() const {
    if (maps_built_) {
        return;
    }
    forward_graph.assign(nodes_count, {});
    backward_graph.assign(nodes_count, {});
    shortcuts.clear();
    for (int iu = 0; iu < nodes_count; ++iu) {
        const int u = int_to_node_[iu];
        for (int a = fwd_offsets_[iu]; a < fwd_offsets_[iu + 1]; ++a) {
            const int v = int_to_node_[fwd_targets_[a]];
            forward_graph[u][v] = fwd_weights_[a];
            if (fwd_unpack_[a].first >= 0) {
                const int bwd_arc = fwd_unpack_[a].first;
                const int int_mid = static_cast<int>(
                    std::upper_bound(bwd_offsets_.begin(), bwd_offsets_.end(), bwd_arc) - bwd_offsets_.begin() - 1);
                shortcuts[{u, v}] = int_to_node_[int_mid];
            }
        }
        for (int a = bwd_offsets_[iu]; a < bwd_offsets_[iu + 1]; ++a) {
            const int v = int_to_node_[bwd_targets_[a]];
            backward_graph[u][v] = bwd_weights_[a];
            if (bwd_unpack_[a].first >= 0) {
                const int bwd_arc = bwd_unpack_[a].first;
                const int int_mid = static_cast<int>(
                    std::upper_bound(bwd_offsets_.begin(), bwd_offsets_.end(), bwd_arc) - bwd_offsets_.begin() - 1);
                shortcuts[{v, u}] = int_to_node_[int_mid];
            }
        }
    }
    maps_built_ = true;
}

void CHGraph::ensure_original_graph_built() const {
    if (orig_map_built_) {
        return;
    }
    original_graph.assign(total_nodes_count_, {});
    if (has_orig_csr_) {
        const int base_n = std::min(nodes_count, orig_csr_.size());
        for (int u = 0; u < base_n; ++u) {
            for (const auto& [v, w] : orig_csr_[u]) {
                original_graph[u][v] = w;
            }
        }
    }
    for (const auto& [u, v, w] : added_base_edges_) {
        original_graph[u][v] = w;
    }
    for (size_t i = 0; i < added_out_.size(); ++i) {
        const int u = nodes_count + static_cast<int>(i);
        for (const auto& [v, w] : added_out_[i]) {
            original_graph[u][v] = w;
        }
    }
    orig_map_built_ = true;
}

uint16_t CHGraph::next_query_stamp(int min_size) const {
    if (static_cast<int>(query_fwd_stamp_.size()) < min_size) {
        query_fwd_dist_.resize(static_cast<size_t>(min_size), 0.0);
        query_bwd_dist_.resize(static_cast<size_t>(min_size), 0.0);
        query_fwd_stamp_.resize(static_cast<size_t>(min_size), 0);
        query_bwd_stamp_.resize(static_cast<size_t>(min_size), 0);
        query_fwd_pred_.resize(static_cast<size_t>(min_size));
        query_bwd_pred_.resize(static_cast<size_t>(min_size));
        query_fwd_queue_.ensure_size(min_size);
        query_bwd_queue_.ensure_size(min_size);
    }
    if (++query_stamp_ == 0) {
        std::fill(query_fwd_stamp_.begin(), query_fwd_stamp_.end(), 0);
        std::fill(query_bwd_stamp_.begin(), query_bwd_stamp_.end(), 0);
        query_stamp_ = 1;
    }
    return query_stamp_;
}

double CHGraph::get_rank(int node_id) const {
    if (node_id >= 0 && node_id < static_cast<int>(ranks.size())) {
        return ranks[node_id] == -1 ? kInf : static_cast<double>(ranks[node_id]);
    }
    return kInf;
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

    // Expand start_node (hop 1) inline so 1-hop direct witnesses resolve without touching the heap.
    size_t resolved_count = 0;
    for (const auto& edge : active_out_[start_node]) {
        const int neighbor_id = edge.target;
        if (neighbor_id == avoid_node) {
            continue;
        }
        const double nd = edge.weight;
        if (nd > max_dist) {
            continue;
        }
        witness_seen_stamp_[neighbor_id] = stamp;
        witness_distances_[neighbor_id] = nd;
        witness_hops_[neighbor_id] = 1;
        if (witness_target_stamp_[neighbor_id] == tgen &&
            !witness_resolved_[neighbor_id] &&
            nd <= witness_targets_[neighbor_id]) {
            witness_resolved_[neighbor_id] = 1;
            if (++resolved_count >= num_targets) {
                return;
            }
        }
        if (kWitnessHopLimit > 1) {
            heap4_push(heap, nd, neighbor_id);
        }
    }

    int settled_count = 1;
    while (!heap.empty() && settled_count < settled_limit) {
        const auto [current_distance, current_id] = heap4_pop(heap);
        if (current_distance > max_dist) {
            break;
        }
        if (current_distance > witness_distances_[current_id]) {
            continue;
        }
        ++settled_count;
        if (witness_target_stamp_[current_id] == tgen && !witness_resolved_[current_id]) {
            witness_resolved_[current_id] = 1;
            if (++resolved_count >= num_targets) {
                break;
            }
        }

        const int next_hops = witness_hops_[current_id] + 1;
        if (next_hops > kWitnessHopLimit) {
            continue;
        }
        for (const auto& edge : active_out_[current_id]) {
            const int neighbor_id = edge.target;
            if (neighbor_id == avoid_node) {
                continue;
            }
            const double nd = current_distance + edge.weight;
            if (nd > max_dist) {
                continue;
            }
            if (witness_seen_stamp_[neighbor_id] != stamp || nd < witness_distances_[neighbor_id]) {
                witness_seen_stamp_[neighbor_id] = stamp;
                witness_distances_[neighbor_id] = nd;
                witness_hops_[neighbor_id] = next_hops;
                if (witness_target_stamp_[neighbor_id] == tgen &&
                    !witness_resolved_[neighbor_id] &&
                    nd <= witness_targets_[neighbor_id]) {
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
            if (witness_seen_stamp_[dst] != witness_stamp_ || witness_distances_[dst] > sc_dist) {
                const int hops = in_edge.hops + out_edge.hops;
                eval_added_hops_ += hops;
                eval_shortcuts_.push_back({src, dst, node_id, hops, sc_dist});
            }
        }
    }
    return static_cast<int>(eval_shortcuts_.size());
}

double CHGraph::default_heuristic(int node_id) const {
    const int shortcuts_needed = evaluate_shortcuts(node_id);
    const int removed_arcs = 1 + static_cast<int>(active_in_[node_id].size() + active_out_[node_id].size());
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

void CHGraph::preprocess(std::function<double(CHGraph*, int)> heuristic_fn,
                         std::span<const uint8_t> precontracted_mask) {
    ranks.assign(nodes_count, -1);
    contracted.assign(nodes_count, 0);
    contracted_neighbors_.assign(nodes_count, 0);
    level_.assign(nodes_count, 0);
    contracted_count = 0;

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
    // Fast path for reduced graphs when invoked with a precontracted mask: every reduced
    // node connects only to kept boundary nodes whose boundary-to-boundary shortcuts are
    // already present, so contracting them first needs zero shortcuts and zero witness searches.
    if (!precontracted_mask.empty() && !heuristic_fn) {
        for (int u = 0; u < nodes_count; ++u) {
            if (!precontracted_mask[u]) {
                continue;
            }
            ranks[u] = rank++;
            contracted[u] = 1;
            ++contracted_count;

            upward_fwd[u].reserve(active_out_[u].size());
            for (const auto& e : active_out_[u]) {
                upward_fwd[u].push_back({e.target, e.via, e.orig_eid, e.weight});
                remove_edge_to(active_in_[e.target], u);
            }
            upward_bwd[u].reserve(active_in_[u].size());
            for (const auto& e : active_in_[u]) {
                upward_bwd[u].push_back({e.target, e.via, e.orig_eid, e.weight});
                remove_edge_to(active_out_[e.target], u);
            }
            std::vector<ActiveEdge>().swap(active_out_[u]);
            std::vector<ActiveEdge>().swap(active_in_[u]);
        }
    }

    std::vector<uint8_t> up_to_date(nodes_count, 0);
    using PQItem = std::pair<double, int>;
    std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> open_leaves;
    for (int node_id = 0; node_id < nodes_count; ++node_id) {
        if (contracted[node_id]) {
            continue;
        }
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
            if (!open_leaves.empty() && current_heuristic > open_leaves.top().first + 1e-9) {
                open_leaves.push({current_heuristic, node_id});
                continue;
            }
        }

        // Only reuse eval_shortcuts_ when node_id was evaluated on this exact pop;
        // recomputing otherwise guarantees non-adjacent mutual witnesses never drop a shortcut.
        if (!(evaluated_now && eval_cached_node_ == node_id)) {
            evaluate_shortcuts(node_id);
        }

        // Contract node_id
        ranks[node_id] = rank++;
        contracted[node_id] = 1;
        ++contracted_count;

        const int next_level = level_[node_id] + 1;

        upward_fwd[node_id].reserve(active_out_[node_id].size());
        for (const auto& e : active_out_[node_id]) {
            const int v = e.target;
            upward_fwd[node_id].push_back({v, e.via, e.orig_eid, e.weight});
            remove_edge_to(active_in_[v], node_id);
            ++contracted_neighbors_[v];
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
            ++contracted_neighbors_[u];
            if (next_level > level_[u]) {
                level_[u] = next_level;
            }
            up_to_date[u] = 0;
        }

        std::vector<ActiveEdge>().swap(active_out_[node_id]);
        std::vector<ActiveEdge>().swap(active_in_[node_id]);

        for (const auto& sc : eval_shortcuts_) {
            upsert_edge(active_out_[sc.src], sc.dst, sc.via, sc.hops, sc.weight);
            upsert_edge(active_in_[sc.dst], sc.src, sc.via, sc.hops, sc.weight);
            up_to_date[sc.src] = 0;
            up_to_date[sc.dst] = 0;
        }
    }

    // Release preprocessing-only scratch memory before building final CSR tables
    std::vector<std::vector<ActiveEdge>>().swap(active_out_);
    std::vector<std::vector<ActiveEdge>>().swap(active_in_);
    std::vector<uint8_t>().swap(contracted);
    std::vector<int>().swap(contracted_neighbors_);
    std::vector<int>().swap(level_);
    std::vector<double>().swap(witness_distances_);
    std::vector<uint32_t>().swap(witness_seen_stamp_);
    std::vector<int>().swap(witness_hops_);
    std::vector<double>().swap(witness_targets_);
    std::vector<uint32_t>().swap(witness_target_stamp_);
    std::vector<uint8_t>().swap(witness_resolved_);
    std::vector<int>().swap(witness_target_ids_);
    std::vector<WitnessQueueItem>().swap(witness_heap_);
    std::vector<PendingShortcut>().swap(eval_shortcuts_);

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
        // Fallback for any disconnected/cyclic loaded graph nodes if any remained unseen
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

    // Pack rank-ordered SoA CSR with sorted targets per row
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
            return a.head < b.head;
        });
        for (const auto& a : tmp_arcs) {
            fwd_targets_.push_back(a.head);
            fwd_weights_.push_back(a.weight);
            fwd_mid_int.push_back(a.mid);
            fwd_oeid.push_back(a.oeid);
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
            return a.head < b.head;
        });
        for (const auto& a : tmp_arcs) {
            bwd_targets_.push_back(a.head);
            bwd_weights_.push_back(a.weight);
            bwd_mid_int.push_back(a.mid);
            bwd_oeid.push_back(a.oeid);
        }
    }
    fwd_offsets_[n] = static_cast<int>(fwd_targets_.size());
    bwd_offsets_[n] = static_cast<int>(bwd_targets_.size());

    // Prune strictly dominated upward arcs missed by hop-limited contraction witness searches.
    // An upward arc (u -> v) is strictly redundant if a 2-hop CH path u -> x -> v (either
    // upward-upward or upward-downward) is strictly shorter. Any arc referenced by a kept
    // shortcut is protected top-down so the compact search graph stays self-contained.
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
                        if (ux + fwd_weights_[c] < fwd_weights_[uv] - 1e-12) {
                            keep_f[uv] = 0;
                        }
                    }
                }
                for (int c = bwd_offsets_[x], ce = bwd_offsets_[x + 1]; c < ce; ++c) {
                    const int y = bwd_targets_[c];
                    if (f_st[y] == tst && fwd_weights_[f_arc_of[y]] + bwd_weights_[c] < ux - 1e-12) {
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
                        if (xu + bwd_weights_[c] < bwd_weights_[vu] - 1e-12) {
                            keep_b[vu] = 0;
                        }
                    }
                }
                for (int c = fwd_offsets_[x], ce = fwd_offsets_[x + 1]; c < ce; ++c) {
                    const int y = fwd_targets_[c];
                    if (b_st[y] == tst && bwd_weights_[b_arc_of[y]] + fwd_weights_[c] < xu - 1e-12) {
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

    // Build packed 8-byte O(1) arc-ID unpacking tables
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
                const int oe = fwd_oeid[a] >= 0 ? (-1 - fwd_oeid[a]) : -1;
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
                const int oe = bwd_oeid[a] >= 0 ? (-1 - bwd_oeid[a]) : -1;
                bwd_unpack_[a] = {oe, int_to_node_[u]};
            }
        }
    }
}

int CHGraph::add_node(const std::unordered_map<int, double>& node_dict, bool symmetric) {
    // Every key is checked before the graph changes, so a wrong key leaves it whole
    for (const auto& [dest_id, distance] : node_dict) {
        check_node_id(dest_id, total_nodes_count_, "Destination node");
    }
    const int new_node_id = total_nodes_count_++;
    std::vector<std::pair<int, double>> edges;
    edges.reserve(node_dict.size());
    for (const auto& [dest_id, distance] : node_dict) {
        edges.emplace_back(dest_id, distance);
    }
    added_out_.push_back(std::move(edges));
    if (symmetric) {
        for (const auto& [dest_id, distance] : node_dict) {
            if (dest_id >= nodes_count) {
                added_out_[dest_id - nodes_count].emplace_back(new_node_id, distance);
            } else {
                added_base_edges_.emplace_back(dest_id, new_node_id, distance);
            }
        }
    }
    if (orig_map_built_) {
        original_graph.push_back(node_dict);
        if (symmetric) {
            for (const auto& [dest_id, distance] : node_dict) {
                original_graph[dest_id][new_node_id] = distance;
            }
        }
    }
    return new_node_id;
}

template <bool TrackPath>
std::pair<double, int> CHGraph::run_single_pair_search(int ext_s, int ext_t) const {
    const int s = node_to_int_[ext_s];
    const int t = node_to_int_[ext_t];
    if (s == t) {
        if constexpr (TrackPath) {
            const uint16_t st = next_query_stamp(nodes_count);
            query_fwd_stamp_[s] = st;
            query_bwd_stamp_[s] = st;
            query_fwd_pred_[s] = {-1, -1};
            query_bwd_pred_[s] = {-1, -1};
        }
        return {0.0, s};
    }

    const uint16_t st = next_query_stamp(nodes_count);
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

    double best_dist = kInf;
    int meeting_int = -1;

    const int* fo = fwd_offsets_.data();
    const int* fh = fwd_targets_.data();
    const double* fw = fwd_weights_.data();
    const int* bo = bwd_offsets_.data();
    const int* bh = bwd_targets_.data();
    const double* bw = bwd_weights_.data();

    bool fwd_next = true;
    for (;;) {
        const bool ff = fq.empty() || fq.peek().key >= best_dist;
        const bool bf = bq.empty() || bq.peek().key >= best_dist;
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
                    if (nd >= best_dist) {
                        continue;
                    }
                    const int v = fh[a];
                    if (fst[v] == st) {
                        if (nd < fd[v]) {
                            fd[v] = nd;
                            fq.decrease_key(v, nd);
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
                    if (nd >= best_dist) {
                        continue;
                    }
                    const int v = bh[a];
                    if (bst[v] == st) {
                        if (nd < bd[v]) {
                            bd[v] = nd;
                            bq.decrease_key(v, nd);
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
            fwd_next = true;
        }
    }

    return {best_dist, meeting_int};
}

template <bool TrackPath, bool HasAddedNodes>
std::pair<double, int> CHGraph::run_bidirectional_search(
    const std::vector<std::pair<int, double>>& origin_entries,
    const std::vector<std::pair<int, double>>& dest_entries) const {
    const uint16_t st = next_query_stamp(total_nodes_count_);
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

    for (const auto& [oid, odist] : origin_entries) {
        const int s = HasAddedNodes ? ext_to_int(oid) : node_to_int_[oid];
        if (fst[s] != st) {
            fst[s] = st;
            fd[s] = odist;
            if constexpr (TrackPath) {
                fp[s] = {-1, -1};
            }
            fq.push(s, odist);
        } else if (odist < fd[s]) {
            fd[s] = odist;
            fq.decrease_key(s, odist);
        }
    }

    for (const auto& [did, ddist] : dest_entries) {
        const int t = HasAddedNodes ? ext_to_int(did) : node_to_int_[did];
        if (bst[t] != st) {
            bst[t] = st;
            bd[t] = ddist;
            if constexpr (TrackPath) {
                bp[t] = {-1, -1};
            }
            bq.push(t, ddist);
        } else if (ddist < bd[t]) {
            bd[t] = ddist;
            bq.decrease_key(t, ddist);
        }
        if (fst[t] == st) {
            const double tot = fd[t] + ddist;
            if (tot < best_dist) {
                best_dist = tot;
                meeting_int = t;
            }
        }
    }

    const int* fo = fwd_offsets_.data();
    const int* fh = fwd_targets_.data();
    const double* fw = fwd_weights_.data();
    const int* bo = bwd_offsets_.data();
    const int* bh = bwd_targets_.data();
    const double* bw = bwd_weights_.data();

    bool fwd_next = true;
    for (;;) {
        const bool ff = fq.empty() || fq.peek().key >= best_dist;
        const bool bf = bq.empty() || bq.peek().key >= best_dist;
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
            if (!HasAddedNodes || u < nodes_count) {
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
                        if (nd >= best_dist) {
                            continue;
                        }
                        const int v = fh[a];
                        if (fst[v] == st) {
                            if (nd < fd[v]) {
                                fd[v] = nd;
                                fq.decrease_key(v, nd);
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
            } else {
                for (const auto& [ext_v, w] : added_out_[u - nodes_count]) {
                    const double nd = cd + w;
                    if (nd >= best_dist) {
                        continue;
                    }
                    const int v = ext_to_int(ext_v);
                    if (fst[v] == st) {
                        if (nd < fd[v]) {
                            fd[v] = nd;
                            if (fq.contains(v)) {
                                fq.decrease_key(v, nd);
                            } else {
                                fq.push(v, nd);
                            }
                            if constexpr (TrackPath) {
                                fp[v] = {u, -1};
                            }
                        }
                    } else {
                        fst[v] = st;
                        fd[v] = nd;
                        fq.push(v, nd);
                        if constexpr (TrackPath) {
                            fp[v] = {u, -1};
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
            if (!HasAddedNodes || u < nodes_count) {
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
                        if (nd >= best_dist) {
                            continue;
                        }
                        const int v = bh[a];
                        if (bst[v] == st) {
                            if (nd < bd[v]) {
                                bd[v] = nd;
                                bq.decrease_key(v, nd);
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
            } else {
                for (const auto& [ext_v, w] : added_out_[u - nodes_count]) {
                    const double nd = cd + w;
                    if (nd >= best_dist) {
                        continue;
                    }
                    const int v = ext_to_int(ext_v);
                    if (bst[v] == st) {
                        if (nd < bd[v]) {
                            bd[v] = nd;
                            if (bq.contains(v)) {
                                bq.decrease_key(v, nd);
                            } else {
                                bq.push(v, nd);
                            }
                            if constexpr (TrackPath) {
                                bp[v] = {u, -1};
                            }
                        }
                    } else {
                        bst[v] = st;
                        bd[v] = nd;
                        bq.push(v, nd);
                        if constexpr (TrackPath) {
                            bp[v] = {u, -1};
                        }
                    }
                }
            }
            fwd_next = true;
        }
    }

    return {best_dist, meeting_int};
}

void CHGraph::unpack_fwd_arc(int arc_id, std::vector<int>& out) const {
    const UnpackArc u = fwd_unpack_[arc_id];
    if (u.first < 0) {
        out.push_back(u.second);
    } else {
        unpack_bwd_arc(u.first, out);
        unpack_fwd_arc(u.second, out);
    }
}

void CHGraph::unpack_bwd_arc(int arc_id, std::vector<int>& out) const {
    const UnpackArc u = bwd_unpack_[arc_id];
    if (u.first < 0) {
        out.push_back(u.second);
    } else {
        unpack_bwd_arc(u.first, out);
        unpack_fwd_arc(u.second, out);
    }
}

void CHGraph::unpack_fwd_arc_expanded(int arc_id, const CoreExpansionContext& ctx, std::vector<int>& out) const {
    const UnpackArc u = fwd_unpack_[arc_id];
    if (u.first < 0) {
        const int core_eid = -1 - u.first;
        const int32_t hb = ctx.core_hidden_offsets[core_eid];
        const int32_t he = ctx.core_hidden_offsets[core_eid + 1];
        if (hb < he) {
            out.insert(out.end(), ctx.core_hidden_nodes + hb, ctx.core_hidden_nodes + he);
        }
        out.push_back(ctx.core_to_orig[u.second]);
    } else {
        unpack_bwd_arc_expanded(u.first, ctx, out);
        unpack_fwd_arc_expanded(u.second, ctx, out);
    }
}

void CHGraph::unpack_bwd_arc_expanded(int arc_id, const CoreExpansionContext& ctx, std::vector<int>& out) const {
    const UnpackArc u = bwd_unpack_[arc_id];
    if (u.first < 0) {
        const int core_eid = -1 - u.first;
        const int32_t hb = ctx.core_hidden_offsets[core_eid];
        const int32_t he = ctx.core_hidden_offsets[core_eid + 1];
        if (hb < he) {
            out.insert(out.end(), ctx.core_hidden_nodes + hb, ctx.core_hidden_nodes + he);
        }
        out.push_back(ctx.core_to_orig[u.second]);
    } else {
        unpack_bwd_arc_expanded(u.first, ctx, out);
        unpack_fwd_arc_expanded(u.second, ctx, out);
    }
}

std::vector<int> CHGraph::reconstruct_ch_path_from_state(int meeting_int) const {
    query_up_arcs_.clear();
    int x = meeting_int;
    while (query_fwd_pred_[x].node != -1) {
        // Store arc id (>= 0) for CH base/shortcut arcs, or encoded target (-1 - ext_id) for added-node hops.
        const int arc = query_fwd_pred_[x].arc;
        query_up_arcs_.push_back(arc >= 0 ? arc : (-1 - int_to_ext(x)));
        x = query_fwd_pred_[x].node;
    }

    std::vector<int> path;
    path.reserve(std::max<size_t>(64, query_up_arcs_.size() * 4));
    path.push_back(int_to_ext(x));
    for (int i = static_cast<int>(query_up_arcs_.size()) - 1; i >= 0; --i) {
        const int entry = query_up_arcs_[i];
        if (entry >= 0) {
            unpack_fwd_arc(entry, path);
        } else {
            path.push_back(-1 - entry);
        }
    }

    x = meeting_int;
    while (query_bwd_pred_[x].node != -1) {
        const int arc = query_bwd_pred_[x].arc;
        const int next_x = query_bwd_pred_[x].node;
        if (arc >= 0) {
            unpack_bwd_arc(arc, path);
        } else {
            path.push_back(int_to_ext(next_x));
        }
        x = next_x;
    }
    return path;
}

std::vector<int> CHGraph::reconstruct_core_expanded_path(int meeting_int,
                                                         const CoreExpansionContext& ctx,
                                                         int& out_first_core,
                                                         int& out_last_core) const {
    query_up_arcs_.clear();
    int x = meeting_int;
    while (query_fwd_pred_[x].node != -1) {
        query_up_arcs_.push_back(query_fwd_pred_[x].arc);
        x = query_fwd_pred_[x].node;
    }
    out_first_core = int_to_node_[x];

    std::vector<int> path;
    path.reserve(std::max<size_t>(128, query_up_arcs_.size() * 8));

    if (ctx.orig_source_node >= 0) {
        path.push_back(ctx.orig_source_node);
        int32_t win_orig_edge = -1;
        for (int i = 0; i < ctx.orig_entry_count; ++i) {
            if (ctx.orig_entry_core_ids[i] == out_first_core) {
                win_orig_edge = ctx.orig_entry_edge_ids[i];
                break;
            }
        }
        if (win_orig_edge != -1 && ctx.orig_reduced_graph != nullptr) {
            append_hidden_nodes(*ctx.orig_reduced_graph, win_orig_edge, path);
        }
    }
    path.push_back(ctx.core_to_orig[out_first_core]);

    for (int i = static_cast<int>(query_up_arcs_.size()) - 1; i >= 0; --i) {
        unpack_fwd_arc_expanded(query_up_arcs_[i], ctx, path);
    }

    x = meeting_int;
    while (query_bwd_pred_[x].node != -1) {
        unpack_bwd_arc_expanded(query_bwd_pred_[x].arc, ctx, path);
        x = query_bwd_pred_[x].node;
    }
    out_last_core = int_to_node_[x];
    return path;
}

GraphResult CHGraph::search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) const {
    if (total_nodes_count_ == nodes_count &&
        std::holds_alternative<int>(origin_id) &&
        std::holds_alternative<int>(destination_id)) {
        const int s = std::get<int>(origin_id);
        const int t = std::get<int>(destination_id);
        if (s < 0 || s >= total_nodes_count_) {
            check_node_id(s, total_nodes_count_, "Origin node");
        }
        if (t < 0 || t >= total_nodes_count_) {
            check_node_id(t, total_nodes_count_, "Destination node");
        }
        const auto [best_dist, meeting_int] = length_only
            ? run_single_pair_search<false>(s, t)
            : run_single_pair_search<true>(s, t);
        if (meeting_int == -1 || !std::isfinite(best_dist)) {
            throw PathNotFoundException("No path found between origin and destination");
        }
        if (length_only) {
            return {{}, best_dist};
        }
        return {reconstruct_ch_path_from_state(meeting_int), best_dist};
    }

    auto origin_entries = check_node_input(origin_id, total_nodes_count_, "Origin");
    auto dest_entries = check_node_input(destination_id, total_nodes_count_, "Destination");
    return search_entries(origin_entries, dest_entries, length_only);
}

GraphResult CHGraph::search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                                    const std::vector<std::pair<int, double>>& dest_entries,
                                    bool length_only) const {
    std::pair<double, int> res;
    if (total_nodes_count_ == nodes_count) {
        res = length_only
            ? run_bidirectional_search<false, false>(origin_entries, dest_entries)
            : run_bidirectional_search<true, false>(origin_entries, dest_entries);
    } else {
        res = length_only
            ? run_bidirectional_search<false, true>(origin_entries, dest_entries)
            : run_bidirectional_search<true, true>(origin_entries, dest_entries);
    }

    if (res.second == -1 || !std::isfinite(res.first)) {
        throw PathNotFoundException("No path found between origin and destination");
    }
    if (length_only) {
        return {{}, res.first};
    }
    return {reconstruct_ch_path_from_state(res.second), res.first};
}

GraphResult CHGraph::search_entries_core_expanded(const std::vector<std::pair<int, double>>& origin_entries,
                                                  const std::vector<std::pair<int, double>>& dest_entries,
                                                  bool length_only,
                                                  const CoreExpansionContext& ctx,
                                                  int& out_first_core,
                                                  int& out_last_core) const {
    const auto res = length_only
        ? run_bidirectional_search<false, false>(origin_entries, dest_entries)
        : run_bidirectional_search<true, false>(origin_entries, dest_entries);

    if (res.second == -1 || !std::isfinite(res.first)) {
        throw PathNotFoundException("No path found between origin and destination");
    }
    if (length_only) {
        out_first_core = -1;
        out_last_core = -1;
        return {{}, res.first};
    }
    return {reconstruct_core_expanded_path(res.second, ctx, out_first_core, out_last_core), res.first};
}
