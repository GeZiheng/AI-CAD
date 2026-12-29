"""End-to-end HTTP tests for the minimalist local ai-cad 3D viewer server."""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

from app.config import Settings
from app.mcp_server import CADToolService
from app.viewer_launcher import open_ai_cad_viewer
from app.viewer_server import create_viewer_server
from tests.test_provenance_and_glb import BRACKET_SCRIPT


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=15) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def _post_json(url: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        assert resp.status == 200
        return json.loads(resp.read().decode("utf-8"))


def test_viewer_server_api_glb_topology_and_recalculate(tmp_path: Path) -> None:
    svc = CADToolService(Settings(data_dir=tmp_path / "data"))
    built = svc.build_cad_model(code=BRACKET_SCRIPT, name="bracket_viewer")
    assert built["status"] == "ok", built
    sid = built["session_id"]
    vid = built["version_id"]

    fake_dist = tmp_path / "dist"
    (fake_dist / "assets").mkdir(parents=True)
    (fake_dist / "index.html").write_text("<html><body>ai-cad-ui</body></html>", encoding="utf-8")
    (fake_dist / "assets" / "app.js").write_text("export const ok = true;\n", encoding="utf-8")
    (fake_dist / "assets" / "app.css").write_text("body { margin: 0; }\n", encoding="utf-8")

    server = create_viewer_server(
        host="127.0.0.1",
        port=0,
        service=svc,
        dist_dir=fake_dist,
        initial_session_id=sid,
        initial_version_id=vid,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = server.base_url

        # 1. Health & static index.html
        health = _get_json(f"{base}/api/health")
        assert health["status"] == "ok"
        assert health["service"] == "ai-cad-viewer"
        assert isinstance(health["pid"], int) and health["pid"] > 0
        assert health["initial_session_id"] == sid

        with urllib.request.urlopen(f"{base}/", timeout=10) as resp:
            assert resp.status == 200
            assert "text/html" in resp.headers.get("Content-Type", "")
            assert "ai-cad-ui" in resp.read().decode("utf-8")

        # 1b. Static JS/CSS MIME types must not fall back to Windows registry text/plain
        with urllib.request.urlopen(f"{base}/assets/app.js", timeout=10) as resp:
            assert resp.status == 200
            assert "application/javascript" in resp.headers.get("Content-Type", "")
        with urllib.request.urlopen(f"{base}/assets/app.css", timeout=10) as resp:
            assert resp.status == 200
            assert "text/css" in resp.headers.get("Content-Type", "")

        # 2. Sessions & model metadata
        sessions = _get_json(f"{base}/api/sessions")
        assert len(sessions["sessions"]) == 1
        assert sessions["sessions"][0]["session_id"] == sid

        detail = _get_json(f"{base}/api/models/{sid}/{vid}")
        assert detail["name"] == "bracket_viewer"
        assert detail["resolved_params"]["hole_dia"] == 6.6
        assert len(detail["session_versions"]) == 1

        # 3. Binary GLB & topology_map.json
        with urllib.request.urlopen(f"{base}/api/models/{sid}/{vid}/glb", timeout=10) as resp:
            assert resp.status == 200
            glb_bytes = resp.read()
            assert glb_bytes[:4] == b"glTF"

        topo = _get_json(f"{base}/api/models/{sid}/{vid}/topology")
        assert topo["summary"]["mapped_face_ratio"] == 1.0

        # 4. Download STEP
        with urllib.request.urlopen(
            f"{base}/api/models/{sid}/{vid}/download/step", timeout=10
        ) as resp:
            assert resp.status == 200
            assert b"ISO-10303-21;" in resp.read(256)

        # 5. 0-Token POST /recalculate
        recalc = _post_json(
            f"{base}/api/models/{sid}/{vid}/recalculate",
            {"params_override": {"hole_dia": 8.0}},
        )
        assert recalc["status"] == "ok"
        new_vid = recalc["version_id"]
        assert new_vid != vid

        new_detail = _get_json(f"{base}/api/models/{sid}/{new_vid}")
        assert new_detail["resolved_params"]["hole_dia"] == 8.0
        assert len(new_detail["session_versions"]) == 2

        # 6. POST /api/notify + open_ai_cad_viewer live probe/notify roundtrip
        notified = _post_json(
            f"{base}/api/notify",
            {"session_id": sid, "version_id": new_vid},
        )
        assert notified["status"] == "ok"
        assert notified["session_id"] == sid
        assert notified["version_id"] == new_vid
        assert f"session={sid}" in notified["url"]
        assert f"version={new_vid}" in notified["url"]

        launch_res, already_emitted = open_ai_cad_viewer(
            session_id=sid,
            version_id=new_vid,
            host="127.0.0.1",
            port=server.server_address[1],
            settings=svc.settings,
            no_open=True,
            agent_mode=True,
        )
        assert already_emitted is False
        assert launch_res.status == "ok"
        assert launch_res.session_id == sid
        assert launch_res.version_id == new_vid
        assert launch_res.url == f"{base}/?session={sid}&version={new_vid}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
