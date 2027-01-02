"""Coordinate transform utilities (CORE-02).

Persisted regions and FE viewer use visual (rotated) top-left CropBox coords;
PyMuPDF text/redaction APIs use unrotated CropBox coords.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class AffineMatrix2D:
    """Row-vector 2D affine matrix (a, b, c, d, e, f) matching PyMuPDF Matrix."""

    a: float
    b: float
    c: float
    d: float
    e: float
    f: float

    @classmethod
    def identity(cls) -> AffineMatrix2D:
        return cls(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

    @classmethod
    def scale(cls, sx: float, sy: Optional[float] = None) -> AffineMatrix2D:
        sy_val = sx if sy is None else sy
        return cls(float(sx), 0.0, 0.0, float(sy_val), 0.0, 0.0)

    @classmethod
    def from_opencv_2x3(cls, mat: Sequence[Sequence[float]]) -> AffineMatrix2D:
        if len(mat) != 2 or len(mat[0]) != 3 or len(mat[1]) != 3:
            raise ValueError("Expected a 2x3 OpenCV affine matrix.")
        m00, m01, m02 = float(mat[0][0]), float(mat[0][1]), float(mat[0][2])
        m10, m11, m12 = float(mat[1][0]), float(mat[1][1]), float(mat[1][2])
        # OpenCV uses column vectors, so transpose the 2x2 block for row-vector math.
        return cls(a=m00, b=m10, c=m01, d=m11, e=m02, f=m12)

    def to_tuple(self) -> Tuple[float, float, float, float, float, float]:
        return (self.a, self.b, self.c, self.d, self.e, self.f)

    def __matmul__(self, other: AffineMatrix2D) -> AffineMatrix2D:
        return AffineMatrix2D(
            a=self.a * other.a + self.b * other.c,
            b=self.a * other.b + self.b * other.d,
            c=self.c * other.a + self.d * other.c,
            d=self.c * other.b + self.d * other.d,
            e=self.e * other.a + self.f * other.c + other.e,
            f=self.e * other.b + self.f * other.d + other.f,
        )

    def inverse(self) -> AffineMatrix2D:
        det = self.a * self.d - self.b * self.c
        if abs(det) < 1e-12:
            raise ValueError("Singular affine matrix cannot be inverted.")
        ia = self.d / det
        ib = -self.b / det
        ic = -self.c / det
        id_ = self.a / det
        ie = -(self.e * ia + self.f * ic)
        if_ = -(self.e * ib + self.f * id_)
        return AffineMatrix2D(ia, ib, ic, id_, ie, if_)

    def apply_point(self, x: float, y: float) -> Tuple[float, float]:
        return (self.a * x + self.c * y + self.e, self.b * x + self.d * y + self.f)

    def apply_quad(self, points: Iterable[Tuple[float, float]]) -> List[Tuple[float, float]]:
        return [self.apply_point(float(px), float(py)) for px, py in points]

    def apply_rect(self, rect: Tuple[float, float, float, float]) -> Tuple[float, float, float, float]:
        x0, y0, x1, y1 = rect
        pts = self.apply_quad([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass(frozen=True)
class VisualRect:
    """Bounding box in visual (rotated) top-left CropBox coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        if self.x0 > self.x1 or self.y0 > self.y1:
            raise ValueError(f"Invalid rectangle bounds: ({self.x0}, {self.y0}, {self.x1}, {self.y1})")

    @property
    def width(self) -> float:
        return self.x1 - self.x0

    @property
    def height(self) -> float:
        return self.y1 - self.y0

    def as_tuple(self) -> Tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)

    def intersects(self, other: VisualRect) -> bool:
        return not (self.x1 <= other.x0 or self.x0 >= other.x1 or self.y1 <= other.y0 or self.y0 >= other.y1)

    def iou(self, other: VisualRect) -> float:
        ix0 = max(self.x0, other.x0)
        iy0 = max(self.y0, other.y0)
        ix1 = min(self.x1, other.x1)
        iy1 = min(self.y1, other.y1)
        if ix1 <= ix0 or iy1 <= iy0:
            return 0.0
        inter = (ix1 - ix0) * (iy1 - iy0)
        union = (self.width * self.height) + (other.width * other.height) - inter
        return inter / union if union > 0 else 0.0


