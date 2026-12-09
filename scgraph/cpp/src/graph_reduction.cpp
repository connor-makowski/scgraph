#include <algorithm>
#include <bit>
#include <cmath>
#include <cstring>
#include <memory>
#include <queue>
#include <stdexcept>
#include <tuple>
#include <utility>
#include "searches_in_chain.hpp"
#include "csr_graph.hpp"
#include "graph_reduction.hpp"
#include "graph_utils.hpp"
#include "tasks_on_threads.hpp"

// A first pass counts the weights of each of 16,384 ranges, which gives the range of the
// median. A second pass copies the weights of this range, and only these are sorted. The range
// of a weight is the first 14 bits of a number that grows with the weight.
std::pair<double, double> find_largest_and_median_finite_weight(std::span<const double> weights) {
    const auto get_range = [](double weight) {
        uint64_t bits;
        std::memcpy(&bits, &weight, sizeof(bits));
        return static_cast<size_t>(((bits >> 63) ? ~bits : bits | (uint64_t{1} << 63)) >> 50);
    };
    std::vector<uint32_t> range_counts(size_t{1} << 14, 0);
    size_t finite_count = 0;
    double largest_finite_weight = 0.0;
    for (const double weight : weights) {
        if (std::isfinite(weight)) {
            ++range_counts[get_range(weight)];
            ++finite_count;
            largest_finite_weight = std::max(largest_finite_weight, weight);
        }
    }
    if (finite_count == 0) {
        return {0.0, 0.0};
    }
    // The median is the weight at the index `median_index` in the weights of its range, from 0
    size_t median_index = finite_count / 2;
    size_t median_range = 0;
    while (median_index >= range_counts[median_range]) {
        median_index -= range_counts[median_range++];
    }
    std::vector<double> range_weights;
    range_weights.reserve(range_counts[median_range]);
    for (const double weight : weights) {
        if (std::isfinite(weight) && get_range(weight) == median_range) {
            range_weights.push_back(weight);
        }
    }
    std::nth_element(range_weights.begin(), range_weights.begin() + median_index, range_weights.end());
    return {largest_finite_weight, range_weights[median_index]};
}

void append_hidden_nodes(const ReducedGraphArrays& reduced_graph, int32_t edge_id, std::vector<int32_t>& node_ids) {
    const std::span<const int32_t> edge_destination_node_ids = reduced_graph.edge_destination_node_ids;
    const int32_t kept_node_id = edge_destination_node_ids[edge_id];
    for (int32_t hidden_node_id = reduced_graph.edge_nearest_hidden_node_ids[edge_id]; hidden_node_id != -1;
         hidden_node_id = reduced_graph.edge_nearest_hidden_node_ids[edge_id]) {
        node_ids.push_back(hidden_node_id);
        if (!reduced_graph.edge_next_expanded_edge_ids.empty()) {
            edge_id = reduced_graph.edge_next_expanded_edge_ids[edge_id];
        } else {
            // The edges of a row are sorted by their kept node
            const auto row_begin = edge_destination_node_ids.begin() + reduced_graph.node_first_edge_ids[hidden_node_id];
            const auto row_end = edge_destination_node_ids.begin() + reduced_graph.node_first_edge_ids[hidden_node_id + 1];
            edge_id = static_cast<int32_t>(std::lower_bound(row_begin, row_end, kept_node_id) -
                                           edge_destination_node_ids.begin());
        }
    }
}

namespace {

// ReducedGraphRecords holds the edges of one reduced graph while its searches run.
// graph_reduction.hpp defines the rows, the kept nodes and the hidden nodes of a reduced graph.
// A row gets its edges from several searches, so each search adds records, and
// sort_records_by_row() sorts them by row.
// A record is one edge, as a search finds it. It holds the node of its row, its nearest hidden
// node or -1, and its weight in each metric. The kept node of the edge is the kept node where
// the search starts. So the kept node is stored once for each search, with the first record of
// the search. With several metrics, a record also holds `next_expanded_edge_in_row_id`.
// This value is the id of the edge in its row: it says which edge of the row of the nearest
// hidden node is expanded next, starting at 0 for the first edge of a row. The id of the edge
// in the arrays of the edges is known only when every row has its size.
// A record is some words of 8 bytes: one word for the two node ids, one word for the id of the
// edge in its row with several metrics, then one word for each weight. A chunk is an array of a fixed count of
// records. The records are stored in chunks, so a record never moves when the records grow, and
// the second round of searches writes in the chunks of the first round.
// The size of a chunk depends on what the allocator of the system does with a freed array. It
// keeps a small array for the next call, and it gives a very large one back to the system. So
// a small graph gets chunks of 64 KB: its next build finds this memory ready, and a first
// write to new memory is what costs the most in a call on a small network. A large graph gets
// chunks of 64 MB: after the build, the process holds none of this memory.
// Example. With one metric, the search from node 1 in the example of graph_reduction.hpp writes
// the records (row 2, no hidden node, 0.5), (row 0, hidden node 2, 1), (row 3, no hidden node,
// 1) and (row 4, no hidden node, 2), 16 bytes each. It also writes one entry for the search:
// kept node 1, first record 0.
class ReducedGraphRecords {
    union Word {
        struct {
            int32_t first, second;
        } ids;
        double weight;
    };
    const size_t metric_count_;
    // The count of words before the weights of a record: 2 with next_expanded_edge_in_row_id, else 1
    const size_t id_word_count_;
    const size_t record_word_count_;
    // A chunk holds 2^chunk_shift_ records. The words of a chunk are not set when it is
    // allocated: a search writes each of them once.
    size_t chunk_shift_;
    std::vector<std::unique_ptr<Word[]>> chunks_;
    size_t record_count_ = 0;
    // Where the next record goes, and how many records its chunk can still take
    Word* next_record_ = nullptr;
    size_t free_record_count_ = 0;
    // The kept node and the first record of each search, in the order of the searches
    std::vector<int32_t> search_kept_node_ids_, search_first_record_ids_;

    void start_chunk() {
        const size_t chunk_id = record_count_ >> chunk_shift_;
        if (chunk_id == chunks_.size()) {
            chunks_.push_back(std::make_unique_for_overwrite<Word[]>(record_word_count_ << chunk_shift_));
        }
        next_record_ = chunks_[chunk_id].get();
        free_record_count_ = size_t{1} << chunk_shift_;
    }

    SCGRAPH_INLINE Word* record(size_t record_id) const {
        return chunks_[record_id >> chunk_shift_].get() +
               (record_id & ((size_t{1} << chunk_shift_) - 1)) * record_word_count_;
    }

public:
    // The count of records of each row
    std::vector<int32_t>& node_edge_counts;

    ReducedGraphRecords(size_t metric_count, bool with_next_expanded_edge_in_row_ids, size_t expected_record_count,
                        std::vector<int32_t>& node_edge_counts)
        : metric_count_(metric_count),
          id_word_count_(with_next_expanded_edge_in_row_ids ? 2 : 1),
          record_word_count_(id_word_count_ + metric_count),
          node_edge_counts(node_edge_counts) {
        const size_t record_byte_count = record_word_count_ * sizeof(Word);
        const bool is_large = expected_record_count * record_byte_count >= (size_t{32} << 20);
        const size_t chunk_byte_count = is_large ? size_t{64} << 20 : size_t{64} << 10;
        chunk_shift_ = std::bit_width(std::max<size_t>(chunk_byte_count / record_byte_count, 1)) - 1;
    }

    // Forgets the records of the round before, and keeps their chunks
    void start_round() {
        record_count_ = 0;
        free_record_count_ = 0;
        search_kept_node_ids_.clear();
        search_first_record_ids_.clear();
        std::fill(node_edge_counts.begin(), node_edge_counts.end(), 0);
    }

    // The records that follow are edges to `kept_node_id`
    void start_search(int32_t kept_node_id) {
        search_kept_node_ids_.push_back(kept_node_id);
        search_first_record_ids_.push_back(static_cast<int32_t>(record_count_));
    }

    // Adds a record. The caller counts the records of each row.
    SCGRAPH_INLINE void add(int32_t row_node_id, int32_t hidden_node_id, int32_t next_expanded_edge_in_row_id,
                            const double* weights) {
        if (free_record_count_ == 0) {
            start_chunk();
        }
        Word* words = next_record_;
        next_record_ += record_word_count_;
        --free_record_count_;
        ++record_count_;
        words[0].ids = {row_node_id, hidden_node_id};
        if (id_word_count_ == 2) {
            words[1].ids = {next_expanded_edge_in_row_id, 0};
        }
        for (size_t metric_id = 0; metric_id < metric_count_; ++metric_id) {
            words[id_word_count_ + metric_id].weight = weights[metric_id];
        }
    }

