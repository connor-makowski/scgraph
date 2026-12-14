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

from collections.abc import Callable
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
        heuristic_fn: Callable[["CHGraph", int], int | float] | None = None,
        settled_limit: int = DEFAULT_SETTLED_LIMIT,
        lazy: bool = False,
    ) -> "CHGraph | None":
        """
        Function:

        - Configure and optionally build a Contraction Hierarchies (CH) hierarchy for one metric.
        - The geograph keeps these settings across edits, `reset_cache()`, and reduction rebuilds.
        - Call `remove_contraction_hierarchy(metric=...)` to drop the hierarchy and forget its settings.
        - On a reduced geograph, the returned hierarchy holds the kept nodes only, numbered from 0. Query it through `get_shortest_path(..., algorithm_fn="contraction_hierarchy")`, which takes points.

        Optional Arguments:

        - `metric`:
            - Type: str | None
            - What: Name of a metric in `metrics`, or None for `default_metric`
            - Default: None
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
        - `ValueError`: `metric` is unknown, `settled_limit` is below 0, or the metric has a negative or NaN weight (when `lazy=False`)
        """
        settled_limit, _ = check_hierarchy_options(
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
            lazy=lazy,
        )
        metric_name = self.default_metric if metric is None else metric
        metric_record = self._read_metric(metric_name, compute_weights=False)
        settings = CHSettings(
            heuristic_fn=heuristic_fn,
            settled_limit=settled_limit,
        )
        if lazy:
            self._ch_settings_of_metrics[metric_name] = settings
            if metric_record.graph_object is not None:
                metric_record.graph_object.create_contraction_hierarchy(
                    heuristic_fn=heuristic_fn,
                    settled_limit=settled_limit,
                    lazy=True,
                )
            return None
        try:
            hierarchy = self.get_graph_object(
                metric_name
            ).create_contraction_hierarchy(
                heuristic_fn=heuristic_fn,
                settled_limit=settled_limit,
                lazy=False,
            )
        except Exception:
            self._ch_settings_of_metrics.pop(metric_name, None)
            if metric_record.graph_object is not None:
                metric_record.graph_object.remove_contraction_hierarchy()
            raise
        self._ch_settings_of_metrics[metric_name] = settings
        return hierarchy

    def remove_contraction_hierarchy(
        self,
        *,
        metric: str | None = None,
    ) -> None:
        """
        Function:

        - Drop the CH hierarchy of one metric and forget its settings.

        Optional Arguments:

        - `metric`:
            - Type: str | None
            - What: Name of a metric in `metrics`, or None for `default_metric`
            - Default: None

        Raises:

        - `ValueError`: `metric` is unknown
        """
        metric_name = self.default_metric if metric is None else metric
        metric_record = self._read_metric(metric_name, compute_weights=False)
        self._ch_settings_of_metrics.pop(metric_name, None)
        if metric_record.graph_object is not None:
            metric_record.graph_object.remove_contraction_hierarchy()

    def create_tnr_hierarchy(
        self,
        *,
        metric: str | None = None,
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
        - On a reduced geograph, the returned hierarchy holds the kept nodes only, numbered from 0. Query it through `get_shortest_path(..., algorithm_fn="tnr")`, which takes points.

        Optional Arguments:

        - `num_transit_nodes`:
            - Type: int
            - What: Number of top-ranked transit nodes (0 or more). On a reduced geograph, capped at the count of kept nodes
            - Default: 100
        - `metric`, `settled_limit`, `heuristic_fn`, `lazy`:
            - What: Same as in `create_contraction_hierarchy()`

        Returns:

        - The built `TNRGraph`, or None when `lazy=True`.

        Raises:

        - `TypeError`: `num_transit_nodes`, `settled_limit`, `heuristic_fn`, or `lazy` has a wrong type
        - `ValueError`: `metric` is unknown, `num_transit_nodes` or `settled_limit` is below 0, or the metric has a negative or NaN weight (when `lazy=False`)
        """
        settled_limit, normalized_transit = check_hierarchy_options(
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
            num_transit_nodes=num_transit_nodes,
            lazy=lazy,
        )
        assert normalized_transit is not None
        num_transit_nodes = normalized_transit
        metric_name = self.default_metric if metric is None else metric
        metric_record = self._read_metric(metric_name, compute_weights=False)
        settings = TNRSettings(
            num_transit_nodes=num_transit_nodes,
            settled_limit=settled_limit,
            heuristic_fn=heuristic_fn,
        )
        if lazy:
            self._tnr_settings_of_metrics[metric_name] = settings
            if metric_record.graph_object is not None:
                metric_record.graph_object.create_tnr_hierarchy(
                    num_transit_nodes=num_transit_nodes,
                    settled_limit=settled_limit,
                    heuristic_fn=heuristic_fn,
                    lazy=True,
                )
            return None
        try:
            hierarchy = self.get_graph_object(metric_name).create_tnr_hierarchy(
                num_transit_nodes=num_transit_nodes,
                settled_limit=settled_limit,
                heuristic_fn=heuristic_fn,
                lazy=False,
            )
        except Exception:
            self._tnr_settings_of_metrics.pop(metric_name, None)
            if metric_record.graph_object is not None:
                metric_record.graph_object.remove_tnr_hierarchy()
            raise
        self._tnr_settings_of_metrics[metric_name] = settings
        return hierarchy

    def remove_tnr_hierarchy(
        self,
        *,
        metric: str | None = None,
    ) -> None:
        """
        Function:

        - Drop the TNR hierarchy of one metric and forget its settings.

        Optional Arguments:

        - `metric`:
            - Type: str | None
            - What: Name of a metric in `metrics`, or None for `default_metric`
            - Default: None

        Raises:

        - `ValueError`: `metric` is unknown
        """
        metric_name = self.default_metric if metric is None else metric
        metric_record = self._read_metric(metric_name, compute_weights=False)
        self._tnr_settings_of_metrics.pop(metric_name, None)
        if metric_record.graph_object is not None:
            metric_record.graph_object.remove_tnr_hierarchy()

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

    def _prepare_hierarchies(self) -> None:
        # Sync direct edits on `graph_object` first so removed raw metrics drop
        # their settings before hierarchies are built.
        self._sync_graph_edits()
        prepared: set[str] = set()
        for metric_name in sorted(
            set(self._ch_settings_of_metrics)
            | set(self._tnr_settings_of_metrics)
        ):
            graph = self.get_graph_object(metric_name)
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
        for name, record in self._read_metrics(compute_weights=False).items():
            if name not in prepared and record.graph_object is not None:
                record.graph_object.prepare(["hierarchy"])
