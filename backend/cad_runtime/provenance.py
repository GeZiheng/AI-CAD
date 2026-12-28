"""Code-as-Timeline `made_by` provenance tracking and B-Rep topology map extraction.

Pure geometry runtime module (zero dependency on `app.*` or web frameworks).
Tracks face/edge provenance across `step_xx_*` boundaries using OCCT `IsSame`
identity (`ShapeIndexedMap`) plus analytic geometric-signature
matching for split/modified/unified faces and edges.
"""

from __future__ import annotations

import functools
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import build123d as bd
from OCP.Bnd import Bnd_Box
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepGProp import BRepGProp, BRepGProp_Face
from OCP.BRepLib import BRepLib
from OCP.BRepTools import BRepTools
from OCP.collections import (
    IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeListMap,
)
from OCP.collections import (
    IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeIndexedMap,
)
from OCP.GeomAbs import (
    GeomAbs_BSplineCurve,
    GeomAbs_BSplineSurface,
    GeomAbs_Circle,
    GeomAbs_Cone,
    GeomAbs_Cylinder,
    GeomAbs_Ellipse,
    GeomAbs_G1,
    GeomAbs_Line,
    GeomAbs_Plane,
    GeomAbs_Sphere,
    GeomAbs_Torus,
)
from OCP.gp import gp_Pnt, gp_Vec
from OCP.GProp import GProp_GProps
from OCP.TopAbs import (
    TopAbs_EDGE,
    TopAbs_FACE,
    TopAbs_REVERSED,
    TopAbs_WIRE,
)
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopoDS import TopoDS, TopoDS_Edge, TopoDS_Face, TopoDS_Shape

from cad_runtime.helpers import extract_material_info

_G1_ORD = int(GeomAbs_G1)


@dataclass
class LeafPart:
    """Flattened leaf part entry shared by provenance and topology-preserving GLB export."""

    part_index: int
    label: str
    shape: bd.Shape
    color_rgba: tuple[float, float, float, float] | None = None
    material: dict[str, Any] | None = None


def _color_to_rgba(color: bd.Color | None) -> tuple[float, float, float, float] | None:
    if color is None:
        return None
    try:
        tup = tuple(color)
        if len(tup) == 4:
            return (float(tup[0]), float(tup[1]), float(tup[2]), float(tup[3]))
        if len(tup) == 3:
            return (float(tup[0]), float(tup[1]), float(tup[2]), 1.0)
    except Exception:
        pass
    try:
        q = color.wrapped
        rgb = q.GetRGB()
        return (float(rgb.Red()), float(rgb.Green()), float(rgb.Blue()), float(q.Alpha()))
    except Exception:
        return None


def collect_leaf_parts(shape: bd.Shape) -> list[LeafPart]:
    """Enumerate leaf parts of a single solid or Compound assembly in deterministic order."""
    leaves: list[LeafPart] = []

    def _walk(
        node: bd.Shape,
        inherited_color: tuple[float, float, float, float] | None,
        inherited_material: dict[str, Any] | None,
    ) -> None:
        children = list(getattr(node, "children", ()) or ())
        node_color = _color_to_rgba(getattr(node, "color", None)) or inherited_color
        node_material = extract_material_info(node) or inherited_material
        if children:
            for child in children:
                _walk(child, node_color, node_material)
            return
        try:
            wrapped = node.wrapped
        except AssertionError:
            return
        if wrapped is None or wrapped.IsNull():
            return
        idx = len(leaves)
        raw_label = str(getattr(node, "label", "") or "").strip()
        label = raw_label or (f"part_{idx + 1}" if idx > 0 else "part")
        leaves.append(
            LeafPart(
                part_index=idx,
                label=label,
                shape=node,
                color_rgba=node_color,
                material=node_material,
            )
        )

    _walk(shape, None, None)
    if len(leaves) == 1 and not str(getattr(leaves[0].shape, "label", "") or "").strip():
        leaves[0].label = str(getattr(shape, "label", "") or "").strip() or "part"
    return leaves


def _round_vec(vals: tuple[float, ...], digits: int = 4) -> list[float]:
    return [round(float(v), digits) for v in vals]


