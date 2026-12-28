"""Job-object-safe 3D viewer launcher for `cad viewer` on Windows and POSIX."""

from __future__ import annotations

import ctypes
import json
import os
import shutil
import subprocess
import time
import webbrowser
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ViewerLaunchResult:
    """Structured outcome of registering a STEP model and opening it in a browser."""

    status: str
    step_path: str
    url: str | None = None
    server_pid: int | None = None
    port: int | None = None
    opened: bool = False
    handoff_completed: bool = False
    handoff_ms: int | None = None
    browser_kept_alive: bool = False
    error: str | None = None
    hint: str | None = None
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize launch result into a JSON-ready dictionary."""
        return asdict(self)


def exit_code_for_result(result: ViewerLaunchResult) -> int:
    """Map a ViewerLaunchResult status to a deterministic CLI exit code."""
    if result.status == "ok":
        return 0
    if result.status == "server_not_running":
        return 2
    return 1


def _parse_json_output(text: str) -> dict[str, Any] | None:
    """Parse JSON object from command output, tolerating prefix log lines."""
    stripped = (text or "").strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    for line in reversed(stripped.splitlines()):
        candidate = line.strip()
        if not candidate.startswith("{"):
            continue
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue
    return None


def _run_cad_viewer_json(
    cad_exe: str,
    step_path: Path,
    *,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    timeout_sec: float = 30.0,
) -> tuple[int, dict[str, Any] | None, str, str]:
    """Invoke `cad viewer --json <step_path>` and return `(rc, parsed_json, stdout, stderr)`."""
    proc = run_fn(
        [cad_exe, "viewer", "--json", str(step_path)],
        capture_output=True,
        text=True,
        timeout=timeout_sec,
    )
    stdout = proc.stdout or ""
    stderr = proc.stderr or ""
    parsed = _parse_json_output(stdout) or _parse_json_output(stderr)
    return int(proc.returncode), parsed, stdout, stderr


def _is_server_not_running(
    returncode: int,
    parsed: dict[str, Any] | None,
    stdout: str,
    stderr: str,
) -> bool:
    """Return True when `cad viewer --json` indicates no `cad server` is running."""
    if returncode == 0:
        return False
    if (parsed or {}).get("reason") == "not_running":
        return True
    combined = f"{stdout}\n{stderr}".lower()
    return "not running" in combined


def _extract_viewer_url(parsed: dict[str, Any] | None) -> str | None:
    """Extract the target viewer HTTP(S) URL from `cad viewer --json` output."""
    if not isinstance(parsed, dict):
        return None
    documents = parsed.get("documents")
    if isinstance(documents, list) and documents:
        first = documents[0]
        if isinstance(first, dict):
            doc_url = first.get("url")
            if isinstance(doc_url, str) and doc_url.startswith(("http://", "https://")):
                return doc_url
    top_url = parsed.get("url")
    if isinstance(top_url, str) and top_url.startswith(("http://", "https://")):
        return top_url
    return None


def _open_url_windows(
    url: str,
    *,
    handoff_timeout_sec: float = 5.0,
    keep_alive_if_new: bool = False,
    on_before_keep_alive: Callable[[int], None] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.perf_counter,
) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
    """Open an HTTP URL via ShellExecuteExW and wait for browser IPC handoff.

    Waiting on `sei.hProcess` ensures a newly spawned browser stub (such as Chrome's
    `--single-argument` launcher) finishes handing off the URL to an existing browser
    instance before this process exits and triggers Windows `KILL_ON_JOB_CLOSE`.
    """
    from ctypes import wintypes as wt

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.DWORD),
            ("fMask", wt.ULONG),
            ("hwnd", wt.HWND),
            ("lpVerb", wt.LPCWSTR),
            ("lpFile", wt.LPCWSTR),
            ("lpParameters", wt.LPCWSTR),
            ("lpDirectory", wt.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wt.HINSTANCE),
            ("lpIDList", wt.LPCVOID),
            ("lpClass", wt.LPCWSTR),
            ("hkeyClass", wt.HKEY),
            ("dwHotKey", wt.DWORD),
            ("hIconOrMonitor", wt.HANDLE),
            ("hProcess", wt.HANDLE),
        ]

    see_mask_nocloseprocess = 0x00000040
    see_mask_flag_no_ui = 0x00000400
    sw_shownormal = 1
    wait_object_0 = 0x00000000
    wait_timeout = 0x00000102
    infinite = 0xFFFFFFFF
    asfw_any = 0xFFFFFFFF

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wt.BOOL

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.AllowSetForegroundWindow.argtypes = [wt.DWORD]
    user32.AllowSetForegroundWindow.restype = wt.BOOL

    try:
        user32.AllowSetForegroundWindow(asfw_any)
    except Exception:
        pass

    sei = SHELLEXECUTEINFOW(
        cbSize=ctypes.sizeof(SHELLEXECUTEINFOW),
        fMask=see_mask_nocloseprocess | see_mask_flag_no_ui,
        lpVerb="open",
        lpFile=url,
        nShow=sw_shownormal,
    )
    ok = shell32.ShellExecuteExW(ctypes.byref(sei))
    if not ok:
        err = ctypes.get_last_error()
        return False, False, None, False, f"ShellExecuteExW failed (winerror={err})", []

    if sei.hProcess:
        try:
            t0 = monotonic_fn()
            wait_ms = max(0, int(handoff_timeout_sec * 1000))
            wait_res = kernel32.WaitForSingleObject(sei.hProcess, wait_ms)
            elapsed_ms = max(0, int((monotonic_fn() - t0) * 1000))

            if wait_res == wait_object_0:
                return True, True, elapsed_ms, False, None, []

            if wait_res == wait_timeout:
                if keep_alive_if_new:
                    if on_before_keep_alive is not None:
                        on_before_keep_alive(elapsed_ms)
                    try:
                        kernel32.WaitForSingleObject(sei.hProcess, infinite)
                    except KeyboardInterrupt:
                        pass
                    return True, False, elapsed_ms, True, None, []
                return (
                    True,
                    False,
                    elapsed_ms,
                    False,
                    None,
                    ["browser_stayed_alive_past_handoff_timeout"],
                )

            return (
                True,
                False,
                elapsed_ms,
                False,
                None,
                [f"WaitForSingleObject_returned_{wait_res}"],
            )
        finally:
            kernel32.CloseHandle(sei.hProcess)

    grace = min(max(handoff_timeout_sec, 0.0), 1.5)
    sleep_fn(grace)
    return True, True, int(grace * 1000), False, None, []


def _open_url_posix(
    url: str,
    *,
    sleep_fn: Callable[[float], None] = time.sleep,
    **_kwargs: Any,
) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
    """Open an HTTP URL using Python's webbrowser on non-Windows platforms."""
    ok = bool(webbrowser.open(url))
    if ok:
        sleep_fn(0.5)
        return True, True, 500, False, None, []
    return False, False, None, False, "webbrowser.open returned False", []


