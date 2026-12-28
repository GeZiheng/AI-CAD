"""Deterministic tests for light assemblies: metadata, AP242 XCAF STEP export, and interference."""

from __future__ import annotations

from pathlib import Path

import build123d as bd
import pytest

import cad_helpers as ch
from app.config import Settings
from app.mcp_server import CADToolService
from cad_runtime.inspect_dfm import (
    check_assembly_interference,
    check_dfm,
    check_spec_alignment,
    inspect_shape,
)
from cad_runtime.tessellate import export_step, read_step_with_metadata


def _make_clean_shaft_bushing_assembly() -> bd.Compound:
    shaft = ch.tag_part(
        ch.ensure_single_solid(bd.Cylinder(5.0, 30.0)),
        label="shaft",
        color="steelblue",
        material="mild_steel",
    )
    bushing_outer = bd.Cylinder(9.0, 20.0)
    bushing_bore = ch.make_through_hole_tool((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 10.3, 20.0)
    bushing = ch.tag_part(
        ch.ensure_single_solid(bushing_outer - bushing_bore),
        label="bushing",
        color="goldenrod",
        material="bronze",
    )
    collar = ch.tag_part(
        ch.ensure_single_solid(
            bd.Pos(0.0, 0.0, 12.5) * (bd.Cylinder(8.0, 4.0) - bd.Cylinder(5.15, 5.0))
        ),
        label="collar",
        color=(0.75, 0.75, 0.78),
        material="aluminum",
    )
    rotor_sub = ch.tag_part(
        ch.make_assembly([shaft, collar], label="rotor_sub"),
        label="rotor_sub",
    )
    return ch.make_assembly([rotor_sub, bushing], label="bearing_unit", check_interference=True)


def test_clean_assembly_inspection_and_ap242_step_metadata_roundtrip(tmp_path: Path) -> None:
    asm = _make_clean_shaft_bushing_assembly()

    rep = inspect_shape(asm)
    assert rep["is_valid"] is True
    assert rep["is_watertight"] is True
    assert rep["is_assembly"] is True
    assert rep["solid_count"] == 3
    assert "assembly_interference" not in rep["issues"]
    assert rep["interference"] is not None
    assert rep["interference"]["passed"] is True
    assert rep["interference"]["interference_count"] == 0

    parts_by_label = {p["label"]: p for p in rep["parts"]}
    assert set(parts_by_label.keys()) == {"shaft", "collar", "bushing"}
    assert parts_by_label["shaft"]["path"] == "bearing_unit/rotor_sub/shaft"
    assert parts_by_label["shaft"]["material"]["name"]
    assert parts_by_label["shaft"]["mass_g"] is not None and parts_by_label["shaft"]["mass_g"] > 0
    assert parts_by_label["bushing"]["color"] is not None

    step_path = tmp_path / "bearing_unit.step"
    export_info = export_step(asm, step_path, schema="AP242")
    assert export_info["schema"] == "AP242DIS"
    assert export_info["unit"] == "MM"
    assert export_info["metadata"]["named_nodes"] >= 4
    assert export_info["metadata"]["colored_nodes"] >= 3
    assert export_info["metadata"]["material_nodes"] >= 3

    step_text = step_path.read_text(encoding="utf-8", errors="ignore")
    assert "AP242" in step_text
    assert "shaft" in step_text
    assert "bushing" in step_text
    assert "collar" in step_text

    reimported = read_step_with_metadata(step_path)
    rep_rt = inspect_shape(reimported)
    assert rep_rt["is_valid"] is True
    assert rep_rt["solid_count"] == 3
    assert rep_rt["interference"] is not None
    assert rep_rt["interference"]["passed"] is True
    rt_parts = {p["label"]: p for p in rep_rt["parts"]}
    assert {"shaft", "bushing", "collar"}.issubset(rt_parts.keys())
    assert rt_parts["shaft"]["material"] is not None
    assert rt_parts["bushing"]["material"] is not None
    assert rt_parts["collar"]["color"] is not None


def test_touching_faces_are_not_false_positive_interference() -> None:
    left = ch.tag_part(
        bd.Box(10.0, 10.0, 10.0, align=(bd.Align.MAX, bd.Align.CENTER, bd.Align.CENTER)),
        label="left_plate",
    )
    right = ch.tag_part(
        bd.Box(10.0, 10.0, 10.0, align=(bd.Align.MIN, bd.Align.CENTER, bd.Align.CENTER)),
        label="right_plate",
    )
    asm = ch.make_assembly([left, right], label="mating_plates", check_interference=True)
    rep = check_assembly_interference(asm)
    assert rep["passed"] is True
    assert rep["interference_count"] == 0
    assert len(rep["touching_pairs"]) == 1
    assert set(rep["touching_pairs"][0]["pair"]) == {
        "mating_plates/left_plate",
        "mating_plates/right_plate",
    }


def test_overlapping_and_swallowed_solids_are_detected_and_allowed_fit_exempted() -> None:
    # 1. Partial overlap: 2 x 10 x 10 = 200 mm3
    a = ch.tag_part(bd.Pos(0.0, 0.0, 0.0) * bd.Box(10.0, 10.0, 10.0), label="block_a")
    b = ch.tag_part(bd.Pos(8.0, 0.0, 0.0) * bd.Box(10.0, 10.0, 10.0), label="block_b")
    asm = bd.Compound(children=[a, b], label="clash_asm")

    rep = check_assembly_interference(asm)
    assert rep["passed"] is False
    assert rep["interference_count"] == 1
    assert rep["overlaps"][0]["volume_mm3"] == pytest.approx(200.0, abs=0.05)

    insp = inspect_shape(asm)
    assert "assembly_interference" in insp["issues"]
    align = check_spec_alignment(insp, {"expected_solid_count": 2})
    assert align["aligned"] is False
    assert any("assembly_interference" in n for n in align["notes"])

    dfm_fail = check_dfm(asm, process="assembly")
    assert dfm_fail["passed"] is False
    assert any(v["code"] == "assembly_interference" for v in dfm_fail["violations"])

    dfm_exempt = check_dfm(
        asm,
        process="assembly",
        options={"allowed_pairs": [["block_a", "block_b"]]},
    )
    assert dfm_exempt["passed"] is True
    assert dfm_exempt["metrics"]["allowed_fit_count"] == 1

    with pytest.raises(ch.FeatureOperationError) as exc_info:
        ch.make_assembly([a, b], label="clash_asm", check_interference=True)
    assert exc_info.value.operation == "assembly_interference"

    # 2. Swallowed solid: small cube completely inside a larger solid (surface dist > 0)
    outer = ch.tag_part(bd.Box(20.0, 20.0, 20.0), label="outer_cube")
    inner = ch.tag_part(bd.Box(4.0, 4.0, 4.0), label="inner_cube")
    swallowed_asm = bd.Compound(children=[outer, inner], label="swallowed")
    rep_sw = check_assembly_interference(swallowed_asm)
    assert rep_sw["passed"] is False
    assert rep_sw["interference_count"] == 1
    assert rep_sw["overlaps"][0]["volume_mm3"] == pytest.approx(64.0, abs=0.05)


def test_obb_broadphase_prunes_separated_diagonal_bars() -> None:
    # Two parallel 45-deg rotated bars offset apart: AABBs overlap strongly, OBBs do not.
    bar_a = ch.tag_part(
        bd.Rot(0.0, 0.0, 45.0) * bd.Box(100.0, 4.0, 4.0),
        label="bar_a",
    )
    bar_b = ch.tag_part(
        bd.Pos(0.0, 15.0, 0.0) * bd.Rot(0.0, 0.0, 45.0) * bd.Box(100.0, 4.0, 4.0),
        label="bar_b",
    )
    asm = bd.Compound(children=[bar_a, bar_b], label="diag_bars")
    rep = check_assembly_interference(asm)
    assert rep["passed"] is True
    assert rep["broadphase_candidates"] == 0
    assert rep["kernel_evaluated"] == 0


def test_mcp_assembly_end_to_end_build_inspect_and_dfm(tmp_path: Path) -> None:
    script = """
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "pin_d": {"default": 8.0, "min": 4.0, "max": 20.0, "unit": "mm", "desc": "Pin diameter"},
    "clearance": {"default": 0.2, "min": 0.05, "max": 1.0, "unit": "mm", "desc": "Clearance"},
    "height": {"default": 16.0, "min": 6.0, "max": 40.0, "unit": "mm", "desc": "Sleeve height"},
}

def step_01_pin(params):
    s = bd.Cylinder(params["pin_d"] / 2.0, params["height"] + 6.0)
    return ch.tag_part(
        ch.ensure_single_solid(s),
        label="pin",
        color="steelblue",
        material="mild_steel",
    )

def step_02_sleeve(params):
    outer = bd.Cylinder(params["pin_d"] / 2.0 + 4.0, params["height"])
    bore = ch.make_through_hole_tool(
        (0.0, 0.0, 0.0),
        (0.0, 0.0, 1.0),
        params["pin_d"] + 2.0 * params["clearance"],
        params["height"],
    )
    return ch.tag_part(
        ch.ensure_single_solid(outer - bore),
        label="sleeve",
        color="silver",
        material="aluminum",
    )

def build_part(params):
    return ch.make_assembly(
        [step_01_pin(params), step_02_sleeve(params)],
        label="pin_sleeve",
        check_interference=True,
    )

def verify(body, params):
    asm = ch.ensure_assembly(body, expected_solids=2)
    assert asm.is_valid
    rep = ch.check_interference(asm)
    assert rep["passed"], rep["overlaps"]
"""
    svc = CADToolService(Settings(data_dir=tmp_path / "data"))
    export_dir = tmp_path / "out"
    res = svc.build_cad_model(
        code=script,
        name="pin_sleeve",
        design_spec={"expected_solid_count": 2},
        export_dir=str(export_dir),
    )
    assert res["status"] == "ok", res
    assert res["spec_alignment"]["aligned"] is True
    assert res["inspect_report"]["is_assembly"] is True
    assert res["inspect_report"]["interference"]["passed"] is True
    assert Path(res["exported_files"]["step"]).exists()

    step_insp = svc.inspect_step_file(step_path=res["exported_files"]["step"])
    assert step_insp["status"] == "ok"
    assert step_insp["inspect_report"]["solid_count"] == 2
    assert step_insp["inspect_report"]["interference"]["passed"] is True
    labels = {p["label"] for p in step_insp["inspect_report"]["parts"]}
    assert {"pin", "sleeve"}.issubset(labels)

    dfm_res = svc.check_dfm(
        session_id=res["session_id"],
        version_id=res["version_id"],
        process="assembly",
    )
    assert dfm_res["status"] == "ok"
    assert dfm_res["dfm_report"]["passed"] is True
    assert dfm_res["dfm_report"]["metrics"]["interference_count"] == 0


def test_mcp_interference_hard_gate_blocks_unexempted_clash_and_allows_explicit_fit(
    tmp_path: Path,
) -> None:
    clashing_script = """
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "overlap": {"default": 2.0, "min": 0.5, "max": 5.0, "unit": "mm", "desc": "Overlap X"},
}

def step_01_block(params):
    return ch.tag_part(bd.Box(10.0, 10.0, 10.0), label="block", color="silver")

def step_02_pin(params):
    shift_x = 10.0 - params["overlap"]
    return ch.tag_part(bd.Pos(shift_x, 0.0, 0.0) * bd.Box(10.0, 10.0, 10.0), label="pin")

def build_part(params):
    # Intentionally omit check_interference=True to verify the engine hard gate catches it.
    return bd.Compound(children=[step_01_block(params), step_02_pin(params)], label="clash_unit")

def verify(body, params):
    # Intentionally omit interference assertion to verify runner hard gate.
    assert len(body.solids()) == 2
    assert body.is_valid
"""
    svc = CADToolService(Settings(data_dir=tmp_path / "data"))
    blocked_export = tmp_path / "blocked_out"

    blocked = svc.build_cad_model(
        code=clashing_script,
        name="clash_unit",
        design_spec={"expected_solid_count": 2},
        export_dir=str(blocked_export),
    )
    assert blocked["status"] == "interference_failed", blocked
    assert blocked["failure_stage"] == "interference"
    assert blocked["error_type"] == "AssemblyInterferenceError"
    assert "200.0000 mm3" in blocked["error_message"]
    assert blocked["exported_files"] == {}
    assert not (blocked_export / "model.step").exists()
    # Diagnostic STEP remains in version storage so render_views can inspect the clash.
    assert Path(blocked["artifacts"]["step"]).exists()

    allowed_export = tmp_path / "allowed_out"
    allowed = svc.build_cad_model(
        code=clashing_script,
        name="press_fit_unit",
        design_spec={
            "expected_solid_count": 2,
            "allowed_interference_pairs": [["pin", "block"]],
        },
        export_dir=str(allowed_export),
    )
    assert allowed["status"] == "ok", allowed
    assert allowed["spec_alignment"]["aligned"] is True
    assert (allowed_export / "model.step").exists()

    recalc_export = tmp_path / "recalc_out"
    recalc = svc.recalculate_params(
        session_id=allowed["session_id"],
        version_id=allowed["version_id"],
        params_override={"overlap": 1.0},
        export_dir=str(recalc_export),
    )
    assert recalc["status"] == "ok", recalc
    assert (recalc_export / "model.step").exists()
