"""Pure-Python ALT (A*, Landmarks, and Triangle inequality) landmark tables and searches.

This module is internal. `scgraph/cpp/src/alt_landmarks.hpp` explains the algorithm,
data layout, component allocation, and Goldberg-Harrelson average potential with an
example. Read it first.

Both versions allocate landmarks across weakly connected components and break ties by
smallest node id, so both choose the exact same landmark node ids.
"""

from heapq import heappop, heappush
from math import floor, isfinite

from scgraph.errors import NOT_CONNECTED_MESSAGE, PathNotFoundError
from scgraph.graph_utils import _last_search_in_thread


def _run_dijkstra_distances(
    graph: list[dict[int, int | float]], source: int
) -> list[float]:
    n = len(graph)
    inf = float("inf")
    dist = [inf] * n
    dist[source] = 0.0
    pq: list[tuple[float, int]] = [(0.0, source)]
    while pq:
        d, u = heappop(pq)
        if d > dist[u]:
            continue
        for v, w in graph[u].items():
            nd = d + w
            if nd < dist[v]:
                dist[v] = nd
                heappush(pq, (nd, v))
    return dist


def _is_kept_graph_symmetric(
    search_graph: list[dict[int, int | float]],
    search_inverse_graph: list[dict[int, int | float]],
    is_reduced: list[bool] | None,
) -> bool:
    for u, fwd_row in enumerate(search_graph):
        if is_reduced is not None and is_reduced[u]:
            continue
        if fwd_row != search_inverse_graph[u]:
            return False
    return True


_MAX_ACTIVE_LANDMARKS = 6


def _find_representative_node(
    entries: dict[int, int | float], node_to_tid: list[int]
) -> int:
    best_node = -1
    best_dist = float("inf")
    for nid, dist in entries.items():
        if node_to_tid[nid] >= 0 and dist < best_dist:
            best_dist = float(dist)
            best_node = nid
    return best_node


def _reconstruct_path(end_node: int, pred: list[int]) -> list[int]:
    path = []
    cur = end_node
    while cur != -1:
        path.append(cur)
        cur = pred[cur]
    path.reverse()
    return path


