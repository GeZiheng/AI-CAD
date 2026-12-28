"""End-to-end geometry verification against CNC NEMA 17 bracket baseline dimensions."""

from __future__ import annotations

from pathlib import Path

import build123d as bd
import pytest

from app.sandbox.executor import SandboxExecutor

NEMA17_CODE_AS_TIMELINE = '''
import math
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "base_length": {"default": 80.0, "min": 60.0, "max": 140.0, "unit": "mm"},
    "base_width": {"default": 50.0, "min": 35.0, "max": 100.0, "unit": "mm"},
    "base_thickness": {"default": 8.0, "min": 4.0, "max": 20.0, "unit": "mm"},
    "upright_height": {"default": 60.0, "min": 45.0, "max": 120.0, "unit": "mm"},
    "upright_width": {"default": 50.0, "min": 40.0, "max": 80.0, "unit": "mm"},
    "upright_thickness": {"default": 8.0, "min": 4.0, "max": 20.0, "unit": "mm"},
    "gusset_leg": {"default": 25.0, "min": 10.0, "max": 40.0, "unit": "mm"},
    "gusset_thickness": {"default": 6.0, "min": 3.0, "max": 12.0, "unit": "mm"},
    "base_hole_inset": {"default": 10.0, "min": 6.0, "max": 20.0, "unit": "mm"},
    "m5_through_dia": {"default": 5.5, "min": 5.2, "max": 6.0, "unit": "mm"},
    "m5_cbore_dia": {"default": 9.5, "min": 8.8, "max": 9.8, "unit": "mm"},
    "m5_cbore_depth": {"default": 5.4, "min": 4.5, "max": 6.5, "unit": "mm"},
    "motor_center_z": {"default": 34.0, "min": 28.0, "max": 80.0, "unit": "mm"},
    "pilot_bore_dia": {"default": 18.0, "min": 6.0, "max": 28.0, "unit": "mm"},
    "motor_hole_pitch": {"default": 31.0, "min": 25.0, "max": 40.0, "unit": "mm"},
    "m3_through_dia": {"default": 3.4, "min": 3.1, "max": 3.8, "unit": "mm"},
    "base_corner_r": {"default": 5.0, "min": 1.0, "max": 10.0, "unit": "mm"},
    "upright_top_r": {"default": 5.0, "min": 1.0, "max": 10.0, "unit": "mm"},
    "inner_fillet_r": {"default": 4.0, "min": 1.5, "max": 8.0, "unit": "mm"},
    "gusset_vert_fillet_r": {"default": 1.5, "min": 0.5, "max": 2.0, "unit": "mm"},
}


def step_01_base_plate(params):
    base = bd.Pos(0, 0, params["base_thickness"] / 2.0) * bd.Box(
        params["base_length"], params["base_width"], params["base_thickness"]
    )
    outer_edges = ch.edges_parallel_to(base, "Z")
    return ch.safe_fillet(base, outer_edges, params["base_corner_r"], label="base_corners")


def step_02_upright_and_gussets(base_solid, params):
    upright_back_y = params["base_width"] / 2.0
    upright_front_y = upright_back_y - params["upright_thickness"]
    upright_center_y = upright_back_y - params["upright_thickness"] / 2.0

    upright = bd.Pos(0, upright_center_y, params["upright_height"] / 2.0) * bd.Box(
        params["upright_width"], params["upright_thickness"], params["upright_height"]
    )
    top_edges = ch.edges_parallel_to(upright, "Y", z=params["upright_height"])
    upright = ch.safe_fillet(upright, top_edges, params["upright_top_r"], label="upright_top")

    pts = [
        (upright_front_y, params["base_thickness"]),
        (upright_front_y, params["base_thickness"] + params["gusset_leg"]),
        (upright_front_y - params["gusset_leg"], params["base_thickness"]),
        (upright_front_y, params["base_thickness"]),
    ]
    left_x = -params["upright_width"] / 2.0
    right_x = params["upright_width"] / 2.0 - params["gusset_thickness"]
    gusset_l = bd.extrude(
        bd.Plane.YZ.offset(left_x) * bd.make_face(bd.Wire.make_polygon(pts)),
        amount=params["gusset_thickness"],
        dir=(1, 0, 0),
    )
    gusset_r = bd.extrude(
        bd.Plane.YZ.offset(right_x) * bd.make_face(bd.Wire.make_polygon(pts)),
        amount=params["gusset_thickness"],
        dir=(1, 0, 0),
    )
    return ch.ensure_single_solid(base_solid + upright + gusset_l + gusset_r)


def step_03_base_counterbores(body, params):
    dx = params["base_length"] - 2.0 * params["base_hole_inset"]
    dy = params["base_width"] - 2.0 * params["base_hole_inset"]
    tools = []
    for hx, hy in ch.rect_pattern_points(dx, dy):
        tools.extend(
            ch.make_counterbore_tools(
                surface_point=(hx, hy, params["base_thickness"]),
                inward_dir=(0, 0, -1),
                through_dia=params["m5_through_dia"],
                total_thickness=params["base_thickness"],
                cbore_dia=params["m5_cbore_dia"],
                cbore_depth=params["m5_cbore_depth"],
            )
        )
    return ch.ensure_single_solid(body - tools)


def step_04_motor_holes(body, params):
    upright_center_y = params["base_width"] / 2.0 - params["upright_thickness"] / 2.0
    tools = [
        ch.make_through_hole_tool(
            center=(0.0, upright_center_y, params["motor_center_z"]),
            axis_dir=(0, 1, 0),
            diameter=params["pilot_bore_dia"],
            length=params["upright_thickness"],
        )
    ]
    for sx, sz in ch.rect_pattern_points(params["motor_hole_pitch"], params["motor_hole_pitch"]):
        tools.append(
            ch.make_through_hole_tool(
                center=(sx, upright_center_y, params["motor_center_z"] + sz),
                axis_dir=(0, 1, 0),
                diameter=params["m3_through_dia"],
                length=params["upright_thickness"],
            )
        )
    return ch.ensure_single_solid(body - tools)


def step_05_inner_fillets(body, params):
    upright_front_y = params["base_width"] / 2.0 - params["upright_thickness"]
    inner_gusset_x = params["upright_width"] / 2.0 - params["gusset_thickness"]

    vert_edges = ch.edges_parallel_to(body, "Z", abs_x=inner_gusset_x, y=upright_front_y)
    body = ch.safe_fillet(body, vert_edges, params["gusset_vert_fillet_r"], label="gusset_vert")

    bend_edges = ch.edges_parallel_to(body, "X", y=upright_front_y, z=params["base_thickness"])
    gusset_base_edges = ch.edges_parallel_to(
        body, "Y", abs_x=inner_gusset_x, z=params["base_thickness"]
    )
    return ch.safe_fillet(
        body, bend_edges + gusset_base_edges, params["inner_fillet_r"], label="inner_bends"
    )


def build_part(params):
    body = step_01_base_plate(params)
    body = step_02_upright_and_gussets(body, params)
    body = step_03_base_counterbores(body, params)
    body = step_04_motor_holes(body, params)
    body = step_05_inner_fillets(body, params)
    return ch.ensure_single_solid(body)


def verify(body, params):
    assert len(body.solids()) == 1
    assert body.is_valid
    assert body.volume > 0
    bbox = body.bounding_box()
    assert abs(bbox.size.X - params["base_length"]) < 1e-4
    assert abs(bbox.size.Y - params["base_width"]) < 1e-4
    assert abs(bbox.size.Z - params["upright_height"]) < 1e-4
'''


