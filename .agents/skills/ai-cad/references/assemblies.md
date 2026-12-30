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
4. **Preserve explicit functional RGB colors with materials**: Built-in string material names (e.g. `"alu_g6061_t6"`) may override visual appearance in some downstream viewers; when strict functional color-coding is required (e.g. gray/blue/silver/orange/black), pass a custom `(name, density_kg_m3)` tuple such as `material=("Aluminum_6061_T6", 2700.0)` alongside `color="#2563EB"`.

## 5. Real-Time Mechanism Animation (`ch.attach_animation`)

Whenever an assembly contains **real moving mechanisms** (leadscrews, linear slides, linkages, hinges, grippers, gears, cranks, etc.), attach a kinematic motion clip in `build_part(params)` using **`ch.attach_animation(...)`**. The exporter writes standard glTF 2.0 pivot-node hierarchies and `animations` channels into `model.glb`, so both the solid faces and B-Rep feature edges animate smoothly at 60fps in the local 3D viewer (including live X/Y/Z section clipping) and in any standard glTF viewer.

### API & Track Schema

```python
ch.attach_animation(
    assembly,
    name="motion_cycle",       # clip name shown in the 3D viewer playback bar
    duration=6.0,              # total duration in seconds (optional; defaults to max(times))
    tracks=[
        {
            "target": "leadscrew",                 # leaf part label (str) or list[str]
            "times": [0.0, 3.0, 6.0],              # monotonic timestamps >= 0 (seconds)
            "pivot": [0.0, 0.0, 0.0],              # world pivot at as-built pose (mm)
            "axis": [0.0, 0.0, 1.0],               # world rotation axis (auto-normalized)
            "angles_deg": [0.0, 1080.0, 0.0],      # cumulative delta angles (deg); >60° auto-subdivided
        },
        {
            "target": ["slider", "pin_slider_1"],  # multiple rigid sibling parts can share one track
            "times": [0.0, 3.0, 6.0],
            "translations": [[0, 0, -9.0], [0, 0, 9.0], [0, 0, -9.0]],  # delta [dx, dy, dz] (mm)
        },
        {
            "target": "distal_phalanx_1",
            "times": times,
            "pivot": [b0_x, b0_y, b0_z],           # moving hinge's as-built world position
            "axis": [ax, ay, az],                  # right-hand rotation axis
            "translations": [[bx - b0_x, by - b0_y, bz - b0_z], ...],  # hinge travel delta
            "angles_deg": [gamma_deg - gamma0_deg, ...],               # net world rotation delta
        },
    ],
)
```

### Mandatory Kinematic Rules (Prevent Drift & Backwards Spin)

1. **All transforms are deltas from the as-built pose**: At the as-built state (`s = s0`), `translation = [0, 0, 0]` and `angle_deg = 0.0`. Every moving part (including pins and pads rigidly riding on a link) must be included in a track; stationary frame parts need no track.
2. **Moving hinges use `pivot = P(s0)` + `translations = P(s) - P(s0)` + net world `angles_deg`**: For any part whose pivot moves in space (e.g. a coupler link or distal phalanx riding on a knuckle), set `pivot` to that hinge's world coordinates at `s0`, `translations` to the hinge's world displacement `P(s) - P(s0)`, and `angles_deg` to the part's net world rotation delta around `axis`.
3. **Verify right-hand rotation sign**: A positive `angle_deg` rotates counterclockwise when looking from `+axis` toward the origin (`axis × v` gives the `+90°` direction). Never guess the sign—check `axis × radial_or_axial_vector` explicitly.
4. **Closed-loop linkages require dense sampling**: For nonlinear closed-loop mechanisms (four-bar, slider-crank, adaptive fingers), solve exact kinematics at 24–48 smooth cosine-eased samples across a full closed → open → closed cycle (with brief holds at extremes) so all shared hinge pins remain concentric (`< 1e-3 mm`) throughout the cycle.
5. **Parametric linkage**: Always compute tracks inside `build_part(params)` from `params` (e.g. looping over `n_fingers` or reading `slider_stroke`), so 0-Token `recalculate_params` automatically regenerates matching animations for every new variant.
6. **Multi-turn rotations**: Pass true cumulative angles (e.g., `3240.0°` for 9 leadscrew turns); `attach_animation` automatically subdivides steps `> 60°` and sign-aligns quaternions so glTF SLERP never reverses direction.
