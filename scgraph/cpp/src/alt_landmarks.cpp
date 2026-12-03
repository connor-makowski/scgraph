#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <stdexcept>
#include <tuple>
#include <unordered_map>
#include "alt_landmarks.hpp"

namespace {

constexpr double kInf = std::numeric_limits<double>::infinity();

struct AltNodeState {
    double dist = kInf;
    int pred = -1;
    uint32_t stamp = 0;
};

struct AltQueueItem {
    double key;
    double dist;
    int node_id;
    bool operator>(const AltQueueItem& other) const { return key > other.key; }
};

thread_local std::vector<AltNodeState> tl_alt_fwd_state;
thread_local std::vector<AltNodeState> tl_alt_bwd_state;
thread_local uint32_t tl_alt_stamp = 1;
thread_local std::vector<AltQueueItem> tl_alt_fwd_open;
thread_local std::vector<AltQueueItem> tl_alt_bwd_open;
thread_local std::vector<double> tl_t_from;
thread_local std::vector<double> tl_t_to;
thread_local std::vector<double> tl_s_from;
thread_local std::vector<double> tl_s_to;
thread_local std::vector<std::pair<double, int>> tl_lm_scores;

// Allocates a fresh (open_stamp, closed_stamp) pair with closed_stamp = open_stamp + 1.
// Resets both state buffers on wrap-around so stale stamps never collide.
std::pair<uint32_t, uint32_t> next_alt_stamps() {
    if (tl_alt_stamp >= std::numeric_limits<uint32_t>::max() - 2) {
        std::fill(tl_alt_fwd_state.begin(), tl_alt_fwd_state.end(), AltNodeState{});
        std::fill(tl_alt_bwd_state.begin(), tl_alt_bwd_state.end(), AltNodeState{});
        tl_alt_stamp = 1;
    }
    const uint32_t open_stamp = tl_alt_stamp;
    const uint32_t closed_stamp = open_stamp + 1;
    tl_alt_stamp += 2;
    return {open_stamp, closed_stamp};
}

// Finds the tracked node with the smallest entry/exit offset, or -1 if none is tracked.
int find_representative_node(const std::vector<std::pair<int, double>>& entries,
                             const std::vector<int32_t>& node_to_table_id) {
    int best_node = -1;
    double best_dist = kInf;
    for (const auto& [nid, d] : entries) {
        if (node_to_table_id[nid] >= 0 && d < best_dist) {
            best_dist = d;
            best_node = nid;
        }
    }
    return best_node;
}

// Checks whether every edge weight in `g` is non-negative and not NaN.
void check_non_negative_weights(const CsrGraph& g) {
    for (const double weight : g.all_weights()) {
        if (!(weight >= 0.0)) {
            throw std::invalid_argument("ALT landmarks require non-negative edge weights");
        }
    }
}

// Checks whether `g` and `inv_g` have identical kept-node edges and weights.
// Uses a sorted-row lookup when a row is sorted, or linear scan for tiny rows.
bool is_kept_graph_symmetric(const CsrGraph& g, const CsrGraph& inv_g, std::span<const uint8_t> node_is_reduced) {
    const int n = g.size();
    const bool has_reduction = !node_is_reduced.empty();
    const auto is_kept = [&](int u) { return !has_reduction || !node_is_reduced[u]; };
    for (int u = 0; u < n; ++u) {
        if (!is_kept(u)) {
            continue;
        }
        const Row fwd_row = g[u];
        const Row inv_row = inv_g[u];
        if (fwd_row.size() != inv_row.size()) {
            return false;
        }
        // Build minimum weight per destination for both rows (handles parallel edges
        // in multi-metric reductions and arbitrary edge order in unreduced graphs)
        if (fwd_row.size() <= 16) {
            for (const auto& [v, w] : fwd_row) {
                bool matched = false;
                for (const auto& [iv, iw] : inv_row) {
                    if (iv == v && iw == w) {
                        matched = true;
                        break;
                    }
                }
                if (!matched) {
                    return false;
                }
            }
        } else {
            std::unordered_map<int, double> fwd_map;
            fwd_map.reserve(fwd_row.size());
            for (const auto& [v, w] : fwd_row) {
                auto [it, inserted] = fwd_map.emplace(v, w);
                if (!inserted && w < it->second) {
                    it->second = w;
                }
            }
            std::unordered_map<int, double> inv_map;
            inv_map.reserve(inv_row.size());
            for (const auto& [v, w] : inv_row) {
                auto [it, inserted] = inv_map.emplace(v, w);
                if (!inserted && w < it->second) {
                    it->second = w;
                }
            }
            if (fwd_map != inv_map) {
                return false;
            }
        }
    }
    return true;
}

// Runs Dijkstra from `source` on `g` and writes distances into `dist` (resized to g.size()).
void run_dijkstra_distances(const CsrGraph& g, int source, std::vector<double>& dist) {
    const int n = g.size();
    dist.assign(static_cast<size_t>(n), kInf);
    dist[source] = 0.0;
    using Item = std::pair<double, int>;
    std::priority_queue<Item, std::vector<Item>, std::greater<>> pq;
    pq.emplace(0.0, source);
    while (!pq.empty()) {
        const auto [d, u] = pq.top();
        pq.pop();
        if (d > dist[u]) {
            continue;
        }
        for (const auto& [v, w] : g[u]) {
            const double nd = d + w;
            if (nd < dist[v]) {
                dist[v] = nd;
                pq.emplace(nd, v);
            }
        }
    }
}

std::vector<int> reconstruct_forward_path(int end_node, const AltNodeState* state) {
    std::vector<int> path;
    for (int cur = end_node; cur != -1; cur = state[cur].pred) {
        path.push_back(cur);
    }
    std::reverse(path.begin(), path.end());
    return path;
}

}  // namespace

