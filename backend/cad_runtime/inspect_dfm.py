"""Deterministic OCCT geometry inspection, DesignSpec alignment, and B-Rep DFM checks."""

from __future__ import annotations

import fnmatch
import math
from dataclasses import dataclass
from typing import Any

import build123d as bd
import numpy as np
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Curve2d, BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.collections import (
    IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher,
    IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher,
)
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.IntCurvesFace import IntCurvesFace_Intersector
from OCP.ShapeAnalysis import ShapeAnalysis_Shell
from OCP.TopAbs import (
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_IN,
    TopAbs_ON,
    TopAbs_REVERSED,
    TopAbs_SOLID,
    TopAbs_VERTEX,
)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS

from cad_runtime.helpers import extract_material_info

SUPPORTED_PROCESSES: tuple[str, ...] = ("general", "cnc", "fdm", "sheet_metal", "assembly")

_PROCESS_DEFAULTS: dict[str, dict[str, Any]] = {
    "general": {
        "min_wall_mm": 0.8,
        "allowed_overlap_mm3": 1e-3,
    },
    "cnc": {
        "min_wall_mm": 1.0,
        "min_internal_radius_mm": 1.5,
        "max_pocket_depth_ratio": 4.0,
        "min_hole_diameter_mm": 1.5,
        "max_hole_depth_ratio": 6.0,
        "allowed_overlap_mm3": 1e-3,
    },
    "fdm": {
        "min_wall_mm": 1.2,
        "max_overhang_deg": 45.0,
        "build_axis": [0.0, 0.0, 1.0],
        "min_overhang_area_mm2": 4.0,
        "severe_overhang_area_mm2": 10.0,
        "allowed_overlap_mm3": 1e-3,
    },
    "sheet_metal": {
        "min_wall_mm": 0.5,
        "max_wall_mm": 6.0,
        "thickness_tolerance_ratio": 0.15,
        "min_bend_radius_ratio": 1.0,
        "min_hole_to_bend_ratio": 2.0,
        "allowed_overlap_mm3": 1e-3,
    },
    "assembly": {
        "allowed_overlap_mm3": 1e-3,
        "allowed_pairs": [],
    },
}


def _round_vec(vec: Any, ndigits: int = 4) -> list[float]:
    if isinstance(vec, (list, tuple, np.ndarray)):
        return [round(float(vec[i]), ndigits) for i in range(3)]
    return [
        round(float(vec.X), ndigits),
        round(float(vec.Y), ndigits),
        round(float(vec.Z), ndigits),
    ]


def _check_watertight(shape: bd.Shape, solid_count: int) -> bool:
    if solid_count < 1:
        return False
    shells = list(shape.shells())
    if not shells:
        return False
    if not all(bool(sh.wrapped.Closed()) for sh in shells):
        return False
    analyzer = ShapeAnalysis_Shell()
    analyzer.LoadShells(shape.wrapped)
    analyzer.CheckOrientedShells(shape.wrapped, True)
    return not bool(analyzer.HasFreeEdges())


def _extract_cylindrical_holes(shape: bd.Shape) -> list[dict[str, Any]]:
    holes: list[dict[str, Any]] = []
    for face in shape.faces():
        if face.geom_type != bd.GeomType.CYLINDER:
            continue
        axis = face.axis_of_rotation
        if axis is None:
            continue
        umin, umax, _, _ = BRepTools.UVBounds_s(face.wrapped)
        arc_deg = math.degrees(abs(float(umax) - float(umin)))
        if arc_deg < 179.0:
            # Exclude 90-degree concave fillets and short cylindrical blends.
            continue
        pt = face.position_at(0.5, 0.5)
        normal = face.normal_at(0.5, 0.5)
        radial = pt - axis.position
        radial = radial - axis.direction * radial.dot(axis.direction)
        if radial.dot(normal) >= 0:
            # Convex external boss/fillet rather than internal bore/hole.
            continue
        radius = float(face.radius)
        holes.append(
            {
                "diameter_mm": round(2.0 * radius, 4),
                "radius_mm": round(radius, 4),
                "axis_origin": _round_vec(axis.position),
                "axis_dir": _round_vec(axis.direction.normalized()),
                "area_mm2": round(float(face.area), 4),
            }
        )
    holes.sort(key=lambda h: (h["diameter_mm"], h["axis_origin"]))
    return holes


def _extract_major_planes(shape: bd.Shape, limit: int = 12) -> list[dict[str, Any]]:
    planes: list[dict[str, Any]] = []
    for face in shape.faces():
        if face.geom_type != bd.GeomType.PLANE:
            continue
        planes.append(
            {
                "normal": _round_vec(face.normal_at().normalized()),
                "center": _round_vec(face.center()),
                "area_mm2": round(float(face.area), 4),
            }
        )
    planes.sort(key=lambda p: p["area_mm2"], reverse=True)
    return planes[:limit]


def _color_to_rgba(color: Any) -> list[float] | None:
    if color is None:
        return None
    try:
        tup = tuple(color)
        if len(tup) == 4:
            return [round(float(c), 4) for c in tup]
        if len(tup) == 3:
            return [round(float(c), 4) for c in tup] + [1.0]
    except Exception:
        pass
    try:
        w = color.wrapped
        rgb = w.GetRGB()
        return [
            round(float(rgb.Red()), 4),
            round(float(rgb.Green()), 4),
            round(float(rgb.Blue()), 4),
            round(float(w.Alpha()), 4),
        ]
    except Exception:
        return None


@dataclass
class _SolidOccurrence:
    path: str
    label: str
    solid_wrapped: Any
    volume_mm3: float
    bbox: dict[str, list[float]]
    color_rgba: list[float] | None
    material: dict[str, Any] | None
    mass_g: float | None
    obb_center: np.ndarray
    obb_axes: np.ndarray
    obb_half: np.ndarray


def _solid_volume(shape_wrapped: Any) -> float:
    total = 0.0
    exp = TopExp_Explorer(shape_wrapped, TopAbs_SOLID)
    while exp.More():
        props = GProp_GProps()
        BRepGProp.VolumeProperties_s(exp.Current(), props)
        total += abs(float(props.Mass()))
        exp.Next()
    return total


def _solid_bbox_and_obb(
    solid_wrapped: Any,
) -> tuple[dict[str, list[float]], np.ndarray, np.ndarray, np.ndarray]:
    world_box = Bnd_Box()
    BRepBndLib.AddOptimal_s(solid_wrapped, world_box, False, False)
    if world_box.IsVoid():
        zeros = [0.0, 0.0, 0.0]
        return (
            {"min": zeros, "max": zeros, "size": zeros},
            np.zeros(3, dtype=float),
            np.eye(3, dtype=float),
            np.zeros(3, dtype=float),
        )
    wlo, whi = world_box.CornerMin(), world_box.CornerMax()
    wmin = [float(wlo.X()), float(wlo.Y()), float(wlo.Z())]
    wmax = [float(whi.X()), float(whi.Y()), float(whi.Z())]
    wsize = [wmax[i] - wmin[i] for i in range(3)]
    bbox = {
        "min": [round(v, 6) for v in wmin],
        "max": [round(v, 6) for v in wmax],
        "size": [round(v, 6) for v in wsize],
    }

    loc = solid_wrapped.Location()
    if loc.IsIdentity():
        lo_arr = np.asarray(wmin, dtype=float)
        hi_arr = np.asarray(wmax, dtype=float)
        return bbox, 0.5 * (lo_arr + hi_arr), np.eye(3, dtype=float), 0.5 * (hi_arr - lo_arr) + 1e-6

    local_shape = solid_wrapped.Located(TopLoc_Location())
    local_box = Bnd_Box()
    BRepBndLib.AddOptimal_s(local_shape, local_box, False, False)
    if local_box.IsVoid():
        lo_arr = np.asarray(wmin, dtype=float)
        hi_arr = np.asarray(wmax, dtype=float)
        return bbox, 0.5 * (lo_arr + hi_arr), np.eye(3, dtype=float), 0.5 * (hi_arr - lo_arr) + 1e-6

    llo, lhi = local_box.CornerMin(), local_box.CornerMax()
    lo_arr = np.array([float(llo.X()), float(llo.Y()), float(llo.Z())], dtype=float)
    hi_arr = np.array([float(lhi.X()), float(lhi.Y()), float(lhi.Z())], dtype=float)
    local_center = 0.5 * (lo_arr + hi_arr)
    local_half = 0.5 * (hi_arr - lo_arr)

    trsf = loc.Transformation()
    rot = np.array(
        [[float(trsf.Value(r + 1, c + 1)) for c in range(3)] for r in range(3)],
        dtype=float,
    )
    trans = np.array([float(trsf.Value(r + 1, 4)) for r in range(3)], dtype=float)
    col_norms = np.linalg.norm(rot, axis=0)
    axes = rot / np.where(col_norms > 1e-12, col_norms, 1.0)
    world_center = trans + rot @ local_center
    world_half = local_half * col_norms + 1e-6
    return bbox, world_center, axes, world_half


