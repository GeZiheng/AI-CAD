"""High-level geometry helpers for Code-as-Timeline build123d scripts.

Units: millimeters (mm) everywhere.
Design contract:
- Never silently drop fillets/chamfers on kernel failure; raise FeatureOperationError.
- Never select faces/edges by brittle raw indices; use semantic predicates.
- Default micro-overcut (+0.2 mm) on open cut faces prevents coplanar boolean degeneracy.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import build123d as bd

OVER_CUT_MM = 0.2

_AXIS_MAP: dict[str, bd.Axis] = {
    "X": bd.Axis.X,
    "Y": bd.Axis.Y,
    "Z": bd.Axis.Z,
}

_AXIS_VECTOR: dict[str, tuple[float, float, float]] = {
    "X": (1.0, 0.0, 0.0),
    "Y": (0.0, 1.0, 0.0),
    "Z": (0.0, 0.0, 1.0),
}

_MATERIAL_ALIASES: dict[str, str] = {
    "steel": "mild_steel",
    "carbon_steel": "mild_steel",
    "stainless_steel": "stainless_steel_304",
    "stainless": "stainless_steel_304",
    "ss304": "stainless_steel_304",
    "ss316": "stainless_steel_316",
    "aluminum_6061": "alu_g6061_t6",
    "al6061": "alu_g6061_t6",
    "6061": "alu_g6061_t6",
    "aluminum_7075": "alu_g7075_t6",
    "al7075": "alu_g7075_t6",
    "chrome_steel": "tool_steel",
    "bearing_steel": "tool_steel",
    "brass": "brass_c360",
    "bronze": "bronze",
    "copper": "copper",
    "titanium": "titanium",
    "delrin": "acetal",
    "pom": "acetal",
    "nylon": "nylon",
}


def extract_material_info(shape: bd.Shape) -> dict[str, Any] | None:
    """Return normalized material metadata `{name, density_kg_m3, family}` if present."""
    custom = getattr(shape, "_ai_cad_material", None)
    if isinstance(custom, dict) and custom.get("name"):
        density = custom.get("density_kg_m3")
        return {
            "name": str(custom["name"]),
            "density_kg_m3": float(density) if density is not None else None,
            "family": custom.get("family"),
        }

    mat = getattr(shape, "material", None)
    if mat is None:
        return None

    name = getattr(mat, "name", None)
    inner = getattr(mat, "material", None)
    density = (
        getattr(inner, "density", None)
        if inner is not None
        else getattr(mat, "density", None)
    )
    family = getattr(inner, "family", None) if inner is not None else getattr(mat, "family", None)
    if not name:
        name = str(mat)
    return {
        "name": str(name),
        "density_kg_m3": float(density) if isinstance(density, (int, float)) else None,
        "family": str(family) if family else None,
    }


def copy_shape_metadata(src: bd.Shape, dst: bd.Shape) -> bd.Shape:
    """Copy label, color, material, and animation metadata from `src` to `dst`."""
    if getattr(src, "label", ""):
        dst.label = src.label
    if getattr(src, "color", None) is not None:
        dst.color = src.color
    mat = getattr(src, "material", None)
    if mat is not None:
        dst._material = mat
    custom = getattr(src, "_ai_cad_material", None)
    if custom is not None:
        dst._ai_cad_material = dict(custom)
    anims = getattr(src, "_ai_cad_animations", None)
    if anims:
        dst._ai_cad_animations = [
            {
                "name": str(clip["name"]),
                "duration": float(clip["duration"]),
                "tracks": [dict(track) for track in clip["tracks"]],
            }
            for clip in anims
        ]
    return dst


def extract_animations(shape: bd.Shape) -> list[dict[str, Any]]:
    """Return normalized glTF animation clip definitions attached to `shape`, if any."""
    raw = getattr(shape, "_ai_cad_animations", None)
    if not isinstance(raw, list) or not raw:
        return []
    return [
        {
            "name": str(clip["name"]),
            "duration": float(clip["duration"]),
            "tracks": [dict(track) for track in clip["tracks"]],
        }
        for clip in raw
        if isinstance(clip, dict) and clip.get("name") and clip.get("tracks")
    ]


def _normalize_vec3(vec: Any, name: str) -> tuple[float, float, float]:
    if not isinstance(vec, (tuple, list)) or len(vec) != 3:
        raise ValueError(f"{name} must be a 3-element sequence, got {vec!r}.")
    vals = (float(vec[0]), float(vec[1]), float(vec[2]))
    if not all(math.isfinite(v) for v in vals):
        raise ValueError(f"{name} must contain finite numbers, got {vec!r}.")
    return vals


def _normalize_quat(quat: Any, name: str) -> tuple[float, float, float, float]:
    if not isinstance(quat, (tuple, list)) or len(quat) != 4:
        raise ValueError(f"{name} must be a 4-element quaternion (x,y,z,w), got {quat!r}.")
    x, y, z, w = (float(quat[0]), float(quat[1]), float(quat[2]), float(quat[3]))
    mag = math.sqrt(x * x + y * y + z * z + w * w)
    if not math.isfinite(mag) or mag <= 1e-12:
        raise ValueError(f"{name} must be a non-zero quaternion, got {quat!r}.")
    return (x / mag, y / mag, z / mag, w / mag)


def _subdivide_angle_track(
    times: list[float],
    angles_deg: list[float],
    translations: list[tuple[float, float, float]] | None,
    max_step_deg: float = 60.0,
) -> tuple[list[float], list[float], list[tuple[float, float, float]] | None]:
    """Subdivide large angular steps so glTF quaternion SLERP preserves multi-turn spins."""
    out_t: list[float] = [times[0]]
    out_a: list[float] = [angles_deg[0]]
    out_tr: list[tuple[float, float, float]] | None = (
        [translations[0]] if translations is not None else None
    )

    for idx in range(len(times) - 1):
        t0, t1 = times[idx], times[idx + 1]
        a0, a1 = angles_deg[idx], angles_deg[idx + 1]
        delta_a = abs(a1 - a0)
        steps = max(1, int(math.ceil(delta_a / max_step_deg)))
        for s in range(1, steps + 1):
            frac = s / steps
            out_t.append(t0 + (t1 - t0) * frac)
            out_a.append(a0 + (a1 - a0) * frac)
            if out_tr is not None and translations is not None:
                p0, p1 = translations[idx], translations[idx + 1]
                out_tr.append(
                    (
                        p0[0] + (p1[0] - p0[0]) * frac,
                        p0[1] + (p1[1] - p0[1]) * frac,
                        p0[2] + (p1[2] - p0[2]) * frac,
                    )
                )
    return out_t, out_a, out_tr


def attach_animation(
    shape: bd.Shape,
    *,
    name: str,
    tracks: list[dict[str, Any]],
    duration: float | None = None,
) -> bd.Shape:
    """Attach a keyframed rigid-body animation clip to an assembly for glTF 2.0 GLB export.

    Each track dict in `tracks` supports:
      - `target`: leaf part label (`str`) or list of leaf part labels (`list[str]`)
      - `times`: monotonic keyframe timestamps in seconds (`list[float]`, len >= 2)
      - `translations`: optional list of `[dx, dy, dz]` delta translations in mm
      - `pivot`: optional `[px, py, pz]` world rotation pivot in mm (default `(0, 0, 0)`)
      - `axis`: optional `[ax, ay, az]` world rotation axis (required with `angles_deg`)
      - `angles_deg`: optional rotation angles in degrees around `(pivot, axis)`
      - `rotations`: optional unit quaternions `[qx, qy, qz, qw]` (exclusive with `angles_deg`)
      - `interpolation`: `"LINEAR"` (default) or `"STEP"`
    """
    if shape is None:
        raise ValueError("Cannot attach animation to None shape.")
    clip_name = str(name).strip()
    if not clip_name:
        raise ValueError("Animation name must be a non-empty string.")
    if not isinstance(tracks, list) or not tracks:
        raise ValueError("attach_animation() requires a non-empty list of tracks.")

    normalized_tracks: list[dict[str, Any]] = []
    max_time = 0.0

    for t_idx, raw_track in enumerate(tracks):
        if not isinstance(raw_track, dict):
            raise ValueError(f"Track #{t_idx} must be a dict.")
        raw_target = raw_track.get("target")
        if isinstance(raw_target, str):
            targets = [raw_target.strip()]
        elif isinstance(raw_target, (list, tuple)):
            targets = [str(x).strip() for x in raw_target if str(x).strip()]
        else:
            raise ValueError(f"Track #{t_idx} 'target' must be a str or list[str].")
        if not targets or any(not t for t in targets):
            raise ValueError(f"Track #{t_idx} 'target' must be non-empty.")

        raw_times = raw_track.get("times")
        if not isinstance(raw_times, (list, tuple)) or len(raw_times) < 2:
            raise ValueError(f"Track #{t_idx} 'times' must have at least 2 timestamps.")
        times = [float(v) for v in raw_times]
        if any(not math.isfinite(v) or v < 0.0 for v in times):
            raise ValueError(f"Track #{t_idx} 'times' must be finite and >= 0.")
        for k in range(len(times) - 1):
            if times[k + 1] < times[k]:
                raise ValueError(f"Track #{t_idx} 'times' must be monotonically non-decreasing.")

        interp = str(raw_track.get("interpolation", "LINEAR")).upper()
        if interp not in {"LINEAR", "STEP"}:
            raise ValueError(f"Track #{t_idx} unsupported interpolation {interp!r}.")

        raw_trans = raw_track.get("translations")
        translations: list[tuple[float, float, float]] | None = None
        if raw_trans is not None:
            if not isinstance(raw_trans, (list, tuple)) or len(raw_trans) != len(times):
                raise ValueError(f"Track #{t_idx} 'translations' length must match 'times'.")
            translations = [_normalize_vec3(v, f"track[{t_idx}].translations") for v in raw_trans]

        raw_angles = raw_track.get("angles_deg")
        raw_rots = raw_track.get("rotations")
        if raw_angles is not None and raw_rots is not None:
            raise ValueError(f"Track #{t_idx} cannot specify both 'angles_deg' and 'rotations'.")
        if translations is None and raw_angles is None and raw_rots is None:
            raise ValueError(
                f"Track #{t_idx} must specify 'translations', 'angles_deg', or 'rotations'."
            )

        pivot = (
            _normalize_vec3(raw_track["pivot"], f"track[{t_idx}].pivot")
            if raw_track.get("pivot") is not None
            else (0.0, 0.0, 0.0)
        )
        axis_unit: tuple[float, float, float] | None = None
        angles_deg: list[float] | None = None
        rotations: list[tuple[float, float, float, float]] | None = None

        if raw_angles is not None:
            if not isinstance(raw_angles, (list, tuple)) or len(raw_angles) != len(times):
                raise ValueError(f"Track #{t_idx} 'angles_deg' length must match 'times'.")
            angles_deg = [float(a) for a in raw_angles]
            if any(not math.isfinite(a) for a in angles_deg):
                raise ValueError(f"Track #{t_idx} 'angles_deg' must be finite.")
            raw_axis = raw_track.get("axis")
            if raw_axis is None:
                raise ValueError(f"Track #{t_idx} requires 'axis' when 'angles_deg' is specified.")
            ax, ay, az = _normalize_vec3(raw_axis, f"track[{t_idx}].axis")
            amag = math.sqrt(ax * ax + ay * ay + az * az)
            if amag <= 1e-12:
                raise ValueError(f"Track #{t_idx} 'axis' must be non-zero.")
            axis_unit = (ax / amag, ay / amag, az / amag)
            if interp == "LINEAR":
                times, angles_deg, translations = _subdivide_angle_track(
                    times, angles_deg, translations
                )
        elif raw_rots is not None:
            if not isinstance(raw_rots, (list, tuple)) or len(raw_rots) != len(times):
                raise ValueError(f"Track #{t_idx} 'rotations' length must match 'times'.")
            rotations = [_normalize_quat(q, f"track[{t_idx}].rotations") for q in raw_rots]

        max_time = max(max_time, times[-1])
        for target_label in targets:
            normalized_tracks.append(
                {
                    "target": target_label,
                    "times": times,
                    "translations": translations,
                    "pivot": pivot,
                    "axis": axis_unit,
                    "angles_deg": angles_deg,
                    "rotations": rotations,
                    "interpolation": interp,
                }
            )

    clip_duration = float(duration) if duration is not None else max_time
    if not math.isfinite(clip_duration) or clip_duration <= 0.0:
        raise ValueError(f"Animation duration must be positive, got {clip_duration}.")

    existing = extract_animations(shape)
    existing = [c for c in existing if c["name"] != clip_name]
    existing.append(
        {
            "name": clip_name,
            "duration": clip_duration,
            "tracks": normalized_tracks,
        }
    )
    shape._ai_cad_animations = existing
    return shape


def _normalize_color(color: str | tuple[float, ...] | list[float] | bd.Color) -> bd.Color:
    if isinstance(color, bd.Color):
        return color
    if isinstance(color, str):
        return bd.Color(color)
    if isinstance(color, (tuple, list)) and len(color) in (3, 4):
        vals = [float(v) for v in color]
        if max(vals[:3]) > 1.0:
            rgb = [v / 255.0 for v in vals[:3]]
            if len(vals) == 4:
                alpha = vals[3] / 255.0 if vals[3] > 1.0 else vals[3]
                vals = [*rgb, alpha]
            else:
                vals = rgb
        return bd.Color(*vals)
    raise ValueError(f"Unsupported color specification: {color!r}")


def tag_part(
    shape: bd.Shape,
    *,
    label: str,
    color: str | tuple[float, ...] | list[float] | bd.Color | None = None,
    material: str | tuple[str, float] | None = None,
    density_kg_m3: float | None = None,
) -> bd.Shape:
    """Attach label, optional color, and optional material metadata to a part or sub-assembly."""
    if shape is None:
        raise ValueError("Cannot tag None shape.")
    try:
        wrapped = shape.wrapped
    except AssertionError as exc:
        raise ValueError("Cannot tag an empty shape.") from exc
    if wrapped is None or wrapped.IsNull():
        raise ValueError("Cannot tag a null shape.")
    clean_label = str(label).strip()
    if not clean_label:
        raise ValueError("Part label must be a non-empty string.")
    shape.label = clean_label

    if color is not None:
        shape.color = _normalize_color(color)

    if material is not None:
        if isinstance(material, (tuple, list)) and len(material) == 2:
            mat_name = str(material[0]).strip()
            mat_density = float(material[1])
            if not mat_name:
                raise ValueError("Material name must be non-empty.")
            shape._ai_cad_material = {
                "name": mat_name,
                "density_kg_m3": mat_density,
                "family": None,
            }
        elif isinstance(material, str):
            raw_name = material.strip()
            if not raw_name:
                raise ValueError("Material name must be non-empty.")
            candidates = [raw_name]
            alias = _MATERIAL_ALIASES.get(raw_name.lower().replace(" ", "_").replace("-", "_"))
            if alias and alias not in candidates:
                candidates.append(alias)
            resolved_bd = False
            for cand in candidates:
                try:
                    shape.material = cand
                    resolved_bd = True
                    break
                except ValueError:
                    continue
            if not resolved_bd or density_kg_m3 is not None:
                info = extract_material_info(shape) or {}
                shape._ai_cad_material = {
                    "name": info.get("name") or raw_name,
                    "density_kg_m3": (
                        float(density_kg_m3)
                        if density_kg_m3 is not None
                        else info.get("density_kg_m3")
                    ),
                    "family": info.get("family"),
                }
        else:
            raise ValueError(f"Unsupported material specification: {material!r}")
    elif density_kg_m3 is not None:
        existing = extract_material_info(shape) or {"name": clean_label, "family": None}
        shape._ai_cad_material = {
            "name": existing["name"],
            "density_kg_m3": float(density_kg_m3),
            "family": existing.get("family"),
        }

    return shape


def ensure_assembly(
    shape: bd.Shape,
    *,
    expected_solids: int | None = None,
) -> bd.Compound:
    """Validate a non-empty valid assembly (Compound) with positive-volume solids."""
    if shape is None:
        raise ValueError("Shape is None; expected an assembly Compound.")
    try:
        wrapped = shape.wrapped
    except AssertionError as exc:
        raise ValueError("Shape is empty; expected an assembly Compound.") from exc
    if wrapped is None or wrapped.IsNull():
        raise ValueError("Shape is null; expected an assembly Compound.")
    solids = list(shape.solids())
    if not solids:
        raise ValueError("Assembly must contain at least 1 Solid.")
    if expected_solids is not None and len(solids) != int(expected_solids):
        raise ValueError(
            f"Expected assembly with {expected_solids} Solid(s), got {len(solids)}."
        )
    for idx, solid in enumerate(solids, start=1):
        if solid.volume <= 0:
            raise ValueError(
                f"Assembly solid #{idx} must have positive volume, got {solid.volume}."
            )
    if isinstance(shape, bd.Compound):
        return shape
    return bd.Compound(children=[shape], label=shape.label or "assembly")


def check_interference(
    shape: bd.Shape,
    *,
    allowed_overlap_mm3: float = 1e-3,
    allowed_pairs: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Run deterministic OCCT pairwise solid interference checking on an assembly."""
    from cad_runtime.inspect_dfm import check_assembly_interference

    return check_assembly_interference(
        shape,
        overlap_tol_mm3=allowed_overlap_mm3,
        allowed_pairs=allowed_pairs,
    )


