"""Shortest paths on a 2D grid of cells, some of them blocked.

`GridGraph` turns a grid into a `Graph`. A node is a cell, and an edge is an allowed move
to a nearby cell (`conn_data`, by default the 8 neighbours). A move is refused when the
moving `shape` would cross a blocked cell. `get_route` connects each end point
to a nearby cell that has moves, and runs a search of `Graph` (`dijkstra_buckets` by
default). Users reach it through `scgraph.GridGraph`.
"""

from collections.abc import Callable, Sequence
from functools import partial
from typing import Literal
from scgraph.infrastructure.files import write_atomically, write_json
from scgraph.search.graph_backend import Graph
from scgraph.search.graph_utils import (
    check_search_result_has_weight,
    list_graph_algorithms,
    supports_weight_only,
)
from math import ceil, floor
import io
import operator
import os
import pickle
import zlib


class _GridFileUnpickler(pickle.Unpickler):
    """Reads the pickle of a grid file without running code of the file.

    A pickle can name any function of Python, and `pickle.loads` calls it. A grid
    file holds lists, tuples, dicts, texts and numbers only. The pickle format
    writes them without a name, except `list`: the C++ `graph` is saved with it.
    """

    def find_class(self, module: str, name: str) -> type:
        if (module, name) == ("builtins", "list"):
            return list
        raise pickle.UnpicklingError(
            f"the file names {module}.{name}, which no grid holds"
        )


