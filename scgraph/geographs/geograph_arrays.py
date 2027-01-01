"""The conversion between a `GeoGraph` and its network arrays.

This module is internal. `GeoGraphArrays` is the mixin of `GeoGraph` that builds a
geograph from network arrays (`_from_network_arrays`), and gives the network arrays of a
geograph (`_get_network_arrays`). The network arrays are the arrays of a network file,
by their names in `scgraph.network_model.network_file.ARRAYS`. Every loader builds its
geograph with `_from_network_arrays`, and every save writes the arrays that
`_get_network_arrays` gives.
"""

import warnings
from array import array
from math import isfinite
from typing import TYPE_CHECKING, Literal, cast

from scgraph.geometry.coordinates import decode_coordinates, encode_coordinates
from scgraph.geometry.hilbert import NODE_ORDER
from scgraph.infrastructure.read_only_values import build_read_only_table
from scgraph.metrics.metric import Metric, check_weights
from scgraph.network_assembly import assembly
from scgraph.network_model import array_views
from scgraph.network_model import network_file
from scgraph.network_model.edge_classes import EdgeClasses
from scgraph.network_model.travel_profile_access import (
    get_default_travel_profile,
)
from scgraph.search.graph_backend import Graph

if TYPE_CHECKING:  # Only for annotations.
    from scgraph.geographs.geograph import GeoGraph


