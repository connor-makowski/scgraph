#pragma once
#include <cstdint>
#include <functional>
#include <memory>
#include <optional>
#include <span>
#include <utility>
#include <vector>

// build_graph_reduction builds the reduction of a graph: two smaller graphs that give the
// same shortest lengths, for one metric or for several. Graph.create_reduction calls it with
// the weights of the graph as its one metric.
//
// WHAT IT ANSWERS
//   A reduction rule marks some nodes of a graph (node_marking.hpp). A marked node
//   is a "reduced" node, and the other nodes are "kept" nodes. A "route" joins a node to a kept
//   node, and every node between its two ends is reduced. A route has one weight for each
//   metric: the sum of the weights of its edges. Take two routes between the same two nodes.
//   A route "dominates" the other when it is not above it in any metric and is below it in one
//   (ARCHITECTURE.md, section 4).
//   build_graph_reduction returns, for each node and each kept node, every route that no
//   other route dominates. Of several routes with the same weights, it returns one. With one
//   metric, this is one shortest route for each pair of nodes. With a limit
//   `max_edge_count_of_node_to_remove_beaten_edges` other than 0, the kernel then removes each
//   edge between two kept nodes that a route of two edges beats (BEATEN EDGES).
//   Example, used in every part: five nodes and six one-way edges, with two metrics, hours
//   and kg. Nodes 0 and 1 are kept. Nodes 2, 3 and 4 are reduced.
//     edge     hours  kg
//     0 -> 2   0.5    2
//     2 -> 1   0.5    3
//     0 -> 3   1      1
//     3 -> 1   1      2
//     0 -> 4   1      2
//     4 -> 1   2      2
//   Three routes join node 0 to node 1: through node 2 (1 hour, 5 kg), through node 3
//   (2 hours, 3 kg) and through node 4 (3 hours, 4 kg). The route through node 3 dominates
//   the route through node 4. So the reduction holds two routes from node 0 to node 1.
//
// HOW THE DATA IS STORED
//   A reduction (GraphReduction) holds flat arrays of a fixed type and a few numbers. It is
//   never changed. An array holds node ids and edge ids only, so a later change can write the
//   arrays to a file and map it. The reduction reads each array in place through an owner that
//   keeps the memory alive.
//   - node_is_reduced (uint8, one for each node): 1 for a reduced node.
//   - node_chain_ids (int32, one for each node): a "chain" is a group of reduced nodes
//     joined by edges. The array gives the chain of a reduced node, and -1 for a kept node.
//   - Two reduced graphs. An edge of the row of a node in reduced_graph stands for one route
//     from this node to a kept node. An edge of the row of a node in reduced_inverse_graph
//     stands for one route from a kept node to this node. Each has a row for every node, kept
//     or reduced, in five kinds of arrays:
//       node_first_edge_ids (int32, one for each node, and one more): the edges of the row
//         of the node node_id have the ids node_first_edge_ids[node_id] to
//         node_first_edge_ids[node_id + 1] - 1.
//       edge_destination_node_ids (int32, by edge id) gives the kept node at the other end
//         of the route.
//       one array of weights for each metric (float64, by edge id). A graph reads the
//         arrays that the metrics share, and the weights of its own metric.
//       edge_nearest_hidden_node_ids (int32, by edge id): the "hidden nodes" of an edge are
//         the reduced nodes of its route. The array gives the nearest hidden node of the
//         edge: the hidden node of its route next to the node of its row, or -1 when the
//         route is one edge of the graph.
//       edge_next_expanded_edge_ids (int32, by edge id): the edge, in the row of the nearest
//         hidden node, that stands for the rest of the route, or -1. The expansion of a path
//         gives the nearest hidden node of an edge, then expands this edge next. The array is
//         needed because a row can hold two edges to one kept node. The nearest hidden node
//         alone does not say which of them the route follows. With one metric, a row holds
//         one edge to each kept node, and this array is empty. The edge to expand next is
//         then the edge of the row of the nearest hidden node to the same kept node.
//   - A row is sorted by the ascending id of the kept node, then by the ascending weights,
//     metric after metric. So a search finds an edge to a kept node with a binary search.
//   - The reduction stores the largest finite weight and the median finite weight of
//     reduced_graph for each metric. The searches with buckets need them, and a graph that
//     starts to read a reduction must not read every weight.
//   Example: reduced_graph has the rows
//     node_first_edge_ids           [0, 2, 2, 3, 4, 5]
//     edge id                        0    1    2    3    4
//     row of node                    0    0    2    3    4
//     edge_destination_node_ids     [1,   1,   1,   1,   1]
//     hours                         [1,   2,   0.5, 1,   2]
//     kg                            [5,   3,   3,   2,   2]
//     edge_nearest_hidden_node_ids  [2,   3,  -1,  -1,  -1]
//     edge_next_expanded_edge_ids   [2,   3,  -1,  -1,  -1]
//   Edge 1 is the route of 2 hours and 3 kg. Its nearest hidden node is node 3, and the edge
//   that is expanded next is edge 3, which has no hidden node. So the route is 0, 3, 1.
//
// HOW A RUN GOES
//   1. Number the chains: one search over the edges between reduced nodes.
//   2. Build reduced_graph. One search starts at each kept node, in ascending id, and
//      follows the edges backwards. It goes through reduced nodes and stops at kept nodes.
//      A "label" is one route from a node to the kept node of the search, with its weights.
//      The search takes the labels in the ascending order of their weights, metric after
//      metric. Of two labels with the same weights, it takes first the label with the smaller
//      node id, then the label that it made first. It drops a
//      label when a label taken before at the same node dominates it. It also drops a label
//      with the same weights as a label taken before at the same node. Otherwise the label
//      is "permanent": the row of its node gets one edge, and the search extends the label
//      along each edge that enters a reduced node. With one metric this is Dijkstra's
//      algorithm, and it has its own loop. This loop also accepts negative weights. A node
//      that it takes again, with a smaller weight, keeps one edge, with the new weight and
//      the new nearest hidden node. The loop throws NegativeCycleException when a search
//      finds a cycle of negative length. Example: with one more edge from node 1 to node 3
//      of -4 hours, the search from node 1 takes node 3 at 1 hour, by the edge from node 3
//      to node 1. The new edge then gives node 1 the distance -3. Node 1 is the kept node
//      of the search, at 0: the cycle 1, 3, 1 has the length -3.
//   3. Build reduced_inverse_graph in the same way, with searches that follow the edges
//      forwards.
//   4. Sort the edges of each reduced graph by row with a counting sort, which keeps the
//      order of the edges of one row. The searches ran in the order of the kept nodes, and
//      each took its labels in the order of their weights: this is the order of a row.
//   5. With a limit of the removal of the beaten edges other than 0, remove them (BEATEN EDGES).
//   6. Compute the largest and the median finite weight of each metric.
//   Example: the search from node 1 for reduced_graph, with (hours, kg).
//     label taken        result
//     node 1, (0, 0)     the start; makes node 2 (0.5, 3), node 3 (1, 2), node 4 (2, 2)
//     node 2, (0.5, 3)   permanent: edge 2; makes node 0 (1, 5)
//     node 3, (1, 2)     permanent: edge 3; makes node 0 (2, 3)
//     node 0, (1, 5)     permanent: edge 0, through node 2; node 0 is kept, the label stops
//     node 4, (2, 2)     permanent: edge 4; makes node 0 (3, 4)
//     node 0, (2, 3)     permanent: edge 1, through node 3
//     node 0, (3, 4)     dropped: the label (2, 3) dominates it
//
// WHY THE RESULT IS RIGHT
//   - With several metrics, the weights must not be negative: the kernel refuses a negative
//     weight. So a label that extends another one has weights not below it. The search takes
//     the labels in ascending order. So a label taken later never dominates a permanent label
//     of the same node, unless it has the same weights.
//   - A dropped label loses no route. Take a route that continues a dropped label, and
//     continue the label that dominates it in the same way. The second route dominates the
//     first route, or has its weights.
//   - A shortest route of one metric is never dominated, except by a route with the same
//     weight in this metric. So a row holds a route with the smallest weight of each metric.
//     A search by one metric then finds the lengths of the original graph. Example: by the
//     hours, the best edge from node 0 to node 1 is edge 0, with 1 hour. By the kg, it is
//     edge 1, with 3 kg.
//   - Take one metric and a negative weight. A search can give a smaller distance to a node
//     that it has already taken. It does so only when the route of the node that gives the
//     smaller distance does not go through this node. Otherwise this route and the improving edge are a cycle of
//     negative length, and the search throws. So the nodes before each node always form a
//     route with no node twice. Each distance is at least the length of such a route, so the
//     search ends. A search does not go through a kept node. So it does not see a cycle
//     through two kept nodes. Such a cycle stays in the reduced graph, as it is in the
//     original graph. It does not see a
//     cycle that no search reaches either.
//   - A weight is the sum of the weights of the edges of the route, added from the kept
//     node of the search. The C++ kernel and the pure-Python kernel add in the same order,
//     so they give the same weights to the last bit.
//   - One search builds an edge with its weights, its nearest hidden node and the edge that
//     is expanded next. So the three always describe the same route.
//
// A REDUCTION WITHOUT ROUTES TO THE BOUNDARY
//   What it answers. A search visits kept nodes only. So a query that starts or ends at a
//   reduced node must first reach the kept nodes around its chain. A route to the boundary
//   joins a reduced node to a boundary node of its chain, through reduced nodes only. A
//   search follows it from the reduced node: forwards for an origin, backwards for a
//   destination. A boundary node of a chain is a kept node with an edge to or from the chain.
//   The row of a reduced node holds its routes to the boundary: one edge for each route. Most
//   edges of a reduction are routes to the boundary, and a query reads the routes of two
//   nodes at most: its origin and its destination. When the chains are short, a query finds
//   these routes with one search inside the chain. The kernel then builds the rows of the kept
//   nodes only. The reduction uses less memory, and its build takes less time. The passes of
//   the reduction rules limit the size of the chains for this purpose (node_marking.hpp).
//   The argument `routes_to_the_boundary` of build_graph_reduction chooses the form. Its comment
//   gives the cases of each form. has_routes_to_the_boundary() says which form a reduction has.
//
//   How the data is stored.
//   - A "contracted edge" is an edge between two kept nodes that stands for a route through
//     reduced nodes. The row of a kept node holds its edges of the graph to kept nodes, and
//     its contracted edges.
//   - The row keeps every route to a kept node that no other route to this node dominates.
//     So with several metrics, a row can hold two edges to one kept node. With one metric, a
//     row holds one edge to each kept node, the shortest route.
//   - The row of a reduced node is empty.
//   - reduced_inverse_graph holds the same edges by their destination. In
//     reduced_inverse_graph, the nearest hidden node of an edge is the last hidden node of
//     its route.
//   - edge_next_expanded_edge_ids is empty, because it would point into the rows of the
//     reduced nodes. A query finds the hidden nodes of an edge with a search in its chain.
//   - Four arrays list the reduced nodes and the inbound nodes of each chain. Inbound nodes,
//     outbound nodes and indexes in a chain are defined in searches_in_chain.hpp.
//   Example: the five nodes of WHAT IT ANSWERS, with their two metrics. Nodes 2, 3 and 4 are
//   three chains of one reduced node. Each chain has the inbound node 0 and the outbound
//   node 1. The row of node 0 holds two contracted edges to node 1:
//     contracted edge      hours  kg  nearest hidden node
//     0 -> 1, through 2    1      5   2
//     0 -> 1, through 3    2      3   3
//   The route through node 4 (3 hours, 4 kg) is not an edge, because the route through
//   node 3 dominates it. The rows of nodes 2, 3 and 4 are empty. With the hours as the one
//   metric, the row of node 0 holds the first edge only.
//
//   How a run goes.
//   1. Number the chains, and list the reduced nodes and the inbound nodes of each chain.
//   2. With one metric, find one shortest route from each inbound node to each outbound node
//      of each chain (find_contracted_edges_of_the_chain, searches_in_chain.hpp). The chains
//      are the tasks of the threads (tasks_on_threads.hpp).
//      With several metrics, run one search with labels from each kept node. Step 2 of HOW A
//      RUN GOES defines a label and a permanent label. This search follows the edges
//      forwards, and stops at each kept node that it reaches. Each permanent label at a kept
//      node gives one contracted edge when its route passes a reduced node. The edge has the
//      weights of the label. The kept nodes are the tasks of the threads. This search reads
//      no inverse weight, so the kernel builds none.
//   3. Write the rows of the kept nodes. A row gets the routes of step 2 that start at its
//      node, and the edges of the graph from its node to a kept node. Of the edges between
//      the same two kept nodes, the row keeps each edge that no other edge dominates. Then
//      write reduced_inverse_graph from these rows.
//   Example with one metric, the hours: chain 0 is node 2, and its one route from node 0 to
//   node 1 takes 1 hour. The routes through node 3 and node 4 take 2 and 3 hours. Step 3 keeps
//   the edge of 1 hour.
//   Example with two metrics, (hours, kg): the search from node 0 takes node 2 at (0.5, 2),
//   node 3 at (1, 1) and node 4 at (1, 2). It then takes node 1 at (1, 5) through node 2, and
//   at (2, 3) through node 3. These two labels give the two contracted edges. The search drops
//   the label (3, 4) of node 1 through node 4, because the label (2, 3) dominates it.
//   A query reads this reduction in GraphReducer (graph_reducer.hpp). get_pareto_paths reads
//   it in kept_node_graph.hpp. searches_in_chain.hpp explains the searches of a query inside a
//   chain.
//
//   Why the result is right.
//   - An edge of the graph never joins two chains. So a route between two kept nodes, with
//     reduced nodes only between them, stays in one chain. With one metric, the searches of
//     step 2 find the shortest such route.
//   - With several metrics, the search from a kept node keeps every route to each kept node
//     that no other route dominates. WHY THE RESULT IS RIGHT gives the reasons.
//   - The search of a query finds the routes to the boundary that the missing rows would hold.
//     So a query gives the same lengths with both forms, and the same Pareto paths.
//   - With one metric, this form adds the weights of a contracted edge from its destination
//     (same order as reduced_graph with stored routes, opposite of reduced_inverse_graph). With
//     several metrics, it adds them from its origin (opposite of reduced_graph with stored
//     routes). So the two forms can differ in the last bit of a weight. Of two routes whose
//     weights differ only in this bit, each form can keep another route.
//   - The rows do not depend on the count of threads, or on the thread that ran a task. A
//     thread writes the routes of its tasks to its own list of edges. Step 3 orders the edges
//     of a row by their kept node, then by their weights, then by their nearest hidden node. An
//     edge of the graph has no hidden node, so it comes first among equal weights. So the edges
//     that stay between two nodes are always the same.
//
// BEATEN EDGES
//   What it answers. An edge between two kept nodes is "beaten" when a route of two edges
//   through a third kept node is shorter than the edge. No shortest route takes a beaten edge,
//   but each search reads it. The kernel removes the beaten edges from both reduced graphs.
//   The caller gives the limit of the step in the argument
//   `max_edge_count_of_node_to_remove_beaten_edges`. The step reads a route of two edges only
//   when the node between its two edges has no more edges out than the limit (part "The limit"
//   of BEATEN EDGES). The limit 0 removes no edge,
//   and the limit can keep some beaten edges. Every shortest length stays, up to rounding in
//   its last digits.
//   The value comes from the setting of create_reduction(). The rule of its value "auto" is in
//   scgraph/graph_utils.py. The second level reduces most kept nodes of the first level. So the
//   nodes that it keeps are joined by many contracted edges (ARCHITECTURE.md, section 4), and
//   many of these edges are beaten.
//   Example, used in every part: three kept nodes A, B and C, and three one-way edges.
//     edge     weight
//     A -> B   4
//     B -> C   3
//     A -> C   9
//   The route A, B, C has the weight 4 + 3 = 7. 7 is below 9, so the edge from A to C is beaten.
//
//   How the data is stored. The step adds no array. The rows of the kept nodes hold fewer
//   edges. Each row stays sorted by its kept nodes, and each edge keeps its nearest hidden
//   node. The step changes no row of a reduced node. With one metric, no array holds an edge
//   id, so the ids of the edges can change. The reduction records the limit with which the
//   kernel removed the beaten edges, 0 when it removed none.
//   Example: in reduced_graph, the row of A holds the edges to B and to C before the step. After
//   the step, it holds the edge to B only. In reduced_inverse_graph, the row of C then holds
//   the edge from B only.
//
//   How a run goes.
//   1. Take a kept node u. An array gives, for each node v, the id of the edge from u to v in
//      reduced_graph, or -1.
//   2. Mark the beaten edges of the row of u. A route u, k, v has the node k between its two
//      edges, and k is the end of an edge from u. For each edge from k to a node v, the array
//      of step 1 gives the edge from u to v. This edge is beaten when it weighs more than the
//      edge from u to k and the edge from k to v together. A node k with more edges out than
//      the limit gives no route (part "The limit" of BEATEN EDGES).
//   3. Mark the same edges in reduced_inverse_graph. The edge from u to v is in the row of v
//      there. This row is sorted by its kept nodes, so a binary search finds u in it.
//   4. After the last kept node, remove the marked edges from both reduced graphs.
//   Example, for the row of A: step 1 gives the edge A -> B for B, and the edge A -> C for C.
//   With k = B, 4 + 3 = 7 < 9, so step 2 marks the edge from A to C. With k = C, the row of C
//   is empty, so it gives nothing. Step 2 reads the weights before any removal, so the order of
//   the kept nodes does not change the marks.
//
//   What the time depends on. For each kept node u, step 2 reads each route of two edges that
//   starts at u. So the time grows with the sum, over the edges between kept nodes, of the
//   edge count of the node at their end. Through one node k, the count of these routes is its
//   edges in times its edges out.
//   Example: a kept node H has edges to and from 4 kept nodes, and these 4 nodes have no other
//   edge. Each of the 4 edges into H reads the 4 edges of the row of H. Each of the 4 edges out
//   of H reads 1 edge. Step 2 reads 4 x 4 + 4 x 1 = 20 routes. With 1,000 neighbors in place of
//   4, H alone would give 1,000 x 1,000 routes.
//
//   The limit. A node k with more edges out than the limit gives no route. So step 2 reads at
//   most this count of routes for each edge of the level, and the time of the step grows as
//   the edge count. A level whose kept nodes all have more edges keeps its beaten edges, and
//   its searches read more edges.
//   Example: with the limit 3, H of the example with 4 neighbors gives no route, and step 2
//   reads 4 routes, one for each edge out of H.
//
//   Why the result is right.
//   - No shortest length changes. With weights that are not negative, each edge of the route
//     weighs no more than the route: 4 <= 7 and 3 <= 7. The route weighs less than the beaten
//     edge: 7 < 9. So both edges of the route are lighter than the beaten edge.
//     Take a removed edge from u to v. The claim is that a route of edges that stay joins u to
//     v, and weighs less than the edge. Take the removed edges from the lightest to the
//     heaviest. The edge from u to k stays, or it is removed and lighter, so the claim already
//     holds for it. The same is true of the edge from k to v. So u joins k, and k joins v, by
//     edges that stay, with no more weight than the two edges. The claim holds for the edge
//     from u to v.
//     Example: from A to C, the shortest length is 7 before and after the step.
//   - The step can remove only a part of the beaten edges, because of the limit. The claim
//     still holds: each removed edge is beaten by a route of two lighter edges, and the proof by
//     the order of the weights reads only these removed edges.
//   - An edge on a shortest route stays, because the comparison is strict. A route of two edges
//     that is shorter than this edge would give a shorter route. A tie keeps the edge.
//     Example: with an edge of weight 7 from A to C, 4 + 3 < 7 is false, and both routes stay.
//     A search can then return either route.
//   - A tie must keep the edge when weights can be 0. Take edges of weight 0 in both directions
//     between A, B and C, so six one-way edges. With "<", 0 + 0 < 0 is false, and every edge
//     stays. With "<=", the route through C beats the edge from A to B. The route through B
//     beats the edge from A to C. Both edges go, and A loses every route to C.
//   - In 64-bit numbers, 0.1 + 0.7 is below 0.8. So a route that ties with an edge in decimal
//     can remove it, and a length can change in its last digits.
//   - An edge of infinite weight is closed. A route of two open edges beats it. A route through
//     a closed edge has an infinite weight, so it beats no edge.
//   - With one metric, a row holds one edge to each kept node, so the step never sees two edges
//     between the same two nodes. With several metrics, a row can hold several edges to one
//     kept node, and the kernel removes no edge.
//   - The removal of an edge can break a cycle of negative length through kept nodes. A search
//     then returns a length where it must raise NegativeCycleError. So the kernel removes no
//     edge when a weight of reduced_graph is negative.
//   - A query that starts or ends at a reduced node adds a route to the boundary. The row of
//     the reduced node holds this route, or a search in the chain finds it in the graph. The
//     step changes neither.