    // Gives the record of a graph with one metric another nearest hidden node and another weight
    void replace(size_t record_id, int32_t hidden_node_id, double weight) {
        Word* words = record(record_id);
        words[0].ids.second = hidden_node_id;
        words[1].weight = weight;
    }

    size_t size() const { return record_count_; }
    size_t search_count() const { return search_kept_node_ids_.size(); }
    int32_t search_kept_node_id(size_t search_id) const { return search_kept_node_ids_[search_id]; }
    // The record after the last record of a search
    size_t search_end_record_id(size_t search_id) const {
        return search_id + 1 < search_count() ? search_first_record_ids_[search_id + 1] : record_count_;
    }
    int32_t row_node_id(size_t record_id) const { return record(record_id)[0].ids.first; }
    int32_t hidden_node_id(size_t record_id) const { return record(record_id)[0].ids.second; }
    int32_t next_expanded_edge_in_row_id(size_t record_id) const { return record(record_id)[1].ids.first; }
    double weight(size_t record_id, size_t metric_id) const {
        return record(record_id)[id_word_count_ + metric_id].weight;
    }
};

// What the searches with one metric know of a node. For the current search: its best
// distance, the node before it on its route, and its record, or -1 before the search takes the
// node. The kept node of the search has no record: its value is -2, so that it counts as
// taken. These three values belong to the current search when last_search_id is the id of this
// search, so nothing is reset between two searches. For all the searches: the count of records
// of the row of the node. The values of a node are side by side: a search reads them together.
struct NodeSearchState {
    double best_distance;
    int32_t previous_node_id, record_id, last_search_id, edge_count;
};

// The arrays that the kernel allocates for one reduced graph
struct OwnedReducedGraph {
    std::vector<int32_t> node_first_edge_ids, edge_destination_node_ids, edge_nearest_hidden_node_ids,
        edge_next_expanded_edge_ids;
    std::vector<std::vector<double>> weights_of_metrics;
};

// The owner of a reduction that the kernel built
struct OwnedArrays {
    std::vector<uint8_t> node_is_reduced;
    std::vector<int32_t> node_chain_ids;
    OwnedReducedGraph reduced_graph, reduced_inverse_graph;
    // These arrays are empty when the reduction has routes to the boundary.
    std::vector<int32_t> index_of_the_first_reduced_node_of_each_chain, reduced_node_ids_of_all_chains;
    std::vector<int32_t> index_of_the_first_inbound_node_of_each_chain, inbound_node_ids_of_all_chains;
};

// Throws NegativeCycleException when the route of `node_id` in the current search goes through
// `improved_node_id`. The search calls it when the edge from `node_id` gives a smaller distance
// to a node that it has already taken: the route from the improved node to `node_id`, and this
// edge, are then a cycle, and the smaller distance says that its length is negative.
// Example: the edges 1 -> 2 of weight 1, 2 -> 3 of weight 1 and 3 -> 2 of weight -2, on the
// search from the kept node 1. The search takes node 2 at 1, then node 3 at 2. The edge from
// node 3 gives node 2 the distance 0. The route of node 3 is 1, 2, 3: it goes through node 2.
void check_route_has_no_negative_cycle(const NodeSearchState* nodes, int32_t node_id,
                                       int32_t improved_node_id, int32_t kept_node_id) {
    while (true) {
        if (node_id == improved_node_id) {
            throw NegativeCycleException("create_reduction() found a cycle of negative length at node " +
                                         std::to_string(improved_node_id));
        }
        if (node_id == kept_node_id) {
            return;
        }
        node_id = nodes[node_id].previous_node_id;
    }
}

// Runs one Dijkstra search from each kept node on `searched_edges`, in ascending node id, for
// a graph with one metric. A search goes through reduced nodes and stops at kept nodes. Each
// node that it reaches gets one record: an edge to the kept node of the search.
// A weight can be negative. A search can then take a node again, with a smaller distance. It
// replaces the record of the node, so a row still holds one edge to each kept node. Before it
// gives a smaller distance to a node that it has taken, the search checks that this does not
// close a cycle (check_route_has_no_negative_cycle). So the nodes before each node always form
// a route with no node twice, and no distance can decrease without end. This gives no limit
// to the time: with some negative weights, a search takes a node many times, as any Dijkstra
// search that takes nodes again. With weights that are not negative, a search takes a node
// once, and it never calls the check.
// Example, with the hours of the example of graph_reduction.hpp, on the edges reversed: the
// search from node 1 reaches node 2 at 0.5, node 3 at 1 and node 0 at 1 through node 2. It
// adds an edge to node 1 to the rows of nodes 2, 0, 3 and 4, in this order.
void search_from_kept_nodes_with_one_metric(const GraphEdgeArrays& searched_edges,
                                            std::span<const uint8_t> node_is_reduced,
                                            NodeSearchState* nodes, ReducedGraphRecords& records) {
    const int32_t node_count = static_cast<int32_t>(node_is_reduced.size());
    const int32_t* node_first_edge_ids = searched_edges.node_first_edge_ids.data();
    const int32_t* edge_destination_node_ids = searched_edges.edge_destination_node_ids.data();
    const double* weights = searched_edges.weights_of_metrics[0].data();
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        nodes[node_id].last_search_id = -1;
        nodes[node_id].edge_count = 0;
    }
    using QueueItem = std::pair<double, int32_t>;
    std::priority_queue<QueueItem, std::vector<QueueItem>, std::greater<QueueItem>> queue;

    for (int32_t kept_node_id = 0; kept_node_id < node_count; ++kept_node_id) {
        if (node_is_reduced[kept_node_id]) {
            continue;
        }
        records.start_search(kept_node_id);
        nodes[kept_node_id].last_search_id = kept_node_id;
        nodes[kept_node_id].best_distance = 0.0;
        nodes[kept_node_id].record_id = -2;
        queue.push({0.0, kept_node_id});

        while (!queue.empty()) {
            auto [distance, node_id] = queue.top();
            queue.pop();
            NodeSearchState& node = nodes[node_id];
            if (distance > node.best_distance) {
                continue;
            }
            if (node_id != kept_node_id) {
                // The node before node_id on its route is a hidden node, or the kept node of the search
                const int32_t hidden_node_id = node.previous_node_id != kept_node_id ? node.previous_node_id : -1;
                if (node.record_id == -1) {
                    node.record_id = static_cast<int32_t>(records.size());
                    ++node.edge_count;
                    records.add(node_id, hidden_node_id, -1, &distance);
                } else {
                    records.replace(node.record_id, hidden_node_id, distance);
                }
                if (!node_is_reduced[node_id]) {
                    continue;
                }
            }
            for (int32_t edge_id = node_first_edge_ids[node_id]; edge_id < node_first_edge_ids[node_id + 1]; ++edge_id) {
                NodeSearchState& next_node = nodes[edge_destination_node_ids[edge_id]];
                const double next_distance = distance + weights[edge_id];
                if (next_node.last_search_id != kept_node_id || next_distance < next_node.best_distance) {
                    if (next_node.last_search_id != kept_node_id) {
                        next_node.last_search_id = kept_node_id;
                        next_node.record_id = -1;
                    } else if (next_node.record_id != -1) [[unlikely]] {
                        check_route_has_no_negative_cycle(nodes, node_id, edge_destination_node_ids[edge_id],
                                                          kept_node_id);
                    }
                    next_node.best_distance = next_distance;
                    next_node.previous_node_id = node_id;
                    queue.push({next_distance, edge_destination_node_ids[edge_id]});
                }
            }
        }
    }
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        records.node_edge_counts[node_id] = nodes[node_id].edge_count;
    }
}

// SearchWithLabels runs the searches of search_from_kept_nodes_with_one_metric for two metrics
// or more. A search keeps, for each node, every label that no other label of the node
// dominates. Of several labels with the same weights, it keeps one (graph_reduction.hpp, HOW A
// RUN GOES). A search writes its records when the caller gives `records`. Without `records`,
// it adds one contracted edge for each permanent label at a kept node whose route passes a
// reduced node (A REDUCTION WITHOUT ROUTES TO THE BOUNDARY).
class SearchWithLabels {
    const GraphEdgeArrays& searched_edges_;
    std::span<const uint8_t> node_is_reduced_;
    ReducedGraphRecords* records_;
    std::vector<ContractedEdge>* contracted_edges_;
    // contracted_edge_weights_ holds the weights of each contracted edge, one for each metric,
    // in the order of contracted_edges_.
    std::vector<double>* contracted_edge_weights_;
    const size_t metric_count_;

