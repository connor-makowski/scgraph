#pragma once
#include <cstdint>
#include <cstring>
#include <optional>
#include <vector>
#include "csr_graph.hpp"
#include "neighbors_in_the_reduced_graph.hpp"
#include "node_counts_of_chains.hpp"
#include "tasks_on_threads.hpp"

// mark_reduced_nodes marks the nodes of a graph that a reduction rule reduces.
// GraphReducer calls it with the tests of the reduction rule that `reduction_rule` names.
// graph_reducer.py explains what the reducer stores for the marked nodes and how a query
// reads it.
//
// WHAT IT ANSWERS
//   The in-neighbors of a node are the nodes with an edge into it, and its out-neighbors are
//   the nodes with an edge from it. To hide a node from a search, the reducer joins each of
//   its in-neighbors to each of its out-neighbors with an edge. The "reduced graph" is the
//   graph where these edges replace each marked node.
//   A reduction rule gives one "test" or more. A test reads the in-neighbors and the
//   out-neighbors of a node in the reduced graph, and tells whether the rule can reduce the
//   node. The tests are in reduction_rules.hpp. mark_reduced_nodes runs a test on the nodes,
//   marks the nodes that pass it, and updates the reduced graph after each mark. With more
//   than one test, the tests run one after the other on the same reduced graph.
//   A chain is a group of marked nodes that edges of the graph join. mark_reduced_nodes
//   limits every chain to max_node_count_of_chain nodes or fewer, with NodeCountsOfChains
//   (node_counts_of_chains.hpp). A node whose mark would make a longer chain stays.
//   Example: the line 0-1-2, with edges both ways, and the pass-through test. Node 0 has one
//   neighbor, so it is marked. Node 1 then has one neighbor, node 2, so it is marked too.
//   Node 2 then has no neighbor, and stays.
//
// HOW THE DATA IS STORED
//   - NeighborsInTheReducedGraph holds the neighbors of each node in the reduced graph
//     (neighbors_in_the_reduced_graph.hpp).
//   - has_changed_neighbors is 1 for a node whose neighbors changed since the passes last
//     tested it. It is 1 for every node at the start.
//   - Each thread has a context: the memory that only this thread writes. It holds the
//     ThreadContextForNeighborsInTheReducedGraph of the thread and an array of chain roots.
//     The thread reuses this array from one node to the next.
//
// HOW A RUN GOES
//   A pass over a range of node ids tests the nodes with has_changed_neighbors set, in
//   ascending id. For each one:
//   1. The pass clears has_changed_neighbors of the node.
//   2. The pass runs the test of the rule on the node.
//   3. If the node passes, and the chain that it would make stays within the limit, the node
//      is marked. NeighborsInTheReducedGraph replaces the node by its neighbors in their
//      neighbor ids. These neighbors get has_changed_neighbors set.
//   A node that gets has_changed_neighbors set during a pass is tested in the same pass if
//   its id is higher than the id of the marked node, and in the next pass if it is lower.
//   The passes go on until one marks no node, or until `iterations` passes are done.
//
//   The passes run in two stages, so that several threads can share the work.
//   Stage 1. The node ids are cut into windows of NODE_COUNT_OF_WINDOW consecutive
//      ids. A node with an edge to or from another window has a neighbor outside its window.
//      Stage 1 does not test such a node. The passes run inside each window, and the windows
//      are the tasks of the threads (tasks_on_threads.hpp).
//   Stage 2. The nodes with a neighbor outside their window get has_changed_neighbors set.
//      The passes then run over all the nodes, on the calling thread, with its context.
//   `iterations` counts the passes of each stage. A node whose neighbors changed in the
//   last pass of stage 1 keeps has_changed_neighbors set, so stage 2 tests it.
//   The two stages run the first test of the reduction rule. Each later test then runs its
//   passes over all the nodes, on the calling thread. Before its first pass, every node
//   that is not marked gets has_changed_neighbors set, because a node that the test before
//   kept can pass the new test. `iterations` counts the passes of each later test too. Stage 1
//   runs for the first test only, because it reads the neighbor ids of the start.
//   Example: five nodes in a line, 0-1-2-3-4, with edges both ways, the pass-through test,
//   and windows of 3 nodes in place of NODE_COUNT_OF_WINDOW: {0, 1, 2} and {3, 4}.
//   Nodes 2 and 3 have a neighbor outside their window. In the first window, stage 1 marks
//   node 0, then node 1, whose only neighbor is now node 2. In the second window it marks
//   node 4. Stage 2 tests nodes 2 and 3, whose neighbors are now each other. It marks node
//   2, then node 3 has no neighbor left and stays.
//
// WHY THE RESULT IS RIGHT
//   - The reducer gives the right lengths for any marks, because it searches the routes
//     through the reduced nodes (graph_reducer.py). A rule only chooses how many nodes and
//     edges a search reads.
//   - The marks do not depend on the count of threads. In stage 1 a thread marks only nodes
//     whose edges all stay inside its window. The neighbors of such a node, at any time, are
//     nodes of the window: neighbors in the graph, or neighbors of marked nodes of the window.
//     So a thread reads and writes the neighbor ids, the marks and the chains of the nodes of
//     its window only. A NeighborIds that moves takes its new memory from the context of the
//     thread. The result of a window is the same in any order of the windows.
//   - A test reads the count of the ids and which ids a NeighborIds holds, never their order.
//     The pure-Python version (helpers/node_marking.py) runs the same two stages,
//     one window after the other, then the same later tests, in the same order. So both
//     versions give the same marks.
//
// WHY THESE VALUES
//   - A window. The node ids of a network file follow a space-filling curve, so a window of
//     consecutive ids is a compact area, and few of its nodes have a neighbor outside the
//     window. A larger window leaves less work to the one thread of stage 2. A smaller one
//     gives each thread more windows to take. With 4,096 nodes, a network of 500,000 nodes
//     has about 120 windows, and a few nodes in a hundred have a neighbor outside their
//     window. On a graph whose ids follow no order, most nodes have a neighbor outside their
//     window. The marks are as good, and stage 2 does most of the work.
//   - A constant for the window. The marks depend on the window. A node with a neighbor
//     outside its window waits for stage 2. So a window of another size marks some other
//     nodes. With one value, the same in both builds, a network has the same reduced graph on
//     every machine and with any count of threads. So the window is not computed from the
//     count of threads.
//     The window is not a parameter of create_reduction() either, because no other value gave a
//     gain that is worth an option. The time of the star-mesh marks was measured with windows of
//     256 to 65,536 nodes, on five networks of 10,000 to 570,000 nodes, with 8 logical
//     processors:
//     - With 4,096, three networks had their shortest time.
//     - One network of 10,000 nodes took 17 % less time with 2,048. The network of 570,000
//       nodes took 7 % less time with 8,192 or 16,384, and its create_reduction() took the same
//       time.
//     - A window of 256 took 9 to 39 % more time than 4,096: stage 2 has more nodes.
//     - A window of 16,384 took 1.7 to 2 times the time of 4,096 on the networks of 10,000 to
//       15,000 nodes: such a network is then one window, and one thread does all the work.
//     - The best window did not follow the node count of the network, so no rule computes
//       the window from this count.
//     - A build that read the window at each call took the same time as the constant. So the
//       time of a read is not the reason for a constant.

