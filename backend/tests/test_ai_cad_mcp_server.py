"""End-to-end Stdio tests for the ai-cad MCP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from tests.test_helpers_and_nema17_baseline import NEMA17_CODE_AS_TIMELINE

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _run_ai_cad_mcp(data_dir: Path, requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    payload = "\n".join(json.dumps(req) for req in requests) + "\n"
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BACKEND_DIR)
    env["PYTHONUTF8"] = "1"
    env["AI_CAD_DATA_DIR"] = str(data_dir)
    proc = subprocess.run(
        [sys.executable, "-u", "-m", "app.mcp_server"],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(BACKEND_DIR),
        env=env,
        timeout=60,
        check=True,
    )
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def _tool_call(req_id: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }


def test_ai_cad_mcp_handshake_and_tool_list(tmp_path: Path) -> None:
    responses = _run_ai_cad_mcp(
        tmp_path / "data",
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/templates/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/list"},
        ],
    )
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5, 6]
    assert responses[0]["result"]["serverInfo"]["name"] == "ai-cad"
    assert responses[1]["result"] == {}
    assert responses[2]["result"] == {"resources": []}
    assert responses[3]["result"] == {"resourceTemplates": []}
    assert responses[4]["result"] == {"prompts": []}

    tools = responses[5]["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "build_cad_model",
        "recalculate_params",
        "inspect_step_file",
        "audit_cad_script",
        "list_models",
        "get_model",
        "render_views",
        "check_dfm",
        "query_topology",
        "parse_2d_sketch",
    ]
    read_only = {t["name"]: t["annotations"]["readOnlyHint"] for t in tools}
    assert read_only["build_cad_model"] is False
    assert read_only["recalculate_params"] is False
    assert read_only["inspect_step_file"] is True
    assert read_only["audit_cad_script"] is True
    assert read_only["list_models"] is True
    assert read_only["get_model"] is True
    assert read_only["render_views"] is False
    assert read_only["check_dfm"] is True
    assert read_only["query_topology"] is True
    assert read_only["parse_2d_sketch"] is False


def test_ai_cad_mcp_audit_build_recalc_inspect_and_history(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    export_dir_v1 = tmp_path / "exports_v1"
    export_dir_v2 = tmp_path / "exports_v2"

    bad_code = "import os\ndef f(b):\n    return b.faces()[0]\n"
    responses = _run_ai_cad_mcp(
        data_dir,
        [
            _tool_call(1, "audit_cad_script", {"code": bad_code, "enforce_contract": True}),
            _tool_call(2, "audit_cad_script", {"code": NEMA17_CODE_AS_TIMELINE}),
            _tool_call(
                3,
                "build_cad_model",
                {
                    "code": NEMA17_CODE_AS_TIMELINE,
                    "name": "nema17_bracket",
                    "step_schema": "AP214",
                    "export_dir": str(export_dir_v1),
                    "design_spec": {
                        "overall_bbox_mm": [80.0, 50.0, 60.0],
                        "expected_solid_count": 1,
                        "expected_holes": [
                            {"diameter_mm": 18.0, "count": 1, "axis": "Y"},
                            {"diameter_mm": 3.4, "count": 4, "axis": "Y"},
                        ],
                    },
                },
            ),
        ],
    )

    bad_audit = json.loads(responses[0]["result"]["content"][0]["text"])
    assert bad_audit["ok"] is False
    assert any("os" in e for e in bad_audit["security_errors"])
    assert any(".faces()[...]" in e for e in bad_audit["security_errors"])

    good_audit = json.loads(responses[1]["result"]["content"][0]["text"])
    assert good_audit["ok"] is True

    v1 = json.loads(responses[2]["result"]["content"][0]["text"])
    assert v1["status"] == "ok", v1
    assert v1["verify_passed"] is True
    assert v1["spec_alignment"]["aligned"] is True
    assert v1["inspect_report"]["is_valid"] is True
    assert v1["inspect_report"]["is_watertight"] is True
    assert v1["inspect_report"]["bbox"]["size"] == pytest.approx([80.0, 50.0, 60.0], abs=1e-4)
    assert (export_dir_v1 / "model.step").exists()
    assert (export_dir_v1 / "model.glb").read_bytes()[:4] == b"glTF"
    assert (export_dir_v1 / "model.stl").exists()
    assert (export_dir_v1 / "script.py").exists()

    session_id = v1["session_id"]
    v1_id = v1["version_id"]

    # Second MCP session against the same persistent SQLite/artifact store
    followup = _run_ai_cad_mcp(
        data_dir,
        [
            _tool_call(
                10,
                "recalculate_params",
                {
                    "session_id": session_id,
                    "version_id": v1_id,
                    "params_override": {"base_length": 100.0},
                    "export_dir": str(export_dir_v2),
                },
            ),
            _tool_call(
                11,
                "inspect_step_file",
                {"step_path": str(export_dir_v2 / "model.step")},
            ),
            _tool_call(12, "list_models", {"session_id": session_id}),
            _tool_call(
                13,
                "get_model",
                {"session_id": session_id, "version_id": v1_id, "include_script": True},
            ),
        ],
    )

    v2 = json.loads(followup[0]["result"]["content"][0]["text"])
    assert v2["status"] == "ok"
    assert v2["operation"] == "recalculate_params"
    assert v2["parent_version_id"] == v1_id
    assert v2["inspect_report"]["bbox"]["size"] == pytest.approx([100.0, 50.0, 60.0], abs=1e-4)

    step_check = json.loads(followup[1]["result"]["content"][0]["text"])
    assert step_check["status"] == "ok"
    assert step_check["inspect_report"]["is_valid"] is True
    assert step_check["inspect_report"]["solid_count"] == 1
    assert step_check["inspect_report"]["bbox"]["size"] == pytest.approx(
        [100.0, 50.0, 60.0], abs=1e-3
    )

    listing = json.loads(followup[2]["result"]["content"][0]["text"])
    assert listing["session_id"] == session_id
    assert len(listing["versions"]) == 2
    assert listing["versions"][1]["parent_version_id"] == v1_id

    fetched = json.loads(followup[3]["result"]["content"][0]["text"])
    assert fetched["id"] == v1_id
    assert "step_01_base_plate" in fetched["script_code"]


def test_ai_cad_mcp_reports_feature_error_without_silent_drop(tmp_path: Path) -> None:
    bad_fillet = """
