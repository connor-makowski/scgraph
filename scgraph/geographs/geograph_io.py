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
from scgraph.sources.geojson import read_line_pieces
from scgraph.sources.osmnx import read_edge_pieces
from scgraph.network_assembly.polylines import MAX_KM_BETWEEN_NODES
from scgraph.sources.osm.reader import OPENSTREETMAP_CREDIT
from scgraph.sources.osm.travel_profiles import (
    DEFAULT_TRAVEL_PROFILE,
    read_travel_profile,
)
from scgraph.sources.osm.way_filter import (
    build_class_table,
    build_way_filter,
    resolve_classes,
    warn_of_closed_classes,
)
from scgraph.geometry.coordinates import check_query_point
from scgraph.network_distribution.cache_directory import check_save_path
from scgraph.network_model.node_modes import build_node_mode_ids, get_default_node_mode_table
from scgraph.network_model.turn_restrictions import has_turn_restrictions
from scgraph.network_model import array_views
from scgraph.network_model.array_views import get_shape_from_line
from scgraph.network_model import network_file
from scgraph.network_model.edge_classes import EdgeClasses
import json
import os
import warnings
from numbers import Real
from array import array
from itertools import accumulate
from math import isfinite
from typing import TYPE_CHECKING, Literal
from collections.abc import Callable, Iterable
from scgraph.search.graph_backend import Graph
import logging

