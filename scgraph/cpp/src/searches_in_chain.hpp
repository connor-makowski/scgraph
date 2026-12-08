#pragma once
#include <cstdint>
#include <span>
#include <vector>
#include "csr_graph.hpp"
#include "graph_reduction.hpp"

// This unit holds the searches inside one chain of a reduction without routes to the boundary
// (graph_reduction.hpp, A REDUCTION WITHOUT ROUTES TO THE BOUNDARY). A route to the boundary
// joins a reduced node to a boundary node of its chain, through reduced nodes only. A search
// follows it from the reduced node: forwards for an origin, backwards for a destination. A
// boundary node is an inbound node or an outbound node, defined below.
//
// THE VOCABULARY
//   - An inbound node of a chain is a boundary node with an edge into a reduced node of the
//     chain.
//   - An outbound node of a chain is a boundary node with an edge from a reduced node of the
//     chain.
//   - The index of a reduced node in `reduced_node_ids_of_the_chain` is its place in the list of
//     the reduced nodes of its chain, from 0. This list is in ascending node id. An index is not
//     a node id. A search keeps one value for each reduced node of the chain, by index, in arrays
//     of the size of the chain. The index of an inbound node in `inbound_node_ids_of_the_chain`
//     is its place in the list of the inbound nodes of its chain.
//
// WHAT IT ANSWERS
//   A chain is a group of reduced nodes joined by edges. Every search here goes through the
//   reduced nodes of one chain only, and stops at kept nodes. This unit has four searches:
//   - find_contracted_edges_of_the_chain, in the build: one shortest route from each inbound node
//     to each outbound node of the chain.
//   - find_routes_to_the_boundary runs in a query. It finds the routes to the boundary of a
//     reduced origin or destination, when the reduction does not store them.
//   - find_hidden_nodes_between, in a query: the hidden nodes of a route, to expand a path.
//   - find_hidden_nodes_of_contracted_edge, in get_pareto_paths: the hidden nodes of a contracted
//     edge of a reduction of several metrics. kept_node_graph.hpp explains this search (THE
//     EXPANSION OF A CONTRACTED EDGE).
//   The first three searches read one metric, and the sections of this file explain them.
//   Example, used in every part: the graph of graph_reduction.hpp, with the hours as its
//   one metric. Nodes 0 and 1 are kept. Nodes 2, 3 and 4 are reduced.
//     edge     hours
//     0 -> 2   0.5
//     2 -> 1   0.5
//     0 -> 3   1
//     3 -> 1   1
//     0 -> 4   1
//     4 -> 1   2
//   No edge joins two reduced nodes, so each reduced node is a chain of one reduced node:
//   chain 0 is node 2, chain 1 is node 3, chain 2 is node 4. Each chain has the inbound node 0
//   and the outbound node 1.
//
// WHAT IT READS
//   - The searches read the edges of the graph by origin. The search of the build also reads
//     the inverse edges: the same edges by destination.
//   - node_chain_ids of the reduction gives the chain of each reduced node, and -1 for a kept
//     node.
//   - Four lists of the reduction give the reduced nodes and the inbound nodes of each chain.
//     The reduced nodes of chain c are in reduced_node_ids_of_all_chains, in ascending node id.
//     They start at index_of_the_first_reduced_node_of_each_chain[c], and they end before
//     index_of_the_first_reduced_node_of_each_chain[c + 1]. The inbound nodes of chain c are
//     read from index_of_the_first_inbound_node_of_each_chain and
//     inbound_node_ids_of_all_chains in the same way. get_nodes_of_the_chain reads one chain of a list.
//   - find_index_in_the_reduced_node_ids_of_the_chain finds the index of a node with a binary
//     search in the list of the reduced nodes of its chain. The build has an array of this index
//     for each node, index_of_each_node_in_the_reduced_node_ids_of_its_chain, and reads it.
//   Example: index_of_the_first_reduced_node_of_each_chain is [0, 1, 2, 3] and
//   reduced_node_ids_of_all_chains is [2, 3, 4]. index_of_the_first_inbound_node_of_each_chain is
//   [0, 1, 2, 3] and inbound_node_ids_of_all_chains is [0, 0, 0]. Node 3 has the index 0 in the
//   list of the reduced nodes of chain 1.
//
// HOW EACH SEARCH GOES
//   Each search is Dijkstra's algorithm on the reduced nodes of the chain. It takes the reduced
//   node to visit with the smallest distance first.
//   - find_contracted_edges_of_the_chain runs one search from each outbound node, on the inverse
//     edges. A search gives one contracted edge for each inbound node that it reaches: the
//     weight of the route, its first hidden node and its last hidden node.
//   - find_routes_to_the_boundary starts at the reduced node. For a row of reduced_graph, it
//     follows the edges and gives one route to each kept node that it reaches. For a row of
//     reduced_inverse_graph, it follows the edges backwards and gives one route from each
//     inbound node that it reaches, with its hidden nodes. It first collects the edges of the
//     reduced nodes, so that it reads each edge of the graph once.
//   - find_hidden_nodes_between runs from one end of a route to the other end, and stops when no
//     shorter route to the other end is left. It returns the reduced nodes between the two ends.
//   Example: the search of the build for chain 1 starts at the outbound node 1. It reaches
//   the reduced node 3 at 1 hour, then the inbound node 0 at 2 hours: the contracted edge from
//   node 0 to node 1 has 2 hours, and node 3 is its first and its last hidden node.
//   find_routes_to_the_boundary(3, inverse = false) gives one route, to node 1, of 1 hour.
//   With inverse = true it gives one route, from node 0, of 1 hour, and no hidden node,
//   because the route is the edge from node 0 to node 3.
//
// WHY THE RESULT IS RIGHT
//   - An edge of the graph never joins two chains. So a route whose inner nodes are all
//     reduced stays in one chain, and a search inside the chain finds the shortest one.
//   - The weights are not negative, because the kernel builds a reduction without routes to the
//     boundary only then. So a reduced node that a search takes has its shortest distance.
//   - An edge of infinite weight is closed, and no search follows it, because a distance of
//     infinity never improves the distance of a reduced node.

