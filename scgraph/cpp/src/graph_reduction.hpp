#pragma once
#include <cstdint>
#include <functional>
#include <memory>
#include <span>
#include <string>
#include <utility>
#include <vector>

// build_graph_reduction builds the reduction of a graph: two smaller graphs that give the
// same shortest lengths, for one metric or for several. Graph.reduce calls it with the
// weights of the graph as its one metric.
//
// WHAT IT ANSWERS
//   A reduction rule marks some nodes of a graph (node_marking.hpp). A marked node
//   is a "reduced" node, and the other nodes are "kept" nodes. A "route" joins a node to a kept
//   node, and every node between its two ends is reduced. A route has one weight for each
//   metric: the sum of the weights of its edges. A route "dominates" another route between the same two
//   nodes when its weight is not above the other's in any metric.
//   build_graph_reduction returns, for each node and each kept node, every route that no
//   other route dominates. Of several routes with the same weights, it returns one. With one
//   metric, this is one shortest route for each pair of nodes. When the caller asks it, the
//   kernel then removes the beaten edges (BEATEN EDGES).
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
//   never changed. A later change can write these arrays to a file and map the file, so an
//   array holds node ids and edge ids only, and the reduction reads each array in place,
//   through an owner that keeps the memory alive.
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
//       edge_destination_node_ids (int32, by edge id): the kept node at the other end of
//         the route.
//       one array of weights for each metric (float64, by edge id). A graph reads the
//         arrays that the metrics share, and the weights of its own metric.
//       edge_nearest_hidden_node_ids (int32, by edge id): the "hidden nodes" of an edge are
//         the reduced nodes of its route. The array gives the nearest hidden node of the
//         edge: the hidden node of its route next to the node of its row, or -1 when the
//         route is one edge of the graph.
//       edge_next_expanded_edge_ids (int32, by edge id): the edge, in the row of the nearest
//         hidden node, that stands for the rest of the route, or -1. The expansion of a path
//         gives the nearest hidden node of an edge, then expands this edge next. The array is
//         needed because a row can hold two edges to one kept node: the nearest hidden node
//         alone does not say which of them the route follows. With one metric, a row holds
//         one edge to each kept node, and this array is empty: the edge to expand next is
//         the edge of the row of the nearest hidden node to the same kept node.
//   - The order of a row: the ascending id of the kept node, then the ascending weights,
//     metric after metric. So a search finds an edge to a kept node with a binary search.
//   - For each metric, the largest finite weight and the median finite weight of
//     reduced_graph. The searches with buckets need them, and a graph that starts to read a
//     reduction must not read every weight.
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
//      metric, then of the node id, then in the order in which it made them. It drops a
//      label when a label taken before at the same node dominates it. Otherwise the label
//      is "permanent": the row of its node gets one edge, and the search extends the label
//      along each edge that enters a reduced node. With one metric this is Dijkstra's
//      algorithm, and it has its own loop. This loop also accepts negative weights: a node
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
//   5. When the caller asks it, remove the beaten edges (BEATEN EDGES).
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
//     the labels in ascending order, so a label taken later never dominates a permanent label
//     of the same node, unless it has the same weights.
//   - A dropped label loses nothing: each route that continues it is dominated by the same
//     route after the label that dominates it, or has its weights.
//   - A shortest route of one metric is never dominated, except by a route with the same
//     weight in this metric. So a row holds a route with the smallest weight of each metric,
//     and a search by one metric finds the lengths of the original graph. Example: by the
//     hours, the best edge from node 0 to node 1 is edge 0, with 1 hour. By the kg, it is
//     edge 1, with 3 kg.
//   - With one metric and a negative weight, a search gives a node that it has taken a
//     smaller distance only when the route of the node that improves it does not go through
//     it. Otherwise this route and the improving edge are a cycle of negative length, and the
//     search throws. So the nodes before each node always form a route with no node twice,
//     each distance is at least the length of such a route, and the search ends. A search
//     does not go through a kept node, so it does not see a cycle through two kept nodes: the
//     cycle stays in the reduced graph, as it is in the original graph. It does not see a
//     cycle that no search reaches either.
//   - A weight is the sum of the weights of the edges of the route, added from the kept
//     node of the search. The C++ kernel and the pure-Python kernel add in the same order,
//     so they give the same weights to the last bit.
//   - One search builds an edge with its weights, its nearest hidden node and the edge that
//     is expanded next, so the three always describe the same route.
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
//   The argument `routes_to_the_boundary` chooses the form: "stored", "searched", or "auto",
//   which follows the rule of should_store_routes_to_the_boundary. The kernel builds the form
//   without routes when no weight is negative and the marks give one chain or more, for one
//   metric or for several. has_routes_to_the_boundary() says which form a reduction has.
//
//   How the data is stored.
//   - The row of a kept node holds, for each kept node that it reaches by an edge of the
//     graph or through a chain, every such route that no other route dominates. A "contracted
//     edge" is one of these edges that passes a reduced node. With one metric, a row holds one
//     edge to each kept node: the shortest route. The row of a reduced node is empty.
//   - reduced_inverse_graph holds the same edges by their destination. In
//     reduced_inverse_graph, the nearest hidden node of an edge is the last hidden node of
//     its route.
//   - edge_next_expanded_edge_ids is empty, because it would point into the rows of the
//     reduced nodes. A query finds the hidden nodes of an edge with a search in its chain.
//   - Four arrays list the reduced nodes and the inbound nodes of each chain. Inbound nodes,
//     outbound nodes and indexes in a chain are defined in searches_in_chain.hpp.
//   Example: the graph above, with its two metrics. Nodes 2, 3 and 4 are three chains of one
//   reduced node, each with the inbound node 0 and the outbound node 1. The row of node 0
//   holds two contracted edges to node 1: (1 hour, 5 kg) with the nearest hidden node 2, and
//   (2 hours, 3 kg) with the nearest hidden node 3. The route through node 4 (3 hours, 4 kg)
//   is not an edge, because the route through node 3 dominates it. The rows of nodes 2, 3 and
//   4 are empty. With the hours as the one metric, the row of node 0 holds the first edge only.
//
//   How a run goes.
//   1. Number the chains, and list the reduced nodes and the inbound nodes of each chain.
//   2. With one metric, find one shortest route from each inbound node to each outbound node
//      of each chain (find_contracted_edges_of_the_chain, searches_in_chain.hpp). The chains
//      are the tasks of the threads (tasks_on_threads.hpp).
//      With several metrics, run one search with labels from each kept node, on the edges by
//      origin, as in step 2 of HOW A RUN GOES above. The search stops at each kept node that it
//      reaches. Each permanent label of a kept node that passed a reduced node gives one
//      contracted edge, with the weights of the label. The kept nodes are the tasks of the
//      threads. This search reads no inverse weight, so the kernel builds none.
//   3. Write the rows of the kept nodes, from these routes and from the edges of the graph
//      between two kept nodes. Of the edges between the same two kept nodes, the rows keep
//      each edge that no other edge dominates. Then write reduced_inverse_graph from these
//      rows.
//   A query reads this reduction in GraphReducer (graph_reducer.hpp), and get_pareto_paths in
//   kept_node_graph.hpp. searches_in_chain.hpp explains the searches of a query inside a chain.
//   Example, with (hours, kg): the search from node 0 takes node 2 (0.5, 2), node 3 (1, 1) and
//   node 4 (1, 2). It then takes node 1 (1, 5) through node 2 and node 1 (2, 3) through node
//   3: two contracted edges. It drops node 1 (3, 4) through node 4, which (2, 3) dominates.
//
//   Why the result is right.
//   - An edge of the graph never joins two chains. So a route between two kept nodes whose
//     inner nodes are all reduced stays in one chain, and the searches of step 2 find the
//     shortest one. With several metrics, the search from a kept node finds every route to
//     each kept node that no other route dominates, for the reasons of WHY THE RESULT IS RIGHT
//     above.
//   - The search of a query finds the routes to the boundary that the missing rows would hold.
//     So a query gives the same lengths with both forms, and the same Pareto paths.
//   - The weights of a contracted edge are added from its origin. The form with routes adds
//     them from the other kept node, so the two forms can differ in the last bit of a weight.
//     Of two routes whose weights differ only in that bit, the two forms can keep another one.
//   - The rows do not depend on the count of threads, or on the thread that ran a task. A
//     thread writes the routes of its tasks to its own list of edges. Step 3 orders the edges
//     of a row by their kept node, then by their weights, then by their nearest hidden node. An
//     edge of the graph has no hidden node, so it comes first among equal weights. So the edges
//     that stay between two nodes are always the same.
//
// BEATEN EDGES
//   What it answers. An edge between two kept nodes is "beaten" when a route of two edges
//   through a third kept node is shorter than it. No shortest route takes a beaten edge, but
//   each search reads it. With the argument `remove_beaten_edges`, the kernel removes the
//   beaten edges from both reduced graphs, in both forms of a reduction. GraphReducer passes
//   it for the next level of a reduction only (scgraph/graph_reducer.py, THE NEXT LEVEL). The
//   next level reduces most kept nodes of the first level, so the nodes that it keeps are
//   joined by many contracted edges. On world_highways_and_marnet, 55 % of the edges between
//   the nodes of the next level are beaten, against 17 % of the edges of the first level. So
//   the first level, and a reduction of one level, are the same as without the step.
//   Example, used in every part: three kept nodes A, B and C, and three edges between them.
//     edge     weight
//     A -> B   4
//     B -> C   3
//     A -> C   9
//   The route A, B, C has the weight 4 + 3 = 7, below 9. So the edge from A to C is beaten.
//
//   How the data is stored. No array is added: the rows of the kept nodes hold fewer edges.
//   Each row stays sorted by its kept nodes, and each edge keeps its nearest hidden node. The
//   rows of the reduced nodes do not change. With one metric, no array holds an edge id, so
//   the ids of the edges can change. The largest and the median finite weight describe the
//   edges that stay.
//   Example: the row of A holds the edges to B and to C. After the step, it holds the edge to
//   B only.
//
//   How a run goes.
//   1. For each kept node u, mark the beaten edges of its row. An array gives, for each node
//      v, the edge of the row of u that goes to v, or -1. For each edge from u to a node k, the
//      "middle node", and each edge from k to a node v, the step compares the weight of the
//      route of these two edges with the weight of the edge from u to v.
//   2. Mark the same edges in reduced_inverse_graph: the row of v holds the edge from u.
//   3. Remove the marked edges from both reduced graphs.
//   Example, for the row of A: through the middle node B, 4 + 3 = 7 < 9, so the edge from A to
//   C is marked. Through the middle node C, the row of C is empty. Step 1 reads the weights
//   before any removal, so the order of the rows does not change the marks.
//
//   Why the result is right.
//   - No shortest length changes. The two edges of the route each weigh less than the beaten
//     edge, because no weight is negative: 4 <= 4 + 3 < 9, and 3 <= 4 + 3 < 9. Take the edges
//     in the order of their weights. A route of edges that stay joins u to k, and k to v, with
//     no more than these weights. So u and v keep a route of edges that stay, and it is
//     shorter than the beaten edge. Example: from A to C, the shortest length is 7 before and
//     after the step.
//   - The comparison is strict, so an edge on a shortest route always stays: a shorter route
//     would contradict it. A tie keeps the edge. Example: with an edge of weight 7 from A to C,
//     4 + 3 < 7 is false, and both routes stay. A search can then return either route.
//   - A tie must keep the edge when weights can be 0. With three edges of weight 0 between A,
//     B and C, 0 + 0 < 0 is false, and every edge stays. With "<=", each edge would remove
//     another one, and A could lose every route to C.
//   - An edge of infinite weight is closed. A route of two open edges beats it. A route
//     through a closed edge has an infinite weight, so it beats no edge.
//   - With one metric, a row holds one edge to each kept node, so the step never sees two
//     edges between the same two nodes. With several metrics, the kernel removes no edge.
//   - A negative weight breaks the proof: with weight(u -> k) = 4, weight(k -> v) = -3 and
//     weight(u -> v) = 2, the edge from u to k weighs more than the beaten edge. So the kernel
//     removes no edge when a weight of reduced_graph is negative.
//   - A query that starts or ends at a reduced node adds a route to the boundary. These
//     routes are in the rows of the reduced nodes, which do not change.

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
// of its route from the node of its row. Without edge_next_expanded_edge_ids (one metric), the
// row of a hidden node holds one edge to each kept node, and the edge to the kept node of
// `edge_id` stands for the rest of the route.
void append_hidden_nodes(const ReducedGraphArrays& reduced_graph, int32_t edge_id, std::vector<int32_t>& node_ids);

