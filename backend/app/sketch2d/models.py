"""Core 2D vector sketch data structures and deterministic curve sampling helpers.

All coordinates and dimensions are normalized to millimeters (mm) in a right-handed
2D CAD XY frame (+X right, +Y up).
"""

from __future__ import annotations

import math
from typing import Any

Point2D = tuple[float, float]
SegmentDict = dict[str, Any]

_EPS = 1e-9


def round_pt(x: float, y: float, ndigits: int = 6) -> list[float]:
    return [round(float(x), ndigits), round(float(y), ndigits)]


def dist2d(a: Point2D, b: Point2D) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def is_closed_primitive(seg: SegmentDict) -> bool:
    """Return True if the segment itself forms a closed single-entity loop."""
    stype = seg["type"]
    if stype in ("circle", "ellipse"):
        return True
    if stype == "spline" and seg.get("closed"):
        return True
    return False


def segment_endpoints(seg: SegmentDict) -> tuple[Point2D, Point2D]:
    """Return (start, end) endpoints for an open segment."""
    s = seg["start"]
    e = seg["end"]
    return (float(s[0]), float(s[1])), (float(e[0]), float(e[1]))


def _arc_point_from_angles(cx: float, cy: float, r: float, angle_rad: float) -> Point2D:
    return (cx + r * math.cos(angle_rad), cy + r * math.sin(angle_rad))


def _eval_bezier(ctrl: list[list[float]], t: float) -> Point2D:
    """De Casteljau evaluation for any-degree 2D Bezier curve."""
    pts = [(float(p[0]), float(p[1])) for p in ctrl]
    while len(pts) > 1:
        pts = [
            (pts[i][0] * (1.0 - t) + pts[i + 1][0] * t, pts[i][1] * (1.0 - t) + pts[i + 1][1] * t)
            for i in range(len(pts) - 1)
        ]
    return pts[0]


def _arc_angles(seg: SegmentDict) -> tuple[float, float, float]:
    """Return (start_rad, sweep_rad, radius) for an arc defined by start/mid/end/center."""
    cx, cy = float(seg["center"][0]), float(seg["center"][1])
    sx, sy = float(seg["start"][0]), float(seg["start"][1])
    mx, my = float(seg["mid"][0]), float(seg["mid"][1])
    ex, ey = float(seg["end"][0]), float(seg["end"][1])
    r = float(seg["radius"])
    a_start = math.atan2(sy - cy, sx - cx)
    a_mid = math.atan2(my - cy, mx - cx)
    a_end = math.atan2(ey - cy, ex - cx)

    # Compute CCW sweep from start to end and check whether mid lies on CCW arc.
    ccw_end = (a_end - a_start) % (2.0 * math.pi)
    ccw_mid = (a_mid - a_start) % (2.0 * math.pi)
    if ccw_end < _EPS:
        ccw_end = 2.0 * math.pi
    if 0.0 < ccw_mid < ccw_end:
        sweep = ccw_end
    else:
        sweep = -(2.0 * math.pi - ccw_end)
    return a_start, sweep, r


def _ellipse_point(
    cx: float,
    cy: float,
    rx: float,
    ry: float,
    rot_rad: float,
    t_rad: float,
) -> Point2D:
    lx = rx * math.cos(t_rad)
    ly = ry * math.sin(t_rad)
    cr, sr = math.cos(rot_rad), math.sin(rot_rad)
    return (cx + lx * cr - ly * sr, cy + lx * sr + ly * cr)


