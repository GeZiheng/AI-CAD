"""B-Rep cleanup, XCAF STEP AP242/AP214 export with assembly metadata, and GLB/STL tessellation."""

from __future__ import annotations

import json
import math
import struct
from pathlib import Path
from typing import Any

import build123d as bd
import numpy as np
from OCP.APIHeaderSection import APIHeaderSection_MakeHeader
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.BRepTools import BRepTools
from OCP.collections import (
    IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as EdgeFaceMap,
)
from OCP.collections import (
    IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as ShapeIndexedMap,
)
from OCP.collections import Sequence_TDF_Label
from OCP.GCPnts import GCPnts_TangentialDeflection, GCPnts_UniformDeflection
from OCP.gp import gp_Pnt, gp_Vec
from OCP.IFSelect import IFSelect_RetDone
from OCP.Interface import Interface_Static
from OCP.Message import Message, Message_Gravity
from OCP.ShapeUpgrade import ShapeUpgrade_UnifySameDomain
from OCP.STEPCAFControl import STEPCAFControl_Reader, STEPCAFControl_Writer
from OCP.STEPControl import STEPControl_AsIs
from OCP.TCollection import TCollection_ExtendedString, TCollection_HAsciiString
from OCP.TDataStd import TDataStd_Name
from OCP.TDF import TDF_Label
from OCP.TDocStd import TDocStd_Document
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SOLID
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.TopoDS import TopoDS, TopoDS_Edge, TopoDS_Face
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_ColorType, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

from cad_runtime.helpers import copy_shape_metadata, extract_animations, extract_material_info
from cad_runtime.provenance import collect_leaf_parts

_SCHEMA_MAP = {
    "AP214": "AP214",
    "AP242": "AP242DIS",
    "AP242DIS": "AP242DIS",
}


def _silence_occt_messenger() -> None:
    messenger = Message.DefaultMessenger_s()
    for printer in messenger.Printers():
        printer.SetTraceLevel(Message_Gravity.Message_Fail)


def _unify_leaf_shape(shape: bd.Shape) -> tuple[bd.Shape, list[str]]:
    """Run ShapeUpgrade_UnifySameDomain on a leaf shape while preserving placement & metadata."""
    warnings: list[str] = []
    orig_solids = list(shape.solids())
    orig_vol = sum(s.volume for s in orig_solids)
    if not orig_solids or orig_vol <= 0:
        raise ValueError("Cannot unify an empty or non-positive-volume shape.")

    try:
        orig_loc = shape.wrapped.Location()
        has_loc = not orig_loc.IsIdentity()
        local_wrapped = (
            shape.wrapped.Located(TopLoc_Location()) if has_loc else shape.wrapped
        )

        upgrader = ShapeUpgrade_UnifySameDomain(local_wrapped, True, True, True)
        upgrader.Build()
        unified_wrapped = upgrader.Shape()
        if unified_wrapped.IsNull() or not BRepCheck_Analyzer(unified_wrapped).IsValid():
            warnings.append("unify_failed_validity_fallback_to_original")
            return shape, warnings

        if has_loc:
            unified_wrapped = unified_wrapped.Located(orig_loc)

        unified_shape: bd.Shape = (
            bd.Solid(unified_wrapped) if len(orig_solids) == 1 else bd.Compound(unified_wrapped)
        )
        new_solids = list(unified_shape.solids())
        new_vol = sum(s.volume for s in new_solids)
        if len(new_solids) != len(orig_solids):
            warnings.append("unify_changed_solid_count_fallback_to_original")
            return shape, warnings
        if abs(new_vol - orig_vol) / max(orig_vol, 1e-9) > 1e-3:
            warnings.append("unify_changed_volume_fallback_to_original")
            return shape, warnings

        copy_shape_metadata(shape, unified_shape)
        return unified_shape, warnings
    except Exception as exc:
        warnings.append(f"unify_exception_fallback_to_original: {exc}")
        return shape, warnings


def unify_and_validate(shape: bd.Shape) -> tuple[bd.Shape, list[str]]:
    """Merge coplanar/collinear faces & edges per leaf solid while preserving assembly hierarchy."""
    children = list(getattr(shape, "children", ()) or ())
    if not children:
        return _unify_leaf_shape(shape)

    warnings: list[str] = []
    unified_children: list[bd.Shape] = []
    for child in children:
        unified_child, child_warnings = unify_and_validate(child)
        unified_children.append(unified_child)
        warnings.extend(child_warnings)

    rebuilt = bd.Compound(children=unified_children, label=getattr(shape, "label", "") or "")
    node_loc = getattr(shape, "location", None)
    if node_loc is not None and not node_loc.wrapped.IsIdentity():
        rebuilt = node_loc * rebuilt
    copy_shape_metadata(shape, rebuilt)
    return rebuilt, warnings


def _resolve_referred_label(label: TDF_Label) -> TDF_Label:
    if label.IsNull():
        return label
    if XCAFDoc_ShapeTool.IsReference_s(label):
        referred = TDF_Label()
        if XCAFDoc_ShapeTool.GetReferredShape_s(label, referred) and not referred.IsNull():
            return referred
    return label