def _normalize_vec(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
    norm = math.sqrt(vx * vx + vy * vy + vz * vz)
    if norm <= 1e-12:
        return (0.0, 0.0, 0.0)
    return (vx / norm, vy / norm, vz / norm)


def _canonical_axis(vx: float, vy: float, vz: float) -> tuple[float, float, float]:
    """Sign-canonical unit axis vector (first non-zero component positive)."""
    ux, uy, uz = _normalize_vec(vx, vy, vz)
    for comp in (ux, uy, uz):
        if abs(comp) > 1e-6:
            if comp < 0:
                return (-ux, -uy, -uz)
            return (ux, uy, uz)
    return (ux, uy, uz)


def _shape_bbox(shape: TopoDS_Shape) -> tuple[float, float, float, float, float, float]:
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box, False)
    if box.IsVoid():
        return (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
    box.SetGap(0.0)
    cmin = box.CornerMin()
    cmax = box.CornerMax()
    return (
        float(cmin.X()),
        float(cmin.Y()),
        float(cmin.Z()),
        float(cmax.X()),
        float(cmax.Y()),
        float(cmax.Z()),
    )


def _bboxes_overlap(
    a: tuple[float, float, float, float, float, float],
    b: tuple[float, float, float, float, float, float],
    tol: float = 0.05,
) -> bool:
    return (
        a[0] <= b[3] + tol
        and b[0] <= a[3] + tol
        and a[1] <= b[4] + tol
        and b[1] <= a[4] + tol
        and a[2] <= b[5] + tol
        and b[2] <= a[5] + tol
    )


def _face_area_and_center(face: TopoDS_Face) -> tuple[float, tuple[float, float, float]]:
    props = GProp_GProps()
    BRepGProp.SurfaceProperties_s(face, props)
    area = max(0.0, float(props.Mass()))
    c = props.CentreOfMass()
    return area, (float(c.X()), float(c.Y()), float(c.Z()))


def _edge_length_and_points(
    edge: TopoDS_Edge,
) -> tuple[
    float,
    tuple[float, float, float],
    tuple[float, float, float],
    tuple[float, float, float],
]:
    props = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, props)
    length = max(0.0, float(props.Mass()))
    adaptor = BRepAdaptor_Curve(edge)
    u0 = float(adaptor.FirstParameter())
    u1 = float(adaptor.LastParameter())
    p0 = adaptor.Value(u0)
    pm = adaptor.Value(0.5 * (u0 + u1))
    p1 = adaptor.Value(u1)
    return (
        length,
        (float(p0.X()), float(p0.Y()), float(p0.Z())),
        (float(pm.X()), float(pm.Y()), float(pm.Z())),
        (float(p1.X()), float(p1.Y()), float(p1.Z())),
    )


def _face_outward_normal_at_mid_uv(face: TopoDS_Face) -> tuple[float, float, float] | None:
    try:
        umin, umax, vmin, vmax = BRepTools.UVBounds_s(face)
        u = 0.5 * (umin + umax)
        v = 0.5 * (vmin + vmax)
        gface = BRepGProp_Face(face)
        pt = gp_Pnt()
        vec = gp_Vec()
        gface.Normal(u, v, pt, vec)
        if vec.Magnitude() > 1e-12:
            return _normalize_vec(vec.X(), vec.Y(), vec.Z())
    except Exception:
        pass
    return None


def _analyze_face_geometry(face: TopoDS_Face) -> tuple[str, dict[str, Any]]:
    adaptor = BRepAdaptor_Surface(face, True)
    stype = adaptor.GetType()
    is_rev = face.Orientation() == TopAbs_REVERSED

    if stype == GeomAbs_Plane:
        pln = adaptor.Plane()
        d = pln.Axis().Direction()
        loc = pln.Location()
        nx, ny, nz = float(d.X()), float(d.Y()), float(d.Z())
        if is_rev:
            nx, ny, nz = -nx, -ny, -nz
        nx, ny, nz = _normalize_vec(nx, ny, nz)
        return "plane", {
            "normal": _round_vec((nx, ny, nz)),
            "origin_mm": _round_vec((loc.X(), loc.Y(), loc.Z())),
        }

    if stype == GeomAbs_Cylinder:
        cyl = adaptor.Cylinder()
        ax = cyl.Axis()
        loc = ax.Location()
        d = ax.Direction()
        radius = float(cyl.Radius())
        # Check if inward-facing (hole/concave) by comparing outward face normal with radial vector
        is_hole = is_rev
        try:
            umin, umax, vmin, vmax = BRepTools.UVBounds_s(face)
            u = 0.5 * (umin + umax)
            v = 0.5 * (vmin + vmax)
            gface = BRepGProp_Face(face)
            pt = gp_Pnt()
            nvec = gp_Vec()
            gface.Normal(u, v, pt, nvec)
            # Vector from axis point to surface point
            dx, dy, dz = pt.X() - loc.X(), pt.Y() - loc.Y(), pt.Z() - loc.Z()
            ax_d = (float(d.X()), float(d.Y()), float(d.Z()))
            proj = dx * ax_d[0] + dy * ax_d[1] + dz * ax_d[2]
            rx, ry, rz = dx - proj * ax_d[0], dy - proj * ax_d[1], dz - proj * ax_d[2]
            if nvec.Magnitude() > 1e-12:
                dot = rx * nvec.X() + ry * nvec.Y() + rz * nvec.Z()
                is_hole = dot < 0.0
        except Exception:
            pass
        return "cylinder", {
            "axis": _round_vec(_canonical_axis(d.X(), d.Y(), d.Z())),
            "origin_mm": _round_vec((loc.X(), loc.Y(), loc.Z())),
            "radius_mm": round(radius, 4),
            "diameter_mm": round(radius * 2.0, 4),
            "is_hole": bool(is_hole),
        }

    if stype == GeomAbs_Cone:
        cone = adaptor.Cone()
        ax = cone.Axis()
        loc = ax.Location()
        d = ax.Direction()
        return "cone", {
            "axis": _round_vec(_canonical_axis(d.X(), d.Y(), d.Z())),
            "origin_mm": _round_vec((loc.X(), loc.Y(), loc.Z())),
            "radius_mm": round(float(cone.RefRadius()), 4),
            "semi_angle_deg": round(math.degrees(abs(float(cone.SemiAngle()))), 4),
        }

    if stype == GeomAbs_Sphere:
        sph = adaptor.Sphere()
        c = sph.Location()
        r = float(sph.Radius())
        return "sphere", {
            "center_mm": _round_vec((c.X(), c.Y(), c.Z())),
            "radius_mm": round(r, 4),
            "diameter_mm": round(r * 2.0, 4),
        }

    if stype == GeomAbs_Torus:
        tor = adaptor.Torus()
        ax = tor.Axis()
        loc = ax.Location()
        d = ax.Direction()
        return "torus", {
            "axis": _round_vec(_canonical_axis(d.X(), d.Y(), d.Z())),
            "origin_mm": _round_vec((loc.X(), loc.Y(), loc.Z())),
            "major_radius_mm": round(float(tor.MajorRadius()), 4),
            "minor_radius_mm": round(float(tor.MinorRadius()), 4),
        }

    if stype == GeomAbs_BSplineSurface:
        return "bspline", {}

    return "other", {}


