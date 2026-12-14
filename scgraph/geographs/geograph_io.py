"""Loading and saving of a `GeoGraph`.

This module is internal. `GeoGraphIO` is the mixin of `GeoGraph` that reads and writes
GeoJSON, graphjson, `.scgraph` files, OpenStreetMap files and OSMnx graphs.
`scgraph.geographs.geograph` imports it and re-exports it.
"""

from scgraph.infrastructure.argument_checks import check_is_not_string
from scgraph.infrastructure.deprecations import warn_deprecated_parameter
from scgraph.infrastructure.step_logs import log_step
from scgraph.search.graph_utils import (
    check_load_elevation_metrics,
    check_loader_arguments,
)
from scgraph.sources.geojson import parse_geojson, simplify_geojson
from scgraph.network_assembly.polylines import build_graph_from_polylines
from scgraph.geometry.hilbert import get_hilbert_order
from scgraph.sources.osm.reader import (
    MAX_KM_BETWEEN_NODES,
    resolve_classes,
    warn_of_closed_classes,
)
from scgraph.sources.osm.traveler_rules import (
    check_traveler,
    resolve_vehicle_limits,
)
from scgraph.network_model.edge_classes import CLASS_TABLE
from scgraph.metrics.metric import Metric, check_weights
from scgraph.geometry.coordinates import (
    check_query_point,
    encode_coordinates,
    get_coordinate_dtype_for_precision,
)
from scgraph.network_distribution.cache_directory import check_save_path
from scgraph.network_model.node_modes import build_node_mode_ids, get_default_node_mode_table
from scgraph.network_model.turn_restrictions import has_turn_restrictions
from scgraph.network_model import array_views
from scgraph.network_model import network_file
import json
import os
import warnings
from numbers import Real
from array import array
from collections import Counter
from math import isfinite
from operator import eq
from typing import TYPE_CHECKING, Literal
from collections.abc import Callable, Iterable
from scgraph.search.graph_backend import Graph
import logging

if TYPE_CHECKING:  # Only for annotations.
    import networkx
    from scgraph.geographs.geograph import GeoGraph

# The records keep the logger name that they had in `scgraph.geographs.geograph`: the documents
# show this name, and a user filters on it.
logger = logging.getLogger("scgraph.geographs.geograph")

# A method that builds a geograph names `GeoGraph` or `LazyGeoGraph`, which
# `scgraph.geographs.geograph` defines. That module imports this one at its top, so each such
# method imports these names when it runs.


def get_line_path(
    output: list | dict, filename: str | os.PathLike | None = None
) -> dict:
    """
    Function:

    - Convert a `get_shortest_path` output into a GeoJSON LineString dictionary object
    - Optionally save the output to a file

    Required Arguments:

    - `output`:
        - Type: list | dict
        - What: output of `get_shortest_path`

    Optional Arguments:

    - `filename`:
        - Type: str
        - What: path to save the output to
        - Default: None
        - Note: if `filename` is not None, the output will be saved to the specified path
    """
    if isinstance(output["coordinate_path"], list):
        if output.get("long_first"):
            coordinates = output["coordinate_path"]
        else:
            coordinates = [[i[1], i[0]] for i in output["coordinate_path"]]
        linestring = {
            "type": "LineString",
            "coordinates": coordinates,
        }
    elif isinstance(output["coordinate_path"], dict):
        linestring = {
            "type": "LineString",
            "coordinates": [
                [i["longitude"], i["latitude"]]
                for i in output["coordinate_path"]
            ],
        }
    if filename:
        with open(filename, "w") as f:
            f.write(json.dumps(linestring))
    return linestring