std::shared_ptr<AltLandmarks> AltLandmarks::build(const CsrGraph& search_graph,
                                                  const CsrGraph& search_inverse_graph,
                                                  std::span<const uint8_t> node_is_reduced,
                                                  int num_landmarks) {
    if (num_landmarks < 1) {
        throw std::invalid_argument("num_landmarks must be 1 or more, not " + std::to_string(num_landmarks));
    }
    check_non_negative_weights(search_graph);

    auto result = std::make_shared<AltLandmarks>();
    const int n = search_graph.size();
    const bool has_reduction = !node_is_reduced.empty();
    const auto is_kept = [&](int u) { return !has_reduction || !node_is_reduced[u]; };

    result->node_to_table_id_.assign(static_cast<size_t>(n), -1);
    std::vector<int> kept_nodes;
    kept_nodes.reserve(static_cast<size_t>(n));
    for (int u = 0; u < n; ++u) {
        if (is_kept(u)) {
            result->node_to_table_id_[u] = static_cast<int32_t>(kept_nodes.size());
            kept_nodes.push_back(u);
        }
    }
    const int kept_count = static_cast<int>(kept_nodes.size());
    result->table_size_ = kept_count;
    if (kept_count == 0) {
        result->num_landmarks_ = 0;
        result->is_symmetric_ = true;
        return result;
    }

    result->is_symmetric_ = is_kept_graph_symmetric(search_graph, search_inverse_graph, node_is_reduced);

    // Find weakly connected components of kept nodes in ascending node id order
    std::vector<uint8_t> visited(static_cast<size_t>(n), 0);
    std::vector<std::vector<int>> components;
    std::vector<int> stack;
    for (const int start : kept_nodes) {
        if (visited[start]) {
            continue;
        }
        std::vector<int> comp;
        visited[start] = 1;
        stack.push_back(start);
        while (!stack.empty()) {
            const int u = stack.back();
            stack.pop_back();
            comp.push_back(u);
            for (const auto& [v, _] : search_graph[u]) {
                if (is_kept(v) && !visited[v]) {
                    visited[v] = 1;
                    stack.push_back(v);
                }
            }
            for (const auto& [v, _] : search_inverse_graph[u]) {
                if (is_kept(v) && !visited[v]) {
                    visited[v] = 1;
                    stack.push_back(v);
                }
            }
        }
        std::sort(comp.begin(), comp.end());
        components.push_back(std::move(comp));
    }

    // Sort components by (-size, first_node_id)
    std::sort(components.begin(), components.end(), [](const std::vector<int>& a, const std::vector<int>& b) {
        if (a.size() != b.size()) {
            return a.size() > b.size();
        }
        return a.front() < b.front();
    });

    // Allocate total = min(num_landmarks, kept_count) landmarks across components by
    // largest remainder so every major component gets proportional coverage.
    const int total_landmarks = std::min(num_landmarks, kept_count);
    const size_t num_comps = components.size();
    std::vector<int> alloc(num_comps, 0);
    std::vector<double> remainders(num_comps, 0.0);
    int assigned = 0;
    for (size_t i = 0; i < num_comps; ++i) {
        const double exact =
            static_cast<double>(total_landmarks) * static_cast<double>(components[i].size()) / kept_count;
        alloc[i] = std::min(static_cast<int>(components[i].size()), static_cast<int>(std::floor(exact)));
        remainders[i] = exact - alloc[i];
        assigned += alloc[i];
    }
    std::vector<size_t> comp_order(num_comps);
    for (size_t i = 0; i < num_comps; ++i) {
        comp_order[i] = i;
    }
    std::sort(comp_order.begin(), comp_order.end(), [&](size_t a, size_t b) {
        if (remainders[a] != remainders[b]) {
            return remainders[a] > remainders[b];
        }
        if (components[a].size() != components[b].size()) {
            return components[a].size() > components[b].size();
        }
        return components[a].front() < components[b].front();
    });
    for (const size_t idx : comp_order) {
        if (assigned >= total_landmarks) {
            break;
        }
        if (alloc[idx] < static_cast<int>(components[idx].size())) {
            ++alloc[idx];
            ++assigned;
        }
    }

    result->num_landmarks_ = total_landmarks;
    result->landmark_ids_.reserve(static_cast<size_t>(total_landmarks));
    const size_t table_entries = static_cast<size_t>(kept_count) * static_cast<size_t>(total_landmarks);
    result->dist_from_.assign(table_entries, kInf);
    if (!result->is_symmetric_) {
        result->dist_to_.assign(table_entries, kInf);
    }

    std::vector<double> d_from;
    std::vector<double> d_to;
    std::vector<double> min_dist(static_cast<size_t>(n), kInf);
    std::vector<uint8_t> is_chosen(static_cast<size_t>(n), 0);
    int l_idx = 0;

    for (size_t c_idx = 0; c_idx < num_comps; ++c_idx) {
        const int count = alloc[c_idx];
        if (count == 0) {
            continue;
        }
        const std::vector<int>& comp = components[c_idx];

        // Pick first landmark in this component: farthest reachable from comp[0]
        const int seed = comp.front();
        run_dijkstra_distances(search_graph, seed, d_from);
        int first_l = seed;
        double best_d = -1.0;
        for (const int u : comp) {
            if (std::isfinite(d_from[u]) && d_from[u] > best_d) {
                best_d = d_from[u];
                first_l = u;
            }
        }
        if (first_l == seed && comp.size() > 1 && !result->is_symmetric_) {
            run_dijkstra_distances(search_inverse_graph, seed, d_to);
            best_d = -1.0;
            for (const int u : comp) {
                if (std::isfinite(d_to[u]) && d_to[u] > best_d) {
                    best_d = d_to[u];
                    first_l = u;
                }
            }
        }

        int current_l = first_l;
        for (int k = 0; k < count; ++k) {
            is_chosen[current_l] = 1;
            result->landmark_ids_.push_back(current_l);
            run_dijkstra_distances(search_graph, current_l, d_from);
            for (const int u : comp) {
                const int32_t tid = result->node_to_table_id_[u];
                const double df = d_from[u];
                result->dist_from_[static_cast<size_t>(tid) * total_landmarks + l_idx] = df;
                if (df < min_dist[u]) {
                    min_dist[u] = df;
                }
            }
            if (!result->is_symmetric_) {
                run_dijkstra_distances(search_inverse_graph, current_l, d_to);
                for (const int u : comp) {
                    const int32_t tid = result->node_to_table_id_[u];
                    const double dt = d_to[u];
                    result->dist_to_[static_cast<size_t>(tid) * total_landmarks + l_idx] = dt;
                    if (dt < min_dist[u]) {
                        min_dist[u] = dt;
                    }
                }
            }
            ++l_idx;

            if (k + 1 < count) {
                int next_l = -1;
                double max_min_d = -1.0;
                for (const int u : comp) {
                    if (is_chosen[u]) {
                        continue;
                    }
                    if (std::isfinite(min_dist[u]) && min_dist[u] > max_min_d) {
                        max_min_d = min_dist[u];
                        next_l = u;
                    }
                }
                if (next_l == -1) {
                    for (const int u : comp) {
                        if (!is_chosen[u]) {
                            next_l = u;
                            break;
                        }
                    }
                }
                current_l = next_l;
            }
        }
    }

    return result;
}