// Every function below needs a reduction for which has_routes_to_the_boundary() is false. Only
// such a reduction holds the lists of its chains.

// ContractedEdge holds one contracted edge, as the searches of a chain find it. It holds the two
// kept nodes of the edge, its weight, and the first and the last hidden node of its route.
struct ContractedEdge {
    int32_t origin_node_id, destination_node_id, first_hidden_node_id, last_hidden_node_id;
    double weight;
};

// ThreadContextForSearchInChain holds the arrays that the searches of one chain reuse. Each
// thread has its own.
struct ThreadContextForSearchInChain {
    std::vector<int32_t> outbound_node_ids_of_the_chain;
    // These two arrays have one value for each reduced node of the chain at hand, by index in
    // `reduced_node_ids_of_the_chain`. They hold its best distance to the outbound node of the
    // current search, and the last hidden node of its route.
    std::vector<double> distance_from_each_reduced_node_to_the_outbound_node;
    std::vector<int32_t> last_hidden_node_id_from_each_reduced_node;
    // These three arrays have one value for each inbound node of the chain at hand, by index in
    // `inbound_node_ids_of_the_chain`. They hold the weight of its contracted edge to the outbound
    // node of the current search (infinity before the search reaches it), and the first and the
    // last hidden node of this edge.
    std::vector<double> weight_from_each_inbound_node_to_the_outbound_node;
    std::vector<int32_t> first_hidden_node_id_from_each_inbound_node;
    std::vector<int32_t> last_hidden_node_id_from_each_inbound_node;
    std::vector<std::pair<double, int32_t>> reduced_nodes_to_visit;
};

// RouteToTheBoundary holds one route between a reduced node and a kept node, inside the chain of
// the reduced node. It has the kept node, the weight of the route, and its hidden nodes in the
// order of the route.
struct RouteToTheBoundary {
    int kept_node_id;
    double weight;
    std::vector<int> hidden_node_ids;
};

