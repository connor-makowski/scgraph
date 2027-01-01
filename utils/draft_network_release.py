"""Write the draft of a network release from the files that `build_networks.yml` made.

Usage: python utils/draft_network_release.py FILES PREVIOUS RELEASE TAG COMMIT

A network release is a set of network files published as the assets of one GitHub release.
FILES holds the network files of this run: the world network, and the files that
`scgraph.pipelines.derived_networks` derived from it. PREVIOUS holds `networks.json` of the
previous network release, or nothing. The script writes the draft into RELEASE:

- each network file, compressed with gzip. A user decompresses a file before loading
  it;
- the zones file of each network, such as `europe.zones`. It holds the network cut into small
  pieces, the "zones". A user who needs one area downloads only some of them. GitHub accepts a
  file of less than 2 GiB in a release, so a large zones file has several parts, such as
  `world_streets.zones` and `world_streets.zones.1`
  (`scgraph.network_model.network_zones`);
- `networks.json`, the index of the release: its tag, and one entry per file. An entry
  gives the `content_sha256` of the file once decompressed, and the commit of the run
  that made the file. A file is carried over when a file of the previous release has
  the same `content_sha256`: its entry keeps the commit of that release. The entry of a
  file with shapes also gives the digest of the index of its zones file;
- `notes.md`, the notes of the release: the classes of roads and railways that the
  networks hold, with their OpenStreetMap tags, then a table of the files and the
  credit line of each file.

A network of `NAMES_OF_NETWORKS_WITH_ZONES_ONLY` is too large to load whole. It gets a
zones file and an entry in `networks.json`, and no compressed network file. Its network file
does not fit on the disk of the job that drafts the release. So another job runs the script
on this file alone. FILES then holds the RELEASE folder of that job, under the name of the
network: `FILES/world_streets/networks.json` and `FILES/world_streets/world_streets.zones`.

The script stops in three cases:

- The license of a source is `NOASSERTION`: the license could not be established, so the
  network is not published.
- The world network holds a class of roads or railways without a known tag
  (`get_openstreetmap_tag`): the notes would not say what this class is.
- The parts of the zones file that another job drafted do not have the size that its
  `networks.json` gives: a part is missing.
"""

import gzip
import json
import os
import shutil
import sys
from pathlib import Path

from scgraph import GeoGraph
from scgraph.network_distribution.cache_directory import get_zones_file_name
from scgraph.network_model.edge_classes import FERRIES, HIGHWAY_VALUES
from scgraph.network_model.network_zones import write_zones_file
from scgraph.pipelines.derived_networks import (
    DERIVED_NETWORKS,
    describe_derived_network,
)
from scgraph.pipelines.osm_world_multimodal import MIN_NODE_COUNT_OF_COMPONENT
from scgraph.sources.osm.travel_profiles import read_travel_profile_table

# The networks that are too large to load whole (module docstring)
NAMES_OF_NETWORKS_WITH_ZONES_ONLY = ("world_streets",)
# The name of a class of railway lines is not a value of OpenStreetMap.
# `way_filter.select_rail_with_class` gives these classes from these tags.
TAG_OF_EACH_CLASS_OF_RAILWAY_LINES = {
    "rail_highspeed": "`railway=rail` with `highspeed=yes`, and any `usage`",
    "rail_main": "`railway=rail` with `usage=main`, without `highspeed=yes`",
    "rail_branch": "`railway=rail` with `usage=branch`, without `highspeed=yes`",
    "rail_other": "`railway=rail` with another `usage` or none, without `highspeed=yes`",
}


def read_previous_commits(previous: str | os.PathLike) -> dict[str, str]:
    """Return, for each `content_sha256` of the previous network release, the commit of
    the run that made the file.

    Args:
        previous: The directory that holds `networks.json` of the previous network
            release. It may be empty.
    """
    index = Path(previous, "networks.json")
    entries = (
        json.loads(index.read_text())["networks"] if index.is_file() else []
    )
    return {entry["content_sha256"]: entry["commit"] for entry in entries}


def compress(file: Path, compressed_file: Path) -> None:
    """Write `file` compressed with gzip. The compressed file records no time and no
    name, so the same file always gives the same bytes."""
    with (
        open(file, "rb") as source,
        open(compressed_file, "wb") as target,
        gzip.GzipFile(
            filename="", mode="wb", fileobj=target, mtime=0
        ) as packed,
    ):
        shutil.copyfileobj(source, packed)