// The largest and the median finite weight of `weights`, 0 for each when no weight is finite.
// The median is the weight in the middle of the sorted finite weights. The kernel computes the
// two numbers of each metric of a reduction with this function, and with_metric_weights
// computes them for its weights.
// Example: the finite weights 1, 2, 0.5, 1, 2 have the median 1, the third of 0.5, 1, 1, 2, 2.
std::pair<double, double> find_largest_and_median_finite_weight(std::span<const double> weights);

// MIN_KEPT_NODE_COUNT_PER_NODE_OF_THE_LARGEST_CHAIN_TO_SEARCH_ROUTES is the constant of the rule
// of routes_to_the_boundary = "auto". A level searches its routes to the boundary when it keeps
// this count of nodes, or more, for each node of its largest chain. Example: a level keeps
// 52,330 nodes and its largest chain has 256 nodes. 140 x 256 = 35,840, and 52,330 is not below
// it, so the level searches its routes. The docstring of create_reduction
// (scgraph/graph_reducer.py), guides/routing.md and ARCHITECTURE.md give this value: a change
// of the constant changes them too.
inline constexpr int64_t MIN_KEPT_NODE_COUNT_PER_NODE_OF_THE_LARGEST_CHAIN_TO_SEARCH_ROUTES = 140;

// should_store_routes_to_the_boundary owns the rule of routes_to_the_boundary = "auto" for one
// level of a reduction.
//
// WHAT IT ANSWERS
//   A query on a level without stored routes runs one search in the chain of its origin and one
//   in the chain of its destination. Each of them reads the nodes of one chain at most. The
//   search of the query reads kept nodes. So these two searches add little time when the level
//   keeps many nodes for each node of its largest chain. The function returns true when the
//   level keeps fewer nodes than 140 times the node count of its largest chain.
//   `kept_node_count` counts the kept nodes with an edge only, because a search never visits a
//   node with no edge. In the graph of a next level, a reduced node of the first level has no
//   edge, so it is not counted.
//   Example: a level keeps 2,448 nodes and its largest chain has 228 nodes. 140 x 228 = 31,920,
//   and 2,448 is below it, so the function returns true.
//
// THE FIRST LEVEL OF TWO LEVELS
//   The principle behind the rule: a level stores its routes when its largest chain is large
//   beside the search that a query really runs. With one level, that search runs on the kept
//   nodes of the level, which the function reads. With two levels, a search by one metric runs
//   on the kept nodes of the next level. Example: a first level keeps 52,330 nodes and its next
//   level keeps 4,895 nodes, so a search in a chain of 256 nodes of the first level is a large
//   part of a query. So with "auto", the caller that adds a next level gives "stored" for the
//   first level, and the kernel does not call this function for it:
//   GraphReducer::build_configured_reduction for a Graph, and scgraph/geograph_reduction.py for
//   a GeoGraph. The function still decides the next level. A caller chooses another form with
//   one value for each level (routes_to_the_boundary of create_reduction()).
//   The code applies "a next level follows", and does not read the kept nodes of the next
//   level, because the next level is marked after the first level is built. The two agree on
//   every measured network, with chains of 256 nodes or fewer. The ratio is the kept nodes
//   of the next level over the node count of the largest chain of the first level:
//     nodes of the network   kept, first level   largest chain   kept, next level   ratio
//     11,062                 2,448               228             140                0.6
//     572,009                52,330              256             4,895              19.1
//     1,470,300              89,305              256             12,790             50.0
//   They differ when the next level keeps 140 x 256 = 35,840 nodes or more. By these shares,
//   that is a network of several million nodes, which is not measured. For such a network, the
//   first level would be built again without its routes, after the marks of the next level.
//
// WHY THIS VALUE
//   `dijkstra` between two reduced nodes was measured with the two forms on 32 cases: five
//   networks of 9,929 to 572,009 nodes, with chain limits from 4 to 448 nodes. The ratio of a
//   case is its count of kept nodes over the node count of its largest chain. The largest
//   ratio at which a search took more than 10 % more time without the stored routes is 136.2.
//   The smallest measured ratio above it is 142.3, where a search took 7.3 % more time.
//   The ratio does not predict the extra time exactly. Two networks with ratios of 128.1 and
//   132.0 took 6.9 % and 25.7 % more time. So the value 140 keeps a margin on the stored side:
//   every measured case that took more than 10 % more time stores its routes. On the network
//   of 572,009 nodes, a search took less time without the stored routes at every ratio
//   measured, from 115.8 up.
//   The same value holds for several metrics. get_pareto_paths was measured with the two forms
//   on four networks: three metrics (length, hours, tolls) and two in the query, or four on
//   europe (length, hours, euros, kg of CO2). The time is the mean over the pairs of
//   utils/bench.py, then over the reduced nodes closest to them.
//     network (kept nodes)        "auto"     get_pareto_paths, ms        memory, MiB    build, s
//                                            stored        searched      stored/searched
//     us_freeway (259)            stores     18.5, 19.5    25.5, 23.0    5.4 / 0.4      0.020 / 0.006
//     marnet (2,448)              stores     25.9, 28.1    26.5, 31.4    6.0 / 1.8      0.030 / 0.010
//     world_highways_and_marnet   searches   5,119, 5,059  5,035, 5,062  229.9 / 38.5   1.155 / 0.337
//       (52,330)
//     europe (89,305)             searches   4,506, 4,421  4,505, 4,459  497.7 / 63.9   1.969 / 0.472
//   Where "auto" stores, searched routes make get_pareto_paths 2 to 38 % slower. Where it
//   searches, the time stays within 2 %, except a short query between two reduced nodes on
//   europe: 68 ms against 56 ms, the labels of the two chains of its ends.
bool should_store_routes_to_the_boundary(int64_t kept_node_count, int64_t node_count_of_the_largest_chain);

