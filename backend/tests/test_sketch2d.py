"""Deterministic unit and end-to-end tests for 2D vector sketch (DXF/SVG) to 3D CAD."""

from __future__ import annotations

import json
import math
import sqlite3
from pathlib import Path

import ezdxf
from PIL import Image

from app.config import Settings
from app.mcp_server import CADToolService
from app.sketch2d import SketchStore, parse_vector_sketch
from app.storage.db import SessionRepository


def _create_flange_dxf(path: Path) -> Path:
    """Create a 100x80 mm rounded-rectangle flange (R10) with center D30 bore and 4x D8 holes."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4  # mm
    msp = doc.modelspace()

    # Rounded rectangle via LWPOLYLINE with 90-deg corner bulges (tan(pi/8) = sqrt(2)-1)
    b = math.tan(math.pi / 8.0)
    w, h, r = 100.0, 80.0, 10.0
    pts = [
        (r, 0.0, 0.0),
        (w - r, 0.0, b),
        (w, r, 0.0),
        (w, h - r, b),
        (w - r, h, 0.0),
        (r, h, b),
        (0.0, h - r, 0.0),
        (0.0, r, b),
    ]
    msp.add_lwpolyline(pts, format="xyb", close=True, dxfattribs={"layer": "OUTLINE"})

    # Center bore D30
    msp.add_circle((50.0, 40.0), radius=15.0, dxfattribs={"layer": "HOLES"})

    # 4 corner mounting holes via a reusable BLOCK + INSERT to verify block flattening
    blk = doc.blocks.new(name="M8_HOLE")
    blk.add_circle((0.0, 0.0), radius=4.0, dxfattribs={"layer": "HOLES"})
    for cx, cy in ((15.0, 15.0), (85.0, 15.0), (85.0, 65.0), (15.0, 65.0)):
        msp.add_blockref("M8_HOLE", (cx, cy))

    # Non-profile annotation entities that must be cleanly ignored
    msp.add_text("FLANGE 100x80", dxfattribs={"layer": "TEXT", "height": 5.0})
    doc.saveas(str(path))
    return path


def _create_dirty_dxf(path: Path) -> Path:
    """Create a 60x40 mm rectangle with a 0.03mm corner gap, duplicate line, and dangling line."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    msp.add_line((0.0, 0.0), (60.0, 0.0), dxfattribs={"layer": "OUTLINE"})
    msp.add_line((0.0, 0.0), (60.0, 0.0), dxfattribs={"layer": "OUTLINE"})  # duplicate
    msp.add_line((60.0, 0.03), (60.0, 40.0), dxfattribs={"layer": "OUTLINE"})  # 0.03mm gap
    msp.add_line((60.0, 40.0), (0.0, 40.0), dxfattribs={"layer": "OUTLINE"})
    msp.add_line((0.0, 40.0), (0.0, 0.0), dxfattribs={"layer": "OUTLINE"})
    # Dangling construction line touching one corner
    msp.add_line((60.0, 40.0), (75.0, 55.0), dxfattribs={"layer": "CONSTRUCTION"})
    doc.saveas(str(path))
    return path


def _create_spline_and_ellipse_dxf(path: Path) -> Path:
    """Create a closed cam-like spline outer loop with an elliptical cutout."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    # Closed smooth 6-point spline around origin (~radius 40mm)
    fit_pts = [
        (40.0, 0.0),
        (25.0, 32.0),
        (-22.0, 35.0),
        (-42.0, 0.0),
        (-22.0, -35.0),
        (25.0, -32.0),
        (40.0, 0.0),
    ]
    msp.add_spline(fit_pts, dxfattribs={"layer": "CAM"})
    msp.add_ellipse(
        center=(0.0, 0.0),
        major_axis=(12.0, 0.0),
        ratio=0.5,
        dxfattribs={"layer": "CAM"},
    )
    doc.saveas(str(path))
    return path


def _create_svg_bracket_profile(path: Path) -> Path:
    """Create an SVG with nested <g transform>, cubic Bezier arch, and 2 circular holes."""
    svg = """<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="60mm" viewBox="0 0 100 60">
  <g id="plate" transform="translate(10, 5)">
    <path d="M 0,50 L 80,50 L 80,20 C 80,0 0,0 0,20 Z" fill="none" stroke="black" />
    <circle cx="20" cy="35" r="5" fill="none" stroke="black" />
    <circle cx="60" cy="35" r="5" fill="none" stroke="black" />
  </g>
