"""Unit tests for the job-object-safe local ai-cad 3D viewer launcher and `open-viewer` CLI."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from app import cli
from app.config import Settings
from app.storage.db import SessionRepository
from app.viewer_launcher import (
    ViewerLaunchResult,
    exit_code_for_result,
    open_ai_cad_viewer,
)


def _seed_store(tmp_path: Path) -> tuple[Settings, str, str]:
    settings = Settings(data_dir=tmp_path / "data")
    repo = SessionRepository(settings.data_dir / "ai_cad.db")
    sess = repo.create_session(title="bracket", session_id="sess_abc")
    repo.save_version(
        version_id="ver_001",
        session_id=sess.id,
        parent_version_id=None,
        name="bracket",
        operation="build",
        status="ok",
        error_message=None,
        script_path="",
        design_spec={},
        params_meta={},
        resolved_params={},
        timeline_steps=[],
        inspect_report={},
        spec_alignment={},
        artifacts={},
        warnings=[],
    )
    return settings, "sess_abc", "ver_001"


def test_model_not_found(tmp_path: Path) -> None:
    settings, _, _ = _seed_store(tmp_path)
    result, already_emitted = open_ai_cad_viewer(
        session_id="missing_sess",
        version_id="missing_ver",
        settings=settings,
    )
    assert already_emitted is False
    assert result.status == "model_not_found"
    assert exit_code_for_result(result) == 1


def test_open_viewer_success_resolves_latest_and_notifies(tmp_path: Path) -> None:
    settings, sid, vid = _seed_store(tmp_path)
    notified: list[tuple[str, int, str, str | None]] = []

    def fake_health(host: str, port: int) -> tuple[str, dict[str, Any] | None, str | None]:
        return (
            "ok",
            {
                "status": "ok",
                "service": "ai-cad-viewer",
                "pid": 43210,
                "port": port,
                "data_dir": str(settings.data_dir.resolve()),
            },
            None,
        )

    def fake_notify(
        host: str, port: int, session_id: str, version_id: str | None
    ) -> tuple[int, str | None]:
        notified.append((host, port, session_id, version_id))
        return 2, None

    def fake_opener(
        url: str, **_kwargs: Any
    ) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
        assert url == f"http://127.0.0.1:8765/?session={sid}&version={vid}"
        return True, True, 320, False, None, []

    result, already_emitted = open_ai_cad_viewer(
        settings=settings,
        health_fn=fake_health,
        notify_fn=fake_notify,
        opener_fn=fake_opener,
    )
    assert already_emitted is False
    assert result.status == "ok"
    assert result.session_id == sid
    assert result.version_id == vid
    assert result.opened is True
    assert result.handoff_completed is True
    assert result.handoff_ms == 320
    assert result.port == 8765
    assert result.server_pid == 43210
    assert result.clients_notified == 2
    assert result.url == f"http://127.0.0.1:8765/?session={sid}&version={vid}"
    assert notified == [("127.0.0.1", 8765, sid, vid)]
    assert exit_code_for_result(result) == 0


def test_server_not_running_in_agent_mode_does_not_spawn_detached(tmp_path: Path) -> None:
    settings, sid, vid = _seed_store(tmp_path)
    spawned = False

    def fake_spawn(*_args: Any, **_kwargs: Any) -> None:
        nonlocal spawned
        spawned = True

    result, already_emitted = open_ai_cad_viewer(
        session_id=sid,
        version_id=vid,
        settings=settings,
        agent_mode=True,
        health_fn=lambda _h, _p: ("not_running", None, "connection refused"),
        spawn_server_fn=fake_spawn,
    )
    assert already_emitted is False
    assert spawned is False
    assert result.status == "server_not_running"
    assert exit_code_for_result(result) == 2
    assert result.hint is not None
    assert "viewer-server" in result.hint
    assert "IsDaemon=true" in result.hint


def test_server_not_running_interactive_auto_starts_server(tmp_path: Path) -> None:
    settings, sid, vid = _seed_store(tmp_path)
    spawn_calls: list[tuple[str, int]] = []
    probes = 0
    clock = [0.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(dt: float) -> None:
        clock[0] += dt

    def fake_health(host: str, port: int) -> tuple[str, dict[str, Any] | None, str | None]:
        nonlocal probes
        probes += 1
        if probes < 3:
            return "not_running", None, "connection refused"
        return (
            "ok",
            {"status": "ok", "service": "ai-cad-viewer", "pid": 999, "port": port},
            None,
        )

    def fake_spawn(host: str, port: int, **_kwargs: Any) -> None:
        spawn_calls.append((host, port))

    result, already_emitted = open_ai_cad_viewer(
        session_id=sid,
        version_id=vid,
        settings=settings,
        agent_mode=False,
        health_fn=fake_health,
        notify_fn=lambda *_args: (0, None),
        spawn_server_fn=fake_spawn,
        opener_fn=lambda _url, **_kw: (True, True, 180, False, None, []),
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
    )
    assert already_emitted is False
    assert spawn_calls == [("127.0.0.1", 8765)]
    assert probes == 3
    assert result.status == "ok"
    assert result.opened is True
    assert result.server_pid == 999


def test_wait_server_polls_until_ready(tmp_path: Path) -> None:
    settings, sid, vid = _seed_store(tmp_path)
    calls = 0
    clock = [0.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(dt: float) -> None:
        clock[0] += dt

    def fake_health(_host: str, port: int) -> tuple[str, dict[str, Any] | None, str | None]:
        nonlocal calls
        calls += 1
        if calls < 3:
            return "not_running", None, "connection refused"
        return (
            "ok",
            {"status": "ok", "service": "ai-cad-viewer", "pid": 555, "port": port},
            None,
        )

    result, _ = open_ai_cad_viewer(
        session_id=sid,
        version_id=vid,
        settings=settings,
        agent_mode=True,
        wait_server_sec=5.0,
        health_fn=fake_health,
        notify_fn=lambda *_args: (1, None),
        opener_fn=lambda _url, **_kw: (True, True, 160, False, None, []),
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
    )
    assert calls == 3
    assert result.status == "ok"
    assert result.opened is True
    assert result.clients_notified == 1


def test_port_conflict_returns_clear_error(tmp_path: Path) -> None:
    settings, sid, vid = _seed_store(tmp_path)
    result, already_emitted = open_ai_cad_viewer(
        session_id=sid,
        version_id=vid,
        settings=settings,
        health_fn=lambda _h, _p: ("port_conflict", None, "Port 8765 occupied"),
    )
    assert already_emitted is False
    assert result.status == "port_conflict"
    assert exit_code_for_result(result) == 1
    assert result.hint is not None and "--port" in result.hint


def test_cold_launch_keep_alive_emits_before_blocking(tmp_path: Path) -> None:
    settings, sid, vid = _seed_store(tmp_path)
    emitted: list[ViewerLaunchResult] = []

    def fake_opener(
        _url: str,
        *,
        keep_alive_if_new: bool = False,
        on_before_keep_alive: Any = None,
        **_kwargs: Any,
    ) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
        assert keep_alive_if_new is True
        assert on_before_keep_alive is not None
        on_before_keep_alive(5000)
        return True, False, 5000, True, None, []

    result, already_emitted = open_ai_cad_viewer(
        session_id=sid,
        version_id=vid,
        settings=settings,
        agent_mode=True,
        on_emit=emitted.append,
        health_fn=lambda _h, p: (
            "ok",
            {"status": "ok", "service": "ai-cad-viewer", "pid": 100, "port": p},
            None,
        ),
        notify_fn=lambda *_args: (0, None),
        opener_fn=fake_opener,
    )
    assert already_emitted is True
    assert len(emitted) == 1
    assert emitted[0].status == "ok"
    assert emitted[0].browser_kept_alive is True
    assert emitted[0].handoff_completed is False
    assert result.browser_kept_alive is True


def test_no_open_skips_browser_launch(tmp_path: Path) -> None:
    settings, sid, vid = _seed_store(tmp_path)
    opener_called = False

    def fake_opener(
        *_args: Any, **_kwargs: Any
    ) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
        nonlocal opener_called
        opener_called = True
        return True, True, 100, False, None, []

    result, already_emitted = open_ai_cad_viewer(
        session_id=sid,
        version_id=vid,
        settings=settings,
        no_open=True,
        health_fn=lambda _h, p: (
            "ok",
            {"status": "ok", "service": "ai-cad-viewer", "pid": 101, "port": p},
            None,
        ),
        notify_fn=lambda *_args: (1, None),
        opener_fn=fake_opener,
    )
    assert opener_called is False
    assert already_emitted is False
    assert result.status == "ok"
    assert result.opened is False
    assert result.clients_notified == 1
    assert result.url == f"http://127.0.0.1:8765/?session={sid}&version={vid}"


def test_cli_open_viewer_wiring(monkeypatch: Any, capsys: Any) -> None:
    cases = [
        (
            ViewerLaunchResult(
                status="ok",
                session_id="s1",
                version_id="v1",
                url="http://127.0.0.1:8765/?session=s1&version=v1",
                opened=True,
            ),
            0,
        ),
        (
            ViewerLaunchResult(
                status="server_not_running",
                session_id="s1",
                version_id="v1",
                error="not running",
            ),
            2,
        ),
        (
            ViewerLaunchResult(
                status="port_conflict",
                session_id="s1",
                version_id="v1",
                error="port busy",
            ),
            1,
        ),
    ]

    for fake_result, expected_code in cases:

        def _fake_open(
            *, _res: ViewerLaunchResult = fake_result, **kwargs: Any
        ) -> tuple[ViewerLaunchResult, bool]:
            assert kwargs["session_id"] == "s1"
            assert kwargs["version_id"] == "v1"
            assert kwargs["agent_mode"] is True
            return _res, False

        monkeypatch.setattr(cli, "open_ai_cad_viewer", _fake_open)
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "app.cli",
                "open-viewer",
                "--session",
                "s1",
                "--version",
                "v1",
                "--agent-mode",
            ],
        )

        code = cli.main()
        captured = capsys.readouterr()
        parsed = json.loads(captured.out)
        assert code == expected_code
        assert parsed["status"] == fake_result.status
