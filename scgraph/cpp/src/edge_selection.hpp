#pragma once
#include <cstdint>
#include <span>
#include <utility>
#include <vector>

// select_edges keeps a part of a network: the nodes that the caller flags, and the edges
// between them. It gives the place of each kept node, edge and shape point in the part.
//
// WHAT IT ANSWERS
//   A selection of a part of a network (scgraph/network_assembly/network_selection.py)
//   keeps some nodes, the "kept nodes". Examples are the nodes of some node modes, or the
//   nodes inside a bbox. The selection keeps an edge, a "kept edge", when three things are
//   true:
//   - its origin and its destination are kept nodes;
//   - the caller flags the edge, for example because its class is kept;
//   - its two ends have the same label, when the caller gives labels. A label is the
//     number of the strongly connected component of a node.
//   The kept nodes and the kept edges stay in the order of the network. They are the "part".
//   The "position" of a node, of an edge or of a shape point is its rank in the arrays: the
//   first one has the position 0. Each has a position in the network, and each kept one
//   has a position in the part.
//   Example, used in every part: a network of five nodes. The nodes 0 and 1 are road nodes,
//   the node 2 is a port, the nodes 3 and 4 are sea nodes. The edges are 0 -> 1, 1 -> 0,
//   1 -> 2, 2 -> 3, 3 -> 4, 4 -> 2 and 4 -> 3, at the positions 0 to 6. A part of the road
//   and of the sea keeps the nodes 0, 1, 3 and 4. In the part, they have the positions 0, 1,
//   2 and 3. The part keeps the edges 0 -> 1, 1 -> 0, 3 -> 4 and 4 -> 3. It drops the three
//   edges that leave or reach the port.
//
// WHAT IT READS
//   The arrays of the network, in place. The function does not copy them.
//   - `node_first_edge_ids` and `edge_destination_node_ids` store the edges by origin. The
//     edges of the node u are at the positions node_first_edge_ids[u] to
//     node_first_edge_ids[u + 1] - 1, and edge_destination_node_ids[a] is the destination id
//     of the edge a.
//   - `is_node_kept` holds one byte for each node: 1 for a kept node, 0 for another node.
//   - `is_edge_kept` is empty, or holds one byte for each edge: 0 drops the edge.
//   - `labels` is empty, or holds the label of each node.
//   - `edge_first_shape_point_ids` is empty for a network without edge shapes. In a network
//     with shapes, the shape of the edge a is the shape points at the positions
//     edge_first_shape_point_ids[a] to edge_first_shape_point_ids[a + 1] - 1.
//   - `edge_has_reversed_shape` is empty, or holds one byte for each edge: 1 for an edge
//     that reads the shape of its reverse edge backwards (reversed_shapes.hpp).
//   Example: node_first_edge_ids = [0, 1, 3, 4, 5, 7],
//   edge_destination_node_ids = [1, 0, 2, 3, 4, 2, 3], is_node_kept = [1, 1, 0, 1, 1], and
//   edge_first_shape_point_ids = [0, 1, 3, 5, 7, 7, 8, 9]. The shape of the edge 1 is the
//   shape points 1 and 2. The edge 4 has no shape point.
//
// WHAT IT RETURNS
//   An EdgeSelection, in three parts.
//   - Three new arrays, for the values that change. `node_first_edge_ids` and
//     `edge_first_shape_point_ids` count kept edges and kept shape points.
//     `edge_destination_node_ids` gives each destination id as a position in the part.
//   - Three lists of "runs", for the arrays whose values do not change: the points and the
//     ids of the nodes, the weights and the classes of the edges, the shape points. A run
//     (first, last) is a range of consecutive positions of the network, from first to
//     last - 1, that the part keeps. A run that starts where the run before it ends is
//     joined to it. The caller takes the runs from an array of the network. When there is
//     one run, the caller can read it in place, without a copy.
//   Example: the part of the road and of the sea has node_first_edge_ids = [0, 1, 2, 3, 4],
//   edge_destination_node_ids = [1, 0, 3, 2] and edge_first_shape_point_ids = [0, 1, 3, 3, 4].
//   Its node runs are (0, 2) and (3, 5). Its edge runs are (0, 2), (4, 5) and (6, 7): the
//   weights of the part are the weights 0, 1, 4 and 6 of the network. Its shape point runs
//   are (0, 3) and (8, 9).
//   Example: a part of the road alone has one node run, (0, 2), one edge run, (0, 2), and one
//   shape point run, (0, 3). The caller reads every array of the road in place.
//   - A list of the kept edges with a reversed shape whose reverse edge the part drops. Only
//     `is_edge_kept` can drop such a reverse edge, because its two ends are the ends of the
//     edge. Each item is the position of the edge in the part, and the position of its
//     reverse edge in the network. The caller gives each of these edges its own shape
//     points, so that it keeps its shape.
//   Example: in another network, the edge 1 -> 0 reads the shape of the edge 0 -> 1
//   backwards. With is_edge_kept = [0, 1, 1, 1, 1, 1, 1], the part drops the edge 0 -> 1. The
//   list then holds (0, 0): the edge 1 -> 0 is the edge 0 of the part, and its reverse edge
//   is the edge 0 of the network.
//
// HOW IT RUNS
//   1. Give their positions to the kept nodes. One pass over `is_node_kept` writes the
//      position in the part of each kept node, and -1 for a dropped node. It adds each kept
//      node to the node runs.
//   2. Visit the edges of each kept node, in the order of the network. For a kept edge,
//      write the position of its destination, add the position of the edge to the edge
//      runs, and add the positions of its shape points to the shape point runs. For a kept
//      edge with a reversed shape, find its reverse edge as reversed_shapes.hpp does, and list
//      it when is_edge_kept drops it. After the edges of a node, write the number of kept
//      edges so far as the next first edge id.
//   Example: step 1 writes the positions [0, 1, -1, 2, 3]. Step 2 drops the edge 1 -> 2,
//   because the position of the port is -1. It keeps the edge 3 -> 4 and writes the
//   destination id 3. With is_edge_kept = [1, 1, 1, 1, 1, 1, 0], step 2 also drops 4 -> 3.
//   With labels = [0, 0, 1, 2, 3], it drops 3 -> 4 and 4 -> 3, because their two ends have
//   two labels.
//
// WHY THE RESULT IS RIGHT
//   The kept nodes get the positions 0, 1, 2 and so on, in the order of the network. So the
//   position of each destination is the number of kept nodes before it, as in the part.
//   The visit follows the order of the network. The kept edges of a node are written
//   together, in their order, and the values of `node_first_edge_ids` written after each
//   node delimit them.
//   The arrays may come from a mapped file that nothing has checked. Each value is checked
//   before it is used as a position, so a damaged file throws std::invalid_argument and no
//   memory outside the arrays is read. The caller checks the lengths of the other arrays,
//   and that the last value of edge_first_shape_point_ids is the number of shape points of
//   the network.
//   Example: with edge_destination_node_ids = [1, 0, 9, 3, 4, 2, 3], a part of the road
//   throws at the edge 2, because the network has no node 9.