def open_cad_viewer(
    step_path: Path,
    *,
    no_open: bool = False,
    agent_mode: bool = False,
    start_server: bool | None = None,
    keep_alive_if_new: bool | None = None,
    wait_server_sec: float = 0.0,
    handoff_timeout_sec: float = 5.0,
    on_emit: Callable[[ViewerLaunchResult], None] | None = None,
    which_fn: Callable[[str], str | None] = shutil.which,
    run_fn: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    opener_fn: Callable[..., tuple[bool, bool, int | None, bool, str | None, list[str]]]
    | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> tuple[ViewerLaunchResult, bool]:
    """Register a STEP file with `cad viewer --json` and safely open the browser URL.

    Returns `(result, already_emitted)` where `already_emitted` is True when `on_emit`
    was already invoked prior to keeping a cold-launched browser process alive.
    """
    resolved_step = Path(step_path).resolve()
    if not resolved_step.is_file():
        return (
            ViewerLaunchResult(
                status="file_not_found",
                step_path=str(resolved_step),
                error=f"STEP file not found: {resolved_step}",
            ),
            False,
        )

    effective_start_server = (not agent_mode) if start_server is None else start_server
    effective_keep_alive = agent_mode if keep_alive_if_new is None else keep_alive_if_new

    cad_exe = which_fn("cad")
    if not cad_exe:
        return (
            ViewerLaunchResult(
                status="cad_not_installed",
                step_path=str(resolved_step),
                error="`cad` CLI executable was not found on PATH.",
                hint="Install the `cad` CLI tool or inspect the exported STEP/GLB files directly.",
            ),
            False,
        )

    try:
        rc, parsed, stdout, stderr = _run_cad_viewer_json(cad_exe, resolved_step, run_fn=run_fn)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return (
            ViewerLaunchResult(
                status="viewer_error",
                step_path=str(resolved_step),
                error=f"Failed running `cad viewer --json`: {exc}",
            ),
            False,
        )

    if _is_server_not_running(rc, parsed, stdout, stderr):
        if wait_server_sec > 0:
            deadline = monotonic_fn() + wait_server_sec
            while (
                _is_server_not_running(rc, parsed, stdout, stderr) and monotonic_fn() < deadline
            ):
                sleep_fn(0.5)
                try:
                    rc, parsed, stdout, stderr = _run_cad_viewer_json(
                        cad_exe, resolved_step, run_fn=run_fn
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    return (
                        ViewerLaunchResult(
                            status="viewer_error",
                            step_path=str(resolved_step),
                            error=f"Failed polling `cad viewer --json`: {exc}",
                        ),
                        False,
                    )

        if _is_server_not_running(rc, parsed, stdout, stderr):
            if effective_start_server:
                try:
                    run_fn(
                        [cad_exe, "server", "start"],
                        capture_output=True,
                        text=True,
                        timeout=30.0,
                    )
                    rc, parsed, stdout, stderr = _run_cad_viewer_json(
                        cad_exe, resolved_step, run_fn=run_fn
                    )
                except (OSError, subprocess.TimeoutExpired) as exc:
                    return (
                        ViewerLaunchResult(
                            status="viewer_error",
                            step_path=str(resolved_step),
                            error=f"Failed starting `cad server`: {exc}",
                        ),
                        False,
                    )
            else:
                return (
                    ViewerLaunchResult(
                        status="server_not_running",
                        step_path=str(resolved_step),
                        error="cad server is not running.",
                        hint=(
                            "Start `cad server start --foreground` as a background daemon "
                            "(IsDaemon=true), then re-run "
                            "`open-viewer --agent-mode --wait-server 12`."
                        ),
                    ),
                    False,
                )

    url = _extract_viewer_url(parsed)
    if rc != 0 or url is None:
        detail = (
            (parsed or {}).get("failed")
            or (parsed or {}).get("error")
            or stderr.strip()
            or stdout.strip()
            or f"`cad viewer --json` exited with status {rc}"
        )
        return (
            ViewerLaunchResult(
                status="viewer_error",
                step_path=str(resolved_step),
                error=str(detail),
            ),
            False,
        )

    port = parsed.get("port") if isinstance(parsed, dict) else None
    server_pid = parsed.get("pid") if isinstance(parsed, dict) else None

    if no_open:
        return (
            ViewerLaunchResult(
                status="ok",
                step_path=str(resolved_step),
                url=url,
                server_pid=server_pid,
                port=port,
                opened=False,
            ),
            False,
        )

    already_emitted = False

    def _on_before_keep_alive(elapsed_ms: int) -> None:
        nonlocal already_emitted
        if on_emit is None:
            return
        pre_result = ViewerLaunchResult(
            status="ok",
            step_path=str(resolved_step),
            url=url,
            server_pid=server_pid,
            port=port,
            opened=True,
            handoff_completed=False,
            handoff_ms=elapsed_ms,
            browser_kept_alive=True,
        )
        on_emit(pre_result)
        already_emitted = True

    active_opener = opener_fn or (_open_url_windows if os.name == "nt" else _open_url_posix)
    opened, handoff_completed, handoff_ms, kept_alive, err_msg, warnings = active_opener(
        url,
        handoff_timeout_sec=handoff_timeout_sec,
        keep_alive_if_new=effective_keep_alive,
        on_before_keep_alive=_on_before_keep_alive,
    )

    result = ViewerLaunchResult(
        status="ok" if opened else "open_failed",
        step_path=str(resolved_step),
        url=url,
        server_pid=server_pid,
        port=port,
        opened=opened,
        handoff_completed=handoff_completed,
        handoff_ms=handoff_ms,
        browser_kept_alive=kept_alive,
        error=err_msg if not opened else None,
        warnings=warnings,
    )
    return result, already_emitted
