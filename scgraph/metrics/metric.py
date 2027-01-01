"""The metrics of a GeoGraph: what a metric is, and how its weights are computed.

This module is internal. `GeoGraph.create_metric` calls it. A geograph keeps one
`Metric` record for each metric other than `length`, by name, in
`GeoGraph._metrics`. The record of `length` has no weights: they are the lengths
of its graph.

WORDS

- A "metric" gives one weight to each edge, under a name such as `hours`. A search
  by a metric adds these weights in place of the lengths.
- An edge is "closed" in a metric when its weight is infinity. No route by this
  metric takes it.
- An "edge id" is the position of an edge in the arrays of a graph (`Graph._get_edge_arrays`).
  The node `u` has the edges of ids `node_first_edge_ids[u]` to
  `node_first_edge_ids[u + 1] - 1`, and `edge_destination_node_ids[edge_id]` is the node
  that the edge goes to. An array "by edge id" has one value for each edge, at its id.
- A "class" is the category of an edge, such as `motorway`. Each class has an
  "edge mode", such as `road`. A "class id" is the position of a class in
  `GeoGraph.class_table`, and the class id 255 means "no class".
- A "weight per km" is the weight of 1 km of an edge.
- A "hub" is a node whose node mode has a weight in `weight_at_hub`, such as a port.
- An "off-graph leg" is the straight line between a query point and its node.

HOW THE WEIGHTS ARE COMPUTED

- From weights per km. The weight of an edge is the weight per km of its class
  times its km, plus the weight of each hub that the edge leaves or enters.
  `resolve_weights_per_km` gives its arrays to the kernel `compute_weights_from_km`.
- From speeds (`GeoGraph.create_hours_metric`). At 50 km/h, 1 km takes 1 / 50 = 0.02
  hours. So a speed gives a weight per km, and the line above applies. There is one more
  rule for a road with a known speed limit: its speed is a share of this limit, such as
  80 %, in place of the speed of its class (`compute_weights_from_weights_per_km`).
- As a weighted sum of other metrics (`compute_weights_from_weighted_sum`).
- From a function of the caller (`compute_weights_from_function`).

`copy_with_edge_weights` then replaces the weights of the edges that the caller
names. A "kernel" is a loop over all the edges, in C++ and in pure Python.
`scgraph/cpp/src/metric_weights.hpp` explains the kernels of the metrics.

METRICS AND TRAVEL PROFILES

A "travel profile" is the rules of one kind of vehicle: which roads it may take, and in
which direction. A network can have several, such as `car`, `truck` and `bike`. A metric
then has one of three forms:

| Form of the metric | Example | The travel profile of a query by it |
|---|---|---|
| For every travel profile | `length` | The one of the call, else the default |
| For one travel profile | The hours of a truck | The one of the metric: `truck` |
| By travel profile | Hours with one speed for each vehicle | The one of the call, else the default |

On a geograph of two travel profiles or more, a metric is "by travel profile" when a
weight is a dictionary `{travel profile: weight}`, or when it sums such a metric. The
geograph keeps its definition, and no weights. For a query by car, the weight of `car`
replaces each dictionary: `{"road": {"car": 0.02, "bike": 0.07}}` gives `{"road": 0.02}`.
The `TravelProfileNetwork` of the car keeps the weights that this definition gives.

A metric for one travel profile has the name of this profile in `Metric.travel_profile`.
Without it, a query by the hours of a truck would take the default travel profile, such as
`car`, and could give a road that is closed to trucks. `_find_travel_profile_id_of_query`
of `GeoGraph` applies this rule. The result of a route by car leaves the metric out.

THE RULE: RECOMPUTABLE AND RAW METRICS

A metric created by `create_metric` keeps its `MetricDefinition`: the saved
arguments of the call. After an edit of the network or `reset_cache()`, the
geograph drops the computed weights of such a metric and computes them again
lazily from its definition at the next read or `prepare()`. A metric loaded from a
network file or from OSMnx has no definition: an edit removes it with a
`UserWarning`, along with any `weighted_sum_of` or `edge_weight_fn` metric that
depends on it. An edit also removes the elevations of the network, and each
`edge_weight_fn` metric that reads them. A metric that is created again
changes no other metric: a `weighted_sum_of` or `edge_weight_fn` metric that
reads it keeps its previous weights and drops its definition.

EXAMPLE

A graph has the edges 0 -> 1, 0 -> 2 and 2 -> 0, with lengths of 10, 20 and 20 km.
The first two edges have the class `primary` and the third the class `motorway`,
both of the edge mode `road`. The metric `hours` has `weight_per_km={"road": 0.02}`,
`off_graph_weight_per_km=0.05` and `class_weight_per_km={"motorway": 0.01}`. The metric `cost`
is the weighted sum `{"hours": 30, "length": 0.5}`:

    hours = [0.02 * 10, 0.02 * 20, 0.01 * 20] = [0.2, 0.4, 0.2]
    cost = [30 * 0.2 + 0.5 * 10, ...] = [11, 22, 16]
"""

from array import array
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from itertools import compress
from math import inf, isfinite, nan
import numbers
from operator import truediv
from typing import TYPE_CHECKING, Any

from scgraph.network_model.edge_classes import FERRIES, find_edge_id
from scgraph.network_model.network_file import NO_CLASS_ID
from scgraph.network_model.node_modes import list_node_mode_names
from scgraph.geometry.distances import check_units, distance_converter

try:
    from scgraph.cpp import (
        check_edge_weights,
        compute_weighted_sum,
        compute_weights_from_km,
    )
except ImportError:
    from scgraph.metrics.metric_weights import (
        check_edge_weights,
        compute_weighted_sum,
        compute_weights_from_km,
    )

if TYPE_CHECKING:  # Only for an annotation
    from scgraph.search.graph import Graph