def _extract_solid_occurrences(shape: bd.Shape) -> list[_SolidOccurrence]:
    """Walk a build123d Shape/Compound tree and extract world-placed leaf solids with metadata."""
    occurrences: list[_SolidOccurrence] = []
    used_paths: dict[str, int] = {}
    unnamed_counter = 0

    def _dedup_path(candidate: str) -> str:
        count = used_paths.get(candidate, 0) + 1
        used_paths[candidate] = count
        return candidate if count == 1 else f"{candidate}#{count}"

    def _walk(
        node: bd.Shape,
        parent_world: bd.Location,
        prefix: tuple[str, ...],
        inherited_color: list[float] | None,
        inherited_material: dict[str, Any] | None,
    ) -> None:
        nonlocal unnamed_counter
        try:
            wrapped = node.wrapped
        except AssertionError:
            return
        if wrapped is None or wrapped.IsNull():
            return

        node_loc = getattr(node, "location", None) or bd.Location()
        world = parent_world * node_loc
        node_label = str(getattr(node, "label", "") or "").strip()
        node_color = _color_to_rgba(getattr(node, "color", None)) or inherited_color
        node_material = extract_material_info(node) or inherited_material

        children = list(getattr(node, "children", ()) or ())
        if children:
            next_prefix = (*prefix, node_label) if node_label else prefix
            for child in children:
                _walk(child, world, next_prefix, node_color, node_material)
            return

        placed_wrapped = (
            wrapped.Located(world.wrapped) if not world.wrapped.IsIdentity() else wrapped
        )
        leaf_solids: list[Any] = []
        exp = TopExp_Explorer(placed_wrapped, TopAbs_SOLID)
        while exp.More():
            leaf_solids.append(TopoDS.Solid(exp.Current()))
            exp.Next()

        for s_idx, solid_wrapped in enumerate(leaf_solids, start=1):
            if node_label:
                base_label = node_label if len(leaf_solids) == 1 else f"{node_label}_{s_idx}"
            else:
                unnamed_counter += 1
                base_label = f"solid_{unnamed_counter}"
            raw_path = "/".join((*prefix, base_label)) if prefix else base_label
            path = _dedup_path(raw_path)
            vol = _solid_volume(solid_wrapped)
            bbox, obb_c, obb_axes, obb_half = _solid_bbox_and_obb(solid_wrapped)
            density = (node_material or {}).get("density_kg_m3")
            mass_g = (
                round(vol * float(density) * 1e-6, 4)
                if isinstance(density, (int, float)) and density > 0
                else None
            )
            occurrences.append(
                _SolidOccurrence(
                    path=path,
                    label=base_label,
                    solid_wrapped=solid_wrapped,
                    volume_mm3=round(vol, 4),
                    bbox=bbox,
                    color_rgba=node_color,
                    material=node_material,
                    mass_g=mass_g,
                    obb_center=obb_c,
                    obb_axes=obb_axes,
                    obb_half=obb_half,
                )
            )

    _walk(shape, bd.Location(), (), None, None)
    return occurrences


def extract_assembly_parts(shape: bd.Shape | None) -> list[dict[str, Any]]:
    """Return a structured per-part inventory of all solids in a shape or assembly."""
    if shape is None:
        return []
    return [
        {
            "path": occ.path,
            "label": occ.label,
            "volume_mm3": occ.volume_mm3,
            "bbox": occ.bbox,
            "color": occ.color_rgba,
            "material": occ.material,
            "mass_g": occ.mass_g,
        }
        for occ in _extract_solid_occurrences(shape)
    ]


def _obb_pairs_meet(
    centers: np.ndarray,
    axes: np.ndarray,
    halves: np.ndarray,
) -> list[tuple[int, int]]:
    """Find all pairs `(i, j)` whose world AABBs and oriented bounding boxes (15-axis SAT) meet."""
    n = len(centers)
    if n < 2:
        return []

    reach = np.einsum("nij,nj->ni", np.abs(axes), halves)
    low, high = centers - reach, centers + reach

    firsts: list[np.ndarray] = []
    seconds: list[np.ndarray] = []
    for i in range(n - 1):
        rest = np.arange(i + 1, n, dtype=int)
        near = rest[np.all((low[rest] <= high[i]) & (high[rest] >= low[i]), axis=1)]
        if len(near) > 0:
            firsts.append(np.full(len(near), i, dtype=int))
            seconds.append(near)
    if not firsts:
        return []

    a = np.concatenate(firsts)
    b = np.concatenate(seconds)
    ca, ra, ha = centers[a], axes[a], halves[a]
    cb, rb, hb = centers[b], axes[b], halves[b]

    rotation = np.einsum("nki,nkj->nij", ra, rb)
    across = np.abs(rotation) + 1e-9
    apart = np.einsum("nki,nk->ni", ra, cb - ca)

    meet = np.all(np.abs(apart) <= ha + np.einsum("nij,nj->ni", across, hb), axis=1)
    meet &= np.all(
        np.abs(np.einsum("nij,ni->nj", rotation, apart))
        <= np.einsum("nij,ni->nj", across, ha) + hb,
        axis=1,
    )
    for i in range(3):
        u, v = (i + 1) % 3, (i + 2) % 3
        for j in range(3):
            p, q = (j + 1) % 3, (j + 2) % 3
            axis_reach = (
                ha[:, u] * across[:, v, j]
                + ha[:, v] * across[:, u, j]
                + hb[:, p] * across[:, i, q]
                + hb[:, q] * across[:, i, p]
            )
            meet &= (
                np.abs(apart[:, v] * rotation[:, u, j] - apart[:, u] * rotation[:, v, j])
                <= axis_reach
            )

    return [(int(fi), int(si)) for fi, si in zip(a[meet], b[meet], strict=True)]


def _first_vertex_point(solid_wrapped: Any) -> gp_Pnt | None:
    exp = TopExp_Explorer(solid_wrapped, TopAbs_VERTEX)
    if exp.More():
        return BRep_Tool.Pnt_s(TopoDS.Vertex(exp.Current()))
    return None


def _point_inside_solid(point: gp_Pnt, solid_wrapped: Any) -> bool:
    classifier = BRepClass3d_SolidClassifier(solid_wrapped)
    classifier.Perform(point, 1e-6)
    return classifier.State() in (TopAbs_IN, TopAbs_ON)


def _pair_is_allowed(
    occ_a: _SolidOccurrence,
    occ_b: _SolidOccurrence,
    allowed_pairs: list[tuple[str, str]] | None,
) -> bool:
    if not allowed_pairs:
        return False

    def _matches(occ: _SolidOccurrence, pattern: str) -> bool:
        pat = str(pattern).strip()
        if not pat:
            return False
        return fnmatch.fnmatchcase(occ.path, pat) or fnmatch.fnmatchcase(occ.label, pat)

    for pair in allowed_pairs:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        p0, p1 = str(pair[0]), str(pair[1])
        if (_matches(occ_a, p0) and _matches(occ_b, p1)) or (
            _matches(occ_a, p1) and _matches(occ_b, p0)
        ):
            return True
    return False


def check_assembly_interference(
    shape: bd.Shape | None,
    *,
    overlap_tol_mm3: float = 1e-3,
    allowed_pairs: list[tuple[str, str]] | None = None,
) -> dict[str, Any]:
    """Run OBB SAT broadphase + OCCT proximity/containment prune + exact Common volume check."""
    if shape is None:
        return {
            "checked": False,
            "passed": False,
            "part_count": 0,
            "pair_count": 0,
            "broadphase_candidates": 0,
            "proximity_pruned": 0,
            "kernel_evaluated": 0,
            "interference_count": 0,
            "total_overlap_volume_mm3": 0.0,
            "overlaps": [],
            "allowed_fits": [],
            "touching_pairs": [],
            "errors": ["shape_is_none"],
        }

    occurrences = _extract_solid_occurrences(shape)
    part_count = len(occurrences)
    pair_count = part_count * (part_count - 1) // 2
    if part_count < 2:
        return {
            "checked": True,
            "passed": True,
            "part_count": part_count,
            "pair_count": 0,
            "broadphase_candidates": 0,
            "proximity_pruned": 0,
            "kernel_evaluated": 0,
            "interference_count": 0,
            "total_overlap_volume_mm3": 0.0,
            "overlaps": [],
            "allowed_fits": [],
            "touching_pairs": [],
            "errors": [],
        }

    centers = np.stack([occ.obb_center for occ in occurrences], axis=0)
    axes = np.stack([occ.obb_axes for occ in occurrences], axis=0)
    halves = np.stack([occ.obb_half for occ in occurrences], axis=0)
    candidates = _obb_pairs_meet(centers, axes, halves)

    proximity_pruned = 0
    kernel_evaluated = 0
    overlaps: list[dict[str, Any]] = []
    allowed_fits: list[dict[str, Any]] = []
    touching_pairs: list[dict[str, Any]] = []
    errors: list[str] = []

    for idx_a, idx_b in candidates:
        occ_a = occurrences[idx_a]
        occ_b = occurrences[idx_b]
        sa = occ_a.solid_wrapped
        sb = occ_b.solid_wrapped

        min_dist: float | None = None
        try:
            ext = BRepExtrema_DistShapeShape(sa, sb)
            if ext.IsDone():
                min_dist = float(ext.Value())
        except Exception:
            min_dist = None

        if min_dist is not None and min_dist > 1e-5:
            va = _first_vertex_point(sa)
            vb = _first_vertex_point(sb)
            if va is not None and vb is not None:
                if not _point_inside_solid(va, sb) and not _point_inside_solid(vb, sa):
                    proximity_pruned += 1
                    continue

        kernel_evaluated += 1
        try:
            common = BRepAlgoAPI_Common(sa, sb)
            common.SetRunParallel(True)
            common.Build()
            if not common.IsDone():
                errors.append(f"boolean_common_failed:{occ_a.path}<->{occ_b.path}")
                continue
            common_shape = common.Shape()
            vol = _solid_volume(common_shape)
        except Exception as exc:
            errors.append(f"boolean_common_exception:{occ_a.path}<->{occ_b.path}:{exc}")
            continue

        if vol > overlap_tol_mm3:
            cbox = Bnd_Box()
            BRepBndLib.Add_s(common_shape, cbox, False)
            if cbox.IsVoid():
                loc = [0.0, 0.0, 0.0]
            else:
                lo, hi = cbox.CornerMin(), cbox.CornerMax()
                loc = [
                    round(0.5 * (float(lo.X()) + float(hi.X())), 4),
                    round(0.5 * (float(lo.Y()) + float(hi.Y())), 4),
                    round(0.5 * (float(lo.Z()) + float(hi.Z())), 4),
                ]
            entry = {
                "pair": [occ_a.path, occ_b.path],
                "volume_mm3": round(vol, 4),
                "location": loc,
            }
            if _pair_is_allowed(occ_a, occ_b, allowed_pairs):
                allowed_fits.append(entry)
            else:
                overlaps.append(entry)
        elif min_dist is not None and min_dist <= 1e-5:
            touching_pairs.append(
                {
                    "pair": [occ_a.path, occ_b.path],
                    "clearance_mm": 0.0,
                }
            )

    overlaps.sort(key=lambda item: item["volume_mm3"], reverse=True)
    allowed_fits.sort(key=lambda item: item["volume_mm3"], reverse=True)
    total_overlap = round(sum(float(item["volume_mm3"]) for item in overlaps), 4)
    passed = (len(overlaps) == 0) and (len(errors) == 0)

    return {
        "checked": True,
        "passed": passed,
        "part_count": part_count,
        "pair_count": pair_count,
        "broadphase_candidates": len(candidates),
        "proximity_pruned": proximity_pruned,
        "kernel_evaluated": kernel_evaluated,
        "interference_count": len(overlaps),
        "total_overlap_volume_mm3": total_overlap,
        "overlaps": overlaps,
        "allowed_fits": allowed_fits,
        "touching_pairs": touching_pairs,
        "errors": errors,
    }


