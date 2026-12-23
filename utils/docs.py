import json
import os
import re
import subprocess
import sys
from pathlib import Path

root = Path(__file__).parent.parent

VERSION = "4.0.0"
OLD_DOC_VERSIONS = ["3.6.0", "2.15.0", "1.5.2", "0.3.0"]


def update_versions_manifest():
    """Write all available documentation versions to docs/versions.json and docs/versions.js."""
    versions = [VERSION] + OLD_DOC_VERSIONS
    versions_json = root / "docs" / "versions.json"
    versions_json.write_text(json.dumps(versions, indent=2) + "\n")

    versions_js = root / "docs" / "versions.js"
    versions_js.write_text(
        f"window.DOC_VERSIONS = {json.dumps(versions, indent=2)};\n"
    )


def complete_readme_links(out_dir):
    """Give a full address to each relative link of the README, which the page of the package includes."""
    page = Path(out_dir) / "scgraph.html"

    def complete_link(match):
        # A link to another page of the site is not a file of the repository
        if not (root / match["path"]).exists():
            return match[0]
        return f'href="https://github.com/connor-makowski/scgraph/blob/{VERSION}/{match["path"]}'

    page.write_text(
        re.sub(r'href="(?P<path>[^":#]+)', complete_link, page.read_text())
    )


def generate_docs(version):
    out_dir = str(root / "docs" / version)
    template_dir = str(root / "doc_template")

    if version != "./" and version != VERSION:
        # One-time rebuild of older versions from dist/ tarballs
        tarball = str(root / "dist" / f"scgraph-{version}.tar.gz")
        subprocess.run(
            [
                "uv",
                "run",
                "--isolated",
                "--with",
                tarball,
                "--with",
                "pdoc",
                "pdoc",
                "-o",
                out_dir,
                "-t",
                template_dir,
                "scgraph",
            ],
            check=True,
            cwd=str(root),
        )
    else:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pdoc",
                "-o",
                out_dir,
                "-t",
                template_dir,
                "./scgraph",
                # One page for each guide (the modules of `guides/`)
                "./guides",
            ],
            check=True,
        )
        complete_readme_links(out_dir)


# Update the versions manifest loaded dynamically by client-side JS
update_versions_manifest()

# Generate current docs
print(f"Generating docs for current version ({VERSION}) and root...")
generate_docs("./")
generate_docs(VERSION)

# Rebuild old versions if '--rebuild-old' is passed or when executed
if "--rebuild-old" in sys.argv or "--all" in sys.argv:
    for version in OLD_DOC_VERSIONS:
        print(f"Rebuilding docs for version {version}...")
        generate_docs(version)
