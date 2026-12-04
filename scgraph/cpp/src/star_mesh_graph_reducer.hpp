#pragma once
#include <cstdint>
#include <vector>
#include "csr_graph.hpp"

// mark_star_mesh_nodes marks the nodes of a graph that the star-mesh reduction rule reduces.
// GraphReducer::reduce calls it for reduction_rule = "star_mesh".
// graph_reducer.py explains what the reducer stores for the marked nodes and how a query
// reads it.
//
// WHAT IT ANSWERS
//   The in-neighbors of a node are the nodes with an edge into it, and its out-neighbors are
//   the nodes with an edge from it. To hide a node from a search, the reducer joins each of
//   its in-neighbors to each of its out-neighbors with an edge. Some of these edges are
//   already in the graph. The star-mesh rule counts the missing ones: the pairs
//   (in-neighbor, out-neighbor) of two different nodes that have no edge yet. It marks the
//   node when the missing edges are not more than the edges of the node. These edges leave
//   the graph with the node. So the reduced graph never has more edges between kept nodes
//   than the graph has.
//   The star-triangle rule (star_triangle_graph_reducer.hpp) counts every pair, missing or
//   not. A node that the star-triangle rule marks passes the star-mesh test too. So the
//   star-mesh rule usually hides more nodes. Only its chain limit can make it keep a node
//   that the star-triangle rule hides.
//   Example: node 0 has edges both ways with nodes 1, 2, 3 and 4, and the graph also has
//   the edges 1-2 and 3-4, both ways. Hiding node 0 takes 8 edges away. Its neighbors make
//   4 * 3 = 12 pairs, and 4 of them have an edge: 1 to 2, 2 to 1, 3 to 4 and 4 to 3. So 8
//   edges are missing, which is not more than 8. So the star-mesh rule marks node 0. The
//   star-triangle rule counts 12 edges for 8, and keeps it.
//
//   A chain is a group of marked nodes that edges of the graph join. The rule limits every
//   chain to STAR_MESH_MAX_NODE_COUNT_OF_CHAIN nodes or fewer. A node whose mark would make a
//   longer chain stays. A reduction can then omit the routes to the boundary of the reduced
//   nodes, because a query searches a chain of this size quickly (searches_in_chain.hpp).
//
// HOW THE DATA IS STORED
//   The rule reads the edges and not their weights. An edge from a node to itself does not
//   count.
//   - The neighbors in the graph hold the in-neighbors and the out-neighbors of every node in the
//     graph, before any mark, in ascending id. They hold each neighbor once.
//   - A node gets its own in_neighbor_ids and out_neighbor_ids when one of its neighbors is
//     marked. They hold its in-neighbors and its out-neighbors in the reduced graph: the graph
//     where edges between its neighbors replace each marked node. They hold kept nodes only, in
//     ascending id. Before that, its neighbors in the graph give them.
//   - has_changed_neighbors is 1 for a node whose neighbors changed since the rule last looked
//     at it. It is 1 for every node at the start, because the rule has not looked at any node
//     yet.
//   - A union-find stores the chains. Each marked node points to a marked node of its chain,
//     its parent. The pointers end at the root of the chain: a node that points to itself,
//     and that holds the node count of the chain.
//   - Each thread has a context: the arrays that it reuses from one node to the next. It holds
//     the roots of the chains that a node would join, and the neighbor ids that one update merges.
//
// HOW A RUN GOES
//   A pass over a range of node ids looks at the nodes with has_changed_neighbors set, in
//   ascending id. For each one:
//   1. The rule clears has_changed_neighbors of the node.
//   2. removed = size of in_neighbor_ids + size of out_neighbor_ids. With no neighbor, the
//      node stays.
//   3. missing = the count of the pairs (u, w), u in in_neighbor_ids, w in out_neighbor_ids,
//      u != w, where w is not in the out_neighbor_ids of u. The count stops as soon as it is
//      above `removed`. When in_neighbor_ids or out_neighbor_ids has more than
//      STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES nodes, the rule does not read the
//      out_neighbor_ids of the in-neighbors: missing is then the count of all the pairs with
//      u != w, as in the star-triangle rule.
//   4. If missing <= removed, and the chain that the node would join stays within the
//      limit, the node is marked. Each in-neighbor loses the node from its out_neighbor_ids
//      and gets the out_neighbor_ids of the node. Each out-neighbor loses it from its
//      in_neighbor_ids and gets the in_neighbor_ids of the node. These neighbors get
//      has_changed_neighbors set.
//   A node that gets has_changed_neighbors set during a pass is looked at in the same pass if
//   its id is higher than the id of the marked node, and in the next pass if it is lower.
//   The passes go on until one marks no node, or until `iterations` passes are done.
//
//   The rule runs its passes in two stages, so that several threads can share the work.
//   Stage 1. The rule cuts the node ids into windows of STAR_MESH_NODE_COUNT_OF_WINDOW consecutive
//      ids. A node with an edge to or from another window has a neighbor outside its window.
//      Stage 1 does not look at such a node. The passes run inside each window, and the windows
//      are the tasks of the threads (tasks_on_threads.hpp).
//   Stage 2. The nodes with a neighbor outside their window get has_changed_neighbors set, and
//      the passes run over all the nodes, on the calling thread, with its context.
//   Example: five nodes in a line, 0-1-2-3-4, with edges both ways, and windows of 3 nodes
//   in place of STAR_MESH_NODE_COUNT_OF_WINDOW: {0, 1, 2} and {3, 4}. Nodes 2 and 3 have a
//   neighbor outside their window.
//   In the first window, stage 1 marks node 0, which has one neighbor, then node 1, whose
//   only neighbor is now node 2. In the second window it marks node 4. Stage 2 looks at
//   nodes 2 and 3, whose neighbors are now each other. It marks node 2, then node 3 has no
//   neighbor left and stays.
//
// WHY THE RESULT IS RIGHT
//   - The reducer gives the right lengths for any marks, because it searches the routes
//     through the reduced nodes (graph_reducer.py). The rule only chooses how many nodes
//     and edges a search reads.
//   - The in_neighbor_ids and out_neighbor_ids of a kept node hold its neighbors in the reduced
//     graph. They hold them at the start, and step 4 keeps them so. A marked node adds
//     `missing` edges to the reduced graph and takes `removed` edges away, so the reduced
//     graph never has more edges between kept nodes than the graph has.
//   - The marks do not depend on the count of threads. In stage 1 a thread marks only nodes
//     whose edges all stay inside its window. The neighbors of such a node, at any time,
//     are nodes of the window: neighbors in the graph, or neighbors of marked nodes of the
//     window. So a thread reads and writes the neighbor ids, the marks and the chains of the
//     nodes of its window only, and its own context. The result of a window is the same
//     in any order.
//   - The pure-Python version (star_mesh_graph_reducer.py) runs the same two stages, one
//     window after the other, with the same tests in the same order. So both versions give
//     the same marks.
//
// WHY THESE VALUES
//   - A window. The node ids of a network file follow a space-filling curve, so a window of
//     consecutive ids is a compact area, and few of its nodes have a neighbor outside the
//     window. A larger window leaves less work to the one thread of stage 2. A smaller one
//     gives each thread more windows to take. With 4,096 nodes, a network of 500,000 nodes has
//     about 120 windows, and a few nodes in a hundred have a neighbor outside their window. On
//     a graph whose ids follow no order, most nodes have a neighbor outside their window. The
//     marks are as good, and stage 2 does most of the work.
//   - A chain. A query that starts or ends at a reduced node searches its chain, so a chain
//     must stay much smaller than the reduced graph. On the networks of the benchmark, no
//     search was slower with chains of 256 nodes than with no limit, and smaller chains
//     slowed the searches of the smallest networks.
//   - The counted neighbors. The count of the missing edges of a node reads the out_neighbor_ids
//     of its in-neighbors once for each out-neighbor, and a node with many neighbors rarely
//     passes the test.

// STAR_MESH_MAX_NODE_COUNT_OF_CHAIN is the largest node count of a chain.
inline constexpr int32_t STAR_MESH_MAX_NODE_COUNT_OF_CHAIN = 256;
// STAR_MESH_NODE_COUNT_OF_WINDOW is the node count of a window of stage 1.
inline constexpr int32_t STAR_MESH_NODE_COUNT_OF_WINDOW = 4096;
// STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES is the largest size of in_neighbor_ids and
// of out_neighbor_ids for which the rule counts the missing edges.
inline constexpr int64_t STAR_MESH_MAX_NEIGHBOR_COUNT_TO_COUNT_MISSING_EDGES = 16;

// This function returns one mark for each node, as a byte: 1 for a node that the reduction rule
// marks.
// `inverse_graph` holds the edges of `graph` reversed. `iterations` is the largest count
// of passes of each stage, 1 or more, or -1 to run passes until one marks no node.
std::vector<uint8_t> mark_star_mesh_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations);