# The arguments of `create_metric` that the definition of a metric by travel profile can
# hold in a network file (ARCHITECTURE.md, *A row of `metadata.metrics`*)
ARGUMENTS_OF_DEFINITION_IN_FILE = frozenset(
    {
        "weight_per_km",
        "class_weight_per_km",
        "weight_at_hub",
        "off_graph_weight_per_km",
        "weighted_sum_of",
    }
)


# `create_hours_metric` converts its speeds into the arguments of `create_metric`: a speed
# of 50 km/h in `speed_in_km_per_hour` becomes 1 / 50 in `weight_per_km`. The same code then
# checks the arguments of the two methods. An error about `weight_per_km` would confuse a
# user who wrote `speed_in_km_per_hour`. So this table gives, for each argument of
# `create_metric`, the name that the user of `create_hours_metric` knows. The last row is a
# word of the messages, and not an argument.
_NAME_IN_CREATE_HOURS_METRIC_OF_EACH_ARGUMENT = {
    "weight_per_km": "speed_in_km_per_hour",
    "class_weight_per_km": "class_speed_in_km_per_hour",
    "weight_at_hub": "hours_at_hub",
    "off_graph_weight_per_km": "off_graph_speed_in_km_per_hour",
    "weight": "speed",
}


@dataclass(frozen=True)
class MetricDefinition:
    """Saved definition of a metric created by `GeoGraph.create_metric`.

    A geograph keeps this definition so it can compute the edge weights again after
    an edit, after `reset_cache()`, or at the first read after
    `create_metric(..., lazy=True)`. Mapping arguments are stored as copies so
    later edits to caller dicts do not change the metric.
    """

    weight_per_km: float | dict | None = None
    class_weight_per_km: dict | None = None
    weight_at_hub: dict | None = None
    weighted_sum_of: dict[str, float] | None = None
    edge_weight_fn: Callable | None = None
    off_graph_weight_per_km: float | dict | None = None
    edge_weights: dict[tuple[int, int], float | None] | None = None
    available_metrics: tuple[str, ...] | None = None
    # Two arguments of `create_hours_metric`, as the user gave them. A weight per km holds
    # for a whole class of roads, and a speed limit holds for one road. So these two become
    # hours only with the limit of each road (`compute_weights_from_weights_per_km`)
    share_of_speed_limit: float | None = None
    max_vehicle_speed_in_km_per_hour: float | None = None
    # True when the user called `create_hours_metric`, and False for `create_metric`
    is_from_create_hours_metric: bool = False

    def get_argument_name(self, argument: str) -> str:
        """Return the name that an error gives to `argument`, an argument of
        `create_metric`. For a user who called `create_hours_metric`, `weight_per_km` is
        `speed_in_km_per_hour`."""
        if self.is_from_create_hours_metric:
            return _NAME_IN_CREATE_HOURS_METRIC_OF_EACH_ARGUMENT.get(
                argument, argument
            )
        return argument


@dataclass
class Metric:
    """A metric of a geograph. The record of `length` is built on demand by
    `GeoGraph._read_metric`, without reading the edges."""

    name: str
    # The units of the weights as free text, such as `h` or `kg CO2e`, or None
    units: str | None
    # Where the weights come from, as free text, or None
    description: str | None
    # The float64 weight of each edge, by edge id. Never changed in place: the
    # graph of the metric reads this array. None for `length` (whose weights
    # are the lengths of `graph_object`), and None for a metric with a `definition`
    # whose weights have not been computed yet or were invalidated.
    weights: array | memoryview | None
    # The weight of 1 km of an off-graph leg, unused before a definition is resolved
    off_graph_weight_per_km: float
    # The result of `get_min_weight_per_length_unit`, at the first A* search.
    min_weight_per_length_unit: float | None = None
    # The Graph that a search by this metric runs on. Built at the first query.
    graph_object: "Graph | None" = None
    # The coefficients of a plain sum, by name of a metric: a sum that
    # `create_metric` made with `weighted_sum_of` and without `edge_weights`.
    # A sum stops being a plain sum when a metric that it names is created
    # again or removed, because the sum keeps its weights: this field is then
    # None, as for every other metric (`scgraph/geographs/geograph_reduction.py`).
    plain_sum_of: dict[str, float] | None = None
    # Saved arguments of `create_metric` so the weights can be recomputed lazily
    # after an edit, `reset_cache()`, or `create_metric(..., lazy=True)`. None
    # for raw metrics loaded from a file or OSMnx.
    definition: MetricDefinition | None = None
    # Metric names actually read from `edge["metric_weights"]` when an
    # `edge_weight_fn` metric was computed. None before its first evaluation on
    # a non-empty graph, or for metrics not defined by `edge_weight_fn`.
    used_metrics: frozenset[str] | None = None
    # True when the `edge_weight_fn` of the metric read a value of the elevations
    # of an edge (`ELEVATION_KEYS`) at its last computation
    reads_elevations: bool = False
    # The id of a travel profile in `travel_profile_table` when the record holds
    # the weights of the metric for this travel profile: infinity on each edge
    # that the profile may not take. None for the record of the metric itself.
    travel_profile_id: int | None = None
    # True for a metric by travel profile (module docstring)
    is_by_travel_profile: bool = False
    # The only travel profile that the metric is for, such as "truck" for the hours of a
    # truck, or None for a metric that serves every travel profile. A query by this metric
    # takes the roads of this travel profile
    travel_profile: str | None = None

    def get_info(self, for_header: bool = False) -> dict:
        """Return the info of the metric: what describes it, without its weights. The
        header of a network file holds its `definition` encoded."""
        info = {
            "name": self.name,
            "units": self.units,
            "description": self.description,
            "travel_profile": self.travel_profile,
            "off_graph_weight_per_km": self.off_graph_weight_per_km,
        }
        if self.is_by_travel_profile and self.definition is not None:
            # The definition also gives the weight of an off-graph leg
            info["off_graph_weight_per_km"] = None
            info["definition"] = encode_definition(self.definition)
            if not for_header:
                info["definition"] = decode_definition(info["definition"])
        return {key: value for key, value in info.items() if value is not None}

    def convert_weight(
        self, weight: float, output_length_units: str
    ) -> int | float:
        """Convert a weight of the metric `length` to `output_length_units`.
        Return a weight of another metric unchanged: it stays in the unit of its
        metric.

        Example: in the metric `length` of a geograph in km, the weight 100 and
        the unit `mi` give 62.137. In the metric `hours`, the weight 2.5 and the
        unit `mi` give 2.5.

        Args:
            weight: The weight of a route in this metric, in the unit of the
                metric.
            output_length_units: The unit of the result for a length: `km`, `m`,
                `mi` or `ft`.

        Returns:
            The length in `output_length_units`, or `weight` unchanged for
            another metric.

        Raises:
            ValueError: `output_length_units` is not a unit of length, in any
                metric.
        """
        # The check is here, not in `distance_converter`, so that the message
        # names the argument that the caller wrote, and a wrong unit raises in
        # every metric.
        check_units(output_length_units, "output_length_units")
        if self.name != "length":
            return weight
        return distance_converter(
            weight, input_units=self.units, output_units=output_length_units
        )

    def get_min_weight_per_length_unit(
        self, read_lengths: Callable[[], array | memoryview]
    ) -> float:
        """Return the smallest weight of one unit of length: the weight of an edge
        divided by its length, over the open edges longer than zero. Return 0.0
        without such an edge. The weight of a route of length `d` is at least `d`
        times this value, so an A* search by the metric multiplies its bound by it.
        `read_lengths` returns the lengths; it is called at the first call only.
        """
        if self.min_weight_per_length_unit is None:
            lengths = read_lengths()
            # `compress` removes the edges of length zero. The loops run in C.
            ratios = map(
                truediv,
                compress(self.weights, lengths),
                compress(lengths, lengths),
            )
            self.min_weight_per_length_unit = min(
                filter(isfinite, ratios), default=0.0
            )
        return self.min_weight_per_length_unit


