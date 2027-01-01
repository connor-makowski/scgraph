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
//      ids. Drop a new label at once with the rules of step 3. Merge each other label with
//      the close labels of its node, only with a tolerance above 0. Put it in the queue.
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
//   dominance_tolerance is a parameter of find_pareto_paths. The "tolerance factor" is
//   1 + dominance_tolerance. Each Pareto path has a returned path whose total, in every
//   metric, is at most the tolerance factor times the total of the Pareto path. With a
//   dominance_tolerance above 0, the kernel makes fewer labels in two ways.
//   - It drops a label that is close to a path found. In every metric, the total of this
//     path is at most the tolerance factor times the key of the label.
//     Example: in round 4, the label (3, 3) with the keys (6, 6) is tested against A (1, 10).
//     With a dominance_tolerance of 0.5, A has 10 euros, above 1.5 * 6 = 9 euros. So the
//     label is kept, and B is returned. With a dominance_tolerance of 1, 10 euros is not
//     above 2 * 6 = 12 euros. So the label is dropped, and the result is A and C.
//   - It merges a new label with a pending label of the same node, when one path can stand
//     for the two paths. The rest of this part explains the merge.
//
//   How two labels merge. The "merged totals" of two labels hold, for each metric, the
//   smaller of their two totals. The labels merge when the path of one of them has, in every
//   metric, a total at most the tolerance factor times the merged total. One label then
//   replaces the two labels. It has the merged totals, and this path.
//     Example: dominance_tolerance is 0.01. The label X has 100 hours and 205 euros, and the
//     label Y has 101 hours and 203 euros. The merged totals are (100, 203). The path of Y
//     has at most 1.01 * 100 = 101 hours and at most 1.01 * 203 = 205.03 euros. So one label
//     replaces X and Y. It has the merged totals (100, 203) and the path of Y.
//   The label then has two rows of totals, and an edge adds its weights to both. The merged
//   totals give the keys, and the test at a node compares them. The totals of the path
//   have two uses. The next merge compares them with the new merged totals, and a later
//   label is tested against them when the path is found.
//   A replaced label stays in the queue. The kernel drops it when the queue returns it. The
//   other pending labels of a node are its "mergeable labels". When one of them has totals
//   not above the totals of a new label, the kernel does not add the new label.
//
//   Why the error does not add up from node to node. A merge compares a path with the
//   merged totals, and never with the path of the other label. The merged totals hold
//   the best total of every path that the label replaced.
//     Example: the merged label above takes an edge of 50 hours and 40 euros. Its merged
//     totals become (150, 243), and the totals of its path (151, 243). A label Z with 152.4
//     hours and 240 euros is pending at this node. The merged totals would be (150, 240),
//     and the limits 151.5 hours and 242.4 euros. Z has too many hours, and the path of Y
//     has too many euros. So the two labels stay. A comparison of the two paths alone would
//     accept Z for Y, because 152.4 is less than 1.01 * 151 = 152.51. But Y already replaces
//     X, which has 150 hours here. Z has 1.6 % more hours than X.
//
//   Why each Pareto path has a returned path within the tolerance factor.
//   - The merged totals of a label are not above the totals of any path that it replaced.
//     An edge adds the same weights to all of them. So follow a Pareto path from its origin
//     node. At each of its nodes, a label has merged totals not above the totals of the
//     Pareto path. This holds up to the destination, or until a path found drops the label.
//   - The totals of the path of a label are at most the tolerance factor times its merged
//     totals. The merge tests it. An edge adds the same weight, zero or more, to both.
//     So the path of the label at the destination is within the factor of the Pareto path.
//   - A path found that drops a label has totals within the factor of the keys of the
//     label. These keys are not above the totals of the Pareto path. The first total needs
//     no test: the label of the path found was taken before, so its first merged total is not
//     above the first key of the dropped label.
//   - Merged labels leave the queue in the order of their first keys. So a search that stops
//     at max_search_labels or at max_paths keeps this promise for each Pareto path whose
//     first total is below the first key where it stops.
//   The path of a merged label can come back to a node. The merged totals of the label are
//   then below those of its first visit, so the test at the node keeps it.
//   GeoGraph.get_pareto_routes removes the part between the two visits.
//   The path of a merged label can be dominated. The kernel removes it from the result when
//   a path found later dominates it. A path that is not returned can still dominate a
//   returned path. No path is better than a returned path by more than the tolerance factor
//   in every metric.
//   So with a tolerance above 0, a permanent label at a destination node is not always a
//   Pareto path. The queue returns merged labels in the order of their merged totals. The
//   kernel sorts the paths found by their own totals at the end of the run.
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
//   With a tolerance above 0, each node also has a list of its mergeable labels. Each label
//   of this list has the totals of its path, until it leaves the queue. A new label is
//   compared with each label of the list of its node.
//   The count of labels sets the cost, not the count of Pareto paths. A network with many
//   paths of nearly the same totals keeps many labels at its inner nodes. On a network of
//   roads and of other edge modes, each road node keeps the labels of many combinations of
//   edge modes. So a long path on such a network makes a very large count of labels.
//   max_search_labels limits this count, and so the memory of the search. The search
//   checks the limit before it takes a label. Then this label adds a new label for each
//   edge of its node. So the count of labels can pass the limit by the edge count of one
//   node.
//   With two metrics and a tolerance above 0, find_pareto_paths_gap_by_gap (pareto_gaps.hpp)
//   finds the paths that a stopped search did not find.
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