// One of the two reduced graphs of a reduction. Each array is read in place.
struct ReducedGraphArrays {
    std::span<const int32_t> node_first_edge_ids;
    std::span<const int32_t> edge_destination_node_ids;
    std::span<const int32_t> edge_nearest_hidden_node_ids;
    // Empty for a reduction of one metric
    std::span<const int32_t> edge_next_expanded_edge_ids;
    std::vector<std::span<const double>> weights_of_metrics;
};

// The reduction of a graph, for one metric or more. Several graphs can read one reduction:
// each holds a shared pointer to it. `owner` keeps the memory of every array alive: the
// arrays that the kernel allocated, or the reduction and the weights that the binding
// with_metric_weights reads.
struct GraphReduction {
    std::shared_ptr<const void> owner;
    int32_t node_count = 0;
    int32_t kept_node_count = 0;
    std::span<const uint8_t> node_is_reduced;
    std::span<const int32_t> node_chain_ids;
    ReducedGraphArrays reduced_graph;
    ReducedGraphArrays reduced_inverse_graph;
    // For each metric, the largest and the median finite weight of reduced_graph, 0 when it
    // has no finite weight
    std::vector<double> largest_finite_weights;
    std::vector<double> median_finite_weights;
    // The four arrays below list the reduced nodes and the inbound nodes of each chain when the
    // reduction has no routes to the boundary, and they are empty otherwise.
    // The reduced nodes of chain c are reduced_node_ids_of_all_chains from
    // index_of_the_first_reduced_node_of_each_chain[c] up to, but not including,
    // index_of_the_first_reduced_node_of_each_chain[c + 1]. Its inbound nodes are read from
    // index_of_the_first_inbound_node_of_each_chain and inbound_node_ids_of_all_chains in the
    // same way. Both are in ascending node id. The reduced node of index i in chain c is
    // reduced_node_ids_of_all_chains[index_of_the_first_reduced_node_of_each_chain[c] + i].
    std::span<const int32_t> index_of_the_first_reduced_node_of_each_chain;
    std::span<const int32_t> reduced_node_ids_of_all_chains;
    std::span<const int32_t> index_of_the_first_inbound_node_of_each_chain;
    std::span<const int32_t> inbound_node_ids_of_all_chains;
    // max_edge_count_of_node_to_remove_beaten_edges is the limit with which
    // build_graph_reduction removed the beaten edges (BEATEN EDGES), 0 when it removed none, and
    // std::nullopt for no limit. The reduction with routes to the boundary of a level reads it
    // (graph_reducer.hpp).
    std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges = 0;