AltLandmarks::TargetBounds AltLandmarks::build_target_bounds(
    const std::vector<std::pair<int, double>>& dest_entries) const {
    TargetBounds bounds;
    const int k = num_landmarks_;
    double min_exit = 0.0;
    bool has_untracked = false;
    tl_t_from.assign(static_cast<size_t>(k), kInf);
    tl_t_to.assign(static_cast<size_t>(k), -kInf);
    for (const auto& [did, ddist] : dest_entries) {
        if (ddist < min_exit) {
            min_exit = ddist;
        }
        const int32_t tid = node_to_table_id_[did];
        if (tid < 0) {
            has_untracked = true;
            continue;
        }
        if (has_untracked) {
            continue;
        }
        const double* row_from = dist_from_.data() + static_cast<size_t>(tid) * k;
        const double* row_to = is_symmetric_ ? row_from : (dist_to_.data() + static_cast<size_t>(tid) * k);
        for (int l = 0; l < k; ++l) {
            const double df = row_from[l];
            if (std::isfinite(df)) {
                const double cand = df + ddist;
                if (cand < tl_t_from[l]) {
                    tl_t_from[l] = cand;
                }
            }
            const double dt = row_to[l];
            if (!std::isfinite(dt)) {
                // Any destination that cannot reach L disables the to_l max bound for L
                tl_t_to[l] = kInf;
            } else {
                const double cand = dt - ddist;
                if (cand > tl_t_to[l]) {
                    tl_t_to[l] = cand;
                }
            }
        }
    }
    bounds.floor_val = min_exit;
    if (has_untracked || k == 0) {
        return bounds;
    }
    bounds.from_l = tl_t_from.data();
    bounds.to_l = tl_t_to.data();
    bounds.has_bounds = true;
    return bounds;
}

