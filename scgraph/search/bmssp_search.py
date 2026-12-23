"""The search of `Graph.bmssp`, with the solvers of the library bmsspy.

What the search answers. BMSSP (Bounded Multi-Source Shortest Path, Duan et al.,
2025) finds the shortest distance from a set of origin nodes to every node. The
library bmsspy has two solvers of it: `BmsspC`, compiled, and `Bmssp`, in pure
Python. Both builds of scgraph take the method `bmssp` of this module. So both
use `BmsspC` when bmsspy has its compiled extension, and `Bmssp` otherwise.
bmsspy is an optional dependency: `pip install "scgraph[bmssp]"`. This module
imports it at the first call of `bmssp`, so `import scgraph` does not load it.

How the data is stored. A solver holds its own copy of the graph, which bmsspy
reads from a list of dicts {node id: weight}. A call of `solve` does not change
the solver, so one solver answers every search on one state of the graph. For
each graph, this module keeps one entry: the key of the state of the graph, the
solver, and the count of the nodes that the solver searches. The entry holds no
other copy of the graph. After a change of the graph, the key changes, and the
next search builds a new solver. On a reduced graph, the solver holds the kept
graph of the deepest level: its kept nodes, with the ids 0 to K-1, and the
edges of the reduced graph between them.

How a search goes. bmsspy starts every origin node at the distance 0, and takes
one destination node or none. A search of scgraph can give each origin node a
start distance and each destination node an exit distance. With one origin
node, the kept solver searches from it, and the search adds its start distance
back to the weight. With several origin nodes, the search builds a solver for
this search only, because the pure-Python solver of bmsspy does not handle
several origin nodes. This solver reads a new copy of the graph with one more
node, the source. The source has an edge to each origin node, and the
weight of the edge is the start distance of the origin node. The search then
starts at the source alone. With one destination node, the call of `solve` gets
this node, and bmsspy builds the path. With several destination nodes, the call
gets no destination node. The search then reads the distance of each
destination node, and builds the path from the predecessors.

Example: on a reduced graph, the origin is a reduced node at 2 km from the kept
node 4 and at 5 km from the kept node 9. The destination is the kept node 7.
The shortest distance from the node 4 to the node 7 is 10 km, and from the node
9 to the node 7 it is 6 km. The graph has K = 100 kept nodes, so the source is
the node 100, with the edges {4: 2, 9: 5}. The search runs `solve({100}, 7)`.
The route through the node 4 measures 2 + 10 = 12 km and the route through the
node 9 measures 5 + 6 = 11 km. So bmsspy returns the path [100, 9, ..., 7] with
the weight 11 km, and the search removes the source from the path.

Why the result is right. Every route from the source starts with the edge to
one origin node, whose weight is the start distance of this node. So the
shortest route from the source is the shortest route from any origin node, its
start distance included. The search adds the exit distance of each destination
node and keeps the smallest sum. The docstring of `bmssp` gives how bmsspy
rounds the weights.
"""

import weakref
from math import inf, isfinite

from scgraph.search.errors import NOT_CONNECTED_MESSAGE, PathNotFoundError
from scgraph.search.graph_reducer import algorithm
from scgraph.search.graph_utils import _active_kept_search, check_node_input

# The solver entry of each graph: the key of the state of the graph that built
# the solver, the solver, and the count of the nodes that it searches. A C++
# `Graph` accepts no new attribute, so the entries stay here. An entry goes away
# with its graph.
_solver_entry_of_graph = weakref.WeakKeyDictionary()


# bmsspy counts a distance in units of 1e-6, in a signed 64-bit integer. The largest
# count is 2**63 - 1, which is a distance of 9.22e12.
_MAX_DISTANCE = 9.2e12


def drop_solver_of(graph: object) -> None:
    """Drop the solver of `graph`. The pure-Python `Graph` calls this function in
    `reset_cache()`: it has no count of its changes."""
    _solver_entry_of_graph.pop(graph, None)


def _import_bmsspy() -> tuple:
    # bmsspy 2.2 and older have no `BmsspC` and no `has_cpp`: they raise the
    # same ImportError as a missing bmsspy.
    try:
        from bmsspy import Bmssp, BmsspC, has_cpp
    except ImportError as error:
        raise ImportError(
            "Graph.bmssp needs the library bmsspy 2.4 or later. Install it with "
            '`pip install "scgraph[bmssp]"`.'
        ) from error
    return Bmssp, BmsspC, has_cpp


