#include "transit_node_routing.hpp"
#include "tasks_on_threads.hpp"
#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <stdexcept>

namespace {

constexpr double kInf = std::numeric_limits<double>::infinity();
constexpr int kAccessBlockSize = 16;
// Each stored TNR cone caps at 256 entries (4 KiB) to bound memory while covering normal local
// cones without a local CH search.
constexpr size_t kMaxStoredConeSize = 256;

void check_num_transit_nodes(int num_transit_nodes) {
    if (num_transit_nodes < 0) {
        throw std::invalid_argument("num_transit_nodes must be 0 or more.");
    }
}

inline void set_mask_bit(uint64_t& lo, uint64_t& hi, int node_id) {
    uint64_t h = static_cast<uint64_t>(node_id) + 0x9e3779b97f4a7c15ULL;
    h = (h ^ (h >> 30)) * 0xbf58476d1ce4e5b9ULL;
    h = (h ^ (h >> 27)) * 0x94d049bb133111ebULL;
    h ^= (h >> 31);
    const unsigned bit = static_cast<unsigned>(h & 127U);
    if (bit < 64U) {
        lo |= (1ULL << bit);
    } else {
        hi |= (1ULL << (bit - 64U));
    }
}

struct HeapEntry {
    double dist;
    int node;
    bool operator>(const HeapEntry& other) const { return dist > other.dist; }
};

void prune_access_list(const std::vector<std::pair<int, double>>& raw_access,
                       const double* dt,
                       int num_transit,
                       bool forward,
                       std::vector<std::pair<int, double>>& pruned) {
    pruned.clear();
    for (const auto& [tj, dj] : raw_access) {
        bool dominated = false;
        for (const auto& [ti, di] : pruned) {
            if (ti == tj) {
                dominated = true;
                break;
            }
            const double d_via = forward
                ? (di + dt[static_cast<size_t>(ti) * num_transit + tj])
                : (dt[static_cast<size_t>(tj) * num_transit + ti] + di);
            if (d_via <= dj) {
                dominated = true;
                break;
            }
        }
        if (!dominated) {
            pruned.emplace_back(tj, dj);
        }
    }
}

}  // namespace

TNRGraph::TNRGraph(DeferredBuild,
                   const std::vector<std::unordered_map<int, double>>& graph,
                   int settled_limit,
                   int num_transit_nodes,
                   const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph)
    : CHGraph(DeferredBuild{}, (check_num_transit_nodes(num_transit_nodes), graph), settled_limit, inverse_graph) {}

void TNRGraph::build_tnr_hierarchy(int num_transit_nodes, std::function<double(CHGraph*, int)> heuristic_fn) {
    build_hierarchy(std::move(heuristic_fn));
    init_tnr(num_transit_nodes);
}

TNRGraph::TNRGraph(const std::vector<std::unordered_map<int, double>>& graph,
                   int settled_limit,
                   int num_transit_nodes,
                   std::function<double(CHGraph*, int)> heuristic_fn,
                   const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph)
    : TNRGraph(DeferredBuild{}, graph, settled_limit, num_transit_nodes, inverse_graph) {
    build_tnr_hierarchy(num_transit_nodes, std::move(heuristic_fn));
}

TNRGraph::TNRGraph(const CsrGraph& graph,
                   int settled_limit,
                   int num_transit_nodes,
                   std::function<double(CHGraph*, int)> heuristic_fn,
                   const CsrGraph* inverse_graph)
    : CHGraph((check_num_transit_nodes(num_transit_nodes), graph),
              settled_limit,
              std::move(heuristic_fn),
              inverse_graph) {
    init_tnr(num_transit_nodes);
}

TNRGraph::TNRGraph(int nodes_count,
                   const std::vector<int>& ranks,
                   CsrGraph forward_graph,
                   CsrGraph backward_graph,
                   const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                   const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                   const std::set<int>& transit_nodes,
                   const std::unordered_map<std::pair<int, int>, double, pair_hash>& distance_table,
                   const std::vector<std::unordered_map<int, double>>& forward_access_nodes,
                   const std::vector<std::unordered_map<int, double>>& backward_access_nodes,
                   int settled_limit)
    : CHGraph(nodes_count,
              ranks,
              std::move(forward_graph),
              std::move(backward_graph),
              shortcuts,
              original_graph,
              settled_limit),
      transit_nodes(transit_nodes),
      tnr_maps_built_(true),
      distance_table(distance_table),
      forward_access_nodes(forward_access_nodes),
      backward_access_nodes(backward_access_nodes) {
    if (static_cast<int64_t>(this->forward_access_nodes.size()) != nodes_count ||
        static_cast<int64_t>(this->backward_access_nodes.size()) != nodes_count) {
        throw std::invalid_argument("forward_access_nodes and backward_access_nodes must each have nodes_count entries.");
    }

    transit_nodes_vec_.assign(this->transit_nodes.begin(), this->transit_nodes.end());
    num_transit = static_cast<int>(transit_nodes_vec_.size());
    transit_node_to_local_idx.assign(this->nodes_count, -1);
    int_transit_to_local_.assign(this->nodes_count, -1);
    for (int i = 0; i < num_transit; ++i) {
        const int tn = transit_nodes_vec_[i];
        check_node_id(tn, this->nodes_count, "Transit node");
        transit_node_to_local_idx[tn] = i;
        int_transit_to_local_[node_to_int_[tn]] = i;
    }

    build_transit_tables();
    // Preserve loaded distance_table values as authoritative.
    distance_table_flat.assign(static_cast<size_t>(num_transit) * static_cast<size_t>(num_transit), kInf);
    for (const auto& [pair, dist] : this->distance_table) {
        const int u = (pair.first >= 0 && pair.first < this->nodes_count) ? transit_node_to_local_idx[pair.first] : -1;
        const int v = (pair.second >= 0 && pair.second < this->nodes_count) ? transit_node_to_local_idx[pair.second] : -1;
        if (u != -1 && v != -1) {
            distance_table_flat[static_cast<size_t>(u) * num_transit + v] = dist;
        }
    }

    build_access_csr_from_maps();
    build_access_nodes_and_masks(/*compute_access_nodes=*/false);
}