import build123d as bd
import cad_helpers as ch

PARAMS = {"r": 50.0}

def step_01_base(params):
    box = bd.Box(10.0, 10.0, 10.0)
    return ch.safe_fillet(box, ch.edges_parallel_to(box, "Z"), params["r"], label="too_big")

def build_part(params):
    return step_01_base(params)

def verify(body, params):
    assert len(body.solids()) == 1
"""
    responses = _run_ai_cad_mcp(
        tmp_path / "data",
        [_tool_call(1, "build_cad_model", {"code": bad_fillet, "name": "bad_fillet"})],
    )
    res = json.loads(responses[0]["result"]["content"][0]["text"])
    assert res["status"] == "runtime_error"
    assert res["failing_step"] == "step_01_base"
    assert res["feature_error"]["operation"] == "fillet"
    assert res["feature_error"]["label"] == "too_big"
    assert res["feature_error"]["value"] == 50.0


def test_ai_cad_mcp_render_views_and_check_dfm_end_to_end(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    export_dir = tmp_path / "exports"
    views_dir = tmp_path / "custom_views"

    pocket_script = """
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "length": {"default": 60.0, "min": 20.0, "max": 200.0, "unit": "mm", "desc": "X"},
    "width": {"default": 40.0, "min": 20.0, "max": 200.0, "unit": "mm", "desc": "Y"},
    "height": {"default": 20.0, "min": 5.0, "max": 100.0, "unit": "mm", "desc": "Z"},
}

def step_01_pocket(params):
    body = bd.Box(params["length"], params["width"], params["height"])
    cavity = bd.Pos(0.0, 0.0, 5.0) * bd.Box(30.0, 20.0, 12.0)
    return body - cavity

def build_part(params):
    return ch.ensure_single_solid(step_01_pocket(params))

def verify(body, params):
    assert len(body.solids()) == 1
    assert body.is_valid
"""
    responses = _run_ai_cad_mcp(
        data_dir,
        [
            _tool_call(
                1,
                "build_cad_model",
                {"code": pocket_script, "name": "pocket_part", "export_dir": str(export_dir)},
            ),
        ],
    )
    built = json.loads(responses[0]["result"]["content"][0]["text"])
    assert built["status"] == "ok", built
    sid = built["session_id"]
    vid = built["version_id"]
    step_file = str(export_dir / "model.step")

    followup = _run_ai_cad_mcp(
        data_dir,
        [
            _tool_call(
                2,
                "render_views",
                {
                    "session_id": sid,
                    "version_id": vid,
                    "views": ["iso", "section_y"],
                    "mode": "both",
                    "width": 384,
                    "height": 288,
                },
            ),
            _tool_call(
                3,
                "render_views",
                {
                    "step_path": step_file,
                    "views": ["front", "top"],
                    "mode": "hlr",
                    "output_dir": str(views_dir),
                    "width": 320,
                    "height": 240,
                },
            ),
            _tool_call(
                4,
                "check_dfm",
                {"session_id": sid, "version_id": vid, "process": "cnc"},
            ),
            _tool_call(
                5,
                "check_dfm",
                {"step_path": step_file, "process": "fdm"},
            ),
        ],
    )

    rv_ver = json.loads(followup[0]["result"]["content"][0]["text"])
    assert rv_ver["status"] == "ok", rv_ver
    assert rv_ver["session_id"] == sid
    assert rv_ver["version_id"] == vid
    assert rv_ver["actual_mode"] == "both"
    assert Path(rv_ver["contact_sheet"]).exists()
    assert Path(rv_ver["hlr_contact_sheet"]).exists()

    rv_step = json.loads(followup[1]["result"]["content"][0]["text"])
    assert rv_step["status"] == "ok", rv_step
    assert rv_step["actual_mode"] == "hlr"
    assert Path(rv_step["contact_sheet"]).parent == views_dir.resolve()
    assert Path(rv_step["contact_sheet"]).exists()

    dfm_cnc = json.loads(followup[2]["result"]["content"][0]["text"])
    assert dfm_cnc["status"] == "ok", dfm_cnc
    assert dfm_cnc["dfm_report"]["passed"] is False
    assert dfm_cnc["dfm_report"]["metrics"]["sharp_internal_corner_count"] >= 4

    dfm_fdm = json.loads(followup[3]["result"]["content"][0]["text"])
    assert dfm_fdm["status"] == "ok", dfm_fdm
    assert dfm_fdm["dfm_report"]["passed"] is True
