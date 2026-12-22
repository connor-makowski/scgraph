"""Changes to the network of a `GeoGraph`.

This module is internal. `GeoGraphModifiers` is the mixin of `GeoGraph` that adds and removes
nodes and edges, by id or by coordinates.
"""

from collections.abc import Sequence

from scgraph.geometry.coordinates import read_query_point
from scgraph.geometry.distances import haversine
from scgraph.infrastructure.deprecations import (
    warn_deprecated,
    warn_deprecated_parameter,
)
from scgraph.infrastructure.read_only_values import build_read_only_table
from scgraph.snapping.node_snapping import (
    LazyEveryNodeSnapIndex,
    get_connected_node_distances,
)
from scgraph.search.graph_utils import check_node_id, check_number
from scgraph.network_model.node_modes import (
    check_node_mode_count,
    check_node_mode_name,
)


class GeoGraphModifiers:
    def add_edge(
        self,
        origin_id: int,
        destination_id: int,
        length: float,
        symmetric: bool = False,
        *,
        edge_class: str | None = None,
    ) -> None:
        """
        Function:

        - Add an edge to the geograph. It replaces an edge that the geograph already has between the two nodes
        - This method is an edit of the network, as each method that adds or removes a node or an edge.
        - Metrics created by `create_metric()` keep their definition and recompute lazily at the next read or `prepare()`. If a metric names a removed edge in `edge_weights`, recomputing it raises a `ValueError`.
        - Raw metrics without a definition (loaded from a network file or OSMnx), the elevations of the network (see `add_elevations`), the `edge_weight_fn` metrics that read them, and any `weighted_sum_of` or `edge_weight_fn` metrics that depend on them, are removed on edit with a `UserWarning`.
        - Built reductions and hierarchies are cleared in O(1) while keeping their configured settings, so they rebuild lazily on the next query or `prepare()`.
        - Example: `geograph.add_edge(0, 7, 85.0, symmetric=True, edge_class="primary")`

        Required Arguments:

        - `origin_id`, `destination_id`: The ids of the two nodes of the edge
        - `length`: The length of the edge, in `geograph_units`

        Optional Arguments:

        - `symmetric`: Whether to add the edge in both directions
        - `edge_class`: The name of the class of the new edge, a name of `classes`; an unknown name raises a ValueError. With None, the edge has no class: a metric made from weights per km gives it the weight per km of the edge mode None (see `create_metric`)

        Raises:

        - `TypeError`: A node id is not an integer, or the length is not a number
        - `ValueError`: The origin id or the destination id is not in the geograph, the length is NaN, or `edge_class` is not a name of `classes`
        """
        # The graph would name this argument `weight` in its error.
        check_number(length, "length")
        self._edge_classes.check_class(edge_class)
        edit_count_before = self.graph_object._edit_count
        self.graph_object.add_edge(
            origin_id=origin_id,
            destination_id=destination_id,
            weight=length,
            symmetric=symmetric,
        )
        if self.graph_object._edit_count != edit_count_before:
            new_edges = [(origin_id, destination_id)]
            if symmetric:
                new_edges.append((destination_id, origin_id))
            self._edge_classes.set_class(new_edges, edge_class)
            self._invalidate_metrics_on_edit()

    def remove_node(
        self, symmetric_node: bool | None = None
    ) -> dict[int, int | float]:
        """
        Function:

        - Remove the last node of the geograph: its edges, its point and its node mode
        - As each edit of the network, it invalidates cached weights, reductions, and hierarchies, and removes raw metrics without a definition (see `add_edge`)

        Optional Arguments:

        - `symmetric_node`
            - Type: bool | None
            - What: Deprecated, without effect: the removal always finds the edges to this node
            - Default: None

        Returns:

        - The edges of the removed node, as a dictionary {destination id: distance}

        Raises:

        - `RuntimeError`: The geograph has no node
        """
        if symmetric_node is not None:
            warn_deprecated(
                "The parameter `symmetric_node`",
                instead="remove_node always finds the edges to the node.",
            )
        removed_edges = self.graph_object.remove_node()
        self.nodes.pop()
        self.external_node_ids.forget_removed_nodes()
        self._edge_classes.forget_node(len(self.nodes))
        self._invalidate_metrics_on_edit()
        del self.node_mode_ids[len(self.nodes) :]
        self.snap_index = None
        return removed_edges

    def remove_edge(
        self, origin_id: int, destination_id: int, symmetric: bool = False
    ) -> int | float | None:
        """
        Function:

        - Remove an edge from the geograph and return its length, or None if absent.
        - When the edge existed, invalidates cached metric weights, reductions, and hierarchies, and removes raw metrics without a definition (see `add_edge`).
        - If a metric created with `edge_weights` names the removed edge, its next recomputation raises a `ValueError`.

        Required Arguments:

        - `origin_id`, `destination_id`: The ids of the two nodes of the edge

        Optional Arguments:

        - `symmetric`: Whether to also remove the reverse edge (default False)

        Returns:

        - The length of the removed `(origin_id, destination_id)` edge, or None if that edge did not exist.
        """
        edit_count_before = self.graph_object._edit_count
        removed_weight = self.graph_object.remove_edge(
            origin_id=origin_id,
            destination_id=destination_id,
            symmetric=symmetric,
        )
        if self.graph_object._edit_count != edit_count_before:
            removed_edges = [(origin_id, destination_id)]
            if symmetric:
                removed_edges.append((destination_id, origin_id))
            self._edge_classes.forget_added_edges(removed_edges)
            self._invalidate_metrics_on_edit()
        return removed_weight

    def add_coord_edge(
        self,
        origin_coord_dict: dict[str, float] | Sequence[float],
        destination_coord_dict: dict[str, float] | Sequence[float],
        symmetric: bool = True,
        length: float | None = None,
        circuity: float = 1,
        *,
        edge_class: str | None = None,
    ) -> None:
        """
        Function:

        - Add an edge to the graph between two nodes specified by their coordinates
        - Finds the closest nodes in the graph to the provided coordinates and adds an edge between them
        - As each edit of the network, it invalidates cached weights, reductions, and hierarchies, and removes raw metrics without a definition (see `add_edge`)

        Required Arguments:

        - `origin_coord_dict`
            - Type: tuple | list | dict, of int | float
            - What: A pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude', for the origin node. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees
            - Note: The function will find the closest node in the graph to these coordinates and use that as the origin node for the edge
        - `destination_coord_dict`
            - Type: tuple | list | dict, of int | float
            - What: A pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude', for the destination node. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees
            - Note: The function will find the closest node in the graph to these coordinates and use that as the destination node for the edge

        Optional Arguments:

        - `symmetric`
            - Type: bool
            - What: Whether to add the edge in both directions
            - Default: True
        - `length`
            - Type: int | float | None
            - What: The length to use for the edge. If None, the haversine distance between the origin and destination nodes (the closest nodes to the provided ones) will be used (with circuity applied)
            - Default: None
        - `circuity`
            - Type: int | float
            - What: The circuity to apply to the distance calculation if length is None
            - Default: 1
        - `edge_class`
            - Type: str | None
            - What: The name of the class of the new edge (see `add_edge`)
            - Default: None (no class: a metric made from weights per km gives the new edge the weight per km of the edge mode None, see `create_metric`)
        """
        origin_node = read_query_point(origin_coord_dict, "origin_coord_dict")
        destination_node = read_query_point(
            destination_coord_dict, "destination_coord_dict"
        )
        closest_origin_idx = self.snap_index.closest_idx(point=origin_node)
        closest_destination_idx = self.snap_index.closest_idx(
            point=destination_node
        )
        if length is None:
            length = (
                haversine(
                    self.nodes[closest_origin_idx],
                    self.nodes[closest_destination_idx],
                    units=self.geograph_units,
                )
                * circuity
            )
        self.add_edge(
            origin_id=closest_origin_idx,
            destination_id=closest_destination_idx,
            length=length,
            symmetric=symmetric,
            edge_class=edge_class,
        )

    def add_coord_node(
        self,
        coord_dict: dict[str, float] | Sequence[float],
        auto_edge: bool = True,
        circuity: float = 1,
        snap_type: str = "quadrant",
        node_addition_math: str | None = None,
        snap_lat_lon_bound: float = 5,
        silent: bool | None = None,
        temp_node: bool = False,
        *,
        node_mode: str | None = None,
        edge_class: str | None = None,
    ) -> int:
        """
        Function:

        - Add a node to the network
        - Returns the id of the new node
        - With `auto_edge=True`, scgraph connects the new node to one or more nearby nodes, with straight edges: this step is snapping. `snap_type` and `snap_lat_lon_bound` set it
        - Automatically updates the distance matrix to include distances to/from the new node (symmetric)
        - As each edit of the network, it invalidates cached weights, reductions, and hierarchies, and removes raw metrics without a definition (see `add_edge`)

        Required Arguments:

        - `coord_dict`
            - Type: tuple | list | dict, of int | float
            - What: A pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees

        Optional Arguments:

        - `auto_edge`
            - Type: bool
            - What: Whether to automatically create edges between the new node and existing nodes in the graph
            - Default: True
        - `circuity`
            - Type: int | float
            - What: The circuity to apply to any auto edge distance calculations
            - Default: 1
        - `snap_type`
            - Type: str
            - What: The nodes that snapping connects the new node to, with an edge to each
            - Default: 'quadrant'
            - Options:
                - 'quadrant' (deprecated alias: 'kdquadrant'): the closest node in each quadrant around the point (north-east, north-west, south-east, south-west), so up to 4 nodes
                - 'closest' (deprecated alias: 'kdclosest'): the closest node
                - 'all': every node within `snap_lat_lon_bound` degrees of the point, or the closest node if there is none
        - `node_addition_math`
            - Deprecated and without effect.
        - `snap_lat_lon_bound`
            - Type: int | float
            - What: The half side of the box around the point, in degrees of latitude and of longitude, in which snapping of the type 'all' takes the nodes
            - Default: 5
            - Note: Only `snap_type='all'` reads it. It must be a number above 0
        - `silent`
            - Deprecated and without effect. scgraph reports its messages through `logging`.
        - `temp_node`
            - Type: bool
            - What: If True, the node is considered temporary and will not be used to increase the _original_graph_length value
            - Default: False
        - `node_mode`
            - Type: str | None
            - What: The name of the node mode of the node: the first node mode of that name in `node_modes`, added if there is none
            - Default: None (the node mode without a name)
        - `edge_class`
            - Type: str | None
            - What: The name of the class of the new edges (see `add_edge`)
            - Default: None (no class: a metric made from weights per km gives each new edge the weight per km of the edge mode None, see `create_metric`)

        Returns:

        - The id of the new node

        """
        warn_deprecated_parameter("silent", silent)
        if node_addition_math is not None:
            warn_deprecated(
                "The parameter `node_addition_math`",
                instead="It has no effect.",
            )
        # Validate the inputs
        node = read_query_point(coord_dict, "coord_dict")
        check_node_mode_name(node_mode)
        self._edge_classes.check_class(edge_class)
        if auto_edge:
            if not (circuity >= 1):
                raise ValueError("Circuity must be greater than or equal to 1")
            snap_type = self._get_snap_type(snap_type)
            if not (isinstance(snap_lat_lon_bound, (int, float))):
                raise ValueError("snap_lat_lon_bound must be a number")
            if not (snap_lat_lon_bound > 0):
                raise ValueError("snap_lat_lon_bound must be greater than 0")
            # Get the distances to all relevant nodes
            node_dict = get_connected_node_distances(
                self,
                node,
                snap_type=snap_type,
                circuity=circuity,
                snap_lat_lon_bound=snap_lat_lon_bound,
                snap_index=LazyEveryNodeSnapIndex(self),
            )
        else:
            node_dict = {}

        if not temp_node:
            self._original_graph_length += 1

        node_mode_id = self._get_node_mode_id(
            node_mode
        )  # It runs before any change, because it may raise.
        # Create the node
        new_node_id = self.graph_object.add_node(
            node_dict=node_dict, symmetric=True
        )
        self._edge_classes.set_class(
            (
                edge
                for destination_id in node_dict
                for edge in (
                    (new_node_id, destination_id),
                    (destination_id, new_node_id),
                )
            ),
            edge_class,
        )
        self._invalidate_metrics_on_edit()
        self.nodes.append(node)
        self.node_mode_ids.append(node_mode_id)
        self.snap_index = None
        return new_node_id

    def _get_node_mode_id(self, name: str | None) -> int:
        # The id of the first node mode named `name`, added if there is none
        for node_mode_id, node_mode in enumerate(self.node_mode_table):
            if node_mode.get("name") == name:
                return node_mode_id
        check_node_mode_count(len(self.node_mode_table) + 1)
        self.node_mode_table = build_read_only_table(
            [*self.node_mode_table, {"name": name}]
        )
        return len(self.node_mode_table) - 1

    def remove_coord_node(self) -> None:
        """
        Function:

        - Remove the last coord node that was appended to the graph
        - As each edit of the network, it invalidates cached weights, reductions, and hierarchies, and removes raw metrics without a definition (see `add_edge`)
        - Raises a ValueError when the last node was not added by `add_coord_node`: the geograph had it at its creation or its load
        """
        if not self.external_node_ids.has_added_nodes():
            raise ValueError(
                "remove_coord_node removes a node that add_coord_node added: "
                "this geograph has no such node"
            )
        self.remove_node()

    def add_haversine_edge(
        self,
        origin_id: int,
        destination_id: int,
        symmetric: bool = True,
        *,
        edge_class: str | None = None,
    ) -> None:
        """
        Function:

        - Add an edge to the graph
        - As each edit of the network, it invalidates cached weights, reductions, and hierarchies, and removes raw metrics without a definition (see `add_edge`)

        Required Arguments:

        - `origin_id`
            - Type: int
            - What: The id of the origin node
        - `destination_id`
            - Type: int
            - What: The id of the destination node

        Optional Arguments:

        - `symmetric`
            - Type: bool
            - What: Whether to add the edge in both directions
            - Default: True
        - `edge_class`
            - Type: str | None
            - What: The name of the class of the new edge (see `add_edge`)
            - Default: None (no class: a metric made from weights per km gives the new edge the weight per km of the edge mode None, see `create_metric`)
        """
        check_node_id(origin_id, len(self.nodes), "Origin node")
        check_node_id(destination_id, len(self.nodes), "Destination node")
        self.add_edge(
            origin_id=origin_id,
            destination_id=destination_id,
            length=haversine(
                self.nodes[origin_id],
                self.nodes[destination_id],
                units=self.geograph_units,
            ),
            symmetric=symmetric,
            edge_class=edge_class,
        )
