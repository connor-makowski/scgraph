#!/usr/bin/env python3
"""
Unified benchmark suite for scgraph.

Two uses of one script:

1. Snapshot, a table of the times of one version. With no argument, the script runs
   every section but synthetic once (about 40 s with C++). It writes benchmark.md at
   the repository root.

       uv run utils/bench.py

2. Before/after deltas, the changes of time between two versions. Examples are a PR
   against its target branch, or dev against the last release of scgraph.
   utils/compare_versions.py builds the environment of each version, runs this script
   several times alternating the versions, then compares and writes a report.

       python3 utils/compare_versions.py origin/dev my-branch --only prepare

   By hand, give each version its own environment and its own SCGRAPH_CACHE_DIR.
   Install the version from its checkout with the versions of the lockfile
   (`uv sync --no-editable`). Set SCGRAPH_REQUIRE_CPP=1 for the C++ build, or
   SCGRAPH_NO_BUILD=1 for the pure-Python build. Run the script once in each
   environment with a scratch --json file, and do not use the times of this run.
   Without --json, a full run overwrites benchmark.md. Then run the script with
   --json in each environment several times, alternating the versions. At the end, run
   `python utils/bench.py --compare "base-*.json" "head-*.json"`.

   --compare first reports the rows that change. A time row changes when its best
   time and its median time over the runs both move beyond x1.15 in the same
   direction. x1.15 is a ratio of 1.15 between the times of the two versions.
   --compare also lists any difference in route lengths, node counts or failures.
   Memory rows (Linux) use the median of the runs and are reported beyond x1.05 and
   5 MiB. --compare then prints the tables of benchmark.md with both versions side by
   side. A cell shows the change in bold where the rule finds one, and ≈ elsewhere.
   These tables leave out the Added memory of the prepare section, which is mostly
   noise. The first version may not have a state: release 3.6.0 has the
   pass-through rule only. In the tables, a row
   of such a state is compared with the `Pass-Through (Full)` row of the first
   version, and its cell is marked ¹. A surprising row is simply
   re-run.

Subsets (--only) and the changes that need them:
    load       load_geograph as each version does it (snap index included), first query,
               and the time to a reduced geograph (Load with Reduction)
               (loaders, file formats, graph construction, snapping index)
    prepare    what a network builds once before its queries, in each state: the
               reduction (time and results), then a contraction hierarchy (CH) and
               a hierarchy with transit nodes (TNR) (graph_reducer and its
               reduction rules, contraction_hierarchies.py,
               transit_node_routing.py)
    query      get_route per algorithm, CH and TNR included, and
               get_pareto_routes on us_freeway, in each state (graph.py, geograph.py
               queries, cpp/src/graph*, cpp/src/pareto_paths.hpp)
    distance   get_route per algorithm with weight_only=True, in each
               state (weight_only in graph.py and cpp/src/graph*)
    grid       GridGraph (grid.py, bucket algorithms)
    misc       weight matrix, cached shortest path, a metric and a query by it,
               Visvalingam, the selection of the primary roads of a synthetic network
               with ports (scgraph/network_assembly/); Western Europe with
               automatic levels: weight matrix, also in another metric, and cached
               shortest path, also by the method of Graph (C++ build only)
    snap       OrderedSnapIndex against GeoKDTree on world_highways: build, memory,
               and 1,000 queries of three kinds (cpp/src/snap_index.*,
               cpp/src/float4.hpp, snapping/snap_index.py, geometry/hilbert.py)
    synthetic  graphs that make large a number that the built-in networks keep
               small, such as the neighbors of a node or the Pareto paths: the
               reductions, CH Prep, 200 searches and get_pareto_routes (a cost
               that grows with such a number). It runs only with --only
               synthetic, alone or beside other sections. The run with no
               argument writes benchmark.md and stays short, so it omits this
               section. The section serves the comparison of two versions.

The prepare and query sections compare the hierarchies with the other algorithms:
the same network, the same state and the same pairs of points. CH Prep and TNR Prep
are the times of create_contraction_hierarchy and of create_tnr_hierarchy with their
default settings, after the reduction of the row. The columns CH and TNR of the
query section then search these hierarchies. oak_ridge_maritime, north_america_rail,
marnet and us_freeway get these columns for every state. world_highways_and_marnet
gets them for Star-Mesh, Automatic Levels (Full), with the C++ build. On
world_highways_and_marnet with one level, CH Prep takes minutes, and TNR Prep needs
more than 2 GiB. So the hierarchies of one level on a large road network are measured on
Western Europe, the part of this network inside WESTERN_EUROPE_BOX. The part keeps the nodes
of the box and the edges between them, then its largest connected part: about
110,000 nodes. Its first state is Star-Mesh (Full), or Pass-Through (Full) in a
version without the star-mesh rule. Its second state is Star-Mesh, 2 Levels (Full),
without the hierarchy columns, as in the versions before automatic levels. Its third
state is Star-Mesh, Automatic Levels (Full), with the hierarchy columns. The part is measured with the C++ build, when
world_highways_and_marnet is among the networks. It has no route between
continents, and its times do not predict the times of the whole network.

The Pareto paths of the query section use a frozen scenario, a fixed set of inputs
that no version changes. A later version must find the same front on it. So a change
of time is a change of the code. The
network is us_freeway, whose file never changes. The metrics are "hours" (100 km/h
on every edge, as in the misc section) and "tolls" (0.1 for each km of an edge whose
two nodes lie in a toll zone). The toll zones are the squares of 4 degrees of
latitude and longitude of a checkerboard, a rule that reads coordinates and not node
ids. The pairs are those of the query section. The five fronts hold 3 to 46 paths.
The row is the mean of get_pareto_routes over the pairs, after one untimed call that
builds the reduction for the two metrics. Its checks are the count of paths and the
totals of the first and the last path; they are equal in the three states. A version
without get_pareto_routes, or whose create_metric has no edge_weight_fn, gets no row.

The synthetic section builds each graph in this script, with fixed random seeds.
The docstring of each builder names the number that the graph makes large. Each
operation runs once on a new graph. A reduction row counts the kept nodes of the
last level. The checks are the sum of the lengths of the searches and the count
of Pareto paths. To add a graph, write its builder and add a row to
SYNTHETIC_GRAPHS.

Every time is in ms from one perf_counter reading, or a mean over the pairs of a row
(the cached tree hit: over 100 calls); one untimed call per algorithm warms up each row.
A query row of the snap section times 200 queries after an untimed pass over them, and
reports that time scaled to 1,000 queries. GeoKDTree is another package: its column is
a reference, given with the version of the package, and its times change only with it.
Load times read the file from the OS cache (warm). 3.6.0 (a GeoKDTree) and later
versions (since #157) build the snapping index while loading; "Index in Load" estimates
that part of Load by a second build, timed alone after the first query. Memory (Linux
only): "Peak" is the peak RSS of the process during load and first query. In the
prepare section, "Peak" is the peak RSS of a new process that loads the network and
builds the state of the row: it is the memory that this state needs, interpreter
included. Western Europe has no such value, because its process also holds the whole
network. "Added" is the
peak during the reduction, or during the build of a snapping index, minus the RSS before it.
Before such a step, the script resets the peak to the current RSS through
/proc/self/clear_refs. Before an index build, the script calls malloc_trim, the glibc
function that gives free memory back to the system. So the build cannot reuse this
memory. Python's own free blocks stay. OrderedSnapIndex is built as a load builds it, from the
coordinates of the network, and GeoKDTree from plain lists, as in 3.6.0. Rows run in
sequence in one process, so a row's time and memory depend on the rows before it:
compare runs of the same --only and --networks. Reduction states are explicit:

    Not Reduced             no reduction (the loads drop the reduction that a load records)
    Pass-Through (Full)     the reduction rule of the pass-through nodes
    Star-Triangle (Full)    the star-triangle reduction rule
    Star-Mesh (Full)        the star-mesh reduction rule
    Star-Mesh, 2 Levels (Full)  the star-mesh reduction rule, with level_count=2
    Star-Mesh, Automatic Levels (Full)  the star-mesh reduction rule, with level_count="auto"

"Full" means passes of the reduction rule until a pass hides no node (iterations=-1).
A state of n passes would be named "Pass-Through (n Pass)". A geograph builds its
reduction and its hierarchies with its own methods where the version has them: a
reduction made on its `graph_object` is built again at the first query, and this
build drops the hierarchies. A version without the
parameter `reduction_rule` of reduce() has the first two states only. A version gets no
row for a reduction rule that it does not have. No row depends on the version's reduction default:
"Load with Reduction" is the time of load_geograph with the default reduction, then of
create_reduction(lazy=False), which builds the reduction that the load asked for. A version
without create_reduction() calls reduce(lazy=False). A version without the parameter `lazy`
builds it in the load. Both reduce with the default reduction rule of
the version.
"""

import argparse
import gc
import glob
import inspect
import json
import math
import os
import platform
import random
import subprocess
import statistics
import sys
import time
from datetime import datetime, timezone
from functools import partial
from importlib import metadata
from pathlib import Path