class GeoGraphArrays:
    """The conversion between a `GeoGraph` and its network arrays."""

    @classmethod
    def _from_network_arrays(
        cls,
        arrays: dict[str, array | memoryview],
        metadata: dict,
        *,
        load_shapes: bool = True,
    ) -> "GeoGraph":
        """Return the geograph of network arrays. Every loader of a file or of a
        source builds its geograph with this method.

        The geograph keeps the arrays without a copy: the C++ graph reads its edges in
        place, `nodes` reads `node_points`, and `intermediate_nodes` reads the shape
        arrays. `_get_network_arrays` gives them back while the geograph is not
        edited.

        Args:
            arrays: The network arrays, by their names in `network_file.ARRAYS`, as
                `network_file.read` returns them. Arrays that a read of a source
                builds (`scgraph.network_assembly.assembly`) may also hold
                `edge_is_bridge_or_tunnel`, 1 for each edge on a bridge or in a
                tunnel.
            metadata: The header of the network, as `network_file.read` returns it
                or `network_file.build_header_metadata` builds it. A header without
                `metrics` gives lengths in km. A header without `node_modes` gives
                one node mode, and one without `classes` gives no classes. With
                `node_order`, the nodes are in the order of a network file. The
                geograph keeps the keys that scgraph does not write itself, such as
                `sources`, in its attribute `metadata`.
            load_shapes: Whether the geograph keeps the shapes of the edges.

        Raises:
            ValueError: The arrays of the edges, or the weights of a metric, are not
                valid.
        """
        edge_arrays = (
            arrays["node_first_edge_ids"],
            arrays["edge_destination_node_ids"],
            arrays["metric_length"],
        )
        metric_table = metadata.get("metrics") or [
            {"name": "length", "units": "km"}
        ]
        node_count = len(arrays["node_first_edge_ids"]) - 1
        # A file gives the count of the nodes of each node mode, and its read
        # checked that the counts add up to the nodes
        node_mode_table, node_mode_ids = (
            network_file.read_node_mode_table_and_ids(metadata, node_count)
        )
        graph = Graph._from_edge_arrays(*edge_arrays)
        # `cls` is `GeoGraph`, whose constructor takes these arguments
        geograph = cast("type[GeoGraph]", cls)(
            graph=graph,
            nodes=array_views.NodePoints(arrays["node_points"]),
            shapes=(
                array_views.EdgeShapes(arrays)
                if load_shapes and "edge_first_shape_point_ids" in arrays
                else None
            ),
            geograph_units=metric_table[0]["units"],
            **network_file.get_geograph_defaults(metadata),
            external_node_ids=arrays.get("external_node_ids"),
            node_mode_table=node_mode_table,
            coordinate_dtype=network_file.get_coordinate_dtype(arrays),
        )
        # The ids are set after the constructor, which would check each id again in
        # a loop over the nodes
        geograph.node_mode_ids = node_mode_ids
        # The check of a network file, `join` and `select` have checked the table
        geograph.travel_profile_table = build_read_only_table(
            metadata.get("travel_profiles") or ()
        )
        geograph.default_travel_profile = get_default_travel_profile(
            geograph.travel_profiles
        )
        elevations = {
            name: arrays[name]
            for name in network_file.ELEVATION_ARRAYS
            if name in arrays
        }
        values_of_edges = {
            name: arrays[name]
            for name in (
                "edge_class_ids",
                "edge_travel_profile_access",
                "edge_speed_limits_in_hundredths_of_km_per_hour",
            )
            if name in arrays
        }
        # The file can hold other values of the edges, such as
        # `edge_is_bridge_or_tunnel`. A save, `select` and `join` write them again. An
        # edit drops them, because they no longer fit the edges. Two cases are left out:
        # - the arrays of `values_of_edges`: `EdgeClasses` keeps them across an edit;
        # - the flags of the reversed shapes: they belong to the shapes, and a geograph
        #   loaded without its shapes must not save them.
        arrays_of_loaded_edges = {
            name: arrays[name]
            for name in network_file.list_arrays_of_entity(arrays, "edge")
            if network_file.get_array_format(name).value_without_data
            is not None
            and name not in values_of_edges
            and name != "edge_has_reversed_shape"
        }
        geograph._set_edge_arrays(
            edge_arrays,
            values_of_edges,
            arrays_of_loaded_edges or None,
            elevations or None,
        )
        if values_of_edges:
            geograph._edge_classes = EdgeClasses(
                metadata.get("classes", ()),
                *edge_arrays[:2],
                **values_of_edges,
            )
        names_of_metrics_left_out = []
        for row in metric_table[1:]:
            name = row["name"]
            if "definition" in row:
                if not geograph._try_to_create_metric_of_header(
                    row, names_of_metrics_left_out
                ):
                    names_of_metrics_left_out.append(name)
                continue
            weights = arrays[f"metric_{name}"]
            check_weights(name, weights, *edge_arrays[:2])
            geograph._metrics[name] = Metric(
                name,
                row.get("units"),
                row.get("description"),
                weights,
                row["off_graph_weight_per_km"],
                travel_profile=row.get("travel_profile"),
            )
        if names_of_metrics_left_out:
            warnings.warn(
                f"The load left out the metrics {names_of_metrics_left_out} of the file: "
                "this version of scgraph does not know an argument of their "
                "definition. Upgrade scgraph to use them",
                stacklevel=3,
            )
        geograph._length_description = metric_table[0].get("description")
        geograph.metadata = {
            key: value
            for key, value in metadata.items()
            if key not in network_file.RESERVED_METADATA_KEYS
        }
        geograph._has_node_order_of_network_file = (
            metadata.get("node_order") == NODE_ORDER
        )
        return geograph

    def _get_network_arrays(
        self,
        metadata: dict | None = None,
        *,
        save_shapes: bool = True,
        coordinate_dtype: Literal["auto", "float64", "int32"] = "auto",
    ) -> tuple[dict[str, array | memoryview], dict]:
        """Return the network arrays and the header of the geograph, as
        `network_file.write` takes them.

        The nodes of the arrays are in the order of a network file: by node mode,
        then along the Hilbert curve. A geograph that `_from_network_arrays` built
        has this order, until an edit adds a node. While its edges and its nodes
        are not edited, the arrays are those that it holds: views of the mapped
        file, without a copy. Otherwise, the method builds the arrays from the
        graph, and orders the nodes with `assembly.order_nodes`. The geograph keeps
        its own node ids, and a node keeps its id in the external node ids of the
        arrays. The arrays may hold arrays that a network file does not hold, such
        as `edge_is_bridge_or_tunnel`: `network_file.write` leaves them out.

        Args:
            metadata: The build metadata of the header, as `save_as_scgraph` takes
                it. None takes the `metadata` of the geograph.
            save_shapes: Whether the arrays hold the shapes of the edges.
            coordinate_dtype: The type of the points: "float64", "int32", or "auto"
                for the `coordinate_dtype` of the geograph.

        Raises:
            ValueError: A point is not a finite number, the edges of `graph_object`
                changed without a method of the geograph, or the header is not
                valid (`network_file.build_header_metadata`).
        """
        if coordinate_dtype == "auto":
            coordinate_dtype = self.coordinate_dtype
        arrays = self._get_arrays_by_node_id(save_shapes=save_shapes)
        metrics = self._read_metrics()
        arrays.update(
            (f"metric_{name}", metric_record.weights)
            for name, metric_record in metrics.items()
            if not metric_record.is_by_travel_profile
        )
        if self._elevations is not None:
            arrays.update(self._elevations)
        external_node_ids = self.external_node_ids.array()
        if external_node_ids is not None:
            arrays["external_node_ids"] = external_node_ids
        node_points = arrays["node_points"]
        # Rounded to int32, a point may move to another cell of the Hilbert curve
        is_in_order = self._has_nodes_in_order_of_network_file() and (
            memoryview(node_points).format == "i"
            or coordinate_dtype == "float64"
        )
        try:
            arrays["node_points"] = _encode_points(
                node_points, coordinate_dtype
            )
        except ValueError:
            node_id = next(
                (
                    node_id
                    for node_id, point in enumerate(self.nodes)
                    if not all(map(isfinite, point[:2]))
                ),
                None,
            )
            if node_id is None:
                raise
            raise ValueError(
                f"Node {node_id} has coordinates that are not finite numbers"
            ) from None
        if "shape_points" in arrays:
            arrays["shape_points"] = _encode_points(
                arrays["shape_points"], coordinate_dtype
            )
        node_mode_ids = self.node_mode_ids
        if not is_in_order:
            arrays, node_mode_ids = _order_nodes(
                arrays, node_mode_ids, len(self.node_mode_table) > 1
            )
        header = network_file.build_header_metadata(
            self.metadata if metadata is None else metadata,
            node_mode_table=self.node_mode_table,
            node_mode_ids=node_mode_ids,
            metric_table=self.metric_table[:1]
            + [record.get_info(for_header=True) for record in metrics.values()],
            class_table=(
                self.class_table if "edge_class_ids" in arrays else None
            ),
            travel_profile_table=self.travel_profile_table or None,
            geograph_defaults=vars(self),
        )
        return arrays, header

    def _has_nodes_in_order_of_network_file(self) -> bool:
        """Tell whether the nodes are in the order of a network file: by node mode, then
        along the Hilbert curve (`scgraph.geometry.hilbert`). A search of the nodes inside
        a bbox is fast only with this order. A geograph that a user builds from lists, or
        to which a user adds a node, does not have it."""
        return (
            self._has_node_order_of_network_file
            and not self.external_node_ids.has_added_nodes()
        )

    def _read_node_points(self) -> array | memoryview:
        """Return the points of all the nodes in one flat array: the latitude of node 0,
        the longitude of node 0, the latitude of node 1, and so on. The values are int32
        units of 1e-7 degree or float64 degrees, as the geograph holds them."""
        if isinstance(self.nodes, array_views.NodePoints):
            return self.nodes.points()
        return array("d", (value for node in self.nodes for value in node[:2]))

    def _get_arrays_by_node_id(
        self, *, save_shapes: bool
    ) -> dict[str, array | memoryview]:
        """Return the arrays that a network file holds, by the node ids and the edge ids
        of the geograph: the edges with their lengths, the points of the nodes, the
        class, the travel profile access and the speed limit of each edge, the other
        arrays of the loaded edges (`_set_edge_arrays`), and the shapes.

        The arrays have the names of a network file. The arrays that the geograph
        holds come without a copy. The points of the nodes are those of the file,
        int32 or float64, or float64 degrees for a geograph built in memory. The
        shape points are those of the file, or float64 degrees.

        Args:
            save_shapes: Whether the arrays hold the shapes of the edges.

        Raises:
            ValueError: The edges of `graph_object` changed without a method of the
                geograph, or a shape point is not a finite number.
        """
        node_first_edge_ids, edge_destination_node_ids, lengths = (
            self._read_edge_arrays(check_edge_count=True)
        )
        arrays = {
            "node_first_edge_ids": node_first_edge_ids,
            "edge_destination_node_ids": edge_destination_node_ids,
            "metric_length": lengths,
            "node_points": self._read_node_points(),
        }
        edge_class_ids = self._read_edge_class_ids()
        if edge_class_ids is not None:
            arrays["edge_class_ids"] = edge_class_ids
        # An edit of the edges drops these arrays (`_set_edge_arrays`)
        if self._arrays_of_loaded_edges is not None:
            arrays.update(self._arrays_of_loaded_edges)
        for name in (
            "edge_travel_profile_access",
            "edge_speed_limits_in_hundredths_of_km_per_hour",
        ):
            values = self._read_values_of_edges(name)
            if values is not None:
                arrays[name] = values
        shapes = self.intermediate_nodes if save_shapes else None
        if shapes is not None:
            arrays.update(
                (
                    shapes.get_shape_arrays(node_first_edge_ids)
                    if isinstance(shapes, array_views.EdgeShapes)
                    else None
                )
                or array_views.build_shape_arrays(
                    shapes, node_first_edge_ids, edge_destination_node_ids
                )
            )
        return arrays