def resolve_definition_for_travel_profile(
    name: str, definition: MetricDefinition, travel_profile: str | None
) -> MetricDefinition:
    """Return the definition of the metric `name` with the weights of `travel_profile`.

    Raises:
        ValueError: A dictionary does not name `travel_profile`, or the network has none.
    """

    def resolve(argument, weight):
        if not isinstance(weight, Mapping):
            return weight
        if travel_profile is None:
            raise ValueError(
                f"{argument}={dict(weight)}: this network has no travel profiles"
            )
        if travel_profile not in weight or (
            weight[travel_profile] is None
            and argument == "off_graph_weight_per_km"
        ):
            raise ValueError(
                f"The metric {name!r} has no weight for the travel profile "
                f"{travel_profile!r} in {argument}={dict(weight)}. Give a weight for "
                f"each travel profile, such as {{{travel_profile!r}: 1 / 60, ...}}: "
                "math.inf closes the edges to a travel profile"
            )
        _check_weight_per_km_value(
            f"{argument}[{travel_profile!r}]", weight[travel_profile]
        )
        return weight[travel_profile]

    resolved = {}
    for argument in ("weight_per_km", "class_weight_per_km"):
        weights = getattr(definition, argument)
        if isinstance(weights, Mapping):
            resolved[argument] = {
                key: resolve(f"{argument}[{key!r}]", weight)
                for key, weight in weights.items()
            }
    resolved["off_graph_weight_per_km"] = resolve(
        "off_graph_weight_per_km", definition.off_graph_weight_per_km
    )
    return replace(definition, **resolved)


def copy_weights(
    weights: object,
    convert_key: Callable = lambda key: key,
    convert_weight: Callable = lambda weight: weight,
) -> Any:
    """Return a copy of nested dictionaries of weights, with each key and each weight
    converted. A value that is no dictionary is one weight."""
    if not isinstance(weights, Mapping):
        return convert_weight(weights)
    return {
        convert_key(key): copy_weights(weight, convert_key, convert_weight)
        for key, weight in weights.items()
    }


def encode_definition(definition: MetricDefinition) -> dict:
    """Return the arguments of `create_metric` that a definition holds, as the JSON
    header of a network file holds them. JSON has no infinity and no key None: an infinite
    weight is null, and the edge mode None has the key "null"."""
    return {
        argument: copy_weights(
            value,
            lambda key: "null" if key is None else key,
            lambda weight: None if weight in (None, inf) else float(weight),
        )
        for argument, value in vars(definition).items()
        if argument in ARGUMENTS_OF_DEFINITION_IN_FILE and value is not None
    }


def decode_definition(encoded_definition: dict) -> dict:
    """Return the arguments of `create_metric` that `encode_definition` encoded."""
    definition = copy_weights(
        encoded_definition,
        convert_weight=lambda weight: inf if weight is None else weight,
    )
    weight_per_km = definition.get("weight_per_km")
    if isinstance(weight_per_km, dict) and "null" in weight_per_km:
        weight_per_km[None] = weight_per_km.pop("null")
    return definition


