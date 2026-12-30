"""CLI entrypoint for offline script execution, STEP inspection, and MCP stdio serving."""

from __future__ import annotations

import argparse
import json
import tempfile
import threading
import urllib.parse
from pathlib import Path

from app.config import Settings
from app.mcp_server import CADToolService
from app.mcp_server import main as run_mcp_stdio
from app.sandbox.executor import SandboxExecutor
from app.viewer_launcher import (
    ViewerLaunchResult,
    exit_code_for_result,
    open_ai_cad_viewer,
    open_url_safely,
)
from app.viewer_server import create_viewer_server


def _parse_param_overrides(raw_pairs: list[str]) -> dict[str, float]:
    overrides: dict[str, float] = {}
    for item in raw_pairs:
        if "=" not in item:
            raise ValueError(f"Expected --param key=value, got {item!r}")
        key, raw_val = item.split("=", 1)
        overrides[key.strip()] = float(raw_val.strip())
    return overrides


def _cmd_run_script(args: argparse.Namespace) -> int:
    script_path = Path(args.script).resolve()
    code = script_path.read_text(encoding="utf-8")
    overrides = _parse_param_overrides(args.param)

    work_dir = Path(args.out).resolve() if args.out else Path(tempfile.mkdtemp(prefix="aicad_cli_"))
    work_dir.mkdir(parents=True, exist_ok=True)

    settings = Settings()
    sketch_json_path: Path | None = None
    if args.sketch:
        cand = Path(args.sketch)
        if cand.is_file():
            sketch_json_path = cand.resolve()
        else:
            from app.sketch2d import SketchStore

            store = SketchStore(settings.data_dir)
            resolved_sk = store.get_sketch_json_path(args.sketch)
            if resolved_sk is None:
                raise FileNotFoundError(f"Sketch file or sketch_id not found: {args.sketch}")
            sketch_json_path = resolved_sk

    sandbox = SandboxExecutor(
        default_timeout_sec=args.timeout,
        step_schema=args.schema or settings.step_schema,
    )
    result = sandbox.run_script(
        code,
        work_dir,
        params_override=overrides,
        step_schema=args.schema,
        sketch_json_path=sketch_json_path,
        export_artifacts=True,
        enforce_contract=not args.no_contract,
    )
    print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))
    return 0 if result.status == "ok" else 1


def _cmd_inspect_step(args: argparse.Namespace) -> int:
    settings = Settings()
    sandbox = SandboxExecutor(default_timeout_sec=settings.sandbox_timeout_sec)
    with tempfile.TemporaryDirectory(prefix="aicad_inspect_") as tmp:
        result = sandbox.inspect_step(Path(args.step_path), work_dir=Path(tmp))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "ok" else 1


