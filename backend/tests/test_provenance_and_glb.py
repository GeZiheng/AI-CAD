"""Automated tests for Code-as-Timeline made_by provenance and topology-preserving GLB."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

from app.config import Settings
from app.mcp_server import CADToolService, handle_request

BRACKET_SCRIPT = '''
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "plate_len": {"default": 60.0, "min": 30.0, "max": 120.0, "unit": "mm"},
    "plate_wid": {"default": 40.0, "min": 20.0, "max": 80.0, "unit": "mm"},
    "plate_thk": {"default": 8.0, "min": 4.0, "max": 20.0, "unit": "mm"},
    "boss_dia": {"default": 18.0, "min": 10.0, "max": 30.0, "unit": "mm"},
    "boss_h": {"default": 10.0, "min": 4.0, "max": 25.0, "unit": "mm"},
    "hole_dia": {"default": 6.6, "min": 3.0, "max": 12.0, "unit": "mm"},
    "hole_x": {"default": 20.0, "min": 10.0, "max": 40.0, "unit": "mm"},
    "fillet_r": {"default": 2.0, "min": 0.5, "max": 4.0, "unit": "mm"},
}


def step_01_base(params):
    """Create rectangular base plate."""
    return bd.Box(
        params["plate_len"],
        params["plate_wid"],
        params["plate_thk"],
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
    )


def step_02_boss(body, params):
    """Add central cylindrical boss on top of base plate."""
    boss = bd.Pos(0, 0, params["plate_thk"]) * bd.Cylinder(
        radius=params["boss_dia"] / 2.0,
        height=params["boss_h"],
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
    )
    return body + boss


def step_03_holes(body, params):
    """Cut two symmetric through mounting holes in base plate."""
    for x in (-params["hole_x"], params["hole_x"]):
        cutter = bd.Pos(x, 0.0, -0.2) * bd.Cylinder(
            radius=params["hole_dia"] / 2.0,
            height=params["plate_thk"] + 0.4,
            align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
        )
        body = body - cutter
    return body


def step_04_fillets(body, params):
    """Fillet the four outer vertical corners of the base plate."""
    v_edges = body.edges().filter_by(bd.Axis.Z)
    outer_edges = [e for e in v_edges if abs(e.center().X) > params["plate_len"] * 0.4]
    return ch.safe_fillet(body, outer_edges, radius=params["fillet_r"], label="corner_fillets")


def build_part(params, disabled_steps=None):
    disabled = set(disabled_steps or [])
    body = step_01_base(params)
    if "step_02_boss" not in disabled:
        body = step_02_boss(body, params)
    if "step_03_holes" not in disabled:
        body = step_03_holes(body, params)
    if "step_04_fillets" not in disabled:
        body = step_04_fillets(body, params)
    return body


def verify(body, params):
    assert len(body.solids()) == 1
'''


ASSEMBLY_SCRIPT = '''
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "plate_size": {"default": 40.0, "min": 20.0, "max": 80.0, "unit": "mm"},
    "plate_thk": {"default": 6.0, "min": 3.0, "max": 15.0, "unit": "mm"},
    "pin_dia": {"default": 10.0, "min": 4.0, "max": 20.0, "unit": "mm"},
    "pin_h": {"default": 20.0, "min": 10.0, "max": 40.0, "unit": "mm"},
}


def step_01_plate(params):
    plate = bd.Box(
        params["plate_size"],
        params["plate_size"],
        params["plate_thk"],
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
    )
    return ch.tag_part(plate, label="base_plate", color=(0.2, 0.4, 0.8), material="aluminum_6061")


def step_02_pin(params):
    pin = bd.Pos(0, 0, params["plate_thk"] + 0.2) * bd.Cylinder(
        radius=params["pin_dia"] / 2.0,
        height=params["pin_h"],
        align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN),
    )
    return ch.tag_part(pin, label="guide_pin", color=(0.8, 0.2, 0.2), material="stainless_steel")


def build_part(params, disabled_steps=None):
    p1 = step_01_plate(params)
    p2 = step_02_pin(params)
    return ch.make_assembly([p1, p2], label="pin_fixture")


def verify(body, params):
    assert len(body.solids()) == 2
'''


def _parse_glb(glb_path: Path) -> tuple[dict[str, Any], bytes]:
    raw = glb_path.read_bytes()
    magic, version, total_len = struct.unpack_from("<4sII", raw, 0)
    assert magic == b"glTF"
    assert version == 2
    assert total_len == len(raw)

    json_len, json_type = struct.unpack_from("<II", raw, 12)
    assert json_type == 0x4E4F534A
    json_bytes = raw[20 : 20 + json_len]
    gltf = json.loads(json_bytes.decode("utf-8"))

    bin_header_off = 20 + json_len
    bin_len, bin_type = struct.unpack_from("<II", raw, bin_header_off)
    assert bin_type == 0x004E4942
    bin_blob = raw[bin_header_off + 8 : bin_header_off + 8 + bin_len]
    return gltf, bin_blob


def test_provenance_inner_loops_and_topology_glb(tmp_path: Path) -> None:
    svc = CADToolService(Settings(data_dir=tmp_path / "data"))
    res = svc.build_cad_model(code=BRACKET_SCRIPT, name="bracket_prov")
    assert res["status"] == "ok", res
    assert "topology_map" in res["artifacts"]
    assert "glb" in res["artifacts"]

    topo_summary = res["topology_summary"]
    assert topo_summary is not None
    assert topo_summary["part_count"] == 1
    assert topo_summary["face_count"] > 10
    assert topo_summary["mapped_face_ratio"] == 1.0
    assert topo_summary["tracked_steps"] == [
        "step_01_base",
        "step_02_boss",
        "step_03_holes",
        "step_04_fillets",
    ]

    topo_path = Path(res["artifacts"]["topology_map"])
    topo = json.loads(topo_path.read_text(encoding="utf-8"))

    # Verify cylindrical holes are attributed to step_03_holes with accurate diameter & PARAMS
    hole_faces = [
        f
        for f in topo["faces"]
        if f["surface_type"] == "cylinder"
        and f["geometry"].get("is_hole")
        and abs(f["geometry"]["diameter_mm"] - 6.6) < 0.05
    ]
    assert len(hole_faces) == 2
    for hf in hole_faces:
        assert hf["made_by"] is not None
        assert hf["made_by"]["step"] == "step_03_holes"
        assert "hole_dia" in hf["made_by"]["params_used"]

    # Verify boss cylinder is attributed to step_02_boss
    boss_faces = [
        f
        for f in topo["faces"]
        if f["surface_type"] == "cylinder"
        and not f["geometry"].get("is_hole")
        and abs(f["geometry"]["diameter_mm"] - 18.0) < 0.05
    ]
    assert len(boss_faces) == 1
    assert boss_faces[0]["made_by"]["step"] == "step_02_boss"
    assert "boss_dia" in boss_faces[0]["made_by"]["params_used"]

    # Verify corner fillets are attributed to step_04_fillets
    fillet_faces = [
        f
        for f in topo["faces"]
        if f["surface_type"] == "cylinder"
        and abs(f["geometry"]["radius_mm"] - 2.0) < 0.05
    ]
    assert len(fillet_faces) == 4
    for ff in fillet_faces:
        assert ff["made_by"]["step"] == "step_04_fillets"
        assert "fillet_r" in ff["made_by"]["params_used"]

    # Verify host planar face has circular inner loops referencing the 6.6 mm holes
    top_plate_faces = [
        f
        for f in topo["faces"]
        if f["surface_type"] == "plane"
        and f["geometry"].get("normal") == [0.0, 0.0, 1.0]
        and abs(f["center_mm"][2] - 8.0) < 0.1
    ]
    assert len(top_plate_faces) == 1
    host_face = top_plate_faces[0]
    assert host_face["made_by"]["created_by"] == "step_01_base"
    circ_loops = [lp for lp in host_face["inner_loops"] if lp["is_circular"]]
    hole_loops = [lp for lp in circ_loops if abs((lp["diameter_mm"] or 0.0) - 6.6) < 0.05]
    assert len(hole_loops) == 2
    hole_fids = {hf["id"] for hf in hole_faces}
    for lp in hole_loops:
        assert any(fid in hole_fids for fid in lp["adjacent_face_ids"])

    # Verify topology-preserving GLB structure & 1:1 face/edge range alignment
    gltf, _bin_blob = _parse_glb(Path(res["artifacts"]["glb"]))
    assert gltf["asset"]["extras"]["ai_cad"]["topology_preserved"] is True
    assert gltf["asset"]["extras"]["ai_cad"]["face_count"] == len(topo["faces"])
    assert gltf["asset"]["extras"]["ai_cad"]["edge_count"] == len(topo["edges"])

    face_meshes = [
        m
        for m in gltf["meshes"]
        if m.get("extras", {}).get("ai_cad", {}).get("kind") == "part_faces"
    ]
    edge_meshes = [
        m
        for m in gltf["meshes"]
        if m.get("extras", {}).get("ai_cad", {}).get("kind") == "part_edges"
    ]
    assert len(face_meshes) == 1
    assert len(edge_meshes) == 1

    face_ranges = face_meshes[0]["extras"]["ai_cad"]["face_ranges"]
    idx_acc = gltf["accessors"][face_meshes[0]["primitives"][0]["indices"]]
    assert sum(r[2] for r in face_ranges) == idx_acc["count"]

    for f_entry, rng in zip(topo["faces"], face_ranges, strict=True):
        assert f_entry["ordinal"] == rng[0]
        assert f_entry["mesh_range"]["first_index"] == rng[1]
        assert f_entry["mesh_range"]["index_count"] == rng[2]

    edge_ranges = edge_meshes[0]["extras"]["ai_cad"]["edge_ranges"]
    assert len(edge_ranges) == len(topo["edges"])
    for e_entry, erng in zip(topo["edges"], edge_ranges, strict=True):
        assert e_entry["ordinal"] == erng[0]
        assert e_entry["polyline_range"]["first_vertex"] == erng[1]
        assert e_entry["polyline_range"]["vertex_count"] == erng[2]


def test_assembly_topology_glb_and_mcp_query_topology(tmp_path: Path) -> None:
    svc = CADToolService(Settings(data_dir=tmp_path / "data"))
    res = svc.build_cad_model(code=ASSEMBLY_SCRIPT, name="pin_fixture")
    assert res["status"] == "ok", res

    topo = json.loads(Path(res["artifacts"]["topology_map"]).read_text(encoding="utf-8"))
    assert len(topo["parts"]) == 2
    assert [p["label"] for p in topo["parts"]] == ["base_plate", "guide_pin"]
    assert topo["parts"][0]["material"]["name"].lower() == "alu_g6061_t6"
    assert topo["parts"][1]["material"]["name"].lower() == "stainless_steel"

    gltf, _ = _parse_glb(Path(res["artifacts"]["glb"]))
    assert len(gltf["nodes"]) == 4  # 2 face meshes + 2 edge meshes
    face_meshes = [
        m
        for m in gltf["meshes"]
        if m.get("extras", {}).get("ai_cad", {}).get("kind") == "part_faces"
    ]
    assert [m["name"] for m in face_meshes] == ["base_plate", "guide_pin"]

    # Test query_topology via MCP JSON-RPC dispatch
    sid = res["session_id"]
    vid = res["version_id"]

    summary_resp = handle_request(
        svc,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "query_topology",
                "arguments": {"session_id": sid, "version_id": vid},
            },
        },
    )
    assert summary_resp is not None
    assert summary_resp["result"]["isError"] is False
    summary_data = json.loads(summary_resp["result"]["content"][0]["text"])
    assert summary_data["summary"]["part_count"] == 2
    assert len(summary_data["steps"]) == 2

    # Query a pin cylinder face directly
    pin_cyl = next(
        f
        for f in topo["faces"]
        if f["part_label"] == "guide_pin" and f["surface_type"] == "cylinder"
    )
    elem_data = svc.query_topology(session_id=sid, version_id=vid, element_id=pin_cyl["id"])
    assert elem_data["kind"] == "face"
    assert elem_data["made_by"]["step"] == "step_02_pin"
    assert "pin_dia" in elem_data["related_params"]
    assert elem_data["related_params"]["pin_dia"]["value"] == 10.0

    # Recalculate params and verify updated topology_map reflects new pin diameter
    recalc = svc.recalculate_params(
        session_id=sid,
        version_id=vid,
        params_override={"pin_dia": 14.0},
    )
    assert recalc["status"] == "ok", recalc
    step_filtered = svc.query_topology(
        session_id=sid,
        version_id=recalc["version_id"],
        step_name="step_02_pin",
        surface_type="cylinder",
    )
    assert step_filtered["matched_face_count"] == 1
    assert abs(step_filtered["faces"][0]["geometry"]["diameter_mm"] - 14.0) < 0.05


ANIMATED_ASSEMBLY_SCRIPT = '''
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "stroke": {"default": 12.0, "min": 4.0, "max": 24.0, "unit": "mm"},
}


def step_01_base(params):
    return ch.tag_part(
        bd.Box(40.0, 40.0, 6.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        label="base_plate",
        color="#8C949E",
    )


def step_02_slider(params):
    return ch.tag_part(
        bd.Pos(0.0, 0.0, 10.0)
        * bd.Box(16.0, 16.0, 8.0, align=(bd.Align.CENTER, bd.Align.CENTER, bd.Align.MIN)),
        label="slider",
        color="#2563EB",
    )


def step_03_rotor(params):
    return ch.tag_part(
        bd.Pos(0.0, 0.0, 26.0) * bd.Cylinder(4.0, 12.0),
        label="rotor",
        color="#D2D8DF",
    )


def build_part(params, disabled_steps=None):
    base = step_01_base(params)
    slider = step_02_slider(params)
    rotor = step_03_rotor(params)
    asm = ch.make_assembly([base, slider, rotor], label="animated_stage")
    s = params["stroke"]
    return ch.attach_animation(
        asm,
        name="cycle",
        duration=2.0,
        tracks=[
            {
                "target": "slider",
                "times": [0.0, 1.0, 2.0],
                "translations": [[0.0, 0.0, 0.0], [0.0, 0.0, s], [0.0, 0.0, 0.0]],
            },
            {
                "target": "rotor",
                "times": [0.0, 2.0],
                "pivot": [0.0, 0.0, 26.0],
                "axis": [0.0, 0.0, 1.0],
                "angles_deg": [0.0, 720.0],
            },
        ],
    )


def verify(body, params):
    assert len(body.solids()) == 3
'''


def test_animated_assembly_glb_export(tmp_path: Path) -> None:
    svc = CADToolService(Settings(data_dir=tmp_path / "data"))
    res = svc.build_cad_model(code=ANIMATED_ASSEMBLY_SCRIPT, name="anim_stage")
    assert res["status"] == "ok", res

    gltf, bin_blob = _parse_glb(Path(res["artifacts"]["glb"]))
    meta = gltf["asset"]["extras"]["ai_cad"]
    assert meta["topology_preserved"] is True
    assert meta["animation_count"] == 1
    assert meta["animations"][0]["name"] == "cycle"
    assert abs(meta["animations"][0]["duration"] - 2.0) < 1e-6

    anims = gltf.get("animations")
    assert isinstance(anims, list) and len(anims) == 1
    clip = anims[0]
    assert clip["name"] == "cycle"

    # Both slider (translation) and rotor (rotation) channels exist and target grouped part nodes
    channels_by_path: dict[str, list[dict[str, Any]]] = {}
    for ch_entry in clip["channels"]:
        channels_by_path.setdefault(ch_entry["target"]["path"], []).append(ch_entry)
    assert len(channels_by_path.get("translation", [])) == 1
    assert len(channels_by_path.get("rotation", [])) == 1

    # Verify rotor's 720-degree spin was auto-subdivided (> 2 keyframes) with valid unit quaternions
    rot_ch = channels_by_path["rotation"][0]
    rot_node = gltf["nodes"][rot_ch["target"]["node"]]
    assert rot_node["name"] == "rotor"
    assert rot_node["translation"] == [0.0, 0.0, 26.0]
    # Grouped pivot node -> offset node -> [face node, edge node]
    offset_node = gltf["nodes"][rot_node["children"][0]]
    assert offset_node["translation"] == [0.0, 0.0, -26.0]
    assert len(offset_node["children"]) == 2

    rot_sampler = clip["samplers"][rot_ch["sampler"]]
    time_acc = gltf["accessors"][rot_sampler["input"]]
    rot_acc = gltf["accessors"][rot_sampler["output"]]
    assert time_acc["count"] >= 13  # 720 deg / 60 deg = 12 segments -> 13 samples
    assert time_acc["min"] == [0.0]
    assert time_acc["max"] == [2.0]
    assert rot_acc["type"] == "VEC4"
    assert rot_acc["count"] == time_acc["count"]

    # Verify consecutive quaternion dots are positive (no shortest-arc flip)
    bv = gltf["bufferViews"][rot_acc["bufferView"]]
    raw_q = bin_blob[bv["byteOffset"] : bv["byteOffset"] + bv["byteLength"]]
    quats = [struct.unpack_from("<4f", raw_q, i * 16) for i in range(rot_acc["count"])]
    for q0, q1 in zip(quats[:-1], quats[1:], strict=True):
        dot = sum(a * b for a, b in zip(q0, q1, strict=True))
        assert dot > 0.5

    # Provenance & face_ranges remain intact alongside animations
    topo = json.loads(Path(res["artifacts"]["topology_map"]).read_text(encoding="utf-8"))
    assert topo["summary"]["mapped_face_ratio"] == 1.0
    assert topo["summary"]["part_count"] == 3


MINIATURE_RING_SCRIPT = '''
import build123d as bd

PARAMS = {
    "od": {"default": 3.175, "min": 1.0, "max": 10.0, "unit": "mm"},
    "id": {"default": 1.016, "min": 0.5, "max": 5.0, "unit": "mm"},
    "h": {"default": 1.1906, "min": 0.5, "max": 5.0, "unit": "mm"},
}


def step_01_ring(params):
    outer = bd.Cylinder(params["od"] / 2.0, params["h"])
    inner = bd.Cylinder(params["id"] / 2.0, params["h"] + 0.4)
    return outer - inner


def build_part(params, disabled_steps=None):
    return step_01_ring(params)


def verify(body, params):
    assert len(body.solids()) == 1
'''


def test_miniature_curved_edges_use_adaptive_high_resolution_polylines(tmp_path: Path) -> None:
    """Small circular parts (~3 mm OD, ~1 mm bore) must keep smooth circular edge polylines."""
    svc = CADToolService(Settings(data_dir=tmp_path / "data"))
    res = svc.build_cad_model(code=MINIATURE_RING_SCRIPT, name="mini_ring")
    assert res["status"] == "ok", res

    gltf, _ = _parse_glb(Path(res["artifacts"]["glb"]))
    edge_meshes = [
        m
        for m in gltf["meshes"]
        if m.get("extras", {}).get("ai_cad", {}).get("kind") == "part_edges"
    ]
    assert len(edge_meshes) == 1
    edge_ranges = edge_meshes[0]["extras"]["ai_cad"]["edge_ranges"]
    feature_segment_counts = [
        vcount // 2 for _, _, vcount, cls in edge_ranges if cls != "seam" and vcount > 0
    ]
    # 4 circular feature edges (2 outer + 2 inner bore), each finely discretized (>= 48 segments)
    assert len(feature_segment_counts) == 4
    assert min(feature_segment_counts) >= 48


