# 2D Vector Sketch-to-CAD Reference (DXF / SVG -> 3D B-Rep)

Use this workflow whenever the user provides a `.dxf` or `.svg` 2D vector sketch/profile and asks to build a 3D parametric CAD part.

## 1. Parse & Visually Verify the 2D Sketch First

Call `parse_2d_sketch(file_path=...)` before writing any 3D script:

- **Units**:
  - DXF reads `$INSUNITS` automatically. If `warnings` contains `dxf_unitless`, confirm units with the user (or pass `unit_override="inch"` / `scale=...`).
  - SVG converts physical units (`mm`/`cm`/`in`) or falls back to 96 DPI `px` / `viewBox`. If the user specifies a physical overall width (e.g. "120 mm wide"), re-call with `target_width_mm=120`.
- **Layers & Dirty Geometry**:
  - Check `available_layers`, `ignored_entity_counts`, and `open_chains`.
  - If title blocks, centerlines, or reference geometry pollute the profiles, re-call `parse_2d_sketch` with `layers=["OUTLINE", ...]`.
  - If `open_chains` shows tiny endpoint gaps (e.g. `endpoint_gap_mm <= 0.2`), re-call with a slightly larger `snap_tolerance_mm` (e.g. `0.2`), never blindly guessing missing geometry.
- **Inspect the Annotated Preview**:
  - Call `read_file` on `preview_png_path` to visually verify which ID is the outer contour (`Profile_A`, `Profile_B`, ...), which IDs are inner cutouts (`Hole_A1`, ...), and whether any purple `Open_*` chains indicate broken geometry.

## 2. Dual-Track 3D Strategy (Parametric vs. Exact Profile Injection)

- **Track 1 — Simple Regular Shapes (Prefer Parametric `PARAMS`)**:
  - When all profiles are simple recognized `feature.kind` shapes (`rectangle`, `circle`, `rounded_rectangle`, `slot`) and the user wants editable dimensions (e.g. changing plate width or hole diameter via sliders), read the exact dimensions from `parse_2d_sketch` and author clean parametric `PARAMS` + `build123d` features.
- **Track 2 — Complex / Custom Profiles (Use `sketch_id` Read-Only Sandbox Injection)**:
  - For curved flanges, gears, cams, splines, Bezier contours, or drawings with many features, pass `sketch_id` to `build_cad_model(..., sketch_id="<sketch_id>")`.
  - Inside the sandboxed `Code-as-Timeline` script, never call `open()` or import `ezdxf`/`svgpathtools`; consume exact analytic OCCT geometry via `cad_helpers`:
    - `ch.sketch_profile_ids() -> list[str]`
    - `ch.sketch_profile_info(profile_id) -> dict` (`bbox`, `area_mm2`, `hole_ids`, `feature`, `role`)
    - `ch.sketch_wire(profile_id, plane="XY", offset=0.0, scale=1.0, center=(0.0, 0.0), origin=None) -> bd.Wire`
    - `ch.sketch_face(profile_id, holes=None, auto_holes=True, plane="XY", offset=0.0, scale=1.0, center=(0.0, 0.0), origin=None) -> bd.Face`
  - **Centering tip**: pass `origin=tuple(ch.sketch_profile_info("Profile_A")["bbox"]["center"])` to shift the entire 2D sketch (outer contour + all holes together) cleanly to CAD origin `(0, 0, 0)`.
  - **`PARAMS` still drive 3D dimensions** (extrusion thickness, boss heights, counterbores, chamfers, fillets, uniform `profile_scale`), and `recalculate_params` automatically preserves `sketch_id` for 0-Token slider updates!

## 3. Minimal Code-as-Timeline Example (`sketch_id` Track)

```python
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "thickness": {"default": 8.0, "min": 2.0, "max": 40.0, "unit": "mm", "desc": "Extrusion thickness"},
    "profile_scale": {"default": 1.0, "min": 0.5, "max": 2.0, "unit": "mm", "desc": "Uniform XY scale"},
    "top_chamfer": {"default": 0.8, "min": 0.2, "max": 3.0, "unit": "mm", "desc": "Top perimeter chamfer"},
}


def step_01_base_extrude(params: dict) -> bd.Solid:
    """Extrude outer DXF/SVG Profile_A with all detected inner holes along +Z."""
    info = ch.sketch_profile_info("Profile_A")
    origin = tuple(info["bbox"]["center"])
    face = ch.sketch_face(
        "Profile_A",
        auto_holes=True,
        plane="XY",
        scale=params["profile_scale"],
        origin=origin,
    )
    return ch.ensure_single_solid(bd.extrude(face, params["thickness"]))


def step_02_top_chamfer(body: bd.Solid, params: dict) -> bd.Solid:
    """Chamfer top outer edges."""
    top_face = ch.extreme_face(body, "Z", "max")
    return ch.safe_chamfer(body, list(top_face.outer_wire().edges()), params["top_chamfer"], "top_chamfer")


def build_part(params: dict, disabled_steps: set[str] | None = None) -> bd.Solid:
    disabled = disabled_steps or set()
    body = step_01_base_extrude(params)
    if "step_02_top_chamfer" not in disabled:
        body = step_02_top_chamfer(body, params)
    return ch.ensure_single_solid(body)


def verify(body: bd.Solid, params: dict) -> None:
    solid = ch.ensure_single_solid(body)
    assert solid.is_valid and solid.volume > 0
    info = ch.sketch_profile_info("Profile_A")
    scale = params["profile_scale"]
    bb = solid.bounding_box()
    assert abs((bb.max.X - bb.min.X) - info["bbox"]["size"][0] * scale) < 0.1
    assert abs((bb.max.Y - bb.min.Y) - info["bbox"]["size"][1] * scale) < 0.1
    assert abs((bb.max.Z - bb.min.Z) - params["thickness"]) < 0.05
```

## 4. HLR Verification

After building the 3D part, call `render_views(views=["iso", "top", "front", "right"], mode="both")` and inspect both the shaded views and the `top` HLR 2D projection against `preview.png` to confirm every hole, boss, and cutout aligns with the source vector drawing.
