#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <deque>
#include <limits>
#include <optional>
#include <span>
#include <utility>
#include <vector>

#include "graph_reducer.hpp"
#include "search_buffers.hpp"
#include "searches_in_chain.hpp"

// Outer execution framework for running any shortest-path search engine on a
// reduced Graph (one or two levels).
//
// Each routing algorithm passes a search lambda operating on a dense CSR graph
// (0..K-1 when reduced, 0..N-1 when unreduced). This header handles:
//   1. Bounded intra-chain search when origin and destination share a chain.
//   2. Zero-allocation boundary projection onto kept nodes (0..K-1) via
//      StampedBoundaryMap, supporting both stored and searched boundary routes.
//   3. Recursive descent into a dense K_1-node second_level_graph_ when enabled.
//   4. Path expansion (origin leg, kept edges/nodes, destination leg).

struct ReducedQueryOptions {
    bool length_only = false;
    bool allow_negative_weights = false;
    // Maximum number of higher levels to descend from the caller graph (-1 = all available levels,
    // 0 = stay on level 1, 1 = descend to level 2, k = descend up to level k + 1).
    int max_descent_levels = -1;
};

struct SearchOutput {
    double length = std::numeric_limits<double>::infinity();
    int first_node = -1;
    int last_node = -1;
    std::vector<int32_t> edge_ids;
    std::vector<int> node_path;
};

// Reusable per-thread scratch space for boundary projection and same-chain search.
struct ReducedQueryScratch {
    // Per-recursion-depth reusable boundary maps (depth 0 = L1, depth 1 = L2, depth 2+ = nested A*).
    // std::deque guarantees reference stability across resize() during recursive descent.
    std::deque<std::pair<StampedBoundaryMap, StampedBoundaryMap>> boundary_stack;
    size_t depth = 0;

    // Reusable root entry buffers for depth 0 (avoids per-query heap allocations).
    std::vector<std::pair<int, double>> root_orig;
    std::vector<std::pair<int, double>> root_dest;

    // Reusable scratch for search_same_chain_intra.
    std::vector<uint32_t> dest_chain_stamp;
    std::vector<uint32_t> shared_chain_stamp;
    std::vector<double> dest_chain_min_d;
    std::vector<double> orig_chain_min_d;
    uint32_t chain_stamp_val = 0;
    std::vector<std::pair<int, double>> sc_orig;
    std::vector<std::pair<int, double>> sc_dest;
    std::vector<double> sc_dest_dist;
    std::vector<uint32_t> sc_dest_stamp;
    uint32_t sc_dest_stamp_val = 0;
    StampedNodeStates<SearchNodeState> sc_states;
    std::vector<std::pair<double, int>> sc_open;
};

inline bool entries_share_chain(std::span<const int32_t> chain_ids,
                                const std::vector<std::pair<int, double>>& orig_entries,
                                const std::vector<std::pair<int, double>>& dest_entries) {
    if (chain_ids.empty() || orig_entries.empty() || dest_entries.empty()) {
        return false;
    }
    const int n = static_cast<int>(chain_ids.size());
    for (const auto& [oid, _] : orig_entries) {
        if (oid < 0 || oid >= n) {
            continue;
        }
        const int32_t oc = chain_ids[oid];
        if (oc < 0) {
            continue;
        }
        for (const auto& [did, __] : dest_entries) {
            if (did >= 0 && did < n && chain_ids[did] == oc) {
                return true;
            }
        }
    }
    return false;
}

