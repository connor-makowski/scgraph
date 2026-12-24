#pragma once
#include <algorithm>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>
#include "neighbors_in_the_reduced_graph.hpp"
#include "node_marking.hpp"

// This file defines every reduction rule of Graph::create_reduction: the node tests that choose
// which nodes to hide, the list of reduction rules (REDUCTION_RULES), the marking of higher
// levels (mark_nodes_of_the_second_level), argument validation (find_reduction_rule), the
// conditions for adding another level (should_add_second_level and should_add_auto_level), and
// the level limits (MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL, MIN_CHAINS_FOR_AUTO_LEVEL,
// MAX_LEVEL_COUNT).
// node_marking.hpp explains how passes run these tests. scgraph/search/reduction_rules.py is
// the pure-Python version.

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
inline bool is_pass_through_node(int32_t node_id, const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph,
                                 ThreadContextForNeighborsInTheReducedGraph&) {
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
                                             const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph,
                                             ThreadContextForNeighborsInTheReducedGraph&) {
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
                                                 const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph,
                                                 ThreadContextForNeighborsInTheReducedGraph& context) {
    // 1. The star-triangle test
    if (has_no_more_new_edges_than_edges(node_id, neighbors_in_the_reduced_graph, context)) {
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
    int64_t missing = 0;
    for (const int32_t in_id : in_neighbor_ids.ids()) {
        const NeighborIds& out_neighbor_ids_of_in_id = neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_id);
        for (const int32_t out_id : out_neighbor_ids.ids()) {
            if (out_id != in_id && !out_neighbor_ids_of_in_id.has_id(out_id) && ++missing > removed) {
                return false;
            }
        }
    }
    // 4. Not more missing edges than edges
    return true;
}

// has_no_more_extra_edges_than and has_neighbor are the tests of every higher level of a
// reduction (level 2 and above). They run on the kept graph of the level below, after any
// reduction rule. scgraph/search/graph_reducer.py explains the levels of a reduction.
//
// WHAT THEY ANSWER
//   The star-mesh test passes only when the reduced graph gets no more edges. The tests of the
//   second level accept more edges for fewer nodes. A search then visits fewer nodes, and each
//   node has more edges.
//   The "extra edges" of a node are the edges that the graph gets when the node is hidden: its
//   missing edges minus its own edges. The missing edges are those of the star-mesh test.
//   has_no_more_extra_edges_than<N> passes when the node has at most N extra edges. Unlike the
//   star-mesh test, this test has no limit on the count of neighbors.
//   has_neighbor passes for every node with an in-neighbor or an out-neighbor. After its passes,
//   a node with a neighbor stays only when the chain limit refuses its mark. The chain limit is
//   the largest node count of a chain (max_node_count_of_chain in node_marking.hpp).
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
//      node passes, because the missing edges cannot exceed the pairs.
//   3. missing = the count of the pairs (u, w), u in in_neighbor_ids, w in out_neighbor_ids,
//      u != w, where w is not in the out_neighbor_ids of u. The count empties the set of node
//      ids of the thread (StampedNodeIdSet in neighbors_in_the_reduced_graph.hpp), and adds the
//      out-neighbors of the node to it. For each in-neighbor u, the pair (u, u) and the pairs
//      (u, w) with an edge are not missing. The count of these pairs reads one list:
//      - the out_neighbor_ids of the node, each searched in the table of the out_neighbor_ids of
//        u, when the out_neighbor_ids of u is a long list with a table and more ids;
//      - otherwise the out_neighbor_ids of u, where an id in the set is a pair with an edge.
//      The missing pairs of u are the count of out_neighbor_ids minus these pairs. The count
//      stops as soon as missing goes above removed + N.
//      Example, with N = 1: node 3 has the in_neighbor_ids [1, 2, 6] and the out_neighbor_ids
//      [2, 4, 5], so removed = 6. The 9 pairs are more than 6 + 1, so the count runs. The
//      out_neighbor_ids of node 1 are [2, 3, 4], of node 2 [3, 5], and of node 6 [3]. The set
//      holds the nodes 2, 4 and 5. Node 1 reads 2 ids of the set: 3 - 2 = 1 missing pair, (1, 5).
//      Node 2 is an out-neighbor and reads 1 id of the set: 3 - 1 - 1 = 1 missing pair, (2, 4).
//      Node 6 reads no id of the set: 3 missing pairs. So missing = 5, which is not above
//      6 + 1, and the node passes.
//   4. The node passes when missing is not above removed + N.
//
// WHY THESE VALUES
//   - has_no_more_extra_edges_than has no limit on the count of neighbors. The second level runs
//     on the kept nodes of the first level, and these nodes are much fewer than the nodes of
//     the graph. The second level also accepts up to 1,024 extra edges. A node with more than 16
//     neighbors can still have 1,024 extra edges or fewer.
//   - The second level runs the test with the bounds 1, 2, 4 and so on up to 1,024, then
//     has_neighbor. So the nodes that add the fewest edges get their marks first. Only the
//     chain limit then stops the marks. On a large network, these bounds kept fewer nodes and
//     fewer edges than bounds multiplied by 4, or than has_neighbor alone.
template <int64_t max_extra_edge_count>
inline bool has_no_more_extra_edges_than(int32_t node_id,
                                         const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph,
                                         ThreadContextForNeighborsInTheReducedGraph& context) {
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
    // 3. and 4. Count missing edges, and stop as soon as the count goes above removed + N.
    StampedNodeIdSet& out_neighbor_id_set = context.node_id_set;
    out_neighbor_id_set.clear(neighbors_in_the_reduced_graph.node_count());
    for (const int32_t out_id : out_neighbor_ids.ids()) {
        out_neighbor_id_set.add_id(out_id);
    }
    int64_t missing = 0;
    for (const int32_t in_id : in_neighbor_ids.ids()) {
        // The pair (in_id, in_id) and the pairs with an edge are not missing.
        int64_t not_missing_pair_count = out_neighbor_id_set.has_id(in_id);
        const NeighborIds& out_neighbor_ids_of_in_id = neighbors_in_the_reduced_graph.out_neighbor_ids_of(in_id);
        if (out_neighbor_ids_of_in_id.has_table() && out_neighbor_ids.count < out_neighbor_ids_of_in_id.count) {
            for (const int32_t out_id : out_neighbor_ids.ids()) {
                not_missing_pair_count += out_neighbor_ids_of_in_id.find_slot_id(out_id) >= 0;
            }
        } else {
            for (const int32_t id : out_neighbor_ids_of_in_id.ids()) {
                not_missing_pair_count += out_neighbor_id_set.has_id(id);
            }
        }
        missing += out_neighbor_ids.count - not_missing_pair_count;
        if (missing > max_missing) {
            return false;
        }
    }
    return true;
}