@dataclass(frozen=True)
class UnrotRect:
    """Bounding box in unrotated PDF CropBox coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        if self.x0 > self.x1 or self.y0 > self.y1:
            raise ValueError(f"Invalid unrotated bounds: ({self.x0}, {self.y0}, {self.x1}, {self.y1})")

    def as_tuple(self) -> Tuple[float, float, float, float]:
        return (self.x0, self.y0, self.x1, self.y1)


def _rect_tuple(rect: VisualRect | UnrotRect | Sequence[float]) -> Tuple[float, float, float, float]:
    if isinstance(rect, (VisualRect, UnrotRect)):
        return rect.as_tuple()
    return (float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3]))


def _rotation_matrix_cw(unrot_width: float, unrot_height: float, rotation_deg: int) -> AffineMatrix2D:
    rot = rotation_deg % 360
    if rot == 0:
        return AffineMatrix2D.identity()
    if rot == 90:
        return AffineMatrix2D(0.0, 1.0, -1.0, 0.0, float(unrot_height), 0.0)
    if rot == 180:
        return AffineMatrix2D(-1.0, 0.0, 0.0, -1.0, float(unrot_width), float(unrot_height))
    if rot == 270:
        return AffineMatrix2D(0.0, -1.0, 1.0, 0.0, 0.0, float(unrot_width))
    raise ValueError(f"Unsupported rotation angle: {rotation_deg}. Must be 0, 90, 180, or 270.")


def visual_to_unrot_rect(
    visual_rect: VisualRect | Tuple[float, float, float, float],
    unrot_width: float,
    unrot_height: float,
    rotation_deg: int = 0,
) -> UnrotRect:
    """Convert visual top-left CropBox rect to unrotated CropBox rect."""
    coords = _rect_tuple(visual_rect)
    ux0, uy0, ux1, uy1 = _rotation_matrix_cw(unrot_width, unrot_height, rotation_deg).inverse().apply_rect(coords)
    return UnrotRect(ux0, uy0, ux1, uy1)


def unrot_to_visual_rect(
    unrot_rect: UnrotRect | Tuple[float, float, float, float],
    unrot_width: float,
    unrot_height: float,
    rotation_deg: int = 0,
) -> VisualRect:
    """Convert unrotated CropBox rect to visual top-left CropBox rect."""
    coords = _rect_tuple(unrot_rect)
    vx0, vy0, vx1, vy1 = _rotation_matrix_cw(unrot_width, unrot_height, rotation_deg).apply_rect(coords)
    return VisualRect(vx0, vy0, vx1, vy1)


def clamp_and_pad_rect(
    rect: VisualRect,
    max_width: float,
    max_height: float,
    padding: float = 1.5,
) -> VisualRect:
    """Pad rect in points and clamp within [0, max_width] x [0, max_height]."""
    clamped_x0 = max(0.0, min(rect.x0 - padding, max_width))
    clamped_y0 = max(0.0, min(rect.y0 - padding, max_height))
    clamped_x1 = max(clamped_x0, min(rect.x1 + padding, max_width))
    clamped_y1 = max(clamped_y0, min(rect.y1 + padding, max_height))
    return VisualRect(x0=clamped_x0, y0=clamped_y0, x1=clamped_x1, y1=clamped_y1)


@dataclass(frozen=True)
class PageTransforms:
    """Affine transforms linking unrotated, visual, OCR pixel, and ISO PDF user spaces."""

    unrot_width: float
    unrot_height: float
    visual_width: float
    visual_height: float
    rotation_deg: int
    cropbox: Tuple[float, float, float, float]
    mediabox: Tuple[float, float, float, float]
    dpi: float
    unrot_to_visual: AffineMatrix2D
    visual_to_unrot: AffineMatrix2D
    visual_to_pixel: AffineMatrix2D
    pixel_to_visual: AffineMatrix2D
    pixel_to_unrot: AffineMatrix2D
    unrot_to_pdf_user: AffineMatrix2D
    pdf_user_to_unrot: AffineMatrix2D
    user_unit: float = 1.0


def clip_cropbox_to_mediabox(
    cropbox: Sequence[float],
    mediabox: Sequence[float],
) -> Tuple[Tuple[float, float, float, float], Tuple[float, float, float, float]]:
    """Return normalized ``(effective_cropbox, mediabox)`` in PyMuPDF top-left CropBox coords.

    In PyMuPDF, ``page.mediabox`` is ``(mx0, my0, mx1, my1)`` in ISO PDF coordinates while
    ``page.cropbox`` uses ISO x-coordinates ``[mx0, mx1]`` and top-down MediaBox-relative
    y-coordinates ``[0, my1 - my0]``.
    """
    if len(cropbox) != 4:
        raise ValueError("cropbox must have 4 elements [x0, y0, x1, y1].")
    if len(mediabox) != 4:
        raise ValueError("mediabox must have 4 elements [x0, y0, x1, y1].")

    raw_m = (float(mediabox[0]), float(mediabox[1]), float(mediabox[2]), float(mediabox[3]))
    raw_c = (float(cropbox[0]), float(cropbox[1]), float(cropbox[2]), float(cropbox[3]))
    if not all(math.isfinite(v) for v in raw_m + raw_c):
        raise ValueError("cropbox and mediabox coordinates must be finite.")

    mx0, mx1 = min(raw_m[0], raw_m[2]), max(raw_m[0], raw_m[2])
    my0, my1 = min(raw_m[1], raw_m[3]), max(raw_m[1], raw_m[3])
    cx0, cx1 = min(raw_c[0], raw_c[2]), max(raw_c[0], raw_c[2])
    cy0, cy1 = min(raw_c[1], raw_c[3]), max(raw_c[1], raw_c[3])

    eff_cx0 = max(mx0, min(cx0, mx1))
    eff_cx1 = max(eff_cx0, min(cx1, mx1))
    media_h = max(0.0, my1 - my0)
    eff_cy0 = max(0.0, min(cy0, media_h))
    eff_cy1 = max(eff_cy0, min(cy1, media_h))

    return (eff_cx0, eff_cy0, eff_cx1, eff_cy1), (mx0, my0, mx1, my1)


def build_page_transforms(
    unrot_width: float,
    unrot_height: float,
    rotation_deg: int = 0,
    cropbox: Optional[Sequence[float]] = None,
    mediabox: Optional[Sequence[float]] = None,
    dpi: float = 300.0,
    deskew_cv2_matrix: Optional[Sequence[Sequence[float]]] = None,
    user_unit: float = 1.0,
) -> PageTransforms:
    """Build forward and inverse transforms for a single PDF page."""
    if not math.isfinite(unrot_width) or not math.isfinite(unrot_height) or unrot_width <= 0 or unrot_height <= 0:
        raise ValueError(f"Page dimensions must be positive, got ({unrot_width}, {unrot_height}).")
    if not math.isfinite(dpi) or dpi <= 0:
        raise ValueError(f"DPI must be positive, got {dpi}.")
    if isinstance(user_unit, bool) or not math.isfinite(float(user_unit)) or float(user_unit) <= 0.0:
        raise ValueError(f"user_unit must be positive and finite, got {user_unit}.")

    uu = float(user_unit)
    rot = rotation_deg % 360
    unrot_to_vis = _rotation_matrix_cw(unrot_width, unrot_height, rot)
    vis_to_unrot = unrot_to_vis.inverse()

    if cropbox is not None and len(cropbox) != 4:
        raise ValueError("cropbox must have 4 elements [x0, y0, x1, y1].")
    if mediabox is not None and len(mediabox) != 4:
        raise ValueError("mediabox must have 4 elements [x0, y0, x1, y1].")

    if cropbox is None and mediabox is None:
        raw_crop = (0.0, 0.0, float(unrot_width) / uu, float(unrot_height) / uu)
        raw_media = (0.0, 0.0, raw_crop[2], raw_crop[3])
    elif cropbox is None and mediabox is not None:
        m_vals = (float(mediabox[0]), float(mediabox[1]), float(mediabox[2]), float(mediabox[3]))
        mx0, mx1 = min(m_vals[0], m_vals[2]), max(m_vals[0], m_vals[2])
        my0, my1 = min(m_vals[1], m_vals[3]), max(m_vals[1], m_vals[3])
        raw_media = (mx0, my0, mx1, my1)
        raw_crop = (mx0, 0.0, mx1, my1 - my0)
    elif cropbox is not None and mediabox is None:
        raw_crop = (float(cropbox[0]), float(cropbox[1]), float(cropbox[2]), float(cropbox[3]))
        cx0, cx1 = min(raw_crop[0], raw_crop[2]), max(raw_crop[0], raw_crop[2])
        cy0, cy1 = min(raw_crop[1], raw_crop[3]), max(raw_crop[1], raw_crop[3])
        raw_media = (min(0.0, cx0), 0.0, max(0.0, cx1), max(0.0, cy1 - min(0.0, cy0)))
    else:
        assert cropbox is not None and mediabox is not None
        raw_crop = (float(cropbox[0]), float(cropbox[1]), float(cropbox[2]), float(cropbox[3]))
        raw_media = (float(mediabox[0]), float(mediabox[1]), float(mediabox[2]), float(mediabox[3]))

    crop_tuple, media_tuple = clip_cropbox_to_mediabox(raw_crop, raw_media)

    vis_w = float(unrot_height if rot in (90, 270) else unrot_width)
    vis_h = float(unrot_width if rot in (90, 270) else unrot_height)

    scale = float(dpi) / 72.0
    m_scale = AffineMatrix2D.scale(scale, scale)
    m_deskew = (
        AffineMatrix2D.from_opencv_2x3(deskew_cv2_matrix)
        if deskew_cv2_matrix is not None
        else AffineMatrix2D.identity()
    )

    vis_to_px = m_scale @ m_deskew
    px_to_vis = m_deskew.inverse() @ m_scale.inverse()
    px_to_unrot = px_to_vis @ vis_to_unrot

    # PyMuPDF page.cropbox.x0 includes MediaBox x0 offset; y0 is top-down from MediaBox y1.
    _, _, _, my1 = media_tuple
    eff_cx0, eff_cy0, _, _ = crop_tuple
    inv_uu = 1.0 / uu
    unrot_to_pdf_user = AffineMatrix2D(inv_uu, 0.0, 0.0, -inv_uu, eff_cx0, my1 - eff_cy0)
    pdf_user_to_unrot = unrot_to_pdf_user.inverse()

    return PageTransforms(
        unrot_width=float(unrot_width),
        unrot_height=float(unrot_height),
        visual_width=vis_w,
        visual_height=vis_h,
        rotation_deg=rot,
        cropbox=crop_tuple,
        mediabox=media_tuple,
        dpi=float(dpi),
        unrot_to_visual=unrot_to_vis,
        visual_to_unrot=vis_to_unrot,
        visual_to_pixel=vis_to_px,
        pixel_to_visual=px_to_vis,
        pixel_to_unrot=px_to_unrot,
        unrot_to_pdf_user=unrot_to_pdf_user,
        pdf_user_to_unrot=pdf_user_to_unrot,
        user_unit=uu,
    )


def ocr_quad_to_visual_rect(
    quad_points: Sequence[Tuple[float, float]],
    transforms: PageTransforms,
    clamp: bool = True,
) -> VisualRect:
    """Project an OCR pixel polygon back to visual CropBox points."""
    if not quad_points:
        raise ValueError("quad_points must not be empty.")
    vis_pts = transforms.pixel_to_visual.apply_quad(quad_points)
    xs = [p[0] for p in vis_pts]
    ys = [p[1] for p in vis_pts]
    rect = VisualRect(min(xs), min(ys), max(xs), max(ys))
    if clamp:
        return clamp_and_pad_rect(rect, transforms.visual_width, transforms.visual_height, padding=0.0)
    return rect


def ocr_bbox_to_visual_rect(
    pixel_bbox: Tuple[float, float, float, float],
    transforms: PageTransforms,
    clamp: bool = True,
) -> VisualRect:
    """Project an axis-aligned OCR pixel bbox to visual CropBox points."""
    px0, py0, px1, py1 = pixel_bbox
    if px0 > px1 or py0 > py1:
        raise ValueError(f"Invalid OCR pixel bbox: {pixel_bbox}")
    quad = [(px0, py0), (px1, py0), (px1, py1), (px0, py1)]
    return ocr_quad_to_visual_rect(quad, transforms, clamp=clamp)


def unrot_to_pdf_user_rect(
    unrot_rect: UnrotRect | Tuple[float, float, float, float],
    transforms: PageTransforms,
) -> Tuple[float, float, float, float]:
    """Convert unrotated CropBox rect to bottom-left ISO PDF user space."""
    return transforms.unrot_to_pdf_user.apply_rect(_rect_tuple(unrot_rect))


def pdf_user_to_unrot_rect(
    pdf_user_rect: Tuple[float, float, float, float],
    transforms: PageTransforms,
) -> UnrotRect:
    """Convert bottom-left ISO PDF user space rect to UnrotRect."""
    ux0, uy0, ux1, uy1 = transforms.pdf_user_to_unrot.apply_rect(pdf_user_rect)
    return UnrotRect(ux0, uy0, ux1, uy1)


def axis_unrotate_bounds(
    rect: Tuple[float, float, float, float],
    rotation_deg: int,
) -> Tuple[float, float, float, float]:
    """Project a visual-frame rect into reading-axis order/clustering coords (translation-invariant)."""
    rot = int(rotation_deg) % 360
    x0, y0, x1, y1 = float(rect[0]), float(rect[1]), float(rect[2]), float(rect[3])
    vx0, vx1 = min(x0, x1), max(x0, x1)
    vy0, vy1 = min(y0, y1), max(y0, y1)
    if rot == 0:
        return (vx0, vy0, vx1, vy1)
    if rot == 90:
        return (vy0, -vx1, vy1, -vx0)
    if rot == 180:
        return (-vx1, -vy1, -vx0, -vy0)
    if rot == 270:
        return (-vy1, vx0, -vy0, vx1)
    raise ValueError(f"Unsupported rotation angle: {rotation_deg}. Must be 0, 90, 180, or 270.")


def cluster_rects_by_line(
    rects: Sequence[VisualRect],
    y_tolerance: float = 3.0,
) -> List[List[int]]:
    """Cluster rects into horizontal reading lines and return index groups sorted T->B, L->R."""
    if not rects:
        return []

    indexed = sorted(
        enumerate(rects),
        key=lambda pair: (0.5 * (pair[1].y0 + pair[1].y1), pair[1].x0, pair[0]),
    )
    line_clusters: List[List[Tuple[int, VisualRect]]] = []

    for idx, rect in indexed:
        curr_cy = 0.5 * (rect.y0 + rect.y1)
        placed = False
        for cluster in line_clusters:
            anchor_cy = sum(0.5 * (r.y0 + r.y1) for _, r in cluster) / len(cluster)
            min_h = min(min(r.height for _, r in cluster), rect.height)
            y_band = max(y_tolerance, 0.45 * min_h)
            overlap_y = min(max(r.y1 for _, r in cluster), rect.y1) - max(min(r.y0 for _, r in cluster), rect.y0)
            if abs(anchor_cy - curr_cy) <= y_band or (min_h > 0.0 and overlap_y >= 0.35 * min_h):
                cluster.append((idx, rect))
                placed = True
                break
        if not placed:
            line_clusters.append([(idx, rect)])

    line_clusters.sort(
        key=lambda cluster: (
            sum(0.5 * (r.y0 + r.y1) for _, r in cluster) / len(cluster),
            min(r.x0 for _, r in cluster),
        )
    )
    out: List[List[int]] = []
    for cluster in line_clusters:
        cluster.sort(key=lambda pair: (pair[1].x0, pair[1].x1, pair[0]))
        out.append([idx for idx, _ in cluster])
    return out


def merge_line_rects(
    rects: Sequence[VisualRect],
    y_tolerance: float = 3.0,
    x_gap_tolerance: float = 12.0,
    vertical_lines: bool = False,
) -> List[VisualRect]:
    """Merge token boxes sitting on the same visual line (horizontal, or vertical for 90/270)."""
    if not rects:
        return []

    work_rects = (
        [VisualRect(r.y0, r.x0, r.y1, r.x1) for r in rects]
        if vertical_lines
        else list(rects)
    )
    clusters = cluster_rects_by_line(work_rects, y_tolerance=y_tolerance)

    merged: List[VisualRect] = []
    for cluster_indices in clusters:
        first = work_rects[cluster_indices[0]]
        merged.append(first)
        for idx in cluster_indices[1:]:
            rect = work_rects[idx]
            prev = merged[-1]
            if rect.x0 <= prev.x1 + x_gap_tolerance:
                merged[-1] = VisualRect(
                    x0=min(prev.x0, rect.x0),
                    y0=min(prev.y0, rect.y0),
                    x1=max(prev.x1, rect.x1),
                    y1=max(prev.y1, rect.y1),
                )
            else:
                merged.append(rect)

    if vertical_lines:
        return [VisualRect(r.y0, r.x0, r.y1, r.x1) for r in merged]
    return merged