AltLandmarks::ActiveBiBounds AltLandmarks::build_active_bi_bounds(
    const std::vector<std::pair<int, double>>& origin_entries,
    const std::vector<std::pair<int, double>>& dest_entries) const {
    ActiveBiBounds active;
    const int k = num_landmarks_;
    double min_exit = 0.0;
    bool target_untracked = false;
    tl_t_from.assign(static_cast<size_t>(k), kInf);
    tl_t_to.assign(static_cast<size_t>(k), -kInf);
    for (const auto& [did, ddist] : dest_entries) {
        if (ddist < min_exit) {
            min_exit = ddist;
        }
        const int32_t tid = node_to_table_id_[did];
        if (tid < 0) {
            target_untracked = true;
            continue;
        }
        if (target_untracked) {
            continue;
        }
        const double* row_from = dist_from_.data() + static_cast<size_t>(tid) * k;
        const double* row_to = is_symmetric_ ? row_from : (dist_to_.data() + static_cast<size_t>(tid) * k);
        for (int l = 0; l < k; ++l) {
            const double df = row_from[l];
            if (std::isfinite(df)) {
                const double cand = df + ddist;
                if (cand < tl_t_from[l]) {
                    tl_t_from[l] = cand;
                }
            }
            const double dt = row_to[l];
            if (!std::isfinite(dt)) {
                tl_t_to[l] = kInf;
            } else {
                const double cand = dt - ddist;
                if (cand > tl_t_to[l]) {
                    tl_t_to[l] = cand;
                }
            }
        }
    }
    if (target_untracked) {
        tl_t_from.assign(static_cast<size_t>(k), kInf);
        tl_t_to.assign(static_cast<size_t>(k), kInf);
    }

    double min_start = 0.0;
    bool source_untracked = false;
    tl_s_from.assign(static_cast<size_t>(k), -kInf);
    tl_s_to.assign(static_cast<size_t>(k), kInf);
    for (const auto& [oid, odist] : origin_entries) {
        if (odist < min_start) {
            min_start = odist;
        }
        const int32_t tid = node_to_table_id_[oid];
        if (tid < 0) {
            source_untracked = true;
            continue;
        }
        if (source_untracked) {
            continue;
        }
        const double* row_from = dist_from_.data() + static_cast<size_t>(tid) * k;
        const double* row_to = is_symmetric_ ? row_from : (dist_to_.data() + static_cast<size_t>(tid) * k);
        for (int l = 0; l < k; ++l) {
            const double df = row_from[l];
            if (!std::isfinite(df)) {
                tl_s_from[l] = kInf;
            } else {
                const double cand = df - odist;
                if (cand > tl_s_from[l]) {
                    tl_s_from[l] = cand;
                }
            }
            const double dt = row_to[l];
            if (std::isfinite(dt)) {
                const double cand = odist + dt;
                if (cand < tl_s_to[l]) {
                    tl_s_to[l] = cand;
                }
            }
        }
    }
    if (source_untracked) {
        tl_s_from.assign(static_cast<size_t>(k), kInf);
        tl_s_to.assign(static_cast<size_t>(k), kInf);
    }

    active.target_floor = min_exit;
    active.source_floor = min_start;
    if ((target_untracked && source_untracked) || k == 0) {
        return active;
    }

    const int rep_o = find_representative_node(origin_entries, node_to_table_id_);
    const int rep_d = find_representative_node(dest_entries, node_to_table_id_);
    const double* o_from = nullptr;
    const double* o_to = nullptr;
    if (rep_o >= 0) {
        const int32_t otid = node_to_table_id_[rep_o];
        o_from = dist_from_.data() + static_cast<size_t>(otid) * k;
        o_to = is_symmetric_ ? o_from : (dist_to_.data() + static_cast<size_t>(otid) * k);
    }
    const double* d_from = nullptr;
    const double* d_to = nullptr;
    if (rep_d >= 0) {
        const int32_t dtid = node_to_table_id_[rep_d];
        d_from = dist_from_.data() + static_cast<size_t>(dtid) * k;
        d_to = is_symmetric_ ? d_from : (dist_to_.data() + static_cast<size_t>(dtid) * k);
    }

    tl_lm_scores.clear();
    for (int l = 0; l < k; ++l) {
        const bool has_tf = std::isfinite(tl_t_from[l]);
        const bool has_tt = std::isfinite(tl_t_to[l]);
        const bool has_sf = std::isfinite(tl_s_from[l]);
        const bool has_st = std::isfinite(tl_s_to[l]);
        if (!has_tf && !has_tt && !has_sf && !has_st) {
            continue;
        }
        double score = -kInf;
        if (o_from != nullptr) {
            if (has_tf && std::isfinite(o_from[l])) {
                score = std::max(score, tl_t_from[l] - o_from[l]);
            }
            if (has_tt && std::isfinite(o_to[l])) {
                score = std::max(score, o_to[l] - tl_t_to[l]);
            }
        }
        if (d_from != nullptr) {
            if (has_sf && std::isfinite(d_from[l])) {
                score = std::max(score, d_from[l] - tl_s_from[l]);
            }
            if (has_st && std::isfinite(d_to[l])) {
                score = std::max(score, tl_s_to[l] - d_to[l]);
            }
        }
        tl_lm_scores.emplace_back(score, l);
    }

    const int pick = std::min(static_cast<int>(tl_lm_scores.size()), kMaxActiveLandmarks);
    if (static_cast<int>(tl_lm_scores.size()) > pick) {
        std::partial_sort(tl_lm_scores.begin(),
                          tl_lm_scores.begin() + pick,
                          tl_lm_scores.end(),
                          [](const auto& a, const auto& b) {
                              if (a.first != b.first) {
                                  return a.first > b.first;
                              }
                              return a.second < b.second;
                          });
    }
    active.count = pick;
    for (int i = 0; i < pick; ++i) {
        const int l = tl_lm_scores[static_cast<size_t>(i)].second;
        active.ids[static_cast<size_t>(i)] = l;
        active.t_from[static_cast<size_t>(i)] = tl_t_from[l];
        active.t_to[static_cast<size_t>(i)] = tl_t_to[l];
        active.s_from[static_cast<size_t>(i)] = tl_s_from[l];
        active.s_to[static_cast<size_t>(i)] = tl_s_to[l];
    }
    return active;
}