def _cmd_render_views(args: argparse.Namespace) -> int:
    settings = Settings()
    sandbox = SandboxExecutor(default_timeout_sec=settings.sandbox_timeout_sec)
    step_path = Path(args.step_path).resolve()
    out_dir = Path(args.out).resolve() if args.out else step_path.parent / "views"
    views = [v.strip() for v in args.views.split(",") if v.strip()] if args.views else None
    section = None
    if args.section_axis:
        section = {
            "axis": args.section_axis,
            "at": args.section_at,
            "invert": bool(args.section_invert),
        }
    with tempfile.TemporaryDirectory(prefix="aicad_cli_render_") as tmp:
        result = sandbox.render_views(
            step_path,
            out_dir,
            Path(tmp),
            views=views,
            mode=args.mode,
            section=section,
            width=args.width,
            height=args.height,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "ok" else 1


def _cmd_check_dfm(args: argparse.Namespace) -> int:
    settings = Settings()
    sandbox = SandboxExecutor(default_timeout_sec=settings.sandbox_timeout_sec)
    options: dict[str, float] = {}
    if args.min_wall is not None:
        options["min_wall_mm"] = args.min_wall
    if args.min_internal_radius is not None:
        options["min_internal_radius_mm"] = args.min_internal_radius
    if args.max_overhang is not None:
        options["max_overhang_deg"] = args.max_overhang
    with tempfile.TemporaryDirectory(prefix="aicad_cli_dfm_") as tmp:
        result = sandbox.check_dfm(
            Path(args.step_path).resolve(),
            Path(tmp),
            process=args.process,
            options=options or None,
        )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "ok" else 1


def _cmd_query_topology(args: argparse.Namespace) -> int:
    service = CADToolService(Settings())
    result = service.query_topology(
        topology_map_path=args.topology_map,
        element_id=args.element,
        step_name=args.step,
        surface_type=args.surface,
        limit=args.limit,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_parse_sketch(args: argparse.Namespace) -> int:
    service = CADToolService(Settings())
    layers = (
        [item.strip() for item in args.layers.split(",") if item.strip()]
        if args.layers
        else None
    )
    result = service.parse_2d_sketch(
        file_path=args.sketch_path,
        layers=layers,
        unit_override=args.unit,
        scale=args.scale,
        target_width_mm=args.target_width,
        snap_tolerance_mm=args.snap_tol,
        include_segments=bool(args.include_segments),
        output_dir=args.out,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("status") == "ok" else 1


def _cmd_viewer_server(args: argparse.Namespace) -> int:
    server = create_viewer_server(
        host=args.host,
        port=args.port,
        settings=Settings(),
        initial_session_id=args.session,
        initial_version_id=args.version,
    )
    url = server.base_url
    params: dict[str, str] = {}
    if args.session:
        params["session"] = args.session
    if args.version:
        params["version"] = args.version
    if params:
        url = f"{url}/?{urllib.parse.urlencode(params)}"
    print(
        json.dumps(
            {
                "status": "listening",
                "url": url,
                "host": args.host,
                "port": server.server_address[1],
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if args.open:
        timer = threading.Timer(0.15, open_url_safely, args=(url,))
        timer.daemon = True
        timer.start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _cmd_open_viewer(args: argparse.Namespace) -> int:
    def _emit(res: ViewerLaunchResult) -> None:
        print(json.dumps(res.to_dict(), ensure_ascii=False, indent=2), flush=True)

    keep_alive: bool | None = None
    if args.keep_alive_if_new:
        keep_alive = True
    elif args.no_keep_alive:
        keep_alive = False

    result, already_emitted = open_ai_cad_viewer(
        session_id=args.session,
        version_id=args.version,
        host=args.host,
        port=args.port,
        settings=Settings(),
        no_open=args.no_open,
        agent_mode=args.agent_mode,
        start_server=False if args.no_start_server else None,
        keep_alive_if_new=keep_alive,
        wait_server_sec=args.wait_server,
        handoff_timeout_sec=args.handoff_timeout,
        on_emit=_emit,
    )
    if not already_emitted:
        _emit(result)
    return exit_code_for_result(result)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="AI CAD Backend CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run-script", help="Execute a build123d script in the sandbox.")
    p_run.add_argument("script", help="Path to Code-as-Timeline Python script.")
    p_run.add_argument("--out", default=None, help="Output directory for artifacts.")
    p_run.add_argument("--param", action="append", default=[], help="Parameter override key=val.")
    p_run.add_argument("--timeout", type=float, default=15.0, help="Sandbox timeout in seconds.")
    p_run.add_argument("--schema", default="AP242", choices=["AP214", "AP242"])
    p_run.add_argument(
        "--sketch",
        default=None,
        help="Optional sketch_id or path to sketch.json for read-only 2D profile injection.",
    )
    p_run.add_argument("--no-contract", action="store_true", help="Skip Code-as-Timeline check.")

    p_insp = sub.add_parser("inspect-step", help="Inspect a STEP file inside the isolated sandbox.")
    p_insp.add_argument("step_path", help="Path to .step/.stp file.")

    p_rv = sub.add_parser(
        "render-views",
        help="Render multi-view shaded/section/HLR snapshots of a STEP file.",
    )
    p_rv.add_argument("step_path", help="Path to .step/.stp file.")
    p_rv.add_argument("--out", default=None, help="Output directory for PNG snapshots.")
    p_rv.add_argument(
        "--views",
        default=None,
        help="Comma-separated presets (e.g. iso,front,top,right,section_y).",
    )
    p_rv.add_argument("--mode", default="shaded", choices=["shaded", "hlr", "both"])
    p_rv.add_argument("--section-axis", default=None, choices=["x", "y", "z"])
    p_rv.add_argument("--section-at", type=float, default=None)
    p_rv.add_argument("--section-invert", action="store_true")
    p_rv.add_argument("--width", type=int, default=640)
    p_rv.add_argument("--height", type=int, default=480)

    p_dfm = sub.add_parser("check-dfm", help="Run exact B-Rep DFM checks on a STEP file.")
    p_dfm.add_argument("step_path", help="Path to .step/.stp file.")
    p_dfm.add_argument(
        "--process",
        default="general",
        choices=["general", "cnc", "fdm", "sheet_metal", "assembly"],
    )
    p_dfm.add_argument("--min-wall", type=float, default=None)
    p_dfm.add_argument("--min-internal-radius", type=float, default=None)
    p_dfm.add_argument("--max-overhang", type=float, default=None)

    p_ov = sub.add_parser(
        "open-viewer",
        help="Open an ai-cad model in the local 3D preview page safely in the browser.",
    )
    p_ov.add_argument(
        "--session",
        default=None,
        help="Target session_id (defaults to the latest saved session).",
    )
    p_ov.add_argument(
        "--version",
        default=None,
        help="Target version_id (defaults to the latest valid version).",
    )
    p_ov.add_argument("--host", default="127.0.0.1", help="Local viewer-server host.")
    p_ov.add_argument("--port", type=int, default=8765, help="Local viewer-server port.")
    p_ov.add_argument(
        "--agent-mode",
        action="store_true",
        help=(
            "Safe mode for Agent shells under KILL_ON_JOB_CLOSE: skips doomed detached "
            "`viewer-server` spawning and keeps a cold-launched browser alive when run as a daemon."
        ),
    )
    p_ov.add_argument(
        "--no-open",
        action="store_true",
        help="Probe/notify local viewer-server and print JSON/URL without opening a browser.",
    )
    p_ov.add_argument(
        "--no-start-server",
        action="store_true",
        help="Do not auto-spawn detached `viewer-server` if the server is not running.",
    )
    p_ov.add_argument(
        "--keep-alive-if-new",
        action="store_true",
        help="Stay alive if the launched browser does not hand off within --handoff-timeout.",
    )
    p_ov.add_argument(
        "--no-keep-alive",
        action="store_true",
        help="Exit after --handoff-timeout even in --agent-mode.",
    )
    p_ov.add_argument(
        "--wait-server",
        type=float,
        default=0.0,
        help="Seconds to poll local viewer-server after starting it as a background daemon.",
    )
    p_ov.add_argument(
        "--handoff-timeout",
        type=float,
        default=5.0,
        help="Seconds to wait for the browser launcher stub to finish IPC handoff.",
    )

    p_qt = sub.add_parser(
        "query-topology",
        help="Query B-Rep face/edge geometry and made_by provenance from topology_map.json.",
    )
    p_qt.add_argument("topology_map", help="Path to topology_map.json.")
    p_qt.add_argument("--element", default=None, help="Element ID to inspect (e.g. F12 or E5).")
    p_qt.add_argument("--step", default=None, help="Filter by timeline step name.")
    p_qt.add_argument("--surface", default=None, help="Filter faces by surface_type.")
    p_qt.add_argument("--limit", type=int, default=50)

    p_ps = sub.add_parser(
        "parse-sketch",
        help="Parse a 2D vector sketch (.dxf/.svg) into nested profiles and preview PNG.",
    )
    p_ps.add_argument("sketch_path", help="Path to .dxf or .svg file.")
    p_ps.add_argument(
        "--out",
        default=None,
        help="Optional directory to copy preview.png and sketch.json.",
    )
    p_ps.add_argument("--layers", default=None, help="Comma-separated layer names to include.")
    p_ps.add_argument("--unit", default=None, choices=["mm", "cm", "m", "in", "inch", "ft"])
    p_ps.add_argument("--scale", type=float, default=None)
    p_ps.add_argument(
        "--target-width",
        type=float,
        default=None,
        help="Target overall width in mm (SVG).",
    )
    p_ps.add_argument("--snap-tol", type=float, default=0.05, help="Endpoint snap tolerance in mm.")
    p_ps.add_argument("--include-segments", action="store_true")

    p_vs = sub.add_parser(
        "viewer-server",
        help="Start the local minimalist ai-cad 3D preview HTTP/SSE server.",
    )
    p_vs.add_argument("--host", default="127.0.0.1")
    p_vs.add_argument("--port", type=int, default=8765)
    p_vs.add_argument("--session", default=None, help="Initial session_id to open.")
    p_vs.add_argument("--version", default=None, help="Initial version_id to open.")
    p_vs.add_argument("--open", action="store_true", help="Open browser after binding.")

    sub.add_parser("mcp", help="Run the ai-cad Stdio MCP server.")

    args = parser.parse_args()
    if args.command == "run-script":
        return _cmd_run_script(args)
    if args.command == "inspect-step":
        return _cmd_inspect_step(args)
    if args.command == "render-views":
        return _cmd_render_views(args)
    if args.command == "check-dfm":
        return _cmd_check_dfm(args)
    if args.command == "query-topology":
        return _cmd_query_topology(args)
    if args.command == "parse-sketch":
        return _cmd_parse_sketch(args)
    if args.command == "viewer-server":
        return _cmd_viewer_server(args)
    if args.command == "open-viewer":
        return _cmd_open_viewer(args)
    if args.command == "mcp":
        return run_mcp_stdio()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