def _read_graph_with_finite_weights(
    graph: object, is_kept_search: bool
) -> tuple[list[dict], int]:
    # Return the graph that a solver of bmsspy reads, and the count of the nodes
    # of `graph`. bmsspy cannot round an infinite weight, so the graph has no
    # edge of infinite weight: no route uses such an edge. bmsspy also needs 2
    # nodes or more, so the graph gets nodes without edges, which change no
    # route. With a negative weight, the search of bmsspy does not end.
    # The C++ `search_graph` is a view, and bmsspy reads a list only.
    edges_of_nodes = list(
        graph._kept_graph if is_kept_search else graph.search_graph
    )
    has_infinite_weight = False
    for edges in edges_of_nodes:
        for weight in edges.values():
            if not weight >= 0:
                raise ValueError(
                    "Graph.bmssp needs edge weights of 0 or more: the graph has"
                    f" an edge of weight {weight:g}. For a graph with a negative"
                    " weight, use Graph.bellman_ford or Graph.dijkstra_negative."
                )
            has_infinite_weight = has_infinite_weight or weight == inf
    graph_with_finite_weights = edges_of_nodes
    if has_infinite_weight:
        graph_with_finite_weights = [
            {node_id: w for node_id, w in edges.items() if isfinite(w)}
            for edges in edges_of_nodes
        ]
    node_count = len(edges_of_nodes)
    if node_count < 2:
        graph_with_finite_weights = graph_with_finite_weights + [{}] * (
            2 - node_count
        )
    return graph_with_finite_weights, node_count


def _check_largest_distance(graph_with_finite_weights: list[dict]) -> None:
    # A shortest route leaves each node at most once. So no distance is above the
    # sum of the largest weight of each node.
    if (
        sum(
            max(edges.values(), default=0)
            for edges in graph_with_finite_weights
        )
        > _MAX_DISTANCE
    ):
        raise ValueError(
            "Graph.bmssp needs a graph without a very large weight: the largest"
            " weight of the edges of each node, summed over the nodes, must be"
            f" {_MAX_DISTANCE:g} or less. To close an edge, give it an infinite"
            " weight."
        )


def _get_or_build_solver(
    graph: object,
    caller_graph: object,
    is_kept_search: bool,
    use_constant_degree_graph: bool,
) -> tuple:
    # Return the solver of `graph` and the count of the nodes it searches. On a
    # reduced graph, `graph` is the deepest level, and the C++ build gives a new
    # Python object for it at each call. So the solver stays with the graph of
    # the user, `caller_graph`: its reduction fixes the deepest level. The C++
    # `Graph` counts its changes in `_change_count`, which also grows when the
    # graph gets or loses a reduction. The pure-Python `Graph` drops the entry
    # in `reset_cache()` instead.
    solver_rebuild_key = (
        getattr(caller_graph, "_change_count", None),
        use_constant_degree_graph,
    )
    entry = _solver_entry_of_graph.get(caller_graph)
    if entry is None or entry[0] != solver_rebuild_key:
        python_solver_class, compiled_solver_class, has_cpp = _import_bmsspy()
        graph_with_finite_weights, node_count = _read_graph_with_finite_weights(
            graph, is_kept_search
        )
        _check_largest_distance(graph_with_finite_weights)
        # bmsspy defines `BmsspC` without its compiled extension too, as a
        # class that raises when it is created.
        solver_class = (
            compiled_solver_class if has_cpp() else python_solver_class
        )
        solver = solver_class(
            graph=graph_with_finite_weights,
            use_constant_degree_graph=use_constant_degree_graph,
        )
        entry = (solver_rebuild_key, solver, node_count)
        _solver_entry_of_graph[caller_graph] = entry
    return entry[1], entry[2]