    // The labels of the current search, by label id: the node, the label before it on the
    // route (-1 for the label of the kept node), its weights (one for each metric), and the
    // id of its edge in the row of its node once it is permanent.
    std::vector<int32_t> label_node_ids_, label_predecessor_ids_, label_edge_in_row_ids_;
    std::vector<double> label_weights_;
    // The permanent labels of a node form a list: node_last_label_ids_[node_id] is the last
    // one, when last_search_ids_[node_id] is the id of the current search, and
    // label_previous_label_ids_[label_id] is the permanent label of the same node before it.
    std::vector<int32_t> last_search_ids_, node_last_label_ids_, label_previous_label_ids_;
    // The queue holds label ids. Its first weight is beside the id: most comparisons end there.
    struct QueueItem {
        double first_weight;
        int32_t node_id, label_id;
    };
    std::vector<QueueItem> queue_;
    std::vector<double> next_weights_;

    // Whether the label `a` is taken after the label `b`: the weights, metric after metric,
    // then the node id, then the label id
    bool is_taken_after(const QueueItem& a, const QueueItem& b) const {
        if (a.first_weight != b.first_weight) {
            return a.first_weight > b.first_weight;
        }
        const double* a_weights = &label_weights_[a.label_id * metric_count_];
        const double* b_weights = &label_weights_[b.label_id * metric_count_];
        for (size_t metric_id = 1; metric_id < metric_count_; ++metric_id) {
            if (a_weights[metric_id] != b_weights[metric_id]) {
                return a_weights[metric_id] > b_weights[metric_id];
            }
        }
        return a.node_id != b.node_id ? a.node_id > b.node_id : a.label_id > b.label_id;
    }

    // Whether a permanent label of the node dominates `weights`, or has these weights. The
    // permanent labels were taken before, so their first weight is not above weights[0], and
    // the first metric needs no test.
    bool is_dominated(int32_t search_id, int32_t node_id, const double* weights) const {
        if (last_search_ids_[node_id] != search_id) {
            return false;
        }
        for (int32_t label_id = node_last_label_ids_[node_id]; label_id != -1;
             label_id = label_previous_label_ids_[label_id]) {
            const double* label_weights = &label_weights_[label_id * metric_count_];
            size_t metric_id = 1;
            while (metric_id < metric_count_ && label_weights[metric_id] <= weights[metric_id]) {
                ++metric_id;
            }
            if (metric_id == metric_count_) {
                return true;
            }
        }
        return false;
    }

    void add_label(int32_t node_id, int32_t predecessor_id, const double* weights) {
        const int32_t label_id = static_cast<int32_t>(label_node_ids_.size());
        label_node_ids_.push_back(node_id);
        label_predecessor_ids_.push_back(predecessor_id);
        label_edge_in_row_ids_.push_back(-1);
        label_previous_label_ids_.push_back(-1);
        label_weights_.insert(label_weights_.end(), weights, weights + metric_count_);
        queue_.push_back({weights[0], node_id, label_id});
        std::push_heap(queue_.begin(), queue_.end(),
                       [this](const QueueItem& a, const QueueItem& b) { return is_taken_after(a, b); });
    }

    // add_contracted_edge adds the contracted edge of the permanent label `label_id`. Label 0 is
    // the label of the kept node of the search. So the label whose predecessor is label 0 is
    // at the first hidden node of the route.
    void add_contracted_edge(int32_t kept_node_id, int32_t label_id) {
        int32_t first_hidden_label_id = label_id;
        while (label_predecessor_ids_[first_hidden_label_id] != 0) {
            first_hidden_label_id = label_predecessor_ids_[first_hidden_label_id];
        }
        const double* weights = &label_weights_[label_id * metric_count_];
        contracted_edges_->push_back({kept_node_id, label_node_ids_[label_id], label_node_ids_[first_hidden_label_id],
                                      label_node_ids_[label_predecessor_ids_[label_id]], weights[0]});
        contracted_edge_weights_->insert(contracted_edge_weights_->end(), weights, weights + metric_count_);
    }

public:
    void search_from(int32_t kept_node_id) {
        if (records_ != nullptr) {
            records_->start_search(kept_node_id);
        }
        label_node_ids_.clear();
        label_predecessor_ids_.clear();
        label_edge_in_row_ids_.clear();
        label_previous_label_ids_.clear();
        label_weights_.clear();
        std::fill(next_weights_.begin(), next_weights_.end(), 0.0);
        add_label(kept_node_id, -1, next_weights_.data());

        while (!queue_.empty()) {
            std::pop_heap(queue_.begin(), queue_.end(),
                          [this](const QueueItem& a, const QueueItem& b) { return is_taken_after(a, b); });
            const int32_t label_id = queue_.back().label_id;
            const int32_t node_id = queue_.back().node_id;
            queue_.pop_back();
            if (is_dominated(kept_node_id, node_id, &label_weights_[label_id * metric_count_])) {
                continue;
            }
            // The label becomes permanent
            if (last_search_ids_[node_id] != kept_node_id) {
                last_search_ids_[node_id] = kept_node_id;
                node_last_label_ids_[node_id] = -1;
            }
            label_previous_label_ids_[label_id] = node_last_label_ids_[node_id];
            node_last_label_ids_[node_id] = label_id;
            if (label_id != 0) {
                // The label before this one is at a hidden node, or it is the label of the kept node
                const int32_t predecessor_id = label_predecessor_ids_[label_id];
                const bool has_hidden_node = predecessor_id != 0;
                if (records_ != nullptr) {
                    label_edge_in_row_ids_[label_id] = records_->node_edge_counts[node_id]++;
                    records_->add(node_id, has_hidden_node ? label_node_ids_[predecessor_id] : -1,
                                  has_hidden_node ? label_edge_in_row_ids_[predecessor_id] : -1,
                                  &label_weights_[label_id * metric_count_]);
                } else if (!node_is_reduced_[node_id] && has_hidden_node) {
                    // A label without a hidden node is an edge of the graph between two kept
                    // nodes, not a contracted edge.
                    add_contracted_edge(kept_node_id, label_id);
                }
                if (!node_is_reduced_[node_id]) {
                    continue;
                }
            }
            for (int32_t edge_id = searched_edges_.node_first_edge_ids[node_id];
                 edge_id < searched_edges_.node_first_edge_ids[node_id + 1]; ++edge_id) {
                const int32_t next_node_id = searched_edges_.edge_destination_node_ids[edge_id];
                // add_label() can move label_weights_, so the weights are read by label id here
                for (size_t metric_id = 0; metric_id < metric_count_; ++metric_id) {
                    next_weights_[metric_id] = label_weights_[label_id * metric_count_ + metric_id] +
                                               searched_edges_.weights_of_metrics[metric_id][edge_id];
                }
                if (!is_dominated(kept_node_id, next_node_id, next_weights_.data())) {
                    add_label(next_node_id, label_id, next_weights_.data());
                }
            }
        }
    }

    SearchWithLabels(const GraphEdgeArrays& searched_edges, std::span<const uint8_t> node_is_reduced,
                     ReducedGraphRecords* records, std::vector<ContractedEdge>* contracted_edges = nullptr,
                     std::vector<double>* contracted_edge_weights = nullptr)
        : searched_edges_(searched_edges),
          node_is_reduced_(node_is_reduced),
          records_(records),
          contracted_edges_(contracted_edges),
          contracted_edge_weights_(contracted_edge_weights),
          metric_count_(searched_edges.weights_of_metrics.size()),
          last_search_ids_(node_is_reduced.size(), -1),
          node_last_label_ids_(node_is_reduced.size(), -1),
          next_weights_(metric_count_) {}

    void search_from_kept_nodes() {
        const int32_t node_count = static_cast<int32_t>(node_is_reduced_.size());
        for (int32_t kept_node_id = 0; kept_node_id < node_count; ++kept_node_id) {
            if (!node_is_reduced_[kept_node_id]) {
                search_from(kept_node_id);
            }
        }
    }
};