</svg>
"""
    path.write_text(svg, encoding="utf-8")
    return path


def test_parse_dxf_flange_bulge_blocks_and_preview(tmp_path: Path) -> None:
    dxf_path = _create_flange_dxf(tmp_path / "flange.dxf")
    store = SketchStore(tmp_path / "data")
    res = parse_vector_sketch(dxf_path, store=store)

    assert res["status"] == "ok"
    assert res["format"] == "dxf"
    assert res["detected_unit"] == "mm"
    assert res["ignored_entity_counts"].get("TEXT") == 1
    assert res["summary"]["outer_count"] == 1
    assert res["summary"]["hole_count"] == 5
    assert res["summary"]["open_chain_count"] == 0

    profiles = {p["id"]: p for p in res["profiles"]}
    outer = profiles["Profile_A"]
    assert outer["role"] == "outer"
    assert outer["feature"]["kind"] == "rounded_rectangle"
    assert abs(outer["feature"]["width"] - 100.0) < 0.05
    assert abs(outer["feature"]["height"] - 80.0) < 0.05
    assert abs(outer["feature"]["corner_radius"] - 10.0) < 0.05
    assert len(outer["hole_ids"]) == 5

    hole_diams = sorted(profiles[hid]["feature"]["diameter"] for hid in outer["hole_ids"])
    assert hole_diams == [8.0, 8.0, 8.0, 8.0, 30.0]

    preview_path = Path(res["preview_png_path"])
    assert preview_path.is_file()
    with Image.open(preview_path) as im:
        assert im.size == (1024, 768)


def test_parse_dxf_units_and_dirty_gap_healing(tmp_path: Path) -> None:
    # 1. Unitless DXF with explicit inch override (2in x 1in -> 50.8mm x 25.4mm)
    inch_path = tmp_path / "inch_plate.dxf"
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 0
    doc.modelspace().add_lwpolyline([(0, 0), (2, 0), (2, 1), (0, 1)], close=True)
    doc.saveas(str(inch_path))

    res_warn = parse_vector_sketch(inch_path, output_dir=tmp_path / "u_raw")
    assert any("dxf_unitless" in w for w in res_warn["warnings"])
    assert abs(res_warn["overall_bbox"]["size"][0] - 2.0) < 1e-3

    res_inch = parse_vector_sketch(inch_path, output_dir=tmp_path / "u_inch", unit_override="inch")
    assert abs(res_inch["overall_bbox"]["size"][0] - 50.8) < 0.05
    assert abs(res_inch["overall_bbox"]["size"][1] - 25.4) < 0.05

    # 2. Dirty DXF: 0.03mm gap healed, duplicate removed, dangling construction edge peeled
    dirty_path = _create_dirty_dxf(tmp_path / "dirty.dxf")
    res_dirty = parse_vector_sketch(dirty_path, output_dir=tmp_path / "dirty_out")
    assert res_dirty["summary"]["outer_count"] == 1
    assert res_dirty["summary"]["open_chain_count"] == 1
    outer = res_dirty["profiles"][0]
    assert outer["feature"]["kind"] == "rectangle"
    assert abs(outer["feature"]["width"] - 60.0) < 0.1
    assert abs(outer["feature"]["height"] - 40.0) < 0.1

    # Layer filter removes the dangling construction line cleanly
    res_clean = parse_vector_sketch(
        dirty_path,
        output_dir=tmp_path / "dirty_clean",
        layers=["OUTLINE"],
    )
    assert res_clean["summary"]["outer_count"] == 1
    assert res_clean["summary"]["open_chain_count"] == 0


def test_parse_svg_transform_y_flip_and_target_width(tmp_path: Path) -> None:
    svg_path = _create_svg_bracket_profile(tmp_path / "arch.svg")
    res = parse_vector_sketch(svg_path, output_dir=tmp_path / "svg_out")
    assert res["status"] == "ok"
    assert res["format"] == "svg"
    assert res["summary"]["outer_count"] == 1
    assert res["summary"]["hole_count"] == 2
    # Plate spans x=[10..90] -> width 80 mm
    assert abs(res["overall_bbox"]["size"][0] - 80.0) < 0.1

    # Verify Y flip: in SVG y=50 is bottom edge -> in CAD +Y up, bottom edge is near y=5
    outer = res["profiles"][0]
    assert abs(outer["bbox"]["min"][1] - 5.0) < 0.1

    # Verify target_width_mm exact rescaling (80 -> 120 mm, factor 1.5)
    res_scaled = parse_vector_sketch(
        svg_path,
        output_dir=tmp_path / "svg_scaled",
        target_width_mm=120.0,
    )
    assert abs(res_scaled["overall_bbox"]["size"][0] - 120.0) < 0.1
    holes = [p for p in res_scaled["profiles"] if p["role"] == "hole"]
    assert len(holes) == 2
    assert abs(holes[0]["feature"]["diameter"] - 15.0) < 0.1


def test_end_to_end_sketch_to_cad_build_recalc_and_step(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    service = CADToolService(Settings(data_dir=data_dir))
    dxf_path = _create_flange_dxf(tmp_path / "flange.dxf")

    parsed = service.parse_2d_sketch(file_path=str(dxf_path))
    sketch_id = parsed["sketch_id"]
    assert parsed["summary"]["outer_count"] == 1
    assert parsed["summary"]["hole_count"] == 5

    script_code = '''
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "thickness": {"default": 10.0, "min": 2.0, "max": 40.0, "unit": "mm", "desc": "Thickness"},
    "profile_scale": {"default": 1.0, "min": 0.5, "max": 2.0, "unit": "mm", "desc": "XY scale"},
    "top_chamfer": {"default": 0.8, "min": 0.2, "max": 2.5, "unit": "mm", "desc": "Top chamfer"},
}


def step_01_extrude_profile(params: dict) -> bd.Solid:
    """Extrude Profile_A with all 5 auto-detected holes centered on XY origin."""
    info = ch.sketch_profile_info("Profile_A")
    origin = tuple(info["bbox"]["center"])
    face = ch.sketch_face(
        "Profile_A",
        auto_holes=True,
        plane="XY",
        scale=params["profile_scale"],
        origin=origin,
    )
    return ch.ensure_single_solid(bd.extrude(face, params["thickness"]))


def step_02_top_chamfer(body: bd.Solid, params: dict) -> bd.Solid:
    """Chamfer outer perimeter on the +Z top face."""
    top = ch.extreme_face(body, "Z", "max")
    edges = list(top.outer_wire().edges())
    return ch.safe_chamfer(body, edges, params["top_chamfer"], "top_chamfer")


def build_part(params: dict, disabled_steps: set[str] | None = None) -> bd.Solid:
    disabled = disabled_steps or set()
    body = step_01_extrude_profile(params)
    if "step_02_top_chamfer" not in disabled:
        body = step_02_top_chamfer(body, params)
    return ch.ensure_single_solid(body)


def verify(body: bd.Solid, params: dict) -> None:
    solid = ch.ensure_single_solid(body)
    assert solid.is_valid and solid.volume > 0
    s = params["profile_scale"]
    bb = solid.bounding_box()
    assert abs((bb.max.X - bb.min.X) - 100.0 * s) < 0.1
    assert abs((bb.max.Y - bb.min.Y) - 80.0 * s) < 0.1
    assert abs((bb.max.Z - bb.min.Z) - params["thickness"]) < 0.05
    assert "Profile_A" in ch.sketch_profile_ids()
'''

    export_dir = tmp_path / "exported"
    built = service.build_cad_model(
        code=script_code,
        name="dxf_flange",
        sketch_id=sketch_id,
        export_dir=str(export_dir),
    )
    assert built["status"] == "ok", built
    assert built["sketch_id"] == sketch_id
    assert built["verify_passed"] is True
    assert built["inspect_report"]["is_valid"] is True
    assert built["inspect_report"]["is_watertight"] is True
    assert built["inspect_report"]["solid_count"] == 1
    assert Path(built["exported_files"]["step"]).is_file()

    # Verify exact hole diameters round-tripped into the exported STEP
    inspected = service.inspect_step_file(step_path=built["exported_files"]["step"])
    assert inspected["status"] == "ok"
    diams = sorted(
        round(h["diameter_mm"], 1) for h in inspected["inspect_report"]["cylindrical_holes"]
    )
    assert diams == [8.0, 8.0, 8.0, 8.0, 30.0]

    # Verify 0-Token recalculate_params automatically preserves sketch_id!
    recalc = service.recalculate_params(
        session_id=built["session_id"],
        version_id=built["version_id"],
        params_override={"thickness": 18.0, "profile_scale": 1.2},
    )
    assert recalc["status"] == "ok", recalc
    assert recalc["sketch_id"] == sketch_id
    bbox_size = recalc["inspect_report"]["bbox"]["size"]
    assert abs(bbox_size[0] - 120.0) < 0.1
    assert abs(bbox_size[1] - 96.0) < 0.1
    assert abs(bbox_size[2] - 18.0) < 0.05


def test_spline_and_ellipse_dxf_exact_extrusion(tmp_path: Path) -> None:
    service = CADToolService(Settings(data_dir=tmp_path / "data"))
    dxf_path = _create_spline_and_ellipse_dxf(tmp_path / "cam.dxf")
    parsed = service.parse_2d_sketch(file_path=str(dxf_path))
    assert parsed["summary"]["outer_count"] == 1
    assert parsed["summary"]["hole_count"] == 1

    code = '''
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "thickness": {"default": 6.0, "min": 1.0, "max": 30.0, "unit": "mm", "desc": "Cam thickness"},
}


def step_01_cam_body(params: dict) -> bd.Solid:
    face = ch.sketch_face("Profile_A", auto_holes=True, plane="XY")
    return ch.ensure_single_solid(bd.extrude(face, params["thickness"]))


def build_part(params: dict, disabled_steps: set[str] | None = None) -> bd.Solid:
    return step_01_cam_body(params)


def verify(body: bd.Solid, params: dict) -> None:
    solid = ch.ensure_single_solid(body)
    assert solid.is_valid and solid.volume > 1000.0
'''
    built = service.build_cad_model(code=code, name="cam", sketch_id=parsed["sketch_id"])
    assert built["status"] == "ok", built
    assert built["inspect_report"]["is_watertight"] is True


def test_sqlite_legacy_migration_adds_sketch_id(tmp_path: Path) -> None:
    """Existing SQLite DBs created before sketch_id must upgrade cleanly in place."""
    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE sessions (
            id VARCHAR(64) PRIMARY KEY,
            title VARCHAR(255),
            created_at DATETIME,
            updated_at DATETIME
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE versions (
            id VARCHAR(64) PRIMARY KEY,
            session_id VARCHAR(64),
            parent_version_id VARCHAR(64),
            version_index INTEGER,
            name VARCHAR(255),
            operation VARCHAR(32),
            status VARCHAR(32),
            error_message TEXT,
            script_path TEXT,
            design_spec_json TEXT,
            params_meta_json TEXT,
            resolved_params_json TEXT,
            timeline_steps_json TEXT,
            inspect_json TEXT,
            spec_alignment_json TEXT,
            artifacts_json TEXT,
            warnings_json TEXT,
            created_at DATETIME
        )
        """
    )
    conn.execute(
        "INSERT INTO sessions VALUES "
        "('s1', 'Old Part', '2026-01-01 00:00:00', '2026-01-01 00:00:00')"
    )
    conn.execute(
        "INSERT INTO versions VALUES "
        "('v1', 's1', NULL, 1, 'old', 'build', 'ok', NULL, 'script.py', "
        "'{}', '{}', '{}', '[]', '{}', '{}', '{}', '[]', '2026-01-01 00:00:00')"
    )
    conn.commit()
    conn.close()

    repo = SessionRepository(db_path)
    ver = repo.get_version("s1", "v1")
    assert ver is not None
    assert ver.sketch_id is None
    assert json.loads(json.dumps(ver.model_dump(mode="json")))["id"] == "v1"


