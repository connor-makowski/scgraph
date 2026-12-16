#pragma once
#include <cstdint>
#include <span>
#include <tuple>
#include <utility>
#include <vector>

// find_pareto_paths finds every best trade-off between two places of a network, for two
// metrics or more: hours and euros, for example. GeoGraph.get_pareto_routes calls it.
//
// WHAT IT ANSWERS
//   The "total" of a path in a metric is its weight in this metric: the sum of the
//   weights of its edges.
//   A path "dominates" another path when its total is not above the other's in any
//   metric, and below it in one metric at least. A "Pareto path" is a path that no other
//   path dominates. The totals of the Pareto paths form the "Pareto front".
//   find_pareto_paths returns every Pareto path from a set of origin nodes to a set of
//   destination nodes, as the ids of its nodes and of its edges. The paths are sorted by their total
//   of the first metric, then of the second, and so on. Of several paths with the same
//   totals, it returns one.
//   Example, used in every part: four nodes and six edges, with two metrics, hours and
//   euros.
//     edge     hours  euros
//     0 -> 1   0.5    5
//     0 -> 2   3      3
//     0 -> 3   10     1
//     1 -> 2   2.5    2
//     1 -> 3   0.5    5
//     2 -> 3   3      3
//   From node 0 to node 3, the paths are A = 0-1-3 (1 hour, 10 euros), B = 0-2-3 (6, 6),
//   C = 0-3 (10, 1) and D = 0-1-2-3 (6, 10). A dominates D. A, B and C are the Pareto
//   paths, returned in this order.
//   No weighted sum of the two metrics finds B. For any coefficient, the score
//   coefficient * hours + euros of A or of C is below the score of B. A search by a weighted
//   sum finds only the Pareto paths on the convex hull of the front. This hull is the line
//   of straight segments that joins some points of the front and has every other point
//   above it.
//
// HOW THE DATA IS STORED
//   - The network: the edges by origin, read in place. The edges of the node node_id have
//     the ids node_first_edge_ids[node_id] to node_first_edge_ids[node_id + 1] - 1, and
//     edge_destination_node_ids[edge_id] is the node that the edge edge_id goes to. Each
//     metric is one float64 array of weights by edge id; infinity closes an edge. The
//     kernel copies the weights into one array with the weights of each edge together, one
//     for each metric, so that the search reads an edge at one place.
//   - The "lower bound" of a node in a metric: the smallest total of this metric from the
//     node to a destination node. bounds[node_id * metric_count + metric_id] holds it,
//     where metric_count is the count of metrics (one class, in THE SPLIT BY EDGE MODES).
//     Example: the lower bounds of node 0 are (1, 1), of node 1 (0.5, 5), of node 2 (3, 3)
//     and of node 3 (0, 0).
//   - A "label" is a path from an origin node to a node, with its total in each metric. A
//     label is stored in arrays by label id: its node, the id of the label before it on
//     the path (its predecessor), the edge that it took from there and its totals.
//     Example: the label of the path 0-1 is at node 1, with the totals (0.5, 5).
//   - The "key" of a label in a metric is its total plus the lower bound of its node. No
//     path that continues the label to a destination has a smaller total in this metric.
//     So the key is the best total that a full path through the label can reach. The
//     "first key" of a label is its key in the first metric.
//     Example: the label of the path 0-1 has the keys (0.5 + 0.5, 5 + 5) = (1, 10). Its
//     first key is 1. The path A continues this label and has exactly these totals.
//   - A label that waits to be taken is "pending". The queue holds the first key and the
//     label id of each pending label. It returns the pending label with the smallest first
//     key. For two equal first keys, it compares the keys of the next metrics, then the
//     label ids. Without this order, a dominated label of a node could become permanent
//     before the label that dominates it. The result could then hold a dominated path. The
//     queue does not store the keys of the next metrics. The kernel computes them from the
//     totals of the two labels at each such comparison.
//     Example: the label of node 0 has the label id 0. The label of the path 0-1 has the
//     label id 1. The queue holds the pair (1, 1) for this label. The first number is its
//     first key. The second number is its label id.
//   - The queue stores the first key so that most comparisons do not read the label
//     arrays. The label arrays hold every label made so far. The queue holds only the
//     pending labels, so it is smaller. A comparison that reads the label arrays reads
//     memory at scattered places. The queue is a binary heap. For n pending labels, it
//     compares labels about log2(n) times to add a label. It compares labels about
//     2 x log2(n) times to return the next label. The label arrays are read only when two
//     first keys are equal.
//   - A label taken from the queue and kept is "permanent". For each node, the kernel keeps
//     the totals of its permanent labels, except their first total. With two metrics, it
//     keeps one number for each node, the "last second total". It is the second total of
//     the last permanent label of the node. The kernel keeps the totals of the Pareto paths
//     found so far in a list, without their first total.
//
// HOW A RUN GOES
//   1. Run Dijkstra's algorithm once for each metric, on the reversed edges, from every
//      destination node. This gives the lower bounds. A path through a node that some
//      search does not reach cannot end at a destination: the kernel creates no label there.
//   2. Put one label at each origin node, with zero totals.
//   3. Take the label with the smallest keys from the queue. Drop it if a permanent label
//      of its node dominates it, or has the same totals. Drop it also if a Pareto path
//      found so far has a total not above its key in every metric (see the tolerance
//      below). Otherwise, the label becomes permanent.
//   4. A permanent label at a destination node is a Pareto path. Stop when max_paths paths
//      are found.
//   5. Otherwise, extend the label along each edge of its node, in the order of the edge
//      ids. Drop a new label at once with the rules of step 3. Put the others in the queue.
//      When the search has made more than max_search_labels labels, it stops before it
//      takes the next label. It then returns the first key of this next label, beside the
//      paths found so far.
//   6. When the queue is empty, rebuild the nodes and the edges of each path from the
//      predecessors of its label.
//   Example: the run from node 0 to node 3, with (hours, euros). Each row gives the label
//   that the queue returns, with its node and its totals, then its keys. The column
//   "result" gives what the kernel does with the label.
//     round label taken           keys       result
//     1     node 0, (0, 0)        (1, 1)     permanent; adds node 1 (0.5, 5), node 2
//                                            (3, 3) and node 3 (10, 1)
//     2     node 1, (0.5, 5)      (1, 10)    permanent; adds node 2 (3, 7) and
//                                            node 3 (1, 10)
//     3     node 3, (1, 10)       (1, 10)    Pareto path A
//     4     node 2, (3, 3)        (6, 6)     permanent; adds node 3 (6, 6)
//     5     node 3, (6, 6)        (6, 6)     Pareto path B
//     6     node 2, (3, 7)        (6, 10)    dropped, because the last second total
//                                            of node 2 is 3, and 3 is not above 7
//     7     node 3, (10, 1)       (10, 1)    Pareto path C; the queue is empty
//   In round 4, the labels (3, 3) and (3, 7) of node 2 have the same first key, 6. The
//   queue compares their second keys, 6 and 10, so it gives the label (3, 3) first. The
//   label (3, 3) dominates the label (3, 7), so the dominating label comes first. In
//   round 5, the label (6, 6) of node 3 and the label (3, 7) of node 2 have the same
//   first key, 6. The second keys are 6 and 10, so the queue gives the label (6, 6).
//
// WHY THE RESULT IS RIGHT
//   - Each lower bound comes from an exact search. So the lower bound of a node is never
//     above the total of a path from this node to a destination. The lower bound of a node
//     is also at most the weight of one of its edges plus the lower bound at the end of
//     this edge. This holds up to the rounding of a sum. So a label that extends another
//     label has keys not below the keys of the other label. The labels of one node have
//     the same lower bounds, so the queue returns them in the order of their totals. So a
//     label taken later cannot dominate a permanent label of the same node.
//   - A label dropped at its node: a permanent label of the node dominates it, or has its
//     totals. Each path that continues the dropped label is dominated by the same path
//     after the permanent label, or has its totals.
//     Example: in round 6, the label (3, 7) of node 2 is dropped. The path D continues it
//     with the edge 2 -> 3 and has the totals (6, 10). The path B continues the permanent
//     label (3, 3) with the same edge and has the totals (6, 6).
//   - A label dropped by a Pareto path P: each path that continues the label has totals
//     not below its keys, so P dominates it or has its totals.
//     Example: in round 6, each path through the label (3, 7) has at least 6 hours and
//     10 euros. The last path found, B, has 6 hours and 6 euros. So the test against the
//     Pareto paths would also drop the label.
//   - With two metrics, the "test at a node" reads one number. This test drops a new label
//     when a permanent label of its node dominates it, or has the same totals. A permanent
//     label of the node came from the queue before the new label. Its first total is therefore
//     not above the first total of the new label. The test drops the new label exactly when a
//     permanent label has a second total not above the second total of the new label. The
//     smallest second total of the permanent labels of the node decides. The labels of a node
//     become permanent in the ascending order of their first totals. A label becomes permanent
//     only if its second total is below the last second total of its node. The last second
//     total is therefore the smallest second total of the node.
//     Example: node 3 gets three permanent labels, A (1, 10), B (6, 6) and C (10, 1), in
//     this order. Their second totals decrease: 10, 6, 1. At node 2, the label (3, 7) comes
//     after the permanent label (3, 3). The last second total of node 2 is 3, not above 7,
//     so the label (3, 7) is dropped in round 6.
//   - With three metrics or more, a later permanent label can have a larger second total
//     and a smaller third total. So no single total decides. The kernel keeps the list,
//     and tests the new label against each permanent label of its node.
//     Example: with hours, euros and kg, a node gets the permanent labels (1, 5, 9), then
//     (2, 7, 3). A new label (3, 6, 10) has more euros than the first label and more kg,
//     so the first label dominates it. The last label has 7 euros, more than 6, so it does
//     not dominate the new label.
//   - The Pareto paths found so far reach a destination in the order of their first
//     totals, and before the new label. So their first totals are not above the first key
//     of the new label. With two metrics, their second totals decrease, so only the last
//     path found needs a test.
//     Example: in round 7, the found paths are A (1, 10) and B (6, 6). Only B is tested:
//     6 euros is above 1 euro, so C is kept.
//   - The Pareto paths reach the destination in the order of their totals, because the
//     lower bound of a destination node is 0. So max_paths keeps the paths with the
//     smallest totals of the first metric.
//   - A search that stops at max_search_labels. The search stops between two labels, so
//     every pending label is in the queue, and the next label has the smallest first key.
//     A Pareto path that the search has not found continues a pending label, or has the
//     totals of a path that continues one. Its first total is not below the first key of
//     that label. So the paths found hold every Pareto path whose first total is below the
//     first key of the next label, as a run to the end does.
//     Example: max_search_labels is 6. After round 2, the search has made 6 labels. They
//     are the label of node 0 and the 5 labels that rounds 1 and 2 add. Round 4 adds a
//     seventh label. 7 is more than 6, so the search stops before round 5. It returns A.
//     The next label in the queue is the label (6, 6) of node 3. Its first key is 6, so
//     the result holds every Pareto path of less than 6 hours.
//
// THE TOLERANCE
//   dominance_tolerance is a parameter of find_pareto_paths. With a value above 0, the
//   kernel drops a label in one more case. It compares the label with each Pareto path
//   found so far. It drops the label when, in each metric, the total of one such path is
//   at most (1 + dominance_tolerance) times the key of the label. Each Pareto path then has
//   a returned path within 1 + dominance_tolerance of it in every metric. The kernel uses
//   the tolerance only in this test against the Pareto paths found so far. It never uses
//   the tolerance in the test between two labels of a node. So the error of a returned
//   path stays within the factor 1 + dominance_tolerance, whatever the count of nodes on
//   the path. A search that stops at max_search_labels keeps this promise for each Pareto
//   path whose first total is below the first key of the next label.
//   Example: in round 4, the label (3, 3) with the keys (6, 6) is tested against A (1, 10).
//   With a dominance_tolerance of 0.5, A has 10 euros, above 1.5 * 6 = 9 euros. So the
//   label is kept, and B is returned. With a dominance_tolerance of 1, 10 euros is not
//   above 2 * 6 = 12 euros. So the label is dropped, and the result is A and C.
//
// THE SPLIT BY EDGE MODES (AN EXPERIMENT)
//   On a network of several edge modes, one lower bound for each metric can mix two kinds
//   of rest of route: the hours of a flight with the euros of a ship. The split keeps the
//   bounds of each kind apart. The caller names up to 4 "split edge modes", such as air
//   and sea, and gives for each edge one byte, edge_split_bits: bit i is set when the edge
//   is of split edge mode i. split_count is the count of split edge modes.
//   - The "class" of a route from a node to a destination is the set of split edge modes
//     that it uses. With air and sea, a route has one of four classes: none, sea, air, or
//     both. The class id is the set as bits: bit i for split edge mode i.
//   - The "bound" of a node in a class and a metric is the smallest total of this metric of
//     a route of this class from the node to a destination node. Step 1 finds it with
//     Dijkstra's algorithm on the reversed edges, once for each class and each metric. The
//     search runs on one "layer" for each set of split edge modes. The layer of a node is
//     the set of split edge modes of the route from this node to the destination. The
//     search starts at each destination node in the layer of no mode, at 0. An edge of the
//     split edge mode i takes the search from a layer S to the layer S with i added. The
//     search skips each edge of a split edge mode outside the class. The bound of a node is
//     its distance in the layer of the class itself. The kernel keeps these bounds alone:
//     bounds[(node_id * class_count + class_id) * metric_count + metric_id], where
//     class_count is 2 to the power split_count.
//   - A label has one key in each metric for each class of its node with a finite bound in
//     every metric: its total plus the bound of the class. The test of step 3 against the
//     Pareto paths found so far drops the label only when each of these classes has its keys
//     dominated, with the tolerance. The "queue class" of a node is its class with finite
//     bounds and the smallest bound in the first metric. Its keys order the queue. A node
//     with no class of finite bounds gets no label. The test at a node does not change.
//   - Example: in the example above, the edge 0 -> 3 is of the split edge mode sea (bit 0)
//     and the edge 1 -> 3 of the split edge mode air (bit 1). Node 0 has the bounds
//     (6, 6) in the class none (path 0-2-3), (10, 1) in the class sea (path 0-3) and (1, 10)
//     in the class air (path 0-1-3). It has no route that uses both modes. Without the
//     split, its lower bounds (1, 1) take the hours of the air route and the euros of the
//     sea route. Its queue class is air, so the first key of a label at node 0 is the same
//     as without the split.
//   - Why the result stays right: each route that continues a label has a class, and its
//     totals are not below the keys of the label in this class. So a dropped label cannot
//     start a Pareto path that a found path does not dominate or tie. The smallest bound
//     in the first metric of the classes of a node is at most the weight of an edge plus
//     the same bound at the end of the edge, as in step 1 without the split. So the queue
//     returns the labels as without the split.
//   - Without the split (split_count 0), there is one class and one layer, and the kernel
//     makes the same labels as above.
//   - WITNESS ROUTES. The split alone drops no more labels with two metrics. Each Pareto path
//     found so far has a first total not above the first key of the label, so the test reads
//     the second metric only. There, the last path found has the smallest second total, and
//     the smallest second bound of the classes is the lower bound without the split. So the
//     kernel needs routes that do not come in the order of the first key. With
//     use_witness_routes, each search of step 1, for one class and one metric, also writes the
//     edge of each state toward the destination. The kernel follows these edges from the
//     origin node with the smallest bound in the layer of the class, to the first destination
//     node. This route is a "witness route": a real route with the smallest total in this
//     metric among the routes of the class. Its totals in every metric are the sums of its
//     edges from 0, as for a label. A route closed in some metric, and a second copy of the
//     same route, are not kept. With 2 split edge modes and 2 metrics, there are up to 8
//     witness routes.
//   - The test of step 3 drops the keys of a class when a found path or a witness route passes
//     it. A witness route can have any first total, so its test compares every metric. The
//     label is dropped when the keys of each of its classes are dropped.
//   - The result is the found paths and the witness routes, without each route that a route
//     before it in the order of the totals dominates, with the rule and the tolerance of the
//     found paths. Of two routes with the same totals, the found path stays. A search that
//     stops early keeps the witness routes whose first total is below the first key of its
//     next label. max_paths then keeps the first routes.
//     Example: with the split of the example above, the witness routes are A (the class air,
//     in both metrics), B (the class none) and C (the class sea). The label of node 0 has the
//     keys (6, 6), (10, 1) and (1, 10) in these classes: B, C and A have these totals. So the
//     search drops it at once, with 1 label made, and the result is A, B and C. Without the
//     split, the witness routes are A (hours) and C (euros), and the search finds B.
//   - Why the result stays right: a witness route is a real route of the graph. If its totals
//     are not above the keys of a class of a label, each route that continues the label with
//     this class has totals not below the keys, so the witness route dominates it or has its
//     totals. So each Pareto path has a found path or a witness route with its totals.
//
// THE COST
//   The search first runs Dijkstra's algorithm once for each metric, to find the lower
//   bounds. For label_count labels, the queue then takes a time of
//   label_count * log(label_count). The tests of dominance add to this time. With two
//   metrics, a test is one comparison. With more metrics, a test makes metric_count - 1
//   comparisons for each permanent label of the node.
//   A label takes 8 bytes for each metric in the label arrays. It takes 16 bytes more for
//   its node, its edge and its predecessor. A pending label takes 16 bytes more in the
//   queue, for its first key and its id. With two metrics, a node takes 8 bytes for its
//   last second total. With more metrics, a permanent label adds 8 bytes for each metric
//   after the first to the list of its node.
//   The count of labels sets the cost, not the count of Pareto paths. A network with many
//   paths of nearly the same totals keeps many labels at its inner nodes. On a network of
//   roads and of other edge modes, each road node keeps the labels of many combinations of
//   edge modes. So a long path on such a network makes a very large count of labels.
//   max_search_labels limits this count, and so the memory of the search. The search
//   checks the limit before it takes a label. Then this label adds a new label for each
//   edge of its node. So the count of labels can pass the limit by the edge count of one
//   node.
//
// THE SOURCES
//   The search is the label-setting algorithm of E. Q. V. Martins, "On a multicriteria
//   shortest path problem", European Journal of Operational Research 16(2), 1984. With one
//   metric, it is Dijkstra's algorithm. The keys with lower bounds come from NAMOA*: L.
//   Mandow and J. L. Perez de la Cruz, "Multiobjective A* search with consistent
//   heuristics", Journal of the ACM 57(5), 2010. The test at a node compares every total
//   of a label except the first total. This test is the "t-discarding" of F.-J. Pulido,
//   L. Mandow and J. L. Perez de la Cruz, "Dimensionality reduction in multiobjective
//   shortest path search", Computers & Operations Research, 2015. The test of one
//   comparison for two metrics is that of BOA*: C. Hernandez, W. Yeoh, J. A. Baier,
//   H. Zhang, L. Suazo, S. Koenig and O. Salzman, "Simple and efficient
//   bi-objective search algorithms via fast dominance checks", Artificial Intelligence 314,
//   2023.
//
// THE PURE-PYTHON VERSION
//   scgraph.search.pareto_paths gives the same paths in the same order. Both versions
//   order the queue by the same keys and label ids, visit the edges in the same order, and
//   add the weights in the same order. This file is compiled without fused multiply-add
//   (CMakeLists.txt), so both versions compute the same doubles.

