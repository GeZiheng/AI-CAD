"""Local persistence store for parsed 2D vector sketches (`<data_dir>/sketches/<sketch_id>/`)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any


class SketchStore:
    """Manages parsed 2D sketch assets for safe read-only sandbox injection."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.sketches_root = self.data_dir / "sketches"
        self.sketches_root.mkdir(parents=True, exist_ok=True)

    def create_sketch_dir(self, sketch_id: str | None = None) -> tuple[str, Path]:
        sid = sketch_id or f"sk_{uuid.uuid4().hex[:10]}"
        sdir = self.sketches_root / sid
        sdir.mkdir(parents=True, exist_ok=True)
        return sid, sdir

    def save_sketch(
        self,
        sketch_id: str,
        sketch_doc: dict[str, Any],
    ) -> Path:
        sdir = self.sketches_root / sketch_id
        sdir.mkdir(parents=True, exist_ok=True)
        json_path = sdir / "sketch.json"
        json_path.write_text(
            json.dumps(sketch_doc, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return json_path

    def get_sketch_json_path(self, sketch_id: str) -> Path | None:
        candidate = self.sketches_root / sketch_id / "sketch.json"
        return candidate if candidate.is_file() else None

    def load_sketch(self, sketch_id: str) -> dict[str, Any]:
        path = self.get_sketch_json_path(sketch_id)
        if path is None:
            raise KeyError(f"Sketch not found: {sketch_id}")
        return json.loads(path.read_text(encoding="utf-8"))
