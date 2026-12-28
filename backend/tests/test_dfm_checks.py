"""Deterministic tests for exact B-Rep DFM checks across general, CNC, FDM, and sheet metal."""

from __future__ import annotations

import build123d as bd
import pytest

import cad_helpers as ch
from cad_runtime.inspect_dfm import check_dfm


def _make_pocket_block(*, fillet_radius: float | None = None) -> bd.Shape:
    body = bd.Box(60.0, 40.0, 20.0) - bd.Pos(0.0, 0.0, 5.0) * bd.Box(30.0, 20.0, 12.0)
    if fillet_radius is None:
        return body
    vertical_pocket_edges = [
        e for e in ch.edges_parallel_to(body, "Z") if abs(float(e.center().X)) < 20.0
    ]
    return ch.safe_fillet(body, vertical_pocket_edges, fillet_radius, label="pocket_corner")


def _make_sheet_l_bracket(
    *,
    thickness: float = 2.0,
    inner_radius: float = 2.0,
    hole_offset_from_bend: float | None = None,
) -> bd.Shape:
    base = bd.Box(30.0, 20.0, thickness, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN))
    wall = bd.Box(30.0, thickness, 20.0, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN))
    raw = (base + wall).clean()
    e_in = [
        e
        for e in ch.edges_parallel_to(raw, "X")
        if abs(float(e.center().Y) - thickness) < 1e-4
        and abs(float(e.center().Z) - thickness) < 1e-4
    ]
    e_out = [
        e
        for e in ch.edges_parallel_to(raw, "X")
        if abs(float(e.center().Y)) < 1e-4 and abs(float(e.center().Z)) < 1e-4
    ]
    bent = ch.safe_fillet(raw, e_in, inner_radius, label="inner_bend")
    bent = ch.safe_fillet(bent, e_out, inner_radius + thickness, label="outer_bend")
    if hole_offset_from_bend is not None:
        hole_y = thickness + inner_radius + hole_offset_from_bend
        hole = bd.Pos(0.0, hole_y, -0.2) * bd.Cylinder(
            2.0,
            thickness + 0.4,
            align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
        )
        bent = (bent - hole).clean()
    return bent


def test_dfm_wall_thickness_detects_thin_rib_and_passes_thick_block() -> None:
    thick = bd.Box(20.0, 20.0, 5.0)
    rep_ok = check_dfm(thick, "general")
    assert rep_ok["passed"] is True
    assert rep_ok["metrics"]["min_wall_mm"] == pytest.approx(5.0, abs=0.05)

    thin_rib = bd.Box(20.0, 20.0, 5.0) + bd.Pos(0.0, 0.0, 5.0) * bd.Box(0.6, 15.0, 10.0)
    rep_thin = check_dfm(thin_rib, "general")
    assert rep_thin["passed"] is False
    assert rep_thin["metrics"]["min_wall_mm"] == pytest.approx(0.6, abs=0.05)
    thin_errs = [v for v in rep_thin["violations"] if v["code"] == "thin_wall"]
    assert thin_errs
    assert thin_errs[0]["value"] == pytest.approx(0.6, abs=0.05)

    # Hollow box with uniform 2.0 mm wall passes both cnc and fdm
    hollow = bd.Box(30.0, 30.0, 30.0) - bd.Box(26.0, 26.0, 26.0)
    for proc in ("cnc", "fdm"):
        rep_h = check_dfm(hollow, proc)
        assert rep_h["metrics"]["min_wall_mm"] == pytest.approx(2.0, abs=0.05)
        assert not any(v["code"] == "thin_wall" for v in rep_h["violations"])


def test_dfm_cnc_sharp_vs_filleted_pocket_and_open_l_bracket() -> None:
    sharp_pocket = _make_pocket_block(fillet_radius=None)
    rep_sharp = check_dfm(sharp_pocket, "cnc")
    assert rep_sharp["passed"] is False
    assert rep_sharp["metrics"]["sharp_internal_corner_count"] >= 4
    assert any(v["code"] == "sharp_internal_corner" for v in rep_sharp["violations"])

    good_pocket = _make_pocket_block(fillet_radius=3.0)
    rep_good = check_dfm(good_pocket, "cnc")
    assert rep_good["passed"] is True, rep_good["violations"]
    assert rep_good["metrics"]["sharp_internal_corner_count"] == 0
    assert rep_good["metrics"]["min_internal_corner_radius_mm"] == pytest.approx(3.0, abs=0.05)

    tight_pocket = _make_pocket_block(fillet_radius=0.5)
    rep_tight = check_dfm(tight_pocket, "cnc")
    assert rep_tight["passed"] is False
    assert rep_tight["metrics"]["undersized_internal_corner_count"] == 4
    assert any(v["code"] == "undersized_internal_corner" for v in rep_tight["violations"])

    # Open L-bracket inner root is accessible by a square end mill -> zero false positives
    l_bracket = bd.Box(
        40.0, 30.0, 5.0, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN)
    ) + bd.Box(40.0, 5.0, 30.0, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN))
    rep_lbr = check_dfm(l_bracket, "cnc")
    assert rep_lbr["passed"] is True, rep_lbr["violations"]
    assert rep_lbr["metrics"]["sharp_internal_corner_count"] == 0


