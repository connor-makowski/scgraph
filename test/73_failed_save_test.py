"""A user saves a file again under the same name, and the save fails, for example on a
full disk. The user must keep the previous file. The tests check this rule for each
method that saves a file. The last tests save onto special targets: a symbolic link, a
private file, a protected file and a pipe."""

import json
import os
import threading
from contextlib import contextmanager

import pytest

from helpers import needs_a_user_other_than_root
from scgraph import GeoGraph, GridGraph
from scgraph.geographs.geograph_io import get_line_path
from scgraph.sources.geojson import simplify_geojson

_GRAPH_OF_TWO_NODES = [{1: 1.0}, {0: 1.0}]


# A test cannot fill the disk of the machine. So this block does not let the process write
# more than 10 bytes in a file. Each save of the tests needs more, so it stops with an
# `OSError` before its end, as it does on a full disk.
@contextmanager
def _full_disk():
    resource = pytest.importorskip("resource")  # Windows has no such limit
    soft_limit, hard_limit = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (10, hard_limit))
    try:
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft_limit, hard_limit))


def _check_failed_save_keeps_the_previous_file(save, filename):
    filename.write_text("previous file")

    with _full_disk(), pytest.raises(OSError):
        save(filename)

    assert filename.read_bytes() == b"previous file"
    # The save also removed its temporary file, which takes room on the full disk
    assert list(filename.parent.iterdir()) == [filename]


@pytest.mark.parametrize("extension", ["geojson", "graphjson"])
def test_a_failed_save_of_a_geograph_keeps_the_previous_file(
    tmp_path, extension
):
    geograph = GeoGraph(graph=_GRAPH_OF_TWO_NODES, nodes=[[0, 0], [0, 1]])
    _check_failed_save_keeps_the_previous_file(
        getattr(geograph, f"save_as_{extension}"),
        tmp_path / f"network.{extension}",
    )


def test_a_failed_save_of_a_route_keeps_the_previous_file(tmp_path):
    route = {"coordinate_path": [[0, 0], [0, 1]]}
    _check_failed_save_keeps_the_previous_file(
        lambda filename: get_line_path(route, filename),
        tmp_path / "route.geojson",
    )


def test_a_failed_save_of_several_routes_keeps_the_previous_file(tmp_path):
    geograph = GeoGraph(graph=_GRAPH_OF_TWO_NODES, nodes=[[0, 0], [0, 1]])
    routes = [
        {
            "geograph": geograph,
            "origin": {"latitude": 0, "longitude": 0},
            "destination": {"latitude": 0, "longitude": 1},
            "properties": {"name": "a route"},
        }
    ]
    _check_failed_save_keeps_the_previous_file(
        lambda filename: GeoGraph.get_multi_path_geojson(
            routes, filename=str(filename)
        ),
        tmp_path / "routes.geojson",
    )


def test_a_failed_save_of_simplified_lines_keeps_the_previous_file(
    tmp_path_factory,
):
    lines_file = tmp_path_factory.mktemp("lines") / "lines.geojson"
    line = {"type": "LineString", "coordinates": [[0, 0], [1, 0]]}
    lines_file.write_text(
        json.dumps({"type": "GeometryCollection", "geometries": [line]})
    )
    _check_failed_save_keeps_the_previous_file(
        lambda filename: simplify_geojson(str(lines_file), str(filename)),
        tmp_path_factory.mktemp("simplified") / "simplified.geojson",
    )


@pytest.mark.parametrize("extension", ["geojson", "gridgraph"])
def test_a_failed_save_of_a_grid_keeps_the_previous_file(tmp_path, extension):
    grid = GridGraph(x_size=3, y_size=3, blocks=[])
    _check_failed_save_keeps_the_previous_file(
        lambda filename: getattr(grid, f"save_as_{extension}")(str(filename)),
        tmp_path / f"grid.{extension}",
    )


def test_a_failed_save_of_a_contraction_hierarchy_keeps_the_previous_file(
    ch_class, tmp_path
):
    _check_failed_save_keeps_the_previous_file(
        ch_class(_GRAPH_OF_TWO_NODES).save_as_chjson,
        tmp_path / "hierarchy.chjson",
    )


def test_a_failed_save_of_a_transit_node_graph_keeps_the_previous_file(
    tnr_class, tmp_path
):
    _check_failed_save_keeps_the_previous_file(
        tnr_class(_GRAPH_OF_TWO_NODES, num_transit_nodes=1).save_as_tnrjson,
        tmp_path / "hierarchy.tnrjson",
    )


def test_a_save_through_a_symbolic_link_writes_the_file_that_the_link_names(
    tmp_path,
):
    network_file = tmp_path / "network.graphjson"
    network_file.write_text("previous file")
    link = tmp_path / "link.graphjson"
    try:
        link.symlink_to(network_file)
    except OSError:
        pytest.skip("Windows lets only some users create a symbolic link")

    GeoGraph(
        graph=_GRAPH_OF_TWO_NODES, nodes=[[0, 0], [0, 1]]
    ).save_as_graphjson(link)

    assert link.is_symlink()
    assert GeoGraph.load_from_graphjson(network_file).nodes == [(0, 0), (0, 1)]


def test_a_save_onto_a_private_file_keeps_it_private(tmp_path):
    network_file = tmp_path / "network.graphjson"
    network_file.write_text("previous file")
    network_file.chmod(0o600)  # only its owner can read it
    permissions = network_file.stat().st_mode

    GeoGraph(
        graph=_GRAPH_OF_TWO_NODES, nodes=[[0, 0], [0, 1]]
    ).save_as_graphjson(network_file)

    assert network_file.stat().st_mode == permissions


@needs_a_user_other_than_root
def test_a_save_onto_a_file_protected_against_writing_is_refused(tmp_path):
    network_file = tmp_path / "network.graphjson"
    network_file.write_text("previous file")
    network_file.chmod(0o444)
    geograph = GeoGraph(graph=_GRAPH_OF_TWO_NODES, nodes=[[0, 0], [0, 1]])

    with pytest.raises(PermissionError):
        geograph.save_as_graphjson(network_file)

    assert network_file.read_text() == "previous file"


@pytest.mark.skipif(os.name == "nt", reason="Windows has no named pipe")
def test_a_save_to_a_named_pipe_sends_the_network_to_its_reader(tmp_path):
    network = GeoGraph(graph=_GRAPH_OF_TWO_NODES, nodes=[[0, 0], [0, 1]])
    pipe = tmp_path / "network.geojson"
    os.mkfifo(pipe)
    # A named pipe keeps no bytes: a write waits for a reader. So the save runs in another
    # thread, and the test is the reader. `daemon=True` lets the tests end even when the
    # save waits for ever.
    threading.Thread(
        target=network.save_as_geojson, args=(pipe,), daemon=True
    ).start()

    with open(pipe) as reader:
        assert json.load(reader)["type"] == "FeatureCollection"