@algorithm(_use_kept_graph=True)
def _search_with_bmsspy(
    self,
    origin_id: int | set[int] | dict[int, int | float],
    destination_id: int | set[int] | dict[int, int | float],
    use_constant_degree_graph: bool,
    weight_only: bool,
    caller_graph: object,
) -> dict:
    # The module docstring gives the steps. `run_with_reduced` sets
    # `_active_kept_search` when the search reads the kept graph.
    is_kept_search = getattr(_active_kept_search, "graph", None) is self
    solver, node_count = _get_or_build_solver(
        self, caller_graph, is_kept_search, use_constant_degree_graph
    )
    start_distances = check_node_input(origin_id, node_count, "Origin")
    exit_distances = check_node_input(destination_id, node_count, "Destination")
    destination_id_for_solve = (
        next(iter(exit_distances)) if len(exit_distances) == 1 else None
    )
    start_distance = next(iter(start_distances.values()))
    origin_ids_for_solve = set(start_distances)
    # The pure-Python solver of bmsspy does not handle several origin nodes.
    # From the source, the search has one origin node.
    has_source = len(start_distances) > 1
    if has_source:
        graph_with_finite_weights, _ = _read_graph_with_finite_weights(
            self, is_kept_search
        )
        origin_ids_for_solve = {len(graph_with_finite_weights)}
        source_edges = {
            node_id: distance
            for node_id, distance in start_distances.items()
            if isfinite(distance)
        }
        graph_with_source = graph_with_finite_weights + [source_edges]
        _check_largest_distance(graph_with_source)
        solver = type(solver)(
            graph=graph_with_source,
            use_constant_degree_graph=use_constant_degree_graph,
        )
        start_distance = 0
    try:
        output = solver.solve(origin_ids_for_solve, destination_id_for_solve)
    # bmsspy raises an Exception (a RuntimeError from `BmsspC`) when no path
    # joins the origin nodes to the destination node.
    except Exception as error:  # noqa: BLE001
        if "not connected" not in str(error):
            raise
        raise PathNotFoundError(NOT_CONNECTED_MESSAGE) from None
    distances = output["distance_matrix"]
    # `Bmssp` gives Decimal("Infinity") for a node that it does not reach.
    best_destination_id = min(
        exit_distances,
        key=lambda node_id: float(distances[node_id]) + exit_distances[node_id],
    )
    # `float` for the same reason: a Decimal and a float do not add.
    best_weight = (
        start_distance
        + float(distances[best_destination_id])
        + exit_distances[best_destination_id]
    )
    if best_weight == inf:
        raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
    if weight_only:
        return {"path": [], "weight": best_weight}
    path = output["path"]
    if path is None:
        predecessor_ids = output["predecessor"]
        path = [best_destination_id]
        while predecessor_ids[path[-1]] != -1:
            path.append(predecessor_ids[path[-1]])
        path.reverse()
    return {"path": path[1:] if has_source else path, "weight": best_weight}


def bmssp(
    self,
    origin_id: int | set[int] | dict[int, int | float],
    destination_id: int | set[int] | dict[int, int | float],
    use_constant_degree_graph: bool = False,
    weight_only: bool = False,
) -> dict:
    """
    Function:

    - Identify the shortest path between two nodes in a sparse network graph using the bmsspy package

    - This is a wrapper for the bmsspy package
        - https://github.com/connor-makowski/bmsspy
        - bmsspy is an optional dependency: `pip install "scgraph[bmssp]"`. Without it, this method raises `ImportError`
        - Both builds of scgraph use the compiled solver of bmsspy (`BmsspC`) when bmsspy has its C++ extension, and its pure-Python solver (`Bmssp`) otherwise
        - The first call builds a solver, which holds its own copy of the graph (of the kept graph on a reduced graph). The graph keeps the solver, and its memory, until the next call after a change of the graph, or until the graph is deleted. `reset_cache()` drops it in the pure-Python build, but not in the C++ build
        - bmsspy rounds each weight and each distance to 6 decimals. So a weight of a path can differ from the weight that `dijkstra` gives by up to 5e-7 for each edge of the path, and a weight below 5e-7 counts as 0
        - bmsspy cannot count a distance above 9.2e12. So this method raises a `ValueError` when the largest weight of the edges of each node, summed over the nodes, is above this limit. With several origin nodes, the largest start distance counts too. An infinite weight does not count: it closes its edge
        - With several origin nodes, the call builds one more solver for itself only, from a copy of the graph, because the pure-Python solver of bmsspy does not handle several origin nodes

    - Return a dictionary of various path information including:
        - `path`: A list of node ids in the order they are visited
        - `weight`: The weight of the path: the sum of the weights of its edges

    Required Arguments:

    - `origin_id`
        - Type: int | set[int] | dict[int, int | float]
        - What: The id(s) of the origin node(s) (with optional starting distances) from the graph dictionary to start the shortest path from
    - `destination_id`
        - Type: int | set[int] | dict[int, int | float]
        - What: The id(s) of the destination node(s) (with optional exit distances) from the graph dictionary to end the shortest path at

    Optional Arguments:

    - `use_constant_degree_graph`
        - Type: bool
        - What: Whether to convert the graph to a constant degree 2 graph prior to running the bmsspy algorithm
        - Note: The search is slower with the conversion. With the conversion, bmsspy 2.4 can return a path with a step that is not an edge of the graph, with the right length
        - Default: False
    - `weight_only`
        - Type: bool
        - What: If True, the search builds no path. The result holds the weight and an empty `path`.
        - Default: False
    """
    # The import comes first: a query inside one chain of a reduced graph runs
    # no search of bmsspy, and it must raise the same error without bmsspy.
    _import_bmsspy()
    return _search_with_bmsspy(
        self,
        origin_id,
        destination_id,
        use_constant_degree_graph=use_constant_degree_graph,
        weight_only=weight_only,
        caller_graph=self,
    )


# `list_graph_algorithms` lists the methods with this mark.
bmssp._is_graph_algorithm = True
