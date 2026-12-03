#include "transit_node_routing.hpp"
#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <thread>

namespace {

constexpr double kInf = std::numeric_limits<double>::infinity();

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

inline bool sorted_ranges_intersect(const int* a, int a_len, const int* b, int b_len) {
    int i = 0;
    int j = 0;
    while (i < a_len && j < b_len) {
        if (a[i] == b[j]) {
            return true;
        }
        if (a[i] < b[j]) {
            ++i;
        } else {
            ++j;
        }
    }
    return false;
}

struct HeapEntry {
    double dist;
    int node;
    bool operator>(const HeapEntry& other) const { return dist > other.dist; }
};

}  // namespace

TNRGraph::TNRGraph(const std::vector<std::unordered_map<int, double>>& graph,
                   int settled_limit,
                   int num_transit_nodes,
                   std::function<double(CHGraph*, int)> heuristic_fn,
                   const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph)
    : CHGraph(graph, settled_limit, std::move(heuristic_fn), inverse_graph) {
    init_tnr(num_transit_nodes);
}

TNRGraph::TNRGraph(const CsrGraph& graph,
                   int settled_limit,
                   int num_transit_nodes,
                   std::function<double(CHGraph*, int)> heuristic_fn,
                   const CsrGraph* inverse_graph,
                   std::span<const uint8_t> precontracted_mask)
    : CHGraph(graph, settled_limit, std::move(heuristic_fn), inverse_graph, precontracted_mask) {
    init_tnr(num_transit_nodes);
}

