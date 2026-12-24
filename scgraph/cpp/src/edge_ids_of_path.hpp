#pragma once
#include <cstdint>
#include <span>
#include <stdexcept>
#include <string>
#include <vector>

// find_edge_ids_of_path gives the id of each edge of a path in one call. A geograph calls it
// to add the weights of its metrics along the path of a route, and to list the edges of a path.
//
// WHAT IT ANSWERS
//   A "path" is the list of the node ids that a route visits, in its order. For each two
//   consecutive nodes u and v of the path, the function returns the id of the edge from u to v.
//   A graph has one edge from u to v at most. The function throws std::invalid_argument, a
//   ValueError in Python, when the network has no edge from u to v or when u is not a node.
//
// HOW THE EDGES ARE STORED
//   `node_first_edge_ids` and `edge_destination_node_ids` store the edges by origin. The edges
//   of the node u have the ids node_first_edge_ids[u] to node_first_edge_ids[u + 1] - 1.
//   Example: node_first_edge_ids = [0, 2, 3, 4] and edge_destination_node_ids = [1, 2, 0, 0].
//   The node 0 has the edge 0 to the node 1 and the edge 1 to the node 2. The node 1 has the
//   edge 2 to the node 0.
//
// HOW IT RUNS
//   For each two consecutive nodes u and v, the function reads the edges of u in the order of
//   their ids. It keeps the first edge whose destination is v.
//   Example: the path [1, 0, 2] gives the edge ids [2, 1].
inline std::vector<int32_t> find_edge_ids_of_path(std::span<const int32_t> node_first_edge_ids,
                                                  std::span<const int32_t> edge_destination_node_ids,
                                                  std::span<const int64_t> path) {
    const int64_t node_count = (int64_t)node_first_edge_ids.size() - 1;
    std::vector<int32_t> edge_ids;
    edge_ids.reserve(path.empty() ? 0 : path.size() - 1);
    for (size_t index_in_path = 0; index_in_path + 1 < path.size(); ++index_in_path) {
        const int64_t origin_id = path[index_in_path];
        const int64_t destination_id = path[index_in_path + 1];
        int32_t edge_id = -1;
        if (0 <= origin_id && origin_id < node_count) {
            const int32_t end_edge_id = node_first_edge_ids[origin_id + 1];
            for (int32_t candidate_edge_id = node_first_edge_ids[origin_id]; candidate_edge_id < end_edge_id;
                 ++candidate_edge_id) {
                if (edge_destination_node_ids[candidate_edge_id] == destination_id) {
                    edge_id = candidate_edge_id;
                    break;
                }
            }
        }
        if (edge_id == -1)
            throw std::invalid_argument("The geograph has no edge from node " + std::to_string(origin_id) +
                                        " to node " + std::to_string(destination_id));
        edge_ids.push_back(edge_id);
    }
    return edge_ids;
}