BENCHMARK_MD_PATH = Path(__file__).resolve().parent.parent / "benchmark.md"
SECTIONS = "load prepare query distance grid misc snap synthetic".split()
# The run with no --only skips the synthetic section, so that it stays at about
# 40 seconds with C++
DEFAULT_SECTIONS = [section for section in SECTIONS if section != "synthetic"]
# Passed explicitly: 3.6.0 reads only its cache_dir argument, not the variable
CACHE_DIR = os.environ.get("SCGRAPH_CACHE_DIR")
NETWORKS = [
    "oak_ridge_maritime",
    "north_america_rail",
    "marnet",
    "us_freeway",
    "world_highways_and_marnet",
]
# Fixed (latitude, longitude) pairs, nodes of the built-in networks: the same nodes
# in any numbering. QUERY_PAIRS: query section (its first pair also times the first
# query); FIRST_PAIRS: first query of the other networks.
QUERY_PAIRS = {
    "marnet": [
        ((43.5148, 37.2408), (39.5276, 49.6551)),
        ((22.2383, 113.6934), (-17.5438, -2.5937)),
        ((30.0, -20.0), (50.5587, -176.9962)),
        ((-14.5165, 174.8274), (52.2284, -10.4723)),
        ((-23.0, 13.0), (46.2179, -72.8064)),
    ],
    "us_freeway": [
        ((47.823, -122.274), (25.979, -80.23)),
        ((34.074, -117.999), (41.182, -73.143)),
        ((39.464, -77.991), (44.806, -123.029)),
        ((32.774, -115.505), (25.964, -80.166)),
        ((43.408, -71.597), (40.702, -73.993)),
    ],
    "world_highways_and_marnet": [
        ((14.648, 108.409), (26.252, 83.477)),
        ((37.686, 37.874), (35.108, 128.839)),
        ((38.01, 23.844), (33.933, 133.21)),
        ((44.496, 26.079), (31.965, 120.966)),
        ((9.264, -9.025), (34.139, -97.157)),
    ],
}
FIRST_PAIRS = {
    "oak_ridge_maritime": ((51.3, 179.5), (43.7258, -69.7537)),
    "north_america_rail": ((42.652, -112.191), (29.715, -95.333)),
}
# Western Europe, a part of world_highways_and_marnet for the hierarchy columns
# (see the docstring): its name in the tables, the box of its nodes (south, north,
# west and east bounds in degrees), and its pairs, nodes closest to ten cities
WESTERN_EUROPE = "world_highways_and_marnet, Western Europe"
WESTERN_EUROPE_BOX = (36, 60, -10, 20)
WESTERN_EUROPE_PAIRS = [
    ((38.717, -9.136), (52.522, 13.409)),  # Lisbon to Berlin
    ((37.389, -5.984), (59.333333, 18.05)),  # Seville to Stockholm
    ((55.857, -4.244), (40.846, 14.266)),  # Glasgow to Naples
    ((48.383333, -4.5), (48.201, 16.368)),  # Brest to Vienna
    ((51.508, -0.131), (41.908, 12.503)),  # London to Rome
]
ALGORITHMS = [
    ("dijkstra", "Dijkstra"),
    ("bidirectional_dijkstra", "BiDijkstra"),
    ("a_star", "A* Haversine"),
    ("dijkstra_buckets", "Buckets"),
    ("bidirectional_buckets", "BiBuckets"),
]
# A hierarchy: the name of its algorithm, its column, and the method that builds
# it. Each is built with its default settings, as a user who sets nothing gets it
# (create_tnr_hierarchy: 100 transit nodes).
HIERARCHIES = [
    ("contraction_hierarchy", "CH", "create_contraction_hierarchy"),
    ("tnr", "TNR", "create_tnr_hierarchy"),
]
# The built-in networks whose rows have the hierarchy columns for every state
HIERARCHY_NETWORKS = [
    "oak_ridge_maritime",
    "north_america_rail",
    "marnet",
    "us_freeway",
]
# A state of a network: its name, then the iterations, the reduction rule and the
# count of levels of its reduction
REDUCTION_STATES = [
    ("Not Reduced", 0, None, 1),
    ("Pass-Through (Full)", -1, "pass_through", 1),
    ("Star-Triangle (Full)", -1, "star_triangle", 1),
    ("Star-Mesh (Full)", -1, "star_mesh", 1),
    ("Star-Mesh, 2 Levels (Full)", -1, "star_mesh", 2),
    ("Star-Mesh, Automatic Levels (Full)", -1, "star_mesh", "auto"),
]

# The synthetic network of `build_roads_with_ports` is a square grid of road nodes. This is
# the count of the nodes along one side: 200 x 200 = 40,000 road nodes
ROAD_NODES_PER_SIDE = 200

# The state that a comparison reads in its first version, for a state that this
# version does not have. Release 3.6.0 has the pass-through rule only, so a row of
# another reduction rule is compared with its `Pass-Through (Full)` row. A row with
# two levels is compared with the row of its reduction rule with one level, and a
# row with automatic levels with the row of two levels.
REFERENCE_STATE_OF_MISSING_STATE = {
    "Star-Triangle (Full)": "Pass-Through (Full)",
    "Star-Mesh (Full)": "Pass-Through (Full)",
    "Star-Mesh, 2 Levels (Full)": "Star-Mesh (Full)",
    "Star-Mesh, Automatic Levels (Full)": "Star-Mesh, 2 Levels (Full)",
}
# The frozen scenario of the Pareto paths (see the docstring): the network, the
# metric "hours" (also created by the misc section), the width in degrees of the
# square cells of the toll zones, and the toll for 1 km in a toll zone
PARETO_NETWORK = "us_freeway"
HOURS_METRIC = {"weight_per_km": 1 / 100}
TOLL_CELL_DEGREES = 4
TOLL_PER_KM = 0.1
PARETO_METRICS = ["hours", "tolls"]
# The query rows of the snap section: name, call, and zone of the queries (south, north,
# west and east bounds in degrees). Closest node is the default of get_route.
# Per quadrant is the default of add_coord_node, and an option of get_route.
# Europe is a zone with many nodes. The Antarctic zone is far from every node: its
# southern quadrants are empty, the worst case of a search
SNAP_QUERY_ROWS = [
    ("per quadrant, Europe", "closest_idx_per_quadrant", (45, 52, 0, 10)),
    (
        "per quadrant, Antarctic",
        "closest_idx_per_quadrant",
        (-88, -78, -180, 180),
    ),
    ("closest node, Europe", "closest_idx", (45, 52, 0, 10)),
]
# Queries timed in one row of the snap section; the row reports the time of 1,000
SNAP_QUERIES_PER_ROW = 200
SNAP_NETWORK = "world_highways"
THRESHOLD = 1.15
HITS = 100
# Memory varies little between runs: report beyond x1.05 and at least 5 MiB
MEMORY_THRESHOLD = 1.05
MEMORY_FLOOR = 5


class Results:
    """Measurements of one run: timed rows, displayed counts, and check values."""

    def __init__(self, sections):
        self.sections = sections
        # One cell per (section, row, column): {"value", "unit", "failed"}
        self.cells = {}
        # Values that must not change between versions (lengths, node counts)
        self.checks = {}

    def cell(self, section, row, column, value, unit="ms", failed=0):
        if unit == "MiB" and value is None:
            return  # memory is measured on Linux only
        if section in self.sections:
            self.cells[(section, tuple(row), column)] = {
                "value": value,
                "unit": unit,
                "failed": failed,
            }

    def check(self, section, key, value):
        if section in self.sections:
            self.checks[f"{section}|{key}"] = value


def timed(fn, *args, **kwargs):
    t0 = time.perf_counter()
    out = fn(*args, **kwargs)
    return (time.perf_counter() - t0) * 1000, out


def memory_mark():
    """Reset the process's peak RSS to its current RSS; current RSS in MiB (Linux)."""
    try:
        with open("/proc/self/clear_refs", "w") as f:
            f.write("5")
    except OSError:
        return None
    return memory_read("VmRSS")


def memory_read(field="VmHWM"):
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith(field + ":"):
                return int(line.split()[1]) / 1024
    return None


def mean_time(results, section, row, column, calls, key):
    """Warm up with the first call, then time every call; failures are counted."""
    try:
        calls[0]()
    except Exception:
        pass
    times, failed = [], 0
    for i, call in enumerate(calls):
        try:
            ms, out = timed(call)
        except Exception as error:
            failed += 1
            results.check(
                section, f"{key}|{i}", f"error: {type(error).__name__}"
            )
            continue
        times.append(ms)
        results.check(section, f"{key}|{i}", summarize(out))
    value = sum(times) / len(times) if times else None
    results.cell(section, row, column, value, failed=failed)


def summarize(out):
    """What a call returns that must not change between versions: a length, or for a
    list of Pareto paths their count and the totals of the first and the last.
    """
    if isinstance(out, list):
        totals = [
            [round_length(read_metric_weights(path)[m]) for m in PARETO_METRICS]
            for path in (out[0], out[-1])
        ]
        return [len(out), *totals]
    if isinstance(out, dict):
        length = out.get("length")
        if length is None:
            length = read_metric_weights(out).get("length")
        return round_length(length)
    return None


def read_metric_weights(route):
    """The weight of a route in each metric. A version before the key
    `metric_weights` names it `metric_totals`, and a version before both has
    neither: the route then has no weights."""
    if "metric_weights" in route:
        return route["metric_weights"]
    return route.get("metric_totals", {})


def read_route_weight(route):
    """The weight of a route of a search of `Graph`. A version before the key
    `weight` names it `length`."""
    return route["weight"] if "weight" in route else route["length"]


def round_length(length):
    # Lengths are compared between versions: 9 significant digits absorb summation
    # order, not a different route
    return None if length is None else float(f"{length:.9g}")


def point(coordinates):
    return {"latitude": coordinates[0], "longitude": coordinates[1]}


def get_reduction_method(graph_object):
    """The method that reduces a graph or a geograph in the version: create_reduction(),
    or reduce() in a version without create_reduction(), such as 3.6.0. Both take
    `iterations` first."""
    return (
        getattr(graph_object, "create_reduction", None) or graph_object.reduce
    )


def get_route_method(geo):
    """The method of a geograph or of a grid that finds the route between two
    points in the version: get_route(), or get_shortest_path() in a version
    without get_route(), such as 3.6.0. Both take the origin and the destination
    first."""
    return getattr(geo, "get_route", None) or geo.get_shortest_path


def get_weight_matrix_method(geo):
    """The method of a geograph that gives the weight of the route of each pair
    of points in the version: get_weight_matrix(), or distance_matrix() in a
    version without it, such as 3.6.0."""
    return getattr(geo, "get_weight_matrix", None) or geo.distance_matrix


def get_pareto_method(geo):
    """The method that finds the Pareto routes in the version:
    get_pareto_routes(), or get_pareto_paths() in a version before 4.0. None in
    a version without either, such as 3.6.0."""
    return getattr(geo, "get_pareto_routes", None) or getattr(
        geo, "get_pareto_paths", None
    )


def time_reduce(graph_object, iterations, reduction_rule, level_count):
    """The time of the reduction in ms, or None for a reduction rule or a count of
    levels that the version does not have. A reduction with one level calls the method
    of get_reduction_method(), which every version has."""
    if level_count != 1:
        try:
            return timed(
                graph_object.create_reduction,
                iterations=iterations,
                reduction_rule=reduction_rule,
                level_count=level_count,
            )[0]
        except (AttributeError, TypeError, ValueError):
            # The version has no create_reduction(), no parameter `level_count`,
            # or does not accept this value of `level_count` (such as "auto")
            return None
    reduction_method = get_reduction_method(graph_object)
    try:
        return timed(
            reduction_method,
            iterations=iterations,
            reduction_rule=reduction_rule,
        )[0]
    except ValueError:
        # The version has the parameter, and not this reduction rule
        return None
    except TypeError:
        # A version without the parameter `reduction_rule` has the reduction rule of
        # the pass-through nodes only
        if reduction_rule != "pass_through":
            return None
        return timed(reduction_method, iterations=iterations)[0]


