"""Check that each module of `scgraph` imports only the domains that its domain may import.

A domain is a folder of `scgraph/`, such as `search` or `network_model`. The folder of a
module is its domain. A module at the root of the package (`scgraph/__init__.py`,
`scgraph/utils.py`) and a module named `__main__` are entry points: users import or run
them, and they may import every domain.

`MAY_IMPORT` gives, for each domain, the other domains that its modules may import.
Every module may also import its own domain and `infrastructure`. For example, a module
of `metrics` may import `network_model`, `geometry` and `infrastructure`, and nothing
else. A module of a domain never imports an entry point.

The script reads every `import` of every module under `scgraph/` with `ast`, at the top
of the file and inside functions. It prints each import that breaks the map, and exits
with 1 if one of them is not in `EXCEPTIONS`. A folder that is not in `MAY_IMPORT` is a
failure too: give it a line there. The script does not check an import under
`TYPE_CHECKING`, nor an import of `scgraph.cpp`.

Run it from the root of the repository: `python utils/check_domain_imports.py`.
"""

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "scgraph"

ENTRY_POINTS = "entry points"

MAY_IMPORT = {
    "infrastructure": set(),
    "geometry": set(),
    "search": set(),
    "network_distribution": {"network_model"},
    "network_model": {"geometry", "search"},
    "metrics": {"network_model", "geometry"},
    "snapping": {"network_model", "geometry"},
    "network_assembly": {"network_model", "geometry", "search"},
    "sources": {
        "network_assembly",
        "network_model",
        "network_distribution",
        "geometry",
    },
    "pipelines": {
        "sources",
        "network_assembly",
        "network_model",
        "network_distribution",
        "geometry",
        "search",
    },
    "geographs": {
        "pipelines",
        "sources",
        "network_assembly",
        "snapping",
        "metrics",
        "network_model",
        "network_distribution",
        "search",
        "geometry",
    },
}

# The imports that break the map and wait for their fix: (importing module, imported
# module), both below `scgraph`, and an empty string for the package itself. Each entry
# is a fault, and the list must become empty.
EXCEPTIONS: set[tuple[str, str]] = {
    ("geographs.geograph", ""),
    ("geographs.geograph", "utils"),
    ("geographs.geograph_io", ""),
    ("geographs.geograph_io", "utils"),
    ("geographs.geograph_metrics", ""),
    ("geographs.geograph_metrics", "utils"),
    ("geographs.geograph_modifiers", ""),
    ("geographs.geograph_modifiers", "utils"),
    ("geographs.geograph_networks", "utils"),
    ("geographs.geograph_reduction", "utils"),
    ("geographs.geograph_routing", "utils"),
    ("geometry.near_nodes", "utils"),
    ("metrics.metric", "utils"),
    ("network_assembly.assembly", "sources.elevation_tiles"),
    ("network_assembly.assembly", "utils"),
    ("network_assembly.polylines", "utils"),
    ("network_distribution.cache_directory", "utils"),
    ("network_model.network_file", "network_assembly.edge_selection"),
    ("network_model.network_file", "sources.elevation_tiles"),
    ("network_model.node_modes", "utils"),
    ("pipelines", "geographs.geograph_networks"),
    ("pipelines", "utils"),
    ("pipelines.eurostat_sea_lanes", "utils"),
    ("pipelines.network_builder", "geographs.geograph"),
    ("pipelines.network_builder", "utils"),
    ("pipelines.osm_extract_ways", "geographs.geograph"),
    ("pipelines.osm_region_multimodal", "snapping.node_snapping"),
    ("pipelines.osm_world_multimodal", "utils"),
    ("pipelines.steps.step2_hub_connectors", "utils"),
    ("pipelines.steps.step2_land_mask", "utils"),
    ("pipelines.steps.step3_elevation", ""),
    ("pipelines.steps.step3_elevation", "geographs.geograph"),
    ("pipelines.steps.step4_validation_cases.validation", "geographs.geograph"),
    ("pipelines.steps.step4_validation_cases.validation", "utils"),
    ("search.graph_reducer", ""),
    ("search.grid", ""),
    ("snapping.node_snapping", "utils"),
    ("sources.elevation_tiles", "utils"),
    ("sources.geojson", "utils"),
    ("sources.osm.reader", "utils"),
}


def get_domain(module: str) -> str:
    """Return the domain of a module given below `scgraph`: its folder, or
    `ENTRY_POINTS` for a module at the root of the package or a `__main__` module."""
    parts = module.split(".") if module else []
    if not parts or parts[-1] == "__main__":
        return ENTRY_POINTS
    if not (ROOT / parts[0]).is_dir():
        return ENTRY_POINTS  # a module at the root of the package
    return parts[0]


def can_import(domain: str, imported_domain: str) -> bool:
    """Return whether a module of `domain` may import a module of `imported_domain`."""
    if domain == ENTRY_POINTS:
        return True
    if imported_domain == ENTRY_POINTS:
        return False
    return (
        imported_domain in (domain, "infrastructure")
        or imported_domain in MAY_IMPORT[domain]
    )


def list_imports(tree: ast.AST) -> list[tuple[int, str]]:
    """Return `(line, module below scgraph)` of each import of the package `scgraph`,
    other than its C++ extension and the imports under `TYPE_CHECKING`."""
    found = []

    def visit(node):
        for child in ast.iter_child_nodes(node):
            if (
                isinstance(child, ast.If)
                and isinstance(child.test, ast.Name)
                and child.test.id == "TYPE_CHECKING"
            ):
                continue  # an import for an annotation: it does not run
            names = []
            if isinstance(child, ast.Import):
                names = [alias.name for alias in child.names]
            elif isinstance(child, ast.ImportFrom) and child.level == 0:
                base = child.module or ""
                if base.startswith("scgraph"):
                    # `from scgraph.x import y` is the module x.y when y is a module
                    # or a folder, else the module x
                    folder = ROOT.joinpath(*base.split(".")[1:])
                    names = [
                        (
                            f"{base}.{alias.name}"
                            if (folder / f"{alias.name}.py").is_file()
                            or (folder / alias.name).is_dir()
                            else base
                        )
                        for alias in child.names
                    ]
            for name in names:
                if name == "scgraph" or name.startswith("scgraph."):
                    module = name.removeprefix("scgraph").removeprefix(".")
                    if module.split(".")[0] != "cpp":
                        found.append((child.lineno, module))
            visit(child)

    visit(tree)
    return sorted(set(found))


def main() -> int:
    failures = 0
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT).with_suffix("")
        parts = [part for part in relative.parts if part != "__init__"]
        module = ".".join(parts)
        if parts and parts[0] == "cpp":
            continue
        domain = get_domain(module)
        if domain != ENTRY_POINTS and domain not in MAY_IMPORT:
            print(f"{path}: the folder `{domain}` has no line in MAY_IMPORT")
            failures += 1
            continue
        for line, imported in list_imports(ast.parse(path.read_text())):
            imported_domain = get_domain(imported)
            if imported_domain != ENTRY_POINTS and imported_domain not in MAY_IMPORT:
                print(f"{path}:{line}: the folder of `{imported}` has no line in MAY_IMPORT")
                failures += 1
            elif not can_import(domain, imported_domain):
                is_exception = (module, imported) in EXCEPTIONS
                print(
                    f"{path}:{line}: `{module}` ({domain}) imports `{imported or 'scgraph'}`"
                    f" ({imported_domain})" + ("  [waits for its fix]" if is_exception else "")
                )
                failures += 0 if is_exception else 1
    if failures:
        print(f"{failures} import(s) break the map of the domains")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
