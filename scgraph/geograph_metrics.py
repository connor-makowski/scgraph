"""The metrics of a `GeoGraph`, and the reduction that the graphs of its metrics read.

This module is internal. `GeoGraphMetrics` is the mixin of `GeoGraph` that creates, reads and
removes the metrics, and builds the graph that a search by a metric runs on. It reads the
arrays of the edges with the methods of `GeoGraphEdges`: a mixin calls a method of another
mixin through `self`.

THE REDUCTION OF A GEOGRAPH

What it answers. A geograph has one `Graph` for each metric. After `reduce()`, each of these
graphs searches a reduced graph. One reduction serves all of them. The kernel
`build_graph_reduction` builds it once for a list of metrics, and the graph of each metric
reads it with the weights of its metric (`Graph._reduce_with`).
`scgraph/cpp/src/graph_reduction.hpp` explains the reduction: a row of a reduced graph holds,
for a node and a kept node, every route that no other route dominates.

The words. A "plain sum" is a metric that `create_metric` made with `weighted_sum_of` and
without `edge_weights`, while each metric that it names keeps the weights that it had when the
sum was created. The record of a plain sum holds its coefficients in `plain_sum_of`. The
other metrics are the "metrics of the reduction": the kernel gets their weights.

How the data is stored. The geograph owns five attributes:
- `_reduce_arguments`: the iterations and the reduction rule of the last `reduce()`. The next
  build runs this reduction rule. It is None before the first `reduce()`, and after
  `reduce(iterations=0)`.
- `_node_is_reduced`: the marks of the reduction rule, one byte for each node (1 for a reduced
  node), or None before the reduction rule runs. A build after a change of the metrics reads
  them, so the reduction rule runs once.
- `_reduction`: the reduction that the kernel built, or None. Its metrics are `length` first,
  then the metrics of the reduction, in the order of `metrics`. The id of a metric in the
  reduction is its position in this list.
- `_reduction_metrics`: the records of the metrics of `_reduction` after `length`. The record
  `_reduction_metrics[k]` has the metric id k + 1.
- `_kept_node_graph`: the graph of the kept nodes of `_reduction`, or None. The search for
  several metrics (`get_pareto_paths`) reads it, and `scgraph/cpp/src/kept_node_graph.hpp`
  explains it. The first search after a build of the reduction builds it, and
  `_drop_reduction` drops it with the reduction. Its arrays hold node ids and edge ids only.
`graph_object` reads `_reduction` with the metric id 0. The graph of a metric of the reduction
reads it with the id of its metric. The graph of a plain sum reads a reduction of its own.
This reduction reads the arrays of `_reduction` in place, and adds one array of weights for
each reduced graph. The weight of an edge in it is the same sum of the weights of the edge
in the metrics that the sum names.

Example, with the routes of `scgraph/cpp/src/graph_reduction.hpp`. A geograph has the metrics
`hours`, `kg` and `score`, a plain sum with `weighted_sum_of={"hours": 1, "kg": 1}`. The
metrics of the reduction are `length`, `hours` and `kg`, with the ids 0, 1 and 2. Three routes
join node 0 to the kept node 1: (10 km, 1 hour, 5 kg), (12 km, 2 hours, 3 kg) and (14 km,
3 hours, 4 kg). The row of node 0 holds the first two, because the second one dominates the
third in the three metrics, and neither of the first two dominates the other. Their scores are
6 and 5, so a search by the score takes the second edge.

How a run goes.
1. `reduce()` checks its arguments and records the reduction rule and the iterations. It
   builds nothing: a user who loads a network and then creates three metrics pays one build.
   `reduce()` asks for the graph of each metric at once, which runs the steps below.
2. Every query gets its graph from `get_graph_object`, which first calls `_read_reduction`.
   The reduction fits while `graph_object` reads `_reduction` and the metrics of the
   reduction are the records of `_reduction_metrics`. Otherwise `_read_reduction` builds it.
   The reduction rule runs first when `_node_is_reduced` is None. The kernel then runs once,
   with the weights of `length` and of each metric of the reduction. With `length` alone, it
   runs with one metric, as `Graph.reduce` does: it reads the edges and the inverse edges that
   `graph_object` holds, and copies no edge. `graph_object` reads the result with the metric
   id 0.
3. A metric that is created, created again or removed changes the list of the metrics of the
   reduction. The next query then builds the reduction again, with the marks of
   `_node_is_reduced`: no reduction rule runs. The paths of a query then depend on the
   metrics that the geograph has, not on the order of the calls that made them.
4. A build drops the graph of each metric, so that no graph keeps the replaced reduction
   alive. `get_graph_object` builds the graph of a metric again at its next query, and this
   graph reads the new reduction. A build also empties the caches of `graph_object`
   (`reset_cache`): its trees and its hierarchies were built on the replaced reduction.
5. A plain sum changes nothing in this list. Creating one replaces its record, and the graph
   of the new record reads the arrays of `_reduction` with the weights of the sum. No search
   runs: the weights of the sum take one pass over the arrays of the reduction.
6. An edit of the network, or `graph_object.reset_cache()`, drops the reduction of
   `graph_object`. The geograph then drops `_reduction` and `_node_is_reduced`, because the
   edges may have changed, and keeps `_reduce_arguments`. The next query that needs the
   reduction runs the reduction rule again, then the kernel. When `graph_object` reads a
   reduction that is not `_reduction` (after `graph_object.reduce()`), the geograph takes the
   marks of that reduction, and builds its own reduction from them.
7. A build that fails leaves the geograph not reduced, because the replaced reduction was
   released before the kernel ran: the two reductions are never in memory together. The
   geograph forgets its reduction rule, and the error gets a note that says so. The next query
   runs on the graph that is not reduced.

Example. `load_geograph("europe")` calls `reduce()`, which records "edge_difference" and -1.
The user creates `hours`, `euros`, and `score`, a plain sum of the two. The first query by
`hours` runs the reduction rule, then the kernel once with `length`, `hours` and `euros`. The
log gives one line, `reduce the graph`, with 3 metrics. A query by `score` then reads the same
arrays, and builds nothing.

Why the result is right. The kernel keeps every route that no other route dominates in the
metrics of the reduction. A shortest route of one of these metrics is such a route, or has the
weight of such a route in this metric. So the graph of each metric finds the lengths of the
graph that is not reduced. A route that dominates another one is not above it in any metric,
so its weighted sum with coefficients above zero is not above either. So a route with the
smallest weighted sum is an edge of the reduction, or has the weights of an edge of the
reduction: the arrays of the reduction are enough for a plain sum.
A sum that is not plain has weights that are no sum of the weights of the reduction: the kernel
gets its weights, as for any other metric.
"""

