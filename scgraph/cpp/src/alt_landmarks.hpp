#pragma once
#include <array>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <span>
#include <utility>
#include <vector>
#include "csr_graph.hpp"
#include "graph_utils.hpp"

// AltLandmarks holds the landmark distance tables for ALT (A*, Landmarks, and Triangle
// inequality) routing, supporting both unidirectional A* (Graph::alt) and bidirectional A*
// with Goldberg-Harrelson average potentials (Graph::bidirectional_alt).
//
// WHAT IT ANSWERS
//   Given a graph with non-negative edge weights and a set of K landmark nodes
//   L_0, ..., L_{K-1}, the triangle inequality gives a tight, admissible, consistent lower
//   bound on the shortest distance from any node u to any destination node t:
//     h(u, t) = max_l max( d(L_l, t) - d(L_l, u),  d(u, L_l) - d(t, L_l) )
//   Unlike geographic straight-line heuristics (haversine), this bound stays tight around
//   landmasses, one-way detours, multimodal cost ratios, and non-geographic graphs.
//   Example, used in every part: four nodes on a line, edges both ways:
//     0-1: 3, 1-2: 4, 2-3: 5
//   With one landmark L_0 = 0, d(0, .) = [0, 3, 7, 12]. For a query from 1 to 3:
//     h_f(1) = d(0, 3) - d(0, 1) = 12 - 3 = 9 (exact), h_f(2) = 12 - 7 = 5 (exact).
//
// HOW THE DATA IS STORED
//   - On a reduced graph, only kept nodes get rows in the distance tables.
//     `node_to_table_id_[u]` maps a node id to its compact row id in [0, table_size_), or -1
//     for a reduced node. On an unreduced graph, every node gets its own id.
//   - `dist_from_` stores d(L_l, u) in node-major order: `dist_from_[table_id * K + l]`.
//     All K distances of a node sit in contiguous memory so each heuristic check reads
//     consecutive cache lines.
//   - When the searched graph is symmetric on kept nodes (every kept edge u -> v has v -> u
//     with the same weight), `is_symmetric_` is true and `dist_to_` stays empty: `dist_from_`
//     serves both d(L_l, u) and d(u, L_l). On directed graphs, `dist_to_` stores d(u, L_l)
//     in the same node-major layout.
//   - `landmark_ids_` holds the chosen landmark node ids, in selection order.
//
// HOW A RUN GOES
//   Build (AltLandmarks::build):
//   1. Validate num_landmarks >= 1 and verify all edge weights are non-negative (and not NaN).
//   2. Check symmetry of kept-node edges between `search_graph` and `search_inverse_graph`.
//   3. Find weakly connected components of kept nodes, sorted by (-size, first_node_id), and
//      allocate min(num_landmarks, kept_count) landmarks across components by largest
//      remainder so every major component gets landmarks.
//   4. Within each component assigned m landmarks, seed from its smallest node id to find a
//      farthest node L_0, then pick each next landmark as the node maximizing the minimum
//      finite distance to already-chosen landmarks (tie-break: smallest node id). Run forward
//      Dijkstra from each landmark (and reverse Dijkstra when asymmetric) and write the
//      node-major tables.
//   Query:
//   - Any multi-origin dict {(o, s_o)} or multi-destination dict {(t, e_t)} is collapsed once
//     at query start into K-element super-terminal bounds (t_from_L, t_to_L, s_from_L, s_to_L).
//   - Unidirectional `search` evaluates all K landmarks using reusable thread-local scratch
//     buffers and runs A* with key g(v) + h_f(v), stopping when top_key >= best_dist.
//   - Bidirectional `bidirectional_search` selects up to kMaxActiveLandmarks (6) active
//     landmarks with the tightest initial lower bounds between the representative origin and
//     destination (any fixed subset remains admissible and consistent), packs them onto the
//     stack, and uses Goldberg-Harrelson average potentials:
//       p_f(v) = 0.5 * (h_f(v) - h_b(v)),  p_b(v) = -p_f(v)
//     Forward keys are g_f(v) + p_f(v) and backward keys are g_b(v) - p_f(v). The search
//     balances frontiers by expanding the smaller open heap, prunes nodes already settled by
//     the opposite search or exceeding best_dist under the full one-sided bound (g_f + h_f or
//     g_b + h_b), and stops when top_fwd + top_bwd >= best_dist.
//
// WHY THE RESULT IS RIGHT
//   - By the triangle inequality, both h_f and h_b are admissible and consistent on any graph
//     with non-negative weights (terms involving infinite distances are skipped).
//   - With average potentials, shifted edge weights satisfy
//       w - p_f(u) + p_f(v) = 0.5*(w - h_f(u) + h_f(v)) + 0.5*(w + h_b(u) - h_b(v)) >= 0
//     and are identical on forward and reverse edges. At any node v, +p_f(v) + (-p_f(v)) = 0,
//     so key_f(v) + key_b(v) = g_f(v) + g_b(v) and top_fwd + top_bwd >= best_dist is exact.
//   - The pure-Python twin (scgraph/alt_landmarks.py) uses the same component allocation and
//     tie-breaking, so both builds choose the exact same landmark node ids.
class AltLandmarks {
    int num_landmarks_ = 0;
    int table_size_ = 0;
    bool is_symmetric_ = false;
    std::vector<int> landmark_ids_;
    std::vector<int32_t> node_to_table_id_;
    // Node-major layout: [table_id * num_landmarks_ + l]
    std::vector<double> dist_from_;
    // Empty when is_symmetric_ is true
    std::vector<double> dist_to_;