def describe_network(file: Path) -> str:
    """Return the sentence that describes the network of a file, for the index.

    Args:
        file: The network file. Its name starts with the name of the network.

    Returns:
        For a derived network, the sentence of `describe_derived_network`. For a built
        network, the first paragraph of the docstring of its pipeline. The file with
        shapes of the network records this docstring as `description`. The file
        without shapes is in the same folder and does not record it.
    """
    name = file.name.split(".")[0]
    if name in DERIVED_NETWORKS:
        return describe_derived_network(name)
    file_with_shapes = file.with_name(f"{name}.scgraph")
    description = GeoGraph.get_scgraph_info(file_with_shapes)["description"]
    return " ".join(description.split("\n\n")[0].split())


def get_openstreetmap_tag(class_name: str) -> str:
    """Return the OpenStreetMap tag of the ways of a class, in Markdown. Example: the
    class `motorway` has the tag `highway=motorway`.

    Args:
        class_name: The name of a class of roads, of ferries or of railway lines.

    Raises:
        ValueError: The class has no known tag.
    """
    if class_name in HIGHWAY_VALUES:
        return f"`highway={class_name}`"
    if class_name in FERRIES:
        return f"`route={class_name}`"
    if class_name in TAG_OF_EACH_CLASS_OF_RAILWAY_LINES:
        return TAG_OF_EACH_CLASS_OF_RAILWAY_LINES[class_name]
    raise ValueError(
        f"The class '{class_name}' has no known OpenStreetMap tag. Add its tag to "
        "utils/draft_network_release.py, so that the notes of the release say what "
        "the class is."
    )


def describe_travel_profiles_of_class(
    class_name: str, travel_profiles: list[str]
) -> str:
    """Return the travel profiles that may use the edges of a class, in Markdown.
    Example for `motorway`: `car`, `truck`. `bike` only with a tag such as
    `bicycle=yes`.

    Args:
        class_name: The name of a class of roads or of ferries.
        travel_profiles: The names of the travel profiles of the network. The build
            of a network release changes no rule of `TRAVEL_PROFILE_TABLE`.
    """
    rows = read_travel_profile_table(travel_profiles)
    open_to = [
        f"`{row['name']}`"
        for row in rows
        if class_name not in row["classes_closed_by_default"]
    ]
    open_with_a_tag = [
        f"`{row['name']}` only with a tag such as "
        f"`{row['access_tag_keys'][0]}=yes`"
        for row in rows
        if class_name in row["classes_closed_by_default"]
    ]
    return ". ".join(filter(None, [", ".join(open_to), *open_with_a_tag]))


def format_contents_of_networks(world_info: dict, commit: str) -> list[str]:
    """Return the lines of the notes that say what the networks hold: the classes of
    roads and railways, with their tags and their travel profiles, then what the
    networks leave out.

    Args:
        world_info: What `GeoGraph.get_scgraph_info` gives for the world network.
        commit: The commit of this run, for the links to the code.

    Raises:
        ValueError: A class of roads or railways has no known OpenStreetMap tag.
    """
    # A connector, a sea lane and a flight do not come from OpenStreetMap
    edge_mode_of_each_class = {
        row["name"]: row["edge_mode"]
        for row in world_info.get("classes", ())
        if row["edge_mode"] in ("road", "rail")
        and not row["name"].endswith("_connector")
    }
    travel_profiles = [
        row["name"] for row in world_info.get("travel_profiles", ())
    ]
    rows = [
        f"| `{class_name}` | {get_openstreetmap_tag(class_name)} | "
        + (
            describe_travel_profiles_of_class(class_name, travel_profiles)
            if edge_mode == "road"
            else "Not applicable"
        )
        + " |"
        for class_name, edge_mode in edge_mode_of_each_class.items()
    ]
    values_left_out = [
        f"`{value}`"
        for value in sorted(HIGHWAY_VALUES - edge_mode_of_each_class.keys())
    ]
    code = f"https://github.com/connor-makowski/scgraph/blob/{commit}/scgraph"
    return [
        "## What the networks hold",
        "",
        "The class of an edge is its kind, such as `motorway`. This table gives the "
        "classes of roads and railways, and the OpenStreetMap tag of each class. "
        "`world_sea` holds no road and no railway, and `world_rail` holds no road.",
        "",
        "| Class | OpenStreetMap tag | Travel profiles |",
        "|---|---|---|",
        *rows,
        "",
        "- The table gives the classes of every network except `world_streets`. These "
        "networks hold no other value of `highway`. They leave out "
        f"{', '.join(values_left_out)}.",
        "- `world_streets` also holds the smaller roads, the streets and the cycleways. "
        "It leaves out the tracks, and the service ways that lead to no ferry. [Its "
        f"full rules]({code}/pipelines/osm_world_streets.py).",
        "- The networks leave out the sidings, the spurs and the yard tracks of the "
        "railways.",
        "- An access tag, such as `hgv=no` or `bicycle=no`, closes a way to a travel "
        "profile.",
        "- A travel profile loses a group of roads of fewer than "
        f"{MIN_NODE_COUNT_OF_COMPONENT:,} nodes when no ferry, port, airport or rail "
        "terminal joins the group to the rest of the network. So a road that is open to "
        "a bike can be missing for a bike only.",
        "- A road has a known speed limit when OpenStreetMap gives one in the tag "
        "`maxspeed`. Many roads have no such tag: for them, `speed_limit_in_km_per_hour` "
        "is None. On some roads, a truck has a lower limit than a car (`maxspeed:hgv`). "
        "The networks do not hold it.",
        "- The networks do not hold the limits of height, width or weight of the "
        "roads.",
        "- The sea lanes, the ports, the airports, the rail terminals and the flights do "
        "not come from OpenStreetMap. The credit lines name their sources.",
        "",
        "The code of this release gives the full rules: [the roads, the ferries, the "
        "railways and the hubs]"
        f"({code}/pipelines/osm_region_multimodal.py), and [the travel profiles]"
        f"({code}/sources/osm/travel_profiles.py).",
        "",
    ]