void TNRGraph::init_tnr(int num_transit_nodes) {
    const int actual_num_transit = std::max(0, std::min(num_transit_nodes, nodes_count));
    std::vector<int> sorted_nodes(nodes_count);
    for (int i = 0; i < nodes_count; ++i) {
        sorted_nodes[i] = i;
    }
    if (actual_num_transit > 0 && actual_num_transit < nodes_count) {
        std::partial_sort(sorted_nodes.begin(),
                          sorted_nodes.begin() + actual_num_transit,
                          sorted_nodes.end(),
                          [this](int a, int b) { return ranks[a] > ranks[b]; });
    } else if (actual_num_transit == nodes_count) {
        std::sort(sorted_nodes.begin(), sorted_nodes.end(), [this](int a, int b) {
            return ranks[a] > ranks[b];
        });
    }

    transit_nodes.clear();
    for (int i = 0; i < actual_num_transit; ++i) {
        transit_nodes.insert(sorted_nodes[i]);
    }
    transit_nodes_vec_.assign(transit_nodes.begin(), transit_nodes.end());
    num_transit = static_cast<int>(transit_nodes_vec_.size());
    transit_node_to_local_idx.assign(nodes_count, -1);
    int_transit_to_local_.assign(nodes_count, -1);
    for (int i = 0; i < num_transit; ++i) {
        const int tn = transit_nodes_vec_[i];
        transit_node_to_local_idx[tn] = i;
        int_transit_to_local_[node_to_int_[tn]] = i;
    }

    build_transit_tables();
    distance_table_flat = transit_ch_dist_;
    build_access_nodes_and_masks(/*compute_access_nodes=*/true);
}

void TNRGraph::build_transit_tables() {
    const size_t k = static_cast<size_t>(num_transit);
    const size_t kk = k * k;
    transit_ch_dist_.assign(kk, kInf);
    transit_meeting_local_.assign(kk, -1);
    up_fwd_parent_.assign(kk, -1);
    up_fwd_arc_.assign(kk, -1);
    up_bwd_parent_.assign(kk, -1);
    up_bwd_arc_.assign(kk, -1);
    if (num_transit == 0) {
        return;
    }

    std::vector<double> up_fwd_dist(kk, kInf);
    std::vector<double> up_bwd_dist(kk, kInf);
    std::vector<HeapEntry> heap;
    const std::greater<HeapEntry> compare;

    const int* fwd_off = fwd_offsets_.data();
    const int* fwd_tgt = fwd_targets_.data();
    const double* fwd_w = fwd_weights_.data();
    const int* bwd_off = bwd_offsets_.data();
    const int* bwd_tgt = bwd_targets_.data();
    const double* bwd_w = bwd_weights_.data();
    const int* tn_int_idx = int_transit_to_local_.data();

    // All transit nodes hold the highest ranks in the CH, so every upward CH path between
    // transit nodes stays entirely within the small `num_transit`-node transit subgraph.
    for (int i = 0; i < num_transit; ++i) {
        const size_t base = static_cast<size_t>(i) * k;

        // Forward upward Dijkstra inside transit subgraph.
        up_fwd_dist[base + i] = 0.0;
        heap.clear();
        heap.push_back({0.0, i});
        while (!heap.empty()) {
            std::pop_heap(heap.begin(), heap.end(), compare);
            const auto [d, u_loc] = heap.back();
            heap.pop_back();
            if (d > up_fwd_dist[base + u_loc]) {
                continue;
            }
            const int iu = node_to_int_[transit_nodes_vec_[u_loc]];
            for (int ei = fwd_off[iu], end = fwd_off[iu + 1]; ei < end; ++ei) {
                const int v_loc = tn_int_idx[fwd_tgt[ei]];
                if (v_loc == -1) {
                    continue;
                }
                const double nd = d + fwd_w[ei];
                if (nd < up_fwd_dist[base + v_loc]) {
                    up_fwd_dist[base + v_loc] = nd;
                    up_fwd_parent_[base + v_loc] = u_loc;
                    up_fwd_arc_[base + v_loc] = ei;
                    heap.push_back({nd, v_loc});
                    std::push_heap(heap.begin(), heap.end(), compare);
                }
            }
        }

        // Backward upward Dijkstra inside transit subgraph.
        up_bwd_dist[base + i] = 0.0;
        heap.clear();
        heap.push_back({0.0, i});
        while (!heap.empty()) {
            std::pop_heap(heap.begin(), heap.end(), compare);
            const auto [d, v_loc] = heap.back();
            heap.pop_back();
            if (d > up_bwd_dist[base + v_loc]) {
                continue;
            }
            const int iv = node_to_int_[transit_nodes_vec_[v_loc]];
            for (int ei = bwd_off[iv], end = bwd_off[iv + 1]; ei < end; ++ei) {
                const int u_loc = tn_int_idx[bwd_tgt[ei]];
                if (u_loc == -1) {
                    continue;
                }
                const double nd = d + bwd_w[ei];
                if (nd < up_bwd_dist[base + u_loc]) {
                    up_bwd_dist[base + u_loc] = nd;
                    up_bwd_parent_[base + u_loc] = v_loc;
                    up_bwd_arc_[base + u_loc] = ei;
                    heap.push_back({nd, u_loc});
                    std::push_heap(heap.begin(), heap.end(), compare);
                }
            }
        }
    }

    // Combine upward forward and backward trees to fill exact all-pairs transit distances
    // and their CH meeting transit node.
    for (int i = 0; i < num_transit; ++i) {
        const double* f_row = up_fwd_dist.data() + static_cast<size_t>(i) * k;
        for (int j = 0; j < num_transit; ++j) {
            const double* b_row = up_bwd_dist.data() + static_cast<size_t>(j) * k;
            double best = kInf;
            int best_m = -1;
            for (int m = 0; m < num_transit; ++m) {
                const double tot = f_row[m] + b_row[m];
                if (tot < best) {
                    best = tot;
                    best_m = m;
                }
            }
            transit_ch_dist_[static_cast<size_t>(i) * k + j] = best;
            transit_meeting_local_[static_cast<size_t>(i) * k + j] = best_m;
        }
    }
}