// A list of runs. The run (first, last) holds the positions first to last - 1.
using Runs = std::vector<std::pair<int64_t, int64_t>>;

struct EdgeSelection {
    // The kept edges of the node at the position u of the part are at the positions
    // node_first_edge_ids[u] to node_first_edge_ids[u + 1] - 1 of the part
    std::vector<int32_t> node_first_edge_ids;
    // The destination id of each kept edge, as a position in the part
    std::vector<int32_t> edge_destination_node_ids;
    // The shape of each kept edge, as positions in the kept shape points; empty for a
    // network without shapes
    std::vector<int32_t> edge_first_shape_point_ids;
    // The positions in the network of the kept nodes, of the kept edges and of their shape
    // points
    Runs node_runs;
    Runs edge_runs;
    Runs shape_point_runs;
    // Each kept edge with a reversed shape whose reverse edge the part drops: its position in
    // the part, and the position of its reverse edge in the network
    std::vector<std::pair<int64_t, int64_t>> edges_with_dropped_reverse_edge;
};

EdgeSelection select_edges(std::span<const int32_t> node_first_edge_ids,
                           std::span<const int32_t> edge_destination_node_ids,
                           std::span<const uint8_t> is_node_kept,
                           std::span<const uint8_t> is_edge_kept,
                           std::span<const int32_t> labels,
                           std::span<const int32_t> edge_first_shape_point_ids,
                           std::span<const uint8_t> edge_has_reversed_shape);

// flag_edges_between_flagged_nodes finds the edges that stay inside a set of nodes. A selection
// asks for example: which edges are between two road nodes? The caller "flags" each node of the
// set: it gives the byte 1 to this node, and the byte 0 to each other node.
//
// The function returns one byte for each edge of the network. An edge gets 1 when its origin and
// its destination are both flagged. Any other edge gets 0.
//   Example: in the network of select_edges above, the road nodes 0 and 1 are flagged, so
//   is_node_flagged = [1, 1, 0, 0, 0]. The edges 0 -> 1 and 1 -> 0 get 1. The edge 1 -> 2 gets 0,
//   because the port 2 is not flagged. The four edges between the port and the sea also get 0.
//
// `labels` is empty, or holds the label of each node, as in select_edges: the number of its
// strongly connected component. With labels, the two ends of the edge must also be in one
// component.
//   Example: with labels = [0, 5, 1, 2, 3], the nodes 0 and 1 are in two components. So the edges
//   0 -> 1 and 1 -> 0 get 0 too.
//
// A damaged file throws std::invalid_argument for a wrong first edge id, and std::out_of_range
// for an edge to a missing node.
std::vector<uint8_t> flag_edges_between_flagged_nodes(std::span<const int32_t> node_first_edge_ids,
                                                      std::span<const int32_t> edge_destination_node_ids,
                                                      std::span<const uint8_t> is_node_flagged,
                                                      std::span<const int32_t> labels);

// flag_nodes_with_an_open_edge finds the nodes that a vehicle can leave. `edge_is_open` holds one
// byte for each edge: 1 when the vehicle may take the edge, and 0 otherwise. The function returns
// one byte for each node: 1 when an open edge leaves it, and 0 otherwise. The start of a route can
// then snap only to a node that the vehicle can leave.
//   Example: in the network of select_edges above, a car may take the edges 0 -> 1 and 1 -> 0, and
//   no edge of the port or of the sea: edge_is_open = [1, 1, 0, 0, 0, 0, 0]. The function returns
//   [1, 1, 0, 0, 0].
//
// A damaged file throws std::invalid_argument for a wrong first edge id.
std::vector<uint8_t> flag_nodes_with_an_open_edge(std::span<const int32_t> node_first_edge_ids,
                                                  std::span<const uint8_t> edge_is_open);