def make_assembly(
    parts: list[bd.Shape],
    *,
    label: str = "assembly",
    check_interference: bool = False,
    allowed_overlap_mm3: float = 1e-3,
    allowed_pairs: list[tuple[str, str]] | None = None,
) -> bd.Compound:
    """Build a labeled Compound assembly from parts/sub-assemblies, optionally checking overlap."""
    part_list = list(parts)
    if not part_list:
        raise ValueError("make_assembly() requires at least one part.")
    for idx, part in enumerate(part_list, start=1):
        if part is None:
            raise ValueError(f"make_assembly() part #{idx} is None.")
        solids = list(part.solids())
        if not solids:
            raise ValueError(
                f"make_assembly() part #{idx} ({getattr(part, 'label', '') or 'unnamed'}) "
                "contains no solids."
            )
    asm = bd.Compound(children=part_list, label=str(label).strip() or "assembly")
    if check_interference:
        from cad_runtime.inspect_dfm import check_assembly_interference

        report = check_assembly_interference(
            asm,
            overlap_tol_mm3=allowed_overlap_mm3,
            allowed_pairs=allowed_pairs,
        )
        if not report["passed"]:
            overlaps = report.get("overlaps") or []
            summary = "; ".join(
                f"{ov['pair'][0]} <-> {ov['pair'][1]} ({ov['volume_mm3']:.4f} mm3)"
                for ov in overlaps[:6]
            )
            raise FeatureOperationError(
                operation="assembly_interference",
                label=asm.label or "assembly",
                value=float(report.get("total_overlap_volume_mm3", 0.0)),
                edge_count=len(overlaps),
                edge_summaries=[],
                message=(
                    f"Assembly '{asm.label}' has {len(overlaps)} interfering pair(s): {summary}"
                ),
            )
    return asm


