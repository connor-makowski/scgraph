"""Loading and saving of a `GeoGraph`.

This module is internal. `GeoGraphIO` is the mixin of `GeoGraph` that reads and writes
GeoJSON, graphjson, `.scgraph` files, OpenStreetMap files and OSMnx graphs.
"""

from scgraph.infrastructure.argument_checks import (
    check_has_one_row_for_each_node,
    check_is_bool,
    check_is_not_string,
    check_node_latitudes,
)
from scgraph.infrastructure.files import write_atomically, write_json
from scgraph.infrastructure.read_only_values import build_read_only_table
from scgraph.metrics.metric import check_weights
from scgraph.infrastructure.step_logs import log_step
from scgraph.sources.geojson import read_line_pieces
from scgraph.sources.osmnx import read_edge_pieces
from scgraph.network_assembly.polylines import MAX_KM_BETWEEN_NODES
from scgraph.sources.osm.reader import (
    OPENSTREETMAP_CREDIT,
    read_network_arrays,
)
from scgraph.sources.osm.travel_profiles import (
    DEFAULT_TRAVEL_PROFILES,
    read_travel_profile_table,
)
from scgraph.sources.osm.way_filter import resolve_classes
from scgraph.geometry.coordinates import read_query_point
from scgraph.network_distribution.cache_directory import check_save_path
from scgraph.network_model.node_modes import (
    build_node_mode_table_from_classes,
    check_node_mode_ids,
    check_node_mode_name,
    get_default_node_mode_table,
    set_node_mode_name,
)
from scgraph.network_model.travel_profile_access import (
    get_default_travel_profile,
)
from scgraph.network_model.turn_restrictions import has_turn_restrictions
from scgraph.network_model import array_views
from scgraph.network_model.array_views import get_shape_from_line
from scgraph.network_model import network_file
from scgraph.network_model.edge_classes import EdgeClasses, build_class_table
import json
import os
import warnings
from numbers import Real
from array import array
from itertools import accumulate
from math import isfinite
from typing import TYPE_CHECKING, Literal
from collections.abc import Callable, Iterable, Sequence
from scgraph.search.graph_backend import Graph
import logging

if TYPE_CHECKING:  # Only for annotations.
    import networkx
    from scgraph.geographs.geograph import GeoGraph
    from scgraph.network_assembly.polylines import PieceArrays

logger = logging.getLogger(__name__)

# A method that builds a geograph names `GeoGraph` or `LazyGeoGraph`, which
# `scgraph.geographs.geograph` defines. That module imports this one at its top, so each such
# method imports these names when it runs.

# The key of `default_snap_circuity` in a graphjson file. The graphjson format is the
# format of release 3.6.0, which named this default `default_node_addition_circuity`.
# The files of release 3.6.0 hold this key, and release 3.6.0 reads only this key.
_GRAPHJSON_SNAP_CIRCUITY_KEY = "default_node_addition_circuity"


def _build_route_geometry(points: list[list[float]]) -> dict:
    """Return the GeoJSON geometry of a route, cut where it crosses longitude 180.

    A map joins two points with a straight line. So it would draw the step from
    longitude 179 to longitude -177 across the whole world. Two points more than
    180 degrees of longitude apart are on opposite sides of longitude 180. The line is
    cut there, at the latitude of the straight line between the two points.

    Example: [179, 10], [-177, 30] crosses after 1 of its 4 degrees of longitude.
    It gives the lines [179, 10], [180, 15] and [-180, 15], [-177, 30].

    Longitudes 180 and -180 are the same place. A point there takes the sign of
    the line that reaches it, and at the start of the route, the sign of the first
    point elsewhere. So a route that only touches longitude 180 stays one line, and
    a route with a point there is cut at this point.

    A network may hold longitudes beyond 180, such as 190. Each one is first brought
    back between -180 and 180: 190 becomes -170.

    Args:
        points: The [longitude, latitude] of each point of the route.

    Returns:
        A LineString, or a MultiLineString for a route that crosses.
    """
    points = [
        [x if -180 <= x <= 180 else (x + 180) % 360 - 180, y] for x, y in points
    ]
    lines = [[]]
    last_longitude = next((x for x, _ in points if abs(x) != 180), 0)
    last_latitude = 0
    for longitude, latitude in points:
        if abs(longitude - last_longitude) > 180:
            side = 180.0 if last_longitude > 0 else -180.0
            if abs(longitude) == 180:
                longitude = side
            else:
                degrees_before = 180 - abs(last_longitude)
                degrees_after = 180 - abs(longitude)
                latitude_of_cut = last_latitude + (
                    latitude - last_latitude
                ) * degrees_before / (degrees_before + degrees_after)
                if degrees_before > 0:
                    lines[-1].append([side, latitude_of_cut])
                lines.append([[-side, latitude_of_cut]])
        lines[-1].append([longitude, latitude])
        last_longitude, last_latitude = longitude, latitude
    if len(lines) == 1:
        return {"type": "LineString", "coordinates": lines[0]}
    return {"type": "MultiLineString", "coordinates": lines}


def get_line_path(
    output: list | dict, filename: str | os.PathLike | None = None
) -> dict:
    """
    Function:

    - Convert a `get_route` output into a GeoJSON geometry: a dictionary that holds a LineString or a MultiLineString
    - A route that crosses longitude 180 gives a MultiLineString, cut at this longitude, as RFC 7946 (section 3.1.9) asks. A map then draws no line across the world
    - A longitude beyond 180 is brought back between -180 and 180: 190 becomes -170
    - Optionally save the output to a file

    Required Arguments:

    - `output`:
        - Type: list | dict
        - What: output of `get_route`

    Optional Arguments:

    - `filename`:
        - Type: str
        - What: path to save the output to
        - Default: None
        - Note: if `filename` is not None, the output will be saved to the specified path
        - Note: A file inside the folder `networks/` of a cache directory raises a ValueError: save it elsewhere
    """
    if not any(isinstance(i, dict) for i in output["coordinate_path"]):
        if output.get("long_first"):
            coordinates = output["coordinate_path"]
        else:
            coordinates = [[i[1], i[0]] for i in output["coordinate_path"]]
    else:
        coordinates = [
            [i["longitude"], i["latitude"]] for i in output["coordinate_path"]
        ]
    geometry = _build_route_geometry(coordinates)
    if filename:
        check_save_path(filename)
        write_json(filename, geometry)
    return geometry


