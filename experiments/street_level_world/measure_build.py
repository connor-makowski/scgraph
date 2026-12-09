"""Build one network of `street_level_multimodal` and print what the build costs.

    python measure_build.py REGION CLASS_SET OUTPUT_FOLDER

REGION is a Geofabrik path such as `europe/france/ile-de-france`, or `planet`.
CLASS_SET is a name of `street_level_multimodal.CLASS_SETS`.

The script prints one line `RESULT {json}`: the counts of the network, the size of its
file, the duration and the peak memory of the build, then the duration and the memory
of a load of the file in a new process. During the build, it prints one line
`SAMPLE` each minute: the memory of the process, the free memory and the free disk
of the machine.
"""

import gzip
import importlib.metadata
import json
import logging
import os
import resource
import shutil
import subprocess
import sys
import threading
import time

import requests

REGION, CLASS_SET, OUTPUT = sys.argv[1], sys.argv[2], sys.argv[3]
os.environ["STREET_LEVEL_CLASSES"] = CLASS_SET
os.environ["STREET_LEVEL_PLANET"] = "1" if REGION == "planet" else "0"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import street_level_multimodal  # noqa: E402 (after the environment variables)

from scgraph import GeoGraph  # noqa: E402
from scgraph.pipelines import network_builder  # noqa: E402
from scgraph.utils import has_cpp  # noqa: E402
CONNECTION_ATTEMPTS = 6
SECONDS_BETWEEN_ATTEMPTS = 120

LOAD_SCRIPT = """
import json, sys, time
from scgraph import GeoGraph

# The load of a user: the default arguments, so the first route builds the reduction
began = time.time()
geograph = GeoGraph.load_from_scgraph(sys.argv[1])
node_count = len(geograph.nodes)
result = {"load_seconds": round(time.time() - began, 1)}
# From the first node to the node in the middle of the list: the two are far apart
# in the order of the file. A network in several parts may have no route.
ends = {
    "origin_node": dict(zip(("latitude", "longitude"), geograph.nodes[0])),
    "destination_node": dict(zip(("latitude", "longitude"), geograph.nodes[node_count // 2])),
}
for name in ("first_route_seconds", "second_route_seconds"):
    began = time.time()
    try:
        result["route_km"] = round(geograph.get_shortest_path(**ends)["length"], 1)
    except Exception as error:
        result["route_error"] = type(error).__name__
    result[name] = round(time.time() - began, 2)
# `VmHWM` is the peak of this process alone. `ru_maxrss` is not: Linux starts it
# at the peak of the parent process, which built the network.
for line in open("/proc/self/status"):
    if line.startswith("VmHWM:"):
        result["load_peak_mib"] = int(line.split()[1]) // 1024
print(json.dumps(result))
"""


def read_kib(path, key):
    with open(path) as file:
        for line in file:
            if line.startswith(key):
                return int(line.split()[1])
    return 0


def print_samples(began, stop):
    while not stop.wait(60):
        print(
            "SAMPLE",
            json.dumps(
                {
                    "minutes": round((time.time() - began) / 60),
                    "process_mib": read_kib("/proc/self/status", "VmRSS:") // 1024,
                    "process_peak_mib": read_kib("/proc/self/status", "VmHWM:") // 1024,
                    "machine_free_mib": read_kib("/proc/meminfo", "MemAvailable:") // 1024,
                    "disk_free_gib": round(shutil.disk_usage(OUTPUT).free / 2**30, 1),
                }
            ),
            flush=True,
        )


def gzip_bytes(path):
    size = 0

    class Counter:
        def write(self, data):
            nonlocal size
            size += len(data)

        def flush(self):
            pass

    with open(path, "rb") as source, gzip.GzipFile(fileobj=Counter(), mode="wb") as sink:
        shutil.copyfileobj(source, sink, 1 << 24)
    return size


def main():
    os.makedirs(OUTPUT, exist_ok=True)
    print("DISK", json.dumps({"output": OUTPUT, "free_gib": round(shutil.disk_usage(OUTPUT).free / 2**30, 1)}), flush=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("scgraph.pipelines").setLevel(logging.DEBUG)
    result = {
        "region": REGION,
        "class_set": CLASS_SET,
        "classes": street_level_multimodal.ROAD_CLASSES,
        "scgraph": importlib.metadata.version("scgraph"),
        "commit": os.environ.get("GITHUB_SHA", "local"),
        "has_cpp": has_cpp(),
        "machine_mib": read_kib("/proc/meminfo", "MemTotal:") // 1024,
        "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    # The server of the extracts refuses some connections of a runner. A build that
    # fails on a connection starts again after a wait, and the duration is the one
    # of the attempt that ends.
    for attempt in range(1, CONNECTION_ATTEMPTS + 1):
        result["attempt"] = attempt
        began, stop = time.time(), threading.Event()
        threading.Thread(target=print_samples, args=(began, stop), daemon=True).start()
        try:
            path = build()
            break
        except requests.exceptions.ConnectionError as error:
            if attempt == CONNECTION_ATTEMPTS:
                raise
            print("RETRY", json.dumps({"attempt": attempt, "error": str(error)[:200]}), flush=True)
            stop.set()
            time.sleep(SECONDS_BETWEEN_ATTEMPTS)
        finally:
            stop.set()
    result["build_seconds"] = round(time.time() - began)
    result["build_peak_mib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024
    result["children_peak_mib"] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024
    print("PARTIAL", json.dumps(result), flush=True)
    measure_file_and_load(path, result)


def build():
    return network_builder.build_network_file(
        region=None if REGION == "planet" else REGION,
        cache_dir=os.path.join(OUTPUT, "cache"),
        pipeline=street_level_multimodal,
        work_dir=os.path.join(OUTPUT, "work"),
    )


def measure_file_and_load(path, result):
    info = GeoGraph.get_scgraph_info(path)
    result["node_count"] = sum(row.get("node_count", 0) for row in info["node_modes"])
    result["node_counts"] = {row["name"]: row.get("node_count") for row in info["node_modes"]}
    result["file_bytes"] = os.path.getsize(path)
    result["osm_data_up_to"] = info.get("data_up_to")
    began = time.time()
    # A compression of more than 4 GiB takes too long for the job
    if result["file_bytes"] < 4 * 2**30:
        result["gzip_bytes"] = gzip_bytes(path)
        result["gzip_seconds"] = round(time.time() - began)
    load = subprocess.run(
        [sys.executable, "-c", LOAD_SCRIPT, path], capture_output=True, text=True
    )
    if load.returncode == 0:
        result.update(json.loads(load.stdout.strip().splitlines()[-1]))
    else:
        result["load_error"] = load.stderr.strip().splitlines()[-1:]
    print("RESULT", json.dumps(result), flush=True)


main()
