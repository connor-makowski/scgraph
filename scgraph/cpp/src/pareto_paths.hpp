#pragma once
#include <array>
#include <cstdint>
#include <functional>
#include <span>
#include <utility>
#include <vector>

struct ReversedEdges;  // csr_graph.hpp

// find_pareto_paths finds every best trade-off between two places of a network, for two
// metrics or more: hours and euros, for example. GeoGraph.get_pareto_routes calls it, through
// find_pareto_paths_gap_by_gap (pareto_gaps.hpp).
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
//     node to a destination node. lower_bounds[node_id * metric_count + metric_id] holds
//     it, where metric_count is the count of metrics.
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
//      ids. Drop a new label at once with the rules of step 3. With a tolerance above 0,
//      merge a label that is left with the pending labels of its node that are close to it
//      (THE TOLERANCE). Put the label in the queue.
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
//   The problem. On a long trip, many routes differ by a few minutes and a few cents. Each of
//   them can be a Pareto path, so the search keeps one label for each of them at each node on
//   the way. Across Europe, the search then reaches max_search_labels before its end, and
//   misses whole kinds of routes, such as the routes by rail.
//   A user does not need two routes that are nearly the same. So the caller can give
//   dominance_tolerance, the error that it accepts: 0.1 accepts 10 %. The "tolerance factor"
//   is 1 + dominance_tolerance, here 1.1.
//
//   The promise. A path "stands for" another path when, in every metric, its total is at most
//   the tolerance factor times the total of the other path. For each Pareto path, the result
//   holds a path that stands for it.
//   Example, used in the rest of this part: a trip from node 0 to node 2, with a
//   dominance_tolerance of 0.1. Two roads, X and Y, join node 0 to node 1 and have nearly the
//   same totals. One ferry, Z, goes from node 0 to node 2.
//     edge        hours  euros        path             hours  euros
//     X: 0 -> 1   10     23           X, then 1 -> 2   20     33
//     Y: 0 -> 1   11     20           Y, then 1 -> 2   21     30
//     1 -> 2      10     10           Z                23     27
//     Z: 0 -> 2   23     27
//   The three paths are Pareto paths. The result holds the path by Y and the path by Z. The
//   path by Y stands for the path by X: 21 hours is at most 1.1 * 20 = 22 hours, and 30 euros
//   is at most 1.1 * 33 = 36.3 euros. The path by Y does not stand for Z: 30 euros is above
//   1.1 * 27 = 29.7 euros.
//   With a dominance_tolerance above 0, the search makes fewer labels in two ways.
//
//   First way: it drops a label that is close to a path found. The keys of a label are the
//   best totals that a path through this label can have. When a path found stands for a path
//   with these totals, it stands for every path through the label. So step 3 multiplies the
//   keys by the tolerance factor before it compares them with the paths found.
//     Example: the run of HOW A RUN GOES, in round 4. The label (3, 3) has the keys (6, 6), and
//     the path A (1, 10) is found. With a dominance_tolerance of 1, the limits are 2 * 6 = 12
//     hours and 12 euros. A is below both, so the label is dropped, and the result is A and C.
//     With a dominance_tolerance of 0.5, the limits are 1.5 * 6 = 9 hours and 9 euros. A has
//     10 euros, so the label is kept, and the result also holds B.
//   This test needs a path found. It drops no label while the search looks for the first path.
//
//   Second way: it merges two labels of one node into one label. The label then has two rows
//   of totals:
//   - The "merged totals": in each metric, the smaller total of the two labels.
//   - The totals of its path. This is the path of one of the two labels. It must stand for the
//     merged totals: each of its totals is at most the tolerance factor times the merged one.
//   When neither of the two paths stands for the merged totals, the two labels stay.
//     Example: at node 1, the label of X waits with (10, 23), and the search makes the label of
//     Y, with (11, 20). The merged totals are (10, 20), so the limits are 1.1 * 10 = 11 hours
//     and 1.1 * 20 = 22 euros. The path by X has 23 euros, which is too much. The path by Y has
//     11 hours and 20 euros. So one label replaces the two. It has the merged totals (10, 20)
//     and the path by Y.
//   An edge adds its weights to both rows. The merged totals give the keys of the label, and
//   the test at a node compares them. The totals of the path are for the next merge and, when
//   the path is found, for the test against the paths found.
//   A new label can merge with the pending labels of its node, except those that another label
//   replaced. They are the "mergeable labels" of the node. A replaced label stays in the queue,
//   and the search drops it when the queue returns it. When the merged totals of a mergeable
//   label are not above those of the new label, the new label adds nothing: the search does not
//   create it.
//
//   Example: the whole run. Each row gives the label that the queue returns.
//     round label taken                keys      result
//     1     node 0, (0, 0)             (20, 27)  permanent; adds X at node 1 (10, 23), merges it
//                                                with Y, and adds Z at node 2 (23, 27)
//     2     node 1, merged (10, 20),   (20, 30)  permanent; adds node 2, merged (20, 30), path
//           path (11, 20)                        (21, 30). It does not merge with Z (see below)
//     3     node 2, merged (20, 30),   (20, 30)  path found: Y, then 1 -> 2, with (21, 30)
//           path (21, 30)
//     4     node 1, X, (10, 23)        (20, 33)  dropped, because the merged label replaced it
//     5     node 2, Z, (23, 27)        (23, 27)  path found: Z. The last path found has 30
//                                                euros, above 1.1 * 27 = 29.7
//
//   Why the errors of several merges do not add up. Suppose that a merge compared the two paths
//   only. Y could replace X with 10 % more hours. Later, Z could replace Y with 10 % more hours
//   again. The result would then be up to 21 % above X. The merged totals prevent this, because
//   they remember the best total of every path that the label replaced.
//     Example: in round 2, the new label of node 2 has the merged totals (20, 30), where 20 is
//     the hours of the path by X. Z waits there with (23, 27). The totals of a merge would be
//     (20, 27), with the limits 22 hours and 29.7 euros. Z has 23 hours, and the path by Y has
//     30 euros. So the two labels stay. Compared with the path by Y only, Z would be accepted:
//     23 hours is at most 1.1 * 21 = 23.1. But Z has 15 % more hours than the path by X.
//
//   Why no good route is lost. Take any Pareto path P, and follow it from its origin node.
//   Example: P is the path by X, with (10, 23) at node 1 and (20, 33) at node 2.
//   - At each node of P, one label has merged totals that are not above the totals of P. A
//     merge takes the smaller totals, so it keeps this true. An edge adds the same weights to
//     the label and to P. The test at a node drops a label only when another label has merged
//     totals that are not above its own. In the example, the merged totals are (10, 20), then
//     (20, 30). This holds up to the destination, or until a path found drops the label.
//   - The path of a label stands for its merged totals. The merge checks it, and an edge adds
//     the same weight, zero or more, to both rows. So at the destination, the path of the label
//     stands for P. In the example, (21, 30) is at most 1.1 * (20, 30).
//   - A path found that drops a label stands for the keys of this label, and these keys are not
//     above the totals of P. So it stands for P. The test does not read the first total. The
//     label of the path found left the queue first, so its first merged total is not above the
//     first key of the dropped label.
//   - Labels leave the queue in the order of their first keys, with or without merges. So a
//     search that stops at max_search_labels or at max_paths keeps the promise for each Pareto
//     path whose first total is below the first key where it stops.
//
//   What a merge changes in the result.
//   - A path can come back to a node. Example: nodes 1 and 2 are close to each other, 0.1 hour
//     and 0.1 euro apart. The path 0-1 has (100, 100), and the path 0-2 has (100.5, 99.5). With
//     a dominance_tolerance of 0.01, the label 0-1-2 (100.1, 100.1) replaces the label 0-2 at
//     node 2. Its merged totals are (100.1, 99.5). Its edge back to node 1 gives the merged
//     totals (100.2, 99.6). 99.6 euros is below the 100 euros of the first visit, so the test
//     at the node keeps the label, with the path 0-1-2-1. GeoGraph.get_pareto_routes removes
//     the part between the two visits.
//   - A returned path is not always a Pareto path. Its label can have merged totals that are
//     better than its own totals, and so stay beside a better path. The search removes a path
//     found when a later path found dominates it. But it can have left out the path that
//     dominates it. No path is better than a returned path by more than the tolerance factor in
//     every metric.
//   - The paths are not found in the order of their own totals, because the queue compares the
//     merged totals. So the search sorts the paths at the end of the run.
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
//   With a tolerance above 0, each node also has a list of its mergeable labels (THE
//   TOLERANCE), and each label of a list also has the totals of its path. The list loses a label
//   when the queue returns it or when another label replaces it. The search compares a new label
//   with each label of the list of its node.
//   The count of labels sets the cost, not the count of Pareto paths. A network with many
//   paths of nearly the same totals keeps many labels at its inner nodes. On a network of
//   roads and of other edge modes, each road node keeps the labels of many combinations of
//   edge modes. So a long path on such a network makes a very large count of labels.
//   max_search_labels limits this count, and so the memory of the search. The search
//   checks the limit before it takes a label. Then this label adds a new label for each
//   edge of its node. So the count of labels can pass the limit by the edge count of one
//   node.
//   A search that stops misses paths. With two metrics and a tolerance above 0,
//   find_pareto_paths_gap_by_gap (pareto_gaps.hpp) finds them with several smaller searches.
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

