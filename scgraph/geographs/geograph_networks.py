"""The methods of `GeoGraph` that load, build, list and clear the networks of scgraph.

This module is internal. A network of scgraph is a network that scgraph loads or builds
by name. `GeoGraphNetworks` is the mixin of `GeoGraph` that holds these methods:
`load_geograph`, `build_geograph`, `list_geographs`, `list_buildable_geographs`,
`clear_geograph_cache` and `list_geograph_cache`. `scgraph.geographs.geograph` imports it.

Each method holds its own code. The module also holds these:

- `RELEASED_GEOGRAPHS`, the names of the released networks. `scgraph.network_distribution.network_release`
  lists them, with what the network release says of each one;
- `_load_network`, which loads a network of `load_geograph` at once. A lazy geograph
  calls it at its first use.

`scgraph.network_distribution.cache_directory` gives the layout of the cache directory, and the name of a
file of a released network. `scgraph.network_distribution.released_files` downloads that file, and
`scgraph.network_distribution.released_zones` downloads the zones of one area.
"""

import hashlib
import importlib
import logging
import os
import shutil
import types
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, Literal


from scgraph.infrastructure import files
from scgraph.network_assembly import network_selection
from scgraph.network_assembly.zone_joining import join_zones
from scgraph.network_model import network_file, network_zones
from scgraph.network_distribution.cache_directory import (
    CACHE_JSON,
    CACHEDIR_TAG_NAME,
    NETWORKS_FOLDER,
    RELEASES_FOLDER,
    WORK_FOLDER,
    find_build_region,
    find_cached_file,
    get_build_folder,
    get_released_file_name,
    get_zones_file_name,
    has_cache_tag,
    resolve_regions,
)
from scgraph.geographs.geograph_by_zones import (
    GeoGraphByZones,
    describe_other_loads,
)
from scgraph.network_distribution import built_in_geographs
from scgraph.network_distribution.released_files import (
    fetch_released_file,
    is_published_as_zones_only,
    resolve_tag,
)
from scgraph.network_distribution.released_zones import (
    ReleasedZones,
    UnknownFormatVersionError,
)
from scgraph.pipelines import BUILDABLE_NETWORKS
from scgraph.network_distribution import (
    network_release as pinned_network_release,
)
from scgraph.infrastructure.argument_checks import check_is_bool
from scgraph.infrastructure.files import resolve_offline
from scgraph.network_distribution.cache_directory import resolve_cache_dir
from scgraph.infrastructure.read_only_values import build_read_only_table
from scgraph.infrastructure.step_logs import log_step

if TYPE_CHECKING:  # Only for annotations.
    from scgraph.geographs.geograph import GeoGraph

logger = logging.getLogger(__name__)


# The names of the released networks: the networks of the network release that
# `network_release` pins. load_geograph downloads them as network files.
RELEASED_GEOGRAPHS = tuple(pinned_network_release.NETWORKS)