class GeoGraphIO:
    # Save Methods

    def save_as_geojson(
        self,
        filename: str | os.PathLike,
        compact: bool = False,
        save_intermediate_nodes: bool = True,
        *,
        metrics: list[str] | None = None,
    ) -> None:
        """
        Function:

        - Save the current geograph object as a geojson file specifed by `filename`
        - This is useful for understanding the underlying geograph and for debugging purposes
        - The file holds the lines of the edges only: a geograph loaded from it follows no turn restriction
        - To save a part of a network, load only some node modes with `node_modes` (`load_geograph`, `load_from_scgraph`), then save it
        - The file is written one edge at a time, so a large network does not need the whole file in memory
        - Returns None

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename to save the geojson file as

        Optional Arguments:

        - `compact`
            - Type: bool
            - What:
                - If True, saves the geojson as a compact multiline string without distances or other properties
                - If False, saves the geojson as a feature collection with each line as a separate feature
                    - Note: If False, the resulting file can be loaded with the legacy load_geojson_as_geograph function
                    - Note: If False, each feature has the properties `origin_idx`, `destination_idx` and `distance`, the length of the edge in `geograph_units`
                    - Note: If False and the geograph has classes, each feature also has `edge_class` and `edge_mode`, as `get_edges` gives them
                    - Note: If False, each feature also has one property `metric_<name>` for each metric of `metrics`, such as `metric_hours`: the weight of the edge in this metric, or null for an edge that the metric closes
            - Default: False
        - `metrics`
            - Type: list[str] | None
            - What: The names of the metrics whose weights the file holds; `length` is always written as `distance`
            - Default: None, which writes every metric of the geograph
            - Note: An unknown name raises a ValueError, as in `get_shortest_path`, and a string raises a TypeError
            - Note: With `compact=True`, the file holds the lines only, so `metrics` has no effect

        """
        check_is_not_string(metrics, "metrics")
        if metrics is None:
            metrics = list(self._read_metrics())
        # An unknown name raises the ValueError of a query by this metric
        for metric in metrics:
            self._read_metric(metric)
        metrics = [metric for metric in metrics if metric != "length"]
        has_classes = bool(self.class_table)
        if compact:
            head = (
                '{"type": "GeometryCollection", "geometries": '
                '[{"type": "MultiLineString", "coordinates": ['
            )
            tail = "]}]}"
        else:
            head = '{"type": "FeatureCollection", "features": ['
            tail = "]}"
        # The text of each edge is written as soon as it is built. The
        # separators are those of `json.dump`, so a geograph without classes
        # and metrics gives the same file as scgraph 3.6.
        with open(filename, "w") as f:
            f.write(head)
            separator = ""
            for edge in self._iter_edge_dicts(self._iter_edges()):
                path = [edge["origin_id"], edge["destination_id"]]
                coordinates = [
                    [point[1], point[0]]
                    for point in array_views.get_coordinate_path(
                        (
                            self.intermediate_nodes
                            if save_intermediate_nodes
                            else None
                        ),
                        path,
                        [self.nodes[node_id] for node_id in path],
                    )
                ]
                if compact:
                    item = coordinates
                else:
                    properties = {
                        "origin_idx": edge["origin_id"],
                        "destination_idx": edge["destination_id"],
                        "distance": edge["length"],
                    }
                    if has_classes:
                        properties["edge_class"] = edge["edge_class"]
                        properties["edge_mode"] = edge["edge_mode"]
                    for metric in metrics:
                        # JSON has no infinity: a closed edge gets null
                        weight = edge["metric_weights"][metric]
                        properties["metric_" + metric] = (
                            weight if isfinite(weight) else None
                        )
                    item = {
                        "type": "Feature",
                        "properties": properties,
                        "geometry": {
                            "type": "LineString",
                            "coordinates": coordinates,
                        },
                    }
                f.write(separator + json.dumps(item, allow_nan=False))
                separator = ", "
            f.write(tail)

    def save_as_graphjson(
        self,
        filename: str | os.PathLike,
        save_intermediate_nodes: bool = True,
    ) -> None:
        """
        Function:

        - Save the current geograph as a JSON file that can be used to recreate the geograph later
        - This is particularly useful for larger geographs that you want to save and load later without having to recreate them from scratch
        - Only the graph and nodes are saved, not the methods or any other attributes of the GeoGraph class
        - A geograph that follows turn restrictions is also saved with its `external_node_ids`, `node_mode_ids` and `node_mode_table`. A geograph loaded from the file then follows the turn restrictions too
        - Another geograph loses its node modes. A geograph loaded from the file snaps to every node by default, so its routes can change

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename to save the JSON file as
            - EG: 'custom.graphjson'
                - Stored as: 'custom.graphjson'
                    - In your current directory
            - Note: The filename must end with .graphjson
            - Note: A file inside the `networks/` folder of the default cache directory, or inside a folder `networks/` that holds the `CACHEDIR.TAG` of a build, raises a ValueError: save it elsewhere

        Optional Arguments:

        - `save_intermediate_nodes`
            - Type: bool
            - What: Whether to include the intermediate nodes in the saved JSON file (if they exist)
            - Default: True
        """
        filename = os.fspath(filename)
        if not filename.endswith(".graphjson"):
            raise ValueError("Filename must end with .graphjson")
        check_save_path(filename)
        extra_kwargs = {}
        if self.intermediate_nodes is not None and save_intermediate_nodes:
            extra_kwargs["intermediate_nodes"] = [
                dict(row) for row in self.intermediate_nodes
            ]
        if has_turn_restrictions(self):
            # A load finds the nodes of a junction with these three values
            # (`scgraph/network_model/turn_restrictions.py`). Another geograph is written
            # without them, as release 3.6.0 writes it.
            extra_kwargs["external_node_ids"] = list(self.external_node_ids)
            extra_kwargs["node_mode_ids"] = list(self._read_node_mode_ids())
            extra_kwargs["node_mode_table"] = self.node_mode_table
        with open(filename, "w") as f:
            json.dump(
                {
                    "type": "GeoGraph",
                    "graph": list(self.graph_object.graph),
                    "nodes": list(self.nodes),
                    "default_off_graph_circuity": self.default_off_graph_circuity,
                    "default_node_addition_circuity": self.default_node_addition_circuity,
                    "geograph_units": self.geograph_units,
                    **extra_kwargs,
                },
                f,
            )

    def save_as_scgraph(
        self,
        filename: str | os.PathLike,
        save_intermediate_nodes: bool = True,
        *,
        metadata: dict | None = None,
        coordinate_dtype: Literal["auto", "float64", "int32"] = "auto",
    ) -> str:
        """
        Function:

        - Save the current geograph as a binary network file, much faster to load than graphjson
        - The format is described in ARCHITECTURE.md, section "Network File Format", and in the header of each file
        - Only the graph, the nodes, their ids and node modes, their intermediate nodes, the classes of the edges, the metrics with their weights and the GeoGraph defaults are saved; `default_metric` is not saved
        - The two metrics of `create_elevation_metrics` are saved as the elevations of the edges and of the nodes, in decimetres and metres. After a load, `create_elevation_metrics()` makes the two metrics again from the file
        - The nodes are written node mode by node mode, in the order of `node_modes`, and in Hilbert order within each node mode (nodes close on the globe get close ids); the geograph itself is not renumbered, and each node keeps its id in `external_node_ids`
        - Coordinates that are not finite numbers raise a ValueError

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename to save the network file as
            - Note: The filename must end with .scgraph
            - Note: The file keeps `default_node_addition_circuity` and `default_off_graph_circuity`, and `load_from_scgraph` reads them back. A file without them, such as a file of a pipeline, loads with the defaults of the constructor (4 and 1)
            - Note: A file inside the `networks/` folder of the default cache directory, or inside a folder `networks/` that holds the `CACHEDIR.TAG` of a build, raises a ValueError: save it elsewhere
            - Note: On Windows (C++ build), a file that a live GeoGraph (or its `snap_index`) was loaded from raises a PermissionError: save to another name

        Optional Arguments:

        - `save_intermediate_nodes`
            - Type: bool
            - What: Whether to include the intermediate nodes in the saved file (if they exist)
            - Default: True
        - `metadata`
            - Type: dict | None
            - What: What the file header says about how the network was built, so that it travels with the file: the build metadata, whose fields `scgraph.pipelines` and ARCHITECTURE.md (section "Network File Format") describe, for example its `sources`, each with a `name`; None writes the geograph's own `metadata` (read from the file it was loaded from), and `{}` writes none
            - Default: None
            - Note: Changes made to a geograph after loading are not recorded in it (its `content_sha256` changes); a merge adds the other geograph's `sources`
            - Note: A key scgraph writes itself (`crs`, `metrics`, `node_modes`, `node_order`, ...), or a node mode whose `source` names no entry of `sources` (also with `{}`), raises a ValueError
            - Note: A value that is not a dict or None raises a TypeError
        - `coordinate_dtype`
            - Type: str
            - What: How coordinates are stored: 'float64' exactly, 'int32' rounded to 1e-7 degree (OSM's encoding, about 1 cm; 8 bytes less per node), 'auto' as the geograph's `coordinate_dtype`
            - Default: 'auto'

        Returns:

        - The `content_sha256` of the file: the SHA-256 of every byte after its first 40, also stored in its bytes 8 to 39
        """
        filename = os.fspath(filename)
        if not filename.endswith(".scgraph"):
            raise ValueError(
                f"Filename must end with .scgraph, not {filename!r}"
            )
        if not (metadata is None or isinstance(metadata, dict)):
            raise TypeError(
                f"metadata must be a dict or None, not {metadata!r}"
            )
        if self.default_metric != "length":
            warnings.warn(
                "The file does not keep the default metric "
                f"{self.default_metric!r}. After the load, pass "
                f"metric={self.default_metric!r} to each query, or set "
                "geograph.default_metric.",
                stacklevel=2,
            )
        # The class id and the weights of each edge, in arrays "by edge id": one
        # value for each edge, at the id of the edge. A geograph without classes
        # and without metrics does not read the arrays of its edges here.
        class_table, edge_value_arrays = None, {}
        # The two metrics of `create_elevation_metrics` are saved as the decimetres
        # that they come from
        saved_metrics = {
            name: metric_record
            for name, metric_record in self._read_metrics().items()
            if not metric_record.is_read_from_decimetres
        }
        if self.class_table or saved_metrics or self._elevations:
            geograph_node_first_edge_ids = self._read_edge_arrays(
                check_edge_count=True
            )[0]
            edge_class_ids = self._read_edge_class_ids()
            if edge_class_ids is not None:
                class_table = self.class_table
                edge_value_arrays["edge_class_ids"] = edge_class_ids
            for name, metric_record in saved_metrics.items():
                edge_value_arrays[f"metric_{name}"] = metric_record.weights
            if self._elevations is not None:
                edge_value_arrays.update(
                    zip(network_file.EDGE_ELEVATION_ARRAYS, self._elevations)
                )
        check_save_path(filename)
        # Written in Hilbert order within each node mode (nodes close on the globe get
        # close ids, and the nodes of a node mode stay together); the geograph is not
        # renumbered
        nodes, node_mode_ids = self.nodes, self._read_node_mode_ids()
        try:
            order = get_hilbert_order(nodes, node_mode_ids)
        except (OverflowError, ValueError):
            node = next(
                (
                    i
                    for i, point in enumerate(nodes)
                    if not all(map(isfinite, point))
                ),
                None,
            )
            if node is None:
                raise
            raise ValueError(
                f"Node {node} has coordinates that are not finite numbers"
            ) from None
        if all(map(eq, order, range(len(order)))):
            order = None  # already in that order: written as it is
        old = range(len(nodes)) if order is None else order
        # In the order searches visit the edges, so that the file gives the same paths
        node_first_edge_ids, edge_destination_node_ids, weights = (
            self.graph_object._get_edge_arrays(order)
        )
        if order is not None and edge_value_arrays:
            edge_value_arrays = {
                name: _reorder_edge_values(
                    edge_values, geograph_node_first_edge_ids, order
                )
                for name, edge_values in edge_value_arrays.items()
            }
        arrays = {
            "node_first_edge_ids": node_first_edge_ids,
            "edge_destination_node_ids": edge_destination_node_ids,
            "metric_length": weights,
            **edge_value_arrays,
        }
        node_points = array("d", (value for i in old for value in nodes[i][:2]))
        # None: each node's id is its position
        external_node_ids = self.external_node_ids.array(order)
        if external_node_ids is not None:
            arrays["external_node_ids"] = external_node_ids
        if self._elevations is not None:
            node_elevations = self._elevations[2]
            arrays["node_elevations_m"] = array(
                "h", (node_elevations[i] for i in old)
            )
        # With one node mode, every node keeps the node mode id 0
        if len(self.node_mode_table) > 1:
            node_mode_ids = array("B", (node_mode_ids[i] for i in old))
        metadata = {
            **network_file.build_header_metadata(
                self.metadata if metadata is None else metadata,
                node_mode_table=self.node_mode_table,
                node_mode_ids=node_mode_ids,
                metric_table=self.metric_table[:1]
                + [record.get_info() for record in saved_metrics.values()],
                class_table=class_table,
            ),
            **{
                key: getattr(self, key)
                for key in network_file.GEOGRAPH_DEFAULT_KEYS
            },
        }
        shapes = self.intermediate_nodes if save_intermediate_nodes else None
        if shapes is not None:
            starts, points = array("i", [0]), array("d")
            for new, origin in enumerate(old):
                # Nodes added after loading (add_coord_node, merges) have no shapes
                row = shapes[origin] if origin < len(shapes) else {}
                for edge in range(
                    node_first_edge_ids[new], node_first_edge_ids[new + 1]
                ):
                    destination_id = old[edge_destination_node_ids[edge]]
                    for latitude, longitude in row.get(destination_id, ()):
                        if not (isfinite(latitude) and isfinite(longitude)):
                            raise ValueError(
                                f"The shape of edge {origin} -> {destination_id} has a point "
                                "that is not a finite number"
                            )
                        points.append(latitude)
                        points.append(longitude)
                    starts.append(len(points) // 2)
            arrays["edge_first_shape_point_ids"] = starts
        point_arrays = [node_points] + ([points] if shapes is not None else [])
        if coordinate_dtype == "auto":
            coordinate_dtype = self.coordinate_dtype
        arrays.update(
            zip(
                network_file.POINT_ARRAYS,
                encode_coordinates(point_arrays, coordinate_dtype),
            )
        )
        return network_file.write(filename, arrays, metadata=metadata)

    # Load Methods
    @staticmethod
    def load_from_geojson(
        filename: str | os.PathLike,
        precision: int = 5,
        pct_to_keep: float = 100,
        min_points: int = 3,
        load_intermediate_nodes: bool = True,
        silent: bool | None = None,
        reduce_iterations: int = -1,
        lazy: bool = False,
        *,
        max_km_between_nodes: float | None = None,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from an arbitrary geojson file (GeometryCollection or FeatureCollection)
        - This function
            - Merges all LineStrings and MultiLineStrings into a single MultiLineString
            - Simplifies the MultiLineString to reduce the number of points using a percentage based Visvalengam simplification algorithm
            - Rounds the coordinates to the specified precision
            - Merges lines that start and end at the same location after rounding
            - Converts the MultiLineString into a GeoGraph object
            - Numbers the nodes along a Hilbert curve (nodes close on the globe get close ids); without `max_km_between_nodes`, `external_node_ids[i]` is node i's id before this ordering (the numbering of earlier versions)
        - Note:
            - All edges read in will be undirected


        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename of the geojson file to load
            - EG: 'custom.geojson'
                - Stored as: 'custom.geojson'
                    - In your current directory

        Optional Arguments:

        - `precision`
            - Type: int
            - What: Decimal places to round coordinates when loading and simplifying the lines
            - Default: 5
        - `pct_to_keep`
            - Type: int|float
            - What: Percentage of the interior line points to keep (note the ends are always kept)
            - Default: 100
        - `min_points`
            - Type: int
            - What: Minimum number of points to keep in the simplified line (The ends are always kept but should be included in this count)
            - Default: 3
        - `load_intermediate_nodes`
            - Type: bool
            - What: Whether to keep the shape of each edge (its intermediate points) in the GeoGraph object
            - Default: True
            - Note: Only used with `max_km_between_nodes`; otherwise every point is a node and edges have no intermediate points.
        - `silent`
            - Deprecated and without effect. scgraph reports its messages through `logging`.
        - `reduce_iterations`
            - Type: int
            - What: Number of reduction iterations to perform upon loading. If -1, the default, reduces iteratively until convergence, with the default reduction rule of `create_reduction`. If 0, loads the network with no reduction, as release 3.6 did. Route lengths are the same in both cases, up to rounding in their last digits.
            - Default: -1
            - Note: A reduction makes the first query longer, and each later query faster. `guides/routing.md` (section *Graph Reduction*) says when to pass 0.
        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False
        - `max_km_between_nodes`
            - Type: float | int | None
            - What: With None, every point of a polyline is a node. With a number of km, the nodes are the points where polylines meet or end. A polyline is also cut at the first point where the edge since the previous node reaches this length. The other points become the shape of the edges, whose length is the length of their full polyline
            - Default: None
            - Note: Useful for sources with many points per line, such as rail or road networks, to keep the graph small
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        warn_deprecated_parameter("silent", silent)
        check_loader_arguments(reduce_iterations, lazy)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_geojson(
                    filename=filename,
                    precision=precision,
                    pct_to_keep=pct_to_keep,
                    min_points=min_points,
                    load_intermediate_nodes=load_intermediate_nodes,
                    reduce_iterations=reduce_iterations,
                    lazy=False,
                    max_km_between_nodes=max_km_between_nodes,
                )
            )
        if max_km_between_nodes is not None:
            # A vertex is (id, point). Its id is its (longitude, latitude) tuple in the
            # file, so that the vertices at one place are one vertex.
            lines = [
                [(tuple(lon_lat), [lon_lat[1], lon_lat[0]]) for lon_lat in line]
                for line in simplify_geojson(
                    filename_in=filename,
                    precision=precision,
                    pct_to_keep=pct_to_keep,
                    min_points=min_points,
                )
            ]
            uses = Counter(vertex_id for line in lines for vertex_id, _ in line)
            junctions = {
                vertex_id for vertex_id, count in uses.items() if count > 1
            }
            # A GeoGraph numbers its nodes by index, so the node ids are dropped
            graph, nodes, shapes = build_graph_from_polylines(
                ((0, line) for line in lines), junctions, max_km_between_nodes
            )
            geograph = GeoGraph(
                graph=graph,
                nodes=nodes,
                intermediate_nodes=shapes if load_intermediate_nodes else None,
                coordinate_dtype=get_coordinate_dtype_for_precision(precision),
            )
            geograph.create_reduction(reduce_iterations, lazy=True)
            return geograph
        data = parse_geojson(
            filename_in=filename,
            precision=precision,
            pct_to_keep=pct_to_keep,
            min_points=min_points,
            # load_intermediate_nodes=load_intermediate_nodes,
        )
        # In Hilbert order: nodes close on the globe get close ids
        geograph = renumber_in_hilbert_order(
            GeoGraph(
                graph=data["graph"],
                nodes=data["nodes"],
                coordinate_dtype=get_coordinate_dtype_for_precision(precision),
            )
        )
        geograph.create_reduction(reduce_iterations, lazy=True)
        return geograph

    @staticmethod
    def load_from_osm(
        filename: str | os.PathLike,
        *,
        classes: Iterable[str] | None = None,
        select: Callable | None = None,
        tag_keys: tuple[str, ...] | None = None,
        max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
        min_component_nodes: int | None = None,
        load_intermediate_nodes: bool = True,
        reduce_iterations: int = -1,
        lazy: bool = False,
        load_turn_restrictions: bool = True,
        traveler: str = "car",
        vehicle_height_meters: float | None = None,
        vehicle_weight_tonnes: float | None = None,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from an OpenStreetMap file (`.osm.pbf`, `.osm` or `.osm.bz2`)
        - Needs the optional dependency `osmium`: `pip install scgraph[osm]`
        - A **way** of OpenStreetMap is a line of a road, of a railway or of another feature. `classes` says which kinds of ways the network keeps. By default, the load keeps the main roads and the ferries for a car
        - The **traveler** says which of these ways are open, and in which directions (`traveler`). A way closed to the traveler is left out. The routes of the network are the routes of the traveler
        - The **class** of an edge is the kind of its way, such as `motorway`, and `get_edges` gives the class of each edge. The geograph lists the kept classes in its attribute `class_table`: one row `{"name", "edge_mode"}` for each name given (its attribute `classes` gives the names), or for each default name of the traveler, in alphabetical order. With a `select` that gives classes, it has the rows of `scgraph.pipelines.CLASS_TABLE`
        - A railway line and a ferry go both ways
        - Ways meet only where they share an OSM node: roads that cross on a bridge or in a tunnel are not connected. A ferry is the exception: it joins the road nodes closest to its two ends, when both are within 2 km (`scgraph.sources.osm.reader.FERRY_END_KM`)
        - Each edge has the length of its drawing, in kilometers, so it is never shorter than the straight line between its ends. The edge of a ferry goes from one road node to the other: its length is the length of the ferry route, plus the straight line from each end of the route to the road node that it joins
        - One edge at most goes from a node to another. Of two ways of one class between the same two nodes, the shortest is kept. A longer way of another class is kept too, with one more node at its middle: this node has an id below zero in `external_node_ids`
        - Nodes are the OSM nodes where kept ways meet or end; a way is also cut at the first point where the edge since the previous node reaches `max_km_between_nodes`, except a bridge or a tunnel, which is cut only where it meets another way
        - Nodes are numbered along a Hilbert curve (nodes close on the globe get close ids), and `external_node_ids[i]` is node i's OSM id
        - A route makes no turn that a turn restriction of the file forbids to the traveler (`load_turn_restrictions`)
        - Some junctions then have more than one node, with the same point and the same external id. `scgraph/network_model/turn_restrictions.py` explains these nodes
        - Conditional turn restrictions and a turn restriction on a ferry are not read
        - The load builds its graph with `scgraph.sources.osm.reader` and `scgraph.network_assembly.assembly`, as the OpenStreetMap pipelines do, on one node mode: it reads and cuts the ways, builds the graph, keeps the strongly connected components (`min_component_nodes`) and orders the nodes. It neither contracts chains nor simplifies shapes
        - The pipelines of the released networks read no access tag on a road: they keep every main road
        - Memory: about 24 bytes for each node of the kept ways, and at most 64 MiB to read the file, whatever its size (`scgraph.sources.osm.id_filter`)

        Required Arguments:

        - `filename`
            - Type: str | os.PathLike | source object
            - What: The path of the OpenStreetMap file, for example an extract downloaded from https://download.geofabrik.de, or a source object as `scgraph.sources.osm.reader.locate_ways` takes

        Optional Arguments:

        - `classes`
            - Type: Iterable[str]
            - What: The names of the classes of the ways to keep
                - Named lists: `scgraph.sources.osm.reader` gives tuples of names, and `+` joins them. `STREETS_FOR_CARS` keeps every street of a city, and `LOCAL_STREETS + CYCLEWAYS` keeps the streets of a town and the cycleways. The guide *Networks* gives each named list with its use
                - Roads: the class of a road is its `highway` value in OpenStreetMap. `["motorway", "motorway_link"]` keeps the motorways. A name is one of the `highway` values of a road or of a path in the OpenStreetMap wiki, such as `residential` or `cycleway`: `scgraph.sources.osm.reader.HIGHWAY_VALUES` holds them
                - Ferries: `ferry` and `shuttle_train`. Give them together with classes of roads, because a ferry joins two road nodes
                - Railway lines: `rail_highspeed` is a line with `highspeed=yes`. Of the other lines, `rail_main` has `usage=main`, `rail_branch` has `usage=branch`, and `rail_other` has another `usage` value or none
            - Default: None: the default classes of the traveler, with the ferries. For a car and a truck, they are the main roads (`motorway`, `trunk`, `primary` and their links). For a bike, they are `STREETS_FOR_BIKES`, and for a walker `STREETS_FOR_WALKERS`
            - Note: One call reads roads and ferries, or railway lines. `build_geograph("osm_region_multimodal", region=...)` builds a network that joins roads and railway lines
            - Note: A name that is not a class raises a ValueError before the file is read, with the closest name: `residental` gives `residential`. For another `highway` value, pass `select`: these ways then have no class
            - Note: A name may have no edge in the geograph: no way of the file has this class, or its ways are in a dropped component (`min_component_nodes`). The load logs these names at INFO
        - `select`
            - Type: Callable (tags -> int | tuple[int, str] | None), the tags of a way read as `tags.get(key)` or `key in tags`
            - What: Gives, from the tags of a way, its direction: 1 (one way, along its drawing), -1 (one way, against it), 0 (both ways), or None to leave the way out. In place of the direction, it may give a pair: the direction and the class of the way, a name of `scgraph.pipelines.CLASS_TABLE`
            - Default: None: the ways of `classes`
            - Note: `select` is for the ways that `classes` cannot name, such as a waterway. A call gives `classes` or `select`, not both
            - Note: When `select` gives a direction alone for every way, the geograph has no classes. `select` gives a class to every way that it keeps, or to none
            - Example: `lambda tags: 0 if tags.get("waterway") in ("river", "canal") else None`, with `tag_keys=("waterway",)`, for rivers and canals, both ways
            - Note: Called for each way in two passes over the file: it must give the same answer each time
        - `tag_keys`
            - Type: tuple[str, ...]
            - What: With `select`: a way reaches `select` only if it has one of these tag keys at least. osmium leaves out the other ways before Python sees them, which is faster. With an empty tuple, every way reaches `select`
            - Default: None: `("highway",)`
            - Note: Give the tag keys that `select` reads, for example `("waterway",)`. A call without `select` gives no `tag_keys`: the load knows the tag keys of its classes
        - `max_km_between_nodes`
            - Type: float
            - What: Length in kilometers at which a way is cut into a new edge (at the next point of the way), so that origins and destinations can attach close to where they are. Pass `math.inf` to cut a way only where it meets another kept way or ends. None is refused with a TypeError
            - Default: 2 (`scgraph.sources.osm.reader.MAX_KM_BETWEEN_NODES`)
            - Note: This differs from `load_from_geojson`, where None makes every point a node
        - `min_component_nodes`
            - Type: int | None
            - What: The smallest number of nodes of a kept strongly connected component: a part of the network where every node can reach every other. A dropped part holds one-way dead ends, or fragments that the border of the extract cut off
            - Default: None: the load keeps only the largest component, so that origins and destinations are never placed on a dropped part
            - Note: 0 keeps every node and every edge. A number above 0 drops the edges between two components, and parts without a road link to the others, such as islands, if they are smaller
        - `load_intermediate_nodes`
            - Type: bool
            - What: Whether to keep the shape of each edge, to draw routes
            - Default: True
        - `reduce_iterations`
            - Type: int
            - What: Number of reduction iterations to perform upon loading. If -1, the default, reduces iteratively until convergence, with the default reduction rule of `create_reduction`. If 0, loads the network with no reduction, as release 3.6 did. Route lengths are the same in both cases, up to rounding in their last digits.
            - Default: -1
            - Note: A reduction makes the first query longer, and each later query faster. `guides/routing.md` (section *Graph Reduction*) says when to pass 0.
        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False
        - `load_turn_restrictions`
            - Type: bool
            - What: Whether to read the turn restrictions of the file (the relations with `type=restriction`): a route then makes no turn that one of them forbids to the traveler; if False, a route may make any turn
            - Default: True
            - Note: Some junctions then have more than one node, with the same point and the same external id (`scgraph/network_model/turn_restrictions.py`)
            - Note: The turn restrictions are read in one more pass over the file
        - `traveler`
            - Type: str
            - What: Who follows the routes of the network: `"car"`, `"truck"`, `"bike"` or `"walker"`. The load reads the tags of each way for this traveler. The docstring of `scgraph.sources.osm.traveler_rules` gives each rule with its tags
                - Access: a tag such as `access=private`, `hgv=no` or `bicycle=no` closes a way. The most exact tag decides: `access=private` with `foot=yes` is open to a walker. A way for local traffic (`destination`) stays open. A bike takes a footway only where a tag such as `bicycle=yes` opens it, and a car takes no footway, cycleway or path without such a tag
                - Directions: a car, a truck and a bike follow the one-way streets. A bike goes both ways where `oneway:bicycle=no`. A walker goes both ways on every way
                - Turn restrictions: a car, a truck and a bike follow their own. A walker follows none
            - Default: `"car"`
            - Note: The traveler has no effect on railway lines
            - Note: With `select`, the caller decides the open ways and their directions, and the traveler chooses the turn restrictions only
            - Note: When `classes` names a class that is closed to the traveler without a tag, such as `cycleway` for a car, the load warns: the named list of a bike needs `traveler="bike"`
        - `vehicle_height_meters`
            - Type: float | None
            - What: The height of the vehicle, in meters. A way with a lower `maxheight` is left out. `maxheight=13'9"` is read as 4.19 m
            - Default: None: the load reads no height limit
            - Note: For a car and a truck only. For a bike or a walker, the load warns and reads no limit
        - `vehicle_weight_tonnes`
            - Type: float | None
            - What: The weight of the vehicle, in tonnes. A way with a lower `maxweight` or `maxweightrating` is left out, and for a truck a lower `maxweight:hgv` too. `maxweight=2.5 st` is read as 2.27 t
            - Default: None: the load reads no weight limit
            - Note: For a car and a truck only. For a bike or a walker, the load warns and reads no limit

        Raises:

        - `ImportError` if the optional dependency `osmium` is not installed
        - `TypeError` if `classes` is a string: give a list of names
        - `TypeError` if `max_km_between_nodes` is not a number: pass `math.inf` for no cut by length
        - `ValueError` if `classes` comes with `select`, or `tag_keys` without `select`
        - `ValueError` if `classes` is empty, holds a name that is not a class, names roads and railway lines together, names ferries alone, or names a class of a sea lane or of a flight
        - `ValueError` if `traveler` is not one of the four names, or a vehicle limit is not a number above 0, or comes with `select`
        - `ValueError` if no way of the file is kept
        - `ValueError` if `select` returns a value that is not 1, -1, 0, None, or a pair of a direction and a name of `scgraph.pipelines.CLASS_TABLE`. `True` and `False` are refused too
        - `ValueError` if `select` gives a class to some of the kept ways only
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        if not isinstance(max_km_between_nodes, Real):
            raise TypeError(
                f"max_km_between_nodes must be a number of km, not "
                f"{max_km_between_nodes!r}: pass math.inf to cut a way only "
                "where it meets another way or ends"
            )
        if classes is not None and select is not None:
            raise ValueError("load_from_osm takes classes or select, not both")
        if tag_keys is not None and select is None:
            raise ValueError(
                "tag_keys is read with select only: remove tag_keys, or give select"
            )
        check_traveler(traveler)
        if select is not None and (
            vehicle_height_meters is not None
            or vehicle_weight_tonnes is not None
        ):
            raise ValueError(
                "The vehicle limits are read with classes, not with select"
            )
        vehicle_height_meters, vehicle_weight_tonnes = resolve_vehicle_limits(
            traveler, vehicle_height_meters, vehicle_weight_tonnes
        )
        if select is None:
            # A wrong name is refused now, and not at the first use of a lazy load.
            # The names are read once, here, so `classes` may be an iterator.
            class_names, edge_mode = resolve_classes(classes, traveler)
            if classes is not None:
                classes = class_names
                if edge_mode == "road":
                    warn_of_closed_classes(class_names, traveler)
        check_loader_arguments(reduce_iterations, lazy)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_osm(
                    filename=filename,
                    classes=classes,
                    select=select,
                    tag_keys=tag_keys,
                    max_km_between_nodes=max_km_between_nodes,
                    min_component_nodes=min_component_nodes,
                    load_intermediate_nodes=load_intermediate_nodes,
                    reduce_iterations=reduce_iterations,
                    lazy=False,
                    load_turn_restrictions=load_turn_restrictions,
                    traveler=traveler,
                    vehicle_height_meters=vehicle_height_meters,
                    vehicle_weight_tonnes=vehicle_weight_tonnes,
                )
            )
        from scgraph.network_assembly import assembly
        from scgraph.sources.osm.reader import (
            build_selects_for_classes,
            build_way_pieces,
        )
        from scgraph.sources.osm.reader import (
            list_forbidden_turns,
            read_turn_restrictions,
        )

        if select is None:
            geograph_classes = [
                {"name": name, "edge_mode": edge_mode} for name in class_names
            ]
            select, select_ferries, tag_keys = build_selects_for_classes(
                class_names,
                edge_mode,
                traveler,
                vehicle_height_meters,
                vehicle_weight_tonnes,
            )
            class_ids = {
                name: class_id for class_id, name in enumerate(class_names)
            }
            # The names that the caller gave: the load reports those without an edge
            given_class_ids = class_ids if classes is not None else {}
        else:
            # A `select` of the caller gives names of `CLASS_TABLE`, as a pipeline does
            class_names = select_ferries = class_ids = None
            given_class_ids = {}
            if tag_keys is None:
                tag_keys = ("highway",)
            geograph_classes = [dict(row) for row in CLASS_TABLE]
        # The functions that the OpenStreetMap pipelines build their graph with,
        # without the hubs and without the contraction of the chains. The shapes
        # are kept as they are.
        pieces = build_way_pieces(
            filename,
            {"ways": select},
            tag_keys,
            max_km_between_nodes,
            optional_modes=("ways",),
            shape_tolerance_meters=None,
            ferry_selects={"ways": select_ferries} if select_ferries else None,
            class_ids=class_ids,
        )["ways"]
        if not len(pieces.km):
            raise ValueError(
                f"No way of {filename} has one of the tag keys {tag_keys} and "
                + (
                    "is kept by select"
                    if class_names is None
                    else f"one of the classes {class_names}"
                )
            )
        arrays = assembly.build_graph_from_pieces(pieces)
        forbidden_turns = list_forbidden_turns(
            arrays,
            (
                read_turn_restrictions(filename, traveler)
                if load_turn_restrictions
                else []
            ),
        )
        arrays = assembly.forbid_turns(arrays, forbidden_turns)
        arrays = assembly.keep_components(arrays, min_component_nodes)
        if given_class_ids:
            kept_class_ids = set(arrays["edge_class_ids"])
            names_without_an_edge = [
                name
                for name, class_id in given_class_ids.items()
                if class_id not in kept_class_ids
            ]
            if names_without_an_edge:
                logger.info(
                    "The geograph of %s has no edge of the classes %s",
                    filename,
                    names_without_an_edge,
                )
        arrays = assembly.order_nodes(arrays)
        edge_arrays = (
            arrays["node_first_edge_ids"],
            arrays["edge_destination_node_ids"],
            arrays["metric_length"],
        )
        # The arrays are the edges of the new graph, in the same order
        geograph = GeoGraph._build_from_edge_arrays(
            edge_arrays,
            arrays.get("edge_class_ids"),
            edge_is_bridge_or_tunnel=arrays.get("edge_is_bridge_or_tunnel"),
            graph=Graph._from_edge_arrays(*edge_arrays),
            nodes=array_views.NodePoints(arrays["node_points"]),
            intermediate_nodes=(
                array_views.EdgeShapes(arrays)
                if load_intermediate_nodes
                else None
            ),
            external_node_ids=arrays["external_node_ids"],
            coordinate_dtype="int32",  # OSM's own: 1e-7 degree
            class_table=(
                geograph_classes if "edge_class_ids" in arrays else None
            ),
            node_mode_table=(
                [{"name": None, "has_turn_restrictions": True}]
                if load_turn_restrictions
                else None
            ),
        )
        geograph.create_reduction(reduce_iterations, lazy=True)
        return geograph

    @staticmethod
    def load_from_graphjson(
        filename: str | os.PathLike,
        reduce_iterations: int = -1,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from a JSON file that was saved using the `save_as_graphjson` method
        - Edge shapes are read as the points between their edge's two nodes, from origin to destination: nodes they repeat (files saved by released versions) are dropped, a shape running from destination to origin is reversed, and an edge left without points has no shape

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename of the JSON file to load
            - EG: 'custom.json'
                - Stored as: 'custom.json'
                    - In your current directory

        Optional Arguments:

        - `reduce_iterations`
            - Type: int
            - What: Number of reduction iterations to perform upon loading. If -1, the default, reduces iteratively until convergence, with the default reduction rule of `create_reduction`. If 0, loads the network with no reduction, as release 3.6 did. Route lengths are the same in both cases, up to rounding in their last digits.
            - Default: -1
            - Note: A reduction makes the first query longer, and each later query faster. `guides/routing.md` (section *Graph Reduction*) says when to pass 0.
        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False

        Returns:

        - A GeoGraph object with the graph and nodes loaded from the JSON file
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        check_loader_arguments(reduce_iterations, lazy)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_graphjson(
                    filename=filename,
                    reduce_iterations=reduce_iterations,
                    lazy=False,
                )
            )
        filename = os.fspath(filename)
        if not filename.endswith(".graphjson"):
            raise ValueError("Filename must end with .graphjson")
        with open(filename, "r") as f:
            data = json.load(f)
        if data.get("type", None) != "GeoGraph":
            raise ValueError(
                "JSON file is not a valid GeoGraph. Ensure it was saved using the save_as_graphjson method."
            )
        data.pop("type")
        # Clean the graph data such that all keys are ints (JSON only allows string keys, but we want int keys for the graph)
        data["graph"] = [
            {int(k): v for k, v in item.items()} for item in data["graph"]
        ]
        if data.get("intermediate_nodes") is not None:
            data["intermediate_nodes"] = [
                {int(k): v for k, v in item.items()}
                for item in data["intermediate_nodes"]
            ]
            # Files saved by scgraph 3.0 to 3.6 repeat each edge's two nodes in its shape
            _keep_interior_points(data["intermediate_nodes"], data["nodes"])
        geograph = GeoGraph(**data)
        geograph.create_reduction(reduce_iterations, lazy=True)
        return geograph

    @staticmethod
    def get_scgraph_info(filename: str | os.PathLike) -> dict:
        """
        Function:

        - What a binary network file holds, read from its header without loading the network
        - A damaged or foreign file raises a ValueError

        Required Arguments:

        - `filename`
            - Type: str
            - What: The network file (.scgraph) to read

        Returns:

        - A dict with the keys of the metadata of the file (`metrics`, `sources`, `node_modes` with the `node_count` of each node mode, `classes`, `pipeline`, ...), then `content_sha256`, `format_version`, `nodes`, `edges`, `coordinate_dtype`, `has_intermediate_nodes` and `has_external_node_ids`
            - `nodes` and `edges` are counts. `has_intermediate_nodes` and `has_external_node_ids` are True when the file holds these arrays
            - With `sources`, the dict also has `attribution`, the credit line to cite with results ("credit (license); ..."), and `data_up_to`, the newest `version` of a source that is a date, or None if no source has one
        """
        return network_file.get_scgraph_info(filename)

    @staticmethod
    def load_from_scgraph(
        filename: str | os.PathLike,
        reduce_iterations: int = -1,
        lazy: bool = False,
        *,
        node_modes: list[str] | None = None,
        load_elevation_metrics: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from a binary network file saved with `save_as_scgraph`
        - The file is checked before use: a damaged or foreign file raises a ValueError (in the C++ build, damaged edge shapes raise it when they are read)
        - In the C++ build, the file is mapped and read in place while the geograph or its `snap_index` is alive; on Windows it can't be replaced or deleted meanwhile
        - `nodes` reads the file's coordinates: `nodes[i]` is a new list each time, so replace a node with `nodes[i] = [latitude, longitude]`
        - `intermediate_nodes` reads the file's edge shapes when asked for, read-only: `intermediate_nodes[i]` is a new mapping {destination: shape} each time, so editing a shape changes nothing and assigning raises a TypeError
        - `external_node_ids` reads the file's node ids, if it has them (otherwise each node's id is its position); `node_mode_ids` and `node_modes` give the node mode of each node
        - `classes` holds the classes of the file, if it has them, and `get_edges` gives the class of each edge
        - `metrics` holds the metrics of the file, with their weights. These raw metrics have no definition, so an edit of the network removes them with a `UserWarning` (see `add_edge`). `default_metric` is 'length'
        - `metadata` holds what the file says about how the network was built (`sources`, `pipeline`, ...), which `save_as_scgraph` writes back by default
        - `scgraph_file` is the path of the file that was read: `GeoGraph.get_scgraph_info(geograph.scgraph_file)` gives its `content_sha256` and the credit line to cite (`attribution`). A later change of the geograph, such as a merge, does not change `scgraph_file`.
        - The snapping index (`snap_index`) is built while loading, so that the first query is as fast as the next ones. On a file with road nodes and other nodes, the first query also builds the index of the road nodes

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename of the network file to load
            - Note: The filename must end with .scgraph

        Optional Arguments:

        - `reduce_iterations`
            - Type: int
            - What: Number of reduction iterations to perform upon loading. If -1, the default, reduces iteratively until convergence, with the default reduction rule of `create_reduction`. If 0, loads the network with no reduction, as release 3.6 did. Route lengths are the same in both cases, up to rounding in their last digits.
            - Default: -1
            - Note: A reduction makes the first query longer, and each later query faster. `guides/routing.md` (section *Graph Reduction*) says when to pass 0.
        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False
        - `node_modes`
            - Type: list[str] | None
            - What: The names of the node modes to load (see `node_modes`): only their nodes and the edges between them, in the order of the file; the file's metadata (sources, attribution, as `scgraph_info` gives it) stays the whole file's
            - Note: The attributes `node_modes` and `node_mode_table` of the loaded geograph describe every node mode of the file, whatever this parameter keeps, because `node_mode_ids` are positions in them
            - Default: None (every node mode)
        - `load_elevation_metrics`
            - Type: bool
            - What: Whether to create `elevation_gain` and `elevation_loss` from the elevations stored in the file right after loading. Raises a `TypeError` for a non-bool value and a `ValueError` if the file holds no elevations
            - Default: False
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        check_is_not_string(node_modes, "node_modes")
        check_load_elevation_metrics(load_elevation_metrics)
        check_loader_arguments(reduce_iterations, lazy)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_scgraph(
                    filename=filename,
                    reduce_iterations=reduce_iterations,
                    lazy=False,
                    node_modes=node_modes,
                    load_elevation_metrics=load_elevation_metrics,
                )
            )
        filename = os.fspath(filename)
        if not filename.endswith(".scgraph"):
            raise ValueError("Filename must end with .scgraph")
        # The C++ graph reads the edges in place and checks them. The edges are in the
        # mapped file, or in the new arrays of a selection of node modes.
        # Not a choice of kernel: the test chooses a layout of the data.
        mapped = Graph.__module__ == "scgraph.cpp"
        with log_step(
            logger,
            "read the network file",
            {"file": filename, "mapped": mapped},
        ) as values:
            arrays, metadata = network_file.read(filename, mapped, node_modes)
            values["nodes"] = len(arrays["node_points"]) // 2
            values["edges"] = len(arrays["edge_destination_node_ids"])
        edge_arrays = (
            arrays["node_first_edge_ids"],
            arrays["edge_destination_node_ids"],
            arrays["metric_length"],
        )
        try:
            graph = Graph._from_edge_arrays(*edge_arrays)
            for row in metadata["metrics"][1:]:
                check_weights(
                    row["name"],
                    arrays[f"metric_{row['name']}"],
                    *edge_arrays[:2],
                )
        except ValueError as error:
            raise ValueError(f"{filename}: {error}") from error
        # The arrays of the file are the edges of the new graph, in the same order
        geograph = GeoGraph._build_from_edge_arrays(
            edge_arrays,
            arrays.get("edge_class_ids"),
            {
                row["name"]: Metric(
                    row["name"],
                    row.get("units"),
                    row.get("description"),
                    arrays[f"metric_{row['name']}"],
                    row["off_graph_weight_per_km"],
                )
                for row in metadata["metrics"][1:]
            },
            elevations=(
                tuple(arrays[name] for name in network_file.ELEVATION_ARRAYS)
                if network_file.ELEVATION_ARRAYS[0] in arrays
                else None
            ),
            graph=graph,
            nodes=array_views.NodePoints(arrays["node_points"]),
            intermediate_nodes=(
                array_views.EdgeShapes(arrays)
                if "edge_first_shape_point_ids" in arrays
                else None
            ),
            geograph_units=metadata["metrics"][0]["units"],
            **{
                key: metadata[key]
                for key in network_file.GEOGRAPH_DEFAULT_KEYS
                if key in metadata
            },
            external_node_ids=arrays.get("external_node_ids"),
            # A count of nodes would be wrong after an edit: the save counts them
            node_mode_table=[
                {
                    key: value
                    for key, value in row.items()
                    if key != "node_count"
                }
                for row in metadata.get("node_modes")
                or get_default_node_mode_table()
            ],
            coordinate_dtype=network_file.get_coordinate_dtype(arrays),
            class_table=(
                metadata["classes"] if "edge_class_ids" in arrays else None
            ),
        )
        # The read checked that the node counts of the node modes add up to the
        # nodes, so these ids are valid. The constructor would check each id again,
        # in a Python loop over the nodes.
        if "node_modes" in metadata:
            geograph.node_mode_ids = build_node_mode_ids(
                metadata["node_modes"], node_modes
            )
        geograph.metadata = {
            key: value
            for key, value in metadata.items()
            if key not in network_file.RESERVED_METADATA_KEYS
        }
        geograph.scgraph_file = filename
        geograph._length_description = metadata["metrics"][0].get("description")
        if load_elevation_metrics:
            if geograph._elevations is None:
                raise ValueError(
                    f"{filename}: this network file holds no elevations, so "
                    "`load_elevation_metrics=True` cannot create the elevation metrics"
                )
            geograph.create_elevation_metrics()
        geograph.create_reduction(reduce_iterations, lazy=True)
        # Every route snaps its points (node ids depend on how the file was sorted): the
        # index is built now, not at the first query (an empty network has none)
        if len(geograph.nodes):
            try:
                geograph.snap_index  # noqa: B018 (reading it builds the index)
            except ValueError as error:  # e.g. coordinates that are not finite
                raise ValueError(f"{filename}: {error}") from error
        return geograph

    @staticmethod
    def load_from_osmnx_graph(
        osmnx_graph: "networkx.MultiDiGraph",
        coord_precision: int = 5,
        weight_precision: int = 3,
        weight_key: Literal["length", "travel_time"] = "length",
        off_graph_travel_speed: float | None = None,
        load_intermediate_nodes: bool = True,
        silent: bool | None = None,
        reduce_iterations: int = -1,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from an OSMnx graph object
        - This function:
            - Will convert the OSMnx graph into a GeoGraph object
            - Rounds the coordinates to the specified precision
            - Rounds the lengths (in kilometers) and the travel times (in seconds) to the specified precision
            - This preserves directionality of edges from the OSMnx graph
            - Numbers the nodes along a Hilbert curve (nodes close on the globe get close ids); `external_node_ids[i]` is node i's OSMnx id (its OSM id), when the ids are integers
            - Keeps the `highway` value of each edge as its class, of the edge mode `road` (see `class_table` and `get_edges`): the first value when `highway` is a list, and no class for an edge without `highway`
            - The lengths of the geograph are always the `length` of the edges, in kilometers
            - Keeps the `travel_time` of each edge as the metric `travel_time`, in seconds, when every edge has one: `get_shortest_path(metric="travel_time")` then finds the fastest path. Its result has the kilometers of this path in `length` and its seconds in `metric_totals["travel_time"]`
            - The weight of an off-graph leg, the straight line between a query point and its node, is its kilometers times 3600 / `off_graph_travel_speed` seconds in the metric `travel_time`, or times 240 seconds without a speed
            - Of several edges from one node to another, keeps the one with the smallest value of `weight_key`, with its length, its class and its travel time. So with the weight key 'length', `travel_time` holds the time of the shortest edge, which may not be the fastest

        Required Arguments:

        - `osmnx_graph`
            - Type: osmnx.graph
            - What: The OSMnx graph object to load
            - EG: G

        Optional Arguments:

        - `coord_precision`
            - Type: int
            - What: Decimal places to round coordinates when loading the graph
            - Default: 5
        - `weight_precision`
            - Type: int
            - What: Decimal places to round weights when loading the graph
            - Default: 3
            - Note: By default, OSMNX returns meters, but they are adjusted to kilometers in this function before rounding
        - `weight_key`
            - Type: str
            - What: The edge attribute that the queries minimise. It sets the `default_metric` of the geograph: the metric of a query that names no `metric`
            - Options:
                - 'length': Use the length attribute (in kilometers)
                - 'travel_time': Use the travel_time attribute (in seconds). Every edge must have one
            - Default: 'length'
            - Note: With 'travel_time', a query without `metric` finds the fastest path: `length` is its kilometers and `metric_totals["travel_time"]` its seconds. `metric="length"` finds the shortest path on the same geograph
        - `off_graph_travel_speed`
            - Type: int | float | None
            - What: The travel speed (km/h) to assume for off-graph travel in the metric `travel_time`
            - Default: None
            - Options:
                - If a number, the weight of 1 km off the graph is 3600 / speed seconds in the metric `travel_time` (`off_graph_weight_per_km`)
                - If None, the weight of 1 km off the graph is 240 seconds: 15 km/h
            - Note: The speed does not change the lengths: an off-graph leg counts its kilometers in `length`
        - `load_intermediate_nodes`
            - Type: bool
            - What: Whether to load the intermediate nodes for each edge (if they exist)
            - Default: True
            - Note: The shape kept for an edge is the points of its geometry between its two nodes, from origin to destination (a geometry listed from destination to origin is reversed, repeated end nodes are dropped); an edge without such points has no shape
        - `silent`
            - Deprecated and without effect. scgraph reports its messages through `logging`.
        - `reduce_iterations`
            - Type: int
            - What: Number of reduction iterations to perform upon loading. If -1, the default, reduces iteratively until convergence, with the default reduction rule of `create_reduction`. If 0, loads the network with no reduction, as release 3.6 did. Route lengths are the same in both cases, up to rounding in their last digits.
            - Default: -1
            - Note: A reduction makes the first query longer, and each later query faster. `guides/routing.md` (section *Graph Reduction*) says when to pass 0.
        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False

        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        warn_deprecated_parameter("silent", silent)
        if weight_key not in ("length", "travel_time"):
            raise ValueError(
                f"weight_key must be 'length' or 'travel_time': got {weight_key!r}"
            )
        check_loader_arguments(reduce_iterations, lazy)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_osmnx_graph(
                    osmnx_graph=osmnx_graph,
                    coord_precision=coord_precision,
                    weight_precision=weight_precision,
                    weight_key=weight_key,
                    off_graph_travel_speed=off_graph_travel_speed,
                    load_intermediate_nodes=load_intermediate_nodes,
                    reduce_iterations=reduce_iterations,
                    lazy=False,
                )
            )
        located = {
            node: [
                round(data["y"], coord_precision),
                round(data["x"], coord_precision),
            ]
            for node, data in osmnx_graph.nodes(data=True)
        }
        # In Hilbert order: nodes close on the globe get close ids
        node_list = list(osmnx_graph.nodes)
        node_list = [
            node_list[i]
            for i in get_hilbert_order([located[node] for node in node_list])
        ]
        node_to_idx = {node: i for i, node in enumerate(node_list)}

        graph = [dict() for _ in range(len(node_list))]
        if load_intermediate_nodes:
            intermediate_nodes = [dict() for _ in range(len(node_list))]
        # OSMnx gives a length in meters and a travel time in seconds
        weight_divisor = 1000 if weight_key == "length" else 1
        # The weight of the kept edge from a node to another, and its attributes
        kept_weights = [dict() for _ in range(len(node_list))]
        kept_attributes = [dict() for _ in range(len(node_list))]
        for u, v, data in osmnx_graph.edges(data=True):
            i = node_to_idx[u]
            j = node_to_idx[v]
            weight = round(
                float(data.get(weight_key)) / weight_divisor, weight_precision
            )
            # Keep only the parallel edge with the smallest weight, with its own
            # length and its own geometry
            if weight >= kept_weights[i].get(j, float("inf")):
                continue
            kept_weights[i][j] = weight
            graph[i][j] = round(
                float(data.get("length")) / 1000, weight_precision
            )
            kept_attributes[i][j] = data
            if load_intermediate_nodes and "geometry" in data:
                intermediate_nodes[i][j] = [
                    [
                        round(lon_lat[1], coord_precision),
                        round(lon_lat[0], coord_precision),
                    ]
                    for lon_lat in data["geometry"].coords
                ]
            elif load_intermediate_nodes:
                intermediate_nodes[i].pop(j, None)

        nodes = [located[node] for node in node_list]
        # OSMnx identifies its nodes by their OSM ids (integers, numpy's included)
        try:
            kwargs = {"external_node_ids": array("q", node_list)}
        except (TypeError, OverflowError):
            kwargs = {}
        if load_intermediate_nodes:
            # An edge's geometry should run from its first node to its second
            _keep_interior_points(intermediate_nodes, nodes)
            kwargs["intermediate_nodes"] = intermediate_nodes
        # The name of the class of each edge that has a `highway` value, by its
        # two nodes. OSMnx gives a list to an edge that it made from ways of
        # several values.
        edge_class_names = [
            {
                destination_id: (
                    highway[0] if isinstance(highway, list) else highway
                )
                for destination_id, data in attributes_of_origin.items()
                if (highway := data.get("highway")) is not None
            }
            for attributes_of_origin in kept_attributes
        ]
        class_names = sorted(
            set().union(*(names.values() for names in edge_class_names))
        )
        if class_names:
            kwargs["class_table"] = [
                {"name": name, "edge_mode": "road"} for name in class_names
            ]
            kwargs["edge_classes"] = edge_class_names
        # The graph is built first: the ids of its edges give the order of the
        # weights of a metric. The attributes of each edge, by edge id:
        graph_object = Graph(graph)
        edge_arrays = graph_object._get_edge_arrays()
        node_first_edge_ids, edge_destination_node_ids, _ = edge_arrays
        edge_attributes = [
            attributes_of_origin[edge_destination_node_ids[edge_id]]
            for origin_id, attributes_of_origin in enumerate(kept_attributes)
            for edge_id in range(
                node_first_edge_ids[origin_id],
                node_first_edge_ids[origin_id + 1],
            )
        ]
        if all("travel_time" in data for data in edge_attributes):
            travel_time = Metric(
                "travel_time",
                "s",
                "Attribute travel_time of the OSMnx graph.",
                array(
                    "d",
                    (
                        round(float(data["travel_time"]), weight_precision)
                        for data in edge_attributes
                    ),
                ),
                (
                    240.0
                    if off_graph_travel_speed is None
                    else 3600 / off_graph_travel_speed
                ),
            )
            check_weights(
                "travel_time",
                travel_time.weights,
                node_first_edge_ids,
                edge_destination_node_ids,
            )
            kwargs["metrics"] = {"travel_time": travel_time}
        geograph = GeoGraph._build_from_edge_arrays(
            edge_arrays,
            graph=graph_object,
            nodes=nodes,
            coordinate_dtype=get_coordinate_dtype_for_precision(
                coord_precision
            ),
            **kwargs,
        )
        geograph.default_metric = weight_key
        geograph.create_reduction(reduce_iterations, lazy=True)
        return geograph

    # Misc IO Methods
    @staticmethod
    def get_multi_path_geojson(
        routes: list[dict],
        filename: str | os.PathLike | None = None,
        show_progress: bool | None = None,
        get_intermediate_nodes: bool = True,
    ) -> dict:
        """
        Creates a GeoJSON file with the shortest path between the origin and destination of each route.

        Required Parameters:

        - `routes`: list[dict]
            - List of dictionaries with the following keys:
                - geograph: GeoGraph
                    - Geograph object to use for the shortest path calculation.
                - origin: dict[float|float]
                    - Origin coordinates
                    - EG: {"latitude":39.2904, "longitude":-76.6122}
                - destination: dict[float|int]
                    - Destination coordinates
                    - EG: {"latitude":39.2904, "longitude":-76.6122}
                - properties: dict
                    - Dictionary with the properties of the route
                    - Everything in this dictionary will be included in the output GeoJSON file as properties of the route.
                    - EG: {"id":"route_1", "name":"Route 1", "color":"#ff0000"}

        Optional Parameters:

        - `filename`: str | None
            - Name of the output GeoJSON file.
            - If None, the function will not save the file
            - Default: None
        - `show_progress`
            - Deprecated and without effect. The progress is logged at INFO, once for each tenth of the routes.
        - `get_intermediate_nodes`: bool
            - Whether to include intermediate nodes in the shortest path calculation
            - Default: True

        Returns

        - `output`: dict
            - Dictionary with the GeoJSON file content.
        """
        from scgraph.geographs.geograph import GeoGraph

        warn_deprecated_parameter("show_progress", show_progress)
        if not (isinstance(routes, list)):
            raise ValueError("Routes must be a list")
        if not (all([isinstance(i, dict) for i in routes])):
            raise ValueError("Routes must be a list of dictionaries")
        for route in routes:
            if not isinstance(route.get("geograph"), GeoGraph):
                raise ValueError(
                    "All routes must have a 'geograph' key with a GeoGraph object"
                )
            if not isinstance(route.get("properties"), dict):
                raise ValueError(
                    "All routes must have a 'properties' key with a dictionary"
                )
            check_query_point(route.get("origin"), "origin")
            check_query_point(route.get("destination"), "destination")

        output = {"type": "FeatureCollection", "features": []}
        len_routes = len(routes)
        for idx, route in enumerate(routes):
            shortest_path = route["geograph"].get_shortest_path(
                origin_node=route["origin"],
                destination_node=route["destination"],
                get_intermediate_nodes=True,
            )
            shortest_line_path = get_line_path(shortest_path)
            output["features"].append(
                {
                    "type": "Feature",
                    "properties": route["properties"],
                    "geometry": shortest_line_path,
                }
            )
            # One message each time another tenth of the routes is done
            if (idx + 1) * 10 // len_routes > idx * 10 // len_routes:
                logger.info("Routed %d of %d routes", idx + 1, len_routes)
        if filename is not None:
            json.dump(output, open(filename, "w"))
        return output