double AltLandmarks::forward_heuristic(int node_id, const TargetBounds& target) const {
    const int32_t tid = node_to_table_id_[node_id];
    if (tid < 0 || !target.has_bounds) {
        return target.floor_val;
    }
    const int k = num_landmarks_;
    const double* row_from = dist_from_.data() + static_cast<size_t>(tid) * k;
    const double* t_from = target.from_l;
    const double* t_to = target.to_l;
    double best = target.floor_val;
    if (is_symmetric_) {
        for (int l = 0; l < k; ++l) {
            const double d = row_from[l];
            if (std::isfinite(d)) {
                const double tf = t_from[l];
                if (std::isfinite(tf)) {
                    const double lb = tf - d;
                    if (lb > best) {
                        best = lb;
                    }
                }
                const double tt = t_to[l];
                if (std::isfinite(tt)) {
                    const double lb = d - tt;
                    if (lb > best) {
                        best = lb;
                    }
                }
            }
        }
    } else {
        const double* row_to = dist_to_.data() + static_cast<size_t>(tid) * k;
        for (int l = 0; l < k; ++l) {
            const double df = row_from[l];
            const double tf = t_from[l];
            if (std::isfinite(df) && std::isfinite(tf)) {
                const double lb = tf - df;
                if (lb > best) {
                    best = lb;
                }
            }
            const double dt = row_to[l];
            const double tt = t_to[l];
            if (std::isfinite(dt) && std::isfinite(tt)) {
                const double lb = dt - tt;
                if (lb > best) {
                    best = lb;
                }
            }
        }
    }
    return best;
}

