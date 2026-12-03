# scgraph — Developer Guide

<!-- Budget: 200 lines. `.claude/CLAUDE.md` and `AGENTS.md` link to this file. Detail lives in ARCHITECTURE.md, guides/ and pyproject.toml. -->

This guide is for people and for coding agents who change scgraph. *Getting Started* takes a new contributor to a first passing test run. The sections after it are reference: where the code is, how it is built and tested, and the rules of a contribution.

## Project Purpose

`scgraph` is a Python library for shortest path routing on geographic and supply chain networks, with an optional C++ extension. The [README](README.md) gives its features.

> **IMPORTANT — DO NOT RUN A RELEASE CYCLE.** Do not bump versions, generate docs, build distributions, or publish to PyPI. Release steps are owner-only. If you think a release is needed, flag it and stop.

## Getting Started

1. Install Python 3.11 or newer and [uv](https://docs.astral.sh/uv/).
2. Get the code and switch to the `dev` branch: `git clone https://github.com/connor-makowski/scgraph.git`, `cd scgraph`, `git checkout dev`.
3. Install the package and its dev dependencies: `uv sync --extra dev`. This also compiles the C++ extension if a compiler is present. If the root-owned `build/` directory causes a permission error, run `sudo rm -rf build/cp314-cp314-linux_x86_64`, then install again.
4. Run the tests: `uv run pytest`. The tests download the built-in networks, so they need Internet. Expect about 1,400 tests with the C++ extension (about 1,100 in pure Python), in 1 to 2 minutes, all passed or skipped.
5. Check that the C++ extension was built: `uv run python -c "from scgraph.utils import has_cpp; print(has_cpp())"` prints `True`. If it prints `False`, run the verbose build command of *Debugging a C++ build* below. It shows the compiler error.
6. Before each commit, run `uv run utils/prettify.py`, then `uv run nox -s lint`. On a clean checkout, the formatter changes no file. Read *Contribution Workflow* before your first PR.

## Directory Layout (relevant files only)

```
scgraph/
  __init__.py                    # Exports: Graph, CHGraph, TNRGraph, GeoGraph, GridGraph, PathNotFoundError, NegativeCycleError
  graph.py                       # Core Graph class — Dijkstra, Bidirectional Dijkstra, Bellman-Ford, A*, BMSSP, tree ops
  graph_reducer.py               # GraphReducer + @algorithm decorator (chain contraction, path expansion)
  star_triangle_graph_reducer.py, star_mesh_graph_reducer.py, pass_through_graph_reducer.py  # Internal: the three reduction rules, which mark the nodes that reduce() hides: star-triangle (the default), star-mesh (missing edges <= removed) and pass-through (release 3.6)
  errors.py, files.py, geograph_cache.py, coordinates.py, node_modes.py, array_views.py  # Internal: PathNotFoundError and NegativeCycleError; writing, downloading and offline mode of a file; the folders of the cache directory, cache.json and the guard of the savers; a coordinate in degrees and in units of 1e-7 degree; the table of the node modes; list-like views of the arrays of a network file
  geograph.py                    # GeoGraph + LazyGeoGraph — constructor, properties, snapping, validation of nodes, reduce
  geograph_io.py, geograph_networks.py, geograph_modifiers.py, geograph_edges.py, geograph_metrics.py, geograph_reduction.py, geograph_routing.py  # Internal: the mixins of GeoGraph: load and save of files; load, build, list and clear of the networks of scgraph, and the files of the released networks in the cache; edits; edges and their classes; metrics; the reduction that the graph of each metric reads; queries and legs
  edge_classes.py, metrics.py    # Internal: the class of each edge; the record of a metric and how its weights are computed
  node_snapping.py               # The snapping indexes of a GeoGraph (every node, each node mode), the index that a query point snaps with, and the nodes that it joins. Public: OrderedSnapIndex and NodeOrderError of the build
  contraction_hierarchies.py, transit_node_routing.py, alt_landmarks.py  # CHGraph — CH preprocessing and queries; TNRGraph — Transit Node Routing (extends CHGraph); AltLandmarks — ALT landmark tables and unidirectional/bidirectional searches
  grid.py                        # GridGraph — 2D grid pathfinding
  network_file.py                # Reading and writing .scgraph network files (stdlib)
  network_release.py             # The network release that this version of scgraph loads (written by utils/pin_network_release.py)
  network_assembly.py, turn_restrictions.py  # Internal: the graph of a network from the pieces of its ways, for load_from_osm and the pipelines; the nodes that turn restrictions add to a junction, and the forbidden turns of a graph
  built_in_geographs.py          # Internal: the seven networks of release 3.6.0, with their download
  graph_utils.py                 # GraphUtils (validation, path reconstruction) + GraphModifiers
  utils.py, deprecations.py, step_logs.py, array_checks.py  # Distance math, coordinate helpers, has_cpp, the cache directory; internal: deprecation warnings, the log of a step, the checks of a sorted array
  pipelines/                     # One module per buildable network; contract: docstring of __init__.py; guide: README.md
    osm_region_multimodal.py, osm_world_multimodal.py  # Roads, railways, sea lanes and flights of one region (from an OpenStreetMap extract) and of the world (from the planet)
    eurostat_sea_lanes.py        # Sea lanes of Eurostat SeaRoute
    osm_extract_ways.py          # The ways of some classes of one OpenStreetMap extract, by the options of the caller
    network_builder.py           # The runner: build_network_file (download, build, cache); runs with python -m
    derived_networks.py          # derive_network_file: some node modes and a bbox of another network file; runs with python -m
    data/                        # Hub tables: ports, airports, flights and rail terminals (data/README.md)
    steps/                       # step1_osm_sources (the downloads of an OpenStreetMap file), step1_osm_range_streamer, step2_hub_connectors, step2_land_mask, step3_elevation (the elevations of the edges and the nodes), step4_validation_cases (docstring of __init__.py)
  helpers/
    geojson.py, visvalingam.py, douglas_peucker.py, elevation_tiles.py  # GeoJSON parsing; line simplification (Visvalingam-Whyatt, Douglas-Peucker); the elevation gain and loss of each edge, from the AWS Terrain Tiles
    polylines.py, near_nodes.py  # Polylines to a graph: nodes where they end or meet, edges with their shape, the arrays that store the pieces; the nodes near a point
    osm.py, osm_id_filter.py     # The ways and the turn restrictions of an OpenStreetMap file, and the pieces of its ways, for load_from_osm and the pipelines. Public: get_way_direction, select_main_roads, select_main_roads_with_class, HIGHWAY_VALUES; the objects of a sorted list of ids, with a memory that follows the count of the ids
    components.py                # Strongly connected components, and the choice of the ones to keep, for load_from_osm and the pipelines
    hilbert.py, snap_index.py    # Hilbert-curve order of nodes; snapping index, pure-Python version of cpp/src/snap_index.cpp
    edge_selection.py, metric_weights.py, reversed_shapes.py, pareto_paths.py, graph_reduction.py, kept_node_graph.py  # Pure-Python versions of cpp/src/edge_selection.cpp (nodes and edges of some node modes of a file), cpp/src/metric_weights.cpp (weights of a metric from weights per km or as a sum), cpp/src/reversed_shapes.hpp (the shape of a two-way road stored once in a file), cpp/src/pareto_paths.cpp (every Pareto path between two points, for several metrics), cpp/src/graph_reduction.cpp (the reduction of a graph for one metric or more, which a Graph reads after reduce()) and cpp/src/kept_node_graph.cpp (the Pareto paths of a reduced geograph, from a search on the kept nodes of its reduction)
  cpp/
    src/                         # C++ source: csr_graph, graph, graph_utils, graph_reducer, graph_reduction, reduction_sets (header), star_triangle_graph_reducer, star_mesh_graph_reducer, pass_through_graph_reducer, contraction_hierarchies, alt_landmarks,
    │                            #   transit_node_routing, snap_index, edge_selection, metric_weights, pareto_paths, kept_node_graph, coordinates, float4 and reversed_shapes (headers), bmssp (template header), network_assembly (header); pipelines/ (land_mask)
    bindings/                    # nanobind Python/C++ interface: graph_bindings.cpp (graph classes, the reduction of a graph), geograph_bindings.cpp (snapping, node points, edge shapes and their reversed shapes, edge selection, metric weights, Pareto paths on the network and on a reduction), pipelines_bindings.cpp
test/                            # 50+ numbered files NN_module_feature_test.py; conftest.py (session fixtures), helpers.py
utils/
  bench.py, compare_versions.py  # Fast benchmark runner (<30s), outputs benchmark.md; before/after of two git refs with bench.py
  prettify.py, check_import_layers.py  # ruff (unused imports) + black (line-length=80); the layer of each import of scgraph (run by the lint session)
  docs.py                        # Generate pdoc HTML docs — DO NOT RUN (release only)
  draft_network_release.py       # Notes and file list of a network release (run by build_networks.yml)
  pin_network_release.py         # Write scgraph/network_release.py for a published network release
  build_hub_tables.py            # Rebuild the hub tables of scgraph/pipelines/data
  validation_references/         # Scripts that built the validation cases from their published sources
noxfile.py                       # nox sessions: pytest across Python 3.11–3.14 and PyPy 3.11, and lint (ruff, pyrefly, the layers of the imports)
pyproject.toml                   # Package metadata, scikit-build-core config, black + ruff + pytest config
CMakeLists.txt                   # C++ build configuration (nanobind, C++20, -O3)
README.md, guides/, MIGRATING.md, WRITING.md # User documents: the entry page, one guide for each task (with a module that gives it a page of the site), the changes since release 3.6; how to write a text
```

## Development Commands

| Command | What it does |
|---|---|
| `uv run pytest` / `uv run pytest test/NN_*.py` | Run all tests in the local venv or a specific test file |
| `uv run nox` | Run tests (C++ then no-C++) across Python 3.11–3.14 and PyPy 3.11 (no-C++ only), and the lint session |
| `uv run nox -s tests-3.14` | Run both build variants on a single Python version |
| `uv run utils/bench.py` | Run benchmarks (<30s), output `benchmark.md` |
| `python3 utils/compare_versions.py BASE HEAD` | Benchmark two git refs side by side; options in `--help` |
| `uv run utils/prettify.py` | Remove unused imports (ruff), format (black) |
| `uv run nox -s lint` | Check `scgraph` and `test` with ruff, the types of `scgraph` with pyrefly, and the imports of `scgraph` with `utils/check_import_layers.py`. `.github/workflows/tests.yml` runs this session and `tests-3.12` on every pull request |

**Benchmarks** (`utils/bench.py`): Runs timing benchmarks across GeoGraphs, GridGraphs, hierarchical routing, and specialized features, and outputs `benchmark.md`. Its docstring lists the sections (`load`, `reduce`, `query`, `grid`, `hierarchy`, `misc`, `snap`).

## Core Architecture

[ARCHITECTURE.md](ARCHITECTURE.md) explains how scgraph works inside: the data model, the classes, the metrics and the hierarchies (§2), the steps of a geographic query (§3), graph reduction (§4), plugging in an algorithm (§5), caches (§6), the `.scgraph` file (§7). [guides/routing.md](guides/routing.md) gives every algorithm with its use (*Choosing an Algorithm*), and the docstrings give the parameters of the loaders.

### Key Classes

| Class | File | Role |
|---|---|---|
| `Graph` | `graph.py` | A graph of node ids: the algorithms, `reduce()`, the decorator `@Graph.algorithm`, the shortest path trees |
| `GraphReducer` | `graph_reducer.py` | Hides the nodes that a reduction rule marks (`star_triangle_graph_reducer.py`, `pass_through_graph_reducer.py`), reads the reduction that the kernel builds (`helpers/graph_reduction.py`), and expands a path back to the original nodes (ARCHITECTURE.md §4) |
| `GeoGraph`, `LazyGeoGraph` | `geograph.py`, `geograph_*.py`, `node_snapping.py` | A `Graph` (attribute `graph_object`) with a point for each node: snapping, loaders and savers, cache, network builds. It also holds the class of each edge (`edge_classes.py`) and the metrics (`metrics.py`), with one `Graph` for each metric (`get_graph_object`) |
| `CHGraph`, `TNRGraph` | `contraction_hierarchies.py`, `transit_node_routing.py` | Hierarchies built once for fast queries (ARCHITECTURE.md §2, *Trees and Hierarchies*) |
| `GridGraph` | `grid.py` | A 2D grid with obstacles, with 4 or 8 directions |
| `GraphUtils`, `GraphModifiers` | `graph_utils.py` | Input validation and path reconstruction; adding and removing nodes and edges |

Each class has a C++ version in `scgraph/cpp/src/` when the extension is built, except `GeoGraph` and `GridGraph`. The two kernels of `create_metric` have one too (`metric_weights`).

### C++ Extension

Located in `scgraph/cpp/`, compiled via scikit-build-core + nanobind:
- The pure Python implementations in the `.py` files serve as the fallback. `utils/compare_versions.py --backends cpp,python` measures both builds
- Skip C++ build: `SCGRAPH_NO_BUILD=1`. Fail if it cannot be compiled: `SCGRAPH_REQUIRE_CPP=1`. Check the installed build: `scgraph.utils.has_cpp()`. A test run with `SCGRAPH_REQUIRE_PYTHON=1` fails if the extension is installed
- C++20 standard, compiled with `-O3 -DNDEBUG -fno-math-errno -fomit-frame-pointer` (`/O2 /DNDEBUG` with MSVC)
- The C++ build is installed as a copy: after a change, run `uv sync --extra dev --reinstall-package scgraph` before a test run

**Debugging a C++ build:** `pyproject.toml` contains a build fallback (`[[tool.scikit-build.overrides]]`, `if.failed = true`, `wheel.cmake = false`). When C++ compilation fails, `scikit-build-core` silently falls back to building a pure Python wheel, so `uv sync` may appear to succeed while `has_cpp()` returns `False`. To surface the compiler error: `uv sync --extra dev --reinstall-package scgraph -v --config-setting=build.verbose=true`.

## Test Structure

Tests use pytest (`uv run pytest`). Files are in `test/`, named `NN_module_feature_test.py` (zero-padded for ordered display). When adding a new feature, add a corresponding `NN_*_test.py` file. pytest discovers all `*_test.py` files in `test/` automatically.

**Shared infrastructure:**
- `test/conftest.py` — session-scoped fixtures: `marnet`, `us_freeway`, `oak_ridge_maritime`, `north_america_rail`, `world_highways_and_marnet`, `built_in`. The tests download these networks into a temporary cache per session, never the user's. Set `SCGRAPH_CACHE_DIR` to keep the downloads between runs.
- `test/conftest.py` also gives the fixtures `graph_class`, `ch_class` and `tnr_class`. A test of `Graph`, `CHGraph` or `TNRGraph` takes the fixture: it runs with the pure-Python class, then with the C++ class if the extension is built
- `test/helpers.py` — `assert_result(realized, expected)` (`realized` is the result of the call) rounds `length` to 3dp, and ignores `metric_totals` when `expected` has none, before comparing; `needs_the_cpp_extension` marks a test that compares the C++ classes with the pure-Python classes, or that checks the C++ classes alone
- `scgraph/pipelines/steps/step4_validation_cases/` — `validate_network` checks a built network against the cases of `cases/*.csv`: `python -m scgraph.pipelines.network_builder NAME --validate` (add `--local-files-only` to check a network in the cache without a download)

**Rough groupings:** `00` C++ extension check · `01–02` core `Graph` algorithms · `04–11` `GeoGraph` with built-in networks + I/O · `12–14` `GridGraph` · `15–22` specialized (negative cycles, helpers, merge, cache of trees, distance matrix, BMSSP) · `23–31` CH and TNR, save/load, buckets, modifiers, caches · `32–33`, `40–43`, `66` graph reduction · `35–39` CH/TNR edge cases, lazy loading, reduce defaults, bidirectional Dijkstra · `44–47` buckets, origin dicts, static shortest path, dict weights · `48–50` OSMNx, OSM and GeoJSON loaders · `51–61` network builds, `.scgraph` files, snapping index, assembly, land mask, validation, logging, A* search, derived network files, released networks, argument errors · `62–63` classes, metrics, default metric and legs of a `GeoGraph` · `64` turn restrictions · `65` Pareto paths · `67` elevation metrics. `CH` is `CHGraph` and `TNR` is `TNRGraph`. `BMSSP` is the algorithm `bmssp`. A bucket test checks `dijkstra_buckets` or `bidirectional_buckets`. A leg is the line between a query point and its node.

**Test pattern:**
```python
from helpers import assert_result

def test_dijkstra(marnet):  # marnet is a session fixture from conftest.py
    assert_result(
        marnet.get_shortest_path(
            origin_node={"latitude": 30, "longitude": 160},
            destination_node={"latitude": 30, "longitude": -160},
        ),
        {"coordinate_path": [...], "length": 4477.148},
    )
```

**Rules for a new or changed test:**
- **One requirement:** A test states one requirement that a user relies on, through the public API, and runs in both builds (with the C++ extension, and pure Python). A test of one step of a build calls the function of that step, because no public call runs one step alone (`test/54`).
- **Readable alone:** A test names its data, makes one call and checks one result. It has no `if`, and no table of options that change what the test checks. Several short tests are better than one such table.
- **Can fail:** A fix comes with a test that fails without the fix. If a test of the feature exists, add the case to it. `test_reduced_graph_matches_unreduced_graph` in `test/33` is the general test of reduced graphs. Add a new case of reduction there as data. It loops over every pair of nodes, so it is the one test that is not *readable alone*.
- **No clock:** A test does not compare durations. `utils/bench.py` measures speed.
- **Fakes:** A test may replace the download (`requests.get`, or a source URL pointed at a local server). It does not replace a function or a constant of scgraph. A test that compares the two builds may hide the C++ extension from a child process.
- **Tests of release 3.6.0:** They stay as their author wrote them. Change one only for a clear gain in simplicity, speed or coverage, and state the gain in the PR.

## Coding Conventions

- **Line length**: 80 characters (black config in `pyproject.toml`). **Python version**: 3.11+ (use `X | Y` union syntax, `match`, etc.)
- **Formatting and checks**: Always run `uv run utils/prettify.py` then `uv run nox -s lint` before committing. A finding of `ruff`, `pyrefly` or `utils/check_import_layers.py` blocks a PR. The rules and their reasons are in `pyproject.toml`.
- **Names**: A function name starts with a verb (`build_`, `find_`, `select_`, `read_`, `get_`). A function that returns a boolean starts with `is_`, `has_`, `can_` or `should_`.
  - A parameter says what it holds, with its unit (`max_km_between_nodes`), and keeps that name in every function and in the C++ binding. A plural noun (`node_modes`, `classes`, `metrics`) is a list of names, as a parameter and as an attribute. The full description is a list of rows, each a dict that starts with `name`: the name of such a list ends with `_table` (`node_mode_table`), and the constructor and the attribute use the same name. An object is passed only for a thing without a name, such as a pipeline module.
  - Internal names: `_name` in Python, `name_` for C++ members. A test helper that only returns data may be named for that data (`_small_graph`).
- **Ids**: A name that holds an id ends with `_id`, and a collection of ids ends with `_ids` (`origin_id`, `node_mode_ids`). No other word names a position: not `index`, `idx`, `row` or `position`.
  - The id of a thing is its position in the list of the geograph or of the graph that holds it: a node in `nodes`, a node mode in `node_mode_table`, a class in `class_table`, an edge in the arrays of the edges.
  - An id from outside the network is an external id (`external_node_ids`).
- **Types**: Public functions annotate their parameters and their return, with built-in types and `X | Y`. Each kind of value has one form. A number parameter is `float`. A returned length, or a weight inside a graph, is `int | float`. A point is one `[latitude, longitude]` pair, typed `Sequence[float]`. Its latitude and its longitude are its coordinates. A path is `str | os.PathLike`. A buffer of a C++ kernel (memory that Python and C++ both read) is `array | memoryview`. A function is `Callable` (from `collections.abc`). A default of `None` adds `| None`. A value of any type is `object`. A type of an optional dependency is written as a string.
- **Docstrings and comments**: A docstring gives a summary, the parameters and the return. It adds the unit and the constraints, not the type. A new function uses the sections `Args:`, `Returns:` and `Raises:`. A method added to a class of release 3.6.0 keeps the layout of that class, and the docstrings of 3.6.0 stay as they are. A comment gives a reason, in full sentences. It does not tell the history of a change or name an issue.
- **Algorithms**: A file with a new or rewritten algorithm explains it before the code, for a reader who has not seen the issue or the PR. The explanation says what the algorithm answers, how the data is stored, how a run goes and why the result is right. Each of these parts has an example with real values, and the names use the words of the explanation. Model: `scgraph/cpp/src/snap_index.hpp`.
- **Sentences**: Every text (docstring, comment, commit message, issue, PR) uses plain sentences. A sentence has a concrete subject, a verb and an object. It holds one idea in about 20 words. Define a term where it first appears, and keep one word for one thing. [WRITING.md](WRITING.md) gives the rules with examples: read it before you write a text.
- **Exceptions**: Raise a specific type (`ValueError`, `PathNotFoundError`…), never a bare `Exception`. A condition that raises in C++ raises the same type in pure Python.
- **Numbers**: Coordinates stored as integers (1e-7 degree) are converted from 32 bits to 64 bits before any difference or product; distances are computed in `float64`.
- **C++ fallback**: Every algorithm implemented in C++ must have a pure Python equivalent; C++ is opt-in at build time. Where the two functions have the same name, arguments and results, the module that calls the kernel chooses between the C++ and the Python function once, at the top of the module: `try: from scgraph.cpp import compute_x`, then `except ImportError: from scgraph.helpers.x import compute_x`, so the caller has no branch on the build. A module that cannot use this form says why in a comment at the line of its import.
- **Messages**: Use `logging.getLogger(__name__)` for information, `warnings.warn` for what the caller can avoid, and exceptions for errors. Only a command-line entry point prints. A step of a load or of a query logs its counts and its duration with `step_logs.log_step`, at DEBUG. A build of the reduction logs at INFO, because every loader reduces by default (`guides/routing.md`, *Logging*).
- **No new runtime dependencies**: Runtime code must only import stdlib + `geokdtree`, `bmsspy`, `requests`; an optional reader may need an optional extra (`osm`: osmium, a library that reads OpenStreetMap files), imported only when it is called
- **Public API**: The public names are the names of the table *Public API* of the README and of the `__all__` of each module. A name outside them can change without a deprecation. A PR that adds a public name adds it to `__all__` and to the README.
- **No unnecessary abstractions**: Don't create shared helpers unless the same logic appears 3+ times. Remove code that nothing calls. A rule (a check, a default value, a constant or a conversion) is written once, in one module, and the other modules call it; `utils/check_import_layers.py` fails the lint session on an import that goes up a layer.
- **Don't mutate caller-provided arguments**: Make a copy of small inputs (option dicts, lists of blocks, etc.) before modifying them; large graph data may be kept without copying for performance, so say so in the docstring

## Contribution Workflow

- Open an issue first, then one branch and one PR per issue. A PR title states the outcome and ends with its issue number: `Fix … (#N)`. The body says what changes for the user and gives the proof.
- Branches live in this repository (`fix/...`, `perf/...`, `docs/...`, `test/...`) and start from `dev`; PRs target `dev`, never `main`. A contributor without write access works from a fork.
- Never commit directly to `dev` or `main`. Merge PRs with a merge commit (no squash or rebase), so that stacked PRs (PRs that target the branch of another PR) keep their commits, then delete the branch.
- A PR that depends on another open PR targets that PR's branch until it is merged.
- **Documents**: Each fact has one home, and the other documents link to it.
  - The README is the entry page. A guide of `guides/` covers one task.
  - The docstrings are the reference. `ARCHITECTURE.md` explains the inside.
  - No document holds a number that a run or a network release changes.
  - A change to the public API edits its docstring and its guide in the same PR.
  - The docstring of `scgraph/__init__.py` includes the README, the guides and `MIGRATING.md`. So the documentation site shows them on the page of the package.
- `dev` has no users. A file or a name that exists only on `dev` gets no migration code. What release 3.6.0 wrote or exposed must keep working. A parameter of 3.6.0 that loses its effect stays in the signature with the default `None`, and a call that passes it gets a `DeprecationWarning`. Release 4.0 made the breaking changes of `MIGRATING.md`. What 4.0 deprecates is removed in 5.0 at the earliest. `deprecations.warn_deprecated_parameter` gives this warning for a parameter that logging replaces.
- A PR that changes runtime code (`scgraph/`) includes a before → after from `utils/compare_versions.py` on the sections it touches, against its target branch (`--backends cpp,python` if pure-Python code changed). A PR that changes `scgraph/cpp/src/graph.cpp` runs every section: the compiler can make a search slower though its code did not change. A row of the C++ build that gets slower is a fault to correct before the merge.
- `Closes #N` only links and closes issues for PRs into `main`. For a PR into `dev`, also link the issue by hand (the *Development* section at the right of the PR page, or `gh api graphql` with the `addCloseIssueReferences` mutation): the issue then shows the PR but stays open.
- After merging into `dev`, add the `merged in dev` label and the "Next release" milestone to the issue; it is closed when `dev` is merged into `main` (list it with `Closes #N` in that PR). Only the owner merges `dev` into `main` and releases.
- **Network releases**: A network release publishes built networks as the assets of a GitHub release. Only a maintainer pushes its tag, `networks-YYYY.MM.DD` on a commit of `dev` (`-dev.N` for a development release, which is a test release). The guide `scgraph/pipelines/README.md`, Part 3, gives the procedure: the run, the draft, the publication, and `utils/pin_network_release.py`, which pins a network release: it writes into scgraph which release `load_geograph` loads. A release of scgraph pins a network release that is not a development release.

## Release Checklist (owner only — do not execute)

1. Set `version` in `pyproject.toml` (and `uv.lock`) to the release number, dropping the `.devN` suffix, and pin a network release without `-dev` (`utils/pin_network_release.py`)
2. Run `uv run utils/prettify.py`
3. Run `uv run nox` — all sessions must pass
4. Set `VERSION` in `utils/docs.py` to the release number and add the release before it to `OLD_DOC_VERSIONS`, then run `uv run python utils/docs.py` to regenerate docs
5. Merge `dev` into `main`: `build_wheels.yml` drafts the release, and publishing the draft sends the packages to PyPI
6. Right after the release, set the next development version on `dev` with a `.dev0` suffix (PEP 440), e.g. `4.1.0.dev0`