def _reorder_edge_values(
    edge_values: array | memoryview,
    node_first_edge_ids: array | memoryview,
    order: list[int],
) -> array:
    """Return the values of the edges in the order of a graph with reordered nodes.

    Args:
        edge_values: An array by edge id: one value for each edge, at its id.
        node_first_edge_ids: The id of the first edge of each node, before the new order.
        order: The nodes in their new order: `order[new id] = id`. A node keeps the
            order of its edges, as `Graph._get_edge_arrays(order)` does.
    """
    edge_values = memoryview(edge_values)
    reordered_edge_values = array(edge_values.format)
    for origin_id in order:
        first, last = (
            node_first_edge_ids[origin_id],
            node_first_edge_ids[origin_id + 1],
        )
        reordered_edge_values.frombytes(edge_values[first:last].cast("B"))
    return reordered_edge_values


def _keep_interior_points(shapes, nodes):
    # Edge shapes hold the points between the edge's two nodes, from origin to destination:
    # reverse a shape that runs from the destination to the origin, remove the points
    # equal to the origin at its start and to the destination at its end, and the edges
    # left without points, as a network file has none (edits the shapes in place)
    for origin, row in enumerate(shapes):
        start = nodes[origin]
        for destination, shape in list(row.items()):
            end = nodes[destination]
            if shape and shape[0] == end and shape[-1] == start != end:
                shape.reverse()
            while shape and shape[-1] == end:
                del shape[-1]
            first = 0
            while first < len(shape) and shape[first] == start:
                first += 1
            del shape[:first]
            if not shape:
                del row[destination]