class AltLandmarks:
    """Landmark distance tables and searches for `Graph.alt` and `Graph.bidirectional_alt`."""

    def __init__(
        self,
        num_landmarks: int,
        is_symmetric: bool,
        landmark_ids: list[int],
        node_to_table_id: list[int],
        dist_from: list[list[float]],
        dist_to: list[list[float]],
    ) -> None:
        self._num_landmarks = num_landmarks
        self._is_symmetric = is_symmetric
        self.landmark_ids = landmark_ids
        self._node_to_table_id = node_to_table_id
        # One K-element list per kept node (indexed by table_id)
        self._dist_from = dist_from
        self._dist_to = dist_to

    @classmethod
    def build(
        cls,
        search_graph: list[dict[int, int | float]],
        search_inverse_graph: list[dict[int, int | float]],
        is_reduced: list[bool] | None,
        num_landmarks: int,
    ) -> "AltLandmarks":
        if isinstance(num_landmarks, bool) or not isinstance(
            num_landmarks, int
        ):
            raise TypeError(
                f"num_landmarks must be an int, not {num_landmarks!r}"
            )
        if num_landmarks < 1:
            raise ValueError(
                f"num_landmarks must be 1 or more, not {num_landmarks}"
            )
        for row in search_graph:
            for weight in row.values():
                if not (weight >= 0.0):
                    raise ValueError(
                        "ALT landmarks require non-negative edge weights"
                    )

        n = len(search_graph)
        node_to_table_id = [-1] * n
        kept_nodes: list[int] = []
        for u in range(n):
            if is_reduced is None or not is_reduced[u]:
                node_to_table_id[u] = len(kept_nodes)
                kept_nodes.append(u)
        kept_count = len(kept_nodes)
        if kept_count == 0:
            return cls(0, True, [], node_to_table_id, [], [])

        is_symmetric = _is_kept_graph_symmetric(
            search_graph, search_inverse_graph, is_reduced
        )

        # Find weakly connected components of kept nodes
        visited = bytearray(n)
        components: list[list[int]] = []
        for start in kept_nodes:
            if visited[start]:
                continue
            comp: list[int] = []
            visited[start] = 1
            stack = [start]
            while stack:
                u = stack.pop()
                comp.append(u)
                for adj in (search_graph[u], search_inverse_graph[u]):
                    for v in adj:
                        if (
                            is_reduced is None or not is_reduced[v]
                        ) and not visited[v]:
                            visited[v] = 1
                            stack.append(v)
            comp.sort()
            components.append(comp)

        components.sort(key=lambda c: (-len(c), c[0]))

        total_landmarks = min(num_landmarks, kept_count)
        num_comps = len(components)
        alloc = [0] * num_comps
        remainders = [0.0] * num_comps
        assigned = 0
        for i, comp in enumerate(components):
            exact = total_landmarks * len(comp) / kept_count
            alloc[i] = min(len(comp), floor(exact))
            remainders[i] = exact - alloc[i]
            assigned += alloc[i]
        comp_order = sorted(
            range(num_comps),
            key=lambda i: (
                -remainders[i],
                -len(components[i]),
                components[i][0],
            ),
        )
        for idx in comp_order:
            if assigned >= total_landmarks:
                break
            if alloc[idx] < len(components[idx]):
                alloc[idx] += 1
                assigned += 1

        inf = float("inf")
        dist_from = [[inf] * total_landmarks for _ in range(kept_count)]
        dist_to = (
            []
            if is_symmetric
            else [[inf] * total_landmarks for _ in range(kept_count)]
        )
        landmark_ids: list[int] = []
        min_dist = [inf] * n
        is_chosen = bytearray(n)
        l_idx = 0

        for c_idx, comp in enumerate(components):
            count = alloc[c_idx]
            if count == 0:
                continue
            seed = comp[0]
            d_from = _run_dijkstra_distances(search_graph, seed)
            first_l = seed
            best_d = -1.0
            for u in comp:
                du = d_from[u]
                if isfinite(du) and du > best_d:
                    best_d = du
                    first_l = u
            if first_l == seed and len(comp) > 1 and not is_symmetric:
                d_to = _run_dijkstra_distances(search_inverse_graph, seed)
                best_d = -1.0
                for u in comp:
                    du = d_to[u]
                    if isfinite(du) and du > best_d:
                        best_d = du
                        first_l = u

            current_l = first_l
            for k in range(count):
                is_chosen[current_l] = 1
                landmark_ids.append(current_l)
                d_from = _run_dijkstra_distances(search_graph, current_l)
                for u in comp:
                    tid = node_to_table_id[u]
                    df = d_from[u]
                    dist_from[tid][l_idx] = df
                    if df < min_dist[u]:
                        min_dist[u] = df
                if not is_symmetric:
                    d_to = _run_dijkstra_distances(
                        search_inverse_graph, current_l
                    )
                    for u in comp:
                        tid = node_to_table_id[u]
                        dt = d_to[u]
                        dist_to[tid][l_idx] = dt
                        if dt < min_dist[u]:
                            min_dist[u] = dt
                l_idx += 1

                if k + 1 < count:
                    next_l = -1
                    max_min_d = -1.0
                    for u in comp:
                        if is_chosen[u]:
                            continue
                        du = min_dist[u]
                        if isfinite(du) and du > max_min_d:
                            max_min_d = du
                            next_l = u
                    if next_l == -1:
                        for u in comp:
                            if not is_chosen[u]:
                                next_l = u
                                break
                    current_l = next_l

        return cls(
            total_landmarks,
            is_symmetric,
            landmark_ids,
            node_to_table_id,
            dist_from,
            dist_to,
        )

    def _build_target_bounds(
        self, dest_dict: dict[int, int | float]
    ) -> tuple[list[float], list[float], float]:
        k = self._num_landmarks
        inf = float("inf")
        from_l = [inf] * k
        to_l = [-inf] * k
        min_exit = 0.0
        has_untracked = False
        node_to_tid = self._node_to_table_id
        dist_from = self._dist_from
        dist_to = dist_from if self._is_symmetric else self._dist_to

        for did, ddist in dest_dict.items():
            if ddist < min_exit:
                min_exit = float(ddist)
            tid = node_to_tid[did]
            if tid < 0:
                has_untracked = True
                continue
            if has_untracked:
                continue
            row_from = dist_from[tid]
            row_to = dist_to[tid]
            for i in range(k):
                df = row_from[i]
                if isfinite(df):
                    cand = df + ddist
                    if cand < from_l[i]:
                        from_l[i] = cand
                dt = row_to[i]
                if not isfinite(dt):
                    to_l[i] = inf
                else:
                    cand = dt - ddist
                    if cand > to_l[i]:
                        to_l[i] = cand
        if has_untracked:
            from_l = [inf] * k
            to_l = [inf] * k
        return from_l, to_l, min_exit

    def _build_source_bounds(
        self, origin_dict: dict[int, int | float]
    ) -> tuple[list[float], list[float], float]:
        k = self._num_landmarks
        inf = float("inf")
        from_l = [-inf] * k
        to_l = [inf] * k
        min_start = 0.0
        has_untracked = False
        node_to_tid = self._node_to_table_id
        dist_from = self._dist_from
        dist_to = dist_from if self._is_symmetric else self._dist_to

        for oid, odist in origin_dict.items():
            if odist < min_start:
                min_start = float(odist)
            tid = node_to_tid[oid]
            if tid < 0:
                has_untracked = True
                continue
            if has_untracked:
                continue
            row_from = dist_from[tid]
            row_to = dist_to[tid]
            for i in range(k):
                df = row_from[i]
                if not isfinite(df):
                    from_l[i] = inf
                else:
                    cand = df - odist
                    if cand > from_l[i]:
                        from_l[i] = cand
                dt = row_to[i]
                if isfinite(dt):
                    cand = odist + dt
                    if cand < to_l[i]:
                        to_l[i] = cand
        if has_untracked:
            from_l = [inf] * k
            to_l = [inf] * k
        return from_l, to_l, min_start

    def _select_active_bi(
        self,
        origin_dict: dict[int, int | float],
        dest_dict: dict[int, int | float],
        t_from: list[float],
        t_to: list[float],
        s_from: list[float],
        s_to: list[float],
    ) -> list[int]:
        k = self._num_landmarks
        if k == 0:
            return []
        rep_o = _find_representative_node(origin_dict, self._node_to_table_id)
        rep_d = _find_representative_node(dest_dict, self._node_to_table_id)
        if rep_o >= 0:
            otid = self._node_to_table_id[rep_o]
            o_from = self._dist_from[otid]
            o_to = o_from if self._is_symmetric else self._dist_to[otid]
        else:
            o_from = o_to = None
        if rep_d >= 0:
            dtid = self._node_to_table_id[rep_d]
            d_from = self._dist_from[dtid]
            d_to = d_from if self._is_symmetric else self._dist_to[dtid]
        else:
            d_from = d_to = None
        scores: list[tuple[float, int]] = []
        neg_inf = float("-inf")
        for i in range(k):
            has_tf = isfinite(t_from[i])
            has_tt = isfinite(t_to[i])
            has_sf = isfinite(s_from[i])
            has_st = isfinite(s_to[i])
            if not has_tf and not has_tt and not has_sf and not has_st:
                continue
            score = neg_inf
            if o_from is not None and o_to is not None:
                if has_tf and isfinite(o_from[i]):
                    cand = t_from[i] - o_from[i]
                    if cand > score:
                        score = cand
                if has_tt and isfinite(o_to[i]):
                    cand = o_to[i] - t_to[i]
                    if cand > score:
                        score = cand
            if d_from is not None and d_to is not None:
                if has_sf and isfinite(d_from[i]):
                    cand = d_from[i] - s_from[i]
                    if cand > score:
                        score = cand
                if has_st and isfinite(d_to[i]):
                    cand = s_to[i] - d_to[i]
                    if cand > score:
                        score = cand
            scores.append((score, i))
        if len(scores) > _MAX_ACTIVE_LANDMARKS:
            scores.sort(key=lambda item: (-item[0], item[1]))
            scores = scores[:_MAX_ACTIVE_LANDMARKS]
        return [i for _, i in scores]

    def _forward_heuristic(
        self,
        node_id: int,
        t_from: list[float],
        t_to: list[float],
        floor_val: float,
    ) -> float:
        tid = self._node_to_table_id[node_id]
        if tid < 0 or self._num_landmarks == 0:
            return floor_val
        best = floor_val
        row_from = self._dist_from[tid]
        if self._is_symmetric:
            for i in range(self._num_landmarks):
                d = row_from[i]
                if isfinite(d):
                    tf = t_from[i]
                    if isfinite(tf):
                        lb = tf - d
                        if lb > best:
                            best = lb
                    tt = t_to[i]
                    if isfinite(tt):
                        lb = d - tt
                        if lb > best:
                            best = lb
        else:
            row_to = self._dist_to[tid]
            for i in range(self._num_landmarks):
                df = row_from[i]
                tf = t_from[i]
                if isfinite(df) and isfinite(tf):
                    lb = tf - df
                    if lb > best:
                        best = lb
                dt = row_to[i]
                tt = t_to[i]
                if isfinite(dt) and isfinite(tt):
                    lb = dt - tt
                    if lb > best:
                        best = lb
        return best

    def _bi_potential(
        self,
        node_id: int,
        active: list[int],
        t_from: list[float],
        t_to: list[float],
        floor_f: float,
        s_from: list[float],
        s_to: list[float],
        floor_b: float,
    ) -> tuple[float, float, float]:
        tid = self._node_to_table_id[node_id]
        if tid < 0 or not active:
            return 0.5 * (floor_f - floor_b), floor_f, floor_b
        best_f = floor_f
        best_b = floor_b
        row_from = self._dist_from[tid]
        if self._is_symmetric:
            for i in active:
                d = row_from[i]
                if isfinite(d):
                    tf = t_from[i]
                    if isfinite(tf):
                        lb = tf - d
                        if lb > best_f:
                            best_f = lb
                    tt = t_to[i]
                    if isfinite(tt):
                        lb = d - tt
                        if lb > best_f:
                            best_f = lb
                    sf = s_from[i]
                    if isfinite(sf):
                        lb = d - sf
                        if lb > best_b:
                            best_b = lb
                    st = s_to[i]
                    if isfinite(st):
                        lb = st - d
                        if lb > best_b:
                            best_b = lb
        else:
            row_to = self._dist_to[tid]
            for i in active:
                df = row_from[i]
                if isfinite(df):
                    tf = t_from[i]
                    if isfinite(tf):
                        lb = tf - df
                        if lb > best_f:
                            best_f = lb
                    sf = s_from[i]
                    if isfinite(sf):
                        lb = df - sf
                        if lb > best_b:
                            best_b = lb
                dt = row_to[i]
                if isfinite(dt):
                    tt = t_to[i]
                    if isfinite(tt):
                        lb = dt - tt
                        if lb > best_f:
                            best_f = lb
                    st = s_to[i]
                    if isfinite(st):
                        lb = st - dt
                        if lb > best_b:
                            best_b = lb
        return 0.5 * (best_f - best_b), best_f, best_b

    def search(
        self,
        search_graph: list[dict[int, int | float]],
        origin_dict: dict[int, int | float],
        dest_dict: dict[int, int | float],
    ) -> dict:
        n = len(search_graph)
        inf = float("inf")
        t_from, t_to, floor_f = self._build_target_bounds(dest_dict)
        dist = [inf] * n
        pred = [-1] * n
        closed = [False] * n
        open_heap: list[tuple[float, float, int]] = []
        best_dist = inf
        best_target = -1

        for oid, odist in origin_dict.items():
            f_odist = float(odist)
            dist[oid] = f_odist
            h = self._forward_heuristic(oid, t_from, t_to, floor_f)
            heappush(open_heap, (f_odist + h, f_odist, oid))
            if oid in dest_dict:
                cand = f_odist + dest_dict[oid]
                if cand < best_dist:
                    best_dist = cand
                    best_target = oid

        node_scans = 0
        while open_heap:
            key, cur_d, u = heappop(open_heap)
            if key >= best_dist:
                break
            if cur_d > dist[u] or closed[u]:
                continue
            closed[u] = True
            node_scans += 1
            for v, w in search_graph[u].items():
                if closed[v]:
                    continue
                nd = cur_d + w
                if nd < dist[v]:
                    dist[v] = nd
                    pred[v] = u
                    if v in dest_dict:
                        tot = nd + dest_dict[v]
                        if tot < best_dist:
                            best_dist = tot
                            best_target = v
                    nkey = nd + self._forward_heuristic(
                        v, t_from, t_to, floor_f
                    )
                    if nkey < best_dist:
                        heappush(open_heap, (nkey, nd, v))

        _last_search_in_thread.node_scans = node_scans
        if best_target == -1 or not isfinite(best_dist):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        return {
            "path": _reconstruct_path(best_target, pred),
            "length": best_dist,
        }

    def bidirectional_search(
        self,
        search_graph: list[dict[int, int | float]],
        search_inverse_graph: list[dict[int, int | float]],
        origin_dict: dict[int, int | float],
        dest_dict: dict[int, int | float],
    ) -> dict:
        n = len(search_graph)
        inf = float("inf")
        t_from, t_to, floor_f = self._build_target_bounds(dest_dict)
        s_from, s_to, floor_b = self._build_source_bounds(origin_dict)
        active = self._select_active_bi(
            origin_dict, dest_dict, t_from, t_to, s_from, s_to
        )

        fwd_dist = [inf] * n
        fwd_pred = [-1] * n
        fwd_closed = [False] * n
        fwd_open: list[tuple[float, float, int]] = []

        bwd_dist = [inf] * n
        bwd_pred = [-1] * n
        bwd_closed = [False] * n
        bwd_open: list[tuple[float, float, int]] = []

        best_dist = inf
        meeting_node = -1

        for oid, odist in origin_dict.items():
            f_odist = float(odist)
            fwd_dist[oid] = f_odist
            avg_p, _, _ = self._bi_potential(
                oid, active, t_from, t_to, floor_f, s_from, s_to, floor_b
            )
            heappush(fwd_open, (f_odist + avg_p, f_odist, oid))

        for did, ddist in dest_dict.items():
            f_ddist = float(ddist)
            bwd_dist[did] = f_ddist
            avg_p, _, _ = self._bi_potential(
                did, active, t_from, t_to, floor_f, s_from, s_to, floor_b
            )
            heappush(bwd_open, (f_ddist - avg_p, f_ddist, did))
            if fwd_dist[did] < inf:
                cand = fwd_dist[did] + f_ddist
                if cand < best_dist:
                    best_dist = cand
                    meeting_node = did

        node_scans = 0
        while fwd_open and bwd_open:
            top_fwd = fwd_open[0][0]
            top_bwd = bwd_open[0][0]
            if top_fwd + top_bwd >= best_dist:
                break
            # Expand the smaller frontier so one side does not stall behind a
            # detour while the other explores a dense low-excess region alone.
            if len(fwd_open) <= len(bwd_open):
                _, cur_d, u = heappop(fwd_open)
                if cur_d > fwd_dist[u] or fwd_closed[u] or bwd_closed[u]:
                    continue
                fwd_closed[u] = True
                node_scans += 1
                for v, w in search_graph[u].items():
                    if fwd_closed[v]:
                        continue
                    nd = cur_d + w
                    if nd < fwd_dist[v]:
                        fwd_dist[v] = nd
                        fwd_pred[v] = u
                        bd = bwd_dist[v]
                        if bd < inf:
                            tot = nd + bd
                            if tot < best_dist:
                                best_dist = tot
                                meeting_node = v
                            if bwd_closed[v]:
                                continue
                        avg_p, hf, _ = self._bi_potential(
                            v,
                            active,
                            t_from,
                            t_to,
                            floor_f,
                            s_from,
                            s_to,
                            floor_b,
                        )
                        if nd + hf >= best_dist:
                            continue
                        nkey = nd + avg_p
                        if nkey + top_bwd < best_dist:
                            heappush(fwd_open, (nkey, nd, v))
            else:
                _, cur_d, v = heappop(bwd_open)
                if cur_d > bwd_dist[v] or bwd_closed[v] or fwd_closed[v]:
                    continue
                bwd_closed[v] = True
                node_scans += 1
                for u, w in search_inverse_graph[v].items():
                    if bwd_closed[u]:
                        continue
                    nd = cur_d + w
                    if nd < bwd_dist[u]:
                        bwd_dist[u] = nd
                        bwd_pred[u] = v
                        fd = fwd_dist[u]
                        if fd < inf:
                            tot = fd + nd
                            if tot < best_dist:
                                best_dist = tot
                                meeting_node = u
                            if fwd_closed[u]:
                                continue
                        avg_p, _, hb = self._bi_potential(
                            u,
                            active,
                            t_from,
                            t_to,
                            floor_f,
                            s_from,
                            s_to,
                            floor_b,
                        )
                        if nd + hb >= best_dist:
                            continue
                        nkey = nd - avg_p
                        if nkey + top_fwd < best_dist:
                            heappush(bwd_open, (nkey, nd, u))

        _last_search_in_thread.node_scans = node_scans
        if meeting_node == -1 or not isfinite(best_dist):
            raise PathNotFoundError(NOT_CONNECTED_MESSAGE)
        forward_path = _reconstruct_path(meeting_node, fwd_pred)
        backward_path = _reconstruct_path(meeting_node, bwd_pred)[-2::-1]
        return {
            "path": forward_path + backward_path,
            "length": best_dist,
        }
