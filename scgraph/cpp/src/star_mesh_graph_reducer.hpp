#pragma once
#include <cstdint>
#include <vector>
#include "csr_graph.hpp"

// mark_star_mesh_nodes says which nodes of a graph the reducer reduces, with the
// star-mesh reduction rule. GraphReducer::reduce calls it for reduction_rule = "star_mesh".
// graph_reducer.py explains what the reducer stores for the marked nodes and how a query
// reads it.
//
// WHAT IT ANSWERS
//   The in-neighbors of a node are the nodes with an edge into it. Its out-neighbors are
//   the nodes with an edge from it. A neighbor of the node is one of these nodes.
//   To hide a node from a search, the reducer joins every in-neighbor to every out-neighbor
//   with an edge. Some of those edges may already exist in the graph. The star-mesh rule
//   counts only the missing edges: the pairs (in-neighbor, out-neighbor) that do not yet
//   have an edge. It marks the node when these missing edges are not more than the edges of
//   the node, which leave the graph with it. So the kept graph never gets more edges, and
//   it gets fewer nodes than the star-triangle rule leaves.
//   The star-triangle rule counts every pair without checking existing edges. The star-mesh
//   rule runs that fast test first, with no limit on the number of neighbors. When a node
//   does not pass the fast test, the rule counts the missing edges when the node has at
//   most 16 in-neighbors and at most 16 out-neighbors. This cap keeps the check bounded on
//   dense cliques.
//   When `max_chain_size` is 1 or more, a node stays kept if hiding it would merge reduced
//   nodes into a chain of more than `max_chain_size` nodes.
//   Example, used in every part: five nodes, with edges both ways.
//     0-1, 0-2, 0-3, 0-4, 1-2, 3-4, and edges from nodes 1, 2, 3 and 4 to kept hubs 5 and 6
//     (1-5, 1-6, 2-5, 2-6, 3-5, 3-6, 4-5, 4-6, 5-6)
//   Node 0 has four neighbors {1, 2, 3, 4} (8 edges removed). Its neighbors need 4 * 3 = 12
//   directed edges in total, but 1-2 and 3-4 (4 directed edges) already exist. Only
//   12 - 4 = 8 edges are missing, which is not more than 8. The star-triangle rule keeps
//   node 0, and the star-mesh rule marks node 0.
//
// HOW THE DATA IS STORED
//   The reduction rule reads the edges and not their weights. An edge of infinite weight
//   counts, and an edge from a node to itself does not.
//   NeighborSets (reduction_sets.hpp) holds the kept in-neighbors and out-neighbors of
//   every node in flat slots for short sets (up to 16 ids) and hash sets for long sets.
//   `is_dirty` is 1 for every node whose sets changed since the rule last looked at it.
//   ChainSizeTracker (reduction_sets.hpp) tracks the node count of each chain with a
//   union-find over the original edges, and allocates nothing when `max_chain_size <= 0`.
//
// HOW A RUN GOES
//   A pass looks at the dirty nodes in ascending id. For each node:
//   1. The node is not dirty any more.
//   2. Count the edges leaving with the node: removed = size of in_ids + size of out_ids.
//      If removed is 0, the node stays.
//   3. Run the fast star-triangle test: pair_count - common_ids <= removed. If it passes,
//      go to step 5.
//   4. If size of in_ids <= 16 and size of out_ids <= 16, count the pairs (u, w) in
//      in_ids x out_ids with u != w where w is not in out_ids of u, stopping as soon as the
//      count passes `removed`. If it passes `removed` (or a set has more than 16 ids), the
//      node stays.
//   5. If `max_chain_size > 0`, check whether merging the node with its already-reduced
//      original neighbors stays at `max_chain_size` nodes or fewer. If not, the node stays.
//   6. Mark the node reduced. Update the sets of its in-neighbors and out-neighbors at once,
//      and mark those neighbors dirty.
//   The passes repeat until one marks no node, or until `iterations` passes are done.
//   Example: on the graph above, pass 1 checks node 0: removed = 8, pair_count = 16,
//   common = 4, so the fast test sees 12 > 8 and goes to step 4. Step 4 counts 8 missing
//   edges (not above 8), so node 0 is marked. Its neighbors 1, 2, 3 and 4 gain edges to
//   each other and become dirty; each then has 5 neighbors and stays.
//
// WHY THE RESULT IS RIGHT
//   The reducer gives the right lengths for any marks, because it searches the routes
//   through the reduced nodes (graph_reducer.py). The rule only chooses which nodes a
//   search hides.
//   Every marked node adds at most `removed` new edges between its kept neighbors, so the
//   kept graph never gains edges. The pure-Python version (star_mesh_graph_reducer.py)
//   checks the nodes in the same order with the same tests, so both versions return the
//   same marks.
//
//   When `fill_budget` is greater than 0 (used by `reduction_rule = "star_mesh_fill"` with
//   `fill_budget = 2`), a node with at most 12 in-neighbors and at most 12 out-neighbors may
//   also be marked when its missing edges are at most `removed + fill_budget`. This allows a
//   small, controlled topological fill (at most one undirected edge per contracted node) that
//   unlocks cascading reductions while staying completely weight-agnostic.
//
// Returns one mark for each node, as a byte: 1 for a node that the reduction rule marks.
// `inverse_graph` holds the edges of `graph` reversed. `iterations` is the largest count
// of passes, 1 or more, or -1 to run passes until one marks no node. `max_chain_size` is
// the largest node count of one chain, 1 or more, or -1 for no limit. `fill_budget` is the
// maximum extra directed edges allowed per marked node (0 for strict star-mesh).
std::vector<uint8_t> mark_star_mesh_nodes(
    const CsrGraph& graph,
    const CsrGraph& inverse_graph,
    int iterations,
    int max_chain_size = -1,
    int fill_budget = 0);

// Star-mesh reduction rule with a controlled fill budget of 2 directed edges (1 undirected
// edge) per contracted node, capped at degree 12. Called for reduction_rule = "star_mesh_fill".
std::vector<uint8_t> mark_star_mesh_fill_nodes(
    const CsrGraph& graph,
    const CsrGraph& inverse_graph,
    int iterations,
    int max_chain_size = -1);
