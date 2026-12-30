# `build123d` + `cad_helpers` Quick Reference

## Allowed Imports in Sandbox
```python
import math
import build123d as bd
import cad_helpers as ch
```
Forbidden in sandbox: `os`, `sys`, `subprocess`, `pathlib`, `open()`, `eval()`, `exec()`, dunder attributes, and raw `.faces()[i]` / `.edges()[j]` subscripts.

## Code-as-Timeline Skeleton
```python
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "length": {"default": 80.0, "min": 20.0, "max": 200.0, "unit": "mm", "desc": "Length"},
    "width": {"default": 50.0, "min": 20.0, "max": 200.0, "unit": "mm", "desc": "Width"},
    "thickness": {"default": 8.0, "min": 2.0, "max": 40.0, "unit": "mm", "desc": "Thickness"},
}

def step_01_base(params):
    return ch.ensure_single_solid(
        bd.Pos(0, 0, params["thickness"] / 2.0)
        * bd.Box(params["length"], params["width"], params["thickness"])
    )

def build_part(params):
    body = step_01_base(params)
    return ch.ensure_single_solid(body)

def verify(body, params):
    assert len(body.solids()) == 1
    assert body.is_valid and body.volume > 0
    bbox = body.bounding_box()
    assert abs(bbox.size.X - params["length"]) < 1e-4
```

## `cad_helpers` (`ch`) Helpers
- `ch.ensure_single_solid(shape) -> bd.Solid`
- `ch.tag_part(shape, *, label, color=None, material=None, density_kg_m3=None) -> bd.Shape`
- `ch.ensure_assembly(shape, *, expected_solids=None) -> bd.Compound`
- `ch.make_assembly(parts, *, label="assembly", check_interference=False, allowed_overlap_mm3=1e-3, allowed_pairs=None) -> bd.Compound`
- `ch.attach_animation(shape, *, name, tracks, duration=None) -> bd.Shape` (glTF 2.0 60fps rigid-body mechanism animation for GLB & local 3D preview)
- `ch.check_interference(shape, *, allowed_overlap_mm3=1e-3, allowed_pairs=None) -> dict`
- `ch.faces_by_normal(shape, direction=(0, 0, 1), tol_deg=2.0) -> list[bd.Face]`
- `ch.extreme_face(shape, axis="Z", highest=True) -> bd.Face`
- `ch.edges_parallel_to(shape, axis="Z", x=None, y=None, z=None, abs_x=None, abs_y=None, abs_z=None, tol=1e-3)`
- `ch.make_through_hole_tool(center, axis_dir, diameter, length, overcut=0.2) -> bd.Solid`
- `ch.make_counterbore_tools(surface_point, inward_dir, through_dia, total_thickness, cbore_dia, cbore_depth, overcut=0.2) -> list[bd.Solid]`
- `ch.bolt_circle_points(radius, count, start_angle_deg=0.0, center=(0.0, 0.0))`
- `ch.rect_pattern_points(dx, dy, center=(0.0, 0.0))`
- `ch.safe_fillet(solid, edges, radius, label="") -> bd.Solid` (raises `FeatureOperationError` on failure)
- `ch.safe_chamfer(solid, edges, length, label="") -> bd.Solid` (raises `FeatureOperationError` on failure)

## Pitfalls
- Re-select edges from the **latest** solid after every boolean or fillet operation.
- Use `ch.make_through_hole_tool` / `+0.2 mm` overcut on open faces to avoid coplanar boolean failures.
- `solid.chamfer(length, None, edges)` takes `length2=None` in `build123d` 0.14; prefer `ch.safe_chamfer`.