def time_geograph_reduction(geo, iterations, reduction_rule, level_count):
    """The time in ms of the reduction that a geograph builds, or None for a
    reduction rule or a count of levels that the version does not have. A version
    without GeoGraph.create_reduction() reduces with GeoGraph.reduce(), which takes
    the arguments of Graph.reduce()."""
    if not hasattr(geo, "create_reduction"):
        return time_reduce(geo, iterations, reduction_rule, level_count)
    settings = {"iterations": iterations, "reduction_rule": reduction_rule}
    if level_count != 1:
        settings["level_count"] = level_count
    try:
        return timed(geo.create_reduction, **settings)[0]
    except (TypeError, ValueError):
        # The version has no parameter `level_count`, or not this reduction rule
        return None


def read_peak_of_state(net, state_name):
    """Return the peak RSS in MiB of a new process that loads a built-in network
    and builds one reduction state, or None where the peak cannot be read. The
    process of the benchmark cannot give this value: it builds the states one
    after the other, and a reduction takes the memory that the reduction before
    it freed."""
    if memory_read() is None:
        return None
    isolated = ["-I"] if sys.flags.isolated else []
    done = subprocess.run(
        [
            sys.executable,
            *isolated,
            __file__,
            "--peak-of-state",
            net,
            state_name,
        ],
        capture_output=True,
        text=True,
    )
    return float(done.stdout) if done.returncode == 0 else None


def print_peak_of_state(net, state_name):
    """The work of the process that read_peak_of_state starts: load the network,
    build the state, print the peak RSS of this process."""

    geo = load_network(net, 0)
    state = next(state for state in REDUCTION_STATES if state[0] == state_name)
    time_geograph_reduction(geo, *state[1:])
    print(memory_read())


def bench_reduction_state(
    results, net, geo, state, pairs, should_build_hierarchies
):
    """Write the rows of one state of a geograph in the prepare, query and distance
    sections. The geograph builds the reduction of the state, then its hierarchies if
    `should_build_hierarchies`. The queries run between `pairs`, and a network without
    pairs gets no query or distance row. Return False when the version does not have
    the state."""
    name, iterations, reduction_rule, level_count = state
    row = [net, name]
    node_count = len(geo.nodes)
    kept_nodes = node_count
    if iterations:
        before = memory_mark()
        ms = time_geograph_reduction(
            geo, iterations, reduction_rule, level_count
        )
        if ms is None:
            return False
        added = memory_read() - before if before is not None else None
        kept_nodes, kept_edges = reduced_counts(geo.graph_object)
    elif should_build_hierarchies:
        kept_edges = sum(len(edges) for edges in geo.graph)
    # The counts come first, so that every row starts with the same columns
    if iterations or should_build_hierarchies:
        results.cell("prepare", row, "Kept nodes", kept_nodes, "count")
        if kept_edges is not None:
            results.cell("prepare", row, "Kept edges", kept_edges, "count")
        results.cell(
            "prepare",
            row,
            "Node reduction %",
            100 * (node_count - kept_nodes) / node_count,
            "%",
        )
    if iterations:
        results.cell("prepare", row, "Reduce", ms)
        results.cell("prepare", row, "Added", added, unit="MiB")
        if net in NETWORKS and "prepare" in results.sections:
            peak = read_peak_of_state(net, name)
            results.cell("prepare", row, "Peak", peak, unit="MiB")
    if should_build_hierarchies:
        for _, label, method_name in HIERARCHIES:
            # Release 3.6.0 builds a hierarchy on the graph of the geograph
            create = getattr(geo, method_name, None) or getattr(
                geo.graph_object, method_name
            )
            results.cell("prepare", row, f"{label} Prep", timed(create)[0])
    if not pairs or not ({"query", "distance"} & set(results.sections)):
        return True
    # BMSSP runs last: after its queries, the next queries of another algorithm
    # take more time for a while, and each row measures its algorithm alone.
    algorithms = (
        ALGORITHMS
        + [
            hierarchy[:2]
            for hierarchy in HIERARCHIES
            if should_build_hierarchies
        ]
        + [("bmssp", "BMSSP")]
    )
    for section, weight_only, suffix in (
        ("query", False, ""),
        ("distance", True, "|distance"),
    ):
        if section not in results.sections:
            continue
        results.cell(section, row, "Kept nodes", kept_nodes, unit="count")
        for algorithm, label in algorithms:
            # About 1 s per query on the world network: it would double the run
            if algorithm == "bmssp" and net == "world_highways_and_marnet":
                continue
            mean_time(
                results,
                section,
                row,
                label,
                query_calls(geo, pairs, algorithm, weight_only=weight_only),
                f"{net}|{name}|{algorithm}{suffix}",
            )
    return True


def build_western_europe():
    """Return the geograph of WESTERN_EUROPE. Its nodes are the nodes of
    world_highways_and_marnet inside WESTERN_EUROPE_BOX, and its edges are the
    edges between them. Of this graph, the geograph keeps the largest connected
    part, so that a route joins any two of its nodes."""
    from scgraph import GeoGraph

    world = load_network("world_highways_and_marnet", 0)
    nodes, graph = world.nodes, world.graph
    del world
    south, north, west, east = WESTERN_EUROPE_BOX
    # A node outside the box counts as seen, so that no part includes it
    is_seen = [
        not (south <= point[0] <= north and west <= point[1] <= east)
        for point in nodes
    ]
    largest_part = []
    for first_id in range(len(nodes)):
        if is_seen[first_id]:
            continue
        is_seen[first_id] = True
        part, stack = [first_id], [first_id]
        while stack:
            for neighbor_id in graph[stack.pop()]:
                if not is_seen[neighbor_id]:
                    is_seen[neighbor_id] = True
                    part.append(neighbor_id)
                    stack.append(neighbor_id)
        if len(part) > len(largest_part):
            largest_part = part
    largest_part.sort()
    part_id = {world_id: i for i, world_id in enumerate(largest_part)}
    return GeoGraph(
        graph=[
            {
                part_id[neighbor_id]: weight
                for neighbor_id, weight in graph[world_id].items()
                if neighbor_id in part_id
            }
            for world_id in largest_part
        ],
        nodes=[list(nodes[world_id]) for world_id in largest_part],
    )


def bench_grid_hierarchies(results):
    """Section prepare: CH Prep and TNR Prep on an open grid. A grid has many paths
    of equal length: the costly case for a hierarchy."""
    from scgraph import Graph, GridGraph

    print("  - 50x50 grid")
    g = Graph(
        GridGraph(
            x_size=50, y_size=50, blocks=[], add_exterior_walls=True
        ).graph
    )
    row = ["50x50 Open Grid", "Not Reduced"]
    ms, _ = timed(g.create_contraction_hierarchy)
    results.cell("prepare", row, "CH Prep", ms)
    ms, _ = timed(g.create_tnr_hierarchy, num_transit_nodes=20)
    results.cell("prepare", row, "TNR Prep", ms)


def bench_western_europe(results):
    """Sections prepare, query and distance of WESTERN_EUROPE: one level with
    hierarchies, two levels without hierarchies, and automatic levels with
    hierarchies."""
    geo = build_western_europe()
    states = {state[0]: state for state in REDUCTION_STATES}

    def bench(name, should_build_hierarchies):
        return bench_reduction_state(
            results,
            WESTERN_EUROPE,
            geo,
            states[name],
            WESTERN_EUROPE_PAIRS,
            should_build_hierarchies,
        )

    # A version without the star-mesh rule has the pass-through rule
    if not bench("Star-Mesh (Full)", True):
        bench("Pass-Through (Full)", True)
    bench("Star-Mesh, 2 Levels (Full)", False)
    bench("Star-Mesh, Automatic Levels (Full)", True)


def load_network(net, reduce_iterations):
    """The geograph of a built-in network, loaded with `reduce_iterations` of 0 (no
    reduction) or -1 (the default reduction). A version without `reduce_iterations`
    records the default reduction in each load: for 0, the function then drops it.
    """
    from scgraph import GeoGraph

    try:
        return GeoGraph.load_geograph(
            net, cache_dir=CACHE_DIR, reduce_iterations=reduce_iterations
        )
    except TypeError:
        geo = GeoGraph.load_geograph(net, cache_dir=CACHE_DIR)
        if reduce_iterations == 0:
            geo.remove_reduction()
        return geo


def load_reduced_geograph(net):
    """The geograph of a network, loaded and reduced with the default reduction rule."""
    geo = load_network(net, -1)
    try:
        get_reduction_method(geo)(lazy=False)
    except TypeError:
        # A version without the parameter `lazy` reduced the network in the load
        pass
    return geo


def reduced_counts(graph_object):
    """
    Return the counts of the nodes and of the edges that a search runs on.
    With multiple levels, these are the kept nodes of the last level. No public
    attribute gives the edges between them, so the count of edges is None.
    """
    levels = getattr(graph_object, "reduction_level_statistics", [])
    if len(levels) > 1:
        return levels[-1]["kept_node_count"], None
    is_red = graph_object.is_reduced
    rg = graph_object.reduced_graph
    nodes = sum(1 for r in is_red if not r)
    edges = sum(len(rg[i]) for i, r in enumerate(is_red) if not r)
    return nodes, edges


def query_calls(geo, pairs, algorithm, weight_only=False):
    kwargs = {"algorithm_fn": algorithm}
    if algorithm == "a_star":
        kwargs["algorithm_kwargs"] = {"heuristic_fn": geo.haversine}
    get_route = get_route_method(geo)
    if weight_only:
        params = inspect.signature(get_route).parameters
        # The name of the option in the version under test
        for name in ("weight_only", "totals_only", "length_only"):
            if name in params:
                kwargs[name] = True
                break
    return [
        lambda u=u, v=v: get_route(point(u), point(v), **kwargs)
        for u, v in pairs
    ]