def _create_xcaf_document(shape: bd.Shape) -> tuple[TDocStd_Document, dict[str, int]]:
    """Build an XCAF document in millimeters preserving hierarchy, names, colors, and materials."""
    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    XCAFApp_Application.GetApplication_s().InitDocument(doc)
    XCAFDoc_DocumentTool.SetLengthUnit_s(doc, 0.001)  # 1 mm = 0.001 m

    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    color_tool = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    mat_tool = XCAFDoc_DocumentTool.MaterialTool_s(doc.Main())
    shape_tool.SetAutoNaming_s(True)

    material_cache: dict[tuple[str, float], TDF_Label] = {}
    stats = {"named_nodes": 0, "colored_nodes": 0, "material_nodes": 0}

    def _get_or_add_material(info: dict[str, Any]) -> TDF_Label:
        name = str(info["name"])
        density_kg_m3 = info.get("density_kg_m3")
        density_g_cm3 = (
            float(density_kg_m3) / 1000.0
            if isinstance(density_kg_m3, (int, float)) and density_kg_m3 > 0
            else 0.0
        )
        key = (name, round(density_g_cm3, 6))
        cached = material_cache.get(key)
        if cached is not None:
            return cached
        mat_label = mat_tool.AddMaterial(
            TCollection_HAsciiString(name),
            TCollection_HAsciiString(str(info.get("family") or "")),
            density_g_cm3,
            TCollection_HAsciiString("density"),
            TCollection_HAsciiString("MASS_DENSITY_MEASURE"),
        )
        material_cache[key] = mat_label
        return mat_label

    def _apply_metadata(
        node: bd.Shape,
        node_label: TDF_Label,
        *,
        is_leaf: bool,
        inherited_color: bd.Color | None,
        inherited_material: dict[str, Any] | None,
    ) -> None:
        if node_label.IsNull():
            return
        referred = _resolve_referred_label(node_label)

        name = str(getattr(node, "label", "") or "").strip()
        if name:
            ext_name = TCollection_ExtendedString(name, True)
            TDataStd_Name.Set_s(node_label, ext_name)
            if not referred.IsNull() and referred != node_label:
                TDataStd_Name.Set_s(referred, ext_name)
            stats["named_nodes"] += 1

        eff_color = getattr(node, "color", None) or (inherited_color if is_leaf else None)
        if eff_color is not None:
            color_tool.SetColor(node_label, eff_color.wrapped, XCAFDoc_ColorType.XCAFDoc_ColorGen)
            if not referred.IsNull() and referred != node_label:
                color_tool.SetColor(
                    referred, eff_color.wrapped, XCAFDoc_ColorType.XCAFDoc_ColorGen
                )
            if is_leaf and isinstance(node, bd.Compound) and not node.children:
                exp = TopExp_Explorer(node.wrapped, TopAbs_SOLID)
                while exp.More():
                    sub_lbl = shape_tool.AddSubShape(referred, exp.Current())
                    if not sub_lbl.IsNull():
                        color_tool.SetColor(
                            sub_lbl, eff_color.wrapped, XCAFDoc_ColorType.XCAFDoc_ColorSurf
                        )
                    exp.Next()
            stats["colored_nodes"] += 1

        eff_material = extract_material_info(node) or (inherited_material if is_leaf else None)
        if eff_material is not None and (is_leaf or extract_material_info(node) is not None):
            mat_label = _get_or_add_material(eff_material)
            target_lbl = referred if not referred.IsNull() else node_label
            mat_tool.SetMaterial(target_lbl, mat_label)
            if target_lbl != node_label:
                mat_tool.SetMaterial(node_label, mat_label)
            stats["material_nodes"] += 1

    def _add_node(
        node: bd.Shape,
        parent_label: TDF_Label | None,
        inherited_color: bd.Color | None,
        inherited_material: dict[str, Any] | None,
    ) -> None:
        try:
            wrapped = node.wrapped
        except AssertionError:
            return
        if wrapped is None or wrapped.IsNull():
            return

        children = list(getattr(node, "children", ()) or ())
        is_leaf = not children

        if parent_label is None:
            node_label = shape_tool.AddShape(wrapped, False)
        else:
            resolved_parent = _resolve_referred_label(parent_label)
            if resolved_parent.IsNull():
                return
            node_label = shape_tool.AddComponent(resolved_parent, wrapped)

        if node_label.IsNull():
            return

        next_color = getattr(node, "color", None) or inherited_color
        next_material = extract_material_info(node) or inherited_material
        _apply_metadata(
            node,
            node_label,
            is_leaf=is_leaf,
            inherited_color=inherited_color,
            inherited_material=inherited_material,
        )

        if children:
            for child in children:
                _add_node(child, node_label, next_color, next_material)

    _add_node(shape, None, None, None)
    shape_tool.UpdateAssemblies()
    return doc, stats


