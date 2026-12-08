"""UUID-scoped local storage for quarantine PDFs and safe server-rendered previews (BE-04, BE-05).

Never imports PyMuPDF/fitz or any native PDF parser: intake checks are strictly
limited to `%PDF-` magic-byte header verification, byte size streaming cap, and SHA-256.
"""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from typing import BinaryIO, Iterable, Tuple

from app.security.errors import ApiException

_PDF_MAGIC = b"%PDF-"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_CHUNK_SIZE = 64 * 1024
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_filename(raw_name: str | None) -> str:
    """Strip path traversal components and control characters from client-supplied filenames."""
    if not raw_name:
        return "document.pdf"
    normalized = raw_name.replace("\\", "/")
    base = normalized.rsplit("/", 1)[-1]
    cleaned = _CONTROL_CHARS_RE.sub("", base).strip().strip(".")
    if not cleaned:
        return "document.pdf"
    return cleaned[:255]


def _assert_safe_doc_id(doc_id: str) -> str:
    if not _SAFE_ID_RE.fullmatch(doc_id):
        raise ApiException(
            status_code=422,
            error_code="INVALID_DOCUMENT_ID",
            message="Invalid document identifier.",
        )
    return doc_id


class LocalDocumentStore:
    """Manages quarantine uploads and authenticated private preview reads."""

    def __init__(self, *, storage_root: Path, temp_storage_dir: Path) -> None:
        self.storage_root = storage_root.resolve()
        self.temp_storage_dir = temp_storage_dir.resolve()

    def ensure_dirs(self) -> None:
        """Create required private and temporary storage subdirectories."""
        self.temp_storage_dir.mkdir(parents=True, exist_ok=True)
        for sub in ("originals", "previews", "exports"):
            (self.storage_root / sub).mkdir(parents=True, exist_ok=True)

    def write_quarantine_pdf(
        self,
        *,
        doc_id: str,
        stream: BinaryIO,
        max_size_bytes: int,
    ) -> Tuple[Path, int, str]:
        """Stream an uploaded PDF into quarantine while enforcing %PDF- header and size cap.

        Deletes the partial temp file on any validation or I/O error so zero orphan files remain.
        """
        safe_id = _assert_safe_doc_id(doc_id)
        self.temp_storage_dir.mkdir(parents=True, exist_ok=True)

        target = (self.temp_storage_dir / f"quarantine_{safe_id}.pdf").resolve()
        if not target.is_relative_to(self.temp_storage_dir):
            raise ApiException(
                status_code=400,
                error_code="INVALID_STORAGE_PATH",
                message="Invalid quarantine destination.",
            )

        hasher = hashlib.sha256()
        total_bytes = 0
        header_buf = bytearray()
        header_checked = False
        created = False

        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
            created = True
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = stream.read(_CHUNK_SIZE)
                    if not chunk:
                        break
                    total_bytes += len(chunk)
                    if total_bytes > max_size_bytes:
                        raise ApiException(
                            status_code=413,
                            error_code="PAYLOAD_TOO_LARGE",
                            message="Uploaded PDF exceeds maximum allowed file size.",
                        )
                    if not header_checked:
                        need = len(_PDF_MAGIC) - len(header_buf)
                        header_buf.extend(chunk[:need])
                        if len(header_buf) >= len(_PDF_MAGIC):
                            if bytes(header_buf) != _PDF_MAGIC:
                                raise ApiException(
                                    status_code=422,
                                    error_code="INVALID_PDF_FILE",
                                    message="Uploaded file is not a valid PDF document.",
                                )
                            header_checked = True
                    hasher.update(chunk)
                    out.write(chunk)

            if total_bytes < len(_PDF_MAGIC) or not header_checked:
                raise ApiException(
                    status_code=422,
                    error_code="INVALID_PDF_FILE",
                    message="Uploaded file is empty or not a valid PDF document.",
                )
        except Exception:
            if created:
                self.delete_file_quiet(target)
            raise

        return target, total_bytes, hasher.hexdigest()

    def resolve_preview_png(self, *, doc_id: str, page_number: int) -> Path:
        """Resolve and validate an authenticated server-rendered preview PNG on disk."""
        safe_id = _assert_safe_doc_id(doc_id)
        if page_number < 1:
            raise ApiException(
                status_code=422,
                error_code="INVALID_PAGE_NUMBER",
                message="Page number must be >= 1.",
            )

        previews_root = (self.storage_root / "previews").resolve()
        candidate = (previews_root / safe_id / f"page_{page_number}.png").resolve()
        if not candidate.is_relative_to(previews_root):
            raise ApiException(
                status_code=404,
                error_code="PREVIEW_NOT_FOUND",
                message="Page preview not found.",
            )
        if not candidate.is_file():
            raise ApiException(
                status_code=404,
                error_code="PREVIEW_NOT_READY",
                message="Page preview is not available yet.",
            )
        try:
            with open(candidate, "rb") as fh:
                sig = fh.read(len(_PNG_MAGIC))
        except OSError as exc:
            raise ApiException(
                status_code=404,
                error_code="PREVIEW_NOT_FOUND",
                message="Page preview could not be read.",
            ) from exc

        if sig != _PNG_MAGIC:
            raise ApiException(
                status_code=500,
                error_code="CORRUPT_PREVIEW_ARTIFACT",
                message="Page preview artifact is invalid.",
            )
        return candidate

    def resolve_export_pdf(self, *, export_storage_path: str) -> Path:
        """Resolve and validate a verified export PDF strictly inside storage_root/exports."""
        if not export_storage_path or not export_storage_path.strip():
            raise ApiException(
                status_code=404,
                error_code="EXPORT_ARTIFACT_MISSING",
                message="Export artifact file is not available.",
            )
        exports_root = (self.storage_root / "exports").resolve()
        raw_path = Path(export_storage_path)
        if raw_path.is_symlink():
            raise ApiException(
                status_code=404,
                error_code="EXPORT_ARTIFACT_MISSING",
                message="Export artifact file is not available.",
            )
        candidate = raw_path.resolve()
        if not candidate.is_relative_to(exports_root) or not candidate.is_file():
            raise ApiException(
                status_code=404,
                error_code="EXPORT_ARTIFACT_MISSING",
                message="Export artifact file is not available.",
            )
        try:
            with open(candidate, "rb") as fh:
                sig = fh.read(len(_PDF_MAGIC))
        except OSError as exc:
            raise ApiException(
                status_code=404,
                error_code="EXPORT_ARTIFACT_MISSING",
                message="Export artifact could not be read.",
            ) from exc
        if sig != _PDF_MAGIC:
            raise ApiException(
                status_code=500,
                error_code="CORRUPT_EXPORT_ARTIFACT",
                message="Export artifact failed integrity checks.",
            )
        return candidate

    @staticmethod
    def compute_sha256(path: Path) -> str:
        """Compute hex SHA-256 checksum of an on-disk file in bounded chunks."""
        hasher = hashlib.sha256()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(_CHUNK_SIZE)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()

    def _is_within_managed_roots(self, candidate: Path) -> bool:
        return candidate.is_relative_to(self.storage_root) or candidate.is_relative_to(
            self.temp_storage_dir
        )

    def _purge_tree_safe(self, root_dir: Path) -> int:
        """Recursively delete files under root_dir without ever following symlinks."""
        if not root_dir.exists() and not root_dir.is_symlink():
            return 0
        if root_dir.is_symlink():
            self.delete_file_quiet(root_dir)
            return 1
        resolved_root = root_dir.resolve()
        if not self._is_within_managed_roots(resolved_root):
            return 0

        removed = 0
        for current, dirs, files in os.walk(resolved_root, topdown=False, followlinks=False):
            current_path = Path(current)
            for fname in files:
                fpath = current_path / fname
                try:
                    fpath.unlink()
                    removed += 1
                except OSError:
                    pass
            for dname in dirs:
                dpath = current_path / dname
                try:
                    if dpath.is_symlink():
                        dpath.unlink()
                        removed += 1
                    else:
                        dpath.rmdir()
                except OSError:
                    pass
        try:
            resolved_root.rmdir()
        except OSError:
            pass
        return removed

    def purge_document_artifacts(
        self,
        *,
        doc_id: str,
        extra_paths: Iterable[str] = (),
        job_ids: Iterable[str] = (),
    ) -> int:
        """Purge all quarantine, original, preview, export, and temp staging files for doc_id."""
        safe_id = _assert_safe_doc_id(doc_id)
        removed = 0

        candidate_files = [
            self.temp_storage_dir / f"quarantine_{safe_id}.pdf",
            self.storage_root / "originals" / f"{safe_id}.pdf",
        ]
        for raw_extra in extra_paths:
            if not raw_extra or not raw_extra.strip():
                continue
            extra_path = Path(raw_extra)
            if extra_path.is_symlink():
                # Only unlink symlink itself if its parent sits inside managed roots
                if self._is_within_managed_roots(extra_path.parent.resolve()):
                    candidate_files.append(extra_path)
            else:
                resolved_extra = extra_path.resolve()
                if self._is_within_managed_roots(resolved_extra):
                    candidate_files.append(resolved_extra)

        seen_files: set[Path] = set()
        for fpath in candidate_files:
            if fpath in seen_files:
                continue
            seen_files.add(fpath)
            if fpath.is_symlink() or fpath.is_file():
                try:
                    fpath.unlink()
                    removed += 1
                except OSError:
                    pass

        removed += self._purge_tree_safe(self.storage_root / "previews" / safe_id)
        removed += self._purge_tree_safe(self.storage_root / "exports" / safe_id)

        for raw_job_id in job_ids:
            if not raw_job_id or not _SAFE_ID_RE.fullmatch(raw_job_id):
                continue
            removed += self._purge_tree_safe(self.temp_storage_dir / raw_job_id)
            removed += self._purge_tree_safe(self.temp_storage_dir / f"export_{raw_job_id}")

        return removed

    def purge_unreferenced_exports(
        self,
        *,
        referenced_paths: Iterable[str],
        min_age_seconds: int = 60,
        now_timestamp: float | None = None,
    ) -> int:
        """Remove unreferenced export files older than min_age_seconds under storage_root/exports."""
        import time

        exports_root = (self.storage_root / "exports").resolve()
        if not exports_root.is_dir():
            return 0

        keep: set[Path] = set()
        for raw_path in referenced_paths:
            if not raw_path or not raw_path.strip():
                continue
            p = Path(raw_path)
            if p.is_symlink():
                continue
            resolved = p.resolve()
            if resolved.is_relative_to(exports_root):
                keep.add(resolved)

        cutoff_ts = (now_timestamp if now_timestamp is not None else time.time()) - max(
            0, min_age_seconds
        )
        removed = 0
        for current, dirs, files in os.walk(exports_root, topdown=False, followlinks=False):
            current_path = Path(current)
            for fname in files:
                fpath = current_path / fname
                try:
                    if fpath.is_symlink():
                        fpath.unlink()
                        removed += 1
                    elif fpath.resolve() not in keep:
                        if min_age_seconds > 0 and fpath.stat().st_mtime > cutoff_ts:
                            continue
                        fpath.unlink()
                        removed += 1
                except OSError:
                    pass
            for dname in dirs:
                dpath = current_path / dname
                try:
                    if dpath.is_symlink():
                        dpath.unlink()
                        removed += 1
                    elif not any(dpath.iterdir()):
                        dpath.rmdir()
                except OSError:
                    pass
        return removed

    @staticmethod
    def delete_file_quiet(path: Path) -> None:
        """Best-effort removal of a temporary or orphaned file."""
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
        except OSError:
            pass