def resolve_weights_per_km(
    weight_per_km: float | dict,
    class_weight_per_km: dict | None,
    weight_at_hub: dict | None,
    off_graph_weight_per_km: float | None,
    class_table: list[dict],
    node_mode_table: list[dict],
    edge_class_ids: array | memoryview | None,
    get_argument_name: Callable[[str], str] = str,
) -> tuple[array, array, float]:
    """Return the arrays that the kernel `compute_weights_from_km` reads, from the
    first four arguments, which `GeoGraph.create_metric` describes.

    A class takes the weight per km of its name in `class_weight_per_km`, else of
    its edge mode in `weight_per_km` (see the example of the module docstring).
    When `edge_class_ids` is None, this function validates the arguments and
    resolves `off_graph_weight_per_km` without checking which classes have edges
    (used by `create_metric(..., lazy=True)`).

    Args:
        class_table: The row `{"name", "edge_mode"}` of each class (`GeoGraph.class_table`).
        node_mode_table: The row of each node mode (`GeoGraph.node_mode_table`).
        edge_class_ids: The class id of each edge, by edge id, or None to
            validate settings without reading edges.
        get_argument_name: The function that gives the name of an argument in an error.
            A user of `create_hours_metric` wrote `speed_in_km_per_hour`, and not
            `weight_per_km` (`MetricDefinition.get_argument_name`). The default keeps the
            names of `create_metric`.

    Returns:
        `class_weights_per_km`, `hub_weights` and the weight of 1 km of an
        off-graph leg. The arrays have values for each of the 256 values of a
        class id. So the kernel needs no rule for an edge without a class: the
        class id 255 has the weight per km of an edge without a class, and no
        weight at a hub. An id that is above the last class and below 255 has a weight per
        km that is not a number, which the kernel refuses.

    Raises:
        ValueError: A dict has a key that it may not have, a weight per km is
            missing, or a hub weight is below zero or not a number.
    """
    class_id_count = NO_CLASS_ID + 1
    class_weight_per_km = class_weight_per_km or {}
    (
        name_of_weight_per_km,
        name_of_class_weight_per_km,
        name_of_weight_at_hub,
        name_of_off_graph_weight_per_km,
    ) = map(
        get_argument_name,
        (
            "weight_per_km",
            "class_weight_per_km",
            "weight_at_hub",
            "off_graph_weight_per_km",
        ),
    )
    edge_modes = sorted(
        {class_row["edge_mode"] for class_row in class_table} - {None}
    )
    # A network loaded by zones has one more class, for its contracted edges. A contracted edge
    # stands for a route through a zone that is not loaded. The user does not know this class,
    # so an error message must not name it. `set_weights_of_contracted_edges` gives its weight
    class_names = [
        class_row["name"]
        for class_row in class_table
        if "classes_of_inner_edges" not in class_row
    ]
    for class_name in class_weight_per_km:
        if class_name not in class_names:
            raise ValueError(
                f"{name_of_class_weight_per_km} has the key {class_name!r}, which is no "
                "class of this geograph: `classes` gives its classes"
            )
    if isinstance(weight_per_km, dict):
        if not class_table:
            raise ValueError(
                f"{name_of_weight_per_km} must be a number: this geograph has no classes"
            )
        if "off_graph" in weight_per_km:
            raise ValueError(
                f"{name_of_weight_per_km} has the key 'off_graph': give the "
                f"{get_argument_name('weight')} of 1 km of an off-graph leg as "
                f"{name_of_off_graph_weight_per_km}"
            )
        # The edge mode of an edge without a class is None
        _refuse_unknown_edge_modes(
            weight_per_km, name_of_weight_per_km, [*edge_modes, None]
        )
        if off_graph_weight_per_km is None:
            raise ValueError(
                "A dict of weight_per_km needs off_graph_weight_per_km: the "
                "weight of 1 km between a query point and its node"
            )
        weight_per_km_of_edge_mode = weight_per_km
    else:
        if off_graph_weight_per_km is None:
            off_graph_weight_per_km = weight_per_km
        weight_per_km_of_edge_mode = dict.fromkeys(
            [*edge_modes, None], weight_per_km
        )
    if isinstance(weight_per_km, dict):
        for edge_mode, weight in weight_per_km.items():
            _check_weight_per_km_value(
                f"{name_of_weight_per_km}[{edge_mode!r}]", weight
            )
    else:
        _check_weight_per_km_value(name_of_weight_per_km, weight_per_km)
    for class_name, weight in class_weight_per_km.items():
        _check_weight_per_km_value(
            f"{name_of_class_weight_per_km}[{class_name!r}]", weight
        )
    # A contracted edge stands for a route through a zone that is not loaded. This route can
    # take classes of roads that no loaded edge has. These classes need a weight too
    contracted_class_ids = bytes(
        row["class_id"]
        for class_row in class_table
        for row in class_row.get("classes_of_inner_edges", ())
    )
    count_edges_of_class_id = (
        (bytes(edge_class_ids) + contracted_class_ids).count
        if edge_class_ids is not None
        else (lambda _class_id: 0)
    )
    class_weights_per_km = array("d", [nan] * class_id_count)
    if None in weight_per_km_of_edge_mode:
        weight = weight_per_km_of_edge_mode[None]
        class_weights_per_km[NO_CLASS_ID] = parse_weight(weight)
    elif count_edges_of_class_id(NO_CLASS_ID):
        raise ValueError(
            f"{name_of_weight_per_km} gives no {get_argument_name('weight')} for the edge "
            "mode None of the edges without a class: give the key None, or an "
            "edge_class to each added edge"
        )
    for class_id, class_row in enumerate(class_table):
        class_name, edge_mode = class_row["name"], class_row["edge_mode"]
        if class_name in class_weight_per_km:
            weight = class_weight_per_km[class_name]
        elif edge_mode in weight_per_km_of_edge_mode:
            weight = weight_per_km_of_edge_mode[edge_mode]
        elif "classes_of_inner_edges" in class_row:
            # The user gives no weight for the class of the contracted edges. Infinity holds its
            # place, until `set_weights_of_contracted_edges` computes its weight
            weight = inf
        elif count_edges_of_class_id(class_id):
            raise ValueError(
                f"{name_of_weight_per_km} gives no {get_argument_name('weight')} for the edge "
                f"mode {edge_mode!r} of the class {class_name!r}, which has edges: "
                f"name the edge mode, or name the class in {name_of_class_weight_per_km}"
            )
        else:
            # The class has no edge (or settings are validated lazily before
            # reading edges): its weight per km is never read here.
            weight = off_graph_weight_per_km
        class_weights_per_km[class_id] = inf if weight is None else weight

    node_mode_names = list_node_mode_names(
        node_mode_table, weight_at_hub or (), name_of_weight_at_hub
    )
    hub_weights = array("d", bytes(8 * len(node_mode_table) * class_id_count))
    for hub_mode, weights_of_hub in (weight_at_hub or {}).items():
        _refuse_unknown_edge_modes(
            weights_of_hub, f"{name_of_weight_at_hub}[{hub_mode!r}]", edge_modes
        )
        for class_id, class_row in enumerate(class_table):
            edge_mode = class_row["edge_mode"]
            if edge_mode not in weights_of_hub:
                continue
            weight = weights_of_hub[edge_mode]
            if isinstance(weight, bool) or not isinstance(weight, numbers.Real):
                raise TypeError(
                    f"{name_of_weight_at_hub}[{hub_mode!r}][{edge_mode!r}] must be a "
                    "number of zero or more, added to an edge that enters the "
                    f"hub or leaves it: got {weight!r}"
                )
            # `not >=` also refuses NaN.
            if not weight >= 0:
                raise ValueError(
                    f"{name_of_weight_at_hub}[{hub_mode!r}][{edge_mode!r}] must be a "
                    "number of zero or more, added to an edge that enters the "
                    f"hub or leaves it: got {weight!r}"
                )
            # Two node modes may have the same name, after a merge
            for node_mode_id, mode_name in enumerate(node_mode_names):
                if mode_name == hub_mode:
                    hub_weights[node_mode_id * class_id_count + class_id] = (
                        weight
                    )
    return class_weights_per_km, hub_weights, off_graph_weight_per_km


