#include "contraction_hierarchies.hpp"
#include <algorithm>
#include <cmath>
#include <limits>
#include <queue>
#include <stdexcept>

namespace {

constexpr double kInf = std::numeric_limits<double>::infinity();
constexpr int kWitnessHopLimit = 5;

template <typename EdgeVec>
void remove_edge_to(EdgeVec& edges, int target) {
    for (size_t i = 0; i < edges.size(); ++i) {
        if (edges[i].target == target) {
            edges[i] = edges.back();
            edges.pop_back();
            return;
        }
    }
}

template <typename EdgeVec>
void upsert_edge(EdgeVec& edges, int target, int via, double weight) {
    for (auto& e : edges) {
        if (e.target == target) {
            if (weight < e.weight) {
                e.weight = weight;
                e.via = via;
            }
            return;
        }
    }
    edges.push_back({target, via, weight});
}

}  // namespace

CHGraph::CHGraph(const std::vector<std::unordered_map<int, double>>& graph,
                 int settled_limit,
                 std::function<double(CHGraph*, int)> heuristic_fn,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& inverse_graph)
    : nodes_count(static_cast<int>(graph.size())),
      total_nodes_count_(static_cast<int>(graph.size())),
      settled_limit(settled_limit),
      orig_map_built_(true),
      original_graph(graph) {
    active_out_.assign(nodes_count, {});
    active_in_.assign(nodes_count, {});
    for (int u = 0; u < nodes_count; ++u) {
        active_out_[u].reserve(graph[u].size());
        for (const auto& [v, w] : graph[u]) {
            if (u == v || !std::isfinite(w)) {
                continue;
            }
            active_out_[u].push_back({v, -1, w});
        }
    }
    if (inverse_graph.has_value()) {
        const auto& inv = inverse_graph.value();
        for (int v = 0; v < nodes_count; ++v) {
            active_in_[v].reserve(inv[v].size());
            for (const auto& [u, w] : inv[v]) {
                if (u == v || !std::isfinite(w)) {
                    continue;
                }
                active_in_[v].push_back({u, -1, w});
            }
        }
    } else {
        for (int u = 0; u < nodes_count; ++u) {
            for (const auto& e : active_out_[u]) {
                active_in_[e.target].push_back({u, -1, e.weight});
            }
        }
    }

    preprocess(std::move(heuristic_fn), {});
}

CHGraph::CHGraph(const CsrGraph& graph,
                 int settled_limit,
                 std::function<double(CHGraph*, int)> heuristic_fn,
                 const CsrGraph* inverse_graph,
                 std::span<const uint8_t> precontracted_mask)
    : nodes_count(graph.size()),
      total_nodes_count_(graph.size()),
      settled_limit(settled_limit),
      orig_csr_(graph),
      has_orig_csr_(true) {
    active_out_.assign(nodes_count, {});
    active_in_.assign(nodes_count, {});
    for (int u = 0; u < nodes_count; ++u) {
        const Row row = graph[u];
        active_out_[u].reserve(row.size());
        for (const auto& [v, w] : row) {
            if (u == v || !std::isfinite(w)) {
                continue;
            }
            active_out_[u].push_back({v, -1, w});
        }
    }
    if (inverse_graph != nullptr) {
        for (int v = 0; v < nodes_count; ++v) {
            const Row row = (*inverse_graph)[v];
            active_in_[v].reserve(row.size());
            for (const auto& [u, w] : row) {
                if (u == v || !std::isfinite(w)) {
                    continue;
                }
                active_in_[v].push_back({u, -1, w});
            }
        }
    } else {
        for (int u = 0; u < nodes_count; ++u) {
            for (const auto& e : active_out_[u]) {
                active_in_[e.target].push_back({u, -1, e.weight});
            }
        }
    }

    preprocess(std::move(heuristic_fn), precontracted_mask);
}

