"""Job-object-safe 3D viewer launcher for the local `ai-cad` 3D preview page."""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.config import Settings
from app.storage.db import SessionRepository


@dataclass
class ViewerLaunchResult:
    """Structured outcome of targeting a model on the local ai-cad viewer and opening it."""

    status: str
    url: str | None = None
    session_id: str | None = None
    version_id: str | None = None
    server_pid: int | None = None
    host: str | None = None
    port: int | None = None
    opened: bool = False
    handoff_completed: bool = False
    handoff_ms: int | None = None
    browser_kept_alive: bool = False
    clients_notified: int = 0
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


def _display_host(host: str) -> str:
    return "127.0.0.1" if host in ("0.0.0.0", "") else host


def _build_viewer_url(
    host: str,
    port: int,
    session_id: str | None = None,
    version_id: str | None = None,
) -> str:
    base = f"http://{_display_host(host)}:{port}"
    params: dict[str, str] = {}
    if session_id:
        params["session"] = session_id
    if version_id:
        params["version"] = version_id
    if params:
        return f"{base}/?{urllib.parse.urlencode(params)}"
    return f"{base}/"


def _probe_viewer_health(
    host: str,
    port: int,
    *,
    timeout_sec: float = 1.5,
) -> tuple[str, dict[str, Any] | None, str | None]:
    """Check whether our `ai-cad-viewer` HTTP server is listening on `(host, port)`.

    Returns `(state, payload, error_message)` where `state` is one of:
    - `"ok"`: `ai-cad-viewer` responded with healthy JSON
    - `"not_running"`: nothing accepted the connection on `(host, port)`
    - `"port_conflict"`: another HTTP service responded on `(host, port)`
    """
    url = f"http://{_display_host(host)}:{port}/api/health"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError:
                return (
                    "port_conflict",
                    None,
                    f"Port {port} responded with non-JSON payload; not ai-cad-viewer.",
                )
            if (
                isinstance(parsed, dict)
                and parsed.get("status") == "ok"
                and parsed.get("service") == "ai-cad-viewer"
            ):
                return "ok", parsed, None
            return (
                "port_conflict",
                parsed if isinstance(parsed, dict) else None,
                f"Port {port} is occupied by another service (not ai-cad-viewer).",
            )
    except urllib.error.HTTPError as exc:
        return (
            "port_conflict",
            None,
            f"Port {port} returned HTTP {exc.code} on /api/health (not ai-cad-viewer).",
        )
    except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
        return "not_running", None, str(exc)


