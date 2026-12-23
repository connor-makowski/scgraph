import io
import json
import os
import tempfile
from pathlib import Path

import pytest
import requests

from helpers import list_files

from scgraph import GeoGraph


def _answer(status_code, content):
    """The answer of a server, as `requests.get(stream=True)` gives it."""
    answer = requests.Response()
    answer.status_code, answer.raw = status_code, io.BytesIO(content)
    return answer


def test_list_geographs_returns_list():
    with tempfile.TemporaryDirectory() as tmp:
        geograph_list = GeoGraph.list_geographs(cache_dir=tmp)
        assert isinstance(geograph_list, list) and len(geograph_list) > 0


def test_list_geographs_have_expected_keys():
    with tempfile.TemporaryDirectory() as tmp:
        geograph_list = GeoGraph.list_geographs(cache_dir=tmp)
        assert all("name" in g and "cached" in g for g in geograph_list)


def test_marnet_listed():
    with tempfile.TemporaryDirectory() as tmp:
        geograph_list = GeoGraph.list_geographs(cache_dir=tmp)
        assert any(g["name"] == "marnet" for g in geograph_list)


def test_marnet_not_cached_before_load():
    with tempfile.TemporaryDirectory() as tmp:
        geograph_list = GeoGraph.list_geographs(cache_dir=tmp)
        entry = next(g for g in geograph_list if g["name"] == "marnet")
        assert entry["cached"] is False


def test_load_geograph_returns_geograph():
    with tempfile.TemporaryDirectory() as tmp:
        geo = GeoGraph.load_geograph("marnet", cache_dir=tmp)
        assert isinstance(geo, GeoGraph)


def test_marnet_cached_after_load():
    with tempfile.TemporaryDirectory() as tmp:
        GeoGraph.load_geograph("marnet", cache_dir=tmp)
        geograph_list = GeoGraph.list_geographs(cache_dir=tmp)
        entry = next(g for g in geograph_list if g["name"] == "marnet")
        assert entry["cached"] is True


def test_load_from_cache():
    with tempfile.TemporaryDirectory() as tmp:
        GeoGraph.load_geograph("marnet", cache_dir=tmp)
        geo = GeoGraph.load_geograph("marnet", cache_dir=tmp)
        assert isinstance(geo, GeoGraph)


def test_clear_cache():
    with tempfile.TemporaryDirectory() as tmp:
        GeoGraph.load_geograph("marnet", cache_dir=tmp)
        GeoGraph.clear_geograph_cache(cache_dir=tmp)
        geograph_list = GeoGraph.list_geographs(cache_dir=tmp)
        entry = next(g for g in geograph_list if g["name"] == "marnet")
        assert entry["cached"] is False


def _save_as_cached_marnet(cache, nodes):
    # Writes the file that a download of marnet leaves in a cache. The nodes
    # have no links: the tests only count them to tell two caches apart.
    cache.mkdir(exist_ok=True)
    GeoGraph(graph=[{} for _ in nodes], nodes=nodes).save_as_graphjson(
        str(cache / "marnet.graphjson")
    )


