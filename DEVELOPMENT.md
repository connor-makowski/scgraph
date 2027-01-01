# scgraph — Developer Guide

<!-- Budget: 200 lines and 24,000 bytes. `.claude/CLAUDE.md` and `AGENTS.md` link to this file. Detail lives in ARCHITECTURE.md, guides/ and pyproject.toml. -->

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
scgraph/               # One folder for each domain; the map of imports is in ARCHITECTURE.md §1
  __init__.py          # Public exports: Graph, CHGraph, TNRGraph, GeoGraph, GridGraph, PathNotFoundError, NegativeCycleError
  utils.py             # Public: the distance functions (haversine, cheap_ruler, distance_converter) and has_cpp
  geographs/           # GeoGraph and its mixins: geograph.py, geograph_arrays.py (the one constructor), geograph_io.py (loaders and savers), geograph_networks.py, geograph_metrics.py, ...
  search/              # Graph (graph.py, graph_backend.py), graph_reducer.py, reduction_rules.py, contraction_hierarchies.py, transit_node_routing.py, grid.py, pareto_paths.py, pareto_gaps.py, bmssp_search.py
  network_model/       # network_file.py (.scgraph I/O), node_modes.py, edge_classes.py, elevations.py (the rules of the elevations), turn_restrictions.py, array_views.py, network_zones.py (the zones file), zone_reduction.py (the reduced graph of a zone)
  network_assembly/    # assembly.py (pieces to arrays, node order), network_selection.py (select), paths_to_hubs_and_ferries.py (the hubs and the ferries of a part), network_joining.py (join), zone_joining.py (the zones of an area or of a route), region_merging.py (merge the networks of several regions into one), edge_selection.py, polylines.py
  sources/             # osm/ (reader, classes, travel profiles, way filter, cut of the ways at the border of a region), geojson.py, osmnx.py, elevation_tiles.py
  metrics/, snapping/  # metric.py, metric_weights.py, reference_tables.py (published speeds, hours and CO2); node_snapping.py, snap_index.py
  network_distribution/  # network_release.py (the pinned release), released_files.py and released_zones.py (downloads), built_in_geographs.py (3.6 networks), cache_directory.py
  geometry/, infrastructure/  # Coordinates, distances, Hilbert order, line simplification; files, step logs, deprecations, checks of arguments, read-only values
  pipelines/           # Buildable networks and build steps (steps/); runner: network_builder.py, command line: __main__.py; guide: README.md
  cpp/
    src/               # C++20 graph classes and kernels (mirroring the pure-Python kernels of the domain folders); pipelines/ (land_mask)
    bindings/          # nanobind bindings: graph_bindings.cpp, geograph_bindings.cpp, pipelines_bindings.cpp
