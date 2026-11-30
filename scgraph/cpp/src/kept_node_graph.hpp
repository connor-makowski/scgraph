#pragma once
#include <array>
#include <cstdint>
#include <span>
#include <utility>
#include <vector>
#include "graph_reduction.hpp"
#include "pareto_paths.hpp"

// find_pareto_paths_on_reduction finds every Pareto path between two places of a reduced
// geograph: the same Pareto paths as find_pareto_paths on the whole network, from a search
// on the kept nodes of the reduction. GeoGraph.get_pareto_paths calls it when the geograph
// is reduced. build_kept_node_graph builds, once for a reduction, the graph that each query
// reads.
//
// WHAT IT ANSWERS
//   graph_reduction.hpp explains a reduction: the kept nodes, the reduced nodes, the chains,
//   and the two reduced graphs. An edge of the row of a node in reduced_graph stands for one
//   route to a kept node, through reduced nodes only. A row holds every such route that no
//   other route dominates, so two edges of a row can go to the same kept node.
//   find_pareto_paths (pareto_paths.hpp) searches a graph given as arrays, and returns
//   paths as node ids. A search from a kept node reads the rows of the kept nodes only. On a
//   network of roads, most edges of reduced_graph are in the rows of the reduced nodes. So
//   the search gets a smaller graph, with the rows of the kept nodes alone. In this graph, a
//   path must still say which edge it took between two nodes.
//   Example, used in every part: the five nodes of graph_reduction.hpp, with two metrics,
//   hours and kg, and one more edge, from node 1 to node 0. Nodes 0 and 1 are kept. Nodes 2,
//   3 and 4 are reduced.
//     edge     hours  kg
//     0 -> 2   0.5    2
//     2 -> 1   0.5    3
//     0 -> 3   1      1
//     3 -> 1   1      2
//     0 -> 4   1      2
//     4 -> 1   2      2
//     1 -> 0   1      1
//   reduced_graph has the rows:
//     edge id                        0    1    2    3    4    5
//     row of node                    0    0    1    2    3    4
//     edge_destination_node_ids     [1,   1,   0,   1,   1,   1]
//     hours                         [1,   2,   1,   0.5, 1,   2]
//     kg                            [5,   3,   1,   3,   2,   2]
//     edge_nearest_hidden_node_ids  [2,   3,  -1,  -1,  -1,  -1]
//   Edges 0 and 1 are two routes from node 0 to node 1, through node 2 and through node 3.
//   The route through node 4 (3 hours, 4 kg) is not an edge: edge 1 dominates it.
//
// HOW THE DATA IS STORED
//   - "The graph of the kept nodes" holds the kept nodes, numbered again from 0 in the
//     ascending order of their node ids, each with its row of reduced_graph. A row of the
//     reduction holds its edges to one kept node one after the other. The first of them joins
//     the two kept nodes. Each other one is a "parallel edge": a second edge between the same
//     two nodes. The graph of the kept nodes splits a parallel edge in two halves, with a new
//     node between them, its "parallel edge node". The first half holds the weights of the
//     edge of the reduction, and the second half holds zero weights. A parallel edge node is
//     not a node of the network: it only makes each edge of the reduction a path of its own.
//     The parallel edge nodes come after the kept nodes, one row each, in the order of their
//     edges.
//   - Four arrays of int32 hold this graph:
//       kept_node_ids: the node id of each kept node, in ascending order. The position of a
//         kept node in this array is its id in the graph of the kept nodes.
//       node_first_edge_ids: the edges of the node node_id have the ids
//         node_first_edge_ids[node_id] to node_first_edge_ids[node_id + 1] - 1.
//       edge_destination_node_ids: the node that each edge goes to.
//       edge_reduction_edge_ids: the edge of reduced_graph that each edge stands for, or -1
//         for the second half of a parallel edge.
//     No weight is stored: each query reads the weights of its own metrics.
//   Example:
//     kept_node_ids                 [0, 1]
//     node_first_edge_ids           [0, 2, 3, 4]   rows of kept node 0, kept node 1, and the
//                                                  parallel edge node 2
//     edge_destination_node_ids     [1, 2, 0, 1]
//     edge_reduction_edge_ids       [0, 1, 2, -1]
//   Edge 1 of the reduction is a parallel edge. Its first half is edge 1, to the parallel
//   edge node 2, and its second half is edge 3, to the kept node 1. The path [0, 2, 1] of
//   this graph takes edge 1 of the reduction. Its nearest hidden node is node 3, so this path
//   is the path 0, 3, 1 of the network.
//   - "A query" is one call of find_pareto_paths_on_reduction. It reads the graph of the kept
//     nodes and adds what its ends need. A reduced origin node or a reduced destination node
//     gets an "end node": a node that stands for it in the arrays of the query, after the
//     parallel edge nodes. A parallel edge of the row of an end gets its parallel edge node
//     too.
//
// HOW A RUN GOES
//   build_kept_node_graph:
//   1. Give each kept node its id, in ascending node id.
//   2. Copy the row of each kept node. An edge to the same kept node as the edge before it is
//      a parallel edge: it goes to a new parallel edge node.
//   3. Give each parallel edge node its row: the second half of its parallel edge.
//   find_pareto_paths_on_reduction:
//   1. Give each end its node. A kept end keeps its id. A reduced origin node gets an end
//      node, with its row of reduced_graph: its routes to kept nodes. A reduced destination
//      node gets an end node too. Each edge of its row of reduced_inverse_graph is a route
//      from a kept node: this kept node gets one more edge, after the edges of its row, to
//      the end node. A parallel edge is split as in the graph of the kept nodes.
//   2. Give each edge its weight in each metric of the query: the weight of its edge of
//      reduced_graph, or of reduced_inverse_graph for an edge to a reduced destination, or 0
//      for the second half of a parallel edge. With no reduced end, the query reads the
//      arrays of the edges of the graph of the kept nodes as they are.
//   3. Run find_pareto_paths.
//   4. Give each path its nodes of the network. For two nodes of the path, find the edge
//      from the first to the second: the parallel edge nodes make it the only one. Its edge
//      of the reduction gives its hidden nodes, with edge_nearest_hidden_node_ids and
//      edge_next_expanded_edge_ids. The hidden nodes of an edge of reduced_inverse_graph are
//      read in that graph, from the destination, and reversed. A kept node and an end node
//      give their node of the network. A parallel edge node gives none.
//   Example: a query from node 2 to node 4, both reduced. Node 2 gets the end node 3, with
//   the row of node 2 in reduced_graph: one edge to node 1, with edge 3 of the reduction
//   (0.5 hours, 3 kg). Node 4 gets the end node 4. The row of node 4 in
//   reduced_inverse_graph holds one route, the edge 0 -> 4 (1 hour, 2 kg), so kept node 0
//   gets one more edge, to the end node 4. The arrays of the query are:
//     node_first_edge_ids           [0, 3, 4, 5, 6, 6]
//     edge_destination_node_ids     [1, 2, 4, 0, 1, 1]
//     hours                         [1, 2, 1, 1, 0, 0.5]
//     kg                            [5, 3, 2, 1, 0, 3]
//   The only path is [3, 1, 0, 4], with 2.5 hours and 6 kg. Its nodes of the network are 2,
//   1, 0 and 4: no edge of this path has a hidden node.
//
// WHY THE RESULT IS RIGHT
//   - When the ends are not in one chain, a path of the network from an origin to a
//     destination passes kept nodes. They cut it into routes, and each route joins a node to
//     a kept node, or a kept node to a destination, through reduced nodes only. The rows of
//     the reduction hold each such route that no other route dominates, in every metric of
//     the reduction. So for each path of the network, the query has a path that is not above
//     it in any metric. Each path of the query is a path of the network with the same totals,
//     up to the rounding of the sums. So both have the same Pareto paths.
//   - A metric of the query is a metric of the reduction, or a weighted sum of them with
//     coefficients of 0 or more (GeoGraph, "plain sum"). A route that is not above another
//     one in every metric of the reduction is not above it in such a sum either.
//   - A parallel edge node has one edge in and one edge out, the two halves of its parallel
//     edge. The second half holds zero weights, so a path through it has the totals of its
//     edge of the reduction.
//   - Both ends in one chain: a path between them can avoid every kept node. The caller then
//     searches the network.
//   - The totals of a path are sums of the weights of the reduction, which add the weights of
//     each route from its kept node. The caller computes them again from the edges of the
//     network, because the two sums can differ in their last bit.
//
// THE PURE-PYTHON VERSION
//   scgraph.helpers.kept_node_graph gives the same arrays and the same paths. Both versions
//   number the nodes and order the edges in the same way, and copy the weights without a sum.

