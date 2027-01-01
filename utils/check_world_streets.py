#!/usr/bin/env python3
"""Check routes on the zones of `world_streets`, before a network release publishes them.

Usage: python utils/check_world_streets.py RELEASE [SOUTH WEST NORTH EAST]

A build of any other network ends with `validate_network`, which compares known routes with
published lengths. This function needs the whole network in memory, and `world_streets` is too
large. So this script checks the same kind of routes with `load_zones_when_needed`, which loads
only the zones of each route. It reads the zones file from the folder RELEASE, which
`draft_network_release.py` wrote.

A case gives the two ends of a known route (`scgraph.pipelines.steps.step4_validation_cases`).
The route takes one edge mode: the road, the rail or the sea. The script checks four kinds of
cases:

- `road_distances`, `rail_corridors` and `sea_distances` also give a published length;
- `crossings` gives two places that a bridge, a ferry or a tunnel joins. The script checks that a
  route exists, and does not compare its length.

The script prints a table with one row for each case. It fails in three cases: no route exists,
an end is too far from the network, or a length is too far from the published one. With SOUTH
WEST NORTH EAST, it checks only the cases with both ends inside this box.
"""

import sys
import tempfile
import time
from pathlib import Path

from scgraph import PathNotFoundError
from scgraph.geographs.geograph_by_zones import GeoGraphByZones
from scgraph.network_distribution import released_zones
from scgraph.pipelines.steps.step4_validation_cases import load_validation_cases

# For each kind of case: the edge mode of its routes, the node modes of its ends, the largest
# distance in km from an end to the network, and the lowest and the highest relative error of a
# length. Example: with -0.1 and 0.1, a route for a published length of 200 km has 180 to 220 km
RULES = {
    "road_distances": ("road", ["road"], 5, -0.1, 0.1),
    "crossings": ("road", ["road"], 5, None, None),
    # A shorter route follows another line, such as a high-speed line
    "rail_corridors": ("rail", ["rail"], 10, -0.2, 0.1),
    "sea_distances": ("sea", ["port", "sea"], 30, -0.1, 0.1),
}


def read_pieces(url, start, sizes):
    """Read consecutive pieces of a file of RELEASE. This function takes the place of
    `released_zones._download_pieces`, because the release is not published yet: no server has
    its files."""
    with open(Path(sys.argv[1], url.rsplit("/", 1)[1]), "rb") as file:
        file.seek(start)
        yield from map(file.read, sizes)


def check_case(case, cache_path):
    """Return the km of the route of a case, and its fault. The km is 0 when no route exists. The
    fault is a short text, such as "no route". It is empty when the route is right.
    """
    edge_mode, node_modes, max_km_to_network, lowest_error, highest_error = (
        RULES[case["kind"]]
    )
    zones = released_zones.ReleasedZones(
        "world_streets", "networks-2000.01.01", True, cache_path, False
    )
    network = GeoGraphByZones("world_streets", zones)
    edge_modes = {
        row["edge_mode"] for row in zones.index["metadata"]["classes"]
    }
    # The weight None closes an edge mode or a class. Only the edges of `edge_mode` stay open.
    # The connectors of the hubs are roads and railways too, and the route may not use them
    network.create_metric(
        "km_in_one_mode",
        weight_per_km=dict.fromkeys(edge_modes) | {edge_mode: 1},
        class_weight_per_km={"road_connector": None, "rail_connector": None},
        off_graph_weight_per_km=1,
    )
    try:
        route = network.get_route(
            case["origin"],
            case["destination"],
            metric="km_in_one_mode",
            travel_profile=case["travel_profile"] or "car",
            snap_to_node_modes=node_modes,
            output_legs=True,
        )
    except PathNotFoundError:
        return 0, "no route"
    km = route["length"]
    if max(route["legs"][i]["length"] for i in (0, -1)) > max_km_to_network:
        return km, "an end is far from the network"
    if lowest_error is not None:
        # A case can give its own limits, in place of those of its kind
        if case["tolerance"]:
            lowest_error, highest_error = -case["tolerance"], case["tolerance"]
        km_of_reference = float(case["reference"])
        # The approach to a port is a large part of a short route by sea
        is_close = edge_mode == "sea" and abs(km - km_of_reference) <= 30
        error = km / km_of_reference - 1
        if not (is_close or lowest_error <= error <= highest_error):
            return km, "too far from the reference"
    return km, ""


def main():
    south, west, north, east = map(float, sys.argv[2:] or (-90, -180, 90, 180))
    released_zones._download_pieces = read_pieces
    faults = []
    print("| Case | km | Reference | Seconds | Fault |\n|---|---|---|---|---|")
    for case in load_validation_cases({"cases": list(RULES)}):
        if not all(
            south <= latitude <= north and west <= longitude <= east
            for latitude, longitude in (case["origin"], case["destination"])
        ):
            continue
        start = time.perf_counter()
        with tempfile.TemporaryDirectory() as cache:
            km, fault = check_case(case, Path(cache))
        seconds = time.perf_counter() - start
        row = (case["id"], f"{km:.0f}", case["reference"], f"{seconds:.0f}")
        print("|", " | ".join((*row, fault)), "|", flush=True)
        faults += [fault] if fault else []
    sys.exit(f"{len(faults)} cases have a fault" if faults else 0)


if __name__ == "__main__":
    main()
