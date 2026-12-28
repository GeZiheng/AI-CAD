"""Tests for sandbox timeout enforcement, secret env stripping, and open-shell checks."""

from __future__ import annotations

from pathlib import Path

import build123d as bd

from app.sandbox.executor import SandboxExecutor
from cad_runtime.inspect_dfm import inspect_shape


def test_sandbox_timeout_kills_infinite_loop(tmp_path: Path) -> None:
    infinite_script = """
import build123d as bd

PARAMS = {"size": 10.0}

def step_01_loop(params):
    while True:
        pass

def build_part(params):
    return step_01_loop(params)

def verify(body, params):
    assert len(body.solids()) == 1
"""
    sandbox = SandboxExecutor(default_timeout_sec=1.0)
    res = sandbox.run_script(infinite_script, tmp_path / "timeout_case")
    assert res.status == "timeout"
    assert res.failure_stage == "sandbox"
    assert res.error_type == "TimeoutError"


def test_sandbox_strips_secrets_from_child_env(monkeypatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "secret-gemini-value")
    monkeypatch.setenv("OPENAI_API_KEY", "secret-openai-value")
    monkeypatch.setenv("MY_CUSTOM_TOKEN", "secret-custom")

    sandbox = SandboxExecutor()
    child_env = sandbox._build_child_env()
    assert "GEMINI_API_KEY" not in child_env
    assert "OPENAI_API_KEY" not in child_env
    assert "MY_CUSTOM_TOKEN" not in child_env
    assert "PYTHONPATH" in child_env
    assert child_env["PYTHONUTF8"] == "1"


def test_inspect_shape_flags_open_shell_as_not_watertight() -> None:
    box = bd.Box(10.0, 10.0, 10.0)
    open_shell = bd.Shell(list(box.faces())[:5])
    rep = inspect_shape(open_shell)
    assert rep["solid_count"] == 0
    assert rep["is_watertight"] is False
    assert "no_solids" in rep["issues"]
    assert "not_watertight" in rep["issues"]