class GeoGraphIO:
    # Save Methods

    def save_as_geojson(
        self,
        filename: str | os.PathLike,
        *,
        save_shapes: bool = True,
        compact: bool = False,
        metrics: list[str] | None = None,
    ) -> None:
        """
        Function:

        - Save the current geograph object as a geojson file specifed by `filename`
        - This is useful for understanding the underlying geograph and for debugging purposes
        - The file has one line for each edge, so that `load_from_geojson` reads the same edges. A map draws an edge that crosses longitude 180 across the world
        - The file holds the lines of the edges only: a geograph loaded from it follows no turn restriction
        - To save a part of a network, select it with `select`, then save it
        - The file is written one edge at a time, so a large network does not need the whole file in memory
        - A save that fails, for example on a full disk, keeps the previous file. The method first writes a temporary file in the folder of `filename`, so this folder must allow new files. The temporary file takes the place of the previous file only when it is complete
        - Returns None

        Required Arguments:

        - `filename`
            - Type: str | os.PathLike
            - What: The filename to save the geojson file as
            - Note: A file inside the folder `networks/` of a cache directory raises a ValueError: save it elsewhere

        Optional Arguments, which are keyword-only:

        - `save_shapes`
            - Type: bool
            - What: Whether to include the shapes of the edges in the saved file (if they exist)
            - Default: True
        - `compact`
            - Type: bool
            - What:
                - If True, saves the geojson as a compact multiline string without distances or other properties
                - If False, saves the geojson as a feature collection with each line as a separate feature
                    - Note: If False, the resulting file can be loaded with the legacy load_geojson_as_geograph function
                    - Note: If False, each feature has the properties `origin_idx`, `destination_idx` and `distance`, the length of the edge in `geograph_units`
                    - Note: If False and the geograph has classes, each feature also has `edge_class` and `edge_mode`, as `get_edges` gives them
                    - Note: If False and the geograph has travel profiles, each feature also has `travel_profiles`, as `get_edges` gives them
                    - Note: If False, each feature also has one property `metric_<name>` for each metric of `metrics`, such as `metric_hours`: the weight of the edge in this metric, or null for an edge that the metric closes
            - Default: False
        - `metrics`
            - Type: list[str] | None
            - What: The names of the metrics whose weights the file holds; `length` is always written as `distance`
            - Default: None, which writes every metric of the geograph, except a metric by travel profile (see `create_metric`)
            - Note: An unknown name or a metric by travel profile raises a ValueError, and a string raises a TypeError
            - Note: With `compact=True`, the file holds the lines only, so `metrics` has no effect

        """
        check_is_bool(save_shapes, "save_shapes")
        check_is_bool(compact, "compact")
        check_is_not_string(metrics, "metrics")
        check_save_path(filename)
        if metrics is None:
            metrics = [
                name
                for name, record in self._read_metrics().items()
                if not record.is_by_travel_profile
            ]
        # An unknown name raises the ValueError of a query by this metric
        for metric in metrics:
            if self._read_metric(metric).is_by_travel_profile:
                raise ValueError(
                    f"A GeoJSON file cannot hold {metric!r}, a metric by travel "
                    "profile: an edge has one weight for each travel profile"
                )
        metrics = [metric for metric in metrics if metric != "length"]
        has_classes = bool(self.class_table)
        has_travel_profiles = bool(self.travel_profile_table)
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
        intermediate_nodes = self.intermediate_nodes if save_shapes else None
        with (
            write_atomically(filename, "saving") as temporary,
            open(temporary, "x") as f,
        ):
            f.write(head)
            separator = ""
            if compact:
                _, edge_destination_node_ids, _ = self._read_edge_arrays()
                edges = (
                    {
                        "origin_id": origin_id,
                        "destination_id": edge_destination_node_ids[edge_id],
                    }
                    for origin_id, edge_id in self._iter_edges()
                )
            else:
                edges = self._iter_edge_dicts()
            for edge in edges:
                path = [edge["origin_id"], edge["destination_id"]]
                coordinates = [
                    [point[1], point[0]]
                    for point in array_views.get_coordinate_path(
                        intermediate_nodes,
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
                    if has_travel_profiles:
                        properties["travel_profiles"] = edge["travel_profiles"]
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
        *,
        save_shapes: bool = True,
    ) -> None:
        """
        Function:

        - Save the current geograph as a JSON file that can be used to recreate the geograph later
        - This is particularly useful for larger geographs that you want to save and load later without having to recreate them from scratch
        - A save that fails, for example on a full disk, keeps the previous file. The method first writes a temporary file in the folder of `filename`, so this folder must allow new files. The temporary file takes the place of the previous file only when it is complete
        - Only the graph and nodes are saved, not the methods or any other attributes of the GeoGraph class
        - A geograph that follows turn restrictions is also saved with its `external_node_ids`, `node_mode_ids` and `node_mode_table`. A geograph loaded from the file then follows the turn restrictions too
        - Another geograph loses its node modes. A geograph loaded from the file snaps to every node by default, so its routes can change
        - The format of release 3.6.0 keeps the graph, the nodes and the shapes only. A geograph with classes, with travel profiles, with speed limits, with metrics other than `length`, with elevations or with sources gives a `UserWarning` that names what the file loses. `save_as_scgraph` keeps all of them

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename to save the JSON file as
            - EG: 'custom.graphjson'
                - Stored as: 'custom.graphjson'
                    - In your current directory
            - Note: The filename must end with .graphjson
            - Note: A file inside the folder `networks/` of a cache directory raises a ValueError: save it elsewhere

        Optional Arguments, which are keyword-only:

        - `save_shapes`
            - Type: bool
            - What: Whether to include the shapes of the edges in the saved JSON file (if they exist)
            - Default: True
        """
        check_is_bool(save_shapes, "save_shapes")
        filename = os.fspath(filename)
        if not filename.endswith(".graphjson"):
            raise ValueError("Filename must end with .graphjson")
        check_save_path(filename)
        lost = _list_what_graphjson_loses(self)
        if lost:
            warnings.warn(
                f"The graphjson format of release 3.6.0 cannot keep the {lost}"
                " of this geograph. Use save_as_scgraph to keep them.",
                stacklevel=2,
            )
        extra_kwargs = {}
        if self.intermediate_nodes is not None and save_shapes:
            extra_kwargs["intermediate_nodes"] = [
                dict(row) for row in self.intermediate_nodes
            ]
        if has_turn_restrictions(self):
            # A load finds the nodes of a junction with these three values
            # (`scgraph/network_model/turn_restrictions.py`). Another geograph is written
            # without them, as release 3.6.0 writes it.
            extra_kwargs["external_node_ids"] = list(self.external_node_ids)
            extra_kwargs["node_mode_ids"] = list(self.node_mode_ids)
            extra_kwargs["node_mode_table"] = self.node_mode_table
        write_json(
            filename,
            {
                "type": "GeoGraph",
                "graph": list(self.graph_object.graph),
                "nodes": list(self.nodes),
                "default_off_graph_circuity": self.default_off_graph_circuity,
                _GRAPHJSON_SNAP_CIRCUITY_KEY: self.default_snap_circuity,
                "geograph_units": self.geograph_units,
                **extra_kwargs,
            },
        )

    def save_as_scgraph(
        self,
        filename: str | os.PathLike,
        *,
        save_shapes: bool = True,
        metadata: dict | None = None,
        coordinate_dtype: Literal["auto", "float64", "int32"] = "auto",
    ) -> str:
        """
        Function:

        - Save the current geograph as a binary network file, much faster to load than graphjson
        - A save that fails, for example on a full disk, keeps the previous file. The method first writes a temporary file in the folder of `filename`, so this folder must allow new files. The temporary file takes the place of the previous file only when it is complete
        - The format is described in ARCHITECTURE.md, section "Network File Format", and in the header of each file
        - Only the graph, the nodes, their ids and node modes, their intermediate nodes, the classes, the travel profiles and the speed limits of the edges, the metrics and the GeoGraph defaults are saved; `default_metric` and `default_travel_profile` are not saved. A metric has its weights in the file, and a metric by travel profile has its definition (see `create_metric`)
        - The elevations of the nodes and of the edges are saved, if the geograph has them (see `add_elevations`)
        - The nodes are written node mode by node mode, in the order of `node_modes`, and in Hilbert order within each node mode (nodes close on the globe get close ids); the geograph itself is not renumbered, and each node keeps its id in `external_node_ids`
        - A geograph loaded from a network file or from OpenStreetMap already has this order, until an edit adds a node. While its edges and its nodes are not edited, the save writes the arrays that it holds, without a copy
        - Coordinates that are not finite numbers raise a ValueError

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename to save the network file as
            - Note: The filename must end with .scgraph
            - Note: The file keeps `default_snap_circuity` and `default_off_graph_circuity`, and `load_from_scgraph` reads them back. A file without them, such as a file of a pipeline, loads with the defaults of the constructor (4 and 1)
            - Note: A file inside the folder `networks/` of a cache directory raises a ValueError: save it elsewhere
            - Note: A file that is protected against writing raises a PermissionError. When `filename` is a symbolic link, the method replaces the file that the link names, and the link stays
            - Note: On Windows (C++ build), a file that a live GeoGraph (or its `snap_index`) was loaded from raises a PermissionError: save to another name

        Optional Arguments, which are keyword-only:

        - `save_shapes`
            - Type: bool
            - What: Whether to include the shapes of the edges in the saved file (if they exist)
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
        check_is_bool(save_shapes, "save_shapes")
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
        if self.default_travel_profile != get_default_travel_profile(
            self.travel_profiles
        ):
            warnings.warn(
                "The file does not keep the default travel profile "
                f"{self.default_travel_profile!r}. After the load, set "
                "geograph.default_travel_profile.",
                stacklevel=2,
            )
        check_save_path(filename)
        arrays, header = self._get_network_arrays(
            metadata,
            save_shapes=save_shapes,
            coordinate_dtype=coordinate_dtype,
        )
        # The load refuses such a length, so the save must not write it
        check_weights(
            "length",
            arrays["metric_length"],
            arrays["node_first_edge_ids"],
            arrays["edge_destination_node_ids"],
        )
        return network_file.write(filename, arrays, header)

    # Load Methods
    @staticmethod
    def load_from_geojson(
        filename: str | os.PathLike,
        *,
        class_property: str | None = None,
        max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
        decimal_places_of_coordinates: int = 5,
        min_node_count_of_component: int | None = None,
        load_shapes: bool = True,
        node_mode: str | None = None,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from the lines of a GeoJSON file: a FeatureCollection or a GeometryCollection of LineString and MultiLineString geometries
        - The read rounds each point to `decimal_places_of_coordinates`. The ends of two lines that round to the same point are one node
        - The nodes are the points where lines meet or end. A line is also cut at the first point where the edge since the previous node reaches `max_km_between_nodes`. The other points are the shape of the edges
        - Lines meet only at a point that they share: two lines that cross between their points are not joined
        - A line goes both ways. Each edge has the great-circle length of its line, in kilometers
        - Of the lines between two nodes, the shortest stays an edge. With `class_property`, the shortest line of each other class stays too, with a new node at its middle. This new node has an id below zero in `external_node_ids`
        - The read builds its graph with `scgraph.network_assembly.assembly`, as `load_from_osm` does. It builds the graph of the pieces, keeps the strongly connected components (`min_node_count_of_component`) and orders the nodes along a Hilbert curve. `external_node_ids[i]` is the node id that release 3.6.0 gave to the point of node i. This id counts the different points of the file in the order of the file, so a point that two lines share has one id
        - Release 3.6.0 made every point a node. `max_km_between_nodes=0` gives that graph again
        - The read does not simplify the lines. To simplify them first, call `scgraph.sources.geojson.simplify_geojson` with a `filename_out`, then load that file. `scgraph.geometry.visvalingam` and `scgraph.geometry.douglas_peucker` simplify one line
        - The geograph records the default reduction of `create_reduction`, which the first query builds
        - The `metadata` of the geograph records the name of the file as its source

        Required Arguments:

        - `filename`
            - Type: str | os.PathLike
            - What: The path of the GeoJSON file

        Optional Arguments, which lines the network covers:

        - `class_property`
            - Type: str | None
            - What: The property of a feature that gives the class of its edges, such as `"type"`. The class table of the geograph lists the classes in alphabetical order. `scgraph.network_model.edge_classes.build_class_table` gives the edge mode of each class: `road` for a `highway` value of OpenStreetMap, `rail` for a railway class of scgraph, and None for another name
            - Default: None: the edges have no class
            - Note: A feature without this property gives edges without a class. A value that is not a string is read as its text: `3` gives the class `"3"`

        Optional Arguments, how the lines become a network:

        - `max_km_between_nodes`
            - Type: float
            - What: Length in kilometers at which a line is cut into a new edge, at the next point of the line, so that origins and destinations can attach close to where they are. Pass `math.inf` to cut a line only where it meets another line or ends, and 0 to make every point a node
            - Default: 2 (`scgraph.network_assembly.polylines.MAX_KM_BETWEEN_NODES`)
        - `decimal_places_of_coordinates`
            - Type: int
            - What: The decimal places of the coordinates. Two points that round to the same coordinates are one point
            - Default: 5, about 1 m
            - Note: 7 at most, the precision of a network file
        - `min_node_count_of_component`
            - Type: int | None
            - What: The smallest number of nodes of a kept strongly connected component, as in `load_from_osm`
            - Default: None: the read keeps only the largest component
            - Note: 0 keeps every node and every edge
        - `load_shapes`
            - Type: bool
            - What: Whether to keep the shape of each edge, to draw routes
            - Default: True
        - `node_mode`
            - Type: str | None
            - What: The name of the node mode of every node, such as `"rail"` for railway lines. `GeoGraph.join` joins a hub only to a node of the node mode `road` or `rail`
            - Default: None: the node mode has no name. The read does not guess the name from the classes

        Optional Arguments, when the read happens:

        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False

        Raises:

        - `TypeError` if `max_km_between_nodes` is not a number, or `decimal_places_of_coordinates` is not an integer
        - `ValueError` if `decimal_places_of_coordinates` is outside 0 to 7
        - `ValueError` if the file is not a FeatureCollection or a GeometryCollection, a latitude is outside [-90, 90], or `class_property` gives more than 255 classes
        - `ValueError` if no line of the file joins two points
        - `TypeError` if `node_mode` is not a string or None
        - `ValueError` if `node_mode` is an empty string
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        _check_max_km_between_nodes(max_km_between_nodes)
        _check_decimal_places_of_coordinates(decimal_places_of_coordinates)
        check_is_bool(load_shapes, "load_shapes")
        check_node_mode_name(node_mode)
        check_is_bool(lazy, "lazy")
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_geojson(
                    filename,
                    class_property=class_property,
                    max_km_between_nodes=max_km_between_nodes,
                    decimal_places_of_coordinates=decimal_places_of_coordinates,
                    min_node_count_of_component=min_node_count_of_component,
                    load_shapes=load_shapes,
                    node_mode=node_mode,
                    lazy=False,
                )
            )
        pieces, class_names = read_line_pieces(
            filename,
            class_property=class_property,
            max_km_between_nodes=max_km_between_nodes,
            decimal_places_of_coordinates=decimal_places_of_coordinates,
        )
        # The lines of a file can be anything, so no rule names their node mode
        node_mode_table = get_default_node_mode_table()
        set_node_mode_name(node_mode_table, node_mode)
        return _build_geograph_of_pieces(
            pieces,
            sources=[{"name": os.path.basename(os.fspath(filename))}],
            node_mode_table=node_mode_table,
            class_table=build_class_table(class_names) or None,
            metric_table=None,
            min_node_count_of_component=min_node_count_of_component,
            load_shapes=load_shapes,
        )

    @staticmethod
    def load_from_osm(
        filename: str | os.PathLike,
        *,
        travel_profiles: Sequence[
            Literal["car", "truck", "bike", "foot"]
        ] = DEFAULT_TRAVEL_PROFILES,
        travel_profile_rules: dict | None = None,
        classes: Iterable[str] | None = None,
        way_filter_fn: Callable | None = None,
        way_filter_tag_keys: tuple[str, ...] | None = None,
        max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
        min_node_count_of_component: int | None = None,
        load_shapes: bool = True,
        load_speed_limits: bool = False,
        node_mode: str | None = None,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from an OpenStreetMap file (`.osm.pbf`, `.osm` or `.osm.bz2`)
        - Needs the optional dependency `osmium`: `pip install scgraph[osm]`
        - A **way** of OpenStreetMap is a line of a road, of a railway or of another feature. `classes` says which kinds of ways the network may hold. By default, the read keeps the ferries and every road and path that a travel profile may take
        - A **travel profile** says which of these ways are open, in which directions, and which turns are forbidden (`travel_profiles`). A way closed to every profile is left out. Each edge keeps the travel profiles that may take it in its direction: `get_edges` gives them, and `travel_profile_table` lists the profiles of the network
        - The **class** of an edge is the kind of its way, such as `motorway`, and `get_edges` gives the class of each edge. The geograph lists the kept classes in its attribute `class_table`: one row `{"name", "edge_mode"}` for each name of `classes` (its attribute `classes` gives the names). With a `way_filter_fn` that gives classes, it has one row for each class that `way_filter_fn` gives. The rows are in alphabetical order. `scgraph.network_model.edge_classes.build_class_table` gives the edge mode of each class
        - A railway line and a ferry go both ways
        - Ways meet only where they share an OSM node: roads that cross on a bridge or in a tunnel are not connected. A ferry is the exception: each end of a ferry joins the closest road node within 2 km (`scgraph.sources.osm.reader.FERRY_END_KM`). A travel profile that cannot arrive at this node to board, or leave it after the ferry, takes the closest node where it can, among the nodes that a road joins to it within 2 km
        - Each edge has the length of the line through its nodes and its shape points, in kilometers. This length is never shorter than the straight line between its ends
        - The edge of a ferry goes from one road node to the other. Its length is the length of the ferry route, plus the straight line from each end of the route to the road node that it joins
        - Two nodes have at most one edge from the first to the second. Of the ways between them, the shortest stays an edge. A longer way of another class stays too, because it can be faster, such as a motorway beside a street. With `load_speed_limits`, a longer way of the same class and of another speed limit stays too. Of the ways with the same class and the same limit, only the shortest stays. Each longer way that stays gets a new node at its middle. This new node has an id below zero in `external_node_ids`
        - The nodes are the OSM nodes where kept ways meet or end. A way is also cut at the first point where the edge since the previous node reaches `max_km_between_nodes`. A bridge or a tunnel is cut only where it meets another way
        - Nodes are numbered along a Hilbert curve (nodes close on the globe get close ids), and `external_node_ids[i]` is node i's OSM id
        - A route makes no turn that a turn restriction of the file forbids for its travel profile
        - Because of the turn restrictions, some junctions have more than one node. These nodes have the same point and the same external id. `scgraph/network_model/turn_restrictions.py` explains these nodes
        - Conditional turn restrictions and a turn restriction on a ferry are not read
        - The read builds its graph as the OpenStreetMap pipelines do, with `scgraph.sources.osm.reader` and `scgraph.network_assembly.assembly`. The graph has one node mode: `road` for roads, paths and ferries, `rail` for railway lines, and no name for the classes of a `way_filter_fn` that scgraph does not know (`scgraph.network_model.node_modes.build_node_mode_table_from_classes`). `node_mode` gives the name in place of these rules. The read cuts the ways, builds the graph, keeps the strongly connected components (`min_node_count_of_component`) and orders the nodes. It neither contracts chains nor simplifies shapes
        - The geograph records the default reduction of `create_reduction`, which the first query builds
        - The `metadata` of the geograph records the file as its source, with the credit of OpenStreetMap, "© OpenStreetMap contributors". The credit names the license of the data, the Open Database License (ODbL 1.0). A save writes this credit to the file, and `get_scgraph_info` gives it as the `attribution` of the file
        - Memory: about 24 bytes for each node of the kept ways, and at most 64 MiB to read the file, whatever its size (`scgraph.sources.osm.id_filter`)

        Required Arguments:

        - `filename`
            - Type: str | os.PathLike
            - What: The path of the OpenStreetMap file, for example an extract downloaded from https://download.geofabrik.de

        Optional Arguments, who travels:

        - `travel_profiles`
            - Type: list[str]
            - What: The travel profiles of the network: the rules of each kind of traffic. A name is `"car"`, `"truck"`, `"bike"` or `"foot"`, a person on foot. The rules say which ways are open, their directions, and the forbidden turns. The read checks the tags of each way against the rules of each profile. The docstring of `scgraph.sources.osm.travel_profiles` gives each rule with its tags
                - Access: a tag such as `access=private`, `hgv=no` or `bicycle=no` closes a way. The most specific tag decides: `access=private` with `foot=yes` is open to a person on foot. A way for local traffic (`destination`) stays open
                - Classes: a car and a truck may not use a cycleway, a footway or a path. A bike and a person on foot may not use a motorway or a trunk road, and a bike may not use a footway. A tag of the profile such as `bicycle=yes` opens such a way. The general tags `access=yes` and `vehicle=yes` do not
                - Directions: a car, a truck and a bike follow the one-way streets. A way with `oneway=reversible` changes its direction with the time of day, such as into the city in the morning and out of it in the evening. The read leaves it out, because a route has no time of day. A way with `oneway=alternating` has one lane for the two directions, such as a narrow bridge with traffic lights. The cars of each direction pass in turn, so the way is open in both directions. scgraph does not count the wait at the lights. The tag `oneway:bicycle=no` applies to a bike, and the tag `oneway:foot=yes` applies to a person on foot
                - Turn restrictions: a car, a truck and a bike follow them. A person on foot follows only a tag such as `restriction:foot`
            - Default: `["car"]` (`scgraph.sources.osm.travel_profiles.DEFAULT_TRAVEL_PROFILES`)
            - Example: `["car", "foot"]` keeps the streets of a car and the footways. A one-way street gives an edge for car and foot in its direction, and an edge for foot only against it. A query takes "car" by default, or names its travel profile: `get_route(..., travel_profile="foot")`
            - Note: The rows of `travel_profile_table` follow the order `car`, `truck`, `bike`, `foot`, whatever the order of the names.
            - Note: The travel profiles have no effect on railway lines: a read of railway lines has no `travel_profile_table`
            - Note: With `way_filter_fn`, the caller decides the open ways and their directions. `travel_profiles` then names one profile, which chooses the turn restrictions only. The network has no `travel_profile_table`
        - `travel_profile_rules`
            - Type: dict | None
            - What: The rules that replace those of the named profiles, by the name of a profile of `travel_profiles`. The fields of a profile are `access_tag_keys`, `classes_closed_by_default`, `follows_one_way`, `follows_turn_restrictions`, `limit_tag_keys` and `vehicle` (the docstring of `scgraph.sources.osm.travel_profiles` defines each field). An unknown field raises a ValueError. A value of the wrong type raises a TypeError
            - Default: None: the rules of the named profiles
            - Example: a truck 4.2 m high on the roads between towns is `GeoGraph.load_from_osm(filename, travel_profiles=["truck"], travel_profile_rules={"truck": {"vehicle": {"height_in_meters": 4.2}}}, classes=ROADS_BETWEEN_TOWNS)`. The read closes to the truck a way with a lower `maxheight`. `maxheight=13'9"` is read as 4.19 m
            - Example: `{"car": {"follows_turn_restrictions": False}}` gives a network of car without the added nodes of the turn restrictions
            - Note: The field `vehicle` has five keys: `height_in_meters`, `width_in_meters`, `length_in_meters`, `weight_in_tonnes` and `axle_load_in_tonnes`. For a weight of 12 tonnes, give `{"truck": {"vehicle": {"weight_in_tonnes": 12}}}`. A key that has no tag keys in `limit_tag_keys` has no effect, and the read warns. A bike and a person on foot apply no limit

        Optional Arguments, which ways the network covers:

        - `classes`
            - Type: Iterable[str]
            - What: The classes of the ways that the network may hold, such as the roads between towns, or every street. A way is kept when its class is in `classes` and a travel profile may take it
                - Named lists: `scgraph.sources.osm` gives tuples of names, and `+` joins them. `ROADS_BETWEEN_TOWNS` keeps the roads of a country, and `ALL_ROADS + BIKE_AND_FOOT_WAYS` keeps every road, street, cycleway and footway without ferries. The guide *Networks* gives each named list with its use
                - Roads: the class of a road is its `highway` value in OpenStreetMap. `["motorway", "motorway_link"]` keeps the motorways. A class name is one of the `highway` values of a road or of a path in the OpenStreetMap wiki (`Key:highway`), such as `residential` or `cycleway`
                - Ferries: `ferry` and `shuttle_train`. Give them together with classes of roads, because a ferry joins two road nodes
                - Railway lines: `rail_highspeed` is a line with `highspeed=yes`. Of the other lines, `rail_main` has `usage=main`, `rail_branch` has `usage=branch`, and `rail_other` has another `usage` value or none
            - Default: None: `ALL_ROADS`, `BIKE_AND_FOOT_WAYS` and `FERRIES`, so the network holds every road, street, cycleway, footway and ferry of the travel profiles
            - Note: One call reads roads and ferries, or railway lines. `build_geograph("osm_region_multimodal", regions=[...])` builds a network that joins roads and railway lines
            - Note: A name that is not a class raises a ValueError before the file is read, with the closest name: `residental` gives `residential`. For another `highway` value, pass `way_filter_fn`
            - Note: When every class of road that `classes` names is closed by default to every profile of `travel_profiles`, such as `cycleway` for a car alone, the read warns
            - Note: A name may have no edge in the geograph: no way of the file has this class, or its ways are in a dropped component (`min_node_count_of_component`). The read logs these names at INFO
        - `way_filter_fn`
            - Type: Callable (tags -> int | tuple[int, str] | None), the tags of a way read as `tags.get(key)` or `key in tags`
            - What: A function of the caller that chooses the ways of the network. It replaces `classes` and the access rules of the travel profiles. It takes the tags of a way and gives the direction of the way. The direction is 1 for one way in the order of the nodes of the way, -1 for one way against that order, and 0 for both ways. The function gives None to leave the way out. It may give a pair of the direction and the name of the class of the way. The name may be any name, such as `"river"`. A name that is not a `highway` value, a ferry or a railway class has the edge mode None
            - Default: None: the ways of `classes`
            - Note: `way_filter_fn` is for the ways that `classes` cannot name, such as a river. A call gives `classes` or `way_filter_fn`, not both
            - Note: When `way_filter_fn` gives a direction alone for every way, the geograph has no classes. `way_filter_fn` gives a class to every way that it keeps, or to none
            - Example: `lambda tags: 0 if tags.get("waterway") in ("river", "canal") else None`, with `way_filter_tag_keys=("waterway",)`, for rivers and canals, both ways
            - Note: Called for each way in two passes over the file: it must give the same answer each time
        - `way_filter_tag_keys`
            - Type: tuple[str, ...]
            - What: The tag keys that `way_filter_fn` reads. A way reaches `way_filter_fn` only if it has one of these tag keys at least. osmium leaves out the other ways before Python sees them, which is faster. With an empty tuple, every way reaches `way_filter_fn`
            - Default: None: `("highway",)`
            - Note: Only with `way_filter_fn`: the read knows the tag keys of `classes`

        Optional Arguments, how the ways become a network:

        - `max_km_between_nodes`
            - Type: float
            - What: Length in kilometers at which a way is cut into a new edge (at the next point of the way), so that origins and destinations can attach close to where they are. Pass `math.inf` to cut a way only where it meets another kept way or ends. None is refused with a TypeError
            - Default: 2 (`scgraph.network_assembly.polylines.MAX_KM_BETWEEN_NODES`)
        - `min_node_count_of_component`
            - Type: int | None
            - What: The smallest number of nodes of a kept strongly connected component: a part of the network where every node can reach every other. A dropped part holds one-way dead ends, or fragments that the border of the extract cut off
            - Default: None: the read keeps only the largest component, so that origins and destinations are never placed on a dropped part
            - Note: 0 keeps every node and every edge. A number above 0 drops each component that has fewer nodes than this number, and the edges between two components. An island without a road link to the other parts is a component of its own
            - Note: With two travel profiles or more, each profile keeps the components of its own edges, by the same rule. An edge outside them loses this profile. A node stays when one profile keeps it, and an edge stays when one profile keeps it. So the largest component of each profile stays, also when the largest components of two profiles share no node
        - `load_shapes`
            - Type: bool
            - What: Whether to keep the shape of each edge, to draw routes
            - Default: True
        - `load_speed_limits`
            - Type: bool
            - What: Whether to keep the speed limit of each road, so that a metric can compute hours from it. OpenStreetMap gives the limit in the tag `maxspeed` of a way. `get_edges` then gives it for each edge, in the direction of the edge, under the key `speed_limit_in_km_per_hour`. The function `edge_weight_fn` of `create_metric` receives the same key. The guide *Routes by Time, Cost and CO2* gives an example
                - `maxspeed=50` is 50 km/h, and `maxspeed=30 mph` is 48.28 km/h. A tag of one direction, `maxspeed:forward` or `maxspeed:backward`, replaces `maxspeed` in this direction
                - `speed_limit_in_km_per_hour` is None for a road with no known speed limit: the way has no tag, or its value is not a number, such as `none`, `signals`, `walk` or `FR:urban`. It is also None for a ferry, a railway line or another way without the tag `highway`
                - The read ignores a limit for one kind of vehicle, such as `maxspeed:hgv` for trucks, and a limit for some hours of the day, `maxspeed:conditional`
            - Default: False: the edges have no key `speed_limit_in_km_per_hour`
            - Note: Many roads have no `maxspeed` in OpenStreetMap. So a metric also needs a speed for the roads with no known speed limit
        - `node_mode`
            - Type: str | None
            - What: The name of the node mode of every node, such as `"road"` for the ways of a `way_filter_fn`. `GeoGraph.join` joins a hub only to a node of the node mode `road` or `rail`
            - Default: None: the loader names the node mode by the edge mode of the classes (see Function)

        Optional Arguments, when the read happens:

        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False

        Raises:

        - `ImportError` if the optional dependency `osmium` is not installed
        - `TypeError` if `classes` is a string: give a list of names
        - `TypeError` if `max_km_between_nodes` is not a number: pass `math.inf` for no cut by length
        - `TypeError` if `travel_profiles` is a string or holds a value that is not a string, or a field of `travel_profile_rules` has the wrong type
        - `ValueError` if `travel_profiles` is empty, names a profile twice or names an unknown profile, `travel_profile_rules` names a profile that is not in `travel_profiles`, a field of `travel_profile_rules` is unknown, or a value of the field `vehicle` is not above 0
        - `ValueError` if `classes` comes with `way_filter_fn`, or `way_filter_tag_keys` without `way_filter_fn`, or `travel_profiles` names two profiles or more with `way_filter_fn`, or the field `vehicle` is not empty with `way_filter_fn`
        - `ValueError` if `classes` is empty, holds a name that is not a class, names roads and railway lines together, names ferries alone, or names a class of a sea lane or of a flight
        - `ValueError` if no way of the file is kept
        - `ValueError` if `way_filter_fn` returns a value that is not 1, -1, 0, None, or a pair of a direction and the name of a class. `True` and `False` are refused too
        - `ValueError` if `way_filter_fn` gives more than 255 classes
        - `ValueError` if `way_filter_fn` gives a class to some of the kept ways only
        - `TypeError` if `node_mode` is not a string or None
        - `ValueError` if `node_mode` is an empty string
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        _check_max_km_between_nodes(max_km_between_nodes)
        travel_profile_table = read_travel_profile_table(
            travel_profiles, travel_profile_rules
        )
        if way_filter_fn is None:
            if way_filter_tag_keys is not None:
                raise ValueError(
                    "way_filter_tag_keys is read with way_filter_fn only: remove "
                    "way_filter_tag_keys, or give way_filter_fn"
                )
        elif classes is not None:
            raise ValueError(
                "load_from_osm takes classes or way_filter_fn, not both"
            )
        elif len(travel_profile_table) > 1:
            raise ValueError(
                "way_filter_fn chooses the open ways of one travel profile: "
                "give one name in travel_profiles"
            )
        elif travel_profile_table[0]["vehicle"]:
            raise ValueError(
                "The field vehicle of the travel profile is read with classes, "
                "not with way_filter_fn"
            )
        check_is_bool(load_shapes, "load_shapes")
        check_is_bool(load_speed_limits, "load_speed_limits")
        check_node_mode_name(node_mode)
        check_is_bool(lazy, "lazy")
        if lazy:
            # A wrong name is refused now, and not at the first use. The names
            # are read once, here, so `classes` may be an iterator.
            if classes is not None:
                classes, _ = resolve_classes(classes)
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_osm(
                    filename=filename,
                    travel_profiles=travel_profiles,
                    travel_profile_rules=travel_profile_rules,
                    classes=classes,
                    way_filter_fn=way_filter_fn,
                    way_filter_tag_keys=way_filter_tag_keys,
                    max_km_between_nodes=max_km_between_nodes,
                    min_node_count_of_component=min_node_count_of_component,
                    load_shapes=load_shapes,
                    load_speed_limits=load_speed_limits,
                    node_mode=node_mode,
                    lazy=False,
                )
            )
        (
            arrays,
            node_mode_table,
            class_table,
            network_travel_profile_table,
        ) = read_network_arrays(
            filename,
            travel_profile_table,
            classes=classes,
            way_filter_fn=way_filter_fn,
            way_filter_tag_keys=way_filter_tag_keys,
            max_km_between_nodes=max_km_between_nodes,
            min_node_count_of_component=min_node_count_of_component,
            load_speed_limits=load_speed_limits,
        )
        set_node_mode_name(node_mode_table, node_mode)
        metadata = network_file.build_header_metadata(
            {
                "sources": [
                    {
                        "name": os.path.basename(os.fspath(filename)),
                        **OPENSTREETMAP_CREDIT,
                    }
                ]
            },
            node_mode_table=node_mode_table,
            node_mode_ids=bytes(len(arrays["node_first_edge_ids"]) - 1),
            class_table=class_table,
            travel_profile_table=network_travel_profile_table,
        )
        return GeoGraph._from_network_arrays(
            arrays, metadata, load_shapes=load_shapes
        )

    @staticmethod
    def load_from_graphjson(
        filename: str | os.PathLike,
        *,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from a JSON file that was saved using the `save_as_graphjson` method
        - Edge shapes are read as the points between their edge's two nodes, from origin to destination: nodes they repeat (files saved by released versions) are dropped, a shape running from destination to origin is reversed, and an edge left without points has no shape
        - The geograph records the default reduction of `create_reduction`, which the first query builds. Call `remove_reduction()` after the load to drop it

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename of the JSON file to load
            - EG: 'custom.json'
                - Stored as: 'custom.json'
                    - In your current directory

        Optional Arguments, which are keyword-only:

        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False

        Returns:

        - A GeoGraph object with the graph and nodes loaded from the JSON file

        Raises:

        - `ValueError`: The file does not hold one row of `graph` and one node mode id for each node, or a node does not hold two values, a latitude and a longitude
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        check_is_bool(lazy, "lazy")
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_graphjson(
                    filename=filename,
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
        if _GRAPHJSON_SNAP_CIRCUITY_KEY in data:
            data["default_snap_circuity"] = data.pop(
                _GRAPHJSON_SNAP_CIRCUITY_KEY
            )
        # JSON gives the keys of a dict as strings
        graph = [{int(k): v for k, v in row.items()} for row in data["graph"]]
        nodes = data["nodes"]
        check_has_one_row_for_each_node(graph, nodes)
        if any(len(node) != 2 for node in nodes):
            raise ValueError(
                "each node must hold two values, a latitude and a longitude"
            )
        check_node_latitudes(nodes)
        # The edges by origin, in the order of the keys of each row: the arrays of a
        # network file. The nodes and their ids stay those of the file.
        arrays = {
            "node_first_edge_ids": array(
                "i", accumulate(map(len, graph), initial=0)
            ),
            "edge_destination_node_ids": array(
                "i", (destination_id for row in graph for destination_id in row)
            ),
            "metric_length": array(
                "d", (length for row in graph for length in row.values())
            ),
            "node_points": array(
                "d", (value for node in nodes for value in node)
            ),
        }
        if data.get("intermediate_nodes") is not None:
            # Files saved by scgraph 3.0 to 3.6 repeat each edge's two nodes in its shape
            shapes = [
                {
                    int(k): get_shape_from_line(
                        line, nodes[origin_id], nodes[int(k)]
                    )
                    for k, line in row.items()
                }
                for origin_id, row in enumerate(data["intermediate_nodes"])
            ]
            arrays.update(
                array_views.build_shape_arrays(
                    shapes,
                    arrays["node_first_edge_ids"],
                    arrays["edge_destination_node_ids"],
                )
            )
        if "external_node_ids" in data:
            arrays["external_node_ids"] = array("q", data["external_node_ids"])
        if "class_table" in data or "edge_classes" in data:
            # The check of the classes of the constructor of `GeoGraph`
            edge_classes = EdgeClasses.build_from_class_names(
                data.get("class_table"),
                data.get("edge_classes")
                and [
                    {int(k): name for k, name in row.items()}
                    for row in data["edge_classes"]
                ],
                arrays["node_first_edge_ids"],
                arrays["edge_destination_node_ids"],
            )
            # An empty class table gives a geograph without classes
            if edge_classes.class_table:
                arrays["edge_class_ids"] = edge_classes.list_values_of_edges(
                    "edge_class_ids",
                    arrays["node_first_edge_ids"],
                    arrays["edge_destination_node_ids"],
                )
        metadata = {
            "classes": data.get("class_table"),
            "metrics": [
                {"name": "length", "units": data.get("geograph_units", "km")}
            ],
            **network_file.get_geograph_defaults(data),
        }
        geograph = GeoGraph._from_network_arrays(arrays, metadata)
        # The nodes of the file are not sorted by node mode, so a header could not
        # give them. The file gives the node mode id of each node. A file without
        # node modes has every node in the first node mode.
        geograph.node_mode_table = build_read_only_table(
            data.get("node_mode_table") or get_default_node_mode_table()
        )
        geograph.node_mode_ids = array(
            "B", bytes(data.get("node_mode_ids") or len(nodes))
        )
        check_node_mode_ids(
            geograph.node_mode_ids, len(nodes), geograph.node_mode_table
        )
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
            - Note: None raises a TypeError. A geograph that was not loaded from a `.scgraph` file, such as a part that `select` returns, has no file, so its `scgraph_file` is None. Save it with `save_as_scgraph`, then pass the path of the saved file

        Returns:

        - A dict with the keys of the metadata of the file (`metrics`, `sources`, `node_modes` with the `node_count` of each node mode, `classes`, `travel_profiles`, `pipeline`, ...), then `content_sha256`, `format_version`, `nodes`, `edges`, `coordinate_dtype`, `has_shapes`, `has_external_node_ids`, `has_elevations` and `has_speed_limits`
            - `nodes` and `edges` are counts. `has_shapes`, `has_external_node_ids`, `has_elevations` and `has_speed_limits` are True when the file holds these arrays
            - With `sources`, the dict also has `attribution`, the credit line to cite with results ("credit (license); ..."), and `data_up_to`, the newest `version` of a source that is a date, or None if no source has one
        """
        return network_file.get_scgraph_info(filename)

    @staticmethod
    def check_scgraph_file(filename: str | os.PathLike) -> str:
        """
        Function:

        - Check that a binary network file was not cut or changed since `save_as_scgraph` wrote it
        - The check computes the digest of the whole file, and compares it with the digest in its header
        - The digest finds damage. It does not show who wrote the file: anyone can compute it

        Required Arguments:

        - `filename`
            - Type: str
            - What: The network file (.scgraph) to check

        Returns:

        - The `content_sha256` of the file

        Raises:

        - `ValueError`: The file was cut or changed, or it is not a network file
        """
        return network_file.check_content(filename)

    @staticmethod
    def load_from_scgraph(
        filename: str | os.PathLike,
        *,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from a binary network file saved with `save_as_scgraph`
        - The load checks the form of the file and the weights, and raises a ValueError when they are not valid (in the C++ build, damaged edge shapes raise it when they are read). It does not find every damage: `check_scgraph_file` does, and reads the whole file
        - In the C++ build, the file is mapped and read in place while the geograph or its `snap_index` is alive. Do not write into this file, or Python can crash: write another file, then rename it (`os.replace`). On Windows, the file can't be replaced or deleted meanwhile
        - `nodes` reads the file's coordinates: `nodes[i]` is the point `(latitude, longitude)` of node i. The list is read-only
        - `intermediate_nodes` reads the file's edge shapes when asked for, read-only: `intermediate_nodes[i]` is a new mapping {destination: shape} each time, so editing a shape changes nothing and assigning raises a TypeError
        - `external_node_ids` reads the file's node ids, if it has them (otherwise each node's id is its position); `node_mode_ids` and `node_modes` give the node mode of each node
        - `classes` holds the classes of the file, if it has them, and `get_edges` gives the class of each edge
        - `travel_profile_table` holds the travel profiles of the file, if it has them: one row `{"name": ...}` for each, such as `{"name": "foot"}`. `travel_profiles` gives their names, and `get_edges` gives the travel profiles that may take each edge. Every travel profile may take an edge that an edit adds
        - With two travel profiles or more, a query names one of them, and takes only the edges that this travel profile may take (see `get_route`)
        - A file that holds elevations gives them at once, without a download: `has_elevations` is True, `get_node_elevations` reads them, and `get_edges` gives the elevation changes of each edge (see `add_elevations`)
        - `metrics` holds the metrics of the file, with their weights. These raw metrics have no definition, so an edit of the network removes them with a `UserWarning` (see `add_edge`). `default_metric` is 'length'
        - When a later version of scgraph defined a metric with an argument of `create_metric` that this version does not know, the load leaves out this metric and each sum that names it, with a `UserWarning`. `save_as_scgraph` then writes a file without these metrics
        - `metadata` holds what the file says about how the network was built (`sources`, `pipeline`, ...), which `save_as_scgraph` writes back by default
        - `scgraph_file` is the path of the file that was read: `GeoGraph.get_scgraph_info(geograph.scgraph_file)` gives its `content_sha256` and the credit line to cite (`attribution`). A later change of the geograph, such as an edit, does not change `scgraph_file`.
        - The geograph records the default reduction of `create_reduction`, which the first query builds. Call `remove_reduction()` after the load to drop it
        - The snapping index that a query reads by default is built while loading. On a file of two travel profiles or more, the first query of each travel profile builds its own index

        Required Arguments:

        - `filename`
            - Type: str
            - What: The filename of the network file to load
            - Note: The filename must end with .scgraph

        Optional Arguments, which are keyword-only:

        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        check_is_bool(lazy, "lazy")
        # A lazy load reads the file later: the caller gets this error at the call.
        network_file.check_filename_is_not_none(filename)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_scgraph(
                    filename=filename,
                    lazy=False,
                )
            )
        filename = os.fspath(filename)
        if not filename.endswith(".scgraph"):
            raise ValueError("Filename must end with .scgraph")
        # The C++ graph reads the edges in place, in the mapped file, and checks them.
        # Not a choice of kernel: the test chooses a layout of the data.
        mapped = Graph.__module__ == "scgraph.cpp"
        with log_step(
            logger,
            "read the network file",
            {"file": filename, "mapped": mapped},
        ) as values:
            arrays, metadata = network_file.read(filename, mapped)
            values["nodes"] = len(arrays["node_points"]) // 2
            values["edges"] = len(arrays["edge_destination_node_ids"])
        try:
            geograph = GeoGraph._from_network_arrays(arrays, metadata)
            check_weights(
                "length",
                arrays["metric_length"],
                arrays["node_first_edge_ids"],
                arrays["edge_destination_node_ids"],
            )
        except ValueError as error:
            raise ValueError(f"{filename}: {error}") from error
        geograph.scgraph_file = filename
        # Every route snaps its points (node ids depend on how the file was sorted): the
        # index is built now, not at the first query (an empty network has none,
        # and a network of two travel profiles or more at the first query of each)
        if len(geograph.nodes) and not geograph.travel_profiles[1:]:
            try:
                geograph.prepare(["snap_index"])
            except ValueError as error:  # e.g. coordinates that are not finite
                raise ValueError(f"{filename}: {error}") from error
        return geograph

    @staticmethod
    def load_from_osmnx_graph(
        osmnx_graph: "networkx.MultiDiGraph",
        *,
        max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
        decimal_places_of_coordinates: int = 5,
        decimal_places_of_weights: int = 3,
        min_node_count_of_component: int | None = None,
        load_shapes: bool = True,
        off_graph_speed_in_km_per_hour: float | None = None,
        node_mode: str | None = None,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from a graph of OSMnx, a library that downloads the streets of a place from OpenStreetMap
        - OSMnx has already chosen the ways and their directions (`network_type`, `custom_filter`). So the read takes no travel profile and no classes: set them in OSMnx
        - The edges of OSMnx keep their directions. Each edge has the `length` of OSMnx, in kilometers. The edges of a street that goes both ways are cut at the same points
        - An edge is cut at the first point of its geometry where the edge since the previous node reaches `max_km_between_nodes`. A cut point becomes a node with an id below zero in `external_node_ids`. The parts of a cut edge share its length and its travel time in proportion to their great-circle lengths. `scgraph.sources.osmnx` explains the read
        - Each edge has the class of its `highway` value (see `class_table` and `get_edges`): the first value when `highway` is a list, and no class for an edge without `highway`. The class table lists the classes in alphabetical order. `scgraph.network_model.edge_classes.build_class_table` gives the edge mode of each class: `road` for an OpenStreetMap `highway` value of a road or of a path, and None for another value
        - The geograph has one node mode. When every class has the edge mode `road`, the node mode is `road`, so `GeoGraph.join`, `select` and `snap_to_node_modes` can name it. Otherwise, the node mode has no name. `node_mode` gives the name in place of this rule
        - Of several edges from one node to another, the read keeps the shortest, with its class, its travel time and its shape. It also keeps the shortest edge of each other class, with a new node at its middle. This new node has an id below zero in `external_node_ids`
        - Keeps the `travel_time` of each edge as the metric `travel_time`, in seconds, when every edge has one (`add_edge_travel_times` of OSMnx). With this metric, `get_route(metric="travel_time")` finds the fastest route. In its result, the key `length` gives the kilometers of this route, and `metric_weights["travel_time"]` gives its seconds. Set `geograph.default_metric = "travel_time"` to make it the metric of a query that names no `metric`
        - The read builds its graph with `scgraph.network_assembly.assembly`, as `load_from_osm` does: it keeps the strongly connected components (`min_node_count_of_component`) and orders the nodes along a Hilbert curve. `external_node_ids[i]` is node i's id in OSMnx, its OSM id, when every id is an integer
        - The geograph records the default reduction of `create_reduction`, which the first query builds
        - The `metadata` of the geograph records the credit of OpenStreetMap as its source, "© OpenStreetMap contributors". The credit names the license of the data, the Open Database License (ODbL 1.0). A save writes this credit to the file, and `get_scgraph_info` gives it as the `attribution` of the file

        Required Arguments:

        - `osmnx_graph`
            - Type: networkx.MultiDiGraph
            - What: The graph that OSMnx returns, such as the graph of `osmnx.graph_from_place`

        Optional Arguments, how the edges become a network:

        - `max_km_between_nodes`
            - Type: float
            - What: Length in kilometers at which an edge is cut, at the next point of its geometry, so that origins and destinations can attach close to where they are. Pass `math.inf` to cut no edge
            - Default: 2 (`scgraph.network_assembly.polylines.MAX_KM_BETWEEN_NODES`)
        - `decimal_places_of_coordinates`
            - Type: int
            - What: The decimal places of the coordinates of the nodes and of the shapes
            - Default: 5, about 1 m
            - Note: 7 at most, the precision of a network file
        - `decimal_places_of_weights`
            - Type: int
            - What: The decimal places of the lengths, in kilometers, and of the travel times, in seconds
            - Default: 3
        - `min_node_count_of_component`
            - Type: int | None
            - What: The smallest number of nodes of a kept strongly connected component, as in `load_from_osm`. OSMnx keeps a weakly connected component, which may hold one-way dead ends
            - Default: None: the read keeps only the largest component
            - Note: 0 keeps every node and every edge
        - `load_shapes`
            - Type: bool
            - What: Whether to keep the shape of each edge, to draw routes
            - Default: True
        - `node_mode`
            - Type: str | None
            - What: The name of the node mode of every node, such as `"rail"` for a graph of railway lines. `GeoGraph.join` joins a hub only to a node of the node mode `road` or `rail`
            - Default: None: the loader names the node mode by the edge mode of the classes (see Function)

        Optional Arguments, data of the source:

        - `off_graph_speed_in_km_per_hour`
            - Type: float | None
            - What: The speed from a query point to its node, in the metric `travel_time`. The weight of 1 km off the graph is 3600 / speed seconds (`off_graph_weight_per_km`)
            - Default: None: 240 seconds for 1 km, 15 km/h
            - Note: The speed does not change the lengths: an off-graph leg counts its kilometers in `length`

        Optional Arguments, when the read happens:

        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False

        Raises:

        - `TypeError` if `max_km_between_nodes` is not a number, or `decimal_places_of_coordinates` is not an integer
        - `ValueError` if `decimal_places_of_coordinates` is outside 0 to 7
        - `ValueError` if the `length` of an edge is below zero or `nan`
        - `ValueError` if a travel time is below zero
        - `TypeError` if `node_mode` is not a string or None
        - `ValueError` if `node_mode` is an empty string
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        _check_max_km_between_nodes(max_km_between_nodes)
        _check_decimal_places_of_coordinates(decimal_places_of_coordinates)
        check_is_bool(load_shapes, "load_shapes")
        check_node_mode_name(node_mode)
        check_is_bool(lazy, "lazy")
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_osmnx_graph(
                    osmnx_graph,
                    max_km_between_nodes=max_km_between_nodes,
                    decimal_places_of_coordinates=decimal_places_of_coordinates,
                    decimal_places_of_weights=decimal_places_of_weights,
                    min_node_count_of_component=min_node_count_of_component,
                    load_shapes=load_shapes,
                    off_graph_speed_in_km_per_hour=off_graph_speed_in_km_per_hour,
                    node_mode=node_mode,
                    lazy=False,
                )
            )
        pieces, class_names = read_edge_pieces(
            osmnx_graph,
            max_km_between_nodes=max_km_between_nodes,
            decimal_places_of_coordinates=decimal_places_of_coordinates,
            decimal_places_of_weights=decimal_places_of_weights,
        )
        metric_table = [{"name": "length", "units": "km"}]
        if "travel_time" in pieces.metrics:
            metric_table.append(
                {
                    "name": "travel_time",
                    "units": "s",
                    "description": "Attribute travel_time of the OSMnx graph.",
                    "off_graph_weight_per_km": (
                        240.0
                        if off_graph_speed_in_km_per_hour is None
                        else 3600 / off_graph_speed_in_km_per_hour
                    ),
                }
            )
        class_table = build_class_table(class_names) or None
        node_mode_table = build_node_mode_table_from_classes(class_table)
        set_node_mode_name(node_mode_table, node_mode)
        return _build_geograph_of_pieces(
            pieces,
            sources=[{"name": "osmnx_graph", **OPENSTREETMAP_CREDIT}],
            node_mode_table=node_mode_table,
            class_table=class_table,
            metric_table=metric_table,
            min_node_count_of_component=min_node_count_of_component,
            load_shapes=load_shapes,
        )

    # Misc IO Methods
    @staticmethod
    def get_multi_path_geojson(
        routes: list[dict],
        filename: str | os.PathLike | None = None,
        *,
        get_intermediate_nodes: bool = True,
    ) -> dict:
        """
        Creates a GeoJSON file with one feature for each item of `routes`: the best route from its origin to its destination. The progress is logged at INFO, once for each tenth of the routes.

        The geometry of a feature is a LineString, or a MultiLineString for a route that crosses longitude 180 (see `get_line_path`).

        Required Parameters:

        - `routes`: list[dict]
            - List of dictionaries with the following keys:
                - geograph: GeoGraph
                    - Geograph object to use for the shortest route calculation.
                - origin: tuple | list | dict
                    - The origin, as a point of `get_route`
                    - EG: {"latitude":39.2904, "longitude":-76.6122}
                - destination: tuple | list | dict
                    - The destination, as a point of `get_route`
                    - EG: {"latitude":39.2904, "longitude":-76.6122}
                - properties: dict
                    - Dictionary with the properties of the route
                    - Everything in this dictionary will be included in the output GeoJSON file as properties of the route.
                    - EG: {"id":"route_1", "name":"Route 1", "color":"#ff0000"}
                - metric: str (optional)
                    - The metric that the route minimises, as `metric` of `get_route`
                    - EG: "hours"
                - travel_profile: str (optional)
                    - The travel profile of the route, as `travel_profile` of `get_route`
                    - EG: "bike"

        Optional Parameters:

        - `filename`: str | None
            - Name of the output GeoJSON file.
            - If None, the function will not save the file
            - A file inside the folder `networks/` of a cache directory raises a ValueError: save it elsewhere
            - Default: None
        - `get_intermediate_nodes`: bool
            - If True, the line of a route holds the shape of each of its edges (if it exists)
            - If False, the line joins the nodes of the route
            - Default: True

        Returns

        - `output`: dict
            - Dictionary with the GeoJSON file content.
        """
        from scgraph.geographs.geograph import GeoGraph

        if filename is not None:
            check_save_path(filename)
        if not (isinstance(routes, list)):
            raise ValueError("Routes must be a list")
        if not (all([isinstance(i, dict) for i in routes])):
            raise ValueError("Routes must be a list of dictionaries")
        for route_id, route in enumerate(routes):
            if not isinstance(route.get("geograph"), GeoGraph):
                raise ValueError(
                    "All routes must have a 'geograph' key with a GeoGraph object"
                )
            if not isinstance(route.get("properties"), dict):
                raise ValueError(
                    "All routes must have a 'properties' key with a dictionary"
                )
            for key in ("origin", "destination"):
                read_query_point(route.get(key), f"routes[{route_id}][{key!r}]")

        output = {"type": "FeatureCollection", "features": []}
        len_routes = len(routes)
        for idx, route in enumerate(routes):
            shortest_path = route["geograph"].get_route(
                origin=route["origin"],
                destination=route["destination"],
                metric=route.get("metric"),
                travel_profile=route.get("travel_profile"),
                get_intermediate_nodes=get_intermediate_nodes,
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
            write_json(filename, output)
        return output


def _list_what_graphjson_loses(geograph: "GeoGraph") -> str:
    """Return what `save_as_graphjson` cannot write for the geograph, as text such
    as `classes, elevations`, or an empty text when nothing is lost.

    The format of release 3.6.0 keeps the graph, the nodes, the shapes and, for a
    geograph that follows turn restrictions, its node modes.
    """
    lost = []
    if geograph.class_table:
        lost.append("classes")
    if geograph.travel_profile_table:
        lost.append("travel profiles")
    if geograph._edge_classes.has_array(
        "edge_speed_limits_in_hundredths_of_km_per_hour"
    ):
        lost.append("speed limits")
    if geograph._read_metrics(compute_weights=False):
        lost.append("metrics other than length")
    if geograph.has_elevations:
        lost.append("elevations")
    if geograph.metadata.get("sources"):
        lost.append("sources")
    return ", ".join(lost)


def _check_max_km_between_nodes(max_km_between_nodes: object) -> None:
    """Raise a TypeError when `max_km_between_nodes` is not a number of km."""
    if not isinstance(max_km_between_nodes, Real):
        raise TypeError(
            f"max_km_between_nodes must be a number of km, not "
            f"{max_km_between_nodes!r}: pass math.inf to cut a line only "
            "where it meets another line or ends"
        )


def _check_decimal_places_of_coordinates(
    decimal_places_of_coordinates: object,
) -> None:
    """Raise an error when the coordinates cannot have this number of decimal
    places. A network file stores a coordinate in units of 1e-7 degree, so 7 places
    at most."""
    if not isinstance(decimal_places_of_coordinates, int) or isinstance(
        decimal_places_of_coordinates, bool
    ):
        raise TypeError(
            "decimal_places_of_coordinates must be an int, not "
            f"{decimal_places_of_coordinates!r}"
        )
    if not 0 <= decimal_places_of_coordinates <= 7:
        raise ValueError(
            "decimal_places_of_coordinates must be from 0 to 7, the precision of "
            f"a network file, not {decimal_places_of_coordinates}"
        )


def _build_geograph_of_pieces(
    pieces: "PieceArrays",
    *,
    sources: list[dict],
    node_mode_table: list[dict],
    class_table: list[dict] | None,
    metric_table: list[dict] | None,
    min_node_count_of_component: int | None,
    load_shapes: bool,
) -> "GeoGraph":
    """Return the geograph of the pieces of a read, with one node mode.

    The function builds the graph of the pieces, keeps the strongly connected
    components and orders the nodes (`scgraph.network_assembly.assembly`). The
    geograph records the default reduction.

    Args:
        pieces: The pieces of the read.
        sources: The sources of the header, each with its `name`.
        node_mode_table: The table of the one node mode of the geograph.
        class_table: The class table, for pieces with classes, or None.
        metric_table: The metric table, `length` first, for pieces with the
            weights of other metrics, or None for lengths in km only.
        min_node_count_of_component: As in `load_from_osm`.
        load_shapes: Whether the geograph keeps the shapes of the edges.
    """
    from scgraph.geographs.geograph import GeoGraph
    from scgraph.network_assembly import assembly

    arrays = assembly.build_graph_from_pieces(pieces)
    arrays = assembly.keep_components(arrays, min_node_count_of_component)
    arrays = assembly.order_nodes(arrays)
    metadata = network_file.build_header_metadata(
        {"sources": sources},
        node_mode_table=node_mode_table,
        node_mode_ids=bytes(len(arrays["node_first_edge_ids"]) - 1),
        metric_table=metric_table,
        class_table=class_table,
    )
    return GeoGraph._from_network_arrays(
        arrays, metadata, load_shapes=load_shapes
    )