def set_weights_of_contracted_edges(
    class_weights_per_km: array,
    class_table: list[dict],
    definition: MetricDefinition,
) -> None:
    """Write the weight per km of the contracted edges into `class_weights_per_km`.

    The file of a large network is cut into small pieces, the "zones". With
    `load_zones_when_needed=True`, scgraph loads only the zones that a route needs. A zone
    that is not loaded has no roads in memory. It has "contracted edges" in their place. A
    contracted edge stands for a route through the zone.

    This route can take roads of several classes, and a contracted edge does not say which
    ones. So it gets the smallest weight per km of these classes. Its weight is then never
    above the weight of the route. This is why the search does not miss a good route through
    the zone.

    Example. The metric gives the hours of a truck. The zone has motorways and streets:

    | class     | speed in the metric | hours per km   |
    |-----------|---------------------|----------------|
    | motorway  | 80 km/h             | 1/80 = 0.0125  |
    | street    | 20 km/h             | 1/20 = 0.05    |

    The contracted edges get 0.0125, as if the truck took a motorway all the way.

    Now the metric also reads the speed limit of each road, with
    `share_of_speed_limit=0.9`. It supposes that a truck drives at 90 % of the limit. The
    highest limit on a motorway of the network is 100 km/h. So the truck can reach 90 km/h,
    which is faster than the 80 km/h of the table. The contracted edges get 1/90 = 0.0111.

    Args:
        class_weights_per_km: The weight per km of each class of edges, by class id. The
            function changes only the values of the contracted edges.
        class_table: The row of each class. The row of a class of contracted edges has the
            key `classes_of_inner_edges`: the classes of the roads that they stand for.
        definition: The arguments with which the user created the metric.
    """
    for class_id, class_row in enumerate(class_table):
        inner_classes = class_row.get("classes_of_inner_edges")
        if inner_classes is None:
            # A class of real roads, which already has its weight
            continue
        weights_per_km = [
            class_weights_per_km[row["class_id"]] for row in inner_classes
        ]
        if definition.share_of_speed_limit is not None:
            _, hours_per_km_at_limits = _split_lengths_into_km_and_hours(
                # One road of 1 km for each class: its hours are then the hours per km
                [1.0] * len(inner_classes),
                [
                    row["highest_speed_limit_in_hundredths_of_km_per_hour"]
                    for row in inner_classes
                ],
                definition,
            )
            # A class can have roads with a limit and roads without one. The speed of the first
            # ones comes from the limit, and the speed of the others from the arguments of the
            # metric. Keep the higher speed, which gives the lower hours. A weight of infinity
            # says that the metric closes the class. A speed limit does not open it again
            weights_per_km = [
                min(weight, hours_per_km or inf) if weight < inf else inf
                for weight, hours_per_km in zip(
                    weights_per_km, hours_per_km_at_limits
                )
            ]
        class_weights_per_km[class_id] = min(weights_per_km, default=0.0)