    static constexpr int kMaxActiveLandmarks = 6;

    struct TargetBounds {
        const double* from_l = nullptr;
        const double* to_l = nullptr;
        double floor_val = 0.0;
        bool has_bounds = false;
    };

    struct ActiveBiBounds {
        int count = 0;
        std::array<int, kMaxActiveLandmarks> ids{};
        std::array<double, kMaxActiveLandmarks> t_from{};
        std::array<double, kMaxActiveLandmarks> t_to{};
        std::array<double, kMaxActiveLandmarks> s_from{};
        std::array<double, kMaxActiveLandmarks> s_to{};
        double target_floor = 0.0;
        double source_floor = 0.0;
    };

    struct BiPotential {
        double avg;
        double fwd;
        double bwd;
    };

    TargetBounds build_target_bounds(const std::vector<std::pair<int, double>>& dest_entries) const;
    ActiveBiBounds build_active_bi_bounds(
        const std::vector<std::pair<int, double>>& origin_entries,
        const std::vector<std::pair<int, double>>& dest_entries) const;
    double forward_heuristic(int node_id, const TargetBounds& target) const;
    BiPotential bi_potential(int node_id, const ActiveBiBounds& bounds) const;

public:
    static std::shared_ptr<AltLandmarks> build(const CsrGraph& search_graph,
                                               const CsrGraph& search_inverse_graph,
                                               std::span<const uint8_t> node_is_reduced,
                                               int num_landmarks);

    const std::vector<int>& landmark_ids() const { return landmark_ids_; }

    // Unidirectional ALT A* search on `search_graph`. Writes the node scan count to `node_scans`.
    GraphResult search(const CsrGraph& search_graph,
                       const std::vector<std::pair<int, double>>& origin_entries,
                       const std::vector<std::pair<int, double>>& dest_entries,
                       size_t& node_scans) const;

    // Bidirectional ALT A* search with Goldberg-Harrelson average potential on `search_graph`
    // and `search_inverse_graph`. Writes the node scan count to `node_scans`.
    GraphResult bidirectional_search(const CsrGraph& search_graph,
                                     const CsrGraph& search_inverse_graph,
                                     const std::vector<std::pair<int, double>>& origin_entries,
                                     const std::vector<std::pair<int, double>>& dest_entries,
                                     size_t& node_scans) const;
};