CHGraph::CHGraph(int nodes_count,
                 const std::vector<int>& ranks,
                 const std::vector<std::unordered_map<int, double>>& forward_graph,
                 const std::vector<std::unordered_map<int, double>>& backward_graph,
                 const std::unordered_map<std::pair<int, int>, int, pair_hash>& shortcuts,
                 const std::optional<std::vector<std::unordered_map<int, double>>>& original_graph,
                 int settled_limit)
    : nodes_count(nodes_count),
      total_nodes_count_(nodes_count),
      ranks(ranks),
      settled_limit(settled_limit),
      maps_built_(true),
      forward_graph(forward_graph),
      backward_graph(backward_graph),
      shortcuts(shortcuts),
      orig_map_built_(true) {
    if (original_graph.has_value()) {
        this->original_graph = original_graph.value();
        total_nodes_count_ = std::max(nodes_count, static_cast<int>(this->original_graph.size()));
        if (total_nodes_count_ > nodes_count) {
            added_out_.resize(static_cast<size_t>(total_nodes_count_ - nodes_count));
            for (int u = nodes_count; u < total_nodes_count_; ++u) {
                for (const auto& [v, w] : this->original_graph[u]) {
                    added_out_[u - nodes_count].emplace_back(v, w);
                }
            }
        }
    } else {
        this->original_graph.assign(nodes_count, {});
    }
    build_csr_from_maps(this->forward_graph, this->backward_graph, this->shortcuts);
}

void CHGraph::build_csr_from_maps(const std::vector<std::unordered_map<int, double>>& fwd_map,
                                  const std::vector<std::unordered_map<int, double>>& bwd_map,
                                  const std::unordered_map<std::pair<int, int>, int, pair_hash>& sc_map) {
    fwd_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    bwd_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    size_t total_fwd = 0;
    size_t total_bwd = 0;
    for (int u = 0; u < nodes_count; ++u) {
        if (u < static_cast<int>(fwd_map.size())) {
            total_fwd += fwd_map[u].size();
        }
        if (u < static_cast<int>(bwd_map.size())) {
            total_bwd += bwd_map[u].size();
        }
    }
    fwd_edges_.clear();
    bwd_edges_.clear();
    fwd_edges_.reserve(total_fwd);
    bwd_edges_.reserve(total_bwd);

    for (int u = 0; u < nodes_count; ++u) {
        fwd_offsets_[u] = static_cast<int>(fwd_edges_.size());
        if (u < static_cast<int>(fwd_map.size())) {
            for (const auto& [v, w] : fwd_map[u]) {
                auto it = sc_map.find({u, v});
                const int via = (it != sc_map.end()) ? it->second : -1;
                fwd_edges_.push_back({v, via, w});
            }
        }
        bwd_offsets_[u] = static_cast<int>(bwd_edges_.size());
        if (u < static_cast<int>(bwd_map.size())) {
            for (const auto& [v, w] : bwd_map[u]) {
                // backward_graph[u] holds incoming edges v -> u
                auto it = sc_map.find({v, u});
                const int via = (it != sc_map.end()) ? it->second : -1;
                bwd_edges_.push_back({v, via, w});
            }
        }
    }
    fwd_offsets_[nodes_count] = static_cast<int>(fwd_edges_.size());
    bwd_offsets_[nodes_count] = static_cast<int>(bwd_edges_.size());
}

void CHGraph::ensure_maps_built() const {
    if (maps_built_) {
        return;
    }
    forward_graph.assign(nodes_count, {});
    backward_graph.assign(nodes_count, {});
    shortcuts.clear();
    for (int u = 0; u < nodes_count; ++u) {
        for (int ei = fwd_offsets_[u]; ei < fwd_offsets_[u + 1]; ++ei) {
            const auto& e = fwd_edges_[ei];
            forward_graph[u][e.target] = e.weight;
            if (e.via != -1) {
                shortcuts[{u, e.target}] = e.via;
            }
        }
        for (int ei = bwd_offsets_[u]; ei < bwd_offsets_[u + 1]; ++ei) {
            const auto& e = bwd_edges_[ei];
            backward_graph[u][e.target] = e.weight;
            if (e.via != -1) {
                shortcuts[{e.target, u}] = e.via;
            }
        }
    }
    maps_built_ = true;
}