def _analyze_edge_geometry(edge: TopoDS_Edge) -> tuple[str, dict[str, Any]]:
    adaptor = BRepAdaptor_Curve(edge)
    ctype = adaptor.GetType()

    if ctype == GeomAbs_Line:
        line = adaptor.Line()
        d = line.Direction()
        return "line", {
            "direction": _round_vec(_canonical_axis(d.X(), d.Y(), d.Z())),
        }

    if ctype == GeomAbs_Circle:
        circ = adaptor.Circle()
        c = circ.Location()
        d = circ.Axis().Direction()
        r = float(circ.Radius())
        span = abs(float(adaptor.LastParameter()) - float(adaptor.FirstParameter()))
        return "circle", {
            "center_mm": _round_vec((c.X(), c.Y(), c.Z())),
            "axis": _round_vec(_canonical_axis(d.X(), d.Y(), d.Z())),
            "radius_mm": round(r, 4),
            "diameter_mm": round(r * 2.0, 4),
            "is_full_circle": bool(abs(span - 2.0 * math.pi) < 1e-2),
        }

    if ctype == GeomAbs_Ellipse:
        ell = adaptor.Ellipse()
        c = ell.Location()
        return "ellipse", {
            "center_mm": _round_vec((c.X(), c.Y(), c.Z())),
            "major_radius_mm": round(float(ell.MajorRadius()), 4),
            "minor_radius_mm": round(float(ell.MinorRadius()), 4),
        }

    if ctype == GeomAbs_BSplineCurve:
        return "bspline", {}

    return "other", {}


@dataclass(frozen=True)
class _FaceSig:
    surface_type: str
    bbox: tuple[float, float, float, float, float, float]
    # Plane: (nx, ny, nz, signed_offset)
    plane_params: tuple[float, float, float, float] | None = None
    # Cylinder / Cone / Torus: (ax, ay, az, ox, oy, oz, radius)
    axis_params: tuple[float, float, float, float, float, float, float] | None = None
    # Sphere: (cx, cy, cz, radius)
    sphere_params: tuple[float, float, float, float] | None = None


def _face_signature(face: TopoDS_Face) -> _FaceSig:
    bbox = _shape_bbox(face)
    adaptor = BRepAdaptor_Surface(face, True)
    stype = adaptor.GetType()

    if stype == GeomAbs_Plane:
        pln = adaptor.Plane()
        d = pln.Axis().Direction()
        loc = pln.Location()
        nx, ny, nz = _canonical_axis(d.X(), d.Y(), d.Z())
        offset = nx * loc.X() + ny * loc.Y() + nz * loc.Z()
        return _FaceSig("plane", bbox, plane_params=(nx, ny, nz, offset))

    if stype == GeomAbs_Cylinder:
        cyl = adaptor.Cylinder()
        ax = cyl.Axis()
        d = ax.Direction()
        loc = ax.Location()
        ux, uy, uz = _canonical_axis(d.X(), d.Y(), d.Z())
        return _FaceSig(
            "cylinder",
            bbox,
            axis_params=(
                ux,
                uy,
                uz,
                float(loc.X()),
                float(loc.Y()),
                float(loc.Z()),
                float(cyl.Radius()),
            ),
        )

    if stype == GeomAbs_Cone:
        cone = adaptor.Cone()
        ax = cone.Axis()
        d = ax.Direction()
        loc = ax.Location()
        ux, uy, uz = _canonical_axis(d.X(), d.Y(), d.Z())
        return _FaceSig(
            "cone",
            bbox,
            axis_params=(
                ux,
                uy,
                uz,
                float(loc.X()),
                float(loc.Y()),
                float(loc.Z()),
                float(cone.RefRadius()),
            ),
        )

    if stype == GeomAbs_Torus:
        tor = adaptor.Torus()
        ax = tor.Axis()
        d = ax.Direction()
        loc = ax.Location()
        ux, uy, uz = _canonical_axis(d.X(), d.Y(), d.Z())
        return _FaceSig(
            "torus",
            bbox,
            axis_params=(
                ux,
                uy,
                uz,
                float(loc.X()),
                float(loc.Y()),
                float(loc.Z()),
                float(tor.MajorRadius()),
            ),
        )

    if stype == GeomAbs_Sphere:
        sph = adaptor.Sphere()
        c = sph.Location()
        return _FaceSig(
            "sphere",
            bbox,
            sphere_params=(float(c.X()), float(c.Y()), float(c.Z()), float(sph.Radius())),
        )

    return _FaceSig("other", bbox)