AltLandmarks::BiPotential AltLandmarks::bi_potential(int node_id, const ActiveBiBounds& bounds) const {
    const int32_t tid = node_to_table_id_[node_id];
    const int m = bounds.count;
    if (tid < 0 || m == 0) {
        return {0.5 * (bounds.target_floor - bounds.source_floor), bounds.target_floor, bounds.source_floor};
    }
    const double* row_from = dist_from_.data() + static_cast<size_t>(tid) * num_landmarks_;
    double best_fwd = bounds.target_floor;
    double best_bwd = bounds.source_floor;
    if (is_symmetric_) {
        for (int i = 0; i < m; ++i) {
            const int l = bounds.ids[static_cast<size_t>(i)];
            const double d = row_from[l];
            if (std::isfinite(d)) {
                const double tf = bounds.t_from[static_cast<size_t>(i)];
                if (std::isfinite(tf)) {
                    const double lb = tf - d;
                    if (lb > best_fwd) {
                        best_fwd = lb;
                    }
                }
                const double tt = bounds.t_to[static_cast<size_t>(i)];
                if (std::isfinite(tt)) {
                    const double lb = d - tt;
                    if (lb > best_fwd) {
                        best_fwd = lb;
                    }
                }
                const double sf = bounds.s_from[static_cast<size_t>(i)];
                if (std::isfinite(sf)) {
                    const double lb = d - sf;
                    if (lb > best_bwd) {
                        best_bwd = lb;
                    }
                }
                const double st = bounds.s_to[static_cast<size_t>(i)];
                if (std::isfinite(st)) {
                    const double lb = st - d;
                    if (lb > best_bwd) {
                        best_bwd = lb;
                    }
                }
            }
        }
    } else {
        const double* row_to = dist_to_.data() + static_cast<size_t>(tid) * num_landmarks_;
        for (int i = 0; i < m; ++i) {
            const int l = bounds.ids[static_cast<size_t>(i)];
            const double df = row_from[l];
            if (std::isfinite(df)) {
                const double tf = bounds.t_from[static_cast<size_t>(i)];
                if (std::isfinite(tf)) {
                    const double lb = tf - df;
                    if (lb > best_fwd) {
                        best_fwd = lb;
                    }
                }
                const double sf = bounds.s_from[static_cast<size_t>(i)];
                if (std::isfinite(sf)) {
                    const double lb = df - sf;
                    if (lb > best_bwd) {
                        best_bwd = lb;
                    }
                }
            }
            const double dt = row_to[l];
            if (std::isfinite(dt)) {
                const double tt = bounds.t_to[static_cast<size_t>(i)];
                if (std::isfinite(tt)) {
                    const double lb = dt - tt;
                    if (lb > best_fwd) {
                        best_fwd = lb;
                    }
                }
                const double st = bounds.s_to[static_cast<size_t>(i)];
                if (std::isfinite(st)) {
                    const double lb = st - dt;
                    if (lb > best_bwd) {
                        best_bwd = lb;
                    }
                }
            }
        }
    }
    return {0.5 * (best_fwd - best_bwd), best_fwd, best_bwd};
}

