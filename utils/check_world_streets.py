#!/usr/bin/env python3
"""Check routes on the zones of `world_streets`, before a network release publishes them.

Usage: python utils/check_world_streets.py RELEASE [SOUTH WEST NORTH EAST]

`validate_network` needs the whole network in memory, and this network is too large. So this
script loads the zones that each route needs, as `load_zones_when_needed` does. It reads the
zones file in the folder RELEASE of `draft_network_release.py`.

The cases are four kinds of `scgraph.pipelines.steps.step4_validation_cases`. `road_distances`,
`rail_corridors` and `sea_distances` have a published length. `crossings` has bridges, ferries
and islands. The route of a case takes one edge mode: the road, the rail or the sea. With a
bbox, the script checks the cases with both ends inside it. It prints one row of a table for
each case. It fails when a case has no route, when an end is too far from the network, or when a
length is too far from its reference.
"""

import sys
import tempfile
import time
from pathlib import Path

from scgraph import PathNotFoundError
from scgraph.geographs.geograph_by_zones import GeoGraphByZones
from scgraph.network_distribution import released_zones
from scgraph.pipelines.steps.step4_validation_cases import load_validation_cases

# For each kind of case: the edge mode of its routes, the node modes of its ends, the highest km
# from an end to the network, and the lowest and the highest error of a length
RULES = {
    "road_distances": ("road", ["road"], 5, -0.1, 0.1),
    "crossings": ("road", ["road"], 5, None, None),
    # A shorter route follows another line, such as a high-speed line
    "rail_corridors": ("rail", ["rail"], 10, -0.2, 0.1),
    "sea_distances": ("sea", ["port", "sea"], 30, -0.1, 0.1),
}

# The data card of `osm_world_streets` gives the reason: a quay that only service ways join to
# the town
CASES_WITHOUT_ROUTE = {"hobart_melbourne"}


def read_pieces(url, start, sizes):
    """Yield consecutive pieces of a file of RELEASE, in place of a download."""
    with open(Path(sys.argv[1], url.rsplit("/", 1)[1]), "rb") as file:
        file.seek(start)
        yield from map(file.read, sizes)


def check_case(case, cache_path):
    """Return the km of the route of a case, or 0, and its fault, or an empty text."""
    edge_mode, node_modes, max_km_to_network, lowest, highest = RULES[
        case["kind"]
    ]
    zones = released_zones.ReleasedZones(
        "world_streets", "networks-2000.01.01", True, cache_path, False
    )
    network = GeoGraphByZones("world_streets", zones)
    edge_modes = {row["edge_mode"] for row in network.metadata["classes"]}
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
    if lowest is not None:
        if case["tolerance"]:
            lowest, highest = -case["tolerance"], case["tolerance"]
        km_of_reference = float(case["reference"])
        # The approach to a port is a large part of a short route by sea
        is_close = edge_mode == "sea" and abs(km - km_of_reference) <= 30
        if not (is_close or lowest <= km / km_of_reference - 1 <= highest):
            return km, "too far from the reference"
    return km, ""


def main():
    south, west, north, east = map(float, sys.argv[2:] or (-90, -180, 90, 180))
    released_zones._download_pieces = read_pieces
    faults = []
    print("| Case | km | Reference | Seconds | Fault |\n|---|---|---|---|---|")
    for case in load_validation_cases({"cases": list(RULES)}):
        if case["id"] in CASES_WITHOUT_ROUTE or not all(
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
