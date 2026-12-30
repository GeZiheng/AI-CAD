"""Isolated subprocess sandbox executor for Code-as-Timeline CAD scripts & STEP inspection."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.sandbox.ast_audit import audit_script

_SAFE_ENV_KEYS = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "HOME",
    "USERPROFILE",
    "LOCALAPPDATA",
    "DISPLAY",
    "XAUTHORITY",
    "LANG",
    "LC_ALL",
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
)


class SandboxResult(BaseModel):
    status: str
    failure_stage: str | None = None
    failing_step: str | None = None
    failing_line: int | None = None
    error_type: str | None = None
    error_message: str | None = None
    traceback_excerpt: str = ""
    feature_error: dict[str, Any] | None = None
    audit_errors: list[str] = Field(default_factory=list)
    params_meta: dict[str, dict[str, Any]] = Field(default_factory=dict)
    resolved_params: dict[str, float | int] = Field(default_factory=dict)
    timeline_steps: list[dict[str, Any]] = Field(default_factory=list)
    inspect_report: dict[str, Any] | None = None
    spec_alignment: dict[str, Any] | None = None
    topology_summary: dict[str, Any] | None = None
    verify_passed: bool = False
    artifacts: dict[str, str] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    duration_ms: int = 0


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    if sys.platform == "win32":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
                check=False,
            )
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.communicate(timeout=3)
    except Exception:
        pass


def _is_native_crash(returncode: int) -> bool:
    if returncode < 0:
        return True
    return sys.platform == "win32" and returncode >= 0x80000000


class SandboxExecutor:
    """Executes audited CAD scripts and STEP inspections in isolated worker subprocesses."""

    def __init__(
        self,
        backend_dir: Path | None = None,
        default_timeout_sec: float = 15.0,
        step_schema: str = "AP214",
    ) -> None:
        self.backend_dir = (backend_dir or Path(__file__).resolve().parents[2]).resolve()
        self.default_timeout_sec = default_timeout_sec
        self.step_schema = step_schema

    def _build_child_env(self) -> dict[str, str]:
        env: dict[str, str] = {}
        for key in _SAFE_ENV_KEYS:
            val = os.environ.get(key)
            if val is not None:
                env[key] = val
        env["PYTHONPATH"] = str(self.backend_dir)
        env["PYTHONUTF8"] = "1"
        env["PYTHONNOUSERSITE"] = "1"
        return env

    def _spawn_runner(
        self,
        work_dir: Path,
        req_payload: dict[str, Any],
        timeout_sec: float | None,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        t0 = time.perf_counter()
        work_dir = Path(work_dir).resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
        req_path = work_dir / "request.json"
        resp_path = work_dir / "response.json"
        req_path.write_text(json.dumps(req_payload, ensure_ascii=False), encoding="utf-8")
        if resp_path.exists():
            resp_path.unlink()

        effective_timeout = timeout_sec if timeout_sec is not None else self.default_timeout_sec
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "cad_runtime.runner",
                "--request",
                str(req_path),
                "--response",
                str(resp_path),
            ],
            cwd=str(work_dir),
            env=self._build_child_env(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
        )

        try:
            stdout, stderr = proc.communicate(timeout=effective_timeout)
        except subprocess.TimeoutExpired:
            _terminate_process_tree(proc)
            return None, {
                "status": "timeout",
                "failure_stage": "sandbox",
                "error_type": "TimeoutError",
                "error_message": f"CAD execution exceeded timeout of {effective_timeout:.1f}s.",
                "traceback_excerpt": "",
                "duration_ms": int((time.perf_counter() - t0) * 1000),
            }

        if proc.returncode != 0 or not resp_path.exists():
            crash = _is_native_crash(proc.returncode)
            err_tail = (stderr or stdout or "").strip()[-2000:]
            return None, {
                "status": "crash_segfault" if crash else "runtime_error",
                "failure_stage": "sandbox",
                "error_type": "KernelCrashError" if crash else "SubprocessError",
                "error_message": (
                    f"Worker process crashed with exit code {proc.returncode}."
                    if crash
                    else f"Worker exited with code {proc.returncode} without writing response."
                ),
                "traceback_excerpt": err_tail,
                "duration_ms": int((time.perf_counter() - t0) * 1000),
            }

        return json.loads(resp_path.read_text(encoding="utf-8")), None

    def run_script(
        self,
        code: str,
        work_dir: Path,
        *,
        params_override: dict[str, Any] | None = None,
        disabled_steps: list[str] | None = None,
        design_spec: dict[str, Any] | None = None,
        step_schema: str | None = None,
        sketch_json_path: Path | None = None,
        timeout_sec: float | None = None,
        export_artifacts: bool = True,
        enforce_contract: bool = True,
    ) -> SandboxResult:
        t0 = time.perf_counter()
        audit = audit_script(code, enforce_contract=enforce_contract)
        if not audit.ok:
            all_errors = [*audit.security_errors, *audit.contract_errors]
            return SandboxResult(
                status="audit_failed",
                failure_stage="ast_audit",
                error_type="AuditError",
                error_message="; ".join(all_errors),
                audit_errors=all_errors,
                duration_ms=int((time.perf_counter() - t0) * 1000),
            )

        work_dir = Path(work_dir).resolve()
        work_dir.mkdir(parents=True, exist_ok=True)
        script_path = work_dir / "script.py"
        script_path.write_text(code, encoding="utf-8")

        raw, err = self._spawn_runner(
            work_dir,
            {
                "mode": "run_script",
                "script_path": str(script_path),
                "params_override": params_override or {},
                "disabled_steps": disabled_steps or [],
                "design_spec": design_spec,
                "output_dir": str(work_dir / "artifacts"),
                "step_schema": step_schema or self.step_schema,
                "sketch_json_path": str(Path(sketch_json_path).resolve())
                if sketch_json_path is not None
                else None,
                "export_artifacts": export_artifacts,
            },
            timeout_sec=timeout_sec,
        )
        if err is not None:
            return SandboxResult.model_validate(err)
        assert raw is not None
        return SandboxResult.model_validate(raw)

    def inspect_step(
        self,
        step_path: Path,
        work_dir: Path,
        *,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Inspect a STEP file inside an isolated worker subprocess."""
        raw, err = self._spawn_runner(
            work_dir,
            {
                "mode": "inspect_step",
                "step_path": str(Path(step_path).resolve()),
            },
            timeout_sec=timeout_sec,
        )
        if err is not None:
            return {
                "status": err["status"],
                "step_path": str(Path(step_path).resolve()),
                "error_type": err["error_type"],
                "error_message": err["error_message"],
                "inspect_report": None,
                "duration_ms": err["duration_ms"],
            }
        assert raw is not None
        return raw

    def render_views(
        self,
        step_path: Path,
        output_dir: Path,
        work_dir: Path,
        *,
        name: str | None = None,
        views: list[str] | None = None,
        mode: str = "shaded",
        section: dict[str, Any] | None = None,
        width: int = 640,
        height: int = 480,
        save_individual: bool = True,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Render multi-view/section/HLR snapshots of a STEP file inside an isolated worker."""
        resolved_step = Path(step_path).resolve()
        effective_timeout = (
            timeout_sec if timeout_sec is not None else max(self.default_timeout_sec, 30.0)
        )
        raw, err = self._spawn_runner(
            work_dir,
            {
                "mode": "render_views",
                "step_path": str(resolved_step),
                "output_dir": str(Path(output_dir).resolve()),
                "name": name or resolved_step.stem,
                "views": views,
                "render_mode": mode,
                "width": width,
                "height": height,
                "save_individual": save_individual,
                "section": section,
            },
            timeout_sec=effective_timeout,
        )
        if err is not None:
            return {
                "status": err["status"],
                "source_step": str(resolved_step),
                "error_type": err["error_type"],
                "error_message": err["error_message"],
                "requested_mode": mode,
                "actual_mode": None,
                "views": [],
                "contact_sheet": None,
                "hlr_contact_sheet": None,
                "individual_images": {},
                "bbox_size_mm": None,
                "warnings": [],
                "duration_ms": err["duration_ms"],
            }
        assert raw is not None
        return raw

    def check_dfm(
        self,
        step_path: Path,
        work_dir: Path,
        *,
        process: str = "general",
        options: dict[str, Any] | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        """Run exact B-Rep DFM manufacturability checks inside an isolated worker."""
        resolved_step = Path(step_path).resolve()
        effective_timeout = (
            timeout_sec if timeout_sec is not None else max(self.default_timeout_sec, 30.0)
        )
        raw, err = self._spawn_runner(
            work_dir,
            {
                "mode": "check_dfm",
                "step_path": str(resolved_step),
                "process": process,
                "options": options or {},
            },
            timeout_sec=effective_timeout,
        )
        if err is not None:
            return {
                "status": err["status"],
                "step_path": str(resolved_step),
                "error_type": err["error_type"],
                "error_message": err["error_message"],
                "dfm_report": None,
                "duration_ms": err["duration_ms"],
            }
        assert raw is not None
        return raw
