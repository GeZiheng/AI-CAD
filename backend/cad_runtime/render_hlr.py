"""OCCT native offscreen shaded/section renderer and pure-CPU HLR 2D projection."""

from __future__ import annotations

import ctypes
import math
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import build123d as bd
import numpy as np
from OCP.AIS import AIS_InteractiveContext, AIS_Shaded, AIS_Shape
from OCP.Aspect import Aspect_DisplayConnection, Aspect_InteriorStyle, Aspect_TOL_SOLID
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Common
from OCP.BRepLib import BRepLib
from OCP.collections import IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher
from OCP.GCPnts import GCPnts_QuasiUniformDeflection
from OCP.GeomAbs import GeomAbs_Line
from OCP.gp import gp_Ax2, gp_Dir, gp_Pln, gp_Pnt
from OCP.Graphic3d import (
    Graphic3d_AspectFillArea3d,
    Graphic3d_Camera,
    Graphic3d_ClipPlane,
    Graphic3d_TypeOfShadingModel,
)
from OCP.HLRAlgo import HLRAlgo_Projector
from OCP.HLRBRep import HLRBRep_Algo, HLRBRep_HLRToShape
from OCP.Image import Image_AlienPixMap
from OCP.OpenGl import OpenGl_GraphicDriver
from OCP.Prs3d import Prs3d_LineAspect
from OCP.Quantity import Quantity_Color, Quantity_TOC_sRGB
from OCP.TCollection import TCollection_AsciiString
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.V3d import V3d_Viewer
from PIL import Image, ImageDraw, ImageFont

DEFAULT_VIEWS: list[str] = ["iso", "front", "top", "right"]

# name -> (eye_dir, up_dir, display_label, auto_clip_axis)
_ViewPreset = tuple[tuple[float, float, float], tuple[float, float, float], str, str | None]
_VIEW_PRESETS: dict[str, _ViewPreset] = {
    "iso": ((1.0, -1.0, 0.75), (0.0, 0.0, 1.0), "ISO", None),
    "iso_back": ((-1.0, 1.0, 0.75), (0.0, 0.0, 1.0), "ISO BACK", None),
    "front": ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0), "FRONT (-Y)", None),
    "back": ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), "BACK (+Y)", None),
    "top": ((0.0, 0.0, 1.0), (0.0, 1.0, 0.0), "TOP (+Z)", None),
    "bottom": ((0.0, 0.0, -1.0), (0.0, -1.0, 0.0), "BOTTOM (-Z)", None),
    "right": ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), "RIGHT (+X)", None),
    "left": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), "LEFT (-X)", None),
    "section_x": ((1.0, -0.85, 0.65), (0.0, 0.0, 1.0), "SECTION X", "x"),
    "section_y": ((0.85, -1.0, 0.65), (0.0, 0.0, 1.0), "SECTION Y", "y"),
    "section_z": ((0.85, -0.85, 1.0), (0.0, 0.0, 1.0), "SECTION Z", "z"),
}

SUPPORTED_VIEW_NAMES: tuple[str, ...] = tuple(_VIEW_PRESETS.keys())
SUPPORTED_MODES: tuple[str, ...] = ("shaded", "hlr", "both")

_AXIS_INDEX = {"x": 0, "y": 1, "z": 2}
_CAP_SRGB = (0.9137, 0.6431, 0.3176)  # #E9A451
_BG_SRGB = (0.9412, 0.9569, 0.9765)   # #F0F4F9
_PART_SRGB = (0.56, 0.67, 0.80)
_EDGE_SRGB = (0.16, 0.20, 0.26)


class OffscreenRenderUnavailable(RuntimeError):
    """Raised when an OpenGL offscreen context cannot be created."""


def _unit(vec: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vec))
    if norm < 1e-12:
        raise ValueError("Zero-length direction vector.")
    return vec / norm


