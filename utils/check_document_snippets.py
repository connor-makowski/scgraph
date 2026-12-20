"""Check the Python snippets of the documents against the source of `scgraph`.

A snippet is a Python block of the README or of a guide, or the code cells of a
notebook of `examples/`. The script reads each snippet with `ast` and does not run it.
It prints a finding, and exits with 1, in three cases:

- An import from `scgraph` names a module or a name that does not exist.
- A call on a class of scgraph, or on a variable that holds a graph, names a method
  that no module of `scgraph/` defines. For example, `graph.get_path(...)` is a
  finding when no function is named `get_path`.
- A call of such a method passes a keyword that no function of that name takes. For
  example, `graph.get_route(a, b, cache=True)` is a finding when no `get_route` has a
  parameter `cache`.

A variable holds a graph when a snippet assigns to it a class of `SCGRAPH_CLASSES`, or
the result of a method whose name starts with a word of `GRAPH_METHOD_STARTS`. The
script compares names only. It does not know the class of a variable, so a method or a
keyword of another class of scgraph passes. It does not check a value or a result.

Run it from the root of the repository: `python utils/check_document_snippets.py`.
"""

import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCGRAPH_CLASSES = {
    "GeoGraph",
    "Graph",
    "CHGraph",
    "TNRGraph",
    "GridGraph",
    "SnapIndex",
}
GRAPH_METHOD_STARTS = ("load_", "build_", "select", "join")


def read_source_names():
    """Reads the names that the modules of `scgraph/` define.

    Returns:
        A pair. The first dict gives, for each dotted module name, the names that
        the module defines or imports. The second dict gives, for each function
        name, the parameters of every function of that name. The parameters of a
        class are the parameters of its `__init__`.
    """
    names_of_modules, parameters_of_functions = {}, {}
    for path in (ROOT / "scgraph").rglob("*.py"):
        tree = ast.parse(path.read_text())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names.update(alias.asname or alias.name for alias in node.names)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                names.add(node.id)
            elif isinstance(node, ast.ClassDef):
                names.add(node.name)
                for item in node.body:
                    if getattr(item, "name", "") == "__init__":
                        parameters = get_parameters(item)
                        parameters_of_functions.setdefault(
                            node.name, set()
                        ).update(parameters)
            elif isinstance(node, ast.FunctionDef):
                names.add(node.name)
                parameters_of_functions.setdefault(node.name, set()).update(
                    get_parameters(node)
                )
        module = ".".join(path.relative_to(ROOT).with_suffix("").parts)
        names_of_modules[module.removesuffix(".__init__")] = names
    return names_of_modules, parameters_of_functions


def get_parameters(function):
    """Returns the names of the parameters of a function definition."""
    arguments = function.args
    return {
        argument.arg
        for argument in arguments.posonlyargs
        + arguments.args
        + arguments.kwonlyargs
    }


def read_snippets(path):
    """Returns the snippets of a document as a list of (label, code) pairs."""
    if path.suffix == ".ipynb":
        lines = [
            # A line for the shell or for Jupyter is not Python.
            "pass" if line.lstrip().startswith(("!", "%")) else line
            for cell in json.loads(path.read_text())["cells"]
            if cell["cell_type"] == "code"
            for line in "".join(cell["source"]).splitlines()
        ]
        return [(path.name, "\n".join(lines))]
    blocks = re.findall(r"```(?:py|python)\n(.*?)```", path.read_text(), re.S)
    return [
        (f"{path.name}, block {block_id + 1}", block)
        for block_id, block in enumerate(blocks)
    ]


def find_faults(code, names_of_modules, parameters_of_functions):
    """Returns one sentence for each fault of a snippet."""
    try:
        tree = ast.parse(code)
    except SyntaxError as error:
        return [f"line {error.lineno}: the snippet does not parse"]
    faults = []
    graph_variables = set(SCGRAPH_CLASSES)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith(
            "scgraph"
        ):
            names = names_of_modules.get(node.module)
            if names is None:
                faults.append(f"line {node.lineno}: no module {node.module}")
                continue
            for alias in node.names:
                submodule = f"{node.module}.{alias.name}"
                if (
                    alias.name not in names
                    and submodule not in names_of_modules
                ):
                    faults.append(
                        f"line {node.lineno}: {node.module} has no name"
                        f" {alias.name}"
                    )
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            called = node.value.func
            receiver = getattr(called, "value", None)
            if (
                isinstance(called, ast.Name) and called.id in graph_variables
            ) or (
                isinstance(receiver, ast.Name)
                and receiver.id in graph_variables
                and called.attr.startswith(GRAPH_METHOD_STARTS)
            ):
                graph_variables.update(
                    target.id
                    for target in node.targets
                    if isinstance(target, ast.Name)
                )
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        called = node.func
        if isinstance(called, ast.Name) and called.id in SCGRAPH_CLASSES:
            name = called.id
        elif (
            isinstance(called, ast.Attribute)
            and isinstance(called.value, ast.Name)
            and called.value.id in graph_variables
        ):
            name = called.attr
        else:
            continue
        if name not in parameters_of_functions:
            faults.append(f"line {node.lineno}: scgraph has no method {name}")
            continue
        for keyword in node.keywords:
            if keyword.arg and keyword.arg not in parameters_of_functions[name]:
                faults.append(
                    f"line {node.lineno}: {name}() has no parameter"
                    f" {keyword.arg}"
                )
    return faults


def main():
    names_of_modules, parameters_of_functions = read_source_names()
    documents = [
        ROOT / "README.md",
        *sorted((ROOT / "guides").glob("*.md")),
        ROOT / "scgraph" / "pipelines" / "README.md",
        *sorted((ROOT / "examples").glob("*.ipynb")),
    ]
    fault_count = 0
    for document in documents:
        for label, code in read_snippets(document):
            for fault in find_faults(
                code, names_of_modules, parameters_of_functions
            ):
                print(f"{label}, {fault}")
                fault_count += 1
    print(f"{fault_count} faults in the snippets of {len(documents)} documents")
    sys.exit(1 if fault_count else 0)


if __name__ == "__main__":
    main()
