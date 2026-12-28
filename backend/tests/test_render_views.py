"""Tests for OCCT offscreen shaded, capped section, and pure-CPU HLR multi-view rendering."""

from __future__ import annotations

from pathlib import Path

import build123d as bd
import numpy as np
import pytest
from PIL import Image

from cad_runtime.render_hlr import render_shape_views


def _sample_part_with_blind_hole() -> bd.Shape:
    return bd.Box(40.0, 30.0, 20.0) - bd.Pos(0.0, 0.0, 4.0) * bd.Cylinder(6.0, 12.0)


def test_render_shaded_and_section_orange_cap(tmp_path: Path) -> None:
    part = _sample_part_with_blind_hole()
    out_dir = tmp_path / "shaded"
    res = render_shape_views(
        part,
        out_dir,
        name="blind_hole_block",
        views=["iso", "front", "top", "section_y"],
        mode="shaded",
        width=480,
        height=360,
    )

    assert res["requested_mode"] == "shaded"
    assert res["actual_mode"] == "shaded", res["warnings"]
    assert res["views"] == ["iso", "front", "top", "section_y"]

    sheet_path = Path(res["contact_sheet"])
    assert sheet_path.exists()
    with Image.open(sheet_path) as im:
        arr = np.asarray(im)
        assert arr.ndim == 3 and arr.shape[2] == 3
        assert float(arr.std()) > 5.0

    sec_path = Path(res["individual_images"]["section_y"])
    assert sec_path.exists()
    with Image.open(sec_path) as sec_im:
        sec_arr = np.asarray(sec_im)
        orange_mask = (
            (sec_arr[:, :, 0] > 200)
            & (sec_arr[:, :, 1] > 120)
            & (sec_arr[:, :, 1] < 200)
            & (sec_arr[:, :, 2] < 120)
        )
        assert int(np.sum(orange_mask)) > 100


def test_render_hlr_mode_produces_white_bg_dark_edges_and_dashed_hidden_lines(
    tmp_path: Path,
) -> None:
    part = _sample_part_with_blind_hole()
    out_dir = tmp_path / "hlr"
    res = render_shape_views(
        part,
        out_dir,
        name="blind_hole_hlr",
        views=["iso", "front", "top", "right"],
        mode="hlr",
        width=480,
        height=360,
    )

    assert res["requested_mode"] == "hlr"
    assert res["actual_mode"] == "hlr"
    assert res["contact_sheet"] == res["hlr_contact_sheet"]
    assert Path(res["contact_sheet"]).exists()

    front_path = Path(res["individual_images"]["front"])
    assert front_path.exists()
    with Image.open(front_path) as im:
        arr = np.asarray(im)
        white_ratio = float(np.mean(np.all(arr > 240, axis=-1)))
        dark_px = int(np.sum(np.all(arr < 70, axis=-1)))
        hidden_gray_px = int(
            np.sum(
                (arr[:, :, 0] > 110)
                & (arr[:, :, 0] < 190)
                & (arr[:, :, 1] > 120)
                & (arr[:, :, 1] < 195)
                & (arr[:, :, 2] > 135)
                & (arr[:, :, 2] < 210)
            )
        )
        assert white_ratio > 0.5
        assert dark_px > 500
        assert hidden_gray_px > 100


def test_render_both_mode_produces_both_sheets_and_validates_inputs(tmp_path: Path) -> None:
    part = _sample_part_with_blind_hole()
    res = render_shape_views(
        part,
        tmp_path / "both",
        name="both_demo",
        views=["iso", "section_x"],
        mode="both",
        width=360,
        height=270,
    )
    assert res["actual_mode"] == "both"
    assert res["contact_sheet"] is not None and Path(res["contact_sheet"]).exists()
    assert res["hlr_contact_sheet"] is not None and Path(res["hlr_contact_sheet"]).exists()
    assert res["contact_sheet"] != res["hlr_contact_sheet"]

    with pytest.raises(ValueError, match="Unknown view preset"):
        render_shape_views(part, tmp_path / "bad_v", views=["persp_magic"])

    with pytest.raises(ValueError, match="Unsupported render mode"):
        render_shape_views(part, tmp_path / "bad_m", mode="raytrace")
