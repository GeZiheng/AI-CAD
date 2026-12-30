---
name: ai-cad
description: >-
  Parametric mechanical CAD modeling via the local `ai-cad` MCP server
  (`build123d` / OpenCascade B-Rep). Use to generate, edit, parameter-tune,
  inspect, and export mechanical parts to industrial STEP (AP214/AP242), GLB,
  and STL using the Code-as-Timeline contract.
---

# AI CAD Modeling (`ai-cad` MCP)

Build deterministic, parametric mechanical parts (`mm`) using the project's
`ai-cad` MCP server (`build123d` + OpenCascade sandbox + SQLite version store).

## Workflow

1. **Plan mentally (or summarize `Assumptions` first when dimensions are missing)**:
   - Always use millimeters (`mm`), place origin cleanly (e.g. base bottom center `(0, 0, 0)`, `+Z` up), and exploit symmetry.
   - Only apply manufacturing process constraints when the user specifies a process (load the matching `references/process-*.md` file). If no process is specified, **never** add draft angles, tool-radius reliefs, or process clearances unasked.
2. **Write a `Code-as-Timeline` script** (see [references/build123d-and-helpers.md](references/build123d-and-helpers.md)):
   - Top-level `PARAMS` dict (`{"default": ..., "min": ..., "max": ..., "unit": "mm", "desc": ...}`).
   - Ordered `step_01_*`, `step_02_*`, ... pure functions: **base -> bosses / gussets / ribs -> holes / pockets / slots -> patterns -> chamfers / fillets (last)**.
   - `build_part(params)` dispatcher returning `ch.ensure_single_solid(body)` for single parts, or `ch.make_assembly([...], label=..., check_interference=True)` for multi-part light assemblies (load [references/assemblies.md](references/assemblies.md)). When the assembly is a **moving mechanism** (grippers, leadscrew slides, linkages, hinges, gears, cranks, etc.), attach a real kinematic motion clip via **`ch.attach_animation(asm, name=..., duration=..., tracks=...)`** so the exported GLB and local 3D preview play 60fps motion automatically (and stay linked when `PARAMS` change).
   - `verify(body, params) -> None` asserting expected solid count, `body.is_valid`, positive volume, bounding box dimensions, hole diameters/counts, and (for assemblies) `ch.check_interference(body)["passed"]`.
3. **Execute & export via `build_cad_model`** (for `.dxf` / `.svg` 2D vector sketches, first call `parse_2d_sketch` and load [references/sketch-to-cad.md](references/sketch-to-cad.md)):
   - Pass `code`, `name`, optional `sketch_id` (from `parse_2d_sketch` when consuming profiles via `ch.sketch_face` / `ch.sketch_wire`), optional `design_spec` (`{overall_bbox_mm, expected_solid_count, expected_holes}`), and `export_dir` (when the user does not specify a path, default to `D:\Projects\cad_cases\ai_cad\<case_name>`).
   - When modifying an existing part, pass `session_id` + `parent_version_id`; for pure numeric dimension changes, call **`recalculate_params`** directly instead of rewriting code.
4. **Repair loop discipline (<= 3 inner rounds, anti-regression)**:
   - Inspect `status`, `failure_stage`, `failing_step`, `failing_line`, `feature_error`, `spec_alignment`, and `inspect_report`.
   - Fix root geometry causes minimally. Keep track of the highest-scoring valid version (`session_id` / `version_id`); if a repair degrades geometry, stop and report the best valid snapshot plus remaining conflicts.
5. **Outer loop: visual inspection & DFM review (<= 2 rounds)**:
   - Call `render_views` on the compiled version (default `["iso", "front", "top", "right"]`, or add `"section_x"` / `"section_y"` / `mode="hlr"` when checking internal cavities/blind holes) and inspect the returned `contact_sheet` PNG with `read_file` ("看图查布局，代码查数值") to catch flipped faces, floating features, or blocked cutouts.
   - **Only when the user specifies a manufacturing process** (`cnc`, `fdm`, `sheet_metal`), call `check_dfm(process=...)` and fix reported errors honestly (do **not** run process-specific checks or add unrequested draft/reliefs when no process was specified). For multi-part assemblies, you may also call `check_dfm(process="assembly")` or rely on `inspect_report["interference"]` to confirm zero unintended solid overlap.
