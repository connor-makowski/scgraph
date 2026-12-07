"""The edges of a `GeoGraph`, each with its class.

This module is internal. `GeoGraphEdges` is the mixin of `GeoGraph` that holds the edge classes,
reads the arrays of the edges, and lists the edges of the network or of a path.
"""

import operator
from scgraph.edge_classes import find_edge_id
from array import array
from collections.abc import Iterable, Iterator


class GeoGraphEdges:
    """The edges of a `GeoGraph`, each with its class."""

    @property
    def class_table(self) -> list[dict]:
        """
        The classes of the edges, as rows `{"name": ..., "edge_mode": ...}`. A class
        is the category of an edge, such as `motorway`. Its edge mode is the kind of
        transport of its edges, such as `road`. A loader, the arguments `class_table`
        and `edge_classes` of the constructor, or a merge gives classes to a geograph.
        Without them, the list is empty. `get_edges` gives the class of each edge.
        """
        return self._edge_classes.class_table

    @property
    def classes(self) -> list[str]:
        """
        The name of each class of the edges, in the order of `class_table`. The list
        is empty for a geograph without classes.
        """
        return [class_row["name"] for class_row in self.class_table]

    def _sync_graph_edits(self) -> bool:
        # Detect edits made directly on `graph_object` (or a replacement of
        # `graph_object`) in O(1), without building CSR arrays. Return True
        # when an edit was processed.
        graph = self.graph_object
        if (
            graph is not self._edge_arrays_graph
            or graph._edit_count != self._edge_arrays_edit_count
        ):
            self._invalidate_metrics_on_edit()
            return True
        return False

    def _read_edge_arrays(
        self, check_edge_count: bool = False
    ) -> tuple[array | memoryview, ...]:
        # Return the arrays of the edges of `graph_object`: `node_first_edge_ids`,
        # `edge_destination_node_ids` and the lengths. The method reads them again when the graph or its count
        # of edits has changed: the caller may have edited `graph_object` itself.
        # An edit invalidates recomputable metrics and removes raw metrics.
        graph = self.graph_object
        # A pure-Python graph keeps its edges in the list `_graph`, which a
        # caller can change without a counted edit. A C++ graph has no such list.
        # The count reads every node, so only a call that computes or writes one
        # value for each edge asks for it: a query does not.
        rows = getattr(graph, "_graph", None) if check_edge_count else None
        self._sync_graph_edits()
        if self._edge_arrays is None:
            # Refresh edge arrays without dropping `_elevations` or
            # `_edge_is_bridge_or_tunnel`, which `reset_cache()` preserves and
            # `_invalidate_metrics_on_edit()` already dropped on a real edit.
            self._edge_arrays = graph._get_edge_arrays()
            self._edge_class_ids = None
        elif rows is not None and sum(map(len, rows)) != len(
            self._edge_arrays[1]
        ):
            raise ValueError(
                "The edges of graph_object changed without add_edge, "
                "remove_edge, add_node or remove_node. Edit the edges with "
                "these methods of the geograph or of graph_object."
            )
        return self._edge_arrays

    def _set_edge_arrays(
        self,
        edge_arrays: tuple[array | memoryview, ...],
        edge_class_ids: array | memoryview | None = None,
        edge_is_bridge_or_tunnel: array | None = None,
        elevations: tuple | None = None,
    ) -> None:
        # Keep the arrays of the edges of `graph_object` for `_read_edge_arrays`:
        # `node_first_edge_ids`, `edge_destination_node_ids` and the lengths. `edge_class_ids` gives the
        # class id of each of these edges when a network file holds it. With
        # None, `_read_edge_class_ids` computes it. `edge_is_bridge_or_tunnel`
        # gives 1 for each edge on a bridge or in a tunnel (`load_from_osm`).
        # `elevations` gives the elevation gain and loss of each edge in
        # decimetres and the elevation of each node in metres, when a network
        # file holds them. `create_elevation_metrics`
        # computes them otherwise. An edit calls this method without these
        # arrays, because the edges change.
        self._edge_arrays = edge_arrays
        self._edge_arrays_graph = self.graph_object
        self._edge_arrays_edit_count = self.graph_object._edit_count
        self._edge_class_ids = edge_class_ids
        self._edge_is_bridge_or_tunnel = edge_is_bridge_or_tunnel
        self._elevations = elevations

    def _read_edge_class_ids(self) -> array | memoryview | None:
        # Return the class id of each edge of `graph_object`, by edge id: 255 for
        # an edge without a class. Return None for a geograph without classes.
        # The array is computed at the first call, and again after an edit.
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays()
        )
        if self._edge_class_ids is None:
            self._edge_class_ids = self._edge_classes.list_edge_class_ids(
                node_first_edge_ids, edge_destination_node_ids
            )
        return self._edge_class_ids

    def get_edges(
        self,
        origin_id: int | None = None,
        edge_class: str | None = None,
    ) -> list[dict]:
        """
        Function:

        - Get the edges of the geograph, or those of one node or of one class. With both arguments, only the edges that fit both are returned

        Optional Arguments:

        - `origin_id`: The id of a node: only the edges that leave this node are returned; an id that is not in the geograph raises a ValueError
        - `edge_class`: The name of a class of `classes`: only the edges of this class are returned; an unknown name raises a ValueError

        Returns:

        - A list with one dictionary for each edge, in the order of the origins: `{"origin_id", "destination_id", "length", "edge_class", "edge_mode", "metric_weights"}`
        - `length` is in `geograph_units`. `edge_class` is the name of the class of the edge and `edge_mode` is the edge mode of that class; both are None for an edge without a class
        - `metric_weights` is a dictionary `{name: weight}`: the weight of the edge in each metric other than `length`; infinity for an edge that is closed in the metric
        """
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays()
        )
        if (
            origin_id is not None
            and not 0 <= origin_id < len(node_first_edge_ids) - 1
        ):
            raise ValueError(f"Node {origin_id} is not in the geograph")
        self._edge_classes.check_class(edge_class)
        edges = self._iter_edges(origin_id)
        if edge_class is not None:
            find_class = self._edge_classes.find_class
            edges = (
                (origin_id, edge_id)
                for origin_id, edge_id in edges
                if find_class(origin_id, edge_destination_node_ids[edge_id])[
                    "name"
                ]
                == edge_class
            )
        return list(self._iter_edge_dicts(edges))

    def _iter_edges(
        self, origin_id: int | None = None
    ) -> Iterator[tuple[int, int]]:
        """Return each edge of one node, or every edge for None, as (origin id,
        edge id), in the order of the edges."""
        node_first_edge_ids = self._read_edge_arrays()[0]
        origin_ids = (
            range(len(node_first_edge_ids) - 1)
            if origin_id is None
            else (origin_id,)
        )
        return (
            (origin_id, edge_id)
            for origin_id in origin_ids
            for edge_id in range(
                node_first_edge_ids[origin_id],
                node_first_edge_ids[origin_id + 1],
            )
        )

    def _iter_edge_dicts(
        self,
        edges: Iterable[tuple[int, int]],
        *,
        include_metrics: Iterable[str] | None = None,
        computing: frozenset[str] = frozenset(),
    ) -> Iterator[dict]:
        """Yield the dictionary of each edge, as `get_edges` returns it. `edges`
        gives each edge as (origin id, edge id). When `include_metrics` is given,
        only those metrics (excluding any in `computing`) are populated."""
        _, edge_destination_node_ids, lengths = self._read_edge_arrays()
        find_class = self._edge_classes.find_class
        if include_metrics is not None:
            metrics = self._read_metrics(compute_weights=False)
            weights_of_metrics = []
            for name in include_metrics:
                if name in computing or name not in metrics:
                    continue
                metric_record = metrics[name]
                self._ensure_metric_weights(metric_record, computing)
                weights_of_metrics.append((name, metric_record.weights))
        else:
            weights_of_metrics = [
                (name, metric_record.weights)
                for name, metric_record in self._read_metrics().items()
            ]
        for origin_id, edge_id in edges:
            destination_id = edge_destination_node_ids[edge_id]
            class_row = find_class(origin_id, destination_id)
            yield {
                "origin_id": origin_id,
                "destination_id": destination_id,
                "length": lengths[edge_id],
                "edge_class": class_row["name"],
                "edge_mode": class_row["edge_mode"],
                "metric_weights": {
                    name: weights[edge_id]
                    for name, weights in weights_of_metrics
                },
            }

    def _find_path_edge_ids(self, path: list[int]) -> list[int]:
        # The id of each edge of a path
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays()
        )
        edge_ids = []
        for origin_id, destination_id in zip(path, path[1:]):
            edge_id = find_edge_id(
                node_first_edge_ids,
                edge_destination_node_ids,
                origin_id,
                destination_id,
            )
            if edge_id is None:
                raise ValueError(
                    f"The geograph has no edge from node {origin_id} to node "
                    f"{destination_id}"
                )
            edge_ids.append(edge_id)
        return edge_ids

    def get_path_edges(self, path: list[int]) -> list[dict]:
        """
        Function:

        - Get the edges of a path, in the order of the path

        Required Arguments:

        - `path`: The node ids of a path, as the `path` of `get_shortest_path` with `output_path=True`

        Returns:

        - A list with one dictionary for each pair of consecutive nodes of the path (see `get_edges`)

        Raises:

        - `TypeError`: `path` is not a sequence of integer node ids
        - `ValueError`: The geograph has no edge between two consecutive nodes of the path
        """
        try:
            # A set or a dict has no order, and a string is not a path
            if isinstance(path, (str, bytes, bytearray, set, frozenset, dict)):
                raise TypeError
            path = [operator.index(node_id) for node_id in path]
        except TypeError:
            raise TypeError(
                f"path must be a sequence of integer node ids, not {path!r}"
            ) from None
        return list(
            self._iter_edge_dicts(zip(path, self._find_path_edge_ids(path)))
        )