if TYPE_CHECKING:  # Only for annotations.
    import networkx
    from scgraph.geographs.geograph import GeoGraph
    from scgraph.network_assembly.polylines import PieceArrays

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
        - A geograph loaded from a network file or from OpenStreetMap already has this order, until an edit adds a node. While its edges and its nodes are not edited, the save writes the arrays that it holds, without a copy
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
        check_save_path(filename)
        arrays, header = self._get_network_arrays(
            metadata,
            save_shapes=save_intermediate_nodes,
            coordinate_dtype=coordinate_dtype,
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
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from the lines of a GeoJSON file: a FeatureCollection or a GeometryCollection of LineString and MultiLineString geometries
        - The read rounds each point to `decimal_places_of_coordinates`. The ends of two lines that round to the same point are one node
        - The nodes are the points where lines meet or end. A line is also cut at the first point where the edge since the previous node reaches `max_km_between_nodes`. The other points are the shape of the edges
        - Lines meet only at a point that they share: two lines that cross between their points are not joined
        - A line goes both ways. Each edge has the great-circle length of its line, in kilometers
        - Of two lines between the same two nodes, the shortest is kept. With `class_property`, a longer line of another class is kept too, with one more node at its middle: this node has an id below zero in `external_node_ids`
        - The read builds its graph with `scgraph.network_assembly.assembly`, as `load_from_osm` does: it builds the graph of the pieces, keeps the strongly connected components (`min_node_count_of_component`) and orders the nodes along a Hilbert curve. `external_node_ids[i]` is the position of the point of node i among the points of the file, each counted once, in the order of the file: the node id of release 3.6.0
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
            - What: The property of a feature that gives the class of its edges, such as `"type"`. The class table of the geograph lists the classes in alphabetical order. `scgraph.sources.osm.way_filter.build_class_table` gives the edge mode of each class: `road` for a `highway` value of OpenStreetMap, `rail` for a railway class of scgraph, and None for another name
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
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        _check_max_km_between_nodes(max_km_between_nodes)
        _check_decimal_places_of_coordinates(decimal_places_of_coordinates)
        # The geograph records the default reduction, of -1 iterations
        check_loader_arguments(-1, lazy)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_geojson(
                    filename,
                    class_property=class_property,
                    max_km_between_nodes=max_km_between_nodes,
                    decimal_places_of_coordinates=decimal_places_of_coordinates,
                    min_node_count_of_component=min_node_count_of_component,
                    load_shapes=load_shapes,
                    lazy=False,
                )
            )
        pieces, class_names = read_line_pieces(
            filename,
            class_property=class_property,
            max_km_between_nodes=max_km_between_nodes,
            decimal_places_of_coordinates=decimal_places_of_coordinates,
        )
        return _build_geograph_of_pieces(
            pieces,
            sources=[{"name": os.path.basename(os.fspath(filename))}],
            class_table=build_class_table(class_names) if class_names else None,
            metric_table=None,
            min_node_count_of_component=min_node_count_of_component,
            load_shapes=load_shapes,
        )

    @staticmethod
    def load_from_osm(
        filename: str | os.PathLike,
        *,
        travel_profile: Literal[
            "car", "truck", "bike", "foot"
        ] = DEFAULT_TRAVEL_PROFILE,
        travel_profile_rules: dict | None = None,
        classes: Iterable[str] | None = None,
        way_filter_fn: Callable | None = None,
        way_filter_tag_keys: tuple[str, ...] | None = None,
        max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
        min_node_count_of_component: int | None = None,
        load_shapes: bool = True,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from an OpenStreetMap file (`.osm.pbf`, `.osm` or `.osm.bz2`)
        - Needs the optional dependency `osmium`: `pip install scgraph[osm]`
        - A **way** of OpenStreetMap is a line of a road, of a railway or of another feature. `classes` says which kinds of ways the network may hold. By default, the read keeps every road and path that the travel profile may take, and the ferries
        - The **travel profile** says which of these ways are open, in which directions, and which turns are forbidden (`travel_profile`). A way closed to the profile is left out. The routes of the network are the routes of the profile
        - The **class** of an edge is the kind of its way, such as `motorway`, and `get_edges` gives the class of each edge. The geograph lists the kept classes in its attribute `class_table`: one row `{"name", "edge_mode"}` for each name of `classes`, in alphabetical order (its attribute `classes` gives the names). With a `way_filter_fn` that gives classes, it has one row for each class that `way_filter_fn` gives, in the order of the first way of each class in the file. `scgraph.sources.osm.way_filter.build_class_table` gives the edge mode of each class
        - A railway line and a ferry go both ways
        - Ways meet only where they share an OSM node: roads that cross on a bridge or in a tunnel are not connected. A ferry is the exception: it joins the road nodes closest to its two ends, when both are within 2 km (`scgraph.sources.osm.reader.FERRY_END_KM`)
        - Each edge has the length of its drawing, in kilometers, so it is never shorter than the straight line between its ends. The edge of a ferry goes from one road node to the other: its length is the length of the ferry route, plus the straight line from each end of the route to the road node that it joins
        - One edge at most goes from a node to another. Of two ways of one class between the same two nodes, the shortest is kept. A longer way of another class is kept too, with one more node at its middle: this node has an id below zero in `external_node_ids`
        - Nodes are the OSM nodes where kept ways meet or end; a way is also cut at the first point where the edge since the previous node reaches `max_km_between_nodes`, except a bridge or a tunnel, which is cut only where it meets another way
        - Nodes are numbered along a Hilbert curve (nodes close on the globe get close ids), and `external_node_ids[i]` is node i's OSM id
        - A route makes no turn that a turn restriction of the file forbids to the travel profile
        - Some junctions then have more than one node, with the same point and the same external id. `scgraph/network_model/turn_restrictions.py` explains these nodes
        - Conditional turn restrictions and a turn restriction on a ferry are not read
        - The read builds its graph with `scgraph.sources.osm.reader` and `scgraph.network_assembly.assembly`, as the OpenStreetMap pipelines do, on one node mode: it reads and cuts the ways, builds the graph, keeps the strongly connected components (`min_node_count_of_component`) and orders the nodes. It neither contracts chains nor simplifies shapes
        - The geograph records the default reduction of `create_reduction`, which the first query builds
        - The `metadata` of the geograph records the file as its source, with the credit of OpenStreetMap: "© OpenStreetMap contributors", under the ODbL 1.0. A save writes it, and `get_scgraph_info` gives it as the `attribution` of the file
        - Memory: about 24 bytes for each node of the kept ways, and at most 64 MiB to read the file, whatever its size (`scgraph.sources.osm.id_filter`)

        Required Arguments:

        - `filename`
            - Type: str | os.PathLike
            - What: The path of the OpenStreetMap file, for example an extract downloaded from https://download.geofabrik.de

        Optional Arguments, who travels:

        - `travel_profile`
            - Type: str
            - What: The rules of the traffic of the network: `"car"`, `"truck"`, `"bike"` or `"foot"`, a person on foot. The rules say which ways are open, their directions, and the forbidden turns. The read checks the tags of each way against the rules of this profile. The docstring of `scgraph.sources.osm.travel_profiles` gives each rule with its tags
                - Access: a tag such as `access=private`, `hgv=no` or `bicycle=no` closes a way. The most specific tag decides: `access=private` with `foot=yes` is open to a person on foot. A way for local traffic (`destination`) stays open
                - Classes: a car and a truck take no cycleway, footway or path. A bike and a person on foot take no motorway and no trunk road, and a bike takes no footway. A tag such as `bicycle=yes` opens such a way
                - Directions: a car, a truck and a bike follow the one-way streets. A tag such as `oneway:bicycle=no` or `oneway:foot=yes` holds for the profile of its key
                - Turn restrictions: a car, a truck and a bike follow them. A person on foot follows only a tag such as `restriction:foot`
            - Default: `"car"` (`scgraph.sources.osm.travel_profiles.DEFAULT_TRAVEL_PROFILE`)
            - Note: The travel profile has no effect on railway lines
            - Note: With `way_filter_fn`, the caller decides the open ways and their directions, and the travel profile chooses the turn restrictions only
        - `travel_profile_rules`
            - Type: dict | None
            - What: The rules that replace those of the named profile, as fields of its row in `scgraph.sources.osm.TRAVEL_PROFILE_TABLE`. An unknown field raises a ValueError, and a value of the wrong type a TypeError
            - Default: None: the rules of the named profile
            - Example: `{"vehicle": {"height_in_meters": 4.2}}` with the profile `"truck"` leaves out a way with a lower `maxheight`. `maxheight=13'9"` is read as 4.19 m
            - Example: `{"follows_turn_restrictions": False}` gives a network without the added nodes of the turn restrictions
            - Note: The field `vehicle` holds the height, the width and the length in meters, and the weight and the axle load in tonnes. A value without its tag keys in `limit_tag_keys` has no effect, and the read warns. A bike and a person on foot read no limit

        Optional Arguments, which ways the network covers:

        - `classes`
            - Type: Iterable[str]
            - What: The classes of the ways that the network may hold: its scale. A way is kept when its class is in `classes` and the travel profile may take it
                - Named lists: `scgraph.sources.osm` gives tuples of names, and `+` joins them. `ROADS_BETWEEN_TOWNS` keeps the roads of a country, and `LOCAL_STREETS + CYCLEWAYS` keeps the streets of a town and the cycleways. The guide *Networks* gives each named list with its use
                - Roads: the class of a road is its `highway` value in OpenStreetMap. `["motorway", "motorway_link"]` keeps the motorways. A name is one of the `highway` values of a road or of a path in the OpenStreetMap wiki, such as `residential` or `cycleway`: `scgraph.sources.osm.HIGHWAY_VALUES` holds them
                - Ferries: `ferry` and `shuttle_train`. Give them together with classes of roads, because a ferry joins two road nodes
                - Railway lines: `rail_highspeed` is a line with `highspeed=yes`. Of the other lines, `rail_main` has `usage=main`, `rail_branch` has `usage=branch`, and `rail_other` has another `usage` value or none
            - Default: None: `ROADS_AND_PATHS` and `FERRIES`, so the network holds every street of the travel profile
            - Note: One call reads roads and ferries, or railway lines. `build_geograph("osm_region_multimodal", region=...)` builds a network that joins roads and railway lines
            - Note: A name that is not a class raises a ValueError before the file is read, with the closest name: `residental` gives `residential`. For another `highway` value, pass `way_filter_fn`
            - Note: When every class of road that `classes` names is closed by default to the travel profile, such as `cycleway` for a car, the read warns
            - Note: A name may have no edge in the geograph: no way of the file has this class, or its ways are in a dropped component (`min_node_count_of_component`). The read logs these names at INFO
        - `way_filter_fn`
            - Type: Callable (tags -> int | tuple[int, str] | None), the tags of a way read as `tags.get(key)` or `key in tags`
            - What: A way filter of the caller, in place of `classes` and of the access rules of the travel profile. It gives, from the tags of a way, its direction: 1 (one way, along its drawing), -1 (one way, against it), 0 (both ways), or None to leave the way out. In place of the direction, it may give a pair: the direction and the name of the class of the way. Any name is a class, such as `"river"`: a name that is not a `highway` value, a ferry or a railway class has the edge mode None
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
            - Note: 0 keeps every node and every edge. A number above 0 drops the edges between two components, and parts without a road link to the others, such as islands, if they are smaller
        - `load_shapes`
            - Type: bool
            - What: Whether to keep the shape of each edge, to draw routes
            - Default: True

        Optional Arguments, when the read happens:

        - `lazy`
            - Type: bool
            - What: Whether to delay loading the geograph until its first use
            - Default: False

        Raises:

        - `ImportError` if the optional dependency `osmium` is not installed
        - `TypeError` if `classes` is a string: give a list of names
        - `TypeError` if `max_km_between_nodes` is not a number: pass `math.inf` for no cut by length
        - `TypeError` if `travel_profile` is not a string, or a field of `travel_profile_rules` has the wrong type
        - `ValueError` if `travel_profile` or a field of `travel_profile_rules` is unknown, or a value of the field `vehicle` is not above 0
        - `ValueError` if `classes` comes with `way_filter_fn`, or `way_filter_tag_keys` without `way_filter_fn`, or the field `vehicle` is not empty with `way_filter_fn`
        - `ValueError` if `classes` is empty, holds a name that is not a class, names roads and railway lines together, names ferries alone, or names a class of a sea lane or of a flight
        - `ValueError` if no way of the file is kept
        - `ValueError` if `way_filter_fn` returns a value that is not 1, -1, 0, None, or a pair of a direction and the name of a class. `True` and `False` are refused too
        - `ValueError` if `way_filter_fn` gives more than 255 classes
        - `ValueError` if `way_filter_fn` gives a class to some of the kept ways only
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        _check_max_km_between_nodes(max_km_between_nodes)
        profile = read_travel_profile(travel_profile, travel_profile_rules)
        if way_filter_fn is None:
            if way_filter_tag_keys is not None:
                raise ValueError(
                    "way_filter_tag_keys is read with way_filter_fn only: remove "
                    "way_filter_tag_keys, or give way_filter_fn"
                )
            # A wrong name is refused now, and not at the first use of a lazy load.
            # The names are read once, here, so `classes` may be an iterator.
            class_names, edge_mode = resolve_classes(classes)
            if classes is not None:
                classes = class_names
                if edge_mode == "road":
                    warn_of_closed_classes(class_names, profile)
        elif classes is not None:
            raise ValueError(
                "load_from_osm takes classes or way_filter_fn, not both"
            )
        elif profile["vehicle"]:
            raise ValueError(
                "The field vehicle of the travel profile is read with classes, "
                "not with way_filter_fn"
            )
        # The geograph records the default reduction, of -1 iterations
        check_loader_arguments(-1, lazy)
        if lazy:
            return LazyGeoGraph(
                lambda: GeoGraph.load_from_osm(
                    filename=filename,
                    travel_profile=travel_profile,
                    travel_profile_rules=travel_profile_rules,
                    classes=classes,
                    way_filter_fn=way_filter_fn,
                    way_filter_tag_keys=way_filter_tag_keys,
                    max_km_between_nodes=max_km_between_nodes,
                    min_node_count_of_component=min_node_count_of_component,
                    load_shapes=load_shapes,
                    lazy=False,
                )
            )
        from scgraph.network_assembly import assembly
        from scgraph.sources.osm.reader import (
            build_way_pieces,
            list_forbidden_turns,
            read_turn_restrictions,
        )

        if way_filter_fn is None:
            select, select_ferries, tag_keys = build_way_filter(
                class_names, profile
            )
            class_ids = {
                name: class_id for class_id, name in enumerate(class_names)
            }
            # The names that the caller gave: the read reports those without an edge
            given_class_ids = class_ids if classes is not None else {}
        else:
            class_ids = {}
            select = _give_ids_to_classes(way_filter_fn, class_ids)
            class_names = select_ferries = None
            given_class_ids = {}
            tag_keys = (
                ("highway",)
                if way_filter_tag_keys is None
                else way_filter_tag_keys
            )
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
                    "is kept by way_filter_fn"
                    if class_names is None
                    else f"one of the classes {class_names}"
                )
            )
        arrays = assembly.build_graph_from_pieces(pieces)
        forbidden_turns = list_forbidden_turns(
            arrays, read_turn_restrictions(filename, profile)
        )
        arrays = assembly.forbid_turns(arrays, forbidden_turns)
        arrays = assembly.keep_components(arrays, min_node_count_of_component)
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
        metadata = network_file.build_header_metadata(
            {
                "sources": [
                    {
                        "name": os.path.basename(os.fspath(filename)),
                        **OPENSTREETMAP_CREDIT,
                    }
                ]
            },
            # A junction has several nodes only when the read added nodes for a
            # forbidden turn
            node_mode_table=(
                [{"name": None, "has_turn_restrictions": True}]
                if forbidden_turns
                else get_default_node_mode_table()
            ),
            node_mode_ids=bytes(len(arrays["node_first_edge_ids"]) - 1),
            class_table=(
                build_class_table(sorted(class_ids, key=class_ids.__getitem__))
                if "edge_class_ids" in arrays
                else None
            ),
        )
        geograph = GeoGraph._from_network_arrays(
            arrays, metadata, load_shapes=load_shapes
        )
        geograph.create_reduction(lazy=True)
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
        # JSON gives the keys of a dict as strings
        graph = [{int(k): v for k, v in row.items()} for row in data["graph"]]
        nodes = data["nodes"]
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
        # A file without node modes has every node in the first node mode
        arrays["node_mode_ids"] = array(
            "B", data.get("node_mode_ids") or bytes(len(nodes))
        )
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
            edge_class_ids = edge_classes.list_edge_class_ids(
                arrays["node_first_edge_ids"], arrays["edge_destination_node_ids"]
            )
            # An empty class table gives a geograph without classes
            if edge_class_ids is not None:
                arrays["edge_class_ids"] = edge_class_ids
        metadata = {
            "classes": data.get("class_table"),
            "metrics": [
                {"name": "length", "units": data.get("geograph_units", "km")}
            ],
            "node_modes": data.get("node_mode_table")
            or get_default_node_mode_table(),
            **{
                key: data[key]
                for key in network_file.GEOGRAPH_DEFAULT_KEYS
                if key in data
            },
        }
        geograph = GeoGraph._from_network_arrays(arrays, metadata)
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
        if node_modes is not None and "node_modes" in metadata:
            arrays["node_mode_ids"] = build_node_mode_ids(
                metadata["node_modes"], node_modes
            )
        try:
            geograph = GeoGraph._from_network_arrays(arrays, metadata)
        except ValueError as error:
            raise ValueError(f"{filename}: {error}") from error
        geograph.scgraph_file = filename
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
        *,
        max_km_between_nodes: float = MAX_KM_BETWEEN_NODES,
        decimal_places_of_coordinates: int = 5,
        decimal_places_of_weights: int = 3,
        min_node_count_of_component: int | None = None,
        load_shapes: bool = True,
        off_graph_speed_in_km_per_hour: float | None = None,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Load a GeoGraph from a graph of OSMnx, a library that downloads the streets of a place from OpenStreetMap
        - OSMnx has already chosen the ways and their directions (`network_type`, `custom_filter`). So the read takes no travel profile and no classes: set them in OSMnx
        - The edges of OSMnx keep their directions. Each edge has the `length` of OSMnx, in kilometers. The edges of a street that goes both ways are cut at the same points
        - An edge is cut at the first point of its geometry where the edge since the previous node reaches `max_km_between_nodes`. A cut point becomes a node with an id below zero in `external_node_ids`. The parts of a cut edge share its length and its travel time in proportion to their great-circle lengths. `scgraph.sources.osmnx` explains the read
        - Each edge has the class of its `highway` value, of the edge mode `road` (see `class_table` and `get_edges`): the first value when `highway` is a list, and no class for an edge without `highway`
        - Of several edges from one node to another, the shortest is kept, with its class, its travel time and its shape. The shortest edge of each other class is kept too, with one more node at its middle: this node has an id below zero in `external_node_ids`
        - Keeps the `travel_time` of each edge as the metric `travel_time`, in seconds, when every edge has one (`add_edge_travel_times` of OSMnx). `get_shortest_path(metric="travel_time")` then finds the fastest route: its result has the kilometers of this route in `length` and its seconds in `metric_totals["travel_time"]`. Set `geograph.default_metric = "travel_time"` to make it the metric of a query that names no `metric`
        - The read builds its graph with `scgraph.network_assembly.assembly`, as `load_from_osm` does: it keeps the strongly connected components (`min_node_count_of_component`) and orders the nodes along a Hilbert curve. `external_node_ids[i]` is node i's id in OSMnx, its OSM id, when every id is an integer
        - The geograph records the default reduction of `create_reduction`, which the first query builds
        - The `metadata` of the geograph records the credit of OpenStreetMap as its source: "© OpenStreetMap contributors", under the ODbL 1.0. A save writes it, and `get_scgraph_info` gives it as the `attribution` of the file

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
        - `ValueError` if a travel time is below zero
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        _check_max_km_between_nodes(max_km_between_nodes)
        _check_decimal_places_of_coordinates(decimal_places_of_coordinates)
        # The geograph records the default reduction, of -1 iterations
        check_loader_arguments(-1, lazy)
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
        return _build_geograph_of_pieces(
            pieces,
            sources=[{"name": "osmnx_graph", **OPENSTREETMAP_CREDIT}],
            # Every class is a `highway` value, so its edges are roads
            class_table=[
                {"name": name, "edge_mode": "road"} for name in class_names
            ]
            or None,
            metric_table=metric_table,
            min_node_count_of_component=min_node_count_of_component,
            load_shapes=load_shapes,
        )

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


