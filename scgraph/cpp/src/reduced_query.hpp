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

// run_reduced_entries answers one query of any search on a reduced graph, over any number of
// levels. Each algorithm of graph.cpp gives its search as a function, search_fn.
//
// WHAT IT ANSWERS
//   Each end of a query is a list of "entries": a node id with a start distance, or an exit
//   distance for the destination. An int end is one entry at distance 0 (get_node_entries).
//   The result is the weight of the shortest route from an origin entry to a destination
//   entry, with these distances, and the node ids of this route. The weight is the weight on
//   the graph without reduction. Of two routes with the same weight, the path can be either.
//
// TERMS
//   A reduction hides the "reduced nodes" of a graph. The other nodes are "kept nodes". A
//   "chain" is a group of reduced nodes joined by edges. A "boundary node" of a chain is a kept
//   node with an edge to or from the chain. A contracted edge joins two kept nodes, and stands
//   for the shortest route between them through reduced nodes, its "hidden nodes".
//   A "level" is one reduction, held by one Graph. Level 1 reduces the graph of the caller.
//   Level 2 reduces the kept graph of level 1, and so on (get_second_level_graph).
//   The "kept graph" of a level holds its K kept nodes, with the "kept ids" 0 to K-1 in the
//   order of their node ids. A kept id of level n is a node id of level n + 1.
//   Example, used in every part: a path of 7 nodes, with edges both ways:
//     0-1: 2, 1-2: 3, 2-3: 4, 3-4: 1, 4-5: 2, 5-6: 5
//   A reduction hides nodes 1, 2, 4 and 5. Chain 0 holds nodes 1 and 2, between the boundary
//   nodes 0 and 3. Chain 1 holds 4 and 5, between 3 and 6. Kept ids 0, 1, 2 are nodes 0, 3, 6.
//
// HOW THE DATA IS STORED
//   Each level (GraphReducer in graph_reducer.hpp) holds:
//   - kept_node_ids_, the node id of each kept id, and node_to_kept_id_, the kept id of each
//     node, or -1 for a reduced node;
//   - kept_graph_: for each kept node, the edges of its row of reduced_graph that end at a kept
//     node. Of two edges to one kept node, it keeps the one with the smaller weight.
//     kept_edge_reduction_edge_ids_ gives the edge of reduced_graph that holds its hidden nodes;
//   - get_kept_to_root_orig: the node id in the graph of the caller of each kept id, for A*.
//   A StampedBoundaryMap (search_buffers.hpp) holds the kept nodes that one end reaches. Its
//   slot for a kept id holds the shortest distance from the end, the entry at the other end of
//   this route, and the route: an edge id of a reduced graph, or hidden nodes. Its list `entries`
//   holds the pairs (kept id, distance). They are the ends of the search on the kept nodes.
//   Example: kept_node_ids_ is [0, 3, 6], and node_to_kept_id_ is [0, -1, -1, 1, -1, -1, 2].
//   The kept graph has the rows {1: 9}, {0: 9, 2: 8} and {1: 8}. Its edge from kept id 0 to
//   kept id 1 has the weight 2 + 3 + 4 = 9, and it hides nodes 1 and 2.
//
// HOW A QUERY RUNS
//   run_reduced_entries runs these steps on one level.
//   1. On a level without reduction, search_fn searches the edges of the level, and the query ends.
//   2. When an origin entry and a destination entry are in one chain (entries_share_chain), a
//      search that accepts negative weights searches the edges of the level, and skips steps 3 to 8.
//   3. Search in a chain: search_same_chain_intra runs Dijkstra on the reduced nodes of each chain
//      that holds an origin entry and a destination entry. Step 6 cannot find these routes,
//      because they pass through no kept node.
//   4. Boundary maps: populate_kept_boundary_map gives each end its kept nodes. A kept entry
//      keeps its distance. A reduced entry adds the weight of each of its routes to the boundary.
//      These routes are its row of reduced_graph (reduced_inverse_graph for the destination).
//      On a level that does not store them, find_routes_to_the_boundary searches the chain.
//   5. When a map is empty, the result of step 3 is the answer, or PathNotFoundException is
//      thrown. When the result of step 3 is not above the smallest distance of the origin map
//      plus the smallest distance of the destination map, it is the answer.
//   6. Level search: when remaining_descent is not 0 and the next level has a reduction,
//      run_reduced_entries runs on the next level, with the entries of the two maps as its ends.
//      Otherwise search_fn searches the kept graph, between the entries of the two maps.
//   7. The smaller weight of steps 3 and 6 is the answer. For one origin and one destination,
//      step 3 wins a tie; for multi-entry queries, step 3 requires a strictly shorter route.
//   8. Path expansion: the path starts with the route from the end to the first kept node, from
//      its slot. Each kept id becomes its node id, with the hidden nodes of each kept edge
//      between two of them. The route from the last kept node to the end follows.
//   With several origin entries or several destination entries, as on a higher level, step 3
//   runs later, and step 5 compares nothing. Step 3 then runs after step 6, and skips a chain
//   that cannot give a route shorter than the weight of step 6. It also runs when a map is
//   empty, or when step 6 finds no route.
//   Step 6 goes down one level at each call, and search_fn runs once, on the kept graph of the
//   last level. On the way back, each level runs step 8 on the path returned by the next level.
//   ReducedQueryOptions::max_descent_levels stops the descent: -1 goes down to the last level, and
//   k goes down k levels at most. cached_shortest_path gives 0. A hierarchy on level n gives n - 1.
//   Example on one level: from node 1 to node 5, step 3 finds no chain with both ends. Step 4
//   gives the origin map {0: 2, 1: 7} and the destination map {1: 3, 2: 5}. In step 6, kept id 1
//   is in both maps, at 7 + 3 = 10. Through kept id 0, a route has 2 + 9 + 3 = 14. Step 8 turns
//   the path [1] into [1, 2, 3, 4, 5], with the weight 10.
//   Example on two levels: suppose that level 2 hides its node 1. Level 2 gets the ends
//   {0: 2, 1: 7} and {1: 3, 2: 5}, where node 1 is in chain 0. Each end has two entries, so
//   step 3 waits. Step 4 gives the maps {0: 2, 1: 15} and {0: 12, 1: 5}, and step 6 gives 14.
//   Step 3 then searches chain 0 for a route below 14, and gives the weight 10 and the path
//   [1]. Step 7 keeps 10, and level 1 expands [1] as above.
//
// WHY THE RESULT IS RIGHT
//   A route between two entries stays in the reduced nodes of one chain, or it passes through a
//   kept node. Step 3 finds the shortest route of the first kind. A route of the second kind
//   reaches its first kept node through reduced nodes only, and step 4 gives the shortest such
//   part. Between two kept nodes, the kept graph gives the smallest weight on the graph of the
//   level (graph_reduction.hpp). So step 6 finds the shortest route of the second kind. With
//   weights of 0 or more, such a route is not shorter than the sum of the smallest distances of
//   the two maps, so step 5 is right. A level reduces the kept graph of the level below, so the
//   same reasons hold at each level. The hidden nodes of an edge form a route with the weight of
//   the edge, so the expanded path has the weight of the result.
//   Example: the path 1, 2, 3, 4, 5 has the weight 3 + 4 + 1 + 2 = 10 in the graph of the caller.
//
// THE PURE-PYTHON VERSION
//   GraphReducer.run_with_reduced (scgraph/search/graph_reducer.py) gives the same weights. When an origin
//   node and a destination node share a chain, it runs Dijkstra on the graph of the level alone.

