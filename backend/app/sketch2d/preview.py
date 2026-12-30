"""Annotated 2D engineering preview PNG renderer for parsed vector sketches."""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from app.sketch2d.models import Point2D, sample_loop, sample_segment

_BG_COLOR = (248, 250, 252)
_GRID_COLOR = (226, 232, 240)
_AXIS_COLOR = (148, 163, 184)
_HEADER_BG = (15, 23, 42)
_HEADER_FG = (241, 245, 249)

_ROLE_STYLE: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], int]] = {
    # role -> (stroke_rgb, fill_rgb, width_px)
    "outer": ((29, 78, 216), (219, 234, 254), 3),
    "hole": ((234, 88, 12), (248, 250, 252), 2),
    "island": ((13, 148, 136), (204, 251, 241), 2),
}
_OPEN_CHAIN_COLOR = (147, 51, 234)


def _load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _nice_grid_step(span_mm: float) -> float:
    if span_mm <= 0:
        return 10.0
    raw = span_mm / 8.0
    exp = math.floor(math.log10(raw))
    frac = raw / (10.0**exp)
    if frac <= 1.5:
        nice = 1.0
    elif frac <= 3.5:
        nice = 2.0
    elif frac <= 7.5:
        nice = 5.0
    else:
        nice = 10.0
    return nice * (10.0**exp)