void CHGraph::ensure_original_graph_built() const {
    if (orig_map_built_) {
        return;
    }
    original_graph.assign(total_nodes_count_, {});
    if (has_orig_csr_) {
        const int base_n = std::min(nodes_count, orig_csr_.size());
        for (int u = 0; u < base_n; ++u) {
            for (const auto& [v, w] : orig_csr_[u]) {
                original_graph[u][v] = w;
            }
        }
    }
    for (const auto& [u, v, w] : added_base_edges_) {
        original_graph[u][v] = w;
    }
    for (size_t i = 0; i < added_out_.size(); ++i) {
        const int u = nodes_count + static_cast<int>(i);
        for (const auto& [v, w] : added_out_[i]) {
            original_graph[u][v] = w;
        }
    }
    orig_map_built_ = true;
}

uint32_t CHGraph::next_query_stamp(int min_size) const {
    if (static_cast<int>(query_fwd_state_.size()) < min_size) {
        query_fwd_state_.resize(static_cast<size_t>(min_size));
        query_bwd_state_.resize(static_cast<size_t>(min_size));
    }
    if (++query_stamp_ == 0) {
        std::fill(query_fwd_state_.begin(), query_fwd_state_.end(), QueryNodeState{});
        std::fill(query_bwd_state_.begin(), query_bwd_state_.end(), QueryNodeState{});
        query_stamp_ = 1;
    }
    return query_stamp_;
}

double CHGraph::get_rank(int node_id) const {
    if (node_id >= 0 && node_id < static_cast<int>(ranks.size())) {
        return ranks[node_id] == -1 ? kInf : static_cast<double>(ranks[node_id]);
    }
    return kInf;
}

void CHGraph::witness_search(int start_node, int avoid_node, double max_dist, size_t num_targets) const {
    if (++witness_stamp_ == 0) {
        std::fill(witness_seen_stamp_.begin(), witness_seen_stamp_.end(), 0);
        witness_stamp_ = 1;
    }
    const uint32_t stamp = witness_stamp_;
    const uint32_t tgen = witness_target_gen_;
    witness_distances_[start_node] = 0.0;
    witness_seen_stamp_[start_node] = stamp;
    witness_hops_[start_node] = 0;

    auto& heap = witness_heap_;
    heap.clear();
    const std::greater<WitnessQueueItem> compare;
    heap.push_back({0.0, start_node});

    int settled_count = 0;
    size_t resolved_count = 0;
    const double search_limit = max_dist + 1e-9;

    while (!heap.empty()) {
        std::pop_heap(heap.begin(), heap.end(), compare);
        const auto [current_distance, current_id] = heap.back();
        heap.pop_back();

        if (current_distance > search_limit) {
            break;
        }
        if (current_distance > witness_distances_[current_id]) {
            continue;
        }

        if (++settled_count > settled_limit) {
            break;
        }

        const int next_hops = witness_hops_[current_id] + 1;
        for (const auto& edge : active_out_[current_id]) {
            const int neighbor_id = edge.target;
            if (neighbor_id == avoid_node) {
                continue;
            }
            const double possible_distance = current_distance + edge.weight;
            if (possible_distance > search_limit) {
                continue;
            }
            if (witness_seen_stamp_[neighbor_id] != stamp || possible_distance < witness_distances_[neighbor_id]) {
                witness_seen_stamp_[neighbor_id] = stamp;
                witness_distances_[neighbor_id] = possible_distance;
                witness_hops_[neighbor_id] = next_hops;

                if (witness_target_stamp_[neighbor_id] == tgen &&
                    !witness_resolved_[neighbor_id] &&
                    possible_distance <= witness_targets_[neighbor_id] + 1e-9) {
                    witness_resolved_[neighbor_id] = 1;
                    if (++resolved_count == num_targets) {
                        return;
                    }
                }
                if (next_hops < kWitnessHopLimit) {
                    heap.push_back({possible_distance, neighbor_id});
                    std::push_heap(heap.begin(), heap.end(), compare);
                }
            }
        }
    }
}

