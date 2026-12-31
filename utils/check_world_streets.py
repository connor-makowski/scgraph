#!/usr/bin/env python3
"""Check routes by road on the zones of `world_streets`, before a network release publishes them.

Usage: python utils/check_world_streets.py RELEASE [SOUTH WEST NORTH EAST]

`validate_network` needs the whole network in memory, and this network is too large. So this
script loads the zones that each route needs, as `load_zones_when_needed` does. It reads the
zones file in the folder RELEASE of `draft_network_release.py`.

The cases are two kinds of `scgraph.pipelines.steps.step4_validation_cases`: `road_distances`,
with a published length on each continent, and `crossings`, with bridges, ferries and islands.
With a bbox, the script checks the cases with both ends inside it. It prints one row of a table
for each case. It fails when a case has no route, when an end is more than 5 km from a road, or
when a length is too far from its reference.
"""

import sys
import tempfile
import time
from pathlib import Path

from scgraph import PathNotFoundError
from scgraph.geographs.geograph_by_zones import GeoGraphByZones
from scgraph.network_distribution import released_zones
from scgraph.pipelines.steps.step4_validation_cases import load_validation_cases


def read_pieces(url, start, sizes):
    """Yield consecutive pieces of a file of RELEASE, in place of a download."""
    with open(Path(sys.argv[1], url.rsplit("/", 1)[1]), "rb") as file:
        file.seek(start)
        yield from map(file.read, sizes)


def check_case(case, cache_path):
    """Return the km of the route by road of a case, or 0, and its fault, or an empty text."""
    zones = released_zones.ReleasedZones(
        "world_streets", "networks-2000.01.01", True, cache_path, False
    )
    network = GeoGraphByZones("world_streets", zones)
    edge_modes = {row["edge_mode"] for row in network.metadata["classes"]}
    network.create_metric(
        "road_km",
        weight_per_km=dict.fromkeys(edge_modes) | {"road": 1},
        class_weight_per_km={"road_connector": None},
        off_graph_weight_per_km=1,
    )
    try:
        route = network.get_route(
            case["origin"],
            case["destination"],
            metric="road_km",
            travel_profile=case["travel_profile"] or "car",
            output_legs=True,
        )
    except PathNotFoundError:
        return 0, "no route"
    km = route["length"]
    if max(route["legs"][i]["length"] for i in (0, -1)) > 5:
        return km, "an end is far from a road"
    if case["kind"] == "road_distances":
        tolerance = float(case["tolerance"] or 0.1)
        if abs(km / float(case["reference"]) - 1) > tolerance:
            return km, "too far from the reference"
    return km, ""


def main():
    south, west, north, east = map(float, sys.argv[2:] or (-90, -180, 90, 180))
    released_zones._download_pieces = read_pieces
    faults = []
    print("| Case | km | Reference | Seconds | Fault |\n|---|---|---|---|---|")
    for case in load_validation_cases(
        {"cases": ["road_distances", "crossings"]}
    ):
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
