#pragma once
#include "pareto_paths.hpp"

// find_pareto_paths_gap_by_gap finds the Pareto paths between two places of a network for two
// metrics, when one search of find_pareto_paths makes too many labels.
// GeoGraph.get_pareto_routes calls it. pareto_paths.hpp explains find_pareto_paths, with an
// example. Four of its words are used here:
//   - The "total" of a path in a metric is the sum of the weights of its edges, such as its
//     hours. Its "first total" is its total in the first metric.
//   - A "Pareto path" is a path that no other path dominates: each other path has more hours or
//     more euros, or the same totals. The "front" is the list of the Pareto paths, from the
//     fastest to the cheapest.
//   - A "label" is a path from the origin to one node, which the search keeps in memory.
//
// THE PROBLEM
//   find_pareto_paths stops when it has made more than max_search_labels labels. It finds the
//   paths in the order of their first totals. So on a trip between continents, it finds the
//   fast and expensive paths, such as those by plane, and stops before the slow and cheap ones,
//   such as those by ship.
//   find_pareto_paths_gap_by_gap then goes on. To find one path with the fewest hours, or the
//   fewest euros, or the best mix of both, one run of Dijkstra's algorithm is enough, and it
//   makes no label. So it first finds a few such paths, far from each other. They divide the
//   front into "gaps". A gap is small, so one search with labels can find the paths in it.
//
// WHAT IT ANSWERS
//   A "label search" is one call of find_pareto_paths. find_pareto_paths_gap_by_gap takes the
//   same arguments, and first runs one label search. When this search ends, its paths are the
//   answer. When it stops, it also returns the first total where it stopped, first_key_at_stop:
//   the paths that it missed are not below this first total. The run then goes on gap by gap, if
//   the query has all of these:
//   - Two metrics. The Pareto paths are then in one order: more hours, fewer euros. So two
//     neighbours in this order have one gap between them.
//   - A dominance_tolerance above 0. Without it, labels do not merge, and the gaps would need
//     too many label searches.
//   - No max_paths.
//   Any other query returns the paths that the first label search found.
//   The promise is the one of find_pareto_paths. The "tolerance factor" is
//   1 + dominance_tolerance. A path "stands for" another path when, in every metric, its total
//   is at most the tolerance factor times the total of the other path. Each Pareto path has a
//   returned path that stands for it.
//
// THE EXAMPLE
//   Six paths, P1 to P6, join two places. Each one is one edge. The dominance_tolerance is 0.1,
//   so the tolerance factor is 1.1. max_search_labels is 1, so the first label search stops at
//   once. The run must still return the six paths.
//
//           hours  euros        euros
//     P1    1      20           20 | P1
//     P2    2      12           12 |   P2
//     P3    3      8             8 |     P3
//     P4    6      5             5 |           P4
//     P5    10     3             3 |                   P5
//     P6    18     1             1 |                                   P6
//                                  +---------------------------------------- hours
//                                    1 2 3     6       10              18
//
// HOW THE DATA IS STORED
//   - The "known paths": the paths found so far, with their totals and their ids in the network.
//   - A "gap": a place in the front where paths can still be missing. It starts at a first
//     total, first_total_at_start. It ends at two limits, total_limits, one for each metric. The
//     paths to find in the gap have at least the first total of its start, and both their
//     totals are below the limits.
//     A limit is the total of a known path divided by the tolerance factor. A path at this limit
//     or above it is not missing, because the known path stands for it.
//     Example: P1 and P6 are known. No path has fewer euros than P6. A path with 18 / 1.1 = 16.36
//     hours or more has P6 to stand for it: P6 has at most 1.1 times its hours, and not more
//     euros. So the limit is 16.36 hours. In the same way, P1 gives the limit 20 / 1.1 = 18.18
//     euros. The gap starts at 1 hour.
//   - The "part" of a gap: the edges that a path of the gap can take, and the nodes that they
//     join. The part is a small network, with node ids and edge ids of its own. Two arrays give
//     the ids of its nodes and of its edges in the network.
//   - The "weighted sum" of a gap: one number that mixes the two metrics. It is
//     coefficients[0] * hours + coefficients[1] * euros, for an edge or for a path. The path
//     with the smallest weighted sum is often in the middle of the gap.
//     One hour and one euro cannot be compared. So the coefficient of a metric is the size of
//     the gap in the other metric: its limit less the smallest total of a path of the part. To
//     cross the whole gap then counts the same in hours and in euros.
//     Example: the gap goes from 1 to 16.36 hours, and from 1 to 18.18 euros. One hour counts
//     18.18 - 1 = 17.18, and one euro counts 16.36 - 1 = 15.36. P3 has the smallest weighted sum:
//     17.18 * 3 + 15.36 * 8 = 174. P4 has 180, and the other paths have more than 215.
//   - The gaps wait in a list. The last one has the smallest first totals, and the run takes it
//     first.
//
// HOW A RUN GOES
//   1. Run one label search on the network. Return its paths when it ends, or when the query
//      does not have the three conditions of WHAT IT ANSWERS.
//   2. Make the first gap. It starts at first_key_at_stop of this search, and it has no limit
//      yet. Its part is the whole network. An edge that is closed in one metric is closed in
//      both.
//   3. Take the last gap of the list, and lower its limits.
//      - A known path lowers the second limit when it is close to the start of the gap: its
//        first total is at most the tolerance factor times the one of the start.
//      - For each metric, Dijkstra's algorithm finds the path of the part with the smallest
//        total. When this path is in the gap, it is a new known path, and it lowers the limit of
//        the other metric.
//      When the smallest total of a metric is not below the limit of this metric, the gap is
//      empty. Take the next gap.
//   4. Dijkstra's algorithm finds the path of the part with the smallest weighted sum. When this
//      path is in the gap, it is a new known path, and it divides the gap. One new gap is before
//      it, with fewer hours. The other one is after it, with fewer euros. Go back to step 3.
//      The part of a new gap is smaller. It keeps an edge only when a path below the limits can
//      take it. To test an edge, add three numbers: the smallest total from an origin node to
//      the edge, the weight of the edge, and the smallest total from the edge to a destination
//      node. This sum must be below the limit, in each metric and for the weighted sum.
//   5. When this path is not in the gap, run one label search in the part, with the limits. Its
//      paths are known paths. When the search ends, the gap is done. Take the next gap.
//      When the search stops, the gap now starts at the first total where the search stopped.
//      Divide what is left at the middle of its hours, and go back to step 3.
//      A gap is too narrow to divide when its first limit is at most the tolerance factor times
//      its start, such as a gap from 10 to 11 hours. When a label search stops in such a gap, the
//      whole run stops there. It returns the first total where this search stopped.
//   6. When no gap is left, sort the known paths. Return those that no other one dominates.
//
//   Example: the run that finds P1 to P6.
//     step  gap                       what the run does
//     1                               the label search stops at 1 hour, and finds no path
//     2     from 1 hour, no limit
//     3     from 1 hour, no limit     P1 has the fewest hours: the limit is 20 / 1.1 = 18.18 euros.
//                                     P6 has the fewest euros: the limit is 18 / 1.1 = 16.36 hours
//     4     from 1 hour, below        P3 has the smallest weighted sum, and divides the gap.
//           16.36 h and 18.18 euros   Before P3: from 1 hour, below 3 / 1.1 = 2.73 hours and 18.18
//                                     euros. After P3: from 3 hours, below 16.36 hours and
//                                     8 / 1.1 = 7.27 euros
//     3     from 1 hour, below        P2 has the fewest hours, 2. The limit is 12 / 1.1 = 10.91
//           2.73 h and 18.18 euros    euros. No path of the part has less than 12 euros: the gap
//                                     is empty
//     3     from 3 hours, below       P4 has the fewest hours: the limit is 5 / 1.1 = 4.55 euros.
//           16.36 h and 7.27 euros    P5 has the fewest euros: the limit is 10 / 1.1 = 9.09 hours
//     4     from 3 hours, below       P4 and P5 have the smallest weighted sum. They are known,
//           9.09 h and 4.55 euros     and not in the gap
//     5     the same gap              the label search finds no path, and ends
//     6                               P1 to P6 are returned
//
//   Example of a label search that stops in a gap. The network is the one of pareto_paths.hpp,
//   with its Pareto paths A (1 hour, 10 euros), B (6, 6) and C (10, 1). The dominance_tolerance is
//   0.1, and max_search_labels is 1. No weighted sum finds B (WHAT IT ANSWERS in
//   pareto_paths.hpp).
//     step  gap                       what the run does
//     1, 2                            the label search stops at 1 hour, and finds no path
//     3     from 1 hour, no limit     A and C are known. The limits are 10 / 1.1 = 9.09 hours and
//                                     9.09 euros
//     4     from 1 hour, below        both coefficients are 9.09 - 1 = 8.09. A and C have the
//           9.09 h and 9.09 euros     weighted sum 8.09 * 11 = 89, and B has 8.09 * 12 = 97. So
//                                     the run finds A or C, which is not in the gap
//     5     the same gap              the label search stops at 6 hours. The middle is
//                                     (6 + 9.09) / 2 = 7.55 hours. Both parts keep only the edges
//                                     0 -> 2 and 2 -> 3, because a path by node 1 has at least 10
//                                     euros, and the edge 0 -> 3 has 10 hours
//     3     from 6 hours, below       B has the fewest hours: the limit is 6 / 1.1 = 5.45 euros. No
//           7.55 h and 9.09 euros     path of the part has less than 6 euros: the gap is empty
//     3     from 7.55 hours, below    B is close to the start: 6 hours is at most 1.1 * 7.55 = 8.3.
//           9.09 h and 9.09 euros     So the limit is 5.45 euros, and the gap is empty
//     6                               A, B and C are returned
//
// WHY NO GOOD PATH IS LOST
//   Take a Pareto path P, and suppose that no known path stands for it yet. Then P is in one of
//   the gaps, at each step of the run. At the end no gap is left, so a known path stands for P.
//   Here is why each step keeps P in a gap. Example: P is P4, with 6 hours and 5 euros.
//   - Step 2. The first label search found a path for each Pareto path below the first total
//     where it stopped (pareto_paths.hpp). So P has at least the first total of the start.
//   - Step 3, with the path of the fewest euros, here P6. P has at least as many euros as P6. But
//     P6 does not stand for P. So P6 has more than 1.1 times the hours of P: P has less than
//     18 / 1.1 hours, and it is below the new limit. The other metric works in the same way.
//   - Step 3, with a known path close to the start, here P3 for the gap that starts at 3 hours. P
//     has at least 3 hours, so P3 has at most 1.1 times its hours. But P3 does not stand for P. So
//     P has less than 8 / 1.1 euros, the new limit.
//   - Step 4, with the path that divides the gap, here P3 (3, 8). P3 does not stand for P. So P
//     has less than 3 / 1.1 hours, or less than 8 / 1.1 euros.
//     When P has less than 3 / 1.1 hours, P is in the gap before P3.
//     When P has less than 8 / 1.1 euros, it has fewer euros than P3. Its weighted sum is not
//     smaller than the one of P3, so it has at least the hours of P3. So P is in the gap after
//     P3. This is the case of P4.
//   - Step 4, with the smaller part. P is a path below the limits, so the three numbers of each of
//     its edges are together below the limits too. The part keeps each edge of P.
//   - Step 5. The label search keeps the promise of find_pareto_paths for the paths of the gap.
//     When it ends, a known path stands for P. When it stops, this is true only below the first
//     total where it stopped, and the two new gaps hold the rest.
//   The run takes the gaps in the order of their first totals. So when the whole run stops, a
//   known path stands for each Pareto path whose first total is below the one that it returns.
//   With a tolerance, a returned path is not always a Pareto path (THE TOLERANCE in
//   pareto_paths.hpp). No path is better than it by more than the tolerance factor in both
//   metrics.
//   The run ends. Each division of step 4 finds a path that was not known, and no new gap holds
//   this path. A network has a finite count of these paths. Each division of step 5 cuts the hours
//   of the gap in two, until the gap is too narrow to divide.
//
// THE COST
//   A query whose first label search ends costs the same as find_pareto_paths. Each other label
//   search makes about max_search_labels labels at most, and frees them before the next one. So
//   max_search_labels sets the memory of the run, and not its time. The part of each waiting gap
//   takes 24 bytes for each edge and 8 bytes for each node.
//   Steps 3 and 4 take six runs of Dijkstra's algorithm on a part: from the origin nodes and from
//   the destination nodes, for the two metrics and for the weighted sum. This is much less than a
//   label search that stops.
//   The weighted sum also removes edges and labels that the limits of the two metrics keep.
//   Example: an edge is on one path with few hours, and on another path with few euros. So it is
//   below the limit of each metric. But no path through it has few hours and few euros together.
//   Only the weighted sum shows this.
//
// THE PURE-PYTHON VERSION
//   scgraph.search.pareto_gaps gives the same paths in the same order. This file is compiled
//   without fused multiply-add (CMakeLists.txt), so both versions compute the same doubles.

// Returns the paths found, and first_key_at_stop. It is infinity when no gap is left. Otherwise,
// it is the first total where the run stopped: each Pareto path below it has a returned path that
// stands for it. The arguments are those of find_pareto_paths, and the caller checks them in the
// same way. The run also calls raise_if_interrupted before each search of steps 3 and 4.
std::pair<std::vector<ParetoPath>, double> find_pareto_paths_gap_by_gap(
    std::span<const int32_t> node_first_edge_ids, std::span<const int32_t> edge_destination_node_ids,
    const std::vector<std::span<const double>>& weights_of_metrics, const std::vector<int64_t>& origin_node_ids,
    const std::vector<int64_t>& destination_node_ids, int64_t max_paths, double dominance_tolerance,
    int64_t max_search_labels, const std::function<void()>& raise_if_interrupted);