void TNRGraph::build_access_nodes_and_masks(bool compute_access_nodes) {
    fwd_space_mask_.assign(nodes_count, SpaceMask{});
    bwd_space_mask_.assign(nodes_count, SpaceMask{});

    if (nodes_count == 0) {
        fwd_cone_offsets_.assign(1, 0);
        bwd_cone_offsets_.assign(1, 0);
        fwd_cone_entries_.clear();
        bwd_cone_entries_.clear();
        if (compute_access_nodes) {
            fwd_access_offsets_.assign(1, 0);
            bwd_access_offsets_.assign(1, 0);
            fwd_access_entries_.clear();
            bwd_access_entries_.clear();
        }
        return;
    }

    std::vector<std::vector<std::pair<int, double>>> fwd_lists;
    std::vector<std::vector<std::pair<int, double>>> bwd_lists;
    std::vector<std::vector<std::pair<int, double>>> fwd_cones(nodes_count);
    std::vector<std::vector<std::pair<int, double>>> bwd_cones(nodes_count);
    if (compute_access_nodes) {
        fwd_lists.resize(nodes_count);
        bwd_lists.resize(nodes_count);
    }

    const int* fwd_off = fwd_offsets_.data();
    const int* fwd_tgt = fwd_targets_.data();
    const double* fwd_w = fwd_weights_.data();
    const int* bwd_off = bwd_offsets_.data();
    const int* bwd_tgt = bwd_targets_.data();
    const double* bwd_w = bwd_weights_.data();
    const int* tn_int_idx = int_transit_to_local_.data();
    const double* dt = distance_table_flat.data();

    struct AccessWorkerContext {
        std::vector<double> dist;
        std::vector<uint32_t> seen;
        uint32_t stamp = 0;
        CHMinIDQueue queue;
        std::vector<std::pair<int, double>> raw_access;
        std::vector<std::pair<int, double>> pruned;
    };

    const int64_t node_count_i64 = static_cast<int64_t>(nodes_count);
    const int64_t task_count = (node_count_i64 + kAccessBlockSize - 1) / kAccessBlockSize;
    const int thread_count = count_threads_for_tasks(task_count);
    std::vector<AccessWorkerContext> contexts(static_cast<size_t>(thread_count));

    run_tasks_on_threads(task_count, thread_count, [&](int64_t task_id, int thread_id) {
        auto& ctx = contexts[static_cast<size_t>(thread_id)];
        if (ctx.seen.empty()) {
            ctx.dist.assign(nodes_count, kInf);
            ctx.seen.assign(nodes_count, 0);
            ctx.queue.ensure_size(nodes_count);
        }

        auto run_cone = [&](int ext_start, bool forward, SpaceMask& mask,
                            std::vector<std::pair<int, double>>& out_cone,
                            std::vector<std::pair<int, double>>* out_list) {
            const int start_int = node_to_int_[ext_start];
            const int start_tn = tn_int_idx[start_int];
            if (start_tn != -1) {
                mask = {0, 0};
                out_cone.clear();
                if (out_list != nullptr) {
                    out_list->clear();
                    out_list->emplace_back(start_tn, 0.0);
                }
                return;
            }

            if (++ctx.stamp == 0) {
                std::fill(ctx.seen.begin(), ctx.seen.end(), 0);
                ctx.stamp = 1;
            }
            const uint32_t stamp = ctx.stamp;
            const int* off = forward ? fwd_off : bwd_off;
            const int* tgt = forward ? fwd_tgt : bwd_tgt;
            const double* wts = forward ? fwd_w : bwd_w;
            const int* opp_off = forward ? bwd_off : fwd_off;
            const int* opp_tgt = forward ? bwd_tgt : fwd_tgt;
            const double* opp_w = forward ? bwd_w : fwd_w;

            ctx.dist[start_int] = 0.0;
            ctx.seen[start_int] = stamp;
            ctx.queue.clear();
            ctx.queue.push(start_int, 0.0);
            ctx.raw_access.clear();
            out_cone.clear();
            bool cone_overflow = false;
            uint64_t lo = 0;
            uint64_t hi = 0;

            while (!ctx.queue.empty()) {
                const auto [u, d] = ctx.queue.pop();
                const int u_tn = tn_int_idx[u];
                if (u_tn != -1) {
                    if (out_list != nullptr) {
                        ctx.raw_access.emplace_back(u_tn, d);
                    }
                    continue;
                }
                bool stalled = false;
                for (int ei = opp_off[u], end = opp_off[u + 1]; ei < end; ++ei) {
                    const int x = opp_tgt[ei];
                    if (ctx.seen[x] == stamp && ctx.dist[x] + opp_w[ei] <= d && ctx.dist[x] < d) {
                        stalled = true;
                        break;
                    }
                }
                if (stalled) {
                    continue;
                }
                set_mask_bit(lo, hi, u);
                if (!cone_overflow) {
                    if (out_cone.size() < kMaxStoredConeSize) {
                        out_cone.emplace_back(u, d);
                    } else {
                        cone_overflow = true;
                    }
                }
                for (int ei = off[u], end = off[u + 1]; ei < end; ++ei) {
                    const int v = tgt[ei];
                    const double nd = d + wts[ei];
                    if (ctx.seen[v] != stamp) {
                        ctx.seen[v] = stamp;
                        ctx.dist[v] = nd;
                        ctx.queue.push(v, nd);
                    } else if (nd < ctx.dist[v]) {
                        ctx.dist[v] = nd;
                        if (ctx.queue.contains(v)) {
                            ctx.queue.decrease_key(v, nd);
                        } else {
                            ctx.queue.push(v, nd);
                        }
                    }
                }
            }
            if (cone_overflow) {
                out_cone.assign(1, {-1, 0.0});
            }
            mask = {lo, hi};

            if (out_list != nullptr) {
                prune_access_list(ctx.raw_access, dt, num_transit, forward, ctx.pruned);
                *out_list = ctx.pruned;
            }
        };

        const int64_t begin = task_id * kAccessBlockSize;
        const int64_t end = std::min(node_count_i64, begin + kAccessBlockSize);
        for (int64_t idx = begin; idx < end; ++idx) {
            const int u = static_cast<int>(idx);
            run_cone(u, true, fwd_space_mask_[u], fwd_cones[u], compute_access_nodes ? &fwd_lists[u] : nullptr);
            run_cone(u, false, bwd_space_mask_[u], bwd_cones[u], compute_access_nodes ? &bwd_lists[u] : nullptr);
        }
    });

    auto pack_csr = [](const auto& rows, std::vector<int>& offsets, auto& flat) {
        const size_t n = rows.size();
        offsets.resize(n + 1);
        size_t total = 0;
        for (const auto& row : rows) {
            total += row.size();
        }
        check_edge_count(total);
        flat.clear();
        flat.reserve(total);
        for (size_t u = 0; u < n; ++u) {
            offsets[u] = static_cast<int>(flat.size());
            flat.insert(flat.end(), rows[u].begin(), rows[u].end());
        }
        offsets[n] = static_cast<int>(flat.size());
    };

    pack_csr(fwd_cones, fwd_cone_offsets_, fwd_cone_entries_);
    pack_csr(bwd_cones, bwd_cone_offsets_, bwd_cone_entries_);
    if (compute_access_nodes) {
        pack_csr(fwd_lists, fwd_access_offsets_, fwd_access_entries_);
        pack_csr(bwd_lists, bwd_access_offsets_, bwd_access_entries_);
    }
}