// One Pareto path: the ids of its nodes, from the origin, and the ids of its edges. Two
// edges can join the same two nodes: the edge ids say which one the path takes.
using ParetoPath = std::pair<std::vector<int32_t>, std::vector<int32_t>>;

// The diagnostics of a search, for the experiments (E87): for each label made, in the order of
// the label ids, its node and the classes whose keys no found path and no witness route
// dominated at its creation, one bit for each class id. Then the totals of each witness route,
// metric after metric, with the class and the metric of its search.
struct ParetoDiagnostics {
    std::vector<int32_t> label_node_ids;
    std::vector<uint8_t> label_class_bits;
    std::vector<double> witness_totals;
    std::vector<int32_t> witness_class_ids, witness_metric_ids;
};

// Returns the Pareto paths found, first_key_at_stop: the first key of the next label
// when the search stopped at max_search_labels, or infinity when it did not stop there, and
// the count of labels that the search made. max_paths is the largest count of paths to
// return, and the search stops when it has made more than max_search_labels labels; 0 means
// no limit for each. The caller gives two metrics or more, one weight of each metric for
// each edge, and origin and destination nodes of the graph, and checks max_paths,
// dominance_tolerance and max_search_labels. edge_split_bits is empty, or holds one byte for
// each edge; split_count is from 0 to 4, and 0 when edge_split_bits is empty (THE SPLIT BY
// EDGE MODES). use_witness_routes adds the witness routes (WITNESS ROUTES). A non-null
// diagnostics gets the diagnostics of the search; it needs split_count of 3 at most, so that
// the classes fit in one byte. The diagnostics change no result.
std::tuple<std::vector<ParetoPath>, double, int64_t> find_pareto_paths(
    std::span<const int32_t> node_first_edge_ids, std::span<const int32_t> edge_destination_node_ids,
    const std::vector<std::span<const double>>& weights_of_metrics, const std::vector<int64_t>& origin_node_ids,
    const std::vector<int64_t>& destination_node_ids, int64_t max_paths, double dominance_tolerance,
    int64_t max_search_labels, std::span<const uint8_t> edge_split_bits = {}, int split_count = 0,
    bool use_witness_routes = false, ParetoDiagnostics* diagnostics = nullptr);