inline void populate_kept_boundary_map(const GraphReducer& level,
                                       const CsrGraph& base_graph,
                                       const CsrGraph& reduced_csr,
                                       const std::vector<std::pair<int, double>>& input_entries,
                                       bool inverse,
                                       bool length_only,
                                       StampedBoundaryMap& out_map) {
    const auto is_red = level.get_is_reduced_internal();
    const auto& reduction = level.get_reduction();
    const bool has_routes = reduction->has_routes_to_the_boundary();
    const auto& node_to_kept = level.get_node_to_kept_id();
    out_map.reset(level.get_kept_node_ids().size());

    const auto r_off = has_routes ? reduced_csr.all_node_first_edge_ids() : std::span<const int32_t>{};
    const auto r_dst = has_routes ? reduced_csr.all_edge_destination_node_ids() : std::span<const int32_t>{};
    const auto r_w = has_routes ? reduced_csr.all_weights() : std::span<const double>{};

    for (const auto& [nid, start_d] : input_entries) {
        if (!std::isfinite(start_d)) {
            continue;
        }
        if (!is_red[nid]) {
            const int key = node_to_kept[nid];
            if (key >= 0) {
                out_map.relax(key, start_d, nid, -1);
            }
        } else if (has_routes) {
            for (int32_t e = r_off[nid]; e < r_off[nid + 1]; ++e) {
                const double w = r_w[e];
                if (!std::isfinite(w)) {
                    continue;
                }
                const int key = node_to_kept[r_dst[e]];
                if (key >= 0) {
                    out_map.relax(key, start_d + w, nid, e);
                }
            }
        } else {
            for (RouteToTheBoundary& route :
                 find_routes_to_the_boundary(base_graph, *reduction, nid, inverse, inverse && !length_only)) {
                if (!std::isfinite(route.weight)) {
                    continue;
                }
                const int key = node_to_kept[route.kept_node_id];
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

inline void append_origin_leg_from_slot(const CsrGraph& base_graph,
                                        const GraphReduction& reduction,
                                        const BoundarySlot* slot,
                                        int kept_orig_node,
                                        std::vector<int>& out) {
    if (slot == nullptr || slot->orig_node == kept_orig_node) {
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
        std::vector<int> hidden = find_hidden_nodes_between(base_graph, reduction, orig_src, kept_orig_node, chain_id);
        out.insert(out.end(), hidden.begin(), hidden.end());
    }
}

inline void append_dest_leg_from_slot(const GraphReduction& reduction,
                                      const StampedBoundaryMap& dest_map,
                                      const BoundarySlot* slot,
                                      int kept_orig_node,
                                      std::vector<int>& out) {
    if (slot == nullptr || slot->orig_node == kept_orig_node) {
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

inline std::optional<GraphResult> search_same_chain_intra(
    const GraphReducer& level,
    const std::vector<std::pair<int, double>>& orig_entries,
    const std::vector<std::pair<int, double>>& dest_entries,
    bool length_only,
    ReducedQueryScratch& scratch,
    double upper_bound = std::numeric_limits<double>::infinity(),
    size_t* out_scans = nullptr
) {
    if (out_scans != nullptr) {
        *out_scans = 0;
    }
    const auto chain_ids = level.get_reduced_node_chain_ids_internal();
    if (chain_ids.empty() || orig_entries.empty() || dest_entries.empty()) {
        return std::nullopt;
    }
    const size_t n = chain_ids.size();

    scratch.sc_orig.clear();
    scratch.sc_dest.clear();

    if (orig_entries.size() == 1 && dest_entries.size() == 1) {
        const auto [s, d_s] = orig_entries[0];
        const auto [t, d_t] = dest_entries[0];
        if (!std::isfinite(d_s) || !std::isfinite(d_t) || d_s + d_t >= upper_bound) {
            return std::nullopt;
        }
        const int32_t cs = chain_ids[s];
        if (cs < 0 || cs != chain_ids[t]) {
            return std::nullopt;
        }
        if (s == t) {
            return GraphResult{length_only ? std::vector<int>{} : std::vector<int>{s}, d_s + d_t};
        }
        scratch.sc_orig.emplace_back(s, d_s);
        scratch.sc_dest.emplace_back(t, d_t);
    } else {
        if (scratch.dest_chain_stamp.size() < n) {
            scratch.dest_chain_stamp.resize(n, 0);
            scratch.shared_chain_stamp.resize(n, 0);
            scratch.dest_chain_min_d.resize(n, 0.0);
            scratch.orig_chain_min_d.resize(n, 0.0);
        }
        if (++scratch.chain_stamp_val == 0) {
            std::fill(scratch.dest_chain_stamp.begin(), scratch.dest_chain_stamp.end(), 0);
            std::fill(scratch.shared_chain_stamp.begin(), scratch.shared_chain_stamp.end(), 0);
            scratch.chain_stamp_val = 1;
        }
        const uint32_t cstamp = scratch.chain_stamp_val;

        for (const auto& [did, ddist] : dest_entries) {
            if (!std::isfinite(ddist)) {
                continue;
            }
            const int32_t c = chain_ids[did];
            if (c >= 0) {
                if (scratch.dest_chain_stamp[c] != cstamp) {
                    scratch.dest_chain_stamp[c] = cstamp;
                    scratch.dest_chain_min_d[c] = ddist;
                } else if (ddist < scratch.dest_chain_min_d[c]) {
                    scratch.dest_chain_min_d[c] = ddist;
                }
            }
        }
        for (const auto& [oid, odist] : orig_entries) {
            if (!std::isfinite(odist)) {
                continue;
            }
            const int32_t c = chain_ids[oid];
            if (c >= 0 && scratch.dest_chain_stamp[c] == cstamp &&
                odist + scratch.dest_chain_min_d[c] < upper_bound) {
                scratch.sc_orig.emplace_back(oid, odist);
                if (scratch.shared_chain_stamp[c] != cstamp) {
                    scratch.shared_chain_stamp[c] = cstamp;
                    scratch.orig_chain_min_d[c] = odist;
                } else if (odist < scratch.orig_chain_min_d[c]) {
                    scratch.orig_chain_min_d[c] = odist;
                }
            }
        }
        if (scratch.sc_orig.empty()) {
            return std::nullopt;
        }
        for (const auto& [did, ddist] : dest_entries) {
            if (!std::isfinite(ddist)) {
                continue;
            }
            const int32_t c = chain_ids[did];
            if (c >= 0 && scratch.shared_chain_stamp[c] == cstamp &&
                scratch.orig_chain_min_d[c] + ddist < upper_bound) {
                scratch.sc_dest.emplace_back(did, ddist);
            }
        }
        if (scratch.sc_dest.empty()) {
            return std::nullopt;
        }
    }

    // Chain-restricted Dijkstra (touches only reduced nodes in shared chains).
    const CsrGraph& fwd_g = level.edges();
    const auto off = fwd_g.all_node_first_edge_ids();
    const auto dst = fwd_g.all_edge_destination_node_ids();
    const auto wts = fwd_g.all_weights();
    const double inf = std::numeric_limits<double>::infinity();
    const std::greater<> compare;

    if (scratch.sc_dest_stamp.size() < n) {
        scratch.sc_dest_stamp.resize(n, 0);
        scratch.sc_dest_dist.resize(n, 0.0);
    }
    if (++scratch.sc_dest_stamp_val == 0) {
        std::fill(scratch.sc_dest_stamp.begin(), scratch.sc_dest_stamp.end(), 0);
        scratch.sc_dest_stamp_val = 1;
    }
    const uint32_t dst_stamp = scratch.sc_dest_stamp_val;
    double min_dest_d = inf;
    for (const auto& [did, ddist] : scratch.sc_dest) {
        if (scratch.sc_dest_stamp[did] != dst_stamp || ddist < scratch.sc_dest_dist[did]) {
            scratch.sc_dest_stamp[did] = dst_stamp;
            scratch.sc_dest_dist[did] = ddist;
            if (ddist < min_dest_d) {
                min_dest_d = ddist;
            }
        }
    }

    const auto [state, stamp] = scratch.sc_states.acquire(n);
    auto& open_leaves = scratch.sc_open;
    open_leaves.clear();

    double best_dist = upper_bound;
    int best_target = -1;

    for (const auto& [oid, odist] : scratch.sc_orig) {
        const double prev_d = (state[oid].stamp == stamp) ? state[oid].dist : inf;
        if (odist < prev_d) {
            state[oid].dist = odist;
            state[oid].pred = -1;
            state[oid].stamp = stamp;
            if (odist + min_dest_d < best_dist) {
                open_leaves.emplace_back(odist, oid);
                std::push_heap(open_leaves.begin(), open_leaves.end(), compare);
            }
        }
        if (scratch.sc_dest_stamp[oid] == dst_stamp) {
            const double direct = state[oid].dist + scratch.sc_dest_dist[oid];
            if (direct < best_dist) {
                best_dist = direct;
                best_target = oid;
            }
        }
    }

    size_t scans = 0;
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
        ++scans;
        const int32_t u_chain = chain_ids[u];
        for (int32_t e = off[u], end = off[u + 1]; e < end; ++e) {
            const int v = dst[e];
            if (chain_ids[v] != u_chain) {
                continue;
            }
            const double new_d = cur_d + wts[e];
            const double prev_d = (state[v].stamp == stamp) ? state[v].dist : inf;
            if (new_d < prev_d) {
                state[v].dist = new_d;
                state[v].pred = u;
                state[v].stamp = stamp;
                if (scratch.sc_dest_stamp[v] == dst_stamp) {
                    const double tot = new_d + scratch.sc_dest_dist[v];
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
    if (out_scans != nullptr) {
        *out_scans = scans;
    }

    if (best_target == -1 || !std::isfinite(best_dist)) {
        return std::nullopt;
    }
    if (length_only) {
        return GraphResult{{}, best_dist};
    }
    return GraphResult{build_path_from_states(state, stamp, best_target), best_dist};
}

template <typename GraphType, typename SearchFn>
GraphResult run_reduced_entries(
    GraphType& level,
    const std::vector<std::pair<int, double>>& input_orig,
    const std::vector<std::pair<int, double>>& input_dest,
    const ReducedQueryOptions& options,
    int remaining_descent,
    const int32_t* parent_to_orig,
    ReducedQueryScratch& scratch,
    std::optional<size_t>& node_scans,
    SearchFn&& search_fn
) {
    const auto& reduction = level.get_reduction();
    if (!reduction) {
        SearchOutput out = search_fn(level, level.edges(), parent_to_orig, !options.length_only, input_orig, input_dest);
        return {options.length_only ? std::vector<int>{} : std::move(out.node_path), out.length};
    }

    // Negative-weight engines cannot prune via Dijkstra intra-chain or lower bounds.
    if (options.allow_negative_weights &&
        entries_share_chain(level.get_reduced_node_chain_ids_internal(), input_orig, input_dest)) {
        SearchOutput out = search_fn(level, level.edges(), parent_to_orig, !options.length_only, input_orig, input_dest);
        return {options.length_only ? std::vector<int>{} : std::move(out.node_path), out.length};
    }

    level.ensure_kept_graph();

    size_t intra_scans = 0;
    std::optional<GraphResult> intra_res;
    const bool single_pair = (input_orig.size() == 1 && input_dest.size() == 1);
    const double inf = std::numeric_limits<double>::infinity();
    if (!options.allow_negative_weights && single_pair) {
        intra_res = search_same_chain_intra(
            level, input_orig, input_dest, options.length_only, scratch, inf, &intra_scans);
    }

    // Acquire per-depth reusable boundary maps (handles L1 -> L2 recursion and nested A* cleanly).
    const size_t depth = scratch.depth;
    DepthGuard depth_guard{scratch.depth};
    if (scratch.boundary_stack.size() <= depth) {
        scratch.boundary_stack.resize(depth + 1);
    }
    StampedBoundaryMap& orig_map = scratch.boundary_stack[depth].first;
    StampedBoundaryMap& dest_map = scratch.boundary_stack[depth].second;

    populate_kept_boundary_map(
        level, level.edges(), level.get_reduced_graph_csr(), input_orig, false, options.length_only, orig_map);
    populate_kept_boundary_map(
        level, level.edges(), level.get_reduced_inverse_graph_csr(), input_dest, true, options.length_only, dest_map);

    if (orig_map.entries.empty() || dest_map.entries.empty()) {
        if (!options.allow_negative_weights && !single_pair) {
            intra_res = search_same_chain_intra(
                level, input_orig, input_dest, options.length_only, scratch, inf, &intra_scans);
        }
        if (intra_res.has_value()) {
            node_scans = intra_scans;
            return std::move(*intra_res);
        }
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }

    if (!options.allow_negative_weights && intra_res.has_value() &&
        intra_res->length <= orig_map.min_dist + dest_map.min_dist) {
        node_scans = intra_scans;
        return std::move(*intra_res);
    }

    const auto& next_level = level.get_second_level_graph();
    const bool descend =
        (remaining_descent != 0) &&
        next_level != nullptr &&
        next_level->get_reduction() != nullptr;

    double core_dist = inf;
    int first_kept = -1;
    int last_kept = -1;
    std::vector<int32_t> kept_edges;
    std::vector<int> kept_nodes;
    const auto& kept_node_ids = level.get_kept_node_ids();
    const int32_t* my_to_orig = level.get_kept_to_root_orig(parent_to_orig).data();

    try {
        if (descend) {
            const int next_remaining = (remaining_descent > 0) ? (remaining_descent - 1) : -1;
            GraphResult child_res = run_reduced_entries(
                *next_level, orig_map.entries, dest_map.entries, options, next_remaining,
                my_to_orig, scratch, node_scans, search_fn);
            core_dist = child_res.length;
            if (!options.length_only && !child_res.path.empty()) {
                first_kept = child_res.path.front();
                last_kept = child_res.path.back();
                kept_nodes = std::move(child_res.path);
            }
        } else {
            SearchOutput out = search_fn(
                level, level.get_kept_graph(), my_to_orig, !options.length_only, orig_map.entries, dest_map.entries);
            core_dist = out.length;
            first_kept = out.first_node;
            last_kept = out.last_node;
            kept_edges = std::move(out.edge_ids);
            kept_nodes = std::move(out.node_path);
            if (!options.length_only && first_kept < 0 && !kept_nodes.empty()) {
                first_kept = kept_nodes.front();
                last_kept = kept_nodes.back();
            }
        }
    } catch (const PathNotFoundException&) {
        if (!options.allow_negative_weights && !single_pair) {
            intra_res = search_same_chain_intra(
                level, input_orig, input_dest, options.length_only, scratch, inf, &intra_scans);
        }
        if (intra_res.has_value()) {
            node_scans = intra_scans;
            return std::move(*intra_res);
        }
        throw;
    }

    // For multi-entry levels (L2..LN), defer intra-chain search until core_dist is known
    // so chains whose entry/exit distances already exceed core_dist are skipped in O(1).
    if (!options.allow_negative_weights && !single_pair) {
        intra_res = search_same_chain_intra(
            level, input_orig, input_dest, options.length_only, scratch, core_dist, &intra_scans);
    }

    if (intra_scans > 0 && node_scans.has_value()) {
        *node_scans += intra_scans;
    }

    if (intra_res.has_value() && intra_res->length <= core_dist) {
        return std::move(*intra_res);
    }

    if (options.length_only) {
        return {{}, core_dist};
    }

    std::vector<int> path;
    path.reserve(std::max<size_t>(64, (kept_edges.size() + kept_nodes.size() + 4) * 4));
    if (first_kept >= 0) {
        append_origin_leg_from_slot(level.edges(), *reduction, orig_map.find(first_kept), kept_node_ids[first_kept], path);
    }
    if (!kept_edges.empty() || (kept_nodes.empty() && first_kept >= 0)) {
        level.append_expanded_kept_edges(first_kept, kept_edges, path);
    } else if (!kept_nodes.empty()) {
        level.append_expanded_kept_nodes(kept_nodes, path);
    }
    if (last_kept >= 0) {
        append_dest_leg_from_slot(*reduction, dest_map, dest_map.find(last_kept), kept_node_ids[last_kept], path);
    }
    return {std::move(path), core_dist};
}