def _extract_step_materials_by_label(step_path: Path) -> dict[str, dict[str, Any]]:
    """Read XCAF material definitions from a STEP file keyed by part/assembly label name."""
    _silence_occt_messenger()
    reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    reader.SetMatMode(True)
    if reader.ReadFile(str(step_path)) != IFSelect_RetDone:
        return {}

    doc = TDocStd_Document(TCollection_ExtendedString("XmlOcaf"))
    XCAFApp_Application.GetApplication_s().InitDocument(doc)
    if not reader.Transfer(doc):
        return {}

    shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())

    def _find_attr(lbl: TDF_Label, guid: Any, attr: Any) -> bool:
        # OCP's FindAttribute segfaults when the attribute is absent; check IsAttribute first.
        return (
            (not lbl.IsNull())
            and bool(lbl.IsAttribute(guid))
            and bool(lbl.FindAttribute(guid, attr))
        )

    def _label_name(lbl: TDF_Label) -> str:
        attr = TDataStd_Name()
        if _find_attr(lbl, TDataStd_Name.GetID_s(), attr):
            return str(attr.Get().ToExtString()).strip()
        return ""

    def _read_material(lbl: TDF_Label) -> dict[str, Any] | None:
        from OCP.TDataStd import TDataStd_TreeNode
        from OCP.XCAFDoc import XCAFDoc, XCAFDoc_Material

        node = TDataStd_TreeNode()
        if not _find_attr(lbl, XCAFDoc.MaterialRefGUID_s(), node) or not node.HasFather():
            return None
        mat_lbl = node.Father().Label()
        mat_attr = XCAFDoc_Material()
        if not _find_attr(mat_lbl, XCAFDoc_Material.GetID_s(), mat_attr):
            return None

        name_h = mat_attr.GetName()
        desc_h = mat_attr.GetDescription()
        density = float(mat_attr.GetDensity())
        mat_name = name_h.ToCString() if name_h and not name_h.IsEmpty() else ""
        if not mat_name:
            return None
        density_kg_m3 = round(density * 1000.0, 4) if density > 0 else None
        return {
            "name": mat_name,
            "density_kg_m3": density_kg_m3,
            "family": (desc_h.ToCString() if desc_h and not desc_h.IsEmpty() else None),
        }

    materials_by_name: dict[str, dict[str, Any]] = {}
    all_labels = Sequence_TDF_Label()
    shape_tool.GetShapes(all_labels)
    for idx in range(1, all_labels.Length() + 1):
        lbl = all_labels.Value(idx)
        mat_info = _read_material(lbl)
        if mat_info is not None:
            lname = _label_name(lbl)
            if lname:
                materials_by_name[lname] = mat_info

        if XCAFDoc_ShapeTool.IsAssembly_s(lbl):
            comps = Sequence_TDF_Label()
            XCAFDoc_ShapeTool.GetComponents_s(lbl, comps, False)
            for c_idx in range(1, comps.Length() + 1):
                comp = comps.Value(c_idx)
                ref = _resolve_referred_label(comp)
                c_mat = _read_material(comp) or _read_material(ref)
                if c_mat is not None:
                    cname = _label_name(comp) or _label_name(ref)
                    if cname:
                        materials_by_name[cname] = c_mat

    return materials_by_name


def read_step_with_metadata(step_path: Path) -> bd.Shape:
    """Import a STEP file via build123d and enrich nodes with XCAF materials when present."""
    step_path = Path(step_path)
    shape = bd.import_step(step_path)
    materials_by_name = _extract_step_materials_by_label(step_path)
    if not materials_by_name:
        return shape

    def _attach(node: bd.Shape) -> None:
        lbl = str(getattr(node, "label", "") or "").strip()
        if lbl and lbl in materials_by_name and extract_material_info(node) is None:
            node._ai_cad_material = dict(materials_by_name[lbl])
        for child in getattr(node, "children", ()) or ():
            _attach(child)

    _attach(shape)
    return shape


def export_step(
    shape: bd.Shape,
    output_path: Path,
    schema: str = "AP242",
    *,
    already_unified: bool = False,
) -> dict[str, Any]:
    """Unify topology per leaf, verify BRepCheck, and export XCAF STEP in millimeters."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    occt_schema = _SCHEMA_MAP.get(schema.upper(), "AP242DIS")

    if already_unified:
        clean_shape, warnings = shape, []
    else:
        clean_shape, warnings = unify_and_validate(shape)
    if not BRepCheck_Analyzer(clean_shape.wrapped).IsValid():
        raise ValueError("Shape failed BRepCheck_Analyzer before STEP export.")

    _silence_occt_messenger()
    doc, meta_stats = _create_xcaf_document(clean_shape)

    # Construct STEPCAFControl_Writer BEFORE setting Interface_Static parameters,
    # because its constructor initializes default STEP translator parameters.
    writer = STEPCAFControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    Interface_Static.SetCVal_s("write.step.schema", occt_schema)
    Interface_Static.SetIVal_s("write.stepcaf.subshapes.name", 1)
    writer.SetNameMode(True)
    writer.SetColorMode(True)
    writer.SetMaterialMode(True)
    writer.SetLayerMode(False)

    if not writer.Transfer(doc, STEPControl_AsIs):
        raise RuntimeError(f"STEP XCAF transfer failed for {output_path}.")

    model = writer.ChangeWriter().Model()
    header = APIHeaderSection_MakeHeader(model)
    if header.IsDone():
        if getattr(clean_shape, "label", ""):
            header.SetName(TCollection_HAsciiString(clean_shape.label))
        header.SetOriginatingSystem(TCollection_HAsciiString("ai-cad"))
        header.Apply(model)

    status = writer.Write(str(output_path))
    if status != IFSelect_RetDone or not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError(f"STEP export failed for {output_path} (status={status}).")

    return {
        "path": str(output_path),
        "schema": occt_schema,
        "unit": "MM",
        "bytes": output_path.stat().st_size,
        "warnings": warnings,
        "metadata": meta_stats,
    }


def _extract_face_triangles(
    face: TopoDS_Face,
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Extract (positions Nx3 float32, normals Nx3 float32, indices Mx3 uint32) for one face."""
    loc = TopLoc_Location()
    tri = BRep_Tool.Triangulation_s(face, loc)
    if tri is None:
        return None
    n_nodes = int(tri.NbNodes())
    n_tris = int(tri.NbTriangles())
    if n_nodes < 3 or n_tris < 1:
        return None

    trsf = loc.Transformation()
    is_identity = loc.IsIdentity()
    is_reversed = face.Orientation() == TopAbs_REVERSED
    try:
        if trsf.ScaleFactor() < 0:
            is_reversed = not is_reversed
    except Exception:
        pass

    positions = np.empty((n_nodes, 3), dtype=np.float32)
    for i in range(1, n_nodes + 1):
        p = tri.Node(i)
        if not is_identity:
            p = p.Transformed(trsf)
        positions[i - 1] = (p.X(), p.Y(), p.Z())

    indices = np.empty((n_tris, 3), dtype=np.uint32)
    for i in range(1, n_tris + 1):
        t = tri.Triangle(i)
        n1, n2, n3 = t.Get()
        if is_reversed:
            indices[i - 1] = (n1 - 1, n3 - 1, n2 - 1)
        else:
            indices[i - 1] = (n1 - 1, n2 - 1, n3 - 1)

    normals = np.zeros((n_nodes, 3), dtype=np.float32)
    has_exact_normals = False
    if tri.HasUVNodes():
        try:
            gface = BRepGProp_Face(face)
            pt = gp_Pnt()
            nvec = gp_Vec()
            valid_count = 0
            for i in range(1, n_nodes + 1):
                uv = tri.UVNode(i)
                gface.Normal(uv.X(), uv.Y(), pt, nvec)
                mag = nvec.Magnitude()
                if mag > 1e-12:
                    normals[i - 1] = (nvec.X() / mag, nvec.Y() / mag, nvec.Z() / mag)
                    valid_count += 1
            has_exact_normals = valid_count > 0
        except Exception:
            has_exact_normals = False

    if not has_exact_normals:
        v0 = positions[indices[:, 0]]
        v1 = positions[indices[:, 1]]
        v2 = positions[indices[:, 2]]
        fn = np.cross(v1 - v0, v2 - v0)
        for tri_idx in range(n_tris):
            nrm = fn[tri_idx]
            normals[indices[tri_idx, 0]] += nrm
            normals[indices[tri_idx, 1]] += nrm
            normals[indices[tri_idx, 2]] += nrm
        lengths = np.linalg.norm(normals, axis=1, keepdims=True)
        safe = np.where(lengths > 1e-12, lengths, 1.0)
        normals = (normals / safe).astype(np.float32)
    else:
        # Fill any degenerate UV normal slots with unit Z fallback
        lengths = np.linalg.norm(normals, axis=1)
        zero_mask = lengths <= 1e-6
        if np.any(zero_mask):
            normals[zero_mask] = (0.0, 0.0, 1.0)

    return positions, normals, indices.reshape(-1)