from dataclasses import replace
from operator import is_
from scgraph.step_logs import log_step
from scgraph.utils import check_units, get_units_per_km
from scgraph.metrics import (
    Metric,
    parse_off_graph_weight_per_km,
    compute_weights_from_weighted_sum,
    compute_weights_from_function,
    build_default_description,
    resolve_weights_per_km,
    copy_with_edge_weights,
    check_weights,
)
from scgraph import network_file
from scgraph.helpers import elevation_tiles
import logging
import os
import warnings
import re
from array import array
from bisect import bisect_right
from collections.abc import Callable
from scgraph import Graph

try:
    from scgraph.cpp import (
        GraphReduction,
        build_graph_reduction,
        build_kept_node_graph,
        compute_weighted_sum,
        compute_weights_from_km,
        find_largest_and_median_finite_weight,
    )
except ImportError:
    from scgraph.helpers.graph_reduction import (
        GraphReduction,
        build_graph_reduction,
        find_largest_and_median_finite_weight,
    )
    from scgraph.helpers.kept_node_graph import build_kept_node_graph
    from scgraph.helpers.metric_weights import (
        compute_weighted_sum,
        compute_weights_from_km,
    )

logger = logging.getLogger(__name__)


class GeoGraphMetrics:
    """The metrics of a `GeoGraph`."""

    def _remove_metrics(self) -> None:
        # Remove every metric other than `length`, at an edit of the network, and
        # warn with their names. The edit dropped the reduction of
        # `graph_object`, so the geograph drops its own reduction too. It also
        # drops the marks of the reduction rule, which may not fit the new
        # edges, and keeps the reduction rule for the next build.
        self._drop_reduction()
        self._node_is_reduced = None
        # The elevations of a network file are by edge id too
        self._edge_elevations_dm = None
        if self._metrics:
            warnings.warn(
                "An edit of the network removed its metrics "
                f"{list(self._metrics)}. Create them again with `create_metric`.",
                stacklevel=3,
            )
            self._metrics = {}

    def _read_metrics(self) -> dict[str, Metric]:
        # Return the metrics other than `length`, by name. A geograph with
        # metrics first reads its edges: an edit made on `graph_object` removes
        # the metrics here.
        if self._metrics:
            self._read_edge_arrays()
        return self._metrics

    def _read_metric(self, metric: str) -> Metric:
        # Return the record of a metric, as `_read_metrics` reads it. The record
        # of `length` is built without a read of the edges.
        if metric == "length":
            record = self._length_metric
            if (
                record is None
                or record.graph_object is not self.graph_object
                or record.units != self.geograph_units
            ):
                # `geograph_units` is an attribute, which a caller may set
                # after the constructor checked it.
                check_units(self.geograph_units, "geograph_units")
                # The weight of 1 km of an off-graph leg is 1 km in
                # `geograph_units`
                record = self._length_metric = Metric(
                    "length",
                    self.geograph_units,
                    None,
                    None,
                    get_units_per_km(self.geograph_units),
                    min_weight_per_length_unit=1.0,
                    graph_object=self.graph_object,
                )
            return record
        metrics = self._read_metrics()
        if metric not in metrics:
            raise ValueError(
                f"Unknown metric {metric!r}: the metrics of this geograph are "
                f"{['length', *metrics]}. An edit of the network removes the "
                "metrics other than 'length'"
                + (
                    f". {metric!r} is the `default_metric` of this geograph: "
                    "create this metric again, or set `default_metric`"
                    if metric == self.default_metric
                    else ""
                )
            )
        return metrics[metric]

    def _read_metric_weights(self, metric: str) -> array | memoryview:
        # The weight of each edge in a metric, by edge id. The record of
        # `length` has no weights: they are the lengths of the edges.
        weights = self._read_metric(metric).weights
        if weights is None:
            return self._read_edge_arrays()[2]
        return weights

    @property
    def metrics(self) -> list[dict]:
        """
        The info of each metric (see `create_metric`): what describes the metric,
        without the weights of its edges. The first one is `length`, with its units:
        `geograph_units`. A geograph loaded from a network file also gives the
        `description` of the lengths of its file. The info of another metric has
        its `name`, its `units` and `description` if it has them, and
        `off_graph_weight_per_km`: the weight of 1 km of an off-graph leg.
        """
        length = {"name": "length", "units": self.geograph_units}
        if self._length_description is not None:
            length["description"] = self._length_description
        return [length] + [
            metric_record.get_info()
            for metric_record in self._read_metrics().values()
        ]

    def create_metric(
        self,
        name: str,
        *,
        weight_per_km: float | dict | None = None,
        class_weight_per_km: dict | None = None,
        weight_at_hub: dict | None = None,
        weighted_sum_of: dict[str, float] | None = None,
        edge_weight_fn: Callable | None = None,
        off_graph_weight_per_km: float | None = None,
        edge_weights: dict | None = None,
        units: str | None = None,
        description: str | None = None,
    ) -> None:
        """
        Function:

        - Create a metric: one weight for each edge, under a name. `get_shortest_path(metric=name)` then finds the route with the smallest total of these weights
        - Every optional argument is None by default. A call gives exactly one of `weight_per_km`, `weighted_sum_of` and `edge_weight_fn`. A weight is a number of zero or more. None in place of a weight closes its edges: no route by this metric takes them. An edge mode is the kind of transport of an edge: `road`, `rail`, `sea` or `air`
        - The weights are computed at the call. A metric of the same name is replaced, and no other metric changes. An edit of the network removes the metric (see `add_edge`)
        - On a reduced geograph, the next query builds the reduction again for the new metric, unless it is a weighted sum of metrics (see `reduce`)
        - Example: `geograph.create_metric("hours", weight_per_km={"road": 1 / 60, "rail": 1 / 40}, off_graph_weight_per_km=1 / 30, class_weight_per_km={"motorway": 1 / 90}, weight_at_hub={"rail_terminal": {"rail": 4}}, units="h")`

        Required Arguments:

        - `name`: The name of the metric: small letters, digits and `_`, starting with a letter; not `length`

        Optional Arguments:

        - `weight_per_km`: The weight of 1 km: the weight of an edge is its weight per km times its km. The lengths of the geograph must be in km
            - A number is the weight per km of every edge
            - A dict is `{edge mode: weight of 1 km}` (see `classes`). The dict must have the edge mode of each class that has an edge and that `class_weight_per_km` does not name. None closes an edge mode
            - With a dict, an edge without a class has the weight of an off-graph leg: its km times `off_graph_weight_per_km`. `weight_at_hub` adds nothing to it
        - `class_weight_per_km`: With `weight_per_km`, `{name of a class: weight of 1 km}`: the weight per km of the edges of this class, in place of the weight per km of their edge mode. None closes a class
        - `weight_at_hub`: With `weight_per_km`, `{node mode of a hub: {edge mode: weight}}`. A hub is a port, an airport or a rail terminal. This is the weight that is added to an edge of this edge mode when it leaves a node of this node mode, and when it enters one. `{"port": {"sea": 12}}` adds 12 to each sea edge that enters a port, and to each sea edge that leaves a port. A hub weight is a number of zero or more: it cannot be None
        - `weighted_sum_of`: `{name of a metric: coefficient}`: the weight of an edge is the sum of its weight in each metric times the coefficient, a finite number above zero. `length` may be one of the metrics. An edge that is closed in one of these metrics is closed in the sum. The sum keeps its weights when one of these metrics is created again
        - `edge_weight_fn`: A function that takes the dictionary of an edge (see `get_edges`) and returns its weight. It is called once for each edge, and for the edges only. It needs `off_graph_weight_per_km`
        - `off_graph_weight_per_km`: The weight of 1 km of an off-graph leg, a finite number of zero or more. An off-graph leg is the straight line between a point of a query and its node
            - `edge_weight_fn` and a dict of `weight_per_km` need it
            - When it is None, a number of `weight_per_km` gives this weight, and a sum adds the weights per km of the off-graph legs of its metrics
        - `edge_weights`: `{(origin_id, destination_id): weight}`: the weight of these edges, in place of the weight computed above
        - `units`: The units of the weights, as free text
        - `description`: Where the weights come from, as free text; the text of this call when None

        Raises:

        - `ValueError`: An argument breaks a rule above. The message names the argument, or the two nodes of the first edge with a weight below zero or not a number
        """
        self._check_metric_name(name)
        self._check_one_weight_definition(
            weight_per_km, weighted_sum_of, edge_weight_fn
        )
        self._check_weight_per_km_arguments(
            weight_per_km, class_weight_per_km, weight_at_hub
        )
        self._check_edge_weight_fn_arguments(
            edge_weight_fn, off_graph_weight_per_km
        )
        description = description or build_default_description(
            weight_per_km=weight_per_km,
            class_weight_per_km=class_weight_per_km,
            weight_at_hub=weight_at_hub,
            weighted_sum_of=weighted_sum_of,
            edge_weight_fn=edge_weight_fn,
            off_graph_weight_per_km=off_graph_weight_per_km,
            edge_weights=edge_weights,
        )
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays(check_edge_count=True)
        )
        if edge_weight_fn is None:
            weights, off_graph_weight_per_km = self._compute_metric_weights(
                weight_per_km,
                class_weight_per_km,
                weight_at_hub,
                weighted_sum_of,
                off_graph_weight_per_km,
            )
        else:
            weights = compute_weights_from_function(
                edge_weight_fn, self._iter_edge_dicts(self._iter_edges())
            )
        if edge_weights:
            weights = copy_with_edge_weights(
                weights,
                edge_weights,
                node_first_edge_ids,
                edge_destination_node_ids,
            )
        if edge_weight_fn is not None or edge_weights:
            # The kernel of the weights per km checked its weights. A sum of
            # checked weights with coefficients above zero needs no check.
            check_weights(
                name, weights, node_first_edge_ids, edge_destination_node_ids
            )
        # The metric is kept when every check has passed
        self._metrics[name] = Metric(
            name,
            units,
            description,
            weights,
            parse_off_graph_weight_per_km(name, off_graph_weight_per_km),
            plain_sum_of=(
                None
                if weighted_sum_of is None or edge_weights
                else dict(weighted_sum_of)
            ),
        )
        self._end_plain_sums_of(name)

    def _check_metric_name(self, name: str) -> None:
        """Raise a ValueError when `name` cannot name a metric: small letters,
        digits and `_`, starting with a letter, and not `length`."""
        if (
            not (
                isinstance(name, str) and re.fullmatch("[a-z][a-z0-9_]*", name)
            )
            or name == "length"
        ):
            raise ValueError(
                "The name of a metric has small letters, digits and '_', starts "
                f"with a letter and is not 'length': got {name!r}"
            )

    def _check_one_weight_definition(
        self,
        weight_per_km: float | dict | None,
        weighted_sum_of: dict[str, float] | None,
        edge_weight_fn: Callable | None,
    ) -> None:
        """Raise a ValueError unless the caller defines the weights with exactly
        one of `weight_per_km`, `weighted_sum_of` and `edge_weight_fn`."""
        if [weight_per_km, weighted_sum_of, edge_weight_fn].count(None) != 2:
            raise ValueError(
                "create_metric takes exactly one of weight_per_km, "
                "weighted_sum_of and edge_weight_fn"
            )

    def _check_weight_per_km_arguments(
        self,
        weight_per_km: float | dict | None,
        class_weight_per_km: dict | None,
        weight_at_hub: dict | None,
    ) -> None:
        """Raise a ValueError when `class_weight_per_km` or `weight_at_hub` comes
        without `weight_per_km`, or when `weight_per_km` comes on a geograph whose
        lengths are not in km."""
        if weight_per_km is None:
            if class_weight_per_km is not None:
                raise ValueError(
                    "class_weight_per_km needs weight_per_km: it replaces the "
                    "weight per km of the edge mode of a class"
                )
            if weight_at_hub is not None:
                raise ValueError(
                    "weight_at_hub needs weight_per_km: a hub weight is added "
                    "to the weight that a weight per km gives"
                )
        elif self.geograph_units != "km":
            raise ValueError(
                "weight_per_km needs lengths in km: the lengths of this "
                f"geograph are in {self.geograph_units!r}"
            )

    def _check_edge_weight_fn_arguments(
        self,
        edge_weight_fn: Callable | None,
        off_graph_weight_per_km: float | None,
    ) -> None:
        """Raise a ValueError when `edge_weight_fn` comes without
        `off_graph_weight_per_km`."""
        if edge_weight_fn is not None and off_graph_weight_per_km is None:
            raise ValueError(
                "edge_weight_fn needs off_graph_weight_per_km: the weight of 1 km "
                "of an off-graph leg. The function is called for the edges only"
            )

    def _compute_metric_weights(
        self,
        weight_per_km: float | dict | None,
        class_weight_per_km: dict | None,
        weight_at_hub: dict | None,
        weighted_sum_of: dict[str, float] | None,
        off_graph_weight_per_km: float | None,
    ) -> tuple[array, float | None]:
        """Return the weight of each edge, by edge id, and the weight of 1 km of
        an off-graph leg, for a metric by `weight_per_km` (with
        `class_weight_per_km` and `weight_at_hub`) or by `weighted_sum_of`.
        `create_metric` has checked the arguments and the count of the edges."""
        node_first_edge_ids, edge_destination_node_ids, lengths = (
            self._read_edge_arrays()
        )
        if weighted_sum_of is not None:
            length = replace(self._read_metric("length"), weights=lengths)
            weights, summed_off_graph_weight_per_km = (
                compute_weights_from_weighted_sum(
                    weighted_sum_of, {"length": length, **self._metrics}
                )
            )
            if off_graph_weight_per_km is None:
                off_graph_weight_per_km = summed_off_graph_weight_per_km
            return weights, off_graph_weight_per_km
        edge_class_ids = self._read_edge_class_ids()
        if edge_class_ids is None:
            # No edge has a class: `weight_per_km` is one weight per km for
            # every edge
            edge_class_ids = array(
                "B",
                bytes([network_file.NO_CLASS_ID])
                * len(edge_destination_node_ids),
            )
        class_weights_per_km, hub_weights, off_graph_weight_per_km = (
            resolve_weights_per_km(
                weight_per_km,
                class_weight_per_km,
                weight_at_hub,
                off_graph_weight_per_km,
                self.classes,
                self.node_modes,
                edge_class_ids,
            )
        )
        weights = compute_weights_from_km(
            node_first_edge_ids,
            edge_destination_node_ids,
            lengths,
            edge_class_ids,
            self._read_node_mode_ids(),
            class_weights_per_km,
            hub_weights,
        )
        return weights, off_graph_weight_per_km

    def remove_metric(self, metric: str) -> None:
        """
        Function:

        - Remove a metric that `create_metric` made, or that a loader read
        - Example: `geograph.remove_metric("hours")`

        Required Arguments:

        - `metric`: The name of a metric of `metrics`, other than `length`; an unknown name raises a ValueError
        """
        self._read_metric(metric)
        del self._metrics[metric]
        self._end_plain_sums_of(metric)

    def _end_plain_sums_of(self, name: str) -> None:
        # A sum keeps its weights when a metric that it names is created again
        # or removed, so it is no longer a plain sum
        for metric_record in self._metrics.values():
            if (
                metric_record.plain_sum_of
                and name in metric_record.plain_sum_of
            ):
                metric_record.plain_sum_of = None

    def create_elevation_metrics(
        self,
        cache_dir: str | os.PathLike | None = None,
        keep_tiles: bool = True,
    ) -> None:
        """
        Function:

        - Create two metrics from the elevation of the ground: `elevation_gain`, the metres that each edge climbs along its line, and `elevation_loss`, the metres that it descends. Their units are `m`
        - Example: `city.create_elevation_metrics()`, then `city.get_shortest_path(origin_node, destination_node, metric="elevation_gain")` finds the route that climbs the fewest metres. A metric of fuel reads both values of an edge in its function, as `edge["metric_weights"]["elevation_gain"]` (see `create_metric`)
        - The line of an edge is its origin node, its shape points and its destination node. The call reads the elevation every 30 m along this line, so a climb between two nodes counts. Each edge reads its own line in its own direction, so the two edges of a two-way street get each other's gain and loss
        - A geograph loaded from a network file that holds the elevations of its edges reads them from the file, in decimetres, and reads no tile
        - The elevations come from the AWS Terrain Tiles (format `skadi`, a grid of about 30 m). The first call downloads the tiles of the area of the geograph into the cache directory: about 13 MB for each square of 1 x 1 degree. A later call reads them from the cache. `clear_geograph_cache` does not remove them
        - Before it downloads, the call counts the missing tiles. When they pass 100 MB (`scgraph.files.LARGE_DOWNLOAD_BYTES`), it logs one warning with their count and their size. The roads of Brazil need at most 821 tiles, up to 10.8 GB
        - The call holds one tile at a time in memory (26 MB), and 16 bytes for each edge. It reads each tile once. Its time grows with the km of the edges: a few seconds for the streets of a large city
        - The two metrics replace the metrics of the same names. An edit of the network removes them, as it removes every metric (see `add_edge`)
        - An off-graph leg climbs nothing: its weight is 0 in both metrics
        - An edge of the edge mode `sea` or `air`, or of the class `ferry`, climbs nothing: its weight is 0 in both metrics, because the tiles give the sea floor under a ship. A geograph without classes reads the tiles for every edge
        - A connector of a pipeline (the class `road_connector` or `rail_connector`) gets the elevations of its two ends only: it is a straight line, so the ground under it means nothing
        - A bridge or a tunnel gets the elevations of its two ends only, when `load_from_osm` built the geograph in this session. The option `elevation` of `osm_extract_ways` uses this rule. A network file does not keep which edges are bridges, and an edit drops this knowledge. So on a geograph loaded from a file, a bridge gets the elevations of the ground under it, and a tunnel those of the ground above it
        - A grid point without an elevation (a void) is skipped
        - Credit: the description of each metric (see `metrics`) gives the credit lines of the tiles. Give them where you show a result

        Optional Arguments:

        - `cache_dir`: The cache directory that keeps the tiles, in its folder `elevation`. None is the cache directory of scgraph (see `load_geograph`)
        - `keep_tiles`: Whether to keep the tiles in the cache. False deletes each tile after its read, so the disk holds one tile at a time, and a later call downloads them again. Use it for a large area: the roads of Brazil need up to 10.8 GB of tiles

        Raises:

        - `FileNotFoundError`: `SCGRAPH_OFFLINE` is `1`, and the cache does not hold a tile. The message names the tile
        - `requests.RequestException`: A download failed. No metric is created
        """
        node_first_edge_ids, edge_destination_node_ids, _ = (
            self._read_edge_arrays(check_edge_count=True)
        )
        nodes, shapes = self.nodes, self.intermediate_nodes or []
        edge_count = len(edge_destination_node_ids)
        # Without classes, the set below is empty, so no edge is skipped
        edge_class_ids = self._read_edge_class_ids() or bytes(edge_count)
        class_ids_without_elevation = (
            elevation_tiles.find_class_ids_without_elevation(self.classes)
        )

        def get_edge_line(edge_id):
            if edge_class_ids[edge_id] in class_ids_without_elevation:
                return []
            # The origin of an edge is the last node whose first edge id is not
            # above the id of the edge
            origin_id = bisect_right(node_first_edge_ids, edge_id) - 1
            destination_id = edge_destination_node_ids[edge_id]
            # A node added after a load (`add_coord_node`) has no shapes
            shape = shapes[origin_id] if origin_id < len(shapes) else {}
            line = [nodes[origin_id], *shape.get(destination_id, ())]
            return line + [nodes[destination_id]]

        if self._edge_elevations_dm is not None:
            gains, losses = (
                array("d", (dm / 10 for dm in values))
                for values in self._edge_elevations_dm
            )
        else:
            # A bridge, a tunnel and a connector take their two ends only
            flags = self._edge_is_bridge_or_tunnel or bytes(edge_count)
            two_ends = elevation_tiles.find_class_ids_of_two_ends(self.classes)
            ends_only = bytes(
                flag or class_id in two_ends
                for flag, class_id in zip(flags, edge_class_ids)
            )
            gains, losses = elevation_tiles.compute_elevation_changes(
                get_edge_line, edge_count, cache_dir, ends_only, keep_tiles
            )
        for name, verb, weights in (
            ("elevation_gain", "climbs", gains),
            ("elevation_loss", "descends", losses),
        ):
            source = elevation_tiles.SOURCE
            description = (
                f"The metres that each edge {verb} along its line, read every "
                f"{elevation_tiles.SAMPLE_SPACING_M} m from elevation tiles "
                f"that scgraph transformed. Source: {source['credit']} "
                f"License: {source['license']}, {source['license_url']}"
            )
            self._metrics[name] = Metric(name, "m", description, weights, 0.0)
            self._end_plain_sums_of(name)

    def get_graph_object(self, metric: str | None = None) -> Graph:
        """
        Function:

        - Get the `Graph` that a search by a metric runs on: the edges of the geograph, with the weights of the metric. A search called on it returns the total of the metric under the key `length`
        - For `length`, it is `graph_object`. For another metric, the graph is built at the first call and kept until the metric is created again or removed
        - On a reduced geograph (see `reduce`), the graph reads the reduction of the geograph. The first call after `reduce(lazy=True)` builds the reduction for the metrics of the geograph. When a metric was created, created again or removed since the build, the call builds the reduction again. A build takes about the time of `reduce()` with these metrics.
        - The graph of a metric is also replaced when the reduction is built again or dropped: at `reduce`, at an edit, at `graph_object.reset_cache()`, and when another metric changes. A graph that the caller kept still reads the replaced reduction and keeps it in memory: call `get_graph_object` again after such a change. A new metric made with `weighted_sum_of` needs no new reduction, unless it has `edge_weights` or a metric that it names was created again or removed
        - Example: `geograph.get_graph_object("hours").dijkstra(origin_id=0, destination_id=2)`

        Optional Arguments:

        - `metric`: The name of a metric of `metrics`; an unknown name raises a ValueError. None is the `default_metric` of the geograph, which is 'length' unless a loader or the caller set it
        """
        if metric is None:
            metric = self.default_metric
        metric_record = self._read_metric(metric)
        reduction = self._read_reduction()
        if metric_record.graph_object is None:
            node_first_edge_ids, edge_destination_node_ids, _ = (
                self._read_edge_arrays()
            )
            # The graph reads the three arrays in place and keeps them alive
            graph = Graph.from_edge_arrays(
                node_first_edge_ids,
                edge_destination_node_ids,
                metric_record.weights,
                copy=False,
            )
            if reduction is not None and metric_record.plain_sum_of is None:
                graph._reduce_with(
                    reduction, self._find_reduction_metric_id(metric_record)
                )
            elif reduction is not None:
                graph._reduce_with(
                    self._build_reduction_of_sum(reduction, metric_record), 0
                )
            metric_record.graph_object = graph
        return metric_record.graph_object

    def _list_reduction_metrics(self) -> list[Metric]:
        # The records of the metrics of the reduction after `length`: the
        # metrics that are not plain sums, in the order of `metrics`
        return [
            metric_record
            for metric_record in self._read_metrics().values()
            if metric_record.plain_sum_of is None
        ]

    def _find_reduction_metric_id(self, metric_record: Metric) -> int:
        # The id of a metric of the reduction: 0 for `length`, then 1 for the
        # first record of `_reduction_metrics`, and so on
        if metric_record.name == "length":
            return 0
        for metric_id, reduction_metric in enumerate(
            self._reduction_metrics, start=1
        ):
            if reduction_metric is metric_record:
                return metric_id
        raise ValueError(
            f"{metric_record.name!r} is no metric of the reduction"
        )

    def _drop_reduction(self) -> None:
        # Drop the reduction of the geograph, its graph of the kept nodes, and the
        # graph of each metric, which may read it. `get_graph_object` builds a
        # graph again at its next call.
        self._reduction = None
        self._reduction_metrics = []
        self._kept_node_graph = None
        for metric_record in self._metrics.values():
            metric_record.graph_object = None

    def _read_reduction(self) -> "GraphReduction | None":
        # Return the reduction of the geograph, or None when the geograph is
        # not reduced. The reduction is built when it does not fit the metrics
        # of the geograph (steps 2 to 6 of the module docstring).
        metric_records = self._list_reduction_metrics()
        graph_reduction = self.graph_object._reduction
        if graph_reduction is not self._reduction:
            # An edit or `graph_object.reset_cache()` dropped the reduction of
            # `graph_object`, and its marks may not fit the edges now. Or
            # `graph_object.reduce()` built a reduction: its marks replace the
            # marks of the geograph.
            self._node_is_reduced = (
                None
                if graph_reduction is None
                else bytes(graph_reduction.node_is_reduced)
            )
            self._drop_reduction()
        elif self._reduction is not None and (
            len(metric_records) == len(self._reduction_metrics)
            and all(map(is_, metric_records, self._reduction_metrics))
        ):
            return self._reduction
        # The replaced reduction is released before the build
        del graph_reduction
        if self._node_is_reduced is None and self._reduce_arguments is None:
            return None
        return self._build_reduction(metric_records)

    def _build_reduction(self, metric_records: list[Metric]) -> GraphReduction:
        # Build the reduction for `length` and the metrics of `metric_records`,
        # and make `graph_object` read it. The reduction rule runs first when
        # the geograph has no marks. The reduction that `graph_object` read is
        # released before the kernel runs, so that the two reductions are
        # never in memory together. The step is logged at INFO: every loader
        # reduces its network by default, so the first query after a load pays
        # this build.
        node_is_reduced = self._node_is_reduced
        if node_is_reduced is None:
            iterations, reduction_rule = self._reduce_arguments
            step = "reduce the graph"
            values = {
                "iterations": iterations,
                "reduction_rule": reduction_rule,
            }
        else:
            step = "build the reduction again"
            values = {}
        values["metrics"] = 1 + len(metric_records)
        with log_step(logger, step, values, logging.INFO) as values:
            if node_is_reduced is None:
                # The reduction rule reads the edges and not the weights, so
                # its marks serve every metric
                node_is_reduced = self.graph_object._mark_reduced_nodes(
                    *self._reduce_arguments
                )
            self._drop_reduction()
            # `reset_cache()` releases the reduction that `graph_object` reads,
            # so that two reductions are never in memory together. It also
            # frees the inverse graph that the reduction rule built. A kernel
            # of one metric reads that inverse graph, so it stays when
            # `graph_object` reads no reduction.
            if metric_records or self.graph_object._reduction is not None:
                self.graph_object.reset_cache()
            try:
                # With one metric, the graph already holds the edges and their
                # weights in the form that the kernel reads, so no copy is made
                if not metric_records:
                    reduction = self.graph_object._build_reduction_from_marks(
                        node_is_reduced
                    )
                else:
                    node_first_edge_ids, edge_destination_node_ids, lengths = (
                        self._read_edge_arrays()
                    )
                    reduction = build_graph_reduction(
                        node_first_edge_ids,
                        edge_destination_node_ids,
                        [
                            lengths,
                            *(
                                metric_record.weights
                                for metric_record in metric_records
                            ),
                        ],
                        node_is_reduced,
                    )
            except Exception as error:
                # The geograph and `graph_object` read no reduction now. The
                # geograph forgets its reduction rule and its marks, so that
                # the next query runs on the graph that is not reduced.
                self._reduce_arguments = None
                self._node_is_reduced = None
                error.add_note(
                    "The reduction could not be built for the metrics of the "
                    "geograph, so the geograph is no longer reduced."
                )
                raise
            self.graph_object._reduce_with(reduction, 0)
            self._reduction = reduction
            self._reduction_metrics = metric_records
            self._node_is_reduced = node_is_reduced
            values["nodes"] = reduction.node_count
            values["kept_nodes"] = reduction.kept_node_count
            values["edges"] = len(reduction.edge_destination_node_ids) + len(
                reduction.inverse_edge_destination_node_ids
            )
        return reduction

    def _get_reduction_weights_of_metric(
        self, reduction: "GraphReduction", metric_record: Metric
    ) -> tuple[array | memoryview, array | memoryview]:
        # The weight of each edge of the two reduced graphs of `reduction` in a
        # metric: `reduced_graph` first, then `reduced_inverse_graph`. A plain
        # sum adds the weights of the metrics that it names, with the
        # coefficients of its creation, in the order of the kernel of
        # `create_metric`.
        if metric_record.plain_sum_of is None:
            metric_id = self._find_reduction_metric_id(metric_record)
            return (
                reduction.weights_of_metrics[metric_id],
                reduction.inverse_weights_of_metrics[metric_id],
            )
        summed_weights = [
            self._get_reduction_weights_of_metric(
                reduction, self._read_metric(name)
            )
            for name in metric_record.plain_sum_of
        ]
        coefficients = array("d", metric_record.plain_sum_of.values())
        return (
            compute_weighted_sum(
                [weights for weights, _ in summed_weights], coefficients
            ),
            compute_weighted_sum(
                [weights for _, weights in summed_weights], coefficients
            ),
        )

    def _build_reduction_of_sum(
        self, reduction: "GraphReduction", metric_record: Metric
    ) -> "GraphReduction":
        # The reduction that the graph of a plain sum reads: the arrays of
        # `reduction`, read in place, and the weights of the sum as its one
        # metric. It keeps `reduction` alive, and no other reduction.
        weights, inverse_weights = self._get_reduction_weights_of_metric(
            reduction, metric_record
        )
        largest_finite_weight, median_finite_weight = (
            find_largest_and_median_finite_weight(weights)
        )
        return GraphReduction(
            node_is_reduced=reduction.node_is_reduced,
            node_chain_ids=reduction.node_chain_ids,
            node_first_edge_ids=reduction.node_first_edge_ids,
            edge_destination_node_ids=reduction.edge_destination_node_ids,
            edge_nearest_hidden_node_ids=reduction.edge_nearest_hidden_node_ids,
            edge_next_expanded_edge_ids=reduction.edge_next_expanded_edge_ids,
            weights_of_metrics=[weights],
            inverse_node_first_edge_ids=reduction.inverse_node_first_edge_ids,
            inverse_edge_destination_node_ids=(
                reduction.inverse_edge_destination_node_ids
            ),
            inverse_edge_nearest_hidden_node_ids=(
                reduction.inverse_edge_nearest_hidden_node_ids
            ),
            inverse_edge_next_expanded_edge_ids=(
                reduction.inverse_edge_next_expanded_edge_ids
            ),
            inverse_weights_of_metrics=[inverse_weights],
            kept_node_count=reduction.kept_node_count,
            chain_count=reduction.chain_count,
            largest_finite_weights=[largest_finite_weight],
            median_finite_weights=[median_finite_weight],
        )

    def _get_reduction_with_weights(
        self, metric_names: list[str]
    ) -> "tuple[GraphReduction, tuple, list, list] | None":
        """Return what a search by several metrics reads on a reduced geograph,
        as four items, in this order:
        1. the reduction that fits the metrics of the geograph;
        2. its graph of the kept nodes, the four arrays of
           `build_kept_node_graph`;
        3. the weights of each metric of `metric_names` in `reduced_graph`, by
           edge id;
        4. the same weights in `reduced_inverse_graph`.
        Return None when the geograph is not reduced. A metric of the reduction
        gives its arrays of the reduction, and a plain sum gives new arrays.
        Like a query, the call builds the reduction again when the metrics
        changed. The first call after a build of the reduction builds the graph
        of the kept nodes, and logs this step.

        Raises:
            ValueError: A name is not a metric of the geograph.
        """
        metric_records = [self._read_metric(name) for name in metric_names]
        reduction = self._read_reduction()
        if reduction is None:
            return None
        if self._kept_node_graph is None:
            with log_step(
                logger,
                "build the graph of the kept nodes",
                {
                    "nodes": reduction.node_count,
                    "kept_nodes": reduction.kept_node_count,
                },
            ) as values:
                self._kept_node_graph = build_kept_node_graph(reduction)
                _, node_first_edge_ids, edge_destination_node_ids, _ = (
                    self._kept_node_graph
                )
                values["parallel_edge_nodes"] = (
                    len(node_first_edge_ids) - 1 - reduction.kept_node_count
                )
                values["kept_node_graph_edges"] = len(edge_destination_node_ids)
        weights_of_metrics = [
            self._get_reduction_weights_of_metric(reduction, metric_record)
            for metric_record in metric_records
        ]
        return (
            reduction,
            self._kept_node_graph,
            [weights for weights, _ in weights_of_metrics],
            [weights for _, weights in weights_of_metrics],
        )