class GridGraph:
    def __init__(
        self,
        x_size: int,
        y_size: int,
        blocks: list[tuple[int, int]],
        shape: list[tuple[int | float, int | float]] | None = None,
        add_exterior_walls: bool = True,
        conn_data: list[tuple[int, int, float]] | None = None,
    ) -> None:
        """
        Initializes a GridGraph object.

        Required Arguments:

        - `x_size`
            - Type: int
            - What: The size of the grid in the x direction
        - `y_size`
            - Type: int
            - What: The size of the grid in the y direction
        - `blocks`
            - Type: list of tuples
            - What: A list of tuples representing the coordinates of the blocked cells

        Optional Arguments:

        - `shape`
            - Type: list of tuples
            - What: A list of tuples representing the shape of the moving object relative to the object location in the grid
            - Default: [(0, 0), (0, 1), (1, 0), (1, 1)]
            - Example: [(0, 0), (0, 1), (1, 0), (1, 1)]
                - Note: This would form a square of size 1x1
                - Assuming the grid location is at (0,0) the square takes up the grid space between (0, 0) and (1, 1)
                - Assumint the grid location is at (1,1) the square takes up the grid space between (1, 1) and (2, 2) with the same shape
            - Note: This shape is used to determine which connections are allowed when passing through the grid.
                - For example
                    - The shape is a square of size 1x1
                    - The location of the square is (0, 0)
                    - There is a blocked cell at (0, 1)
                    - There is a potential connection to (1, 1), (0, 1), and (1, 0)
                    - The square can not move to (1, 1) as it would collide with the blocked cell at (0, 1)
                      - This is because the square would pass partly through the blocked cell on its way to (1, 1)
                      - To achieve the same result, it can move to (1, 0) and then up to (1, 1) taking extra time / distance
        - `add_exterior_walls`
            - Type: bool
            - What: Whether to add exterior walls to the grid
            - Default: True
        - `conn_data`
            - Type: list of tuples
            - What: A list of tuples representing movements allowed in the grid
                - Each tuple should contain three values: (x_offset, y_offset, distance)
                - x_offset: The x offset from the current cell
                - y_offset: The y offset from the current cell
                - distance: The distance to the connected cell
            - Default: [(0, 1, 1), (1, 0, 1), (0, -1, 1), (-1, 0, 1), (1, 1, sqrt(2)), (-1, -1, sqrt(2)), (1, -1, sqrt(2)), (-1, 1, sqrt(2))]
                - Note: If None, the default connection data will be used
                - Note: This includes 8 directions, 4 cardinal and 4 diagonal
                - Cardinal directions are 1 unit away, diagonal directions are sqrt(2) units away
        """
        # Validate the inputs
        sizes = []
        for name, value in (("x_size", x_size), ("y_size", y_size)):
            if isinstance(value, bool):
                raise TypeError(f"{name} must be an integer, not {value!r}")
            try:
                size = operator.index(value)
            except TypeError:
                raise TypeError(
                    f"{name} must be an integer, not {value!r}"
                ) from None
            if size <= 0:
                raise ValueError(f"{name} must be greater than 0, not {size}")
            sizes.append(size)
        x_size, y_size = sizes

        self.x_size = x_size
        self.y_size = y_size
        self.blocks = list(blocks)
        self.add_exterior_walls = add_exterior_walls

        # Update the blocks if add_exterior_walls is True
        # This is done by adding all the cells in the first and last row and column
        if add_exterior_walls:
            self.blocks += [
                (x, y) for x in range(x_size) for y in [0, y_size - 1]
            ] + [(x, y) for x in [0, x_size - 1] for y in range(y_size)]

        # If shape is None, set the default shape
        if shape is None:
            self.shape = [(0, 0), (0, 1), (1, 0), (1, 1)]
        else:
            self.shape = shape

        # If conn_data is None, set the default connection data
        if conn_data is None:
            sqrt_2 = 1.4142
            self.conn_data = [
                (-1, -1, sqrt_2),
                (-1, 0, 1),
                (-1, 1, sqrt_2),
                (0, -1, 1),
                (0, 1, 1),
                (1, -1, sqrt_2),
                (1, 0, 1),
                (1, 1, sqrt_2),
            ]
        else:
            self.conn_data = conn_data

        graph = self._create_graph()
        self.nodes = [
            (idx % self.x_size, idx // self.x_size) for idx in range(len(graph))
        ]
        self.graph_object = Graph(graph)

    @property
    def graph(self) -> Sequence[dict[int, int | float]]:
        """
        The edges of each cell, as `graph_object.graph` gives them. Item i is a dict
        {cell id: distance} of the edges from the cell i.
        With the C++ extension, it is a read-only view (`scgraph/network_model/array_views.py`,
        `NodeEdges`), and each distance is a float.
        In pure Python, it is the list of the graph.
        """
        return self.graph_object.graph

    def get_node_id(self, x: int, y: int) -> int:
        """
        Function:
        - Get the id of the node of a cell in a 2D grid given its x and y coordinates

        Required Arguments:
        - `x`
            - Type: int
            - What: The x coordinate of the cell
        - `y`
            - Type: int
            - What: The y coordinate of the cell

        Returns:

        - `node_id`
            - Type: int
            - What: The id of the node of the cell: `x + y * x_size`
        """
        if not (x >= 0 and x < self.x_size):
            raise ValueError("x coordinate is out of bounds")
        if not (y >= 0 and y < self.y_size):
            raise ValueError("y coordinate is out of bounds")
        return x + y * self.x_size

    def get_x_y(self, node_id: int) -> tuple[int, int]:
        """
        Function:
        - Get the x and y coordinates of a cell in a 2D grid given the id of its node

        Required Arguments:

        - `node_id`
            - Type: int
            - What: The id of the node of the cell

        Returns:
        - `x`
            - Type: int
            - What: The x coordinate of the cell
        - `y`
            - Type: int
            - What: The y coordinate of the cell
        """
        if not (node_id >= 0 and node_id < len(self.graph)):
            raise ValueError("node_id is out of bounds")
        return node_id % self.x_size, node_id // self.x_size

    def _get_relative_shape_offsets(
        self,
        shape: list[tuple[int | float, int | float]],
        x_off: int,
        y_off: int,
    ):
        """
        Returns the list of (x, y) integer grid cells that the shape overlaps
        as it moves from (0, 0) to (x_off, y_off).
        """
        # Get bounding box of the shape at start and end positions
        xs = [coord[0] for coord in shape]
        ys = [coord[1] for coord in shape]

        # Calculate the 1d overlaps in x and y directions
        x_cells = list(
            range(floor(min(xs) + min(0, x_off)), ceil(max(xs) + max(0, x_off)))
        )
        y_cells = list(
            range(floor(min(ys) + min(0, y_off)), ceil(max(ys) + max(0, y_off)))
        )

        # Combine to get 2D cell overlaps
        result = set()
        for x_key in x_cells:
            for y_key in y_cells:
                result.add((x_key, y_key))

        # Remove untouched cells if moving diagonally
        if x_off != 0 and y_off != 0:
            slope = y_off / x_off

            # Find min and max vertex given the slope
            orthogonal = -1 / slope  # Compute orthogonal slope
            # Define direction projections (a normalized direction vector, but without the linear algebra)
            # Note: Technically normalized length is (1**2 + orthogonal**2)**.5, but we avoid the extra square for performance
            length = (1 + orthogonal**2) ** 0.5
            projections = [
                x * 1.0 / length + y * orthogonal / length for x, y in shape
            ]
            # Return the min and max verticies
            min_vertex = shape[
                min(enumerate(projections), key=lambda x: x[1])[0]
            ]
            max_vertex = shape[
                max(enumerate(projections), key=lambda x: x[1])[0]
            ]
            if slope > 0:
                min_vertex, max_vertex = max_vertex, min_vertex

            shape_min_intercept = min_vertex[1] - slope * min_vertex[0]
            shape_max_intercept = max_vertex[1] - slope * max_vertex[0]

            ltx_increment, gtx_increment = (1, 0) if slope < 0 else (0, 1)

            remove_cells = []
            for x_cell, y_cell in result:
                cell_min_intercept = y_cell - (slope * (x_cell + gtx_increment))
                cell_max_intercept = (y_cell + 1) - (
                    slope * (x_cell + ltx_increment)
                )

                if not (
                    cell_min_intercept < shape_max_intercept
                    and shape_min_intercept < cell_max_intercept
                ):
                    remove_cells.append((x_cell, y_cell))
            for key in remove_cells:
                result.remove(key)
        # Return the list of offsets
        return list(result)

    def _create_graph(
        self,
    ):
        """
        Function:

        - Create a graph from the grid specifications

        Returns:

        - `graph`
            - Type: list
            - What: The adjacency list representation of the graph
        """
        ####################
        # Create a list of lists to hold all the possible connections in an easy to access/understand format
        ####################

        # Each cell in the list will be a dictionary of connections
        # The keys will be the coordinates of the cell that can be moved to
        # The values will be the distance to that cell
        # This essentially creates a sparse matrix
        graph_matrix = [
            [{} for _ in range(self.x_size)] for _ in range(self.y_size)
        ]
        for y in range(self.y_size):
            for x in range(self.x_size):
                for x_off, y_off, dist in self.conn_data:
                    if (
                        0 <= x + x_off < self.x_size
                        and 0 <= y + y_off < self.y_size
                    ):
                        graph_matrix[y][x][(x + x_off, y + y_off)] = dist

        ####################
        # Remove all connections that would not be possible based on the blocks and the shape
        ####################

        # Create a set of offsets that will be used to help remove connections relative to each blocked cell
        delta_offsets = {
            (x_delta, y_delta): self._get_relative_shape_offsets(
                self.shape, x_delta, y_delta
            )
            for x_delta, y_delta, _ in self.conn_data
        }

        # Loop over all the blocks and remove all connections that would be not possible based on the blocks
        for block in self.blocks:
            # Clear out all connections leaving from the blocked cell
            try:
                x_block, y_block = block
                graph_matrix[y_block][x_block] = {}
            except ValueError:
                raise ValueError(
                    "Each entry of blocks must be an (x, y) pair of "
                    f"integers, not {block!r}"
                ) from None
            except TypeError:
                raise TypeError(
                    "Each entry of blocks must be an (x, y) pair of "
                    f"integers, not {block!r}"
                ) from None
            except IndexError:
                raise ValueError(
                    f"blocks entry {block!r} is outside the grid of "
                    f"{self.x_size} x {self.y_size} cells"
                ) from None
            # Clear out all connections that would be blocked by each movement given the blocked cell and the delta offsets
            # Our delta offsets dictionary essentially tells us which relative cells would be blocked by the moving shape
            for delta, offsets in delta_offsets.items():
                for offset in offsets:
                    x_cell = x_block - offset[0]
                    y_cell = y_block - offset[1]
                    if 0 <= x_cell < self.x_size and 0 <= y_cell < self.y_size:
                        x_move_to = x_cell + delta[0]
                        y_move_to = y_cell + delta[1]
                        graph_matrix[y_cell][x_cell].pop(
                            (x_move_to, y_move_to), None
                        )

        ####################
        # Convert the graph matrix into the very efficient graph format as specified by the scgraph library
        ####################
        # A search visits the edges of a cell in this order, which decides a tie
        # between two paths. The reverse of conn_data gives the paths of release
        # 3.6.0 with the C++ extension on most grids.
        graph = []
        for x_data in graph_matrix:
            for connection_dict in x_data:
                graph.append(
                    {
                        x + y * self.x_size: dist
                        for (x, y), dist in reversed(connection_dict.items())
                    }
                )

        return graph

    def euclidean_heuristic(self, origin_id: int, destination_id: int) -> float:
        """
        Function:

        - Calculate the Euclidean distance between two nodes in the grid graph

        Required Arguments:

        - `origin_id`
            - Type: int
            - What: The id of the origin node
        - `destination_id`
            - Type: int
            - What: The id of the destination node

        Returns:

        - `distance`
            - Type: float
            - What: The Euclidean distance between the two nodes
        """
        origin_location = self.nodes[origin_id]
        destination_location = self.nodes[destination_id]
        return (
            (origin_location[0] - destination_location[0]) ** 2
            + (origin_location[1] - destination_location[1]) ** 2
        ) ** 0.5

    def _get_closest_node_with_connections(
        self,
        x: float,
        y: float,
    ):
        """
        Function:

        - Get the closest node in the graph that has connections

        Required Arguments:

        - `x`
            - Type: int | float
            - What: The x coordinate of the node
        - `y`
            - Type: int | float
            - What: The y coordinate of the node

        Returns:

        - `closest_node_id`
            - Type: int
            - What: The id of the closest node with connections
        - `closest_distance`
            - Type: float
            - What: The distance to the closest node with connections
        """
        x = int(x) if int(x) == x else x
        y = int(y) if int(y) == y else y
        if isinstance(x, int) and isinstance(y, int):
            return self.get_node_id(x, y), 0.0
        closest_node_id = None
        closest_distance = float("inf")
        for x_off, y_off in [(0, 0), (1, 0), (0, 1), (1, 1)]:
            node_x = int(x) + x_off
            node_y = int(y) + y_off
            try:
                node_id = self.get_node_id(node_x, node_y)
            except ValueError:
                continue
            if self.graph[node_id] == {}:
                continue
            distance = ((node_x - x) ** 2 + (node_y - y) ** 2) ** 0.5
            if distance < closest_distance:
                closest_distance = distance
                closest_node_id = node_id
        if closest_node_id is None:
            raise ValueError(
                "No valid adjacent node with connections found for the given coordinates"
            )
        return closest_node_id, closest_distance

    def format_coordinate(
        self,
        coordinate_dict: dict[Literal["x", "y"], int | float],
        output_coordinate_path: str,
    ) -> (
        tuple[int | float, int | float]
        | list[int | float]
        | dict[str, int | float]
    ):
        if output_coordinate_path == "list_of_tuples":
            return (coordinate_dict["x"], coordinate_dict["y"])
        elif output_coordinate_path == "list_of_lists":
            return [coordinate_dict["x"], coordinate_dict["y"]]
        elif output_coordinate_path == "list_of_dicts":
            return {"x": coordinate_dict["x"], "y": coordinate_dict["y"]}
        else:
            raise ValueError("Invalid output_coordinate_path format")

    def get_route(
        self,
        origin: (
            dict[Literal["x", "y"], int | float]
            | tuple[int | float, int | float]
            | list[int | float]
        ),
        destination: (
            dict[Literal["x", "y"], int | float]
            | tuple[int | float, int | float]
            | list[int | float]
        ),
        output_coordinate_path: str = "list_of_tuples",
        output_path: bool = False,
        algorithm_fn: str | Callable = "dijkstra_buckets",
        algorithm_kwargs: dict | None = None,
        length_only: bool = False,
        **kwargs,
    ) -> dict:
        """
        Function:

        - Find the shortest route between two points of the grid
        - The search starts at the closest node with connections to the origin, and ends at the closest node with connections to the destination
            - This is done to increase the likelihood that the pathfinding algorithm can find a valid path
            - If no valid adjacent node is found, an error will be raised

        - Return a dictionary of various path information including:
            - `path`: A list of graph ids in the order they are visited
            - `coordinate_path`: A list of (x, y) tuples in the order they are visited
            - `length`: The length of the path
        - Of two paths with the same length, `contraction_hierarchy` and `tnr` can return another one with the C++ extension than in pure Python

         Required Arguments:

        - `origin`
            - Type: dict of int | float
            - What: A dictionary with the keys 'x' and 'y'
            - Alternatively, a tuple or list of two values (x, y) can be used
        - `destination`
            - Type: dict of int | float
            - What: A dictionary with the keys 'x' and 'y'
            - Alternatively, a tuple or list of two values (x, y) can be used

        Optional Arguments:

        - `output_coordinate_path`
            - Type: str
            - What: The format of the output coordinate path
            - Default: 'list_of_tuples'
            - Options:
                - `list_of_tuples`: A list of tuples with the first value being x and the second being y
                - 'list_of_dicts': A list of dictionaries with keys 'x' and 'y'
                - 'list_of_lists': A list of lists with the first value being x and the second being y
        - `output_path`
            - Type: bool
            - What: Whether to output the path as a list of node ids (mostly for debugging purposes)
            - Default: False
        - `algorithm_fn`
            - Type: str | callable
            - What: The algorithm to use for pathfinding
            - A function of `@Graph.algorithm`, passed by itself or by the name that `name=` gives it, gets the attribute `graph_object` of the grid as `self`.
            - Another callable gets the keyword arguments `origin_id`, `destination_id` and `graph`. Its `graph` is the attribute `graph` of the grid.
            - A callable returns a dict with `path`, the list of the node ids of the route, and `weight`, the sum of the weights of its edges.
            - Default: 'dijkstra_buckets'
            - Options:
                - 'bidirectional_buckets' -> GraphAlgorithms.bidirectional_buckets
                    - Bidirectional Dijkstra with buckets (Dial's algorithm); default algorithm for GeoGraphs, very fast for sparse spatial networks
                - 'dijkstra' -> GraphAlgorithms.dijkstra
                    - Standard Dijkstra's algorithm; general purpose for non-negative edge weights
                - 'bidirectional_dijkstra' -> GraphAlgorithms.bidirectional_dijkstra
                    - Bidirectional Dijkstra's algorithm; searches from both origin and destination simultaneously
                - 'dijkstra_buckets' (or 'buckets') -> GraphAlgorithms.dijkstra_buckets
                    - Dijkstra with buckets (Dial's algorithm); efficient for non-negative weights
                - 'dijkstra_negative' -> GraphAlgorithms.dijkstra_negative
                    - Modified Dijkstra supporting negative edge weights; detects negative cycles
                - 'a_star' -> GraphAlgorithms.a_star
                    - A* algorithm; requires a heuristic_fn passed via algorithm_kwargs for speedup
                - 'bellman_ford' -> GraphAlgorithms.bellman_ford
                    - Bellman-Ford algorithm; supports negative weights but slower than dijkstra
                - 'bmssp' -> GraphAlgorithms.bmssp
                    - BMSSP algorithm (Bounded Multi-Source Shortest Path)
                    - Note: Requires the extra bmssp: `pip install "scgraph[bmssp]"`
                - 'cached_shortest_path' -> GraphAlgorithms.cached_shortest_path
                    - Computes and caches the full shortest path tree from the origin on the first call;
                      subsequent calls from the same origin node are near-instant
                    - Only the origin graph node is cached (not the off-graph origin point)
                - 'contraction_hierarchy' -> GraphAlgorithms.contraction_hierarchy
                    - Bidirectional Dijkstra on a preprocessed Contraction Hierarchy graph
                    - Requires one-time preprocessing via graph_object.create_contraction_hierarchy()
                      (called automatically on first use if not already done)
                    - Very fast for arbitrary origin-destination queries on large graphs
                - 'tnr' -> TNRGraph.search
                    - Transit Node Routing; extremely fast for global queries on large graphs
                    - Requires preprocessing via TNRGraph initialization or create_tnr_hierarchy()
                - Any callable that accepts:
                    - `graph`: The graph (list[dict[int, int | float]]) to perform the shortest path on
                    - `origin_id`: The id of the origin node
                    - `destination_id`: The id of the destination node
                    - `**algorithm_kwargs`: Additional keyword arguments
        - `algorithm_kwargs`
            - Type: dict
            - What: Additional keyword arguments to pass to the algorithm function
            - Default: {}
        - `length_only`
            - Type: bool
            - What: If True, the search builds no path. The result holds the length only, as `{"length": length}`. The length is the same as with False.
            - Note: A ValueError is raised if `output_path` is also True.
            - Default: False
        - `**kwargs`
            - Additional keyword arguments. These are included for forwards and backwards compatibility reasons, but are not currently used.
        """
        if length_only and output_path:
            raise ValueError(
                "length_only=True returns no path: it cannot be used with "
                "output_path=True"
            )
        if isinstance(origin, (tuple, list)):
            origin = {"x": origin[0], "y": origin[1]}
        if isinstance(destination, (tuple, list)):
            destination = {
                "x": destination[0],
                "y": destination[1],
            }
        algorithm_kwargs = (
            dict(algorithm_kwargs) if algorithm_kwargs is not None else dict()
        )
        if algorithm_kwargs.get("weight_only") and not length_only:
            # The search would give no path, and the result needs one
            raise ValueError(
                "algorithm_kwargs cannot hold weight_only=True: pass "
                "length_only=True to get_route"
            )
        raw_algorithm_fn = algorithm_fn
        if getattr(algorithm_fn, "_is_graph_algorithm", False):
            # A function of `@Graph.algorithm` takes the graph as `self`.
            algorithm_fn = partial(algorithm_fn, self.graph_object)
        elif callable(algorithm_fn):
            algorithm_kwargs["graph"] = self.graph
        elif isinstance(algorithm_fn, str):
            if hasattr(self.graph_object, algorithm_fn):
                algorithm_fn = getattr(self.graph_object, algorithm_fn)
            else:
                raise ValueError(
                    f"Unknown algorithm_fn {algorithm_fn!r}. Expected a "
                    f"callable or one of "
                    f"{list_graph_algorithms(self.graph_object)}."
                )
        else:
            raise ValueError(
                "algorithm_fn must be a string or callable, "
                f"not {type(algorithm_fn).__name__} ({algorithm_fn!r})."
            )

        if (
            length_only
            and "weight_only" not in algorithm_kwargs
            and supports_weight_only(raw_algorithm_fn, algorithm_fn)
        ):
            algorithm_kwargs["weight_only"] = True

        origin_id, origin_distance = self._get_closest_node_with_connections(
            **origin
        )
        destination_id, destination_distance = (
            self._get_closest_node_with_connections(**destination)
        )

        if self.graph[origin_id] == {}:
            raise ValueError(
                "Origin node is not connected to any other nodes. This is likely caused by the origin node not being possible given a blocked cell or nearby blocked cell"
            )
        if self.graph[destination_id] == {}:
            raise ValueError(
                "Destination node is not connected to any other nodes. This is likely caused by the destination node not being possible given a blocked cell or nearby blocked cell"
            )
        output = algorithm_fn(
            origin_id=origin_id,
            destination_id=destination_id,
            **algorithm_kwargs,
        )
        check_search_result_has_weight(output)
        # The weights of a grid graph are lengths, so the weight of the route
        # is its length
        output["length"] = output.pop("weight")
        if length_only:
            return {
                "length": output["length"]
                + origin_distance
                + destination_distance
            }
        output["coordinate_path"] = self._get_coordinate_path(
            output["path"], output_coordinate_path
        )
        if origin_distance > 0:
            output["coordinate_path"] = [
                self.format_coordinate(origin, output_coordinate_path)
            ] + output["coordinate_path"]
            output["path"] = [-1] + output["path"]
            output["length"] += origin_distance
        if destination_distance > 0:
            output["coordinate_path"].append(
                self.format_coordinate(destination, output_coordinate_path)
            )
            output["path"].append(-1)
            output["length"] += destination_distance
        if not output_path:
            del output["path"]
        return output

    def _get_coordinate_path(
        self, path: list[int], output_coordinate_path: str = "list_of_tuples"
    ) -> list[dict[str, int]]:
        """
        Function:

        - Return a list of node dictionaries (lat + long) in the order they are visited

        Required Arguments:

        - `path`
            - Type: list
            - What: A list of node ids in the order they are visited

        Optional Arguments:

        - `output_coordinate_path`
            - Type: str
            - What: The format of the output coordinate path
            - Default: 'list_of_tuples'
            - Options:
                - 'list_of_dicts': A list of dictionaries with keys 'x' and 'y'
                - 'list_of_lists': A list of lists with the first value being x and the second being y
                - `list_of_tuples`: A list of tuples with the first value being x and the second being y

        Returns:

        - `coordinate_path`
            - Type: list
            - What: A list of dictionaries with keys 'x' and 'y' in the order they are visited
        """
        # One loop for the whole path, with no call for each cell: on a small
        # grid, a call for each cell makes a whole query measurably slower.
        x_size = self.x_size
        x_y_path = [(node_id % x_size, node_id // x_size) for node_id in path]
        if output_coordinate_path == "list_of_tuples":
            return x_y_path
        elif output_coordinate_path == "list_of_lists":
            return [[x, y] for x, y in x_y_path]
        elif output_coordinate_path == "list_of_dicts":
            return [{"x": x, "y": y} for x, y in x_y_path]
        raise ValueError(
            "output_coordinate_path must be 'list_of_dicts' or 'list_of_lists' or 'list_of_tuples'"
        )

    def save_as_gridgraph(
        self, filename: str = "", include_blocks: bool = False
    ) -> None:
        """
        Function:

        - Save the graph in a file, which `load_from_gridgraph` reads
        - The file is a compressed pickle of lists, tuples, dicts, texts and numbers. `load_from_gridgraph` refuses a file with another type, such as a NumPy number in `shape`, `conn_data` or `blocks`

        Arguments:

        - `filename`
            - Type: str
            - What: The name of the file to save the graph in.
            - An extension of .gridgraph will be added to the file name if not already present

        Optional Arguments:

        - `include_blocks`
            - Type: bool
            - What: Whether to include the blocks in the file
            - Default: False
            - Note: This is not needed as the graph is already created
            - Note: You can include blocks in the file if you need them for some reason
                - This will be set as the blocks attribute in the loaded object
                - This will increase the size of the file
        """
        if filename == "":
            raise ValueError("filename must be specified to save the graph")
        filename = (
            filename
            if filename.endswith(".gridgraph")
            else filename + ".gridgraph"
        )
        export_data = {
            "graph_attributes": {
                "graph": self.graph,
                "nodes": self.nodes,
                "x_size": self.x_size,
                "y_size": self.y_size,
                "shape": self.shape,
                "add_exterior_walls": self.add_exterior_walls,
                "conn_data": self.conn_data,
            },
            # Plain dicts and lists, which every release can read
            "graph_cache": [
                (
                    {
                        "origin_id": tree["origin_id"],
                        "predecessors": tree["predecessors"].tolist(),
                        "weights": tree["weights"].tolist(),
                    }
                    if isinstance(tree, dict)
                    else tree
                )
                for tree in self.graph_object.get_cache()
            ],
            "export_version": 1,
        }
        if include_blocks:
            export_data["graph_attributes"]["blocks"] = self.blocks

        # A file name without a folder goes to the current folder
        os.makedirs(os.path.dirname(filename) or ".", exist_ok=True)
        with (
            write_atomically(filename, "saving") as temporary,
            open(temporary, "xb") as f,
        ):
            f.write(zlib.compress(pickle.dumps(export_data)))

    def save_as_geojson(self, filename: str | os.PathLike) -> None:
        """
        Function:

        - Save the grid as a GeoJSON file, to draw it with another tool
        - The file holds one line for each edge of `graph`, from the cell of its origin to the cell of its destination: a blocked cell has no edge, so it shows as a hole
        - The properties of each line are `origin_idx` and `destination_idx` (the ids of `get_node_id`) and `distance`, as in the file of `GeoGraph.save_as_geojson`
        - The points are `[x, y]`, in the units of the grid, not longitudes and latitudes
            - GeoJSON assumes longitudes and latitudes, and allows other points only by an agreement between the people who use the file
            - A web map such as geojson.io reads these points as degrees, and puts the grid at a wrong place on the Earth
            - Draw the file with a tool that draws plain x and y, such as matplotlib, or geopandas without a coordinate system
        - Returns None

        Arguments:

        - `filename`
            - Type: str | os.PathLike
            - What: The name of the file to save the GeoJSON in
        """
        features = [
            {
                "type": "Feature",
                "properties": {
                    "origin_idx": origin_id,
                    "destination_idx": destination_id,
                    "distance": distance,
                },
                "geometry": {
                    "type": "LineString",
                    "coordinates": [
                        list(self.nodes[origin_id]),
                        list(self.nodes[destination_id]),
                    ],
                },
            }
            for origin_id, destinations in enumerate(self.graph)
            for destination_id, distance in destinations.items()
        ]
        write_json(
            filename, {"type": "FeatureCollection", "features": features}
        )

    @staticmethod
    def load_from_gridgraph(filename: str = "") -> "GridGraph":
        """
        Function:

        - A staticmethod to load the graph from a file that `save_as_gridgraph` wrote
        - The file is a compressed pickle. The load reads only lists, tuples, dicts, texts and numbers, and runs no code of the file

        Arguments:

        - `filename`
            - Type: str
            - What: The name of the file to load the graph from.
            - An extension of .gridgraph will be added to the file name if not already present

        Returns:

        - `GridGraph`
            - Type: GridGraph
            - What: The loaded graph object

        Raises:

        - `ValueError`: The file holds a type that no grid holds
        """
        if filename == "":
            raise ValueError("filename must be specified to load the graph")
        filename = (
            filename
            if filename.endswith(".gridgraph")
            else filename + ".gridgraph"
        )
        with open(filename, "rb") as f:
            pickled_grid = io.BytesIO(zlib.decompress(f.read()))
        try:
            import_data = _GridFileUnpickler(pickled_grid).load()
        except pickle.UnpicklingError as error:
            raise ValueError(
                f"{filename} is not a file of save_as_gridgraph: {error}"
            ) from error

        # Check the version of the export
        if import_data["export_version"] != 1:
            raise ValueError(
                f"Incompatible export version {import_data['export_version']}. The current version is 1"
            )
        # Create a new basic GridGraph object and overwrite the attributes with the imported data
        # This is done as the init method calls the _create_graph method which is not needed here
        grid_graph = GridGraph(
            x_size=1, y_size=1, blocks=[], add_exterior_walls=False
        )
        attributes = dict(import_data["graph_attributes"])
        grid_graph.graph_object = Graph(attributes.pop("graph"))
        for key, value in attributes.items():
            grid_graph.__setattr__(key, value)

        # A file of release 3.6 names the weights of a tree `distance_matrix`
        grid_graph.graph_object.set_cache(
            [
                (
                    {
                        "weights" if key == "distance_matrix" else key: value
                        for key, value in tree.items()
                    }
                    if isinstance(tree, dict)
                    else tree
                )
                for tree in import_data["graph_cache"]
            ]
        )
        return grid_graph