// Builds one reduced graph from the records of its searches. `with_next_expanded_edge_ids`
// says whether the graph gets the array edge_next_expanded_edge_ids.
// The records are sorted by the node of their row with a counting sort, which keeps the order
// of the records of one row.
// Example: the records of the rows of nodes 2, 0, 3, 4, 0 become the row of node 0 with its
// two edges in the order of their records, then the rows of nodes 2, 3 and 4.
void sort_records_by_row(const ReducedGraphRecords& records, size_t metric_count, bool with_next_expanded_edge_ids,
                         OwnedReducedGraph& reduced_graph) {
    const size_t node_count = records.node_edge_counts.size();
    const size_t edge_count = records.size();
    if (edge_count > INT32_MAX) {
        throw std::length_error("a graph holds at most 2^31 - 1 edges");
    }
    std::vector<int32_t>& node_first_edge_ids = reduced_graph.node_first_edge_ids;
    node_first_edge_ids.assign(node_count + 1, 0);
    for (size_t node_id = 0; node_id < node_count; ++node_id) {
        node_first_edge_ids[node_id + 1] = node_first_edge_ids[node_id] + records.node_edge_counts[node_id];
    }
    reduced_graph.edge_destination_node_ids.resize(edge_count);
    reduced_graph.edge_nearest_hidden_node_ids.resize(edge_count);
    if (with_next_expanded_edge_ids) {
        reduced_graph.edge_next_expanded_edge_ids.resize(edge_count);
    }
    reduced_graph.weights_of_metrics.resize(metric_count);
    std::vector<double*> weights_of_metrics;
    for (std::vector<double>& weights : reduced_graph.weights_of_metrics) {
        weights.resize(edge_count);
        weights_of_metrics.push_back(weights.data());
    }
    int32_t* edge_destination_node_ids = reduced_graph.edge_destination_node_ids.data();
    int32_t* edge_nearest_hidden_node_ids = reduced_graph.edge_nearest_hidden_node_ids.data();
    int32_t* edge_next_expanded_edge_ids = reduced_graph.edge_next_expanded_edge_ids.data();
    // The edge id that the next record of each node gets
    int32_t* next_edge_ids = records.node_edge_counts.data();
    std::copy(node_first_edge_ids.begin(), node_first_edge_ids.end() - 1, next_edge_ids);
    size_t record_id = 0;
    for (size_t search_id = 0; search_id < records.search_count(); ++search_id) {
        const int32_t kept_node_id = records.search_kept_node_id(search_id);
        for (const size_t end = records.search_end_record_id(search_id); record_id < end; ++record_id) {
            const int32_t edge_id = next_edge_ids[records.row_node_id(record_id)]++;
            const int32_t hidden_node_id = records.hidden_node_id(record_id);
            edge_destination_node_ids[edge_id] = kept_node_id;
            edge_nearest_hidden_node_ids[edge_id] = hidden_node_id;
            if (with_next_expanded_edge_ids) {
                edge_next_expanded_edge_ids[edge_id] =
                    hidden_node_id == -1 ? -1
                                         : node_first_edge_ids[hidden_node_id] +
                                               records.next_expanded_edge_in_row_id(record_id);
            }
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                weights_of_metrics[metric_id][edge_id] = records.weight(record_id, metric_id);
            }
        }
    }
}

// This function numbers the chains: the groups of reduced nodes joined by edges, in any
// direction. It returns their count.
int32_t number_chains(const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges,
                      std::span<const uint8_t> node_is_reduced, std::vector<int32_t>& node_chain_ids) {
    const int32_t node_count = static_cast<int32_t>(node_is_reduced.size());
    node_chain_ids.assign(node_count, -1);
    int32_t chain_count = 0;
    std::vector<int32_t> open_node_ids;
    for (int32_t first_node_id = 0; first_node_id < node_count; ++first_node_id) {
        if (!node_is_reduced[first_node_id] || node_chain_ids[first_node_id] != -1) {
            continue;
        }
        node_chain_ids[first_node_id] = chain_count;
        open_node_ids.push_back(first_node_id);
        while (!open_node_ids.empty()) {
            const int32_t node_id = open_node_ids.back();
            open_node_ids.pop_back();
            for (const GraphEdgeArrays* searched_edges : {&edges, &inverse_edges}) {
                for (int32_t edge_id = searched_edges->node_first_edge_ids[node_id];
                     edge_id < searched_edges->node_first_edge_ids[node_id + 1]; ++edge_id) {
                    const int32_t next_node_id = searched_edges->edge_destination_node_ids[edge_id];
                    if (node_is_reduced[next_node_id] && node_chain_ids[next_node_id] == -1) {
                        node_chain_ids[next_node_id] = chain_count;
                        open_node_ids.push_back(next_node_id);
                    }
                }
            }
        }
        ++chain_count;
    }
    return chain_count;
}

ReducedGraphArrays view_reduced_graph(const OwnedReducedGraph& reduced_graph) {
    ReducedGraphArrays arrays{reduced_graph.node_first_edge_ids, reduced_graph.edge_destination_node_ids,
                              reduced_graph.edge_nearest_hidden_node_ids, reduced_graph.edge_next_expanded_edge_ids, {}};
    for (const std::vector<double>& weights : reduced_graph.weights_of_metrics) {
        arrays.weights_of_metrics.emplace_back(weights);
    }
    return arrays;
}

// InverseEdges holds the edges of `edges` reversed, by destination, in the order of their edge
// ids. add_weights gives them the weights of every metric. A reduction of several metrics
// without routes to the boundary reads no inverse weight, so it never calls add_weights.
struct InverseEdges {
    ReversedEdges reversed;
    std::vector<std::vector<double>> weights_of_metrics;

    explicit InverseEdges(const GraphEdgeArrays& edges)
        : reversed(reverse_edges(edges.node_first_edge_ids, edges.edge_destination_node_ids)) {}

    void add_weights(const GraphEdgeArrays& edges) {
        for (const std::span<const double>& weights : edges.weights_of_metrics) {
            std::vector<double>& inverse_weights = weights_of_metrics.emplace_back(reversed.edge_ids.size());
            for (size_t reversed_id = 0; reversed_id < inverse_weights.size(); ++reversed_id) {
                inverse_weights[reversed_id] = weights[reversed.edge_ids[reversed_id]];
            }
        }
        reversed.edge_ids = {};
    }
};

// This function lists the reduced nodes and the inbound nodes of each chain, in ascending node id.
// `index_of_each_node_in_the_reduced_node_ids_of_its_chain` gets the index of each reduced node in
// the list of the reduced nodes of its chain (searches_in_chain.hpp).
void list_reduced_nodes_and_inbound_nodes_of_each_chain(
    const GraphEdgeArrays& inverse_edges, std::span<const uint8_t> node_is_reduced, int32_t chain_count,
    OwnedArrays& arrays, std::vector<int32_t>& index_of_each_node_in_the_reduced_node_ids_of_its_chain) {
    const int32_t node_count = static_cast<int32_t>(node_is_reduced.size());
    const std::vector<int32_t>& node_chain_ids = arrays.node_chain_ids;
    // The reduced nodes of all chains, chain after chain.
    std::vector<int32_t>& reduced_node_ids = arrays.reduced_node_ids_of_all_chains;
    std::vector<int32_t>& inbound_node_ids = arrays.inbound_node_ids_of_all_chains;
    // first_reduced_index[c] is the index in reduced_node_ids of the first reduced node of chain c.
    std::vector<int32_t>& first_reduced_index = arrays.index_of_the_first_reduced_node_of_each_chain;
    // The same for inbound_node_ids.
    std::vector<int32_t>& first_inbound_index = arrays.index_of_the_first_inbound_node_of_each_chain;
    first_reduced_index.assign(chain_count + 1, 0);
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        if (node_is_reduced[node_id]) {
            ++first_reduced_index[node_chain_ids[node_id] + 1];
        }
    }
    for (int32_t chain_id = 0; chain_id < chain_count; ++chain_id) {
        first_reduced_index[chain_id + 1] += first_reduced_index[chain_id];
    }
    reduced_node_ids.resize(first_reduced_index[chain_count]);
    index_of_each_node_in_the_reduced_node_ids_of_its_chain.assign(node_count, -1);
    // reduced_count[c] counts the reduced nodes of chain c listed so far.
    std::vector<int32_t> reduced_count(chain_count, 0);
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        if (node_is_reduced[node_id]) {
            const int32_t chain_id = node_chain_ids[node_id];
            index_of_each_node_in_the_reduced_node_ids_of_its_chain[node_id] = reduced_count[chain_id]++;
            reduced_node_ids[first_reduced_index[chain_id] +
                             index_of_each_node_in_the_reduced_node_ids_of_its_chain[node_id]] = node_id;
        }
    }
    // The inbound nodes of a chain are the kept nodes with an edge into one of its reduced nodes.
    first_inbound_index.assign(1, 0);
    // last_chain_id[v] is the last chain that listed the kept node v as an inbound node, -1 before
    // any.
    std::vector<int32_t> last_chain_id(node_count, -1);
    for (int32_t chain_id = 0; chain_id < chain_count; ++chain_id) {
        // The index of a reduced node in the list of the reduced nodes of its chain.
        for (int32_t index = 0; index < reduced_count[chain_id]; ++index) {
            const int32_t reduced_node_id = reduced_node_ids[first_reduced_index[chain_id] + index];
            for (int32_t edge_id = inverse_edges.node_first_edge_ids[reduced_node_id];
                 edge_id < inverse_edges.node_first_edge_ids[reduced_node_id + 1]; ++edge_id) {
                const int32_t origin_node_id = inverse_edges.edge_destination_node_ids[edge_id];
                if (!node_is_reduced[origin_node_id] && last_chain_id[origin_node_id] != chain_id) {
                    last_chain_id[origin_node_id] = chain_id;
                    inbound_node_ids.push_back(origin_node_id);
                }
            }
        }
        std::sort(inbound_node_ids.begin() + first_inbound_index.back(), inbound_node_ids.end());
        first_inbound_index.push_back(static_cast<int32_t>(inbound_node_ids.size()));
    }
}