def _compute_adaptive_linear_deflection(shape: bd.Shape, base_linear: float) -> float:
    """Scale linear deflection down for small parts so curves stay smooth."""
    base = max(float(base_linear), 1e-4)
    try:
        bb = shape.bounding_box()
        diag = math.sqrt(bb.size.X**2 + bb.size.Y**2 + bb.size.Z**2)
        if math.isfinite(diag) and diag > 1e-6:
            return min(base, max(diag * 5e-4, 1e-4))
    except Exception:
        pass
    return base


def _extract_edge_polyline(
    edge: TopoDS_Edge,
    linear_deflection: float,
    angular_deflection: float = 0.08,
    edge_face_map: EdgeFaceMap | None = None,
) -> np.ndarray | None:
    """Return Nx3 float32 polyline points along a B-Rep edge.

    Prefers the `PolygonOnTriangulation` generated by `BRepMesh_IncrementalMesh` on an
    adjacent face so displayed B-Rep edges share exact boundary vertices with the shaded
    triangle mesh (zero chord mismatch). Falls back to 3D edge polygon, then
    `GCPnts_TangentialDeflection` (constraining both angular and linear deflection).
    """
    if edge_face_map is not None and edge_face_map.Contains(edge):
        best_pts: list[tuple[float, float, float]] | None = None
        for adj in edge_face_map.FindFromKey(edge):
            try:
                face = TopoDS.Face(adj)
                floc = TopLoc_Location()
                tri = BRep_Tool.Triangulation_s(face, floc)
                if tri is None:
                    continue
                pot = BRep_Tool.PolygonOnTriangulation_s(edge, tri, floc)
                if pot is None or int(pot.NbNodes()) < 2:
                    continue
                if best_pts is not None and int(pot.NbNodes()) <= len(best_pts):
                    continue
                trsf = floc.Transformation()
                is_id = floc.IsIdentity()
                node_indices = pot.Nodes()
                pts_face: list[tuple[float, float, float]] = []
                for idx in range(node_indices.Lower(), node_indices.Upper() + 1):
                    p = tri.Node(int(node_indices.Value(idx)))
                    if not is_id:
                        p = p.Transformed(trsf)
                    pts_face.append((float(p.X()), float(p.Y()), float(p.Z())))
                if len(pts_face) >= 2:
                    best_pts = pts_face
            except Exception:
                continue
        if best_pts is not None:
            return np.asarray(best_pts, dtype=np.float32)

    eloc = TopLoc_Location()
    poly = BRep_Tool.Polygon3D_s(edge, eloc)
    if poly is not None and int(poly.NbNodes()) >= 2:
        trsf = eloc.Transformation()
        is_id = eloc.IsIdentity()
        nodes = poly.Nodes()
        pts: list[tuple[float, float, float]] = []
        for idx in range(nodes.Lower(), nodes.Upper() + 1):
            p = nodes.Value(idx)
            if not is_id:
                p = p.Transformed(trsf)
            pts.append((float(p.X()), float(p.Y()), float(p.Z())))
        if len(pts) >= 2:
            return np.asarray(pts, dtype=np.float32)

    eff_linear = max(float(linear_deflection), 1e-4)
    eff_angular = max(float(angular_deflection), 0.02)
    try:
        adaptor = BRepAdaptor_Curve(edge)
        t_disc = GCPnts_TangentialDeflection(adaptor, eff_angular, eff_linear)
        if int(t_disc.NbPoints()) >= 2:
            pts = []
            for idx in range(1, int(t_disc.NbPoints()) + 1):
                p = t_disc.Value(idx)
                pts.append((float(p.X()), float(p.Y()), float(p.Z())))
            return np.asarray(pts, dtype=np.float32)
        u_disc = GCPnts_UniformDeflection(adaptor, eff_linear)
        if u_disc.IsDone() and int(u_disc.NbPoints()) >= 2:
            pts = []
            for idx in range(1, int(u_disc.NbPoints()) + 1):
                p = u_disc.Value(idx)
                pts.append((float(p.X()), float(p.Y()), float(p.Z())))
            return np.asarray(pts, dtype=np.float32)
        u0 = float(adaptor.FirstParameter())
        u1 = float(adaptor.LastParameter())
        if math.isfinite(u0) and math.isfinite(u1):
            p0 = adaptor.Value(u0)
            p1 = adaptor.Value(u1)
            return np.asarray(
                [(p0.X(), p0.Y(), p0.Z()), (p1.X(), p1.Y(), p1.Z())],
                dtype=np.float32,
            )
    except Exception:
        return None
    return None