def _point_to_axis_dist(
    px: float,
    py: float,
    pz: float,
    ox: float,
    oy: float,
    oz: float,
    ux: float,
    uy: float,
    uz: float,
) -> float:
    dx, dy, dz = px - ox, py - oy, pz - oz
    proj = dx * ux + dy * uy + dz * uz
    rx, ry, rz = dx - proj * ux, dy - proj * uy, dz - proj * uz
    return math.sqrt(rx * rx + ry * ry + rz * rz)


def _face_sigs_match(a: _FaceSig, b: _FaceSig) -> bool:
    if a.surface_type != b.surface_type:
        return False
    if not _bboxes_overlap(a.bbox, b.bbox, tol=0.05):
        return False

    if a.plane_params is not None and b.plane_params is not None:
        dot = (
            a.plane_params[0] * b.plane_params[0]
            + a.plane_params[1] * b.plane_params[1]
            + a.plane_params[2] * b.plane_params[2]
        )
        return abs(dot) > 0.9999 and abs(a.plane_params[3] - b.plane_params[3]) < 0.05

    if a.axis_params is not None and b.axis_params is not None:
        dot = (
            a.axis_params[0] * b.axis_params[0]
            + a.axis_params[1] * b.axis_params[1]
            + a.axis_params[2] * b.axis_params[2]
        )
        if abs(dot) <= 0.9995:
            return False
        if abs(a.axis_params[6] - b.axis_params[6]) > 0.05:
            return False
        dist = _point_to_axis_dist(
            a.axis_params[3],
            a.axis_params[4],
            a.axis_params[5],
            b.axis_params[3],
            b.axis_params[4],
            b.axis_params[5],
            b.axis_params[0],
            b.axis_params[1],
            b.axis_params[2],
        )
        return dist < 0.05

    if a.sphere_params is not None and b.sphere_params is not None:
        dist = math.sqrt(
            (a.sphere_params[0] - b.sphere_params[0]) ** 2
            + (a.sphere_params[1] - b.sphere_params[1]) ** 2
            + (a.sphere_params[2] - b.sphere_params[2]) ** 2
        )
        return dist < 0.05 and abs(a.sphere_params[3] - b.sphere_params[3]) < 0.05

    return False


@dataclass(frozen=True)
class _EdgeSig:
    curve_type: str
    bbox: tuple[float, float, float, float, float, float]
    line_params: tuple[float, float, float, float, float, float] | None = None
    circle_params: tuple[float, float, float, float, float, float, float] | None = None


def _edge_signature(edge: TopoDS_Edge) -> _EdgeSig:
    bbox = _shape_bbox(edge)
    adaptor = BRepAdaptor_Curve(edge)
    ctype = adaptor.GetType()

    if ctype == GeomAbs_Line:
        line = adaptor.Line()
        d = line.Direction()
        loc = line.Location()
        ux, uy, uz = _canonical_axis(d.X(), d.Y(), d.Z())
        return _EdgeSig(
            "line",
            bbox,
            line_params=(ux, uy, uz, float(loc.X()), float(loc.Y()), float(loc.Z())),
        )

    if ctype == GeomAbs_Circle:
        circ = adaptor.Circle()
        c = circ.Location()
        d = circ.Axis().Direction()
        ux, uy, uz = _canonical_axis(d.X(), d.Y(), d.Z())
        return _EdgeSig(
            "circle",
            bbox,
            circle_params=(
                ux,
                uy,
                uz,
                float(c.X()),
                float(c.Y()),
                float(c.Z()),
                float(circ.Radius()),
            ),
        )

    return _EdgeSig("other", bbox)