def _camera_basis(
    eye_dir: np.ndarray, up_dir: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    z_axis = _unit(eye_dir)
    x_axis = np.cross(up_dir, z_axis)
    if float(np.linalg.norm(x_axis)) < 1e-9:
        fallback = np.array([0.0, 1.0, 0.0]) if abs(z_axis[1]) < 0.9 else np.array([1.0, 0.0, 0.0])
        x_axis = np.cross(fallback, z_axis)
    x_axis = _unit(x_axis)
    y_axis = _unit(np.cross(z_axis, x_axis))
    return x_axis, y_axis, z_axis


def _resolve_view_specs(
    views: list[str] | None,
    section: dict[str, Any] | None,
    bbox_min: np.ndarray,
    bbox_max: np.ndarray,
) -> list[dict[str, Any]]:
    chosen = list(DEFAULT_VIEWS if not views else views)
    unknown = [v for v in chosen if v not in _VIEW_PRESETS]
    if unknown:
        raise ValueError(
            f"Unknown view preset(s) {unknown}; supported views: {SUPPORTED_VIEW_NAMES}"
        )

    center = 0.5 * (bbox_min + bbox_max)
    sec_axis: str | None = None
    sec_at: float | None = None
    sec_invert = False
    if section:
        sec_axis = str(section.get("axis", "y")).strip().lower()
        if sec_axis not in _AXIS_INDEX:
            raise ValueError(f"Section axis must be 'x', 'y', or 'z', got {sec_axis!r}.")
        if section.get("at") is not None:
            sec_at = float(section["at"])
        sec_invert = bool(section.get("invert", False))

    specs: list[dict[str, Any]] = []
    for vname in chosen:
        eye_raw, up_raw, base_label, auto_axis = _VIEW_PRESETS[vname]
        eye = np.asarray(eye_raw, dtype=float)
        up = np.asarray(up_raw, dtype=float)

        clip_axis: str | None = auto_axis or sec_axis
        clip_at: float | None = None
        clip_invert = False
        label = base_label

        if clip_axis is not None:
            ax_i = _AXIS_INDEX[clip_axis]
            if auto_axis is not None and sec_axis == auto_axis:
                clip_at = sec_at if sec_at is not None else float(center[ax_i])
                clip_invert = sec_invert
            elif auto_axis is not None:
                clip_at = float(center[ax_i])
            else:
                clip_at = sec_at if sec_at is not None else float(center[ax_i])
                clip_invert = sec_invert

            clip_dir = np.zeros(3, dtype=float)
            # Keep the half-space behind the camera so the cut face (-clip_dir) looks at the eye.
            clip_dir[ax_i] = -1.0 if eye[ax_i] >= 0.0 else 1.0
            if clip_invert:
                clip_dir = -clip_dir
                if abs(eye[ax_i]) > 1e-6:
                    eye[ax_i] = -eye[ax_i]

            clip_pt = center.copy()
            clip_pt[ax_i] = clip_at
            if auto_axis is not None:
                label = f"SECTION {clip_axis.upper()}={clip_at:.1f}mm"
            else:
                label = f"{base_label} [CUT {clip_axis.upper()}={clip_at:.1f}]"
        else:
            clip_dir = None
            clip_pt = None

        specs.append(
            {
                "name": vname,
                "label": label,
                "eye_dir": _unit(eye),
                "up_dir": _unit(up),
                "clip_axis": clip_axis,
                "clip_at": clip_at,
                "clip_dir": clip_dir,
                "clip_pt": clip_pt,
            }
        )
    return specs


class _OcctOffscreenCanvas:
    """Hidden-window OCCT OpenGL offscreen renderer supporting capped section planes."""

    def __init__(self, width: int, height: int) -> None:
        self.width = int(width)
        self.height = int(height)
        self._hwnd: int | None = None
        self.driver: Any = None
        self.viewer: Any = None
        self.view: Any = None
        self.context: Any = None
        self.window: Any = None
        self._init_context()

    def _create_window(self) -> Any:
        if sys.platform == "win32":
            from ctypes import wintypes

            from OCP.WNT import WNT_Window

            user32 = ctypes.windll.user32
            user32.CreateWindowExW.restype = wintypes.HWND
            user32.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            ws_popup = 0x80000000
            hwnd = user32.CreateWindowExW(
                0,
                "STATIC",
                "ai-cad-render",
                ws_popup,
                0,
                0,
                self.width,
                self.height,
                None,
                None,
                None,
                None,
            )
            if not hwnd:
                raise OffscreenRenderUnavailable("Windows CreateWindowExW failed for offscreen GL.")
            self._hwnd = hwnd
            capsule_fn = ctypes.pythonapi.PyCapsule_New
            capsule_fn.restype = ctypes.py_object
            capsule_fn.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p]
            win = WNT_Window(capsule_fn(hwnd, None, None))
            win.SetVirtual(True)
            return win

        if sys.platform == "darwin":
            from OCP.Cocoa import Cocoa_Window

            return Cocoa_Window("ai-cad-render", 0, 0, self.width, self.height)

        try:
            from OCP.Xw import Xw_Window

            win = Xw_Window(
                self.driver.GetDisplayConnection(),
                "ai-cad-render",
                0,
                0,
                self.width,
                self.height,
            )
            win.SetVirtual(True)
            return win
        except ImportError:
            from OCP.Aspect import Aspect_NeutralWindow

            win = Aspect_NeutralWindow()
            win.SetSize(self.width, self.height)
            win.SetVirtual(True)
            return win

    def _init_context(self) -> None:
        try:
            if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
                raise OffscreenRenderUnavailable("Linux DISPLAY is not set for X11/GLX OpenGL.")
            dc = Aspect_DisplayConnection()
            drv = OpenGl_GraphicDriver(dc, False)
            opts = drv.ChangeOptions()
            opts.buffersNoSwap = True
            if not drv.InitContext():
                raise OffscreenRenderUnavailable(
                    "OpenGl_GraphicDriver.InitContext() returned False."
                )

            self.driver = drv
            self.window = self._create_window()
            self.viewer = V3d_Viewer(self.driver)
            self.viewer.SetDefaultLights()
            self.viewer.SetLightOn()
            self.view = self.viewer.CreateView()
            self.view.SetWindow(self.window)
            gl_ctx = drv.GetSharedContext()
            if gl_ctx is None or not gl_ctx.IsGlGreaterEqual(2, 1):
                raise OffscreenRenderUnavailable("OpenGL >= 2.1 context unavailable.")
            self.view.SetBackgroundColor(Quantity_Color(*_BG_SRGB, Quantity_TOC_sRGB))
            self.context = AIS_InteractiveContext(self.viewer)
        except OffscreenRenderUnavailable:
            self.close()
            raise
        except Exception as exc:
            self.close()
            raise OffscreenRenderUnavailable(f"OCCT OpenGL init failed: {exc}") from exc

    def display_shape(self, shape: bd.Shape) -> None:
        ais = AIS_Shape(shape.wrapped)
        ais.SetColor(Quantity_Color(*_PART_SRGB, Quantity_TOC_sRGB))
        attrs = ais.Attributes()
        attrs.SetFaceBoundaryDraw(True)
        attrs.SetFaceBoundaryAspect(
            Prs3d_LineAspect(
                Quantity_Color(*_EDGE_SRGB, Quantity_TOC_sRGB),
                Aspect_TOL_SOLID,
                1.5,
            )
        )
        self.context.Display(ais, True)
        self.context.SetDisplayMode(ais, AIS_Shaded, True)

    def render_view(
        self,
        *,
        center: np.ndarray,
        diag: float,
        eye_dir: np.ndarray,
        up_dir: np.ndarray,
        clip_pt: np.ndarray | None,
        clip_dir: np.ndarray | None,
    ) -> Image.Image:
        cam = self.view.Camera()
        cam.SetProjectionType(Graphic3d_Camera.Projection_e.Projection_Orthographic)
        cam.SetAspect(float(self.width) / max(1.0, float(self.height)))

        # Avoid temporary eye/up collinearity when switching from previous view.
        old_up = cam.Up()
        old_up_vec = np.array([old_up.X(), old_up.Y(), old_up.Z()], dtype=float)
        if abs(float(np.dot(eye_dir, old_up_vec))) > 0.98:
            safe_tmp = (
                np.array([1.0, 0.0, 0.0])
                if abs(eye_dir[0]) < 0.9
                else np.array([0.0, 1.0, 0.0])
            )
            cam.SetUp(gp_Dir(*safe_tmp.tolist()))

        dist = max(diag * 3.0, 50.0)
        eye_pt = center + eye_dir * dist
        cam.SetCenter(gp_Pnt(*center.tolist()))
        cam.SetEye(gp_Pnt(*eye_pt.tolist()))
        cam.SetUp(gp_Dir(*up_dir.tolist()))

        clip_plane = None
        if clip_pt is not None and clip_dir is not None:
            clip_plane = Graphic3d_ClipPlane(
                gp_Pln(gp_Pnt(*clip_pt.tolist()), gp_Dir(*clip_dir.tolist()))
            )
            clip_plane.SetOn(True)
            clip_plane.SetCapping(True)
            clip_plane.SetUseObjectMaterial(False)
            capping_asp = Graphic3d_AspectFillArea3d()
            capping_asp.SetInteriorStyle(Aspect_InteriorStyle.Aspect_IS_SOLID)
            capping_asp.SetShadingModel(Graphic3d_TypeOfShadingModel.Graphic3d_TypeOfShadingModel_Unlit)
            capping_asp.SetInteriorColor(Quantity_Color(*_CAP_SRGB, Quantity_TOC_sRGB))
            clip_plane.SetCappingAspect(capping_asp)
            self.view.AddClipPlane(clip_plane)

        try:
            self.view.FitAll(0.12, False)
            self.view.ZFitAll(1.5)
            pixmap = Image_AlienPixMap()
            if not self.view.ToPixMap(pixmap, self.width, self.height):
                raise RuntimeError("OCCT V3d_View.ToPixMap failed.")
            with tempfile.NamedTemporaryFile(
                prefix="aicad_pix_", suffix=".png", delete=False
            ) as tf:
                tmp_path = Path(tf.name)
            try:
                if not pixmap.Save(TCollection_AsciiString(str(tmp_path))):
                    raise RuntimeError("Image_AlienPixMap.Save failed.")
                with Image.open(tmp_path) as im:
                    return im.convert("RGB")
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass
        finally:
            if clip_plane is not None:
                self.view.RemoveClipPlane(clip_plane)

    def close(self) -> None:
        try:
            if self.context is not None:
                self.context.RemoveAll(False)
            if self.view is not None:
                self.view.Remove()
        except Exception:
            pass
        if sys.platform == "win32" and self._hwnd:
            try:
                ctypes.windll.user32.DestroyWindow(self._hwnd)
            except Exception:
                pass
        self._hwnd = None
        self.context = None
        self.view = None
        self.viewer = None
        self.window = None
        self.driver = None