    // This function returns false when the rows of the reduced nodes are empty. The reduction
    // then has no routes to the boundary.
    bool has_routes_to_the_boundary() const { return index_of_the_first_reduced_node_of_each_chain.empty(); }
};

// The edges of a graph by origin, with one array of weights for each metric, by edge id
struct GraphEdgeArrays {
    std::span<const int32_t> node_first_edge_ids;
    std::span<const int32_t> edge_destination_node_ids;
    std::vector<std::span<const double>> weights_of_metrics;
};

// Appends the hidden nodes of the edge `edge_id` of `reduced_graph` to `node_ids`, in the order
// of its route from the node of its row. The reduction must store routes to the boundary.
// Without edge_next_expanded_edge_ids (one metric), the row of a hidden node holds one edge to
// each kept node, and the edge to the kept node of `edge_id` stands for the rest of the route.
void append_hidden_nodes(const ReducedGraphArrays& reduced_graph, int32_t edge_id, std::vector<int32_t>& node_ids);

// The largest and the median finite weight of `weights`, 0 for each when no weight is finite.
// The median is the weight in the middle of the sorted finite weights. The kernel computes the
// two numbers of each metric of a reduction with this function, and with_metric_weights
// computes them for its weights.
// Example: the finite weights 1, 2, 0.5, 1, 2 have the median 1, the third of 0.5, 1, 1, 2, 2.
std::pair<double, double> find_largest_and_median_finite_weight(std::span<const double> weights);

