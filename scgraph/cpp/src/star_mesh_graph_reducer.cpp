#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include "reduction_sets.hpp"
#include "star_mesh_graph_reducer.hpp"

namespace {
// Largest in-degree or out-degree checked when fill_budget > 0. Tighter than
// SHORT_SET_MAX_SLOT_COUNT (16) so controlled fill cannot snowball on dense cliques.
constexpr int64_t FILL_PAIR_CHECK_MAX_DEGREE = 12;
constexpr int STAR_MESH_FILL_BUDGET = 2;
}  // namespace

std::vector<uint8_t> mark_star_mesh_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                          int max_chain_size, int fill_budget) {
    const int node_count = graph.size();
    std::vector<uint8_t> is_reduced(node_count, false);
    NeighborSets sets(graph, inverse_graph);
    ChainSizeTracker chain_tracker(node_count, max_chain_size);
    std::vector<char> is_dirty(node_count, 1);
    const int64_t max_pair_check_degree =
        fill_budget > 0 ? FILL_PAIR_CHECK_MAX_DEGREE : static_cast<int64_t>(NeighborSets::SHORT_SET_MAX_SLOT_COUNT);

    int pass_count = 0;
    while (true) {
        size_t marked_count = 0;
        for (int node_id = 0; node_id < node_count; ++node_id) {
            if (!is_dirty[node_id]) {
                // The next dirty node, found a block of bytes at a time
                const void* dirty = std::memchr(is_dirty.data() + node_id, 1, node_count - node_id);
                if (dirty == nullptr) {
                    break;
                }
                node_id = static_cast<int>(static_cast<const char*>(dirty) - is_dirty.data());
            }
            is_dirty[node_id] = 0;
            const int64_t in_count = sets.in_count(node_id);
            const int64_t out_count = sets.out_count(node_id);
            const int64_t removed = in_count + out_count;
            if (removed == 0) {
                continue;
            }
            const int64_t pair_count = in_count * out_count;
            // Fast star-triangle check: uncapped degree, zero neighbor-of-neighbor reads
            bool passes = pair_count <= removed + std::min(in_count, out_count) &&
                          pair_count - sets.count_common_ids(node_id) <= removed;
            if (!passes) {
                if (in_count > max_pair_check_degree || out_count > max_pair_check_degree) {
                    continue;
                }
                if (!sets.has_at_most_missing_edges(node_id, removed + fill_budget)) {
                    continue;
                }
            }
            if (!chain_tracker.try_reduce(node_id, graph, inverse_graph, is_reduced)) {
                continue;
            }
            is_reduced[node_id] = true;
            ++marked_count;
            sets.reduce_node(node_id, [&is_dirty](int32_t neighbor_id) { is_dirty[neighbor_id] = 1; });
        }
        ++pass_count;
        if (marked_count == 0 || pass_count == iterations) {
            break;
        }
    }
    return is_reduced;
}

std::vector<uint8_t> mark_star_mesh_fill_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                               int max_chain_size) {
    return mark_star_mesh_nodes(graph, inverse_graph, iterations, max_chain_size, STAR_MESH_FILL_BUDGET);
}
