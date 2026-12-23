"""Copy the figures of the README from the notebooks of `examples/` into `static/`.

Each figure of the README is the PNG output of one code cell of a notebook. The
metadata tags of this cell hold a tag that starts with `readme-`. The tag gives the
name of the file: the output of the cell `readme-pareto` goes to
`static/readme_pareto.png`. The script reads the stored outputs and runs no notebook.

With `--check`, the script writes no file. It prints a finding, and exits with 1,
when a file of `static/` is absent or differs from the output of its notebook.

The script raises a `ValueError` when a tagged cell does not have exactly one PNG
image, or when two cells have the same tag.

Run it from the root of the repository: `python utils/extract_readme_figures.py`.
"""

import argparse
import base64
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_figures():
    """Returns a dict that gives, for each tag, its (notebook name, PNG bytes)."""
    figures = {}
    for path in sorted((ROOT / "examples").glob("*.ipynb")):
        for cell in json.loads(path.read_text(encoding="utf-8"))["cells"]:
            for tag in cell["metadata"].get("tags", []):
                if cell["cell_type"] != "code" or not tag.startswith("readme-"):
                    continue
                if tag in figures:
                    raise ValueError(
                        f"two cells have the tag {tag}, in {figures[tag][0]}"
                        f" and in {path.name}"
                    )
                images = [
                    "".join(output["data"]["image/png"])
                    for output in cell["outputs"]
                    if "image/png" in output.get("data", {})
                ]
                if len(images) != 1:
                    raise ValueError(
                        f"the cell {tag} of {path.name} has {len(images)} PNG"
                        " images, not one"
                    )
                figures[tag] = (path.name, base64.b64decode(images[0]))
    return figures


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="write no file")
    check = parser.parse_args().check
    figures = read_figures()
    fault_count = 0
    for tag, (notebook, image) in figures.items():
        path = ROOT / "static" / f"{tag.replace('-', '_')}.png"
        if not check:
            path.write_bytes(image)
        elif not path.is_file() or path.read_bytes() != image:
            print(
                f"static/{path.name} is not the output of examples/{notebook}."
                " Run: python utils/extract_readme_figures.py"
            )
            fault_count += 1
    print(f"{fault_count} faults in {len(figures)} figures of the README")
    sys.exit(1 if fault_count else 0)


if __name__ == "__main__":
    main()