// A "gap" is a small piece of the front, such as the paths with less than 9 hours and less than 9
// euros (pareto_gaps.hpp). GapLimits tells a search to look for the paths of one gap only. A path of
// the gap has a total below total_limits in each of the two metrics. Its "weighted sum",
// coefficients[0] * first total + coefficients[1] * second total, is below the weighted sum of the
// two limits. smallest_sums_to_destination holds, by node id, the smallest weighted sum of a path
// from this node to a destination node.
struct GapLimits {
    std::array<double, 2> total_limits, coefficients;
    std::span<const double> smallest_sums_to_destination;
};

// Returns the Pareto paths found, and first_key_at_stop: the first key of the next label
// when the search stopped at max_search_labels, or infinity when it did not stop there.
// max_paths is the largest count of paths to return, and the search stops when it has
// made more than max_search_labels labels; 0 means no limit for each. The caller gives two
// metrics or more, one weight of each metric for each edge, and origin and destination nodes
// of the graph, and checks max_paths, dominance_tolerance and max_search_labels.
// With `limits`, the search looks only for the paths of one gap. It does not create a label when
// no path through this label can be in the gap. The query then has two metrics.
// A search can take minutes, and a user must be able to stop it with Ctrl+C. So the search calls
// raise_if_interrupted from time to time, on its own thread. This function throws an exception to
// stop the search, and the paths found are then lost. A caller that never stops a search gives [] {}.
std::pair<std::vector<ParetoPath>, double> find_pareto_paths(std::span<const int32_t> node_first_edge_ids,
                                                             std::span<const int32_t> edge_destination_node_ids,
                                                             const std::vector<std::span<const double>>& weights_of_metrics,
                                                             const std::vector<int64_t>& origin_node_ids,
                                                             const std::vector<int64_t>& destination_node_ids,
                                                             int64_t max_paths, double dominance_tolerance,
                                                             int64_t max_search_labels,
                                                             const std::function<void()>& raise_if_interrupted,
                                                             const GapLimits* limits = nullptr);

// The best way from each node to a destination node, in one metric. Both arrays are by node id.
// `totals` holds the smallest total of a path from the node to a destination node, or infinity when
// there is no path. next_edge_ids holds the edge that this path takes at the node. It is -1 at a
// destination node, and at a node without a path. To read the whole path, follow the edges from node
// to node until -1.
struct SmallestTotals {
    std::vector<double> totals;
    std::vector<int32_t> next_edge_ids;
};

// Runs Dijkstra's algorithm on the reversed edges, from every destination node at 0. `weights`
// holds the weight of each edge, by edge id.
// The same function also gives the smallest total from an origin node to each node. For this, give
// the origin nodes in place of the destination nodes, and the edges in their own direction in place
// of the reversed ones.
SmallestTotals find_smallest_totals(const std::vector<int64_t>& destination_node_ids, std::span<const double> weights,
                                    const ReversedEdges& reversed);