// Returns the four arrays of the graph of the kept nodes of `reduction`, in this order:
// kept_node_ids, node_first_edge_ids, edge_destination_node_ids, edge_reduction_edge_ids.
// Throws std::invalid_argument when an edge of reduced_graph goes to a reduced node.
std::array<std::vector<int32_t>, 4> build_kept_node_graph(const GraphReduction& reduction);

// The four arrays of the graph of the kept nodes, read in place by a query
struct KeptNodeGraph {
    std::span<const int32_t> kept_node_ids;
    std::span<const int32_t> node_first_edge_ids;
    std::span<const int32_t> edge_destination_node_ids;
    std::span<const int32_t> edge_reduction_edge_ids;
};

// Returns every Pareto path from a node of origin_node_ids to a node of destination_node_ids,
// as node ids of the network with the totals of the reduction, and first_key_at_stop, as
// find_pareto_paths does. weights_of_metrics and inverse_weights_of_metrics give, for each
// metric of the query, the weight of each edge of reduced_graph and of reduced_inverse_graph.
// The caller checks that no origin node and no destination node are in one chain, and the
// arguments that find_pareto_paths does not check. Throws std::invalid_argument for a
// reduction of one metric (it has no edge_next_expanded_edge_ids), for arrays of a wrong
// length, and for an end that is not a node, besides the errors of find_pareto_paths.
std::pair<std::vector<ParetoPath>, double> find_pareto_paths_on_reduction(
    const KeptNodeGraph& kept_node_graph, const GraphReduction& reduction,
    const std::vector<std::span<const double>>& weights_of_metrics,
    const std::vector<std::span<const double>>& inverse_weights_of_metrics,
    const std::vector<int64_t>& origin_node_ids, const std::vector<int64_t>& destination_node_ids, int64_t max_paths,
    double dominance_tolerance, int64_t max_search_labels);
