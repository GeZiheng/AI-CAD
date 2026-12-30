"""Exact SVG vector parser using svgpathtools + ElementTree.

Handles <path>, <rect>, <circle>, <ellipse>, <polygon>, <polyline>, <line>,
nested SVG `transform` matrices, physical unit / viewBox scaling to mm,
and Y-axis flip into standard right-handed CAD XY coordinates (+Y up).
"""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import numpy as np
from svgpathtools import Arc as SvgArc
from svgpathtools import CubicBezier, Line, QuadraticBezier, parse_path

from app.sketch2d.models import SegmentDict, dist2d, round_pt

_LENGTH_RE = re.compile(r"^\s*([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z%]*)\s*$")
_TRANSFORM_RE = re.compile(r"([a-zA-Z]+)\s*\(([^)]*)\)")

# CSS 96 DPI physical units -> mm
_SVG_UNIT_TO_MM: dict[str, float] = {
    "mm": 1.0,
    "cm": 10.0,
    "in": 25.4,
    "pt": 25.4 / 72.0,
    "pc": 25.4 / 6.0,
    "px": 25.4 / 96.0,
    "": 25.4 / 96.0,
}


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _parse_length(raw: str | None) -> tuple[float, str] | None:
    if not raw:
        return None
    m = _LENGTH_RE.match(raw)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2).lower()
    return val, unit