std::pair<int, std::vector<std::tuple<int, int, double, int>>> CHGraph::count_shortcuts(int node_id) const {
    std::vector<std::tuple<int, int, double, int>> found_shortcuts;
    const auto& in_neighbors = active_in_[node_id];
    const auto& out_neighbors = active_out_[node_id];
    if (in_neighbors.empty() || out_neighbors.empty()) {
        return {0, found_shortcuts};
    }

    for (const auto& in_edge : in_neighbors) {
        const int in_neighbor_id = in_edge.target;
        const double in_weight = in_edge.weight;

        if (++witness_target_gen_ == 0) {
            std::fill(witness_target_stamp_.begin(), witness_target_stamp_.end(), 0);
            witness_target_gen_ = 1;
        }
        const uint32_t tgen = witness_target_gen_;
        witness_target_ids_.clear();

        double max_dist = 0.0;
        const auto& u_out = active_out_[in_neighbor_id];
        for (const auto& out_edge : out_neighbors) {
            const int out_neighbor_id = out_edge.target;
            if (in_neighbor_id == out_neighbor_id) {
                continue;
            }
            const double shortcut_distance = in_weight + out_edge.weight;

            // Fast 1-hop direct-edge witness check over active_out_[in_neighbor_id]
            bool has_direct_witness = false;
            for (const auto& ue : u_out) {
                if (ue.target == out_neighbor_id) {
                    if (ue.weight <= shortcut_distance + 1e-9) {
                        has_direct_witness = true;
                    }
                    break;
                }
            }
            if (has_direct_witness) {
                continue;
            }

            witness_targets_[out_neighbor_id] = shortcut_distance;
            witness_target_stamp_[out_neighbor_id] = tgen;
            witness_resolved_[out_neighbor_id] = 0;
            witness_target_ids_.push_back(out_neighbor_id);
            if (shortcut_distance > max_dist) {
                max_dist = shortcut_distance;
            }
        }

        if (witness_target_ids_.empty()) {
            continue;
        }

        witness_search(in_neighbor_id, node_id, max_dist, witness_target_ids_.size());

        for (const int out_neighbor_id : witness_target_ids_) {
            if (!witness_resolved_[out_neighbor_id]) {
                found_shortcuts.emplace_back(in_neighbor_id, out_neighbor_id, witness_targets_[out_neighbor_id], node_id);
            }
        }
    }
    return {static_cast<int>(found_shortcuts.size()), found_shortcuts};
}

double CHGraph::default_heuristic(int node_id) const {
    auto [shortcuts_needed, found_shortcuts] = count_shortcuts(node_id);
    if (node_id >= 0 && node_id < static_cast<int>(shortcuts_cache_table_.size())) {
        shortcuts_cache_table_[node_id] = std::move(found_shortcuts);
    }
    const int in_edges = static_cast<int>(active_in_[node_id].size());
    const int out_edges = static_cast<int>(active_out_[node_id].size());
    if (shortcuts_needed == 0) {
        // Eliminating a node that needs zero shortcuts always shrinks the graph for free.
        return -static_cast<double>(in_edges + out_edges);
    }
    // Weight added shortcuts above removed edges and include neighbor/level balance terms
    // so the contraction hierarchy stays shallow.
    return static_cast<double>(2 * shortcuts_needed - in_edges - out_edges) +
           0.5 * static_cast<double>(contracted_neighbors_[node_id]) +
           0.5 * static_cast<double>(level_[node_id]);
}