void TNRGraph::build_access_csr_from_maps() {
    fwd_access_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    bwd_access_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    fwd_access_entries_.clear();
    bwd_access_entries_.clear();
    for (int u = 0; u < nodes_count; ++u) {
        fwd_access_offsets_[u] = static_cast<int>(fwd_access_entries_.size());
        if (u < static_cast<int>(forward_access_nodes.size())) {
            for (const auto& [tn, dist] : forward_access_nodes[u]) {
                if (tn >= 0 && tn < nodes_count && transit_node_to_local_idx[tn] != -1) {
                    fwd_access_entries_.emplace_back(transit_node_to_local_idx[tn], dist);
                }
            }
        }
        bwd_access_offsets_[u] = static_cast<int>(bwd_access_entries_.size());
        if (u < static_cast<int>(backward_access_nodes.size())) {
            for (const auto& [tn, dist] : backward_access_nodes[u]) {
                if (tn >= 0 && tn < nodes_count && transit_node_to_local_idx[tn] != -1) {
                    bwd_access_entries_.emplace_back(transit_node_to_local_idx[tn], dist);
                }
            }
        }
    }
    fwd_access_offsets_[nodes_count] = static_cast<int>(fwd_access_entries_.size());
    bwd_access_offsets_[nodes_count] = static_cast<int>(bwd_access_entries_.size());
}

void TNRGraph::ensure_tnr_maps_built() const {
    if (tnr_maps_built_) {
        return;
    }
    // A heuristic_fn can read these maps during the build, before the access
    // arrays exist. The search raises the same error in that state.
    if (nodes_count > 0 && (node_to_int_.size() != static_cast<size_t>(nodes_count) ||
                            fwd_access_offsets_.size() != static_cast<size_t>(nodes_count) + 1)) {
        throw std::runtime_error("The hierarchy is not built yet.");
    }
    distance_table.clear();
    for (int i = 0; i < num_transit; ++i) {
        for (int j = 0; j < num_transit; ++j) {
            distance_table[{transit_nodes_vec_[i], transit_nodes_vec_[j]}] =
                distance_table_flat[static_cast<size_t>(i) * num_transit + j];
        }
    }
    forward_access_nodes.assign(nodes_count, {});
    backward_access_nodes.assign(nodes_count, {});
    for (int u = 0; u < nodes_count; ++u) {
        for (int i = fwd_access_offsets_[u], end = fwd_access_offsets_[u + 1]; i < end; ++i) {
            const auto& [loc, dist] = fwd_access_entries_[i];
            forward_access_nodes[u][transit_nodes_vec_[loc]] = dist;
        }
        for (int i = bwd_access_offsets_[u], end = bwd_access_offsets_[u + 1]; i < end; ++i) {
            const auto& [loc, dist] = bwd_access_entries_[i];
            backward_access_nodes[u][transit_nodes_vec_[loc]] = dist;
        }
    }
    tnr_maps_built_ = true;
}

std::pair<double, int> TNRGraph::local_search_meeting(const std::vector<std::pair<int, double>>& origin_entries,
                                                      const std::vector<std::pair<int, double>>& dest_entries,
                                                      double upper_bound,
                                                      bool length_only) const {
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

    double best_dist = upper_bound;
    int meeting_int = -1;

    double min_orig_d = kInf;
    for (const auto& [oid, odist] : origin_entries) {
        if (std::isfinite(odist) && odist < min_orig_d) {
            min_orig_d = odist;
        }
    }
    double min_dest_d = kInf;
    for (const auto& [did, ddist] : dest_entries) {
        if (std::isfinite(ddist) && ddist < min_dest_d) {
            min_dest_d = ddist;
        }
    }
    if (!std::isfinite(min_orig_d) || !std::isfinite(min_dest_d) || min_orig_d + min_dest_d >= best_dist) {
        return {best_dist, -1};
    }

    for (const auto& [oid, odist] : origin_entries) {
        if (!std::isfinite(odist) || odist + min_dest_d >= best_dist) {
            continue;
        }
        const int s = node_to_int_[oid];
        if (fst[s] != st) {
            fst[s] = st;
            fd[s] = odist;
            if (!length_only) {
                fp[s] = {-1, -1};
            }
            fq.push(s, odist);
        } else if (odist < fd[s]) {
            fd[s] = odist;
            if (fq.contains(s)) {
                fq.decrease_key(s, odist);
            } else {
                fq.push(s, odist);
            }
        }
    }

    for (const auto& [did, ddist] : dest_entries) {
        if (!std::isfinite(ddist) || min_orig_d + ddist >= best_dist) {
            continue;
        }
        const int t = node_to_int_[did];
        if (bst[t] != st) {
            bst[t] = st;
            bd[t] = ddist;
            if (!length_only) {
                bp[t] = {-1, -1};
            }
            bq.push(t, ddist);
        } else if (ddist < bd[t]) {
            bd[t] = ddist;
            if (bq.contains(t)) {
                bq.decrease_key(t, ddist);
            } else {
                bq.push(t, ddist);
            }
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
    const int* tn_int_idx = int_transit_to_local_.data();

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
            if (tn_int_idx[u] == -1) {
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
                                if (!length_only) {
                                    fp[v] = {u, a};
                                }
                                if (fq.contains(v)) {
                                    fq.decrease_key(v, nd);
                                } else {
                                    fq.push(v, nd);
                                }
                            }
                        } else {
                            fst[v] = st;
                            fd[v] = nd;
                            if (!length_only) {
                                fp[v] = {u, a};
                            }
                            fq.push(v, nd);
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
            if (tn_int_idx[u] == -1) {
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
                                if (!length_only) {
                                    bp[v] = {u, a};
                                }
                                if (bq.contains(v)) {
                                    bq.decrease_key(v, nd);
                                } else {
                                    bq.push(v, nd);
                                }
                            }
                        } else {
                            bst[v] = st;
                            bd[v] = nd;
                            if (!length_only) {
                                bp[v] = {u, a};
                            }
                            bq.push(v, nd);
                        }
                    }
                }
            }
            fwd_next = true;
        }
    }

    return {best_dist, meeting_int};
}

std::optional<GraphResult> TNRGraph::local_search(const std::vector<std::pair<int, double>>& origin_entries,
                                                  const std::vector<std::pair<int, double>>& dest_entries,
                                                  double upper_bound,
                                                  bool length_only) const {
    const auto [best_dist, meeting_int] = local_search_meeting(origin_entries, dest_entries, upper_bound, length_only);
    if (meeting_int == -1) {
        return std::nullopt;
    }
    if (length_only) {
        return GraphResult{{}, best_dist};
    }
    return GraphResult{reconstruct_ch_path_from_state(meeting_int), best_dist};
}

