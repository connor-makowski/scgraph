"""Geographic graphs: a `Graph` whose nodes have a latitude and a longitude.

- `GeoGraphIO`, in `scgraph/geographs/geograph_io.py`, loads and saves networks (GeoJSON,
  graphjson, `.scgraph` files, OpenStreetMap, OSMnx).
- `GeoGraphNetworks`, in `scgraph/geographs/geograph_networks.py`, loads, builds, lists and
  clears the networks of scgraph, and downloads the released networks.
- `GeoGraphModifiers`, in `scgraph/geographs/geograph_modifiers.py`, adds and removes nodes and
  edges, by id or by coordinates.
- `GeoGraphEdges`, in `scgraph/geographs/geograph_edges.py`, holds the edge classes, reads the
  arrays of the edges, and lists the edges of the network or of a path.
- `GeoGraphHierarchies`, in `scgraph/geographs/geograph_hierarchies.py`, configures, removes, and
  prepares CH and TNR hierarchies per metric.
- `GeoGraphMetrics`, in `scgraph/geographs/geograph_metrics.py`, creates, reads and removes the
  metrics, and builds the graph that a search by a metric runs on.
- `GeoGraphReduction`, in `scgraph/geographs/geograph_reduction.py`, holds `create_reduction()` and
  `remove_reduction()`, and builds, keeps and drops the reduction that the graph of each
  metric reads.
- `GeoGraphRouting`, `GeoGraphUtils` and `GeoGraphDistanceCalculations`, in
  `scgraph/geographs/geograph_routing.py`, answer `get_shortest_path` and `distance_matrix`, connect a
  point to nearby nodes, build the coordinates of a path, and give the haversine and
  cheap-ruler distances.
- `GeoGraph` joins these classes.
- `LazyGeoGraph` stands for a `GeoGraph` and loads it at its first use.

Users reach this module through `scgraph.GeoGraph`. `scgraph/network_distribution/built_in_geographs.py`
holds the seven networks of scgraph 3.6.0.
"""

from scgraph.network_model.edge_classes import EdgeClasses
from scgraph.snapping.node_snapping import SnapIndexes
from scgraph.metrics.metric import Metric, check_weights
from scgraph.geometry.coordinates import (
    COORDINATE_DTYPES,
    decode_coordinates,
    encode_coordinates,
)
from scgraph.geometry.hilbert import NODE_ORDER
from scgraph.network_assembly import assembly
from scgraph.network_assembly import network_joining
from scgraph.network_assembly import network_selection
from scgraph.network_assembly.network_selection import (
    MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART,
)
from scgraph.network_model.node_modes import (
    build_node_mode_ids,
    get_default_node_mode_table,
    list_node_mode_names,
)
from scgraph.network_model import array_views
from scgraph.network_model import network_file
from scgraph.geographs import geograph_io
from scgraph.geographs import geograph_networks
from scgraph.geographs.geograph_io import GeoGraphIO
from scgraph.geographs.geograph_modifiers import GeoGraphModifiers
from scgraph.geographs.geograph_edges import GeoGraphEdges
from scgraph.geographs.geograph_hierarchies import GeoGraphHierarchies
from scgraph.geographs.geograph_metrics import GeoGraphMetrics
from scgraph.geographs.geograph_reduction import GeoGraphReduction
from scgraph.geographs.geograph_networks import GeoGraphNetworks
from scgraph.geographs.geograph_routing import (
    GeoGraphUtils,
    GeoGraphDistanceCalculations,
    GeoGraphRouting,
)
from array import array
from math import inf, isfinite
from typing import TYPE_CHECKING, Literal
from collections.abc import Iterable, Sequence
from scgraph.search.graph_backend import Graph
from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.search.graph_utils import read_target_names
from scgraph.geometry.distances import check_units

# Valid target names for `GeoGraph.prepare(targets=...)` and
# `GeoGraph.reset_cache(targets=...)`.
GEOGRAPH_PREPARE_TARGETS = frozenset(
    {"metrics", "reduction", "hierarchy", "snap_index"}
)
GEOGRAPH_RESET_CACHE_TARGETS = frozenset(
    {"metrics", "reduction", "hierarchy", "snap_index", "shortest_path_trees"}
)

if (
    TYPE_CHECKING
):  # Only for annotations. A function that needs one of these modules imports it.
    from geokdtree import GeoKDTree
    from scgraph.snapping.snap_index import OrderedSnapIndex
    from scgraph.snapping.node_snapping import NodeIdSnapIndex