// EdgeBetweenKeptNodes holds an edge between two kept nodes, before the rows of the two reduced
// graphs are written. The kept node whose row holds the edge is its origin. `weight` is its
// weight in the first metric. With several metrics, all its weights are at
// weights_id * metric_count in the array weights_of_edges_between_kept_nodes.
struct EdgeBetweenKeptNodes {
    int32_t destination_node_id, first_hidden_node_id, last_hidden_node_id, weights_id;
    double weight;
};

// This function writes the edges between kept nodes into the two reduced graphs. It reads the
// contracted edges of every thread, and the edges of the graph between two kept nodes.
// Of the edges between the same two nodes, each edge that no other edge dominates stays. Of two
// edges with the same weights, an edge of the graph stays, or else the contracted edge with the
// lowest first hidden node. So the rows do not depend on which thread searched which chain.
// The second reduced graph holds the edges of the first one by their destination, so the two
// are exactly the reverse of each other.
void write_edges_between_kept_nodes(
    const GraphEdgeArrays& edges, std::span<const uint8_t> node_is_reduced,
    const std::vector<std::vector<ContractedEdge>>& contracted_edges_of_each_thread,
    const std::vector<std::vector<double>>& weights_of_contracted_edges_of_each_thread, OwnedArrays& arrays) {
    const int32_t node_count = static_cast<int32_t>(node_is_reduced.size());
    const size_t metric_count = edges.weights_of_metrics.size();
    const std::span<const double> weights = edges.weights_of_metrics[0];
    // should_copy_edge is true for an edge of the graph between two different kept nodes. An edge
    // of infinite weight is closed, and no search follows it. With one metric, the row drops a
    // closed edge. With several metrics, an edge of infinite weight in the first metric can have
    // a finite weight in another metric. So the row keeps it. A reduction that stores its routes
    // to the boundary keeps it too. The row drops an edge from a node to itself, because no
    // search follows it.
    const auto should_copy_edge = [&](int32_t node_id, int32_t edge_id) {
        const int32_t destination_node_id = edges.edge_destination_node_ids[edge_id];
        return !node_is_reduced[destination_node_id] && destination_node_id != node_id &&
               (metric_count > 1 || weights[edge_id] != std::numeric_limits<double>::infinity());
    };
    // first_edge_between_kept_nodes_ids[v] is the id in edges_between_kept_nodes of the first
    // edge of node v. first_edge_between_kept_nodes_ids[v + 1] ends them.
    std::vector<int32_t> first_edge_between_kept_nodes_ids(node_count + 1, 0);
    for (const std::vector<ContractedEdge>& contracted_edges : contracted_edges_of_each_thread) {
        for (const ContractedEdge& edge : contracted_edges) {
            ++first_edge_between_kept_nodes_ids[edge.origin_node_id + 1];
        }
    }
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        if (!node_is_reduced[node_id]) {
            for (int32_t edge_id = edges.node_first_edge_ids[node_id]; edge_id < edges.node_first_edge_ids[node_id + 1];
                 ++edge_id) {
                first_edge_between_kept_nodes_ids[node_id + 1] += should_copy_edge(node_id, edge_id);
            }
        }
        first_edge_between_kept_nodes_ids[node_id + 1] += first_edge_between_kept_nodes_ids[node_id];
    }
    std::vector<EdgeBetweenKeptNodes> edges_between_kept_nodes(first_edge_between_kept_nodes_ids[node_count]);
    std::vector<double> weights_of_edges_between_kept_nodes(
        metric_count > 1 ? first_edge_between_kept_nodes_ids[node_count] * metric_count : 0);
    // next_edge_between_kept_nodes_ids[v] is the id in edges_between_kept_nodes where the next
    // edge of node v goes.
    std::vector<int32_t> next_edge_between_kept_nodes_ids(first_edge_between_kept_nodes_ids.begin(),
                                                          first_edge_between_kept_nodes_ids.end() - 1);
    // add_edge adds an edge from the kept node `node_id`. get_weight(m) returns its weight in
    // the metric m.
    const auto add_edge = [&](int32_t node_id, int32_t destination_node_id, int32_t first_hidden_node_id,
                              int32_t last_hidden_node_id, const auto& get_weight) {
        const int32_t weights_id = next_edge_between_kept_nodes_ids[node_id]++;
        edges_between_kept_nodes[weights_id] = {destination_node_id, first_hidden_node_id, last_hidden_node_id,
                                                weights_id, get_weight(0)};
        for (size_t metric_id = 0; metric_count > 1 && metric_id < metric_count; ++metric_id) {
            weights_of_edges_between_kept_nodes[weights_id * metric_count + metric_id] = get_weight(metric_id);
        }
    };
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        if (!node_is_reduced[node_id]) {
            for (int32_t edge_id = edges.node_first_edge_ids[node_id]; edge_id < edges.node_first_edge_ids[node_id + 1];
                 ++edge_id) {
                if (should_copy_edge(node_id, edge_id)) {
                    add_edge(node_id, edges.edge_destination_node_ids[edge_id], -1, -1,
                             [&](size_t metric_id) { return edges.weights_of_metrics[metric_id][edge_id]; });
                }
            }
        }
    }
    for (size_t thread_id = 0; thread_id < contracted_edges_of_each_thread.size(); ++thread_id) {
        for (size_t edge_id = 0; edge_id < contracted_edges_of_each_thread[thread_id].size(); ++edge_id) {
            const ContractedEdge& edge = contracted_edges_of_each_thread[thread_id][edge_id];
            add_edge(edge.origin_node_id, edge.destination_node_id, edge.first_hidden_node_id, edge.last_hidden_node_id,
                     [&](size_t metric_id) {
                         return metric_count > 1
                                    ? weights_of_contracted_edges_of_each_thread[thread_id][edge_id * metric_count + metric_id]
                                    : edge.weight;
                     });
        }
    }
    const auto get_weights = [&](const EdgeBetweenKeptNodes& edge) {
        return &weights_of_edges_between_kept_nodes[edge.weights_id * metric_count];
    };

    OwnedReducedGraph& graph = arrays.reduced_graph;
    OwnedReducedGraph& inverse_graph = arrays.reduced_inverse_graph;
    graph.node_first_edge_ids.assign(node_count + 1, 0);
    inverse_graph.node_first_edge_ids.assign(node_count + 1, 0);
    graph.weights_of_metrics.resize(metric_count);
    // This array holds the last hidden node of each edge of the first reduced graph, for the
    // second one.
    std::vector<int32_t> edge_last_hidden_node_ids;
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        EdgeBetweenKeptNodes* const row_begin =
            edges_between_kept_nodes.data() + first_edge_between_kept_nodes_ids[node_id];
        EdgeBetweenKeptNodes* const row_end =
            edges_between_kept_nodes.data() + first_edge_between_kept_nodes_ids[node_id + 1];
        // The sort orders a row by the kept node, then by the weights, metric after metric, then
        // by the first hidden node. An edge of the graph has the first hidden node -1.
        std::sort(row_begin, row_end, [&](const EdgeBetweenKeptNodes& a, const EdgeBetweenKeptNodes& b) {
            if (a.destination_node_id != b.destination_node_id || a.weight != b.weight || metric_count == 1) {
                return std::tie(a.destination_node_id, a.weight, a.first_hidden_node_id) <
                       std::tie(b.destination_node_id, b.weight, b.first_hidden_node_id);
            }
            const auto [a_weight, b_weight] =
                std::mismatch(get_weights(a) + 1, get_weights(a) + metric_count, get_weights(b) + 1);
            return a_weight != get_weights(a) + metric_count ? *a_weight < *b_weight
                                                              : a.first_hidden_node_id < b.first_hidden_node_id;
        });
        // first_edge_id_to_the_kept_node is the first edge of the row to the kept node of the
        // current edge.
        size_t first_edge_id_to_the_kept_node = 0;
        for (const EdgeBetweenKeptNodes* edge = row_begin; edge < row_end; ++edge) {
            if (edge == row_begin || edge->destination_node_id != (edge - 1)->destination_node_id) {
                first_edge_id_to_the_kept_node = graph.edge_destination_node_ids.size();
            }
            // An edge written before to the same kept node has a first weight not above this one.
            // When its other weights are not above either, it dominates this edge or has its
            // weights, and the row drops this edge. With one metric, a row keeps one edge to
            // each kept node.
            bool is_dominated = false;
            for (size_t edge_id = first_edge_id_to_the_kept_node;
                 !is_dominated && edge_id < graph.edge_destination_node_ids.size(); ++edge_id) {
                size_t metric_id = 1;
                while (metric_id < metric_count &&
                       graph.weights_of_metrics[metric_id][edge_id] <= get_weights(*edge)[metric_id]) {
                    ++metric_id;
                }
                is_dominated = metric_id == metric_count;
            }
            if (is_dominated) {
                continue;
            }
            graph.edge_destination_node_ids.push_back(edge->destination_node_id);
            graph.edge_nearest_hidden_node_ids.push_back(edge->first_hidden_node_id);
            graph.weights_of_metrics[0].push_back(edge->weight);
            for (size_t metric_id = 1; metric_id < metric_count; ++metric_id) {
                graph.weights_of_metrics[metric_id].push_back(get_weights(*edge)[metric_id]);
            }
            edge_last_hidden_node_ids.push_back(edge->last_hidden_node_id);
            ++inverse_graph.node_first_edge_ids[edge->destination_node_id + 1];
        }
        graph.node_first_edge_ids[node_id + 1] = static_cast<int32_t>(graph.edge_destination_node_ids.size());
    }
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        inverse_graph.node_first_edge_ids[node_id + 1] += inverse_graph.node_first_edge_ids[node_id];
    }
    const size_t edge_count = graph.edge_destination_node_ids.size();
    inverse_graph.edge_destination_node_ids.resize(edge_count);
    inverse_graph.edge_nearest_hidden_node_ids.resize(edge_count);
    inverse_graph.weights_of_metrics.assign(metric_count, std::vector<double>(edge_count));
    // next_inverse_edge_id[v] is the id of the next edge of node v in the second reduced graph.
    std::vector<int32_t> next_inverse_edge_id(inverse_graph.node_first_edge_ids.begin(),
                                              inverse_graph.node_first_edge_ids.end() - 1);
    // The rows are read in ascending node id, so a row of the second graph is in ascending id
    // of its kept nodes too
    for (int32_t node_id = 0; node_id < node_count; ++node_id) {
        for (int32_t edge_id = graph.node_first_edge_ids[node_id]; edge_id < graph.node_first_edge_ids[node_id + 1];
             ++edge_id) {
            const int32_t inverse_edge_id = next_inverse_edge_id[graph.edge_destination_node_ids[edge_id]]++;
            inverse_graph.edge_destination_node_ids[inverse_edge_id] = node_id;
            inverse_graph.edge_nearest_hidden_node_ids[inverse_edge_id] = edge_last_hidden_node_ids[edge_id];
            for (size_t metric_id = 0; metric_id < metric_count; ++metric_id) {
                inverse_graph.weights_of_metrics[metric_id][inverse_edge_id] = graph.weights_of_metrics[metric_id][edge_id];
            }
        }
    }
}