class FeatureOperationError(RuntimeError):
    """Structured error raised when a deterministic feature operation fails."""

    def __init__(
        self,
        *,
        operation: str,
        label: str,
        value: float,
        edge_count: int,
        edge_summaries: list[dict[str, Any]],
        message: str,
    ) -> None:
        super().__init__(message)
        self.operation = operation
        self.label = label
        self.value = value
        self.edge_count = edge_count
        self.edge_summaries = edge_summaries
        self.message = message

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation": self.operation,
            "label": self.label,
            "value": self.value,
            "edge_count": self.edge_count,
            "edge_summaries": self.edge_summaries,
            "message": self.message,
        }


@dataclass(frozen=True)
class EdgeSummary:
    center: tuple[float, float, float]
    length: float
    geom_type: str


def _summarize_edges(edges: list[bd.Edge], limit: int = 8) -> list[dict[str, Any]]:
    summaries: list[dict[str, Any]] = []
    for edge in edges[:limit]:
        try:
            c = edge.center()
            center = (round(float(c.X), 3), round(float(c.Y), 3), round(float(c.Z), 3))
        except Exception:
            center = (0.0, 0.0, 0.0)
        try:
            length = round(float(edge.length), 3)
        except Exception:
            length = 0.0
        try:
            geom_type = edge.geom_type.name
        except Exception:
            geom_type = "UNKNOWN"
        summaries.append({"center": list(center), "length": length, "geom_type": geom_type})
    return summaries