def compute_weights_from_weights_per_km(
    definition: MetricDefinition,
    class_table: list[dict],
    node_mode_table: list[dict],
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
    lengths_km: array | memoryview,
    edge_class_ids: array | memoryview,
    node_mode_ids: array | memoryview | None,
    edge_speed_limits_in_hundredths_of_km_per_hour: array | memoryview | None,
) -> tuple[array | memoryview, float]:
    """Return the weight of each edge, by edge id, from a definition with weights per
    km, and the weight of 1 km of an off-graph leg.

    For `create_metric`, the weight of an edge is its km times the weight per km of its
    class, plus the weight of its hubs. For `create_hours_metric`, the weight per km is
    the hours of 1 km at the speed that the user gave. Two more rules then apply:

    - A road with a known speed limit has another speed: `share_of_speed_limit` times its
      limit. Without this rule, two primary roads would have the same speed, although one
      has a limit of 30 km/h and the other one a limit of 110 km/h.
    - On a road, the vehicle is never faster than `max_vehicle_speed_in_km_per_hour`.
      Without this rule, a truck would drive at the limit of the cars on a motorway. The
      rule does not apply on a ferry, a train, a ship or a plane, because they carry the
      vehicle.

    Example. A truck has the speeds 50 km/h on a road and 30 km/h on a ferry, a
    `share_of_speed_limit` of 0.8, and a `max_vehicle_speed_in_km_per_hour` of 85. Each edge
    is 10 km long:

    | Edge         | Known speed limit | Speed of the truck          | Hours           |
    |--------------|-------------------|-----------------------------|-----------------|
    | Primary road | 50 km/h           | 0.8 x 50 = 40 km/h          | 10 / 40 = 0.25  |
    | Motorway     | 130 km/h          | 0.8 x 130 = 104, so 85 km/h | 10 / 85 = 0.118 |
    | Primary road | none              | 50 km/h, that of the roads  | 10 / 50 = 0.2   |
    | Ferry        | none              | 30 km/h, that of the ferry  | 10 / 30 = 0.333 |

    Args:
        node_mode_ids: The id of the node mode of each node, or None.
        edge_speed_limits_in_hundredths_of_km_per_hour: The speed limit of each edge, 0 for
            an edge with no known speed limit. None is accepted when the definition has no
            `share_of_speed_limit`.

    Raises:
        ValueError: The definition breaks a rule of `resolve_weights_per_km`.
    """
    class_weights_per_km, hub_weights, off_graph_weight_per_km = (
        resolve_weights_per_km(
            definition.weight_per_km,
            definition.class_weight_per_km,
            definition.weight_at_hub,
            definition.off_graph_weight_per_km,
            class_table,
            node_mode_table,
            edge_class_ids,
            definition.get_argument_name,
        )
    )
    if definition.max_vehicle_speed_in_km_per_hour is not None:
        # A lower speed is a higher number of hours for 1 km, hence `max`. This loop treats
        # the roads with no known speed limit. `_split_lengths_into_km_and_hours` applies
        # the highest speed to the roads with a known speed limit
        hours_per_km_at_max_speed = (
            1 / definition.max_vehicle_speed_in_km_per_hour
        )
        for class_id, class_row in enumerate(class_table):
            if (
                class_row["edge_mode"] == "road"
                and class_row["name"] not in FERRIES
            ):
                class_weights_per_km[class_id] = max(
                    class_weights_per_km[class_id], hours_per_km_at_max_speed
                )
    set_weights_of_contracted_edges(
        class_weights_per_km, class_table, definition
    )
    hours_at_limits = None
    if definition.share_of_speed_limit is not None:
        # From here, `lengths_km` is 0 for each road with a known speed limit: the kernel
        # below gives it no hours, and `hours_at_limits` has them. The kernel still adds the
        # hours of the hubs, and still closes the edges of a closed class
        lengths_km, hours_at_limits = _split_lengths_into_km_and_hours(
            lengths_km,
            edge_speed_limits_in_hundredths_of_km_per_hour,
            definition,
        )
    weights = compute_weights_from_km(
        node_first_edge_ids,
        edge_destination_node_ids,
        lengths_km,
        edge_class_ids,
        node_mode_ids,
        class_weights_per_km,
        hub_weights,
    )
    if hours_at_limits is not None:
        weights = compute_weighted_sum(
            [weights, hours_at_limits], array("d", [1.0, 1.0])
        )
    return weights, off_graph_weight_per_km


def _split_lengths_into_km_and_hours(
    lengths_km: array | memoryview,
    edge_speed_limits_in_hundredths_of_km_per_hour: array | memoryview,
    definition: MetricDefinition,
) -> tuple[array, array]:
    """Separate the edges with a known speed limit from the others. Return two arrays by
    edge id: the km of each edge with no known speed limit, and the hours of each edge with
    a known speed limit.

    The speed of an edge with no known speed limit depends on its class, and the kernel
    `compute_weights_from_km` knows the speed of each class. It needs the km of these edges
    only. The speed of an edge with a known speed limit does not depend on its class, so
    this function computes its hours. Each edge has 0 in one of the two arrays. The sum of
    the hours of the kernel and of the second array then gives the hours of every edge.

    Example, with a `share_of_speed_limit` of 0.8:

    | Edge  | Known speed limit | First array: km | Second array: hours      |
    |-------|-------------------|-----------------|--------------------------|
    | 11 km | 110 km/h          | 0               | 11 / (0.8 x 110) = 0.125 |
    | 5 km  | none              | 5               | 0                        |

    With a `max_vehicle_speed_in_km_per_hour` of 80 too, the first edge has the speed 80
    km/h in place of 88, and takes 11 / 80 = 0.1375 hours.

    Args:
        lengths_km: The length of each edge in km.
        edge_speed_limits_in_hundredths_of_km_per_hour: The limit of each edge, such as
            11000 for 110 km/h, or 0 for an edge with no known speed limit.
        definition: A definition with a `share_of_speed_limit`.
    """
    limits = edge_speed_limits_in_hundredths_of_km_per_hour
    max_speed_in_km_per_hour = (
        definition.max_vehicle_speed_in_km_per_hour or inf
    )
    # A network has few different limits, so this loop is short. 11000 / 100 is 110 km/h
    hours_per_km_at_limit = {
        limit: 1
        / min(
            definition.share_of_speed_limit * limit / 100,
            max_speed_in_km_per_hour,
        )
        for limit in set(limits) - {0}
    }
    # An edge that the user closed has an infinite length. Each array takes 0.0 or the
    # value of the edge with `if`, and not with a product: infinity times zero is not a
    # number, and the weight of the closed edge would be wrong
    return (
        array(
            "d", [0.0 if limit else km for km, limit in zip(lengths_km, limits)]
        ),
        array(
            "d",
            [
                km * hours_per_km_at_limit[limit] if limit else 0.0
                for km, limit in zip(lengths_km, limits)
            ],
        ),
    )


