"""Subprocess Tesseract OCR wrapper producing word-level TSV bounding boxes (OCR-04)."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
from PIL import Image


@dataclass
class OcrWord:
    """Single recognized word token in input image pixel coordinates."""

    text: str
    bbox: Tuple[float, float, float, float]
    confidence: float
    block_num: int = 0
    par_num: int = 0
    line_num: int = 0
    word_num: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OcrEngineResult:
    """Structured result from executing Tesseract OCR on a single page image."""

    words: List[OcrWord]
    status: str  # "OK" | "EMPTY" | "TIMEOUT" | "ERROR"
    mean_confidence: float
    warnings: List[str] = field(default_factory=list)
    error_message: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "words": [word.to_dict() for word in self.words],
            "status": self.status,
            "mean_confidence": self.mean_confidence,
            "warnings": list(self.warnings),
            "error_message": self.error_message,
        }


def _find_windows_tesseract_candidates() -> List[Path]:
    candidates: List[Path] = []
    seen: set[str] = set()
    raw_dirs = [
        r"C:\Program Files",
        r"C:\Program Files (x86)",
        os.environ.get("ProgramFiles", ""),
        os.environ.get("ProgramFiles(x86)", ""),
    ]
    for base in raw_dirs:
        if not base:
            continue
        candidate = Path(base) / "Tesseract-OCR" / "tesseract.exe"
        key = str(candidate).lower()
        if key not in seen:
            seen.add(key)
            candidates.append(candidate)
    return candidates


def _resolve_tesseract_cmd(tesseract_cmd: Optional[str]) -> Optional[str]:
    if tesseract_cmd is not None:
        explicit = Path(tesseract_cmd)
        if explicit.is_file():
            return str(explicit)
        return shutil.which(tesseract_cmd)

    on_path = shutil.which("tesseract")
    if on_path:
        return on_path

    for candidate in _find_windows_tesseract_candidates():
        if candidate.is_file():
            return str(candidate)
    return None


def _save_png_for_ocr(image: Union[np.ndarray, Image.Image, str, Path], dst_path: Path) -> None:
    if isinstance(image, (str, Path)):
        src = Path(image)
        if not src.is_file():
            raise FileNotFoundError("OCR input image file does not exist.")
        with Image.open(src) as pil_img:
            _write_pil_png(pil_img, dst_path)
        return

    if isinstance(image, Image.Image):
        _write_pil_png(image, dst_path)
        return

    if isinstance(image, np.ndarray):
        if image.size == 0:
            raise ValueError("OCR input numpy array is empty.")
        if image.ndim not in (2, 3):
            raise ValueError(f"Expected 2D or 3D image array, got shape {image.shape}.")
        arr = image
        if arr.dtype != np.uint8:
            arr = np.clip(arr, 0, 255).astype(np.uint8)
        arr = np.ascontiguousarray(arr)
        if arr.ndim == 2:
            pil_img = Image.fromarray(arr)
        else:
            channels = arr.shape[2]
            if channels == 1:
                pil_img = Image.fromarray(np.ascontiguousarray(arr[:, :, 0]))
            elif channels == 3:
                # OpenCV/PyMuPDF raster convention is BGR; convert to RGB cleanly without cv2.
                pil_img = Image.fromarray(np.ascontiguousarray(arr[:, :, ::-1]))
            elif channels == 4:
                # Convert BGRA -> RGBA so _write_pil_png composites onto white cleanly.
                pil_img = Image.fromarray(np.ascontiguousarray(arr[:, :, [2, 1, 0, 3]]))
            else:
                raise ValueError(f"Unsupported channel count {channels} for OCR image array.")
        _write_pil_png(pil_img, dst_path)
        return

    raise TypeError(f"Unsupported OCR image type: {type(image).__name__}")


def _write_pil_png(pil_img: Image.Image, dst_path: Path) -> None:
    if pil_img.width <= 0 or pil_img.height <= 0:
        raise ValueError("OCR input PIL image has zero dimensions.")
    if pil_img.mode in ("RGBA", "LA") or (pil_img.mode == "P" and "transparency" in pil_img.info):
        rgba = pil_img.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[3])
        background.save(dst_path, format="PNG")
        return
    if pil_img.mode not in ("1", "L", "RGB"):
        pil_img.convert("RGB").save(dst_path, format="PNG")
        return
    pil_img.save(dst_path, format="PNG")


def _parse_int(value: str, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _parse_tesseract_tsv(tsv_text: str) -> List[OcrWord]:
    lines = [line for line in tsv_text.splitlines() if line.strip()]
    if len(lines) < 2:
        return []

    header_cols = lines[0].split("\t")
    col_idx = {name.strip(): idx for idx, name in enumerate(header_cols)}
    required = ("level", "left", "top", "width", "height", "conf", "text")
    if any(col not in col_idx for col in required):
        return []

    text_idx = col_idx["text"]
    min_cols = max(col_idx[col] for col in required) + 1
    words: List[OcrWord] = []

    for line in lines[1:]:
        parts = line.split("\t")
        if len(parts) < min_cols:
            continue

        if _parse_int(parts[col_idx["level"]], default=-1) != 5:
            continue

        try:
            conf = float(parts[col_idx["conf"]])
            left = float(parts[col_idx["left"]])
            top = float(parts[col_idx["top"]])
            width = max(0.0, float(parts[col_idx["width"]]))
            height = max(0.0, float(parts[col_idx["height"]]))
        except ValueError:
            continue

        if conf < 0.0 or width <= 0.0 or height <= 0.0:
            continue

        raw_text = "\t".join(parts[text_idx:]) if len(parts) > len(header_cols) else parts[text_idx]
        text = raw_text.strip()
        if not text:
            continue

        normalized_conf = max(0.0, min(1.0, conf / 100.0))
        words.append(
            OcrWord(
                text=text,
                bbox=(left, top, left + width, top + height),
                confidence=normalized_conf,
                block_num=_parse_int(parts[col_idx["block_num"]]) if "block_num" in col_idx else 0,
                par_num=_parse_int(parts[col_idx["par_num"]]) if "par_num" in col_idx else 0,
                line_num=_parse_int(parts[col_idx["line_num"]]) if "line_num" in col_idx else 0,
                word_num=_parse_int(parts[col_idx["word_num"]]) if "word_num" in col_idx else 0,
            )
        )

    return words


class TesseractOcrEngine:
    """Wrapper around the Tesseract OCR CLI binary returning word-level boxes."""

    def __init__(
        self,
        lang: str = "vie+eng",
        tesseract_cmd: Optional[str] = None,
        tessdata_dir: Optional[Union[str, Path]] = None,
        timeout_sec: float = 30.0,
        psm: int = 3,
        oem: int = 1,
    ) -> None:
        if not lang or not lang.strip():
            raise ValueError("lang must be a non-empty string.")
        if isinstance(timeout_sec, bool) or not math.isfinite(float(timeout_sec)) or float(timeout_sec) <= 0.0:
            raise ValueError("timeout_sec must be a positive finite number.")

        self.lang = lang.strip()
        self.configured_tesseract_cmd = tesseract_cmd
        self.tesseract_cmd = _resolve_tesseract_cmd(tesseract_cmd)
        self.tessdata_dir = str(tessdata_dir) if tessdata_dir is not None else None
        self.timeout_sec = float(timeout_sec)
        self.psm = int(psm)
        self.oem = int(oem)

    def recognize_image(
        self,
        image: Union[np.ndarray, Image.Image, str, Path],
        *,
        lang: Optional[str] = None,
        psm: Optional[int] = None,
        timeout_sec: Optional[float] = None,
    ) -> OcrEngineResult:
        """Run Tesseract TSV OCR on an image array, PIL image, or file path."""
        use_lang = self.lang if lang is None else lang.strip()
        if not use_lang:
            raise ValueError("lang must be a non-empty string when provided.")
        use_psm = self.psm if psm is None else int(psm)
        if timeout_sec is None:
            use_timeout = self.timeout_sec
        else:
            if isinstance(timeout_sec, bool) or not math.isfinite(float(timeout_sec)) or float(timeout_sec) <= 0.0:
                raise ValueError("timeout_sec must be a positive finite number when provided.")
            use_timeout = float(timeout_sec)

        if not self.tesseract_cmd:
            return OcrEngineResult(
                words=[],
                status="ERROR",
                mean_confidence=0.0,
                warnings=["OCR_ENGINE_ERROR"],
                error_message="Tesseract binary not found.",
            )

        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                img_path = Path(tmpdir) / "ocr_input.png"
                _save_png_for_ocr(image, img_path)

                cmd: List[str] = [
                    self.tesseract_cmd,
                    str(img_path),
                    "stdout",
                    "-l",
                    use_lang,
                    "--psm",
                    str(use_psm),
                    "--oem",
                    str(self.oem),
                    "-c",
                    "preserve_interword_spaces=1",
                    "-c",
                    "tessedit_create_tsv=1",
                ]

                effective_tessdata = self.tessdata_dir or os.environ.get("TESSDATA_PREFIX")
                if effective_tessdata and effective_tessdata.strip():
                    tess_path = Path(effective_tessdata.strip())
                    cmd.extend(["--tessdata-dir", str(tess_path)])
                    # Custom tessdata dirs without configs/tsv emit warnings if "tsv" is passed;
                    # tessedit_create_tsv=1 already forces TSV output cleanly.
                    if (tess_path / "configs" / "tsv").is_file():
                        cmd.append("tsv")
                else:
                    cmd.append("tsv")

                env = os.environ.copy()
                env["OMP_THREAD_LIMIT"] = "1"

                proc = subprocess.run(
                    cmd,
                    env=env,
                    timeout=use_timeout,
                    capture_output=True,
                    check=False,
                )
        except subprocess.TimeoutExpired:
            return OcrEngineResult(
                words=[],
                status="TIMEOUT",
                mean_confidence=0.0,
                warnings=["OCR_TIMEOUT"],
                error_message=f"Tesseract OCR timed out after {use_timeout:.3f}s.",
            )
        except (OSError, ValueError, TypeError, Image.DecompressionBombError) as exc:
            return OcrEngineResult(
                words=[],
                status="ERROR",
                mean_confidence=0.0,
                warnings=["OCR_ENGINE_ERROR"],
                error_message=f"OCR image preparation or execution failed: {type(exc).__name__}",
            )

        if proc.returncode != 0:
            return OcrEngineResult(
                words=[],
                status="ERROR",
                mean_confidence=0.0,
                warnings=["OCR_ENGINE_ERROR"],
                error_message=f"Tesseract exited with return code {proc.returncode}.",
            )

        tsv_output = proc.stdout.decode("utf-8", errors="replace")
        words = _parse_tesseract_tsv(tsv_output)
        if not words:
            return OcrEngineResult(
                words=[],
                status="EMPTY",
                mean_confidence=0.0,
                warnings=["EMPTY_IMAGE_PAGE"],
                error_message=None,
            )

        mean_conf = sum(word.confidence for word in words) / len(words)
        return OcrEngineResult(
            words=words,
            status="OK",
            mean_confidence=mean_conf,
            warnings=[],
            error_message=None,
        )