def bench_networks(results, networks):
    """Sections load, prepare, query and distance, one network at a time (one copy in memory)."""

    sections = results.sections
    for net in networks:
        print(f"  - {net}")
        marked = memory_mark()
        load_ms, geo = timed(load_network, net, 0)
        n = len(geo.nodes)

        # Time to the first answer: anything built at first use
        u, v = QUERY_PAIRS[net][0] if net in QUERY_PAIRS else FIRST_PAIRS[net]
        first_ms, first_failed = None, 1
        try:
            first_ms, out = timed(
                get_route_method(geo),
                point(u),
                point(v),
                algorithm_fn="dijkstra",
            )
            first_failed = 0
            results.check("load", f"{net}|first", round_length(out["length"]))
        except Exception as error:
            results.check(
                "load", f"{net}|first", f"error: {type(error).__name__}"
            )
        # Peak of the process during load and first query (includes the interpreter)
        peak = memory_read() if marked is not None else None
        # Snap index, built while loading (in Load): built again here, alone
        index_ms = None
        if "load" in sections:
            if hasattr(type(geo), "snap_index"):
                geo.snap_index = None
                index_ms = timed(getattr, geo, "snap_index")[0]
            else:  # 3.6.0: a GeoKDTree
                from geokdtree import GeoKDTree

                index_ms = timed(GeoKDTree, points=geo.nodes)[0]
        # Counted after the peak: reading geo.graph may build a Python copy
        edges = sum(len(e) for e in geo.graph)
        results.cell("load", [net], "Nodes", n, unit="count")
        results.cell("load", [net], "Edges", edges, unit="count")
        results.cell("load", [net], "Load", load_ms)
        results.cell("load", [net], "Index in Load", index_ms)
        results.cell(
            "load", [net], "First query", first_ms, failed=first_failed
        )
        results.cell("load", [net], "Peak", peak, unit="MiB")

        if "prepare" in sections or (
            {"query", "distance"} & set(sections) and net in QUERY_PAIRS
        ):
            from scgraph.utils import has_cpp

            for state in REDUCTION_STATES:
                should_build_hierarchies = net in HIERARCHY_NETWORKS or (
                    state[3] == "auto" and has_cpp()
                )
                bench_reduction_state(
                    results,
                    net,
                    geo,
                    state,
                    QUERY_PAIRS.get(net),
                    should_build_hierarchies,
                )
        del geo
        gc.collect()
        if "load" in sections:
            # A second load, after the rows above: it does not change their memory
            ms, geo = timed(load_reduced_geograph, net)
            results.cell("load", [net], "Load with Reduction", ms)
            del geo
            gc.collect()


def bench_pareto_paths(results):
    """The mean time of get_pareto_routes over the pairs of the scenario, in each
    reduction state. It runs on its own geograph, after every other row. The first
    metric made in a process takes longer, and metrics in memory add to the memory
    of the rows that follow."""

    geo = load_network(PARETO_NETWORK, 0)
    nodes = geo.nodes

    def is_in_toll_zone(node_id):
        # The zones are the squares of a checkerboard, so that the rule reads the
        # coordinates of the node and not its numbering
        latitude, longitude = nodes[node_id]
        cell_ids = math.floor(latitude / TOLL_CELL_DEGREES) + math.floor(
            longitude / TOLL_CELL_DEGREES
        )
        return cell_ids % 2 == 0

    def get_toll(edge):
        is_tolled = is_in_toll_zone(edge["origin_id"]) and is_in_toll_zone(
            edge["destination_id"]
        )
        return TOLL_PER_KM * edge["length"] if is_tolled else 0

    # A version without `get_pareto_routes`, without metrics, or without
    # `edge_weight_fn` gets no row
    get_pareto_routes = get_pareto_method(geo)
    if get_pareto_routes is None:
        return
    try:
        geo.create_metric("hours", **HOURS_METRIC)
        geo.create_metric(
            "tolls", edge_weight_fn=get_toll, off_graph_weight_per_km=0
        )
    except TypeError:
        return
    for state, iterations, reduction_rule, level_count in REDUCTION_STATES:
        if iterations:
            if (
                time_reduce(
                    geo.graph_object, iterations, reduction_rule, level_count
                )
                is None
            ):
                continue
        else:
            get_reduction_method(geo.graph_object)(iterations=0)
        # The call that is not timed builds the reduction for the two metrics
        calls = [
            lambda u=u, v=v: get_pareto_routes(
                point(u), point(v), PARETO_METRICS
            )
            for u, v in QUERY_PAIRS[PARETO_NETWORK]
        ]
        row = [PARETO_NETWORK, state]
        key = f"{PARETO_NETWORK}|{state}|pareto"
        mean_time(results, "query", row, "Pareto Paths", calls, key)


def bench_gridgraphs(results):
    from scgraph import GridGraph

    configs = [
        ("50x50 Open Grid", 50, [], None),
        ("100x100 Open Grid", 100, [], None),
        ("200x200 Open Grid", 200, [], None),
        (
            "100x100 L-Barrier & Shape",
            100,
            [(50, i) for i in range(10, 100)],
            [(0, 0), (0, 1), (1, 0), (1, 1)],
        ),
    ]
    algorithms = [
        ("Dijkstra", {"algorithm_fn": "dijkstra"}),
        (
            "A* Manhattan",
            {"algorithm_fn": "a_star", "heuristic_fn": "manhattan"},
        ),
        ("Buckets", {"algorithm_fn": "dijkstra_buckets"}),
        ("BiBuckets", {"algorithm_fn": "bidirectional_buckets"}),
    ]
    for name, size, blocks, shape in configs:
        print(f"  - {name}")
        ms, grid = timed(
            GridGraph,
            x_size=size,
            y_size=size,
            blocks=blocks,
            shape=shape,
            add_exterior_walls=True,
        )
        results.cell("grid", [name], "Nodes", len(grid.nodes), unit="count")
        results.cell("grid", [name], "Creation", ms)
        orig, dest = {"x": 1, "y": 1}, {"x": size - 2, "y": size - 2}
        get_route = get_route_method(grid)
        for label, kwargs in algorithms:
            call = lambda kw=kwargs: get_route(orig, dest, cache=False, **kw)
            mean_time(results, "grid", [name], label, [call], f"{name}|{label}")


def bench_misc(results):
    try:
        from scgraph.geometry.visvalingam import visvalingam
    except ImportError:  # a commit before the folders of the domains
        from scgraph.helpers.visvalingam import visvalingam

    uf_geo = load_network("us_freeway", 0)
    # Builds anything made at first use, so that it is not timed below
    get_route_method(uf_geo)(*map(point, QUERY_PAIRS["us_freeway"][0]))

    n = 10
    lats = [34.0 + i * 8.0 / n for i in range(n)]
    lons = [-118.0 + i * 33.0 / n for i in range(n)]
    dm_nodes = [{"latitude": a, "longitude": o} for a in lats for o in lons]
    ms, _ = timed(
        get_weight_matrix_method(uf_geo),
        dm_nodes,
        off_graph_circuity=1,
    )
    results.cell(
        "misc",
        ["Weight Matrix (10x10 = 100 points)", "us_freeway"],
        "Time",
        ms,
    )

    orig = {"latitude": 34.0522, "longitude": -118.2437}
    dest = {"latitude": 40.7128, "longitude": -74.0060}
    uf_geo.graph_object.reset_cache()

    def cached():
        return get_route_method(uf_geo)(
            orig, dest, algorithm_fn="cached_shortest_path"
        )

    def hits():
        # A hit takes about 0.1 ms: one garbage collection would decide one call
        for _ in range(HITS):
            out = cached()
        return out

    for label, call, calls in [
        ("Tree Build", cached, 1),
        ("Tree Hit", hits, HITS),
    ]:
        ms, out = timed(call)
        results.cell(
            "misc",
            [f"Cached Shortest Path ({label})", "us_freeway"],
            "Time",
            ms / calls,
        )
        results.check("misc", f"cached|{label}", round_length(out["length"]))

    # A version without metrics has no `create_metric`: its two rows stay empty
    if hasattr(type(uf_geo), "create_metric"):
        # us_freeway has no classes, so every edge gets one weight per km: 100 km/h
        ms, _ = timed(uf_geo.create_metric, "hours", **HOURS_METRIC)
        results.cell(
            "misc",
            ["Create Metric (one weight per km)", "us_freeway"],
            "Time",
            ms,
        )

        def get_route_by_hours():
            return get_route_method(uf_geo)(orig, dest, metric="hours")

        # This call builds the graph of the metric, which is not timed below
        get_route_by_hours()
        ms, out = timed(get_route_by_hours)
        results.cell(
            "misc",
            ["Shortest Path by a Metric", "us_freeway"],
            "Time",
            ms,
        )
        results.check(
            "misc",
            "metric|hours",
            round_length(read_metric_weights(out)["hours"]),
        )

    vis_data = [[i, i % 2 + (i / 10000)] for i in range(10000)]
    visvalingam(vis_data, pct_to_keep=0.1)
    ms, _ = timed(visvalingam, vis_data, pct_to_keep=0.1)
    results.cell(
        "misc",
        ["Visvalingam Line Simplification", "10,000 coordinates"],
        "Time",
        ms,
    )

    # `compare_versions.py` also runs this file with an older scgraph. A version without
    # `select(classes=...)` gets no row
    select = getattr(type(uf_geo), "select", None)
    if not select or "classes" not in inspect.signature(select).parameters:
        return
    # `select` sorts the nodes of a geograph built in memory into the order of a network
    # file. A released network already has this order. This first `select` keeps the whole
    # network and sorts it, so that the row below does not time the sort.
    geograph = build_roads_with_ports(ROAD_NODES_PER_SIDE).select(
        min_node_count_of_component=0
    )
    ms, part = timed(geograph.select, classes=["primary", "road_connector"])
    name = f"{len(geograph.nodes):,} nodes"
    results.cell("misc", ["Select the Primary Roads", name], "Time", ms)
    results.check("misc", "select|nodes", len(part.nodes))