def _edge_sigs_match(a: _EdgeSig, b: _EdgeSig) -> bool:
    if a.curve_type != b.curve_type:
        return False
    if not _bboxes_overlap(a.bbox, b.bbox, tol=0.05):
        return False

    if a.line_params is not None and b.line_params is not None:
        dot = (
            a.line_params[0] * b.line_params[0]
            + a.line_params[1] * b.line_params[1]
            + a.line_params[2] * b.line_params[2]
        )
        if abs(dot) <= 0.9995:
            return False
        dist = _point_to_axis_dist(
            a.line_params[3],
            a.line_params[4],
            a.line_params[5],
            b.line_params[3],
            b.line_params[4],
            b.line_params[5],
            b.line_params[0],
            b.line_params[1],
            b.line_params[2],
        )
        return dist < 0.05

    if a.circle_params is not None and b.circle_params is not None:
        dot = (
            a.circle_params[0] * b.circle_params[0]
            + a.circle_params[1] * b.circle_params[1]
            + a.circle_params[2] * b.circle_params[2]
        )
        if abs(dot) <= 0.9995:
            return False
        if abs(a.circle_params[6] - b.circle_params[6]) > 0.05:
            return False
        dist = math.sqrt(
            (a.circle_params[3] - b.circle_params[3]) ** 2
            + (a.circle_params[4] - b.circle_params[4]) ** 2
            + (a.circle_params[5] - b.circle_params[5]) ** 2
        )
        return dist < 0.05

    return False


@dataclass
class _ProvenanceRecord:
    created_by: str
    modified_by: list[str] = field(default_factory=list)


