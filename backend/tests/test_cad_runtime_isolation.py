"""Verify cad_runtime stays pure geometry without depending on FastAPI, DB, or LLM SDKs."""

from __future__ import annotations

import ast
from pathlib import Path

FORBIDDEN_ROOTS = frozenset(
    {"fastapi", "uvicorn", "starlette", "sqlalchemy", "google", "httpx", "pydantic", "app"}
)


def test_cad_runtime_has_zero_app_or_web_dependencies() -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    targets = list((backend_dir / "cad_runtime").glob("*.py")) + [backend_dir / "cad_helpers.py"]
    assert targets

    violations: list[str] = []
    for file_path in targets:
        tree = ast.parse(file_path.read_text(encoding="utf-8"), filename=str(file_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    if root in FORBIDDEN_ROOTS:
                        violations.append(f"{file_path.name}:{node.lineno}: import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                root = mod.split(".")[0]
                if root in FORBIDDEN_ROOTS:
                    violations.append(f"{file_path.name}:{node.lineno}: from {mod} import ...")

    assert not violations, f"cad_runtime boundary violations: {violations}"