def inspect_shape(
    shape: bd.Shape | None,
    *,
    allowed_interference_pairs: list[tuple[str, str]] | None = None,
    overlap_tol_mm3: float = 1e-3,
) -> dict[str, Any]:
    """Extract deterministic OCCT geometric facts from a build123d Shape or assembly."""
    if shape is None:
        return {
            "is_valid": False,
            "is_watertight": False,
            "is_assembly": False,
            "solid_count": 0,
            "face_count": 0,
            "edge_count": 0,
            "volume_mm3": 0.0,
            "surface_area_mm2": 0.0,
            "bbox": {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]},
            "cylindrical_holes": [],
            "major_planes": [],
            "parts": [],
            "interference": None,
            "issues": ["no_solids", "brep_invalid", "not_watertight"],
        }

    try:
        wrapped = shape.wrapped
    except AssertionError:
        wrapped = None

    if wrapped is None or wrapped.IsNull():
        return {
            "is_valid": False,
            "is_watertight": False,
            "is_assembly": False,
            "solid_count": 0,
            "face_count": 0,
            "edge_count": 0,
            "volume_mm3": 0.0,
            "surface_area_mm2": 0.0,
            "bbox": {"min": [0.0, 0.0, 0.0], "max": [0.0, 0.0, 0.0], "size": [0.0, 0.0, 0.0]},
            "cylindrical_holes": [],
            "major_planes": [],
            "parts": [],
            "interference": None,
            "issues": ["no_solids", "brep_invalid", "not_watertight"],
        }

    solids = list(shape.solids())
    solid_count = len(solids)
    faces = list(shape.faces())
    edges = list(shape.edges())
    is_valid = bool(BRepCheck_Analyzer(wrapped).IsValid())
    is_watertight = _check_watertight(shape, solid_count)
    volume = float(sum(s.volume for s in solids)) if solids else 0.0
    surface_area = float(sum(f.area for f in faces)) if faces else 0.0
    parts = extract_assembly_parts(shape)
    is_assembly = solid_count > 1 or bool(getattr(shape, "children", ()))
    interference = (
        check_assembly_interference(
            shape,
            overlap_tol_mm3=overlap_tol_mm3,
            allowed_pairs=allowed_interference_pairs,
        )
        if solid_count > 1
        else None
    )

    bbox_obj = shape.bounding_box()
    bbox = {
        "min": _round_vec(bbox_obj.min, 6),
        "max": _round_vec(bbox_obj.max, 6),
        "size": _round_vec(bbox_obj.size, 6),
    }

    issues: list[str] = []
    if not is_valid:
        issues.append("brep_invalid")
    if solid_count == 0:
        issues.append("no_solids")
    elif solid_count > 1:
        issues.append("multiple_solids")
    if volume <= 0:
        issues.append("non_positive_volume")
    if not is_watertight:
        issues.append("not_watertight")
    if interference is not None and not interference["passed"]:
        issues.append("assembly_interference")

    return {
        "is_valid": is_valid,
        "is_watertight": is_watertight,
        "is_assembly": is_assembly,
        "solid_count": solid_count,
        "face_count": len(faces),
        "edge_count": len(edges),
        "volume_mm3": round(volume, 4),
        "surface_area_mm2": round(surface_area, 4),
        "bbox": bbox,
        "cylindrical_holes": _extract_cylindrical_holes(shape),
        "major_planes": _extract_major_planes(shape),
        "parts": parts,
        "interference": interference,
        "issues": issues,
    }