class GeoGraph(
    GeoGraphIO,
    GeoGraphNetworks,
    GeoGraphModifiers,
    GeoGraphEdges,
    GeoGraphHierarchies,
    GeoGraphMetrics,
    GeoGraphReduction,
    GeoGraphRouting,
    GeoGraphUtils,
    GeoGraphDistanceCalculations,
):
    def __init__(
        self,
        graph: list[dict[int, int | float]],
        nodes: list[list[float]],
        validate: bool = False,
        shapes: list[dict[int, list[list[float]]]] | None = None,
        default_off_graph_circuity: float = 1,
        default_node_addition_circuity: float = 4,
        geograph_units: Literal["km", "m", "mi", "ft"] = "km",
        *,
        external_node_ids: list[int] | None = None,
        node_mode_ids: list[int] | None = None,
        node_mode_table: list[dict] | None = None,
        coordinate_dtype: Literal["float64", "int32"] = "float64",
        class_table: list[dict] | None = None,
        edge_classes: list[dict[int, str]] | None = None,
    ) -> None:
        """
        Function:

        - Create a GeoGraph object
        - The geograph records the default reduction of `create_reduction`, which its first query builds. `remove_reduction()` drops it
        - The attribute `graph_object` is the `Graph` object that holds the edges of the geograph
        - Change the edges only with the methods `add_edge`, `remove_edge`, `add_node` and `remove_node` of the geograph or of `graph_object`
        - If the count of the edges changes in another way, `create_metric` and `save_as_scgraph` raise a ValueError
        - Read `graph_object.graph` and `graph`, and do not write into them. ARCHITECTURE.md (section 2, *How a Graph Is Stored in Memory*) says what a write does with the C++ extension and in pure Python
        - The attribute `default_metric` is the name of the metric that a call uses when it gets no `metric`. `get_shortest_path`, `distance_matrix`, `get_path_weight` and `get_graph_object` use it
        - `default_metric` is 'length', until a loader or the caller sets it to another name in `metrics`
        - A call fails with a ValueError while `default_metric` names a metric that the geograph does not have. This happens, for example, after an edit removes a raw metric
        - A raw metric has weights and no definition, such as a metric loaded from a file or from OSMnx

        Required Arguments:

        - `graph`
            - Type: list of dictionaries
            - See: https://connor-makowski.github.io/scgraph/scgraph/graph.html#Graph
            - Note: The pure-Python build may keep and modify this list, in place of a copy. The C++ build copies it. Do not modify the list after the call
        - `nodes`
            - Type: list of lists of ints or floats
            - What: A list of lists where the values are coordinates (latitude then longitude)
            - Note: The length of the nodes list must be the same as that of the graph list
            - Note: Kept without copying and may be modified by the GeoGraph; do not modify it afterwards
            - Example:
            ```
                [
                    # London (index 0)
                    [51.5074, 0.1278],
                    # Paris (index 1)
                    [48.8566, 2.3522],
                    # Berlin (index 2)
                    [52.5200, 13.4050],
                    # Rome (index 3)
                    [41.9028, 12.4964],
                    # Madrid (index 4)
                    [40.4168, 3.7038],
                    # Lisbon (index 5)
                    [38.7223, 9.1393]
                ]
            ```

        Optional Arguments:

        - `validate`
            - Type: bool
            - What: Whether to validate the graph upon initialization
            - Default: False
        - `shapes`
            - Type: list of dicts of lists of [float, float]
            - What: One dict per node, {destination: [[latitude, longitude], ...]}: the coordinates of each edge's shape, between its two nodes (not repeated), from origin to destination
            - Note: Allows for more detailed path plotting along edges without needing to increase the number of nodes in the graph
            - Note: The attribute `intermediate_nodes` gives this list back
            - Default: None
        - `external_node_ids`
            - Type: list of ints | None
            - What: The external id of each node. The external id of a node is its id outside this network, in its data source or in a file of release 3.6.0
            - Note: The attribute `external_node_ids` gives this list back
            - Note: Node ids in paths and graph methods stay positions; `[geograph.external_node_ids[p] for p in path]` translates a path
            - Note: Nodes added later (`add_coord_node`) get negative ids, below all the others; extend `nodes` in place (replacing it leaves `external_node_ids` counting the former list)
            - Default: None (each node's id is its position)
        - `node_mode_ids`
            - Type: list of ints | None
            - What: The node mode of each node (road, sea, port, ...), as its position in `node_mode_table`; read back as `node_mode_ids`
            - Note: `(node mode, node id)` identifies a node: node ids of different node modes may come from different sources
            - Default: None (every node in the first node mode)
        - `node_mode_table`
            - Type: list of dicts | None
            - What: The node modes, each a dict with its `name` (str or None) and, optionally, the `source` of its node ids (the name of an entry of the network's sources); read back as `node_mode_table`. The attribute `node_modes` is the list of their names
            - Note: At most 256 node modes; two node modes may have the same name
            - Note: A node mode with `"has_turn_restrictions": True` follows turn restrictions: some of its junctions have more than one node (`scgraph/network_model/turn_restrictions.py`). The nodes of a junction come one right after the other, with the same external id and the same point. A query point that is connected to one node of a junction is connected to each of them
            - Default: None (one node mode, without a name: `[{"name": None}]`)
        - `coordinate_dtype`
            - Type: str
            - What: The coordinate dtype `save_as_scgraph` uses by default, 'float64' or 'int32' (see there); loaders that round to 7 decimals or fewer, and int32 network files, give 'int32'
            - Default: 'float64'
        - `class_table`
            - Type: list of dicts | None
            - What: The classes of the edges, each a dict with its `name` (str) and the `edge_mode` of its edges; read back as `class_table`. The attribute `classes` is the list of their names
            - Note: At most 255 classes; more raise a ValueError
            - Example: `[{"name": "motorway", "edge_mode": "road"}, {"name": "ferry", "edge_mode": "sea"}]`
            - Default: None (a geograph without classes)
        - `edge_classes`
            - Type: list of dicts | None
            - What: One dict per node, {destination: name of a class}: the class of each edge, as a name of `class_table`; `get_edges` reads it back as `edge_class`
            - Note: An edge that is not in its dict has no class
            - Note: A name that is not in `class_table`, a destination that is no edge of `graph`, a list that has not one dict per node, or `edge_classes` without `class_table` raises a ValueError
            - Example: `[{1: "motorway"}, {0: "motorway", 2: "ferry"}, {1: "ferry"}]`
            - Default: None (no edge has a class)
        - `default_off_graph_circuity`
            - Type: float | int
            - What: The physical distance multiplier applied to final off-graph access legs (origin -> entrance node and exit node -> destination) after the route is solved
            - Note: A circuity is a factor that multiplies the straight-line distance of an off-graph leg
            - Purpose: Accounts for the real-world winding of local roads or converts spatial distances to different graph units (e.g. time)
                - EG: For distance routing, 1.0 represents straight-line (great-circle) access distance, while 1.2 models average local street circuity
                - EG: For travel time in seconds with an assumed off-graph speed of 30 km/h, set circuity to 3600 / 30 = 120
                - EG: Set to 0 if off-graph travel should not contribute to the reported route length/time
            - Default: 1
        - `default_node_addition_circuity`
            - Type: float | int
            - What: The algorithmic search penalty applied to candidate off-graph connection legs *during* shortest path finding
            - Purpose: Prevents the pathfinding algorithm from "flying" off-network across impassable geographic barriers (e.g. crossing land in a maritime graph or crossing water without bridges)
                - When connecting origins/destinations with multiple candidate entry points (`node_addition_type="quadrant"` or `"all"`), this factor artificially inflates the cost of traveling off-graph during the search
                - A higher penalty (default: 4) forces the search to enter the graph at a nearby node rather than shortcutting off-graph towards the destination
                - Once the optimal route sequence is determined, the actual reported path length uses `default_off_graph_circuity` instead of this penalty factor
            - Default: 4
        - `geograph_units`
            - Type: str
            - What: The units in which the geograph is represented
            - Default: 'km'
            - Options:
                - 'km': Kilometers
                - 'm': Meters
                - 'mi': Miles
                - 'ft': Feet
            - Note: A value set on the attribute `geograph_units` after the constructor is not checked: a value that is not one of these units raises a KeyError at the next query
        """
        if isinstance(graph, Graph) or (
            hasattr(graph, "get_shortest_path") and not isinstance(graph, list)
        ):
            self.graph_object = graph
        else:
            self.graph_object = Graph(graph=graph, validate=validate)
        self.nodes = nodes
        if external_node_ids is not None and len(external_node_ids) != len(
            nodes
        ):
            raise ValueError("external_node_ids must give one id per node")
        self.external_node_ids = array_views.ExternalNodeIds(
            (
                range(len(nodes))
                if external_node_ids is None
                else external_node_ids
            ),
            nodes,
        )
        if coordinate_dtype not in COORDINATE_DTYPES:
            raise ValueError("coordinate_dtype must be 'float64' or 'int32'")
        self.coordinate_dtype = coordinate_dtype
        # How the network was built, as read from a network file (see save_as_scgraph)
        self.metadata = {}
        # The network file that the geograph was read from, if any (load_from_scgraph)
        self.scgraph_file = None
        # The class of each edge (`scgraph/network_model/edge_classes.py`)
        self._edge_classes = EdgeClasses()
        # The metrics other than `length`, by name (`scgraph/metrics/metric.py`). A
        # method reads them with `_read_metrics`: an edit of `graph_object`
        # invalidates recomputable metrics and removes raw metrics.
        self._metrics = {}
        # Saved CH and TNR hierarchy settings per metric name
        # (`scgraph/geographs/geograph_hierarchies.py`).
        self._ch_settings_of_metrics = {}
        self._tnr_settings_of_metrics = {}
        # The elevation arrays of the network, by their names in a network file
        # (`network_file.ELEVATION_ARRAYS`), or None (`add_elevations`)
        self._elevations = None
        # The record of `length`, as `_read_metric("length")` last built it
        self._length_metric = None
        # The description of the lengths in the network file of the geograph
        self._length_description = None
        # The arrays of the edges of `graph_object`
        # (`Graph._get_edge_arrays`), as `_read_edge_arrays` last read them: `node_first_edge_ids`,
        # `edge_destination_node_ids` and the lengths. The id of an edge is its position in `edge_destination_node_ids`.
        # The graph and its count of edits at that
        # time show whether the graph was edited since.
        self._edge_arrays = None
        self._edge_arrays_graph = self.graph_object
        self._edge_arrays_edit_count = self.graph_object._edit_count
        # The class id of each of these edges, by edge id, as
        # `_read_edge_class_ids` computed it. None before the first call and
        # after an edit.
        self._edge_class_ids = None
        # 1 for each edge on a bridge or in a tunnel, by edge id, or None
        # (`_set_edge_arrays`)
        self._edge_is_bridge_or_tunnel = None
        if class_table is not None or edge_classes is not None:
            node_first_edge_ids, edge_destination_node_ids, _ = (
                self._read_edge_arrays()
            )
            self._edge_classes = EdgeClasses.build_from_class_names(
                class_table,
                edge_classes,
                node_first_edge_ids,
                edge_destination_node_ids,
            )
        self.node_mode_table = (
            [dict(mode) for mode in node_mode_table]
            if node_mode_table
            else get_default_node_mode_table()
        )
        self.node_mode_ids = array(
            "B", bytes(len(nodes) if node_mode_ids is None else node_mode_ids)
        )
        if node_mode_ids is not None and (
            len(self.node_mode_ids) != len(nodes)
            or max(self.node_mode_ids, default=0) >= len(self.node_mode_table)
        ):
            raise ValueError(
                "node_mode_ids must give each node the position of a row of "
                "node_mode_table"
            )
        self.intermediate_nodes = shapes
        self.default_off_graph_circuity = default_off_graph_circuity
        self.default_node_addition_circuity = default_node_addition_circuity
        self.default_get_intermediate_nodes = (
            True if shapes is not None else False
        )
        check_units(geograph_units, "geograph_units")
        self.geograph_units = geograph_units
        # The name of the metric that a call without `metric` uses
        self.default_metric = "length"
        # Built at the first snap, not here: a GeoGraph that never snaps never pays for it
        self.snap_index = None
        # len(nodes), not len(graph): a C++ graph would be copied to Python to count it
        self._original_graph_length = len(self.nodes)
        # True when the nodes are in the order of a network file
        # (`_from_network_arrays`): a save then does not order them again
        self._has_node_order_of_network_file = False
        self.create_reduction(lazy=True)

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
            arrays: The network arrays, by their names in a network file, as
                `network_file.read` returns them. Arrays that a read of a source
                builds (`scgraph.network_assembly.assembly`) may also hold
                `node_mode_ids`, the node mode id of each node, and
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
        graph = Graph._from_edge_arrays(*edge_arrays)
        for row in metric_table[1:]:
            check_weights(
                row["name"], arrays[f"metric_{row['name']}"], *edge_arrays[:2]
            )
        geograph = cls(
            graph=graph,
            nodes=array_views.NodePoints(arrays["node_points"]),
            shapes=(
                array_views.EdgeShapes(arrays)
                if load_shapes and "edge_first_shape_point_ids" in arrays
                else None
            ),
            geograph_units=metric_table[0]["units"],
            **{
                key: metadata[key]
                for key in network_file.GEOGRAPH_DEFAULT_KEYS
                if key in metadata
            },
            external_node_ids=arrays.get("external_node_ids"),
            # A count of nodes would be wrong after an edit: a save counts them
            node_mode_table=[
                {key: value for key, value in row.items() if key != "node_count"}
                for row in metadata.get("node_modes")
                or get_default_node_mode_table()
            ],
            coordinate_dtype=network_file.get_coordinate_dtype(arrays),
        )
        # The ids are set after the constructor, which would check each id again in
        # a loop over the nodes. A file gives the count of the nodes of each node
        # mode, and its read checked that the counts add up to the nodes.
        node_mode_ids = arrays.get("node_mode_ids")
        if node_mode_ids is None and "node_modes" in metadata:
            node_mode_ids = build_node_mode_ids(metadata["node_modes"])
        if node_mode_ids is not None:
            geograph.node_mode_ids = node_mode_ids
        elevations = {
            name: arrays[name]
            for name in network_file.ELEVATION_ARRAYS
            if name in arrays
        }
        geograph._set_edge_arrays(
            edge_arrays,
            arrays.get("edge_class_ids"),
            arrays.get("edge_is_bridge_or_tunnel"),
            elevations or None,
        )
        if "edge_class_ids" in arrays:
            geograph._edge_classes = EdgeClasses(
                metadata["classes"], *edge_arrays[:2], arrays["edge_class_ids"]
            )
        geograph._metrics = {
            row["name"]: Metric(
                row["name"],
                row.get("units"),
                row.get("description"),
                arrays[f"metric_{row['name']}"],
                row["off_graph_weight_per_km"],
            )
            for row in metric_table[1:]
        }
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
        include_bridge_flags: bool = False,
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
        arrays.

        Args:
            metadata: The build metadata of the header, as `save_as_scgraph` takes
                it. None takes the `metadata` of the geograph.
            save_shapes: Whether the arrays hold the shapes of the edges.
            coordinate_dtype: The type of the points: "float64", "int32", or "auto"
                for the `coordinate_dtype` of the geograph.
            include_bridge_flags: Whether the arrays hold `edge_is_bridge_or_tunnel`,
                1 for each edge on a bridge or in a tunnel, when the geograph has
                it (`load_from_osm`). A network file does not hold this array.

        Raises:
            ValueError: A point is not a finite number, the edges of `graph_object`
                changed without a method of the geograph, or the header is not
                valid (`network_file.build_header_metadata`).
        """
        if coordinate_dtype == "auto":
            coordinate_dtype = self.coordinate_dtype
        arrays = self._get_arrays_by_node_id(save_shapes=save_shapes)
        if include_bridge_flags and self._edge_is_bridge_or_tunnel is not None:
            arrays["edge_is_bridge_or_tunnel"] = self._edge_is_bridge_or_tunnel
        metrics = self._read_metrics()
        arrays.update(
            (f"metric_{name}", metric_record.weights)
            for name, metric_record in metrics.items()
        )
        if self._elevations is not None:
            arrays.update(self._elevations)
        external_node_ids = self.external_node_ids.array()
        if external_node_ids is not None:
            arrays["external_node_ids"] = external_node_ids
        node_points = arrays["node_points"]
        # Rounded to int32, a point may move to another cell of the Hilbert curve
        is_in_order = (
            self._has_node_order_of_network_file
            and not self.external_node_ids.has_added_nodes()
            and (
                memoryview(node_points).format == "i"
                or coordinate_dtype == "float64"
            )
        )
        try:
            arrays["node_points"] = _encode_points(node_points, coordinate_dtype)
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
        node_mode_ids = self._read_node_mode_ids()
        if not is_in_order:
            arrays, node_mode_ids = _order_nodes(
                arrays, node_mode_ids, len(self.node_mode_table) > 1
            )
        header = {
            **network_file.build_header_metadata(
                self.metadata if metadata is None else metadata,
                node_mode_table=self.node_mode_table,
                node_mode_ids=node_mode_ids,
                metric_table=self.metric_table[:1]
                + [record.get_info() for record in metrics.values()],
                class_table=(
                    self.class_table if "edge_class_ids" in arrays else None
                ),
            ),
            **{
                key: getattr(self, key)
                for key in network_file.GEOGRAPH_DEFAULT_KEYS
            },
        }
        return arrays, header

    def _get_arrays_by_node_id(
        self, *, save_shapes: bool
    ) -> dict[str, array | memoryview]:
        """Return the arrays of the edges, the points of the nodes, the class of
        each edge and the shapes, by the node ids and the edge ids of the geograph.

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
            "node_points": (
                self.nodes.points()
                if isinstance(self.nodes, array_views.NodePoints)
                else array(
                    "d", (value for node in self.nodes for value in node[:2])
                )
            ),
        }
        edge_class_ids = self._read_edge_class_ids()
        if edge_class_ids is not None:
            arrays["edge_class_ids"] = edge_class_ids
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

    @property
    def node_modes(self) -> list[str | None]:
        """
        The name of each node mode, in the order of `node_mode_table`. A geograph
        without named node modes gives `[None]`. A node mode id is a position in
        this list.
        """
        return list_node_mode_names(self.node_mode_table)

    def _read_node_mode_ids(self) -> array:
        # Return the node mode id of each node. A node appended to `nodes`
        # directly has no id in `node_mode_ids`: it is in the first node mode, as
        # a node of the constructor without `node_mode_ids`. The attribute does
        # not change.
        missing = len(self.nodes) - len(self.node_mode_ids)
        if missing <= 0:
            return self.node_mode_ids
        return self.node_mode_ids + array("B", bytes(missing))

    def get_nodes(
        self,
        node_mode: str | None = None,
        bbox: Sequence[float] | None = None,
    ) -> list[dict]:
        """
        Function:

        - Get the nodes of the geograph, or those of one node mode or inside a bounding box

        Optional Arguments:

        - `node_mode`: The name of a node mode of `node_modes`: only the nodes of this node mode are returned; an unknown name raises a ValueError
        - `bbox`: A bounding box `(south, west, north, east)` in degrees: only the nodes with `south <= latitude <= north` and `west <= longitude <= east` are returned; a bbox with its south above its north, or its west beyond its east, raises a ValueError

        Returns:

        - A list with one dictionary for each node, in the order of the node ids: `{"node_id", "latitude", "longitude", "node_mode"}`. `node_mode` is the name of the node mode of the node (None on a geograph without named node modes)
        """
        node_mode_names = list_node_mode_names(
            self.node_mode_table,
            () if node_mode is None else [node_mode],
            "node_mode",
        )
        if bbox is not None:
            network_selection.check_bbox(bbox)
        south, west, north, east = (
            (-inf, -inf, inf, inf) if bbox is None else bbox
        )
        nodes = []
        for node_id, (point, node_mode_id) in enumerate(
            zip(self.nodes, self._read_node_mode_ids())
        ):
            if (
                node_mode in (None, node_mode_names[node_mode_id])
                and south <= point[0] <= north
                and west <= point[1] <= east
            ):
                nodes.append(
                    {
                        "node_id": node_id,
                        "latitude": point[0],
                        "longitude": point[1],
                        "node_mode": node_mode_names[node_mode_id],
                    }
                )
        return nodes

    def select(
        self,
        *,
        node_modes: list[str] | None = None,
        classes: Iterable[str] | None = None,
        bbox: Sequence[float] | None = None,
        node_modes_cut_by_bbox: list[str] | None = None,
        min_node_count_of_component: int | None = (
            MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART
        ),
    ) -> "GeoGraph":
        """
        Function:

        - Return a new geograph of a part of this geograph: some node modes, some classes, the nodes inside a bounding box, and the strongly connected components of a minimum size
        - The geograph that the method is called on does not change. Each route of the part is a route of this geograph, with the same length
        - The part keeps every metric, the classes, the elevations and the shapes of its edges, and the sources of its node modes. Its `metadata` records the arguments of the call in `selection`. `scgraph.network_assembly.network_selection` gives the steps
        - Each node of the part keeps its id in this geograph in `external_node_ids`, unless this geograph has external node ids of its own: the node then keeps them
        - `select` decides which nodes and edges the memory holds. A metric decides which edges a route may take. `select(classes=...)` drops every edge of another class, also the connectors between two node modes. To route on some classes only, create a metric that closes the other classes, for example `create_metric("main_rail", class_weight_per_km={"rail_branch": None})`
        - Example: `GeoGraph.load_geograph("europe").select(bbox=(36.0, -9.5, 43.8, 3.3), node_modes_cut_by_bbox=["road", "rail", "rail_terminal"])` keeps the roads and the railways of the Iberian Peninsula, with every sea lane, port and airport of Europe

        Optional Arguments:

        - `node_modes`
            - Type: list[str] | None
            - What: The names of the node modes to keep (see `node_modes`). After a selection, the attribute `node_modes` of the part lists these node modes only
            - Default: None (every node mode)
        - `classes`
            - Type: Iterable[str] | None
            - What: The names of the classes of the edges to keep (see `class_table`). An edge of another class, or without a class, is dropped
            - Default: None (every edge)
        - `bbox`
            - Type: Sequence[float] | None
            - What: A bounding box `(south, west, north, east)` in degrees, as in `get_nodes`. A node of a node mode that the bbox cuts is kept when it is inside the bbox
            - Default: None (no node is cut)
        - `node_modes_cut_by_bbox`
            - Type: list[str] | None
            - What: The names of the node modes that the bbox cuts. The nodes of the other node modes all stay, so a route can leave the bbox by sea or by air
            - Default: None (the bbox cuts every node mode)
        - `min_node_count_of_component`
            - Type: int | None
            - What: The smallest number of nodes of a kept strongly connected component, a part where every node can reach every other node. None keeps the largest component only, and 0 keeps every node and every edge, as in the loaders of a source
            - Default: 10. A bbox leaves small fragments of roads at its border, and 10 nodes drops them. The roads of an island are a separate component, and 10 nodes keeps them

        Returns:

        - A new `GeoGraph` with the default reduction, built at its first query (see `create_reduction`)

        Raises:

        - `TypeError` if `node_modes`, `classes` or `node_modes_cut_by_bbox` is a string (give a list of names)
        - `ValueError` if a name is not a node mode or a class of this geograph, if the bbox has its south above its north or its west beyond its east, if `node_modes_cut_by_bbox` is given without `bbox`, or if the part holds no node
        """
        arrays, metadata = network_selection.select_part(
            *self._get_network_arrays(),
            node_modes=node_modes,
            classes=classes,
            bbox=bbox,
            node_modes_cut_by_bbox=node_modes_cut_by_bbox,
            min_node_count_of_component=min_node_count_of_component,
        )
        part = GeoGraph._from_network_arrays(arrays, metadata)
        # The file holds the part: its credit line covers the part too
        part.scgraph_file = self.scgraph_file
        return part

    @staticmethod
    def join(
        geographs: Sequence["GeoGraph"],
        *,
        hub_node_modes: Sequence[str] = network_joining.HUB_NODE_MODES,
        connection_points: Sequence[Sequence[float]] | None = None,
    ) -> "GeoGraph":
        """
        Function:

        - Return a new geograph that joins several geographs: all their nodes and edges, and connectors between them
        - A hub is a node of the node mode `port`, `airport` or `rail_terminal`. A connector joins a hub to a road or rail node of another geograph, within 20 km of a road node or 10 km of a rail node: the closest node of the largest strongly connected component. Its length is the straight line times 1.2, in each direction. `scgraph.network_assembly.network_joining` gives the rules
        - A join adds edges at the hubs and at the connection points only. Two geographs of neighbouring regions are not joined at their border: build them together with `build_geograph`
        - The geographs that the call joins do not change. The call holds them, one copy of their network arrays, and a second copy while it orders the nodes
        - Limit: a connector is a straight line, which may cross a strait. The multimodal pipelines also check the water that the line of a connector crosses
        - Example: `GeoGraph.join([paris, boston, GeoGraph.load_geograph("world_multimodal").select(node_modes=["sea", "port", "airport"])])` joins the roads of two regions to the airports of the world within 20 km of them

        | Data | What the joined geograph holds |
        |---|---|
        | Nodes | The nodes of every geograph, by node mode, then along the Hilbert curve, as in a network file. The node ids change |
        | External ids | Kept, except where two geographs give one id to two nodes of a node mode name: one of them then gets a new id below zero (`network_joining`, *External ids*) |
        | Node modes | The rows of every geograph, joined by name. A row has `has_turn_restrictions` when one of its rows has it, and cites the sources of all of them |
        | Classes | The rows of every geograph, joined by name, then `road_connector` and `rail_connector` if a connector needs them |
        | Shapes, elevations | Kept. The edges of a geograph without shapes have no shape points. The elevations are kept when every geograph has them, else dropped with a warning. A connector climbs from the elevation of one end to the other |
        | Metrics | `length` only. The other metrics are dropped with a warning: create them on the joined geograph |
        | `metadata` | The sources of every geograph, in order. A repeated name gets a suffix, such as `osm_2`. The other records of each geograph are under `joined_from` |
        | Coordinates | `coordinate_dtype` is 'int32', or 'float64' when one geograph has it |

        Required Arguments:

        - `geographs`
            - Type: Sequence[GeoGraph]
            - What: Two geographs or more, of the same `geograph_units`

        Optional Arguments:

        - `hub_node_modes`
            - Type: Sequence[str]
            - What: The node modes of the hubs that get connectors, among `port`, `airport` and `rail_terminal`. A port and an airport join the roads, and a rail terminal joins the roads and the railways. `()` joins at the connection points only
            - Default: every node mode of hubs
        - `connection_points`
            - Type: Sequence[Sequence[float]] | None
            - What: `[latitude, longitude]` points. Each point becomes a node without a node mode name, joined to the closest node of each geograph. A connector to a road or rail node has the class `road_connector` or `rail_connector`, and no class otherwise. Only with two geographs
            - Default: None (no point)

        Returns:

        - A new `GeoGraph` with the default reduction, built at its first query (see `create_reduction`). A warning says when the join adds no connector

        Raises:

        - `TypeError` if `hub_node_modes` is a string (give a list of names)
        - `ValueError` if `geographs` holds fewer than two geographs, if a name of `hub_node_modes` is not a node mode of hubs, if `connection_points` is given with more than two geographs, if the geographs have different `geograph_units`, if the joined geograph has more than 256 node modes or 255 classes, or if a class name has two edge modes
        """
        arrays, metadata = network_joining.join_network_arrays(
            [
                geograph._get_network_arrays(include_bridge_flags=True)
                for geograph in geographs
            ],
            hub_node_modes=hub_node_modes,
            connection_points=connection_points,
        )
        return GeoGraph._from_network_arrays(arrays, metadata)

    @property
    def graph(self) -> Sequence[dict[int, int | float]]:
        """The edges of each node, as `graph_object.graph` gives them, whether or not the graph is reduced.
        With the C++ extension, it is a read-only view (`scgraph/network_model/array_views.py`, `NodeEdges`).
        In pure Python, it is the list of the graph."""
        return self.graph_object.graph

    @property
    def snap_index(self) -> "OrderedSnapIndex | NodeIdSnapIndex | GeoKDTree":
        """
        The index that snaps coordinates to their closest nodes (`closest_idx(point)`,
        `closest_idx_per_quadrant(point)`), built when a network file is loaded or else at
        the first snap, and again after nodes were added or removed.

        - Nodes too scattered for the index (a graph built from a list, or many nodes added
          to a network file) are indexed in Hilbert order, sorted in Python at each build:
          an exact tie between two places then goes to the node earlier on the curve
        """
        return self._snap_indexes.get_index_of_every_node(self)

    @snap_index.setter
    def snap_index(
        self,
        snap_index: "OrderedSnapIndex | NodeIdSnapIndex | GeoKDTree | None",
    ) -> None:
        # Set to None by add_coord_node and remove_coord_node; direct edits of nodes
        # are not detected. The new `SnapIndexes` has no index of a node mode: they
        # are rebuilt with the index.
        self._snap_indexes = SnapIndexes(snap_index)
        # Node coordinates in radians for the native A* heuristic, rebuilt with the index
        self._node_radians = None
        if snap_index is None:
            self._geokdtree = None

    @property
    def geokdtree(self) -> "GeoKDTree":
        """
        A `geokdtree.GeoKDTree` of the nodes.
        Interchangeable with `snap_index`, sharing the same `closest_idx` and
        `closest_idx_per_quadrant` methods.
        """
        if self._geokdtree is None:
            from geokdtree import GeoKDTree

            self._geokdtree = GeoKDTree(points=self.nodes)
        return self._geokdtree

    @geokdtree.setter
    def geokdtree(self, geokdtree: "GeoKDTree | None") -> None:
        self._geokdtree = geokdtree
        self.snap_index = geokdtree

    def prepare(self, targets: Iterable[str] | None = None) -> None:
        """
        Function:

        - Build configured derived structures that are not yet built.
        - Builds only structures configured on this geograph and not yet up to date; already built structures stay unchanged.
        - Respects dependencies automatically: `"reduction"` prepares `"metrics"` first, and `"hierarchy"` prepares `"metrics"` and `"reduction"` first.

        Optional Arguments:

        - `targets`:
            - Type: Iterable[str] | None
            - What: Names of the structures to prepare, from `{"metrics", "reduction", "hierarchy", "snap_index"}`. None prepares all configured structures
            - Default: None

        Returns:

        - None

        Raises:

        - `TypeError`: `targets` is a string, bytes, not iterable, or contains a non-string item
        - `ValueError`: `targets` contains an unknown target name, or a metric definition or hierarchy fails to build
        """
        selected = read_target_names(targets, GEOGRAPH_PREPARE_TARGETS)
        if not selected:
            return
        if selected & {"metrics", "reduction", "hierarchy"}:
            self._read_metrics()
        if selected & {"reduction", "hierarchy"}:
            self._read_reduction()
            if self._reduction is not None:
                for metric in self._read_metrics(compute_weights=False):
                    self.get_graph_object(metric)
        if "hierarchy" in selected:
            self._prepare_hierarchies()
        if "snap_index" in selected and len(self.nodes):
            self.snap_index  # noqa: B018 (reading it builds the index)

    def reset_cache(self, targets: Iterable[str] | None = None) -> None:
        """
        Function:

        - Clear built caches in memory while keeping configured settings and raw input data.
        - With `targets=None`, clears the caches of `graph_object`, the shared reduction, and the graph of each metric. It also clears the computed weights of metrics created by `create_metric()`, the snapping indexes, the radian coordinate cache, and the cached edge arrays.
        - With a target subset, clears only the selected caches and any caches that depend on them. Clearing `"metrics"` also clears `"reduction"`, `"hierarchy"`, and `"shortest_path_trees"`. Clearing `"reduction"` also clears `"hierarchy"` and `"shortest_path_trees"`.
        - Keeps reduction settings, metric definitions, hierarchy settings, raw metrics loaded from a network file or OSMnx, and loaded elevation arrays. The next query or `prepare()` rebuilds configured structures lazily.

        Optional Arguments:

        - `targets`:
            - Type: Iterable[str] | None
            - What: Names of the caches to clear, from `{"metrics", "reduction", "hierarchy", "snap_index", "shortest_path_trees"}`. None clears all built caches
            - Default: None

        Returns:

        - None

        Raises:

        - `TypeError`: `targets` is a string, bytes, not iterable, or contains a non-string item
        - `ValueError`: `targets` contains an unknown target name
        """
        selected = read_target_names(targets, GEOGRAPH_RESET_CACHE_TARGETS)
        if not selected:
            return
        self._sync_graph_edits()
        if targets is None:
            self.graph_object.reset_cache()
            # Drop cached edge arrays and class id array while preserving
            # `_elevations` and `_edge_is_bridge_or_tunnel`.
            self._edge_arrays = None
            self._edge_class_ids = None
        if "metrics" in selected:
            for metric_record in self._metrics.values():
                metric_record.min_weight_per_length_unit = None
                if metric_record.definition is not None:
                    metric_record.weights = None
        if selected & {"metrics", "reduction"}:
            self._drop_reduction()
            if targets is not None:
                self.graph_object.reset_cache(["reduction"])
        else:
            graph_targets = selected & {"hierarchy", "shortest_path_trees"}
            if graph_targets:
                self.graph_object.reset_cache(graph_targets)
                for metric_record in self._metrics.values():
                    if metric_record.graph_object is not None:
                        metric_record.graph_object.reset_cache(graph_targets)
        if "snap_index" in selected:
            self.snap_index = None

    def validate_nodes(self) -> None:
        """

        Function:

        - Validate that self.nodes is properly formatted (see GeoGraph.__init__ docs for more details)
        - Raises an exception if the nodes are invalid
        - Returns None if the nodes are valid

        Required Arguments:

        - None

        Optional Arguments:

        - None
        """
        if not (isinstance(self.nodes, (list, array_views.NodePoints))):
            raise ValueError("Your nodes must be a list")
        if not (all([isinstance(i, list) for i in self.nodes])):
            raise ValueError("Your nodes must be a list of lists")
        if not (all([len(i) == 2 for i in self.nodes])):
            raise ValueError(
                "Your nodes must be a list of lists where each sub list has a length of 2"
            )
        if not (
            all(
                [
                    (
                        isinstance(i[0], (int, float))
                        and isinstance(i[1], (int, float))
                    )
                    for i in self.nodes
                ]
            )
        ):
            raise ValueError(
                "Your nodes must be a list of lists where each sub list has a numeric latitude and longitude value"
            )
        if not (
            all(
                [
                    (
                        i[0] >= -90
                        and i[0] <= 90
                        and i[1] >= -180
                        and i[1] <= 180
                    )
                    for i in self.nodes
                ]
            )
        ):
            raise ValueError(
                "Your nodes must be a list of lists where each sub list has a length of 2 with a latitude [-90,90] and longitude [-180,180] value"
            )

    def _get_node_addition_type(self, node_addition_type):
        if node_addition_type in ("kdclosest", "kdquadrant"):
            current = node_addition_type.removeprefix("kd")
            warn_deprecated(
                f"The node addition type '{node_addition_type}'",
                stacklevel=4,
                instead=f"Use '{current}', which gives the same result.",
            )
            return current
        if node_addition_type not in ["closest", "quadrant", "all"]:
            raise ValueError(
                "node_addition_type must be one of 'kdclosest', 'kdquadrant', 'closest', 'quadrant', or 'all'"
            )
        return node_addition_type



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


