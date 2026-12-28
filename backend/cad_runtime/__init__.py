"""Pure geometry runtime package (must stay decoupled from FastAPI/LLM/DB)."""

from cad_runtime.helpers import (
    OVER_CUT_MM,
    FeatureOperationError,
    bolt_circle_points,
    edges_parallel_to,
    ensure_single_solid,
    extreme_face,
    faces_by_normal,
    make_counterbore_tools,
    make_through_hole_tool,
    rect_pattern_points,
    safe_chamfer,
    safe_fillet,
)
from cad_runtime.inspect_dfm import check_dfm, check_spec_alignment, inspect_shape
from cad_runtime.render_hlr import render_shape_views
from cad_runtime.tessellate import export_glb, export_step, export_stl, unify_and_validate

__all__ = [
    "OVER_CUT_MM",
    "FeatureOperationError",
    "bolt_circle_points",
    "check_dfm",
    "check_spec_alignment",
    "edges_parallel_to",
    "ensure_single_solid",
    "export_glb",
    "export_step",
    "export_stl",
    "extreme_face",
    "faces_by_normal",
    "inspect_shape",
    "make_counterbore_tools",
    "make_through_hole_tool",
    "rect_pattern_points",
    "render_shape_views",
    "safe_chamfer",
    "safe_fillet",
    "unify_and_validate",
]