def _parse_transform(attr: str | None) -> np.ndarray:
    mat = np.eye(3, dtype=float)
    if not attr:
        return mat
    for name, raw_args in _TRANSFORM_RE.findall(attr):
        nums = [
            float(v)
            for v in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", raw_args)
        ]
        op = np.eye(3, dtype=float)
        lname = name.lower()
        if lname == "matrix" and len(nums) == 6:
            a, b, c, d, e, f = nums
            op = np.array([[a, c, e], [b, d, f], [0.0, 0.0, 1.0]], dtype=float)
        elif lname == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) >= 2 else 0.0
            op = np.array([[1.0, 0.0, tx], [0.0, 1.0, ty], [0.0, 0.0, 1.0]], dtype=float)
        elif lname == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            op = np.array([[sx, 0.0, 0.0], [0.0, sy, 0.0], [0.0, 0.0, 1.0]], dtype=float)
        elif lname == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            ca, sa = math.cos(rad), math.sin(rad)
            rot = np.array([[ca, -sa, 0.0], [sa, ca, 0.0], [0.0, 0.0, 1.0]], dtype=float)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                t1 = np.array([[1.0, 0.0, cx], [0.0, 1.0, cy], [0.0, 0.0, 1.0]], dtype=float)
                t2 = np.array([[1.0, 0.0, -cx], [0.0, 1.0, -cy], [0.0, 0.0, 1.0]], dtype=float)
                op = t1 @ rot @ t2
            else:
                op = rot
        elif lname == "skewx" and len(nums) >= 1:
            op = np.array(
                [[1.0, math.tan(math.radians(nums[0])), 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
                dtype=float,
            )
        elif lname == "skewy" and len(nums) >= 1:
            op = np.array(
                [[1.0, 0.0, 0.0], [math.tan(math.radians(nums[0])), 1.0, 0.0], [0.0, 0.0, 1.0]],
                dtype=float,
            )
        mat = mat @ op
    return mat


def _apply_mat(mat: np.ndarray, x: float, y: float) -> tuple[float, float]:
    res = mat @ np.array([x, y, 1.0], dtype=float)
    return float(res[0]), float(res[1])


def _is_similarity_transform(mat: np.ndarray) -> tuple[bool, float]:
    """Check whether the 2x2 linear part preserves circles (uniform scale + rotation/mirror)."""
    a, c = float(mat[0, 0]), float(mat[0, 1])
    b, d = float(mat[1, 0]), float(mat[1, 1])
    s1 = math.hypot(a, b)
    s2 = math.hypot(c, d)
    dot = a * c + b * d
    if s1 > 1e-9 and abs(s1 - s2) / s1 < 1e-4 and abs(dot) / (s1 * s2) < 1e-4:
        return True, 0.5 * (s1 + s2)
    return False, 0.5 * (s1 + s2)


def _svg_arc_to_segments(
    arc: SvgArc,
    mat: np.ndarray,
    layer: str,
) -> list[SegmentDict]:
    """Convert an svgpathtools Arc into an exact circular arc or cubic Bezier approximation."""
    is_sim, sim_scale = _is_similarity_transform(mat)
    rx, ry = abs(float(arc.radius.real)), abs(float(arc.radius.imag))
    if is_sim and rx > 1e-7 and abs(rx - ry) / rx < 1e-4:
        p_start = _apply_mat(mat, arc.start.real, arc.start.imag)
        p_mid_c = arc.point(0.5)
        p_mid = _apply_mat(mat, p_mid_c.real, p_mid_c.imag)
        p_end = _apply_mat(mat, arc.end.real, arc.end.imag)
        p_center = _apply_mat(mat, arc.center.real, arc.center.imag)
        if dist2d(p_start, p_end) > 1e-7:
            return [
                {
                    "type": "arc",
                    "start": round_pt(*p_start),
                    "mid": round_pt(*p_mid),
                    "end": round_pt(*p_end),
                    "center": round_pt(*p_center),
                    "radius": round(rx * sim_scale, 6),
                    "layer": layer,
                }
            ]

    # General elliptical or sheared arc -> exact-to-tolerance cubic Bezier spans (<= 45 deg each)
    n_spans = max(2, int(math.ceil(abs(float(arc.delta)) / 45.0)))
    segs: list[SegmentDict] = []
    for i in range(n_spans):
        t0 = i / n_spans
        t1 = (i + 1) / n_spans
        dt = t1 - t0
        c0 = arc.point(t0)
        c1 = arc.point(t1)
        d0 = arc.derivative(t0) * (dt / 3.0)
        d1 = arc.derivative(t1) * (dt / 3.0)
        b0 = _apply_mat(mat, c0.real, c0.imag)
        b1 = _apply_mat(mat, (c0 + d0).real, (c0 + d0).imag)
        b2 = _apply_mat(mat, (c1 - d1).real, (c1 - d1).imag)
        b3 = _apply_mat(mat, c1.real, c1.imag)
        if dist2d(b0, b3) > 1e-7:
            segs.append(
                {
                    "type": "bezier",
                    "control_points": [round_pt(*b0), round_pt(*b1), round_pt(*b2), round_pt(*b3)],
                    "start": round_pt(*b0),
                    "end": round_pt(*b3),
                    "layer": layer,
                }
            )
    return segs


def _path_string_to_segments(d_attr: str, mat: np.ndarray, layer: str) -> list[SegmentDict]:
    path = parse_path(d_attr)
    segs: list[SegmentDict] = []
    for elem in path:
        if isinstance(elem, Line):
            p1 = _apply_mat(mat, elem.start.real, elem.start.imag)
            p2 = _apply_mat(mat, elem.end.real, elem.end.imag)
            if dist2d(p1, p2) > 1e-7:
                segs.append(
                    {
                        "type": "line",
                        "start": round_pt(*p1),
                        "end": round_pt(*p2),
                        "layer": layer,
                    }
                )
        elif isinstance(elem, QuadraticBezier):
            p0 = _apply_mat(mat, elem.start.real, elem.start.imag)
            p1 = _apply_mat(mat, elem.control.real, elem.control.imag)
            p2 = _apply_mat(mat, elem.end.real, elem.end.imag)
            if dist2d(p0, p2) > 1e-7:
                segs.append(
                    {
                        "type": "bezier",
                        "control_points": [round_pt(*p0), round_pt(*p1), round_pt(*p2)],
                        "start": round_pt(*p0),
                        "end": round_pt(*p2),
                        "layer": layer,
                    }
                )
        elif isinstance(elem, CubicBezier):
            p0 = _apply_mat(mat, elem.start.real, elem.start.imag)
            p1 = _apply_mat(mat, elem.control1.real, elem.control1.imag)
            p2 = _apply_mat(mat, elem.control2.real, elem.control2.imag)
            p3 = _apply_mat(mat, elem.end.real, elem.end.imag)
            if dist2d(p0, p3) > 1e-7:
                segs.append(
                    {
                        "type": "bezier",
                        "control_points": [
                            round_pt(*p0),
                            round_pt(*p1),
                            round_pt(*p2),
                            round_pt(*p3),
                        ],
                        "start": round_pt(*p0),
                        "end": round_pt(*p3),
                        "layer": layer,
                    }
                )
        elif isinstance(elem, SvgArc):
            segs.extend(_svg_arc_to_segments(elem, mat, layer))
    return segs


def _parse_points_attr(raw: str) -> list[tuple[float, float]]:
    nums = [float(v) for v in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", raw)]
    return [(nums[i], nums[i + 1]) for i in range(0, len(nums) - 1, 2)]


def _walk_svg(
    elem: ET.Element,
    parent_mat: np.ndarray,
    current_layer: str,
    segments: list[SegmentDict],
    layer_counts: dict[str, int],
    layer_filter: set[str] | None,
) -> None:
    tag = _strip_ns(elem.tag)
    if tag in ("defs", "clippath", "mask", "style", "metadata", "title", "desc"):
        return

    mat = parent_mat @ _parse_transform(elem.attrib.get("transform"))
    layer = (
        elem.attrib.get("{http://www.inkscape.org/namespaces/inkscape}label")
        or elem.attrib.get("id")
        or current_layer
    )
    if tag == "g":
        for child in elem:
            _walk_svg(child, mat, layer, segments, layer_counts, layer_filter)
        return

    if tag == "svg":
        for child in elem:
            _walk_svg(child, mat, current_layer, segments, layer_counts, layer_filter)
        return

    if tag not in ("path", "rect", "circle", "ellipse", "line", "polygon", "polyline"):
        return

    layer_counts[current_layer] = layer_counts.get(current_layer, 0) + 1
    if layer_filter is not None and current_layer not in layer_filter:
        return

    if tag == "path":
        d_attr = elem.attrib.get("d", "")
        if d_attr.strip():
            segments.extend(_path_string_to_segments(d_attr, mat, current_layer))
        return

    if tag == "line":
        x1 = float(elem.attrib.get("x1", 0.0))
        y1 = float(elem.attrib.get("y1", 0.0))
        x2 = float(elem.attrib.get("x2", 0.0))
        y2 = float(elem.attrib.get("y2", 0.0))
        p1 = _apply_mat(mat, x1, y1)
        p2 = _apply_mat(mat, x2, y2)
        if dist2d(p1, p2) > 1e-7:
            segments.append(
                {
                    "type": "line",
                    "start": round_pt(*p1),
                    "end": round_pt(*p2),
                    "layer": current_layer,
                }
            )
        return

    if tag in ("polygon", "polyline"):
        pts = _parse_points_attr(elem.attrib.get("points", ""))
        if len(pts) < 2:
            return
        tpts = [_apply_mat(mat, x, y) for x, y in pts]
        count = len(tpts) if tag == "polygon" else len(tpts) - 1
        for i in range(count):
            p1, p2 = tpts[i], tpts[(i + 1) % len(tpts)]
            if dist2d(p1, p2) > 1e-7:
                segments.append(
                    {
                        "type": "line",
                        "start": round_pt(*p1),
                        "end": round_pt(*p2),
                        "layer": current_layer,
                    }
                )
        return

    if tag == "rect":
        x = float(elem.attrib.get("x", 0.0))
        y = float(elem.attrib.get("y", 0.0))
        w = float(elem.attrib.get("width", 0.0))
        h = float(elem.attrib.get("height", 0.0))
        if w <= 0 or h <= 0:
            return
        rx = float(elem.attrib.get("rx", 0.0) or 0.0)
        ry = float(elem.attrib.get("ry", rx) or rx)
        if rx <= 0 and ry > 0:
            rx = ry
        rx = min(rx, 0.5 * w)
        ry = min(ry, 0.5 * h)
        if rx > 1e-7 and ry > 1e-7:
            d = (
                f"M {x + rx},{y} L {x + w - rx},{y} "
                f"A {rx},{ry} 0 0 1 {x + w},{y + ry} "
                f"L {x + w},{y + h - ry} "
                f"A {rx},{ry} 0 0 1 {x + w - rx},{y + h} "
                f"L {x + rx},{y + h} "
                f"A {rx},{ry} 0 0 1 {x},{y + h - ry} "
                f"L {x},{y + ry} "
                f"A {rx},{ry} 0 0 1 {x + rx},{y} Z"
            )
            segments.extend(_path_string_to_segments(d, mat, current_layer))
        else:
            corners = [
                _apply_mat(mat, x, y),
                _apply_mat(mat, x + w, y),
                _apply_mat(mat, x + w, y + h),
                _apply_mat(mat, x, y + h),
            ]
            for i in range(4):
                p1, p2 = corners[i], corners[(i + 1) % 4]
                if dist2d(p1, p2) > 1e-7:
                    segments.append(
                        {
                            "type": "line",
                            "start": round_pt(*p1),
                            "end": round_pt(*p2),
                            "layer": current_layer,
                        }
                    )
        return

    if tag == "circle":
        cx = float(elem.attrib.get("cx", 0.0))
        cy = float(elem.attrib.get("cy", 0.0))
        r = abs(float(elem.attrib.get("r", 0.0)))
        if r < 1e-7:
            return
        is_sim, sim_scale = _is_similarity_transform(mat)
        if is_sim:
            pc = _apply_mat(mat, cx, cy)
            segments.append(
                {
                    "type": "circle",
                    "center": round_pt(*pc),
                    "radius": round(r * sim_scale, 6),
                    "layer": current_layer,
                }
            )
        else:
            d = (
                f"M {cx - r},{cy} "
                f"A {r},{r} 0 1 0 {cx + r},{cy} "
                f"A {r},{r} 0 1 0 {cx - r},{cy} Z"
            )
            segments.extend(_path_string_to_segments(d, mat, current_layer))
        return

    if tag == "ellipse":
        cx = float(elem.attrib.get("cx", 0.0))
        cy = float(elem.attrib.get("cy", 0.0))
        rx = abs(float(elem.attrib.get("rx", 0.0)))
        ry = abs(float(elem.attrib.get("ry", 0.0)))
        if rx < 1e-7 or ry < 1e-7:
            return
        d = (
            f"M {cx - rx},{cy} "
            f"A {rx},{ry} 0 1 0 {cx + rx},{cy} "
            f"A {rx},{ry} 0 1 0 {cx - rx},{cy} Z"
        )
        segments.extend(_path_string_to_segments(d, mat, current_layer))


def _resolve_svg_scale_and_height(
    root: ET.Element,
    *,
    scale: float | None,
    warnings: list[str],
) -> tuple[float, float, str, str]:
    """Return (user_unit_to_mm, flip_height_user_units, detected_unit, unit_source)."""
    w_parsed = _parse_length(root.attrib.get("width"))
    h_parsed = _parse_length(root.attrib.get("height"))
    vb_raw = root.attrib.get("viewBox") or root.attrib.get("viewbox")
    vb: tuple[float, float, float, float] | None = None
    if vb_raw:
        nums = [float(v) for v in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", vb_raw)]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            vb = (nums[0], nums[1], nums[2], nums[3])

    detected_unit = "px"
    unit_source = "svg:default_96dpi_px"
    user_to_mm = _SVG_UNIT_TO_MM["px"]
    flip_y_origin = 0.0

    if w_parsed is not None and w_parsed[1] in _SVG_UNIT_TO_MM and w_parsed[0] > 0:
        w_val, w_unit = w_parsed
        w_mm = w_val * _SVG_UNIT_TO_MM[w_unit]
        detected_unit = w_unit or "px"
        if vb is not None:
            user_to_mm = w_mm / vb[2]
            flip_y_origin = vb[1] + vb[3]
            unit_source = f"svg:width({w_val}{detected_unit})/viewBox({vb[2]})"
        else:
            user_to_mm = _SVG_UNIT_TO_MM[w_unit]
            flip_y_origin = h_parsed[0] if (h_parsed and h_parsed[0] > 0) else 0.0
            unit_source = f"svg:width({w_val}{detected_unit})"
        if detected_unit == "px" and scale is None:
            warnings.append(
                "svg_px_units: SVG specifies px/unitless dimensions; converted at 96 DPI "
                "(1 px = 0.264583 mm). Pass target_width_mm or scale for exact CAD sizing."
            )
    elif vb is not None:
        detected_unit = "user_units"
        user_to_mm = 1.0
        flip_y_origin = vb[1] + vb[3]
        unit_source = "svg:viewBox_assumed_mm"
        if scale is None:
            warnings.append(
                "svg_viewbox_unitless: SVG has viewBox without physical width/height units; "
                "assumed 1 viewBox unit = 1 mm. Pass target_width_mm or scale if needed."
            )
    else:
        if scale is None:
            warnings.append(
                "svg_no_dimensions: SVG lacks width/height/viewBox; converted at 96 DPI."
            )

    if scale is not None:
        if scale <= 0:
            raise ValueError(f"scale must be > 0, got {scale}")
        user_to_mm *= float(scale)

    return user_to_mm, flip_y_origin, detected_unit, unit_source


def _scale_segments(segments: list[SegmentDict], factor: float) -> list[SegmentDict]:
    if abs(factor - 1.0) < 1e-12:
        return segments
    scaled: list[SegmentDict] = []
    for seg in segments:
        out = dict(seg)
        for key in ("start", "end", "mid", "center"):
            if key in seg:
                out[key] = round_pt(float(seg[key][0]) * factor, float(seg[key][1]) * factor)
        for key in ("radius", "major_radius", "minor_radius"):
            if key in seg:
                out[key] = round(float(seg[key]) * factor, 6)
        if "control_points" in seg:
            out["control_points"] = [
                round_pt(float(p[0]) * factor, float(p[1]) * factor) for p in seg["control_points"]
            ]
        if "points" in seg:
            out["points"] = [
                round_pt(float(p[0]) * factor, float(p[1]) * factor) for p in seg["points"]
            ]
        scaled.append(out)
    return scaled


def parse_svg_file(
    svg_path: Path,
    *,
    layers: list[str] | None = None,
    scale: float | None = None,
    target_width_mm: float | None = None,
) -> dict[str, Any]:
    """Parse an SVG file into normalized 2D curve segments in mm (+Y up)."""
    tree = ET.parse(str(svg_path))
    root = tree.getroot()
    warnings: list[str] = []

    user_to_mm, flip_y_origin, detected_unit, unit_source = _resolve_svg_scale_and_height(
        root,
        scale=scale,
        warnings=warnings,
    )

    # Combine uniform scale to mm + Y-axis flip (SVG +Y down -> CAD +Y up)
    root_mat = np.array(
        [
            [user_to_mm, 0.0, 0.0],
            [0.0, -user_to_mm, flip_y_origin * user_to_mm],
            [0.0, 0.0, 1.0],
        ],
        dtype=float,
    )

    layer_filter = set(layers) if layers else None
    layer_counts: dict[str, int] = {}
    segments: list[SegmentDict] = []

    _walk_svg(root, root_mat, "default", segments, layer_counts, layer_filter)

    effective_scale = user_to_mm
    if target_width_mm is not None:
        if target_width_mm <= 0:
            raise ValueError(f"target_width_mm must be > 0, got {target_width_mm}")
        from app.sketch2d.models import sample_segment

        xs: list[float] = []
        for seg in segments:
            for px, _py in sample_segment(seg, max_chord_deg=15.0):
                xs.append(px)
        if xs:
            cur_w = max(xs) - min(xs)
            if cur_w > 1e-6:
                ratio = float(target_width_mm) / cur_w
                segments = _scale_segments(segments, ratio)
                effective_scale *= ratio
                unit_source = f"target_width_mm:{target_width_mm}"
                warnings = [w for w in warnings if not w.startswith("svg_")]

    return {
        "format": "svg",
        "source_file": str(svg_path.resolve()),
        "detected_unit": detected_unit,
        "unit_source": unit_source,
        "effective_scale_to_mm": round(effective_scale, 8),
        "available_layers": sorted(layer_counts.keys()),
        "layer_entity_counts": layer_counts,
        "selected_layers": sorted(layer_filter) if layer_filter is not None else None,
        "ignored_entity_counts": {},
        "segments": segments,
        "warnings": warnings,
    }