def sample_segment(seg: SegmentDict, max_chord_deg: float = 6.0) -> list[Point2D]:
    """Sample a segment into ordered 2D points (including start and end)."""
    stype = seg["type"]
    if stype == "line":
        s, e = segment_endpoints(seg)
        return [s, e]

    if stype == "circle":
        cx, cy = float(seg["center"][0]), float(seg["center"][1])
        r = float(seg["radius"])
        steps = max(24, int(math.ceil(360.0 / max_chord_deg)))
        return [
            _arc_point_from_angles(cx, cy, r, 2.0 * math.pi * i / steps)
            for i in range(steps + 1)
        ]

    if stype == "arc":
        cx, cy = float(seg["center"][0]), float(seg["center"][1])
        a_start, sweep, r = _arc_angles(seg)
        steps = max(4, int(math.ceil(abs(math.degrees(sweep)) / max_chord_deg)))
        pts = [
            _arc_point_from_angles(cx, cy, r, a_start + sweep * (i / steps))
            for i in range(steps + 1)
        ]
        pts[0] = (float(seg["start"][0]), float(seg["start"][1]))
        pts[-1] = (float(seg["end"][0]), float(seg["end"][1]))
        return pts

    if stype == "ellipse":
        cx, cy = float(seg["center"][0]), float(seg["center"][1])
        rx, ry = float(seg["major_radius"]), float(seg["minor_radius"])
        rot = math.radians(float(seg.get("rotation_deg", 0.0)))
        steps = max(32, int(math.ceil(360.0 / max_chord_deg)))
        return [
            _ellipse_point(cx, cy, rx, ry, rot, 2.0 * math.pi * i / steps)
            for i in range(steps + 1)
        ]

    if stype == "elliptical_arc":
        cx, cy = float(seg["center"][0]), float(seg["center"][1])
        rx, ry = float(seg["major_radius"]), float(seg["minor_radius"])
        rot = math.radians(float(seg.get("rotation_deg", 0.0)))
        a0 = math.radians(float(seg["start_angle_deg"]))
        a1 = math.radians(float(seg["end_angle_deg"]))
        ccw = bool(seg.get("ccw", True))
        if ccw:
            sweep = (a1 - a0) % (2.0 * math.pi)
            if sweep < _EPS:
                sweep = 2.0 * math.pi
        else:
            sweep = -((a0 - a1) % (2.0 * math.pi))
            if abs(sweep) < _EPS:
                sweep = -2.0 * math.pi
        steps = max(6, int(math.ceil(abs(math.degrees(sweep)) / max_chord_deg)))
        pts = [
            _ellipse_point(cx, cy, rx, ry, rot, a0 + sweep * (i / steps))
            for i in range(steps + 1)
        ]
        pts[0] = (float(seg["start"][0]), float(seg["start"][1]))
        pts[-1] = (float(seg["end"][0]), float(seg["end"][1]))
        return pts

    if stype == "bezier":
        ctrl = seg["control_points"]
        steps = max(12, len(ctrl) * 6)
        pts = [_eval_bezier(ctrl, i / steps) for i in range(steps + 1)]
        pts[0] = (float(ctrl[0][0]), float(ctrl[0][1]))
        pts[-1] = (float(ctrl[-1][0]), float(ctrl[-1][1]))
        return pts

    if stype == "spline":
        raw_pts = seg.get("points") or seg.get("control_points") or []
        pts = [(float(p[0]), float(p[1])) for p in raw_pts]
        if seg.get("closed") and len(pts) >= 2 and dist2d(pts[0], pts[-1]) > _EPS:
            pts.append(pts[0])
        return pts

    raise ValueError(f"Unsupported segment type: {stype!r}")