void CHGraph::preprocess(std::function<double(CHGraph*, int)> heuristic_fn,
                         std::span<const uint8_t> precontracted_mask) {
    ranks.assign(nodes_count, -1);
    contracted.assign(nodes_count, 0);
    contracted_neighbors_.assign(nodes_count, 0);
    level_.assign(nodes_count, 0);
    contracted_count = 0;

    witness_distances_.assign(nodes_count, kInf);
    witness_seen_stamp_.assign(nodes_count, 0);
    witness_hops_.assign(nodes_count, 0);
    witness_stamp_ = 0;
    witness_targets_.assign(nodes_count, kInf);
    witness_target_stamp_.assign(nodes_count, 0);
    witness_resolved_.assign(nodes_count, 0);
    witness_target_gen_ = 0;
    shortcuts_cache_table_.assign(nodes_count, std::nullopt);

    std::vector<std::vector<CHEdge>> upward_fwd(nodes_count);
    std::vector<std::vector<CHEdge>> upward_bwd(nodes_count);

    int rank = 0;
    // Fast path for reduced graphs: every reduced node only connects to kept boundary
    // nodes whose boundary-to-boundary shortcuts are already present in the reduced graph,
    // so contracting them first needs zero shortcuts and zero witness searches.
    if (!precontracted_mask.empty() && !heuristic_fn) {
        for (int u = 0; u < nodes_count; ++u) {
            if (!precontracted_mask[u]) {
                continue;
            }
            ranks[u] = rank++;
            contracted[u] = 1;
            ++contracted_count;

            upward_fwd[u].reserve(active_out_[u].size());
            for (const auto& e : active_out_[u]) {
                upward_fwd[u].push_back({e.target, e.via, e.weight});
                remove_edge_to(active_in_[e.target], u);
            }
            upward_bwd[u].reserve(active_in_[u].size());
            for (const auto& e : active_in_[u]) {
                upward_bwd[u].push_back({e.target, e.via, e.weight});
                remove_edge_to(active_out_[e.target], u);
            }
            std::vector<ActiveEdge>().swap(active_out_[u]);
            std::vector<ActiveEdge>().swap(active_in_[u]);
        }
    }

    std::vector<uint8_t> up_to_date(nodes_count, 0);
    using PQItem = std::pair<double, int>;
    std::priority_queue<PQItem, std::vector<PQItem>, std::greater<PQItem>> open_leaves;
    for (int node_id = 0; node_id < nodes_count; ++node_id) {
        if (contracted[node_id]) {
            continue;
        }
        const double initial_val = static_cast<double>(active_out_[node_id].size() + active_in_[node_id].size());
        open_leaves.push({initial_val, node_id});
    }

    while (!open_leaves.empty()) {
        const auto [heuristic_value, node_id] = open_leaves.top();
        open_leaves.pop();

        if (contracted[node_id]) {
            continue;
        }

        double current_heuristic = heuristic_value;
        bool evaluated_now = false;
        if (!up_to_date[node_id]) {
            shortcuts_cache_table_[node_id].reset();
            current_heuristic = heuristic_fn ? heuristic_fn(this, node_id) : default_heuristic(node_id);
            up_to_date[node_id] = 1;
            evaluated_now = true;
            if (!open_leaves.empty() && current_heuristic > open_leaves.top().first + 1e-9) {
                open_leaves.push({current_heuristic, node_id});
                continue;
            }
        }

        // Contract node_id
        ranks[node_id] = rank++;
        contracted[node_id] = 1;
        ++contracted_count;

        std::vector<std::tuple<int, int, double, int>> found_shortcuts;
        if (evaluated_now && shortcuts_cache_table_[node_id].has_value()) {
            found_shortcuts = std::move(*shortcuts_cache_table_[node_id]);
            shortcuts_cache_table_[node_id].reset();
        } else {
            found_shortcuts = count_shortcuts(node_id).second;
        }

        const int next_level = level_[node_id] + 1;

        upward_fwd[node_id].reserve(active_out_[node_id].size());
        for (const auto& e : active_out_[node_id]) {
            const int v = e.target;
            upward_fwd[node_id].push_back({v, e.via, e.weight});
            remove_edge_to(active_in_[v], node_id);
            ++contracted_neighbors_[v];
            if (next_level > level_[v]) {
                level_[v] = next_level;
            }
            up_to_date[v] = 0;
        }

        upward_bwd[node_id].reserve(active_in_[node_id].size());
        for (const auto& e : active_in_[node_id]) {
            const int u = e.target;
            upward_bwd[node_id].push_back({u, e.via, e.weight});
            remove_edge_to(active_out_[u], node_id);
            ++contracted_neighbors_[u];
            if (next_level > level_[u]) {
                level_[u] = next_level;
            }
            up_to_date[u] = 0;
        }

        std::vector<ActiveEdge>().swap(active_out_[node_id]);
        std::vector<ActiveEdge>().swap(active_in_[node_id]);

        for (const auto& [src, dst, distance, via_node_id] : found_shortcuts) {
            upsert_edge(active_out_[src], dst, via_node_id, distance);
            upsert_edge(active_in_[dst], src, via_node_id, distance);
            up_to_date[src] = 0;
            up_to_date[dst] = 0;
        }
    }

    // Pack upward graphs into contiguous CSR arrays
    fwd_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    bwd_offsets_.assign(static_cast<size_t>(nodes_count + 1), 0);
    size_t total_fwd = 0;
    size_t total_bwd = 0;
    for (int u = 0; u < nodes_count; ++u) {
        total_fwd += upward_fwd[u].size();
        total_bwd += upward_bwd[u].size();
    }
    fwd_edges_.clear();
    bwd_edges_.clear();
    fwd_edges_.reserve(total_fwd);
    bwd_edges_.reserve(total_bwd);
    for (int u = 0; u < nodes_count; ++u) {
        fwd_offsets_[u] = static_cast<int>(fwd_edges_.size());
        fwd_edges_.insert(fwd_edges_.end(), upward_fwd[u].begin(), upward_fwd[u].end());
        bwd_offsets_[u] = static_cast<int>(bwd_edges_.size());
        bwd_edges_.insert(bwd_edges_.end(), upward_bwd[u].begin(), upward_bwd[u].end());
    }
    fwd_offsets_[nodes_count] = static_cast<int>(fwd_edges_.size());
    bwd_offsets_[nodes_count] = static_cast<int>(bwd_edges_.size());

    // Release preprocessing-only scratch memory
    std::vector<std::vector<ActiveEdge>>().swap(active_out_);
    std::vector<std::vector<ActiveEdge>>().swap(active_in_);
    std::vector<uint8_t>().swap(contracted);
    std::vector<int>().swap(contracted_neighbors_);
    std::vector<int>().swap(level_);
    std::vector<double>().swap(witness_distances_);
    std::vector<uint32_t>().swap(witness_seen_stamp_);
    std::vector<int>().swap(witness_hops_);
    std::vector<double>().swap(witness_targets_);
    std::vector<uint32_t>().swap(witness_target_stamp_);
    std::vector<uint8_t>().swap(witness_resolved_);
    std::vector<int>().swap(witness_target_ids_);
    std::vector<WitnessQueueItem>().swap(witness_heap_);
    std::vector<std::optional<std::vector<std::tuple<int, int, double, int>>>>().swap(shortcuts_cache_table_);
}

