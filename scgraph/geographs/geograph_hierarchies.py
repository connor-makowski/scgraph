"""Contraction and transit-node hierarchies of a `GeoGraph`, one per metric.

This module is internal. `GeoGraphHierarchies` is the mixin of `GeoGraph` that
configures, removes, and prepares `CHGraph` and `TNRGraph` hierarchies for
`length` or for any other metric.

Why the geograph stores these settings. `GeoGraph` rebuilds the `Graph` of a
metric after an edit, after `reset_cache()`, or after the shared reduction
changes. Storing the hierarchy settings on the geograph keeps those settings
alive across rebuilds, so `prepare(["hierarchy"])` and the next search rebuild
each hierarchy with the same parameters.
"""

from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from scgraph.search.graph_utils import (
    CHSettings,
    DEFAULT_SETTLED_LIMIT,
    TNRSettings,
    check_hierarchy_options,
)

if TYPE_CHECKING:  # Only for annotations.
    from scgraph.search.graph_backend import CHGraph, Graph, TNRGraph


class GeoGraphHierarchies:
    """Contraction and transit-node hierarchy configuration of a `GeoGraph`."""

    def create_contraction_hierarchy(
        self,
        *,
        metric: str | None = None,
        travel_profile: str | None = None,
        heuristic_fn: Callable[["CHGraph", int], int | float] | None = None,
        settled_limit: int = DEFAULT_SETTLED_LIMIT,
        lazy: bool = False,
    ) -> "CHGraph | None":
        """
        Function:

        - Configure and optionally build a Contraction Hierarchies (CH) hierarchy for one metric.
        - The geograph keeps these settings across edits, `reset_cache()`, and reduction rebuilds.
        - Call `remove_contraction_hierarchy(metric=...)` to drop the hierarchy and forget its settings.
        - On a reduced geograph, the returned hierarchy holds the kept nodes only, numbered from 0. Query it through `get_route(..., algorithm_fn="contraction_hierarchy")`, which takes points.
        - On a geograph of two travel profiles or more, the metric has one graph for each travel profile (see `get_graph_object`), and each graph has its own hierarchy. The settings serve the graph of every travel profile: each graph builds its hierarchy at its first query by the hierarchy, or at `prepare()`.

        Optional Arguments:

        - `metric`:
            - Type: str | None
            - What: Name of a metric in `metrics`, or None for `default_metric`
            - Default: None
        - `travel_profile`:
            - Type: str | None
            - What: The name of a travel profile of `travel_profiles`, as in `get_route`. The call builds the hierarchy of the graph of this travel profile
            - Default: None (the travel profile of the metric, else the `default_travel_profile` of the geograph)
        - `heuristic_fn`:
            - Type: Callable | None
            - What: Contraction heuristic taking `(ch_graph, node_id)` and returning an importance, or None for the default heuristic. On a reduced geograph, `node_id` is the id of the node in the returned hierarchy. It runs during contraction and must not read `forward_graph`, `backward_graph`, `shortcuts`, or call `search()`
            - Default: None
        - `settled_limit`:
            - Type: int
            - What: Maximum settled nodes per witness search (0 or more)
            - Default: 500
        - `lazy`:
            - Type: bool
            - What: If True, record the settings without building and return None. If False, build now and return the `CHGraph`
            - Default: False

        Returns:

        - The built `CHGraph`, or None when `lazy=True`.

        Raises:

        - `TypeError`: `settled_limit`, `heuristic_fn`, or `lazy` has a wrong type
        - `ValueError`: `metric` is unknown, `travel_profile` breaks a rule of `get_route`, `settled_limit` is below 0, or the metric has a negative or NaN weight (when `lazy=False`)
        """
        # The settings serve every travel profile: `lazy` needs no default one
        travel_profile_id = (
            None
            if lazy and travel_profile is None
            else self._find_travel_profile_id_of_query(travel_profile, metric)
        )
        settled_limit, _ = check_hierarchy_options(
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
            lazy=lazy,
        )
        metric_name = self.default_metric if metric is None else metric
        self._read_metric(metric_name, compute_weights=False)
        settings = CHSettings(
            heuristic_fn=heuristic_fn,
            settled_limit=settled_limit,
        )
        # The settings serve the graph of the metric for every travel profile:
        # a graph built later reads them in `_apply_hierarchy_settings`
        self._ch_settings_of_metrics[metric_name] = settings
        for graph in self._list_graphs_of_metric(metric_name):
            graph.create_contraction_hierarchy(
                heuristic_fn=heuristic_fn,
                settled_limit=settled_limit,
                lazy=True,
            )
        if lazy:
            return None
        try:
            return self._get_graph_object(
                metric_name, travel_profile_id
            ).create_contraction_hierarchy(
                heuristic_fn=heuristic_fn,
                settled_limit=settled_limit,
                lazy=False,
            )
        except Exception:
            self.remove_contraction_hierarchy(metric=metric_name)
            raise

    def remove_contraction_hierarchy(
        self,
        *,
        metric: str | None = None,
    ) -> None:
        """
        Function:

        - Drop the CH hierarchy of one metric, for every travel profile, and forget its settings.

        Optional Arguments:

        - `metric`:
            - Type: str | None
            - What: Name of a metric in `metrics`, or None for `default_metric`
            - Default: None

        Raises:

        - `ValueError`: `metric` is unknown
        """
        metric_name = self.default_metric if metric is None else metric
        self._ch_settings_of_metrics.pop(metric_name, None)
        for graph in self._list_graphs_of_metric(metric_name):
            graph.remove_contraction_hierarchy()

    def create_tnr_hierarchy(
        self,
        *,
        metric: str | None = None,
        travel_profile: str | None = None,
        num_transit_nodes: int = 100,
        settled_limit: int = DEFAULT_SETTLED_LIMIT,
        heuristic_fn: Callable[["CHGraph", int], int | float] | None = None,
        lazy: bool = False,
    ) -> "TNRGraph | None":
        """
        Function:

        - Configure and optionally build a Transit Node Routing (TNR) hierarchy for one metric.
        - The geograph keeps these settings across edits, `reset_cache()`, and reduction rebuilds.
        - Call `remove_tnr_hierarchy(metric=...)` to drop the hierarchy and forget its settings.
        - On a reduced geograph, the returned hierarchy holds the kept nodes only, numbered from 0. Query it through `get_route(..., algorithm_fn="tnr")`, which takes points.

        Optional Arguments:

        - `num_transit_nodes`:
            - Type: int
            - What: Number of top-ranked transit nodes (0 or more). On a reduced geograph, capped at the count of kept nodes
            - Default: 100
        - `metric`, `travel_profile`, `settled_limit`, `heuristic_fn`, `lazy`:
            - What: Same as in `create_contraction_hierarchy()`. The settings serve the graph of every travel profile, as there

        Returns:

        - The built `TNRGraph`, or None when `lazy=True`.

        Raises:

        - `TypeError`: `num_transit_nodes`, `settled_limit`, `heuristic_fn`, or `lazy` has a wrong type
        - `ValueError`: `metric` is unknown, `travel_profile` breaks a rule of `get_route`, `num_transit_nodes` or `settled_limit` is below 0, or the metric has a negative or NaN weight (when `lazy=False`)
        """
        # The settings serve every travel profile: `lazy` needs no default one
        travel_profile_id = (
            None
            if lazy and travel_profile is None
            else self._find_travel_profile_id_of_query(travel_profile, metric)
        )
        settled_limit, normalized_transit = check_hierarchy_options(
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
            num_transit_nodes=num_transit_nodes,
            lazy=lazy,
        )
        assert normalized_transit is not None
        num_transit_nodes = normalized_transit
        metric_name = self.default_metric if metric is None else metric
        self._read_metric(metric_name, compute_weights=False)
        settings = TNRSettings(
            num_transit_nodes=num_transit_nodes,
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
        )
        # The settings serve the graph of the metric for every travel profile,
        # as in `create_contraction_hierarchy`
        self._tnr_settings_of_metrics[metric_name] = settings
        for graph in self._list_graphs_of_metric(metric_name):
            graph.create_tnr_hierarchy(
                num_transit_nodes=num_transit_nodes,
                settled_limit=settled_limit,
                heuristic_fn=heuristic_fn,
                lazy=True,
            )
        if lazy:
            return None
        try:
            return self._get_graph_object(
                metric_name, travel_profile_id
            ).create_tnr_hierarchy(
                num_transit_nodes=num_transit_nodes,
                settled_limit=settled_limit,
                heuristic_fn=heuristic_fn,
                lazy=False,
            )
        except Exception:
            self.remove_tnr_hierarchy(metric=metric_name)
            raise

    def remove_tnr_hierarchy(
        self,
        *,
        metric: str | None = None,
    ) -> None:
        """
        Function:

        - Drop the TNR hierarchy of one metric, for every travel profile, and forget its settings.

        Optional Arguments:

        - `metric`:
            - Type: str | None
            - What: Name of a metric in `metrics`, or None for `default_metric`
            - Default: None

        Raises:

        - `ValueError`: `metric` is unknown
        """
        metric_name = self.default_metric if metric is None else metric
        self._tnr_settings_of_metrics.pop(metric_name, None)
        for graph in self._list_graphs_of_metric(metric_name):
            graph.remove_tnr_hierarchy()

    def _list_graphs_of_metric(self, metric_name: str) -> list["Graph"]:
        # The graphs of a metric that the geograph has built: the graph of the
        # metric, and its graph for each travel profile. An unknown name raises
        # the ValueError of `_read_metric`.
        metric_records = [
            self._read_metric(metric_name, compute_weights=False),
            *(
                network.metrics[metric_name]
                for network in self._travel_profile_networks.values()
                if metric_name in network.metrics
            ),
        ]
        return [
            metric_record.graph_object
            for metric_record in metric_records
            if metric_record.graph_object is not None
        ]

    def _apply_hierarchy_settings(
        self, metric_name: str, graph: "Graph"
    ) -> None:
        ch_settings = self._ch_settings_of_metrics.get(metric_name)
        if ch_settings is not None:
            graph.create_contraction_hierarchy(
                heuristic_fn=ch_settings.heuristic_fn,
                settled_limit=ch_settings.settled_limit,
                lazy=True,
            )
        tnr_settings = self._tnr_settings_of_metrics.get(metric_name)
        if tnr_settings is not None:
            graph.create_tnr_hierarchy(
                num_transit_nodes=tnr_settings.num_transit_nodes,
                settled_limit=tnr_settings.settled_limit,
                heuristic_fn=tnr_settings.heuristic_fn,
                lazy=True,
            )

    def _remove_metric_hierarchies(self, metric_name: str) -> None:
        self._ch_settings_of_metrics.pop(metric_name, None)
        self._tnr_settings_of_metrics.pop(metric_name, None)

    def _store_implicit_hierarchy_settings(
        self,
        metric_name: str,
        graph: "Graph",
        had_ch_settings: bool,
        had_tnr_settings: bool,
    ) -> None:
        # When a query implicitly creates CH or TNR settings on `graph`, record
        # those default settings on the geograph so `prepare(["hierarchy"])`,
        # edits, and merges keep them for both `length` and custom metrics.
        # Settings already configured on `graph` stay untouched.
        if (
            not had_ch_settings
            and graph._has_ch_settings
            and metric_name not in self._ch_settings_of_metrics
        ):
            self._ch_settings_of_metrics[metric_name] = CHSettings()
        if (
            not had_tnr_settings
            and graph._has_tnr_settings
            and metric_name not in self._tnr_settings_of_metrics
        ):
            self._tnr_settings_of_metrics[metric_name] = TNRSettings()

    def _prepare_hierarchies(
        self, travel_profile_ids: Iterable[int | None]
    ) -> None:
        # Sync direct edits on `graph_object` first so removed raw metrics drop
        # their settings before hierarchies are built.
        self._sync_graph_edits()
        prepared: set[str] = set()
        for metric_name in sorted(
            set(self._ch_settings_of_metrics)
            | set(self._tnr_settings_of_metrics)
        ):
            for travel_profile_id in travel_profile_ids:
                if metric_name not in self._read_metrics_for_travel_profile(
                    travel_profile_id
                ):
                    continue  # the hours of a truck need no hierarchy for a car
                graph = self._get_graph_object(metric_name, travel_profile_id)
                try:
                    graph.prepare(["hierarchy"])
                except Exception:
                    if not graph._has_ch_settings:
                        self._ch_settings_of_metrics.pop(metric_name, None)
                    if not graph._has_tnr_settings:
                        self._tnr_settings_of_metrics.pop(metric_name, None)
                    raise
            prepared.add(metric_name)
        # Also prepare hierarchies configured directly on `graph_object` or an
        # existing metric graph without calling `GeoGraph.create_*_hierarchy`.
        if "length" not in prepared:
            self.graph_object.prepare(["hierarchy"])
        for name in self._read_metrics(compute_weights=False):
            if name not in prepared:
                for graph in self._list_graphs_of_metric(name):
                    graph.prepare(["hierarchy"])