// NODE_COUNT_OF_WINDOW is the node count of a window of stage 1. WHY THESE VALUES
// says why it is a constant and why it has this value. helpers/node_marking.py holds
// the same value, because the two builds give the same marks only with the same window.
inline constexpr int32_t NODE_COUNT_OF_WINDOW = 4096;

// ThreadContextForNodeMarking holds the memory that the passes of one thread write. The threads
// write their contexts at the same time, so each context starts on its own cache line of 64
// bytes. A write of one thread then does not slow the threads next to it.
struct alignas(64) ThreadContextForNodeMarking {
    ThreadContextForNeighborsInTheReducedGraph context_for_neighbors_in_the_reduced_graph;
    // These are the roots of the chains that the node at hand would join.
    std::vector<int32_t> chain_root_ids;
};

// NodeIdWindows gives the windows of stage 1. A window is a range of consecutive node ids.
struct NodeIdWindows {
    int32_t node_count;

    int64_t count() const {
        return (static_cast<int64_t>(node_count) + NODE_COUNT_OF_WINDOW - 1) / NODE_COUNT_OF_WINDOW;
    }
    int32_t first_node_id_of(int64_t window_id) const {
        return static_cast<int32_t>(window_id * NODE_COUNT_OF_WINDOW);
    }
    // This function returns the first node id after the window.
    int32_t end_node_id_of(int64_t window_id) const {
        return static_cast<int32_t>(std::min<int64_t>(node_count, (window_id + 1) * NODE_COUNT_OF_WINDOW));
    }
};