// RoutesToTheBoundary is the setting routes_to_the_boundary of create_reduction() for one
// level. AUTO lets build_graph_reduction choose with the rule of should_store_routes_to_the_boundary.
// scgraph.helpers.graph_reduction.RoutesToTheBoundary has the same three values.
enum class RoutesToTheBoundary { AUTO, STORED, SEARCHED };

// MIN_KEPT_NODE_COUNT_PER_NODE_OF_THE_LARGEST_CHAIN_TO_SEARCH_ROUTES is the constant of the rule
// of routes_to_the_boundary = "auto". A level does not store its routes to the boundary when it
// keeps this count of nodes, or more, for each node of its largest chain. A query on this level
// then finds the routes with a search in a chain (searches_in_chain.hpp). The value 140 comes
// from a comparison of a level with stored routes and the same level without them. Below this
// value, a query without stored routes took more time.
inline constexpr int64_t MIN_KEPT_NODE_COUNT_PER_NODE_OF_THE_LARGEST_CHAIN_TO_SEARCH_ROUTES = 140;

// should_store_routes_to_the_boundary applies the rule of routes_to_the_boundary = "auto" to one
// level. The docstring of Graph.create_reduction (scgraph/graph_reducer.py) states the rule for
// a user.
//
// WHY THE RULE HOLDS
//   A search in a chain visits the reduced nodes of one chain (searches_in_chain.hpp). A query on
//   a level without stored routes runs a search in a chain for a reduced origin and for a reduced
//   destination. It also runs one for each contracted edge of its path with hidden nodes. Each of
//   these searches reads the nodes of one chain at most. The search of the query reads the kept
//   nodes of the level. So the searches in a chain add little time when the level keeps many
//   nodes for each node of its largest chain.
//   The argument `kept_node_count` counts the kept nodes with an edge only, because a search
//   never visits a node with no edge. The graph of a second level keeps the node ids of the first
//   level. In this graph, a reduced node of the first level has an empty row. So it has no edge,
//   and it is not counted.
//   Example: a level keeps 2,000 nodes and its largest chain has 200 nodes. 140 x 200 = 28,000.
//   2,000 is below 28,000, so the function returns true.
//
// THE FIRST LEVEL OF TWO LEVELS
//   With two levels and one metric, a search reads the kept nodes of the second level. These
//   nodes are few, so a search in a chain of the first level is a large part of a query. So
//   with AUTO, build_graph_reduction stores the routes of the first level of two levels when
//   the reduction has one metric. With several metrics, get_pareto_paths searches the kept nodes
//   of the first level. So the first level of a reduction with several metrics follows the rule
//   of one level.
bool should_store_routes_to_the_boundary(int64_t kept_node_count, int64_t node_count_of_the_largest_chain);

