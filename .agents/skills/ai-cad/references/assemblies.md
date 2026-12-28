# Light Assemblies, Fits, AP242 Metadata & Interference Reference

Load this reference when building multi-part mechanical assemblies (bearings, hinges, enclosures + lids, motor + coupling + shaft, fixtures with clamps, gear pairs, etc.).

## 1. Organizing an Assembly with `Code-as-Timeline`

- Build each physical component as its own `step_xx_*` pure function returning a validated `bd.Solid`, tagged with **`ch.tag_part(...)`** (`label`, `color`, `material`).
- Combine components (or nested sub-assemblies) in `build_part(params)` using **`ch.make_assembly([...], label=..., check_interference=True)`**.
- `export_step(..., schema="AP242")` (now default) uses OCCT `STEPCAFControl_Writer` to preserve:
  - Full assembly / sub-assembly hierarchy (`Compound.children` + relative placements);
  - Part & sub-assembly names (`label`);
  - Per-part colors (`color`);
  - Per-part material names & densities (`material`, e.g., `"mild_steel"`, `"alu_g6061_t6"`, `"brass_c360"`, `"stainless_steel_304"`, `"acetal"`, `"nylon"`, or `("Custom_Alloy", 7850.0)`).

```python
import build123d as bd
import cad_helpers as ch

PARAMS = {
    "shaft_dia": {"default": 12.0, "min": 6.0, "max": 40.0, "unit": "mm", "desc": "Shaft OD"},
    "radial_clearance": {"default": 0.15, "min": 0.05, "max": 0.5, "unit": "mm", "desc": "Slip fit radial clearance"},
    "bushing_od": {"default": 20.0, "min": 12.0, "max": 60.0, "unit": "mm", "desc": "Bushing OD"},
    "length": {"default": 24.0, "min": 10.0, "max": 80.0, "unit": "mm", "desc": "Assembly length"},
}

def step_01_shaft(params) -> bd.Solid:
    s = bd.Cylinder(params["shaft_dia"] / 2.0, params["length"] + 8.0)
    return ch.tag_part(
        ch.ensure_single_solid(s),
        label="shaft",
        color="steelblue",
        material="mild_steel",
    )

def step_02_bushing(params) -> bd.Solid:
    bore_r = params["shaft_dia"] / 2.0 + params["radial_clearance"]
    outer = bd.Cylinder(params["bushing_od"] / 2.0, params["length"])
    bore = ch.make_through_hole_tool((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 2.0 * bore_r, params["length"])
    b = ch.ensure_single_solid(outer - bore)
    return ch.tag_part(b, label="bushing", color="goldenrod", material="bronze")

def build_part(params) -> bd.Compound:
    shaft = step_01_shaft(params)
    bushing = step_02_bushing(params)
    return ch.make_assembly([shaft, bushing], label="shaft_bushing_asm", check_interference=True)

def verify(body, params) -> None:
    asm = ch.ensure_assembly(body, expected_solids=2)
    assert asm.is_valid
    rep = ch.check_interference(asm)
    assert rep["passed"], f"Unexpected interference: {rep['overlaps']}"
```

## 2. Standard Mechanical Clearances (When Not Specified by User)

Always record assumed clearances explicitly in your `Assumptions` list!

| Fit Type | Typical Radial / Linear Gap (`mm`) | When to Use |
| :--- | :--- | :--- |
| **Line-to-line contact** | `0.00` (tangent / coplanar) | Mating mounting faces, stacked flanges, ball-to-raceway contact (`overlap_volume == 0`, allowed) |
| **Precision slip / bearing clearance** | `0.05 – 0.15` | Machined shafts in bushings, locating pins, linear guides |
| **General bolted / cover clearance** | `0.20 – 0.30` | Enclosure lid-to-base lip, sheet-metal tabs, CNC clearance holes |
| **FDM 3D-printed moving clearance** | `0.30 – 0.50` | Print-in-place hinges, snap lids, printed shafts/sleeves |
| **Intentional press / interference fit** | Negative (`-0.02` to `-0.05`) | Only when explicitly requested; declare in `allowed_pairs=[("pin", "hub")]` |

## 3. Interference Hard Gate, Anti-Distortion & `design_spec` Verification

- `inspect_shape()` automatically populates `parts` (path, label, volume, bbox, color, material, mass_g) and runs `interference` (OBB SAT broadphase + OCCT proximity/containment prune + exact `BRepAlgoAPI_Common` volume) whenever `solid_count > 1`.
- **Hard Gate in `build_cad_model` / `recalculate_params`**: Whenever unintended solid overlap exceeds `allowed_overlap_mm3` (default `1e-3 mm³`), the runner automatically returns `status="interference_failed"` (`failure_stage="interference"`) and withholds copying files to `export_dir` (diagnostic `artifacts["step"]` is still kept in version storage so `render_views` can inspect the clash).
- **Anti-Distortion Discipline (Mandatory)**:
  1. When `interference_failed` occurs, inspect the clashing pair, overlap volume, and coordinates (and render a section view if needed).
  2. Fix **only** your own modeling/positioning mistakes or unspecified clearance assumptions. **Never** secretly shrink user-specified dimensions, displace fixed interfaces, or deviate from the user's intent just to clear the hard gate.
  3. If the overlap cannot be resolved without violating the user's explicit requirements, **stop immediately and report the exact interference details** so the user can review whether the design dimensions are feasible or explicitly confirm an intentional press/interference fit.
- Surface-to-surface contact (`clearance == 0.0 mm`, overlap volume `<= 1e-3 mm3`) is classified under `touching_pairs` and **passes** zero-interference validation.
- Pass `design_spec={"expected_solid_count": N, "overall_bbox_mm": [X, Y, Z]}` to `build_cad_model` so `spec_alignment` verifies both the exact solid count and zero unintended interference.
- Only when the user explicitly requests a press/interference fit, declare `design_spec={"expected_solid_count": N, "allowed_interference_pairs": [["pin", "housing"]]}` (and/or `check_dfm(process="assembly", options={"allowed_pairs": [["pin", "housing"]]})`).

## 4. `build123d` Assembly Pitfalls to Avoid

1. **Tag after boolean / fillet operations**: Boolean ops (`+`, `-`, `&`) return a new `Solid` without copying `.label` / `.color` / `.material`. Call `ch.tag_part(...)` after finishing a part's features (note: `ch.safe_fillet` and `ch.safe_chamfer` do preserve metadata).
2. **Never mutate a shared child instance**: If placing multiple identical parts (e.g., 8 bearing balls or 4 bolts), construct/move each occurrence cleanly (`bd.Pos(x, y, z) * ball` and tag each or let the inspector deduplicate sibling paths as `ball`, `ball#2`, ...).
3. **Inspect with section views**: For concentric or enclosed assemblies (bearings, housings with internal gears/shafts), call `render_views(..., views=["iso", "front", "section_y", "section_x"])` so internal clearances and seating are visually verified.