def _slice_shape_for_hlr(
    shape: bd.Shape,
    center: np.ndarray,
    diag: float,
    clip_pt: np.ndarray,
    clip_dir: np.ndarray,
) -> bd.Shape:
    """Keep the half-space dot(p - clip_pt, clip_dir) >= 0 for HLR section projection."""
    span = max(diag * 4.0, 200.0)
    z_axis = _unit(clip_dir)
    ref = np.array([0.0, 0.0, 1.0]) if abs(z_axis[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    x_axis = _unit(np.cross(ref, z_axis))

    box_center = clip_pt + 0.5 * span * z_axis
    # Keep lateral offsets centered around model center so oversized parts aren't cropped.
    box_center = box_center + (center - clip_pt) - float(np.dot(center - clip_pt, z_axis)) * z_axis
    plane = bd.Plane(
        origin=tuple(box_center.tolist()),
        x_dir=tuple(x_axis.tolist()),
        z_dir=tuple(z_axis.tolist()),
    )
    half_box = plane * bd.Box(span, span, span)
    algo = BRepAlgoAPI_Common(shape.wrapped, half_box.wrapped)
    algo.Build()
    if not algo.IsDone() or algo.Shape().IsNull():
        return shape
    return bd.Shape(algo.Shape())


def _extract_hlr_polylines(compound: Any, deflection: float) -> list[list[tuple[float, float]]]:
    if compound is None or compound.IsNull():
        return []
    BRepLib.BuildCurves3d_s(compound)
    emap = IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher()
    TopExp.MapShapes_s(compound, TopAbs_EDGE, emap)

    polylines: list[list[tuple[float, float]]] = []
    for idx in range(1, emap.Extent() + 1):
        edge = TopoDS.Edge(emap.FindKey(idx))
        curve = BRepAdaptor_Curve(edge)
        t0, t1 = float(curve.FirstParameter()), float(curve.LastParameter())
        if abs(t1 - t0) < 1e-12:
            continue
        if curve.GetType() == GeomAbs_Line:
            p0, p1 = curve.Value(t0), curve.Value(t1)
            polylines.append([(float(p0.X()), float(p0.Y())), (float(p1.X()), float(p1.Y()))])
            continue
        algo = GCPnts_QuasiUniformDeflection(curve, max(1e-3, deflection))
        if algo.IsDone() and algo.NbPoints() >= 2:
            pts = []
            for pi in range(1, algo.NbPoints() + 1):
                p = algo.Value(pi)
                pts.append((float(p.X()), float(p.Y())))
            polylines.append(pts)
        else:
            ts = np.linspace(t0, t1, 24)
            pts = []
            for tv in ts:
                p = curve.Value(float(tv))
                pts.append((float(p.X()), float(p.Y())))
            polylines.append(pts)
    return polylines


def _draw_dashed_polyline(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    color: tuple[int, int, int],
    width_px: int,
    dash_on: float = 12.0,
    dash_off: float = 8.0,
) -> None:
    if len(pts) < 2:
        return
    pattern = dash_on + dash_off
    acc = 0.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        dx, dy = x1 - x0, y1 - y0
        seg_len = math.hypot(dx, dy)
        if seg_len < 1e-6:
            continue
        pos = 0.0
        while pos < seg_len - 1e-6:
            phase = (acc + pos) % pattern
            if phase < dash_on:
                step = min(dash_on - phase, seg_len - pos)
                u0 = pos / seg_len
                u1 = (pos + step) / seg_len
                draw.line(
                    [(x0 + dx * u0, y0 + dy * u0), (x0 + dx * u1, y0 + dy * u1)],
                    fill=color,
                    width=width_px,
                )
                pos += step
            else:
                step = min(pattern - phase, seg_len - pos)
                pos += step
        acc += seg_len


def _render_hlr_view(
    shape: bd.Shape,
    *,
    center: np.ndarray,
    diag: float,
    eye_dir: np.ndarray,
    up_dir: np.ndarray,
    clip_pt: np.ndarray | None,
    clip_dir: np.ndarray | None,
    width: int,
    height: int,
) -> Image.Image:
    target = shape
    if clip_pt is not None and clip_dir is not None:
        target = _slice_shape_for_hlr(shape, center, diag, clip_pt, clip_dir)

    x_axis, _y_axis, z_axis = _camera_basis(eye_dir, up_dir)
    hlr = HLRBRep_Algo()
    hlr.Add(target.wrapped)
    hlr.Projector(
        HLRAlgo_Projector(
            gp_Ax2(
                gp_Pnt(*center.tolist()),
                gp_Dir(*z_axis.tolist()),
                gp_Dir(*x_axis.tolist()),
            )
        )
    )
    hlr.Update()
    hlr.Hide()

    hlr_shapes = HLRBRep_HLRToShape(hlr)
    defl = max(0.02, min(0.5, 0.002 * max(diag, 1.0)))

    vis_lines = _extract_hlr_polylines(hlr_shapes.VCompound(), defl)
    vis_lines.extend(_extract_hlr_polylines(hlr_shapes.OutLineVCompound(), defl))
    hid_lines = _extract_hlr_polylines(hlr_shapes.HCompound(), defl)
    hid_lines.extend(_extract_hlr_polylines(hlr_shapes.OutLineHCompound(), defl))

    ss = 2
    hi_w, hi_h = width * ss, height * ss
    canvas = Image.new("RGB", (hi_w, hi_h), (255, 255, 255))
    draw = ImageDraw.Draw(canvas)

    all_pts = [pt for poly in (*vis_lines, *hid_lines) for pt in poly]
    if all_pts:
        arr = np.asarray(all_pts, dtype=float)
        xmin, ymin = float(np.min(arr[:, 0])), float(np.min(arr[:, 1]))
        xmax, ymax = float(np.max(arr[:, 0])), float(np.max(arr[:, 1]))
        span_x = max(xmax - xmin, 1e-3)
        span_y = max(ymax - ymin, 1e-3)
        margin = 0.08
        scale = min(hi_w * (1.0 - 2.0 * margin) / span_x, hi_h * (1.0 - 2.0 * margin) / span_y)
        cx_2d = 0.5 * (xmin + xmax)
        cy_2d = 0.5 * (ymin + ymax)

        def to_px(poly: list[tuple[float, float]]) -> list[tuple[float, float]]:
            return [
                (hi_w * 0.5 + (x - cx_2d) * scale, hi_h * 0.5 - (y - cy_2d) * scale)
                for x, y in poly
            ]

        for poly in hid_lines:
            _draw_dashed_polyline(
                draw,
                to_px(poly),
                color=(138, 148, 166),
                width_px=2,
                dash_on=12.0,
                dash_off=8.0,
            )
        for poly in vis_lines:
            px_poly = to_px(poly)
            if len(px_poly) >= 2:
                draw.line(px_poly, fill=(27, 36, 48), width=3)

    return canvas.resize((width, height), Image.Resampling.LANCZOS)


def _draw_tile_overlay(
    image: Image.Image,
    label: str,
    eye_dir: np.ndarray,
    up_dir: np.ndarray,
) -> Image.Image:
    out = image.copy()
    draw = ImageDraw.Draw(out)
    font = ImageFont.load_default()
    w, h = out.size

    draw.rectangle([(0, 0), (w - 1, h - 1)], outline=(203, 213, 225), width=1)

    bbox = draw.textbbox((0, 0), label, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    pad_x, pad_y = 8, 5
    draw.rounded_rectangle(
        [(10, 10), (10 + tw + 2 * pad_x, 10 + th + 2 * pad_y)],
        radius=5,
        fill=(24, 32, 46),
    )
    draw.text((10 + pad_x, 10 + pad_y), label, fill=(248, 250, 252), font=font)

    # Bottom-right mini 3D axis triad projected into this tile's exact camera basis.
    x_cam, y_cam, _ = _camera_basis(eye_dir, up_dir)
    cx, cy = w - 34, h - 30
    arm = 18.0
    axes = (
        ("X", np.array([1.0, 0.0, 0.0]), (217, 72, 72)),
        ("Y", np.array([0.0, 1.0, 0.0]), (47, 158, 68)),
        ("Z", np.array([0.0, 0.0, 1.0]), (28, 126, 214)),
    )
    for ax_name, ax_vec, color in axes:
        sx = float(np.dot(ax_vec, x_cam)) * arm
        sy = -float(np.dot(ax_vec, y_cam)) * arm
        draw.line([(cx, cy), (cx + sx, cy + sy)], fill=color, width=2)
        if math.hypot(sx, sy) > 4.0:
            draw.text((cx + sx * 1.25 - 3, cy + sy * 1.25 - 5), ax_name, fill=color, font=font)

    return out


def _compose_contact_sheet(
    tiles: list[Image.Image],
    title: str,
    subtitle: str,
) -> Image.Image:
    if not tiles:
        raise ValueError("Cannot compose contact sheet with zero tiles.")
    tw, th = tiles[0].size
    cols = 1 if len(tiles) == 1 else 2
    rows = math.ceil(len(tiles) / cols)
    gutter = 12
    header_h = 46

    total_w = cols * tw + (cols + 1) * gutter
    total_h = header_h + rows * th + (rows + 1) * gutter
    sheet = Image.new("RGB", (total_w, total_h), (248, 250, 252))
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default()

    draw.rectangle([(0, 0), (total_w, header_h)], fill=(24, 32, 46))
    draw.text((14, 9), title, fill=(248, 250, 252), font=font)
    draw.text((14, 26), subtitle, fill=(186, 198, 214), font=font)

    for idx, tile in enumerate(tiles):
        r, c = divmod(idx, cols)
        x = gutter + c * (tw + gutter)
        y = header_h + gutter + r * (th + gutter)
        sheet.paste(tile, (x, y))
    return sheet


def render_shape_views(
    shape: bd.Shape,
    output_dir: Path,
    *,
    name: str = "model",
    views: list[str] | None = None,
    mode: str = "shaded",
    section: dict[str, Any] | None = None,
    width: int = 640,
    height: int = 480,
    save_individual: bool = True,
    fallback_to_hlr: bool = True,
) -> dict[str, Any]:
    """Render OCCT shaded/section views and/or HLR 2D projections to PNGs and contact sheets."""
    t0 = time.perf_counter()
    req_mode = str(mode or "shaded").strip().lower()
    if req_mode not in SUPPORTED_MODES:
        raise ValueError(f"Unsupported render mode {mode!r}; expected one of {SUPPORTED_MODES}.")

    if width < 128 or height < 128 or width > 2048 or height > 2048:
        raise ValueError("Render width/height must be between 128 and 2048 pixels.")

    solids = list(shape.solids())
    if not solids and not list(shape.faces()):
        raise ValueError("Cannot render an empty shape without solids or faces.")

    bbox = shape.bounding_box()
    bbox_min = np.array([float(bbox.min.X), float(bbox.min.Y), float(bbox.min.Z)], dtype=float)
    bbox_max = np.array([float(bbox.max.X), float(bbox.max.Y), float(bbox.max.Z)], dtype=float)
    bbox_size = bbox_max - bbox_min
    center = 0.5 * (bbox_min + bbox_max)
    diag = float(np.linalg.norm(bbox_size))

    view_specs = _resolve_view_specs(views, section, bbox_min, bbox_max)
    out_dir = Path(output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    warnings: list[str] = []
    shaded_tiles: list[Image.Image] = []
    hlr_tiles: list[Image.Image] = []
    individual_images: dict[str, str] = {}
    actual_mode = req_mode

    if req_mode in ("shaded", "both"):
        canvas: _OcctOffscreenCanvas | None = None
        try:
            canvas = _OcctOffscreenCanvas(width, height)
            canvas.display_shape(shape)
            for spec in view_specs:
                raw_img = canvas.render_view(
                    center=center,
                    diag=diag,
                    eye_dir=spec["eye_dir"],
                    up_dir=spec["up_dir"],
                    clip_pt=spec["clip_pt"],
                    clip_dir=spec["clip_dir"],
                )
                tile = _draw_tile_overlay(raw_img, spec["label"], spec["eye_dir"], spec["up_dir"])
                shaded_tiles.append(tile)
                if save_individual:
                    p_ind = out_dir / f"{spec['name']}.png"
                    tile.save(p_ind)
                    individual_images[spec["name"]] = str(p_ind)
        except OffscreenRenderUnavailable as exc:
            if not fallback_to_hlr:
                raise
            warnings.append(f"opengl_unavailable_fallback_to_hlr: {exc}")
            shaded_tiles.clear()
            individual_images.clear()
            actual_mode = "hlr"
        finally:
            if canvas is not None:
                canvas.close()

    if req_mode in ("hlr", "both") or actual_mode == "hlr":
        for spec in view_specs:
            raw_img = _render_hlr_view(
                shape,
                center=center,
                diag=diag,
                eye_dir=spec["eye_dir"],
                up_dir=spec["up_dir"],
                clip_pt=spec["clip_pt"],
                clip_dir=spec["clip_dir"],
                width=width,
                height=height,
            )
            tile = _draw_tile_overlay(raw_img, spec["label"], spec["eye_dir"], spec["up_dir"])
            hlr_tiles.append(tile)
            if save_individual:
                if req_mode == "both" and shaded_tiles:
                    p_ind = out_dir / f"{spec['name']}_hlr.png"
                    individual_images[f"{spec['name']}_hlr"] = str(p_ind)
                else:
                    p_ind = out_dir / f"{spec['name']}.png"
                    individual_images[spec["name"]] = str(p_ind)
                tile.save(p_ind)

    subtitle = (
        f"BBox: {bbox_size[0]:.2f} x {bbox_size[1]:.2f} x {bbox_size[2]:.2f} mm  |  "
        f"Solids: {len(solids)}  |  Mode: {actual_mode.upper()}"
    )

    contact_sheet_path: str | None = None
    hlr_sheet_path: str | None = None

    if shaded_tiles:
        shaded_sheet = _compose_contact_sheet(shaded_tiles, f"{name} - Shaded Views", subtitle)
        p_shaded = out_dir / "contact_sheet.png"
        shaded_sheet.save(p_shaded)
        contact_sheet_path = str(p_shaded)

    if hlr_tiles:
        hlr_sheet = _compose_contact_sheet(hlr_tiles, f"{name} - HLR Engineering Views", subtitle)
        if shaded_tiles:
            p_hlr = out_dir / "hlr_contact_sheet.png"
            hlr_sheet.save(p_hlr)
            hlr_sheet_path = str(p_hlr)
        else:
            p_hlr = out_dir / "contact_sheet.png"
            hlr_sheet.save(p_hlr)
            contact_sheet_path = str(p_hlr)
            hlr_sheet_path = str(p_hlr)

    return {
        "requested_mode": req_mode,
        "actual_mode": actual_mode,
        "views": [spec["name"] for spec in view_specs],
        "contact_sheet": contact_sheet_path,
        "hlr_contact_sheet": hlr_sheet_path,
        "individual_images": individual_images,
        "bbox_size_mm": [round(float(x), 4) for x in bbox_size.tolist()],
        "warnings": warnings,
        "duration_ms": int((time.perf_counter() - t0) * 1000),
    }