// This function returns the nodes of the chain `chain_id` in one list of a reduction. The list
// holds the reduced nodes, with index_of_the_first_reduced_node_of_each_chain and
// reduced_node_ids_of_all_chains, or the inbound nodes, with
// index_of_the_first_inbound_node_of_each_chain and inbound_node_ids_of_all_chains.
inline std::span<const int32_t> get_nodes_of_the_chain(
    std::span<const int32_t> index_of_the_first_node_of_each_chain,
    std::span<const int32_t> node_ids_of_all_chains, int32_t chain_id) {
    // The places in node_ids_of_all_chains where the chain starts and ends.
    const int32_t first_index = index_of_the_first_node_of_each_chain[chain_id];
    const int32_t end_index = index_of_the_first_node_of_each_chain[chain_id + 1];
    return node_ids_of_all_chains.subspan(first_index, end_index - first_index);
}

// This function returns the index of the reduced node `node_id` in `reduced_node_ids_of_the_chain`.
// `reduced_node_ids_of_the_chain` lists the reduced nodes of its chain.
int32_t find_index_in_the_reduced_node_ids_of_the_chain(
    std::span<const int32_t> reduced_node_ids_of_the_chain, int32_t node_id);

// This function adds to `contracted_edges` the contracted edges of the chain `chain_id`: one
// shortest route from each inbound node to each outbound node.
// `index_of_each_node_in_the_reduced_node_ids_of_its_chain` gives the index of each reduced node in
// `reduced_node_ids_of_the_chain`. The reduction holds node_is_reduced, node_chain_ids and the
// four lists.
// `context` holds the arrays that the searches reuse.
void find_contracted_edges_of_the_chain(
    const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges, const GraphReduction& reduction,
    std::span<const int32_t> index_of_each_node_in_the_reduced_node_ids_of_its_chain, int32_t chain_id,
    ThreadContextForSearchInChain& context, std::vector<ContractedEdge>& contracted_edges);

// This function returns the routes to the boundary of the reduced node `node_id`. It gives one
// shortest route to each kept node that the node reaches through its chain, in ascending id of
// the kept nodes. If `inverse` is true, it gives the routes to the boundary of
// reduced_inverse_graph: one shortest route from each inbound node that reaches the node, with
// its hidden nodes. The routes of reduced_graph hold no hidden node, because no caller reads
// them.
std::vector<RouteToTheBoundary> find_routes_to_the_boundary(
    const CsrGraph& edges, const GraphReduction& reduction, int node_id, bool inverse);

// This function returns the nodes between the two ends of a shortest route from
// `origin_node_id` to `destination_node_id`. The inner nodes of this route are all reduced nodes
// of the chain `chain_id`. One end at least is a reduced node of the chain. The function returns
// no node when no such route exists.
std::vector<int> find_hidden_nodes_between(const CsrGraph& edges, const GraphReduction& reduction,
                                           int origin_node_id, int destination_node_id, int32_t chain_id);

// find_hidden_nodes_of_contracted_edge returns the hidden nodes of a contracted edge, on a
// reduction of several metrics without routes to the boundary. The edge goes from the kept node
// `origin_node_id` to the kept node `destination_node_id`, through the chain `chain_id`.
// `edges` gives the edges of the network, with their weights in the metrics of a query.
// `weights` gives the weights of the contracted edge in these metrics. The function runs
// find_pareto_paths (pareto_paths.hpp) on the edges of the chain. It returns the hidden nodes
// of the route with the smallest difference to `weights` (kept_node_graph.hpp, THE EXPANSION OF
// A CONTRACTED EDGE).
std::vector<int32_t> find_hidden_nodes_of_contracted_edge(const GraphEdgeArrays& edges, const GraphReduction& reduction,
                                                          int32_t chain_id, int32_t origin_node_id,
                                                          int32_t destination_node_id, std::span<const double> weights);
