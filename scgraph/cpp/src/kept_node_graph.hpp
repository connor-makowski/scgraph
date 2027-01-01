#pragma once
#include <array>
#include <cstdint>
#include <span>
#include <utility>
#include <vector>
#include "graph_reduction.hpp"
#include "pareto_gaps.hpp"

// A Pareto path is a path that no other path dominates (pareto_paths.hpp). A reduced geograph
// is a GeoGraph whose graph has a reduction (ARCHITECTURE.md, section 4).
// find_pareto_paths_on_reduction finds every Pareto path between two places of a reduced
// geograph: the same Pareto paths as find_pareto_paths on the whole network, from a search
// on the kept nodes of the reduction. GeoGraph.get_pareto_routes calls it when the geograph
// is reduced. build_kept_node_graph builds, once for a reduction, the graph that each query
// reads.
//
// WHAT IT ANSWERS
//   graph_reduction.hpp explains a reduction: the kept nodes, the reduced nodes, the chains,
//   and the two reduced graphs. An edge of the row of a node in reduced_graph stands for one
//   route to a kept node, through reduced nodes only. A row holds every such route that no
//   other route dominates, so two edges of a row can go to the same kept node.
//   find_pareto_paths (pareto_paths.hpp) searches a graph given as arrays, and returns
//   paths as node ids and edge ids. A search from a kept node reads the rows of the kept
//   nodes only. On a network of roads, most edges of reduced_graph are in the rows of the
//   reduced nodes. So the search gets a smaller graph, with the rows of the kept nodes
//   alone. The edge ids of a path say which edge it took between two nodes.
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
//   - "The graph of the kept nodes" holds the kept nodes, each with its row of reduced_graph.
//     Its node ids start again from 0, in the ascending order of the node ids of the network.
//     Two edges of a row can go to the same kept node.
//   - Four arrays of int32 hold this graph:
//       kept_node_ids: the node id of each kept node, in ascending order. The position of a
//         kept node in this array is its id in the graph of the kept nodes.
//       node_first_edge_ids: the edges of the node node_id have the ids
//         node_first_edge_ids[node_id] to node_first_edge_ids[node_id + 1] - 1.
//       edge_destination_node_ids: the node that each edge goes to.
//       edge_reduction_edge_ids: the edge of reduced_graph that each edge stands for.
//     No weight is stored: each query reads the weights of its own metrics.
//   Example:
//     kept_node_ids                 [0, 1]
//     node_first_edge_ids           [0, 2, 3]   rows of kept node 0 and kept node 1
//     edge_destination_node_ids     [1, 1, 0]
//     edge_reduction_edge_ids       [0, 1, 2]
//   Edges 0 and 1 both go from kept node 0 to kept node 1. The path with the nodes [0, 1]
//   and the edges [1] takes edge 1 of the reduction. Its nearest hidden node is node 3, so
//   this path is the path 0, 3, 1 of the network.
//   - "A query" is one call of find_pareto_paths_on_reduction. It reads the graph of the kept
//     nodes and adds what its ends need. An "added node" is a reduced node that a query adds
//     to its arrays, after the kept nodes. The k-th added node has the id kept node count + k
//     in the query, with k from 0.
//
// HOW A RUN GOES
//   build_kept_node_graph:
//   1. Give each kept node its id, in ascending node id.
//   2. Copy the row of each kept node, with the ids of the kept nodes.
//   find_pareto_paths_on_reduction:
//   1. Give each end its node. A kept end keeps its id. A reduced origin node becomes an added
//      node, with its row of reduced_graph. This row holds its routes to kept nodes. A reduced
//      destination node becomes an added node too. Each edge of its row of
//      reduced_inverse_graph is a route from a kept node. This kept node gets one more edge to
//      the added node, after the edges of its row.
//   2. Give each edge its weight in each metric of the query: the weight of its edge of
//      reduced_graph, or of reduced_inverse_graph for an edge to a reduced destination.
//      With no reduced end, the query reads the arrays of the edges of the graph of the kept
//      nodes as they are.
//   3. Run find_pareto_paths_gap_by_gap (pareto_gaps.hpp). It calls find_pareto_paths once, or
//      several times when the first search makes too many labels.
//   4. Give each path its nodes of the network. Each edge of the path stands for an edge of
//      the reduction, which gives its hidden nodes, with edge_nearest_hidden_node_ids and
//      edge_next_expanded_edge_ids. The hidden nodes of an edge of reduced_inverse_graph are
//      read in that graph, from the destination, and reversed. A kept node and an added node
//      give their node of the network.
//   Example: a query from node 2 to node 4, both reduced. Node 2 is added with the id 2 in
//   the query, with its row of reduced_graph: one edge to node 1, with edge 3 of the
//   reduction (0.5 hours, 3 kg). Node 4 is added with the id 3. The row of node 4 in
//   reduced_inverse_graph holds one route, the edge 0 -> 4 (1 hour, 2 kg). So kept node 0
//   gets one more edge, to the id 3. The arrays of the query are:
//     node_first_edge_ids           [0, 3, 4, 5, 5]
//     edge_destination_node_ids     [1, 1, 3, 0, 1]
//     hours                         [1, 2, 1, 1, 0.5]
//     kg                            [5, 3, 2, 1, 3]
//   The only path has the nodes [2, 1, 0, 3] and the edges [4, 3, 2], with 2.5 hours and
//   6 kg. Its nodes of the network are 2, 1, 0 and 4: no edge of this path has a hidden
//   node.
//
// THE ENDS OF A REDUCTION WITHOUT ROUTES TO THE BOUNDARY
//   A reduction can store no route to the boundary (graph_reduction.hpp, A REDUCTION WITHOUT
//   ROUTES TO THE BOUNDARY). The rows of its reduced nodes are then empty. So step 1 of HOW A
//   RUN GOES has no row to read at a reduced end. The query adds the chain of the reduced end
//   in place of its row:
//   - Every reduced node of the chain becomes an added node, including a node in the middle
//     of the chain.
//   - For a reduced origin, the query adds every edge of the network that leaves a reduced
//     node of the chain.
//   - For a reduced destination, the query adds every edge of the network that enters a
//     reduced node of the chain. Such an edge comes from a reduced node of the chain, or from
//     an inbound node. An inbound node of a chain is a kept node with an edge into the chain
//     (searches_in_chain.hpp).
//   Each added edge has its weights in the metrics of the query. find_pareto_paths then walks
//   the chain itself. So each node of a path in the chain is a node of the network, and needs
//   no expansion.
//   Example: the query from node 2 to node 4 of HOW A RUN GOES, without routes to the
//   boundary. The chain of node 2 holds node 2 alone. Node 2 is added with the id 2, and the
//   query adds the edge 2 -> 1 of the network (0.5 hours, 3 kg). The chain of node 4 holds
//   node 4 alone, and node 4 is added with the id 3. Node 0 is an inbound node of this chain.
//   So the query adds the edge 0 -> 4 (1 hour, 2 kg). The arrays of the query are the arrays
//   of the example of HOW A RUN GOES, and the path is the same.
//   Why it is right:
//   - A route from a reduced origin to a kept node goes through reduced nodes only. So it
//     stays in the chain of the origin, and each of its edges is an added edge.
//   - A route from a kept node to a reduced destination stays in the chain of the
//     destination in the same way.
//   - So the query has every route that the stored rows would give, and the same Pareto
//     paths.
//   A label of find_pareto_paths is a path from an origin node to a node, with its totals
//   (pareto_paths.hpp). The search makes labels at every reduced node of the chain of each
//   reduced end. So it makes more labels than on a reduction with stored routes.
//
// THE EXPANSION OF A CONTRACTED EDGE
//   What it answers. The expansion of a contracted edge gives the hidden nodes of the edge.
//   Step 4 of HOW A RUN GOES expands each contracted edge of a path. Without routes to the
//   boundary, edge_next_expanded_edge_ids is empty. So step 4 cannot read the rest of a route
//   in the row of a hidden node. The query searches the chain of the edge in its place.
//   How two lists of totals are compared. The "difference" between the totals t of a route
//   and the weights w of an edge is one number. It is the largest value of
//   |t[m] - w[m]| / |w[m]| over the metrics m. It is relative because the metrics have
//   different units. A weight of 0 is divided by the smallest positive double in place of 0.
//   How a run goes. Take a contracted edge from u to v. find_hidden_nodes_of_contracted_edge
//   (searches_in_chain.hpp) runs find_pareto_paths from u to v, with the metrics of the query.
//   This search reads the edges of the chain of the nearest hidden node of the edge. The route
//   with the smallest difference to the edge gives the hidden nodes. A query expands each edge
//   once, even when several paths take it.
//   Example: a chain of the reduced nodes 5 and 6 joins the kept nodes 0 and 1.
//     edge     hours  kg
//     0 -> 5   1      4
//     5 -> 1   1      4
//     5 -> 6   1      0
//     0 -> 6   2      1
//     6 -> 1   2      1
//   The routes from node 0 to node 1 are 0, 5, 1 with (2, 8), 0, 6, 1 with (4, 2), and
//   0, 5, 6, 1 with (4, 5). The route 0, 6, 1 dominates the third route. So the reduction
//   keeps two contracted edges from node 0 to node 1, with (2, 8) and (4, 2). A path takes the
//   edge with (4, 2). find_pareto_paths in the chain returns the routes 0, 5, 1 and 0, 6, 1.
//   Their differences to (4, 2) are max(2 / 4, 6 / 2) = 3 and 0. So the path is 0, 6, 1.
//   Why it is right. Take a returned path, and a contracted edge e from u to v on this path.
//   The edge e stands for one route R of the chain. In each metric of the reduction, R has
//   the weight of e. Both sums add the same weights from u, in the same order. A plain sum is
//   a metric that create_metric makes as a weighted sum of other metrics with coefficients of
//   0 or more (ARCHITECTURE.md, section 4). In a metric of the query that is a plain sum, the
//   two can differ by rounding in their last digits.
//   - Suppose that another route of the chain dominates R in the metrics of the query.
//     "Dominates" has the meaning of the glossary of ARCHITECTURE.md, section 4.
//   - The reduction keeps every route from u to v that no other route dominates. So it keeps
//     an edge e2 from u to v that is not above the dominating route in any metric.
//   - Then e2 dominates e in the metrics of the query. So the same path with e2 in place of e
//     dominates the returned path, and the search does not return a path through e.
//   - So no route of the chain dominates R. find_pareto_paths returns R, or a route with the
//     totals of R. This route has the smallest difference, and gives the hidden nodes.
//   The caller then adds the weights of the edges of the network for the totals of each path.
//
// WHY THE RESULT IS RIGHT
//   - When the ends are not in one chain, a path of the network from an origin to a
//     destination passes kept nodes. They cut it into routes. Each route joins a node to a
//     kept node, or a kept node to a destination, through reduced nodes only. The rows of
//     the reduction hold each such route that no other route dominates, in every metric of
//     the reduction. So for each path of the network, the query has a path that is not above
//     it in any metric. Each path of the query is a path of the network with the same totals,
//     up to the rounding of the sums. So both have the same Pareto paths.
//     This holds with a dominance_tolerance of 0. With a value above 0, a search merges the
//     labels of a node that have nearly the same totals (THE TOLERANCE in pareto_paths.hpp).
//     The two graphs do not have the same nodes, so the two searches merge other labels, and
//     can return other paths. In both results, each Pareto path has a returned path within the
//     tolerance.
//   - A metric of the query is a metric of the reduction, or a plain sum of them. A route that
//     is not above another one in every metric of the reduction is not above it in a plain sum
//     either.
//   - Two edges between the same two nodes are two labels of the search, and the edge id of a
//     label keeps them apart. So a path has the totals of the edges of the reduction that it
//     takes.
//   - Both ends in one chain: a path between them can avoid every kept node. The caller then
//     searches the network.
//   - The search adds the weights of the reduction, which add the weights of each route from
//     its kept node. The caller adds the weights of the edges of the network for the totals
//     of a path, because the two sums can differ in their last bit.
//
// THE PURE-PYTHON VERSION
//   scgraph.search.kept_node_graph gives the same Pareto paths.