def _notify_viewer_server(
    host: str,
    port: int,
    session_id: str,
    version_id: str | None,
    *,
    timeout_sec: float = 2.0,
) -> tuple[int, str | None]:
    """Push active model coordinates to the running viewer server for SSE live-switching."""
    url = f"http://{_display_host(host)}:{port}/api/notify"
    payload = json.dumps({"session_id": session_id, "version_id": version_id}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return int(data.get("clients_notified", 0)), None
    except Exception as exc:
        return 0, f"notify_failed: {exc}"


def _spawn_viewer_server_detached(
    host: str,
    port: int,
    *,
    data_dir: Path,
    session_id: str | None = None,
    version_id: str | None = None,
) -> None:
    """Spawn `python -m app.cli viewer-server` detached for interactive terminals."""
    cmd = [
        sys.executable,
        "-m",
        "app.cli",
        "viewer-server",
        "--host",
        host,
        "--port",
        str(port),
    ]
    if session_id:
        cmd.extend(["--session", session_id])
    if version_id:
        cmd.extend(["--version", version_id])

    env = os.environ.copy()
    env["AI_CAD_DATA_DIR"] = str(data_dir)
    backend_root = Path(__file__).resolve().parents[1]

    popen_kwargs: dict[str, Any] = {
        "cwd": str(backend_root),
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        popen_kwargs["creationflags"] = creationflags
    else:
        popen_kwargs["start_new_session"] = True

    subprocess.Popen(cmd, **popen_kwargs)


def _resolve_target_model(
    settings: Settings,
    session_id: str | None,
    version_id: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Resolve `(session_id, version_id)` against the local SQLite model store.

    Returns `(resolved_session_id, resolved_version_id, error_message)`.
    """
    db_path = settings.data_dir / "ai_cad.db"
    if not db_path.is_file():
        if session_id or version_id:
            return (
                session_id,
                version_id,
                f"Model database not found at {db_path}; cannot resolve requested model.",
            )
        return None, None, None

    repo = SessionRepository(db_path)

    if session_id and version_id:
        ver = repo.get_version(session_id, version_id)
        if ver is None:
            return (
                session_id,
                version_id,
                f"Model version not found: {session_id}/{version_id}",
            )
        return session_id, version_id, None

    if session_id:
        sess = repo.get_session(session_id)
        if sess is None:
            return session_id, None, f"Model session not found: {session_id}"
        valid_versions = [v for v in sess.versions if v.status == "ok"]
        if valid_versions:
            picked = valid_versions[-1]
        elif sess.versions:
            picked = sess.versions[-1]
        else:
            picked = None
        return session_id, (picked.id if picked else None), None

    if version_id:
        for sess in repo.list_sessions(limit=50):
            for ver in sess.versions:
                if ver.id == version_id:
                    return sess.id, ver.id, None
        return None, version_id, f"Model version not found: {version_id}"

    for sess in repo.list_sessions(limit=20):
        valid_versions = [v for v in sess.versions if v.status == "ok"]
        if valid_versions:
            return sess.id, valid_versions[-1].id, None
    sessions = repo.list_sessions(limit=1)
    if sessions and sessions[0].versions:
        return sessions[0].id, sessions[0].versions[-1].id, None
    return None, None, None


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


def open_url_safely(
    url: str,
    *,
    handoff_timeout_sec: float = 5.0,
    keep_alive_if_new: bool = False,
    on_before_keep_alive: Callable[[int], None] | None = None,
) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
    """Open a local HTTP URL using the OS-appropriate job-object-safe launcher."""
    if os.name == "nt":
        return _open_url_windows(
            url,
            handoff_timeout_sec=handoff_timeout_sec,
            keep_alive_if_new=keep_alive_if_new,
            on_before_keep_alive=on_before_keep_alive,
        )
    return _open_url_posix(url)


def open_ai_cad_viewer(
    *,
    session_id: str | None = None,
    version_id: str | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    settings: Settings | None = None,
    no_open: bool = False,
    agent_mode: bool = False,
    start_server: bool | None = None,
    keep_alive_if_new: bool | None = None,
    wait_server_sec: float = 0.0,
    start_timeout_sec: float = 10.0,
    handoff_timeout_sec: float = 5.0,
    on_emit: Callable[[ViewerLaunchResult], None] | None = None,
    health_fn: Callable[[str, int], tuple[str, dict[str, Any] | None, str | None]] = (
        _probe_viewer_health
    ),
    notify_fn: Callable[[str, int, str, str | None], tuple[int, str | None]] = (
        _notify_viewer_server
    ),
    spawn_server_fn: Callable[..., None] = _spawn_viewer_server_detached,
    opener_fn: Callable[..., tuple[bool, bool, int | None, bool, str | None, list[str]]]
    | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    monotonic_fn: Callable[[], float] = time.monotonic,
) -> tuple[ViewerLaunchResult, bool]:
    """Probe/notify the local `ai-cad` 3D preview server and safely open the browser URL.

    Returns `(result, already_emitted)` where `already_emitted` is True when `on_emit`
    was already invoked prior to keeping a cold-launched browser process alive.
    """
    cfg = settings or Settings()
    resolved_sid, resolved_vid, resolve_err = _resolve_target_model(cfg, session_id, version_id)
    if resolve_err is not None:
        return (
            ViewerLaunchResult(
                status="model_not_found",
                session_id=session_id,
                version_id=version_id,
                host=host,
                port=port,
                error=resolve_err,
            ),
            False,
        )

    effective_start_server = (not agent_mode) if start_server is None else start_server
    effective_keep_alive = agent_mode if keep_alive_if_new is None else keep_alive_if_new

    state, health_payload, probe_err = health_fn(host, port)

    if state == "not_running" and wait_server_sec > 0:
        deadline = monotonic_fn() + wait_server_sec
        while state == "not_running" and monotonic_fn() < deadline:
            sleep_fn(0.25)
            state, health_payload, probe_err = health_fn(host, port)

    if state == "not_running":
        if effective_start_server:
            try:
                spawn_server_fn(
                    host,
                    port,
                    data_dir=cfg.data_dir.resolve(),
                    session_id=resolved_sid,
                    version_id=resolved_vid,
                )
            except OSError as exc:
                return (
                    ViewerLaunchResult(
                        status="viewer_error",
                        session_id=resolved_sid,
                        version_id=resolved_vid,
                        host=host,
                        port=port,
                        error=f"Failed starting local viewer-server: {exc}",
                    ),
                    False,
                )
            deadline = monotonic_fn() + start_timeout_sec
            while state == "not_running" and monotonic_fn() < deadline:
                sleep_fn(0.25)
                state, health_payload, probe_err = health_fn(host, port)
        else:
            target_flags = ""
            if resolved_sid:
                target_flags += f" --session {resolved_sid}"
            if resolved_vid:
                target_flags += f" --version {resolved_vid}"
            return (
                ViewerLaunchResult(
                    status="server_not_running",
                    session_id=resolved_sid,
                    version_id=resolved_vid,
                    host=host,
                    port=port,
                    error=f"Local ai-cad viewer-server is not running on {host}:{port}.",
                    hint=(
                        f"Start `uv run python -m app.cli viewer-server --host {host} "
                        f"--port {port}` as a background daemon (IsDaemon=true), then re-run "
                        f"`uv run python -m app.cli open-viewer{target_flags} "
                        f"--host {host} --port {port} --agent-mode --wait-server 10`."
                    ),
                ),
                False,
            )

    if state == "port_conflict":
        return (
            ViewerLaunchResult(
                status="port_conflict",
                session_id=resolved_sid,
                version_id=resolved_vid,
                host=host,
                port=port,
                error=probe_err or f"Port {port} is occupied by another service.",
                hint="Pass `--port <free_port>` to both `viewer-server` and `open-viewer`.",
            ),
            False,
        )

    if state != "ok":
        return (
            ViewerLaunchResult(
                status="viewer_error",
                session_id=resolved_sid,
                version_id=resolved_vid,
                host=host,
                port=port,
                error=probe_err or f"Local ai-cad viewer-server failed to become ready on {port}.",
            ),
            False,
        )

    warnings: list[str] = []
    server_pid = (health_payload or {}).get("pid")
    server_data_dir = (health_payload or {}).get("data_dir")
    if server_data_dir:
        try:
            if Path(server_data_dir).resolve() != cfg.data_dir.resolve():
                warnings.append(
                    "viewer_server_data_dir_mismatch: "
                    f"server={server_data_dir} local={cfg.data_dir.resolve()}"
                )
        except OSError:
            pass

    clients_notified = 0
    if resolved_sid:
        clients_notified, notify_warn = notify_fn(host, port, resolved_sid, resolved_vid)
        if notify_warn:
            warnings.append(notify_warn)

    url = _build_viewer_url(host, port, resolved_sid, resolved_vid)

    if no_open:
        return (
            ViewerLaunchResult(
                status="ok",
                url=url,
                session_id=resolved_sid,
                version_id=resolved_vid,
                server_pid=server_pid,
                host=host,
                port=port,
                opened=False,
                clients_notified=clients_notified,
                warnings=warnings,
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
            url=url,
            session_id=resolved_sid,
            version_id=resolved_vid,
            server_pid=server_pid,
            host=host,
            port=port,
            opened=True,
            handoff_completed=False,
            handoff_ms=elapsed_ms,
            browser_kept_alive=True,
            clients_notified=clients_notified,
            warnings=list(warnings),
        )
        on_emit(pre_result)
        already_emitted = True

    active_opener = opener_fn or (_open_url_windows if os.name == "nt" else _open_url_posix)
    opened, handoff_completed, handoff_ms, kept_alive, err_msg, opener_warnings = active_opener(
        url,
        handoff_timeout_sec=handoff_timeout_sec,
        keep_alive_if_new=effective_keep_alive,
        on_before_keep_alive=_on_before_keep_alive,
    )
    warnings.extend(opener_warnings)

    result = ViewerLaunchResult(
        status="ok" if opened else "open_failed",
        url=url,
        session_id=resolved_sid,
        version_id=resolved_vid,
        server_pid=server_pid,
        host=host,
        port=port,
        opened=opened,
        handoff_completed=handoff_completed,
        handoff_ms=handoff_ms,
        browser_kept_alive=kept_alive,
        clients_notified=clients_notified,
        error=err_msg if not opened else None,
        warnings=warnings,
    )
    return result, already_emitted