hub_tables/            # The hub tables that the multimodal pipelines download
test/                  # Numbered pytest files NN_module_feature_test.py; conftest.py (fixtures), helpers.py
utils/                 # bench.py, compare_versions.py, prettify.py, check_domain_imports.py, check_document_snippets.py, extract_readme_figures.py, pin_network_release.py, draft_network_release.py, build_hub_tables.py, build_sea_lane_corrections.py, check_world_streets.py, docs.py (release only)
noxfile.py, pyproject.toml, CMakeLists.txt  # Test and lint sessions; package, build and lint config; C++20 build
README.md, ARCHITECTURE.md, guides/, MIGRATING.md, WRITING.md  # User and developer docs
```

## Development Commands

| Command | What it does |
|---|---|
| `uv run pytest` / `uv run pytest test/NN_*.py` | Run all tests in the local venv or a specific test file |
| `uv run nox` | Run tests (C++ then no-C++) across Python 3.11–3.15 and PyPy 3.11 (no-C++ only), and the lint session |
| `uv run nox -s tests-3.14` | Run both build variants on a single Python version |
| `uv run utils/bench.py` | Run timing benchmarks (about 40 s) and write `benchmark.md`. Sections in its docstring: `load`, `prepare`, `query`, `distance`, `grid`, `misc`, `snap`, and `synthetic` with `--only` |
| `python3 utils/compare_versions.py BASE HEAD` | Benchmark two git refs side by side. `WORKTREE` stands for the files of the checkout, with uncommitted changes and untracked files; options in `--help` |
| `uv run utils/prettify.py` | Remove unused imports (ruff), format (black) |
| `uv run nox -s lint` | Check `scgraph` and `test` with ruff, the types of `scgraph` with pyrefly, the imports of `scgraph` with `utils/check_domain_imports.py`, the snippets of the documents with `utils/check_document_snippets.py`, and the figures of the README with `utils/extract_readme_figures.py --check`. `.github/workflows/tests.yml` runs this session and `tests-3.12` on every pull request |

## Core Architecture

[ARCHITECTURE.md](ARCHITECTURE.md) explains how scgraph works inside: the domain folders (§1), the data model, the network arrays, the selection and the join, the classes, the metrics and the hierarchies (§2), the steps of a geographic query (§3), graph reduction (§4), plugging in an algorithm (§5), caches (§6), the `.scgraph` file (§7). [guides/routing.md](guides/routing.md) gives every algorithm with its use (*Choosing an Algorithm*), and the docstrings give the parameters of the loaders.

### Key Classes

| Class | File | Role |
|---|---|---|
| `Graph` | `search/graph.py`, `search/graph_backend.py` | A graph of node ids: the algorithms, `create_reduction()`, the decorator `@Graph.algorithm`, the shortest path trees |
| `GraphReducer` | `search/graph_reducer.py` | Hides the nodes that a reduction rule marks (`search/node_marking.py` runs the test of the rule from `search/reduction_rules.py`), reads the reduction that the kernel builds (`search/graph_reduction.py`), and expands a path back to the original nodes (ARCHITECTURE.md §4) |
| `GeoGraph`, `LazyGeoGraph` | `geographs/` | A `Graph` (attribute `graph_object`) with a point for each node: snapping, loaders and savers, `select`, `join`, elevations, network builds. Every loader calls `_from_network_arrays` (ARCHITECTURE.md §2). It holds the class of each edge (`network_model/edge_classes.py`) and the metrics (`metrics/metric.py`), with one `Graph` for each metric |
| `CHGraph`, `TNRGraph` | `search/contraction_hierarchies.py`, `search/transit_node_routing.py` | Read-only hierarchies built once for fast queries (ARCHITECTURE.md §2, *Trees and Hierarchies*) |
| `GridGraph` | `search/grid.py` | A 2D grid with obstacles, with 4 or 8 directions |
| `GraphUtils`, `GraphModifiers` | `search/graph_utils.py` | Input validation and path reconstruction; adding and removing nodes and edges |

Each class has a C++ version in `scgraph/cpp/src/` when the extension is built, except `GeoGraph` and `GridGraph`. The two kernels of `create_metric` have one too (`metric_weights`).

### C++ Extension

Located in `scgraph/cpp/`, compiled via scikit-build-core + nanobind:
- The pure Python implementations in the `.py` files serve as the fallback. `utils/compare_versions.py --backends cpp,python` measures both builds
- Skip C++ build: `SCGRAPH_NO_BUILD=1`. Fail if it cannot be compiled: `SCGRAPH_REQUIRE_CPP=1`. Check the installed build: `scgraph.utils.has_cpp()`. A test run with `SCGRAPH_REQUIRE_PYTHON=1` fails if the extension is installed
- A kernel shares its independent tasks between threads with `run_tasks_on_threads` (`cpp/src/tasks_on_threads.hpp`). Its result must not depend on the count of threads
- C++20 standard, compiled with `-O3 -DNDEBUG -fno-math-errno -fomit-frame-pointer` (`/O2 /DNDEBUG` with MSVC)
- The C++ build is installed as a copy: after a change, run `uv sync --extra dev --reinstall-package scgraph` before a test run

**Debugging a C++ build:** `pyproject.toml` contains a build fallback (`[[tool.scikit-build.overrides]]`, `if.failed = true`, `wheel.cmake = false`). When C++ compilation fails, `scikit-build-core` silently falls back to building a pure Python wheel, so `uv sync` may appear to succeed while `has_cpp()` returns `False`. To surface the compiler error: `uv sync --extra dev --reinstall-package scgraph -v --config-setting=build.verbose=true`.

## Test Structure

Tests use pytest (`uv run pytest`). Files are in `test/`, named `NN_module_feature_test.py` (zero-padded for ordered display). When adding a new feature, add a corresponding `NN_*_test.py` file. pytest discovers all `*_test.py` files in `test/` automatically.

**Shared infrastructure:**
- `test/conftest.py` — session-scoped fixtures: `marnet`, `us_freeway`, `oak_ridge_maritime`, `north_america_rail`, `world_highways_and_marnet`, `built_in`. The tests download these networks into a temporary cache per session, never the user's. Set `SCGRAPH_CACHE_DIR` to keep the downloads between runs.
- `test/conftest.py` also gives the fixtures `graph_class`, `ch_class` and `tnr_class`. A test of `Graph`, `CHGraph` or `TNRGraph` takes the fixture: it runs with the pure-Python class, then with the C++ class if the extension is built
- `test/helpers.py` — `assert_result(realized, expected)` (`realized` is the result of the call) rounds `length` and `weight` to 3dp, and ignores `metric_weights` when `expected` has none, before comparing; `needs_the_cpp_extension` marks a test that compares the C++ classes with the pure-Python classes, or that checks the C++ classes alone
- `scgraph.pipelines.validate_network` (implemented in `scgraph/pipelines/steps/step4_validation_cases/`) checks the geograph of a built network against the cases of `cases/*.csv`: `python -m scgraph.pipelines NAME --validate` (add `--offline` to check a network in the cache without a download)

**Test models:** `test/63_geograph_default_metric_test.py` shows a `GeoGraph` test file. `test/58_a_star_search_test.py` shows a `graph_class` test file that runs in both builds.

**Rules for a new or changed test:**
- **One requirement:** A test states one requirement that a user relies on, through the public API, and runs in both builds (with the C++ extension, and pure Python). A test of one step of a build calls the function of that step, because no public call runs one step alone (`test/54`).
- **Readable alone:** A test names its data, makes one call and checks one result. It has no `if`, and no table of options that change what the test checks. Several short tests are better than one such table.
- **Can fail:** A fix comes with a test that fails without the fix. If a test of the feature exists, add the case to it. `test_reduced_graph_matches_unreduced_graph` in `test/33` is the general test of reduced graphs. Add a new case of reduction there as data. It loops over every pair of nodes, so it is the one test that is not *readable alone*.
- **No clock:** A test does not compare durations. `utils/bench.py` measures speed.
- **Fakes:** A test may replace the download (`requests.get`, or a source URL pointed at a local server). It does not replace a function or a constant of scgraph. A test that compares the two builds may hide the C++ extension from a child process.
- **Tests of release 3.6.0:** They stay as their author wrote them. Change one only for a clear gain in simplicity, speed or coverage, and state the gain in the PR.

## Coding Conventions

- **Line length**: 80 characters (black config in `pyproject.toml`). **Python version**: 3.11+ (use `X | Y` union syntax, `match`, etc.)
- **Formatting and checks**: Always run `uv run utils/prettify.py` then `uv run nox -s lint` before committing. A finding of `ruff`, `pyrefly`, `utils/check_domain_imports.py` or `utils/check_document_snippets.py` blocks a PR. The rules and their reasons are in `pyproject.toml`.
- **Names**: A function name starts with a verb (`build_`, `find_`, `select_`, `read_`, `get_`). A function that returns a boolean starts with `is_`, `has_`, `can_` or `should_`. A function that acts and tells whether it could act starts with `try_to_` (`try_to_join_node_to_chains_of_its_neighbors`).
  - A parameter says what it holds, with its unit (`max_km_between_nodes`), and keeps that name in every function and in the C++ binding. A plural noun (`node_modes`, `classes`, `metrics`) is a list of names, as a parameter and as an attribute. The full description is a list of rows, each a dict that starts with `name`: the name of such a list ends with `_table` (`node_mode_table`), and the constructor and the attribute use the same name. An object is passed only for a thing without a name, such as a pipeline module.
  - Internal names: `_name` in Python, `name_` for C++ members. A test helper that only returns data may be named for that data (`_small_graph`).
  - A name of several nouns says how they relate. `of` means that the second thing has the first: a chain has a node count, so `node_count_of_chain`. Another relation takes its own word: `in`, `to`, `from`, `for`, `by`, `with`, `between` (`routes_to_the_boundary`, `searches_in_chain`, `count_common_ids_with`). Two nouns side by side are enough when the first is the object or the kind of the second (`node_marking`, `chain_limit`). A call reads as a phrase: when an argument is the second thing of the relation, the name ends with the word (`in_neighbor_ids_of(node_id)`, `copy_ids_to(destination)`).
  - A class that does a work is named for the work (`NodeMarking`). A plural noun names a class only when the class holds these things (`NodeCountsOfChains`).
- **Ids and indexes**: An id names a thing of the network: a node, an edge, a chain. A name that holds an id ends with `_id`, and a collection of ids ends with `_ids` (`origin_id`, `node_mode_ids`).
  - scgraph sets the id of a thing to its position in the list of the geograph or of the graph that holds it: a node in `nodes`, a node mode in `node_mode_table`, a class in `class_table`, an edge in the arrays of the edges. A kept node of a reduced graph has an id in the reduced graph and an id in the original graph. A position in any other array is an index. The position of a point in the sorted copy of `SnapIndex` is an example.
  - An id from outside the network is an external id (`external_node_ids`).
  - An index is a place in one array of the code, with no meaning outside the module that holds this array. Its name says `index` and names the array (`index_of_each_node_in_the_reduced_node_ids_of_its_chain`). No other word names a place: not `idx`, `row`, `position` or `offset`. `closest_idx` and `closest_idx_per_quadrant` keep the names of `geokdtree`, and the GeoJSON keys `origin_idx` and `destination_idx` keep the file format of 3.6.0.
- **Types**: Public functions annotate their parameters and their return, with built-in types and `X | Y`. Each kind of value has one form. A number parameter is `float`. A returned length, or a weight inside a graph, is `int | float`. A point is one `(latitude, longitude)` pair. scgraph returns it as a tuple, typed `tuple[float, float]`, and a parameter also takes a list, typed `Sequence[float]`. Its latitude and its longitude are its coordinates. A path is `str | os.PathLike`. A buffer of a C++ kernel (memory that Python and C++ both read) is `array | memoryview`. A function is `Callable` (from `collections.abc`). A default of `None` adds `| None`. A value of any type is `object`. A type of an optional dependency is written as a string.
- **Docstrings and comments**: A docstring gives a summary, the parameters and the return. It adds the unit and the constraints, not the type. A new function uses the sections `Args:`, `Returns:` and `Raises:`. A method added to a class of release 3.6.0 keeps the layout of that class, and the docstrings of 3.6.0 stay as they are. A comment gives a reason, in full sentences. It does not tell the history of a change or name an issue.
- **Algorithms**: A file with a new or rewritten algorithm explains it before the code, for a reader who has not seen the issue or the PR. The explanation says what the algorithm answers, how the data is stored, how a run goes and why the result is right. Each of these parts has an example with real values, and the names use the words of the explanation. Model: `scgraph/cpp/src/snap_index.hpp`.
- **Sentences**: Every text (docstring, comment, commit message, issue, PR) uses plain sentences. A sentence has a concrete subject, a verb and an object. It holds one idea in about 20 words. Define a term where it first appears, and keep one word for one thing. [WRITING.md](WRITING.md) gives the rules with examples: read it before you write a text.
- **Exceptions**: Raise a specific type (`ValueError`, `PathNotFoundError`…), never a bare `Exception`. A condition that raises in C++ raises the same type in pure Python.
- **Numbers**: Coordinates stored as integers (1e-7 degree) are converted from 32 bits to 64 bits before any difference or product; distances are computed in `float64`.
- **C++ fallback**: Every algorithm implemented in C++ must have a pure Python equivalent; C++ is opt-in at build time. Where the two functions have the same name, arguments and results, the module that calls the kernel chooses between the C++ and the Python function once, at the top of the module: `try: from scgraph.cpp import compute_x`, then `except ImportError: from scgraph.<folder>.x import compute_x`, where the pure-Python module is in the folder of its domain, so the caller has no branch on the build. A module that cannot use this form says why in a comment at the line of its import.
- **Messages**: Use `logging.getLogger(__name__)` for information, `warnings.warn` for what the caller can avoid, and exceptions for errors. Only a command-line entry point prints. A step of a load or of a query logs its counts and its duration with `step_logs.log_step`, at DEBUG. A build of the reduction logs at INFO, because every loader reduces by default (`guides/routing.md`, *Logging*). A download of zones and the build of the geograph of a `GeoGraphByZones` log at INFO too.
- **No new runtime dependencies**: Runtime code must only import stdlib + `geokdtree`, `requests`. An optional feature may need an optional extra, imported only when it is called: `osm` (osmium, a library that reads OpenStreetMap files) for a reader, `bmssp` (bmsspy) for `Graph.bmssp`
- **Public API**: The public names are the names of the table of [guides/public_api.md](guides/public_api.md) and of the `__all__` of each module. A name outside them can change without a deprecation. A PR that adds a public name adds it to `__all__` and to that table.
- **No unnecessary abstractions**: Don't create shared helpers unless the same logic appears 3+ times. Remove code that nothing calls. A rule (a check, a default value, a constant or a conversion) is written once, in one module, and the other modules call it.
- **Domain folders**: A new module goes into the folder of its domain. `utils/check_domain_imports.py` fails the lint session on an import that the map of ARCHITECTURE.md §1 does not allow. The map has no exception.
- **Immutable values**: A value that two owners share is immutable. An object converts the mutable input of a caller once, when it receives it. A method that returns a part of the state of its object returns an immutable value or a read-only view. It does not return a copy at each call, and a docstring does not replace this protection. A local value, a new result and the graph that a user edits stay mutable. Large graph data may be kept without a conversion: the docstring then says so. `infrastructure/read_only_values.py` gives a list and a dict that refuse every change

## Contribution Workflow

- Open an issue first, then one branch and one PR per issue. A PR title states the outcome and ends with its issue number: `Fix … (#N)`. The body says what changes for the user and gives the proof.
- Branches live in this repository (`fix/...`, `perf/...`, `docs/...`, `test/...`) and start from `dev`; PRs target `dev`, never `main`. A contributor without write access works from a fork.
- Never commit directly to `dev` or `main`. Merge PRs with a merge commit (no squash or rebase), so that stacked PRs (PRs that target the branch of another PR) keep their commits, then delete the branch.
- A PR that depends on another open PR targets that PR's branch until it is merged.
- **Documents**: Each fact has one home, and the other documents link to it.
  - The README is the entry page. A guide of `guides/` covers one task.
  - Each figure of the README is the output of a tagged cell of a notebook of `examples/`. `utils/extract_readme_figures.py` copies it into `static/`.
  - A link of the README to a file of the repository is relative, so each branch on GitHub shows its own files. The build of the package and `utils/docs.py` complete these links for PyPI and for the documentation site.
  - The docstrings are the reference. `ARCHITECTURE.md` explains the inside.
  - No document holds a number that a run or a network release changes.
  - A change to the public API edits its docstring and its guide in the same PR.
  - The docstring of `scgraph/__init__.py` includes the README, the guides and `MIGRATING.md`. So the documentation site shows them on the page of the package.
- `dev` has no users. A file or a name that exists only on `dev` gets no migration code. What release 3.6.0 wrote or exposed must keep working, except a parameter that loses its effect. This parameter is removed, and `MIGRATING.md` says what to write in its place. When a parameter after it could get its value by position, that parameter becomes keyword-only. Release 4.0 made the breaking changes of `MIGRATING.md`. What 4.0 deprecates is removed in 5.0 at the earliest.
- A PR that changes runtime code in `scgraph/` includes a before → after from `utils/compare_versions.py`. It compares the PR with its target branch, on each benchmark section that runs the changed code. If the PR changes pure-Python code, the run passes `--backends cpp,python`. A PR that changes `scgraph/cpp/src/graph.cpp` runs every section. The reason is that the compiler can make a search slower even when the code of the search did not change. The built-in networks keep some numbers small, such as the neighbors of a node, the one-way edges and the count of Pareto paths. When the cost of a change grows with such a number, the before → after includes the section `synthetic`. The PR adds a graph to it if no graph makes this number large. A row of the C++ build that gets slower is a fault to correct before the merge.
- `Closes #N` only links and closes issues for PRs into `main`. For a PR into `dev`, also link the issue by hand. Use the *Development* section at the right of the PR page, or the `addCloseIssueReferences` mutation of `gh api graphql`. The issue then shows the PR but stays open.
- After merging into `dev`, add the `merged in dev` label and the "Next release" milestone to the issue; it is closed when `dev` is merged into `main` (list it with `Closes #N` in that PR). Only the owner merges `dev` into `main` and releases.
- **Network releases**: A network release publishes built networks as the assets of a GitHub release. Only a maintainer pushes its tag, `networks-YYYY.MM.DD` on a commit of `dev` (`-dev.N` for a development release, which is a test release). Part 3 of the guide `scgraph/pipelines/README.md` gives the procedure: the run, the draft, the publication and the pin. `utils/pin_network_release.py` pins a network release. It writes into scgraph which release `load_geograph` loads. A release of scgraph pins a network release that is not a development release.

## Release Checklist (owner only — do not execute)

1. Set `version` in `pyproject.toml` (and `uv.lock`) to the release number, dropping the `.devN` suffix, and pin a network release without `-dev` (`utils/pin_network_release.py`)
2. Run `uv run utils/prettify.py`
3. Run `uv run nox` — all sessions must pass
4. Set `VERSION` in `utils/docs.py` to the release number and add the release before it to `OLD_DOC_VERSIONS`, then run `uv run python utils/docs.py` to regenerate docs
5. Merge `dev` into `main`: `build_wheels.yml` drafts the release, and publishing the draft sends the packages to PyPI
6. Right after the release, set the next development version on `dev` with a `.dev0` suffix (PEP 440), e.g. `4.1.0.dev0`