// find_contracted_edges_with_several_metrics finds the contracted edges of a reduction of
// several metrics without routes to the boundary. One search with labels runs from each kept
// node, and follows the edges forwards. Each search is one task of the threads. A search adds a
// contracted edge for each route to a kept node that no other route from its kept node
// dominates. Of several such routes with the same weights, it adds one. The edges that start at
// one kept node come from one search, so the result does not depend on the count of threads.
// Each thread holds one SearchWithLabels, with two arrays of 4 bytes for each node of the graph.
void find_contracted_edges_with_several_metrics(
    const GraphEdgeArrays& edges, std::span<const uint8_t> node_is_reduced,
    std::vector<std::vector<ContractedEdge>>& contracted_edges_of_each_thread,
    std::vector<std::vector<double>>& weights_of_contracted_edges_of_each_thread) {
    std::vector<int32_t> kept_node_ids;
    for (int32_t node_id = 0; node_id < static_cast<int32_t>(node_is_reduced.size()); ++node_id) {
        if (!node_is_reduced[node_id]) {
            kept_node_ids.push_back(node_id);
        }
    }
    const int thread_count = count_threads_for_tasks(static_cast<int64_t>(kept_node_ids.size()));
    contracted_edges_of_each_thread.resize(thread_count);
    weights_of_contracted_edges_of_each_thread.resize(thread_count);
    std::vector<std::unique_ptr<SearchWithLabels>> search_of_each_thread(thread_count);
    run_tasks_on_threads(static_cast<int64_t>(kept_node_ids.size()), thread_count, [&](int64_t task_id, int thread_id) {
        if (!search_of_each_thread[thread_id]) {
            search_of_each_thread[thread_id] =
                std::make_unique<SearchWithLabels>(edges, node_is_reduced, nullptr, &contracted_edges_of_each_thread[thread_id],
                                                   &weights_of_contracted_edges_of_each_thread[thread_id]);
        }
        search_of_each_thread[thread_id]->search_from(kept_node_ids[task_id]);
    });
}

// build_reduction_without_routes_to_the_boundary builds a reduction without the routes to the
// boundary. It writes the edges between kept nodes, and the rows of the reduced nodes stay
// empty. The header graph_reduction.hpp explains this form. The weights are not negative.
// `reduction` holds the arrays node_is_reduced and node_chain_ids, and gets the four lists of
// the chains.
void build_reduction_without_routes_to_the_boundary(const GraphEdgeArrays& edges,
                                                    const GraphEdgeArrays& inverse_edges, int32_t chain_count,
                                                    const std::function<void()>& free_inverse_edges,
                                                    OwnedArrays& arrays, GraphReduction& reduction) {
    std::vector<int32_t> index_of_each_node_in_the_reduced_node_ids_of_its_chain;
    list_reduced_nodes_and_inbound_nodes_of_each_chain(
        inverse_edges, reduction.node_is_reduced, chain_count, arrays,
        index_of_each_node_in_the_reduced_node_ids_of_its_chain);
    reduction.index_of_the_first_reduced_node_of_each_chain = arrays.index_of_the_first_reduced_node_of_each_chain;
    reduction.reduced_node_ids_of_all_chains = arrays.reduced_node_ids_of_all_chains;
    reduction.index_of_the_first_inbound_node_of_each_chain = arrays.index_of_the_first_inbound_node_of_each_chain;
    reduction.inbound_node_ids_of_all_chains = arrays.inbound_node_ids_of_all_chains;
    std::vector<std::vector<ContractedEdge>> contracted_edges_of_each_thread;
    std::vector<std::vector<double>> weights_of_contracted_edges_of_each_thread;
    if (edges.weights_of_metrics.size() > 1) {
        // The searches with labels read the edges by origin only, so the kernel frees the
        // inverse edges before them.
        free_inverse_edges();
        find_contracted_edges_with_several_metrics(edges, reduction.node_is_reduced, contracted_edges_of_each_thread,
                                                   weights_of_contracted_edges_of_each_thread);
    } else {
        const int thread_count = count_threads_for_tasks(chain_count);
        std::vector<ThreadContextForSearchInChain> context_of_each_thread(thread_count);
        contracted_edges_of_each_thread.resize(thread_count);
        run_tasks_on_threads(chain_count, thread_count, [&](int64_t chain_id, int thread_id) {
            find_contracted_edges_of_the_chain(
                edges, inverse_edges, reduction, index_of_each_node_in_the_reduced_node_ids_of_its_chain,
                static_cast<int32_t>(chain_id), context_of_each_thread[thread_id],
                contracted_edges_of_each_thread[thread_id]);
        });
        free_inverse_edges();
    }
    write_edges_between_kept_nodes(edges, reduction.node_is_reduced, contracted_edges_of_each_thread,
                                   weights_of_contracted_edges_of_each_thread, arrays);
}