def _encode_points(
    points: array | memoryview, coordinate_dtype: str
) -> array | memoryview:
    """Return an array of points in `coordinate_dtype`: "int32" units of 1e-7 degree,
    or "float64" degrees. An array of this type is returned as it is.

    Raises:
        ValueError: A point is not a finite number.
    """
    if memoryview(points).format == "i":
        if coordinate_dtype == "int32":
            return points
        points = decode_coordinates(points)
    return encode_coordinates([points], coordinate_dtype)[0]


def _order_nodes(
    arrays: dict[str, array | memoryview],
    node_mode_ids: array,
    has_several_node_modes: bool,
) -> tuple[dict[str, array | memoryview], array | bytes]:
    """Return network arrays with their nodes in the order of a network file
    (`assembly.order_nodes`), and the node mode id of each node in this order. The
    edges of each node keep their order, in which a search visits them.

    Each node keeps its id in `external_node_ids`: its position before the order,
    when the arrays have no external node ids. The arrays then hold no external node
    ids when the order is the same, and int32 ids when every id fits.
    """
    node_count = len(arrays["node_first_edge_ids"]) - 1
    arrays.setdefault("external_node_ids", array("q", range(node_count)))
    if has_several_node_modes:
        arrays["node_mode_ids"] = node_mode_ids
    arrays = assembly.order_nodes(arrays, keeps_edge_order=True)
    node_mode_ids = arrays.pop("node_mode_ids", None) or bytes(node_count)
    external_node_ids = arrays["external_node_ids"]
    if external_node_ids == array("q", range(node_count)):
        del arrays["external_node_ids"]
    else:
        try:  # half the size
            arrays["external_node_ids"] = array("i", external_node_ids)
        except OverflowError:
            pass
    return arrays, node_mode_ids