bool TNRGraph::reconstruct_access_leg(int start_node,
                                      int target_transit,
                                      double target_dist,
                                      bool forward,
                                      std::vector<int>& out_arcs) const {
    out_arcs.clear();
    if (start_node == target_transit) {
        return true;
    }
    if (start_node < 0 || start_node >= nodes_count) {
        return false;
    }

    const int start_int = node_to_int_[start_node];
    const int target_int = node_to_int_[target_transit];

    const uint16_t st = next_query_stamp();
    double* d_arr = query_fwd_dist_.data();
    uint16_t* st_arr = query_fwd_stamp_.data();
    QueryPred* p_arr = query_fwd_pred_.data();
    auto& q = query_fwd_queue_;
    q.clear();

    const int* off = forward ? fwd_offsets_.data() : bwd_offsets_.data();
    const int* tgt = forward ? fwd_targets_.data() : bwd_targets_.data();
    const double* wts = forward ? fwd_weights_.data() : bwd_weights_.data();
    const int* tn_int_idx = int_transit_to_local_.data();
    const double limit = target_dist * kMaxRatioOfEqualLengths;

    st_arr[start_int] = st;
    d_arr[start_int] = 0.0;
    p_arr[start_int] = {-1, -1};
    q.push(start_int, 0.0);

    bool found = false;
    while (!q.empty()) {
        const auto [u, cd] = q.pop();
        if (cd > limit) {
            break;
        }
        if (u == target_int) {
            found = true;
            break;
        }
        if (tn_int_idx[u] != -1) {
            continue;
        }
        for (int a = off[u], end = off[u + 1]; a < end; ++a) {
            const double nd = cd + wts[a];
            if (nd > limit) {
                continue;
            }
            const int v = tgt[a];
            if (st_arr[v] == st) {
                if (nd < d_arr[v]) {
                    d_arr[v] = nd;
                    p_arr[v] = {u, a};
                    q.decrease_key(v, nd);
                }
            } else {
                st_arr[v] = st;
                d_arr[v] = nd;
                p_arr[v] = {u, a};
                q.push(v, nd);
            }
        }
    }
    if (!found) {
        return false;
    }
    for (int cur = target_int; p_arr[cur].node != -1; cur = p_arr[cur].node) {
        out_arcs.push_back(p_arr[cur].arc);
    }
    if (forward) {
        std::reverse(out_arcs.begin(), out_arcs.end());
    }
    return true;
}

std::optional<std::vector<int>> TNRGraph::reconstruct_transit_path(int origin_node,
                                                                   int tf_local,
                                                                   double df,
                                                                   int tb_local,
                                                                   double db,
                                                                   int dest_node) const {
    const size_t idx = static_cast<size_t>(tf_local) * num_transit + tb_local;
    const int meeting_local = transit_meeting_local_[idx];
    if (meeting_local == -1 || transit_ch_dist_[idx] > distance_table_flat[idx] * kMaxRatioOfEqualLengths ||
        distance_table_flat[idx] > transit_ch_dist_[idx] * kMaxRatioOfEqualLengths) {
        return std::nullopt;
    }

    std::vector<int> leg_fwd_arcs;
    if (!reconstruct_access_leg(origin_node, transit_nodes_vec_[tf_local], df, true, leg_fwd_arcs)) {
        return std::nullopt;
    }
    std::vector<int> leg_bwd_arcs;
    if (!reconstruct_access_leg(dest_node, transit_nodes_vec_[tb_local], db, false, leg_bwd_arcs)) {
        return std::nullopt;
    }

    std::vector<int> path;
    path.reserve(std::max<size_t>(64, (leg_fwd_arcs.size() + leg_bwd_arcs.size() + 8) * 4));
    path.push_back(origin_node);

    for (const int arc : leg_fwd_arcs) {
        unpack_fwd_arc(arc, path);
    }
    if (tf_local != tb_local) {
        std::vector<int> mid_fwd_arcs;
        const size_t f_base = static_cast<size_t>(tf_local) * num_transit;
        for (int cur = meeting_local; cur != tf_local && cur != -1; cur = up_fwd_parent_[f_base + cur]) {
            mid_fwd_arcs.push_back(up_fwd_arc_[f_base + cur]);
        }
        for (int i = static_cast<int>(mid_fwd_arcs.size()) - 1; i >= 0; --i) {
            unpack_fwd_arc(mid_fwd_arcs[i], path);
        }
        const size_t b_base = static_cast<size_t>(tb_local) * num_transit;
        for (int cur = meeting_local; cur != tb_local && cur != -1; cur = up_bwd_parent_[b_base + cur]) {
            unpack_bwd_arc(up_bwd_arc_[b_base + cur], path);
        }
    }
    for (const int arc : leg_bwd_arcs) {
        unpack_bwd_arc(arc, path);
    }
    return path;
}

bool TNRGraph::reconstruct_transit_edges(int origin_node,
                                         int tf_local,
                                         double df,
                                         int tb_local,
                                         double db,
                                         int dest_node,
                                         std::vector<int32_t>& out_edges,
                                         std::vector<int>& out_nodes) const {
    const size_t idx = static_cast<size_t>(tf_local) * num_transit + tb_local;
    const int meeting_local = transit_meeting_local_[idx];
    if (meeting_local == -1 || transit_ch_dist_[idx] > distance_table_flat[idx] * kMaxRatioOfEqualLengths ||
        distance_table_flat[idx] > transit_ch_dist_[idx] * kMaxRatioOfEqualLengths) {
        return false;
    }

    std::vector<int> leg_fwd_arcs;
    if (!reconstruct_access_leg(origin_node, transit_nodes_vec_[tf_local], df, true, leg_fwd_arcs)) {
        return false;
    }
    std::vector<int> leg_bwd_arcs;
    if (!reconstruct_access_leg(dest_node, transit_nodes_vec_[tb_local], db, false, leg_bwd_arcs)) {
        return false;
    }

    out_edges.clear();
    out_nodes.clear();
    bool ok = true;
    for (const int arc : leg_fwd_arcs) {
        if (!unpack_fwd_arc_edges(arc, out_edges)) {
            ok = false;
            break;
        }
    }
    if (ok && tf_local != tb_local) {
        std::vector<int> mid_fwd_arcs;
        const size_t f_base = static_cast<size_t>(tf_local) * num_transit;
        for (int cur = meeting_local; cur != tf_local && cur != -1; cur = up_fwd_parent_[f_base + cur]) {
            mid_fwd_arcs.push_back(up_fwd_arc_[f_base + cur]);
        }
        for (int i = static_cast<int>(mid_fwd_arcs.size()) - 1; i >= 0; --i) {
            if (!unpack_fwd_arc_edges(mid_fwd_arcs[i], out_edges)) {
                ok = false;
                break;
            }
        }
        if (ok) {
            const size_t b_base = static_cast<size_t>(tb_local) * num_transit;
            for (int cur = meeting_local; cur != tb_local && cur != -1; cur = up_bwd_parent_[b_base + cur]) {
                if (!unpack_bwd_arc_edges(up_bwd_arc_[b_base + cur], out_edges)) {
                    ok = false;
                    break;
                }
            }
        }
    }
    if (ok) {
        for (const int arc : leg_bwd_arcs) {
            if (!unpack_bwd_arc_edges(arc, out_edges)) {
                ok = false;
                break;
            }
        }
    }
    if (!ok) {
        out_edges.clear();
        auto path = reconstruct_transit_path(origin_node, tf_local, df, tb_local, db, dest_node);
        if (!path.has_value()) {
            return false;
        }
        out_nodes = std::move(*path);
    }
    return true;
}

