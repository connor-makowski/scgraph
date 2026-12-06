#pragma once
#include <algorithm>
#include <array>
#include <cstdint>
#include "neighbors_in_the_reduced_graph.hpp"

// This file holds the tests of the reduction rules. GraphReducer::reduce runs the tests of the
// reduction rule that `reduction_rule` names, with mark_reduced_nodes. graph_reducer.cpp lists
// the tests of each reduction rule. node_marking.hpp explains the marking, and
// scgraph/helpers/reduction_rules.py is the pure-Python version.

// is_pass_through_node is the test of the pass-through reduction rule, for
// reduction_rule = "pass_through".
//
// A pass-through node offers no choice. A shortest route that enters it has one way to leave
// it. A node is a pass-through node in the reduced graph in two cases. In the first case, it
// has one out-neighbor, and one in-neighbor or more. In the second case, it has two
// out-neighbors, and every in-neighbor is one of them.
// Example: this graph has six nodes, with edges both ways.
//   0-4, 4-5, 5-1, 0-2, 0-3, 1-2, 1-3, 2-3
// Node 4 has the neighbors 0 and 5, so it is a pass-through node. Once node 4 is marked, node
// 5 has the neighbors 0 and 1, so it is marked too. Nodes 0 to 3 have three neighbors each,
// so they stay.
inline bool is_pass_through_node(int32_t node_id, const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph) {
    const NeighborIds& in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id);
    const NeighborIds& out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(node_id);
    return in_neighbor_ids.count >= 1 &&
           (out_neighbor_ids.count == 1 ||
            (out_neighbor_ids.count == 2 &&
             in_neighbor_ids.count_common_ids_with(out_neighbor_ids) == in_neighbor_ids.count));
}

// has_no_more_new_edges_than_edges is the test of the star-triangle reduction rule, for
// reduction_rule = "star_triangle".
//
// WHAT IT ANSWERS
//   The reducer hides a node with new edges: one edge from each in-neighbor to each
//   out-neighbor. The new edges keep every route that went through the node. The test passes
//   when these new edges are not more than the edges of the node, which leave the graph with
//   it. So the graph that a search reads never gets more edges, and it gets fewer nodes.
//   The words of the literature on contraction hierarchies: to hide a node this way is the
//   "contraction" of the node, a new edge is a "shortcut", and the number of edges added
//   minus the number of edges removed is the "edge difference" of the node. The reduction
//   rule contracts the nodes whose edge difference is zero or less.
//   The name of the rule gives its image. A node and its edges form a star. On a two-way
//   network, the rule marks a node with three neighbors or fewer: its star of three two-way
//   edges becomes a triangle of three two-way edges between its neighbors, as in the
//   star-triangle transformation of electrical networks. With one-way edges, a node with
//   more neighbors can pass: one edge in and four edges out give four new edges for five
//   edges removed.
//
// HOW THE TEST GOES
//   1. removed = count of in_neighbor_ids + count of out_neighbor_ids. With no neighbor, the
//      node stays.
//   2. added = count of in_neighbor_ids * count of out_neighbor_ids - count of the nodes in
//      both, because a node of both gets no edge to itself.
//   3. The node passes when added is not above removed.
//   Example: seven nodes, with edges both ways: 0-1, 0-2, 0-3, 0-4, and one edge between each
//   pair of the nodes 1, 2, 3, 5 and 6. Node 4 has 1 neighbor: added = 1 * 1 - 1 = 0 and
//   removed = 2, so it passes. Node 0 has 4 neighbors: added = 4 * 4 - 4 = 12 and removed = 8,
//   so it stays. Once node 4 is marked, node 0 has 3 neighbors: added = 3 * 3 - 3 = 6 and
//   removed = 6, so it passes.
inline bool has_no_more_new_edges_than_edges(int32_t node_id,
                                             const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph) {
    const NeighborIds& in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id);
    const NeighborIds& out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(node_id);
    const int64_t in_count = in_neighbor_ids.count;
    const int64_t out_count = out_neighbor_ids.count;
    const int64_t removed = in_count + out_count;
    const int64_t pair_count = in_count * out_count;
    // The nodes in both are not more than the smaller count. So most nodes that stay are known
    // before the count of these nodes.
    return removed != 0 && pair_count <= removed + std::min(in_count, out_count) &&
           pair_count - in_neighbor_ids.count_common_ids_with(out_neighbor_ids) <= removed;
}

// has_no_more_missing_edges_than_edges is the test of the star-mesh reduction rule, for
// reduction_rule = "star_mesh".
//
// WHAT IT ANSWERS
//   To hide a node from a search, the reducer joins each of its in-neighbors to each of its
//   out-neighbors with an edge. Some of these edges are already in the graph. The star-mesh
//   test counts the missing ones: the pairs (in-neighbor, out-neighbor) of two different nodes
//   that have no edge yet. The node passes when the missing edges are not more than the edges
//   of the node. These edges leave the graph with the node. So the reduced graph never has more
//   edges between kept nodes than the graph has.
//   The star-triangle test counts every pair, missing or not. A node that passes the
//   star-triangle test passes the star-mesh test too. So the star-mesh rule usually hides more
//   nodes. Only the chain limit can make it keep a node that the star-triangle rule hides.
//   Example: node 0 has edges both ways with nodes 1, 2, 3 and 4, and the graph also has the
//   edges 1-2 and 3-4, both ways. Hiding node 0 takes 8 edges away. Its neighbors make
//   4 * 3 = 12 pairs, and 4 of them have an edge: 1 to 2, 2 to 1, 3 to 4 and 4 to 3. So 8 edges
//   are missing, which is not more than 8. So the node passes the star-mesh test. The
//   star-triangle test counts 12 edges for 8, and keeps it.
//
// HOW THE TEST GOES
//   1. A node that passes the star-triangle test passes.
//   2. removed = count of in_neighbor_ids + count of out_neighbor_ids. With no neighbor, the
//      node stays. When in_neighbor_ids or out_neighbor_ids has more than
//      STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES ids, the node stays too.
//   3. missing = the count of the pairs (u, w), u in in_neighbor_ids, w in out_neighbor_ids,
//      u != w, where w is not in the out_neighbor_ids of u. The count stops as soon as it is
//      above `removed`.
//   4. The node passes when missing is not above removed.
//
// WHY THIS VALUE
//   The count of the missing edges of a node reads the out_neighbor_ids of its in-neighbors
//   once for each out-neighbor, and a node with many neighbors rarely passes the test.

// STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES is the largest count of in_neighbor_ids and
// of out_neighbor_ids for which the test counts the missing edges.
inline constexpr int32_t STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES = 16;

inline bool has_no_more_missing_edges_than_edges(int32_t node_id,
                                                 const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph) {
    // 1. The star-triangle test
    if (has_no_more_new_edges_than_edges(node_id, neighbors_in_the_reduced_graph)) {
        return true;
    }
    // 2. The edges of the node
    const NeighborIds& in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id);
    const NeighborIds& out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(node_id);
    const int64_t removed = static_cast<int64_t>(in_neighbor_ids.count) + out_neighbor_ids.count;
    if (removed == 0 || in_neighbor_ids.count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES ||
        out_neighbor_ids.count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES) {
        return false;
    }
    // 3. The missing edges
    std::array<int32_t, STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES> in_ids, out_ids;
    in_neighbor_ids.copy_ids_to(in_ids.data());
    out_neighbor_ids.copy_ids_to(out_ids.data());
    int64_t missing = 0;
    for (int32_t i = 0; i < in_neighbor_ids.count; ++i) {
        const NeighborIds& out_neighbor_ids_of_in_id = neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_ids[i]);
        for (int32_t j = 0; j < out_neighbor_ids.count; ++j) {
            if (out_ids[j] != in_ids[i] && !out_neighbor_ids_of_in_id.has_id(out_ids[j]) && ++missing > removed) {
                return false;
            }
        }
    }
    // 4. Not more missing edges than edges
    return true;
}

// has_at_most_extra_edges and has_neighbor are the tests of the next level of
// the star-cluster reduction rule, for reduction_rule = "star_cluster". The first level of this
// reduction rule runs the star-mesh test. scgraph/graph_reducer.py explains the levels of a
// reduction.
//
// WHAT THEY ANSWER
//   The star-mesh test passes only when the reduced graph gets no more edges. The tests of the
//   next level accept more edges for fewer nodes. A search then visits fewer nodes, and each
//   node has more edges.
//   The extra edges of a node are the edges that the graph gets when the node is hidden: its
//   missing edges minus its own edges. The missing edges are those of the star-mesh test.
//   has_at_most_extra_edges<N> passes when the node has at most N extra edges. This test has
//   no limit on the count of the neighbors.
//   has_neighbor passes for every node with a neighbor. After its passes, a node with a
//   neighbor is kept only when the chain limit refuses its mark.
//   Example: node 0 has edges both ways with nodes 1, 2, 3 and 4, and no edge joins two of
//   these four nodes. Hiding node 0 takes 8 edges away. Its neighbors make 4 * 3 = 12 pairs,
//   and no pair has an edge, so 12 edges are missing. The star-mesh test keeps node 0, because
//   12 is more than 8. With N = 2, the node stays: 12 is more than 8 + 2. With N = 4, the node
//   passes: 12 is not more than 8 + 4.
//
// HOW THE TEST GOES
//   1. removed = count of in_neighbor_ids + count of out_neighbor_ids. With no neighbor, the
//      node stays.
//   2. When count of in_neighbor_ids * count of out_neighbor_ids is not above removed + N, the
//      node passes, because the missing edges are not more than the pairs.
//   3. missing = the count of the pairs (u, w), u in in_neighbor_ids, w in out_neighbor_ids,
//      u != w, where w is not in the out_neighbor_ids of u. The count stops after the first
//      in-neighbor that takes it above removed + N.
//   4. The node passes when missing is not above removed + N.
template <int64_t max_extra_edge_count>
inline bool has_at_most_extra_edges(
    int32_t node_id, const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph) {
    // 1. The edges of the node
    const NeighborIds& in_neighbor_ids = neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id);
    const NeighborIds& out_neighbor_ids = neighbors_in_the_reduced_graph.out_neighbor_ids_of(node_id);
    const int64_t removed = static_cast<int64_t>(in_neighbor_ids.count) + out_neighbor_ids.count;
    if (removed == 0) {
        return false;
    }
    // 2. The count of the pairs
    const int64_t max_missing = removed + max_extra_edge_count;
    if (static_cast<int64_t>(in_neighbor_ids.count) * out_neighbor_ids.count <= max_missing) {
        return true;
    }
    // 3. The missing edges
    int64_t missing = 0;
    in_neighbor_ids.for_each_id([&](int32_t in_id) {
        if (missing > max_missing) {
            return;
        }
        const NeighborIds& out_neighbor_ids_of_in_id = neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_id);
        out_neighbor_ids.for_each_id([&](int32_t out_id) {
            missing += out_id != in_id && !out_neighbor_ids_of_in_id.has_id(out_id);
        });
    });
    // 4. Not more missing edges than edges plus max_extra_edge_count
    return missing <= max_missing;
}

inline bool has_neighbor(int32_t node_id, const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph) {
    return neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id).count != 0 ||
           neighbors_in_the_reduced_graph.out_neighbor_ids_of(node_id).count != 0;
}
