"""Isolated subprocess runner for Code-as-Timeline build123d scripts."""

from __future__ import annotations

import argparse
import ast
import inspect
import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from cad_runtime.helpers import FeatureOperationError, set_active_sketch_data
from cad_runtime.inspect_dfm import check_dfm, check_spec_alignment, inspect_shape
from cad_runtime.provenance import ProvenanceTracker, build_topology_map
from cad_runtime.render_hlr import render_shape_views
from cad_runtime.tessellate import (
    export_glb,
    export_step,
    export_stl,
    read_step_with_metadata,
    unify_and_validate,
)


def _extract_params_used(func_node: ast.FunctionDef) -> list[str]:
    keys: set[str] = set()
    for node in ast.walk(func_node):
        if isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name):
            if node.value.id == "params" and isinstance(node.slice, ast.Constant):
                if isinstance(node.slice.value, str):
                    keys.add(node.slice.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if (
                isinstance(node.func.value, ast.Name)
                and node.func.value.id == "params"
                and node.func.attr == "get"
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
            ):
                keys.add(node.args[0].value)
    return sorted(keys)


def extract_timeline_metadata(source: str) -> list[dict[str, Any]]:
    """Inspect AST for `step_xx_*` functions and which PARAMS keys they consume."""
    tree = ast.parse(source)
    steps: list[dict[str, Any]] = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("step_"):
            steps.append(
                {
                    "name": node.name,
                    "lineno": node.lineno,
                    "end_lineno": getattr(node, "end_lineno", node.lineno),
                    "params_used": _extract_params_used(node),
                    "doc": ast.get_docstring(node) or "",
                }
            )
    return steps


def normalize_params(
    raw_params: Any,
    override: dict[str, Any] | None = None,
) -> tuple[dict[str, dict[str, Any]], dict[str, float | int], list[str]]:
    """Normalize script PARAMS metadata and apply overrides safely."""
    if not isinstance(raw_params, dict):
        raise ValueError("Top-level PARAMS must be a dict.")

    meta: dict[str, dict[str, Any]] = {}
    resolved: dict[str, float | int] = {}
    warnings: list[str] = []

    for key, spec in raw_params.items():
        if isinstance(spec, dict):
            default_val = spec.get("default")
            if not isinstance(default_val, (int, float)) or isinstance(default_val, bool):
                raise ValueError(f"PARAMS[{key!r}]['default'] must be numeric.")
            entry = {
                "default": float(default_val),
                "value": float(default_val),
                "min": spec.get("min"),
                "max": spec.get("max"),
                "unit": str(spec.get("unit", "mm")),
                "desc": str(spec.get("desc", "")),
            }
        elif isinstance(spec, (int, float)) and not isinstance(spec, bool):
            entry = {
                "default": float(spec),
                "value": float(spec),
                "min": None,
                "max": None,
                "unit": "mm",
                "desc": "",
            }
        else:
            raise ValueError(f"Unsupported PARAMS[{key!r}] definition: {type(spec).__name__}")
        meta[str(key)] = entry
        resolved[str(key)] = entry["value"]

    for key, raw_val in (override or {}).items():
        if key not in meta:
            warnings.append(f"unknown_param_override:{key}")
            continue
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(f"Override for param {key!r} must be numeric, got {raw_val!r}.")
        val = float(raw_val)
        pmin = meta[key]["min"]
        pmax = meta[key]["max"]
        if pmin is not None and val < float(pmin):
            warnings.append(f"param_below_min:{key}={val}<{pmin}")
        if pmax is not None and val > float(pmax):
            warnings.append(f"param_above_max:{key}={val}>{pmax}")
        meta[key]["value"] = val
        resolved[key] = val

    return meta, resolved, warnings


def _locate_script_frame(
    exc: BaseException,
    script_path_str: str,
    timeline_steps: list[dict[str, Any]],
) -> tuple[str | None, int | None]:
    frames = traceback.extract_tb(exc.__traceback__)
    target = Path(script_path_str).resolve()
    script_frames = [f for f in frames if Path(f.filename).resolve() == target]
    if not script_frames:
        return None, None
    last = script_frames[-1]
    step_name = last.name if last.name.startswith("step_") else None
    if step_name is None and last.lineno is not None:
        for step in timeline_steps:
            if step["lineno"] <= last.lineno <= step["end_lineno"]:
                step_name = step["name"]
                break
    return step_name or last.name, last.lineno


def execute_script_request(request: dict[str, Any]) -> dict[str, Any]:
    """Run a Code-as-Timeline CAD script and return structured execution & geometry data."""
    t0 = time.perf_counter()
    script_path = Path(request["script_path"]).resolve()
    params_override = request.get("params_override") or {}
    disabled_steps = set(request.get("disabled_steps") or [])
    design_spec = request.get("design_spec")
    output_dir = Path(request["output_dir"]).resolve() if request.get("output_dir") else None
    step_schema = str(request.get("step_schema", "AP242"))
    export_artifacts = bool(request.get("export_artifacts", True))
    sketch_json_path = request.get("sketch_json_path")

    active_sketch: dict[str, Any] | None = None
    if sketch_json_path:
        sk_path = Path(str(sketch_json_path)).resolve()
        if not sk_path.is_file():
            return {
                "status": "runtime_error",
                "failure_stage": "sketch_load",
                "failing_step": None,
                "failing_line": None,
                "error_type": "FileNotFoundError",
                "error_message": f"Injected sketch JSON not found: {sk_path}",
                "traceback_excerpt": "",
                "feature_error": None,
                "params_meta": {},
                "resolved_params": {},
                "timeline_steps": [],
                "inspect_report": None,
                "spec_alignment": None,
                "verify_passed": False,
                "artifacts": {},
                "warnings": [],
                "duration_ms": int((time.perf_counter() - t0) * 1000),
            }
        active_sketch = json.loads(sk_path.read_text(encoding="utf-8"))

    set_active_sketch_data(active_sketch)
    try:
        return _execute_script_body(
            script_path=script_path,
            params_override=params_override,
            disabled_steps=disabled_steps,
            design_spec=design_spec,
            output_dir=output_dir,
            step_schema=step_schema,
            export_artifacts=export_artifacts,
            t0=t0,
        )
    finally:
        set_active_sketch_data(None)


def _execute_script_body(
    *,
    script_path: Path,
    params_override: dict[str, Any],
    disabled_steps: set[str],
    design_spec: Any,
    output_dir: Path | None,
    step_schema: str,
    export_artifacts: bool,
    t0: float,
) -> dict[str, Any]:

    source = script_path.read_text(encoding="utf-8")
    timeline_steps = extract_timeline_metadata(source)

    namespace: dict[str, Any] = {"__name__": "__cad_model__", "__file__": str(script_path)}
    try:
        code_obj = compile(source, str(script_path), "exec")
        exec(code_obj, namespace)
    except Exception as exc:
        step_name, lineno = _locate_script_frame(exc, str(script_path), timeline_steps)
        return {
            "status": "runtime_error",
            "failure_stage": "load",
            "failing_step": step_name,
            "failing_line": lineno,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "traceback_excerpt": traceback.format_exc(limit=8),
            "feature_error": exc.to_dict() if isinstance(exc, FeatureOperationError) else None,
            "params_meta": {},
            "resolved_params": {},
            "timeline_steps": timeline_steps,
            "inspect_report": None,
            "spec_alignment": None,
            "verify_passed": False,
            "artifacts": {},
            "warnings": [],
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    try:
        params_meta, resolved_params, warnings = normalize_params(
            namespace.get("PARAMS", {}),
            params_override,
        )
    except Exception as exc:
        return {
            "status": "runtime_error",
            "failure_stage": "params",
            "failing_step": "PARAMS",
            "failing_line": None,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "traceback_excerpt": traceback.format_exc(limit=5),
            "feature_error": None,
            "params_meta": {},
            "resolved_params": {},
            "timeline_steps": timeline_steps,
            "inspect_report": None,
            "spec_alignment": None,
            "verify_passed": False,
            "artifacts": {},
            "warnings": [],
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    build_part = namespace.get("build_part")
    if not callable(build_part):
        return {
            "status": "runtime_error",
            "failure_stage": "contract",
            "failing_step": "build_part",
            "failing_line": None,
            "error_type": "ContractError",
            "error_message": "Script must define callable build_part(params).",
            "traceback_excerpt": "",
            "feature_error": None,
            "params_meta": params_meta,
            "resolved_params": resolved_params,
            "timeline_steps": timeline_steps,
            "inspect_report": None,
            "spec_alignment": None,
            "verify_passed": False,
            "artifacts": {},
            "warnings": warnings,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    tracker = ProvenanceTracker(timeline_steps)
    tracker.wrap_namespace(namespace)

    try:
        sig = inspect.signature(build_part)
        if "disabled_steps" in sig.parameters:
            body = build_part(resolved_params, disabled_steps=disabled_steps)
        else:
            body = build_part(resolved_params)
    except Exception as exc:
        step_name, lineno = _locate_script_frame(exc, str(script_path), timeline_steps)
        return {
            "status": "runtime_error",
            "failure_stage": "build_part",
            "failing_step": step_name,
            "failing_line": lineno,
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "traceback_excerpt": traceback.format_exc(limit=10),
            "feature_error": exc.to_dict() if isinstance(exc, FeatureOperationError) else None,
            "params_meta": params_meta,
            "resolved_params": resolved_params,
            "timeline_steps": timeline_steps,
            "inspect_report": None,
            "spec_alignment": None,
            "verify_passed": False,
            "artifacts": {},
            "warnings": warnings,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    allowed_interference_pairs = None
    overlap_tol_mm3 = 1e-3
    if isinstance(design_spec, dict):
        raw_pairs = design_spec.get("allowed_interference_pairs")
        if isinstance(raw_pairs, (list, tuple)):
            allowed_interference_pairs = [
                (str(p[0]), str(p[1]))
                for p in raw_pairs
                if isinstance(p, (list, tuple)) and len(p) == 2
            ]
        raw_tol = design_spec.get("allowed_overlap_mm3")
        if isinstance(raw_tol, (int, float)) and not isinstance(raw_tol, bool):
            overlap_tol_mm3 = float(raw_tol)

    inspect_report = inspect_shape(
        body,
        allowed_interference_pairs=allowed_interference_pairs,
        overlap_tol_mm3=overlap_tol_mm3,
    )
    spec_alignment = check_spec_alignment(inspect_report, design_spec)

    verify_fn = namespace.get("verify")
    verify_passed = True
    verify_error: dict[str, Any] | None = None
    if callable(verify_fn):
        try:
            verify_fn(body, resolved_params)
        except Exception as exc:
            verify_passed = False
            step_name, lineno = _locate_script_frame(exc, str(script_path), timeline_steps)
            verify_error = {
                "failing_step": step_name or "verify",
                "failing_line": lineno,
                "error_type": type(exc).__name__,
                "error_message": str(exc) or "verify() assertion failed",
                "traceback_excerpt": traceback.format_exc(limit=8),
            }

    artifacts: dict[str, str] = {}
    topology_summary: dict[str, Any] | None = None
    if export_artifacts and output_dir is not None and inspect_report["solid_count"] >= 1:
        output_dir.mkdir(parents=True, exist_ok=True)
        export_shape = body
        if inspect_report["is_valid"]:
            try:
                export_shape, unify_warnings = unify_and_validate(body)
                warnings.extend(unify_warnings)
            except Exception as exc:
                warnings.append(f"unify_failed: {exc}")
                export_shape = body
            try:
                step_info = export_step(
                    export_shape,
                    output_dir / "model.step",
                    schema=step_schema,
                    already_unified=True,
                )
                artifacts["step"] = step_info["path"]
                warnings.extend(step_info.get("warnings", []))
            except Exception as exc:
                warnings.append(f"step_export_failed: {exc}")
        else:
            warnings.append("step_export_skipped_invalid_brep")

        topology_map: dict[str, Any] | None = None
        try:
            topology_map = build_topology_map(
                export_shape,
                tracker=tracker,
                timeline_steps=timeline_steps,
                params_meta=params_meta,
            )
            topology_summary = topology_map.get("summary")
        except Exception as exc:
            warnings.append(f"topology_map_failed: {exc}")

        try:
            glb_info = export_glb(
                export_shape,
                output_dir / "model.glb",
                topology_map=topology_map,
            )
            artifacts["glb"] = glb_info["path"]
        except Exception as exc:
            warnings.append(f"glb_export_failed: {exc}")

        if topology_map is not None:
            try:
                topo_path = output_dir / "topology_map.json"
                topo_path.write_text(
                    json.dumps(topology_map, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                artifacts["topology_map"] = str(topo_path)
            except Exception as exc:
                warnings.append(f"topology_map_write_failed: {exc}")

        try:
            stl_info = export_stl(export_shape, output_dir / "model.stl")
            artifacts["stl"] = stl_info["path"]
        except Exception as exc:
            warnings.append(f"stl_export_failed: {exc}")

    if not verify_passed:
        assert verify_error is not None
        return {
            "status": "verify_failed",
            "failure_stage": "verify",
            "failing_step": verify_error["failing_step"],
            "failing_line": verify_error["failing_line"],
            "error_type": verify_error["error_type"],
            "error_message": verify_error["error_message"],
            "traceback_excerpt": verify_error["traceback_excerpt"],
            "feature_error": None,
            "params_meta": params_meta,
            "resolved_params": resolved_params,
            "timeline_steps": timeline_steps,
            "inspect_report": inspect_report,
            "spec_alignment": spec_alignment,
            "verify_passed": False,
            "artifacts": artifacts,
            "warnings": warnings,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    interference = inspect_report.get("interference")
    if isinstance(interference, dict) and not interference.get("passed", True):
        overlaps = interference.get("overlaps") or []
        int_errors = interference.get("errors") or []
        detail_parts = [
            f"{ov['pair'][0]} <-> {ov['pair'][1]} "
            f"(overlap={ov['volume_mm3']:.4f} mm3 @ {ov['location']})"
            for ov in overlaps[:6]
        ]
        if int_errors:
            detail_parts.extend(int_errors[:4])
        summary_text = "; ".join(detail_parts) or "unintended solid overlap detected"
        return {
            "status": "interference_failed",
            "failure_stage": "interference",
            "failing_step": "build_part",
            "failing_line": None,
            "error_type": "AssemblyInterferenceError",
            "error_message": (
                f"Hard gate blocked assembly export due to {len(overlaps)} interfering pair(s): "
                f"{summary_text}. Fix only modeling/clearance errors; never alter user-specified "
                "dimensions to bypass interference—if the conflict is inherent to the requested "
                "design, stop and ask the user to verify the dimensions or explicitly approve "
                "allowed_interference_pairs."
            ),
            "traceback_excerpt": "",
            "feature_error": {
                "operation": "assembly_interference",
                "label": "assembly",
                "value": float(interference.get("total_overlap_volume_mm3", 0.0)),
                "edge_count": len(overlaps),
                "edge_summaries": [],
                "overlaps": overlaps,
                "message": summary_text,
            },
            "params_meta": params_meta,
            "resolved_params": resolved_params,
            "timeline_steps": timeline_steps,
            "inspect_report": inspect_report,
            "spec_alignment": spec_alignment,
            "verify_passed": True,
            "artifacts": artifacts,
            "warnings": warnings,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    return {
        "status": "ok",
        "failure_stage": None,
        "failing_step": None,
        "failing_line": None,
        "error_type": None,
        "error_message": None,
        "traceback_excerpt": "",
        "feature_error": None,
        "params_meta": params_meta,
        "resolved_params": resolved_params,
        "timeline_steps": timeline_steps,
        "inspect_report": inspect_report,
        "spec_alignment": spec_alignment,
        "verify_passed": True,
        "topology_summary": topology_summary,
        "artifacts": artifacts,
        "warnings": warnings,
        "duration_ms": int((time.perf_counter() - t0) * 1000),
    }


def execute_inspect_step_request(request: dict[str, Any]) -> dict[str, Any]:
    """Import a STEP file in an isolated worker and return deterministic geometry metrics."""
    t0 = time.perf_counter()
    step_path = Path(request["step_path"]).resolve()
    if not step_path.exists() or not step_path.is_file():
        return {
            "status": "error",
            "step_path": str(step_path),
            "error_type": "FileNotFoundError",
            "error_message": f"STEP file not found: {step_path}",
            "inspect_report": None,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    try:
        shape = read_step_with_metadata(step_path)
        report = inspect_shape(shape)
        return {
            "status": "ok",
            "step_path": str(step_path),
            "error_type": None,
            "error_message": None,
            "inspect_report": report,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }
    except Exception as exc:
        return {
            "status": "error",
            "step_path": str(step_path),
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "inspect_report": None,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }


def execute_render_views_request(request: dict[str, Any]) -> dict[str, Any]:
    """Import a STEP file in an isolated worker and render multi-view/section/HLR snapshots."""
    import build123d as bd

    t0 = time.perf_counter()
    step_path = Path(request["step_path"]).resolve()
    output_dir = Path(request["output_dir"]).resolve()
    render_mode = str(request.get("render_mode", "shaded"))
    if not step_path.exists() or not step_path.is_file():
        return {
            "status": "error",
            "source_step": str(step_path),
            "error_type": "FileNotFoundError",
            "error_message": f"STEP file not found: {step_path}",
            "requested_mode": render_mode,
            "actual_mode": None,
            "views": [],
            "contact_sheet": None,
            "hlr_contact_sheet": None,
            "individual_images": {},
            "bbox_size_mm": None,
            "warnings": [],
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    try:
        shape = bd.import_step(step_path)
        rendered = render_shape_views(
            shape,
            output_dir,
            name=str(request.get("name") or step_path.stem),
            views=request.get("views"),
            mode=render_mode,
            section=request.get("section"),
            width=int(request.get("width", 640)),
            height=int(request.get("height", 480)),
            save_individual=bool(request.get("save_individual", True)),
            fallback_to_hlr=bool(request.get("fallback_to_hlr", True)),
        )
        return {
            "status": "ok",
            "source_step": str(step_path),
            "error_type": None,
            "error_message": None,
            **rendered,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }
    except Exception as exc:
        return {
            "status": "error",
            "source_step": str(step_path),
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "requested_mode": render_mode,
            "actual_mode": None,
            "views": [],
            "contact_sheet": None,
            "hlr_contact_sheet": None,
            "individual_images": {},
            "bbox_size_mm": None,
            "warnings": [],
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }


def execute_check_dfm_request(request: dict[str, Any]) -> dict[str, Any]:
    """Import a STEP file in an isolated worker and run exact B-Rep DFM checks."""
    t0 = time.perf_counter()
    step_path = Path(request["step_path"]).resolve()
    if not step_path.exists() or not step_path.is_file():
        return {
            "status": "error",
            "step_path": str(step_path),
            "error_type": "FileNotFoundError",
            "error_message": f"STEP file not found: {step_path}",
            "dfm_report": None,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }

    try:
        shape = read_step_with_metadata(step_path)
        report = check_dfm(
            shape,
            process=str(request.get("process", "general")),
            options=request.get("options"),
        )
        return {
            "status": "ok",
            "step_path": str(step_path),
            "error_type": None,
            "error_message": None,
            "dfm_report": report,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }
    except Exception as exc:
        return {
            "status": "error",
            "step_path": str(step_path),
            "error_type": type(exc).__name__,
            "error_message": str(exc),
            "dfm_report": None,
            "duration_ms": int((time.perf_counter() - t0) * 1000),
        }


def _main() -> int:
    parser = argparse.ArgumentParser(description="Run an isolated build123d script.")
    parser.add_argument("--request", required=True, help="Path to JSON request payload.")
    parser.add_argument("--response", required=True, help="Path to write JSON response.")
    args = parser.parse_args()

    req_path = Path(args.request)
    resp_path = Path(args.response)
    request = json.loads(req_path.read_text(encoding="utf-8"))
    mode = str(request.get("mode", "run_script"))
    if mode == "inspect_step":
        result = execute_inspect_step_request(request)
    elif mode == "render_views":
        result = execute_render_views_request(request)
    elif mode == "check_dfm":
        result = execute_check_dfm_request(request)
    else:
        result = execute_script_request(request)
    resp_path.parent.mkdir(parents=True, exist_ok=True)
    resp_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(_main())