6. **Verify exported STEP when needed**:
   - Call `inspect_step_file` on the final `.step` path if downstream roundtrip verification is requested.
7. **Auto-open the local `ai-cad` 3D preview page in browser**:
   - Once the final verified model is built/recalculated and exported (unless the user explicitly opts out), automatically run `uv run python -m app.cli open-viewer --session "<session_id>" --version "<version_id>" --agent-mode` from `D:\Projects\AI_CAD\backend` via `run_command(..., IsDaemon=true, WaitMsBeforeAsync=8000)` so Windows Job Object `KILL_ON_JOB_CLOSE` neither kills the browser IPC handoff stub nor kills a cold-launched browser.
   - If it exits `2` (`status == "server_not_running"`), start the local preview server via `run_command(..., CommandLine="uv run python -m app.cli viewer-server --host 127.0.0.1 --port 8765", IsDaemon=true, WaitMsBeforeAsync=500)` from `D:\Projects\AI_CAD\backend` and re-run `uv run python -m app.cli open-viewer --session "<session_id>" --version "<version_id>" --agent-mode --wait-server 10` (`IsDaemon=true, WaitMsBeforeAsync=10000`).
   - Always include a clickable Markdown link `[打开 3D 预览](<url>)` in the final reply (never a bare URL). If starting or opening fails, report the error clearly without invalidating the exported artifacts.

## Hard Constraints (Anti-Hallucination & Blind-Test Isolation)

1. **Never silently drop fillets/chamfers or shrink/alter user dimensions** to pass compilation, DFM, or the assembly interference hard gate—use `ch.safe_fillet` / `ch.safe_chamfer`, fix only genuine modeling bugs, and if interference or a feature conflict is inherent to the user's requested design, **stop and ask the user to verify the design** rather than distorting it.
2. **Numbers come from code & OCCT queries, never visual guesses**: verify bounds, volume, and hole diameters/counts via `verify()` and `inspect_report`.
3. **Report `Assumptions` explicitly** for every dimension or engineering default not specified by the user.
4. **Never use fragile raw topology indexing** (`.faces()[i]`, `.edges()[j]`, `list(...faces())[i]`); use `cad_helpers` semantic selectors (`extreme_face`, `edges_parallel_to`, `faces_by_normal`).
5. **Strict blind-test isolation (new models by default; user-overridable)**: When building a **new standalone model**, never read, list, search, or reference existing cases under `D:\Projects\cad_cases\`, baseline scripts in `backend/tests/`, or prior sessions under `backend/data/sessions/` / `backend/data/ai_cad.db`, and do not call `list_models` or `get_model` to inspect past models unless explicitly requested by the user. Only use `list_models` / `get_model` or read prior artifacts when **modifying, continuing, or rolling back an existing model**, or when the **user explicitly asks to reference or reuse** a previous model/case. Treat `D:\Projects\cad_cases\` strictly as an output directory.

## References (Load Only When Needed)

- `build123d` & `cad_helpers` API quick reference: [references/build123d-and-helpers.md](references/build123d-and-helpers.md)
- 2D vector sketch (DXF / SVG) to 3D workflow: [references/sketch-to-cad.md](references/sketch-to-cad.md)
- Light assemblies, fits, AP242 metadata & interference checking: [references/assemblies.md](references/assemblies.md)
- CNC milling constraints: [references/process-cnc.md](references/process-cnc.md)
- FDM 3D printing constraints: [references/process-fdm.md](references/process-fdm.md)
- Sheet metal constraints: [references/process-sheet-metal.md](references/process-sheet-metal.md)