def ensure_single_solid(shape: bd.Shape) -> bd.Solid:
    """Validate that a shape contains exactly one valid positive-volume Solid."""
    if shape is None:
        raise ValueError("Shape is None; expected a single Solid.")
    try:
        wrapped = shape.wrapped
    except AssertionError as exc:
        raise ValueError("Shape is empty; expected a single Solid.") from exc
    if wrapped is None or wrapped.IsNull():
        raise ValueError("Shape is null; expected a single Solid.")
    solids = list(shape.solids())
    if len(solids) != 1:
        raise ValueError(f"Expected exactly 1 Solid, got {len(solids)}.")
    solid = solids[0]
    if solid.volume <= 0:
        raise ValueError(f"Solid must have positive volume, got {solid.volume}.")
    return solid


def faces_by_normal(
    shape: bd.Shape,
    direction: tuple[float, float, float],
    tol_deg: float = 2.0,
) -> list[bd.Face]:
    """Select planar faces whose outward normal aligns with `direction` within `tol_deg`."""
    target = bd.Vector(direction)
    if target.length <= 1e-9:
        raise ValueError("direction must be non-zero.")
    target = target.normalized()
    matched: list[bd.Face] = []
    for face in shape.faces():
        if face.geom_type != bd.GeomType.PLANE:
            continue
        normal = face.normal_at().normalized()
        dot = max(-1.0, min(1.0, float(normal.dot(target))))
        angle_deg = math.degrees(math.acos(dot))
        if angle_deg <= tol_deg:
            matched.append(face)
    return matched


