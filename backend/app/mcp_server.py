"""Stdio MCP server exposing deterministic OCCT/build123d CAD tools to Antigravity."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any

from app.config import Settings
from app.sandbox.ast_audit import audit_script
from app.sandbox.executor import SandboxExecutor, SandboxResult
from app.sketch2d import SketchStore, parse_vector_sketch
from app.storage.artifacts import ArtifactStore
from app.storage.db import SessionRepository

PROTOCOL_FALLBACK = "2024-11-05"

_READ_ONLY_ANNOTATIONS = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}

_MUTATING_LOCAL_ANNOTATIONS = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "build_cad_model",
        "description": (
            "Audit, execute in an isolated OCCT sandbox, verify, unify, and export a "
            "Code-as-Timeline build123d Python script to STEP (AP214/AP242), GLB, and STL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {
                    "type": ["string", "null"],
                    "description": "Complete Code-as-Timeline build123d script source.",
                    "default": None,
                },
                "script_path": {
                    "type": ["string", "null"],
                    "description": "Path to an existing Python script (alternative to `code`).",
                    "default": None,
                },
                "name": {
                    "type": "string",
                    "description": "Human-readable part/model name.",
                    "default": "part",
                },
                "session_id": {
                    "type": ["string", "null"],
                    "description": "Existing session ID to append a new version to.",
                    "default": None,
                },
                "parent_version_id": {
                    "type": ["string", "null"],
                    "description": "Parent version ID when iterating on a prior build.",
                    "default": None,
                },
                "params_override": {
                    "type": ["object", "null"],
                    "description": "Optional numeric PARAMS overrides in mm.",
                    "default": None,
                },
                "disabled_steps": {
                    "type": ["array", "null"],
                    "items": {"type": "string"},
                    "description": "Optional timeline step names to disable.",
                    "default": None,
                },
                "design_spec": {
                    "type": ["object", "null"],
                    "description": (
                        "Optional expected geometry check: {overall_bbox_mm, "
                        "expected_solid_count, expected_holes, allowed_interference_pairs, "
                        "allowed_overlap_mm3}."
                    ),
                    "default": None,
                },
                "step_schema": {
                    "type": "string",
                    "enum": ["AP214", "AP242"],
                    "description": (
                        "STEP export standard (AP242 preserves assembly names, colors, materials)."
                    ),
                    "default": "AP242",
                },
                "sketch_id": {
                    "type": ["string", "null"],
                    "description": (
                        "Optional sketch_id returned by parse_2d_sketch to inject read-only 2D "
                        "vector profiles into the sandbox (consumed via ch.sketch_face / "
                        "ch.sketch_wire). Inherited from parent_version_id when omitted."
                    ),
                    "default": None,
                },
                "export_dir": {
                    "type": ["string", "null"],
                    "description": (
                        "Optional directory to copy model.step, model.glb, model.stl, script.py."
                    ),
                    "default": None,
                },
            },
            "additionalProperties": False,
        },
        "annotations": _MUTATING_LOCAL_ANNOTATIONS,
    },
    {
        "name": "recalculate_params",
        "description": (
            "Recalculate an existing CAD model version with modified PARAMS values in the "
            "isolated OCCT sandbox without rewriting code (0 LLM tokens)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "version_id": {"type": "string"},
                "params_override": {
                    "type": "object",
                    "description": "Map of parameter names to numeric mm values.",
                },
                "disabled_steps": {
                    "type": ["array", "null"],
                    "items": {"type": "string"},
                    "default": None,
                },
                "export_dir": {
                    "type": ["string", "null"],
                    "description": "Optional directory to copy recalculated outputs.",
                    "default": None,
                },
            },
            "required": ["session_id", "version_id", "params_override"],
            "additionalProperties": False,
        },
        "annotations": _MUTATING_LOCAL_ANNOTATIONS,
    },
    {
        "name": "inspect_step_file",
        "description": (
            "Import a STEP file inside an isolated OCCT worker and inspect its B-Rep validity, "
            "watertightness, solid count, bounding box, volume, holes, and major planes."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "step_path": {
                    "type": "string",
                    "description": "Path to the .step/.stp file to inspect.",
                },
            },
            "required": ["step_path"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "audit_cad_script",
        "description": (
            "Run AST security and Code-as-Timeline contract checks without executing."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "code": {"type": "string"},
                "enforce_contract": {"type": "boolean", "default": True},
            },
            "required": ["code"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "list_models",
        "description": "List saved CAD sessions or all versions inside a specific session.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": ["string", "null"], "default": None},
                "limit": {"type": "integer", "default": 20, "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "get_model",
        "description": (
            "Retrieve full metadata, parameters, timeline steps, inspect report, artifacts, "
            "and optional Python source for a stored CAD version."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": "string"},
                "version_id": {"type": "string"},
                "include_script": {"type": "boolean", "default": False},
            },
            "required": ["session_id", "version_id"],
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "render_views",
        "description": (
            "Render multi-view OCCT shaded snapshots, capped section cuts, and/or HLR 2D "
            "engineering wireframes to PNG files and a contact sheet for visual verification."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": ["string", "null"], "default": None},
                "version_id": {"type": ["string", "null"], "default": None},
                "step_path": {"type": ["string", "null"], "default": None},
                "views": {
                    "type": ["array", "null"],
                    "items": {"type": "string"},
                    "default": None,
                    "description": (
                        "Presets: iso, iso_back, front, back, top, bottom, right, left, "
                        "section_x, section_y, section_z."
                    ),
                },
                "mode": {
                    "type": "string",
                    "enum": ["shaded", "hlr", "both"],
                    "default": "shaded",
                },
                "section": {
                    "type": ["object", "null"],
                    "default": None,
                    "description": (
                        "Optional clip plane {axis: 'x'|'y'|'z', at: number|null, invert: bool}."
                    ),
                },
                "width": {"type": "integer", "minimum": 256, "maximum": 2048, "default": 640},
                "height": {"type": "integer", "minimum": 256, "maximum": 2048, "default": 480},
                "output_dir": {"type": ["string", "null"], "default": None},
                "save_individual": {"type": "boolean", "default": True},
            },
            "additionalProperties": False,
        },
        "annotations": _MUTATING_LOCAL_ANNOTATIONS,
    },
    {
        "name": "check_dfm",
        "description": (
            "Run deterministic OCCT B-Rep DFM checks (wall thickness, CNC internal corners/holes, "
            "FDM overhangs, sheet-metal bend/thickness rules, and assembly interference) "
            "in an isolated worker."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": ["string", "null"], "default": None},
                "version_id": {"type": ["string", "null"], "default": None},
                "step_path": {"type": ["string", "null"], "default": None},
                "process": {
                    "type": "string",
                    "enum": ["general", "cnc", "fdm", "sheet_metal", "assembly"],
                    "default": "general",
                },
                "options": {
                    "type": ["object", "null"],
                    "default": None,
                    "description": (
                        "Optional threshold overrides in mm/degrees, or for assembly: "
                        "{allowed_overlap_mm3, allowed_pairs: [[partA, partB], ...]}."
                    ),
                },
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "query_topology",
        "description": (
            "Query B-Rep face/edge topology, analytic geometry, host-face inner loops, "
            "and `made_by` source provenance (step, line, PARAMS) from a built model's "
            "topology_map.json without invoking the OCCT kernel."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "session_id": {"type": ["string", "null"], "default": None},
                "version_id": {"type": ["string", "null"], "default": None},
                "topology_map_path": {"type": ["string", "null"], "default": None},
                "element_id": {
                    "type": ["string", "null"],
                    "default": None,
                    "description": "Specific face or edge ID to resolve (e.g. 'F12' or 'E5').",
                },
                "step_name": {
                    "type": ["string", "null"],
                    "default": None,
                    "description": "Filter faces/edges produced or touched by a timeline step.",
                },
                "surface_type": {
                    "type": ["string", "null"],
                    "default": None,
                    "description": "Filter faces by surface_type (plane, cylinder, cone, etc.).",
                },
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 500},
            },
            "additionalProperties": False,
        },
        "annotations": _READ_ONLY_ANNOTATIONS,
    },
    {
        "name": "parse_2d_sketch",
        "description": (
            "Parse a precise 2D vector engineering sketch (.dxf or .svg) into millimeters (mm), "
            "solve nested outer/hole/island closed profiles (Profile_A, Hole_A1, ...), detect "
            "regular shapes (circle, rectangle, slot, rounded_rectangle), render an annotated 2D "
            "preview PNG, and return a sketch_id for read-only sandbox injection via "
            "build_cad_model(sketch_id=...)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {
                    "type": "string",
                    "description": "Path to the 2D vector file (.dxf or .svg).",
                },
                "layers": {
                    "type": ["array", "null"],
                    "items": {"type": "string"},
                    "description": "Optional list of DXF/SVG layer names to include.",
                    "default": None,
                },
                "unit_override": {
                    "type": ["string", "null"],
                    "enum": ["mm", "cm", "m", "in", "inch", "ft", None],
                    "description": "Optional DXF unit override when $INSUNITS is unitless/wrong.",
                    "default": None,
                },
                "scale": {
                    "type": ["number", "null"],
                    "description": "Optional uniform scale multiplier (> 0).",
                    "default": None,
                },
                "target_width_mm": {
                    "type": ["number", "null"],
                    "description": (
                        "Optional target overall width in mm (SVG only) for exact physical scaling."
                    ),
                    "default": None,
                },
                "snap_tolerance_mm": {
                    "type": "number",
                    "description": "Endpoint snapping tolerance in mm for closing small gaps.",
                    "default": 0.05,
                    "minimum": 0.0001,
                    "maximum": 5.0,
                },
                "include_segments": {
                    "type": "boolean",
                    "description": "Include raw curve segment coordinates in the JSON response.",
                    "default": False,
                },
                "output_dir": {
                    "type": ["string", "null"],
                    "description": "Optional directory to copy preview.png and sketch.json.",
                    "default": None,
                },
            },
            "required": ["file_path"],
            "additionalProperties": False,
        },
        "annotations": _MUTATING_LOCAL_ANNOTATIONS,
    },
]


def _copy_to_export_dir(
    committed_artifacts: dict[str, str],
    export_dir: str | None,
) -> dict[str, str]:
    if not export_dir:
        return {}
    target_dir = Path(export_dir).resolve()
    target_dir.mkdir(parents=True, exist_ok=True)
    exported: dict[str, str] = {}
    for kind in ("step", "glb", "stl", "topology_map", "script"):
        src = committed_artifacts.get(kind)
        if src and Path(src).exists():
            src_path = Path(src)
            dst_path = target_dir / src_path.name
            if src_path.resolve() != dst_path.resolve():
                shutil.copy2(src_path, dst_path)
            exported[kind] = str(dst_path)
    return exported


class CADToolService:
    """Stateless-style MCP service wrapping Sandbox, SessionRepository, and ArtifactStore."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()
        data_dir = self.settings.data_dir.resolve()
        self.repo = SessionRepository(data_dir / "ai_cad.db")
        self.artifacts = ArtifactStore(data_dir)
        self.sketches = SketchStore(data_dir)
        self.sandbox = SandboxExecutor(
            default_timeout_sec=self.settings.sandbox_timeout_sec,
            step_schema=self.settings.step_schema,
        )

    def _format_build_payload(
        self,
        *,
        session_id: str,
        version_id: str,
        parent_version_id: str | None,
        name: str,
        operation: str,
        sketch_id: str | None = None,
        result: SandboxResult,
        committed_artifacts: dict[str, str],
        exported_files: dict[str, str],
    ) -> dict[str, Any]:
        return {
            "session_id": session_id,
            "version_id": version_id,
            "parent_version_id": parent_version_id,
            "name": name,
            "operation": operation,
            "sketch_id": sketch_id,
            "status": result.status,
            "failure_stage": result.failure_stage,
            "failing_step": result.failing_step,
            "failing_line": result.failing_line,
            "error_type": result.error_type,
            "error_message": result.error_message,
            "traceback_excerpt": result.traceback_excerpt,
            "feature_error": result.feature_error,
            "audit_errors": result.audit_errors,
            "params_meta": result.params_meta,
            "resolved_params": result.resolved_params,
            "timeline_steps": result.timeline_steps,
            "inspect_report": result.inspect_report,
            "spec_alignment": result.spec_alignment,
            "topology_summary": result.topology_summary,
            "verify_passed": result.verify_passed,
            "artifacts": committed_artifacts,
            "exported_files": exported_files,
            "warnings": result.warnings,
            "duration_ms": result.duration_ms,
        }

    def build_cad_model(
        self,
        *,
        code: str | None = None,
        script_path: str | None = None,
        name: str = "part",
        session_id: str | None = None,
        parent_version_id: str | None = None,
        params_override: dict[str, Any] | None = None,
        disabled_steps: list[str] | None = None,
        design_spec: dict[str, Any] | None = None,
        step_schema: str | None = None,
        sketch_id: str | None = None,
        export_dir: str | None = None,
    ) -> dict[str, Any]:
        if bool(code) == bool(script_path):
            raise ValueError("Provide exactly one of 'code' or 'script_path'.")
        if script_path is not None:
            src_file = Path(script_path).resolve()
            if not src_file.is_file():
                raise FileNotFoundError(f"Script file not found: {src_file}")
            source_code = src_file.read_text(encoding="utf-8")
        else:
            assert code is not None
            source_code = code

        if session_id is None:
            session = self.repo.create_session(title=name)
            active_session_id = session.id
        else:
            if self.repo.get_session(session_id) is None:
                raise KeyError(f"Session not found: {session_id}")
            active_session_id = session_id

        effective_sketch_id = sketch_id
        if effective_sketch_id is None and session_id is not None and parent_version_id is not None:
            parent_ver = self.repo.get_version(session_id, parent_version_id)
            if parent_ver is not None:
                effective_sketch_id = parent_ver.sketch_id

        sketch_json_path: Path | None = None
        if effective_sketch_id is not None:
            sketch_json_path = self.sketches.get_sketch_json_path(effective_sketch_id)
            if sketch_json_path is None:
                raise KeyError(f"Sketch not found: {effective_sketch_id}")

        version_id = uuid.uuid4().hex[:12]
        attempt_dir = self.artifacts.attempt_dir(active_session_id, version_id, "build")
        result = self.sandbox.run_script(
            source_code,
            attempt_dir,
            params_override=params_override,
            disabled_steps=disabled_steps,
            design_spec=design_spec,
            step_schema=step_schema or self.settings.step_schema,
            sketch_json_path=sketch_json_path,
            export_artifacts=True,
            enforce_contract=True,
        )

        committed_script, committed_artifacts = self.artifacts.commit_version_files(
            session_id=active_session_id,
            version_id=version_id,
            script_code=source_code,
            design_spec=design_spec or {},
            params_meta=result.params_meta,
            resolved_params=result.resolved_params,
            inspect_report=result.inspect_report or {},
            source_artifacts=result.artifacts,
        )
        self.repo.save_version(
            version_id=version_id,
            session_id=active_session_id,
            parent_version_id=parent_version_id,
            name=name,
            operation="build",
            status=result.status,
            error_message=result.error_message,
            script_path=committed_script,
            sketch_id=effective_sketch_id,
            design_spec=design_spec or {},
            params_meta=result.params_meta,
            resolved_params=result.resolved_params,
            timeline_steps=result.timeline_steps,
            inspect_report=result.inspect_report or {},
            spec_alignment=result.spec_alignment or {},
            artifacts=committed_artifacts,
            warnings=result.warnings,
        )
        exported_files = (
            _copy_to_export_dir(committed_artifacts, export_dir)
            if result.status == "ok"
            else {}
        )
        return self._format_build_payload(
            session_id=active_session_id,
            version_id=version_id,
            parent_version_id=parent_version_id,
            name=name,
            operation="build",
            sketch_id=effective_sketch_id,
            result=result,
            committed_artifacts=committed_artifacts,
            exported_files=exported_files,
        )

    def recalculate_params(
        self,
        *,
        session_id: str,
        version_id: str,
        params_override: dict[str, Any],
        disabled_steps: list[str] | None = None,
        export_dir: str | None = None,
    ) -> dict[str, Any]:
        parent = self.repo.get_version(session_id, version_id)
        if parent is None:
            raise KeyError(f"Version not found: {session_id}/{version_id}")
        script_file = self.artifacts.get_artifact_path(session_id, version_id, "script")
        if script_file is None:
            raise FileNotFoundError(f"Script artifact missing for {session_id}/{version_id}")

        source_code = script_file.read_text(encoding="utf-8")
        merged_override = {**parent.resolved_params, **params_override}
        sketch_json_path: Path | None = None
        if parent.sketch_id:
            sketch_json_path = self.sketches.get_sketch_json_path(parent.sketch_id)
            if sketch_json_path is None:
                raise KeyError(f"Sketch referenced by parent version not found: {parent.sketch_id}")

        new_version_id = uuid.uuid4().hex[:12]
        attempt_dir = self.artifacts.attempt_dir(session_id, new_version_id, "recalc")
        result = self.sandbox.run_script(
            source_code,
            attempt_dir,
            params_override=merged_override,
            disabled_steps=disabled_steps,
            design_spec=(
                {
                    k: parent.design_spec[k]
                    for k in ("allowed_interference_pairs", "allowed_overlap_mm3")
                    if k in (parent.design_spec or {})
                }
                or None
            ),
            step_schema=self.settings.step_schema,
            sketch_json_path=sketch_json_path,
            export_artifacts=True,
            enforce_contract=True,
        )
        committed_script, committed_artifacts = self.artifacts.commit_version_files(
            session_id=session_id,
            version_id=new_version_id,
            script_code=source_code,
            design_spec=parent.design_spec,
            params_meta=result.params_meta,
            resolved_params=result.resolved_params,
            inspect_report=result.inspect_report or {},
            source_artifacts=result.artifacts,
        )
        self.repo.save_version(
            version_id=new_version_id,
            session_id=session_id,
            parent_version_id=version_id,
            name=parent.name,
            operation="recalculate_params",
            status=result.status,
            error_message=result.error_message,
            script_path=committed_script,
            sketch_id=parent.sketch_id,
            design_spec=parent.design_spec,
            params_meta=result.params_meta,
            resolved_params=result.resolved_params,
            timeline_steps=result.timeline_steps,
            inspect_report=result.inspect_report or {},
            spec_alignment=result.spec_alignment or {},
            artifacts=committed_artifacts,
            warnings=result.warnings,
        )
        exported_files = (
            _copy_to_export_dir(committed_artifacts, export_dir)
            if result.status == "ok"
            else {}
        )
        return self._format_build_payload(
            session_id=session_id,
            version_id=new_version_id,
            parent_version_id=version_id,
            name=parent.name,
            operation="recalculate_params",
            sketch_id=parent.sketch_id,
            result=result,
            committed_artifacts=committed_artifacts,
            exported_files=exported_files,
        )

    def inspect_step_file(self, *, step_path: str) -> dict[str, Any]:
        with tempfile.TemporaryDirectory(prefix="aicad_step_inspect_") as tmp:
            return self.sandbox.inspect_step(Path(step_path), work_dir=Path(tmp))

    def audit_cad_script(self, *, code: str, enforce_contract: bool = True) -> dict[str, Any]:
        return asdict(audit_script(code, enforce_contract=enforce_contract))

    def list_models(
        self,
        *,
        session_id: str | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        if session_id is not None:
            session = self.repo.get_session(session_id)
            if session is None:
                raise KeyError(f"Session not found: {session_id}")
            return {
                "session_id": session.id,
                "title": session.title,
                "versions": [
                    {
                        "version_id": v.id,
                        "version_index": v.version_index,
                        "parent_version_id": v.parent_version_id,
                        "name": v.name,
                        "operation": v.operation,
                        "status": v.status,
                        "bbox": (v.inspect_report or {}).get("bbox"),
                        "artifacts": v.artifacts,
                        "created_at": v.created_at.isoformat(),
                    }
                    for v in session.versions
                ],
            }

        sessions = self.repo.list_sessions(limit=limit)
        return {
            "sessions": [
                {
                    "session_id": s.id,
                    "title": s.title,
                    "version_count": len(s.versions),
                    "latest_version": (
                        {
                            "version_id": s.versions[-1].id,
                            "status": s.versions[-1].status,
                            "bbox": (s.versions[-1].inspect_report or {}).get("bbox"),
                            "artifacts": s.versions[-1].artifacts,
                        }
                        if s.versions
                        else None
                    ),
                    "updated_at": s.updated_at.isoformat(),
                }
                for s in sessions
            ]
        }

    def get_model(
        self,
        *,
        session_id: str,
        version_id: str,
        include_script: bool = False,
    ) -> dict[str, Any]:
        version = self.repo.get_version(session_id, version_id)
        if version is None:
            raise KeyError(f"Version not found: {session_id}/{version_id}")
        payload = version.model_dump(mode="json")
        if include_script:
            script_file = self.artifacts.get_artifact_path(session_id, version_id, "script")
            payload["script_code"] = (
                script_file.read_text(encoding="utf-8") if script_file is not None else None
            )
        return payload

    def _resolve_step_target(
        self,
        session_id: str | None,
        version_id: str | None,
        step_path: str | None,
    ) -> tuple[Path, str, Path]:
        has_ver = bool(session_id) or bool(version_id)
        has_step = bool(step_path)
        if has_ver == has_step:
            raise ValueError("Provide either ('session_id' + 'version_id') or 'step_path'.")
        if has_ver:
            if not (session_id and version_id):
                raise ValueError("Both 'session_id' and 'version_id' are required together.")
            version = self.repo.get_version(session_id, version_id)
            if version is None:
                raise KeyError(f"Version not found: {session_id}/{version_id}")
            step_file = self.artifacts.get_artifact_path(session_id, version_id, "step")
            if step_file is None:
                raise FileNotFoundError(f"STEP artifact missing for {session_id}/{version_id}")
            view_out = self.artifacts.version_dir(session_id, version_id) / "views"
            return step_file, version.name, view_out

        assert step_path is not None
        resolved = Path(step_path).resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"STEP file not found: {resolved}")
        return resolved, resolved.stem, resolved.parent / "views"

    def render_views(
        self,
        *,
        session_id: str | None = None,
        version_id: str | None = None,
        step_path: str | None = None,
        views: list[str] | None = None,
        mode: str = "shaded",
        section: dict[str, Any] | None = None,
        width: int = 640,
        height: int = 480,
        output_dir: str | None = None,
        save_individual: bool = True,
    ) -> dict[str, Any]:
        step_file, label_name, default_out = self._resolve_step_target(
            session_id, version_id, step_path
        )
        target_out = Path(output_dir).resolve() if output_dir else default_out
        with tempfile.TemporaryDirectory(prefix="aicad_render_") as tmp:
            res = self.sandbox.render_views(
                step_file,
                target_out,
                Path(tmp),
                name=label_name,
                views=views,
                mode=mode,
                section=section,
                width=width,
                height=height,
                save_individual=save_individual,
            )
        if session_id is not None:
            res["session_id"] = session_id
            res["version_id"] = version_id
        return res

    def check_dfm(
        self,
        *,
        session_id: str | None = None,
        version_id: str | None = None,
        step_path: str | None = None,
        process: str = "general",
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        step_file, _label_name, _default_out = self._resolve_step_target(
            session_id, version_id, step_path
        )
        with tempfile.TemporaryDirectory(prefix="aicad_dfm_") as tmp:
            res = self.sandbox.check_dfm(
                step_file,
                Path(tmp),
                process=process,
                options=options,
            )
        if session_id is not None:
            res["session_id"] = session_id
            res["version_id"] = version_id
        return res

    def query_topology(
        self,
        *,
        session_id: str | None = None,
        version_id: str | None = None,
        topology_map_path: str | None = None,
        element_id: str | None = None,
        step_name: str | None = None,
        surface_type: str | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        has_ver = bool(session_id) or bool(version_id)
        has_path = bool(topology_map_path)
        if has_ver == has_path:
            raise ValueError(
                "Provide either ('session_id' + 'version_id') or 'topology_map_path'."
            )
        if has_ver:
            if not (session_id and version_id):
                raise ValueError("Both 'session_id' and 'version_id' are required together.")
            topo_file = self.artifacts.get_artifact_path(session_id, version_id, "topology_map")
            if topo_file is None:
                raise FileNotFoundError(
                    f"topology_map.json missing for {session_id}/{version_id}"
                )
        else:
            assert topology_map_path is not None
            topo_file = Path(topology_map_path).resolve()
            if not topo_file.is_file():
                raise FileNotFoundError(f"topology_map.json not found: {topo_file}")

        topo = json.loads(topo_file.read_text(encoding="utf-8"))
        faces_by_id = {f["id"]: f for f in topo.get("faces") or []}
        edges_by_id = {e["id"]: e for e in topo.get("edges") or []}
        params_meta = topo.get("params") or {}

        if element_id:
            target = element_id.strip().upper()
            if target in faces_by_id:
                face = faces_by_id[target]
                made_by = face.get("made_by") or {}
                related_params = {
                    k: params_meta[k]
                    for k in (made_by.get("params_used") or [])
                    if k in params_meta
                }
                enriched_loops = []
                for loop in face.get("inner_loops") or []:
                    wall_steps: list[str] = []
                    for afid in loop.get("adjacent_face_ids") or []:
                        af = faces_by_id.get(afid)
                        astep = (af or {}).get("made_by", {}).get("step") if af else None
                        if astep and astep not in wall_steps:
                            wall_steps.append(astep)
                    enriched_loops.append({**loop, "wall_steps": wall_steps})
                return {
                    "status": "ok",
                    "kind": "face",
                    "element": face,
                    "made_by": made_by or None,
                    "related_params": related_params,
                    "inner_loops": enriched_loops,
                }
            if target in edges_by_id:
                edge = edges_by_id[target]
                made_by = edge.get("made_by") or {}
                related_params = {
                    k: params_meta[k]
                    for k in (made_by.get("params_used") or [])
                    if k in params_meta
                }
                adj_faces = [
                    {
                        "id": fid,
                        "surface_type": faces_by_id[fid]["surface_type"],
                        "made_by_step": (faces_by_id[fid].get("made_by") or {}).get("step"),
                    }
                    for fid in (edge.get("adjacent_face_ids") or [])
                    if fid in faces_by_id
                ]
                return {
                    "status": "ok",
                    "kind": "edge",
                    "element": edge,
                    "made_by": made_by or None,
                    "related_params": related_params,
                    "adjacent_faces": adj_faces,
                }
            raise KeyError(f"Topology element not found: {element_id!r}")

        if step_name or surface_type:
            matched_faces = []
            for f in topo.get("faces") or []:
                mb = f.get("made_by") or {}
                if (
                    step_name
                    and step_name not in (mb.get("modified_by") or [])
                    and mb.get("step") != step_name
                ):
                    continue
                if surface_type and f.get("surface_type") != surface_type:
                    continue
                matched_faces.append(f)
            matched_edges = []
            if step_name and not surface_type:
                for e in topo.get("edges") or []:
                    mb = e.get("made_by") or {}
                    if step_name in (mb.get("modified_by") or []) or mb.get("step") == step_name:
                        matched_edges.append(e)
            return {
                "status": "ok",
                "summary": topo.get("summary"),
                "matched_face_count": len(matched_faces),
                "matched_edge_count": len(matched_edges),
                "faces": matched_faces[:limit],
                "edges": matched_edges[:limit],
            }

        return {
            "status": "ok",
            "summary": topo.get("summary"),
            "parts": topo.get("parts"),
            "steps": topo.get("steps"),
            "params": params_meta,
        }


    def parse_2d_sketch(
        self,
        *,
        file_path: str,
        layers: list[str] | None = None,
        unit_override: str | None = None,
        scale: float | None = None,
        target_width_mm: float | None = None,
        snap_tolerance_mm: float = 0.05,
        include_segments: bool = False,
        output_dir: str | None = None,
    ) -> dict[str, Any]:
        result = parse_vector_sketch(
            Path(file_path),
            store=self.sketches,
            layers=layers,
            unit_override=unit_override,
            scale=scale,
            target_width_mm=target_width_mm,
            snap_tolerance_mm=snap_tolerance_mm,
            include_segments=include_segments,
        )
        if output_dir:
            target = Path(output_dir).resolve()
            target.mkdir(parents=True, exist_ok=True)
            exported: dict[str, str] = {}
            for key, dst_name in (
                ("preview_png_path", "sketch_preview.png"),
                ("sketch_json_path", "sketch.json"),
            ):
                src_p = Path(result[key])
                if src_p.is_file():
                    dst_p = target / dst_name
                    if src_p.resolve() != dst_p.resolve():
                        shutil.copy2(src_p, dst_p)
                    exported[key] = str(dst_p)
            result["exported_files"] = exported
        return result


def _call_tool(service: CADToolService, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "build_cad_model":
            data = service.build_cad_model(**arguments)
        elif name == "recalculate_params":
            data = service.recalculate_params(**arguments)
        elif name == "inspect_step_file":
            data = service.inspect_step_file(**arguments)
        elif name == "audit_cad_script":
            data = service.audit_cad_script(**arguments)
        elif name == "list_models":
            data = service.list_models(**arguments)
        elif name == "get_model":
            data = service.get_model(**arguments)
        elif name == "render_views":
            data = service.render_views(**arguments)
        elif name == "check_dfm":
            data = service.check_dfm(**arguments)
        elif name == "query_topology":
            data = service.query_topology(**arguments)
        elif name == "parse_2d_sketch":
            data = service.parse_2d_sketch(**arguments)
        else:
            return {
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
                "isError": True,
            }
        return {
            "content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}],
            "isError": False,
        }
    except Exception as exc:
        return {
            "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
            "isError": True,
        }


def handle_request(service: CADToolService, request: dict[str, Any]) -> dict[str, Any] | None:
    req_id = request.get("id")
    method = request.get("method")
    params = request.get("params") or {}

    if method == "notifications/initialized" or req_id is None:
        return None
    if method == "initialize":
        proto = params.get("protocolVersion") or PROTOCOL_FALLBACK
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "ai-cad", "version": "0.2.0"},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}
    if method == "resources/templates/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resourceTemplates": []}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}
    if method == "logging/setLevel":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            result = {
                "content": [{"type": "text", "text": "Tool arguments must be a JSON object."}],
                "isError": True,
            }
        else:
            result = _call_tool(service, tool_name, arguments)
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> int:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)

    try:
        service = CADToolService(Settings())
    except Exception as exc:
        print(f"Failed to initialize CADToolService: {exc}", file=sys.stderr, flush=True)
        return 1

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            print(json.dumps(err, ensure_ascii=False), flush=True)
            continue

        if not isinstance(payload, dict):
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid Request"},
            }
            print(json.dumps(err, ensure_ascii=False), flush=True)
            continue

        response = handle_request(service, payload)
        if response is not None:
            print(json.dumps(response, ensure_ascii=False), flush=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