int CHGraph::add_node(const std::unordered_map<int, double>& node_dict, bool symmetric) {
    // Every key is checked before the graph changes, so a wrong key leaves it whole
    for (const auto& [dest_id, distance] : node_dict) {
        check_node_id(dest_id, total_nodes_count_, "Destination node");
    }
    const int new_node_id = total_nodes_count_++;
    std::vector<std::pair<int, double>> edges;
    edges.reserve(node_dict.size());
    for (const auto& [dest_id, distance] : node_dict) {
        edges.emplace_back(dest_id, distance);
    }
    added_out_.push_back(std::move(edges));
    if (symmetric) {
        for (const auto& [dest_id, distance] : node_dict) {
            if (dest_id >= nodes_count) {
                added_out_[dest_id - nodes_count].emplace_back(new_node_id, distance);
            } else {
                added_base_edges_.emplace_back(dest_id, new_node_id, distance);
            }
        }
    }
    if (orig_map_built_) {
        original_graph.push_back(node_dict);
        if (symmetric) {
            for (const auto& [dest_id, distance] : node_dict) {
                original_graph[dest_id][new_node_id] = distance;
            }
        }
    }
    return new_node_id;
}

GraphResult CHGraph::search(const NodeIdVariant& origin_id, const NodeIdVariant& destination_id, bool length_only) const {
    auto origin_entries = check_node_input(origin_id, total_nodes_count_, "Origin");
    auto dest_entries = check_node_input(destination_id, total_nodes_count_, "Destination");
    return search_entries(origin_entries, dest_entries, length_only);
}