struct ReducedQueryOptions {
    bool weight_only = false;
    bool allow_negative_weights = false;
    // Maximum number of higher levels to descend from the caller graph (-1 = all available levels,
    // 0 = stay on level 1, 1 = descend to level 2, k = descend up to level k + 1).
    int max_descent_levels = -1;
};

struct SearchOutput {
    double weight = std::numeric_limits<double>::infinity();
    int first_node = -1;
    int last_node = -1;
    std::vector<int32_t> edge_ids;
    std::vector<int> node_path;
};

// Reusable per-thread scratch space for boundary projection and same-chain search.
struct ReducedQueryScratch {
    // Per-recursion-depth reusable boundary maps (one slot per active reduction level or nested A* call).
    // std::deque guarantees reference stability across resize() during recursive descent.
    std::deque<std::pair<StampedBoundaryMap, StampedBoundaryMap>> boundary_stack;
    size_t depth = 0;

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
                                       bool weight_only,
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
                 find_routes_to_the_boundary(base_graph, *reduction, nid, inverse, inverse && !weight_only)) {
                if (!std::isfinite(route.weight)) {
                    continue;
                }
                const int key = node_to_kept[route.kept_node_id];
                if (key >= 0) {
                    if (inverse && !weight_only) {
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
    bool weight_only,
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
            return GraphResult{weight_only ? std::vector<int>{} : std::vector<int>{s}, d_s + d_t};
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
    if (weight_only) {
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
        SearchOutput out = search_fn(level, level.edges(), parent_to_orig, !options.weight_only, input_orig, input_dest);
        return {options.weight_only ? std::vector<int>{} : std::move(out.node_path), out.weight};
    }

    // Algorithms that accept negative weights cannot prune with same-chain Dijkstra or lower bounds.
    if (options.allow_negative_weights &&
        entries_share_chain(level.get_reduced_node_chain_ids_internal(), input_orig, input_dest)) {
        SearchOutput out = search_fn(level, level.edges(), parent_to_orig, !options.weight_only, input_orig, input_dest);
        return {options.weight_only ? std::vector<int>{} : std::move(out.node_path), out.weight};
    }

    level.ensure_kept_graph();

    size_t intra_scans = 0;
    std::optional<GraphResult> intra_res;
    const bool single_pair = (input_orig.size() == 1 && input_dest.size() == 1);
    const double inf = std::numeric_limits<double>::infinity();
    if (!options.allow_negative_weights && single_pair) {
        intra_res = search_same_chain_intra(
            level, input_orig, input_dest, options.weight_only, scratch, inf, &intra_scans);
    }

    // Acquire per-depth reusable boundary maps (handles multi-level recursion and nested A* cleanly).
    const size_t depth = scratch.depth;
    DepthGuard depth_guard{scratch.depth};
    if (scratch.boundary_stack.size() <= depth) {
        scratch.boundary_stack.resize(depth + 1);
    }
    StampedBoundaryMap& orig_map = scratch.boundary_stack[depth].first;
    StampedBoundaryMap& dest_map = scratch.boundary_stack[depth].second;

    populate_kept_boundary_map(
        level, level.edges(), level.get_reduced_graph_csr(), input_orig, false, options.weight_only, orig_map);
    populate_kept_boundary_map(
        level, level.edges(), level.get_reduced_inverse_graph_csr(), input_dest, true, options.weight_only, dest_map);

    if (orig_map.entries.empty() || dest_map.entries.empty()) {
        if (!options.allow_negative_weights && !single_pair) {
            intra_res = search_same_chain_intra(
                level, input_orig, input_dest, options.weight_only, scratch, inf, &intra_scans);
        }
        if (intra_res.has_value()) {
            node_scans = intra_scans;
            return std::move(*intra_res);
        }
        throw PathNotFoundException("The origin and destination nodes are not connected.");
    }

    if (!options.allow_negative_weights && intra_res.has_value() &&
        intra_res->weight <= orig_map.min_dist + dest_map.min_dist) {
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
            core_dist = child_res.weight;
            if (!options.weight_only && !child_res.path.empty()) {
                first_kept = child_res.path.front();
                last_kept = child_res.path.back();
                kept_nodes = std::move(child_res.path);
            }
        } else {
            SearchOutput out = search_fn(
                level, level.get_kept_graph(), my_to_orig, !options.weight_only, orig_map.entries, dest_map.entries);
            core_dist = out.weight;
            first_kept = out.first_node;
            last_kept = out.last_node;
            kept_edges = std::move(out.edge_ids);
            kept_nodes = std::move(out.node_path);
            if (!options.weight_only && first_kept < 0 && !kept_nodes.empty()) {
                first_kept = kept_nodes.front();
                last_kept = kept_nodes.back();
            }
        }
    } catch (const PathNotFoundException&) {
        if (!options.allow_negative_weights && !single_pair) {
            intra_res = search_same_chain_intra(
                level, input_orig, input_dest, options.weight_only, scratch, inf, &intra_scans);
        }
        if (intra_res.has_value()) {
            node_scans = intra_scans;
            return std::move(*intra_res);
        }
        throw;
    }

    // For multi-entry queries, defer the same-chain search until core_dist is known so chains
    // whose entry and exit distances already reach core_dist are skipped in O(1).
    if (!options.allow_negative_weights && !single_pair) {
        intra_res = search_same_chain_intra(
            level, input_orig, input_dest, options.weight_only, scratch, core_dist, &intra_scans);
    }

    if (intra_scans > 0 && node_scans.has_value()) {
        *node_scans += intra_scans;
    }

    if (intra_res.has_value() && intra_res->weight <= core_dist) {
        return std::move(*intra_res);
    }

    if (options.weight_only) {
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