def build_roads_with_ports(side):
    """Build a geograph with classes of roads, which the built-in networks do not have.

    It is a square grid of `side` x `side` road nodes. Every tenth line of the grid is a
    primary road, and the other lines are secondary roads. One road node in 400 has a port
    beside it. An edge of the class `road_connector` joins the port to this node, which is
    on secondary roads only. So a selection of the primary roads must also keep a path of
    secondary roads to each port. The row *Select the Primary Roads* times this selection.
    """
    from scgraph import GeoGraph

    points = [[i * 0.01, j * 0.01] for i in range(side) for j in range(side)]
    graph = [{} for _ in points]
    edge_classes = [{} for _ in points]

    def add_two_way_edge(node_id, other_node_id, edge_class):
        graph[node_id][other_node_id] = graph[other_node_id][node_id] = 1.0
        edge_classes[node_id][other_node_id] = edge_classes[other_node_id][
            node_id
        ] = edge_class

    for i in range(side):
        for j in range(side - 1):
            edge_class = "secondary" if i % 10 else "primary"
            add_two_way_edge(i * side + j, i * side + j + 1, edge_class)
            add_two_way_edge(j * side + i, (j + 1) * side + i, edge_class)
    road_node_count = len(points)
    for i in range(5, side, 20):
        for j in range(5, side, 20):
            points.append([i * 0.01 + 0.001, j * 0.01 + 0.001])
            graph.append({})
            edge_classes.append({})
            add_two_way_edge(i * side + j, len(points) - 1, "road_connector")
    return GeoGraph(
        graph=graph,
        nodes=points,
        node_mode_ids=[
            int(node_id >= road_node_count) for node_id in range(len(points))
        ],
        node_mode_table=[{"name": "road"}, {"name": "port"}],
        class_table=[
            {"name": name, "edge_mode": "road"}
            for name in ("primary", "road_connector", "secondary")
        ],
        edge_classes=edge_classes,
    )