def segment_length(seg: SegmentDict) -> float:
    """Compute exact or densely sampled arc length of a 2D segment in mm."""
    stype = seg["type"]
    if stype == "line":
        s, e = segment_endpoints(seg)
        return dist2d(s, e)
    if stype == "circle":
        return 2.0 * math.pi * float(seg["radius"])
    if stype == "arc":
        _a0, sweep, r = _arc_angles(seg)
        return abs(sweep) * r
    pts = sample_segment(seg, max_chord_deg=4.0)
    return sum(dist2d(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def segment_midpoint(seg: SegmentDict) -> Point2D:
    """Return a deterministic point near the middle of a segment."""
    stype = seg["type"]
    if stype == "line":
        s, e = segment_endpoints(seg)
        return ((s[0] + e[0]) * 0.5, (s[1] + e[1]) * 0.5)
    if stype == "arc":
        return (float(seg["mid"][0]), float(seg["mid"][1]))
    if stype == "circle":
        return (float(seg["center"][0]) + float(seg["radius"]), float(seg["center"][1]))
    pts = sample_segment(seg, max_chord_deg=6.0)
    return pts[len(pts) // 2]


def segment_tangent_at_start(seg: SegmentDict) -> float:
    """Return outgoing tangent angle in radians at the segment's start point."""
    pts = sample_segment(seg, max_chord_deg=5.0)
    p0 = pts[0]
    for p in pts[1:]:
        if dist2d(p0, p) > 1e-8:
            return math.atan2(p[1] - p0[1], p[0] - p0[0])
    return 0.0


def reverse_segment(seg: SegmentDict) -> SegmentDict:
    """Return a copy of the segment with reversed orientation."""
    out = dict(seg)
    stype = seg["type"]
    if stype == "line":
        out["start"] = list(seg["end"])
        out["end"] = list(seg["start"])
    elif stype == "arc":
        out["start"] = list(seg["end"])
        out["end"] = list(seg["start"])
    elif stype == "elliptical_arc":
        out["start"] = list(seg["end"])
        out["end"] = list(seg["start"])
        out["start_angle_deg"] = seg["end_angle_deg"]
        out["end_angle_deg"] = seg["start_angle_deg"]
        out["ccw"] = not bool(seg.get("ccw", True))
    elif stype == "bezier":
        rev = [list(p) for p in reversed(seg["control_points"])]
        out["control_points"] = rev
        out["start"] = list(rev[0])
        out["end"] = list(rev[-1])
    elif stype == "spline":
        pts = [list(p) for p in reversed(seg.get("points") or [])]
        out["points"] = pts
        if pts:
            out["start"] = list(pts[0])
            out["end"] = list(pts[-1])
    return out


def snap_segment_endpoint(seg: SegmentDict, is_start: bool, pt: Point2D) -> SegmentDict:
    """Return a copy of `seg` with its start or end snapped to `pt`."""
    out = dict(seg)
    key = "start" if is_start else "end"
    r_pt = round_pt(pt[0], pt[1])
    out[key] = r_pt

    stype = seg["type"]
    if stype == "bezier":
        ctrl = [list(p) for p in seg["control_points"]]
        ctrl[0 if is_start else -1] = r_pt
        out["control_points"] = ctrl
    elif stype == "spline":
        pts = [list(p) for p in (seg.get("points") or [])]
        if pts:
            pts[0 if is_start else -1] = r_pt
            out["points"] = pts
    elif stype == "arc":
        # Recompute midpoint only if arc endpoint actually moved noticeably.
        old = seg[key]
        if dist2d((float(old[0]), float(old[1])), pt) > 1e-5:
            sx, sy = float(out["start"][0]), float(out["start"][1])
            ex, ey = float(out["end"][0]), float(out["end"][1])
            cx, cy = float(out["center"][0]), float(out["center"][1])
            r_new = 0.5 * (math.hypot(sx - cx, sy - cy) + math.hypot(ex - cx, ey - cy))
            if r_new > 1e-6:
                out["radius"] = round(r_new, 6)
                # Keep original side by checking sign with old mid
                a_start = math.atan2(sy - cy, sx - cx)
                a_end = math.atan2(ey - cy, ex - cx)
                old_mx, old_my = float(out["mid"][0]), float(out["mid"][1])
                a_old_mid = math.atan2(old_my - cy, old_mx - cx)
                ccw_end = (a_end - a_start) % (2.0 * math.pi)
                ccw_mid = (a_old_mid - a_start) % (2.0 * math.pi)
                if 0.0 < ccw_mid < ccw_end:
                    a_mid = a_start + 0.5 * ccw_end
                else:
                    a_mid = a_start - 0.5 * (2.0 * math.pi - ccw_end)
                out["mid"] = round_pt(cx + r_new * math.cos(a_mid), cy + r_new * math.sin(a_mid))
    return out


def sample_loop(segments: list[SegmentDict], max_chord_deg: float = 6.0) -> list[Point2D]:
    """Sample an ordered closed list of segments into a closed 2D polygon."""
    poly: list[Point2D] = []
    for seg in segments:
        pts = sample_segment(seg, max_chord_deg=max_chord_deg)
        if not pts:
            continue
        if poly and dist2d(poly[-1], pts[0]) < 1e-5:
            poly.extend(pts[1:])
        else:
            poly.extend(pts)
    if len(poly) >= 2 and dist2d(poly[0], poly[-1]) < 1e-5:
        poly.pop()
    return poly


def polygon_signed_area(pts: list[Point2D]) -> float:
    """Compute signed area via shoelace formula (>0 means CCW, <0 means CW)."""
    n = len(pts)
    if n < 3:
        return 0.0
    acc = 0.0
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        acc += x1 * y2 - x2 * y1
    return 0.5 * acc


def polygon_bbox(pts: list[Point2D]) -> dict[str, Any]:
    if not pts:
        return {"min": [0.0, 0.0], "max": [0.0, 0.0], "size": [0.0, 0.0], "center": [0.0, 0.0]}
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return {
        "min": round_pt(min_x, min_y, 4),
        "max": round_pt(max_x, max_y, 4),
        "size": round_pt(max_x - min_x, max_y - min_y, 4),
        "center": round_pt(0.5 * (min_x + max_x), 0.5 * (min_y + max_y), 4),
    }


def point_in_polygon(pt: Point2D, poly: list[Point2D]) -> bool:
    """Ray-casting point-in-polygon test (returns False for empty/degenerate polygons)."""
    n = len(poly)
    if n < 3:
        return False
    px, py = pt
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > py) != (yj > py):
            x_intersect = (xj - xi) * (py - yi) / (yj - yi) + xi
            if px < x_intersect:
                inside = not inside
        j = i
    return inside