// This test passes for every node with an in-neighbor or an out-neighbor in the reduced graph.
// It is the last test of the second level.
inline bool has_neighbor(int32_t node_id, const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph,
                         ThreadContextForNeighborsInTheReducedGraph&) {
    return neighbors_in_the_reduced_graph.in_neighbor_ids_of(node_id).count != 0 ||
           neighbors_in_the_reduced_graph.out_neighbor_ids_of(node_id).count != 0;
}

using MarkNodesFunction = std::vector<uint8_t> (*)(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                                   std::optional<int32_t> max_node_count_of_chain);

// ReductionRule gives the marking function for one value of `reduction_rule`: mark_reduced_nodes
// with the test of the rule. It marks the nodes of the graph, for the first level.
struct ReductionRule {
    std::string_view name;
    MarkNodesFunction mark_nodes_of_the_first_level;
};

// REDUCTION_RULES lists every reduction rule that Graph::create_reduction accepts.
inline constexpr ReductionRule REDUCTION_RULES[] = {
    {"star_triangle", mark_reduced_nodes<has_no_more_new_edges_than_edges>},
    {"star_mesh", mark_reduced_nodes<has_no_more_missing_edges_than_edges>},
    {"pass_through", mark_reduced_nodes<is_pass_through_node>},
};

// mark_nodes_of_the_second_level marks the nodes of a higher level (level 2 and above):
// mark_reduced_nodes with the tests of a higher level, in the order of their runs. These tests
// do not depend on the reduction rule of the first level.
inline constexpr MarkNodesFunction mark_nodes_of_the_second_level =
    mark_reduced_nodes<has_no_more_extra_edges_than<1>, has_no_more_extra_edges_than<2>,
                       has_no_more_extra_edges_than<4>, has_no_more_extra_edges_than<8>,
                       has_no_more_extra_edges_than<16>, has_no_more_extra_edges_than<32>,
                       has_no_more_extra_edges_than<64>, has_no_more_extra_edges_than<128>,
                       has_no_more_extra_edges_than<256>, has_no_more_extra_edges_than<512>,
                       has_no_more_extra_edges_than<1024>, has_neighbor>;

// This function returns the reduction rule that `reduction_rule` names. The Python function
// scgraph.search.graph_utils.read_reduction_settings checks the settings before a kernel reads them.
// So an unknown name is a fault of the caller, and the function throws std::invalid_argument.
inline const ReductionRule& find_reduction_rule(const std::string& reduction_rule) {
    for (const ReductionRule& known_reduction_rule : REDUCTION_RULES) {
        if (known_reduction_rule.name == reduction_rule) {
            return known_reduction_rule;
        }
    }
    throw std::invalid_argument("no reduction rule is named '" + reduction_rule + "'");
}

// This function tells whether a reduced graph gets a second level. `kept_node_count` is the count
// of the kept nodes of its first level. `max_node_count_of_chain` is the limit of a chain.
//
// WHY THIS RULE
//   The last test of a second level passes every node with a neighbor, so only the chain limit
//   keeps a node. When one chain can contain all the kept nodes, the second level reduces them
//   all. Every query then has its two ends in one chain of the second level, and no search reads
//   the reduced graph of the second level. So a graph gets a second level only when it has more
//   kept nodes than one chain can contain. Without a chain limit, one chain can always contain
//   them all. So a reduction of two levels needs a chain limit
//   (scgraph.search.graph_utils.read_reduction_settings).
inline bool should_add_second_level(int kept_node_count, int32_t max_node_count_of_chain) {
    return kept_node_count > max_node_count_of_chain;
}

// With level_count="auto", the reduction adds no new level that hides fewer than 30 % of the kept
// nodes. Below this share, the extra boundary scans cost more than the smaller kept graph saves.
inline constexpr int MIN_REDUCTION_PERCENT_FOR_AUTO_LEVEL = 30;
// With level_count="auto", the reduction adds no new level when the kept nodes are at most 3 times
// the chain limit. With so few kept nodes, a new level would put them all into a few dense chains.
inline constexpr int MIN_CHAINS_FOR_AUTO_LEVEL = 3;
// Every reduction has at most 16 levels (both explicit and automatic), which bounds recursion
// depth on extreme graphs.
inline constexpr int MAX_LEVEL_COUNT = 16;

// Returns true when `kept_node_count` is large enough for level_count="auto" to add another
// level.
inline bool should_add_auto_level(int kept_node_count, int32_t max_node_count_of_chain) {
    return static_cast<int64_t>(kept_node_count) >
           static_cast<int64_t>(MIN_CHAINS_FOR_AUTO_LEVEL) * max_node_count_of_chain;
}
