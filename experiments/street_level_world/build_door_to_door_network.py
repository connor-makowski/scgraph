"""Build the network of the door-to-door route, from Notre-Dame in Paris to the MIT.

    python build_door_to_door_network.py OUTPUT_FOLDER [SETTINGS_FILE]

SETTINGS_FILE is a JSON file with `regions`, a list of Geofabrik regions, and
`classes`, a name of `street_level_multimodal.CLASS_SETS`. By default it is
`door_to_door.json` beside this script.

The script builds one network of `street_level_multimodal` from the extracts of all
the regions. It moves the network file to `OUTPUT_FOLDER/door_to_door.scgraph`, and
keeps the cache and the work folder of the build in `OUTPUT_FOLDER/build`. Then it
loads the file in a new process. It prints one line `RESULT {json}`: the node count
of each node mode, the size of the file, the duration and the peak memory of the
build, and the duration and the peak memory of the load.
"""

import json
import logging
import os
import shutil
import subprocess
import sys
import time

OUTPUT = os.path.abspath(sys.argv[1])
HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = (
    sys.argv[2]
    if len(sys.argv) > 2
    else os.path.join(HERE, "door_to_door.json")
)
with open(SETTINGS_PATH) as settings_file:
    SETTINGS = json.load(settings_file)
os.environ["STREET_LEVEL_REGIONS"] = ",".join(SETTINGS["regions"])
os.environ["STREET_LEVEL_CLASSES"] = SETTINGS["classes"]
os.environ["STREET_LEVEL_TRAVELER"] = SETTINGS.get("traveler", "car")
os.environ.pop("STREET_LEVEL_PLANET", None)
sys.path.insert(0, HERE)

import street_level_multimodal  # noqa: E402 (after the environment variables)

from scgraph import GeoGraph  # noqa: E402
from scgraph.pipelines import network_builder  # noqa: E402

# The load of a user, in a new process, so that its peak is not the one of the build
LOAD_SCRIPT = """
import json, sys, time
from scgraph import GeoGraph

began = time.time()
geograph = GeoGraph.load_from_scgraph(sys.argv[1])
result = {"load_seconds": round(time.time() - began, 1), "loaded_nodes": len(geograph.nodes)}
for line in open("/proc/self/status"):
    if line.startswith("VmHWM:"):
        result["load_peak_mib"] = int(line.split()[1]) // 1024
print(json.dumps(result))
"""


def read_peak_mib():
    """Return the peak resident memory of this process, in MiB."""
    with open("/proc/self/status") as status:
        for line in status:
            if line.startswith("VmHWM:"):
                return int(line.split()[1]) // 1024


def main():
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(name)s %(message)s"
    )
    # The steps of a build log their counts and their durations at DEBUG
    logging.getLogger("scgraph.pipelines").setLevel(logging.DEBUG)
    build_folder = os.path.join(OUTPUT, "build")
    os.makedirs(build_folder, exist_ok=True)
    began = time.time()
    built_path = network_builder.build_network_file(
        pipeline=street_level_multimodal,
        cache_dir=os.path.join(build_folder, "cache"),
        work_dir=os.path.join(build_folder, "work"),
    )
    result = {
        "regions": SETTINGS["regions"],
        "class_set": SETTINGS["classes"],
        "traveler": SETTINGS.get("traveler", "car"),
        "build_seconds": round(time.time() - began),
        "build_peak_mib": read_peak_mib(),
    }
    network_path = os.path.join(OUTPUT, "door_to_door.scgraph")
    shutil.move(built_path, network_path)
    info = GeoGraph.get_scgraph_info(network_path)
    result["node_counts"] = {
        row["name"]: row.get("node_count") for row in info["node_modes"]
    }
    result["file_mib"] = round(os.path.getsize(network_path) / 2**20, 1)
    result["osm_data_up_to"] = info.get("data_up_to")
    load = subprocess.run(
        [sys.executable, "-I", "-c", LOAD_SCRIPT, network_path],
        capture_output=True,
        text=True,
    )
    if load.returncode == 0:
        result.update(json.loads(load.stdout.strip().splitlines()[-1]))
    else:
        result["load_error"] = load.stderr.strip().splitlines()[-1:]
    result["network_path"] = network_path
    print("RESULT", json.dumps(result), flush=True)


main()
