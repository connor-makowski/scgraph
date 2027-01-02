#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <span>
#include <stdexcept>
#include <tuple>
#include <unordered_set>
#include <utility>
#include <vector>
#include "coordinates.hpp"
#include "tasks_on_threads.hpp"

// Functions that assemble a network file from raw edges, for a network too large for
// Python (the roads of the planet). Read the header of
// scgraph/network_assembly/assembly.py first: it explains the algorithms,
// and the docstrings of the Python functions give the inputs and the results. Each
// function here gives the same results as its pure-Python version.
namespace assembly {

// Edges and ids are read at random positions: the memory of the one AHEAD is fetched while
// the current one is handled
constexpr int64_t AHEAD = 16;
#if defined(__GNUC__) || defined(__clang__)
#define ASSEMBLY_PREFETCH(address) __builtin_prefetch(address)
#else
#define ASSEMBLY_PREFETCH(address) ((void)0)
#endif

// Sort and remove duplicates: least significant digit radix sort, 11 bits per pass, over
// the bits where the ids differ only (OSM ids: 3 or 4 passes)
inline void sort_unique(std::vector<int64_t>& ids) {
    if (ids.empty()) return;
    uint64_t differ = 0;
    for (int64_t id : ids) differ |= static_cast<uint64_t>(id ^ ids[0]);
    std::vector<int64_t> buffer(ids.size());
    for (int shift = 0; shift < 64 && (differ >> shift); shift += 11) {
        // The sign bit flipped, so that negative ids come first
        auto digit = [shift](int64_t id) {
            return ((static_cast<uint64_t>(id) ^ (uint64_t{1} << 63)) >> shift) & 2047;
        };
        std::vector<int64_t> start(2049, 0);
        for (int64_t id : ids) ++start[digit(id) + 1];
        for (int d = 0; d < 2048; ++d) start[d + 1] += start[d];
        for (int64_t id : ids) buffer[start[digit(id)]++] = id;
        ids.swap(buffer);
    }
    ids.erase(std::unique(ids.begin(), ids.end()), ids.end());
}

// Positions of ids in sorted unique ids (-1 if absent). A table of where each run of high
// bits starts narrows the binary search to a few ids
class IdIndex {
public:
    explicit IdIndex(const std::vector<int64_t>& ids) : ids_(ids) {
        if (ids.empty()) return;
        const uint64_t range = bucket(ids.back());
        while (shift_ < 63 && (range >> shift_) > ids.size() / 4) ++shift_;
        start_.assign((range >> shift_) + 2, 0);
        for (int64_t id : ids) ++start_[(bucket(id) >> shift_) + 1];
        for (size_t b = 1; b < start_.size(); ++b) start_[b] += start_[b - 1];
    }
    // f(a, position of keys[a]) for each key, fetching ahead the table entry then the ids
    template <class Id, class F>
    void find_each(const Id* keys, int64_t count, F&& f) const {
        for (int64_t a = 0; a < count; ++a) {
            if (a + 2 * AHEAD < count) ASSEMBLY_PREFETCH(entry(keys[a + 2 * AHEAD]));
            if (a + AHEAD < count && entry(keys[a + AHEAD])) ASSEMBLY_PREFETCH(&ids_[*entry(keys[a + AHEAD])]);
            const int64_t* range = entry(keys[a]);
            int64_t position = -1;
            if (range) {
                auto first = ids_.begin() + range[0], last = ids_.begin() + range[1];
                auto found = std::lower_bound(first, last, keys[a]);
                if (found != last && *found == keys[a]) position = found - ids_.begin();
            }
            f(a, position);
        }
    }

private:
    const std::vector<int64_t>& ids_;
    int shift_ = 0;
    std::vector<int64_t> start_;
    uint64_t bucket(int64_t id) const { return static_cast<uint64_t>(id) - static_cast<uint64_t>(ids_.front()); }
    const int64_t* entry(int64_t id) const {
        if (ids_.empty() || id < ids_.front() || id > ids_.back()) return nullptr;
        return &start_[bucket(id) >> shift_];
    }
};

// The index in `ids` of each searched id, and the count of the absent ones. The contract is the docstring of
// scgraph.network_assembly.id_renumbering.find_indexes_of_ids
inline std::pair<std::vector<int32_t>, int64_t> find_indexes_of_ids(std::span<const int32_t> ids,
                                                                    std::span<const int32_t> searched_ids) {
    // Sort the ids with their indexes: the id is in the high 32 bits, its index in the low ones
    std::vector<int64_t> sorted(ids.size());
    for (size_t i = 0; i < ids.size(); ++i) sorted[i] = (int64_t{ids[i]} << 32) | static_cast<int64_t>(i);
    std::sort(sorted.begin(), sorted.end());
    std::vector<int32_t> index_of_each_id(ids.size());
    for (size_t i = 0; i < ids.size(); ++i) {
        index_of_each_id[i] = static_cast<int32_t>(sorted[i] & 0xffffffff);
        sorted[i] >>= 32;
    }
    std::vector<int32_t> indexes(searched_ids.size());
    // Each task finds one block of the searched ids, and writes only the indexes of this block
    constexpr int64_t BLOCK = 1 << 18;
    const int64_t searched_count = static_cast<int64_t>(searched_ids.size());
    const int64_t block_count = (searched_count + BLOCK - 1) / BLOCK;
    const IdIndex index(sorted);
    run_tasks_on_threads(block_count, count_threads_for_tasks(block_count), [&](int64_t block, int) {
        const int64_t first = block * BLOCK;
        index.find_each(searched_ids.data() + first, std::min(BLOCK, searched_count - first), [&](int64_t a, int64_t position) {
            indexes[first + a] = position < 0 ? -1 : index_of_each_id[position];
        });
    });
    int64_t absent_count = 0;
    for (int32_t& index_of_id : indexes)
        if (index_of_id < 0) index_of_id = static_cast<int32_t>(ids.size() + absent_count++);
    return {std::move(indexes), absent_count};
}

// The first ids of several parts of a network, as ids of the network that joins them. The
// contract is the docstring of scgraph.network_assembly.id_renumbering.join_first_ids
inline std::vector<int32_t> join_first_ids(const std::vector<std::span<const int32_t>>& first_ids_of_parts,
                                           const std::vector<int64_t>& counts_of_parts) {
    if (first_ids_of_parts.size() != counts_of_parts.size()) throw std::invalid_argument("expected one count for each part");
    size_t size = 1;
    for (const auto& first_ids : first_ids_of_parts) size += first_ids.size();
    std::vector<int32_t> joined;
    joined.reserve(size);
    int64_t new_first_id = 0;
    for (size_t part = 0; part < first_ids_of_parts.size(); ++part) {
        for (int32_t first_id : first_ids_of_parts[part])
            joined.push_back(static_cast<int32_t>(new_first_id + first_id - first_ids_of_parts[part][0]));
        new_first_id += counts_of_parts[part];
        if (new_first_id > INT32_MAX) throw std::invalid_argument("at most 2**31 - 1 ids");
    }
    joined.push_back(static_cast<int32_t>(new_first_id));
    return joined;
}

struct EdgeTable {
    std::vector<int64_t> external_node_ids;
    // parallel_edges: the input index of each parallel edge, in rising order (the
    // Python docstring of build_csr_from_edges defines a parallel edge)
    std::vector<int32_t> node_first_edge_ids, edge_destination_node_ids, kept, parallel_edges;
    std::vector<double> weights;
};

// The last three arrays make the "kind" of an edge: two edges are of one kind when they have
// the same class, the same access and the same speed limit. An array is null when the source
// does not give it: the other two then make the kind. When the three are null, parallel_edges
// is empty. edge_speed_limits is in hundredths of km/h: 0 is an edge with no known speed limit
inline EdgeTable build_csr_from_edges(const int64_t* origins, const int64_t* destinations,
                              const double* weights, int64_t edge_count,
                              const uint8_t* edge_class_ids = nullptr,
                              const uint8_t* edge_travel_profile_access = nullptr,
                              const uint16_t* edge_speed_limits = nullptr) {
    if (edge_count > INT32_MAX) throw std::invalid_argument("at most 2**31 - 1 edges");
    // The origins, then the destinations that are not origins (few: most nodes are both)
    EdgeTable table;
    std::vector<int64_t>& ids = table.external_node_ids;
    ids.reserve(edge_count);
    for (int64_t a = 0; a < edge_count; ++a) {
        if (origins[a] != destinations[a]) ids.push_back(origins[a]);
    }
    sort_unique(ids);
    {
        std::vector<int64_t> others;
        IdIndex(ids).find_each(destinations, edge_count, [&](int64_t a, int64_t position) {
            if (origins[a] != destinations[a] && position < 0) others.push_back(destinations[a]);
        });
        sort_unique(others);
        // Merge from the back, in place
        size_t i = ids.size(), j = others.size(), k = ids.size() + others.size();
        ids.resize(k);
        while (j > 0) ids[--k] = i > 0 && ids[i - 1] > others[j - 1] ? ids[--i] : others[--j];
    }
    ids.shrink_to_fit();
    if (static_cast<int64_t>(ids.size()) > INT32_MAX) throw std::invalid_argument("at most 2**31 - 1 nodes");
    const int32_t n = static_cast<int32_t>(ids.size());

    // Edges by position, self-loops marked -1
    std::vector<int32_t> tails(edge_count, -1), edge_destination_node_ids(edge_count, -1);
    const IdIndex index(ids);
    index.find_each(origins, edge_count, [&](int64_t a, int64_t position) {
        if (origins[a] != destinations[a]) tails[a] = static_cast<int32_t>(position);
    });
    index.find_each(destinations, edge_count, [&](int64_t a, int64_t position) {
        if (origins[a] != destinations[a]) edge_destination_node_ids[a] = static_cast<int32_t>(position);
    });

    // Edges by tail (a counting sort), each packed as destination_id << 32 | input index, then each
    // row sorted: by destination id, then input index. Rows are short and in one place
    std::vector<int32_t> start(static_cast<size_t>(n) + 1, 0);
    for (int64_t a = 0; a < edge_count; ++a) {
        if (a + AHEAD < edge_count && tails[a + AHEAD] >= 0) ASSEMBLY_PREFETCH(&start[tails[a + AHEAD] + 1]);
        if (tails[a] >= 0) ++start[tails[a] + 1];
    }
    for (int32_t u = 0; u < n; ++u) start[u + 1] += start[u];
    std::vector<uint64_t> edges(start[n]);
    for (int64_t a = 0; a < edge_count; ++a) {
        if (a + 2 * AHEAD < edge_count && tails[a + 2 * AHEAD] >= 0) ASSEMBLY_PREFETCH(&start[tails[a + 2 * AHEAD]]);
        if (a + AHEAD < edge_count && tails[a + AHEAD] >= 0) ASSEMBLY_PREFETCH(&edges[start[tails[a + AHEAD]]]);
        if (tails[a] >= 0) edges[start[tails[a]]++] = static_cast<uint64_t>(edge_destination_node_ids[a]) << 32 | a;
    }
    // Free them (assigning {} would keep the memory)
    std::vector<int32_t>().swap(tails);
    std::vector<int32_t>().swap(edge_destination_node_ids);

    // Now start[u] is where row u ends; node_first_edge_ids overwrite it, behind the reads. Of the
    // edges between the same two nodes, keep the shortest, the first in the input on a tie
    table.edge_destination_node_ids.reserve(edges.size());
    table.weights.reserve(edges.size());
    table.kept.reserve(edges.size());
    const bool has_kinds = edge_class_ids || edge_travel_profile_access || edge_speed_limits;
    // The kind of an edge as one number: 8 bits for the class, 8 for the access and 16 for the
    // speed limit. Two edges of one kind have the same number. Example: the class 2, the access
    // 255 and the limit 5000 (50 km/h, 0x1388) give 0x02FF1388
    auto kind_of = [&](uint32_t edge_id) {
        return (edge_class_ids ? uint32_t{edge_class_ids[edge_id]} << 24 : 0) |
               (edge_travel_profile_access ? uint32_t{edge_travel_profile_access[edge_id]} << 16 : 0) |
               (edge_speed_limits ? edge_speed_limits[edge_id] : 0);
    };
    int32_t begin = 0;
    for (int32_t u = 0; u < n; ++u) {
        const int32_t end = start[u];
        start[u] = static_cast<int32_t>(table.edge_destination_node_ids.size());
        std::sort(edges.begin() + begin, edges.begin() + end);
        for (int64_t i = begin + AHEAD; i < end + AHEAD && i < static_cast<int64_t>(edges.size()); ++i) {
            ASSEMBLY_PREFETCH(&weights[static_cast<uint32_t>(edges[i])]);
        }
        for (int32_t i = begin; i < end;) {
            const int32_t first = i;
            const uint32_t destination_id = edges[i] >> 32;
            uint32_t best = static_cast<uint32_t>(edges[i]);
            for (++i; i < end && edges[i] >> 32 == destination_id; ++i) {
                const uint32_t a = static_cast<uint32_t>(edges[i]);
                if (weights[a] < weights[best]) best = a;
            }
            table.edge_destination_node_ids.push_back(destination_id);
            table.kept.push_back(best);
            table.weights.push_back(weights[best]);
            if (!has_kinds || i - first < 2) continue;
            // The edges first to i - 1 join the same two nodes. This sort puts the edges of one
            // kind together, the shortest first. So an edge is the shortest of its kind when the
            // edge before it is of another kind. It is then a parallel edge, except when it is
            // the shortest of all the kinds: the lines above already keep that one
            std::sort(edges.begin() + first, edges.begin() + i, [&](uint64_t a, uint64_t b) {
                const uint32_t x = static_cast<uint32_t>(a), y = static_cast<uint32_t>(b);
                return std::make_tuple(kind_of(x), weights[x], x) < std::make_tuple(kind_of(y), weights[y], y);
            });
            for (int32_t j = first; j < i; ++j) {
                const uint32_t edge_id = static_cast<uint32_t>(edges[j]);
                const bool is_shortest_of_its_kind =
                    j == first || kind_of(edge_id) != kind_of(static_cast<uint32_t>(edges[j - 1]));
                if (is_shortest_of_its_kind && edge_id != best)
                    table.parallel_edges.push_back(static_cast<int32_t>(edge_id));
            }
        }
        begin = end;
    }
    std::sort(table.parallel_edges.begin(), table.parallel_edges.end());
    start[n] = static_cast<int32_t>(table.edge_destination_node_ids.size());
    table.node_first_edge_ids = std::move(start);
    return table;
}

// The first ids of rows over count items: from 0 to count, never decreasing
inline void check_first_ids(const int32_t* first_ids, int64_t rows, int64_t count) {
    bool valid = rows >= 0 && first_ids[0] == 0 && first_ids[rows] == count;
    for (int64_t r = 0; valid && r < rows; ++r) valid = first_ids[r] <= first_ids[r + 1];
    if (!valid) throw std::invalid_argument("first_ids must rise from 0 to the number of items");
}

struct Components {
    std::vector<int32_t> labels, sizes;
};

// A network can have edges that a car may not take, such as footpaths. To find the components of
// the roads for a car, the caller gives `is_edge_flagged`: one byte for each edge, 1 for an edge
// that the search may follow, 0 for an edge that it ignores. With a null pointer, the search
// follows every edge.
inline Components find_strongly_connected_components(const int32_t* node_first_edge_ids,
                                                     const int32_t* edge_destination_node_ids, int64_t node_count,
                                                     int64_t edge_count, const uint8_t* is_edge_flagged) {
    check_first_ids(node_first_edge_ids, node_count, edge_count);
    const int32_t n = static_cast<int32_t>(node_count);
    for (int64_t a = 0; a < edge_count; ++a) {
        if (edge_destination_node_ids[a] < 0 || edge_destination_node_ids[a] >= n)
            throw std::out_of_range("destination id out of range");
    }
    const auto follows = [is_edge_flagged](int64_t edge) { return !is_edge_flagged || is_edge_flagged[edge]; };
    // Kosaraju: order the nodes by the end of a depth-first search, then search the
    // reverse graph from the last one finished
    std::vector<int32_t> finished;
    std::vector<char> seen(n, 0);
    std::vector<std::pair<int32_t, int32_t>> path;  // node, its next edge
    for (int32_t first = 0; first < n; ++first) {
        if (seen[first]) continue;
        seen[first] = 1;
        path.push_back({first, node_first_edge_ids[first]});
        while (!path.empty()) {
            const auto [node, edge] = path.back();
            if (edge == node_first_edge_ids[node + 1]) {
                path.pop_back();
                finished.push_back(node);
                continue;
            }
            path.back().second = edge + 1;
            if (follows(edge) && !seen[edge_destination_node_ids[edge]]) {
                seen[edge_destination_node_ids[edge]] = 1;
                path.push_back({edge_destination_node_ids[edge], node_first_edge_ids[edge_destination_node_ids[edge]]});
            }
        }
    }
    std::vector<int32_t> reverse_start(static_cast<size_t>(n) + 1, 0), reverse(edge_count);
    for (int64_t a = 0; a < edge_count; ++a) {
        if (follows(a)) ++reverse_start[edge_destination_node_ids[a] + 1];
    }
    for (int32_t u = 0; u < n; ++u) reverse_start[u + 1] += reverse_start[u];
    std::vector<int32_t> next(reverse_start.begin(), reverse_start.end() - 1);
    for (int32_t u = 0; u < n; ++u) {
        for (int32_t a = node_first_edge_ids[u]; a < node_first_edge_ids[u + 1]; ++a)
            if (follows(a)) reverse[next[edge_destination_node_ids[a]]++] = u;
    }
    std::vector<int32_t> component(n, -1), stack;
    int32_t count = 0;
    for (auto it = finished.rbegin(); it != finished.rend(); ++it) {
        if (component[*it] != -1) continue;
        component[*it] = count;
        stack.push_back(*it);
        while (!stack.empty()) {
            const int32_t node = stack.back();
            stack.pop_back();
            for (int32_t a = reverse_start[node]; a < reverse_start[node + 1]; ++a) {
                if (component[reverse[a]] == -1) {
                    component[reverse[a]] = count;
                    stack.push_back(reverse[a]);
                }
            }
        }
        ++count;
    }
    // Number the components in the order of their smallest node
    Components result;
    std::vector<int32_t> number(count, -1);
    for (int32_t u = 0; u < n; ++u) {
        int32_t& label = number[component[u]];
        if (label == -1) {
            label = static_cast<int32_t>(result.sizes.size());
            result.sizes.push_back(0);
        }
        component[u] = label;
        ++result.sizes[label];
    }
    result.labels = std::move(component);
    return result;
}

struct KeptNodes {
    std::vector<uint8_t> is_node_kept;
    std::vector<int32_t> labels;
};

// The same rule as keep_junctions_whole_python in assembly.py. The nodes of a junction
// follow each other, with the same external id and the same node mode. The external ids are
// int32 or int64, as a network file stores them. node_mode_ids may be null: the graph then
// has one node mode.
template <typename ExternalId>
KeptNodes keep_junctions_whole(const ExternalId* external_node_ids, const uint8_t* node_mode_ids,
                               const uint8_t* is_node_kept, const int32_t* labels, int64_t node_count) {
    KeptNodes kept{{is_node_kept, is_node_kept + node_count}, {labels, labels + node_count}};
    int64_t first = 0;  // the first node of the junction of the current node
    for (int64_t node = 1; node <= node_count; ++node) {
        if (node < node_count && external_node_ids[node] == external_node_ids[node - 1] &&
            (!node_mode_ids || node_mode_ids[node] == node_mode_ids[node - 1]))
            continue;
        int64_t kept_node = first;
        while (kept_node < node && !is_node_kept[kept_node]) ++kept_node;
        for (int64_t u = first; kept_node < node && u < node; ++u) {
            if (!is_node_kept[u]) {
                kept.is_node_kept[u] = 1;
                kept.labels[u] = labels[kept_node];
            }
        }
        first = node;
    }
    return kept;
}

// The same rule as flag_nodes_where_values_change_python in assembly.py: a node is
// flagged when an edge a enters it from u, and an edge b leaves it to a node other than
// u, with values[a] != values[b]
inline std::vector<uint8_t> flag_nodes_where_values_change(const int32_t* node_first_edge_ids,
                                                           const int32_t* edge_destination_node_ids,
                                                           const uint8_t* values, int64_t node_count,
                                                           int64_t edge_count) {
    check_first_ids(node_first_edge_ids, node_count, edge_count);
    std::vector<uint8_t> flags(node_count, 0);
    for (int64_t u = 0; u < node_count; ++u) {
        for (int32_t a = node_first_edge_ids[u]; a < node_first_edge_ids[u + 1]; ++a) {
            const int32_t v = edge_destination_node_ids[a];
            if (v < 0 || v >= node_count) throw std::out_of_range("destination id out of range");
            for (int32_t b = node_first_edge_ids[v]; !flags[v] && b < node_first_edge_ids[v + 1]; ++b)
                flags[v] = edge_destination_node_ids[b] != u && values[b] != values[a];
        }
    }
    return flags;
}

struct Contracted {
    std::vector<int32_t> kept, node_first_edge_ids, edge_destination_node_ids, member_offsets, members;
    std::vector<double> weights;
};

// The same rules, in the same order of operations, as contract_chains_python in
// assembly.py: the two versions give the same edges and the same sums.
// node_mode_ids and edge_class_ids may be null: the graph then has no node modes, or no classes.
// kept_node_flags may be null. Otherwise it has one byte for each node, and a node with a byte other
// than 0 is never removed.
inline Contracted contract_chains(const int32_t* node_first_edge_ids, const int32_t* edge_destination_node_ids, const double* weights,
                                  const uint8_t* node_mode_ids, int64_t node_count, int64_t edge_count,
                                  double max_km_between_nodes, const uint8_t* edge_class_ids,
                                  const uint8_t* kept_node_flags = nullptr) {
    check_first_ids(node_first_edge_ids, node_count, edge_count);
    const int32_t n = static_cast<int32_t>(node_count);
    std::vector<int32_t> indegree(n, 0), first(n, -1), second(n, -1);
    for (int32_t u = 0; u < n; ++u) {
        for (int32_t a = node_first_edge_ids[u]; a < node_first_edge_ids[u + 1]; ++a) {
            const int32_t v = edge_destination_node_ids[a];
            if (v < 0 || v >= n || v == u || (a > node_first_edge_ids[u] && v <= edge_destination_node_ids[a - 1]))
                throw std::out_of_range("rows must rise within the nodes, without loops");
            if (indegree[v] == 0) first[v] = u;
            else if (indegree[v] == 1) second[v] = u;
            ++indegree[v];
        }
    }
    auto degree = [&](int32_t v) { return node_first_edge_ids[v + 1] - node_first_edge_ids[v]; };
    auto edge = [&](int32_t u, int32_t v) {  // the index of edge u -> v
        return static_cast<int32_t>(std::lower_bound(edge_destination_node_ids + node_first_edge_ids[u],
                                                     edge_destination_node_ids + node_first_edge_ids[u + 1], v) -
                                    edge_destination_node_ids);
    };
    std::vector<char> chain(n), keep(n), seen(n, 0);
    for (int32_t v = 0; v < n; ++v) {
        const int32_t* out = edge_destination_node_ids + node_first_edge_ids[v];
        // Predecessors are seen in rising order, so first < second
        const bool two_way = degree(v) == 2 && indegree[v] == 2 && first[v] == out[0] && second[v] == out[1];
        const bool one_way = degree(v) == 1 && indegree[v] == 1 && first[v] != out[0];
        // All the edges that leave v or enter v have one class: two edges for a one-way node, four for a
        // two-way node. Called for a pass-through node only, which has these edges.
        auto has_one_class = [&]() {
            const uint8_t c = edge_class_ids[node_first_edge_ids[v]];
            return edge_class_ids[edge(first[v], v)] == c &&
                   (one_way || (edge_class_ids[node_first_edge_ids[v] + 1] == c && edge_class_ids[edge(second[v], v)] == c));
        };
        chain[v] = (two_way || one_way) &&
                   (!node_mode_ids || (node_mode_ids[out[0]] == node_mode_ids[v] &&
                                    node_mode_ids[two_way ? out[1] : first[v]] == node_mode_ids[v])) &&
                   (!edge_class_ids || has_one_class()) && !(kept_node_flags && kept_node_flags[v]);
        keep[v] = !chain[v];
    }
    for (auto* unused : {&indegree, &first, &second}) std::vector<int32_t>().swap(*unused);
    std::unordered_set<uint64_t> pairs;  // (origin, destination id) of the edges made by contraction
    auto exists = [&](int32_t u, int32_t v) {  // an input edge, or an edge made
        return pairs.count(static_cast<uint64_t>(u) << 32 | v) ||
               std::binary_search(edge_destination_node_ids + node_first_edge_ids[u],
                                  edge_destination_node_ids + node_first_edge_ids[u + 1], v);
    };
    // Each input edge is the member of one edge at most: reserved once, never copied as
    // they grow, and only the pages used are resident
    struct Edge { int32_t u, v; double km; int32_t first, count; };
    std::vector<Edge> edges;
    std::vector<int32_t> pool;  // the edges' members, each edge's in a run
    edges.reserve(edge_count), pool.reserve(edge_count);
    auto add = [&](int32_t u, int32_t v, double km, int64_t first) {
        edges.push_back({u, v, km, static_cast<int32_t>(first), static_cast<int32_t>(pool.size() - first)});
        pairs.insert(static_cast<uint64_t>(u) << 32 | v);
    };
    for (int32_t u = 0; u < n; ++u) {
        for (int32_t a = node_first_edge_ids[u]; a < node_first_edge_ids[u + 1]; ++a) {
            if (keep[u] && keep[edge_destination_node_ids[a]])
                pool.push_back(a),
                    edges.push_back({u, edge_destination_node_ids[a], weights[a], (int32_t)pool.size() - 1, 1});
        }
    }
    std::vector<int32_t> nodes, path;
    std::vector<std::pair<int32_t, int32_t>> pieces;
    auto contract = [&](int32_t s, int32_t a) {
        nodes.assign(1, s);
        path.assign(1, a);
        while (!keep[edge_destination_node_ids[path.back()]]) {  // walk to the next kept node
            const int32_t v = edge_destination_node_ids[path.back()];
            seen[v] = 1;
            nodes.push_back(v);
            path.push_back(node_first_edge_ids[v] +
                           (degree(v) == 2 && edge_destination_node_ids[node_first_edge_ids[v]] == nodes[nodes.size() - 2]));
        }
        nodes.push_back(edge_destination_node_ids[path.back()]);
        // Cut where the length from the canonical end reaches max_km_between_nodes
        const int32_t length = static_cast<int32_t>(path.size());
        double total = 0.0;
        pieces.clear();
        for (int32_t i = 1, start = 0; i <= length; ++i) {
            total += weights[path[i - 1]];
            if (total >= max_km_between_nodes || i == length) pieces.push_back({start, i}), start = i, total = 0.0;
        }
        std::reverse(pieces.begin(), pieces.end());
        const bool both = degree(nodes[1]) == 2;
        while (!pieces.empty()) {
            const auto [i, j] = pieces.back();
            pieces.pop_back();
            const int32_t b = nodes[i], e = nodes[j];
            if (j - i > 1 && (b == e || exists(b, e) || (both && exists(e, b)))) {
                pieces.push_back({i + (j - i) / 2, j});
                pieces.push_back({i, i + (j - i) / 2});
                continue;
            }
            keep[b] = keep[e] = 1;
            const int64_t forward = static_cast<int64_t>(pool.size());
            double km = 0;
            for (int32_t k = i; k < j; ++k) km += weights[path[k]], pool.push_back(path[k]);
            add(b, e, km, forward);
            if (both) {  // members in travel order, summed from the canonical end
                const int64_t backward = static_cast<int64_t>(pool.size());
                km = 0;
                for (int32_t k = i; k < j; ++k) km += weights[edge(nodes[k + 1], nodes[k])];
                for (int32_t k = j - 1; k >= i; --k) pool.push_back(edge(nodes[k + 1], nodes[k]));
                add(e, b, km, backward);
            }
        }
    };
    for (int32_t s = 0; s < n; ++s) {
        for (int32_t a = node_first_edge_ids[s]; a < node_first_edge_ids[s + 1]; ++a) {
            if (!chain[s] && chain[edge_destination_node_ids[a]] && !seen[edge_destination_node_ids[a]]) contract(s, a);
        }
    }
    for (int32_t v = 0; v < n; ++v) {  // isolated cycles
        if (chain[v] && !seen[v]) keep[v] = seen[v] = 1, contract(v, node_first_edge_ids[v]);
    }
    std::unordered_set<uint64_t>().swap(pairs);  // freed before the result is built
    std::vector<char>().swap(chain), std::vector<char>().swap(seen);
    Contracted result;
    std::vector<int32_t> position(n, -1);
    for (int32_t v = 0; v < n; ++v) {
        if (keep[v]) position[v] = static_cast<int32_t>(result.kept.size()), result.kept.push_back(v);
    }
    std::sort(edges.begin(), edges.end(), [](const Edge& x, const Edge& y) { return std::pair(x.u, x.v) < std::pair(y.u, y.v); });
    // The members first, then the pool is freed; then the edges' columns
    result.members.reserve(pool.size());
    result.member_offsets.reserve(edges.size() + 1);
    result.member_offsets.push_back(0);
    for (const Edge& x : edges) {
        result.members.insert(result.members.end(), pool.begin() + x.first, pool.begin() + x.first + x.count);
        result.member_offsets.push_back(static_cast<int32_t>(result.members.size()));
    }
    std::vector<int32_t>().swap(pool);
    // The edges are sorted by origin: each kept node counts its edges, and the sums
    // of the counts give the first edge of each node.
    result.node_first_edge_ids.assign(result.kept.size() + 1, 0);
    result.edge_destination_node_ids.reserve(edges.size()), result.weights.reserve(edges.size());
    for (const Edge& x : edges) {
        ++result.node_first_edge_ids[position[x.u] + 1];
        result.edge_destination_node_ids.push_back(position[x.v]);
        result.weights.push_back(x.km);
    }
    for (size_t i = 1; i < result.node_first_edge_ids.size(); ++i)
        result.node_first_edge_ids[i] += result.node_first_edge_ids[i - 1];
    return result;
}

struct Shapes {
    std::vector<int32_t> points, edge_first_shape_point_ids;
};

// Same formulas and order of operations as the Python twin, and no fused multiply-add
// (CMakeLists.txt), so that both keep the same points
inline Shapes simplify_shapes(const int32_t* points, int64_t point_count, const int32_t* edge_first_shape_point_ids,
                              const int32_t* endpoint_coords, int64_t shape_count, double tolerance_meters) {
    if (!(tolerance_meters >= 0)) throw std::invalid_argument("tolerance_meters must be >= 0");
    check_first_ids(edge_first_shape_point_ids, shape_count, point_count);
    constexpr double PI = 3.141592653589793;
    constexpr double METRES = 6371000.0 * PI / (180 * UNITS_PER_DEGREE);  // per 1e-7 degree of latitude
    const double tolerance2 = tolerance_meters * tolerance_meters;
    Shapes result;
    result.edge_first_shape_point_ids.push_back(0);
    std::vector<double> x, y;
    std::vector<char> keep;
    std::vector<std::pair<int64_t, int64_t>> stack;
    for (int64_t s = 0; s < shape_count; ++s) {
        const int32_t* end = endpoint_coords + 4 * s;
        // Point i of the polyline is at base + 2 * i.
        const int64_t base = 2 * (static_cast<int64_t>(edge_first_shape_point_ids[s]) - 1);
        const int64_t last = edge_first_shape_point_ids[s + 1] - edge_first_shape_point_ids[s] + 1;
        const double kx = METRES * std::cos(end[0] * PI / (180 * UNITS_PER_DEGREE));
        x.resize(last + 1);
        y.resize(last + 1);
        // Local metres from the edge's origin, longitudes across the antimeridian unwrapped
        auto place = [&](int64_t i, int32_t latitude, int32_t longitude) {
            int64_t dlon = static_cast<int64_t>(longitude) - end[1];
            if (dlon > 1800000000) dlon -= 3600000000;
            else if (dlon < -1800000000) dlon += 3600000000;
            x[i] = dlon * kx;
            y[i] = (static_cast<int64_t>(latitude) - end[0]) * METRES;
        };
        place(0, end[0], end[1]);
        for (int64_t i = 1; i < last; ++i) place(i, points[base + 2 * i], points[base + 2 * i + 1]);
        place(last, end[2], end[3]);
        keep.assign(last + 1, 0);
        stack.assign(1, {0, last});
        while (!stack.empty()) {
            const auto [a, b] = stack.back();
            stack.pop_back();
            const double dx = x[b] - x[a], dy = y[b] - y[a], length2 = dx * dx + dy * dy;
            int64_t farthest = -1;
            double worst = tolerance2;
            for (int64_t i = a + 1; i < b; ++i) {
                double px = x[i] - x[a], py = y[i] - y[a];
                if (length2 > 0) {
                    double t = (px * dx + py * dy) / length2;
                    t = t < 0 ? 0 : t > 1 ? 1 : t;
                    px = px - t * dx;
                    py = py - t * dy;
                }
                const double d2 = px * px + py * py;
                if (d2 > worst) farthest = i, worst = d2;
            }
            if (farthest >= 0) {
                keep[farthest] = 1;
                stack.push_back({a, farthest});
                stack.push_back({farthest, b});
            }
        }
        for (int64_t i = 1; i < last; ++i) {
            if (keep[i]) result.points.insert(result.points.end(), points + (base + 2 * i), points + (base + 2 * i + 2));
        }
        result.edge_first_shape_point_ids.push_back(static_cast<int32_t>(result.points.size() / 2));
    }
    return result;
}

}  // namespace assembly