def check_spec_alignment(
    inspect_report: dict[str, Any],
    design_spec: dict[str, Any] | None,
    bbox_tol_mm: float = 0.5,
    hole_tol_mm: float = 0.2,
) -> dict[str, Any]:
    """Compare measured geometry metrics against structured DesignSpec expectations."""
    if not design_spec:
        return {
            "aligned": True,
            "score_ratio": 1.0,
            "bbox_errors_mm": [],
            "hole_mismatches": [],
            "notes": [],
        }

    notes: list[str] = []
    bbox_errors_mm: list[float] = []
    hole_mismatches: list[dict[str, Any]] = []
    checks_total = 0
    checks_passed = 0

    expected_solids = int(design_spec.get("expected_solid_count", 1))
    checks_total += 1
    if inspect_report.get("solid_count") == expected_solids:
        checks_passed += 1
    else:
        notes.append(
            f"solid_count={inspect_report.get('solid_count')} != expected={expected_solids}"
        )

    interference = inspect_report.get("interference")
    if interference is not None and (
        expected_solids > 1 or bool(design_spec.get("check_interference"))
    ):
        checks_total += 1
        if interference.get("passed", False):
            checks_passed += 1
        else:
            ov_count = int(interference.get("interference_count", 0))
            ov_vol = float(interference.get("total_overlap_volume_mm3", 0.0))
            notes.append(
                f"assembly_interference: {ov_count} overlapping pair(s), "
                f"total_overlap={ov_vol:.4f} mm3"
            )

    expected_bbox = design_spec.get("overall_bbox_mm")
    actual_size = inspect_report.get("bbox", {}).get("size", [0.0, 0.0, 0.0])
    if isinstance(expected_bbox, (list, tuple)) and len(expected_bbox) == 3:
        bbox_errors_mm = [
            round(abs(float(actual_size[i]) - float(expected_bbox[i])), 4) for i in range(3)
        ]
        for idx, axis_name in enumerate(("X", "Y", "Z")):
            checks_total += 1
            if bbox_errors_mm[idx] <= bbox_tol_mm:
                checks_passed += 1
            else:
                notes.append(
                    f"bbox {axis_name}={actual_size[idx]:.3f}mm differs from "
                    f"expected {expected_bbox[idx]:.3f}mm by {bbox_errors_mm[idx]:.3f}mm"
                )

    expected_holes = design_spec.get("expected_holes") or []
    measured_holes = inspect_report.get("cylindrical_holes") or []
    for hole_spec in expected_holes:
        target_dia = float(hole_spec["diameter_mm"])
        target_count = int(hole_spec.get("count", 1))
        axis_filter = hole_spec.get("axis")
        matched = 0
        for mh in measured_holes:
            if abs(float(mh["diameter_mm"]) - target_dia) > hole_tol_mm:
                continue
            if axis_filter:
                axis_idx = {"X": 0, "Y": 1, "Z": 2}.get(str(axis_filter).upper())
                if axis_idx is not None and abs(float(mh["axis_dir"][axis_idx])) < 0.98:
                    continue
            matched += 1
        checks_total += 1
        if matched == target_count:
            checks_passed += 1
        else:
            mismatch = {
                "diameter_mm": target_dia,
                "axis": axis_filter,
                "expected_count": target_count,
                "actual_count": matched,
            }
            hole_mismatches.append(mismatch)
            notes.append(
                f"hole D{target_dia}mm (axis={axis_filter or 'any'}) count={matched} "
                f"!= expected={target_count}"
            )

    score_ratio = checks_passed / checks_total if checks_total > 0 else 1.0
    aligned = (checks_passed == checks_total) and not notes
    return {
        "aligned": aligned,
        "score_ratio": round(score_ratio, 4),
        "bbox_errors_mm": bbox_errors_mm,
        "hole_mismatches": hole_mismatches,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# M2 Exact B-Rep DFM Engine
# ---------------------------------------------------------------------------


@dataclass
class _FaceSample:
    face_index: int
    point: np.ndarray
    normal: np.ndarray


@dataclass
class _EdgeInfo:
    edge_index: int
    edge_wrapped: Any
    face_pair: tuple[int, int]
    midpoint: np.ndarray
    tangent: np.ndarray
    na: np.ndarray
    nb: np.ndarray
    length: float
    between_deg: float
    is_smooth: bool
    is_concave: bool
    material_angle_deg: float


@dataclass
class _CylinderFeature:
    face_index: int
    face_wrapped: Any
    face_bd: bd.Face
    radius: float
    arc_deg: float
    is_concave: bool
    axis_origin: np.ndarray
    axis_dir: np.ndarray
    axial_min: float
    axial_max: float
    axial_span: float
    center: np.ndarray


def _resolve_thresholds(process: str, options: dict[str, Any] | None) -> tuple[str, dict[str, Any]]:
    proc = str(process or "general").strip().lower()
    if proc not in SUPPORTED_PROCESSES:
        raise ValueError(
            f"Unsupported DFM process {process!r}; expected one of {SUPPORTED_PROCESSES}."
        )
    thresholds = dict(_PROCESS_DEFAULTS[proc])
    if options:
        for key, val in options.items():
            if val is None or key not in thresholds:
                continue
            if key == "build_axis":
                if not isinstance(val, (list, tuple)) or len(val) != 3:
                    raise ValueError("build_axis option must be a 3-element vector [x, y, z].")
                vec = [float(v) for v in val]
                if math.sqrt(sum(c * c for c in vec)) < 1e-9:
                    raise ValueError("build_axis option cannot be zero vector.")
                thresholds[key] = vec
            elif key == "allowed_pairs":
                if not isinstance(val, (list, tuple)):
                    raise ValueError("allowed_pairs option must be a list of [partA, partB] pairs.")
                normalized_pairs: list[tuple[str, str]] = []
                for pair in val:
                    if not isinstance(pair, (list, tuple)) or len(pair) != 2:
                        raise ValueError("Each allowed_pairs entry must be a 2-element pair.")
                    normalized_pairs.append((str(pair[0]), str(pair[1])))
                thresholds[key] = normalized_pairs
            else:
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    raise ValueError(f"DFM threshold {key!r} must be numeric.")
                thresholds[key] = float(val)
    return proc, thresholds


def _face_list_and_map(wrapped: Any) -> tuple[list[Any], Any]:
    face_map = IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher()
    TopExp.MapShapes_s(wrapped, TopAbs_FACE, face_map)
    faces = [TopoDS.Face(face_map.FindKey(idx)) for idx in range(1, face_map.Extent() + 1)]
    return faces, face_map


def _sample_face_points(
    copied_wrapped: Any,
    faces: list[Any],
    diag: float,
) -> tuple[dict[int, list[_FaceSample]], dict[int, np.ndarray]]:
    """Sample deterministic surface points & exact outward normals across all faces."""
    deflection = max(0.05, min(0.5, 0.005 * max(diag, 1.0)))
    BRepMesh_IncrementalMesh(copied_wrapped, deflection, False, 0.3, True)

    bd_faces = [bd.Face(f) for f in faces]
    areas = [max(0.0, float(bf.area)) for bf in bd_faces]
    total_area = sum(areas) or 1.0
    face_count = len(faces)
    floor = max(1, min(4, 600 // max(1, face_count)))

    samples_by_face: dict[int, list[_FaceSample]] = {}
    vertices_by_face: dict[int, np.ndarray] = {}

    for idx, face in enumerate(faces, start=1):
        target_count = max(floor, min(16, int(round(600.0 * areas[idx - 1] / total_area))))
        props = BRepGProp_Face(face)
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        samples: list[_FaceSample] = []

        if tri is not None and tri.NbTriangles() > 0:
            trsf = loc.Transformation() if not loc.IsIdentity() else None
            nb_nodes = tri.NbNodes()
            node_pts = np.empty((nb_nodes, 3), dtype=float)
            for ni in range(1, nb_nodes + 1):
                pnt = tri.Node(ni)
                if trsf is not None:
                    pnt = pnt.Transformed(trsf)
                node_pts[ni - 1] = (float(pnt.X()), float(pnt.Y()), float(pnt.Z()))
            vertices_by_face[idx] = node_pts

            has_uv = bool(tri.HasUVNodes())
            uv_pts = None
            if has_uv:
                uv_pts = np.empty((nb_nodes, 2), dtype=float)
                for ni in range(1, nb_nodes + 1):
                    uv = tri.UVNode(ni)
                    uv_pts[ni - 1] = (float(uv.X()), float(uv.Y()))

            nb_tris = tri.NbTriangles()
            tri_indices = np.empty((nb_tris, 3), dtype=int)
            for ti in range(1, nb_tris + 1):
                n1, n2, n3 = tri.Triangle(ti).Get()
                tri_indices[ti - 1] = (n1 - 1, n2 - 1, n3 - 1)

            v0 = node_pts[tri_indices[:, 0]]
            v1 = node_pts[tri_indices[:, 1]]
            v2 = node_pts[tri_indices[:, 2]]
            tri_areas = 0.5 * np.linalg.norm(np.cross(v1 - v0, v2 - v0), axis=1)
            valid_mask = tri_areas > 1e-12
            valid_ids = np.flatnonzero(valid_mask)
            if len(valid_ids) > 0:
                valid_areas = tri_areas[valid_ids]
                cdf = np.cumsum(valid_areas)
                cdf = cdf / cdf[-1]
                k = min(target_count, len(valid_ids))
                probes = np.linspace(0.5 / k, 1.0 - 0.5 / k, k)
                chosen_slots = np.unique(
                    np.clip(np.searchsorted(cdf, probes), 0, len(valid_ids) - 1)
                )
                for slot in chosen_slots:
                    t_idx = int(valid_ids[int(slot)])
                    i0, i1, i2 = tri_indices[t_idx]
                    pt_vec = (node_pts[i0] + node_pts[i1] + node_pts[i2]) / 3.0
                    norm_vec: np.ndarray | None = None

                    if uv_pts is not None:
                        u = float((uv_pts[i0, 0] + uv_pts[i1, 0] + uv_pts[i2, 0]) / 3.0)
                        v = float((uv_pts[i0, 1] + uv_pts[i1, 1] + uv_pts[i2, 1]) / 3.0)
                        gp, gn = gp_Pnt(), gp_Vec()
                        props.Normal(u, v, gp, gn)
                        mag = float(gn.Magnitude())
                        if mag > 1e-12:
                            pt_vec = np.array([gp.X(), gp.Y(), gp.Z()], dtype=float)
                            norm_vec = np.array([gn.X(), gn.Y(), gn.Z()], dtype=float) / mag

                    if norm_vec is None:
                        cross = np.cross(node_pts[i1] - node_pts[i0], node_pts[i2] - node_pts[i0])
                        cmag = float(np.linalg.norm(cross))
                        if cmag > 1e-12:
                            norm_vec = cross / cmag
                            if face.Orientation() == TopAbs_REVERSED:
                                norm_vec = -norm_vec

                    if norm_vec is not None and np.isfinite(norm_vec).all():
                        samples.append(
                            _FaceSample(face_index=idx, point=pt_vec, normal=norm_vec)
                        )

        if not samples:
            bf = bd_faces[idx - 1]
            try:
                c = bf.center()
                n = bf.normal_at().normalized()
                samples.append(
                    _FaceSample(
                        face_index=idx,
                        point=np.array([float(c.X), float(c.Y), float(c.Z)], dtype=float),
                        normal=np.array([float(n.X), float(n.Y), float(n.Z)], dtype=float),
                    )
                )
            except Exception:
                pass

        if idx not in vertices_by_face:
            bf = bd_faces[idx - 1]
            pts = [[float(v.X), float(v.Y), float(v.Z)] for v in bf.vertices()]
            if pts:
                vertices_by_face[idx] = np.asarray(pts, dtype=float)
            elif samples:
                vertices_by_face[idx] = np.asarray([s.point for s in samples], dtype=float)
            else:
                vertices_by_face[idx] = np.zeros((0, 3), dtype=float)

        samples_by_face[idx] = samples

    return samples_by_face, vertices_by_face


class _FaceRaycaster:
    """Slab-accelerated exact OCCT face raycaster for B-Rep wall and access checks."""

    def __init__(self, faces: list[Any], diag: float) -> None:
        self.faces = faces
        self.boxes = np.zeros((len(faces), 6), dtype=float)
        pad = 1e-4 * max(diag, 1.0) + 1e-5
        for idx, face in enumerate(faces):
            box = Bnd_Box()
            BRepBndLib.Add_s(face, box, False)
            if box.IsVoid():
                self.boxes[idx] = (1e9, 1e9, 1e9, -1e9, -1e9, -1e9)
            else:
                box.Enlarge(pad)
                lo, hi = box.CornerMin(), box.CornerMax()
                self.boxes[idx] = (lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z())
        self._intersectors: dict[int, IntCurvesFace_Intersector] = {}
        self._props: dict[int, BRepGProp_Face] = {}

    def _candidate_faces(
        self,
        origin: np.ndarray,
        direction: np.ndarray,
        t_min: float,
        t_max: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        if len(self.faces) == 0:
            return np.empty(0, dtype=int), np.empty(0, dtype=float)
        lows = self.boxes[:, :3]
        highs = self.boxes[:, 3:]
        flat = np.abs(direction) <= 1e-12
        with np.errstate(divide="ignore", invalid="ignore"):
            inv = np.where(flat, 0.0, 1.0 / np.where(flat, 1.0, direction))
            t1 = (lows - origin) * inv
            t2 = (highs - origin) * inv
        lo = np.where(flat, -np.inf, np.minimum(t1, t2))
        hi = np.where(flat, np.inf, np.maximum(t1, t2))
        across = np.all(~flat | ((lows <= origin) & (origin <= highs)), axis=1)
        enter = lo.max(axis=1)
        leave = hi.min(axis=1)
        mask = across & (enter <= leave) & (leave >= t_min) & (enter <= t_max)
        indices = np.flatnonzero(mask)
        entries = np.maximum(enter[indices], t_min)
        order = np.argsort(entries)
        return indices[order], entries[order]

    def _intersector(self, zero_idx: int) -> IntCurvesFace_Intersector:
        inst = self._intersectors.get(zero_idx)
        if inst is None:
            inst = IntCurvesFace_Intersector(self.faces[zero_idx], 1e-6)
            self._intersectors[zero_idx] = inst
        return inst

    def _normal_at_uv(self, zero_idx: int, u: float, v: float) -> np.ndarray | None:
        props = self._props.get(zero_idx)
        if props is None:
            props = BRepGProp_Face(self.faces[zero_idx])
            self._props[zero_idx] = props
        gp, gn = gp_Pnt(), gp_Vec()
        props.Normal(u, v, gp, gn)
        mag = float(gn.Magnitude())
        if mag <= 1e-12:
            u0, u1, v0, v1 = BRepTools.UVBounds_s(self.faces[zero_idx])
            props.Normal(
                u + 1e-5 * ((u0 + u1) * 0.5 - u),
                v + 1e-5 * ((v0 + v1) * 0.5 - v),
                gp,
                gn,
            )
            mag = float(gn.Magnitude())
        if mag <= 1e-12:
            return None
        return np.array([gn.X(), gn.Y(), gn.Z()], dtype=float) / mag

    def _all_hits(
        self,
        origin: np.ndarray,
        direction: np.ndarray,
        t_min: float,
        t_max: float,
    ) -> list[tuple[float, int, np.ndarray | None]]:
        d_norm = float(np.linalg.norm(direction))
        if d_norm < 1e-12:
            return []
        d = direction / d_norm
        candidates, _ = self._candidate_faces(origin, d, t_min, t_max)
        if len(candidates) == 0:
            return []

        line = gp_Lin(gp_Pnt(*origin.tolist()), gp_Dir(*d.tolist()))
        hits: list[tuple[float, int, np.ndarray | None]] = []
        for zero_idx in candidates:
            inter = self._intersector(int(zero_idx))
            inter.Perform(line, float(t_min), float(t_max))
            if not inter.IsDone():
                continue
            for k in range(1, inter.NbPnt() + 1):
                w = float(inter.WParameter(k))
                if t_min <= w <= t_max:
                    hn = self._normal_at_uv(
                        int(zero_idx),
                        float(inter.UParameter(k)),
                        float(inter.VParameter(k)),
                    )
                    hits.append((w, int(zero_idx) + 1, hn))
        hits.sort(key=lambda item: item[0])
        return hits

    def wall_hit(
        self,
        origin: np.ndarray,
        direction: np.ndarray,
        src_face_idx: int,
        sample_normal: np.ndarray,
        adjacent_pairs: set[tuple[int, int]],
        t_min: float = 0.05,
        t_max: float = 1e6,
    ) -> tuple[float, int, np.ndarray] | None:
        """Return first solid-exit hit if it lands cleanly on an opposed wall face."""
        hits = self._all_hits(origin, direction, t_min=t_min, t_max=t_max)
        for w, hit_face_idx, hit_normal in hits:
            if hit_normal is None:
                continue
            align = float(np.dot(sample_normal, hit_normal))
            if abs(float(np.dot(direction, hit_normal))) <= 1e-4:
                continue
            if hit_face_idx == src_face_idx and align > -0.9:
                continue
            pair = (min(src_face_idx, hit_face_idx), max(src_face_idx, hit_face_idx))
            if pair in adjacent_pairs and w < 0.35 and align > -0.85:
                return None
            if align < -0.5:
                return w, hit_face_idx, hit_normal
            return None
        return None

    def any_hit(
        self,
        origin: np.ndarray,
        direction: np.ndarray,
        t_min: float = 0.02,
        t_max: float = 1e6,
    ) -> bool:
        """Return True if a non-tangent ray crossing exists between t_min and t_max."""
        d_norm = float(np.linalg.norm(direction))
        if d_norm < 1e-12:
            return False
        d = direction / d_norm
        candidates, entries = self._candidate_faces(origin, d, t_min, t_max)
        if len(candidates) == 0:
            return False
        line = gp_Lin(gp_Pnt(*origin.tolist()), gp_Dir(*d.tolist()))
        for zero_idx, _entry in zip(candidates, entries, strict=True):
            inter = self._intersector(int(zero_idx))
            inter.Perform(line, float(t_min), float(t_max))
            if not inter.IsDone():
                continue
            for k in range(1, inter.NbPnt() + 1):
                w = float(inter.WParameter(k))
                if not (t_min <= w <= t_max):
                    continue
                hn = self._normal_at_uv(
                    int(zero_idx),
                    float(inter.UParameter(k)),
                    float(inter.VParameter(k)),
                )
                if hn is None or abs(float(np.dot(d, hn))) > 1e-3:
                    return True
        return False


def _normal_on_face(edge_wrapped: Any, face_wrapped: Any, param_t: float) -> np.ndarray | None:
    uv = BRepAdaptor_Curve2d(edge_wrapped, face_wrapped).Value(param_t)
    gp, gn = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face_wrapped).Normal(uv.X(), uv.Y(), gp, gn)
    mag = float(gn.Magnitude())
    if mag <= 1e-12:
        return None
    return np.array([gn.X(), gn.Y(), gn.Z()], dtype=float) / mag


def _edge_orientation_in_face(face_wrapped: Any, edge_wrapped: Any) -> Any:
    exp = TopExp_Explorer(face_wrapped, TopAbs_EDGE)
    while exp.More():
        cur = exp.Current()
        if cur.IsSame(edge_wrapped):
            return cur.Orientation()
        exp.Next()
    return None


def _classify_manifold_edges(
    copied_wrapped: Any,
    face_map: Any,
) -> tuple[list[_EdgeInfo], set[tuple[int, int]]]:
    ancestry = IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher()
    TopExp.MapShapesAndAncestors_s(copied_wrapped, TopAbs_EDGE, TopAbs_FACE, ancestry)

    edges_info: list[_EdgeInfo] = []
    adjacent_pairs: set[tuple[int, int]] = set()

    for idx in range(1, ancestry.Extent() + 1):
        flist = ancestry.FindFromIndex(idx)
        owners = (
            []
            if flist.Size() == 0
            else [flist.First()]
            if flist.Size() == 1
            else [flist.First(), flist.Last()]
            if flist.Size() == 2
            else list(flist)
        )
        distinct: list[Any] = []
        for owner in owners:
            if not any(owner.IsSame(prev) for prev in distinct):
                distinct.append(owner)
        if len(distinct) != 2:
            continue

        fa = TopoDS.Face(distinct[0])
        fb = TopoDS.Face(distinct[1])
        ia = int(face_map.FindIndex(fa))
        ib = int(face_map.FindIndex(fb))
        if ia <= 0 or ib <= 0 or ia == ib:
            continue
        adjacent_pairs.add((min(ia, ib), max(ia, ib)))

        edge_wrapped = TopoDS.Edge(ancestry.FindKey(idx))
        edge_len = float(bd.Edge(edge_wrapped).length)
        if edge_len < 0.05:
            continue

        curve = BRepAdaptor_Curve(edge_wrapped)
        t_mid = 0.5 * (float(curve.FirstParameter()) + float(curve.LastParameter()))
        gp, gv = gp_Pnt(), gp_Vec()
        curve.D1(t_mid, gp, gv)
        tm = float(gv.Magnitude())
        if tm <= 1e-12:
            continue
        tangent = np.array([gv.X(), gv.Y(), gv.Z()], dtype=float) / tm

        na = _normal_on_face(edge_wrapped, fa, t_mid)
        nb = _normal_on_face(edge_wrapped, fb, t_mid)
        if na is None or nb is None:
            continue

        orient = _edge_orientation_in_face(fa, edge_wrapped)
        along = -tangent if orient == TopAbs_REVERSED else tangent
        into_a = np.cross(na, along)
        between_deg = math.degrees(math.acos(max(-1.0, min(1.0, float(np.dot(na, nb))))))
        is_smooth = between_deg < 1.0
        is_concave = (not is_smooth) and float(np.dot(nb, into_a)) > 0.0
        mat_angle = 180.0 + between_deg if is_concave else 180.0 - between_deg

        edges_info.append(
            _EdgeInfo(
                edge_index=idx,
                edge_wrapped=edge_wrapped,
                face_pair=(ia, ib),
                midpoint=np.array([gp.X(), gp.Y(), gp.Z()], dtype=float),
                tangent=tangent,
                na=na,
                nb=nb,
                length=edge_len,
                between_deg=between_deg,
                is_smooth=is_smooth,
                is_concave=is_concave,
                material_angle_deg=mat_angle,
            )
        )

    return edges_info, adjacent_pairs


def _measure_wall_thickness(
    faces: list[Any],
    samples_by_face: dict[int, list[_FaceSample]],
    raycaster: _FaceRaycaster,
    adjacent_pairs: set[tuple[int, int]],
    min_wall_limit: float,
) -> tuple[list[float], float | None, float | None, list[dict[str, Any]], list[dict[str, Any]]]:
    all_thicknesses: list[float] = []
    thin_per_face: list[dict[str, Any]] = []
    face_records: list[dict[str, Any]] = []

    for face_idx, samples in samples_by_face.items():
        face_hits: list[tuple[float, np.ndarray]] = []
        for smp in samples:
            hit = raycaster.wall_hit(
                origin=smp.point,
                direction=-smp.normal,
                src_face_idx=face_idx,
                sample_normal=smp.normal,
                adjacent_pairs=adjacent_pairs,
            )
            if hit is None:
                continue
            thickness, _, _ = hit
            all_thicknesses.append(thickness)
            face_hits.append((thickness, smp.point))

        if face_hits:
            bf = bd.Face(faces[face_idx - 1])
            face_area = max(1e-6, float(bf.area))
            edges_len = [float(e.length) for e in bf.edges() if float(e.length) > 1e-6]
            max_edge = max(edges_len) if edges_len else math.sqrt(face_area)
            char_width = face_area / max(max_edge, 1e-6)
            face_records.append(
                {
                    "face_index": face_idx,
                    "area": face_area,
                    "char_width": char_width,
                    "thicknesses": [t for t, _ in face_hits],
                }
            )
            min_t, min_pt = min(face_hits, key=lambda item: item[0])
            if min_t < min_wall_limit - 1e-3:
                thin_per_face.append(
                    {
                        "face_index": face_idx,
                        "thickness_mm": min_t,
                        "location": _round_vec(min_pt),
                    }
                )

    thin_per_face.sort(key=lambda item: item["thickness_mm"])
    if not all_thicknesses:
        return [], None, None, [], []

    arr = np.asarray(all_thicknesses, dtype=float)
    return (
        all_thicknesses,
        round(float(np.min(arr)), 4),
        round(float(np.median(arr)), 4),
        thin_per_face[:20],
        face_records,
    )


def _extract_cylinder_features(
    faces: list[Any],
    vertices_by_face: dict[int, np.ndarray],
) -> list[_CylinderFeature]:
    features: list[_CylinderFeature] = []
    for idx, f_wrapped in enumerate(faces, start=1):
        adaptor = BRepAdaptor_Surface(f_wrapped)
        if adaptor.GetType() != GeomAbs_Cylinder:
            continue
        bf = bd.Face(f_wrapped)
        axis = bf.axis_of_rotation
        if axis is None:
            continue
        umin, umax, _, _ = BRepTools.UVBounds_s(f_wrapped)
        arc_deg = math.degrees(abs(float(umax) - float(umin)))
        pt = bf.position_at(0.5, 0.5)
        normal = bf.normal_at(0.5, 0.5)
        radial = pt - axis.position
        radial = radial - axis.direction * radial.dot(axis.direction)
        is_concave = float(radial.dot(normal)) < 0.0

        ax_orig = np.array(
            [float(axis.position.X), float(axis.position.Y), float(axis.position.Z)],
            dtype=float,
        )
        ax_d = axis.direction.normalized()
        ax_dir = np.array([float(ax_d.X), float(ax_d.Y), float(ax_d.Z)], dtype=float)

        pts = vertices_by_face.get(idx)
        if pts is not None and len(pts) > 0:
            proj = np.dot(pts - ax_orig, ax_dir)
            a_min, a_max = float(np.min(proj)), float(np.max(proj))
        else:
            box = bf.bounding_box()
            a_min, a_max = 0.0, float(box.diagonal)
        c = bf.center()
        features.append(
            _CylinderFeature(
                face_index=idx,
                face_wrapped=f_wrapped,
                face_bd=bf,
                radius=float(bf.radius),
                arc_deg=arc_deg,
                is_concave=is_concave,
                axis_origin=ax_orig,
                axis_dir=ax_dir,
                axial_min=a_min,
                axial_max=a_max,
                axial_span=max(0.0, a_max - a_min),
                center=np.array([float(c.X), float(c.Y), float(c.Z)], dtype=float),
            )
        )
    return features


def _can_endmill_cut_concave_edge(
    edge_info: _EdgeInfo,
    faces: list[Any],
    raycaster: _FaceRaycaster,
) -> bool:
    """Test whether a 90-deg square end mill can reach a sharp concave edge from either face."""
    if edge_info.between_deg > 91.0:
        return False

    fa = faces[edge_info.face_pair[0] - 1]
    fb = faces[edge_info.face_pair[1] - 1]
    curve = BRepAdaptor_Curve(edge_info.edge_wrapped)
    t0, t1 = float(curve.FirstParameter()), float(curve.LastParameter())
    eps = min(0.08, max(0.02, 0.25 * edge_info.length))

    escape_a = True
    escape_b = True
    for frac in (0.15, 0.5, 0.85):
        t = t0 + frac * (t1 - t0)
        gp = gp_Pnt()
        curve.D0(t, gp)
        pt = np.array([gp.X(), gp.Y(), gp.Z()], dtype=float)
        na = _normal_on_face(edge_info.edge_wrapped, fa, t)
        nb = _normal_on_face(edge_info.edge_wrapped, fb, t)
        if na is None or nb is None:
            return False
        bisec = na + nb
        bmag = float(np.linalg.norm(bisec))
        if bmag < 1e-6:
            return False
        origin = pt + eps * (bisec / bmag)
        if escape_a and raycaster.any_hit(origin, na, t_min=0.02):
            escape_a = False
        if escape_b and raycaster.any_hit(origin, nb, t_min=0.02):
            escape_b = False
        if not escape_a and not escape_b:
            return False

    return escape_a or escape_b


def _check_cnc(
    *,
    faces: list[Any],
    edges_info: list[_EdgeInfo],
    cylinders: list[_CylinderFeature],
    raycaster: _FaceRaycaster,
    thresholds: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    violations: list[dict[str, Any]] = []
    min_r_limit = float(thresholds["min_internal_radius_mm"])
    max_pocket_ratio = float(thresholds["max_pocket_depth_ratio"])
    min_hole_d = float(thresholds["min_hole_diameter_mm"])
    max_hole_ratio = float(thresholds["max_hole_depth_ratio"])

    sharp_edges: list[_EdgeInfo] = []
    for e in edges_info:
        if not e.is_concave or e.length < 0.5 or e.between_deg < 15.0:
            continue
        if not _can_endmill_cut_concave_edge(e, faces, raycaster):
            sharp_edges.append(e)

    for e in sharp_edges[:20]:
        violations.append(
            {
                "severity": "error",
                "code": "sharp_internal_corner",
                "message": (
                    f"Sharp concave internal edge ({e.length:.2f} mm, material angle "
                    f"{e.material_angle_deg:.1f} deg) cannot be cut cleanly by a rotating end mill."
                ),
                "value": 0.0,
                "limit": min_r_limit,
                "location": _round_vec(e.midpoint),
                "edge_index": e.edge_index,
                "hint": f"Add a corner fillet with radius >= {min_r_limit:.2f} mm.",
            }
        )

    corner_radii: list[float] = []
    undersized_count = 0
    for cyl in cylinders:
        if not cyl.is_concave or cyl.arc_deg < 15.0 or cyl.arc_deg >= 179.0:
            continue
        corner_radii.append(cyl.radius)
        if cyl.radius < min_r_limit - 1e-3:
            undersized_count += 1
            violations.append(
                {
                    "severity": "error",
                    "code": "undersized_internal_corner",
                    "message": (
                        f"Internal corner fillet R{cyl.radius:.2f} mm is smaller than minimum "
                        f"tool radius R{min_r_limit:.2f} mm."
                    ),
                    "value": round(cyl.radius, 4),
                    "limit": min_r_limit,
                    "location": _round_vec(cyl.center),
                    "face_index": cyl.face_index,
                    "hint": f"Increase internal corner radius to >= {min_r_limit:.2f} mm.",
                }
            )
        if cyl.radius >= 0.2:
            ratio = cyl.axial_span / (2.0 * cyl.radius)
            if ratio > max_pocket_ratio + 1e-3:
                violations.append(
                    {
                        "severity": "warning",
                        "code": "deep_narrow_pocket_corner",
                        "message": (
                            f"Pocket corner depth/diameter ratio {ratio:.2f}x "
                            f"(depth {cyl.axial_span:.2f} mm, R{cyl.radius:.2f} mm) exceeds "
                            f"{max_pocket_ratio:.1f}x."
                        ),
                        "value": round(ratio, 3),
                        "limit": max_pocket_ratio,
                        "location": _round_vec(cyl.center),
                        "face_index": cyl.face_index,
                        "hint": "Widen the corner radius or reduce pocket depth.",
                    }
                )

    hole_count = 0
    small_holes = 0
    deep_holes = 0
    for cyl in cylinders:
        if not cyl.is_concave or cyl.arc_deg < 179.0:
            continue
        hole_count += 1
        dia = 2.0 * cyl.radius
        if dia < min_hole_d - 1e-3:
            small_holes += 1
            violations.append(
                {
                    "severity": "warning",
                    "code": "small_hole",
                    "message": (
                        f"Hole diameter {dia:.2f} mm is below recommended CNC minimum "
                        f"{min_hole_d:.2f} mm."
                    ),
                    "value": round(dia, 4),
                    "limit": min_hole_d,
                    "location": _round_vec(cyl.center),
                    "face_index": cyl.face_index,
                    "hint": f"Increase hole diameter to >= {min_hole_d:.2f} mm if possible.",
                }
            )
        if dia >= 0.2:
            depth_ratio = cyl.axial_span / dia
            if depth_ratio > max_hole_ratio + 1e-3:
                deep_holes += 1
                violations.append(
                    {
                        "severity": "warning",
                        "code": "deep_hole",
                        "message": (
                            f"Hole depth/diameter ratio {depth_ratio:.2f}x "
                            f"({cyl.axial_span:.2f} / {dia:.2f} mm) exceeds {max_hole_ratio:.1f}x."
                        ),
                        "value": round(depth_ratio, 3),
                        "limit": max_hole_ratio,
                        "location": _round_vec(cyl.center),
                        "face_index": cyl.face_index,
                        "hint": "Reduce hole depth or increase hole diameter.",
                    }
                )

    metrics = {
        "sharp_internal_corner_count": len(sharp_edges),
        "undersized_internal_corner_count": undersized_count,
        "min_internal_corner_radius_mm": (
            round(min(corner_radii), 4) if corner_radii else None
        ),
        "hole_count": hole_count,
        "small_hole_count": small_holes,
        "deep_hole_count": deep_holes,
    }
    return metrics, violations


def _check_fdm(
    *,
    faces: list[Any],
    samples_by_face: dict[int, list[_FaceSample]],
    vertices_by_face: dict[int, np.ndarray],
    cylinders: list[_CylinderFeature],
    thresholds: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    build_axis_raw = np.asarray(thresholds["build_axis"], dtype=float)
    build_dir = build_axis_raw / np.linalg.norm(build_axis_raw)
    max_angle = float(thresholds["max_overhang_deg"])
    min_area = float(thresholds["min_overhang_area_mm2"])
    severe_area = float(thresholds["severe_overhang_area_mm2"])

    all_pts = [pts for pts in vertices_by_face.values() if len(pts) > 0]
    if all_pts:
        merged_pts = np.vstack(all_pts)
        plate_proj = float(np.min(np.dot(merged_pts, build_dir)))
    else:
        plate_proj = 0.0

    cyl_by_idx = {c.face_index: c for c in cylinders}
    violations: list[dict[str, Any]] = []
    max_overhang_seen = 0.0
    overhang_faces = 0

    for idx, f_wrapped in enumerate(faces, start=1):
        bf = bd.Face(f_wrapped)
        area = float(bf.area)
        if area < 1.0:
            continue

        pts = vertices_by_face.get(idx)
        if pts is not None and len(pts) > 0:
            max_face_proj = float(np.max(np.dot(pts, build_dir)))
            if max_face_proj <= plate_proj + 0.05:
                # Build-plate contact face is supported by the print bed.
                continue

        adaptor = BRepAdaptor_Surface(f_wrapped)
        samples = samples_by_face.get(idx, [])
        if adaptor.GetType() == GeomAbs_Plane:
            n = bf.normal_at().normalized()
            nz = float(n.X * build_dir[0] + n.Y * build_dir[1] + n.Z * build_dir[2])
            if nz >= -0.01:
                continue
            overhang_deg = math.degrees(math.asin(min(1.0, -nz)))
            violating_area = area
            loc_pt = (
                samples[0].point
                if samples
                else np.array([float(bf.center().X), float(bf.center().Y), float(bf.center().Z)])
            )
        else:
            if not samples:
                continue
            nzs = np.asarray([float(np.dot(s.normal, build_dir)) for s in samples], dtype=float)
            angles = np.where(nzs < -0.01, np.degrees(np.arcsin(np.minimum(1.0, -nzs))), 0.0)
            over_mask = angles > max_angle + 0.5
            if not np.any(over_mask):
                max_local = float(np.max(angles))
                max_overhang_seen = max(max_overhang_seen, max_local)
                continue
            overhang_deg = float(np.max(angles[over_mask]))
            violating_area = area * (float(np.sum(over_mask)) / len(samples))
            worst_pos = int(np.argmax(angles))
            loc_pt = samples[worst_pos].point

        max_overhang_seen = max(max_overhang_seen, overhang_deg)
        if overhang_deg <= max_angle + 0.5 or violating_area < min_area:
            continue

        overhang_faces += 1
        cyl = cyl_by_idx.get(idx)
        is_horiz_hole = (
            cyl is not None
            and cyl.is_concave
            and abs(float(np.dot(cyl.axis_dir, build_dir))) < 0.25
        )
        if overhang_deg >= 85.0 and not is_horiz_hole:
            kind = "flat_ceiling"
        elif is_horiz_hole:
            kind = "hole_arch"
        else:
            kind = "steep_slope"

        is_severe = (kind == "flat_ceiling" and violating_area >= severe_area) or (
            kind == "steep_slope"
            and violating_area >= severe_area
            and overhang_deg > max_angle + 5.0
        )
        severity = "error" if is_severe else "warning"
        code = "severe_overhang" if is_severe else "minor_overhang"
        violations.append(
            {
                "severity": severity,
                "code": code,
                "message": (
                    f"Unsupported {kind} overhang of {overhang_deg:.1f} deg "
                    f"(area ~{violating_area:.1f} mm2) exceeds {max_angle:.1f} deg limit."
                ),
                "value": round(overhang_deg, 2),
                "limit": max_angle,
                "location": _round_vec(loc_pt),
                "face_index": idx,
                "kind": kind,
                "violating_area_mm2": round(violating_area, 2),
                "hint": "Add a <=45 deg chamfer/gusset, reorient part, or add print supports.",
            }
        )

    metrics = {
        "max_overhang_deg": round(max_overhang_seen, 2),
        "overhang_face_count": overhang_faces,
        "build_axis": _round_vec(build_dir, 4),
    }
    return metrics, violations


def _weighted_quantile(values: np.ndarray, weights: np.ndarray, q: float) -> float:
    order = np.argsort(values)
    v_sorted = values[order]
    w_sorted = weights[order]
    cdf = np.cumsum(w_sorted) - 0.5 * w_sorted
    total = float(np.sum(w_sorted))
    if total <= 0:
        return float(np.median(values))
    cdf = cdf / total
    return float(np.interp(q, cdf, v_sorted))


def _check_sheet_metal(
    *,
    face_records: list[dict[str, Any]],
    cylinders: list[_CylinderFeature],
    thresholds: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    violations: list[dict[str, Any]] = []
    min_t = float(thresholds["min_wall_mm"])
    max_t = float(thresholds["max_wall_mm"])
    tol_ratio = float(thresholds["thickness_tolerance_ratio"])
    min_r_ratio = float(thresholds["min_bend_radius_ratio"])
    min_hole_ratio = float(thresholds["min_hole_to_bend_ratio"])

    if not face_records:
        violations.append(
            {
                "severity": "error",
                "code": "sheet_thickness_unmeasured",
                "message": "Could not measure sheet wall thickness from opposed face rays.",
                "value": None,
                "limit": min_t,
                "location": [0.0, 0.0, 0.0],
                "hint": "Ensure the part is a valid closed solid sheet body.",
            }
        )
        return {
            "nominal_sheet_thickness_mm": None,
            "thickness_p10_mm": None,
            "thickness_p90_mm": None,
            "non_uniform_ratio": None,
            "bend_count": 0,
            "min_bend_radius_mm": None,
        }, violations

    raw_vals: list[float] = []
    raw_weights: list[float] = []
    for rec in face_records:
        ts = rec["thicknesses"]
        w = rec["area"] / len(ts)
        for t in ts:
            raw_vals.append(t)
            raw_weights.append(w)

    nominal_t = _weighted_quantile(
        np.asarray(raw_vals, dtype=float),
        np.asarray(raw_weights, dtype=float),
        0.5,
    )

    skin_vals: list[float] = []
    skin_weights: list[float] = []
    for rec in face_records:
        ts = rec["thicknesses"]
        mean_t = sum(ts) / len(ts)
        # Cut-edge trim faces of a sheet are ~nominal_t wide and shoot lengthwise >> nominal_t.
        if rec["char_width"] <= 1.35 * nominal_t and mean_t > 2.0 * nominal_t:
            continue
        w = rec["area"] / len(ts)
        for t in ts:
            skin_vals.append(t)
            skin_weights.append(w)

    if not skin_vals:
        skin_vals = raw_vals
        skin_weights = raw_weights

    arr = np.asarray(skin_vals, dtype=float)
    weights = np.asarray(skin_weights, dtype=float)
    nominal_t = _weighted_quantile(arr, weights, 0.5)
    p10 = _weighted_quantile(arr, weights, 0.1)
    p90 = _weighted_quantile(arr, weights, 0.9)
    tol = max(0.2, tol_ratio * nominal_t)
    deviating = np.abs(arr - nominal_t) > tol
    dev_count = int(np.sum(deviating))
    non_uniform_ratio = float(np.sum(weights[deviating]) / max(float(np.sum(weights)), 1e-9))

    if nominal_t < min_t - 1e-3 or nominal_t > max_t + 1e-3:
        violations.append(
            {
                "severity": "error",
                "code": "sheet_thickness_out_of_range",
                "message": (
                    f"Nominal sheet thickness {nominal_t:.2f} mm is outside allowed range "
                    f"[{min_t:.2f}, {max_t:.2f}] mm."
                ),
                "value": round(nominal_t, 4),
                "limit": max_t if nominal_t > max_t else min_t,
                "location": [0.0, 0.0, 0.0],
                "hint": f"Use a standard sheet gauge between {min_t:.2f} and {max_t:.2f} mm.",
            }
        )

    if non_uniform_ratio > 0.20 and dev_count >= 3:
        violations.append(
            {
                "severity": "error",
                "code": "non_uniform_sheet_thickness",
                "message": (
                    f"Non-uniform wall thickness ({non_uniform_ratio:.0%} of samples deviate from "
                    f"nominal {nominal_t:.2f} mm; p10={p10:.2f}, p90={p90:.2f} mm)."
                ),
                "value": round(non_uniform_ratio, 4),
                "limit": 0.20,
                "location": [0.0, 0.0, 0.0],
                "hint": "Maintain uniform sheet thickness across base plates and flanges.",
            }
        )

    concave_bends = [c for c in cylinders if c.is_concave and 15.0 <= c.arc_deg <= 175.0]
    convex_bends = [c for c in cylinders if not c.is_concave and 15.0 <= c.arc_deg <= 175.0]
    detected_bends: list[_CylinderFeature] = []
    thickness_match_tol = max(0.25, 0.25 * nominal_t)

    for inner in concave_bends:
        paired = False
        for outer in convex_bends:
            if abs(float(np.dot(inner.axis_dir, outer.axis_dir))) < 0.995:
                continue
            diff = outer.axis_origin - inner.axis_origin
            perp = diff - float(np.dot(diff, inner.axis_dir)) * inner.axis_dir
            if float(np.linalg.norm(perp)) > 0.25:
                continue
            if outer.axial_max < inner.axial_min - 0.5 or inner.axial_max < outer.axial_min - 0.5:
                continue
            if abs(outer.radius - (inner.radius + nominal_t)) <= thickness_match_tol:
                paired = True
                break
        if paired:
            detected_bends.append(inner)

    min_bend_r_allowed = min_r_ratio * nominal_t
    bend_radii = [b.radius for b in detected_bends]
    for bend in detected_bends:
        if bend.radius < min_bend_r_allowed - 0.05:
            violations.append(
                {
                    "severity": "error",
                    "code": "undersized_bend_radius",
                    "message": (
                        f"Inner bend radius R{bend.radius:.2f} mm is smaller than minimum "
                        f"{min_r_ratio:.1f} * t ({min_bend_r_allowed:.2f} mm)."
                    ),
                    "value": round(bend.radius, 4),
                    "limit": round(min_bend_r_allowed, 4),
                    "location": _round_vec(bend.center),
                    "face_index": bend.face_index,
                    "hint": f"Increase inner bend radius to >= {min_bend_r_allowed:.2f} mm.",
                }
            )

    holes = [c for c in cylinders if c.is_concave and c.arc_deg >= 179.0]
    for hole in holes:
        for bend in detected_bends:
            req_dist = min_hole_ratio * nominal_t + bend.radius
            try:
                ext = BRepExtrema_DistShapeShape(hole.face_wrapped, bend.face_wrapped)
                if not ext.IsDone():
                    continue
                dist = float(ext.Value())
            except Exception:
                continue
            if dist < req_dist - 0.05:
                violations.append(
                    {
                        "severity": "warning",
                        "code": "hole_too_close_to_bend",
                        "message": (
                            f"Hole is {dist:.2f} mm from bend line; minimum recommended "
                            f"clearance (2*t + R) is {req_dist:.2f} mm."
                        ),
                        "value": round(dist, 4),
                        "limit": round(req_dist, 4),
                        "location": _round_vec(hole.center),
                        "face_index": hole.face_index,
                        "hint": f"Move hole edge at least {req_dist:.2f} mm away from the bend.",
                    }
                )

    metrics = {
        "nominal_sheet_thickness_mm": round(nominal_t, 4),
        "thickness_p10_mm": round(p10, 4),
        "thickness_p90_mm": round(p90, 4),
        "non_uniform_ratio": round(non_uniform_ratio, 4),
        "bend_count": len(detected_bends),
        "min_bend_radius_mm": round(min(bend_radii), 4) if bend_radii else None,
    }
    return metrics, violations


def check_dfm(
    shape: bd.Shape | None,
    process: str = "general",
    options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run exact B-Rep DFM manufacturability checks for general, cnc, fdm, or sheet_metal."""
    proc, thresholds = _resolve_thresholds(process, options)
    inspect_report = inspect_shape(shape)
    violations: list[dict[str, Any]] = []

    issues = set(inspect_report.get("issues") or [])
    if "no_solids" in issues:
        violations.append(
            {
                "severity": "error",
                "code": "no_solids",
                "message": "Shape contains no closed solid body to manufacture.",
                "value": 0,
                "limit": 1,
                "location": [0.0, 0.0, 0.0],
                "hint": "Ensure build_part() returns a single valid solid.",
            }
        )
    if "brep_invalid" in issues:
        violations.append(
            {
                "severity": "error",
                "code": "brep_invalid",
                "message": "Shape fails OCCT BRepCheck_Analyzer validity.",
                "value": False,
                "limit": True,
                "location": [0.0, 0.0, 0.0],
                "hint": "Fix self-intersecting faces, bad fillets, or degenerate booleans.",
            }
        )
    if "not_watertight" in issues and "no_solids" not in issues:
        violations.append(
            {
                "severity": "error",
                "code": "not_watertight",
                "message": "Shape has open shells or free edges and is not watertight.",
                "value": False,
                "limit": True,
                "location": [0.0, 0.0, 0.0],
                "hint": "Close all open shells into a watertight solid.",
            }
        )
    if "multiple_solids" in issues and proc != "assembly":
        violations.append(
            {
                "severity": "warning",
                "code": "multiple_solids",
                "message": (
                    f"Shape contains {inspect_report['solid_count']} separate solids; "
                    "single-part manufacturability expects 1 fused solid."
                ),
                "value": inspect_report["solid_count"],
                "limit": 1,
                "location": [0.0, 0.0, 0.0],
                "hint": "Fuse bodies with '+' or run check_dfm(process='assembly') for assemblies.",
            }
        )

    overlap_tol = float(thresholds.get("allowed_overlap_mm3", 1e-3))
    allowed_pairs = thresholds.get("allowed_pairs") if proc == "assembly" else None
    interference_report: dict[str, Any] | None = None
    if inspect_report["solid_count"] > 1 and shape is not None:
        interference_report = check_assembly_interference(
            shape,
            overlap_tol_mm3=overlap_tol,
            allowed_pairs=allowed_pairs,
        )
        for ov in interference_report.get("overlaps", []):
            violations.append(
                {
                    "severity": "error",
                    "code": "assembly_interference",
                    "message": (
                        f"Solids '{ov['pair'][0]}' and '{ov['pair'][1]}' interfere with "
                        f"overlap volume {ov['volume_mm3']:.4f} mm3 (limit {overlap_tol:.4f} mm3)."
                    ),
                    "value": ov["volume_mm3"],
                    "limit": overlap_tol,
                    "location": ov["location"],
                    "pair": ov["pair"],
                    "hint": "Adjust part placement or add mechanical clearance between parts.",
                }
            )
        for err_msg in interference_report.get("errors", []):
            violations.append(
                {
                    "severity": "error",
                    "code": "interference_check_error",
                    "message": f"Interference check could not complete cleanly: {err_msg}",
                    "value": None,
                    "limit": None,
                    "location": [0.0, 0.0, 0.0],
                    "hint": "Inspect part validity and clean B-Rep geometry before re-running.",
                }
            )

    base_metrics: dict[str, Any] = {
        "solid_count": inspect_report["solid_count"],
        "face_count": inspect_report["face_count"],
        "edge_count": inspect_report["edge_count"],
        "bbox_size_mm": inspect_report["bbox"]["size"],
        "min_wall_mm": None,
        "median_wall_mm": None,
        "wall_sample_count": 0,
    }
    if interference_report is not None:
        base_metrics["interference_count"] = interference_report["interference_count"]
        base_metrics["total_overlap_volume_mm3"] = interference_report["total_overlap_volume_mm3"]
        base_metrics["touching_pair_count"] = len(interference_report["touching_pairs"])
        base_metrics["allowed_fit_count"] = len(interference_report["allowed_fits"])
        base_metrics["part_count"] = interference_report["part_count"]

    if (
        proc == "assembly"
        or inspect_report["solid_count"] < 1
        or inspect_report["face_count"] < 1
        or shape is None
    ):
        err_n = sum(1 for v in violations if v["severity"] == "error")
        warn_n = sum(1 for v in violations if v["severity"] == "warning")
        info_n = sum(1 for v in violations if v["severity"] == "info")
        payload: dict[str, Any] = {
            "process": proc,
            "passed": err_n == 0,
            "summary": {"error_count": err_n, "warning_count": warn_n, "info_count": info_n},
            "thresholds": thresholds,
            "metrics": base_metrics,
            "violations": violations,
            "inspect_report": inspect_report,
        }
        if interference_report is not None:
            payload["interference"] = interference_report
        return payload

    copied_wrapped = BRepBuilderAPI_Copy(shape.wrapped, True, True).Shape()
    bbox_size = inspect_report["bbox"]["size"]
    diag = math.sqrt(sum(float(s) ** 2 for s in bbox_size))

    faces, face_map = _face_list_and_map(copied_wrapped)
    samples_by_face, vertices_by_face = _sample_face_points(copied_wrapped, faces, diag)
    edges_info, adjacent_pairs = _classify_manifold_edges(copied_wrapped, face_map)
    raycaster = _FaceRaycaster(faces, diag)

    min_wall_limit = float(thresholds["min_wall_mm"])
    all_thicknesses, min_wall_mm, median_wall_mm, thin_locs, face_records = _measure_wall_thickness(
        faces,
        samples_by_face,
        raycaster,
        adjacent_pairs,
        min_wall_limit,
    )
    base_metrics["min_wall_mm"] = min_wall_mm
    base_metrics["median_wall_mm"] = median_wall_mm
    base_metrics["wall_sample_count"] = len(all_thicknesses)

    if proc != "sheet_metal":
        for loc in thin_locs:
            violations.append(
                {
                    "severity": "error",
                    "code": "thin_wall",
                    "message": (
                        f"Wall thickness {loc['thickness_mm']:.2f} mm is below {proc} minimum "
                        f"{min_wall_limit:.2f} mm."
                    ),
                    "value": round(float(loc["thickness_mm"]), 4),
                    "limit": min_wall_limit,
                    "location": loc["location"],
                    "face_index": loc["face_index"],
                    "hint": f"Increase local wall thickness to >= {min_wall_limit:.2f} mm.",
                }
            )

    cylinders = _extract_cylinder_features(faces, vertices_by_face)
    if proc == "cnc":
        proc_metrics, proc_violations = _check_cnc(
            faces=faces,
            edges_info=edges_info,
            cylinders=cylinders,
            raycaster=raycaster,
            thresholds=thresholds,
        )
        base_metrics.update(proc_metrics)
        violations.extend(proc_violations)
    elif proc == "fdm":
        proc_metrics, proc_violations = _check_fdm(
            faces=faces,
            samples_by_face=samples_by_face,
            vertices_by_face=vertices_by_face,
            cylinders=cylinders,
            thresholds=thresholds,
        )
        base_metrics.update(proc_metrics)
        violations.extend(proc_violations)
    elif proc == "sheet_metal":
        proc_metrics, proc_violations = _check_sheet_metal(
            face_records=face_records,
            cylinders=cylinders,
            thresholds=thresholds,
        )
        base_metrics.update(proc_metrics)
        violations.extend(proc_violations)

    err_n = sum(1 for v in violations if v["severity"] == "error")
    warn_n = sum(1 for v in violations if v["severity"] == "warning")
    info_n = sum(1 for v in violations if v["severity"] == "info")

    result: dict[str, Any] = {
        "process": proc,
        "passed": err_n == 0,
        "summary": {
            "error_count": err_n,
            "warning_count": warn_n,
            "info_count": info_n,
        },
        "thresholds": thresholds,
        "metrics": base_metrics,
        "violations": violations,
        "inspect_report": inspect_report,
    }
    if interference_report is not None:
        result["interference"] = interference_report
    return result