def bench_misc_with_automatic_levels(results):
    """Section misc on WESTERN_EUROPE with automatic levels: the weight matrix
    and the cached shortest path. A version without automatic levels leaves the
    rows empty."""
    geo = build_western_europe()
    if time_geograph_reduction(geo, -1, "star_mesh", "auto") is None:
        return
    # Builds anything made at first use, so that it is not timed below
    get_route_method(geo)(*map(point, WESTERN_EUROPE_PAIRS[0]))

    n = 10
    south, north, west, east = WESTERN_EUROPE_BOX
    lats = [south + 1 + i * (north - south - 2) / n for i in range(n)]
    lons = [west + 1 + i * (east - west - 2) / n for i in range(n)]
    points = [{"latitude": a, "longitude": o} for a in lats for o in lons]
    ms, dm = timed(
        get_weight_matrix_method(geo),
        points,
        off_graph_circuity=1,
    )
    results.cell(
        "misc",
        [
            "Weight Matrix (10x10 = 100 points, Automatic Levels)",
            WESTERN_EUROPE,
        ],
        "Time",
        ms,
    )
    results.check(
        "misc",
        "weight_matrix|Automatic Levels",
        round_length(sum(d for row in dm for d in row if d is not None)),
    )

    orig, dest = map(point, WESTERN_EUROPE_PAIRS[0])
    geo.graph_object.reset_cache(["shortest_path_trees"])

    def cached():
        return get_route_method(geo)(
            orig, dest, algorithm_fn="cached_shortest_path"
        )

    def hits():
        # A hit takes about 0.1 ms: one garbage collection would decide one call
        for _ in range(HITS):
            out = cached()
        return out

    for label, call, calls in [
        ("Tree Build", cached, 1),
        ("Tree Hit", hits, HITS),
    ]:
        ms, out = timed(call)
        results.cell(
            "misc",
            [
                f"Cached Shortest Path ({label}, Automatic Levels)",
                WESTERN_EUROPE,
            ],
            "Time",
            ms / calls,
        )
        results.check(
            "misc",
            f"cached|{label}, Automatic Levels",
            round_length(out["length"]),
        )

    # A later query through get_route spends most of its time outside the tree:
    # it snaps two points and builds the result. This row reads the tree alone,
    # by the method of Graph with its third argument true: the call then builds
    # no path. The versions name this argument weight_only or length_only.
    graph_object = geo.graph_object
    graph_object.reset_cache(["shortest_path_trees"])
    node_count = len(geo.nodes)
    origin_id = 0
    destination_ids = list(
        range(node_count // (2 * HITS), node_count, node_count // HITS)
    )[:HITS]
    graph_object.cached_shortest_path(origin_id, destination_ids[0], True)

    def graph_hits():
        return [
            graph_object.cached_shortest_path(origin_id, destination_id, True)
            for destination_id in destination_ids
        ]

    ms, routes = timed(graph_hits)
    results.cell(
        "misc",
        [
            "Cached Shortest Path of Graph (Tree Hit, Weight Only, "
            "Automatic Levels)",
            WESTERN_EUROPE,
        ],
        "Time",
        ms / HITS,
    )
    results.check(
        "misc",
        "cached|Graph, Tree Hit, Automatic Levels",
        round_length(sum(read_route_weight(route) for route in routes)),
    )

    # The weight matrix in another metric reads the path of each route, so it
    # does not use the kernel of the row Weight Matrix. This row comes last, because
    # create_metric changes the geograph. A version without `get_weight_matrices`
    # or `output_metric` leaves the row empty.
    if hasattr(geo, "get_weight_matrices"):

        def get_hours_of_shortest(pts):
            return geo.get_weight_matrices(
                pts, off_graph_circuity=1, output_metrics=["hours"]
            )["hours"]

    else:
        get_weight_matrix = get_weight_matrix_method(geo)
        if (
            "output_metric"
            not in inspect.signature(get_weight_matrix).parameters
        ):
            return

        def get_hours_of_shortest(pts):
            return get_weight_matrix(
                pts, off_graph_circuity=1, output_metric="hours"
            )

    geo.create_metric("hours", **HOURS_METRIC)
    # Builds anything made at first use, so that it is not timed below
    get_hours_of_shortest(points[:2])
    ms, dm = timed(get_hours_of_shortest, points)
    results.cell(
        "misc",
        [
            "Weight Matrix in Another Metric (10x10 = 100 points, "
            "Automatic Levels)",
            WESTERN_EUROPE,
        ],
        "Time",
        ms,
    )
    results.check(
        "misc",
        "weight_matrix|Another Metric, Automatic Levels",
        round_length(sum(d for row in dm for d in row if d is not None)),
    )


def bench_snap(results):
    """OrderedSnapIndex against GeoKDTree on one network: build, memory, three kinds of query."""
    import ctypes

    from geokdtree import GeoKDTree
    from scgraph.utils import haversine

    geo = load_network(SNAP_NETWORK, 0)

    # Plain lists, as 3.6.0 holds its nodes: GeoKDTree gets the same input in every
    # version, so its column changes only with its package
    nodes = [list(node) for node in geo.nodes]
    builds = {"GeoKDTree": lambda: GeoKDTree(points=nodes)}
    if hasattr(type(geo), "snap_index"):  # 3.6.0 has only GeoKDTree
        # The index that the load built is dropped first: its memory must not serve
        # the build that is measured. Reading the attribute builds the index again,
        # from the coordinates of the network, as at a load
        geo.snap_index = None
        builds["OrderedSnapIndex"] = lambda: geo.snap_index

    indexes = {}
    for label, build in builds.items():
        try:  # ask glibc to give its free memory back: the build cannot reuse it
            ctypes.CDLL(None).malloc_trim(0)
        except (AttributeError, OSError, TypeError):
            pass
        before = memory_mark()
        ms, indexes[label] = timed(build)
        results.cell("snap", ["Build"], label, ms)
        added = memory_read() - before if before is not None else None
        results.cell("snap", ["Memory added by the build"], label, added, "MiB")

    # How to read the node ids of the answer of each call
    ids_of = {
        "closest_idx": lambda answer: [answer],
        "closest_idx_per_quadrant": dict.values,
    }
    for seed, (name, method, (south, north, west, east)) in enumerate(
        SNAP_QUERY_ROWS
    ):
        # One generator per row: its queries do not depend on the rows before it
        draw = random.Random(seed).uniform
        queries = [
            [draw(south, north), draw(west, east)]
            for _ in range(SNAP_QUERIES_PER_ROW)
        ]
        row, km = [f"1,000 queries {name}"], {}
        for label, index in indexes.items():
            query = getattr(index, method)
            # Untimed: the first pass is slower
            list(map(query, queries))
            ms, answers = timed(list, map(query, queries))
            # The check is the sum of the distances to the answers, not their ids: two
            # nodes at one place are the same answer
            km[label] = round_length(
                sum(
                    haversine(q, nodes[i])
                    for q, answer in zip(queries, answers)
                    for i in ids_of[method](answer)
                    if i is not None
                )
            )
            failed = int(km[label] != km["GeoKDTree"])
            ms_per_1000 = ms / SNAP_QUERIES_PER_ROW * 1000
            results.cell("snap", row, label, ms_per_1000, failed=failed)
        results.check("snap", row[0], km["GeoKDTree"])


def build_depot_with_ring(customer_count):
    """A depot with customers on a ring makes large the degree of one node
    whose neighbors are joined."""
    graph = [{customer: 5.0 for customer in range(1, customer_count + 1)}]
    for customer in range(1, customer_count + 1):
        before = customer - 1 if customer > 1 else customer_count
        after = customer + 1 if customer < customer_count else 1
        graph.append({0: 5.0, before: 1.0, after: 1.0})
    return graph


def build_depots_and_customers(depot_count, customer_count):
    """Depots that each serve every customer make large the count of routes
    of two edges between two depots."""
    draw = random.Random(2).randint
    graph = [{} for _ in range(depot_count + customer_count)]
    for depot in range(depot_count):
        for customer in range(depot_count, depot_count + customer_count):
            weight = float(draw(1, 100))
            graph[depot][customer] = graph[customer][depot] = weight
    return graph


def build_clique(node_count):
    """A table of distances between sites, given as a graph, makes large the
    degree of every node."""
    draw = random.Random(1).randint
    graph = [{} for _ in range(node_count)]
    for u in range(node_count):
        for v in range(u + 1, node_count):
            graph[u][v] = graph[v][u] = float(draw(1, 100))
    return graph


def build_scale_free(node_count):
    """A network of air routes makes large the degree of a few nodes among
    many nodes of low degree."""
    rng = random.Random(4)
    graph = [{} for _ in range(node_count)]
    # The list `ends` holds each node once for each of its edges. A new node
    # takes its neighbors at random from `ends`. So a node with more edges has
    # a higher chance to become a neighbor of the new node.
    ends = []
    for u in range(4):
        for v in range(u + 1, 4):
            graph[u][v] = graph[v][u] = 1.0
            ends += [u, v]
    for u in range(4, node_count):
        for v in {rng.choice(ends) for _ in range(3)}:
            graph[u][v] = graph[v][u] = float(rng.randint(1, 100))
            ends += [u, v]
    return graph


def build_line(node_count):
    """A pipeline makes large the node count of one chain and the edge count
    of a route."""
    graph = [{} for _ in range(node_count)]
    for u in range(node_count - 1):
        graph[u][u + 1] = graph[u + 1][u] = 1.0
    return graph


def build_ladder(leg_count):
    """A transport in legs, each by a fast and dear mode or a slow and cheap
    mode, makes large the count of Pareto paths.

    Leg k saves 2 ** k hours by the fast mode, and saves 2 ** k euros by the
    slow mode. So each of the 2 ** leg_count paths is a Pareto path. The
    function returns the graph, the weights of the metrics "hours" and
    "euros", and the point of each node.
    """
    graph, hours, euros, nodes = [{}], {}, {}, [[0.0, 0.0]]
    for leg in range(leg_count):
        start, fast, slow, end = 3 * leg, 3 * leg + 1, 3 * leg + 2, 3 * leg + 3
        graph += [{}, {}, {}]
        middle = leg * 0.01 + 0.005
        nodes += [[0.01, middle], [-0.01, middle], [0.0, (leg + 1) * 0.01]]
        for u, v, hour, euro in [
            (start, fast, 0.0, float(2**leg)),
            (fast, end, 0.0, 0.0),
            (start, slow, float(2**leg), 0.0),
            (slow, end, 0.0, 0.0),
        ]:
            graph[u][v] = graph[v][u] = 1.0
            hours[(u, v)] = hours[(v, u)] = hour
            euros[(u, v)] = euros[(v, u)] = euro
    return graph, hours, euros, nodes


# The operations of the synthetic section. A reduction has the name of its
# state in REDUCTION_STATES.
ONE_LEVEL, TWO_LEVELS = "Star-Mesh (Full)", "Star-Mesh, 2 Levels (Full)"
AUTOMATIC_LEVELS = "Star-Mesh, Automatic Levels (Full)"
REDUCTIONS = [ONE_LEVEL, TWO_LEVELS, AUTOMATIC_LEVELS]
CH_PREP = "CH Prep"
SEARCH_COUNT = 200
SEARCHES = f"{SEARCH_COUNT} Dijkstra Searches, {ONE_LEVEL}"
# SYNTHETIC_GRAPHS lists the graphs of the synthetic section. Each row gives a
# name, a builder, the one argument of the builder, and the operations. This
# argument is the size of the graph, such as a node count or a customer count.
# The sizes keep a run of the section in the C++ build to seconds.
SYNTHETIC_GRAPHS = [
    ("Depot with a ring", build_depot_with_ring, 40_000, REDUCTIONS),
    ("Depot with a ring", build_depot_with_ring, 5_000, [CH_PREP]),
    ("2 depots", partial(build_depots_and_customers, 2), 50_000, [ONE_LEVEL]),
    ("20 depots", partial(build_depots_and_customers, 20), 2_500, REDUCTIONS),
    ("Clique", build_clique, 300, REDUCTIONS),
    ("Clique", build_clique, 100, [CH_PREP]),
    ("Scale-free", build_scale_free, 5_000, [*REDUCTIONS, SEARCHES]),
    ("Line", build_line, 200_000, [ONE_LEVEL, CH_PREP]),
]
LADDER_LEG_COUNT = 10


def bench_synthetic(results):
    """bench_synthetic times each operation of SYNTHETIC_GRAPHS once, each time
    on a new graph. Then it times get_pareto_routes on the graph of
    build_ladder."""
    from scgraph import GeoGraph, Graph

    states = {state[0]: state[1:] for state in REDUCTION_STATES}
    for name, build, size, operations in SYNTHETIC_GRAPHS:
        rows = build(size)
        name = f"{name}, {len(rows):,} nodes"
        print(f"  - {name}")
        for operation in operations:
            graph = Graph([dict(row) for row in rows])
            if operation == CH_PREP:
                ms = timed(graph.create_contraction_hierarchy)[0]
            elif operation == SEARCHES:
                ms = time_reduce(graph, *states[ONE_LEVEL])
                if ms is not None:
                    draw = random.Random(5).randrange
                    pairs = [
                        (draw(size), draw(size)) for _ in range(SEARCH_COUNT)
                    ]
                    ms, routes = timed(
                        list, (graph.dijkstra(u, v) for u, v in pairs)
                    )
                    # A version before 4.0 names the weight of a route `length`
                    weights = [
                        route.get("weight", route.get("length"))
                        for route in routes
                    ]
                    key = f"{name}|{operation}"
                    results.check("synthetic", key, round_length(sum(weights)))
            else:
                ms = time_reduce(graph, *states[operation])
            if ms is None:
                continue
            row = [name, operation]
            results.cell("synthetic", row, "Time", ms)
            if operation in states:
                kept = reduced_counts(graph)[0]
                results.cell("synthetic", row, "Kept nodes", kept, "count")

    name = f"Ladder, {LADDER_LEG_COUNT} legs"
    print(f"  - {name}")
    graph, hours, euros, nodes = build_ladder(LADDER_LEG_COUNT)
    geograph = GeoGraph(graph=graph, nodes=nodes)
    # A version without get_pareto_routes, or without `edge_weights`, gets no row
    get_pareto_routes = get_pareto_method(geograph)
    if get_pareto_routes is None:
        return
    try:
        geograph.create_metric("hours", weight_per_km=1, edge_weights=hours)
        geograph.create_metric("euros", weight_per_km=1, edge_weights=euros)
    except TypeError:
        return

    def time_pareto_paths(operation):
        def find_pareto_paths():
            return get_pareto_routes(
                point(nodes[0]), point(nodes[-1]), ["hours", "euros"]
            )

        # The call that is not timed builds what the first search builds
        find_pareto_paths()
        ms, paths = timed(find_pareto_paths)
        results.cell("synthetic", [name, operation], "Time", ms)
        results.check("synthetic", f"{name}|{operation}", len(paths))

    time_pareto_paths("Pareto Paths, Not Reduced")
    # A version without create_reduction gets no row with a reduction
    if not hasattr(type(geograph), "create_reduction"):
        return
    ms = timed(geograph.create_reduction)[0]
    results.cell("synthetic", [name, f"{ONE_LEVEL}, 2 Metrics"], "Time", ms)
    time_pareto_paths(f"Pareto Paths, {ONE_LEVEL}")


def cpu_model():
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    if platform.system() == "Darwin":
        try:
            return subprocess.run(
                ["sysctl", "-n", "machdep.cpu.brand_string"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
        except (OSError, subprocess.CalledProcessError):
            pass
    return platform.processor() or platform.machine()


def ram_gib():
    try:
        return round(
            os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30, 1
        )
    except (AttributeError, OSError, ValueError):
        return None


def package_version(name):
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def environment(commit):
    from scgraph.utils import has_cpp

    return {
        "commit": commit,
        "backend": "C++" if has_cpp() else "Python",
        "python": platform.python_version(),
        "os": f"{platform.system()} {platform.machine()}",
        "cpu": cpu_model(),
        "ram_gib": ram_gib(),
        "packages": {
            name: package_version(name)
            for name in ["scgraph", "bmsspy", "geokdtree"]
        },
        "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def fmt(value, unit):
    if value is None:
        return "failed" if unit == "ms" else "n/a"
    if unit == "count":
        return f"{value:,}"
    if unit == "MiB":
        return f"{value:,.0f}" if abs(value) >= 0.5 else "0"
    if unit == "%":
        return f"{value:.1f}%"
    if unit == "x":
        return f"{value:.1f}x"
    if value >= 100:
        return f"{value:,.0f}"
    if value >= 10:
        return f"{value:.1f}"
    if value >= 1:
        return f"{value:.2f}"
    return f"{value:.3g}"


TABLES = {
    "load": ("Built-in GeoGraph Loading", ["Network"]),
    "prepare": ("Graph Preparation", ["Network", "State"]),
    "query": ("Shortest Path Queries on GeoGraphs", ["Graph", "State"]),
    "distance": (
        "Distance-Only Queries on GeoGraphs (weight_only=True)",
        ["Graph", "State"],
    ),
    "grid": ("GridGraph Pathfinding & Obstacles", ["Configuration"]),
    "misc": (
        "Specialized Features & Operations",
        ["Feature / Operation", "Input"],
    ),
    "snap": (
        f"Snapping Index against GeoKDTree on {SNAP_NETWORK}",
        ["Measure"],
    ),
    "synthetic": ("Synthetic Graphs", ["Graph", "Operation"]),
}


def against(reference, value, unit):
    """How a value of OrderedSnapIndex compares with the value of GeoKDTree, as a factor."""
    if not reference or not value:
        return "–"
    better, worse = ("less", "more") if unit == "MiB" else ("faster", "slower")
    factor, word = (
        (reference / value, better)
        if value <= reference
        else (value / reference, worse)
    )
    return f"×{factor:.0f} {word}" if factor >= 10 else f"×{factor:.1f} {word}"


def snap_table(rows, geokdtree_version):
    """The snap table of one run: GeoKDTree as the reference, then OrderedSnapIndex and the
    factor between the two. A version without OrderedSnapIndex gets the reference alone.
    """
    with_snap_index = any(
        "OrderedSnapIndex" in values for values in rows.values()
    )
    headers = ["Measure", f"GeoKDTree {geokdtree_version}"]
    if with_snap_index:
        headers += ["OrderedSnapIndex", "OrderedSnapIndex against GeoKDTree"]
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    for (measure,), values in rows.items():
        reference = values["GeoKDTree"]
        out = [f"{measure} ({reference['unit']})"]
        for c in [reference] + (
            [values["OrderedSnapIndex"]] if with_snap_index else []
        ):
            text = fmt(c["value"], c["unit"])
            out.append(
                text + (f" ({c['failed']} failed)" if c["failed"] else "")
            )
        if with_snap_index:
            c = values["OrderedSnapIndex"]
            out.append(against(reference["value"], c["value"], c["unit"]))
        lines.append("| " + " | ".join(out) + " |")
    return lines


def markdown_tables(cells, geokdtree_version):
    lines = []
    for number, section in enumerate(SECTIONS, 1):
        rows, columns = {}, {}
        for (sec, row, column), c in cells.items():
            if sec == section:
                rows.setdefault(row, {})[column] = c
                columns.setdefault(column, c["unit"])
        if not rows:
            continue
        title, row_headers = TABLES[section]
        if section == "snap":
            lines += [f"## {number}. {title}", ""]
            lines += snap_table(rows, geokdtree_version) + [""]
            continue
        if section == "prepare":
            order = [
                "Kept nodes",
                "Kept edges",
                "Node reduction %",
                "Reduce",
                "Added",
                "Peak",
                "CH Prep",
                "TNR Prep",
            ]
            columns = dict(
                sorted(
                    columns.items(),
                    key=lambda item: (
                        order.index(item[0]) if item[0] in order else len(order)
                    ),
                )
            )
        headers = row_headers + [
            (
                f"{col} (ms)"
                if unit == "ms"
                else f"{col} (MiB)" if unit == "MiB" else col
            )
            for col, unit in columns.items()
        ]
        lines += [f"## {number}. {title}", ""]
        lines.append("| " + " | ".join(headers) + " |")
        lines.append("|" + "---|" * len(headers))
        for row, values in rows.items():
            labels = [f"`{row[0]}`" if row[0] in NETWORKS else row[0]]
            labels += list(row[1:])
            out = []
            for col in columns:
                c = values.get(col)
                text = "" if c is None else fmt(c["value"], c["unit"])
                if c and c["failed"] and c["value"] is not None:
                    text += f" ({c['failed']} failed)"
                out.append(text)
            lines.append("| " + " | ".join(labels + out) + " |")
        lines.append("")
    return lines


def run(sections, networks, json_path, commit):
    env = environment(commit)
    print("=" * 80)
    print("scgraph benchmark suite")
    print(
        f"Python {env['python']} | {env['os']} | {env['cpu']}"
        f" | backend: {env['backend']}"
    )
    print("=" * 80)
    results = Results(sections)
    t0 = time.perf_counter()
    if {"load", "prepare", "query", "distance"} & set(sections):
        print("\nNetworks (load, prepare, query, distance)...")
        bench_networks(results, networks)
    if "grid" in sections:
        print("\nGridGraph...")
        bench_gridgraphs(results)
    if "prepare" in sections:
        print("\nHierarchies of a grid...")
        bench_grid_hierarchies(results)
    # Western Europe is a part of the world network. In pure Python, its TNR Prep
    # alone takes minutes, so the C++ build alone measures it.
    has_western_europe = (
        "world_highways_and_marnet" in networks and env["backend"] == "C++"
    )
    if has_western_europe and {"prepare", "query", "distance"} & set(sections):
        print("\nWestern Europe (prepare, query, distance)...")
        bench_western_europe(results)
    if "misc" in sections:
        print("\nSpecialized features...")
        bench_misc(results)
    if has_western_europe and "misc" in sections:
        print("\nWestern Europe, automatic levels (misc)...")
        bench_misc_with_automatic_levels(results)
    if "snap" in sections:
        print("\nSnapping indexes...")
        bench_snap(results)
    if "synthetic" in sections:
        print("\nSynthetic graphs...")
        bench_synthetic(results)
    if "query" in sections and PARETO_NETWORK in networks:
        print("\nPareto paths...")
        bench_pareto_paths(results)
    total = time.perf_counter() - t0

    tables = markdown_tables(results.cells, env["packages"]["geokdtree"])
    print("\n" + "\n".join(tables))
    print(f"Finished in {total:.2f} s")
    if json_path:
        record = {
            "environment": env,
            "sections": sections,
            "networks": networks,
            "total_s": total,
            "cells": [
                {"section": s, "row": list(r), "column": c, **v}
                for (s, r, c), v in results.cells.items()
            ],
            "checks": results.checks,
        }
        Path(json_path).parent.mkdir(parents=True, exist_ok=True)
        Path(json_path).write_text(json.dumps(record, indent=1))
        print(f"Results written to {json_path}")
    elif sections == DEFAULT_SECTIONS and networks == NETWORKS:
        lines = [
            "# scgraph Benchmark Results",
            "",
            f"- **Environment**: Python {env['python']} ({env['os']}), {env['cpu']}",
            f"- **Backend**: {env['backend']}",
            f"- **scgraph**: {env['packages']['scgraph']}"
            + (f" (commit {env['commit']})" if env["commit"] else ""),
            f"- **Date**: {env['date'][:10]}",
            f"- **Total Suite Execution Time**: {total:.2f}s",
            "- **Protocol**: one run; each value is one reading, or the mean over the"
            f" pairs of the row (the cached tree hit: over {HITS} calls), after one"
            f" untimed call; a query row of snap times {SNAP_QUERIES_PER_ROW} queries and"
            " reports the time of 1,000. Compare only with runs on the same machine.",
            "",
        ] + tables
        BENCHMARK_MD_PATH.write_text("\n".join(lines))
        print(f"Markdown written to {BENCHMARK_MD_PATH}")


def load_runs(pattern):
    files = sorted(glob.glob(pattern))
    if not files:
        sys.exit(f"No file matches {pattern}")
    return [json.loads(Path(f).read_text()) for f in files]


def run_times(runs):
    """Per time row: the values of the runs, and the largest failure count."""
    values, failed = {}, {}
    for run_ in runs:
        for c in run_["cells"]:
            key = (c["section"], tuple(c["row"]), c["column"])
            if c["unit"] != "ms":
                continue
            failed[key] = max(failed.get(key, 0), c["failed"])
            values.setdefault(key, [])
            if c["value"] is not None:
                values[key].append(c["value"])
    return values, failed


def median_memory(runs):
    values = {}
    for run_ in runs:
        for c in run_["cells"]:
            if c["unit"] == "MiB" and c["value"] is not None:
                key = (c["section"], tuple(c["row"]), c["column"])
                values.setdefault(key, []).append(c["value"])
    return {k: statistics.median(v) for k, v in values.items()}


def checks_of(runs):
    merged = {}
    for run_ in runs:
        for key, value in run_["checks"].items():
            merged.setdefault(key, set()).add(json.dumps(value))
    for run_ in runs:
        for c in run_["cells"]:
            if c["unit"] == "count":
                key = f"{c['section']}|{'|'.join(c['row'])}|{c['column']}"
                merged.setdefault(key, set()).add(json.dumps(c["value"]))
    return merged


def moves(before, after):
    """The rule of --compare: best and median times both beyond THRESHOLD, same way."""
    best = min(before) / min(after)
    median = statistics.median(before) / statistics.median(after)
    return min(best, median) >= THRESHOLD or max(best, median) <= 1 / THRESHOLD


def memory_moves(before, after):
    return abs(after - before) >= MEMORY_FLOOR and (
        after >= before * MEMORY_THRESHOLD or before >= after * MEMORY_THRESHOLD
    )


def side_by_side(base, head, labels):
    """The tables of benchmark.md for both versions: best time (memory: median)."""
    times_b, _ = run_times(base)
    times_h, _ = run_times(head)
    mem_b, mem_h = median_memory(base), median_memory(head)
    rows, info = {}, {}
    for run_ in (head[0], base[0]):
        for c in run_["cells"]:
            key = (c["section"], tuple(c["row"]))
            if c["unit"] in ("count", "%"):
                info.setdefault(key, {}).setdefault(
                    c["column"], (c["value"], c["unit"])
                )
            elif c["unit"] in ("ms", "MiB") and (c["section"], c["column"]) != (
                "prepare",
                # Mostly noise below 5 MiB, about 0 after the first reduction
                "Added",
            ):
                columns = rows.setdefault(key, [])
                if (c["column"], c["unit"]) not in columns:
                    columns.append((c["column"], c["unit"]))
    lines = []
    reference_states = set()
    for number, section in enumerate(SECTIONS, 1):
        keys = [k for k in rows if k[0] == section]
        if not keys:
            continue
        # A row that only the first version has comes last in `rows`. The sort
        # puts it back with the rows of its network, in the order of the states.
        first_names = list(dict.fromkeys(key[1][0] for key in keys))
        state_ranks = {state[0]: i for i, state in enumerate(REDUCTION_STATES)}
        keys.sort(
            key=lambda key: (
                first_names.index(key[1][0]),
                state_ranks.get(key[1][-1], 0),
            )
        )
        title, row_headers = TABLES[section]
        if section == "snap":
            lines += [f"## {number}. {title}", ""]
            lines += snap_comparison(
                {k[1]: rows[k][0][1] for k in keys},
                (times_b, times_h),
                (mem_b, mem_h),
                labels,
                [
                    r[0]["environment"]["packages"]["geokdtree"]
                    for r in (base, head)
                ],
            )
            lines.append("")
            continue
        info_columns = list(info.get(keys[0], {}))
        measures = {m for k in keys for m in rows[k]}
        single = next(iter(measures)) if len(measures) == 1 else None
        values = (
            [f"{labels[0]} ({single[1]})", f"{labels[1]} ({single[1]})"]
            if single
            else ["Measure", *labels]
        )
        headers = row_headers + info_columns + values + ["Change"]
        lines += [f"## {number}. {title}", ""]
        lines += [
            "| " + " | ".join(headers) + " |",
            "|" + "---|" * len(headers),
        ]
        for key in keys:
            row = key[1]
            lead = [f"`{row[0]}`" if row[0] in NETWORKS else row[0], *row[1:]]
            lead += [
                fmt(*info.get(key, {}).get(c, (None, "n/a")))
                for c in info_columns
            ]
            for column, unit in rows[key]:
                cell = (section, row, column)
                is_reference_state = False
                if unit == "ms":
                    vb, vh = times_b.get(cell) or [], times_h.get(cell) or []
                    # The first version does not have the state of this row:
                    # its time is the time of the reference state. The first
                    # version can lack this state too. The comparison then
                    # reads the reference state of the reference state.
                    reference_row = row
                    while not vb:
                        last_row, reference_row = reference_row, tuple(
                            REFERENCE_STATE_OF_MISSING_STATE.get(part, part)
                            for part in reference_row
                        )
                        if reference_row == last_row:
                            break
                        vb = times_b.get((section, reference_row, column)) or []
                    is_reference_state = bool(vb) and reference_row != row
                    b, h = min(vb, default=None), min(vh, default=None)
                    if b and h:
                        text = (
                            f"×{b / h:.2f} faster"
                            if b >= h
                            else f"×{h / b:.2f} slower"
                        )
                        # A factor only where the rule sees a change: noise reads ≈
                        text = f"**{text}**" if moves(vb, vh) else "≈"
                    else:
                        text = "not in both"
                else:
                    b, h = mem_b.get(cell), mem_h.get(cell)
                    text = (
                        "–"
                        if b is None or h is None or b < 0.5
                        else f"{(h - b) / b:+.0%}"
                    )
                    if b is not None and h is not None and memory_moves(b, h):
                        text = f"**{text}**"
                    elif text != "–":
                        text = "≈"
                measure = [] if single else [f"{column} ({unit})"]
                # A row that one version lacks (OrderedSnapIndex in 3.6.0) reads –, not failed
                b_text, h_text = (
                    fmt(v, unit) if unit != "ms" or cell in times else "–"
                    for v, times in ((b, times_b), (h, times_h))
                )
                if is_reference_state:
                    b_text = f"{fmt(b, unit)} ¹"
                    reference_states.update(set(reference_row) - set(row))
                lines.append(
                    "| "
                    + " | ".join(lead + measure + [b_text, h_text, text])
                    + " |"
                )
                lead = [""] * len(lead)
        lines.append("")
    if reference_states:
        names = " or ".join(f"`{state}`" for state in sorted(reference_states))
        lines += [
            f"¹ {labels[0]} does not have this state. The cell gives the time of"
            f" its {names} row, and the Change column compares with this time.",
            "",
        ]
    totals = [
        statistics.median(r["total_s"] for r in runs) for runs in (base, head)
    ]
    lines.append(
        f"Whole run (median): {labels[0]} {totals[0]:.1f} s,"
        f" {labels[1]} {totals[1]:.1f} s."
    )
    return lines


def snap_comparison(units, times, memory, labels, geokdtree_versions):
    """The snap table of two versions: GeoKDTree as the reference, OrderedSnapIndex in each
    version with its change, and the factor between the second version and GeoKDTree.
    A first version without OrderedSnapIndex, such as 3.6.0, gets no column.

    - `units`: the unit of each row, by row
    - `times`, `memory`: for each version, the run times and the median memory by cell
    - `geokdtree_versions`: the version of the geokdtree package in each version
    """

    def best(version, row, index):
        cell = ("snap", row, index)
        if units[row] == "ms":
            return min(times[version].get(cell) or [], default=None)
        return memory[version].get(cell)

    in_both = any(best(0, row, "OrderedSnapIndex") is not None for row in units)
    headers = ["Measure", f"GeoKDTree {geokdtree_versions[1]}"]
    if in_both:
        headers.append(f"OrderedSnapIndex, {labels[0]}")
    headers.append(f"OrderedSnapIndex, {labels[1]}")
    if in_both:
        headers.append("Change")
    headers.append(f"{labels[1]} against GeoKDTree")
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    for row, unit in units.items():
        reference = best(1, row, "GeoKDTree") or best(0, row, "GeoKDTree")
        b, h = best(0, row, "OrderedSnapIndex"), best(
            1, row, "OrderedSnapIndex"
        )
        change = "–"
        if b and h and unit == "ms":
            cell = ("snap", row, "OrderedSnapIndex")
            factor = (
                f"×{b / h:.2f} faster" if b >= h else f"×{h / b:.2f} slower"
            )
            # A factor only where the rule sees a change: noise reads ≈
            moved = moves(times[0][cell], times[1][cell])
            change = f"**{factor}**" if moved else "≈"
        elif b and h:
            change = f"**{(h - b) / b:+.0%}**" if memory_moves(b, h) else "≈"
        text = lambda value: "–" if value is None else fmt(value, unit)
        out = [f"{row[0]} ({unit})", text(reference)]
        out += [text(b), text(h), change] if in_both else [text(h)]
        lines.append(
            "| " + " | ".join(out + [against(reference, h, unit)]) + " |"
        )
    if geokdtree_versions[0] != geokdtree_versions[1]:
        lines += [
            "",
            f"The geokdtree package is {geokdtree_versions[0]} in {labels[0]} and"
            f" {geokdtree_versions[1]} in {labels[1]}: the reference is the second.",
        ]
    return lines


def compare(base_pattern, head_pattern, labels=None):
    base, head = load_runs(base_pattern), load_runs(head_pattern)
    env_b, env_h = base[0]["environment"], head[0]["environment"]
    for name in ["backend", "cpu", "python"]:
        if env_b[name] != env_h[name]:
            print(f"Warning: {name} differs: {env_b[name]} vs {env_h[name]}")
    for name in ["sections", "networks"]:
        if base[0][name] != head[0][name]:
            print(f"Warning: {name} differ: {base[0][name]} vs {head[0][name]}")
    times_b, failed_b = run_times(base)
    times_h, failed_h = run_times(head)

    # A row moves only if its best time and its median time both move beyond the
    # threshold in the same direction: one lucky or unlucky run does not count
    changed, unchanged, missing = [], 0, []
    for key in sorted(set(times_b) | set(times_h), key=str):
        vb, vh = times_b.get(key) or [], times_h.get(key) or []
        section, row, column = key
        case = f"{section}: {', '.join(row)}, {column}"
        if not vb or not vh:
            b, h = min(vb, default=None), min(vh, default=None)
            missing.append(
                f"{case} (before {fmt(b, 'n/a')}, after {fmt(h, 'n/a')})"
            )
            continue
        if moves(vb, vh):
            best = min(vb) / min(vh)
            median = statistics.median(vb) / statistics.median(vh)
            changed.append((case, min(vb), min(vh), best, median))
        else:
            unchanged += 1

    commit = lambda e: e["commit"] or "?"
    print(
        f"Speed ({len(base)} and {len(head)} interleaved runs, "
        f"{env_h['backend']}, {env_h['cpu']}, {commit(env_b)} → {commit(env_h)}; "
        f"rows whose best and median times both move beyond "
        f"±{(THRESHOLD - 1) * 100:.0f} %; before and after: best times):\n"
    )
    labels = labels or [commit(env_b), commit(env_h)]
    # A busy machine slows a whole series of runs, which the rule cannot see
    for name, runs in zip(labels, (base, head)):
        totals = [r["total_s"] for r in runs]
        if len(totals) > 1 and max(totals) > THRESHOLD * min(totals):
            print(
                f"Warning: the whole-run times of {name} vary by"
                f" ×{max(totals) / min(totals):.2f} ({min(totals):.1f} to"
                f" {max(totals):.1f} s): the machine was probably busy; re-run"
                " before reading the tables.\n"
            )
    if changed:
        print("| Case | Before (ms) | After (ms) | Speedup | Median speedup |")
        print("|---|---|---|---|---|")
        for case, b, h, best, median in changed:
            print(
                f"| {case} | {fmt(b, 'ms')} | {fmt(h, 'ms')} | ×{best:.2f}"
                f" | ×{median:.2f} |"
            )
        print()
    print(f"{unchanged} other rows: no clear change.")

    mem_b, mem_h = median_memory(base), median_memory(head)
    moved, steady = [], 0
    for key in sorted(set(mem_b) & set(mem_h), key=str):
        b, h = mem_b[key], mem_h[key]
        if memory_moves(b, h):
            moved.append((key, b, h, h / b if b else float("inf")))
        else:
            steady += 1
    if moved:
        print("\nMemory (median of the runs; peak RSS of the step, Linux):\n")
        print("| Case | Before (MiB) | After (MiB) | After / before |")
        print("|---|---|---|---|")
        for (section, row, column), b, h, ratio in moved:
            case = f"{section}: {', '.join(row)}, {column}"
            print(f"| {case} | {b:,.0f} | {h:,.0f} | ×{ratio:.2f} |")
        print()
    if mem_b or mem_h:
        print(f"{steady} memory rows: no clear change.")
    for line in missing:
        print(f"Not comparable: {line}")
    # A row that one version lacks is listed above as not comparable
    for key in sorted(set(failed_b) & set(failed_h), key=str):
        if failed_b[key] != failed_h[key]:
            section, row, column = key
            print(
                f"Failures differ: {section}: {', '.join(row)}, {column}: "
                f"{failed_b[key]} → {failed_h[key]}"
            )

    checks_b, checks_h = checks_of(base), checks_of(head)
    common = set(checks_b) & set(checks_h)
    unstable = [
        k for k in common if len(checks_b[k]) > 1 or len(checks_h[k]) > 1
    ]
    differ = sorted(
        k for k in common if checks_b[k] != checks_h[k] and k not in unstable
    )
    lengths = [
        k
        for k in common
        if not k.endswith(("nodes", "edges", "Nodes", "Edges"))
    ]
    if not differ:
        print(
            f"Results identical on all {len(common)} checks ({len(lengths)} routes)."
        )
    else:
        print(f"Results differ on {len(differ)} of {len(common)} checks:")
        for k in differ:
            b, h = sorted(checks_b[k])[0], sorted(checks_h[k])[0]
            print(f"  {k}: {b} → {h}")
    for k in sorted(unstable):
        print(f"Varies between runs of one side: {k}")

    print(
        f"\nTables: best time of the {len(base)} and {len(head)} runs (memory:"
        " median); a change in bold where the rule sees one, ≈ elsewhere.\n"
    )
    print("\n".join(side_by_side(base, head, labels)))


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--only",
        help="comma-separated sections: "
        + ",".join(SECTIONS)
        + " (default: every section but synthetic)",
    )
    parser.add_argument(
        "--networks",
        help="comma-separated networks for load, prepare, query and distance (misc uses"
        " marnet and us_freeway; the rows of Western Europe need"
        " world_highways_and_marnet): " + ",".join(NETWORKS),
    )
    parser.add_argument("--json", help="write the measurements to this file")
    parser.add_argument(
        "--commit", help="commit of the installed scgraph, recorded"
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        metavar=("BASE_GLOB", "HEAD_GLOB"),
        help="compare two sets of --json files: rows that move, then both versions"
        " side by side in the tables of benchmark.md",
    )
    parser.add_argument(
        "--labels",
        nargs=2,
        metavar=("BASE", "HEAD"),
        help="names of the two versions in the --compare tables (default: commits)",
    )
    parser.add_argument(
        "--peak-of-state",
        nargs=2,
        metavar=("NETWORK", "STATE"),
        help="print the peak RSS of this process after it loads NETWORK and builds"
        " STATE; the prepare section starts one such process for each row",
    )
    args = parser.parse_args()
    if args.peak_of_state:
        print_peak_of_state(*args.peak_of_state)
        return
    if args.compare:
        compare(*args.compare, labels=args.labels)
        return

    def pick(text, allowed):
        if not text:
            return list(allowed)
        chosen = [x.strip() for x in text.split(",")]
        unknown = [x for x in chosen if x not in allowed]
        if unknown:
            parser.error(f"unknown: {', '.join(unknown)}")
        return [x for x in allowed if x in chosen]

    run(
        pick(args.only, SECTIONS) if args.only else DEFAULT_SECTIONS,
        pick(args.networks, NETWORKS),
        args.json,
        args.commit,
    )


if __name__ == "__main__":
    main()