def write_release_draft(
    files: str | os.PathLike,
    previous: str | os.PathLike,
    release: str | os.PathLike,
    tag: str,
    commit: str,
) -> None:
    """Write the files, the index and the notes of the network release `tag` into the
    new directory `release`.

    Args:
        files: The directory of the network files of this run.
        previous: The directory that holds `networks.json` of the previous network
            release. It may be empty.
        release: The directory to create.
        tag: The tag of the release.
        commit: The commit of this run.

    Raises:
        ValueError: The license of a source of a network is `NOASSERTION`, a class of
            roads or railways has no known OpenStreetMap tag, or a part of a zones file is
            missing.
    """
    previous_commits = read_previous_commits(previous)
    Path(release).mkdir()
    networks = []
    for file in sorted(Path(files).glob("*.scgraph")):
        info = GeoGraph.get_scgraph_info(file)
        for source in info["sources"]:
            if source["license"] == "NOASSERTION":
                raise ValueError(
                    f"{file.name}: the license of the source "
                    f"'{source['name']}' is not established"
                )
        # A network has two files: one with the shapes of its edges, and one without them. It has
        # one zones file only, made from the file with the shapes. A load without the shapes
        # leaves them out of the download
        zones_file = Path(release, get_zones_file_name(file.stem))
        zones_index_sha256 = None
        if info["has_shapes"]:
            zones_index_sha256 = write_zones_file(file, zones_file)
        if file.stem in NAMES_OF_NETWORKS_WITH_ZONES_ONLY:
            # All the parts: `world_streets.zones`, `world_streets.zones.1`, and so on
            published_files = sorted(Path(release).glob(f"{zones_file.name}*"))
        else:
            published_files = [Path(release, file.name + ".gz")]
            compress(file, published_files[0])
        is_carried_over = info["content_sha256"] in previous_commits
        networks.append(
            {
                "file": published_files[0].name,
                "compressed_bytes": sum(
                    published.stat().st_size for published in published_files
                ),
                "bytes": file.stat().st_size,
                "status": "carried over" if is_carried_over else "new",
                "commit": previous_commits.get(info["content_sha256"], commit),
                **{
                    key: info[key]
                    for key in (
                        "content_sha256",
                        "format_version",
                        "nodes",
                        "edges",
                        "data_up_to",
                        "attribution",
                        "pipeline",
                        "sources",
                    )
                },
                # Only a derived file has a selection: its parent, modes and bbox
                "selection": info.get("selection"),
                "description": describe_network(file),
                "zones_index_sha256": zones_index_sha256,
            }
        )
    # Add the networks that another job drafted (module docstring)
    for draft in sorted(Path(files).glob("*/networks.json")):
        for network in json.loads(draft.read_text())["networks"]:
            zones_files = list(draft.parent.glob(f"{network['file']}*"))
            size = sum(zones_file.stat().st_size for zones_file in zones_files)
            if size != network["compressed_bytes"]:
                raise ValueError(
                    f"{network['file']}: its parts in {draft.parent} have {size} bytes, "
                    f"and the draft gives {network['compressed_bytes']}"
                )
            for zones_file in zones_files:
                zones_file.rename(Path(release, zones_file.name))
            networks.append(network)
    index = {"tag": tag, "networks": networks}
    Path(release, "networks.json").write_text(
        json.dumps(index, indent=1) + "\n"
    )
    # The notes describe the whole release. The job that drafts only `world_streets` does not
    # have the world network, and writes no notes
    world_file = Path(files, "world_multimodal.scgraph")
    if world_file.is_file():
        world_info = GeoGraph.get_scgraph_info(world_file)
        Path(release, "notes.md").write_text(
            format_notes(networks, world_info, commit)
        )