uint32_t TNRGraph::next_access_stamp() const {
    if (static_cast<int>(query_f_best_.size()) < num_transit) {
        query_f_best_.resize(num_transit);
        query_b_best_.resize(num_transit);
    }
    if (++access_stamp_ == 0) {
        std::fill(query_f_best_.begin(), query_f_best_.end(), AccessBest{});
        std::fill(query_b_best_.begin(), query_b_best_.end(), AccessBest{});
        access_stamp_ = 1;
    }
    return access_stamp_;
}

uint32_t TNRGraph::next_node_query_stamp() const {
    if (static_cast<int>(query_orig_stamp_.size()) < nodes_count) {
        query_orig_dist_.resize(static_cast<size_t>(nodes_count), 0.0);
        query_orig_stamp_.resize(static_cast<size_t>(nodes_count), 0);
        query_cone_min_fwd_.resize(static_cast<size_t>(nodes_count), 0.0);
        query_cone_stamp_.resize(static_cast<size_t>(nodes_count), 0);
    }
    if (++node_query_stamp_ == 0) {
        std::fill(query_orig_stamp_.begin(), query_orig_stamp_.end(), 0);
        std::fill(query_cone_stamp_.begin(), query_cone_stamp_.end(), 0);
        node_query_stamp_ = 1;
    }
    return node_query_stamp_;
}

GraphResult TNRGraph::search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) const {
    if (nodes_count > 0 && (node_to_int_.size() != static_cast<size_t>(nodes_count) ||
                            fwd_access_offsets_.size() != static_cast<size_t>(nodes_count) + 1)) {
        throw std::runtime_error("The hierarchy is not built yet.");
    }
    // Zero-allocation fast path for plain single-node queries.
    if (std::holds_alternative<int>(origin_id) && std::holds_alternative<int>(destination_id)) {
        const int s = std::get<int>(origin_id);
        const int t = std::get<int>(destination_id);
        if (s < 0 || s >= nodes_count) {
            check_node_id(s, nodes_count, "Origin node");
        }
        if (t < 0 || t >= nodes_count) {
            check_node_id(t, nodes_count, "Destination node");
        }
        if (s == t) {
            return length_only ? GraphResult{{}, 0.0} : GraphResult{{s}, 0.0};
        }

        double best_dist = kInf;
        int best_tf = -1;
        int best_tb = -1;
        double best_df = 0.0;
        double best_db = 0.0;

        const int f_start = fwd_access_offsets_[s];
        const int f_end = fwd_access_offsets_[s + 1];
        const int b_start = bwd_access_offsets_[t];
        const int b_end = bwd_access_offsets_[t + 1];
        const double* dt = distance_table_flat.data();

        for (int fi = f_start; fi < f_end; ++fi) {
            const auto [tf_loc, df] = fwd_access_entries_[fi];
            const double* dt_row = dt + static_cast<size_t>(tf_loc) * num_transit;
            for (int bi = b_start; bi < b_end; ++bi) {
                const auto [tb_loc, db] = bwd_access_entries_[bi];
                const double tot = df + dt_row[tb_loc] + db;
                if (tot < best_dist) {
                    best_dist = tot;
                    best_tf = tf_loc;
                    best_tb = tb_loc;
                    best_df = df;
                    best_db = db;
                }
            }
        }

        // Exact Arz-Luxen-Sanders search-space locality filter with distance-bearing cones:
        // fast 128-bit mask check followed by exact cone-distance intersection. When neither
        // cone overflowed, distance-only local queries resolve directly without local CH.
        bool need_local_search = false;
        if (((fwd_space_mask_[s].lo & bwd_space_mask_[t].lo) |
             (fwd_space_mask_[s].hi & bwd_space_mask_[t].hi)) != 0) {
            const int fc_start = fwd_cone_offsets_[s];
            const int fc_end = fwd_cone_offsets_[s + 1];
            const int bc_start = bwd_cone_offsets_[t];
            const int bc_end = bwd_cone_offsets_[t + 1];
            const auto* fc_entries = fwd_cone_entries_.data();
            const auto* bc_entries = bwd_cone_entries_.data();
            if ((fc_start < fc_end && fc_entries[fc_start].first == -1) ||
                (bc_start < bc_end && bc_entries[bc_start].first == -1)) {
                need_local_search = true;
            } else if (fc_start < fc_end && bc_start < bc_end) {
                const uint32_t nstamp = next_node_query_stamp();
                double* cone_min_fwd = query_cone_min_fwd_.data();
                uint32_t* cone_stamp = query_cone_stamp_.data();
                bool any_stamped = false;
                for (int i = fc_start; i < fc_end; ++i) {
                    const double df = fc_entries[i].second;
                    if (df >= best_dist) {
                        break;
                    }
                    const int x = fc_entries[i].first;
                    cone_stamp[x] = nstamp;
                    cone_min_fwd[x] = df;
                    any_stamped = true;
                }
                if (any_stamped) {
                    for (int i = bc_start; i < bc_end; ++i) {
                        const double db = bc_entries[i].second;
                        if (db >= best_dist) {
                            break;
                        }
                        const int x = bc_entries[i].first;
                        if (cone_stamp[x] == nstamp) {
                            const double cand = cone_min_fwd[x] + db;
                            if (cand < best_dist) {
                                if (length_only) {
                                    best_dist = cand;
                                    best_tf = -1;
                                    best_tb = -1;
                                } else {
                                    need_local_search = true;
                                    break;
                                }
                            }
                        }
                    }
                }
            }
        }

        if (need_local_search) {
            const std::vector<std::pair<int, double>> orig_vec = {{s, 0.0}};
            const std::vector<std::pair<int, double>> dest_vec = {{t, 0.0}};
            auto local_res = local_search(orig_vec, dest_vec, best_dist, length_only);
            if (local_res.has_value()) {
                return std::move(local_res.value());
            }
        }

        if (!std::isfinite(best_dist)) {
            throw PathNotFoundException("No path found between origin and destination");
        }
        if (length_only) {
            return {{}, best_dist};
        }
        if (best_tf != -1 && best_tb != -1) {
            auto path = reconstruct_transit_path(s, best_tf, best_df, best_tb, best_db, t);
            if (path.has_value()) {
                return {std::move(path.value()), best_dist};
            }
        }
        return CHGraph::search(origin_id, destination_id, false);
    }

    auto origin_entries = check_node_input(origin_id, nodes_count, "Origin");
    auto dest_entries = check_node_input(destination_id, nodes_count, "Destination");
    return search_entries(origin_entries, dest_entries, length_only);
}

