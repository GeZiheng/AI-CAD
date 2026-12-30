"""2D vector topology solver: endpoint snapping, loop extraction, nesting tree,
and regular engineering feature classification.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Any

from app.sketch2d.models import (
    Point2D,
    SegmentDict,
    dist2d,
    is_closed_primitive,
    point_in_polygon,
    polygon_bbox,
    polygon_signed_area,
    reverse_segment,
    round_pt,
    sample_loop,
    sample_segment,
    segment_endpoints,
    segment_length,
    segment_midpoint,
    segment_tangent_at_start,
    snap_segment_endpoint,
)


def _letter_code(index: int) -> str:
    """0 -> 'A', 25 -> 'Z', 26 -> 'AA', ..."""
    chars: list[str] = []
    n = index
    while True:
        chars.append(chr(ord("A") + (n % 26)))
        n = n // 26 - 1
        if n < 0:
            break
    return "".join(reversed(chars))


def _deduplicate_segments(
    segments: list[SegmentDict],
    tol: float,
) -> tuple[list[SegmentDict], int]:
    """Remove exact/near-duplicate overlapping segments (order-independent)."""
    kept: list[SegmentDict] = []
    removed = 0
    for seg in segments:
        if segment_length(seg) < max(1e-6, tol * 0.05):
            removed += 1
            continue
        stype = seg["type"]
        dup = False
        if stype == "circle":
            c = (float(seg["center"][0]), float(seg["center"][1]))
            r = float(seg["radius"])
            for prev in kept:
                if prev["type"] == "circle":
                    pc = (float(prev["center"][0]), float(prev["center"][1]))
                    if dist2d(c, pc) <= tol and abs(r - float(prev["radius"])) <= tol:
                        dup = True
                        break
        elif stype == "ellipse":
            c = (float(seg["center"][0]), float(seg["center"][1]))
            rx, ry = float(seg["major_radius"]), float(seg["minor_radius"])
            for prev in kept:
                if prev["type"] == "ellipse":
                    pc = (float(prev["center"][0]), float(prev["center"][1]))
                    if (
                        dist2d(c, pc) <= tol
                        and abs(rx - float(prev["major_radius"])) <= tol
                        and abs(ry - float(prev["minor_radius"])) <= tol
                    ):
                        dup = True
                        break
        elif not is_closed_primitive(seg):
            s1, e1 = segment_endpoints(seg)
            m1 = segment_midpoint(seg)
            for prev in kept:
                if prev["type"] != stype or is_closed_primitive(prev):
                    continue
                s2, e2 = segment_endpoints(prev)
                m2 = segment_midpoint(prev)
                same_dir = dist2d(s1, s2) <= tol and dist2d(e1, e2) <= tol
                rev_dir = dist2d(s1, e2) <= tol and dist2d(e1, s2) <= tol
                if (same_dir or rev_dir) and dist2d(m1, m2) <= max(tol * 2.0, 0.05):
                    dup = True
                    break
        if dup:
            removed += 1
        else:
            kept.append(seg)
    return kept, removed


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[rb] = ra


def _snap_open_segments(
    open_segs: list[SegmentDict],
    tol: float,
) -> tuple[list[Point2D], list[tuple[int, int, SegmentDict]], int]:
    """Cluster endpoints within `tol`, returning canonical vertices & snapped edges."""
    if not open_segs:
        return [], [], 0

    raw_pts: list[Point2D] = []
    for seg in open_segs:
        s, e = segment_endpoints(seg)
        raw_pts.append(s)
        raw_pts.append(e)

    cell = max(tol, 1e-4)
    grid: dict[tuple[int, int], list[int]] = defaultdict(list)
    uf = _UnionFind(len(raw_pts))

    for idx, (x, y) in enumerate(raw_pts):
        gx, gy = int(math.floor(x / cell)), int(math.floor(y / cell))
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for other in grid.get((gx + dx, gy + dy), ()):
                    if dist2d(raw_pts[idx], raw_pts[other]) <= tol:
                        uf.union(idx, other)
        grid[(gx, gy)].append(idx)

    clusters: dict[int, list[int]] = defaultdict(list)
    for idx in range(len(raw_pts)):
        clusters[uf.find(idx)].append(idx)

    root_to_vid: dict[int, int] = {}
    vertices: list[Point2D] = []
    snap_merges = 0
    for root, members in clusters.items():
        xs = [raw_pts[m][0] for m in members]
        ys = [raw_pts[m][1] for m in members]
        # Avoid introducing floating-point drift if all members are already identical
        if max(xs) - min(xs) < 1e-6 and max(ys) - min(ys) < 1e-6:
            canon = raw_pts[members[0]]
        else:
            canon = (sum(xs) / len(xs), sum(ys) / len(ys))
            snap_merges += 1
        root_to_vid[root] = len(vertices)
        vertices.append(canon)

    edges: list[tuple[int, int, SegmentDict]] = []
    for i, seg in enumerate(open_segs):
        u = root_to_vid[uf.find(2 * i)]
        v = root_to_vid[uf.find(2 * i + 1)]
        snapped = snap_segment_endpoint(seg, True, vertices[u])
        snapped = snap_segment_endpoint(snapped, False, vertices[v])
        edges.append((u, v, snapped))

    return vertices, edges, snap_merges


def _orient_edge(edge_tuple: tuple[int, int, SegmentDict], forward: bool) -> SegmentDict:
    _u, _v, seg = edge_tuple
    return dict(seg) if forward else reverse_segment(seg)


def _extract_loops_and_open_chains(
    vertices: list[Point2D],
    edges: list[tuple[int, int, SegmentDict]],
) -> tuple[list[list[SegmentDict]], list[list[SegmentDict]]]:
    """Extract closed loops and remaining open chains from snapped graph edges."""
    closed_loops: list[list[SegmentDict]] = []
    active_edges: dict[int, tuple[int, int, SegmentDict]] = {}
    open_edge_ids: set[int] = set()

    for eid, (u, v, seg) in enumerate(edges):
        if u == v:
            if segment_length(seg) > 1e-5:
                closed_loops.append([seg])
        else:
            active_edges[eid] = (u, v, seg)

    adj: dict[int, set[int]] = defaultdict(set)
    for eid, (u, v, _seg) in active_edges.items():
        adj[u].add(eid)
        adj[v].add(eid)

    # Iteratively peel degree-1 dead-end branches into open_edge_ids
    queue = [v for v, inc in adj.items() if len(inc) == 1]
    while queue:
        v = queue.pop()
        if len(adj[v]) != 1:
            continue
        eid = next(iter(adj[v]))
        u, w, _seg = active_edges[eid]
        other = w if u == v else u
        adj[v].discard(eid)
        adj[other].discard(eid)
        open_edge_ids.add(eid)
        if len(adj[other]) == 1:
            queue.append(other)

    remaining_eids = set(active_edges.keys()) - open_edge_ids

    # Partition remaining edges into connected components
    visited_verts: set[int] = set()
    components: list[tuple[set[int], set[int]]] = []
    for eid in remaining_eids:
        u, _v, _ = active_edges[eid]
        if u in visited_verts:
            continue
        comp_v: set[int] = set()
        comp_e: set[int] = set()
        stack = [u]
        while stack:
            cur = stack.pop()
            if cur in comp_v:
                continue
            comp_v.add(cur)
            visited_verts.add(cur)
            for inc_eid in adj[cur]:
                if inc_eid in remaining_eids:
                    comp_e.add(inc_eid)
                    eu, ev, _ = active_edges[inc_eid]
                    nxt = ev if eu == cur else eu
                    if nxt not in comp_v:
                        stack.append(nxt)
        components.append((comp_v, comp_e))

    for comp_v, comp_e in components:
        degrees = {v: len([e for e in adj[v] if e in comp_e]) for v in comp_v}
        if all(d == 2 for d in degrees.values()):
            # Simple single cycle
            start_eid = min(comp_e)
            u0, v0, _ = active_edges[start_eid]
            loop_segs: list[SegmentDict] = [_orient_edge(active_edges[start_eid], True)]
            used = {start_eid}
            cur_v = v0
            while cur_v != u0:
                nxt_candidates = [e for e in adj[cur_v] if e in comp_e and e not in used]
                if not nxt_candidates:
                    break
                neid = nxt_candidates[0]
                used.add(neid)
                eu, ev, _ = active_edges[neid]
                forward = eu == cur_v
                loop_segs.append(_orient_edge(active_edges[neid], forward))
                cur_v = ev if forward else eu
            if cur_v == u0 and loop_segs:
                closed_loops.append(loop_segs)
            else:
                open_edge_ids.update(comp_e)
            continue

        # Planar minimal-face extraction for components with degree >= 3 junctions
        # Directed half-edge key: (eid, forward: bool)
        out_half_edges: dict[int, list[tuple[float, int, bool]]] = defaultdict(list)
        for eid in comp_e:
            eu, ev, seg = active_edges[eid]
            ang_f = segment_tangent_at_start(seg)
            ang_r = segment_tangent_at_start(reverse_segment(seg))
            out_half_edges[eu].append((ang_f, eid, True))
            out_half_edges[ev].append((ang_r, eid, False))

        # Sort outgoing half-edges CCW by angle
        sorted_out: dict[int, list[tuple[int, bool]]] = {}
        index_in_out: dict[tuple[int, int, bool], int] = {}
        for v, items in out_half_edges.items():
            items.sort(key=lambda item: item[0])
            ordered = [(eid, fwd) for _ang, eid, fwd in items]
            sorted_out[v] = ordered
            for idx, (eid, fwd) in enumerate(ordered):
                index_in_out[(v, eid, fwd)] = idx

        visited_he: set[tuple[int, bool]] = set()
        used_in_bounded_face: set[int] = set()

        for eid in sorted(comp_e):
            for init_fwd in (True, False):
                start_he = (eid, init_fwd)
                if start_he in visited_he:
                    continue
                cycle_he: list[tuple[int, bool]] = []
                cur_he = start_he
                guard = 0
                max_steps = len(comp_e) * 2 + 2
                while cur_he not in visited_he and guard < max_steps:
                    guard += 1
                    visited_he.add(cur_he)
                    cycle_he.append(cur_he)
                    ceid, cfwd = cur_he
                    eu, ev, _ = active_edges[ceid]
                    dest = ev if cfwd else eu
                    # Twin half-edge leaves `dest` along `(ceid, not cfwd)`
                    twin_idx = index_in_out[(dest, ceid, not cfwd)]
                    ring = sorted_out[dest]
                    # Take previous outgoing edge in CCW order (= sharpest right turn -> CCW face)
                    next_he = ring[(twin_idx - 1) % len(ring)]
                    cur_he = next_he
                    if cur_he == start_he:
                        break

                if cur_he == start_he and len(cycle_he) >= 2:
                    face_segs = [_orient_edge(active_edges[ce], cf) for ce, cf in cycle_he]
                    poly = sample_loop(face_segs, max_chord_deg=10.0)
                    area = polygon_signed_area(poly)
                    # Bounded minimal faces have positive (CCW) area; outer face is CW (<0)
                    if area > 1e-4:
                        closed_loops.append(face_segs)
                        used_in_bounded_face.update(ce for ce, _cf in cycle_he)

        for eid in comp_e:
            if eid not in used_in_bounded_face:
                open_edge_ids.add(eid)

    # Group open_edge_ids into contiguous open chains
    open_chains: list[list[SegmentDict]] = []
    if open_edge_ids:
        open_adj: dict[int, set[int]] = defaultdict(set)
        for eid in open_edge_ids:
            u, v, _ = active_edges[eid]
            open_adj[u].add(eid)
            open_adj[v].add(eid)

        used_open: set[int] = set()
        # Start from endpoints (degree != 2) first
        start_verts = [v for v, inc in open_adj.items() if len(inc) != 2]
        for sv in start_verts:
            for start_eid in list(open_adj[sv]):
                if start_eid in used_open:
                    continue
                chain: list[SegmentDict] = []
                cur_v = sv
                cur_eid: int | None = start_eid
                while cur_eid is not None and cur_eid not in used_open:
                    used_open.add(cur_eid)
                    eu, ev, _ = active_edges[cur_eid]
                    fwd = eu == cur_v
                    chain.append(_orient_edge(active_edges[cur_eid], fwd))
                    cur_v = ev if fwd else eu
                    cands = [e for e in open_adj[cur_v] if e not in used_open]
                    cur_eid = cands[0] if len(cands) == 1 else None
                if chain:
                    open_chains.append(chain)

        for eid in sorted(open_edge_ids - used_open):
            used_open.add(eid)
            open_chains.append([_orient_edge(active_edges[eid], True)])

    return closed_loops, open_chains


def _normalize_loop_ccw(
    segments: list[SegmentDict],
) -> tuple[list[SegmentDict], list[Point2D], float]:
    """Ensure closed loop segments are ordered CCW with positive area."""
    poly = sample_loop(segments, max_chord_deg=6.0)
    area = polygon_signed_area(poly)
    if area < 0.0 and len(segments) >= 1 and not is_closed_primitive(segments[0]):
        rev_segs = [reverse_segment(seg) for seg in reversed(segments)]
        poly = sample_loop(rev_segs, max_chord_deg=6.0)
        area = polygon_signed_area(poly)
        return rev_segs, poly, abs(area)
    return segments, poly, abs(area)


def _classify_feature(
    segments: list[SegmentDict],
    bbox: dict[str, Any],
) -> dict[str, Any]:
    """Identify regular engineering shapes (circle, rectangle, rounded_rectangle, slot, polygon)."""
    seg_types: dict[str, int] = defaultdict(int)
    for seg in segments:
        seg_types[seg["type"]] += 1

    # 1. Pure circle (single circle or multi-arc concentric circle)
    if len(segments) == 1 and segments[0]["type"] == "circle":
        c = segments[0]["center"]
        r = float(segments[0]["radius"])
        return {
            "kind": "circle",
            "center": round_pt(c[0], c[1], 4),
            "radius": round(r, 4),
            "diameter": round(2.0 * r, 4),
        }

    if len(segments) >= 2 and all(s["type"] == "arc" for s in segments):
        c0 = (float(segments[0]["center"][0]), float(segments[0]["center"][1]))
        r0 = float(segments[0]["radius"])
        if r0 > 1e-5 and all(
            dist2d(c0, (float(s["center"][0]), float(s["center"][1]))) < 0.02
            and abs(float(s["radius"]) - r0) < 0.02
            for s in segments[1:]
        ):
            total_len = sum(segment_length(s) for s in segments)
            if abs(total_len - 2.0 * math.pi * r0) < max(0.05, 0.01 * r0):
                return {
                    "kind": "circle",
                    "center": round_pt(c0[0], c0[1], 4),
                    "radius": round(r0, 4),
                    "diameter": round(2.0 * r0, 4),
                }

    # 2. Ellipse
    if len(segments) == 1 and segments[0]["type"] == "ellipse":
        return {
            "kind": "ellipse",
            "center": round_pt(segments[0]["center"][0], segments[0]["center"][1], 4),
            "major_radius": round(float(segments[0]["major_radius"]), 4),
            "minor_radius": round(float(segments[0]["minor_radius"]), 4),
            "rotation_deg": round(float(segments[0].get("rotation_deg", 0.0)), 3),
        }

    # 3. Rectangle (4 orthogonal line segments)
    if len(segments) == 4 and all(s["type"] == "line" for s in segments):
        vecs: list[tuple[float, float, float]] = []
        for s in segments:
            p1, p2 = segment_endpoints(s)
            dx, dy = p2[0] - p1[0], p2[1] - p1[1]
            ln = math.hypot(dx, dy)
            if ln < 1e-6:
                break
            vecs.append((dx / ln, dy / ln, ln))
        if len(vecs) == 4:
            ortho = all(
                abs(vecs[i][0] * vecs[(i + 1) % 4][0] + vecs[i][1] * vecs[(i + 1) % 4][1]) < 0.01
                for i in range(4)
            )
            opp_eq = (
                abs(vecs[0][2] - vecs[2][2]) < 0.02 and abs(vecs[1][2] - vecs[3][2]) < 0.02
            )
            if ortho and opp_eq:
                ang = math.degrees(math.atan2(vecs[0][1], vecs[0][0])) % 180.0
                if abs(ang) < 0.5 or abs(ang - 180.0) < 0.5:
                    w, h, rot = vecs[0][2], vecs[1][2], 0.0
                elif abs(ang - 90.0) < 0.5:
                    w, h, rot = vecs[1][2], vecs[0][2], 0.0
                else:
                    w, h, rot = vecs[0][2], vecs[1][2], ang
                return {
                    "kind": "rectangle",
                    "center": bbox["center"],
                    "width": round(w, 4),
                    "height": round(h, 4),
                    "rotation_deg": round(rot, 3),
                }

    # 4. Obround slot (2 equal parallel lines + 2 equal 180-deg arcs)
    if len(segments) == 4 and seg_types["line"] == 2 and seg_types["arc"] == 2:
        lines = [s for s in segments if s["type"] == "line"]
        arcs = [s for s in segments if s["type"] == "arc"]
        r1, r2 = float(arcs[0]["radius"]), float(arcs[1]["radius"])
        l1, l2 = segment_length(lines[0]), segment_length(lines[1])
        c1 = (float(arcs[0]["center"][0]), float(arcs[0]["center"][1]))
        c2 = (float(arcs[1]["center"][0]), float(arcs[1]["center"][1]))
        cc = dist2d(c1, c2)
        if (
            abs(r1 - r2) < 0.02
            and abs(l1 - l2) < 0.02
            and abs(cc - l1) < 0.05
            and abs(segment_length(arcs[0]) - math.pi * r1) < max(0.05, 0.02 * r1)
        ):
            ang = math.degrees(math.atan2(c2[1] - c1[1], c2[0] - c1[0])) % 180.0
            if abs(ang - 180.0) < 0.2:
                ang = 0.0
            return {
                "kind": "slot",
                "center": round_pt(0.5 * (c1[0] + c2[0]), 0.5 * (c1[1] + c2[1]), 4),
                "overall_length": round(cc + 2.0 * r1, 4),
                "center_distance": round(cc, 4),
                "width": round(2.0 * r1, 4),
                "rotation_deg": round(ang, 3),
            }

    # 5. Rounded rectangle (4 lines + 4 equal ~90-deg corner arcs)
    if len(segments) == 8 and seg_types["line"] == 4 and seg_types["arc"] == 4:
        arcs = [s for s in segments if s["type"] == "arc"]
        r0 = float(arcs[0]["radius"])
        if r0 > 1e-5 and all(
            abs(float(a["radius"]) - r0) < 0.02
            and abs(segment_length(a) - 0.5 * math.pi * r0) < max(0.05, 0.02 * r0)
            for a in arcs
        ):
            return {
                "kind": "rounded_rectangle",
                "center": bbox["center"],
                "width": bbox["size"][0],
                "height": bbox["size"][1],
                "corner_radius": round(r0, 4),
            }

    # 6. General polygon
    if all(s["type"] == "line" for s in segments):
        return {
            "kind": "polygon",
            "vertex_count": len(segments),
        }

    return {
        "kind": "custom_curve",
        "segment_types": dict(sorted(seg_types.items())),
    }


def _loop_contained_in(
    inner_poly: list[Point2D],
    inner_bbox: dict[str, Any],
    outer_poly: list[Point2D],
    outer_bbox: dict[str, Any],
) -> bool:
    """Return True if `inner_poly` lies inside `outer_poly`."""
    tol = 1e-3
    if (
        inner_bbox["min"][0] < outer_bbox["min"][0] - tol
        or inner_bbox["max"][0] > outer_bbox["max"][0] + tol
        or inner_bbox["min"][1] < outer_bbox["min"][1] - tol
        or inner_bbox["max"][1] > outer_bbox["max"][1] + tol
    ):
        return False
    if not inner_poly:
        return False
    # Test multiple distributed points on the inner boundary + its bbox center
    n = len(inner_poly)
    sample_indices = sorted({0, n // 3, (2 * n) // 3})
    hits = sum(1 for idx in sample_indices if point_in_polygon(inner_poly[idx], outer_poly))
    if hits >= max(1, (len(sample_indices) + 1) // 2):
        return True
    center = (float(inner_bbox["center"][0]), float(inner_bbox["center"][1]))
    return point_in_polygon(center, outer_poly)


def build_sketch_topology(
    raw_segments: list[SegmentDict],
    *,
    snap_tolerance_mm: float = 0.05,
) -> dict[str, Any]:
    """Assemble closed nested profiles and open chains from raw 2D segments."""
    tol = max(float(snap_tolerance_mm), 1e-5)
    warnings: list[str] = []

    deduped, dup_removed = _deduplicate_segments(raw_segments, tol=min(tol, 0.02))
    if dup_removed > 0:
        warnings.append(f"deduplicated_segments:{dup_removed}")

    closed_prims: list[list[SegmentDict]] = []
    open_segs: list[SegmentDict] = []
    for seg in deduped:
        if is_closed_primitive(seg):
            closed_prims.append([seg])
        else:
            open_segs.append(seg)

    vertices, snapped_edges, snap_merges = _snap_open_segments(open_segs, tol=tol)
    if snap_merges > 0:
        warnings.append(f"snapped_endpoint_clusters:{snap_merges}(tol={tol}mm)")

    graph_loops, open_chains_raw = _extract_loops_and_open_chains(vertices, snapped_edges)
    all_raw_loops = closed_prims + graph_loops

    # Normalize each closed loop and compute geometry metrics
    loop_records: list[dict[str, Any]] = []
    for segs in all_raw_loops:
        norm_segs, poly, area = _normalize_loop_ccw(segs)
        if area < 1e-4 or len(poly) < 3:
            continue
        bbox = polygon_bbox(poly)
        perim = sum(segment_length(s) for s in norm_segs)
        layers = sorted({str(s.get("layer", "0")) for s in norm_segs})
        feature = _classify_feature(norm_segs, bbox)
        loop_records.append(
            {
                "segments": norm_segs,
                "poly": poly,
                "area_mm2": round(area, 4),
                "perimeter_mm": round(perim, 4),
                "bbox": bbox,
                "layers": layers,
                "feature": feature,
                "parent_idx": None,
                "child_indices": [],
                "depth": 0,
            }
        )

    # Sort descending by area for nesting parent lookup
    loop_records.sort(
        key=lambda r: (-r["area_mm2"], r["bbox"]["center"][0], r["bbox"]["center"][1])
    )

    for i, rec in enumerate(loop_records):
        # Walk backwards from smallest-area candidate larger than `rec`
        for j in range(i - 1, -1, -1):
            parent_cand = loop_records[j]
            if parent_cand["area_mm2"] <= rec["area_mm2"] * 1.0001:
                continue
            if _loop_contained_in(
                rec["poly"], rec["bbox"], parent_cand["poly"], parent_cand["bbox"]
            ):
                rec["parent_idx"] = j
                parent_cand["child_indices"].append(i)
                rec["depth"] = parent_cand["depth"] + 1
                break

    # Assign human-readable stable IDs: Profile_A, Hole_A1, Island_A1_1, ...
    outer_indices = [i for i, r in enumerate(loop_records) if r["depth"] == 0]
    idx_to_id: dict[int, str] = {}

    def _assign_children(parent_idx: int, root_code: str, prefix: str) -> None:
        children = sorted(
            loop_records[parent_idx]["child_indices"],
            key=lambda ci: (
                -loop_records[ci]["area_mm2"],
                -loop_records[ci]["bbox"]["center"][1],
                loop_records[ci]["bbox"]["center"][0],
            ),
        )
        for rank, ci in enumerate(children, start=1):
            depth = loop_records[ci]["depth"]
            if depth == 1:
                cid = f"Hole_{root_code}{rank}"
            elif depth % 2 == 0:
                cid = f"Island_{prefix}_{rank}" if prefix else f"Island_{root_code}{rank}"
            else:
                cid = f"Hole_{prefix}_{rank}"
            idx_to_id[ci] = cid
            next_prefix = f"{root_code}{rank}" if depth == 1 else f"{prefix}_{rank}"
            _assign_children(ci, root_code, next_prefix)

    for rank, oi in enumerate(outer_indices):
        code = _letter_code(rank)
        idx_to_id[oi] = f"Profile_{code}"
        _assign_children(oi, code, "")

    # Build final serializable profile entries (without bulky sampled polygons)
    profiles: list[dict[str, Any]] = []
    all_pts: list[Point2D] = []
    for i, rec in enumerate(loop_records):
        all_pts.extend(rec["poly"])
        depth = rec["depth"]
        role = "outer" if depth == 0 else ("hole" if depth % 2 == 1 else "island")
        pid = idx_to_id[i]
        parent_id = idx_to_id[rec["parent_idx"]] if rec["parent_idx"] is not None else None
        child_ids = [idx_to_id[ci] for ci in rec["child_indices"]]
        hole_ids = [
            idx_to_id[ci]
            for ci in rec["child_indices"]
            if loop_records[ci]["depth"] % 2 == 1
        ]
        # Strip redundant per-segment layer keys only if desired? Keep clean segments as-is.
        profiles.append(
            {
                "id": pid,
                "role": role,
                "depth": depth,
                "parent_id": parent_id,
                "child_ids": child_ids,
                "hole_ids": hole_ids,
                "area_mm2": rec["area_mm2"],
                "perimeter_mm": rec["perimeter_mm"],
                "bbox": rec["bbox"],
                "layers": rec["layers"],
                "segment_count": len(rec["segments"]),
                "feature": rec["feature"],
                "segments": rec["segments"],
            }
        )

    # Order profiles cleanly: each outer profile followed by its descendants
    profiles_by_id = {p["id"]: p for p in profiles}
    ordered_profiles: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _emit_tree(pid: str) -> None:
        if pid in seen_ids:
            return
        seen_ids.add(pid)
        p = profiles_by_id[pid]
        ordered_profiles.append(p)
        for cid in p["child_ids"]:
            _emit_tree(cid)

    for oi in outer_indices:
        _emit_tree(idx_to_id[oi])

    # Format open chains
    open_chains: list[dict[str, Any]] = []
    for idx, chain in enumerate(open_chains_raw, start=1):
        pts: list[Point2D] = []
        for seg in chain:
            pts.extend(sample_segment(seg, max_chord_deg=10.0))
        all_pts.extend(pts)
        start_pt = chain[0].get("start") or (round_pt(*pts[0]) if pts else [0.0, 0.0])
        end_pt = chain[-1].get("end") or (round_pt(*pts[-1]) if pts else [0.0, 0.0])
        gap = dist2d((float(start_pt[0]), float(start_pt[1])), (float(end_pt[0]), float(end_pt[1])))
        open_chains.append(
            {
                "id": f"Open_{idx}",
                "segment_count": len(chain),
                "length_mm": round(sum(segment_length(s) for s in chain), 4),
                "start": start_pt,
                "end": end_pt,
                "endpoint_gap_mm": round(gap, 4),
                "layers": sorted({str(s.get("layer", "0")) for s in chain}),
                "segments": chain,
            }
        )

    if open_chains:
        warnings.append(
            f"unclosed_geometry:{len(open_chains)} open chain(s) detected. "
            "Check layers or increase snap_tolerance_mm if gaps are expected."
        )
    if not ordered_profiles:
        warnings.append("no_closed_profiles_found")

    overall_bbox = polygon_bbox(all_pts)
    outer_count = sum(1 for p in ordered_profiles if p["role"] == "outer")
    hole_count = sum(1 for p in ordered_profiles if p["role"] == "hole")
    island_count = sum(1 for p in ordered_profiles if p["role"] == "island")

    return {
        "overall_bbox": overall_bbox,
        "summary": {
            "total_profiles": len(ordered_profiles),
            "outer_count": outer_count,
            "hole_count": hole_count,
            "island_count": island_count,
            "open_chain_count": len(open_chains),
            "input_segment_count": len(raw_segments),
            "snap_tolerance_mm": tol,
        },
        "profiles": ordered_profiles,
        "open_chains": open_chains,
        "warnings": warnings,
    }