@pytest.fixture
def environment_cache(tmp_path, monkeypatch):
    """The folder that SCGRAPH_CACHE_DIR names. The home folder moves under
    tmp_path too, so that no call can reach the real cache of the user."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "home"))
    monkeypatch.setenv("SCGRAPH_CACHE_DIR", str(tmp_path / "environment"))
    return tmp_path / "environment"


def test_load_geograph_reads_the_cache_that_scgraph_cache_dir_names(
    environment_cache,
):
    _save_as_cached_marnet(environment_cache, nodes=[[0, 0], [0, 1]])
    geo = GeoGraph.load_geograph("marnet")
    assert len(geo.nodes) == 2


# Each cache holds a marnet of its own size. The number of nodes tells which
# cache was read.
def test_cache_dir_argument_wins_over_scgraph_cache_dir(
    environment_cache, tmp_path
):
    _save_as_cached_marnet(environment_cache, nodes=[[0, 0], [0, 1]])
    _save_as_cached_marnet(
        tmp_path / "argument", nodes=[[0, 0], [1, 0], [2, 0]]
    )
    geo = GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path / "argument"))
    assert len(geo.nodes) == 3


# A built network is a folder whose cache.json names a file that exists.
def test_list_geograph_cache_looks_in_scgraph_cache_dir(environment_cache):
    built = environment_cache / "networks" / "eurostat_sea_lanes"
    built.mkdir(parents=True)
    (built / "cache.json").write_text('{"file": "built.scgraph"}')
    (built / "built.scgraph").write_bytes(b"")
    (row,) = GeoGraph.list_geograph_cache()
    assert row["name"] == "eurostat_sea_lanes"


def test_clear_geograph_cache_clears_only_the_cache_of_scgraph_cache_dir(
    environment_cache, tmp_path
):
    _save_as_cached_marnet(environment_cache, nodes=[[0, 0], [0, 1]])
    _save_as_cached_marnet(tmp_path / "other", nodes=[[0, 0], [0, 1]])
    GeoGraph.clear_geograph_cache()
    assert not (environment_cache / "marnet.graphjson").exists()
    assert (tmp_path / "other" / "marnet.graphjson").exists()


# During the load, the process may write 500 bytes per file and no more. The
# write of the 1000 bytes downloaded stops midway, as it does on a full disk.
def test_a_download_that_fails_while_written_leaves_nothing_in_the_cache(
    tmp_path, monkeypatch
):
    resource = pytest.importorskip("resource")  # Windows has no such limit.

    answer = _answer(200, b'{"type": "GeoGraph"' + b" " * 1000)
    monkeypatch.setattr(requests, "get", lambda *a, **k: answer)
    soft_limit, hard_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (500, hard_limit))
    try:
        with pytest.raises(OSError):
            GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path))
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft_limit, hard_limit))
    # A later load would take any file named marnet.graphjson for the network.
    assert list(tmp_path.iterdir()) == []


def test_a_download_that_answers_an_error_status_leaves_nothing_in_the_cache(
    tmp_path, monkeypatch
):
    answer = _answer(500, b"<html>Server error</html>")
    monkeypatch.setattr(requests, "get", lambda *a, **k: answer)

    with pytest.raises(ConnectionError, match="HTTP status: 500"):
        GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path))

    assert list(tmp_path.iterdir()) == []


@pytest.fixture
def cache_with_marnet(tmp_path):
    """A cache that holds marnet.graphjson, as a download leaves it.

    The Hilbert curve visits its three nodes in the order 1, 2, 0: a load must
    renumber them. The first latitude has 9 decimals: a load must round it to
    1e-7 degree, the precision of a network file.
    """
    GeoGraph(
        graph=[{1: 1.5, 2: 3.0}, {0: 1.5, 2: 2.0}, {1: 2.0}],
        nodes=[[45.000000001, 90], [-45, -90], [45, -90]],
    ).save_as_graphjson(str(tmp_path / "marnet.graphjson"))
    return tmp_path


def test_first_load_converts_the_built_in_geograph_into_a_network_file(
    cache_with_marnet,
):
    geo = GeoGraph.load_geograph("marnet", cache_dir=str(cache_with_marnet))
    # The nodes are numbered along the Hilbert curve: nodes 1, 2, 0 of the
    # .graphjson become nodes 0, 1, 2. The links follow.
    assert geo.nodes == [[-45, -90], [45, -90], [45, 90]]
    assert list(geo.external_node_ids) == [1, 2, 0]
    assert geo.graph_object.graph == [
        {2: 1.5, 1: 2.0},
        {0: 2.0},
        {0: 1.5, 1: 3.0},
    ]
    # The file stores coordinates as int32, in 1e-7 degree. It names the
    # .graphjson as its source.
    info = GeoGraph.get_scgraph_info(str(cache_with_marnet / "marnet.scgraph"))
    assert info["coordinate_dtype"] == "int32"
    assert info["node_modes"] == [
        {"name": None, "source": "marnet.graphjson", "node_count": 3}
    ]
    assert [s["name"] for s in info["sources"]] == ["marnet.graphjson"]


# The .graphjson is overwritten after the first load: a second load that still
# read it would fail.
def test_later_loads_read_the_network_file_and_not_the_graphjson(
    cache_with_marnet,
):
    first = GeoGraph.load_geograph("marnet", cache_dir=str(cache_with_marnet))
    (cache_with_marnet / "marnet.graphjson").write_text("no longer read")
    again = GeoGraph.load_geograph("marnet", cache_dir=str(cache_with_marnet))
    assert again.nodes == first.nodes
    assert again.graph_object.graph == first.graph_object.graph


# A network file cut short stands for a conversion that was interrupted.
def test_load_geograph_converts_again_a_damaged_network_file(
    cache_with_marnet,
):
    converted = cache_with_marnet / "marnet.scgraph"
    GeoGraph.load_geograph("marnet", cache_dir=str(cache_with_marnet))
    converted.write_bytes(converted.read_bytes()[:-8])
    geo = GeoGraph.load_geograph("marnet", cache_dir=str(cache_with_marnet))
    assert geo.nodes == [[-45, -90], [45, -90], [45, 90]]
    assert GeoGraph.load_from_scgraph(str(converted)).nodes == geo.nodes


# A test that makes a folder read-only runs where the owner of a folder cannot
# write it.
_needs_a_read_only_folder = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="Only POSIX has folders that their owner cannot write, except root",
)


# The cache folder is made read-only: the network file cannot be written. The
# load must still give the network, in the same node order.
@_needs_a_read_only_folder
def test_load_geograph_reads_the_graphjson_when_the_cache_is_read_only(
    cache_with_marnet,
):
    cache_with_marnet.chmod(0o555)
    try:
        geo = GeoGraph.load_geograph("marnet", cache_dir=str(cache_with_marnet))
    finally:
        cache_with_marnet.chmod(0o755)  # The folder can be removed again.
    assert geo.nodes == [[-45, -90], [45, -90], [45, 90]]
    assert geo.coordinate_dtype == "int32"
    assert not (cache_with_marnet / "marnet.scgraph").exists()


# A geograph with shapes, saved after `add_coord_node`, has a node without a
# row of shapes. Its .graphjson has two rows of shapes for three nodes.
@_needs_a_read_only_folder
def test_load_geograph_reads_a_graphjson_with_an_added_node_when_the_cache_is_read_only(
    tmp_path,
):
    geograph = GeoGraph(
        graph=[{1: 111.2}, {0: 111.2}],
        nodes=[[0, 0], [0, 1]],
        shapes=[{1: [[0, 0.5]]}, {0: [[0, 0.5]]}],
    )
    geograph.add_coord_node({"latitude": 0, "longitude": 2})
    geograph.save_as_graphjson(str(tmp_path / "marnet.graphjson"))
    tmp_path.chmod(0o555)
    try:
        geo = GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path))
    finally:
        tmp_path.chmod(0o755)  # The folder can be removed again.
    assert sorted(geo.nodes) == [[0, 0], [0, 1], [0, 2]]


# A read-only cache keeps no network file, so the load orders the nodes of the
# .graphjson in memory. This order keeps the classes, as the network file would.
@_needs_a_read_only_folder
def test_load_geograph_keeps_the_classes_of_a_graphjson_when_the_cache_is_read_only(
    tmp_path,
):
    (tmp_path / "marnet.graphjson").write_text(
        json.dumps(
            {
                "type": "GeoGraph",
                "graph": [{"1": 1.5}, {"0": 1.5}],
                "nodes": [[0, 0], [0, 1]],
                "class_table": [{"name": "primary", "edge_mode": "road"}],
            }
        )
    )
    tmp_path.chmod(0o555)
    try:
        geo = GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path))
    finally:
        tmp_path.chmod(0o755)  # The folder can be removed again.
    assert geo.class_table == [{"name": "primary", "edge_mode": "road"}]


@pytest.fixture
def requested(monkeypatch):
    """The URLs that scgraph requests. The fake download answers each request
    with a geograph of one node. SCGRAPH_OFFLINE is unset."""

    content = json.dumps(
        {"type": "GeoGraph", "graph": [{}], "nodes": [[0, 0]]}
    ).encode()
    urls = []
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **kwargs: urls.append(url) or _answer(200, content),
    )
    monkeypatch.delenv("SCGRAPH_OFFLINE", raising=False)
    return urls


def test_offline_refuses_a_network_that_is_not_in_the_cache(
    tmp_path, requested
):
    with pytest.raises(FileNotFoundError, match="offline"):
        GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path), offline=True)
    assert requested == []


# The cached marnet has two nodes, the downloaded one would have one node.
def test_offline_loads_a_cached_network_without_a_request(tmp_path, requested):
    _save_as_cached_marnet(tmp_path, nodes=[[0, 0], [0, 1]])
    geo = GeoGraph.load_geograph(
        "marnet", cache_dir=str(tmp_path), offline=True
    )
    assert len(geo.nodes) == 2
    assert requested == []


def test_scgraph_offline_forbids_the_download(tmp_path, monkeypatch, requested):
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")
    with pytest.raises(FileNotFoundError, match="SCGRAPH_OFFLINE"):
        GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path))
    assert requested == []


# scgraph does not guess what another value means. `true` read as "not 1"
# would leave the downloads on, with no message.
def test_scgraph_offline_refuses_a_value_that_is_not_0_or_1(
    tmp_path, monkeypatch, requested
):
    monkeypatch.setenv("SCGRAPH_OFFLINE", "true")
    with pytest.raises(ValueError, match="must be 1 or 0, not 'true'"):
        GeoGraph.load_geograph("marnet", cache_dir=str(tmp_path))
    assert requested == []


def test_offline_false_downloads_despite_scgraph_offline(
    tmp_path, monkeypatch, requested
):
    monkeypatch.setenv("SCGRAPH_OFFLINE", "1")
    geo = GeoGraph.load_geograph(
        "marnet", cache_dir=str(tmp_path), offline=False
    )
    assert len(geo.nodes) == 1
    assert len(requested) == 1


# A service may pass a name that its own user typed. The name becomes a part of a
# path and of a URL, so another name could reach a file outside the cache.
@pytest.mark.parametrize("lazy", [False, True])
def test_load_geograph_refuses_a_name_that_no_network_has(
    tmp_path, requested, lazy
):
    _save_as_cached_marnet(tmp_path, nodes=[[0, 0], [0, 1]])
    with pytest.raises(ValueError, match="Unknown network"):
        GeoGraph.load_geograph(
            "../marnet", cache_dir=str(tmp_path / "cache"), lazy=lazy
        )
    assert requested == []


# The names of the built-in geographs are a fixed list in scgraph.
def test_list_geographs_makes_no_request_for_the_built_in_geographs(
    tmp_path, requested
):
    GeoGraph.list_geographs(cache_dir=str(tmp_path))
    assert requested == []


# Another URL is a mirror with its own geographs. Its contents.txt lists its
# files, and only the .graphjson files are geographs.
def test_list_geographs_reads_contents_txt_of_another_url(
    tmp_path, monkeypatch
):
    class ContentsTxt:
        ok, text = True, "mine.graphjson\nREADME.md\n"

    requested = []
    monkeypatch.setattr(
        requests,
        "get",
        lambda url, **kwargs: requested.append(url) or ContentsTxt(),
    )
    mirror = GeoGraph.list_geographs(
        cache_dir=str(tmp_path), geograph_url="https://example.org/geographs/"
    )
    assert [g["name"] for g in mirror] == ["mine"]
    assert requested == ["https://example.org/geographs/contents.txt"]


@pytest.fixture
def filled_cache(tmp_path):
    """A cache holding a built-in geograph, two files of a network release, built
    networks (eurostat_sea_lanes, a real network file, and osm_region_multimodal of a region,
    of a sub-region and of two regions), a cache.json that names no file, a build's work
    folder, the file of a killed download and a user file. The folder of the two regions `europe/denmark` and
    `europe/sweden` is named by the first 12 digits of the SHA-256 of
    `["europe/denmark", "europe/sweden"]`.
    """
    files = {
        "marnet.graphjson": b"x" * 10,
        "marnet.scgraph": b"x" * 5,
        "notes.txt": b"x",
        "releases/networks-1/europe.no_shapes.scgraph": b"x" * 3,
        "releases/networks-1/europe.scgraph": b"x" * 7,
        "releases/.europe.scgraph.1.ab.download.gz": b"x",
        "networks/eurostat_sea_lanes/cache.json": "m.scgraph",
        "networks/osm_region_multimodal/europe/e.scgraph": b"x" * 30,
        "networks/osm_region_multimodal/europe/cache.json": "e.scgraph",
        "networks/osm_region_multimodal/europe/france/f.scgraph": b"x" * 40,
        "networks/osm_region_multimodal/europe/france/cache.json": "f.scgraph",
        "networks/osm_region_multimodal/regions_16308396eada/r.scgraph": b"x"
        * 20,
        "networks/osm_region_multimodal/regions_16308396eada/cache.json": "r.scgraph",
        "networks/osm_world_multimodal/cache.json": "gone.scgraph",
        ".work/osm_region_multimodal.europe/scgraph_work.json": b"",
        ".work/osm_region_multimodal.europe/sources/rail.osm.pbf": b"x" * 50,
    }
    for path, content in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            content = json.dumps({"file": content}).encode()
        (tmp_path / path).write_bytes(content)
    built = GeoGraph(graph=[{1: 1.0}, {0: 1.0}], nodes=[[0, 0], [0, 1]])
    pipeline = {"name": "eurostat_sea_lanes", "regions": None, "version": 3}
    built.save_as_scgraph(
        str(tmp_path / "networks/eurostat_sea_lanes/m.scgraph"),
        metadata={"pipeline": pipeline, "software": {"scgraph": "9.9"}},
    )
    # Written last: a save refuses a file beside this tag
    for folder in ("networks", "releases"):
        (tmp_path / folder / "CACHEDIR.TAG").write_text(
            "# This file is a cache directory tag created by scgraph."
        )
    return tmp_path


def test_cache_info_lists_what_scgraph_keeps_on_disk(filled_cache):
    info = GeoGraph.list_geograph_cache(str(filled_cache))
    built_bytes = (
        (filled_cache / "networks/eurostat_sea_lanes/m.scgraph").stat().st_size
    )
    assert [
        (i["kind"], i["name"], i["regions"], Path(i["file"]).name, i["bytes"])
        for i in info
    ] == [
        ("built-in", "marnet", None, "marnet.graphjson", 10),
        ("built-in", "marnet", None, "marnet.scgraph", 5),
        ("released", "europe", None, "europe.no_shapes.scgraph", 3),
        ("released", "europe", None, "europe.scgraph", 7),
        ("built", "eurostat_sea_lanes", None, "m.scgraph", built_bytes),
        ("built", "osm_region_multimodal", ["europe"], "e.scgraph", 30),
        ("built", "osm_region_multimodal", ["europe/france"], "f.scgraph", 40),
        # The header gives the regions: this file has none
        ("built", "osm_region_multimodal", None, "r.scgraph", 20),
        (
            "building",
            "osm_region_multimodal",
            None,
            "osm_region_multimodal.europe",
            50,
        ),
    ]
    assert info[2]["network_release"] == "networks-1"
    # Versions read from the file; None for a file that can't be read
    assert (info[4]["pipeline_version"], info[4]["scgraph"]) == (3, "9.9")
    assert (info[5]["pipeline_version"], info[5]["scgraph"]) == (None, None)


def test_clear_geograph_cache_removes_all_that_scgraph_wrote(filled_cache):
    GeoGraph.clear_geograph_cache(str(filled_cache))
    assert list_files(filled_cache) == {"notes.txt"}


# The cache directory may be the folder of a project, which has its own folders
# with the names that scgraph uses. scgraph puts a tag in each folder that it creates.
# Another program can put its own tag in a folder.
@pytest.mark.parametrize(
    "selector",
    [
        {},
        {"name": "europe"},
        {"name": "osm_region_multimodal"},
        {"name": "osm_region_multimodal", "regions": ["europe"]},
    ],
)
def test_clear_geograph_cache_keeps_the_folders_that_scgraph_did_not_create(
    tmp_path, selector
):
    files_of_the_user = {
        "networks/CACHEDIR.TAG",
        "networks/osm_region_multimodal/europe/paris.scgraph",
        "releases/v1.0/europe.scgraph",
        ".work/draft.txt",
    }
    for path in files_of_the_user:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text("data of the user")

    GeoGraph.clear_geograph_cache(str(tmp_path), **selector)

    assert list_files(tmp_path) == files_of_the_user


def test_clear_geograph_cache_keeps_the_files_beside_the_work_folder_of_a_build(
    filled_cache,
):
    (filled_cache / ".work/draft.txt").write_text("data of the user")

    GeoGraph.clear_geograph_cache(str(filled_cache))

    assert list_files(filled_cache) == {"notes.txt", ".work/draft.txt"}


# An empty path would name the current folder.
def test_an_empty_cache_dir_is_refused():
    with pytest.raises(ValueError, match="cache_dir is an empty text"):
        GeoGraph.list_geograph_cache("")


# France is a sub-region of Europe, and a network of its own.
@pytest.mark.parametrize(
    "selector, removed_files",
    [
        pytest.param(
            {"name": "marnet"},
            {"marnet.graphjson", "marnet.scgraph"},
            id="the built-in files of a name",
        ),
        pytest.param(
            {"name": "eurostat_sea_lanes"},
            {
                "networks/eurostat_sea_lanes/m.scgraph",
                "networks/eurostat_sea_lanes/cache.json",
            },
            id="the built network of a name without regions",
        ),
        pytest.param(
            {"name": "europe"},
            {
                "releases/networks-1/europe.no_shapes.scgraph",
                "releases/networks-1/europe.scgraph",
            },
            id="the files of a name in every network release",
        ),
        pytest.param(
            {"name": "osm_region_multimodal"},
            {
                "networks/osm_region_multimodal/europe/e.scgraph",
                "networks/osm_region_multimodal/europe/cache.json",
                "networks/osm_region_multimodal/europe/france/f.scgraph",
                "networks/osm_region_multimodal/europe/france/cache.json",
                "networks/osm_region_multimodal/regions_16308396eada/r.scgraph",
                "networks/osm_region_multimodal/regions_16308396eada/cache.json",
            },
            id="every region of a name without regions",
        ),
        pytest.param(
            {"name": "osm_region_multimodal", "regions": ["europe"]},
            {
                "networks/osm_region_multimodal/europe/e.scgraph",
                "networks/osm_region_multimodal/europe/cache.json",
            },
            id="a region without its sub-regions",
        ),
        pytest.param(
            {
                "name": "osm_region_multimodal",
                "regions": ["europe/sweden", "europe/denmark"],
            },
            {
                "networks/osm_region_multimodal/regions_16308396eada/r.scgraph",
                "networks/osm_region_multimodal/regions_16308396eada/cache.json",
            },
            id="two regions in any order",
        ),
    ],
)
def test_clear_geograph_cache_removes_only_the_files_of_the_selected_network(
    filled_cache, selector, removed_files
):
    before = list_files(filled_cache)
    GeoGraph.clear_geograph_cache(str(filled_cache), **selector)
    assert before - list_files(filled_cache) == removed_files


# Each selector would reach files outside the folder of one network: a name
# or a region that climbs with "..", and a region without a name.
@pytest.mark.parametrize(
    "selector",
    [
        {"name": "../networks"},
        {"name": "osm_region_multimodal", "regions": ["../.."]},
        {"regions": ["europe"]},
    ],
)
def test_clear_geograph_cache_refuses_a_selector_that_leaves_the_network(
    filled_cache, selector
):
    before = list_files(filled_cache)
    with pytest.raises(ValueError):
        GeoGraph.clear_geograph_cache(str(filled_cache), **selector)
    assert list_files(filled_cache) == before


# The folder of a built network is made read-only: its files cannot be
# removed. On Windows, the file of a network that is still loaded behaves so.
@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="Only POSIX has folders that their owner cannot write, except root",
)
def test_clear_geograph_cache_leaves_a_file_it_cannot_remove_with_a_warning(
    filled_cache, caplog
):
    before = list_files(filled_cache)
    (filled_cache / "networks/eurostat_sea_lanes").chmod(0o555)
    try:
        GeoGraph.clear_geograph_cache(
            str(filled_cache), name="eurostat_sea_lanes"
        )
    finally:
        (filled_cache / "networks/eurostat_sea_lanes").chmod(0o755)
    assert list_files(filled_cache) == before
    assert "m.scgraph" in caplog.text
