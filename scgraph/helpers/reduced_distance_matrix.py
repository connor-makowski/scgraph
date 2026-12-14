"""Upward-graph distance matrix on a reduced graph (pure-Python kernel).

`scgraph/cpp/src/reduced_distance_matrix.hpp` explains the algorithm, the
profiles of each level, and why the result is exact. This module mirrors that
algorithm in pure Python for builds without the C++ extension.
"""

from collections.abc import Sequence
import heapq
import math


def _run_dijkstra_to_targets(
    graph: list[dict[int, int | float]],
    seeds: list[tuple[int, float]],
    is_target: list[bool],
    target_count: int,
) -> dict[int, float]:
    """Run Dijkstra on `graph` from `seeds` until all targets are settled."""
    if not seeds or target_count == 0:
        return {}
    distances: dict[int, float] = {}
    open_leaves: list[tuple[float, int]] = []
    for node_id, distance in seeds:
        if not math.isfinite(distance):
            continue
        previous = distances.get(node_id)
        if previous is None or distance < previous:
            distances[node_id] = distance
            heapq.heappush(open_leaves, (distance, node_id))

    remaining = target_count
    while open_leaves:
        current_distance, node_id = heapq.heappop(open_leaves)
        if current_distance > distances[node_id]:
            continue
        if is_target[node_id]:
            remaining -= 1
            if remaining == 0:
                break
        for neighbor_id, weight in graph[node_id].items():
            if not math.isfinite(weight):
                continue
            next_distance = current_distance + weight
            previous = distances.get(neighbor_id)
            if previous is None or next_distance < previous:
                distances[neighbor_id] = next_distance
                heapq.heappush(open_leaves, (next_distance, neighbor_id))
    return distances


def _project_profiles_one_level(
    level: object,
    input_profiles: list[list[tuple[int, float]]],
    inverse: bool,
) -> list[list[tuple[int, float]]]:
    """Project boundary profiles upward through one reduction level."""
    is_reduced = level.is_reduced  # type: ignore[attr-defined]
    node_to_kept_id = level._node_to_kept_id  # type: ignore[attr-defined]
    reduced_graph = (
        level.reduced_inverse_graph  # type: ignore[attr-defined]
        if inverse
        else level.reduced_graph  # type: ignore[attr-defined]
    )
    output_profiles: list[list[tuple[int, float]]] = []
    for profile in input_profiles:
        best_by_kept_id: dict[int, float] = {}
        for node_id, start_distance in profile:
            if not math.isfinite(start_distance):
                continue
            if not is_reduced[node_id]:
                kept_id = node_to_kept_id[node_id]
                if kept_id >= 0:
                    prev = best_by_kept_id.get(kept_id)
                    if prev is None or start_distance < prev:
                        best_by_kept_id[kept_id] = start_distance
            else:
                for kept_orig_id, weight in reduced_graph[node_id].items():
                    if not math.isfinite(weight):
                        continue
                    kept_id = node_to_kept_id[kept_orig_id]
                    if kept_id >= 0:
                        candidate = start_distance + weight
                        prev = best_by_kept_id.get(kept_id)
                        if prev is None or candidate < prev:
                            best_by_kept_id[kept_id] = candidate
        output_profiles.append(list(best_by_kept_id.items()))
    return output_profiles


