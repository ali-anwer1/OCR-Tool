"""Bounding-box normalization and inverse preprocessing coordinate mapping."""

from __future__ import annotations

from typing import Any

from ocrtool.preprocess import PagePreprocessMeta
from ocrtool.schemas import BBox


def _clamp01(v: float) -> float:
    return round(max(0.0, min(1.0, v)), 4)


def _to_schema_bbox(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    page_w: float,
    page_h: float,
) -> BBox:
    lx0, lx1 = (x0, x1) if x0 <= x1 else (x1, x0)
    ly0, ly1 = (y0, y1) if y0 <= y1 else (y1, y0)
    safe_w = page_w if page_w > 0 else 1.0
    safe_h = page_h if page_h > 0 else 1.0
    return BBox(
        x0=round(lx0, 2),
        y0=round(ly0, 2),
        x1=round(lx1, 2),
        y1=round(ly1, 2),
        origin="top_left",
        norm=[
            _clamp01(lx0 / safe_w),
            _clamp01(ly0 / safe_h),
            _clamp01(lx1 / safe_w),
            _clamp01(ly1 / safe_h),
        ],
    )


def _docling_bbox_to_top_left(bbox: Any, page_h: float) -> tuple[float, float, float, float]:
    tl = bbox.to_top_left_origin(page_height=page_h)
    x0, x1 = (float(tl.l), float(tl.r)) if tl.l <= tl.r else (float(tl.r), float(tl.l))
    y0, y1 = (float(tl.t), float(tl.b)) if tl.t <= tl.b else (float(tl.b), float(tl.t))
    return x0, y0, x1, y1


def _box_area(x0: float, y0: float, x1: float, y1: float) -> float:
    return max(0.0, x1 - x0) * max(0.0, y1 - y0)


def _map_bbox_working_to_source(
    bbox: BBox,
    work_w: float,
    work_h: float,
    pm: PagePreprocessMeta,
) -> BBox:
    """Invert fine deskew and gross 90-degree rotation and rescale back to source coordinates."""
    import cv2
    import numpy as np

    ras_w = float(pm.raster_width or work_w or 1.0)
    ras_h = float(pm.raster_height or work_h or 1.0)
    src_w = float(pm.source_width or work_w or 1.0)
    src_h = float(pm.source_height or work_h or 1.0)
    safe_work_w = work_w if work_w > 0 else ras_w
    safe_work_h = work_h if work_h > 0 else ras_h

    sx_to_ras = ras_w / safe_work_w
    sy_to_ras = ras_h / safe_work_h
    corners = np.array(
        [
            [bbox.x0 * sx_to_ras, bbox.y0 * sy_to_ras, 1.0],
            [bbox.x1 * sx_to_ras, bbox.y0 * sy_to_ras, 1.0],
            [bbox.x1 * sx_to_ras, bbox.y1 * sy_to_ras, 1.0],
            [bbox.x0 * sx_to_ras, bbox.y1 * sy_to_ras, 1.0],
        ],
        dtype=np.float64,
    )

    if abs(pm.skew_angle_deg) >= 0.3:
        m_inv = cv2.getRotationMatrix2D((ras_w / 2.0, ras_h / 2.0), -pm.skew_angle_deg, 1.0)
        deskewed_pts = corners @ m_inv.T
    else:
        deskewed_pts = corners[:, :2]

    xs_rot = np.clip(deskewed_pts[:, 0], 0.0, ras_w)
    ys_rot = np.clip(deskewed_pts[:, 1], 0.0, ras_h)

    rot = pm.rotation_deg % 360
    if rot == 90:
        px = ys_rot
        py = ras_w - xs_rot
        pre_w, pre_h = ras_h, ras_w
    elif rot == 180:
        px = ras_w - xs_rot
        py = ras_h - ys_rot
        pre_w, pre_h = ras_w, ras_h
    elif rot == 270:
        px = ras_h - ys_rot
        py = xs_rot
        pre_w, pre_h = ras_h, ras_w
    else:
        px = xs_rot
        py = ys_rot
        pre_w, pre_h = ras_w, ras_h

    px = np.clip(px, 0.0, pre_w)
    py = np.clip(py, 0.0, pre_h)
    scale_x = src_w / pre_w if pre_w > 0 else 1.0
    scale_y = src_h / pre_h if pre_h > 0 else 1.0

    return _to_schema_bbox(
        float(px.min()) * scale_x,
        float(py.min()) * scale_y,
        float(px.max()) * scale_x,
        float(py.max()) * scale_y,
        src_w,
        src_h,
    )
