"""Geographic graphs: a `Graph` whose nodes have a latitude and a longitude.

- `GeoGraphIO`, in `scgraph/geographs/geograph_io.py`, loads and saves networks (GeoJSON,
  graphjson, `.scgraph` files, OpenStreetMap, OSMnx).
- `GeoGraphArrays`, in `scgraph/geographs/geograph_arrays.py`, builds a geograph from the
  arrays of a network file, and gives these arrays back for a save.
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
  `scgraph/geographs/geograph_routing.py`, answer `get_route`, `get_weight_matrix`
  and `get_weight_matrices`, connect a
  point to nearby nodes, build the coordinates of a path, and give the haversine and
  cheap-ruler distances.
- `GeoGraph` joins these classes.
- `LazyGeoGraph` stands for a `GeoGraph` and loads it at its first use.

Users reach this module through `scgraph.GeoGraph`. `scgraph/network_distribution/built_in_geographs.py`
holds the seven networks of scgraph 3.6.0.
"""

from scgraph.network_model.edge_classes import EdgeClasses
from scgraph.snapping.node_snapping import (
    SnapIndexes,
    build_index_of_every_node,
)
from scgraph.geometry.coordinates import read_query_point
from scgraph.geometry.coordinates import (
    COORDINATE_DTYPES,
)
from scgraph.network_assembly import network_joining
from scgraph.network_assembly import network_selection
from scgraph.network_assembly.network_selection import (
    MIN_NODE_COUNT_OF_COMPONENT_OF_A_PART,
)
from scgraph.network_model.node_modes import (
    check_node_mode_ids,
    get_default_node_mode_table,
    list_node_mode_names,
)
from scgraph.network_model import array_views
from scgraph.geographs import geograph_io
from scgraph.geographs import geograph_networks
from scgraph.geographs.geograph_io import GeoGraphIO
from scgraph.geographs.geograph_arrays import GeoGraphArrays
from scgraph.geographs.geograph_modifiers import GeoGraphModifiers
from scgraph.geographs.geograph_edges import GeoGraphEdges
from scgraph.geographs.geograph_hierarchies import GeoGraphHierarchies
from scgraph.geographs.geograph_metrics import GeoGraphMetrics
from scgraph.geographs.geograph_reduction import GeoGraphReduction
from scgraph.geographs.geograph_networks import GeoGraphNetworks
from scgraph.geographs.travel_profile_network import TravelProfileNetwork
from scgraph.geographs.geograph_routing import (
    GeoGraphUtils,
    GeoGraphDistanceCalculations,
    GeoGraphRouting,
)
from array import array
from math import inf
from typing import TYPE_CHECKING, Literal
from collections.abc import Iterable, Mapping, Sequence
from scgraph.search.graph_backend import Graph
from scgraph.infrastructure.argument_checks import (
    check_has_one_row_for_each_node,
    check_is_not_string,
    check_node_latitudes,
)
from scgraph.infrastructure.build_lock import BuildLock
from scgraph.infrastructure.deprecations import warn_deprecated
from scgraph.infrastructure.read_only_values import (
    ReadOnlyList,
    build_read_only_table,
)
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
    GeoGraphArrays,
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
        nodes: Sequence[Sequence[float]],
        validate: bool = False,
        shapes: Sequence[Mapping[int, Sequence[Sequence[float]]]] | None = None,
        default_off_graph_circuity: float = 1,
        default_snap_circuity: float = 4,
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
        - In pure Python, a write into `graph_object.graph` changes the edges. `create_metric` and `save_as_scgraph` then raise a ValueError only when the geograph read its edges before the write, and the write changed their count. With the C++ extension, such a write changes a copy and has no effect
        - Read `graph_object.graph` and `graph`, and do not write into them. ARCHITECTURE.md (section 2, *How a Graph Is Stored in Memory*) says what a write does with the C++ extension and in pure Python
        - The attribute `default_metric` is the name of the metric that a call uses when it gets no `metric`. `get_route`, `get_weight_matrix`, `get_weight_matrices`, `get_path_weight` and `get_graph_object` use it
        - `default_metric` is 'length', until a loader or the caller sets it to another name in `metrics`
        - A call fails with a ValueError while `default_metric` names a metric that the geograph does not have. This happens, for example, after an edit removes a raw metric
        - The attribute `default_travel_profile` is the name of the travel profile that a query uses when neither its call nor its metric has one (`get_route`, `get_weight_matrix`, `get_path_weight`, `get_graph_object`, `get_closest_node_id`, `create_contraction_hierarchy` and `create_tnr_hierarchy`). `get_edges` and `get_path_edges` do not use it. After the load of a network, it is 'car' when the network has this travel profile. Otherwise it is the only travel profile of the network, or None. Set it to another name in `travel_profiles` to change the default
        - A raw metric has weights and no definition, such as a metric loaded from a file or from OSMnx

        Required Arguments:

        - `graph`
            - Type: list of dictionaries
            - See: https://connor-makowski.github.io/scgraph/scgraph/graph.html#Graph
            - Note: The pure-Python build may keep and modify this list, in place of a copy. The C++ build copies it. Do not modify the list after the call
        - `nodes`
            - Type: list of points. A point is a pair of ints or floats
            - What: The latitude then the longitude of each node, in degrees. A latitude is from -90 to 90
            - Note: The length of the nodes list must be the same as that of the graph list
            - Note: The geograph keeps a read-only list of its own, where each point is a tuple. To move a node, create a geograph with other points
            - Example:
            ```
                [
                    # London (index 0)
                    (51.5074, 0.1278),
                    # Paris (index 1)
                    (48.8566, 2.3522),
                    # Berlin (index 2)
                    (52.5200, 13.4050),
                    # Rome (index 3)
                    (41.9028, 12.4964),
                    # Madrid (index 4)
                    (40.4168, 3.7038),
                    # Lisbon (index 5)
                    (38.7223, 9.1393)
                ]
            ```

        Optional Arguments:

        - `validate`
            - Type: bool
            - What: Whether to validate the graph upon initialization
            - Default: False
        - `shapes`
            - Type: list of dicts of lists of points
            - What: One dict per node, {destination: [(latitude, longitude), ...]}: the coordinates of each edge's shape, between its two nodes (not repeated), from origin to destination
            - Note: Allows for more detailed path plotting along edges without needing to increase the number of nodes in the graph
            - Note: The attribute `intermediate_nodes` gives the same shapes, where each point is a tuple
            - Default: None
        - `external_node_ids`
            - Type: list of ints | None
            - What: The external id of each node. The external id of a node is its id outside this network, in its data source or in a file of release 3.6.0
            - Note: The attribute `external_node_ids` gives this list back
            - Note: Node ids in paths and graph methods stay positions; `[geograph.external_node_ids[p] for p in path]` translates a path
            - Note: Nodes added later (`add_coord_node`) get negative ids, below all the others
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
            - What: The classes of the edges, each a dict with its `name` (str) and the `edge_mode` of its edges: their kind of transport, `road`, `rail`, `sea` or `air`; read back as `class_table`. The attribute `classes` is the list of their names
            - Note: At most 255 classes; more raise a ValueError
            - Example: `[{"name": "motorway", "edge_mode": "road"}, {"name": "suez", "edge_mode": "sea"}]`
            - Default: None (a geograph without classes)
        - `edge_classes`
            - Type: list of dicts | None
            - What: One dict per node, {destination: name of a class}: the class of each edge, as a name of `class_table`; `get_edges` reads it back as `edge_class`
            - Note: An edge that is not in its dict has no class
            - Note: A name that is not in `class_table`, a destination that is no edge of `graph`, a list that has not one dict per node, or `edge_classes` without `class_table` raises a ValueError
            - Example: `[{1: "motorway"}, {0: "motorway", 2: "suez"}, {1: "suez"}]`
            - Default: None (no edge has a class)
        - `default_off_graph_circuity`
            - Type: float | int
            - What: The physical distance multiplier applied to final off-graph access legs (origin -> entrance node and exit node -> destination) after the route is solved
            - Note: A circuity is a factor that multiplies the straight-line distance of an off-graph leg. It is a finite number of 0 or more: a query checks it
            - Purpose: Accounts for the real-world winding of local roads or converts spatial distances to different graph units (e.g. time)
                - EG: For distance routing, 1.0 represents straight-line (great-circle) access distance, while 1.2 models average local street circuity
                - EG: For travel time in seconds with an assumed off-graph speed of 30 km/h, set circuity to 3600 / 30 = 120
                - EG: Set to 0 if off-graph travel should not contribute to the reported route length/time
            - Default: 1
        - `default_snap_circuity`
            - Type: float | int
            - What: The value of `snap_circuity` in a query that does not give it (see `get_route`). It is a finite number above 0: a query checks it
            - Notes:
                - Before the search, scgraph connects each point to one or more nearby nodes, with a straight leg: this step is snapping
                - `snap_circuity` is the factor that multiplies each straight leg of snapping, in the search only. A high factor makes the route enter the network near the point
                - EG: With 4, a straight leg of 10 km weighs 40 km in the search. In a sea network, the route then enters the sea lanes near the point, not at a far node
                - The factor changes only the choice of the nodes, when a point has several candidate nodes (`origin_snap_type` or `destination_snap_type` is 'quadrant' or 'all'). The reported length of an off-graph leg uses `default_off_graph_circuity`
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
        # A route gives the points of `nodes` and of `shapes` without a copy, so a
        # point is a tuple. A view of a network file gives tuples too.
        # The points of a file are not copied, but an added node of another geograph
        # with the same points is not a node of this one.
        if isinstance(nodes, array_views.NodePoints):
            nodes = array_views.NodePoints(nodes.points())
        else:
            nodes = array_views.GivenNodePoints(map(tuple, nodes))
            check_node_latitudes(nodes)
        if shapes is not None and not isinstance(
            shapes, array_views.EdgeShapes
        ):
            shapes = [
                {
                    destination_id: list(map(tuple, shape))
                    for destination_id, shape in row.items()
                }
                for row in shapes
            ]
        self._nodes = nodes
        if isinstance(self.graph_object, Graph):
            check_has_one_row_for_each_node(self.graph_object.graph, nodes)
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
        # What the searches of each travel profile read, by travel profile id. The
        # id None is for the searches on every edge
        # (`scgraph/geographs/travel_profile_network.py`).
        self._travel_profile_networks = {None: TravelProfileNetwork(None)}
        # Two threads can send the first query at the same time. One of them builds
        # the reduction and the graph of the metric, and the other waits.
        self._build_lock = BuildLock()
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
        # The class id, the travel profile access and the speed limit of each of these
        # edges, by the name of the array. An edit changes the ids of the edges, so it
        # empties this dict. The next read computes an array again from `_edge_classes`,
        # which finds an edge by its two nodes (`_read_values_of_edges`).
        self._values_of_edges = {}
        # The arrays of the loaded edges that the geograph passes on, by name, or
        # None (`_set_edge_arrays`)
        self._arrays_of_loaded_edges = None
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
        # The travel profiles of the network
        # (`scgraph/network_model/travel_profile_access.py`). Only a network file
        # gives them, so `_from_network_arrays` sets them.
        self.travel_profile_table = ReadOnlyList()
        # The name of the travel profile that a call without `travel_profile` uses
        self.default_travel_profile = None
        self.node_mode_table = build_read_only_table(
            node_mode_table or get_default_node_mode_table()
        )
        self.node_mode_ids = array(
            "B", bytes(len(nodes) if node_mode_ids is None else node_mode_ids)
        )
        if node_mode_ids is not None:
            check_node_mode_ids(
                self.node_mode_ids, len(nodes), self.node_mode_table
            )
        self.intermediate_nodes = shapes
        self.default_off_graph_circuity = default_off_graph_circuity
        self.default_snap_circuity = default_snap_circuity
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

    @property
    def nodes(self) -> Sequence[tuple[float, float]]:
        """
        The point of each node, as a tuple `(latitude, longitude)`, in a read-only list.
        `nodes[i]` is the point of the node `i`. `add_coord_node` adds a node, and
        `remove_node` removes the last one.
        """
        return self._nodes

    @property
    def node_modes(self) -> list[str | None]:
        """
        The name of each node mode, in the order of `node_mode_table`. A geograph
        without named node modes gives `[None]`. A node mode id is a position in
        this list.
        """
        return ReadOnlyList(list_node_mode_names(self.node_mode_table))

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
        - `bbox`: A bounding box `(south, west, north, east)` in degrees: only the nodes with `south <= latitude <= north` and `west <= longitude <= east` are returned; a bbox with its west larger than its east crosses longitude 180 (RFC 7946, section 5.2), so `(-20, 177, -16, -178)` holds Fiji; a bbox with its south above its north, or with a longitude outside -180 to 180, raises a ValueError; an infinite value sets no limit on its side. A network file stores its points with a precision of 1e-7 degree (about 1 cm). On a geograph loaded from such a file, the sides of the bbox are rounded to this precision too, so that a node on a side of the bbox is returned

        Returns:

        - A list with one dictionary for each node, in the order of the node ids: `{"node_id", "latitude", "longitude", "node_mode"}`. `node_mode` is the name of the node mode of the node (None on a geograph without named node modes)
        """
        node_mode_names = list_node_mode_names(
            self.node_mode_table,
            () if node_mode is None else [node_mode],
            "node_mode",
        )
        is_node_mode_wanted = [
            node_mode in (None, name) for name in node_mode_names
        ]
        if bbox is not None:
            network_selection.check_bbox(bbox)
        if bbox is not None and self._has_nodes_in_order_of_network_file():
            node_ids = network_selection.find_nodes_inside_bbox(
                self._read_node_points(),
                bytes(self.node_mode_ids),
                is_node_mode_wanted,
                bbox,
            )
            nodes = ((node_id, self.nodes[node_id]) for node_id in node_ids)
        else:
            nodes = (
                (node_id, point)
                for node_id, point in enumerate(self.nodes)
                if is_node_mode_wanted[self.node_mode_ids[node_id]]
                and (
                    bbox is None
                    or network_selection.is_inside_bbox(
                        point[0], point[1], bbox
                    )
                )
            )
        return [
            {
                "node_id": node_id,
                "latitude": point[0],
                "longitude": point[1],
                "node_mode": node_mode_names[self.node_mode_ids[node_id]],
            }
            for node_id, point in nodes
        ]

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
        travel_profiles: list[str] | None = None,
    ) -> "GeoGraph":
        """
        Function:

        - Return a new geograph of a part of this geograph: some node modes, some classes, the nodes inside a bounding box, and the strongly connected components of a minimum size
        - The geograph that the method is called on does not change. Each route of the part is a route of this geograph, with the same length
        - The part keeps every metric, with two exceptions. It leaves out a metric for a travel profile that it does not have. For example, a part with the travel profile `car` only leaves out the hours of a truck (`travel_profile` of `create_metric`). A part without roads, such as the sea lanes, has no travel profiles: it leaves out a metric with one weight for each travel profile, and keeps every other metric. The part keeps the classes, the elevations and the shapes of its edges, and the sources of its node modes. Its `metadata` records the arguments of the call in `selection`. When this geograph was opened from a file, `selection` also gives `parent_file_name`, the name of that file. `scgraph.network_assembly.network_selection` gives the steps
        - The part is not the network file of this geograph: its `scgraph_file` is None
        - With `classes` or `travel_profiles`, a kept road can lose the streets that cross it. Each junction stays a node of the part, because each node of the part is a node of this geograph. `scgraph.pipelines.derived_networks.derive_network_file` writes a smaller file, without most of these junctions
        - The part has the `default_travel_profile` and the `default_metric` of this geograph, when it has this travel profile and this metric
        - In `external_node_ids`, a node of the part has its node id in this geograph. If this geograph has external node ids of its own, the node keeps those ids instead
        - `select` decides which nodes and edges the memory holds. A metric decides which edges a route may take. `select(classes=...)` keeps the edges of these classes, and the paths that join the hubs and the ferries to them. To route on some classes only, create a metric that closes the other classes, for example `create_metric("main_rail", weight_per_km=1, class_weight_per_km={"rail_branch": None})`
        - Example: `GeoGraph.load_geograph("europe").select(bbox=(36.0, -9.5, 43.8, 3.3), node_modes_cut_by_bbox=["road", "rail", "rail_terminal"])` keeps the roads and the railways of the Iberian Peninsula, with every sea lane, port and airport of the world

        Optional Arguments:

        - `node_modes`
            - Type: list[str] | None
            - What: The names of the node modes to keep (see `node_modes`). After a selection, the attribute `node_modes` of the part lists these node modes only
            - Default: None (every node mode)
        - `classes`
            - Type: Iterable[str] | None
            - What: The names of the classes of the edges to keep (see `class_table`). An edge of another class, or without a class, is dropped, with one exception
            - Exception: A port, an airport, a rail terminal or a ferry often joins a small road. When its own class is kept, the part also keeps a path from it to the kept roads and a path back, on roads of any class. For a port or an airport, its own class is `road_connector`. `scgraph.network_assembly.paths_to_hubs_and_ferries` gives the rule. A `UserWarning` tells that the kept roads are too far from many of these places to find every path
            - Example: `select(classes=["primary", "road_connector"])` keeps the primary roads, and a secondary road that joins a port to them. `road_connector` is the class of the edge between a port, or an airport, and a road. Without it, no route can go from a road to a port, and `select` gives a `UserWarning`
            - Note: The sea lanes, the flights and the railways have classes too. Start from all the classes, and leave out the roads that you do not want: `select(classes=[name for name in network.classes if name not in ("secondary", "secondary_link")])`
            - Default: None (every edge)
        - `bbox`
            - Type: Sequence[float] | None
            - What: A bounding box `(south, west, north, east)` in degrees, as in `get_nodes`: a west larger than the east crosses longitude 180. For the node modes of `node_modes_cut_by_bbox`, the part keeps only the nodes that are inside the box
            - Note: Add a margin to your area. Without it, a port near the border of the box can lose its road, when this road is outside the box. The edge from a port to its road is at most 20 km long, in a straight line. So a good margin is 20 km, which is 0.18 degrees of latitude. In longitude, it is 0.27 degrees at latitude 48, such as in Paris, and less near the equator
            - Default: None (no node is cut)
        - `node_modes_cut_by_bbox`
            - Type: list[str] | None
            - What: The names of the node modes that the bbox cuts. The nodes of the other node modes all stay, so a route can leave the bbox by sea or by air
            - Default: None (the bbox cuts every node mode)
        - `min_node_count_of_component`
            - Type: int | None
            - What: The smallest number of nodes of a kept strongly connected component, a part where every node can reach every other node. None keeps the largest component only, and 0 keeps every node and every edge, as in the loaders of a source
            - Default: 10. A bbox leaves small fragments of roads at its border. With the default of 10, `select` drops each component of fewer than 10 nodes, so it drops these fragments. The roads of an island are a separate component of more than 10 nodes, so `select` keeps them
        - `travel_profiles`
            - Type: list[str] | None
            - What: The names of the travel profiles to keep (see `travel_profiles`). An edge that none of them may take is dropped. The part lists these travel profiles only, in the order of `travel_profile_table`
            - Example: `select(travel_profiles=["foot"])` keeps the edges that a person on foot may take
            - Default: None (every travel profile)

        Returns:

        - A new `GeoGraph` with the default reduction, built at its first query (see `create_reduction`)

        Raises:

        - `TypeError` if `node_modes`, `classes`, `node_modes_cut_by_bbox` or `travel_profiles` is a string (give a list of names)
        - `ValueError` if a name is not a node mode, a class or a travel profile of this geograph, or `travel_profiles` is empty
        - `ValueError` if the south of the bbox is above its north, or if its west or its east is outside -180 to 180. An infinite value is accepted, and sets no limit on its side
        - `ValueError` if `node_modes_cut_by_bbox` is given without `bbox`
        - `ValueError` if the part holds no node
        """
        arrays, metadata = network_selection.select_part(
            *self._get_network_arrays(),
            node_modes=node_modes,
            classes=classes,
            bbox=bbox,
            node_modes_cut_by_bbox=node_modes_cut_by_bbox,
            min_node_count_of_component=min_node_count_of_component,
            travel_profiles=travel_profiles,
            # The name of the file that the geograph was opened from stays true after
            # an edit, so a part records this name and not the digest of the file
            parent_file=self.scgraph_file,
        )
        part = GeoGraph._from_network_arrays(arrays, metadata)
        if self.default_travel_profile in part.travel_profiles:
            part.default_travel_profile = self.default_travel_profile
        if self.default_metric in part.metrics:
            part.default_metric = self.default_metric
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
        - A hub is a node of the node mode `port`, `airport` or `rail_terminal`. A connector joins a hub to a road or rail node of another geograph. The road node is within 20 km of the hub, and the rail node within 10 km. The connector goes to the node closest to the hub, among the nodes of the largest strongly connected component. Each travel profile has its own node, on the roads open to it: a hub next to a motorway gets a second connector, for the bikes. The length of a connector is the straight line times 1.2, in each direction. `scgraph.network_assembly.network_joining` gives the rules
        - A join adds edges at the hubs and at the connection points only. Two geographs of neighbouring regions are not joined at their border: build them together with `build_geograph`
        - The geographs that the call joins do not change. During the call, the memory holds these geographs and one copy of their network arrays. While the call orders the nodes, it holds a second copy
        - Limit: a connector is a straight line, which may cross a strait. The multimodal pipelines also check the water that the line of a connector crosses
        - Example: `GeoGraph.join([paris, boston, GeoGraph.load_geograph("world_multimodal").select(node_modes=["sea", "port", "airport"])])` joins the roads of `paris` and `boston` to the sea lanes, the ports and the airports of the world. A port or an airport gets a connector to a road node that is at most 20 km from it

        | Data | What the joined geograph holds |
        |---|---|
        | Nodes | The nodes of every geograph, by node mode, then along the Hilbert curve, as in a network file. The node ids change |
        | External ids | Kept, except where two geographs give one id to two nodes of a node mode name: one of them then gets a new id below zero (`network_joining`, *External ids*) |
        | Node modes | The rows of every geograph, joined by name. A row has `has_turn_restrictions` when one of its rows has it, and cites the sources of all of them |
        | Classes | The rows of every geograph, joined by name, then `road_connector` and `rail_connector` if a connector needs them |
        | Travel profiles | The rows of every geograph, joined by name. Each edge keeps the travel profiles that may take it. A connector of a hub is open to the travel profiles that it serves. Every travel profile may take a connector of a connection point, and each edge of a geograph without travel profiles |
        | Shapes, elevations | Kept. The edges of a geograph without shapes have no shape points. The elevations are kept when every geograph has them, else dropped with a warning. A connector climbs from the elevation of one end to the other |
        | Metrics | `length`, and each metric by travel profile (see `create_metric`) that has the same definition, units and description in every geograph, and a weight for the connectors. A connector to a node of the node mode `road` or `rail` has the edge mode `road` or `rail`. Another connector of `connection_points` has no class: its weight has the key None in `weight_per_km`. The other metrics are dropped with a warning: create them on the joined geograph |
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
            - What: `[latitude, longitude]` points. Each point becomes a node without a node mode name, joined to the closest node of each geograph. This node can be on a road closed to a travel profile, such as a motorway: give a point next to a road open to all of them. A connector to a road or rail node has the class `road_connector` or `rail_connector`, and no class otherwise. Only with two geographs
            - Default: None (no point)

        Returns:

        - A new `GeoGraph` with the default reduction, built at its first query (see `create_reduction`). A warning says when the join adds no connector. Another warning gives the position of each geograph whose node modes all lack a name, such as `geographs[1]`: without a connection point, such a geograph gets no connector. The argument `node_mode` of the loaders gives the name

        Raises:

        - `TypeError` if `hub_node_modes` is a string (give a list of names)
        - `ValueError` if `geographs` holds fewer than two geographs
        - `ValueError` if a name of `hub_node_modes` is not a node mode of hubs
        - `ValueError` if `connection_points` is given with more than two geographs
        - `TypeError` if a point of `connection_points` is not a tuple, a list or a dictionary
        - `ValueError` if a point of `connection_points` is outside the globe
        - `ValueError` if the geographs have different `geograph_units`
        - `ValueError` if the joined geograph has more than 256 node modes, more than 255 classes or more than 8 travel profiles
        - `ValueError` if a class name has two edge modes
        """
        arrays, metadata = network_joining.join_network_arrays(
            [geograph._get_network_arrays() for geograph in geographs],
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
        `closest_idx_per_quadrant(point)`), built at the first read, and again after nodes
        were added or removed. A query reads the index of the nodes that its points may snap
        to, which `prepare(["snap_index"])` builds.
        Its points are the nodes, so the position of a point that it returns is the id of the node.

        - Nodes too scattered for the index (a graph built from a list, or many nodes added
          to a network file) are indexed in Hilbert order, sorted in Python at each build:
          an exact tie between two places then goes to the node earlier on the curve
        """
        if self._index_of_every_node is None:
            self._index_of_every_node = build_index_of_every_node(self.nodes)
        return self._index_of_every_node

    @snap_index.setter
    def snap_index(
        self,
        snap_index: "OrderedSnapIndex | NodeIdSnapIndex | GeoKDTree | None",
    ) -> None:
        # Set to None by add_coord_node and remove_node. A new `SnapIndexes` has no
        # index of a node mode: they are rebuilt with the index.
        self._index_of_every_node = snap_index
        for network in self._travel_profile_networks.values():
            network.snap_indexes = SnapIndexes(network.travel_profile_id)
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

    def get_closest_node_id(
        self,
        point: dict[str, float] | Sequence[float],
        node_modes: list[str] | None = None,
        travel_profile: str | None = None,
    ) -> int:
        """
        Function:

        - Return the id of the node closest to a point, among the nodes of some node modes
        - `node_modes` has the default of `snap_to_node_modes` of `get_route`, not the default of `select(node_modes=None)`, which means every node
        - The closest node is the node at the smallest great-circle distance from the point
        - Of several nodes at the same point, the call returns the lowest id. At a junction with turn restrictions, several nodes share one point: the call then returns the first node of the junction, which is the right start for a search
        - Of several nodes at the same distance at other points, the call returns the lowest id when the nodes are in Hilbert order, as in a network file. Otherwise it returns the first of them along the Hilbert curve
        - `get_route` snaps a point to this node by default, with the same node modes and the same travel profile
        - Use it to read the data of the node near a place, such as its elevation with `get_node_elevations([node_id])`. Use it also to search the graph of `get_graph_object(travel_profile=...)` from this node, with the same travel profile
        - `snap_index.closest_idx` answers among every node, without the rule of the node modes: it can give a sea node for a point in a town
        - Example: a geograph has the road nodes 0 at `[0, 0]` and 1 at `[0, 1]`, and the rail nodes 2 at `[0, 0.4]` and 3 at `[0, 3]`. The point `{"latitude": 0, "longitude": 0.45}` is 50.0 km from the node 0 and 5.6 km from the node 2:
            - `geograph.get_closest_node_id(point)` gives 0, the closest road node
            - `geograph.get_closest_node_id(point, node_modes=["rail"])` gives 2

        Required Arguments:

        - `point`
            - Type: tuple | list | dict, of int | float
            - What: A point: a pair `(latitude, longitude)`, or a dictionary with the keys 'latitude' and 'longitude'. The latitude is from -90 to 90 degrees, and the longitude from -180 to 180 degrees

        Optional Arguments:

        - `node_modes`
            - Type: list of str | None
            - What: The names of the node modes (see `node_modes`) that the node may have, as `snap_to_node_modes` of `get_route`
            - Default: None. With road nodes, the road nodes and the nodes that `add_coord_node` added without `node_mode`. Without road nodes, every node
        - `travel_profile`
            - Type: str | None
            - What: The name of a travel profile of `travel_profiles`, as in `get_route`. On a geograph of two travel profiles or more, the node has an edge that leaves it and is open to the travel profile, as the node where a query of this travel profile starts
            - Default: None (the travel profile of the `default_metric`, else the `default_travel_profile` of the geograph)

        Returns:

        - The id of the node. `nodes[node_id]` is its point. The id is valid in `nodes` and in `get_graph_object(travel_profile=...)`, also when the geograph is reduced or lazy

        Raises:

        - `TypeError` if `point` is not a tuple, a list or a dictionary
        - `ValueError` if `point` does not hold two values, or has no 'latitude' or no 'longitude' key
        - `TypeError` if the latitude or the longitude of `point` is not a number
        - `ValueError` if the latitude of `point` is not from -90 to 90
        - `ValueError` if the longitude of `point` is not from -180 to 180
        - `TypeError` if `node_modes` is a string (give a list of names)
        - `ValueError` if a name of `node_modes` is not a node mode of this geograph
        - `ValueError` if no node has a node mode of `node_modes`, as for an empty list
        - `ValueError` if the geograph has no node
        - `ValueError` if `travel_profile` breaks a rule of `get_route`, or no node of `node_modes` has an edge that leaves it and is open to the travel profile
        """
        coordinates = read_query_point(point, "point")
        travel_profile_id = self._find_travel_profile_id_of_query(
            travel_profile
        )
        if travel_profile_id is not None:
            # An edit may open a node to the travel profile. Without one, the index
            # reads the nodes only.
            self._sync_graph_edits()
        snap_index = self._get_or_create_travel_profile_network(
            travel_profile_id
        ).snap_indexes.get_index(self, node_modes, "node_modes")
        return snap_index.closest_idx(coordinates)

    def prepare(
        self,
        targets: Iterable[str] | None = None,
        *,
        travel_profiles: Iterable[str] | None = None,
    ) -> None:
        """
        Function:

        - Build configured derived structures that are not yet built.
        - Builds only structures configured on this geograph and not yet up to date; already built structures stay unchanged.
        - Respects dependencies automatically: `"reduction"` prepares `"metrics"` first, and `"hierarchy"` prepares `"metrics"` and `"reduction"` first.
        - `"snap_index"` builds the snapping index that a query without `snap_to_node_modes` reads.
        - On a geograph of two travel profiles or more, each target prepares the travel profiles of `travel_profiles`.

        Optional Arguments:

        - `targets`:
            - Type: Iterable[str] | None
            - What: Names of the structures to prepare, from `{"metrics", "reduction", "hierarchy", "snap_index"}`. None prepares all configured structures
            - Default: None
        - `travel_profiles`:
            - Type: Iterable[str] | None
            - What: The names of the travel profiles to prepare. Each one takes its own memory. None prepares each travel profile that a query takes when its call names none: the travel profile of each metric that has one, and the `default_travel_profile`
            - Default: None
            - Example: `geograph.prepare(travel_profiles=["car", "foot"])` makes the first query by car and the first query on foot as fast as the next ones

        Returns:

        - None

        Raises:

        - `TypeError`: `targets` is a string, bytes, not iterable, or contains a non-string item, or `travel_profiles` is a string
        - `ValueError`: `targets` contains an unknown target name, a travel profile breaks a rule of `get_route`, or a metric definition or hierarchy fails to build
        """
        selected = read_target_names(targets, GEOGRAPH_PREPARE_TARGETS)
        if not selected:
            return
        check_is_not_string(travel_profiles, "travel_profiles")
        travel_profile_ids = dict.fromkeys(
            [
                self._find_travel_profile_id_of_query(None, m)
                for m in self.metrics
            ]
            if travel_profiles is None
            else map(self._find_travel_profile_id_of_query, travel_profiles)
        )
        if selected & {"metrics", "reduction", "hierarchy"}:
            for travel_profile_id in travel_profile_ids:
                self._read_metrics_for_travel_profile(travel_profile_id)
        if selected & {"reduction", "hierarchy"}:
            for travel_profile_id in travel_profile_ids:
                if self._read_reduction(travel_profile_id) is not None:
                    for metric in self._read_metrics_for_travel_profile(
                        travel_profile_id
                    ):
                        self._get_graph_object(metric, travel_profile_id)
        if "hierarchy" in selected:
            self._prepare_hierarchies(travel_profile_ids)
        if "snap_index" in selected and len(self.nodes):
            for travel_profile_id in travel_profile_ids:
                # The first answer builds the index that a query reads
                self._get_or_create_travel_profile_network(
                    travel_profile_id
                ).snap_indexes.get_index(self, None).closest_idx(self.nodes[0])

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
            # Drop the arrays of the edges while preserving `_elevations` and
            # `_arrays_of_loaded_edges`.
            self._edge_arrays = None
            self._values_of_edges = {}
        if "metrics" in selected:
            self._drop_metrics_for_travel_profiles(self.metrics)
            for metric_record in self._metrics.values():
                metric_record.min_weight_per_length_unit = None
                if metric_record.definition is not None:
                    metric_record.weights = None
        if selected & {"metrics", "reduction"}:
            self._drop_reductions()
            if targets is not None:
                self.graph_object.reset_cache(["reduction"])
        else:
            graph_targets = selected & {"hierarchy", "shortest_path_trees"}
            if graph_targets:
                self.graph_object.reset_cache(graph_targets)
                for metric in self.metrics:
                    for graph in self._list_graphs_of_metric(metric):
                        if graph is not self.graph_object:
                            graph.reset_cache(graph_targets)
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
        if not (all([isinstance(i, (list, tuple)) for i in self.nodes])):
            raise ValueError(
                "Your nodes must be a list of points, each as (latitude, longitude)"
            )
        if not (all([len(i) == 2 for i in self.nodes])):
            raise ValueError(
                "Your nodes must be a list of points where each point has a length of 2"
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
                "Your nodes must be a list of points where each point has a numeric latitude and longitude value"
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
                "Your nodes must be a list of points where each point has a length of 2 with a latitude [-90,90] and longitude [-180,180] value"
            )

    def _get_off_graph_circuity(
        self, off_graph_circuity: float | None
    ) -> float:
        # The value of a query, or the default of the geograph, after its check
        if off_graph_circuity is None:
            off_graph_circuity = self.default_off_graph_circuity
        if not 0 <= off_graph_circuity < inf:
            raise ValueError(
                "off_graph_circuity must be a finite number of 0 or more, not "
                f"{off_graph_circuity!r}"
            )
        return off_graph_circuity

    def _get_snap_type(self, snap_type, argument_name="snap_type"):
        if snap_type in ("kdclosest", "kdquadrant"):
            current = snap_type.removeprefix("kd")
            warn_deprecated(
                f"The snap type '{snap_type}'",
                stacklevel=4,
                instead=f"Use '{current}', which gives the same result.",
            )
            return current
        if snap_type not in ["closest", "quadrant", "all"]:
            raise ValueError(
                f"{argument_name} must be one of 'kdclosest', 'kdquadrant', 'closest', 'quadrant', or 'all'"
            )
        return snap_type

    # Release 3.6.0 named `default_snap_circuity` `default_node_addition_circuity`.
    # A write of the old name would add an attribute that no query reads, so a read
    # and a write both raise.
    def _raise_renamed_snap_circuity(self, value: object = None):
        raise AttributeError(
            "GeoGraph has no attribute 'default_node_addition_circuity': release "
            "4.0 renamed it 'default_snap_circuity' (MIGRATING.md)"
        )

    default_node_addition_circuity = property(
        _raise_renamed_snap_circuity, _raise_renamed_snap_circuity
    )


class LazyGeoGraph(GeoGraph):
    """
    A lazy-loading proxy for GeoGraph that delays loading/fetching the graph
    until its first attribute access or method invocation.
    """

    def __init__(self, loader_fn) -> None:
        object.__setattr__(self, "_loader_fn", loader_fn)
        object.__setattr__(self, "_initialized", False)
        object.__setattr__(self, "_load_lock", BuildLock())

    def _load(self) -> "GeoGraph":
        with object.__getattribute__(self, "_load_lock"):
            if not object.__getattribute__(self, "_initialized"):
                loader_fn = object.__getattribute__(self, "_loader_fn")
                real_geo = loader_fn()
                object.__getattribute__(self, "__dict__").update(
                    real_geo.__dict__
                )
                # Another thread reads the attributes without the lock as soon as
                # this flag is True, so the flag comes last.
                object.__setattr__(self, "_initialized", True)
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
