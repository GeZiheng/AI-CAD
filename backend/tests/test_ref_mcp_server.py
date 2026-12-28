"""Tests for the read-only text-to-cad-ref Stdio MCP server."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

SERVER_PATH = (
    Path(__file__).resolve().parents[2]
    / ".agents"
    / "mcp"
    / "text-to-cad-ref"
    / "server.py"
)


def _run_mcp_session(root_dir: Path, requests: list[dict[str, Any]]) -> list[dict[str, Any]]:
    payload = "\n".join(json.dumps(req) for req in requests) + "\n"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["REF_REPO_ROOT"] = str(root_dir)
    proc = subprocess.run(
        [sys.executable, "-u", str(SERVER_PATH)],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=15,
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


def _create_fixture_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "fixture_repo"
    (repo / "src" / "nested").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / ".git" / "config").write_text("[core]\n\tbare = false\n", encoding="utf-8")
    (repo / "README.md").write_text("Line 1\nLine 2\nLine 3\nLine 4\n", encoding="utf-8")
    (repo / "src" / "sample.py").write_text(
        "def AlphaFunc():\n    return 'HelloCAD'\n\ndef beta_func():\n    return 42\n",
        encoding="utf-8",
    )
    (repo / "src" / "nested" / "deep.txt").write_text("deep target AlphaFunc\n", encoding="utf-8")
    (repo / "src" / "blob.bin").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x01\x02")
    return repo


def test_mcp_handshake_and_readonly_tools(tmp_path: Path) -> None:
    repo = _create_fixture_repo(tmp_path)
    responses = _run_mcp_session(
        repo,
        [
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            },
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "resources/templates/list"},
            {"jsonrpc": "2.0", "id": 6, "method": "prompts/list"},
            {"jsonrpc": "2.0", "id": 7, "method": "logging/setLevel", "params": {"level": "info"}},
        ],
    )
    assert [r["id"] for r in responses] == [1, 2, 3, 4, 5, 6, 7]
    assert responses[0]["result"]["protocolVersion"] == "2025-03-26"
    assert responses[0]["result"]["serverInfo"]["name"] == "text-to-cad-ref"
    assert responses[1]["result"] == {}

    tools = responses[2]["result"]["tools"]
    assert [t["name"] for t in tools] == ["list_files", "read_file", "search_code"]
    for tool in tools:
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["annotations"]["destructiveHint"] is False

    assert responses[3]["result"] == {"resources": []}
    assert responses[4]["result"] == {"resourceTemplates": []}
    assert responses[5]["result"] == {"prompts": []}
    assert responses[6]["result"] == {}


def test_list_files_depth_glob_and_skips_git(tmp_path: Path) -> None:
    repo = _create_fixture_repo(tmp_path)
    responses = _run_mcp_session(
        repo,
        [
            _tool_call(1, "list_files", {"max_depth": 2}),
            _tool_call(2, "list_files", {"max_depth": 3, "glob": "*.txt"}),
        ],
    )
    depth2_text = responses[0]["result"]["content"][0]["text"]
    assert responses[0]["result"]["isError"] is False
    assert ".git" not in depth2_text
    assert "README.md" in depth2_text
    assert "src/sample.py" in depth2_text
    assert "deep.txt" not in depth2_text

    glob_text = responses[1]["result"]["content"][0]["text"]
    assert responses[1]["result"]["isError"] is False
    assert "src/nested/deep.txt" in glob_text
    assert "sample.py" not in glob_text


def test_read_file_slicing_and_binary_rejection(tmp_path: Path) -> None:
    repo = _create_fixture_repo(tmp_path)
    responses = _run_mcp_session(
        repo,
        [
            _tool_call(1, "read_file", {"path": "README.md", "start_line": 2, "end_line": 3}),
            _tool_call(2, "read_file", {"path": "src/blob.bin"}),
        ],
    )
    ok_res = responses[0]["result"]
    assert ok_res["isError"] is False
    text = ok_res["content"][0]["text"]
    assert "lines 2-3 of 4" in text
    assert "2: Line 2" in text
    assert "3: Line 3" in text
    assert "1: Line 1" not in text

    bin_res = responses[1]["result"]
    assert bin_res["isError"] is True
    assert "Binary file" in bin_res["content"][0]["text"]


def test_search_code_modes(tmp_path: Path) -> None:
    repo = _create_fixture_repo(tmp_path)
    responses = _run_mcp_session(
        repo,
        [
            _tool_call(1, "search_code", {"query": "alphafunc", "case_sensitive": False}),
            _tool_call(2, "search_code", {"query": "alphafunc", "case_sensitive": True}),
            _tool_call(
                3,
                "search_code",
                {"query": r"return\s+\d+", "regex": True, "file_glob": "*.py"},
            ),
        ],
    )
    ci_text = responses[0]["result"]["content"][0]["text"]
    assert "src/sample.py:1:" in ci_text
    assert "src/nested/deep.txt:1:" in ci_text

    cs_text = responses[1]["result"]["content"][0]["text"]
    assert "Matches: 0" in cs_text

    rx_text = responses[2]["result"]["content"][0]["text"]
    assert "src/sample.py:5:     return 42" in rx_text


def test_security_rejects_traversal_and_absolute_paths(tmp_path: Path) -> None:
    repo = _create_fixture_repo(tmp_path)
    outside = tmp_path / "secret.txt"
    outside.write_text("TOP_SECRET", encoding="utf-8")

    responses = _run_mcp_session(
        repo,
        [
            _tool_call(1, "read_file", {"path": "../secret.txt"}),
            _tool_call(2, "read_file", {"path": r"C:\Windows\win.ini"}),
            _tool_call(3, "list_files", {"path": ".."}),
            _tool_call(4, "search_code", {"query": "TOP_SECRET", "path": str(outside)}),
        ],
    )
    for resp in responses:
        assert resp["result"]["isError"] is True
        assert "TOP_SECRET" not in resp["result"]["content"][0]["text"]