def compute_reduced_distance_matrix(
    root: object,
    origin_ids: Sequence[int],
    destination_node_groups: Sequence[Sequence[int]],
    dist_multiplier: float = 1.0,
    origin_off_graph_dists: Sequence[float] | None = None,
    destination_off_graph_dists: Sequence[float] | None = None,
) -> tuple[list[list[int | float | None]], int]:
    """Compute a distance matrix on a reduced pure-Python `Graph`.

    Args:
        root: A pure-Python `Graph` with an active or configured reduction.
        origin_ids: Origin node ids.
        destination_node_groups: Destination node id groups (one id per point,
            or all node ids of a junction with turn restrictions).
        dist_multiplier: Factor that scales each graph distance.
        origin_off_graph_dists: Optional off-graph distance for each origin.
        destination_off_graph_dists: Optional off-graph distance for each
            destination.

    Returns:
        `(matrix, failed_pairs)` where `matrix` has `len(origin_ids)` rows and
        `len(destination_node_groups)` columns, with `None` for unreachable
        pairs, and `failed_pairs` is the count of unreachable pairs.
    """
    root._ensure_reduction()  # type: ignore[attr-defined]
    if root._reduction is None:  # type: ignore[attr-defined]
        raise ValueError("Graph has no reduction.")

    root_node_count = len(root.graph)  # type: ignore[attr-defined]
    for node_id in origin_ids:
        if node_id < 0 or node_id >= root_node_count:
            raise IndexError("Origin node id out of range.")
    for group in destination_node_groups:
        for node_id in group:
            if node_id < 0 or node_id >= root_node_count:
                raise IndexError("Destination node id out of range.")

    origin_count = len(origin_ids)
    destination_count = len(destination_node_groups)
    has_off = (
        origin_off_graph_dists is not None
        and destination_off_graph_dists is not None
    )
    if has_off and (
        len(origin_off_graph_dists) != origin_count
        or len(destination_off_graph_dists) != destination_count
    ):
        raise ValueError(
            "off-graph distance lists must match origin and destination counts"
        )
    if origin_count == 0 or destination_count == 0:
        return ([[] for _ in range(origin_count)], 0)

    levels: list[object] = []
    current: object | None = root
    while current is not None and current._reduction is not None:  # type: ignore[attr-defined]
        current._ensure_kept_graph()  # type: ignore[attr-defined]
        levels.append(current)
        current = current._second_level_graph  # type: ignore[attr-defined]

    level_count = len(levels)
    top_graph: list[dict[int, int | float]] = levels[-1]._kept_graph  # type: ignore[attr-defined]
    top_node_count = len(top_graph)

    # Deduplicate origins and destination groups.
    unique_origin_ids: list[int] = []
    seen_origins: dict[int, int] = {}
    origin_index_in_unique: list[int] = []
    for node_id in origin_ids:
        unique_index = seen_origins.get(node_id)
        if unique_index is None:
            unique_index = len(unique_origin_ids)
            seen_origins[node_id] = unique_index
            unique_origin_ids.append(node_id)
        origin_index_in_unique.append(unique_index)

    unique_destination_groups: list[tuple[int, ...]] = []
    seen_destinations: dict[tuple[int, ...], int] = {}
    destination_index_in_unique: list[int] = []
    for group in destination_node_groups:
        key = tuple(sorted(set(group)))
        unique_index = seen_destinations.get(key)
        if unique_index is None:
            unique_index = len(unique_destination_groups)
            seen_destinations[key] = unique_index
            unique_destination_groups.append(key)
        destination_index_in_unique.append(unique_index)

    unique_origin_count = len(unique_origin_ids)
    unique_destination_count = len(unique_destination_groups)
    inf = float("inf")

    # Phase 1: Upward projection from level 0 to top level L.
    forward_profiles: list[list[list[tuple[int, float]]]] = [
        [[(node_id, 0.0)] for node_id in unique_origin_ids]
    ]
    backward_profiles: list[list[list[tuple[int, float]]]] = [
        [
            [(node_id, 0.0) for node_id in group]
            for group in unique_destination_groups
        ]
    ]
    for level in levels:
        forward_profiles.append(
            _project_profiles_one_level(level, forward_profiles[-1], False)
        )
        backward_profiles.append(
            _project_profiles_one_level(level, backward_profiles[-1], True)
        )

    for profile in backward_profiles[level_count]:
        profile.sort(key=lambda pair: pair[1])

    # Phase 2: Solve top-level matrix on G_L.
    unique_distances: list[list[float]] = [
        [inf] * unique_destination_count for _ in range(unique_origin_count)
    ]

    top_origin_node_ids: list[int] = []
    index_in_top_origins: dict[int, int] = {}
    for profile in forward_profiles[level_count]:
        for node_id, _ in profile:
            if node_id not in index_in_top_origins:
                index_in_top_origins[node_id] = len(top_origin_node_ids)
                top_origin_node_ids.append(node_id)

    top_destination_node_ids: list[int] = []
    index_in_top_destinations: dict[int, int] = {}
    is_top_destination = [False] * top_node_count
    for profile in backward_profiles[level_count]:
        for node_id, _ in profile:
            if node_id not in index_in_top_destinations:
                index_in_top_destinations[node_id] = len(
                    top_destination_node_ids
                )
                top_destination_node_ids.append(node_id)
                is_top_destination[node_id] = True

    top_origin_count = len(top_origin_node_ids)
    top_destination_count = len(top_destination_node_ids)

    if (
        top_node_count > 0
        and top_origin_count > 0
        and top_destination_count > 0
    ):
        use_top_node_table = (
            top_origin_count < unique_origin_count
            and top_origin_count * top_destination_count <= 4_000_000
        )
        if use_top_node_table:
            top_table: list[list[float]] = []
            for node_id in top_origin_node_ids:
                settled = _run_dijkstra_to_targets(
                    top_graph,
                    [(node_id, 0.0)],
                    is_top_destination,
                    top_destination_count,
                )
                top_table.append(
                    [
                        settled.get(target_id, inf)
                        for target_id in top_destination_node_ids
                    ]
                )
            backward_indexed = [
                [
                    (index_in_top_destinations[node_id], distance)
                    for node_id, distance in profile
                ]
                for profile in backward_profiles[level_count]
            ]
            for i, forward in enumerate(forward_profiles[level_count]):
                if not forward:
                    continue
                origin_to_target = [inf] * top_destination_count
                for node_id, origin_distance in forward:
                    table_row = top_table[index_in_top_origins[node_id]]
                    for target_index in range(top_destination_count):
                        candidate = origin_distance + table_row[target_index]
                        if candidate < origin_to_target[target_index]:
                            origin_to_target[target_index] = candidate
                output_row = unique_distances[i]
                for j, backward in enumerate(backward_indexed):
                    best = inf
                    for target_index, destination_distance in backward:
                        if destination_distance >= best:
                            break
                        candidate = (
                            origin_to_target[target_index]
                            + destination_distance
                        )
                        if candidate < best:
                            best = candidate
                    output_row[j] = best
        else:
            for i, forward in enumerate(forward_profiles[level_count]):
                if not forward:
                    continue
                settled = _run_dijkstra_to_targets(
                    top_graph,
                    forward,
                    is_top_destination,
                    top_destination_count,
                )
                output_row = unique_distances[i]
                for j, backward in enumerate(backward_profiles[level_count]):
                    best = inf
                    for node_id, destination_distance in backward:
                        if destination_distance >= best:
                            break
                        distance_to_node = settled.get(node_id)
                        if distance_to_node is not None:
                            candidate = distance_to_node + destination_distance
                            if candidate < best:
                                best = candidate
                    output_row[j] = best

    for i, origin_id in enumerate(unique_origin_ids):
        output_row = unique_distances[i]
        for j, group in enumerate(unique_destination_groups):
            if origin_id in group:
                output_row[j] = 0.0

    # Phase 3: Lower-level intra-chain refinement (levels L-1 down to 0).
    for level_index in range(level_count - 1, -1, -1):
        level = levels[level_index]
        chain_ids = level.reduced_node_chain_ids  # type: ignore[attr-defined]
        if not chain_ids:
            continue
        level_graph: list[dict[int, int | float]] = level.graph  # type: ignore[attr-defined]

        destinations_by_chain: dict[
            int, list[tuple[int, float, list[tuple[int, float]]]]
        ] = {}
        for j, backward in enumerate(backward_profiles[level_index]):
            per_chain: dict[int, list[tuple[int, float]]] = {}
            for node_id, distance in backward:
                if not math.isfinite(distance):
                    continue
                chain_id = chain_ids[node_id]
                if chain_id is not None and chain_id >= 0:
                    per_chain.setdefault(chain_id, []).append(
                        (node_id, distance)
                    )
            for chain_id, entries in per_chain.items():
                min_distance = min(distance for _, distance in entries)
                destinations_by_chain.setdefault(chain_id, []).append(
                    (j, min_distance, entries)
                )

        if not destinations_by_chain:
            continue

        origins_by_chain: dict[
            int, list[tuple[int, float, list[tuple[int, float]]]]
        ] = {}
        for i, forward in enumerate(forward_profiles[level_index]):
            per_chain = {}
            for node_id, distance in forward:
                if not math.isfinite(distance):
                    continue
                chain_id = chain_ids[node_id]
                if (
                    chain_id is not None
                    and chain_id >= 0
                    and chain_id in destinations_by_chain
                ):
                    per_chain.setdefault(chain_id, []).append(
                        (node_id, distance)
                    )
            for chain_id, entries in per_chain.items():
                min_distance = min(distance for _, distance in entries)
                origins_by_chain.setdefault(chain_id, []).append(
                    (i, min_distance, entries)
                )

        for chain_id, origin_bucket in origins_by_chain.items():
            destination_bucket = destinations_by_chain[chain_id]
            for i, origin_min_distance, origin_entries in origin_bucket:
                output_row = unique_distances[i]
                surviving: list[tuple[int, list[tuple[int, float]]]] = []
                max_limit = -inf
                for (
                    j,
                    destination_min_distance,
                    destination_entries,
                ) in destination_bucket:
                    current_best = output_row[j]
                    if (
                        origin_min_distance + destination_min_distance
                        < current_best
                    ):
                        surviving.append((j, destination_entries))
                        needed = current_best - destination_min_distance
                        if needed > max_limit:
                            max_limit = needed
                if not surviving:
                    continue

                chain_distances: dict[int, float] = {}
                open_leaves: list[tuple[float, int]] = []
                for node_id, distance in origin_entries:
                    if distance < max_limit:
                        prev = chain_distances.get(node_id)
                        if prev is None or distance < prev:
                            chain_distances[node_id] = distance
                            heapq.heappush(open_leaves, (distance, node_id))

                while open_leaves:
                    current_distance, node_id = heapq.heappop(open_leaves)
                    if current_distance > chain_distances[node_id]:
                        continue
                    if current_distance >= max_limit:
                        break
                    for neighbor_id, weight in level_graph[node_id].items():
                        if chain_ids[neighbor_id] != chain_id:
                            continue
                        if not math.isfinite(weight):
                            continue
                        next_distance = current_distance + weight
                        if next_distance < max_limit:
                            prev = chain_distances.get(neighbor_id)
                            if prev is None or next_distance < prev:
                                chain_distances[neighbor_id] = next_distance
                                heapq.heappush(
                                    open_leaves, (next_distance, neighbor_id)
                                )

                for j, destination_entries in surviving:
                    best = output_row[j]
                    for node_id, destination_distance in destination_entries:
                        reached = chain_distances.get(node_id)
                        if reached is not None:
                            candidate = reached + destination_distance
                            if candidate < best:
                                best = candidate
                    output_row[j] = best

    # Expand unique matrix to full origin_count x destination_count matrix.
    matrix: list[list[int | float | None]] = []
    failed_pairs = 0
    for i in range(origin_count):
        origin_id = origin_ids[i]
        origin_extra = origin_off_graph_dists[i] if has_off else 0.0
        source_row = unique_distances[origin_index_in_unique[i]]
        row: list[int | float | None] = []
        for j in range(destination_count):
            group = destination_node_groups[j]
            if group and origin_id == group[0]:
                row.append(0.0)
            else:
                distance = source_row[destination_index_in_unique[j]]
                if math.isfinite(distance):
                    if has_off:
                        assert destination_off_graph_dists is not None
                        row.append(
                            (distance * dist_multiplier)
                            + origin_extra
                            + destination_off_graph_dists[j]
                        )
                    else:
                        row.append(distance * dist_multiplier)
                else:
                    row.append(None)
                    failed_pairs += 1
        matrix.append(row)

    return matrix, failed_pairs
