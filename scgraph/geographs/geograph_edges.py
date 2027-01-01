"""The edges of a `GeoGraph`, each with its class.

This module is internal. `GeoGraphEdges` is the mixin of `GeoGraph` that holds the edge classes,
reads the arrays of the edges, and lists the edges of the network or of a path.
"""

import operator
from array import array
from collections.abc import Iterable, Iterator

from scgraph.geographs.travel_profile_network import TravelProfileNetwork
from scgraph.infrastructure.read_only_values import ReadOnlyList
from scgraph.network_model.edge_classes import NO_CLASS_ID
from scgraph.network_model.travel_profile_access import flag_edges_open_to

try:
    from scgraph.cpp import find_edge_ids_of_path
except ImportError:
    from scgraph.network_model.edge_ids_of_path import find_edge_ids_of_path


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
        return ReadOnlyList(row["name"] for row in self.class_table)

    @property
    def travel_profiles(self) -> list[str]:
        """
        The name of each travel profile of the network, in the order of
        `travel_profile_table`. The list is empty for a geograph without travel
        profiles.
        """
        return ReadOnlyList(row["name"] for row in self.travel_profile_table)

    def _find_travel_profile_id_of_query(
        self, travel_profile: str | None, *metrics: str | None
    ) -> int | None:
        # The id of the travel profile whose closed edges a search skips. None
        # when every edge is open to the query: the geograph has fewer than two
        # travel profiles.
        #
        # The travel profile is the first of these that exists:
        # 1. `travel_profile`, the name that the caller gave;
        # 2. the travel profile of a metric of the query. A metric with the hours of a
        #    truck gives "truck". `metrics` names the metrics that the query reads: one
        #    for a route, several for a Pareto front. The name None, or no name, stands
        #    for `default_metric`;
        # 3. `default_travel_profile`.
        #
        # Two different names are an error: the hours of a truck do not hold on the
        # route of a car.
        travel_profiles = self.travel_profiles
        if travel_profile is None and not metrics:
            metrics = (None,)
        for metric in metrics if travel_profiles else ():
            record = self._metrics.get(metric or self.default_metric)
            if record is None or record.travel_profile is None:
                continue
            if travel_profile not in (None, record.travel_profile):
                raise ValueError(
                    f"The metric {record.name!r} is for the travel profile "
                    f"{record.travel_profile!r}, not for {travel_profile!r}"
                )
            travel_profile = record.travel_profile
        name = (
            self.default_travel_profile
            if travel_profile is None
            else travel_profile
        )
        if name in travel_profiles:
            return travel_profiles.index(name) if travel_profiles[1:] else None
        if name is None and not travel_profiles[1:]:
            return None
        if not travel_profiles:
            raise ValueError(
                "This geograph has no travel profiles: travel_profile and "
                f"default_travel_profile must be None, got {name!r}"
            )
        raise ValueError(
            (
                "This geograph has no default travel profile"
                if name is None
                else f"Unknown travel profile {name!r}"
            )
            + f": the travel profiles of this geograph are {travel_profiles}. "
            f"Name one in the call, such as travel_profile={travel_profiles[0]!r}. Or "
            "set the default_travel_profile of a GeoGraph"
        )

    def _find_travel_profile_id(self, travel_profile: str | None) -> int | None:
        # The id of a named travel profile, for `get_edges` and
        # `get_path_edges`. Unlike `_find_travel_profile_id_of_query`, None
        # keeps every travel profile instead of taking `default_travel_profile`.
        if travel_profile is None:
            return None
        travel_profiles = self.travel_profiles
        if travel_profile in travel_profiles:
            return (
                travel_profiles.index(travel_profile)
                if travel_profiles[1:]
                else None
            )
        if not travel_profiles:
            raise ValueError(
                "This geograph has no travel profiles: travel_profile must "
                f"be None, got {travel_profile!r}"
            )
        raise ValueError(
            f"Unknown travel profile {travel_profile!r}: the travel profiles "
            f"of this geograph are {travel_profiles}"
        )

    def _get_or_create_travel_profile_network(
        self, travel_profile_id: int | None
    ) -> TravelProfileNetwork:
        # What the searches of a travel profile read. The object of a new travel
        # profile is empty: each method that reads it builds what is missing.
        network = self._travel_profile_networks.get(travel_profile_id)
        if network is None:
            network = self._travel_profile_networks[travel_profile_id] = (
                TravelProfileNetwork(travel_profile_id)
            )
        return network

    def _read_edge_is_open_to_travel_profile(
        self, travel_profile_id: int
    ) -> bytes:
        # One byte for each edge, by edge id: 1 when the travel profile may take
        # the edge, 0 otherwise
        return flag_edges_open_to(
            travel_profile_id,
            self._read_values_of_edges("edge_travel_profile_access"),
        )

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
            # `_arrays_of_loaded_edges`, which `reset_cache()` preserves and
            # `_invalidate_metrics_on_edit()` already dropped on a real edit.
            self._edge_arrays = graph._get_edge_arrays()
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
        edge_arrays: tuple[array | memoryview, ...] | None,
        values_of_edges: dict | None = None,
        arrays_of_loaded_edges: dict | None = None,
        elevations: dict | None = None,
    ) -> None:
        # Keep the arrays of the edges of `graph_object` for `_read_edge_arrays`:
        # `node_first_edge_ids`, `edge_destination_node_ids` and the lengths.
        # `values_of_edges` gives the arrays `edge_class_ids`,
        # `edge_travel_profile_access` and `edge_speed_limits_in_hundredths_of_km_per_hour`
        # of these edges, by name, when a network file holds them.
        # `_read_values_of_edges` computes a missing one.
        # `arrays_of_loaded_edges` gives the other arrays of these edges that
        # the geograph passes on, by name, such as `edge_is_bridge_or_tunnel`
        # (`load_from_osm`). `elevations` gives the elevation arrays of the
        # network, by their names in a network file, when a network file holds
        # them. `add_elevations` computes them otherwise. An edit calls this
        # method without these arrays, because the edges change.
        self._edge_arrays = edge_arrays
        self._edge_arrays_graph = self.graph_object
        self._edge_arrays_edit_count = self.graph_object._edit_count
        self._values_of_edges = values_of_edges or {}
        self._arrays_of_loaded_edges = arrays_of_loaded_edges
        self._elevations = elevations

    def _read_edge_class_ids(self) -> array | memoryview | None:
        # Return the class id of each edge of `graph_object`, by edge id: 255 for
        # an edge without a class. Return None for a geograph without classes.
        return self._read_values_of_edges("edge_class_ids")

    def _read_values_of_edges(
        self, array_name: str, edges: list[tuple[int, int]] | None = None
    ) -> array | memoryview | dict[int, int] | None:
        """Return the class id, the travel profile access or the speed limit of each
        edge, by edge id. `array_name` chooses one of the three, by the name of its array
        in a network file, such as `edge_class_ids`. Return None for a geograph without
        this array: without classes, without travel profiles, or without speed limits.

        `edges` gives a few edges to read as (origin id, edge id), or None for every
        edge. The array of every edge is computed once and kept until an edit. A read
        of a few edges does not compute it: when the geograph does not hold the
        array, the method returns a dictionary with the values of `edges`."""
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays()
        )
        values = self._values_of_edges.get(array_name)
        if values is not None or not self._edge_classes.has_array(array_name):
            return values
        if edges is not None:
            return {
                edge_id: self._edge_classes.find_value(
                    array_name, origin_id, edge_destination_node_ids[edge_id]
                )
                for origin_id, edge_id in edges
            }
        values = self._edge_classes.list_values_of_edges(
            array_name, node_first_edge_ids, edge_destination_node_ids
        )
        self._values_of_edges[array_name] = values
        return values

    def get_edges(
        self,
        origin_id: int | None = None,
        edge_class: str | None = None,
        travel_profile: str | None = None,
    ) -> list[dict]:
        """
        Function:

        - Get the edges of the geograph, or those of one node, one class or one travel profile. With several arguments, only the edges that fit all of them are returned

        Optional Arguments:

        - `origin_id`: The id of a node: only the edges that leave this node are returned; an id that is not in the geograph raises a ValueError
        - `edge_class`: The name of a class of `classes`: only the edges of this class are returned; an unknown name raises a ValueError
        - `travel_profile`: The name of a travel profile of `travel_profiles`. Only the edges open to this travel profile are returned, and `metric_weights` holds its weights, including metrics by travel profile. None keeps every edge and leaves metrics by travel profile out. An unknown name, or a name on a geograph without travel profiles, raises a ValueError

        Returns:

        - A list with one dictionary for each edge, in the order of the origins: `{"origin_id", "destination_id", "length", "edge_class", "edge_mode", "metric_weights"}`
        - `length` is in `geograph_units`. `edge_class` is the name of the class of the edge and `edge_mode` is the edge mode of that class; both are None for an edge without a class
        - `metric_weights` is a dictionary `{name: weight}`: the weight of the edge in each metric other than `length`; infinity for an edge that is closed in the metric. A metric by travel profile (see `create_metric`) is included only when `travel_profile` is given
        - A geograph with travel profiles (see `travel_profile_table`) also gives `travel_profiles`, the names of the travel profiles that may take the edge in its direction
        - A geograph with speed limits (see `load_speed_limits` of `load_from_osm`) also gives `speed_limit_in_km_per_hour`: the speed limit of the road in the direction of the edge, in km/h. It is the limit for every vehicle: a lower limit for trucks only is not in it. None is a road with no known speed limit: the source gives no number for it. A ferry, a railway, a sea lane and a flight also have None, because only a road has a speed limit
        - A geograph with elevations (see `has_elevations`) also gives `elevation_gain` and `elevation_loss`, the metres that the edge climbs and descends, and `steepest_grade_percent`, the steepest grade of the edge in its direction. A network file may hold the gains and the losses without the steepest grades: the dictionary then has no `steepest_grade_percent`. `add_elevations` gives the rules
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
        travel_profile_id = self._find_travel_profile_id(travel_profile)
        return list(
            self._iter_edge_dicts(
                None if origin_id is None else self._iter_edges(origin_id),
                edge_class=edge_class,
                travel_profile_id=travel_profile_id,
                skip_closed_edges=True,
            )
        )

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
        edges: Iterable[tuple[int, int]] | None = None,
        *,
        include_metrics: Iterable[str] | None = None,
        computing: frozenset[str] = frozenset(),
        edge_class: str | None = None,
        travel_profile_id: int | None = None,
        skip_closed_edges: bool = False,
    ) -> Iterator[dict]:
        """Yield the dictionary of each edge, as `get_edges` returns it. `edges`
        gives a few edges as (origin id, edge id), or None for every edge of the
        geograph. When `include_metrics` is given, only those metrics (excluding any
        in `computing`) are populated. A metric by travel profile needs
        `travel_profile_id`: without it, it is left out. `edge_class` keeps the edges
        of this class only, and `skip_closed_edges` leaves out the edges closed to
        `travel_profile_id`."""
        _, edge_destination_node_ids, lengths = self._read_edge_arrays()
        if edges is not None:
            edges = list(edges)
        edge_class_ids = self._read_values_of_edges("edge_class_ids", edges)
        edge_access = self._read_values_of_edges(
            "edge_travel_profile_access", edges
        )
        edge_speed_limits = self._read_values_of_edges(
            "edge_speed_limits_in_hundredths_of_km_per_hour", edges
        )
        class_rows_by_id = self._edge_classes.class_rows_by_id
        class_id_to_keep = (
            None if edge_class is None else self.classes.index(edge_class)
        )
        # The bit of the travel profile whose closed edges are left out
        access_to_keep = (
            1 << travel_profile_id
            if skip_closed_edges and travel_profile_id is not None
            else None
        )
        travel_profiles = self.travel_profiles
        # The travel profiles of each access that the loop met: a network has many
        # edges and few different accesses.
        travel_profiles_by_access = {}
        if include_metrics is not None:
            metrics = self._read_metrics(compute_weights=False)
            weights_of_metrics = []
            for name in include_metrics:
                if name in computing or name not in metrics:
                    continue
                metric_record = metrics[name]
                self._ensure_metric_weights(metric_record, computing)
                if metric_record.weights is not None:
                    weights_of_metrics.append((name, metric_record.weights))
        elif self._metrics:
            weights_of_metrics = [
                (name, metric_record.weights)
                for name, metric_record in self._read_metrics_for_travel_profile(
                    travel_profile_id
                ).items()
                if name != "length" and metric_record.weights is not None
            ]
        else:
            weights_of_metrics = []
        # The arrays of the elevations, by the key of the dictionary of an edge.
        # A value is in tenths of the unit of its key: decimetres for metres,
        # and permille for percent (`scgraph.network_model.elevations`).
        elevations = self._elevations or {}
        elevation_values = [
            (key, elevations[name])
            for key, name in (
                ("elevation_gain", "edge_elevation_gains_dm"),
                ("elevation_loss", "edge_elevation_losses_dm"),
                ("steepest_grade_percent", "edge_steepest_grades_permille"),
            )
            if name in elevations
        ]
        for origin_id, edge_id in (
            self._iter_edges() if edges is None else edges
        ):
            class_id = (
                NO_CLASS_ID
                if edge_class_ids is None
                else edge_class_ids[edge_id]
            )
            if class_id_to_keep is not None and class_id != class_id_to_keep:
                continue
            if (
                access_to_keep is not None
                and not edge_access[edge_id] & access_to_keep
            ):
                continue
            class_row = class_rows_by_id[class_id]
            edge = {
                "origin_id": origin_id,
                "destination_id": edge_destination_node_ids[edge_id],
                "length": lengths[edge_id],
                "edge_class": class_row["name"],
                "edge_mode": class_row["edge_mode"],
                "metric_weights": {
                    name: weights[edge_id]
                    for name, weights in weights_of_metrics
                },
            }
            for key, values in elevation_values:
                edge[key] = values[edge_id] / 10
            if edge_speed_limits is not None:
                # 0 is an edge with no known speed limit: the user reads None
                edge["speed_limit_in_km_per_hour"] = (
                    edge_speed_limits[edge_id] / 100 or None
                )
            if travel_profiles:
                access = edge_access[edge_id]
                if access not in travel_profiles_by_access:
                    # Bit i is 1 when travel profile i may take the edge
                    travel_profiles_by_access[access] = [
                        name
                        for profile_id, name in enumerate(travel_profiles)
                        if access >> profile_id & 1
                    ]
                edge["travel_profiles"] = travel_profiles_by_access[
                    access
                ].copy()
            yield edge

    def _find_edge_ids_of_path(self, path: list[int]) -> list[int]:
        # The id of each edge of a path
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays()
        )
        return find_edge_ids_of_path(
            node_first_edge_ids, edge_destination_node_ids, path
        )

    def get_path_edges(
        self,
        path: list[int],
        travel_profile: str | None = None,
    ) -> list[dict]:
        """
        Function:

        - Get the edges of a path, in the order of the path

        Required Arguments:

        - `path`: The node ids of a path, as the `path` of `get_route` with `output_path=True`

        Optional Arguments:

        - `travel_profile`: The name of a travel profile of `travel_profiles`. `metric_weights` then holds the weights of this travel profile, including metrics by travel profile. An edge closed to it stays in the result, with infinity in each metric. None leaves metrics by travel profile out

        Returns:

        - A list with one dictionary for each pair of consecutive nodes of the path (see `get_edges`)

        Raises:

        - `TypeError`: `path` is not a sequence of integer node ids
        - `ValueError`: The geograph has no edge between two consecutive nodes of the path, or `travel_profile` is unknown or given on a geograph without travel profiles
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
        travel_profile_id = self._find_travel_profile_id(travel_profile)
        edge_ids = self._find_edge_ids_of_path(path)
        if not edge_ids:
            return []
        return list(
            self._iter_edge_dicts(
                zip(path, edge_ids),
                travel_profile_id=travel_profile_id,
            )
        )