// The limits of a gap, and its weighted sum (pareto_gaps.hpp). smallest_sums holds the smallest
// sum from each node to a destination node.
struct GapLimits {
    std::array<double, 2> total_limits, coefficients;
    std::span<const double> smallest_sums;
};

// Returns the Pareto paths found, and first_key_at_stop: the first key of the next label
// when the search stopped at max_search_labels, or infinity when it did not stop there.
// max_paths is the largest count of paths to return, and the search stops when it has
// made more than max_search_labels labels; 0 means no limit for each. The caller gives two
// metrics or more, one weight of each metric for each edge, and origin and destination nodes
// of the graph, and checks max_paths, dominance_tolerance and max_search_labels.
// With `limits`, the search looks only for the paths of one gap, and creates no label that no
// path of the gap can continue. The query then has two metrics.
// The search calls raise_if_interrupted from time to time, on its own thread. A search takes
// minutes, so the caller can stop it there with an exception. The paths found are then lost.
std::pair<std::vector<ParetoPath>, double> find_pareto_paths(std::span<const int32_t> node_first_edge_ids,
                                                             std::span<const int32_t> edge_destination_node_ids,
                                                             const std::vector<std::span<const double>>& weights_of_metrics,
                                                             const std::vector<int64_t>& origin_node_ids,
                                                             const std::vector<int64_t>& destination_node_ids,
                                                             int64_t max_paths, double dominance_tolerance,
                                                             int64_t max_search_labels,
                                                             const std::function<void()>& raise_if_interrupted,
                                                             const GapLimits* limits = nullptr);

// For each node, the smallest total of the paths from this node to a destination node, or
// infinity. edge_ids holds the first edge of a path with this total, or -1 at a destination node
// and at a node without a path.
struct SmallestTotals {
    std::vector<double> totals;
    std::vector<int32_t> edge_ids;
};

// Runs Dijkstra's algorithm on the reversed edges, from every destination node at 0. `weights`
// holds the weight of each edge in one metric. With the edges of the network as they are in place of
// the reversed ones, and origin nodes in place of destination nodes, it returns the smallest total
// from an origin node to each node.
SmallestTotals find_smallest_totals(const std::vector<int64_t>& destination_node_ids, std::span<const double> weights,
                                    const ReversedEdges& reversed);