class ProvenanceTracker:
    """Wraps `step_xx_*` functions during `build_part()` to record face/edge lineage."""

    def __init__(self, timeline_steps: list[dict[str, Any]]) -> None:
        self._step_meta_by_name: dict[str, dict[str, Any]] = {
            str(s["name"]): dict(s) for s in timeline_steps
        }
        self.executed_steps: list[str] = []
        self._face_map = ShapeIndexedMap()
        self._face_records: dict[int, _ProvenanceRecord] = {}
        self._face_sigs: list[tuple[_FaceSig, _ProvenanceRecord]] = []

        self._edge_map = ShapeIndexedMap()
        self._edge_records: dict[int, _ProvenanceRecord] = {}
        self._edge_sigs: list[tuple[_EdgeSig, _ProvenanceRecord]] = []

    def wrap_namespace(self, namespace: dict[str, Any]) -> None:
        """Instrument all top-level `step_*` callables in the script namespace."""
        for name, obj in list(namespace.items()):
            if name.startswith("step_") and callable(obj):
                namespace[name] = self._wrap_step(name, obj)

    def _wrap_step(self, step_name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        @functools.wraps(fn)
        def _traced(*args: Any, **kwargs: Any) -> Any:
            result = fn(*args, **kwargs)
            self.record_step_output(step_name, result)
            return result

        return _traced

    def record_step_output(self, step_name: str, result: Any) -> None:
        """Record all faces and edges produced or modified by `step_name`."""
        if step_name not in self.executed_steps:
            self.executed_steps.append(step_name)

        shapes = self._extract_shapes(result)
        for wrapped in shapes:
            fmap = ShapeIndexedMap()
            TopExp.MapShapes_s(wrapped, TopAbs_FACE, fmap)
            for idx in range(1, fmap.Extent() + 1):
                face = TopoDS.Face(fmap.FindKey(idx))
                existing_idx = self._face_map.FindIndex(face)
                if existing_idx > 0:
                    continue
                sig = _face_signature(face)
                prior = self._match_face_sig(sig)
                if prior is not None:
                    mods = list(prior.modified_by)
                    if step_name not in mods:
                        mods.append(step_name)
                    rec = _ProvenanceRecord(created_by=prior.created_by, modified_by=mods)
                else:
                    rec = _ProvenanceRecord(created_by=step_name, modified_by=[step_name])
                new_idx = self._face_map.Add(face)
                self._face_records[new_idx] = rec
                self._face_sigs.append((sig, rec))

            emap = ShapeIndexedMap()
            TopExp.MapShapes_s(wrapped, TopAbs_EDGE, emap)
            for idx in range(1, emap.Extent() + 1):
                edge = TopoDS.Edge(emap.FindKey(idx))
                if BRep_Tool.Degenerated_s(edge):
                    continue
                existing_idx = self._edge_map.FindIndex(edge)
                if existing_idx > 0:
                    continue
                esig = _edge_signature(edge)
                prior_e = self._match_edge_sig(esig)
                if prior_e is not None:
                    mods = list(prior_e.modified_by)
                    if step_name not in mods:
                        mods.append(step_name)
                    erec = _ProvenanceRecord(created_by=prior_e.created_by, modified_by=mods)
                else:
                    erec = _ProvenanceRecord(created_by=step_name, modified_by=[step_name])
                new_idx = self._edge_map.Add(edge)
                self._edge_records[new_idx] = erec
                self._edge_sigs.append((esig, erec))

    def _extract_shapes(self, obj: Any) -> list[TopoDS_Shape]:
        if isinstance(obj, bd.Shape):
            try:
                w = obj.wrapped
            except AssertionError:
                return []
            return [w] if (w is not None and not w.IsNull()) else []
        if isinstance(obj, TopoDS_Shape):
            return [obj] if not obj.IsNull() else []
        if isinstance(obj, (list, tuple)):
            out: list[TopoDS_Shape] = []
            for item in obj:
                out.extend(self._extract_shapes(item))
            return out
        return []

    def _match_face_sig(self, sig: _FaceSig) -> _ProvenanceRecord | None:
        # Search in reverse so the most recent matching surface state wins
        for prev_sig, rec in reversed(self._face_sigs):
            if _face_sigs_match(sig, prev_sig):
                return rec
        return None

    def _match_edge_sig(self, sig: _EdgeSig) -> _ProvenanceRecord | None:
        for prev_sig, rec in reversed(self._edge_sigs):
            if _edge_sigs_match(sig, prev_sig):
                return rec
        return None

    def _format_made_by(self, rec: _ProvenanceRecord | None) -> dict[str, Any] | None:
        if rec is None:
            return None
        primary_step = rec.created_by
        meta = self._step_meta_by_name.get(primary_step) or {}
        last_step = rec.modified_by[-1] if rec.modified_by else primary_step
        last_meta = self._step_meta_by_name.get(last_step) or {}

        # Merge PARAMS keys from creator and any modifying steps (preserving order)
        params_used: list[str] = []
        for sname in [primary_step, *rec.modified_by]:
            smeta = self._step_meta_by_name.get(sname) or {}
            for pkey in smeta.get("params_used") or []:
                if pkey not in params_used:
                    params_used.append(pkey)

        return {
            "step": primary_step,
            "created_by": primary_step,
            "last_modified_by": last_step,
            "modified_by": list(rec.modified_by),
            "lineno": meta.get("lineno"),
            "end_lineno": meta.get("end_lineno"),
            "last_lineno": last_meta.get("lineno"),
            "params_used": params_used,
            "doc": meta.get("doc", ""),
        }

    def lookup_face(self, face: TopoDS_Face) -> dict[str, Any] | None:
        idx = self._face_map.FindIndex(face)
        if idx > 0:
            return self._format_made_by(self._face_records[idx])
        sig = _face_signature(face)
        return self._format_made_by(self._match_face_sig(sig))

    def lookup_edge(self, edge: TopoDS_Edge) -> dict[str, Any] | None:
        idx = self._edge_map.FindIndex(edge)
        if idx > 0:
            return self._format_made_by(self._edge_records[idx])
        sig = _edge_signature(edge)
        return self._format_made_by(self._match_edge_sig(sig))


def _classify_edge(
    edge: TopoDS_Edge,
    adj_faces: list[TopoDS_Face],
) -> str:
    if len(adj_faces) == 0:
        return "boundary"
    if len(adj_faces) == 1:
        return "boundary"
    if len(adj_faces) > 2:
        return "nonmanifold"
    f1, f2 = adj_faces[0], adj_faces[1]
    if f1.IsSame(f2):
        return "seam"
    try:
        cont = BRep_Tool.Continuity_s(edge, f1, f2)
        if int(cont) >= _G1_ORD:
            return "tangent"
    except Exception:
        pass
    return "feature"


def build_topology_map(
    shape: bd.Shape,
    *,
    tracker: ProvenanceTracker | None = None,
    timeline_steps: list[dict[str, Any]] | None = None,
    params_meta: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build deterministic face/edge topology map with geometry, inner loops, and `made_by`."""
    leaves = collect_leaf_parts(shape)

    parts_out: list[dict[str, Any]] = []
    faces_out: list[dict[str, Any]] = []
    edges_out: list[dict[str, Any]] = []

    step_faces: dict[str, list[str]] = {}
    step_created_faces: dict[str, list[str]] = {}
    step_edges: dict[str, list[str]] = {}

    global_face_ord = 0
    global_edge_ord = 0
    mapped_faces = 0
    mapped_edges = 0

    for leaf in leaves:
        wrapped = leaf.shape.wrapped
        try:
            BRepLib.EncodeRegularity_s(wrapped)
        except Exception:
            pass

        fmap = ShapeIndexedMap()
        TopExp.MapShapes_s(wrapped, TopAbs_FACE, fmap)

        emap = ShapeIndexedMap()
        TopExp.MapShapes_s(wrapped, TopAbs_EDGE, emap)

        edge_to_faces = ShapeListMap()
        TopExp.MapShapesAndAncestors_s(wrapped, TopAbs_EDGE, TopAbs_FACE, edge_to_faces)

        # Assign deterministic global IDs for this leaf's faces and non-degenerate edges
        local_face_id: dict[int, str] = {}
        local_face_obj: dict[int, TopoDS_Face] = {}
        for f_idx in range(1, fmap.Extent() + 1):
            global_face_ord += 1
            fid = f"F{global_face_ord}"
            local_face_id[f_idx] = fid
            local_face_obj[f_idx] = TopoDS.Face(fmap.FindKey(f_idx))

        local_edge_id: dict[int, str] = {}
        local_edge_obj: dict[int, TopoDS_Edge] = {}
        local_edge_adj_fids: dict[int, list[str]] = {}
        for e_idx in range(1, emap.Extent() + 1):
            edge = TopoDS.Edge(emap.FindKey(e_idx))
            if BRep_Tool.Degenerated_s(edge):
                continue
            global_edge_ord += 1
            eid = f"E{global_edge_ord}"
            local_edge_id[e_idx] = eid
            local_edge_obj[e_idx] = edge

            adj_faces: list[TopoDS_Face] = []
            adj_fids: list[str] = []
            if edge_to_faces.Contains(edge):
                flist = edge_to_faces.FindFromKey(edge)
                for fshape in flist:
                    fobj = TopoDS.Face(fshape)
                    adj_faces.append(fobj)
                    fi = fmap.FindIndex(fobj)
                    if fi > 0:
                        fid = local_face_id[fi]
                        if fid not in adj_fids:
                            adj_fids.append(fid)
            local_edge_adj_fids[e_idx] = adj_fids

            edge_class = _classify_edge(edge, adj_faces)
            length_mm, start_mm, mid_mm, end_mm = _edge_length_and_points(edge)
            curve_type, curve_geom = _analyze_edge_geometry(edge)
            made_by = tracker.lookup_edge(edge) if tracker is not None else None
            if made_by is not None:
                mapped_edges += 1
                step_edges.setdefault(made_by["step"], []).append(eid)

            edges_out.append(
                {
                    "id": eid,
                    "ordinal": global_edge_ord,
                    "part_index": leaf.part_index,
                    "part_label": leaf.label,
                    "local_ordinal": e_idx,
                    "curve_type": curve_type,
                    "edge_class": edge_class,
                    "length_mm": round(length_mm, 4),
                    "start_mm": _round_vec(start_mm),
                    "midpoint_mm": _round_vec(mid_mm),
                    "end_mm": _round_vec(end_mm),
                    "geometry": curve_geom,
                    "adjacent_face_ids": adj_fids,
                    "made_by": made_by,
                    "polyline_range": None,
                }
            )

        # Build faces with inner-loop aggregation
        part_face_ids: list[str] = []
        for f_idx in range(1, fmap.Extent() + 1):
            face = local_face_obj[f_idx]
            fid = local_face_id[f_idx]
            part_face_ids.append(fid)

            area_mm2, center_mm = _face_area_and_center(face)
            bbox = _shape_bbox(face)
            surface_type, surf_geom = _analyze_face_geometry(face)
            made_by = tracker.lookup_face(face) if tracker is not None else None
            if made_by is not None:
                mapped_faces += 1
                step_created_faces.setdefault(made_by["created_by"], []).append(fid)
                for sname in made_by["modified_by"]:
                    step_faces.setdefault(sname, []).append(fid)

            # Extract inner loops (wires other than the outer wire)
            inner_loops: list[dict[str, Any]] = []
            try:
                outer_wire = BRepTools.OuterWire_s(face)
            except Exception:
                outer_wire = None

            wexp = TopExp_Explorer(face, TopAbs_WIRE)
            while wexp.More():
                wire = TopoDS.Wire(wexp.Current())
                wexp.Next()
                if outer_wire is not None and wire.IsSame(outer_wire):
                    continue
                loop_eids: list[str] = []
                loop_adj_fids: list[str] = []
                loop_circles: list[tuple[tuple[float, float, float], float]] = []
                eexp = TopExp_Explorer(wire, TopAbs_EDGE)
                while eexp.More():
                    e = TopoDS.Edge(eexp.Current())
                    eexp.Next()
                    if BRep_Tool.Degenerated_s(e):
                        continue
                    ei = emap.FindIndex(e)
                    if ei in local_edge_id:
                        eid = local_edge_id[ei]
                        if eid not in loop_eids:
                            loop_eids.append(eid)
                        for afid in local_edge_adj_fids.get(ei, ()):
                            if afid != fid and afid not in loop_adj_fids:
                                loop_adj_fids.append(afid)
                    adaptor = BRepAdaptor_Curve(e)
                    if adaptor.GetType() == GeomAbs_Circle:
                        circ = adaptor.Circle()
                        c = circ.Location()
                        loop_circles.append(
                            ((float(c.X()), float(c.Y()), float(c.Z())), float(circ.Radius()))
                        )
                if not loop_eids:
                    continue
                wbbox = _shape_bbox(wire)
                wcenter = (
                    0.5 * (wbbox[0] + wbbox[3]),
                    0.5 * (wbbox[1] + wbbox[4]),
                    0.5 * (wbbox[2] + wbbox[5]),
                )
                is_circular = False
                diameter_mm: float | None = None
                if loop_circles and len(loop_circles) == len(loop_eids):
                    c0, r0 = loop_circles[0]
                    if all(
                        abs(r - r0) < 0.02
                        and math.sqrt(
                            (c[0] - c0[0]) ** 2 + (c[1] - c0[1]) ** 2 + (c[2] - c0[2]) ** 2
                        )
                        < 0.02
                        for c, r in loop_circles
                    ):
                        is_circular = True
                        wcenter = c0
                        diameter_mm = round(r0 * 2.0, 4)
                inner_loops.append(
                    {
                        "edge_ids": loop_eids,
                        "adjacent_face_ids": loop_adj_fids,
                        "center_mm": _round_vec(wcenter),
                        "is_circular": is_circular,
                        "diameter_mm": diameter_mm,
                    }
                )

            faces_out.append(
                {
                    "id": fid,
                    "ordinal": int(fid[1:]),
                    "part_index": leaf.part_index,
                    "part_label": leaf.label,
                    "local_ordinal": f_idx,
                    "surface_type": surface_type,
                    "area_mm2": round(area_mm2, 4),
                    "center_mm": _round_vec(center_mm),
                    "bbox_mm": {
                        "min": _round_vec(bbox[:3]),
                        "max": _round_vec(bbox[3:]),
                    },
                    "geometry": surf_geom,
                    "inner_loops": inner_loops,
                    "made_by": made_by,
                    "mesh_range": None,
                }
            )

        parts_out.append(
            {
                "part_index": leaf.part_index,
                "label": leaf.label,
                "color_rgba": _round_vec(leaf.color_rgba) if leaf.color_rgba else None,
                "material": leaf.material,
                "face_count": len(part_face_ids),
                "edge_count": len(local_edge_id),
            }
        )

    # Timeline steps summary for fast step-to-topology highlighting
    steps_summary: list[dict[str, Any]] = []
    for step in timeline_steps or []:
        sname = str(step["name"])
        steps_summary.append(
            {
                "name": sname,
                "lineno": step.get("lineno"),
                "end_lineno": step.get("end_lineno"),
                "params_used": list(step.get("params_used") or []),
                "doc": step.get("doc", ""),
                "executed": bool(tracker and sname in tracker.executed_steps),
                "created_face_ids": step_created_faces.get(sname, []),
                "touched_face_ids": step_faces.get(sname, []),
                "edge_ids": step_edges.get(sname, []),
            }
        )

    total_faces = len(faces_out)
    total_edges = len(edges_out)
    return {
        "schema_version": "1.0",
        "unit": "mm",
        "summary": {
            "part_count": len(parts_out),
            "face_count": total_faces,
            "edge_count": total_edges,
            "mapped_face_count": mapped_faces,
            "mapped_edge_count": mapped_edges,
            "mapped_face_ratio": round(mapped_faces / total_faces, 4) if total_faces else 0.0,
            "tracked_steps": list(tracker.executed_steps) if tracker is not None else [],
        },
        "parts": parts_out,
        "steps": steps_summary,
        "params": params_meta or {},
        "faces": faces_out,
        "edges": edges_out,
    }


def query_topology_element(
    topology_map: dict[str, Any],
    element_id: str,
) -> dict[str, Any]:
    """Resolve a picked face/edge ID (e.g. 'F12' or 'E5') into rich edit context."""
    target = element_id.strip().upper()
    faces_by_id = {f["id"]: f for f in topology_map.get("faces") or []}
    edges_by_id = {e["id"]: e for e in topology_map.get("edges") or []}
    params_meta = topology_map.get("params") or {}

    if target in faces_by_id:
        face = faces_by_id[target]
        made_by = face.get("made_by") or {}
        related_params = {
            k: params_meta[k] for k in (made_by.get("params_used") or []) if k in params_meta
        }
        # Enrich inner loops with their wall faces' made_by steps
        enriched_loops: list[dict[str, Any]] = []
        for loop in face.get("inner_loops") or []:
            wall_steps: list[str] = []
            for afid in loop.get("adjacent_face_ids") or []:
                af = faces_by_id.get(afid)
                astep = (af or {}).get("made_by", {}).get("step") if af else None
                if astep and astep not in wall_steps:
                    wall_steps.append(astep)
            enriched_loops.append({**loop, "wall_steps": wall_steps})
        return {
            "kind": "face",
            "element": face,
            "made_by": made_by or None,
            "related_params": related_params,
            "inner_loops": enriched_loops,
        }

    if target in edges_by_id:
        edge = edges_by_id[target]
        made_by = edge.get("made_by") or {}
        related_params = {
            k: params_meta[k] for k in (made_by.get("params_used") or []) if k in params_meta
        }
        adj_faces = [
            {
                "id": fid,
                "surface_type": faces_by_id[fid]["surface_type"],
                "made_by_step": (faces_by_id[fid].get("made_by") or {}).get("step"),
            }
            for fid in (edge.get("adjacent_face_ids") or [])
            if fid in faces_by_id
        ]
        return {
            "kind": "edge",
            "element": edge,
            "made_by": made_by or None,
            "related_params": related_params,
            "adjacent_faces": adj_faces,
        }

    raise KeyError(f"Topology element not found: {element_id!r}")
