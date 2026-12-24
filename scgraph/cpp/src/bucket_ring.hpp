#pragma once
#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdint>
#include <optional>
#include <stdexcept>
#include <vector>

// Bucket ring parameters, start-bucket checks and ring cleanup for Graph::dijkstra_buckets
// and Graph::bidirectional_buckets (in graph.cpp).
//
// WHAT A BUCKET SEARCH ANSWERS
//   A bucket search finds a shortest path from one or more origin nodes to one or more
//   destination nodes. Every edge weight must be 0 or more. An infinite weight closes its
//   edge.
//   Instead of a binary heap, the search groups nodes into "buckets" by distance (Dial's
//   algorithm). dijkstra_buckets searches forward from the origins. bidirectional_buckets
//   searches forward from the origins and backward from the destinations until the two
//   sides meet.
//   Example, used in every part: 5 nodes and 5 edges.
//     edge     weight
//     0 -> 1   0.5
//     1 -> 2   2.5
//     2 -> 3   0.5
//     0 -> 3   10
//     3 -> 4   0.5
//   The sorted finite edge weights are 0.5, 0.5, 0.5, 2.5 and 10. Their median is 0.5, and
//   the largest weight is 10. From node 0 to node 4, the shortest path is 0-1-2-3-4 with
//   weight 4.0.
//
// HOW THE DATA IS STORED
//   - Distance: the lowest known sum of edge weights from an origin to a node, plus that
//     origin's start distance (0 if none is given). On the backward side of
//     bidirectional_buckets, it is the sum from the node to a destination, plus that
//     destination's exit distance. Weights can be in any unit (km, hours, kg of CO2, and so
//     on).
//   - Bucket width (`bucket_width`): the range of distances held by one bucket. By default
//     it is 8 times the median finite edge weight of the searched graph, divided by the edge
//     count per node (1 if that median is 0). The rule counts at least 2 edges per node, so
//     the width is at most 4 times the median. A narrower bucket holds fewer nodes, so the
//     search scans fewer nodes twice. A much narrower bucket leaves many empty buckets to step
//     over.
//   - Edge count per node: the edge count of the searched graph divided by its node count. A
//     bucket holds more nodes when each node has more edges. The search then finds more shorter
//     paths inside a bucket, and scans more nodes twice. A road network has about 2 to 3
//     edges per node. A high level of a reduction can have more than 100.
//     Example: with a median of 50 km, the width is 200 km for 2 edges per node, and 4 km for
//     100 edges per node.
//   - Bucket number: `floor(distance / bucket_width)`, stored as a 64-bit signed integer. A
//     bucket of number `b` holds nodes whose distance is in `[b * bucket_width, (b + 1) *
//     bucket_width)`.
//   - Max edge weight (`max_edge_weight`): the larger of the caller's value and the largest
//     finite weight of the searched graph. On a reduced graph, a contracted edge can weigh more
//     than any edge of the original graph, so a lower caller value is raised to that largest
//     weight.
//   - Ring: a fixed list of buckets that the search reuses in turn. While the search reads
//     bucket `b`, every node popped from it has a distance below `(b + 1) * bucket_width`.
//     Relaxing an edge of weight at most `max_edge_weight` gives a neighbor bucket number
//     from `b` to `b + ceil(max_edge_weight / bucket_width)`. That range holds
//     `ceil(max_edge_weight / bucket_width) + 1` bucket numbers, and each needs its own slot
//     in the ring.
//   - Ring size and bit mask: C++ rounds that count up to the next power of two
//     (`ring_size`). `bucket_width` is raised to at least `ceil(max_edge_weight) / 65534`,
//     so `ring_size` is at most 65,536 (`2^16`) even when floating-point division rounds up.
//     A bit mask `ring_mask = ring_size - 1` gives the slot `b & ring_mask` for bucket
//     number `b`. A bit mask at each relaxed edge is much faster than a 64-bit integer
//     division remainder.
//   - Thread-local rings: in graph.cpp, each thread keeps its bucket vectors across queries
//     so the next search does not allocate them again. BucketRingForOneSearch sizes the ring at
//     start and empties its first `ring_size` buckets on exit, including on an exception.
//   Example: the graph has 1 edge per node. The rule counts 2, so median = 0.5 gives default
//   `bucket_width = 8 * 0.5 / 2 = 2`. With `max_edge_weight = 10`, a
//   ring needs `ceil(10 / 2) + 1 = 6` slots. C++ uses `ring_size = 8` and `ring_mask = 7`.
//   When `b = 9`, bucket `9` uses slot `9 & 7 = 1`, and an edge of weight 10 lands in bucket
//   `14`, slot `14 & 7 = 6`. All 6 active buckets (`9` to `14`) stay in distinct slots.
//
// HOW A SEARCH RUNS
//   1. Drop origins and destinations whose start or exit distance is infinite.
//   2. Compute `bucket_width`, `ring_size` and `ring_mask` from the largest and median
//      finite weights (cached on Graph) and the edge count per node of the searched graph.
//   3. Put each origin `u` at its start distance into slot `b & ring_mask`, where `b` is its
//      start bucket number. Set `current_bucket_number` to the lowest start bucket number.
//   4. Advance `current_bucket_number` past empty slots until a non-empty bucket appears, or stop.
//      One direction stops when `best_dist < current_bucket_number * bucket_width`. Two directions
//      stop when `(forward_bucket_number + backward_bucket_number) * bucket_width >= best_dist`.
//   5. Move the current bucket into a temporary `batch` vector and scan its nodes. Skip a
//      node if its distance already moved it to a lower bucket (`floor(dist / width) <
//      current_bucket_number`). For each outgoing edge that gives a neighbor a shorter distance,
//      record the new distance and predecessor. Update `best_dist` when the neighbor reaches
//      a destination (or the other side). Push the neighbor into its new slot when it can
//      still beat `best_dist`. Nodes pushed into the current bucket wait for the next batch.
//   Example (from node 0 at distance 0 to node 4, `bucket_width = 2`, `ring_size = 8`):
//   - Start: node 0 in bucket 0 (slot 0). `current_bucket_number = 0`.
//   - Bucket 0, batch 1 (`[0]`): node 1 gets distance 0.5 (bucket 0, slot 0); node 3 gets
//     distance 10 (bucket 5, slot 5).
//   - Bucket 0, batch 2 (`[1]`): node 2 gets distance 3.0 (bucket 1, slot 1).
//   - Bucket 1, batch 1 (`[2]`): node 3 improves to 3.5 (bucket 1, slot 1). Its old entry
//     stays in slot 5.
//   - Bucket 1, batch 2 (`[3]`): node 4 gets distance 4.0 (bucket 2, slot 2). `best_dist`
//     becomes 4.0.
//   - Bucket 2 (`[4]`): no outgoing edges. Advance `current_bucket_number` to 3: `best_dist`
//     (4.0) is below `3 * 2 = 6.0`, so the search stops and returns `0-1-2-3-4` (weight 4.0).
//     The old entry for node 3 in slot 5 is never scanned.
//
// WHY THE RESULT IS RIGHT
//   - No active slot collision: edge weights are non-negative, so a relaxed edge never goes
//     back to a bucket below `current_bucket_number`. Edge weights are at most
//     `max_edge_weight`, so all nodes inserted from bucket `b` lie in
//     `[b, b + ceil(max_edge_weight / width)]`, which fits in the ring without wrapping onto
//     bucket `b` or onto another active bucket.
//   - No 64-bit bucket overflow: each edge adds at most `2^16` to a bucket number. A simple
//     path on a graph of fewer than `2^31` nodes adds less than `2^48` to its start bucket
//     number. Requiring start and exit bucket numbers below `2^61` keeps each side below
//     `2^62` and their sum below `2^63`.
//   - Multiple origins more than a ring apart: all origins enter the ring at start. If two
//     start distances differ by `ring_size * bucket_width` or more, the farther origin goes
//     to an earlier slot. The search then pops it before its real bucket number, with its
//     real distance. That never changes the weight of the shortest path, because distances and
//     the stop bound use real values. Among paths of equal weight, a different ring size can
//     change which path the search returns.
//
// THE PURE-PYTHON VERSION
//   `scgraph/search/graph.py` implements the same rules (`_get_bucket_ring_parameters`,
//   `_get_start_bucket_number`, `dijkstra_buckets`, `bidirectional_buckets`). Two details
//   differ: Python does not round `ring_size` up to a power of two (it uses `b % num_buckets`
//   with `ceil(max_edge_weight / bucket_width) + 1` buckets), and it allocates fresh lists
//   per query instead of keeping thread-local rings.

