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
// boundary node is an entry node or an exit node, defined below.
//
// WHAT IT ANSWERS
//   A chain is a group of reduced nodes joined by edges. A member of a chain is one of its
//   reduced nodes. An entry node is a kept node with an edge into a member, and an exit node
//   is a kept node with an edge from a member. Every search here goes through the members of
//   one chain only, and stops at kept nodes. The unit has three searches:
//   - find_contracted_edges_of_chain, in the build: one shortest route from each entry node
//     to each exit node of the chain.
//   - search_routes_to_boundary, in a query: the routes to the boundary of a reduced origin or
//     destination, which the reduction does not hold.
//   - find_hidden_nodes_between, in a query: the hidden nodes of a route, to expand a path.
//   Example, used in every part: the graph of graph_reduction.hpp, with the hours as its
//   one metric. Nodes 0 and 1 are kept. Nodes 2, 3 and 4 are reduced.
//     edge     hours
//     0 -> 2   0.5
//     2 -> 1   0.5
//     0 -> 3   1
//     3 -> 1   1
//     0 -> 4   1
//     4 -> 1   2
//   No edge joins two reduced nodes, so each reduced node is a chain of one member: chain 0
//   is node 2, chain 1 is node 3, chain 2 is node 4. Each chain has the entry node 0 and the
//   exit node 1.
//
// WHAT IT READS
//   - The edges of the graph by origin. The search of the build also reads the inverse
//     edges: the same edges by destination.
//   - node_chain_ids of the reduction: the chain of each reduced node, -1 for a kept node.
//   - Four lists of the reduction: the members of chain c are member_node_ids[
//     chain_first_member_ids[c]] to member_node_ids[chain_first_member_ids[c + 1] - 1], in
//     ascending node id, and its entry nodes are read from chain_first_entry_ids and
//     entry_node_ids in the same way. get_nodes_of_chain reads one chain of a list.
//   - The member id of a member is its place in the list of the members of its chain, from
//     0. A search keeps its distances in arrays by member id, of the size of the chain.
//     find_member_id_of_node finds the member id of a node with a binary search in this list. The
//     build has an array of the member id of each node, member_id_of_each_node, and reads it.
//   Example: chain_first_member_ids is [0, 1, 2, 3] and member_node_ids is [2, 3, 4].
//   chain_first_entry_ids is [0, 1, 2, 3] and entry_node_ids is [0, 0, 0]. Node 3 is the
//   member 0 of chain 1.
//
// HOW EACH SEARCH GOES
//   Each search is Dijkstra's algorithm on the members of the chain. It takes the member
//   to visit with the smallest distance first.
//   - find_contracted_edges_of_chain runs one search from each exit node, on the inverse
//     edges. A search gives one contracted edge for each entry node that it reaches: the
//     weight of the route, its first hidden node and its last hidden node.
//   - search_routes_to_boundary starts at the reduced node. For a row of reduced_graph, it
//     follows the edges and gives one route to each kept node that it reaches. For a row of
//     reduced_inverse_graph, it follows the edges backwards and gives one route from each
//     entry node that it reaches, with its hidden nodes. It first collects the edges of the
//     members, so that it reads each edge of the graph once.
//   - find_hidden_nodes_between runs from one end of a route to the other end, and stops when no
//     shorter route to the other end is left. It returns the members between the two ends.
//   Example: the search of the build for chain 1 starts at the exit node 1. It reaches
//   member 3 at 1 hour, then the entry node 0 at 2 hours: the contracted edge from node 0 to
//   node 1 has 2 hours, and node 3 is its first and its last hidden node.
//   search_routes_to_boundary(3, inverse = false) gives one route, to node 1, of 1 hour.
//   With inverse = true it gives one route, from node 0, of 1 hour, and no hidden node,
//   because the route is the edge from node 0 to node 3.
//
// WHY THE RESULT IS RIGHT
//   - An edge of the graph never joins two chains. So a route whose inner nodes are all
//     reduced stays in one chain, and a search inside the chain finds the shortest one.
//   - The weights are not negative, because the kernel builds a reduction without routes to the
//     boundary only then. So a member that a search takes has its shortest distance.
//   - An edge of infinite weight is closed, and no search follows it, because a distance of
//     infinity never improves the distance of a member.