def resolve_weighted_sum_off_graph_weight(
    weighted_sum_of: dict[str, float],
    metrics: dict[str, Metric],
) -> float:
    """Validate `weighted_sum_of` names and coefficients, and return the summed
    weight of 1 km of an off-graph leg without reading edge weights.

    Args:
        weighted_sum_of: `{name of a metric: coefficient}`.
        metrics: The metrics of the geograph, `length` included, by name.

    Returns:
        The weighted sum of `off_graph_weight_per_km` across the named metrics.

    Raises:
        ValueError: `weighted_sum_of` is empty, names an unknown metric, or has
            a coefficient that is not a finite number above zero.
    """
    if not weighted_sum_of:
        raise ValueError("weighted_sum_of must name at least one metric")
    off_graph_weight_per_km = 0.0
    for summed_name, coefficient in weighted_sum_of.items():
        if summed_name not in metrics:
            raise ValueError(
                f"weighted_sum_of names the unknown metric {summed_name!r}: the "
                f"metrics of this geograph are {list(metrics)}. An edit of "
                "the network removes raw metrics that have no definition"
            )
        if not (isfinite(coefficient) and coefficient > 0):
            raise ValueError(
                f"The coefficient of {summed_name!r} in weighted_sum_of must be "
                f"a finite number above zero: got {coefficient!r}"
            )
        off_graph_weight_per_km += (
            coefficient * metrics[summed_name].off_graph_weight_per_km
        )
    return off_graph_weight_per_km


def compute_weights_from_weighted_sum(
    weighted_sum_of: dict[str, float],
    metrics: dict[str, Metric],
) -> tuple[array | memoryview, float]:
    """Return the weights of a weighted sum of metrics, and the weight of 1 km of
    an off-graph leg in the sum. Each one is the sum of its value in each metric
    times the coefficient of the metric.

    Args:
        weighted_sum_of: `{name of a metric: coefficient}`.
        metrics: The metrics of the geograph, `length` first, by name, each
            with its weights.

    Raises:
        ValueError: The sum names no metric or an unknown metric, or a coefficient
            is not a finite number above zero.
    """
    off_graph_weight_per_km = resolve_weighted_sum_off_graph_weight(
        weighted_sum_of, metrics
    )
    weights_of_metrics = [
        metrics[summed_name].weights for summed_name in weighted_sum_of
    ]
    weights = compute_weighted_sum(
        weights_of_metrics, array("d", weighted_sum_of.values())
    )
    return weights, off_graph_weight_per_km


# The keys of the dictionary of an edge that give its elevations
# (`GeoGraph.get_edges`)
ELEVATION_KEYS = frozenset(
    {"elevation_gain", "elevation_loss", "steepest_grade_percent"}
)


class _ReadKeyRecording(dict):
    """A dictionary that records each key that the caller reads in a set."""

    __slots__ = ("_used_keys",)

    def __init__(self, values: dict, used_keys: set[str]) -> None:
        super().__init__(values)
        self._used_keys = used_keys

    def __getitem__(self, key: str) -> float:
        self._used_keys.add(key)
        return super().__getitem__(key)

    def get(self, key: str, default: object = None) -> object:
        self._used_keys.add(key)
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        if isinstance(key, str):
            self._used_keys.add(key)
        return super().__contains__(key)

    def keys(self):
        self._used_keys.update(super().keys())
        return super().keys()

    def pop(self, key: str, *args):
        self._used_keys.add(key)
        return super().pop(key, *args)

    def items(self):
        self._used_keys.update(self.keys())
        return super().items()

    def values(self):
        self._used_keys.update(self.keys())
        return super().values()

    def __iter__(self):
        self._used_keys.update(self.keys())
        return super().__iter__()


def compute_weights_from_function(
    edge_weight_fn: Callable,
    edges: Iterable[dict],
    used_metrics: set[str] | None = None,
    used_edge_keys: set[str] | None = None,
) -> array:
    """Return the weight that a function of the caller gives to each edge, by edge
    id. The function is called once for each edge.

    Args:
        edge_weight_fn: Takes the dict of an edge and returns its weight, or None
            to close the edge.
        edges: The dict of each edge, in the order of the edge ids (see
            `GeoGraph.get_edges`).
        used_metrics: Optional set populated with every metric name accessed on
            `edge["metric_weights"]` during evaluation.
        used_edge_keys: Optional set that receives every key that the function
            reads in the dictionary of an edge. It needs `used_metrics`.

    Raises:
        KeyError: The function reads a key that an edge lacks. For a key of
            the elevations, the message says to call `add_elevations`.
    """
    try:
        if used_metrics is None:
            return array(
                "d",
                (parse_weight(edge_weight_fn(edge)) for edge in edges),
            )
        weights = array("d")
        for edge in edges:
            if edge["metric_weights"]:
                edge["metric_weights"] = _ReadKeyRecording(
                    edge["metric_weights"], used_metrics
                )
            if used_edge_keys is not None:
                edge = _ReadKeyRecording(edge, used_edge_keys)
            weights.append(parse_weight(edge_weight_fn(edge)))
        return weights
    except KeyError as error:
        # The function of the caller runs inside scgraph: when the metric is
        # created, and again at the first query after an edit. So the message
        # says what the network lacks, and how to add it.
        key = error.args[0] if error.args else None
        if key in ELEVATION_KEYS:
            raise KeyError(
                f"The network has no elevations, so an edge has no key {key!r}."
                " Call add_elevations() before the query, or read the key"
                f" with edge.get({key!r}, 0)"
            ) from error
        raise


def _check_weight_per_km_value(label: str, weight: object) -> None:
    if weight is None:
        return
    if isinstance(weight, bool) or not isinstance(weight, numbers.Real):
        raise TypeError(
            f"{label} must be a number of zero or more, or None: got {weight!r}"
        )
    # `not >=` also refuses NaN.
    if not weight >= 0:
        raise ValueError(
            f"{label} must be a number of zero or more, or None: got {weight!r}"
        )