GraphResult AltLandmarks::search(const CsrGraph& search_graph,
                                 const std::vector<std::pair<int, double>>& origin_entries,
                                 const std::vector<std::pair<int, double>>& dest_entries,
                                 size_t& node_scans) const {
    const size_t n = static_cast<size_t>(search_graph.size());
    const bool single_dest_mode = dest_entries.size() == 1;
    const int single_dest = single_dest_mode ? dest_entries[0].first : -1;
    const double single_dest_dist = single_dest_mode ? dest_entries[0].second : 0.0;
    std::unordered_map<int, double> dest_map;
    if (!single_dest_mode) {
        dest_map.reserve(dest_entries.size());
        for (const auto& [did, ddist] : dest_entries) {
            dest_map[did] = ddist;
        }
    }

    const TargetBounds target = build_target_bounds(dest_entries);

    if (tl_alt_fwd_state.size() < n) {
        tl_alt_fwd_state.resize(n);
    }
    const auto [open_stamp, closed_stamp] = next_alt_stamps();
    AltNodeState* state = tl_alt_fwd_state.data();
    auto& open = tl_alt_fwd_open;
    open.clear();
    const std::greater<AltQueueItem> compare;

    double best_dist = kInf;
    int best_target = -1;

    for (const auto& [oid, odist] : origin_entries) {
        state[oid] = {odist, -1, open_stamp};
        open.push_back({odist + forward_heuristic(oid, target), odist, oid});
        std::push_heap(open.begin(), open.end(), compare);
        if (single_dest_mode) {
            if (oid == single_dest) {
                const double cand = odist + single_dest_dist;
                if (cand < best_dist) {
                    best_dist = cand;
                    best_target = oid;
                }
            }
        } else {
            auto it = dest_map.find(oid);
            if (it != dest_map.end()) {
                const double cand = odist + it->second;
                if (cand < best_dist) {
                    best_dist = cand;
                    best_target = oid;
                }
            }
        }
    }

    node_scans = 0;
    while (!open.empty()) {
        std::pop_heap(open.begin(), open.end(), compare);
        const auto [key, cur_d, u] = open.back();
        open.pop_back();
        if (key >= best_dist) {
            break;
        }
        if (cur_d > state[u].dist || state[u].stamp == closed_stamp) {
            continue;
        }
        state[u].stamp = closed_stamp;
        ++node_scans;
        for (const auto& [v, w] : search_graph[u]) {
            if (state[v].stamp == closed_stamp) {
                continue;
            }
            const double nd = cur_d + w;
            if (state[v].stamp < open_stamp || nd < state[v].dist) {
                state[v] = {nd, u, open_stamp};
                if (single_dest_mode) {
                    if (v == single_dest) {
                        const double tot = nd + single_dest_dist;
                        if (tot < best_dist) {
                            best_dist = tot;
                            best_target = v;
                        }
                    }
                } else {
                    auto it = dest_map.find(v);
                    if (it != dest_map.end()) {
                        const double tot = nd + it->second;
                        if (tot < best_dist) {
                            best_dist = tot;
                            best_target = v;
                        }
                    }
                }
                const double nkey = nd + forward_heuristic(v, target);
                if (nkey < best_dist) {
                    open.push_back({nkey, nd, v});
                    std::push_heap(open.begin(), open.end(), compare);
                }
            }
        }
    }

    if (best_target == -1 || !std::isfinite(best_dist)) {
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }
    return GraphResult{reconstruct_forward_path(best_target, state), best_dist};
}