// Maximum number of buckets in a C++ ring (2^16).
inline constexpr int MAX_BUCKET_RING_SIZE = 65536;

// The largest edge weight that a ring accepts, counted in bucket widths:
// ceil(max_edge_weight) / bucket_width is never above this value. It is two below
// MAX_BUCKET_RING_SIZE, so ceil(max_edge_weight / bucket_width) + 1 stays at or below 2^16
// even when the floating-point division rounds up.
inline constexpr double MAX_EDGE_WEIGHT_IN_BUCKET_WIDTHS = 65534.0;

// Upper bound on the bucket number of a start or exit distance (see WHY THE RESULT IS RIGHT).
// Same limit as _MAX_START_BUCKET_NUMBER in scgraph/search/graph.py.
inline constexpr double MAX_START_BUCKET_NUMBER = 0x1p61;

struct BucketRingParameters {
    double bucket_width;
    int ring_size;
    int64_t ring_mask;
};

// Return the upper bound on finite edge weights used to size a bucket ring.
inline double get_max_edge_weight(double largest_finite_weight,
                                  std::optional<double> max_edge_weight) {
    if (max_edge_weight.has_value()
        && !(std::isfinite(max_edge_weight.value()) && max_edge_weight.value() >= 0.0)) {
        throw std::invalid_argument("max_edge_weight must be a finite number of 0 or more.");
    }
    return std::max(max_edge_weight.value_or(largest_finite_weight), largest_finite_weight);
}