GraphResult CHGraph::search_entries(const std::vector<std::pair<int, double>>& origin_entries,
                                    const std::vector<std::pair<int, double>>& dest_entries,
                                    bool length_only) const {
    const uint32_t stamp = next_query_stamp(total_nodes_count_);
    QueryNodeState* fwd = query_fwd_state_.data();
    QueryNodeState* bwd = query_bwd_state_.data();
    auto& fwd_open = query_fwd_open_;
    auto& bwd_open = query_bwd_open_;
    fwd_open.clear();
    bwd_open.clear();
    const std::greater<QueryQueueItem> compare;

    double best_dist = kInf;
    int meeting_node = -1;

    for (const auto& [oid, odist] : origin_entries) {
        if (fwd[oid].stamp != stamp || odist < fwd[oid].dist) {
            fwd[oid] = {odist, -1, stamp};
            fwd_open.push_back({odist, oid});
            std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
        }
    }
    for (const auto& [did, ddist] : dest_entries) {
        if (bwd[did].stamp != stamp || ddist < bwd[did].dist) {
            bwd[did] = {ddist, -1, stamp};
            bwd_open.push_back({ddist, did});
            std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
        }
        if (fwd[did].stamp == stamp) {
            const double cand = fwd[did].dist + ddist;
            if (cand < best_dist) {
                best_dist = cand;
                meeting_node = did;
            }
        }
    }

    const int* fwd_off = fwd_offsets_.data();
    const CHEdge* fwd_e = fwd_edges_.data();
    const int* bwd_off = bwd_offsets_.data();
    const CHEdge* bwd_e = bwd_edges_.data();

    while (!fwd_open.empty() || !bwd_open.empty()) {
        if (!fwd_open.empty()) {
            std::pop_heap(fwd_open.begin(), fwd_open.end(), compare);
            const auto [cur_d, u] = fwd_open.back();
            fwd_open.pop_back();

            if (cur_d > best_dist) {
                fwd_open.clear();
            } else if (cur_d <= fwd[u].dist) {
                if (u < nodes_count) {
                    // Stall-on-Demand: check incoming downward edges (w -> u) stored in bwd_edges_[u]
                    bool stalled = false;
                    for (int ei = bwd_off[u], end = bwd_off[u + 1]; ei < end; ++ei) {
                        const auto& e = bwd_e[ei];
                        if (fwd[e.target].stamp == stamp && fwd[e.target].dist + e.weight < cur_d - 1e-12) {
                            stalled = true;
                            break;
                        }
                    }
                    if (!stalled) {
                        for (int ei = fwd_off[u], end = fwd_off[u + 1]; ei < end; ++ei) {
                            const auto& e = fwd_e[ei];
                            const double nd = cur_d + e.weight;
                            if (fwd[e.target].stamp != stamp || nd < fwd[e.target].dist) {
                                fwd[e.target] = {nd, u, stamp};
                                if (bwd[e.target].stamp == stamp) {
                                    const double tot = nd + bwd[e.target].dist;
                                    if (tot < best_dist) {
                                        best_dist = tot;
                                        meeting_node = e.target;
                                    }
                                }
                                if (nd <= best_dist) {
                                    fwd_open.push_back({nd, e.target});
                                    std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
                                }
                            }
                        }
                    }
                } else {
                    for (const auto& [v, w] : added_out_[u - nodes_count]) {
                        const double nd = cur_d + w;
                        if (fwd[v].stamp != stamp || nd < fwd[v].dist) {
                            fwd[v] = {nd, u, stamp};
                            if (bwd[v].stamp == stamp) {
                                const double tot = nd + bwd[v].dist;
                                if (tot < best_dist) {
                                    best_dist = tot;
                                    meeting_node = v;
                                }
                            }
                            if (nd <= best_dist) {
                                fwd_open.push_back({nd, v});
                                std::push_heap(fwd_open.begin(), fwd_open.end(), compare);
                            }
                        }
                    }
                }
            }
        }

        if (!bwd_open.empty()) {
            std::pop_heap(bwd_open.begin(), bwd_open.end(), compare);
            const auto [cur_d, v] = bwd_open.back();
            bwd_open.pop_back();

            if (cur_d > best_dist) {
                bwd_open.clear();
            } else if (cur_d <= bwd[v].dist) {
                if (v < nodes_count) {
                    // Stall-on-Demand: check outgoing downward edges (v -> w) stored in fwd_edges_[v]
                    bool stalled = false;
                    for (int ei = fwd_off[v], end = fwd_off[v + 1]; ei < end; ++ei) {
                        const auto& e = fwd_e[ei];
                        if (bwd[e.target].stamp == stamp && bwd[e.target].dist + e.weight < cur_d - 1e-12) {
                            stalled = true;
                            break;
                        }
                    }
                    if (!stalled) {
                        for (int ei = bwd_off[v], end = bwd_off[v + 1]; ei < end; ++ei) {
                            const auto& e = bwd_e[ei];
                            const double nd = cur_d + e.weight;
                            if (bwd[e.target].stamp != stamp || nd < bwd[e.target].dist) {
                                bwd[e.target] = {nd, v, stamp};
                                if (fwd[e.target].stamp == stamp) {
                                    const double tot = fwd[e.target].dist + nd;
                                    if (tot < best_dist) {
                                        best_dist = tot;
                                        meeting_node = e.target;
                                    }
                                }
                                if (nd <= best_dist) {
                                    bwd_open.push_back({nd, e.target});
                                    std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
                                }
                            }
                        }
                    }
                } else {
                    for (const auto& [u, w] : added_out_[v - nodes_count]) {
                        const double nd = cur_d + w;
                        if (bwd[u].stamp != stamp || nd < bwd[u].dist) {
                            bwd[u] = {nd, v, stamp};
                            if (fwd[u].stamp == stamp) {
                                const double tot = fwd[u].dist + nd;
                                if (tot < best_dist) {
                                    best_dist = tot;
                                    meeting_node = u;
                                }
                            }
                            if (nd <= best_dist) {
                                bwd_open.push_back({nd, u});
                                std::push_heap(bwd_open.begin(), bwd_open.end(), compare);
                            }
                        }
                    }
                }
            }
        }

        const double fwd_min = fwd_open.empty() ? kInf : fwd_open.front().dist;
        const double bwd_min = bwd_open.empty() ? kInf : bwd_open.front().dist;
        if (fwd_min > best_dist && bwd_min > best_dist) {
            break;
        }
    }

    if (meeting_node == -1 || !std::isfinite(best_dist)) {
        throw PathNotFoundException("No path found between origin and destination");
    }

    std::vector<int> path;
    if (!length_only) {
        path = reconstruct_ch_path_from_state(meeting_node);
    }
    return {std::move(path), best_dist};
}