def _give_ids_to_classes(way_filter_fn: Callable, class_ids: dict) -> Callable:
    """Return a way filter that gives what `way_filter_fn` gives, and that adds each
    class that `way_filter_fn` gives to `class_ids`, with the next id.

    A read of `way_filter_fn` builds its class table from these ids, in the order of
    the first way of each class in the file. Example: a filter that gives `"river"`,
    then `"canal"`, gives `{"river": 0, "canal": 1}`.

    Raises:
        ValueError: `way_filter_fn` gives more classes than a network holds.
    """

    def select(tags):
        selected = way_filter_fn(tags)
        if (
            isinstance(selected, tuple)
            and len(selected) == 2
            and isinstance(selected[1], str)
            and selected[1] not in class_ids
        ):
            if len(class_ids) == network_file.NO_CLASS_ID:
                raise ValueError(
                    f"way_filter_fn gives more than {network_file.NO_CLASS_ID} "
                    "classes: a network holds no more"
                )
            class_ids[selected[1]] = len(class_ids)
        return selected

    return select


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
        node_mode_table=get_default_node_mode_table(),
        node_mode_ids=bytes(len(arrays["node_first_edge_ids"]) - 1),
        metric_table=metric_table,
        class_table=class_table,
    )
    geograph = GeoGraph._from_network_arrays(
        arrays, metadata, load_shapes=load_shapes
    )
    geograph.create_reduction(lazy=True)
    return geograph