def _load_network(
    name: str,
    cache_dir: str | os.PathLike | None,
    offline: bool,
    network_release: str | None,
    content_sha256: str | None,
    load_shapes: bool,
    bbox: Sequence[float] | None,
    node_modes_cut_by_bbox: list[str] | None,
    load_zones_when_needed: bool = False,
) -> "GeoGraph | GeoGraphByZones":
    """Load the network of `GeoGraph.load_geograph` now. The arguments are those of
    that method, with `offline` resolved."""
    from scgraph.geographs.geograph import GeoGraph

    cache_path = resolve_cache_dir(cache_dir)
    if name in RELEASED_GEOGRAPHS:
        open_zones = partial(
            ReleasedZones,
            name,
            network_release,
            load_shapes,
            cache_path,
            offline,
        )
        if load_zones_when_needed:
            try:
                return GeoGraphByZones(name, open_zones())
            except FileNotFoundError as error:
                raise FileNotFoundError(
                    f"{error}. {describe_other_loads(name)}"
                ) from error
        # The arrays and the header of a network that holds the area, from the zones or from the
        # whole file. `select_part` then cuts it at the sides of the bbox
        part = None
        source_file = get_released_file_name(name, load_shapes)
        whole_file = cache_path.joinpath(
            RELEASES_FOLDER,
            resolve_tag(network_release),
            source_file,
        )
        # The zones are for a user who loads an area. There are two exceptions. A user who
        # gives `content_sha256` gives the digest of the whole network file, so only this
        # file can be compared with it. And when the cache already holds the whole file, the
        # zones would be a useless download
        if not (bbox is None or content_sha256 or whole_file.is_file()):
            try:
                zones = open_zones()
                zone_ids = network_zones.find_zones_of_area(
                    zones.index, bbox, node_modes_cut_by_bbox
                )
                part = join_zones(zones.index, zone_ids, zones.read(zone_ids))
            except FileNotFoundError as error:
                if is_published_as_zones_only(name):
                    raise  # there is no whole file to load in place of the zones
                logger.info("Loading the whole file of %s: %s", name, error)
            except UnknownFormatVersionError as error:
                logger.warning("Loading the whole file of %s: %s", name, error)
        if part is None:
            try:
                source_file = fetch_released_file(
                    name=name,
                    tag=network_release,
                    has_shapes=load_shapes,
                    content_sha256=content_sha256,
                    cache_path=cache_path,
                    offline=offline,
                )
            except FileNotFoundError as error:
                # The whole file is missing. The error then tells the user to load the network
                # by its zones, except in two cases. First, the user already gave a `bbox`.
                # Second, the call is offline: the cache may hold no zone either, so a load by
                # zones could fail too. But a network that is published as zones only has no
                # other way to load it, so its error always says it
                if bbox is not None or (
                    offline and not is_published_as_zones_only(name)
                ):
                    raise
                release = (
                    f", network_release={network_release!r}"
                    if network_release
                    else ""
                )
                raise FileNotFoundError(
                    f"{error}. Load the zones that each route needs with "
                    f"load_geograph({name!r}, load_zones_when_needed=True{release}), "
                    f"or an area with load_geograph({name!r}, bbox=(south, west, "
                    f"north, east){release})"
                ) from error
            if bbox is None:
                return GeoGraph.load_from_scgraph(str(source_file))
            part = network_file.read(source_file, mapped=True)
        # Neither source brings the whole network into the memory. The zones are the ones of
        # the area. `read` with `mapped=True` does not copy the file: each array reads the
        # file when the code uses it. The download has already checked the content
        try:
            return GeoGraph._from_network_arrays(
                *network_selection.select_part(
                    *part,
                    bbox=bbox,
                    node_modes_cut_by_bbox=node_modes_cut_by_bbox,
                    parent_file=source_file,
                )
            )
        except ValueError as error:
            raise ValueError(f"{source_file}: {error}") from error
    if load_zones_when_needed:
        raise ValueError(
            f"'{name}' has no zones: load_zones_when_needed takes a network of a "
            "network release"
        )
    if (network_release, content_sha256, load_shapes) != (None, None, True):
        raise ValueError(
            f"'{name}' is not loaded from a network release: its name is not in "
            "the network release that this scgraph loads "
            f"({pinned_network_release.TAG}). `network_release`, "
            "`content_sha256` and `load_shapes` do not apply to it"
        )
    # The name is now one of the networks of scgraph 3.6.0, such as `marnet`. They are small,
    # so the area is a part of the whole network in memory
    if bbox is not None:
        whole_network = _load_network(
            name, cache_dir, offline, None, None, True, None, None
        )
        return whole_network.select(
            bbox=bbox, node_modes_cut_by_bbox=node_modes_cut_by_bbox
        )
    cache_path.mkdir(parents=True, exist_ok=True)
    cached_file = cache_path.joinpath(f"{name}.graphjson")
    # Converted once into a network file beside it, which every later load reads
    converted = cache_path.joinpath(f"{name}.scgraph")
    if converted.exists():
        try:
            return GeoGraph.load_from_scgraph(str(converted))
        except ValueError:  # damaged, or another format: converted again
            pass
    if not cached_file.exists():
        if offline:
            raise FileNotFoundError(
                f"Geograph '{name}' is not in the cache ({cache_path}) and "
                "offline=True (or SCGRAPH_OFFLINE=1) forbids downloading it"
            )
        files.download_published_file(
            f"{built_in_geographs.GEOGRAPH_URL}/{name}.graphjson", cached_file
        )
    # Written in Hilbert order (nodes close on the globe get close ids): node ids
    # differ from the .graphjson's, which the nodes keep as their external_node_ids
    geograph = GeoGraph.load_from_graphjson(str(cached_file))
    geograph.node_mode_table = build_read_only_table(
        [{"name": None, "source": cached_file.name}]
    )
    # The save rounds the points to 1e-7 degree, as OSM: the file's compact
    # encoding (a few published ports have 9 decimals, from arcseconds)
    geograph.coordinate_dtype = "int32"
    with open(cached_file, "rb") as file:
        sha256 = hashlib.file_digest(file, "sha256").hexdigest()
    source = {
        "name": cached_file.name,
        "url": f"{built_in_geographs.GEOGRAPH_URL}/{cached_file.name}",
        "sha256": sha256,
    }
    try:
        geograph.metadata = {"sources": [source]}
        with log_step(logger, "convert the built-in network", {"name": name}):
            geograph.save_as_scgraph(str(converted))
    except OSError:
        # A cache that can't be written: the .graphjson is read at every load, its
        # nodes ordered as the file would have them
        geograph = GeoGraph._from_network_arrays(
            *geograph._get_network_arrays()
        )
        if len(geograph.nodes):  # as load_from_scgraph
            geograph.prepare(["snap_index"])
        return geograph
    del geograph  # one copy of the network in memory at a time
    return GeoGraph.load_from_scgraph(str(converted))