def extreme_face(shape: bd.Shape, axis: str, highest: bool = True) -> bd.Face:
    """Select the outermost planar face along X/Y/Z whose outward normal matches that side."""
    axis_key = axis.upper()
    if axis_key not in _AXIS_VECTOR:
        raise ValueError(f"axis must be 'X', 'Y', or 'Z', got {axis!r}.")
    vx, vy, vz = _AXIS_VECTOR[axis_key]
    sign = 1.0 if highest else -1.0
    direction = (vx * sign, vy * sign, vz * sign)
    candidates = faces_by_normal(shape, direction, tol_deg=2.0)
    if not candidates:
        candidates = [f for f in shape.faces() if f.geom_type == bd.GeomType.PLANE]
    if not candidates:
        raise ValueError(f"No planar faces found when selecting extreme_face({axis_key!r}).")

    def coord(face: bd.Face) -> float:
        c = face.center()
        return float(getattr(c, axis_key))

    return max(candidates, key=coord) if highest else min(candidates, key=coord)


def edges_parallel_to(
    shape: bd.Shape,
    axis: str,
    *,
    x: float | None = None,
    y: float | None = None,
    z: float | None = None,
    abs_x: float | None = None,
    abs_y: float | None = None,
    abs_z: float | None = None,
    tol: float = 1e-3,
) -> list[bd.Edge]:
    """Select linear edges parallel to X/Y/Z matching optional center coordinate predicates."""
    axis_key = axis.upper()
    if axis_key not in _AXIS_MAP:
        raise ValueError(f"axis must be 'X', 'Y', or 'Z', got {axis!r}.")
    selected: list[bd.Edge] = []
    for edge in shape.edges().filter_by(_AXIS_MAP[axis_key]):
        c = edge.center()
        if x is not None and abs(float(c.X) - x) > tol:
            continue
        if y is not None and abs(float(c.Y) - y) > tol:
            continue
        if z is not None and abs(float(c.Z) - z) > tol:
            continue
        if abs_x is not None and abs(abs(float(c.X)) - abs_x) > tol:
            continue
        if abs_y is not None and abs(abs(float(c.Y)) - abs_y) > tol:
            continue
        if abs_z is not None and abs(abs(float(c.Z)) - abs_z) > tol:
            continue
        selected.append(edge)
    return selected


def make_through_hole_tool(
    center: tuple[float, float, float],
    axis_dir: tuple[float, float, float],
    diameter: float,
    length: float,
    overcut: float = OVER_CUT_MM,
) -> bd.Solid:
    """Create a centered cylindrical cut tool extended by `overcut` on both ends."""
    if diameter <= 0:
        raise ValueError(f"Hole diameter must be > 0, got {diameter}.")
    if length <= 0:
        raise ValueError(f"Hole cut length must be > 0, got {length}.")
    if overcut < 0:
        raise ValueError(f"overcut must be >= 0, got {overcut}.")
    axis_vec = bd.Vector(axis_dir)
    if axis_vec.length <= 1e-9:
        raise ValueError("axis_dir must be non-zero.")
    plane = bd.Plane(origin=center, z_dir=tuple(axis_vec.normalized()))
    cyl = plane * bd.Cylinder(
        diameter / 2.0,
        length + 2.0 * overcut,
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.CENTER),
    )
    return ensure_single_solid(cyl)


def make_counterbore_tools(
    surface_point: tuple[float, float, float],
    inward_dir: tuple[float, float, float],
    through_dia: float,
    total_thickness: float,
    cbore_dia: float,
    cbore_depth: float,
    overcut: float = OVER_CUT_MM,
) -> list[bd.Solid]:
    """Create [through_tool, counterbore_tool] starting from an entry face point.

    `surface_point` lies on the entry face; `inward_dir` points into the material.
    Open faces receive `overcut` extension while the counterbore floor stays exact.
    """
    if through_dia <= 0 or cbore_dia <= through_dia:
        raise ValueError(
            f"Invalid counterbore diameters: through_dia={through_dia}, cbore_dia={cbore_dia}."
        )
    if total_thickness <= 0 or cbore_depth <= 0 or cbore_depth >= total_thickness:
        raise ValueError(
            f"Invalid counterbore depths: cbore_depth={cbore_depth}, thickness={total_thickness}."
        )
    if overcut < 0:
        raise ValueError(f"overcut must be >= 0, got {overcut}.")

    inward = bd.Vector(inward_dir)
    if inward.length <= 1e-9:
        raise ValueError("inward_dir must be non-zero.")
    inward = inward.normalized()
    origin = bd.Vector(surface_point)

    through_center = origin + inward * (total_thickness / 2.0)
    through_tool = make_through_hole_tool(
        center=(float(through_center.X), float(through_center.Y), float(through_center.Z)),
        axis_dir=(float(inward.X), float(inward.Y), float(inward.Z)),
        diameter=through_dia,
        length=total_thickness,
        overcut=overcut,
    )

    cbore_center = origin + inward * ((cbore_depth - overcut) / 2.0)
    cbore_plane = bd.Plane(
        origin=(float(cbore_center.X), float(cbore_center.Y), float(cbore_center.Z)),
        z_dir=(float(inward.X), float(inward.Y), float(inward.Z)),
    )
    cbore_cyl = cbore_plane * bd.Cylinder(
        cbore_dia / 2.0,
        cbore_depth + overcut,
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.CENTER),
    )
    return [through_tool, ensure_single_solid(cbore_cyl)]