double TNRGraph::search_entries_core(const std::vector<std::pair<int, double>>& origin_entries,
                                     const std::vector<std::pair<int, double>>& dest_entries,
                                     bool length_only,
                                     bool want_edges,
                                     int& out_first,
                                     int& out_last,
                                     std::vector<int32_t>& out_edges,
                                     std::vector<int>& out_nodes) const {
    out_edges.clear();
    out_nodes.clear();
    out_first = -1;
    out_last = -1;

    const uint32_t acc_stamp = next_access_stamp();
    const uint32_t nstamp = next_node_query_stamp();
    AccessBest* f_best = query_f_best_.data();
    AccessBest* b_best = query_b_best_.data();
    auto& f_active = query_f_active_;
    auto& b_active = query_b_active_;
    f_active.clear();
    b_active.clear();
    double* orig_dist = query_orig_dist_.data();
    uint32_t* orig_stamp = query_orig_stamp_.data();

    SpaceMask f_mask{0, 0};
    SpaceMask b_mask{0, 0};
    double min_orig_d = kInf;
    double min_dest_d = kInf;
    double min_b_tot = kInf;
    double best_dist = kInf;
    int direct_node = -1;

    for (const auto& [s, d_s] : origin_entries) {
        if (!std::isfinite(d_s)) {
            continue;
        }
        if (d_s < min_orig_d) {
            min_orig_d = d_s;
        }
        if (orig_stamp[s] != nstamp || d_s < orig_dist[s]) {
            orig_stamp[s] = nstamp;
            orig_dist[s] = d_s;
        }
    }

    for (const auto& [t, d_t] : dest_entries) {
        if (!std::isfinite(d_t)) {
            continue;
        }
        if (d_t < min_dest_d) {
            min_dest_d = d_t;
        }
        if (orig_stamp[t] == nstamp) {
            const double direct = orig_dist[t] + d_t;
            if (direct < best_dist) {
                best_dist = direct;
                direct_node = t;
            }
        }
    }

    if (std::isfinite(min_orig_d) && std::isfinite(min_dest_d) && min_orig_d + min_dest_d < best_dist) {
        for (const auto& [s, d_s] : origin_entries) {
            if (!std::isfinite(d_s) || d_s + min_dest_d >= best_dist) {
                continue;
            }
            f_mask.lo |= fwd_space_mask_[s].lo;
            f_mask.hi |= fwd_space_mask_[s].hi;
            for (int fi = fwd_access_offsets_[s], end = fwd_access_offsets_[s + 1]; fi < end; ++fi) {
                const auto [loc, df] = fwd_access_entries_[fi];
                const double tot = d_s + df;
                if (tot + min_dest_d >= best_dist) {
                    continue;
                }
                if (f_best[loc].stamp != acc_stamp) {
                    f_active.push_back(loc);
                    f_best[loc] = {tot, s, df, acc_stamp};
                } else if (tot < f_best[loc].total) {
                    f_best[loc] = {tot, s, df, acc_stamp};
                }
            }
        }

        for (const auto& [t, d_t] : dest_entries) {
            if (!std::isfinite(d_t) || min_orig_d + d_t >= best_dist) {
                continue;
            }
            b_mask.lo |= bwd_space_mask_[t].lo;
            b_mask.hi |= bwd_space_mask_[t].hi;
            for (int bi = bwd_access_offsets_[t], end = bwd_access_offsets_[t + 1]; bi < end; ++bi) {
                const auto [loc, db] = bwd_access_entries_[bi];
                const double tot = d_t + db;
                if (min_orig_d + tot >= best_dist) {
                    continue;
                }
                if (tot < min_b_tot) {
                    min_b_tot = tot;
                }
                if (b_best[loc].stamp != acc_stamp) {
                    b_active.push_back(loc);
                    b_best[loc] = {tot, t, db, acc_stamp};
                } else if (tot < b_best[loc].total) {
                    b_best[loc] = {tot, t, db, acc_stamp};
                }
            }
        }
    }

    int best_tf = -1;
    int best_tb = -1;
    if (!f_active.empty() && !b_active.empty()) {
        auto& f_sorted = query_f_sorted_;
        auto& b_sorted = query_b_sorted_;
        f_sorted.clear();
        b_sorted.clear();
        for (const int tf_loc : f_active) {
            const double tot = f_best[tf_loc].total;
            if (tot + min_b_tot < best_dist) {
                f_sorted.emplace_back(tot, tf_loc);
            }
        }
        double min_f_tot = kInf;
        for (const auto& [tot, _] : f_sorted) {
            if (tot < min_f_tot) {
                min_f_tot = tot;
            }
        }
        for (const int tb_loc : b_active) {
            const double tot = b_best[tb_loc].total;
            if (min_f_tot + tot < best_dist) {
                b_sorted.emplace_back(tot, tb_loc);
            }
        }
        if (!f_sorted.empty() && !b_sorted.empty()) {
            auto by_tot = [](const std::pair<double, int>& a, const std::pair<double, int>& b) {
                return a.first < b.first;
            };
            std::sort(f_sorted.begin(), f_sorted.end(), by_tot);
            std::sort(b_sorted.begin(), b_sorted.end(), by_tot);
            const double b0 = b_sorted.front().first;
            const double* dt = distance_table_flat.data();
            const size_t nt = static_cast<size_t>(num_transit);
            for (const auto& [df_tot, tf_loc] : f_sorted) {
                if (df_tot + b0 >= best_dist) {
                    break;
                }
                const double* dt_row = dt + static_cast<size_t>(tf_loc) * nt;
                for (const auto& [db_tot, tb_loc] : b_sorted) {
                    const double base = df_tot + db_tot;
                    if (base >= best_dist) {
                        break;
                    }
                    const double tot = base + dt_row[tb_loc];
                    if (tot < best_dist) {
                        best_dist = tot;
                        best_tf = tf_loc;
                        best_tb = tb_loc;
                        direct_node = -1;
                    }
                }
            }
        }
    }

    // Exact multi-terminal locality filter with distance-bearing cones:
    // stamp each reachable forward cone node with min(d_s + d_f(s, x)), breaking early
    // once d_s + d_f + min_dest_d >= best_dist, then scan backward cones to test whether
    // any local path beats best_dist. When no active cone overflowed, distance-only queries
    // resolve directly without calling local_search_meeting.
    bool need_local_search = false;
    if (std::isfinite(min_orig_d) && std::isfinite(min_dest_d) && min_orig_d + min_dest_d < best_dist &&
        ((f_mask.lo & b_mask.lo) | (f_mask.hi & b_mask.hi)) != 0) {
        double* cone_min_fwd = query_cone_min_fwd_.data();
        uint32_t* cone_stamp = query_cone_stamp_.data();
        const int* fc_off = fwd_cone_offsets_.data();
        const auto* fc_entries = fwd_cone_entries_.data();
        const int* bc_off = bwd_cone_offsets_.data();
        const auto* bc_entries = bwd_cone_entries_.data();

        bool any_stamped = false;
        for (const auto& [s, d_s] : origin_entries) {
            if (!std::isfinite(d_s) || d_s + min_dest_d >= best_dist) {
                continue;
            }
            const SpaceMask sm = fwd_space_mask_[s];
            if (((sm.lo & b_mask.lo) | (sm.hi & b_mask.hi)) == 0) {
                continue;
            }
            const int fc_start = fc_off[s];
            const int fc_end = fc_off[s + 1];
            if (fc_start < fc_end && fc_entries[fc_start].first == -1) {
                need_local_search = true;
                break;
            }
            for (int i = fc_start; i < fc_end; ++i) {
                const double tot_f = d_s + fc_entries[i].second;
                if (tot_f + min_dest_d >= best_dist) {
                    break;
                }
                const int x = fc_entries[i].first;
                if (cone_stamp[x] != nstamp || tot_f < cone_min_fwd[x]) {
                    cone_stamp[x] = nstamp;
                    cone_min_fwd[x] = tot_f;
                    any_stamped = true;
                }
            }
        }

        if (!need_local_search && any_stamped) {
            for (const auto& [t, d_t] : dest_entries) {
                if (!std::isfinite(d_t) || min_orig_d + d_t >= best_dist) {
                    continue;
                }
                const SpaceMask tm = bwd_space_mask_[t];
                if (((f_mask.lo & tm.lo) | (f_mask.hi & tm.hi)) == 0) {
                    continue;
                }
                const int bc_start = bc_off[t];
                const int bc_end = bc_off[t + 1];
                if (bc_start < bc_end && bc_entries[bc_start].first == -1) {
                    need_local_search = true;
                    break;
                }
                for (int i = bc_start; i < bc_end; ++i) {
                    const double tot_b = d_t + bc_entries[i].second;
                    if (min_orig_d + tot_b >= best_dist) {
                        break;
                    }
                    const int x = bc_entries[i].first;
                    if (cone_stamp[x] == nstamp) {
                        const double cand = cone_min_fwd[x] + tot_b;
                        if (cand < best_dist) {
                            if (length_only) {
                                best_dist = cand;
                                best_tf = -1;
                                best_tb = -1;
                                direct_node = -1;
                            } else {
                                need_local_search = true;
                                break;
                            }
                        }
                    }
                }
                if (need_local_search) {
                    break;
                }
            }
        }
    }

    if (need_local_search) {
        const auto [local_dist, meeting_int] = local_search_meeting(origin_entries, dest_entries, best_dist, length_only);
        if (meeting_int != -1) {
            if (!length_only) {
                if (want_edges) {
                    reconstruct_ch_edges_from_state(meeting_int, out_first, out_last, out_edges, out_nodes);
                } else {
                    out_nodes = reconstruct_ch_path_from_state(meeting_int);
                }
            }
            return local_dist;
        }
    }

    if (!std::isfinite(best_dist)) {
        throw PathNotFoundException("No path found between origin and destination");
    }
    if (length_only) {
        return best_dist;
    }
    if (direct_node != -1) {
        out_first = direct_node;
        out_last = direct_node;
        if (!want_edges) {
            out_nodes.push_back(direct_node);
        }
        return best_dist;
    }
    if (best_tf != -1 && best_tb != -1) {
        const int orig_node = f_best[best_tf].endpoint;
        const int dest_node = b_best[best_tb].endpoint;
        if (want_edges) {
            if (reconstruct_transit_edges(
                    orig_node, best_tf, f_best[best_tf].leg_dist,
                    best_tb, b_best[best_tb].leg_dist, dest_node, out_edges, out_nodes)) {
                out_first = orig_node;
                out_last = dest_node;
                return best_dist;
            }
        } else {
            auto path = reconstruct_transit_path(
                orig_node, best_tf, f_best[best_tf].leg_dist,
                best_tb, b_best[best_tb].leg_dist, dest_node);
            if (path.has_value()) {
                out_nodes = std::move(*path);
                return best_dist;
            }
        }
    }
    if (want_edges) {
        return CHGraph::search_entries_edges(origin_entries, dest_entries, false, out_first, out_last, out_edges, out_nodes);
    }
    GraphResult res = CHGraph::search_entries(origin_entries, dest_entries, false);
    out_nodes = std::move(res.path);
    return res.length;
}

GraphResult TNRGraph::search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                                     const std::vector<std::pair<int, double>>& dest_entries,
                                     bool length_only) const {
    if (origin_entries.size() == 1 && dest_entries.size() == 1 &&
        origin_entries[0].second == 0.0 && dest_entries[0].second == 0.0) {
        return search(NodeIdVariant(origin_entries[0].first), NodeIdVariant(dest_entries[0].first), length_only);
    }
    int first = -1;
    int last = -1;
    std::vector<int32_t> edges;
    std::vector<int> nodes;
    const double dist = search_entries_core(origin_entries, dest_entries, length_only, false, first, last, edges, nodes);
    return {std::move(nodes), dist};
}

double TNRGraph::search_entries_edges(const std::vector<std::pair<int, double>>& origin_entries,
                                      const std::vector<std::pair<int, double>>& dest_entries,
                                      bool length_only,
                                      int& out_first,
                                      int& out_last,
                                      std::vector<int32_t>& out_edges,
                                      std::vector<int>& out_nodes) const {
    return search_entries_core(origin_entries, dest_entries, length_only, true, out_first, out_last, out_edges, out_nodes);
}
