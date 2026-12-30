"""Public entrypoints for precise 2D vector sketch (DXF / SVG) parsing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.sketch2d.dxf_parser import parse_dxf_file
from app.sketch2d.preview import render_sketch_preview
from app.sketch2d.store import SketchStore
from app.sketch2d.svg_parser import parse_svg_file
from app.sketch2d.topology import build_sketch_topology

SUPPORTED_VECTOR_EXTENSIONS = frozenset({".dxf", ".svg"})


def _summarize_for_llm(
    sketch_doc: dict[str, Any],
    *,
    include_segments: bool = False,
) -> dict[str, Any]:
    """Return a compact LLM-friendly summary (omitting raw curve point arrays by default)."""
    profiles_out = []
    for p in sketch_doc.get("profiles") or []:
        entry = {k: v for k, v in p.items() if k != "segments"}
        if include_segments:
            entry["segments"] = p["segments"]
        profiles_out.append(entry)

    open_chains_out = []
    for oc in sketch_doc.get("open_chains") or []:
        entry = {k: v for k, v in oc.items() if k != "segments"}
        if include_segments:
            entry["segments"] = oc["segments"]
        open_chains_out.append(entry)

    return {
        "status": "ok",
        "sketch_id": sketch_doc["sketch_id"],
        "format": sketch_doc["format"],
        "source_file": sketch_doc["source_file"],
        "detected_unit": sketch_doc["detected_unit"],
        "unit_source": sketch_doc["unit_source"],
        "effective_scale_to_mm": sketch_doc["effective_scale_to_mm"],
        "available_layers": sketch_doc["available_layers"],
        "layer_entity_counts": sketch_doc["layer_entity_counts"],
        "selected_layers": sketch_doc["selected_layers"],
        "ignored_entity_counts": sketch_doc["ignored_entity_counts"],
        "overall_bbox": sketch_doc["overall_bbox"],
        "summary": sketch_doc["summary"],
        "profiles": profiles_out,
        "open_chains": open_chains_out,
        "sketch_json_path": sketch_doc["sketch_json_path"],
        "preview_png_path": sketch_doc["preview_png_path"],
        "warnings": sketch_doc["warnings"],
    }


def parse_vector_sketch(
    file_path: Path,
    *,
    store: SketchStore | None = None,
    output_dir: Path | None = None,
    layers: list[str] | None = None,
    unit_override: str | None = None,
    scale: float | None = None,
    target_width_mm: float | None = None,
    snap_tolerance_mm: float = 0.05,
    include_segments: bool = False,
) -> dict[str, Any]:
    """Parse a DXF or SVG file, solve nested profile topology, persist & render preview."""
    src = Path(file_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Sketch file not found: {src}")

    ext = src.suffix.lower()
    if ext == ".dxf":
        parsed = parse_dxf_file(
            src,
            layers=layers,
            unit_override=unit_override,
            scale=scale,
        )
    elif ext == ".svg":
        if unit_override is not None:
            raise ValueError(
                "unit_override is only supported for DXF; use scale or target_width_mm for SVG."
            )
        parsed = parse_svg_file(
            src,
            layers=layers,
            scale=scale,
            target_width_mm=target_width_mm,
        )
    else:
        raise ValueError(
            f"Unsupported vector sketch format {ext!r}. "
            f"Supported extensions: {sorted(SUPPORTED_VECTOR_EXTENSIONS)}."
        )

    topo = build_sketch_topology(parsed["segments"], snap_tolerance_mm=snap_tolerance_mm)
    warnings = [*parsed["warnings"], *topo["warnings"]]

    if store is not None:
        sketch_id, target_dir = store.create_sketch_dir()
    else:
        sketch_id = f"sk_{src.stem}"
        target_dir = Path(output_dir).resolve() if output_dir else src.parent / f"{src.stem}_sketch"
        target_dir.mkdir(parents=True, exist_ok=True)

    full_doc: dict[str, Any] = {
        "schema_version": 1,
        "sketch_id": sketch_id,
        "format": parsed["format"],
        "source_file": parsed["source_file"],
        "detected_unit": parsed["detected_unit"],
        "unit_source": parsed["unit_source"],
        "effective_scale_to_mm": parsed["effective_scale_to_mm"],
        "available_layers": parsed["available_layers"],
        "layer_entity_counts": parsed["layer_entity_counts"],
        "selected_layers": parsed["selected_layers"],
        "ignored_entity_counts": parsed["ignored_entity_counts"],
        "overall_bbox": topo["overall_bbox"],
        "summary": topo["summary"],
        "profiles": topo["profiles"],
        "open_chains": topo["open_chains"],
        "warnings": warnings,
    }

    preview_path = render_sketch_preview(full_doc, target_dir / "preview.png")
    full_doc["preview_png_path"] = str(preview_path)

    if store is not None:
        json_path = store.save_sketch(sketch_id, full_doc)
    else:
        import json

        json_path = target_dir / "sketch.json"
        json_path.write_text(json.dumps(full_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    full_doc["sketch_json_path"] = str(json_path)
    return _summarize_for_llm(full_doc, include_segments=include_segments)


__all__ = [
    "SUPPORTED_VECTOR_EXTENSIONS",
    "SketchStore",
    "parse_vector_sketch",
]