def format_notes(networks: list[dict], world_info: dict, commit: str) -> str:
    """Return the notes of a network release, in Markdown.

    Args:
        networks: The entries of the index `networks.json`.
        world_info: What `GeoGraph.get_scgraph_info` gives for the world network.
        commit: The commit of this run.

    Returns:
        The text: where the files come from, how to load one, the classes of roads
        and railways, one table row per file, then the credit line of each file.
    """
    rows = [
        f"| `{network['file']}` | {network['compressed_bytes'] / 1e6:.1f} MB "
        f"| {network['bytes'] / 1e6:.1f} MB "
        f"| {network['nodes']:,} | {network['edges']:,} "
        f"| {network['status']} | `{network['content_sha256'][:16]}` |"
        for network in networks
    ]
    credits = [
        f"- `{network['file']}`: {network['attribution']}"
        for network in networks
    ]
    format_versions = sorted(
        {network["format_version"] for network in networks}
    )
    return "\n".join(
        [
            "`world_multimodal.scgraph` holds the roads, the railways, the sea "
            "lanes and the flights of the world. Ports, airports and rail "
            "terminals join them. `world_streets.zones` holds another network: the "
            "same with every street of the world, for "
            '`GeoGraph.load_geograph("world_streets", ...)` with `bbox` or '
            "`load_zones_when_needed`. Every other file is a part of "
            "`world_multimodal.scgraph`. A "
            "file named for a part of the world holds the roads, the railways and "
            "the rail terminals inside a rectangle. It also holds every sea lane, "
            "port and airport of the world. A route of such a file stays inside "
            "the rectangle on land, so it can be longer than in the world file. A "
            "file with `no_shapes` in its name holds the same network without the "
            "shapes of its edges. The lengths of its routes are the same. A "
            "`.zones` file holds a network cut into small pieces, the zones. scgraph "
            "downloads from it the zones of one area (`bbox=...`), or those that "
            "each route needs "
            "(`load_zones_when_needed=True`). It is not a file to load by hand. "
            "A name that ends with `.zones.1` is its next part.",
            "",
            f"A new file comes from commit {commit}. The world network passed the "
            "validation cases of its pipeline when it was built. A derived file "
            "fails no case that the world file passes, among the cases on its "
            "modes that have two ends inside its rectangle. A carried-over file "
            "has the content of the same file in the previous network release.",
            "",
            "To use a file, download it and decompress it (`gunzip FILE.gz`). Load "
            'it with `GeoGraph.load_from_scgraph("FILE")`, and keep some modes '
            'only with `geograph.select(node_modes=["road"])`. This needs a version of '
            "scgraph that reads the file format version "
            f"{', '.join(map(str, format_versions))}. "
            '`GeoGraph.get_scgraph_info("FILE")` gives the sources of a file and '
            "its `content_sha256`. `networks.json` holds the full digests, the "
            "rectangle of each derived file and the commit of each file.",
            "",
            *format_contents_of_networks(world_info, commit),
            "## Files",
            "",
            "| File | Download | Decompressed | Nodes | Edges | Status | `content_sha256` |",
            "|---|---|---|---|---|---|---|",
            *rows,
            "",
            "**Credits and licenses.** Cite the credit line of a file with the "
            "results that use it.",
            "",
            *credits,
            "",
        ]
    )


if __name__ == "__main__":
    write_release_draft(*sys.argv[1:])