// Return the bucket width for a search: caller value, or the default of HOW THE DATA IS
// STORED, raised so the ring holds at most MAX_BUCKET_RING_SIZE buckets.
inline double get_bucket_width(double max_edge_weight,
                               double median_finite_weight,
                               double edge_count_per_node,
                               std::optional<double> bucket_width) {
    double width;
    if (bucket_width.has_value()) {
        width = bucket_width.value();
        if (!(std::isfinite(width) && width > 0.0)) {
            throw std::invalid_argument("bucket_width must be a finite number greater than 0.");
        }
    } else {
        width = median_finite_weight > 0.0 ? 8.0 * median_finite_weight / std::max(2.0, edge_count_per_node) : 1.0;
    }
    return std::max(width, std::ceil(max_edge_weight) / MAX_EDGE_WEIGHT_IN_BUCKET_WIDTHS);
}

// Smallest power of two that holds ceil(max_edge_weight / bucket_width) + 1 buckets.
inline int get_ring_size(double max_edge_weight, double bucket_width) {
    return static_cast<int>(
        std::bit_ceil(static_cast<uint32_t>(std::ceil(max_edge_weight / bucket_width)) + 1));
}

// Validate caller options and compute the width, power-of-two size and bit mask of a ring.
inline BucketRingParameters get_bucket_ring_parameters(double largest_finite_weight,
                                                       double median_finite_weight,
                                                       double edge_count_per_node,
                                                       std::optional<double> max_edge_weight,
                                                       std::optional<double> bucket_width) {
    const double resolved_max_weight = get_max_edge_weight(largest_finite_weight, max_edge_weight);
    const double width = get_bucket_width(resolved_max_weight, median_finite_weight, edge_count_per_node, bucket_width);
    const int ring_size = get_ring_size(resolved_max_weight, width);
    return {width, ring_size, static_cast<int64_t>(ring_size - 1)};
}

// Bucket number of a start distance, or of an exit distance of bidirectional_buckets. Throws
// std::invalid_argument when it reaches MAX_START_BUCKET_NUMBER.
inline int64_t get_start_bucket_number(double distance, double bucket_width) {
    const double bucket_number = distance / bucket_width;
    if (bucket_number >= MAX_START_BUCKET_NUMBER) {
        throw std::invalid_argument(
            "A start or exit distance of a bucket search must be below 2^61 times bucket_width.");
    }
    return static_cast<int64_t>(bucket_number);
}

// Sizes a reusable thread-local bucket ring for one search and clears its active buckets on
// exit, including on an exception.
struct BucketRingForOneSearch {
    std::vector<std::vector<int>>& buckets;
    int ring_size;

    BucketRingForOneSearch(std::vector<std::vector<int>>& ring_buckets, int size)
        : buckets(ring_buckets), ring_size(size) {
        if (static_cast<int>(buckets.size()) < ring_size) {
            buckets.resize(ring_size);
        }
    }

    ~BucketRingForOneSearch() {
        for (int i = 0; i < ring_size; ++i) {
            buckets[i].clear();
        }
    }

    BucketRingForOneSearch(const BucketRingForOneSearch&) = delete;
    BucketRingForOneSearch& operator=(const BucketRingForOneSearch&) = delete;
};