def bolt_circle_points(
    radius: float,
    count: int,
    start_angle_deg: float = 0.0,
    center: tuple[float, float] = (0.0, 0.0),
) -> list[tuple[float, float]]:
    """Generate 2D points equally spaced on a bolt circle."""
    if radius <= 0:
        raise ValueError(f"Bolt circle radius must be > 0, got {radius}.")
    if count < 1:
        raise ValueError(f"Bolt count must be >= 1, got {count}.")
    cx, cy = center
    pts: list[tuple[float, float]] = []
    for idx in range(count):
        angle = math.radians(start_angle_deg + idx * (360.0 / count))
        pts.append((cx + radius * math.cos(angle), cy + radius * math.sin(angle)))
    return pts


def rect_pattern_points(
    dx: float,
    dy: float,
    center: tuple[float, float] = (0.0, 0.0),
) -> list[tuple[float, float]]:
    """Generate 4 symmetric rectangular pattern points with pitch `(dx, dy)`."""
    if dx <= 0 or dy <= 0:
        raise ValueError(f"Pattern pitches dx, dy must be > 0, got ({dx}, {dy}).")
    cx, cy = center
    hx, hy = dx / 2.0, dy / 2.0
    return [
        (cx + sx * hx, cy + sy * hy)
        for sx in (-1.0, 1.0)
        for sy in (-1.0, 1.0)
    ]


def _validate_target_edges(
    solid: bd.Solid,
    edges: list[bd.Edge],
    operation: str,
    label: str,
    value: float,
) -> list[bd.Edge]:
    edge_list = list(edges)
    if not edge_list:
        raise FeatureOperationError(
            operation=operation,
            label=label,
            value=value,
            edge_count=0,
            edge_summaries=[],
            message=f"{operation}({label or 'unnamed'}) received 0 edges.",
        )
    owned_edges = set(solid.edges())
    foreign = [e for e in edge_list if e not in owned_edges]
    if foreign:
        summaries = _summarize_edges(foreign)
        raise FeatureOperationError(
            operation=operation,
            label=label,
            value=value,
            edge_count=len(edge_list),
            edge_summaries=summaries,
            message=(
                f"{operation}({label or 'unnamed'}) received {len(foreign)} edge(s) "
                "that do not belong to the target solid."
            ),
        )
    return edge_list


def safe_fillet(
    solid: bd.Shape,
    edges: list[bd.Edge],
    radius: float,
    label: str = "",
) -> bd.Solid:
    """Apply a fillet with strict validation; never silently drops a failing fillet."""
    if radius <= 0:
        raise FeatureOperationError(
            operation="fillet",
            label=label,
            value=radius,
            edge_count=len(edges),
            edge_summaries=_summarize_edges(list(edges)),
            message=f"Fillet radius must be > 0, got {radius}.",
        )
    solid_obj = ensure_single_solid(solid)
    edge_list = _validate_target_edges(solid_obj, list(edges), "fillet", label, radius)
    summaries = _summarize_edges(edge_list)
    try:
        result = solid_obj.fillet(radius, edge_list)
        filleted = ensure_single_solid(result)
        if not filleted.is_valid:
            raise ValueError("Filleted solid failed BRep validity check.")
        copy_shape_metadata(solid_obj, filleted)
        return filleted
    except FeatureOperationError:
        raise
    except Exception as exc:
        raise FeatureOperationError(
            operation="fillet",
            label=label,
            value=radius,
            edge_count=len(edge_list),
            edge_summaries=summaries,
            message=(
                f"Fillet failed for {label or 'unnamed'} (radius={radius}mm, "
                f"edges={len(edge_list)}): {exc}"
            ),
        ) from exc


def safe_chamfer(
    solid: bd.Shape,
    edges: list[bd.Edge],
    length: float,
    label: str = "",
) -> bd.Solid:
    """Apply a 45-degree chamfer with strict validation; never silently drops a failing chamfer."""
    if length <= 0:
        raise FeatureOperationError(
            operation="chamfer",
            label=label,
            value=length,
            edge_count=len(edges),
            edge_summaries=_summarize_edges(list(edges)),
            message=f"Chamfer length must be > 0, got {length}.",
        )
    solid_obj = ensure_single_solid(solid)
    edge_list = _validate_target_edges(solid_obj, list(edges), "chamfer", label, length)
    summaries = _summarize_edges(edge_list)
    try:
        result = solid_obj.chamfer(length, None, edge_list)
        chamfered = ensure_single_solid(result)
        if not chamfered.is_valid:
            raise ValueError("Chamfered solid failed BRep validity check.")
        copy_shape_metadata(solid_obj, chamfered)
        return chamfered
    except FeatureOperationError:
        raise
    except Exception as exc:
        raise FeatureOperationError(
            operation="chamfer",
            label=label,
            value=length,
            edge_count=len(edge_list),
            edge_summaries=summaries,
            message=(
                f"Chamfer failed for {label or 'unnamed'} (length={length}mm, "
                f"edges={len(edge_list)}): {exc}"
            ),
        ) from exc