class LazyGeoGraph(GeoGraph):
    """
    A lazy-loading proxy for GeoGraph that delays loading/fetching the graph
    until its first attribute access or method invocation.
    """

    def __init__(self, loader_fn) -> None:
        object.__setattr__(self, "_loader_fn", loader_fn)
        object.__setattr__(self, "_initialized", False)

    def _load(self) -> "GeoGraph":
        if not object.__getattribute__(self, "_initialized"):
            loader_fn = object.__getattribute__(self, "_loader_fn")
            real_geo = loader_fn()
            object.__setattr__(self, "_initialized", True)
            object.__getattribute__(self, "__dict__").update(real_geo.__dict__)
        return self

    def load(self) -> "GeoGraph":
        """Explicitly load the underlying GeoGraph if not already loaded."""
        return self._load()

    def __getattribute__(self, name: str):
        if name in (
            "_loader_fn",
            "_initialized",
            "_load",
            "load",
            "__class__",
        ):
            return object.__getattribute__(self, name)
        if not object.__getattribute__(self, "_initialized"):
            object.__getattribute__(self, "_load")()
        return object.__getattribute__(self, name)

    def __setattr__(self, name: str, value) -> None:
        if name in ("_loader_fn", "_initialized"):
            object.__setattr__(self, name, value)
        else:
            if not object.__getattribute__(self, "_initialized"):
                object.__getattribute__(self, "_load")()
            super().__setattr__(name, value)

    def __delattr__(self, name: str) -> None:
        if name in ("_loader_fn", "_initialized"):
            object.__delattr__(self, name)
        else:
            if not object.__getattribute__(self, "_initialized"):
                object.__getattribute__(self, "_load")()
            super().__delattr__(name)

    def __repr__(self) -> str:
        if not object.__getattribute__(self, "_initialized"):
            return f"<LazyGeoGraph (not loaded) at {hex(id(self))}>"
        return f"<LazyGeoGraph (loaded) at {hex(id(self))}>"

    def __dir__(self) -> list[str]:
        self._load()
        return super().__dir__()


# The methods of `GeoGraphIO` and `GeoGraphNetworks` annotate their result as "GeoGraph".
# Their modules cannot import the class at the top, so `typing.get_type_hints` finds it
# through this name.
geograph_io.GeoGraph = GeoGraph
geograph_networks.GeoGraph = GeoGraph
