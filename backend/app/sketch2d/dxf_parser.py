"""Exact DXF vector parser powered by ezdxf.

Extracts 2D curve segments in millimeters (mm), flattening INSERT/BLOCK references,
expanding LWPOLYLINE/POLYLINE bulge arcs, decomposing B-splines to exact Beziers,
and filtering non-profile annotation entities.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import ezdxf
from ezdxf.entities import DXFEntity

from app.sketch2d.models import SegmentDict, dist2d, round_pt

# DXF $INSUNITS code -> scale factor to millimeters (mm)
_INSUNITS_TO_MM: dict[int, tuple[str, float]] = {
    0: ("unitless", 1.0),
    1: ("inch", 25.4),
    2: ("foot", 304.8),
    4: ("mm", 1.0),
    5: ("cm", 10.0),
    6: ("m", 1000.0),
    14: ("dm", 100.0),
}

_UNIT_OVERRIDE_TO_MM: dict[str, float] = {
    "mm": 1.0,
    "cm": 10.0,
    "m": 1000.0,
    "in": 25.4,
    "inch": 25.4,
    "ft": 304.8,
}

_IGNORED_DXF_TYPES = frozenset(
    {
        "TEXT",
        "MTEXT",
        "DIMENSION",
        "LEADER",
        "MLEADER",
        "HATCH",
        "SOLID",
        "POINT",
        "XLINE",
        "RAY",
        "IMAGE",
        "WIPEOUT",
        "VIEWPORT",
        "ATTDEF",
        "ATTRIB",
        "3DFACE",
    }
)


def _bulge_to_arc_segment(
    p1: tuple[float, float],
    p2: tuple[float, float],
    bulge: float,
    layer: str,
) -> SegmentDict:
    """Convert an LWPOLYLINE/POLYLINE segment with non-zero bulge into an exact arc."""
    if abs(bulge) < 1e-9 or dist2d(p1, p2) < 1e-9:
        return {
            "type": "line",
            "start": round_pt(p1[0], p1[1]),
            "end": round_pt(p2[0], p2[1]),
            "layer": layer,
        }
    center, start_angle, end_angle, radius = ezdxf.math.bulge_to_arc(p1, p2, bulge)
    # In ezdxf, bulge > 0 is CCW from p1 to p2; bulge < 0 is CW.
    theta = 4.0 * math.atan(bulge)
    if bulge > 0:
        mid_angle = start_angle + 0.5 * theta
    else:
        # ezdxf.math.bulge_to_arc swaps start/end for negative bulge so start->end is always CCW.
        # Compute midpoint directly from p1 along negative sweep theta.
        a_p1 = math.atan2(p1[1] - center.y, p1[0] - center.x)
        mid_angle = a_p1 + 0.5 * theta
    mx = center.x + radius * math.cos(mid_angle)
    my = center.y + radius * math.sin(mid_angle)
    return {
        "type": "arc",
        "start": round_pt(p1[0], p1[1]),
        "mid": round_pt(mx, my),
        "end": round_pt(p2[0], p2[1]),
        "center": round_pt(center.x, center.y),
        "radius": round(float(radius), 6),
        "layer": layer,
    }


def _extract_entity_segments(
    entity: DXFEntity,
    scale: float,
    layer_filter: set[str] | None,
    layer_counts: dict[str, int],
    ignored_counts: dict[str, int],
    warnings: list[str],
    depth: int = 0,
) -> list[SegmentDict]:
    etype = entity.dxftype()
    layer = str(getattr(entity.dxf, "layer", "0") or "0")

    if etype == "INSERT":
        if depth > 12:
            warnings.append("max_block_recursion_depth_exceeded")
            return []
        segs: list[SegmentDict] = []
        try:
            for child in entity.virtual_entities():
                segs.extend(
                    _extract_entity_segments(
                        child,
                        scale=scale,
                        layer_filter=layer_filter,
                        layer_counts=layer_counts,
                        ignored_counts=ignored_counts,
                        warnings=warnings,
                        depth=depth + 1,
                    )
                )
        except Exception as exc:
            warnings.append(f"insert_flatten_failed:{exc}")
        return segs

    if etype in _IGNORED_DXF_TYPES:
        ignored_counts[etype] = ignored_counts.get(etype, 0) + 1
        return []

    layer_counts[layer] = layer_counts.get(layer, 0) + 1
    if layer_filter is not None and layer not in layer_filter:
        return []

    if etype == "LINE":
        s = entity.dxf.start
        e = entity.dxf.end
        p1 = (float(s.x) * scale, float(s.y) * scale)
        p2 = (float(e.x) * scale, float(e.y) * scale)
        if dist2d(p1, p2) < 1e-7:
            return []
        return [
            {
                "type": "line",
                "start": round_pt(p1[0], p1[1]),
                "end": round_pt(p2[0], p2[1]),
                "layer": layer,
            }
        ]

    if etype == "CIRCLE":
        c = entity.dxf.center
        r = abs(float(entity.dxf.radius)) * scale
        if r < 1e-6:
            return []
        return [
            {
                "type": "circle",
                "center": round_pt(float(c.x) * scale, float(c.y) * scale),
                "radius": round(r, 6),
                "layer": layer,
            }
        ]

    if etype == "ARC":
        c = entity.dxf.center
        r = abs(float(entity.dxf.radius)) * scale
        if r < 1e-6:
            return []
        cx, cy = float(c.x) * scale, float(c.y) * scale
        a0 = math.radians(float(entity.dxf.start_angle))
        a1 = math.radians(float(entity.dxf.end_angle))
        # DXF ARC is always CCW in its OCS; handle inverted extrusion (0,0,-1)
        extrusion_z = float(getattr(entity.dxf, "extrusion", (0, 0, 1))[2])
        sweep = (a1 - a0) % (2.0 * math.pi)
        if sweep < 1e-7:
            return [
                {
                    "type": "circle",
                    "center": round_pt(cx, cy),
                    "radius": round(r, 6),
                    "layer": layer,
                }
            ]
        # Convert OCS -> WCS via ezdxf helper when extrusion is mirrored
        if extrusion_z < 0:
            ocs = entity.ocs()
            raw_r = entity.dxf.radius
            sp = ocs.to_wcs(
                (c.x + raw_r * math.cos(a0), c.y + raw_r * math.sin(a0), c.z)
            )
            mp = ocs.to_wcs(
                (
                    c.x + raw_r * math.cos(a0 + 0.5 * sweep),
                    c.y + raw_r * math.sin(a0 + 0.5 * sweep),
                    c.z,
                )
            )
            ep = ocs.to_wcs(
                (c.x + raw_r * math.cos(a1), c.y + raw_r * math.sin(a1), c.z)
            )
            wc = ocs.to_wcs(c)
            return [
                {
                    "type": "arc",
                    "start": round_pt(sp.x * scale, sp.y * scale),
                    "mid": round_pt(mp.x * scale, mp.y * scale),
                    "end": round_pt(ep.x * scale, ep.y * scale),
                    "center": round_pt(wc.x * scale, wc.y * scale),
                    "radius": round(r, 6),
                    "layer": layer,
                }
            ]
        sx, sy = cx + r * math.cos(a0), cy + r * math.sin(a0)
        mx, my = cx + r * math.cos(a0 + 0.5 * sweep), cy + r * math.sin(a0 + 0.5 * sweep)
        ex, ey = cx + r * math.cos(a1), cy + r * math.sin(a1)
        return [
            {
                "type": "arc",
                "start": round_pt(sx, sy),
                "mid": round_pt(mx, my),
                "end": round_pt(ex, ey),
                "center": round_pt(cx, cy),
                "radius": round(r, 6),
                "layer": layer,
            }
        ]

    if etype == "LWPOLYLINE":
        pts = list(entity.get_points("xyb"))
        if len(pts) < 2:
            return []
        closed = bool(entity.closed)
        segs = []
        count = len(pts) if closed else len(pts) - 1
        for i in range(count):
            x1, y1, bulge = pts[i]
            x2, y2, _ = pts[(i + 1) % len(pts)]
            p1 = (float(x1) * scale, float(y1) * scale)
            p2 = (float(x2) * scale, float(y2) * scale)
            if dist2d(p1, p2) < 1e-7:
                continue
            segs.append(_bulge_to_arc_segment(p1, p2, float(bulge), layer))
        return segs

    if etype == "POLYLINE":
        if entity.is_3d_polyline or entity.is_2d_polyline:
            verts = list(entity.vertices)
            if len(verts) < 2:
                return []
            closed = bool(entity.is_closed)
            segs = []
            count = len(verts) if closed else len(verts) - 1
            for i in range(count):
                v1 = verts[i]
                v2 = verts[(i + 1) % len(verts)]
                p1 = (float(v1.dxf.location.x) * scale, float(v1.dxf.location.y) * scale)
                p2 = (float(v2.dxf.location.x) * scale, float(v2.dxf.location.y) * scale)
                bulge = float(getattr(v1.dxf, "bulge", 0.0) or 0.0)
                if dist2d(p1, p2) < 1e-7:
                    continue
                segs.append(_bulge_to_arc_segment(p1, p2, bulge, layer))
            return segs
        return []

    if etype == "ELLIPSE":
        c = entity.dxf.center
        major = entity.dxf.major_axis
        ratio = abs(float(entity.dxf.ratio))
        rx = math.hypot(float(major.x), float(major.y)) * scale
        ry = rx * ratio
        if rx < 1e-6 or ry < 1e-6:
            return []
        rot_deg = math.degrees(math.atan2(float(major.y), float(major.x)))
        cx, cy = float(c.x) * scale, float(c.y) * scale
        p0 = float(entity.dxf.start_param)
        p1 = float(entity.dxf.end_param)
        span = (p1 - p0) % (2.0 * math.pi)
        if abs(p1 - p0) >= 2.0 * math.pi - 1e-5 or span < 1e-5:
            return [
                {
                    "type": "ellipse",
                    "center": round_pt(cx, cy),
                    "major_radius": round(rx, 6),
                    "minor_radius": round(ry, 6),
                    "rotation_deg": round(rot_deg, 6),
                    "layer": layer,
                }
            ]
        rot_rad = math.radians(rot_deg)
        cr, sr = math.cos(rot_rad), math.sin(rot_rad)
        sx = cx + rx * math.cos(p0) * cr - ry * math.sin(p0) * sr
        sy = cy + rx * math.cos(p0) * sr + ry * math.sin(p0) * cr
        ex = cx + rx * math.cos(p1) * cr - ry * math.sin(p1) * sr
        ey = cy + rx * math.cos(p1) * sr + ry * math.sin(p1) * cr
        return [
            {
                "type": "elliptical_arc",
                "center": round_pt(cx, cy),
                "major_radius": round(rx, 6),
                "minor_radius": round(ry, 6),
                "rotation_deg": round(rot_deg, 6),
                "start_angle_deg": round(math.degrees(p0), 6),
                "end_angle_deg": round(math.degrees(p1), 6),
                "start": round_pt(sx, sy),
                "end": round_pt(ex, ey),
                "ccw": True,
                "layer": layer,
            }
        ]

    if etype == "SPLINE":
        try:
            bs = entity.construction_tool()
            is_rational = bool(getattr(bs, "is_rational", False))
            if not is_rational and bs.degree in (2, 3):
                segs = []
                for ctrl in bs.bezier_decomposition():
                    pts = [round_pt(float(p.x) * scale, float(p.y) * scale) for p in ctrl]
                    if len(pts) >= 2 and dist2d(
                        (pts[0][0], pts[0][1]), (pts[-1][0], pts[-1][1])
                    ) > 1e-7:
                        segs.append(
                            {
                                "type": "bezier",
                                "control_points": pts,
                                "start": list(pts[0]),
                                "end": list(pts[-1]),
                                "layer": layer,
                            }
                        )
                if segs:
                    return segs
            # Fallback for high-degree / rational NURBS splines: smooth interpolation points
            sample_count = max(24, min(160, len(bs.control_points) * 8))
            pts = [
                round_pt(float(p.x) * scale, float(p.y) * scale)
                for p in bs.approximate(sample_count)
            ]
            if len(pts) < 2:
                return []
            closed = dist2d((pts[0][0], pts[0][1]), (pts[-1][0], pts[-1][1])) < 1e-4
            return [
                {
                    "type": "spline",
                    "points": pts,
                    "closed": closed,
                    "start": list(pts[0]),
                    "end": list(pts[-1]),
                    "layer": layer,
                }
            ]
        except Exception as exc:
            warnings.append(f"spline_parse_failed:{exc}")
            return []

    ignored_counts[etype] = ignored_counts.get(etype, 0) + 1
    return []


def parse_dxf_file(
    dxf_path: Path,
    *,
    layers: list[str] | None = None,
    unit_override: str | None = None,
    scale: float | None = None,
) -> dict[str, Any]:
    """Parse a DXF file into normalized 2D curve segments in mm."""
    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()

    warnings: list[str] = []
    insunits_code = int(doc.header.get("$INSUNITS", 0) or 0)
    detected_unit, unit_scale = _INSUNITS_TO_MM.get(insunits_code, ("unknown", 1.0))

    if unit_override is not None:
        key = unit_override.strip().lower()
        if key not in _UNIT_OVERRIDE_TO_MM:
            raise ValueError(
                f"Unsupported unit_override {unit_override!r}; "
                f"expected one of {sorted(_UNIT_OVERRIDE_TO_MM)}."
            )
        effective_scale = _UNIT_OVERRIDE_TO_MM[key]
        unit_source = f"override:{key}"
    else:
        effective_scale = unit_scale
        unit_source = f"dxf:$INSUNITS={insunits_code}({detected_unit})"
        if insunits_code == 0 and scale is None:
            warnings.append(
                "dxf_unitless: $INSUNITS is 0 (unitless); assumed 1 drawing unit = 1 mm. "
                "Pass unit_override='inch' or scale=... if the drawing uses another unit."
            )

    if scale is not None:
        if scale <= 0:
            raise ValueError(f"scale must be > 0, got {scale}")
        effective_scale *= float(scale)

    layer_filter = set(layers) if layers else None
    layer_counts: dict[str, int] = {}
    ignored_counts: dict[str, int] = {}
    segments: list[SegmentDict] = []

    for entity in msp:
        segments.extend(
            _extract_entity_segments(
                entity,
                scale=effective_scale,
                layer_filter=layer_filter,
                layer_counts=layer_counts,
                ignored_counts=ignored_counts,
                warnings=warnings,
            )
        )

    return {
        "format": "dxf",
        "source_file": str(dxf_path.resolve()),
        "detected_unit": detected_unit,
        "unit_source": unit_source,
        "effective_scale_to_mm": round(effective_scale, 8),
        "available_layers": sorted(layer_counts.keys()),
        "layer_entity_counts": layer_counts,
        "selected_layers": sorted(layer_filter) if layer_filter is not None else None,
        "ignored_entity_counts": ignored_counts,
        "segments": segments,
        "warnings": warnings,
    }