TNRGraph::TNRGraph(int nodes_count,
                   const std::vector<int>& ranks,
                   const std::vector<std::unordered_map<int, double>>& forward_graph,
                   const std::vector<std::unordered_map<int, double>>& backward_graph,
                   const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                   const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                   const std::set<int>& transit_nodes,
                   const std::unordered_map<std::pair<int, int>, double, pair_hash>& distance_table,
                   const std::vector<std::unordered_map<int, double>>& forward_access_nodes,
                   const std::vector<std::unordered_map<int, double>>& backward_access_nodes,
                   int settled_limit)
    : CHGraph(nodes_count, ranks, forward_graph, backward_graph, shortcuts, original_graph, settled_limit),
      transit_nodes(transit_nodes),
      tnr_maps_built_(true),
      distance_table(distance_table),
      forward_access_nodes(forward_access_nodes),
      backward_access_nodes(backward_access_nodes) {
    transit_nodes_vec_.assign(this->transit_nodes.begin(), this->transit_nodes.end());
    num_transit = static_cast<int>(transit_nodes_vec_.size());
    transit_node_to_local_idx.assign(this->nodes_count, -1);
    for (int i = 0; i < num_transit; ++i) {
        const int tn = transit_nodes_vec_[i];
        if (tn >= 0 && tn < this->nodes_count) {
            transit_node_to_local_idx[tn] = i;
        }
    }

    build_transit_tables();
    // Preserve loaded distance_table values as authoritative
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
    for (int i = 0; i < num_transit; ++i) {
        transit_node_to_local_idx[transit_nodes_vec_[i]] = i;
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
    up_bwd_parent_.assign(kk, -1);
    if (num_transit == 0) {
        return;
    }

    std::vector<double> up_fwd_dist(kk, kInf);
    std::vector<double> up_bwd_dist(kk, kInf);
    std::vector<HeapEntry> heap;
    const std::greater<HeapEntry> compare;

    const int* fwd_off = fwd_offsets_.data();
    const CHEdge* fwd_e = fwd_edges_.data();
    const int* bwd_off = bwd_offsets_.data();
    const CHEdge* bwd_e = bwd_edges_.data();

    // All transit nodes hold the highest ranks in the CH, so every upward CH path between
    // transit nodes stays entirely within the small `num_transit`-node transit subgraph.
    for (int i = 0; i < num_transit; ++i) {
        const size_t base = static_cast<size_t>(i) * k;

        // Forward upward Dijkstra inside transit subgraph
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
            const int u = transit_nodes_vec_[u_loc];
            for (int ei = fwd_off[u], end = fwd_off[u + 1]; ei < end; ++ei) {
                const int v_loc = transit_node_to_local_idx[fwd_e[ei].target];
                if (v_loc == -1) {
                    continue;
                }
                const double nd = d + fwd_e[ei].weight;
                if (nd < up_fwd_dist[base + v_loc]) {
                    up_fwd_dist[base + v_loc] = nd;
                    up_fwd_parent_[base + v_loc] = u_loc;
                    heap.push_back({nd, v_loc});
                    std::push_heap(heap.begin(), heap.end(), compare);
                }
            }
        }

        // Backward upward Dijkstra inside transit subgraph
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
            const int v = transit_nodes_vec_[v_loc];
            for (int ei = bwd_off[v], end = bwd_off[v + 1]; ei < end; ++ei) {
                const int u_loc = transit_node_to_local_idx[bwd_e[ei].target];
                if (u_loc == -1) {
                    continue;
                }
                const double nd = d + bwd_e[ei].weight;
                if (nd < up_bwd_dist[base + u_loc]) {
                    up_bwd_dist[base + u_loc] = nd;
                    up_bwd_parent_[base + u_loc] = v_loc;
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

    std::vector<std::vector<std::pair<int, double>>> fwd_lists;
    std::vector<std::vector<std::pair<int, double>>> bwd_lists;
    std::vector<std::vector<int>> fwd_cones(nodes_count);
    std::vector<std::vector<int>> bwd_cones(nodes_count);
    if (compute_access_nodes) {
        fwd_lists.resize(nodes_count);
        bwd_lists.resize(nodes_count);
    }

    const int* fwd_off = fwd_offsets_.data();
    const CHEdge* fwd_e = fwd_edges_.data();
    const int* bwd_off = bwd_offsets_.data();
    const CHEdge* bwd_e = bwd_edges_.data();
    const int* tn_idx = transit_node_to_local_idx.data();
    const double* dt = distance_table_flat.data();

    auto worker = [&](int begin_node, int end_node) {
        std::vector<double> dist(nodes_count, kInf);
        std::vector<uint32_t> seen(nodes_count, 0);
        uint32_t stamp = 0;
        std::vector<HeapEntry> heap;
        std::vector<std::pair<int, double>> raw_access;
        std::vector<std::pair<int, double>> pruned;
        const std::greater<HeapEntry> compare;

        auto run_cone = [&](int start_node, bool forward, SpaceMask& mask,
                            std::vector<int>& out_cone,
                            std::vector<std::pair<int, double>>* out_list) {
            const int start_tn = tn_idx[start_node];
            if (start_tn != -1) {
                mask = {0, 0};
                out_cone.clear();
                if (out_list != nullptr) {
                    out_list->clear();
                    out_list->emplace_back(start_tn, 0.0);
                }
                return;
            }

            if (++stamp == 0) {
                std::fill(seen.begin(), seen.end(), 0);
                stamp = 1;
            }
            const int* off = forward ? fwd_off : bwd_off;
            const CHEdge* edges = forward ? fwd_e : bwd_e;

            dist[start_node] = 0.0;
            seen[start_node] = stamp;
            heap.clear();
            heap.push_back({0.0, start_node});
            raw_access.clear();
            out_cone.clear();
            uint64_t lo = 0;
            uint64_t hi = 0;

            while (!heap.empty()) {
                std::pop_heap(heap.begin(), heap.end(), compare);
                const auto [d, u] = heap.back();
                heap.pop_back();
                if (d > dist[u]) {
                    continue;
                }
                const int u_tn = tn_idx[u];
                if (u_tn != -1) {
                    if (out_list != nullptr) {
                        raw_access.emplace_back(u_tn, d);
                    }
                    continue;
                }
                // Stall-on-Demand: if a higher-rank neighbor already reaches u strictly
                // shorter, u cannot lie on any optimal upward path to a transit node or
                // local meeting node.
                const int* opp_off = forward ? bwd_off : fwd_off;
                const CHEdge* opp_edges = forward ? bwd_e : fwd_e;
                bool stalled = false;
                for (int ei = opp_off[u], end = opp_off[u + 1]; ei < end; ++ei) {
                    const auto& oe = opp_edges[ei];
                    if (seen[oe.target] == stamp && dist[oe.target] + oe.weight < d - 1e-12) {
                        stalled = true;
                        break;
                    }
                }
                if (stalled) {
                    continue;
                }
                set_mask_bit(lo, hi, u);
                out_cone.push_back(u);
                for (int ei = off[u], end = off[u + 1]; ei < end; ++ei) {
                    const auto& e = edges[ei];
                    const double nd = d + e.weight;
                    if (seen[e.target] != stamp || nd < dist[e.target]) {
                        seen[e.target] = stamp;
                        dist[e.target] = nd;
                        heap.push_back({nd, e.target});
                        std::push_heap(heap.begin(), heap.end(), compare);
                    }
                }
            }
            std::sort(out_cone.begin(), out_cone.end());
            mask = {lo, hi};

            if (out_list != nullptr) {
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
                *out_list = pruned;
            }
        };

        for (int u = begin_node; u < end_node; ++u) {
            run_cone(u, true, fwd_space_mask_[u], fwd_cones[u], compute_access_nodes ? &fwd_lists[u] : nullptr);
            run_cone(u, false, bwd_space_mask_[u], bwd_cones[u], compute_access_nodes ? &bwd_lists[u] : nullptr);
        }
    };

    unsigned int num_threads = 1;
    if (nodes_count >= 2048) {
        num_threads = std::min(32u, std::max(1u, std::thread::hardware_concurrency()));
    } else if (nodes_count >= 1024) {
        num_threads = std::min(8u, std::max(1u, std::thread::hardware_concurrency()));
    }
    if (num_threads == 1) {
        worker(0, nodes_count);
    } else {
        std::vector<std::thread> threads;
        threads.reserve(num_threads);
        const int chunk = (nodes_count + static_cast<int>(num_threads) - 1) / static_cast<int>(num_threads);
        for (unsigned int t = 0; t < num_threads; ++t) {
            const int begin_node = static_cast<int>(t) * chunk;
            const int end_node = std::min(nodes_count, begin_node + chunk);
            if (begin_node < end_node) {
                threads.emplace_back(worker, begin_node, end_node);
            }
        }
        for (auto& th : threads) {
            th.join();
        }
    }

    // Pack exact sorted search-space cones into flat CSR arrays
    fwd_cone_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    bwd_cone_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    size_t total_fc = 0;
    size_t total_bc = 0;
    for (int u = 0; u < nodes_count; ++u) {
        total_fc += fwd_cones[u].size();
        total_bc += bwd_cones[u].size();
    }
    fwd_cone_nodes_.clear();
    bwd_cone_nodes_.clear();
    fwd_cone_nodes_.reserve(total_fc);
    bwd_cone_nodes_.reserve(total_bc);
    for (int u = 0; u < nodes_count; ++u) {
        fwd_cone_offsets_[u] = static_cast<int>(fwd_cone_nodes_.size());
        fwd_cone_nodes_.insert(fwd_cone_nodes_.end(), fwd_cones[u].begin(), fwd_cones[u].end());
        bwd_cone_offsets_[u] = static_cast<int>(bwd_cone_nodes_.size());
        bwd_cone_nodes_.insert(bwd_cone_nodes_.end(), bwd_cones[u].begin(), bwd_cones[u].end());
    }
    fwd_cone_offsets_[nodes_count] = static_cast<int>(fwd_cone_nodes_.size());
    bwd_cone_offsets_[nodes_count] = static_cast<int>(bwd_cone_nodes_.size());

    if (compute_access_nodes) {
        fwd_access_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
        bwd_access_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
        size_t total_f = 0;
        size_t total_b = 0;
        for (int u = 0; u < nodes_count; ++u) {
            total_f += fwd_lists[u].size();
            total_b += bwd_lists[u].size();
        }
        fwd_access_entries_.clear();
        bwd_access_entries_.clear();
        fwd_access_entries_.reserve(total_f);
        bwd_access_entries_.reserve(total_b);
        for (int u = 0; u < nodes_count; ++u) {
            fwd_access_offsets_[u] = static_cast<int>(fwd_access_entries_.size());
            fwd_access_entries_.insert(fwd_access_entries_.end(), fwd_lists[u].begin(), fwd_lists[u].end());
            bwd_access_offsets_[u] = static_cast<int>(bwd_access_entries_.size());
            bwd_access_entries_.insert(bwd_access_entries_.end(), bwd_lists[u].begin(), bwd_lists[u].end());
        }
        fwd_access_offsets_[nodes_count] = static_cast<int>(fwd_access_entries_.size());
        bwd_access_offsets_[nodes_count] = static_cast<int>(bwd_access_entries_.size());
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

std::optional<GraphResult> TNRGraph::local_search(const std::vector<std::pair<int, double>>& origin_entries,
                                                  const std::vector<std::pair<int, double>>& dest_entries,
                                                  double upper_bound,
                                                  bool length_only) const {
    const uint32_t stamp = next_query_stamp(total_nodes_count_);
    QueryNodeState* fwd = query_fwd_state_.data();
    QueryNodeState* bwd = query_bwd_state_.data();
    auto& fwd_open = query_fwd_open_;
    auto& bwd_open = query_bwd_open_;
    fwd_open.clear();
    bwd_open.clear();
    const std::greater<QueryQueueItem> compare;

    double best_dist = upper_bound;
    int meeting_node = -1;

    for (const auto& [oid, odist] : origin_entries) {
        if (fwd[oid].stamp != stamp || odist < fwd[oid].dist) {
            fwd[oid] = {odist, -1, stamp};
            if (odist <= best_dist) {
                fwd_open.push_back({odist, oid});
                std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
            }
        }
    }
    for (const auto& [did, ddist] : dest_entries) {
        if (bwd[did].stamp != stamp || ddist < bwd[did].dist) {
            bwd[did] = {ddist, -1, stamp};
            if (ddist <= best_dist) {
                bwd_open.push_back({ddist, did});
                std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
            }
        }
        if (fwd[did].stamp == stamp) {
            const double cand = fwd[did].dist + ddist;
            if (cand < best_dist) {
                best_dist = cand;
                meeting_node = did;
            }
        }
    }

    const int* fwd_off = fwd_offsets_.data();
    const CHEdge* fwd_e = fwd_edges_.data();
    const int* bwd_off = bwd_offsets_.data();
    const CHEdge* bwd_e = bwd_edges_.data();
    const int* tn_idx = transit_node_to_local_idx.data();

    while (!fwd_open.empty() || !bwd_open.empty()) {
        if (!fwd_open.empty()) {
            std::pop_heap(fwd_open.begin(), fwd_open.end(), compare);
            const auto [cur_d, u] = fwd_open.back();
            fwd_open.pop_back();

            if (cur_d > best_dist) {
                fwd_open.clear();
            } else if (cur_d <= fwd[u].dist && (u >= nodes_count || tn_idx[u] == -1)) {
                if (u < nodes_count) {
                    bool stalled = false;
                    for (int ei = bwd_off[u], end = bwd_off[u + 1]; ei < end; ++ei) {
                        const auto& e = bwd_e[ei];
                        if (fwd[e.target].stamp == stamp && fwd[e.target].dist + e.weight < cur_d - 1e-12) {
                            stalled = true;
                            break;
                        }
                    }
                    if (!stalled) {
                        for (int ei = fwd_off[u], end = fwd_off[u + 1]; ei < end; ++ei) {
                            const auto& e = fwd_e[ei];
                            const double nd = cur_d + e.weight;
                            if (fwd[e.target].stamp != stamp || nd < fwd[e.target].dist) {
                                fwd[e.target] = {nd, u, stamp};
                                if (bwd[e.target].stamp == stamp) {
                                    const double tot = nd + bwd[e.target].dist;
                                    if (tot < best_dist) {
                                        best_dist = tot;
                                        meeting_node = e.target;
                                    }
                                }
                                if (nd <= best_dist) {
                                    fwd_open.push_back({nd, e.target});
                                    std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
                                }
                            }
                        }
                    }
                } else {
                    for (const auto& [v, w] : added_out_[u - nodes_count]) {
                        const double nd = cur_d + w;
                        if (fwd[v].stamp != stamp || nd < fwd[v].dist) {
                            fwd[v] = {nd, u, stamp};
                            if (bwd[v].stamp == stamp) {
                                const double tot = nd + bwd[v].dist;
                                if (tot < best_dist) {
                                    best_dist = tot;
                                    meeting_node = v;
                                }
                            }
                            if (nd <= best_dist) {
                                fwd_open.push_back({nd, v});
                                std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
                            }
                        }
                    }
                }
            }
        }

        if (!bwd_open.empty()) {
            std::pop_heap(bwd_open.begin(), bwd_open.end(), compare);
            const auto [cur_d, v] = bwd_open.back();
            bwd_open.pop_back();

            if (cur_d > best_dist) {
                bwd_open.clear();
            } else if (cur_d <= bwd[v].dist && (v >= nodes_count || tn_idx[v] == -1)) {
                if (v < nodes_count) {
                    bool stalled = false;
                    for (int ei = fwd_off[v], end = fwd_off[v + 1]; ei < end; ++ei) {
                        const auto& e = fwd_e[ei];
                        if (bwd[e.target].stamp == stamp && bwd[e.target].dist + e.weight < cur_d - 1e-12) {
                            stalled = true;
                            break;
                        }
                    }
                    if (!stalled) {
                        for (int ei = bwd_off[v], end = bwd_off[v + 1]; ei < end; ++ei) {
                            const auto& e = bwd_e[ei];
                            const double nd = cur_d + e.weight;
                            if (bwd[e.target].stamp != stamp || nd < bwd[e.target].dist) {
                                bwd[e.target] = {nd, v, stamp};
                                if (fwd[e.target].stamp == stamp) {
                                    const double tot = fwd[e.target].dist + nd;
                                    if (tot < best_dist) {
                                        best_dist = tot;
                                        meeting_node = e.target;
                                    }
                                }
                                if (nd <= best_dist) {
                                    bwd_open.push_back({nd, e.target});
                                    std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
                                }
                            }
                        }
                    }
                } else {
                    for (const auto& [u, w] : added_out_[v - nodes_count]) {
                        const double nd = cur_d + w;
                        if (bwd[u].stamp != stamp || nd < bwd[u].dist) {
                            bwd[u] = {nd, v, stamp};
                            if (fwd[u].stamp == stamp) {
                                const double tot = fwd[u].dist + nd;
                                if (tot < best_dist) {
                                    best_dist = tot;
                                    meeting_node = u;
                                }
                            }
                            if (nd <= best_dist) {
                                bwd_open.push_back({nd, u});
                                std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
                            }
                        }
                    }
                }
            }
        }

        const double fwd_min = fwd_open.empty() ? kInf : fwd_open.front().dist;
        const double bwd_min = bwd_open.empty() ? kInf : bwd_open.front().dist;
        if (fwd_min > best_dist && bwd_min > best_dist) {
            break;
        }
    }

    if (meeting_node == -1) {
        return std::nullopt;
    }
    if (length_only) {
        return GraphResult{{}, best_dist};
    }
    return GraphResult{reconstruct_ch_path_from_state(meeting_node), best_dist};
}

bool TNRGraph::reconstruct_access_leg(int start_node,
                                      int target_transit,
                                      double target_dist,
                                      bool forward,
                                      std::vector<int>& out_contracted) const {
    out_contracted.clear();
    if (start_node == target_transit) {
        out_contracted.push_back(start_node);
        return true;
    }
    if (start_node < 0 || start_node >= nodes_count) {
        return false;
    }

    const uint32_t stamp = next_query_stamp(nodes_count);
    QueryNodeState* st = query_fwd_state_.data();
    auto& open = query_fwd_open_;
    open.clear();
    const std::greater<QueryQueueItem> compare;

    const int* off = forward ? fwd_offsets_.data() : bwd_offsets_.data();
    const CHEdge* edges = forward ? fwd_edges_.data() : bwd_edges_.data();
    const int* tn_idx = transit_node_to_local_idx.data();
    const double limit = target_dist + 1e-9;

    st[start_node] = {0.0, -1, stamp};
    open.push_back({0.0, start_node});

    bool found = false;
    while (!open.empty()) {
        std::pop_heap(open.begin(), open.end(), compare);
        const auto [cur_d, u] = open.back();
        open.pop_back();
        if (cur_d > limit) {
            break;
        }
        if (cur_d > st[u].dist) {
            continue;
        }
        if (u == target_transit) {
            found = true;
            break;
        }
        if (tn_idx[u] != -1) {
            continue;
        }
        for (int ei = off[u], end = off[u + 1]; ei < end; ++ei) {
            const auto& e = edges[ei];
            const double nd = cur_d + e.weight;
            if (nd <= limit && (st[e.target].stamp != stamp || nd < st[e.target].dist)) {
                st[e.target] = {nd, u, stamp};
                open.push_back({nd, e.target});
                std::push_heap(open.begin(), open.end(), compare);
            }
        }
    }
    if (!found) {
        return false;
    }
    for (int cur = target_transit; cur != -1; cur = st[cur].parent) {
        out_contracted.push_back(cur);
    }
    if (forward) {
        std::reverse(out_contracted.begin(), out_contracted.end());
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
    if (meeting_local == -1) {
        return std::nullopt;
    }
    if (std::abs(transit_ch_dist_[idx] - distance_table_flat[idx]) > 1e-9) {
        return std::nullopt;
    }

    const int tf = transit_nodes_vec_[tf_local];
    const int tb = transit_nodes_vec_[tb_local];

    std::vector<int> leg_fwd;
    if (!reconstruct_access_leg(origin_node, tf, df, true, leg_fwd)) {
        return std::nullopt;
    }
    std::vector<int> leg_bwd;
    if (!reconstruct_access_leg(dest_node, tb, db, false, leg_bwd)) {
        return std::nullopt;
    }

    // Build the transit-to-transit contracted CH path directly from precomputed parents
    std::vector<int> contracted_path = std::move(leg_fwd);
    if (tf_local != tb_local) {
        std::vector<int> mid_fwd;
        const size_t f_base = static_cast<size_t>(tf_local) * num_transit;
        for (int cur = meeting_local; cur != tf_local && cur != -1; cur = up_fwd_parent_[f_base + cur]) {
            mid_fwd.push_back(transit_nodes_vec_[cur]);
        }
        std::reverse(mid_fwd.begin(), mid_fwd.end());
        contracted_path.insert(contracted_path.end(), mid_fwd.begin(), mid_fwd.end());

        const size_t b_base = static_cast<size_t>(tb_local) * num_transit;
        for (int cur = up_bwd_parent_[b_base + meeting_local]; cur != -1; cur = up_bwd_parent_[b_base + cur]) {
            contracted_path.push_back(transit_nodes_vec_[cur]);
        }
    }
    // `leg_bwd` starts with `tb`, which is already `contracted_path.back()`
    if (leg_bwd.size() > 1) {
        contracted_path.insert(contracted_path.end(), leg_bwd.begin() + 1, leg_bwd.end());
    }

    std::vector<int> path;
    path.reserve(contracted_path.size() * 2);
    for (size_t i = 0; i + 1 < contracted_path.size(); ++i) {
        unpack_edge_into(contracted_path[i], contracted_path[i + 1], path);
    }
    path.push_back(contracted_path.back());
    return path;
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

GraphResult TNRGraph::search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) const {
    // Fast zero-allocation path for plain single-node queries on base nodes (< nodes_count)
    if (std::holds_alternative<int>(origin_id) && std::holds_alternative<int>(destination_id)) {
        const int s = std::get<int>(origin_id);
        const int t = std::get<int>(destination_id);
        check_node_id(s, total_nodes_count_, "Origin node");
        check_node_id(t, total_nodes_count_, "Destination node");
        if (s < nodes_count && t < nodes_count) {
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

            // Exact Arz-Luxen-Sanders search-space locality filter:
            // fast 128-bit mask check followed by exact sorted-cone intersection.
            bool local_overlap =
                ((fwd_space_mask_[s].lo & bwd_space_mask_[t].lo) |
                 (fwd_space_mask_[s].hi & bwd_space_mask_[t].hi)) != 0;
            if (local_overlap) {
                const int fc_start = fwd_cone_offsets_[s];
                const int fc_len = fwd_cone_offsets_[s + 1] - fc_start;
                const int bc_start = bwd_cone_offsets_[t];
                const int bc_len = bwd_cone_offsets_[t + 1] - bc_start;
                local_overlap = sorted_ranges_intersect(
                    fwd_cone_nodes_.data() + fc_start, fc_len,
                    bwd_cone_nodes_.data() + bc_start, bc_len);
            }

            if (local_overlap) {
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
    }

    auto origin_entries = check_node_input(origin_id, total_nodes_count_, "Origin");
    auto dest_entries = check_node_input(destination_id, total_nodes_count_, "Destination");
    return search_entries(origin_entries, dest_entries, length_only);
}

GraphResult TNRGraph::search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                                     const std::vector<std::pair<int, double>>& dest_entries,
                                     bool length_only) const {
    if (origin_entries.size() == 1 && dest_entries.size() == 1 &&
        origin_entries[0].second == 0.0 && dest_entries[0].second == 0.0 &&
        origin_entries[0].first < nodes_count && dest_entries[0].first < nodes_count) {
        return search(NodeIdVariant(origin_entries[0].first), NodeIdVariant(dest_entries[0].first), length_only);
    }

    const uint32_t acc_stamp = next_access_stamp();
    AccessBest* f_best = query_f_best_.data();
    AccessBest* b_best = query_b_best_.data();
    auto& f_active = query_f_active_;
    auto& b_active = query_b_active_;
    f_active.clear();
    b_active.clear();

    SpaceMask f_mask{0, 0};
    SpaceMask b_mask{0, 0};
    bool has_added_node = false;

    auto collect_added_access = [&](int start_node, double offset, bool forward,
                                    AccessBest* best_arr, std::vector<int>& active_list) {
        const uint32_t stamp = next_query_stamp(total_nodes_count_);
        QueryNodeState* st = query_fwd_state_.data();
        auto& open = query_fwd_open_;
        open.clear();
        const std::greater<QueryQueueItem> compare;
        const int* off = forward ? fwd_offsets_.data() : bwd_offsets_.data();
        const CHEdge* edges = forward ? fwd_edges_.data() : bwd_edges_.data();
        const int* tn_idx = transit_node_to_local_idx.data();

        st[start_node] = {0.0, -1, stamp};
        open.push_back({0.0, start_node});
        while (!open.empty()) {
            std::pop_heap(open.begin(), open.end(), compare);
            const auto [d, u] = open.back();
            open.pop_back();
            if (d > st[u].dist) {
                continue;
            }
            if (u < nodes_count && tn_idx[u] != -1) {
                const int loc = tn_idx[u];
                const double tot = offset + d;
                if (best_arr[loc].stamp != acc_stamp) {
                    active_list.push_back(loc);
                    best_arr[loc] = {tot, start_node, d, acc_stamp};
                } else if (tot < best_arr[loc].total) {
                    best_arr[loc] = {tot, start_node, d, acc_stamp};
                }
                continue;
            }
            if (u < nodes_count) {
                for (int ei = off[u], end = off[u + 1]; ei < end; ++ei) {
                    const auto& e = edges[ei];
                    const double nd = d + e.weight;
                    if (st[e.target].stamp != stamp || nd < st[e.target].dist) {
                        st[e.target] = {nd, u, stamp};
                        open.push_back({nd, e.target});
                        std::push_heap(open.begin(), open.end(), compare);
                    }
                }
            } else {
                for (const auto& [v, w] : added_out_[u - nodes_count]) {
                    const double nd = d + w;
                    if (st[v].stamp != stamp || nd < st[v].dist) {
                        st[v] = {nd, u, stamp};
                        open.push_back({nd, v});
                        std::push_heap(open.begin(), open.end(), compare);
                    }
                }
            }
        }
    };

    for (const auto& [s, d_s] : origin_entries) {
        if (s < nodes_count) {
            f_mask.lo |= fwd_space_mask_[s].lo;
            f_mask.hi |= fwd_space_mask_[s].hi;
            for (int fi = fwd_access_offsets_[s], end = fwd_access_offsets_[s + 1]; fi < end; ++fi) {
                const auto [loc, df] = fwd_access_entries_[fi];
                const double tot = d_s + df;
                if (f_best[loc].stamp != acc_stamp) {
                    f_active.push_back(loc);
                    f_best[loc] = {tot, s, df, acc_stamp};
                } else if (tot < f_best[loc].total) {
                    f_best[loc] = {tot, s, df, acc_stamp};
                }
            }
        } else {
            has_added_node = true;
            collect_added_access(s, d_s, true, f_best, f_active);
        }
    }

    for (const auto& [t, d_t] : dest_entries) {
        if (t < nodes_count) {
            b_mask.lo |= bwd_space_mask_[t].lo;
            b_mask.hi |= bwd_space_mask_[t].hi;
            for (int bi = bwd_access_offsets_[t], end = bwd_access_offsets_[t + 1]; bi < end; ++bi) {
                const auto [loc, db] = bwd_access_entries_[bi];
                const double tot = d_t + db;
                if (b_best[loc].stamp != acc_stamp) {
                    b_active.push_back(loc);
                    b_best[loc] = {tot, t, db, acc_stamp};
                } else if (tot < b_best[loc].total) {
                    b_best[loc] = {tot, t, db, acc_stamp};
                }
            }
        } else {
            has_added_node = true;
            collect_added_access(t, d_t, false, b_best, b_active);
        }
    }

    double best_dist = kInf;
    int direct_node = -1;
    for (const auto& [oid, odist] : origin_entries) {
        for (const auto& [did, ddist] : dest_entries) {
            if (oid == did && odist + ddist < best_dist) {
                best_dist = odist + ddist;
                direct_node = oid;
            }
        }
    }

    int best_tf = -1;
    int best_tb = -1;
    const double* dt = distance_table_flat.data();
    for (const int tf_loc : f_active) {
        const double df_tot = f_best[tf_loc].total;
        const double* dt_row = dt + static_cast<size_t>(tf_loc) * num_transit;
        for (const int tb_loc : b_active) {
            const double tot = df_tot + dt_row[tb_loc] + b_best[tb_loc].total;
            if (tot < best_dist) {
                best_dist = tot;
                best_tf = tf_loc;
                best_tb = tb_loc;
                direct_node = -1;
            }
        }
    }

    // Exact multi-terminal locality filter: fast union 128-bit mask check, then per-pair
    // 128-bit mask + sorted-cone merge so bloom-filter collisions never trigger local CH.
    bool local_overlap = has_added_node;
    if (!local_overlap && (((f_mask.lo & b_mask.lo) | (f_mask.hi & b_mask.hi)) != 0)) {
        for (const auto& [s, _ds] : origin_entries) {
            const SpaceMask sm = fwd_space_mask_[s];
            if (((sm.lo & b_mask.lo) | (sm.hi & b_mask.hi)) == 0) {
                continue;
            }
            const int fc_start = fwd_cone_offsets_[s];
            const int fc_len = fwd_cone_offsets_[s + 1] - fc_start;
            for (const auto& [t, _dt] : dest_entries) {
                const SpaceMask tm = bwd_space_mask_[t];
                if (((sm.lo & tm.lo) | (sm.hi & tm.hi)) == 0) {
                    continue;
                }
                const int bc_start = bwd_cone_offsets_[t];
                const int bc_len = bwd_cone_offsets_[t + 1] - bc_start;
                if (sorted_ranges_intersect(
                        fwd_cone_nodes_.data() + fc_start, fc_len,
                        bwd_cone_nodes_.data() + bc_start, bc_len)) {
                    local_overlap = true;
                    break;
                }
            }
            if (local_overlap) {
                break;
            }
        }
    }

    if (local_overlap) {
        auto local_res = local_search(origin_entries, dest_entries, best_dist, length_only);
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
    if (direct_node != -1) {
        return {{direct_node}, best_dist};
    }
    if (best_tf != -1 && best_tb != -1 && !has_added_node) {
        auto path = reconstruct_transit_path(
            f_best[best_tf].endpoint, best_tf, f_best[best_tf].leg_dist,
            best_tb, b_best[best_tb].leg_dist, b_best[best_tb].endpoint);
        if (path.has_value()) {
            return {std::move(path.value()), best_dist};
        }
    }
    return CHGraph::search_entries(origin_entries, dest_entries, false);
}
