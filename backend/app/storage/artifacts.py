"""Local directory layout for versioned CAD scripts, metadata, and exported models."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any


class ArtifactStore:
    """Manages `<data_dir>/sessions/<session_id>/<version_id>/` outputs."""

    _KIND_FILENAMES = {
        "step": "model.step",
        "glb": "model.glb",
        "stl": "model.stl",
        "topology_map": "topology_map.json",
        "script": "script.py",
        "inspect": "inspect.json",
        "params": "params.json",
        "design_spec": "design_spec.json",
    }

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.sessions_root = self.data_dir / "sessions"
        self.sessions_root.mkdir(parents=True, exist_ok=True)

    def version_dir(self, session_id: str, version_id: str) -> Path:
        path = self.sessions_root / session_id / version_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def attempt_dir(self, session_id: str, version_id: str, attempt_label: str) -> Path:
        path = self.version_dir(session_id, version_id) / "attempts" / attempt_label
        path.mkdir(parents=True, exist_ok=True)
        return path

    def commit_version_files(
        self,
        *,
        session_id: str,
        version_id: str,
        script_code: str,
        design_spec: dict[str, Any],
        params_meta: dict[str, Any],
        resolved_params: dict[str, Any],
        inspect_report: dict[str, Any],
        source_artifacts: dict[str, str],
    ) -> tuple[str, dict[str, str]]:
        """Persist final version script, JSON metadata, and copy winning model files."""
        vdir = self.version_dir(session_id, version_id)

        script_path = vdir / "script.py"
        script_path.write_text(script_code, encoding="utf-8")

        spec_path = vdir / "design_spec.json"
        spec_path.write_text(
            json.dumps(design_spec, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        params_path = vdir / "params.json"
        params_path.write_text(
            json.dumps(
                {"meta": params_meta, "resolved": resolved_params},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )

        inspect_path = vdir / "inspect.json"
        inspect_path.write_text(
            json.dumps(inspect_report, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        committed: dict[str, str] = {
            "script": str(script_path),
            "design_spec": str(spec_path),
            "params": str(params_path),
            "inspect": str(inspect_path),
        }
        for kind in ("step", "glb", "stl", "topology_map"):
            src = source_artifacts.get(kind)
            if src and Path(src).exists():
                dst = vdir / self._KIND_FILENAMES[kind]
                if Path(src).resolve() != dst.resolve():
                    shutil.copy2(src, dst)
                committed[kind] = str(dst)

        return str(script_path), committed

    def get_artifact_path(self, session_id: str, version_id: str, kind: str) -> Path | None:
        filename = self._KIND_FILENAMES.get(kind)
        if filename is None:
            return None
        candidate = self.sessions_root / session_id / version_id / filename
        return candidate if candidate.exists() else None