GraphResult AltLandmarks::bidirectional_search(const CsrGraph& search_graph,
                                               const CsrGraph& search_inverse_graph,
                                               const std::vector<std::pair<int, double>>& origin_entries,
                                               const std::vector<std::pair<int, double>>& dest_entries,
                                               size_t& node_scans) const {
    const size_t n = static_cast<size_t>(search_graph.size());
    const ActiveBiBounds bounds = build_active_bi_bounds(origin_entries, dest_entries);

    if (tl_alt_fwd_state.size() < n) {
        tl_alt_fwd_state.resize(n);
    }
    if (tl_alt_bwd_state.size() < n) {
        tl_alt_bwd_state.resize(n);
    }
    const auto [open_stamp, closed_stamp] = next_alt_stamps();
    AltNodeState* fwd = tl_alt_fwd_state.data();
    AltNodeState* bwd = tl_alt_bwd_state.data();
    auto& fwd_open = tl_alt_fwd_open;
    auto& bwd_open = tl_alt_bwd_open;
    fwd_open.clear();
    bwd_open.clear();
    const std::greater<AltQueueItem> compare;

    double best_dist = kInf;
    int meeting_node = -1;

    for (const auto& [oid, odist] : origin_entries) {
        fwd[oid] = {odist, -1, open_stamp};
        const BiPotential p = bi_potential(oid, bounds);
        fwd_open.push_back({odist + p.avg, odist, oid});
        std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
    }
    for (const auto& [did, ddist] : dest_entries) {
        bwd[did] = {ddist, -1, open_stamp};
        const BiPotential p = bi_potential(did, bounds);
        bwd_open.push_back({ddist - p.avg, ddist, did});
        std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
        if (fwd[did].stamp >= open_stamp) {
            const double cand = fwd[did].dist + ddist;
            if (cand < best_dist) {
                best_dist = cand;
                meeting_node = did;
            }
        }
    }

    node_scans = 0;
    while (!fwd_open.empty() && !bwd_open.empty()) {
        const double top_fwd = fwd_open.front().key;
        const double top_bwd = bwd_open.front().key;
        if (top_fwd + top_bwd >= best_dist) {
            break;
        }
        // Expand the smaller frontier so one side does not stall behind a detour
        // while the other explores a dense low-excess region alone.
        if (fwd_open.size() <= bwd_open.size()) {
            std::pop_heap(fwd_open.begin(), fwd_open.end(), compare);
            const auto [key, cur_d, u] = fwd_open.back();
            fwd_open.pop_back();
            if (cur_d > fwd[u].dist || fwd[u].stamp == closed_stamp || bwd[u].stamp == closed_stamp) {
                continue;
            }
            fwd[u].stamp = closed_stamp;
            ++node_scans;
            for (const auto& [v, w] : search_graph[u]) {
                if (fwd[v].stamp == closed_stamp) {
                    continue;
                }
                const double nd = cur_d + w;
                if (fwd[v].stamp < open_stamp || nd < fwd[v].dist) {
                    fwd[v] = {nd, u, open_stamp};
                    if (bwd[v].stamp >= open_stamp) {
                        const double tot = nd + bwd[v].dist;
                        if (tot < best_dist) {
                            best_dist = tot;
                            meeting_node = v;
                        }
                        // Backward already settled the exact distance from v to the target
                        if (bwd[v].stamp == closed_stamp) {
                            continue;
                        }
                    }
                    const BiPotential p = bi_potential(v, bounds);
                    // Full one-sided lower bound prunes even when the average potential is looser
                    if (nd + p.fwd >= best_dist) {
                        continue;
                    }
                    const double nkey = nd + p.avg;
                    if (nkey + top_bwd < best_dist) {
                        fwd_open.push_back({nkey, nd, v});
                        std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
                    }
                }
            }
        } else {
            std::pop_heap(bwd_open.begin(), bwd_open.end(), compare);
            const auto [key, cur_d, v] = bwd_open.back();
            bwd_open.pop_back();
            if (cur_d > bwd[v].dist || bwd[v].stamp == closed_stamp || fwd[v].stamp == closed_stamp) {
                continue;
            }
            bwd[v].stamp = closed_stamp;
            ++node_scans;
            for (const auto& [u, w] : search_inverse_graph[v]) {
                if (bwd[u].stamp == closed_stamp) {
                    continue;
                }
                const double nd = cur_d + w;
                if (bwd[u].stamp < open_stamp || nd < bwd[u].dist) {
                    bwd[u] = {nd, v, open_stamp};
                    if (fwd[u].stamp >= open_stamp) {
                        const double tot = fwd[u].dist + nd;
                        if (tot < best_dist) {
                            best_dist = tot;
                            meeting_node = u;
                        }
                        // Forward already settled the exact distance from the origin to u
                        if (fwd[u].stamp == closed_stamp) {
                            continue;
                        }
                    }
                    const BiPotential p = bi_potential(u, bounds);
                    if (nd + p.bwd >= best_dist) {
                        continue;
                    }
                    const double nkey = nd - p.avg;
                    if (nkey + top_fwd < best_dist) {
                        bwd_open.push_back({nkey, nd, u});
                        std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
                    }
                }
            }
        }
    }

    if (meeting_node == -1 || !std::isfinite(best_dist)) {
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }
    std::vector<int> path = reconstruct_forward_path(meeting_node, fwd);
    for (int cur = bwd[meeting_node].pred; cur != -1; cur = bwd[cur].pred) {
        path.push_back(cur);
    }
    return GraphResult{std::move(path), best_dist};
}