// This function builds the two reduced graphs with the routes to the boundary of every reduced
// node. The header graph_reduction.hpp explains this form.
void build_reduction_with_routes_to_the_boundary(const GraphEdgeArrays& edges,
                                                 const GraphEdgeArrays& inverse_edges,
                                                 std::span<const uint8_t> node_is_reduced,
                                                 const std::function<void()>& free_inverse_edges,
                                                 OwnedArrays& arrays) {
    const size_t metric_count = edges.weights_of_metrics.size();
    // A row can hold two edges to one kept node only with two metrics or more
    const bool with_next_expanded_edge_ids = metric_count > 1;
    const size_t node_count = node_is_reduced.size();
    // The arrays that the two rounds of searches share are allocated once, before the arrays
    // of the reduction: memory that is freed below memory that stays is not given back to the
    // system.
    std::vector<int32_t> node_edge_counts(node_count);
    // The searches set each value of the state of a node before they read it
    auto nodes = std::make_unique_for_overwrite<NodeSearchState[]>(metric_count == 1 ? node_count : 0);
    // A reduced graph has about as many edges as the graph: this count chooses the size of a
    // chunk of records. The records of the first round give their memory to the second round.
    ReducedGraphRecords records(metric_count, with_next_expanded_edge_ids, edges.edge_destination_node_ids.size(),
                                node_edge_counts);
    // The searches on the inverse edges find the routes that end at a kept node: they build
    // reduced_graph. The searches on the edges find the routes that start at a kept node: they
    // build reduced_inverse_graph.
    for (const bool is_inverse_graph : {false, true}) {
        const GraphEdgeArrays& searched_edges = is_inverse_graph ? edges : inverse_edges;
        records.start_round();
        if (metric_count == 1) {
            search_from_kept_nodes_with_one_metric(searched_edges, node_is_reduced, nodes.get(), records);
        } else {
            SearchWithLabels(searched_edges, node_is_reduced, &records).search_from_kept_nodes();
        }
        if (is_inverse_graph) {
            nodes.reset();
        } else {
            free_inverse_edges();
        }
        sort_records_by_row(records, metric_count, with_next_expanded_edge_ids,
                            is_inverse_graph ? arrays.reduced_inverse_graph : arrays.reduced_graph);
    }
}

// This function tells whether the kernel omits the routes to the boundary of a reduction.
// `node_chain_ids` gives the chain of each reduced node, and -1 for a kept node. The comment of
// build_graph_reduction in graph_reduction.hpp gives the cases. The function throws
// std::invalid_argument for SEARCHED with one metric and a negative weight.
bool should_omit_routes_to_the_boundary(const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges,
                                        std::span<const int32_t> node_chain_ids, int32_t chain_count,
                                        RoutesToTheBoundary routes_to_the_boundary, bool is_first_of_two_levels) {
    if (routes_to_the_boundary == RoutesToTheBoundary::STORED) {
        return false;
    }
    if (routes_to_the_boundary == RoutesToTheBoundary::AUTO) {
        if ((is_first_of_two_levels && edges.weights_of_metrics.size() == 1) || chain_count == 0) {
            return false;
        }
        // The rule of AUTO (should_store_routes_to_the_boundary in graph_reduction.hpp) reads two
        // counts. They are the count of the kept nodes with an edge, and the node count of the
        // largest chain.
        std::vector<int64_t> node_counts_of_chains(chain_count, 0);
        int64_t kept_node_count = 0;
        for (size_t node_id = 0; node_id < node_chain_ids.size(); ++node_id) {
            if (node_chain_ids[node_id] != -1) {
                ++node_counts_of_chains[node_chain_ids[node_id]];
            } else if (edges.node_first_edge_ids[node_id + 1] > edges.node_first_edge_ids[node_id] ||
                       inverse_edges.node_first_edge_ids[node_id + 1] > inverse_edges.node_first_edge_ids[node_id]) {
                ++kept_node_count;
            }
        }
        if (should_store_routes_to_the_boundary(
                kept_node_count, *std::max_element(node_counts_of_chains.begin(), node_counts_of_chains.end()))) {
            return false;
        }
    }
    // The searches of a chain need weights that are not negative
    const std::span<const double> weights = edges.weights_of_metrics[0];
    const bool has_negative_weight =
        std::any_of(weights.begin(), weights.end(), [](double weight) { return weight < 0.0; });
    if (has_negative_weight && routes_to_the_boundary == RoutesToTheBoundary::SEARCHED) {
        throw std::invalid_argument("routes_to_the_boundary='searched' needs weights that are not negative");
    }
    return !has_negative_weight && chain_count > 0;
}

// remove_marked_edges removes the edges with the mark 1 from a reduced graph of one metric, and
// keeps the order of the other edges. The arrays keep their capacity, because a copy into
// smaller arrays would raise the peak of memory of the build.
void remove_marked_edges(OwnedReducedGraph& reduced_graph, const std::vector<uint8_t>& edge_is_marked) {
    std::vector<int32_t>& node_first_edge_ids = reduced_graph.node_first_edge_ids;
    std::vector<int32_t>& edge_destination_node_ids = reduced_graph.edge_destination_node_ids;
    std::vector<int32_t>& edge_nearest_hidden_node_ids = reduced_graph.edge_nearest_hidden_node_ids;
    std::vector<double>& weights = reduced_graph.weights_of_metrics[0];
    // kept_edge_count is the count of edges that stay so far. It is also the new id of the next
    // edge that stays.
    int32_t kept_edge_count = 0;
    for (size_t node_id = 0, row_begin = 0; node_id + 1 < node_first_edge_ids.size(); ++node_id) {
        const size_t row_end = node_first_edge_ids[node_id + 1];
        node_first_edge_ids[node_id] = kept_edge_count;
        for (size_t edge_id = row_begin; edge_id < row_end; ++edge_id) {
            if (!edge_is_marked[edge_id]) {
                edge_destination_node_ids[kept_edge_count] = edge_destination_node_ids[edge_id];
                edge_nearest_hidden_node_ids[kept_edge_count] = edge_nearest_hidden_node_ids[edge_id];
                weights[kept_edge_count++] = weights[edge_id];
            }
        }
        row_begin = row_end;
    }
    node_first_edge_ids.back() = kept_edge_count;
    edge_destination_node_ids.resize(kept_edge_count);
    edge_nearest_hidden_node_ids.resize(kept_edge_count);
    weights.resize(kept_edge_count);
}