// Returns the four arrays of the graph of the kept nodes of `reduction`, in this order:
// kept_node_ids, node_first_edge_ids, edge_destination_node_ids, edge_reduction_edge_ids.
std::array<std::vector<int32_t>, 4> build_kept_node_graph(const GraphReduction& reduction);

// The four arrays of the graph of the kept nodes, read in place by a query
struct KeptNodeGraph {
    std::span<const int32_t> kept_node_ids;
    std::span<const int32_t> node_first_edge_ids;
    std::span<const int32_t> edge_destination_node_ids;
    std::span<const int32_t> edge_reduction_edge_ids;
};

// Returns every Pareto path from a node of origin_node_ids to a node of destination_node_ids,
// as node ids of the network, and first_key_at_stop, as find_pareto_paths_gap_by_gap does.
// The search calls raise_if_interrupted from time to time, so that the caller can stop it with an
// exception (find_pareto_paths). weights_of_metrics and
// inverse_weights_of_metrics give, for each metric of the query, the weight of each edge of
// reduced_graph and of reduced_inverse_graph.
// `network_edges` gives the edges of the network by origin, with their weights in each metric
// of the query. Only a reduction without routes to the boundary reads it. The caller gives a
// reduction of two metrics or more, and nodes of the network as ends. It checks that no origin
// node and no destination node are in one chain, and the arguments that find_pareto_paths does
// not check.
std::pair<std::vector<std::vector<int32_t>>, double> find_pareto_paths_on_reduction(
    const KeptNodeGraph& kept_node_graph, const GraphReduction& reduction,
    const std::vector<std::span<const double>>& weights_of_metrics,
    const std::vector<std::span<const double>>& inverse_weights_of_metrics, const GraphEdgeArrays& network_edges,
    const std::vector<int64_t>& origin_node_ids, const std::vector<int64_t>& destination_node_ids, int64_t max_paths,
    double dominance_tolerance, int64_t max_search_labels, const std::function<void()>& raise_if_interrupted);
