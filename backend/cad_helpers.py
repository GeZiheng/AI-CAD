"""Convenience top-level alias for LLM-generated scripts (`import cad_helpers as ch`)."""

from cad_runtime.helpers import (
    OVER_CUT_MM,
    FeatureOperationError,
    bolt_circle_points,
    check_interference,
    edges_parallel_to,
    ensure_assembly,
    ensure_single_solid,
    extreme_face,
    faces_by_normal,
    make_assembly,
    make_counterbore_tools,
    make_through_hole_tool,
    rect_pattern_points,
    safe_chamfer,
    safe_fillet,
    tag_part,
)

__all__ = [
    "OVER_CUT_MM",
    "FeatureOperationError",
    "bolt_circle_points",
    "check_interference",
    "edges_parallel_to",
    "ensure_assembly",
    "ensure_single_solid",
    "extreme_face",
    "faces_by_normal",
    "make_assembly",
    "make_counterbore_tools",
    "make_through_hole_tool",
    "rect_pattern_points",
    "safe_chamfer",
    "safe_fillet",
    "tag_part",
]