// Every function below needs a reduction for which has_routes_to_boundary() is false. Only such a
// reduction holds the lists of its chains.

// ContractedEdge holds one contracted edge, as the searches of a chain find it. It holds the two
// kept nodes of the edge, its weight, and the first and the last hidden node of its route.
struct ContractedEdge {
    int32_t origin_node_id, destination_node_id, first_hidden_node_id, last_hidden_node_id;
    double weight;
};

// ThreadContextForSearchInChain holds the arrays that the searches of one chain reuse. Each thread
// has its own.
struct ThreadContextForSearchInChain {
    std::vector<int32_t> exit_node_ids;
    // These two arrays have one value for each member of the chain at hand, by member id. They
    // hold its best distance to the exit node of the current search, and the last hidden node
    // of its route.
    std::vector<double> distance_from_each_member_to_exit_node;
    std::vector<int32_t> member_last_hidden_node_ids;
    // These three arrays have one value for each entry node of the chain at hand, by entry id.
    // They hold the weight of its contracted edge to the exit node of the current search
    // (infinity before the search reaches it), and the first and the last hidden node of this
    // edge. The entry id of an entry node is its place in the list of the entry nodes of the
    // chain.
    std::vector<double> weight_from_each_entry_node_to_exit_node;
    std::vector<int32_t> entry_first_hidden_node_ids, entry_last_hidden_node_ids;
    std::vector<std::pair<double, int32_t>> members_to_visit;
};

// RouteToBoundary holds one route between a reduced node and a kept node, inside the chain of the
// reduced node. It has the kept node, the weight of the route, and its hidden nodes in the
// order of the route.
struct RouteToBoundary {
    int kept_node_id;
    double weight;
    std::vector<int> hidden_node_ids;
};

// This function returns the nodes of the chain `chain_id` in one list of a reduction. The list
// holds the members, with chain_first_member_ids and member_node_ids, or the entry nodes, with
// chain_first_entry_ids and entry_node_ids.
inline std::span<const int32_t> get_nodes_of_chain(std::span<const int32_t> chain_first_ids,
                                                   std::span<const int32_t> node_ids, int32_t chain_id) {
    return node_ids.subspan(chain_first_ids[chain_id], chain_first_ids[chain_id + 1] - chain_first_ids[chain_id]);
}

// This function returns the member id of the member `node_id`. `member_node_ids` lists the
// members of its chain.
int32_t find_member_id_of_node(std::span<const int32_t> member_node_ids, int32_t node_id);

// This function adds to `contracted_edges` the contracted edges of the chain `chain_id`: one
// shortest route from each entry node to each exit node. `member_id_of_each_node` gives the member
// id of each reduced node. The reduction holds node_is_reduced, node_chain_ids and the four lists.
// `context` holds the arrays that the searches reuse.
void find_contracted_edges_of_chain(const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges,
                                    const GraphReduction& reduction, std::span<const int32_t> member_id_of_each_node,
                                    int32_t chain_id, ThreadContextForSearchInChain& context,
                                    std::vector<ContractedEdge>& contracted_edges);

// This function returns the routes to the boundary of the reduced node `node_id`. It gives one
// shortest route to each kept node that the node reaches through its chain, in ascending id of
// the kept nodes. If `inverse` is true, it gives the routes to the boundary of
// reduced_inverse_graph: one shortest route from each entry node that reaches the node, with
// its hidden nodes. The routes of reduced_graph hold no hidden node, because no caller reads
// them.
std::vector<RouteToBoundary> search_routes_to_boundary(const CsrGraph& edges,
                                                       const GraphReduction& reduction, int node_id,
                                                       bool inverse);

// This function returns the nodes between the two ends of a shortest route from
// `origin_node_id` to `destination_node_id`. The inner nodes of this route are all members of
// the chain `chain_id`. One end at least is a member of the chain. The function returns no node
// when no such route exists.
std::vector<int> find_hidden_nodes_between(const CsrGraph& edges, const GraphReduction& reduction, int origin_node_id,
                                     int destination_node_id, int32_t chain_id);