def _pack_glb(gltf_json: dict[str, Any], bin_blob: bytes) -> bytes:
    """Pack a glTF 2.0 JSON dict and binary buffer into a spec-compliant .glb byte stream."""
    json_bytes = json.dumps(gltf_json, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    json_pad = (4 - (len(json_bytes) % 4)) % 4
    if json_pad:
        json_bytes += b" " * json_pad

    bin_pad = (4 - (len(bin_blob) % 4)) % 4
    if bin_pad:
        bin_blob += b"\x00" * bin_pad

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    json_chunk = struct.pack("<II", len(json_bytes), 0x4E4F534A) + json_bytes
    bin_chunk = struct.pack("<II", len(bin_blob), 0x004E4942) + bin_blob
    return header + json_chunk + bin_chunk


def _axis_angle_to_quat(
    axis: tuple[float, float, float], angle_deg: float
) -> tuple[float, float, float, float]:
    half = math.radians(angle_deg) * 0.5
    s = math.sin(half)
    c = math.cos(half)
    return (axis[0] * s, axis[1] * s, axis[2] * s, c)


def _rotate_vec_by_quat(
    v: tuple[float, float, float], q: tuple[float, float, float, float]
) -> tuple[float, float, float]:
    qx, qy, qz, qw = q
    vx, vy, vz = v
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    return (
        vx + qw * tx + (qy * tz - qz * ty),
        vy + qw * ty + (qz * tx - qx * tz),
        vz + qw * tz + (qx * ty - qy * tx),
    )


def _pivots_close(a: tuple[float, float, float], b: tuple[float, float, float]) -> bool:
    return (
        abs(a[0] - b[0]) <= 1e-6
        and abs(a[1] - b[1]) <= 1e-6
        and abs(a[2] - b[2]) <= 1e-6
    )


def export_topology_glb(
    shape: bd.Shape,
    output_path: Path,
    *,
    topology_map: dict[str, Any] | None = None,
    linear_deflection: float = 0.05,
    angular_deflection: float = 0.08,
) -> dict[str, Any]:
    """Export a topology-preserving glTF 2.0 binary (.glb) in mm and populate mesh ranges.

    Each leaf part emits:
      - One triangle mesh (`mode=4`) with contiguous index slices per B-Rep face and
        `extras.ai_cad.face_ranges = [[global_face_ordinal, first_index, index_count], ...]`.
      - One edge polyline mesh (`mode=1` LINES) with contiguous vertex slices per B-Rep edge
        and `extras.ai_cad.edge_ranges = [[edge_ord, first_vertex, vertex_count, cls], ...]`.
    When rigid-body animation clips are attached via `attach_animation()`, each leaf part's
    face and edge meshes are grouped under a shared pivot node and standard glTF 2.0
    `animations` channels/samplers are emitted so both solid faces and B-Rep edges animate
    together at 60fps.
    """
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    leaves = collect_leaf_parts(shape)
    anim_clips = extract_animations(shape)
    has_animations = bool(anim_clips)

    # Determine per-label pivot node position when animations are attached
    pivot_by_label: dict[str, tuple[float, float, float]] = {}
    multi_pivot_labels: set[str] = set()
    if has_animations:
        for clip in anim_clips:
            for track in clip["tracks"]:
                lbl = str(track["target"])
                piv = tuple(float(v) for v in track.get("pivot") or (0.0, 0.0, 0.0))
                if lbl not in pivot_by_label:
                    pivot_by_label[lbl] = (piv[0], piv[1], piv[2])
                elif not _pivots_close(pivot_by_label[lbl], (piv[0], piv[1], piv[2])):
                    multi_pivot_labels.add(lbl)
        for lbl in multi_pivot_labels:
            pivot_by_label[lbl] = (0.0, 0.0, 0.0)

    faces_by_ord: dict[int, dict[str, Any]] = {}
    edges_by_ord: dict[int, dict[str, Any]] = {}
    if topology_map is not None:
        faces_by_ord = {int(f["ordinal"]): f for f in (topology_map.get("faces") or [])}
        edges_by_ord = {int(e["ordinal"]): e for e in (topology_map.get("edges") or [])}

    bin_chunks = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    scene_root_nodes: list[int] = []
    nodes_by_label: dict[str, list[int]] = {}
    materials: list[dict[str, Any]] = []

    def _append_buffer(raw: bytes, target: int | None = None) -> int:
        pad = (4 - (len(bin_chunks) % 4)) % 4
        if pad:
            bin_chunks.extend(b"\x00" * pad)
        offset = len(bin_chunks)
        bin_chunks.extend(raw)
        bv: dict[str, Any] = {
            "buffer": 0,
            "byteOffset": offset,
            "byteLength": len(raw),
        }
        if target is not None:
            bv["target"] = target
        buffer_views.append(bv)
        return len(buffer_views) - 1

    # Shared dark material for B-Rep edge polylines
    edge_mat_idx = len(materials)
    materials.append(
        {
            "name": "ai_cad_edge_material",
            "pbrMetallicRoughness": {
                "baseColorFactor": [0.12, 0.14, 0.18, 1.0],
                "metallicFactor": 0.0,
                "roughnessFactor": 1.0,
            },
        }
    )

    global_face_ord = 0
    global_edge_ord = 0
    total_triangles = 0
    total_edge_segments = 0

    for leaf in leaves:
        wrapped = leaf.shape.wrapped
        leaf_linear = _compute_adaptive_linear_deflection(leaf.shape, linear_deflection)
        BRepTools.Clean_s(wrapped)
        BRepMesh_IncrementalMesh(wrapped, leaf_linear, False, angular_deflection, True)

        fmap = ShapeIndexedMap()
        TopExp.MapShapes_s(wrapped, TopAbs_FACE, fmap)

        emap = ShapeIndexedMap()
        TopExp.MapShapes_s(wrapped, TopAbs_EDGE, emap)

        ef_map = EdgeFaceMap()
        TopExp.MapShapesAndAncestors_s(wrapped, TopAbs_EDGE, TopAbs_FACE, ef_map)

        # Build part triangle buffer
        pos_parts: list[np.ndarray] = []
        nrm_parts: list[np.ndarray] = []
        idx_parts: list[np.ndarray] = []
        face_ranges: list[list[int]] = []
        vert_offset = 0
        idx_offset = 0

        tri_mesh_idx = len(meshes)

        for f_idx in range(1, fmap.Extent() + 1):
            global_face_ord += 1
            face = TopoDS.Face(fmap.FindKey(f_idx))
            extracted = _extract_face_triangles(face)
            if extracted is None:
                face_ranges.append([global_face_ord, idx_offset, 0])
                if global_face_ord in faces_by_ord:
                    faces_by_ord[global_face_ord]["mesh_range"] = {
                        "mesh_index": tri_mesh_idx,
                        "primitive_index": 0,
                        "first_index": idx_offset,
                        "index_count": 0,
                    }
                continue

            pos, nrm, idx = extracted
            shifted_idx = idx + np.uint32(vert_offset)
            count = int(shifted_idx.size)
            pos_parts.append(pos)
            nrm_parts.append(nrm)
            idx_parts.append(shifted_idx)
            face_ranges.append([global_face_ord, idx_offset, count])
            if global_face_ord in faces_by_ord:
                faces_by_ord[global_face_ord]["mesh_range"] = {
                    "mesh_index": tri_mesh_idx,
                    "primitive_index": 0,
                    "first_index": idx_offset,
                    "index_count": count,
                }
            vert_offset += int(pos.shape[0])
            idx_offset += count

        leaf_face_node_idx: int | None = None
        if pos_parts:
            all_pos = np.ascontiguousarray(np.vstack(pos_parts), dtype=np.float32)
            all_nrm = np.ascontiguousarray(np.vstack(nrm_parts), dtype=np.float32)
            all_idx = np.ascontiguousarray(np.concatenate(idx_parts), dtype=np.uint32)
            total_triangles += int(all_idx.size // 3)

            pos_bv = _append_buffer(all_pos.tobytes(), target=34962)
            nrm_bv = _append_buffer(all_nrm.tobytes(), target=34962)
            idx_bv = _append_buffer(all_idx.tobytes(), target=34963)

            pos_acc = len(accessors)
            accessors.append(
                {
                    "bufferView": pos_bv,
                    "componentType": 5126,  # FLOAT
                    "count": int(all_pos.shape[0]),
                    "type": "VEC3",
                    "min": [float(v) for v in all_pos.min(axis=0)],
                    "max": [float(v) for v in all_pos.max(axis=0)],
                }
            )
            nrm_acc = len(accessors)
            accessors.append(
                {
                    "bufferView": nrm_bv,
                    "componentType": 5126,
                    "count": int(all_nrm.shape[0]),
                    "type": "VEC3",
                }
            )
            idx_acc = len(accessors)
            accessors.append(
                {
                    "bufferView": idx_bv,
                    "componentType": 5125,  # UNSIGNED_INT
                    "count": int(all_idx.size),
                    "type": "SCALAR",
                }
            )

            rgba = list(leaf.color_rgba) if leaf.color_rgba else [0.72, 0.75, 0.78, 1.0]
            mat_idx = len(materials)
            mat_def: dict[str, Any] = {
                "name": f"{leaf.label}_material",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [round(float(c), 4) for c in rgba],
                    "metallicFactor": 0.25,
                    "roughnessFactor": 0.55,
                },
            }
            if rgba[3] < 0.999:
                mat_def["alphaMode"] = "BLEND"
            materials.append(mat_def)

            meshes.append(
                {
                    "name": leaf.label,
                    "primitives": [
                        {
                            "attributes": {"POSITION": pos_acc, "NORMAL": nrm_acc},
                            "indices": idx_acc,
                            "material": mat_idx,
                            "mode": 4,
                        }
                    ],
                    "extras": {
                        "ai_cad": {
                            "kind": "part_faces",
                            "part_index": leaf.part_index,
                            "part_label": leaf.label,
                            "face_ranges": face_ranges,
                        }
                    },
                }
            )
            leaf_face_node_idx = len(nodes)
            nodes.append(
                {
                    "name": f"{leaf.label}__faces" if has_animations else leaf.label,
                    "mesh": tri_mesh_idx,
                }
            )

        # Build part B-Rep edge polylines (mode=1 LINES)
        edge_seg_parts: list[np.ndarray] = []
        edge_ranges: list[list[Any]] = []
        edge_v_offset = 0
        edge_mesh_idx = len(meshes)

        for e_idx in range(1, emap.Extent() + 1):
            edge = TopoDS.Edge(emap.FindKey(e_idx))
            if BRep_Tool.Degenerated_s(edge):
                continue
            global_edge_ord += 1
            poly = _extract_edge_polyline(
                edge,
                leaf_linear,
                angular_deflection=angular_deflection,
                edge_face_map=ef_map,
            )
            edge_cls = (
                str(edges_by_ord[global_edge_ord].get("edge_class", "feature"))
                if global_edge_ord in edges_by_ord
                else "feature"
            )
            if poly is None or poly.shape[0] < 2:
                edge_ranges.append([global_edge_ord, edge_v_offset, 0, edge_cls])
                if global_edge_ord in edges_by_ord:
                    edges_by_ord[global_edge_ord]["polyline_range"] = {
                        "mesh_index": edge_mesh_idx,
                        "primitive_index": 0,
                        "first_vertex": edge_v_offset,
                        "vertex_count": 0,
                    }
                continue

            # Expand polyline [p0, p1, p2] -> LINES segments [p0, p1, p1, p2]
            segs = np.empty(((poly.shape[0] - 1) * 2, 3), dtype=np.float32)
            segs[0::2] = poly[:-1]
            segs[1::2] = poly[1:]
            vcount = int(segs.shape[0])
            edge_seg_parts.append(segs)
            edge_ranges.append([global_edge_ord, edge_v_offset, vcount, edge_cls])
            if global_edge_ord in edges_by_ord:
                edges_by_ord[global_edge_ord]["polyline_range"] = {
                    "mesh_index": edge_mesh_idx,
                    "primitive_index": 0,
                    "first_vertex": edge_v_offset,
                    "vertex_count": vcount,
                }
            edge_v_offset += vcount

        leaf_edge_node_idx: int | None = None
        if edge_seg_parts:
            all_edge_pts = np.ascontiguousarray(np.vstack(edge_seg_parts), dtype=np.float32)
            total_edge_segments += int(all_edge_pts.shape[0] // 2)
            ebv = _append_buffer(all_edge_pts.tobytes(), target=34962)
            eacc = len(accessors)
            accessors.append(
                {
                    "bufferView": ebv,
                    "componentType": 5126,
                    "count": int(all_edge_pts.shape[0]),
                    "type": "VEC3",
                    "min": [float(v) for v in all_edge_pts.min(axis=0)],
                    "max": [float(v) for v in all_edge_pts.max(axis=0)],
                }
            )
            meshes.append(
                {
                    "name": f"{leaf.label}__edges",
                    "primitives": [
                        {
                            "attributes": {"POSITION": eacc},
                            "material": edge_mat_idx,
                            "mode": 1,
                        }
                    ],
                    "extras": {
                        "ai_cad": {
                            "kind": "part_edges",
                            "part_index": leaf.part_index,
                            "part_label": leaf.label,
                            "edge_ranges": edge_ranges,
                        }
                    },
                }
            )
            leaf_edge_node_idx = len(nodes)
            nodes.append({"name": f"{leaf.label}__edges", "mesh": edge_mesh_idx})

        child_mesh_nodes = [
            idx for idx in (leaf_face_node_idx, leaf_edge_node_idx) if idx is not None
        ]
        if not has_animations:
            scene_root_nodes.extend(child_mesh_nodes)
        elif child_mesh_nodes:
            piv = pivot_by_label.get(leaf.label, (0.0, 0.0, 0.0))
            if not _pivots_close(piv, (0.0, 0.0, 0.0)):
                offset_node_idx = len(nodes)
                nodes.append(
                    {
                        "name": f"{leaf.label}__offset",
                        "translation": [-piv[0], -piv[1], -piv[2]],
                        "children": child_mesh_nodes,
                    }
                )
                part_root_idx = len(nodes)
                nodes.append(
                    {
                        "name": leaf.label,
                        "translation": [piv[0], piv[1], piv[2]],
                        "rotation": [0.0, 0.0, 0.0, 1.0],
                        "children": [offset_node_idx],
                    }
                )
            else:
                part_root_idx = len(nodes)
                nodes.append(
                    {
                        "name": leaf.label,
                        "translation": [0.0, 0.0, 0.0],
                        "rotation": [0.0, 0.0, 0.0, 1.0],
                        "children": child_mesh_nodes,
                    }
                )
            scene_root_nodes.append(part_root_idx)
            nodes_by_label.setdefault(leaf.label, []).append(part_root_idx)

    if not meshes:
        raise RuntimeError("No tessellated meshes produced for GLB export.")

    gltf_animations: list[dict[str, Any]] = []
    anim_summaries: list[dict[str, Any]] = []
    if has_animations:
        for clip in anim_clips:
            channels: list[dict[str, Any]] = []
            samplers: list[dict[str, Any]] = []
            for track in clip["tracks"]:
                target_label = str(track["target"])
                target_nodes = nodes_by_label.get(target_label) or []
                if not target_nodes:
                    continue

                times_arr = np.asarray(track["times"], dtype=np.float32)
                time_bv = _append_buffer(times_arr.tobytes(), target=None)
                time_acc = len(accessors)
                accessors.append(
                    {
                        "bufferView": time_bv,
                        "componentType": 5126,
                        "count": int(times_arr.size),
                        "type": "SCALAR",
                        "min": [float(times_arr.min())],
                        "max": [float(times_arr.max())],
                    }
                )

                interp = str(track.get("interpolation", "LINEAR"))
                node_piv = pivot_by_label.get(target_label, (0.0, 0.0, 0.0))
                track_piv = tuple(float(v) for v in track.get("pivot") or (0.0, 0.0, 0.0))
                use_world_pivot_offset = target_label in multi_pivot_labels and not _pivots_close(
                    track_piv, (0.0, 0.0, 0.0)
                )

                # Resolve per-keyframe quaternions (sign-aligned for continuous SLERP)
                quats: list[tuple[float, float, float, float]] | None = None
                if track.get("angles_deg") is not None and track.get("axis") is not None:
                    ax = tuple(float(v) for v in track["axis"])
                    quats = [
                        _axis_angle_to_quat((ax[0], ax[1], ax[2]), float(a))
                        for a in track["angles_deg"]
                    ]
                elif track.get("rotations") is not None:
                    quats = [
                        (float(q[0]), float(q[1]), float(q[2]), float(q[3]))
                        for q in track["rotations"]
                    ]

                if quats is not None:
                    aligned_quats: list[tuple[float, float, float, float]] = [quats[0]]
                    for q in quats[1:]:
                        prev = aligned_quats[-1]
                        dot = (
                            prev[0] * q[0]
                            + prev[1] * q[1]
                            + prev[2] * q[2]
                            + prev[3] * q[3]
                        )
                        if dot < 0.0:
                            aligned_quats.append((-q[0], -q[1], -q[2], -q[3]))
                        else:
                            aligned_quats.append(q)
                    quats = aligned_quats

                raw_trans = track.get("translations")
                trans_list: list[tuple[float, float, float]] | None = None
                if raw_trans is not None or use_world_pivot_offset:
                    n_keys = int(times_arr.size)
                    trans_list = []
                    for k in range(n_keys):
                        dx, dy, dz = raw_trans[k] if raw_trans is not None else (0.0, 0.0, 0.0)
                        if use_world_pivot_offset and quats is not None:
                            rp = _rotate_vec_by_quat(
                                (track_piv[0], track_piv[1], track_piv[2]), quats[k]
                            )
                            trans_list.append(
                                (
                                    track_piv[0] + dx - rp[0],
                                    track_piv[1] + dy - rp[1],
                                    track_piv[2] + dz - rp[2],
                                )
                            )
                        else:
                            trans_list.append(
                                (node_piv[0] + dx, node_piv[1] + dy, node_piv[2] + dz)
                            )

                if trans_list is not None:
                    trans_arr = np.asarray(trans_list, dtype=np.float32)
                    trans_bv = _append_buffer(trans_arr.tobytes(), target=None)
                    trans_acc = len(accessors)
                    accessors.append(
                        {
                            "bufferView": trans_bv,
                            "componentType": 5126,
                            "count": int(trans_arr.shape[0]),
                            "type": "VEC3",
                        }
                    )
                    sampler_idx = len(samplers)
                    samplers.append(
                        {
                            "input": time_acc,
                            "interpolation": interp,
                            "output": trans_acc,
                        }
                    )
                    for n_idx in target_nodes:
                        channels.append(
                            {
                                "sampler": sampler_idx,
                                "target": {"node": n_idx, "path": "translation"},
                            }
                        )

                if quats is not None:
                    rot_arr = np.asarray(quats, dtype=np.float32)
                    rot_bv = _append_buffer(rot_arr.tobytes(), target=None)
                    rot_acc = len(accessors)
                    accessors.append(
                        {
                            "bufferView": rot_bv,
                            "componentType": 5126,
                            "count": int(rot_arr.shape[0]),
                            "type": "VEC4",
                        }
                    )
                    sampler_idx = len(samplers)
                    samplers.append(
                        {
                            "input": time_acc,
                            "interpolation": interp,
                            "output": rot_acc,
                        }
                    )
                    for n_idx in target_nodes:
                        channels.append(
                            {
                                "sampler": sampler_idx,
                                "target": {"node": n_idx, "path": "rotation"},
                            }
                        )

            if channels:
                gltf_animations.append(
                    {
                        "name": str(clip["name"]),
                        "channels": channels,
                        "samplers": samplers,
                    }
                )
                anim_summaries.append(
                    {
                        "name": str(clip["name"]),
                        "duration": float(clip["duration"]),
                        "channel_count": len(channels),
                    }
                )

    gltf_doc: dict[str, Any] = {
        "asset": {
            "version": "2.0",
            "generator": "ai-cad topology-preserving glb exporter",
            "extras": {
                "ai_cad": {
                    "schema_version": "1.0",
                    "unit": "mm",
                    "topology_preserved": True,
                    "part_count": len(leaves),
                    "face_count": global_face_ord,
                    "edge_count": global_edge_ord,
                    "animation_count": len(gltf_animations),
                    "animations": anim_summaries,
                }
            },
        },
        "scene": 0,
        "scenes": [{"name": "ai_cad_scene", "nodes": scene_root_nodes}],
        "nodes": nodes,
        "meshes": meshes,
        "materials": materials,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_chunks)}],
    }
    if gltf_animations:
        gltf_doc["animations"] = gltf_animations

    glb_bytes = _pack_glb(gltf_doc, bytes(bin_chunks))
    output_path.write_bytes(glb_bytes)
    return {
        "path": str(output_path),
        "bytes": len(glb_bytes),
        "topology_preserved": True,
        "part_count": len(leaves),
        "face_count": global_face_ord,
        "edge_count": global_edge_ord,
        "triangle_count": total_triangles,
        "edge_segment_count": total_edge_segments,
        "animation_count": len(gltf_animations),
        "animations": anim_summaries,
    }


def export_glb(
    shape: bd.Shape,
    output_path: Path,
    linear_deflection: float = 0.05,
    angular_deflection: float = 0.08,
    *,
    topology_map: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Export topology-preserving binary glTF (.glb) in millimeters for Three.js preview."""
    return export_topology_glb(
        shape,
        output_path,
        topology_map=topology_map,
        linear_deflection=linear_deflection,
        angular_deflection=angular_deflection,
    )


def export_stl(
    shape: bd.Shape,
    output_path: Path,
    tolerance: float = 0.05,
    angular_tolerance: float = 0.08,
) -> dict[str, Any]:
    """Export binary STL mesh for 3D printing download."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    eff_tolerance = _compute_adaptive_linear_deflection(shape, tolerance)
    ok = bd.export_stl(
        shape,
        output_path,
        tolerance=eff_tolerance,
        angular_tolerance=angular_tolerance,
    )
    if not ok or not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError(f"STL export failed for {output_path}.")
    return {
        "path": str(output_path),
        "bytes": output_path.stat().st_size,
    }
