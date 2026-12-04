#pragma once
#include <array>
#include <cstdint>
#include "passes_of_reduction_rule.hpp"
#include "star_triangle_graph_reducer.hpp"

// has_no_more_missing_edges_than_edges is the test of the star-mesh reduction rule.
// GraphReducer::reduce runs it with mark_nodes_to_reduce for reduction_rule = "star_mesh".
// passes_of_reduction_rule.hpp explains the passes, and scgraph/star_mesh_graph_reducer.py is
// the pure-Python version.
//
// WHAT IT ANSWERS
//   To hide a node from a search, the reducer joins each of its in-neighbors to each of its
//   out-neighbors with an edge. Some of these edges are already in the graph. The star-mesh
//   test counts the missing ones: the pairs (in-neighbor, out-neighbor) of two different nodes
//   that have no edge yet. The node passes when the missing edges are not more than the edges
//   of the node. These edges leave the graph with the node. So the reduced graph never has more
//   edges between kept nodes than the graph has.
//   The star-triangle test (star_triangle_graph_reducer.hpp) counts every pair, missing or not.
//   A node that passes the star-triangle test passes the star-mesh test too. So the star-mesh
//   rule usually hides more nodes. Only the chain limit can make it keep a node that the
//   star-triangle rule hides.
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

inline bool has_no_more_missing_edges_than_edges(const NeighborIds& in_neighbor_ids,
                                                 const NeighborIds& out_neighbor_ids,
                                                 const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph) {
    // 1. The star-triangle test
    if (has_no_more_new_edges_than_edges(in_neighbor_ids, out_neighbor_ids, neighbors_in_the_reduced_graph)) {
        return true;
    }
    // 2. The edges of the node
    const int64_t removed = static_cast<int64_t>(in_neighbor_ids.count) + out_neighbor_ids.count;
    if (removed == 0 || in_neighbor_ids.count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES ||
        out_neighbor_ids.count > STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES) {
        return false;
    }
    // 3. The missing edges
    std::array<int32_t, STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES> in_ids, out_ids;
    in_neighbor_ids.copy_ids(in_ids.data());
    out_neighbor_ids.copy_ids(out_ids.data());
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