def test_nema17_baseline_execution_exports_and_param_recalc(tmp_path: Path) -> None:
    sandbox = SandboxExecutor()
    work_dir = tmp_path / "nema17"
    res = sandbox.run_script(NEMA17_CODE_AS_TIMELINE, work_dir)

    assert res.status == "ok", res.model_dump()
    assert res.verify_passed is True
    assert [s["name"] for s in res.timeline_steps] == [
        "step_01_base_plate",
        "step_02_upright_and_gussets",
        "step_03_base_counterbores",
        "step_04_motor_holes",
        "step_05_inner_fillets",
    ]
    assert "base_length" in res.timeline_steps[0]["params_used"]

    rep = res.inspect_report
    assert rep is not None
    assert rep["is_valid"] is True
    assert rep["is_watertight"] is True
    assert rep["solid_count"] == 1
    assert rep["bbox"]["size"] == pytest.approx([80.0, 50.0, 60.0], abs=1e-4)

    holes = rep["cylindrical_holes"]
    dias = [round(h["diameter_mm"], 2) for h in holes]
    assert dias.count(18.0) == 1
    assert dias.count(3.4) == 4
    assert dias.count(5.5) == 4
    assert dias.count(9.5) == 4

    step_path = Path(res.artifacts["step"])
    glb_path = Path(res.artifacts["glb"])
    stl_path = Path(res.artifacts["stl"])
    assert step_path.exists() and step_path.stat().st_size > 1000
    assert glb_path.exists() and glb_path.read_bytes()[:4] == b"glTF"
    assert stl_path.exists() and stl_path.stat().st_size > 100

    reimported = bd.import_step(step_path)
    assert reimported.bounding_box().size.X == pytest.approx(80.0, abs=1e-3)
    assert reimported.bounding_box().size.Y == pytest.approx(50.0, abs=1e-3)
    assert reimported.bounding_box().size.Z == pytest.approx(60.0, abs=1e-3)
    assert sum(s.volume for s in reimported.solids()) == pytest.approx(rep["volume_mm3"], rel=1e-3)

    # 0-Token parameter override recalculation
    recalc_res = sandbox.run_script(
        NEMA17_CODE_AS_TIMELINE,
        tmp_path / "nema17_recalc",
        params_override={"base_length": 100.0},
    )
    assert recalc_res.status == "ok"
    assert recalc_res.resolved_params["base_length"] == 100.0
    assert recalc_res.inspect_report["bbox"]["size"] == pytest.approx([100.0, 50.0, 60.0], abs=1e-4)


def test_safe_fillet_never_silently_drops_failing_fillet(tmp_path: Path) -> None:
    bad_fillet_script = """
import build123d as bd
import cad_helpers as ch

PARAMS = {"fillet_r": 50.0}

def step_01_base(params):
    box = bd.Box(10.0, 10.0, 10.0)
    return ch.safe_fillet(box, ch.edges_parallel_to(box, "Z"), params["fillet_r"], label="bad")

def build_part(params):
    return step_01_base(params)

def verify(body, params):
    assert len(body.solids()) == 1
"""
    sandbox = SandboxExecutor()
    res = sandbox.run_script(bad_fillet_script, tmp_path / "bad_fillet")
    assert res.status == "runtime_error"
    assert res.failing_step == "step_01_base"
    assert res.feature_error is not None
    assert res.feature_error["operation"] == "fillet"
    assert res.feature_error["label"] == "bad"
    assert res.feature_error["value"] == 50.0
    assert res.feature_error["edge_count"] == 4