class GeoGraphNetworks:
    @staticmethod
    def load_geograph(
        name: str,
        *,
        network_release: str | None = None,
        content_sha256: str | None = None,
        bbox: Sequence[float] | None = None,
        node_modes_cut_by_bbox: list[str] | None = None,
        load_zones_when_needed: bool = False,
        load_shapes: bool = True,
        cache_dir: str | os.PathLike | None = None,
        offline: bool | None = None,
        lazy: bool = False,
    ) -> "GeoGraph | GeoGraphByZones":
        """
        Function:

        - Load a built-in GeoGraph by name, using a local cache.
        - A network release is a set of networks that the maintainers of scgraph build from open sources and publish together under one tag. A network of a network release is a released network. The name of a released network, such as `europe`, `world_sea` or `world_multimodal`, loads that network. `list_geographs` gives every name, and `guides/networks.md` describes each network (section *Released Networks*).
        - For such a name, the first call downloads the network file, decompresses it, checks its content, then keeps it in the cache. Later calls read the cache without any network request. The arguments `network_release`, `content_sha256` and `load_shapes` apply to these networks only. `select` gives a part of a network, such as its roads: `GeoGraph.load_geograph("europe").select(node_modes=["road"])`.
        - With `bbox`, the call returns one area of the network, such as the roads around Paris. The result is the same geograph as `load_geograph(name).select(bbox=...)`. For a released network, the call builds no graph of the whole network, so it takes less time and less memory than these two calls
        - With `bbox`, the call does not download the whole network when the network release has a zones file. This file holds the network cut into small pieces, the "zones". The call downloads only the zones that the box needs. The cache keeps them, and a later call downloads only the missing ones. The call uses the whole network file in two cases: the cache already holds it for the same `load_shapes`, or you give `content_sha256`, which is the digest of this file
        - The geograph records the default reduction of `create_reduction`, which its first query builds. A reduction makes the first query longer, and each later query faster. `guides/routing.md` (section *Graph Reduction*) says when to call `remove_reduction()`.
        - The points below apply to the seven networks of scgraph 3.6.0 (`marnet`, `us_freeway`, ...), which are published as `.graphjson` files.
        - On first call for a given name, downloads the .graphjson file from GitHub into the cache directory.
        - On subsequent calls, loads directly from cache without any network requests.
        - The first load converts the .graphjson into a network file beside it (`<name>.scgraph`, much faster to load), which later loads read; the .graphjson is kept, and a damaged conversion is made again from it.
        - The conversion orders the nodes along a Hilbert curve, so that nodes close on the globe get close ids: node ids differ from those of the .graphjson (lengths do not; of two routes of exactly equal length, another may be returned), and `external_node_ids[i]` is node i's id in the .graphjson (its id in scgraph 3.6.0). `load_from_graphjson` on the cached .graphjson keeps its numbering.
        - With `offline=True` (or the environment variable `SCGRAPH_OFFLINE=1`), never downloads: a geograph that is not in the cache raises a FileNotFoundError.

        Required Arguments:

        - `name`
            - Type: str
            - What: The name of the released or built-in geograph to load
            - Examples: 'europe', 'world_sea', 'north_america', 'world_multimodal'

        Optional Arguments, which are keyword-only. They come in the order of the questions that they answer: which file, what to load from it, where, when.

        - `network_release`
            - Type: str | None
            - What: The tag of the network release to load, for example 'networks-2026.11.20'
            - Default: None: the network release that this version of scgraph loads (`scgraph.network_distribution.network_release.TAG`)
        - `content_sha256`
            - Type: str | None
            - What: The `content_sha256` that the network file must have. It is the SHA-256 digest of the content of the file, and `get_scgraph_info` gives it. A file with another digest raises a ValueError. Pass it with `network_release` to load exactly the network of an earlier computation.
            - Default: None
        - `bbox`
            - Type: Sequence[float] | None
            - What: The bounding box of the area to load, `(south, west, north, east)` in degrees, as in `select`: a west larger than the east crosses longitude 180
            - Example: `load_geograph("europe", bbox=(48.6, 1.9, 49.1, 2.8))` loads the roads, the railways and the airports around Paris
            - Note: A route stays inside the box. So it can be longer than in the whole network, where the best road may leave the box for a few kilometers
            - Note: Add a margin of 20 km to your area. Without it, a port or an airport near the border of the box can lose its road, when this road is outside the box. This margin is 0.18 degrees of latitude. In longitude, it is 0.27 degrees at latitude 48, such as in Paris
            - Note: The box cuts some roads at its border into small pieces, which no route can leave. The load drops each piece of fewer than 10 nodes, as `select` does by default. To keep them, load the whole network and call `select` with `min_node_count_of_component`
            - Note: To keep one travel profile, call `select` on the result: `load_geograph("europe", bbox=(48.6, 1.9, 49.1, 2.8)).select(travel_profiles=["car"])`. The result has the same nodes and edges as one `select` of the whole network with all these arguments. `metadata["selection"]` records the arguments of the last call only
            - Note: To keep some classes of roads, load the whole network, and give `bbox` and `classes` in one call of `select`. `select` keeps a path from each port and each ferry to the kept roads, and this path can need one of the small pieces that the load has dropped. So with two calls, the result can have fewer roads near a port or a ferry
            - Default: None (the whole network)
        - `node_modes_cut_by_bbox`
            - Type: list[str] | None
            - What: The names of the node modes that the bbox cuts, as in `select`. The nodes of the other node modes all stay, so a route can leave the bbox by sea or by air
            - Example: `load_geograph("europe", bbox=(36.0, -9.5, 43.8, 3.3), node_modes_cut_by_bbox=["road", "rail", "rail_terminal"])` loads the roads and the railways of the Iberian Peninsula, with every sea lane, port and airport of the world
            - Default: None (the bbox cuts every node mode)
        - `load_zones_when_needed`
            - Type: bool
            - What: Whether to download only the parts of the network that each route needs. The file of the network is cut into small pieces, the zones, and each call of `get_route` downloads the zones of its route. Choose it for a few routes anywhere in a large network. For many routes in one area, `bbox` is faster
            - The call then always returns a `GeoGraphByZones`, so the same program works on every computer, also where the cache holds the whole network file. It answers `get_route`, with the metrics of `create_metric` and of `create_hours_metric`. For anything else, load an area with `bbox`, or load the whole network without this argument
            - Default: False
        - `load_shapes`
            - Type: bool
            - What: Whether to load the shapes of the edges. The shape of an edge is the list of points that draw it on a map between its two nodes. False downloads a file of about half the size. The route lengths are the same, and a `coordinate_path` then goes in a straight line from node to node.
            - Default: True
        - `cache_dir`
            - Type: str | os.PathLike | None
            - What: Path to the local cache directory where geograph files are stored
            - Default: None: the `SCGRAPH_CACHE_DIR` environment variable if set, else the platform's cache directory
                - Linux:   ~/.cache/scgraph/
                - macOS:   ~/Library/Caches/scgraph/
                - Windows: %LOCALAPPDATA%\\scgraph\\
        - `offline`
            - Type: bool | None
            - What: Whether to use only the cache, without any network request
            - Default: None: True if the environment variable `SCGRAPH_OFFLINE` is `1`, else False
        - `lazy`
            - Type: bool
            - What: Whether to delay loading/fetching the geograph until its first use
            - Default: False

        Raises:

        - `TypeError` if `load_zones_when_needed`, `load_shapes`, `offline` or `lazy` is not a bool (`offline` may also be None)
        - `TypeError` if `node_modes_cut_by_bbox` is a string (give a list of names)
        - `ValueError` before any download if the bbox is not four numbers, if its south is above its north, or if its west or its east is outside -180 to 180
        - `ValueError` before any download if `node_modes_cut_by_bbox` is given without `bbox`
        - `ValueError` if `load_zones_when_needed` is given with `bbox`, `content_sha256` or `lazy`, or for a network that is not loaded from a network release
        - `ValueError` after the download if the area holds no node, or if a name of `node_modes_cut_by_bbox` is not a node mode of the network
        - `ValueError` if `name` is not the name of a network that `list_geographs()` lists, also with `lazy=True`
        - `ValueError` if the downloaded file is damaged, or if it is not the file that scgraph records for the network release that it loads by default. The file does not enter the cache.
        - `ValueError` if the file does not have the digest of `content_sha256`, or if `network_release` is not a tag
        - `ValueError` with `load_zones_when_needed`, if this version of scgraph does not read the format version of the zones file. With `bbox`, the call then loads the whole network file, and a logging warning says so
        - `ValueError` if `network_release`, `content_sha256` or `load_shapes` is passed for a network that is not loaded from a network release
        - `FileNotFoundError` if the network release does not have the file, or with `offline` if the file is not in the cache. With `load_zones_when_needed`, this file is the zones file. A network release publishes `world_streets` as zones only: load it with `load_zones_when_needed=True` or with `bbox`
        - `ConnectionError` if the server refuses the download
        """
        from scgraph.geographs.geograph import LazyGeoGraph

        check_is_bool(load_shapes, "load_shapes")
        check_is_bool(lazy, "lazy")
        network_selection.check_bbox_and_node_modes_cut_by_bbox(
            bbox, node_modes_cut_by_bbox
        )
        check_is_bool(load_zones_when_needed, "load_zones_when_needed")
        if load_zones_when_needed and (bbox or content_sha256 or lazy):
            raise ValueError(
                "load_zones_when_needed=True takes no bbox, no content_sha256 and no "
                "lazy=True: it loads the zones that each route needs"
            )
        offline = resolve_offline(offline)
        # The name becomes a part of a path and of a URL, so no other name may pass
        known_names = (
            *RELEASED_GEOGRAPHS,
            *built_in_geographs.BUILT_IN_GEOGRAPHS,
        )
        if name not in known_names:
            raise ValueError(
                f"Unknown network {name!r}. Available: "
                f"{', '.join(known_names)}. Load a file of your own with "
                "load_from_scgraph or load_from_graphjson"
            )
        # The warning comes from this call, also for a lazy load that reads the
        # network later.
        built_in_geographs.warn_deprecated_load(name)
        load_now = partial(
            _load_network,
            name,
            cache_dir,
            offline,
            network_release,
            content_sha256,
            load_shapes,
            # With `lazy=True`, the load reads these two lists later, at the first use of
            # the geograph. The caller may change its lists before. So keep a copy
            None if bbox is None else tuple(bbox),
            node_modes_cut_by_bbox and tuple(node_modes_cut_by_bbox),
            load_zones_when_needed,
        )
        return LazyGeoGraph(load_now) if lazy else load_now()

    @staticmethod
    def list_geographs(
        cache_dir: str | os.PathLike | None = None,
    ) -> list[dict]:
        """
        Function:

        - List the networks that `load_geograph` takes, indicating which are already cached locally.
        - The published geographs are a fixed list, listed without any network request.
        - The list holds the seven networks of scgraph 3.6.0 and the networks of the network release that this version of scgraph loads (`scgraph.network_distribution.network_release.TAG`).

        Optional Arguments:

        - `cache_dir`
            - Type: str | None
            - What: Path to the local cache directory to check for cached files
            - Default: None: the `SCGRAPH_CACHE_DIR` environment variable if set, else the platform's cache directory
                - Linux:   ~/.cache/scgraph/
                - macOS:   ~/Library/Caches/scgraph/
                - Windows: %LOCALAPPDATA%\\scgraph\\

        Returns:

        - A list of dicts, one per available geograph, sorted by name:
            - `name`: str — the geograph name (without extension)
            - `cached`: bool — whether the file is already in the local cache (for a released network: its file of that release, with or without shapes). It is always False for a network that is published as zones only, because the cache holds its zones one by one
            - `kind`: str — `"released"` for a network of the network release, `"built-in"` for a network of scgraph 3.6.0
            - `description`: str — what the network holds
            - for `"released"`: `nodes`, `edges`, `download_mb` and `download_mb_without_shapes` (the size of the two downloads). A network that is published as zones only, such as `world_streets`, has no download of the whole network: both values are the size of all its zones. Also `data_up_to` (the time of the newest source data, or None when no source gives a time)
            - for `"built-in"`: `superseded_by`, the name of the released network that covers the same need with newer data; that network may hold more node modes (keep some with `select(node_modes=...)`), and its results differ
        """
        cache_path = resolve_cache_dir(cache_dir)
        release_folder = cache_path.joinpath(
            RELEASES_FOLDER, pinned_network_release.TAG
        )
        available = sorted(
            {
                *built_in_geographs.BUILT_IN_GEOGRAPHS,
                *RELEASED_GEOGRAPHS,
            }
        )
        rows = []
        for name in available:
            if name in RELEASED_GEOGRAPHS:
                is_cached = any(
                    release_folder.joinpath(
                        get_released_file_name(name, has_shapes)
                    ).is_file()
                    for has_shapes in (True, False)
                )
                about = {
                    "kind": "released",
                    **pinned_network_release.NETWORKS[name],
                }
            else:
                is_cached = cache_path.joinpath(f"{name}.graphjson").exists()
                about = {
                    "kind": "built-in",
                    **built_in_geographs.BUILT_IN_GEOGRAPHS[name],
                }
            rows.append({"name": name, "cached": is_cached, **about})
        return rows

    @staticmethod
    def clear_geograph_cache(
        cache_dir: str | os.PathLike | None = None,
        *,
        name: str | None = None,
        regions: Sequence[str] | None = None,
    ) -> None:
        """
        Function:

        - Remove what scgraph keeps in the local cache directory: the built-in geographs `load_geograph` downloaded (and their `.scgraph` conversions), the network files and the zones it downloaded from network releases (under `releases/`) and the networks `build_geograph` built (under `networks/`)
        - With `name`, remove only that network: its built-in geograph, its files of every network release, and its built networks of every list of regions and of every set of options
        - With `name` and `regions`, remove only the built network of these regions
        - scgraph puts a file `CACHEDIR.TAG` in the folders `networks/` and `releases/` when it creates them. A folder without this tag is yours: the method removes nothing in it, and a logging warning names it
        - Other files in the directory are kept; the directory itself is removed if nothing else is left in it
        - Do not call it during a build: it removes the lock of the build too
        - On Windows, the files of a network still loaded in this process can't be removed: they are left in place, with a logging warning that names them, until a later clear

        Optional Arguments:

        - `cache_dir`
            - Type: str | None
            - What: Path to the local cache directory to clear
            - Default: None: the `SCGRAPH_CACHE_DIR` environment variable if set, else the platform's cache directory
                - Linux:   ~/.cache/scgraph/
                - macOS:   ~/Library/Caches/scgraph/
                - Windows: %LOCALAPPDATA%\\scgraph\\
        - `name`
            - Type: str | None
            - What: The network to remove, by the name `load_geograph` or `build_geograph` take (not a pipeline module of one's own)
            - Default: None: every network
        - `regions`
            - Type: list[str] | None
            - What: With `name`, the regions of the built network to remove, as `build_geograph` takes them; the same regions in another order are the same build. The build of a sub-region, or of a list with other regions, is kept
            - Default: None: every list of regions
        """
        if name is not None and name not in {
            *built_in_geographs.BUILT_IN_GEOGRAPHS,
            *RELEASED_GEOGRAPHS,
            *BUILDABLE_NETWORKS,
        }:
            raise ValueError(f"Unknown network '{name}'")
        if regions is not None:
            regions = resolve_regions(regions)
            if name is None:
                raise ValueError(
                    f"Invalid regions {regions}: no name with them"
                )
        cache_path = resolve_cache_dir(cache_dir)
        root = cache_path.joinpath(NETWORKS_FOLDER)

        def left(function, path, excinfo):
            # A file still open (Windows: a network loaded in this process) stays, as
            # an orphan that a later clear removes; its folder then stays too
            if function is not os.rmdir:
                logger.warning("Left %s in the cache: %s", path, excinfo[1])

        def remove(path):
            try:
                if path.is_dir():
                    shutil.rmtree(path, onerror=left)
                else:
                    path.unlink(missing_ok=True)
            except OSError as error:
                left(None, path, (None, error, None))

        # Only what scgraph writes there, so that a folder given as the cache keeps the
        # user's own files; then the folder itself if nothing else is left
        for built_in in built_in_geographs.BUILT_IN_GEOGRAPHS:
            if name in (None, built_in) and regions is None:
                for suffix in (".graphjson", ".scgraph"):
                    remove(cache_path.joinpath(built_in + suffix))
        releases = cache_path.joinpath(RELEASES_FOLDER)
        if name is None:
            paths_in_each_folder = {
                root: root.glob("*"),
                releases: releases.glob("*"),
            }
            # Failed or interrupted builds
            works = cache_path.joinpath(WORK_FOLDER)
            for work_json in list(works.glob("*/scgraph_work.json")):
                remove(work_json.parent)
            if works.is_dir() and not any(works.iterdir()):
                works.rmdir()
        elif regions is None:
            paths_in_each_folder = {
                root: [root.joinpath(name)],
                releases: [
                    file
                    for has_shapes in (True, False)
                    for file in releases.glob(
                        f"*/{get_released_file_name(name, has_shapes)}"
                    )
                ]
                + list(releases.glob(f"*/{get_zones_file_name(name)}")),
            }
        else:
            # Only this entry's files: a sub-region is an entry of its own, in a sub-folder
            folder = root.joinpath(get_build_folder(name, regions, {}))
            paths_in_each_folder = {
                root: [*folder.glob("*.scgraph"), folder / CACHE_JSON]
            }
        for folder, paths in paths_in_each_folder.items():
            if not has_cache_tag(folder):
                if folder.exists():
                    logger.warning(
                        "Left %s: scgraph did not create this folder", folder
                    )
                continue
            # The tag goes last: a file that is still open stays (Windows), and a
            # later clear must find the tag
            for path in list(paths):
                if path.name != CACHEDIR_TAG_NAME:
                    remove(path)
            if len(list(folder.iterdir())) == 1:
                remove(folder)
        if cache_path.is_dir() and not any(cache_path.iterdir()):
            cache_path.rmdir()

    @staticmethod
    def list_geograph_cache(
        cache_dir: str | os.PathLike | None = None,
    ) -> list[dict]:
        """
        Function:

        - List what scgraph keeps in the local cache directory, read from disk only, without any network request
        - Unlike `list_geographs` and `list_buildable_geographs`, which list what can be loaded or built

        Optional Arguments:

        - `cache_dir`
            - Type: str | None
            - What: Path to the local cache directory
            - Default: None: the `SCGRAPH_CACHE_DIR` environment variable if set, else the platform's cache directory (as in `load_geograph`)

        Returns:

        - A list of dicts, one per file or folder:
            - `kind`: str — `"built-in"` (a built-in geograph `load_geograph` downloaded, `.graphjson`, or its conversion, `.scgraph`), `"released"` (a network file `load_geograph` downloaded from a network release, or the folder `<name>.zones` of the zones that an area or a route needed), `"built"` (a network `build_geograph` built) or `"building"` (the work folder of a build that is running, has failed or was interrupted; `clear_geograph_cache()` removes it)
            - `name`: str | None — the network name
            - `regions`: list[str] | None — the regions of a built network, read from the header of its file, if it has some
            - `file`: str — the path of the file or folder
            - `bytes`: int — its size
            - for `"released"` only: `network_release`, the tag of the network release
            - for `"built"` only: `options`, the dict of the options of the build (empty for a build without options), and `pipeline_version` and `scgraph`, the versions of the network's pipeline and of scgraph that built it, read from the file (None if it can't be read)
        """
        cache_path = resolve_cache_dir(cache_dir)
        info = [
            {
                "kind": "built-in",
                "name": name,
                "regions": None,
                "file": str(file),
                "bytes": file.stat().st_size,
            }
            for name in built_in_geographs.BUILT_IN_GEOGRAPHS
            for suffix in (".graphjson", ".scgraph")
            if (file := cache_path.joinpath(name + suffix)).is_file()
        ]
        for file in sorted(cache_path.glob(f"{RELEASES_FOLDER}/*/*")):
            if file.suffix not in (".scgraph", ".zones"):
                continue
            # The zones of a network are the files of one folder
            parts = [file] if file.is_file() else file.iterdir()
            info.append(
                {
                    "kind": "released",
                    "name": file.name.split(".")[0],
                    "regions": None,
                    "file": str(file),
                    "bytes": sum(part.stat().st_size for part in parts),
                    "network_release": file.parent.name,
                }
            )
        root = cache_path.joinpath(NETWORKS_FOLDER)
        for pointer in sorted(
            root.rglob(CACHE_JSON), key=lambda pointer: pointer.parent
        ):
            file = find_cached_file(pointer)
            if file is None:
                continue  # not cached
            name, *folders = pointer.parent.relative_to(root).parts
            try:
                header = network_file.get_scgraph_info(file)
                versions = (
                    header["pipeline"]["version"],
                    header["software"]["scgraph"],
                )
                options = header["pipeline"].get("options", {})
                regions = header["pipeline"]["regions"]
            except (ValueError, KeyError, TypeError, AttributeError):
                # A header that cannot be read gives no versions and no options.
                # The folder of one region gives its region.
                versions, options = (None, None), {}
                region = find_build_region(tuple(folders))
                regions = None if region is None else [region]
            info.append(
                {
                    "kind": "built",
                    "name": name,
                    "regions": regions,
                    "options": options,
                    "file": str(file),
                    "bytes": file.stat().st_size,
                    "pipeline_version": versions[0],
                    "scgraph": versions[1],
                }
            )
        for work in sorted(cache_path.glob(f"{WORK_FOLDER}/*")):
            info.append(
                {
                    "kind": "building",
                    "name": work.name.partition(".")[0],
                    "regions": None,
                    "file": str(work),
                    "bytes": sum(
                        f.stat().st_size for f in work.rglob("*") if f.is_file()
                    ),
                }
            )
        return info

    @staticmethod
    def build_geograph(
        name: (
            Literal[
                "eurostat_sea_lanes",
                "osm_extract_ways",
                "osm_region_multimodal",
                "osm_world_multimodal",
            ]
            | None
        ) = None,
        *,
        pipeline: types.ModuleType | None = None,
        regions: Sequence[str] | None = None,
        pipeline_options: dict | None = None,
        cache_dir: str | os.PathLike | None = None,
        work_dir: str | os.PathLike | None = None,
        rebuild: bool = False,
        offline: bool | None = None,
        lazy: bool = False,
    ) -> "GeoGraph":
        """
        Function:

        - Download the online sources of a reference network once. Build the network on this machine and keep it in the local cache. Later calls load the network from the cache, without any network request. A later call builds the network again when an upgrade of scgraph changes how the network is built
        - With `offline=True`, or with the environment variable `SCGRAPH_OFFLINE=1`, the call downloads nothing. It loads a network that another version of its pipeline built, with a warning. It refuses a network of another file format. It raises a FileNotFoundError when the cache does not hold the network
        - Sources can take several GB (an OpenStreetMap extract of a country): a download above 100 MB is announced with a logging warning before it starts; `logging.basicConfig(level=logging.INFO)` shows each download and the credit to cite, and the DEBUG level shows each step of the build with its counts
        - These networks differ from the files that `load_geograph` returns. Their nodes have other ids. The road and rail networks have more nodes. The load reduces the network, so a search does not visit these extra nodes (see `create_reduction`)
        - The header of the network file says what built the network: the pipeline, the sources, the software, and the date of the newest data of each source. `GeoGraph.get_scgraph_info(file)` reads this header
        - The cache keeps one network for each name, list of `regions` and set of `pipeline_options`
        - `GeoGraph.list_buildable_geographs()` lists the networks, their options and who to credit

        Required Arguments: one of `name` and `pipeline`

        - `name`
            - Type: str | None
            - What: The name of a network of scgraph (see `GeoGraph.list_buildable_geographs()`)
            - Note: The only argument that a call may give by position
        - `pipeline`
            - Type: module | None
            - Note: Keyword-only
            - What: A pipeline module of your own. It has the functions and constants that `scgraph.pipelines` asks of a pipeline. A copy of a pipeline of scgraph, adapted, is a good start. The cache keeps the network under the last part of the module name: `my.cycleways` is kept in `networks/cycleways/`. This last part must not be the name of a network of scgraph. Two modules with the same last part share one cache entry. `list_buildable_geographs` does not list the module

        Optional Arguments, which are keyword-only. They come in the order of the questions that they answer: which network, where the files are, when.

        - `regions`
            - Type: list[str] | None
            - What: The regions of a network that needs them. A network needs regions when `needs_regions` is True in `list_buildable_geographs()`, or when a source URL of your pipeline holds `{region}`. For `osm_region_multimodal`, a region is the path of an extract of Geofabrik, a site that publishes OpenStreetMap extracts. The path is the one in the download URL, such as `"europe/luxembourg"` or `"north-america/us/texas"`. https://download.geofabrik.de/index-v1-nogeom.json lists all the paths
            - Default: None
            - Note: The build sorts the regions and keeps each name once. So the same regions in another order give the same network. A call with one region gives a list with one name, such as `["europe/luxembourg"]`
            - Note: Several regions give one network. The build downloads the extract of each region and merges the extracts into one file. So a road that crosses the border of two regions stays joined. Only a pipeline whose download function takes several URLs can build several regions (`scgraph.pipelines`, *The download functions*)
            - Example: `GeoGraph.build_geograph("osm_region_multimodal", regions=["europe/france/haute-normandie", "europe/france/ile-de-france"])` builds the roads from Paris to the port of Le Havre
        - `pipeline_options`
            - Type: dict | None
            - What: The options of the network, as `{name: value}`: the choices of the caller that change the network. Each network has its own options: `list_buildable_geographs()` gives their names and their defaults. The docstring of its module, such as `scgraph.pipelines.osm_extract_ways`, describes each one. A value is a string, a number, a boolean, None, a list or a dict
            - Default: None: no option
            - Example: `GeoGraph.build_geograph("osm_extract_ways", pipeline_options={"url": "https://download.geofabrik.de/europe/monaco-latest.osm.pbf", "classes": ["primary", "secondary"]})`
            - Note: An option with its default value counts as an option that is not given. For `osm_extract_ways`, the same classes in another order are the same options
            - Note: An option that the network does not have raises a ValueError before any download. `osm_extract_ways` raises a ValueError before any download in three more cases. Its `url` does not end with `.osm.pbf`, `.osm` or `.osm.bz2`. A name in its `classes` is not a class. A name of its `travel_profiles` is unknown
        - `cache_dir`
            - Type: str | None
            - What: Path to the local cache directory
            - Default: None: the `SCGRAPH_CACHE_DIR` environment variable if set, else the platform's cache directory (as in `load_geograph`)
        - `work_dir`
            - Type: str | os.PathLike | None
            - What: The work folder, where the build keeps the downloaded sources and the files of its steps, so that a long build can be resumed
            - Default: None: a folder in the cache directory, which the build removes after it succeeds
            - Note: The build does not remove a folder that you give. A build that fails keeps its work folder, and the next call resumes from it
            - Note: The file `scgraph_work.json` of the folder records the pipeline, its `PIPELINE_VERSION`, the regions, the options and the version of scgraph. When the file records other values, the files of the folder may come from a build with other settings. In this case, the build empties its own folder. It refuses a `work_dir` that you give, with a RuntimeError, unless you pass `rebuild=True`. It always refuses a `work_dir` that holds files but no `scgraph_work.json`, or that holds the cache directory
        - `rebuild`
            - Type: bool
            - What: Whether to download the sources and build the network again even if the cache holds a current build. The build empties the work folder first, also a `work_dir` that an earlier build left: it deletes every file of this folder
            - Default: False
        - `offline`
            - Type: bool | None
            - What: Whether to use only the cache, without any network request
            - Default: None: True if the environment variable `SCGRAPH_OFFLINE` is `1`, else False
        - `lazy`
            - Type: bool
            - What: Whether to delay downloading or loading the geograph until its first use
            - Default: False

        Returns:

        - The GeoGraph of the network (a LazyGeoGraph if `lazy`); `scgraph_file` gives the path of its network file

        Raises:

        - `RuntimeError` if `work_dir` holds the files of a build of another version and `rebuild` is false
        - `RuntimeError` if `work_dir` holds files but no `scgraph_work.json`, or if another call builds this network or uses this `work_dir` now
        - `ValueError` if `work_dir` holds the cache directory
        - `TypeError` if `regions` or the option `classes` is a string (give a list of names), if the option `load_speed_limits` or `add_elevations` is not a bool, or if `rebuild` or `lazy` is not a bool
        - `ValueError` when the call gives neither `name` nor `pipeline`, or gives both
        - `ValueError` for an unknown `name`, or for a pipeline module that has the name of a network of scgraph
        - `ValueError` for regions that are missing, refused or invalid, for a region without a source, or for several regions with a pipeline whose download takes one URL
        - `ValueError` for an option that the network does not have, or for a missing option. The call raises the errors of this list before any large download
        - `ValueError` with `offline`, for `rebuild=True` or for a cached network of another file format
        - `FileNotFoundError` with `offline` if the network is not in the cache
        - `ImportError` for the OpenStreetMap networks if `osmium` is not installed (`pip install scgraph[osm]`), before downloading the extract
        - `requests.HTTPError` or `ConnectionError` if a source can't be downloaded; a network already cached stays there. A build that fails keeps its downloaded sources in the work folder (`.work/` of the cache directory). The next call resumes from it. `clear_geograph_cache()` removes it
        """
        from scgraph.geographs.geograph import GeoGraph, LazyGeoGraph

        check_is_bool(rebuild, "rebuild")
        check_is_bool(lazy, "lazy")
        offline = resolve_offline(offline)
        # A copy, so that a later change of the caller's list does not reach a lazy build
        regions = None if regions is None else resolve_regions(regions)
        if lazy:
            options_copy = (
                dict(pipeline_options) if pipeline_options is not None else None
            )
            return LazyGeoGraph(
                lambda: GeoGraph.build_geograph(
                    name,
                    pipeline=pipeline,
                    regions=regions,
                    pipeline_options=options_copy,
                    cache_dir=cache_dir,
                    work_dir=work_dir,
                    rebuild=rebuild,
                    offline=offline,
                )
            )
        from scgraph.pipelines.network_builder import build_network_file

        network_path = build_network_file(
            name,
            regions,
            cache_dir,
            pipeline=pipeline,
            pipeline_options=pipeline_options,
            work_dir=work_dir,
            rebuild=rebuild,
            offline=offline,
        )
        return GeoGraph.load_from_scgraph(network_path)

    @staticmethod
    def list_buildable_geographs() -> list[dict]:
        """
        Function:

        - List the networks that `build_geograph` builds from their online sources, without any network request
        - Unlike `list_geographs`, which lists the published files that `load_geograph` returns
        - `list_geograph_cache` lists the builds that the cache already holds, with their options

        Returns:

        - A list of dicts, one per network, sorted by name:
            - `name`: str — the value to pass as `name`
            - `description`: str — what the network is and where it comes from
            - `credit`: str — who to credit with results
            - `license`: str — the licences of the sources (SPDX identifiers; `NOASSERTION` when not established)
            - `needs_regions`: bool — whether `build_geograph` needs `regions`
            - `required_options`: list[str] — the options that `build_geograph` needs for this network
            - `option_defaults`: dict — the default of each option that a caller may give
        """
        from scgraph.pipelines.network_builder import (
            find_pipeline_options,
            find_url_names,
            join_source_values,
        )

        listing = []
        for name in BUILDABLE_NETWORKS:
            network = importlib.import_module(f"scgraph.pipelines.{name}")
            needs_regions = "region" in find_url_names(network)
            required_options, option_defaults = find_pipeline_options(network)
            listing.append(
                {
                    "name": name,
                    "description": " ".join(
                        network.__doc__.split("\n\n")[0].split()
                    ),
                    "credit": join_source_values(network, "credit"),
                    "license": join_source_values(network, "license"),
                    "needs_regions": needs_regions,
                    "required_options": required_options,
                    "option_defaults": option_defaults,
                }
            )
        return listing