def render_sketch_preview(
    sketch_doc: dict[str, Any],
    out_path: Path,
    *,
    width: int = 1024,
    height: int = 768,
) -> Path:
    """Render an annotated 2D preview PNG showing outer profiles, holes, and open chains."""
    img = Image.new("RGB", (width, height), _BG_COLOR)
    draw = ImageDraw.Draw(img)
    font_hdr = _load_font(15)
    font_lbl = _load_font(13)
    font_sm = _load_font(11)

    header_h = 38
    margin_l = 64
    margin_r = 36
    margin_t = header_h + 28
    margin_b = 52
    plot_w = max(100, width - margin_l - margin_r)
    plot_h = max(100, height - margin_t - margin_b)

    bbox = sketch_doc.get("overall_bbox") or {
        "min": [0.0, 0.0],
        "max": [100.0, 100.0],
        "size": [100.0, 100.0],
    }
    min_x, min_y = float(bbox["min"][0]), float(bbox["min"][1])
    max_x, max_y = float(bbox["max"][0]), float(bbox["max"][1])
    span_x = max(max_x - min_x, 1e-3)
    span_y = max(max_y - min_y, 1e-3)

    # Fit with 10% padding while preserving 1:1 aspect ratio
    pad_scale = 0.88
    scale = min((plot_w * pad_scale) / span_x, (plot_h * pad_scale) / span_y)
    cx_world = 0.5 * (min_x + max_x)
    cy_world = 0.5 * (min_y + max_y)
    cx_px = margin_l + 0.5 * plot_w
    cy_px = margin_t + 0.5 * plot_h

    def to_px(pt: Point2D) -> tuple[float, float]:
        return (
            cx_px + (pt[0] - cx_world) * scale,
            cy_px - (pt[1] - cy_world) * scale,
        )

    # Draw subtle engineering grid
    step = _nice_grid_step(max(span_x, span_y))
    vis_min_x = cx_world - (0.5 * plot_w) / scale
    vis_max_x = cx_world + (0.5 * plot_w) / scale
    vis_min_y = cy_world - (0.5 * plot_h) / scale
    vis_max_y = cy_world + (0.5 * plot_h) / scale

    gx = math.floor(vis_min_x / step) * step
    while gx <= vis_max_x + 1e-6:
        px, _ = to_px((gx, 0.0))
        if margin_l <= px <= width - margin_r:
            color = _AXIS_COLOR if abs(gx) < 1e-6 else _GRID_COLOR
            draw.line([(px, margin_t), (px, height - margin_b)], fill=color, width=1)
            draw.text((px - 14, height - margin_b + 6), f"{gx:g}", fill=(71, 85, 105), font=font_sm)
        gx += step

    gy = math.floor(vis_min_y / step) * step
    while gy <= vis_max_y + 1e-6:
        _, py = to_px((0.0, gy))
        if margin_t <= py <= height - margin_b:
            color = _AXIS_COLOR if abs(gy) < 1e-6 else _GRID_COLOR
            draw.line([(margin_l, py), (width - margin_r, py)], fill=color, width=1)
            draw.text((8, py - 6), f"{gy:g}", fill=(71, 85, 105), font=font_sm)
        gy += step

    # Origin crosshair if inside viewport
    ox, oy = to_px((0.0, 0.0))
    if margin_l <= ox <= width - margin_r and margin_t <= oy <= height - margin_b:
        draw.line([(ox - 8, oy), (ox + 8, oy)], fill=(220, 38, 38), width=2)
        draw.line([(ox, oy - 8), (ox, oy + 8)], fill=(220, 38, 38), width=2)

    # Plot frame
    draw.rectangle(
        [(margin_l, margin_t), (width - margin_r, height - margin_b)],
        outline=(148, 163, 184),
        width=1,
    )

    # Draw profiles in depth order (outer -> hole -> island) so holes cleanly cut out blue fill
    profiles = sorted(sketch_doc.get("profiles") or [], key=lambda p: p.get("depth", 0))
    label_boxes: list[tuple[float, float, float, float]] = []

    for prof in profiles:
        role = prof.get("role", "outer")
        stroke_col, fill_col, stroke_w = _ROLE_STYLE.get(role, _ROLE_STYLE["outer"])
        poly = sample_loop(prof["segments"], max_chord_deg=5.0)
        if len(poly) < 3:
            continue
        px_poly = [to_px(pt) for pt in poly]
        draw.polygon(px_poly, fill=fill_col)
        draw.line(px_poly + [px_poly[0]], fill=stroke_col, width=stroke_w)

    # Draw open chains on top in dashed purple
    for chain in sketch_doc.get("open_chains") or []:
        for seg in chain.get("segments") or []:
            pts = sample_segment(seg, max_chord_deg=8.0)
            if len(pts) >= 2:
                px_pts = [to_px(pt) for pt in pts]
                draw.line(px_pts, fill=_OPEN_CHAIN_COLOR, width=2)

    # Draw clean pill labels (outer labels placed near top-center to avoid central hole collisions)
    for prof in profiles:
        pid = prof["id"]
        role = prof.get("role", "outer")
        stroke_col, _, _ = _ROLE_STYLE.get(role, _ROLE_STYLE["outer"])
        pb = prof["bbox"]
        if role == "outer" and prof.get("hole_ids"):
            anchor_world = (
                float(pb["center"][0]),
                float(pb["max"][1]) - 0.12 * max(float(pb["size"][1]), 1.0),
            )
        else:
            anchor_world = (float(pb["center"][0]), float(pb["center"][1]))

        ax, ay = to_px(anchor_world)
        feat = prof.get("feature") or {}
        if feat.get("kind") == "circle":
            text = f"{pid} (D{feat['diameter']:g})"
        else:
            text = pid

        tb = draw.textbbox((0, 0), text, font=font_lbl)
        tw, th = tb[2] - tb[0], tb[3] - tb[1]
        pad_x, pad_y = 5, 3

        # Nudge vertically if overlapping an existing label box
        bx0 = ax - 0.5 * tw - pad_x
        by0 = ay - 0.5 * th - pad_y
        for _ in range(6):
            bx1 = bx0 + tw + 2 * pad_x
            by1 = by0 + th + 2 * pad_y
            collides = any(
                not (bx1 < ox0 or bx0 > ox1 or by1 < oy0 or by0 > oy1)
                for ox0, oy0, ox1, oy1 in label_boxes
            )
            if not collides:
                break
            by0 -= th + 2 * pad_y + 4

        bx0 = max(margin_l + 2, min(bx0, width - margin_r - tw - 2 * pad_x - 2))
        by0 = max(margin_t + 2, min(by0, height - margin_b - th - 2 * pad_y - 2))
        bx1 = bx0 + tw + 2 * pad_x
        by1 = by0 + th + 2 * pad_y
        label_boxes.append((bx0, by0, bx1, by1))

        draw.rounded_rectangle(
            [(bx0, by0), (bx1, by1)],
            radius=4,
            fill=(255, 255, 255),
            outline=stroke_col,
            width=1,
        )
        draw.text((bx0 + pad_x, by0 + pad_y - 1), text, fill=stroke_col, font=font_lbl)

    # Header bar
    draw.rectangle([(0, 0), (width, header_h)], fill=_HEADER_BG)
    summary = sketch_doc.get("summary") or {}
    src_name = Path(str(sketch_doc.get("source_file", "sketch"))).name
    header_text = (
        f"2D SKETCH: {src_name}  |  "
        f"{bbox['size'][0]:g} x {bbox['size'][1]:g} mm  |  "
        f"Outer: {summary.get('outer_count', 0)}  "
        f"Holes: {summary.get('hole_count', 0)}  "
        f"Open: {summary.get('open_chain_count', 0)}"
    )
    draw.text((14, 10), header_text, fill=_HEADER_FG, font=font_hdr)

    # Legend in bottom footer
    legend_y = height - 22
    legend_items = [
        ("Outer (Profile)", _ROLE_STYLE["outer"][0]),
        ("Hole", _ROLE_STYLE["hole"][0]),
        ("Island", _ROLE_STYLE["island"][0]),
        ("Open/Unclosed", _OPEN_CHAIN_COLOR),
    ]
    lx = margin_l
    for label, col in legend_items:
        draw.rectangle([(lx, legend_y + 2), (lx + 12, legend_y + 12)], fill=col)
        draw.text((lx + 16, legend_y), label, fill=(51, 65, 85), font=font_sm)
        lx += 120
    draw.text(
        (width - margin_r - 170, legend_y),
        f"Units: mm  |  Grid: {step:g} mm",
        fill=(71, 85, 105),
        font=font_sm,
    )

    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path
