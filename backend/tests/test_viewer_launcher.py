"""Unit tests for the job-object-safe 3D viewer launcher and `open-viewer` CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

from app import cli
from app.viewer_launcher import ViewerLaunchResult, exit_code_for_result, open_cad_viewer


def _cp(
    args: list[str],
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=args, returncode=returncode, stdout=stdout, stderr=stderr
    )


def test_file_not_found(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.step"
    result, already_emitted = open_cad_viewer(missing)
    assert already_emitted is False
    assert result.status == "file_not_found"
    assert exit_code_for_result(result) == 1


def test_cad_not_installed(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")

    result, already_emitted = open_cad_viewer(step, which_fn=lambda _: None)
    assert already_emitted is False
    assert result.status == "cad_not_installed"
    assert exit_code_for_result(result) == 1


def test_open_viewer_success_with_stub_handoff(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    payload = {
        "ok": True,
        "port": 3245,
        "pid": 12345,
        "url": "http://127.0.0.1:3245",
        "documents": [
            {
                "id": "doc-1",
                "url": "http://127.0.0.1:3245/doc-1?token=abc.123",
            }
        ],
    }

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _cp(cmd, returncode=0, stdout=json.dumps(payload))

    def fake_opener(
        url: str, **_kwargs: Any
    ) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
        assert url == "http://127.0.0.1:3245/doc-1?token=abc.123"
        return True, True, 350, False, None, []

    result, already_emitted = open_cad_viewer(
        step,
        which_fn=lambda _: "cad.exe",
        run_fn=fake_run,
        opener_fn=fake_opener,
    )
    assert already_emitted is False
    assert result.status == "ok"
    assert result.opened is True
    assert result.handoff_completed is True
    assert result.handoff_ms == 350
    assert result.port == 3245
    assert result.server_pid == 12345
    assert result.url == "http://127.0.0.1:3245/doc-1?token=abc.123"
    assert exit_code_for_result(result) == 0


def test_server_not_running_in_agent_mode_does_not_spawn_detached(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return _cp(
            cmd,
            returncode=1,
            stdout=json.dumps({"failed": "the cad server is not running", "reason": "not_running"}),
        )

    result, already_emitted = open_cad_viewer(
        step,
        agent_mode=True,
        which_fn=lambda _: "cad.exe",
        run_fn=fake_run,
    )
    assert already_emitted is False
    assert len(calls) == 1
    assert calls[0][1:3] == ["viewer", "--json"]
    assert result.status == "server_not_running"
    assert exit_code_for_result(result) == 2
    assert result.hint is not None and "--foreground" in result.hint


def test_server_not_running_interactive_auto_starts_server(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if len(calls) == 1:
            return _cp(
                cmd,
                returncode=1,
                stderr="cad viewer: the cad server is not running: run `cad server start`",
            )
        if len(calls) == 2:
            assert cmd[1:3] == ["server", "start"]
            return _cp(cmd, returncode=0, stdout="started the cad server")
        return _cp(
            cmd,
            returncode=0,
            stdout=json.dumps(
                {"ok": True, "url": "http://127.0.0.1:3245/abc?token=t", "port": 3245, "pid": 99}
            ),
        )

    result, already_emitted = open_cad_viewer(
        step,
        agent_mode=False,
        which_fn=lambda _: "cad.exe",
        run_fn=fake_run,
        opener_fn=lambda _url, **_kw: (True, True, 200, False, None, []),
    )
    assert already_emitted is False
    assert [c[1] for c in calls] == ["viewer", "server", "viewer"]
    assert result.status == "ok"
    assert result.opened is True


def test_wait_server_polls_until_ready(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    calls = 0
    clock = [0.0]

    def fake_monotonic() -> float:
        return clock[0]

    def fake_sleep(dt: float) -> None:
        clock[0] += dt

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal calls
        calls += 1
        if calls < 3:
            return _cp(
                cmd,
                returncode=1,
                stdout=json.dumps({"reason": "not_running", "failed": "not running"}),
            )
        return _cp(
            cmd,
            returncode=0,
            stdout=json.dumps({"ok": True, "url": "http://127.0.0.1:3245/id?token=z"}),
        )

    result, _ = open_cad_viewer(
        step,
        agent_mode=True,
        wait_server_sec=5.0,
        which_fn=lambda _: "cad.exe",
        run_fn=fake_run,
        opener_fn=lambda _url, **_kw: (True, True, 180, False, None, []),
        sleep_fn=fake_sleep,
        monotonic_fn=fake_monotonic,
    )
    assert calls == 3
    assert result.status == "ok"
    assert result.opened is True


def test_cold_launch_keep_alive_emits_before_blocking(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    emitted: list[ViewerLaunchResult] = []

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _cp(
            cmd,
            returncode=0,
            stdout=json.dumps({"ok": True, "url": "http://127.0.0.1:3245/id?token=z"}),
        )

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

    result, already_emitted = open_cad_viewer(
        step,
        agent_mode=True,
        on_emit=emitted.append,
        which_fn=lambda _: "cad.exe",
        run_fn=fake_run,
        opener_fn=fake_opener,
    )
    assert already_emitted is True
    assert len(emitted) == 1
    assert emitted[0].status == "ok"
    assert emitted[0].browser_kept_alive is True
    assert emitted[0].handoff_completed is False
    assert result.browser_kept_alive is True


def test_no_open_skips_browser_launch(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")
    opener_called = False

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _cp(
            cmd,
            returncode=0,
            stdout=json.dumps({"ok": True, "url": "http://127.0.0.1:3245/id?token=z"}),
        )

    def fake_opener(
        *_args: Any, **_kwargs: Any
    ) -> tuple[bool, bool, int | None, bool, str | None, list[str]]:
        nonlocal opener_called
        opener_called = True
        return True, True, 100, False, None, []

    result, already_emitted = open_cad_viewer(
        step,
        no_open=True,
        which_fn=lambda _: "cad.exe",
        run_fn=fake_run,
        opener_fn=fake_opener,
    )
    assert opener_called is False
    assert already_emitted is False
    assert result.status == "ok"
    assert result.opened is False
    assert result.url == "http://127.0.0.1:3245/id?token=z"


def test_viewer_error_non_not_running(tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")

    def fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _cp(
            cmd,
            returncode=1,
            stdout=json.dumps({"failed": "bad file", "reason": "wrong_type"}),
        )

    result, already_emitted = open_cad_viewer(
        step,
        which_fn=lambda _: "cad.exe",
        run_fn=fake_run,
    )
    assert already_emitted is False
    assert result.status == "viewer_error"
    assert result.error == "bad file"
    assert exit_code_for_result(result) == 1


def test_cli_open_viewer_wiring(monkeypatch: Any, capsys: Any, tmp_path: Path) -> None:
    step = tmp_path / "model.step"
    step.write_text("ISO-10303-21;", encoding="utf-8")

    cases = [
        (
            ViewerLaunchResult(
                status="ok", step_path=str(step), url="http://127.0.0.1:3245/1", opened=True
            ),
            0,
        ),
        (
            ViewerLaunchResult(
                status="server_not_running", step_path=str(step), error="not running"
            ),
            2,
        ),
        (
            ViewerLaunchResult(
                status="cad_not_installed", step_path=str(step), error="no cad"
            ),
            1,
        ),
    ]

    for fake_result, expected_code in cases:
        def _fake_open(
            path: Path, _res: ViewerLaunchResult = fake_result, **kwargs: Any
        ) -> tuple[ViewerLaunchResult, bool]:
            assert path == step
            assert kwargs["agent_mode"] is True
            return _res, False

        monkeypatch.setattr(cli, "open_cad_viewer", _fake_open)
        monkeypatch.setattr(sys, "argv", ["app.cli", "open-viewer", str(step), "--agent-mode"])

        code = cli.main()
        captured = capsys.readouterr()
        parsed = json.loads(captured.out)
        assert code == expected_code
        assert parsed["status"] == fake_result.status