// CanReduceNode is the type of the test of a reduction rule. The test reads the in_neighbor_ids
// and the out_neighbor_ids of `node_id` in `neighbors_in_the_reduced_graph`. It may read the
// neighbor ids of other nodes too. `context` gives the test the set of node ids of its thread.
using CanReduceNode = bool (*)(int32_t node_id, const NeighborsInTheReducedGraph& neighbors_in_the_reduced_graph,
                               ThreadContextForNeighborsInTheReducedGraph& context);

// NodeMarking marks the nodes that a reduction rule reduces, for one call of mark_reduced_nodes.
// It holds the marks, the neighbors in the reduced graph and one context for each thread.
// `thread_count` is the count of threads that run the passes inside windows.
// `max_node_count_of_chain` is the limit of a chain, or no value for no limit.
// Each function that runs passes takes the test of these passes as `can_reduce_node`.
class NodeMarking {
public:
    NodeMarking(const CsrGraph& graph, const CsrGraph& inverse_graph, const NodeIdWindows& windows,
                int thread_count, std::optional<int32_t> max_node_count_of_chain)
        : is_reduced(graph.size(), 0),
          graph_(graph),
          inverse_graph_(inverse_graph),
          neighbors_in_the_reduced_graph_(graph, inverse_graph),
          has_changed_neighbors_(graph.size(), 1),
          has_neighbor_outside_its_window_(graph.size(), 0),
          context_of_each_thread_(thread_count) {
        if (max_node_count_of_chain) {
            node_counts_of_chains_.emplace(graph.size(), *max_node_count_of_chain);
        }
        // The threads write the neighbor ids of the nodes, one window for each task.
        run_tasks_on_threads(windows.count(), thread_count, [&](int64_t window_id, int) {
            neighbors_in_the_reduced_graph_.write_neighbor_ids_of_nodes(windows.first_node_id_of(window_id),
                                                                        windows.end_node_id_of(window_id));
        });
    }

    std::vector<uint8_t> is_reduced;

    // This function runs stage 1 of one window. The nodes with a neighbor outside the window
    // stay, and the passes run on its other nodes. `end_node_id` is the first node id after the
    // window. `thread_id` is the id of the thread that runs the window. The passes use its
    // context.
    template <CanReduceNode can_reduce_node>
    void run_passes_inside_the_window(int32_t first_node_id, int32_t end_node_id, int iterations, int thread_id) {
        // Only the thread of this window changes the neighbor ids of its nodes. This thread has
        // marked no node yet. So these neighbor ids are still the slots of the start, in
        // ascending id, and a neighbor outside the window is the first id or the last id.
        const auto has_id_outside = [=](const NeighborIds& neighbor_ids) {
            return neighbor_ids.count != 0 &&
                   (neighbor_ids.first_slot[0] < first_node_id ||
                    neighbor_ids.first_slot[neighbor_ids.count - 1] >= end_node_id);
        };
        for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
            has_neighbor_outside_its_window_[node_id] =
                has_id_outside(neighbors_in_the_reduced_graph_.in_neighbor_ids_of(node_id)) ||
                has_id_outside(neighbors_in_the_reduced_graph_.out_neighbor_ids_of(node_id));
        }
        run_passes<can_reduce_node>(first_node_id, end_node_id, iterations, context_of_each_thread_[thread_id]);
    }

    // This function runs stage 2. The nodes with a neighbor outside their window get
    // has_changed_neighbors set, and the passes run over all the nodes. Stage 2 runs on the
    // calling thread. run_tasks_on_threads gives the calling thread the id 0, so stage 2 uses
    // context 0. The other threads end before stage 2 starts, so no other thread uses context 0.
    template <CanReduceNode can_reduce_node>
    void run_passes_over_all_nodes(int iterations) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            if (has_neighbor_outside_its_window_[node_id]) {
                has_neighbor_outside_its_window_[node_id] = 0;
                has_changed_neighbors_[node_id] = 1;
            }
        }
        run_passes<can_reduce_node>(0, static_cast<int32_t>(is_reduced.size()), iterations,
                                    context_of_each_thread_[0]);
    }

    // This function runs the passes of a later test of the reduction rule, after stage 2. Every
    // node that is not marked gets has_changed_neighbors set, because the test has changed. The
    // passes then run over all the nodes, on the calling thread, with context 0.
    template <CanReduceNode can_reduce_node>
    void run_passes_with_later_test(int iterations) {
        for (size_t node_id = 0; node_id < is_reduced.size(); ++node_id) {
            has_changed_neighbors_[node_id] = !is_reduced[node_id];
        }
        run_passes<can_reduce_node>(0, static_cast<int32_t>(is_reduced.size()), iterations,
                                    context_of_each_thread_[0]);
    }