def test_svg_bezier_extrusion_and_hlr_verification(tmp_path: Path) -> None:
    """Verify SVG cubic Bezier arch + 2 holes extrude to valid B-Rep and render HLR views."""
    service = CADToolService(Settings(data_dir=tmp_path / "data"))
    svg_path = _create_svg_bracket_profile(tmp_path / "arch.svg")
    parsed = service.parse_2d_sketch(file_path=str(svg_path), target_width_mm=120.0)
    assert parsed["summary"]["outer_count"] == 1
    assert parsed["summary"]["hole_count"] == 2

    code = '''
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "thickness": {"default": 12.0, "min": 2.0, "max": 40.0, "unit": "mm", "desc": "Thickness"},
}


def step_01_arch_plate(params: dict) -> bd.Solid:
    info = ch.sketch_profile_info("Profile_A")
    face = ch.sketch_face(
        "Profile_A",
        auto_holes=True,
        plane="XY",
        origin=tuple(info["bbox"]["center"]),
    )
    return ch.ensure_single_solid(bd.extrude(face, params["thickness"]))


def build_part(params: dict, disabled_steps: set[str] | None = None) -> bd.Solid:
    return step_01_arch_plate(params)


def verify(body: bd.Solid, params: dict) -> None:
    solid = ch.ensure_single_solid(body)
    assert solid.is_valid and solid.volume > 0
    bb = solid.bounding_box()
    assert abs((bb.max.X - bb.min.X) - 120.0) < 0.2
    assert abs((bb.max.Z - bb.min.Z) - params["thickness"]) < 0.05
'''
    built = service.build_cad_model(code=code, name="svg_arch", sketch_id=parsed["sketch_id"])
    assert built["status"] == "ok", built
    assert built["inspect_report"]["is_watertight"] is True
    assert len(built["inspect_report"]["cylindrical_holes"]) == 2
    diams = sorted(round(h["diameter_mm"], 1) for h in built["inspect_report"]["cylindrical_holes"])
    assert diams == [15.0, 15.0]

    hlr = service.render_views(
        session_id=built["session_id"],
        version_id=built["version_id"],
        views=["top", "iso"],
        mode="hlr",
    )
    assert hlr["status"] == "ok"
    assert Path(hlr["hlr_contact_sheet"]).is_file()