// Throws std::invalid_argument when `routes_to_the_boundary` is not "auto", "stored" or
// "searched".
void check_routes_to_the_boundary(const std::string& routes_to_the_boundary);

// Builds the reduction of a graph. `node_is_reduced` has one mark for each node, 1 for a
// reduced node. Infinity closes an edge. With one metric, a weight can be negative. The caller
// gives one metric or more, and arrays of a graph. Throws std::invalid_argument for a negative
// weight with several metrics. Throws
// NegativeCycleException (graph_utils.hpp) when a search meets a cycle of negative length. The
// nodes of such a cycle are all reduced, or all reduced but one.
std::shared_ptr<GraphReduction> build_graph_reduction(const GraphEdgeArrays& edges,
                                                      std::span<const uint8_t> node_is_reduced,
                                                      const std::string& routes_to_the_boundary = "stored",
                                                      bool remove_beaten_edges = false);

// The same for a caller that already holds the inverse edges: the edges of `edges` reversed,
// by destination, in the order of their edge ids. The arrays are not checked.
// `free_inverse_edges` is called when the kernel has read the inverse edges for the last
// time, so that the caller can free them before the kernel allocates the second reduced graph.
// `routes_to_the_boundary` is "stored", "searched" or "auto". The kernel can omit the routes to
// the boundary when no weight is negative and a chain exists. It then omits them for "searched",
// and for "auto" when should_store_routes_to_the_boundary returns false. The rows of the reduced
// nodes then stay empty, and the caller reads has_routes_to_the_boundary() to know. Throws
// std::invalid_argument for another value, and for "searched" with one metric and a negative
// weight. With `remove_beaten_edges` true, the kernel removes the beaten edges (BEATEN EDGES):
// GraphReducer asks it for a next level only. The kernel calls `add_inverse_weights`, when the
// caller gives it, before it builds the form with routes to the boundary: the caller can then
// hold no inverse weights for the form without these routes.
std::shared_ptr<GraphReduction> build_graph_reduction(const GraphEdgeArrays& edges,
                                                      const GraphEdgeArrays& inverse_edges,
                                                      std::span<const uint8_t> node_is_reduced,
                                                      const std::function<void()>& free_inverse_edges,
                                                      const std::string& routes_to_the_boundary = "stored",
                                                      bool remove_beaten_edges = false,
                                                      const std::function<void()>& add_inverse_weights = nullptr);
