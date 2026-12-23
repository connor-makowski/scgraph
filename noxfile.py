import nox

nox.options.default_venv_backend = "uv"


@nox.session(python=["3.11", "3.12", "3.13", "3.14", "3.15", "pypy3.11"])
def tests(session):
    # 1. Test compiled C++ extension build (CPython only)
    if not session.python.startswith("pypy"):
        session.run_install(
            "uv",
            "sync",
            "--extra",
            "dev",
            "--reinstall-package",
            "scgraph",
            external=True,
            env={"SCGRAPH_REQUIRE_CPP": "1"},
        )
        session.run("pytest", env={"SCGRAPH_REQUIRE_CPP": "1"})

    # 2. Test pure Python fallback build
    session.run_install(
        "uv",
        "sync",
        "--extra",
        "dev",
        "--reinstall-package",
        "scgraph",
        external=True,
        env={"SCGRAPH_NO_BUILD": "1"},
    )
    session.run("pytest", env={"SCGRAPH_REQUIRE_PYTHON": "1"})


@nox.session
def lint(session):
    session.run_install(
        "uv",
        "sync",
        "--extra",
        "dev",
        external=True,
        env={"SCGRAPH_NO_BUILD": "1"},
    )
    session.run("ruff", "check", "scgraph", "test")
    session.run("pyrefly", "check", "scgraph")
    session.run("python", "utils/check_domain_imports.py")
    session.run("python", "utils/check_document_snippets.py")
    session.run("python", "utils/extract_readme_figures.py", "--check")