def test_dfm_fdm_overhang_vs_chamfered_and_build_plate_exemption() -> None:
    upright = bd.Box(20.0, 20.0, 15.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    rep_up = check_dfm(upright, "fdm")
    assert rep_up["passed"] is True
    assert rep_up["metrics"]["overhang_face_count"] == 0

    overhang = bd.Box(
        20.0, 10.0, 20.0, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN)
    ) + bd.Pos(0.0, 10.0, 15.0) * bd.Box(
        20.0, 12.0, 5.0, align=(bd.Align.CENTER, bd.Align.MIN, bd.Align.MIN)
    )
    rep_oh = check_dfm(overhang, "fdm")
    assert rep_oh["passed"] is False
    assert rep_oh["metrics"]["max_overhang_deg"] == pytest.approx(90.0, abs=0.5)
    assert any(v["code"] == "severe_overhang" for v in rep_oh["violations"])

    with bd.BuildPart() as bp:
        with bd.BuildSketch(bd.Plane.YZ):
            with bd.BuildLine():
                bd.Polyline((0, 0), (10, 0), (10, 10), (20, 20), (20, 25), (0, 25), (0, 0))
            bd.make_face()
        bd.extrude(amount=20.0)
    rep_chamfer = check_dfm(bp.part, "fdm")
    assert rep_chamfer["passed"] is True, rep_chamfer["violations"]
    assert rep_chamfer["metrics"]["max_overhang_deg"] <= 45.5


def test_dfm_sheet_metal_uniform_bend_tight_bend_and_stepped_block() -> None:
    good_sheet = _make_sheet_l_bracket(thickness=2.0, inner_radius=2.0, hole_offset_from_bend=8.0)
    rep_ok = check_dfm(good_sheet, "sheet_metal")
    assert rep_ok["passed"] is True, rep_ok["violations"]
    assert rep_ok["metrics"]["nominal_sheet_thickness_mm"] == pytest.approx(2.0, abs=0.1)
    assert rep_ok["metrics"]["bend_count"] >= 1
    assert not any(v["code"] == "hole_too_close_to_bend" for v in rep_ok["violations"])

    close_hole_sheet = _make_sheet_l_bracket(
        thickness=2.0, inner_radius=2.0, hole_offset_from_bend=1.0
    )
    rep_close_hole = check_dfm(close_hole_sheet, "sheet_metal")
    assert rep_close_hole["passed"] is True
    assert any(v["code"] == "hole_too_close_to_bend" for v in rep_close_hole["violations"])

    tight_bend = _make_sheet_l_bracket(thickness=2.0, inner_radius=0.5)
    rep_tight = check_dfm(tight_bend, "sheet_metal")
    assert rep_tight["passed"] is False
    assert any(v["code"] == "undersized_bend_radius" for v in rep_tight["violations"])

    # Stepped machined block inside 0.5..6.0 mm gauge limits must still fail uniformity
    stepped = bd.Box(
        40.0, 30.0, 1.5, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)
    ) + bd.Box(20.0, 15.0, 5.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN))
    rep_step = check_dfm(stepped, "sheet_metal")
    assert rep_step["passed"] is False
    assert any(v["code"] == "non_uniform_sheet_thickness" for v in rep_step["violations"])


def test_dfm_rejects_unknown_process_and_open_shell() -> None:
    with pytest.raises(ValueError, match="Unsupported DFM process"):
        check_dfm(bd.Box(10.0, 10.0, 10.0), "laser_sintering")

    open_shell = bd.Shell(list(bd.Box(10.0, 10.0, 10.0).faces())[:5])
    rep_open = check_dfm(open_shell, "general")
    assert rep_open["passed"] is False
    assert any(v["code"] == "no_solids" for v in rep_open["violations"])