// Builds the reduction of a graph. `node_is_reduced` has one mark for each node, 1 for a
// reduced node. Infinity closes an edge. With one metric, a weight can be negative. The caller
// gives one metric or more, and arrays of a graph. Throws std::invalid_argument for a negative
// weight with several metrics. Throws
// NegativeCycleException (graph_utils.hpp) when a search finds a cycle of negative length. The
// nodes of such a cycle are all reduced, or all reduced but one. The overload below describes
// `routes_to_the_boundary`, `is_first_of_two_levels`,
// `max_edge_count_of_node_to_remove_beaten_edges`, and the error for SEARCHED with a negative
// weight.
std::shared_ptr<GraphReduction> build_graph_reduction(
    const GraphEdgeArrays& edges, std::span<const uint8_t> node_is_reduced,
    RoutesToTheBoundary routes_to_the_boundary = RoutesToTheBoundary::STORED, bool is_first_of_two_levels = false,
    std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges = 0);

// This overload of build_graph_reduction is for a caller that already holds the inverse edges.
// `inverse_edges` holds the edges of `edges` reversed, by destination, in the order of their
// edge ids. The arrays are not checked. `free_inverse_edges` is a function of the caller that
// frees the inverse edges. The kernel calls it when it has read the inverse edges for the last
// time. So the caller can free them before the kernel allocates the second reduced graph.
// `routes_to_the_boundary` is the setting of the level. `is_first_of_two_levels` is true for the
// first level of a reduction with two levels. The kernel omits the routes to the boundary only
// when no weight is negative and the marks make one chain or more. It then omits them in two
// cases:
//   - with SEARCHED;
//   - with AUTO, when should_store_routes_to_the_boundary returns false and the level is not the
//     first level of two levels with one metric.
// The rows of the reduced nodes then stay empty, and has_routes_to_the_boundary() returns false.
// Throws std::invalid_argument for SEARCHED with one metric and a negative weight.
// `max_edge_count_of_node_to_remove_beaten_edges` is the limit of the removal of the beaten
// edges (BEATEN EDGES): 0 removes none, and std::nullopt sets no limit. The kernel records in the
// reduction the limit with which it removed them.
std::shared_ptr<GraphReduction> build_graph_reduction(
    const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges, std::span<const uint8_t> node_is_reduced,
    const std::function<void()>& free_inverse_edges,
    RoutesToTheBoundary routes_to_the_boundary = RoutesToTheBoundary::STORED, bool is_first_of_two_levels = false,
    std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges = 0);