// remove_beaten_edges_from_reduction removes the beaten edges from the two reduced graphs of a
// reduction of one metric. The header graph_reduction.hpp explains the step, in BEATEN EDGES.
// The numbers of the comments are the steps of its part "How a run goes".
// `max_edge_count_of_node_to_remove_beaten_edges` is the setting of the level, with no
// limit for std::nullopt.
void remove_beaten_edges_from_reduction(std::span<const uint8_t> node_is_reduced, OwnedArrays& arrays,
                                        std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges) {
    OwnedReducedGraph& graph = arrays.reduced_graph;
    OwnedReducedGraph& inverse_graph = arrays.reduced_inverse_graph;
    const std::vector<int32_t>& node_first_edge_ids = graph.node_first_edge_ids;
    const std::vector<int32_t>& edge_destination_node_ids = graph.edge_destination_node_ids;
    const std::vector<double>& weights = graph.weights_of_metrics[0];
    std::vector<uint8_t> edge_is_beaten(edge_destination_node_ids.size(), 0);
    std::vector<uint8_t> inverse_edge_is_beaten(inverse_graph.edge_destination_node_ids.size(), 0);
    const int32_t* inverse_destination_node_ids = inverse_graph.edge_destination_node_ids.data();
    // edge_id_from_u_to_each_node is the array of step 1. It gives the id of the edge from u to
    // each node, or -1.
    std::vector<int32_t> edge_id_from_u_to_each_node(node_is_reduced.size(), -1);
    for (int32_t u = 0; u < static_cast<int32_t>(node_is_reduced.size()); ++u) {
        if (node_is_reduced[u]) {
            continue;
        }
        // 1. List the edges of the row of u by their end.
        const int32_t row_begin = node_first_edge_ids[u];
        const int32_t row_end = node_first_edge_ids[u + 1];
        for (int32_t edge_id = row_begin; edge_id < row_end; ++edge_id) {
            edge_id_from_u_to_each_node[edge_destination_node_ids[edge_id]] = edge_id;
        }
        // 2. Compare each route of two edges from u with the edge from u to its end.
        for (int32_t first_edge_id = row_begin; first_edge_id < row_end; ++first_edge_id) {
            const int32_t k = edge_destination_node_ids[first_edge_id];
            if (max_edge_count_of_node_to_remove_beaten_edges &&
                node_first_edge_ids[k + 1] - node_first_edge_ids[k] > *max_edge_count_of_node_to_remove_beaten_edges) {
                continue;
            }
            for (int32_t second_edge_id = node_first_edge_ids[k]; second_edge_id < node_first_edge_ids[k + 1];
                 ++second_edge_id) {
                const int32_t edge_id = edge_id_from_u_to_each_node[edge_destination_node_ids[second_edge_id]];
                if (edge_id != -1 && weights[first_edge_id] + weights[second_edge_id] < weights[edge_id]) {
                    edge_is_beaten[edge_id] = 1;
                }
            }
        }
        // 3. Mark each beaten edge from u in the row of its end v in inverse_graph. The same
        // loop sets the array of step 1 back to -1 for the next kept node.
        for (int32_t edge_id = row_begin; edge_id < row_end; ++edge_id) {
            const int32_t v = edge_destination_node_ids[edge_id];
            edge_id_from_u_to_each_node[v] = -1;
            if (edge_is_beaten[edge_id]) {
                const int32_t* inverse_row_begin = inverse_destination_node_ids + inverse_graph.node_first_edge_ids[v];
                const int32_t* inverse_row_end = inverse_destination_node_ids + inverse_graph.node_first_edge_ids[v + 1];
                inverse_edge_is_beaten[std::lower_bound(inverse_row_begin, inverse_row_end, u) -
                                       inverse_destination_node_ids] = 1;
            }
        }
    }
    // 4. Remove the marked edges.
    remove_marked_edges(graph, edge_is_beaten);
    remove_marked_edges(inverse_graph, inverse_edge_is_beaten);
}

// build_reduction builds the reduction of build_graph_reduction. It calls `add_inverse_weights`,
// when it is given, before it builds the form with routes to the boundary. So a reduction of
// several metrics without these routes holds no inverse weight.
std::shared_ptr<GraphReduction> build_reduction(const GraphEdgeArrays& edges, const GraphEdgeArrays& inverse_edges,
                                                std::span<const uint8_t> node_is_reduced,
                                                const std::function<void()>& free_inverse_edges,
                                                RoutesToTheBoundary routes_to_the_boundary, bool is_first_of_two_levels,
                                                std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges,
                                                const std::function<void()>& add_inverse_weights) {
    auto arrays = std::make_shared<OwnedArrays>();
    arrays->node_is_reduced.assign(node_is_reduced.begin(), node_is_reduced.end());
    auto reduction = std::make_shared<GraphReduction>();
    reduction->node_count = static_cast<int32_t>(node_is_reduced.size());
    reduction->kept_node_count =
        static_cast<int32_t>(std::count(node_is_reduced.begin(), node_is_reduced.end(), uint8_t{0}));
    const int32_t chain_count = number_chains(edges, inverse_edges, node_is_reduced, arrays->node_chain_ids);
    reduction->node_is_reduced = arrays->node_is_reduced;
    reduction->node_chain_ids = arrays->node_chain_ids;

    if (should_omit_routes_to_the_boundary(edges, inverse_edges, arrays->node_chain_ids, chain_count,
                                           routes_to_the_boundary, is_first_of_two_levels)) {
        build_reduction_without_routes_to_the_boundary(edges, inverse_edges, chain_count,
                                                       free_inverse_edges, *arrays, *reduction);
    } else {
        if (add_inverse_weights) {
            add_inverse_weights();
        }
        build_reduction_with_routes_to_the_boundary(edges, inverse_edges, node_is_reduced,
                                                    free_inverse_edges, *arrays);
    }
    // The removal of the beaten edges keeps every shortest length only with one metric and no
    // negative weight (graph_reduction.hpp, BEATEN EDGES).
    const std::vector<std::vector<double>>& reduced_weights = arrays->reduced_graph.weights_of_metrics;
    if (max_edge_count_of_node_to_remove_beaten_edges != 0 && reduced_weights.size() == 1 &&
        std::none_of(reduced_weights[0].begin(), reduced_weights[0].end(), [](double weight) { return weight < 0.0; })) {
        remove_beaten_edges_from_reduction(node_is_reduced, *arrays, max_edge_count_of_node_to_remove_beaten_edges);
        reduction->max_edge_count_of_node_to_remove_beaten_edges = max_edge_count_of_node_to_remove_beaten_edges;
    }
    // The maximum and the median read the finite weights only, as the searches with buckets do
    // on a graph that is not reduced
    for (const std::vector<double>& weights : arrays->reduced_graph.weights_of_metrics) {
        const auto [largest_finite_weight, median_finite_weight] = find_largest_and_median_finite_weight(weights);
        reduction->largest_finite_weights.push_back(largest_finite_weight);
        reduction->median_finite_weights.push_back(median_finite_weight);
    }
    reduction->reduced_graph = view_reduced_graph(arrays->reduced_graph);
    reduction->reduced_inverse_graph = view_reduced_graph(arrays->reduced_inverse_graph);
    reduction->owner = std::move(arrays);
    return reduction;
}

}  // namespace

bool should_store_routes_to_the_boundary(int64_t kept_node_count, int64_t node_count_of_the_largest_chain) {
    return kept_node_count <
           MIN_KEPT_NODE_COUNT_PER_NODE_OF_THE_LARGEST_CHAIN_TO_SEARCH_ROUTES * node_count_of_the_largest_chain;
}

std::shared_ptr<GraphReduction> build_graph_reduction(const GraphEdgeArrays& edges,
                                                      const GraphEdgeArrays& inverse_edges,
                                                      std::span<const uint8_t> node_is_reduced,
                                                      const std::function<void()>& free_inverse_edges,
                                                      RoutesToTheBoundary routes_to_the_boundary,
                                                      bool is_first_of_two_levels,
                                                      std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges) {
    return build_reduction(edges, inverse_edges, node_is_reduced, free_inverse_edges, routes_to_the_boundary,
                           is_first_of_two_levels, max_edge_count_of_node_to_remove_beaten_edges, nullptr);
}

std::shared_ptr<GraphReduction> build_graph_reduction(const GraphEdgeArrays& edges,
                                                      std::span<const uint8_t> node_is_reduced,
                                                      RoutesToTheBoundary routes_to_the_boundary,
                                                      bool is_first_of_two_levels,
                                                      std::optional<int32_t> max_edge_count_of_node_to_remove_beaten_edges) {
    if (edges.weights_of_metrics.size() > 1) {
        for (const std::span<const double>& weights : edges.weights_of_metrics) {
            for (const double weight : weights) {
                if (weight < 0.0) {
                    throw std::invalid_argument("a reduction for several metrics needs weights that are not negative");
                }
            }
        }
    }
    auto inverse_edges = std::make_unique<InverseEdges>(edges);
    GraphEdgeArrays inverse_edge_arrays{inverse_edges->reversed.node_first_edge_ids,
                                        inverse_edges->reversed.origin_node_ids, {}};
    // Both forms read the inverse weights of one metric. With several metrics, only the form
    // with routes to the boundary reads them, so the kernel adds them when it builds this form.
    const std::function<void()> add_inverse_weights = [&] {
        inverse_edges->add_weights(edges);
        for (const std::vector<double>& weights : inverse_edges->weights_of_metrics) {
            inverse_edge_arrays.weights_of_metrics.emplace_back(weights);
        }
    };
    const bool has_one_metric = edges.weights_of_metrics.size() == 1;
    if (has_one_metric) {
        add_inverse_weights();
    }
    return build_reduction(edges, inverse_edge_arrays, node_is_reduced, [&inverse_edges] { inverse_edges.reset(); },
                           routes_to_the_boundary, is_first_of_two_levels, max_edge_count_of_node_to_remove_beaten_edges,
                           has_one_metric ? nullptr : add_inverse_weights);
}