int CHGraph::find_shortcut_via(int u, int v) const {
    if (u < 0 || u >= nodes_count || v < 0 || v >= nodes_count || u == v) {
        return -1;
    }
    if (ranks[u] < ranks[v]) {
        for (int ei = fwd_offsets_[u], end = fwd_offsets_[u + 1]; ei < end; ++ei) {
            if (fwd_edges_[ei].target == v) {
                return fwd_edges_[ei].via;
            }
        }
    } else if (ranks[u] > ranks[v]) {
        for (int ei = bwd_offsets_[v], end = bwd_offsets_[v + 1]; ei < end; ++ei) {
            if (bwd_edges_[ei].target == u) {
                return bwd_edges_[ei].via;
            }
        }
    }
    return -1;
}

void CHGraph::unpack_edge_into(int u, int v, std::vector<int>& out) const {
    std::vector<std::pair<int, int>> stack;
    stack.emplace_back(u, v);
    while (!stack.empty()) {
        const auto [a, b] = stack.back();
        stack.pop_back();
        const int via = find_shortcut_via(a, b);
        if (via != -1) {
            stack.emplace_back(via, b);
            stack.emplace_back(a, via);
        } else {
            out.push_back(a);
        }
    }
}

std::vector<int> CHGraph::reconstruct_ch_path_from_state(int meeting_node) const {
    std::vector<int> contracted_path;
    for (int cur = meeting_node; cur != -1; cur = query_fwd_state_[cur].parent) {
        contracted_path.push_back(cur);
    }
    std::reverse(contracted_path.begin(), contracted_path.end());
    for (int cur = query_bwd_state_[meeting_node].parent; cur != -1; cur = query_bwd_state_[cur].parent) {
        contracted_path.push_back(cur);
    }

    std::vector<int> path;
    path.reserve(contracted_path.size() * 2);
    for (size_t i = 0; i + 1 < contracted_path.size(); ++i) {
        unpack_edge_into(contracted_path[i], contracted_path[i + 1], path);
    }
    path.push_back(contracted_path.back());
    return path;
}