def check_speed_or_share(
    argument: str, value: float, largest: float = inf
) -> float:
    """Return `value` when it can be a speed, or a share of a speed limit. A speed is a
    number above 0. A share has 1 as its `largest` value: 80 is refused, because 80 % is
    0.8. `argument` is the name of the argument in the error.

    Raises:
        TypeError: `value` is not a number.
        ValueError: `value` is zero or less, infinite, not a number (NaN), or above
            `largest`.
    """
    is_number = isinstance(value, numbers.Real) and not isinstance(value, bool)
    if is_number and 0 < value <= largest and isfinite(value):
        return value
    rule = "a number above 0" + (" and at most 1" if largest == 1 else "")
    error_type = ValueError if is_number else TypeError
    raise error_type(f"{argument} must be {rule}: got {value!r}")


def compute_hours_per_km(argument: str, speed: float | dict) -> float | dict:
    """Return the hours that 1 km takes at a speed in km/h. For a dictionary of speeds,
    return a dictionary with the same keys.

    Example: `{"road": 50, "rail": None}` gives `{"road": 0.02, "rail": None}`, because
    1 / 50 is 0.02. None says that no route takes this edge mode, and it stays None.

    Args:
        argument: The name of the argument that holds the speed, for an error.
        speed: One speed, or a dictionary of speeds, by edge mode or by class.
    """
    if not isinstance(speed, Mapping):
        return 1 / check_speed_or_share(argument, speed)
    hours_per_km = dict(speed)
    for key, speed_of_key in speed.items():
        if speed_of_key is not None:
            check_speed_or_share(f"{argument}[{key!r}]", speed_of_key)
            hours_per_km[key] = 1 / speed_of_key
    return hours_per_km


def _refuse_unknown_edge_modes(
    keys: Iterable, argument_name: str, edge_modes: list[str]
) -> None:
    # Refuse a key of `weight_per_km` or of a dict of hub weights that is no edge
    # mode. `argument_name` names the dict in the message.
    for key in keys:
        if key not in edge_modes:
            raise ValueError(
                f"{argument_name} has the key {key!r}, which is no edge mode of "
                f"this geograph: its edge modes are {edge_modes}"
                + (
                    ". A weight per km by travel profile has the form "
                    "{edge mode: {travel profile: weight}}"
                    if argument_name == "weight_per_km"
                    else ""
                )
            )


def parse_weight(weight: float | None) -> float:
    """Return the weight that a caller gives to an edge, as a float. None gives
    infinity, which closes the edge. `check_weights` checks the value later."""
    return inf if weight is None else float(weight)


def check_weights(
    name: str,
    weights: array | memoryview,
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
) -> None:
    """Raise a ValueError when a weight of a metric is below zero or not a
    number. A search needs weights of zero or more. Infinity closes an edge.

    The kernel `check_edge_weights` holds the rule
    (`scgraph/cpp/src/metric_weights.hpp`). The loader of a network file calls this
    function. `create_metric` calls it for the weights that no kernel checked:
    those of a function and of `edge_weights`.

    Args:
        name: The name of the metric, for the message.
        weights: The weight of each edge, by edge id.
        node_first_edge_ids: The id of the first edge of each node (module docstring).
        edge_destination_node_ids: The destination of each edge.

    Raises:
        ValueError: A weight is below zero or not a number. The message names the
            metric and the two nodes of the first such edge.
    """
    try:
        check_edge_weights(
            node_first_edge_ids, edge_destination_node_ids, weights
        )
    except ValueError as error:
        raise ValueError(f"{error}, in the metric {name!r}") from None


def copy_with_edge_weights(
    weights: array | memoryview,
    edge_weights: dict,
    node_first_edge_ids: array | memoryview,
    edge_destination_node_ids: array | memoryview,
) -> array:
    """Return a copy of the weights of a metric with the weights of `edge_weights`.

    Args:
        weights: The weight of each edge, by edge id.
        edge_weights: `{(origin id, destination id): weight}`. None closes an edge.
        node_first_edge_ids: The id of the first edge of each node (module docstring).
        edge_destination_node_ids: The destination of each edge.

    Raises:
        ValueError: A pair of nodes is not an edge.
    """
    weights_with_edge_weights = array("d")
    weights_with_edge_weights.frombytes(memoryview(weights).cast("B"))
    for (origin_id, destination_id), weight in edge_weights.items():
        edge_id = find_edge_id(
            node_first_edge_ids,
            edge_destination_node_ids,
            origin_id,
            destination_id,
        )
        if edge_id is None:
            raise ValueError(
                f"edge_weights names an edge from node {origin_id} to node "
                f"{destination_id}: the geograph has no such edge"
            )
        weights_with_edge_weights[edge_id] = parse_weight(weight)
    return weights_with_edge_weights


def parse_off_graph_weight_per_km(
    name: str, off_graph_weight_per_km: float | None
) -> float:
    """Return the weight of 1 km of an off-graph leg in a new metric as a float.

    Raises:
        ValueError: The weight is not a finite number of zero or more.
    """
    # The range test also refuses a value that is not a number.
    if (
        off_graph_weight_per_km is None
        or not 0 <= off_graph_weight_per_km < inf
    ):
        raise ValueError(
            f"The weight of 1 km of an off-graph leg in the metric {name!r} "
            "must be a finite number of zero or more: got "
            f"{off_graph_weight_per_km!r}"
        )
    return float(off_graph_weight_per_km)


def build_default_description(**arguments: object) -> str:
    """Return the description of a metric that the caller did not describe:
    the text of its `create_metric` call, for example
    `create_metric(weight_per_km={'road': 0.02}, off_graph_weight_per_km=0.05,
    edge_weights=<12 edges>)`. The text gives a function by its name."""
    texts = []
    for key, value in arguments.items():
        if value is None:
            continue
        if key == "edge_weight_fn":
            value = getattr(value, "__name__", "<function>")
        elif key == "edge_weights":
            value = f"<{len(value)} edges>"
        else:
            value = repr(value)
        texts.append(f"{key}={value}")
    return f"create_metric({', '.join(texts)})"