# ---------------------------------------------------------------------------
# Read-only 2D vector sketch injection & exact OCCT Wire / Face constructors
# ---------------------------------------------------------------------------

_ACTIVE_SKETCH_DATA: dict[str, Any] | None = None


def set_active_sketch_data(sketch_data: dict[str, Any] | None) -> None:
    """Bind parsed 2D vector sketch data in memory before script execution (runner-only)."""
    global _ACTIVE_SKETCH_DATA
    _ACTIVE_SKETCH_DATA = sketch_data


def _get_active_sketch() -> dict[str, Any]:
    if _ACTIVE_SKETCH_DATA is None:
        raise RuntimeError(
            "No 2D sketch data is loaded in this build. Pass `sketch_id` to `build_cad_model` "
            "(or `--sketch` in CLI) after calling `parse_2d_sketch`."
        )
    return _ACTIVE_SKETCH_DATA


def _find_sketch_profile(profile_id: str) -> dict[str, Any]:
    sketch = _get_active_sketch()
    for prof in sketch.get("profiles") or []:
        if prof.get("id") == profile_id:
            return prof
    available = [p.get("id") for p in (sketch.get("profiles") or [])]
    raise KeyError(
        f"2D sketch profile {profile_id!r} not found. Available profiles: {available}"
    )


def sketch_profile_ids() -> list[str]:
    """Return all available closed profile IDs in the active 2D vector sketch."""
    sketch = _get_active_sketch()
    return [str(p["id"]) for p in (sketch.get("profiles") or [])]


def sketch_profile_info(profile_id: str) -> dict[str, Any]:
    """Return geometric metadata (bbox, area, role, hole_ids, feature) for a sketch profile."""
    prof = _find_sketch_profile(profile_id)
    return {
        "id": prof["id"],
        "role": prof.get("role"),
        "depth": prof.get("depth"),
        "parent_id": prof.get("parent_id"),
        "child_ids": list(prof.get("child_ids") or []),
        "hole_ids": list(prof.get("hole_ids") or []),
        "area_mm2": prof.get("area_mm2"),
        "perimeter_mm": prof.get("perimeter_mm"),
        "bbox": {k: list(v) for k, v in (prof.get("bbox") or {}).items()},
        "layers": list(prof.get("layers") or []),
        "segment_count": prof.get("segment_count"),
        "feature": dict(prof.get("feature") or {}),
    }


def _resolve_sketch_plane(plane: str | bd.Plane, offset: float) -> bd.Plane:
    if isinstance(plane, bd.Plane):
        base = plane
    else:
        key = str(plane).strip().upper()
        plane_map = {
            "XY": bd.Plane.XY,
            "XZ": bd.Plane.XZ,
            "YZ": bd.Plane.YZ,
            "YX": bd.Plane.XY.reverse(),
            "ZX": bd.Plane.XZ.reverse(),
            "ZY": bd.Plane.YZ.reverse(),
        }
        if key not in plane_map:
            raise ValueError(
                f"Unsupported sketch plane {plane!r}; use 'XY', 'XZ', 'YZ', or a build123d.Plane."
            )
        base = plane_map[key]
    return base.offset(float(offset)) if abs(float(offset)) > 1e-9 else base


def _transform_2d(
    pt: list[float] | tuple[float, float],
    *,
    origin: tuple[float, float],
    scale: float,
    center: tuple[float, float],
) -> tuple[float, float]:
    return (
        (float(pt[0]) - origin[0]) * scale + center[0],
        (float(pt[1]) - origin[1]) * scale + center[1],
    )