def renumber_in_hilbert_order(geograph):
    """Copy a geograph with its nodes in Hilbert order within each node mode."""
    # The ids change, the lengths do not (where two routes tie, another may be
    # returned). Each caller orders a geograph that it just read from a list of
    # edges, and drops it. So the copy takes no class and no metric, and it shares the `metadata` dict.
    from scgraph.geographs.geograph import GeoGraph

    if (
        geograph.class_table
        or geograph._metrics
        or geograph.default_metric != "length"
    ):
        raise ValueError(
            "The Hilbert order of the nodes drops the classes and the "
            "metrics: it takes a geograph without them"
        )
    order = get_hilbert_order(geograph.nodes, geograph.node_mode_ids)
    # Each node keeps its id (its position before ordering, if it had none)
    external_node_ids = geograph.external_node_ids.take(order)
    new_id = [0] * len(order)
    for new, old in enumerate(order):
        new_id[old] = new
    # The new graph keeps the renumbered arrays instead of copying them again
    graph = Graph._from_edge_arrays(
        *geograph.graph_object._get_edge_arrays(order)
    )
    shapes = geograph.intermediate_nodes
    renumbered = GeoGraph(
        graph=graph,
        nodes=[geograph.nodes[old] for old in order],
        intermediate_nodes=(
            None
            if shapes is None
            else [
                (
                    {
                        new_id[destination_id]: shape
                        for destination_id, shape in shapes[old].items()
                    }
                    if old < len(shapes)
                    else {}
                )
                for old in order
            ]
        ),
        default_off_graph_circuity=geograph.default_off_graph_circuity,
        default_node_addition_circuity=geograph.default_node_addition_circuity,
        geograph_units=geograph.geograph_units,
        external_node_ids=(
            None
            if external_node_ids == array("q", range(len(order)))
            else external_node_ids
        ),
        node_mode_ids=[geograph.node_mode_ids[old] for old in order],
        node_mode_table=geograph.node_mode_table,
        coordinate_dtype=geograph.coordinate_dtype,
    )
    renumbered.metadata = geograph.metadata
    return renumbered
