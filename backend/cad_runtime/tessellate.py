"""B-Rep cleanup, XCAF STEP AP242/AP214 export with assembly metadata, and GLB/STL tessellation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import build123d as bd
from OCP.APIHeaderSection import APIHeaderSection_MakeHeader
from OCP.BRepCheck import BRepCheck_Analyzer
from OCP.collections import Sequence_TDF_Label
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
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp_Explorer
from OCP.TopLoc import TopLoc_Location
from OCP.XCAFApp import XCAFApp_Application
from OCP.XCAFDoc import XCAFDoc_ColorType, XCAFDoc_DocumentTool, XCAFDoc_ShapeTool

from cad_runtime.helpers import copy_shape_metadata, extract_material_info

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


def export_step(shape: bd.Shape, output_path: Path, schema: str = "AP242") -> dict[str, Any]:
    """Unify topology per leaf, verify BRepCheck, and export XCAF STEP in millimeters."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    occt_schema = _SCHEMA_MAP.get(schema.upper(), "AP242DIS")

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


def export_glb(
    shape: bd.Shape,
    output_path: Path,
    linear_deflection: float = 0.05,
    angular_deflection: float = 0.1,
) -> dict[str, Any]:
    """Export binary glTF (.glb) in millimeters for Three.js preview."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ok = bd.export_gltf(
        shape,
        output_path,
        unit=bd.Unit.MM,
        binary=True,
        linear_deflection=linear_deflection,
        angular_deflection=angular_deflection,
    )
    if not ok or not output_path.exists():
        raise RuntimeError(f"GLB export failed for {output_path}.")
    header = output_path.read_bytes()[:4]
    if header != b"glTF":
        raise RuntimeError(f"Exported GLB missing glTF magic header: {header!r}")
    return {
        "path": str(output_path),
        "bytes": output_path.stat().st_size,
    }


def export_stl(shape: bd.Shape, output_path: Path, tolerance: float = 0.05) -> dict[str, Any]:
    """Export binary STL mesh for 3D printing download."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    ok = bd.export_stl(shape, output_path, tolerance=tolerance)
    if not ok or not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError(f"STL export failed for {output_path}.")
    return {
        "path": str(output_path),
        "bytes": output_path.stat().st_size,
    }