def _segment_to_occt_edge_xy(
    seg: dict[str, Any],
    *,
    origin: tuple[float, float],
    scale: float,
    center: tuple[float, float],
) -> bd.Edge:
    stype = seg["type"]
    if stype == "line":
        p1 = _transform_2d(seg["start"], origin=origin, scale=scale, center=center)
        p2 = _transform_2d(seg["end"], origin=origin, scale=scale, center=center)
        return bd.Edge.make_line((p1[0], p1[1], 0.0), (p2[0], p2[1], 0.0))

    if stype == "arc":
        p1 = _transform_2d(seg["start"], origin=origin, scale=scale, center=center)
        pm = _transform_2d(seg["mid"], origin=origin, scale=scale, center=center)
        p2 = _transform_2d(seg["end"], origin=origin, scale=scale, center=center)
        return bd.Edge.make_three_point_arc(
            (p1[0], p1[1], 0.0),
            (pm[0], pm[1], 0.0),
            (p2[0], p2[1], 0.0),
        )

    if stype == "circle":
        c = _transform_2d(seg["center"], origin=origin, scale=scale, center=center)
        r = abs(float(seg["radius"]) * scale)
        return bd.Edge.make_circle(radius=r, plane=bd.Plane.XY.shift_origin((c[0], c[1], 0.0)))

    if stype == "ellipse":
        c = _transform_2d(seg["center"], origin=origin, scale=scale, center=center)
        rx = abs(float(seg["major_radius"]) * scale)
        ry = abs(float(seg["minor_radius"]) * scale)
        rot = float(seg.get("rotation_deg", 0.0))
        e_plane = bd.Plane.XY.shift_origin((c[0], c[1], 0.0)).rotated((0.0, 0.0, rot))
        return bd.Edge.make_ellipse(x_radius=rx, y_radius=ry, plane=e_plane)

    if stype == "elliptical_arc":
        c = _transform_2d(seg["center"], origin=origin, scale=scale, center=center)
        rx = abs(float(seg["major_radius"]) * scale)
        ry = abs(float(seg["minor_radius"]) * scale)
        rot = float(seg.get("rotation_deg", 0.0))
        a0 = float(seg["start_angle_deg"])
        a1 = float(seg["end_angle_deg"])
        ccw = bool(seg.get("ccw", True))
        e_plane = bd.Plane.XY.shift_origin((c[0], c[1], 0.0)).rotated((0.0, 0.0, rot))
        direction = (
            bd.AngularDirection.COUNTER_CLOCKWISE
            if ccw
            else bd.AngularDirection.CLOCKWISE
        )
        return bd.Edge.make_ellipse(
            x_radius=rx,
            y_radius=ry,
            plane=e_plane,
            start_angle=a0,
            end_angle=a1,
            angular_direction=direction,
        )

    if stype == "bezier":
        pts = [
            (*_transform_2d(p, origin=origin, scale=scale, center=center), 0.0)
            for p in seg["control_points"]
        ]
        return bd.Edge.make_bezier(*pts)

    if stype == "spline":
        raw_pts = seg.get("points") or seg.get("control_points") or []
        pts = [
            (*_transform_2d(p, origin=origin, scale=scale, center=center), 0.0)
            for p in raw_pts
        ]
        closed = bool(seg.get("closed", False))
        if closed and len(pts) >= 2:
            if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-6:
                pts = pts[:-1]
        return bd.Edge.make_spline(pts, periodic=closed)

    raise ValueError(f"Unsupported 2D sketch segment type: {stype!r}")


def _build_wire_xy(
    profile_id: str,
    *,
    origin: tuple[float, float],
    scale: float,
    center: tuple[float, float],
) -> bd.Wire:
    prof = _find_sketch_profile(profile_id)
    segs = prof.get("segments") or []
    if not segs:
        raise ValueError(f"Profile {profile_id!r} contains no curve segments.")
    edges = [
        _segment_to_occt_edge_xy(seg, origin=origin, scale=scale, center=center)
        for seg in segs
    ]
    if len(edges) == 1:
        wire = bd.Wire(edges)
    else:
        combined = bd.Wire.combine(edges, tol=1e-2)
        if len(combined) == 1:
            wire = combined[0]
        else:
            wire = bd.Wire(edges)
    if not wire.is_closed:
        raise ValueError(
            f"Constructed OCCT wire for sketch profile {profile_id!r} is not closed."
        )
    return wire


def sketch_wire(
    profile_id: str,
    *,
    plane: str | bd.Plane = "XY",
    offset: float = 0.0,
    scale: float = 1.0,
    center: tuple[float, float] = (0.0, 0.0),
    origin: tuple[float, float] | None = None,
) -> bd.Wire:
    """Build an exact OCCT closed Wire from an injected 2D vector sketch profile."""
    if scale <= 0:
        raise ValueError(f"scale must be > 0, got {scale}")
    orig = (float(origin[0]), float(origin[1])) if origin is not None else (0.0, 0.0)
    ctr = (float(center[0]), float(center[1]))
    wire_xy = _build_wire_xy(profile_id, origin=orig, scale=float(scale), center=ctr)
    target_plane = _resolve_sketch_plane(plane, offset)
    return wire_xy.moved(target_plane.location)


def sketch_face(
    profile_id: str,
    *,
    holes: list[str] | None = None,
    auto_holes: bool = True,
    plane: str | bd.Plane = "XY",
    offset: float = 0.0,
    scale: float = 1.0,
    center: tuple[float, float] = (0.0, 0.0),
    origin: tuple[float, float] | None = None,
) -> bd.Face:
    """Build an exact planar OCCT Face (with optional inner holes) from a 2D sketch profile."""
    if scale <= 0:
        raise ValueError(f"scale must be > 0, got {scale}")
    orig = (float(origin[0]), float(origin[1])) if origin is not None else (0.0, 0.0)
    ctr = (float(center[0]), float(center[1]))
    prof = _find_sketch_profile(profile_id)
    outer_xy = _build_wire_xy(profile_id, origin=orig, scale=float(scale), center=ctr)

    hole_ids = list(holes) if holes is not None else (
        list(prof.get("hole_ids") or []) if auto_holes else []
    )
    inner_xy = [
        _build_wire_xy(hid, origin=orig, scale=float(scale), center=ctr)
        for hid in hole_ids
    ]
    face_xy = bd.Face(outer_xy, inner_xy) if inner_xy else bd.Face(outer_xy)
    if face_xy.normal_at().Z < 0:
        face_xy = -face_xy
    target_plane = _resolve_sketch_plane(plane, offset)
    face = face_xy.moved(target_plane.location)
    if not face.is_valid:
        raise ValueError(
            f"Constructed OCCT face for sketch profile {profile_id!r} (holes={hole_ids}) "
            "failed BRep validity check."
        )
    return face
