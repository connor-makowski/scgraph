#pragma once
#include "pareto_paths.hpp"

// find_pareto_paths_gap_by_gap finds the Pareto paths between two places of a network for two
// metrics, when one search of find_pareto_paths makes too many labels.
// GeoGraph.get_pareto_routes calls it. pareto_paths.hpp defines the words of this file: total,
// Pareto path, label, key, permanent, tolerance factor. Read it first.
//
// WHAT IT ANSWERS
//   A "label search" is one call of find_pareto_paths. find_pareto_paths_gap_by_gap takes the
//   same arguments, and runs one label search. When this search ends, its paths are the answer.
//   On a trip between continents, the search reaches max_search_labels first. It has then found
//   the paths with the smallest first totals only. When the query has two metrics, a
//   dominance_tolerance above 0 and no max_paths, find_pareto_paths_gap_by_gap then finds the
//   other paths, with several smaller label searches. The promise is the one of
//   find_pareto_paths: each Pareto path has a returned path whose total, in every metric, is at
//   most the tolerance factor times its own.
//   A label search with a tolerance of 0 does not merge labels. The gaps would then need too
//   many label searches, so such a query stops at max_search_labels.
//   Example, used in every part: the network of pareto_paths.hpp, from node 0 to node 3, with
//   hours and euros. Its paths are A = 0-1-3 (1 hour, 10 euros), B = 0-2-3 (6, 6), C = 0-3
//   (10, 1) and D = 0-1-2-3 (6, 10). The dominance_tolerance is 0.1, so the tolerance factor is
//   1.1. max_search_labels is 1. The first label search stops at the first key 1, and finds no
//   path. find_pareto_paths_gap_by_gap returns A, B and C.
//
// HOW THE DATA IS STORED
//   - The "known paths": the paths found so far, with their totals and their ids in the network.
//   - A "gap" stands for the paths that are still to find between two known paths. It has the
//     smallest first total of these paths, least_first_total, and one limit for each metric,
//     total_limits. A path of the gap has a total below the limit in each metric. A path at a
//     limit or above it has a known path within the tolerance factor.
//     Example: C is known, with 10 hours and 1 euro. A path with 10 / 1.1 = 9.09 hours or more
//     has C within the tolerance factor: C has at most 1.1 times its hours, and no path has
//     fewer euros than C. So the first limit is 9.09 hours. A is known too, with 10 euros, and no
//     path has fewer hours. So the second limit is 10 / 1.1 = 9.09 euros.
//   - The "part" of a gap: the edges that a path of the gap can take, and the nodes that they
//     join. The part is a small network, with node ids and edge ids of its own. Two arrays give
//     the ids of its nodes and of its edges in the network.
//   - The "weighted sum" of a gap: a third weight of each edge, coefficients[0] times its first
//     weight plus coefficients[1] times its second weight. The coefficient of a metric is the
//     width of the gap in the other metric: its limit less the smallest total of the part. So
//     the two metrics count as much in the sum. A path of the gap has a sum below the one of the
//     two limits.
//     Example: the smallest totals are 1 hour and 1 euro, so both coefficients are 8.09. The sum
//     of C is 8.09 * 11 = 89, and the one of B is 8.09 * 12 = 97. The two limits have the sum
//     8.09 * 18.18 = 147.
//   - The gaps are in a list. The last one has the smallest first totals.
//
// HOW A RUN GOES
//   1. Run one label search on the network. Return its paths if it ends, or if the gaps do not
//      serve the query.
//   2. Make the first gap. Its least first total is the first key where the search stopped, and
//      its part is the whole network. An edge that is closed in one metric is closed in both.
//   3. Take the last gap, and lower its limits. A known path lowers the second limit when its
//      first total is at most the tolerance factor times the least first total. Dijkstra's
//      algorithm then finds the path of the part with the smallest total in each metric. When
//      such a path is in the gap, it is a new known path, and lowers the limit of the other
//      metric. Go on with the next gap when no path of the part can be below both limits.
//   4. Find the path of the part with the smallest weighted sum. When it is in the gap, it is a
//      new known path. Make two gaps in place of this one, before and after this path, and go
//      back to step 3.
//      The part of each new gap keeps an edge when a path of this gap can take it. Three numbers
//      are then together below the limit: the smallest total from an origin node to the edge, the
//      weight of the edge, and the smallest total from the edge to a destination node. This holds
//      in each metric and for the weighted sum.
//   5. Otherwise, run one label search in the part, with the limits. Its paths are known paths.
//      When it ends, go on with the next gap. When it stops, its first key at the stop is the new
//      least first total of the gap. Make two gaps in place of this one, before and after the
//      middle of the first totals that are left, and go back to step 3.
//      A gap is too narrow to divide when its first limit is at most the tolerance factor times
//      its least first total. When a search stops in such a gap, the run stops, and returns the
//      first key at this stop.
//   6. Sort the known paths. Return those that no other one dominates.
//   Example:
//     step  what the run does
//     1     the label search finds no path, and stops at 1 hour
//     2     the gap has a least first total of 1 hour, and no limit
//     3     A has the smallest first total, and lowers the second limit to 9.09 euros. C has the
//           smallest second total, and lowers the first limit to 9.09 hours
//     4     A and C have the smallest weighted sum, 89. Neither is in the gap
//     5     the label search stops at 6 hours. The middle is (6 + 9.09) / 2 = 7.55 hours. Both new
//           gaps keep the edges 0 -> 2 and 2 -> 3. The edge 0 -> 1 is not kept: a path through it
//           has at least 10 euros
//     3     in the gap before 7.55 hours, B has the smallest first total. It lowers the second
//           limit to 6 / 1.1 = 5.45 euros. No path of the part has fewer than 6 euros
//     3     in the gap after 7.55 hours, B is close to every path in the first metric. It lowers
//           the second limit to 5.45 euros too
//     6     A, B and C are returned
//
// WHY THE RESULT IS RIGHT
//   Take a Pareto path P without a known path within the tolerance factor. Some gap holds P, up
//   to the end of the run:
//   - The first label search finds a path for each Pareto path below its first key at the stop
//     (pareto_paths.hpp). So P has at least the least first total of the first gap.
//   - The path with the smallest second total of a part has a second total not above the one of
//     P. It is not within the factor of P. So P has a first total below the first total of this
//     path divided by the factor. The same holds for the other metric.
//   - A known path with a first total of at most the factor times the least first total of the
//     gap is close to P in the first metric. So P has a second total below the one of this path
//     divided by the factor.
//   - The path S with the smallest weighted sum is not within the factor of P. So P has a first
//     total below the one of S divided by the factor, or a second total below the one of S
//     divided by the factor. In the second case, P has a first total not below the one of S,
//     because its weighted sum is not smaller. So one of the two new gaps holds P.
//   - The part keeps each edge of P. The total of P is at least the sum of the three numbers of
//     step 4 for each of its edges, and P is below the limits.
//   - The label search of a gap has the promise of find_pareto_paths for the paths of the gap.
//     When it ends, P has a known path. When it stops, this is true below its first key.
//   The gaps are taken in the order of their first totals. So a run that stops has a known path
//   for each Pareto path whose first total is below the first key that it returns.
//   A returned path is a path of the network. No path is better than it by more than the
//   tolerance factor in both metrics, as in find_pareto_paths.
//   The run ends. Each division of step 4 adds one path of the gap to the known paths, and no new
//   gap holds this path. A network has a finite count of these paths. Each division of step 5 cuts
//   the range of the first totals of the gap in two, until the gap is too narrow to divide.
//
// THE COST
//   A query whose first label search ends costs the same as find_pareto_paths. Each other label
//   search makes about max_search_labels labels at most, and frees them before the next one. So
//   max_search_labels sets the memory of the run. The part of each waiting gap takes 24 bytes for
//   each edge and 8 bytes for each node.
//   The paths of steps 3 and 4 take six runs of Dijkstra's algorithm on a part. This is much less than a
//   label search that stops. They make the gaps small before the first label search of a gap. The
//   weighted sum also removes labels: a label with few hours and few euros so far can have no path
//   that ends with both.
//
// THE PURE-PYTHON VERSION
//   scgraph.search.pareto_gaps gives the same paths in the same order. This file is compiled
//   without fused multiply-add (CMakeLists.txt), so both versions compute the same doubles.

// Returns the paths found, and first_key_at_stop: infinity when no gap is left, or the first
// total below which each Pareto path has a returned path. The arguments are those of
// find_pareto_paths, and the caller checks them in the same way. The run also calls
// raise_if_interrupted at each division of a gap.
std::pair<std::vector<ParetoPath>, double> find_pareto_paths_gap_by_gap(
    std::span<const int32_t> node_first_edge_ids, std::span<const int32_t> edge_destination_node_ids,
    const std::vector<std::span<const double>>& weights_of_metrics, const std::vector<int64_t>& origin_node_ids,
    const std::vector<int64_t>& destination_node_ids, int64_t max_paths, double dominance_tolerance,
    int64_t max_search_labels, const std::function<void()>& raise_if_interrupted);