private:
    // This function runs the passes over the nodes with has_changed_neighbors set, from
    // `first_node_id` to `end_node_id`. `end_node_id` is the first node id after the range.
    // `context` is the context of the thread that runs the passes.
    template <CanReduceNode can_reduce_node>
    void run_passes(int32_t first_node_id, int32_t end_node_id, int iterations, ThreadContextForNodeMarking& context) {
        for (int pass_count = 0; pass_count != iterations; ++pass_count) {
            bool has_marked = false;
            for (int32_t node_id = first_node_id; node_id < end_node_id; ++node_id) {
                if (!has_changed_neighbors_[node_id]) {
                    // memchr finds the next node with changed neighbors, a block of bytes at a time.
                    const void* const next = std::memchr(has_changed_neighbors_.data() + node_id, 1,
                                                         static_cast<size_t>(end_node_id - node_id));
                    if (next == nullptr) {
                        break;
                    }
                    node_id = static_cast<int32_t>(static_cast<const uint8_t*>(next) - has_changed_neighbors_.data());
                }
                // 1. The pass clears has_changed_neighbors of the node.
                has_changed_neighbors_[node_id] = 0;
                // 2. and 3. The test of the rule, then the limit of the chain.
                if (!has_neighbor_outside_its_window_[node_id] &&
                    can_reduce_node(node_id, neighbors_in_the_reduced_graph_,
                                    context.context_for_neighbors_in_the_reduced_graph) &&
                    (!node_counts_of_chains_ ||
                     node_counts_of_chains_->try_to_join_node_to_chains_of_its_neighbors(
                         node_id, graph_, inverse_graph_, is_reduced, context.chain_root_ids))) {
                    is_reduced[node_id] = 1;
                    neighbors_in_the_reduced_graph_.replace_marked_node_by_its_neighbors(
                        node_id, context.context_for_neighbors_in_the_reduced_graph,
                        [this](int32_t neighbor_id) { has_changed_neighbors_[neighbor_id] = 1; });
                    has_marked = true;
                }
            }
            if (!has_marked) {
                return;
            }
        }
    }

    const CsrGraph& graph_;
    const CsrGraph& inverse_graph_;
    NeighborsInTheReducedGraph neighbors_in_the_reduced_graph_;
    std::vector<uint8_t> has_changed_neighbors_;
    std::vector<uint8_t> has_neighbor_outside_its_window_;
    std::optional<NodeCountsOfChains> node_counts_of_chains_;
    std::vector<ThreadContextForNodeMarking> context_of_each_thread_;
};

// This function returns one mark for each node, as a byte: 1 for a node that passes a test of a
// reduction rule. `first_test` runs in the two stages, then each test of `later_tests` runs its
// passes, in their order. `inverse_graph` holds the edges of `graph` reversed. `iterations` is
// the largest count of passes of each stage and of each later test, 1 or more, or -1 to run
// passes until one marks no node. `max_node_count_of_chain` is the largest node count of a
// chain, 1 or more, or no value for no limit.
template <CanReduceNode first_test, CanReduceNode... later_tests>
std::vector<uint8_t> mark_reduced_nodes(const CsrGraph& graph, const CsrGraph& inverse_graph, int iterations,
                                          std::optional<int32_t> max_node_count_of_chain) {
    const NodeIdWindows windows{graph.size()};
    const int thread_count = count_threads_for_tasks(windows.count());
    NodeMarking node_marking(graph, inverse_graph, windows, thread_count, max_node_count_of_chain);
    run_tasks_on_threads(windows.count(), thread_count, [&](int64_t window_id, int thread_id) {
        node_marking.run_passes_inside_the_window<first_test>(
            windows.first_node_id_of(window_id), windows.end_node_id_of(window_id), iterations, thread_id);
    });
    node_marking.run_passes_over_all_nodes<first_test>(iterations);
    (node_marking.run_passes_with_later_test<later_tests>(iterations), ...);
    return std::move(node_marking.is_reduced);
}
