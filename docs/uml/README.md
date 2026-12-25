# UML 2.5 Documentation Suite — PII Detection & Secure PDF Redaction System (MVP)

This directory contains the 100% English **UML 2.5 architectural diagram suite** and **Use Case Specifications** for the **PII Detection & Secure PDF Redaction System (MVP)**, aligned with [docs/system-architecture.md](../system-architecture.md) and designed at a concise architectural level suitable for A4 reports, presentation slides, and GitHub documentation.

---

## 1. Overview & Conventions

- **Language & Notation:** 100% English technical documentation authored in UML 2.5 using PlantUML (`.puml` sources sharing [`puml/_theme.puml`](puml/_theme.puml)), rendered to both scalable SVG (`images/svg/`) and high-DPI A4/slide-ready PNG (`images/png/`, balanced aspect ratios under PlantUML's 4096 px cap).
- **Concise Architectural Level:** Sequence diagrams fold cross-cutting middleware (`CSRF`, `Owner RBAC`, `AuditLogger`, and per-statement DB commits) into concise API/Service steps while keeping the primary flow and critical security/failure branches (`401`/`429`, `409`/`422`, fail-closed verification, and tombstone cancellation). Class diagrams present the 12 core relational ORM entities (`07`) and 13 architectural service/engine blocks across 4 clear boundaries (`08`).
- **Canonical Actors (3):** `Reviewer`, `Admin`, and `Retention Scheduler` (`<<system timer>>`).
- **Canonical Use Cases (10):** `UC-01` through `UC-10`, with UML 2.5 relationships `UC-02 ..> UC-03 <<include>>`, `UC-05 ..> UC-04 <<extend>>` (`[page FAILED]`), and `UC-07 ..> UC-08 <<include>>`.
- **Canonical 6-Group PII Taxonomy:** All Vietnamese and English model/rule predictions map exhaustively into `PERSON`, `EMAIL`, `PHONE`, `ADDRESS`, `DATE`, and `ID_NUMBER` (with non-target contextual tags dropped prior to overlap arbitration).
- **Visual `CropBox` Coordinate Invariant:** Persisted `review_regions.visual_rects`, frontend SVG overlays, `pdfplumber` (`VER-01`), and `pdftoppm -cropbox` (`VER-02`) share **visual (rotated) top-left `CropBox` points**, while PyMuPDF redaction converts on entry via `page.derotation_matrix`.
- **Independent Zero-PyMuPDF Verification Boundary:** Redaction (`app/redaction/`) uses PyMuPDF (`>= 1.25.0, < 2.0`), whereas independent verification (`app/verification/`, stereotyped `<<zero-PyMuPDF>>`) is strictly forbidden from importing `pymupdf` or `fitz` (verified by automated AST import tests) and relies exclusively on `pdfplumber`/`pdfminer.six`, `poppler-utils` (`pdftoppm`, `pdfimages`), and `pikepdf`/`qpdf`.
- **Zero Raw PII & Zero Secrets Policy:** All UML diagrams, specifications, `audit_logs`, `verification_reports`, and application logs strictly omit raw PII and credentials—recording only UUIDs, check codes (`VER-01`..`VER-06`), counts, and normalized `SHA-256 text_hash` digests.
- **Visual Stereotypes:**
  - Blue / slate / indigo / cyan elements (`<<entity>>`, `<<service>>`, `<<engine>>`): core domain entities, API/application services, and processing engines.
  - Green elements (`<<zero-PyMuPDF>>`): independent verification boundary strictly isolated from PyMuPDF (highlighted in `05` and `08`).
  - Standard UML 2.5 stereotypes: `<<include>>`, `<<extend>>`, and `<<system timer>>`.

---

## 2. Diagram & Artifact Index

| # | Artifact / Diagram | PlantUML Source | Vector (SVG) | Raster (High-DPI PNG) | Recommended A4 Orientation | Mapped Use Cases |
| :-: | :--- | :--- | :--- | :--- | :---: | :--- |
| 01 | **Use-Case Overview** | [`01-use-case-overview.puml`](puml/01-use-case-overview.puml) | [`01-use-case-overview.svg`](images/svg/01-use-case-overview.svg) | [`01-use-case-overview.png`](images/png/01-use-case-overview.png) | Landscape | `UC-01`..`UC-10` |
| 02 | **Sequence — Auth, Session & Login Rate-Limit** | [`02-seq-auth-session.puml`](puml/02-seq-auth-session.puml) | [`02-seq-auth-session.svg`](images/svg/02-seq-auth-session.svg) | [`02-seq-auth-session.png`](images/png/02-seq-auth-session.png) | Portrait / Square | `UC-01` |
| 03 | **Sequence — Upload, Intake Gate, OCR & Bilingual ML** | [`03-seq-upload-analyze-ml.puml`](puml/03-seq-upload-analyze-ml.puml) | [`03-seq-upload-analyze-ml.svg`](images/svg/03-seq-upload-analyze-ml.svg) | [`03-seq-upload-analyze-ml.png`](images/png/03-seq-upload-analyze-ml.png) | Landscape / Square | `UC-02`, `UC-03` |
| 04 | **Sequence — Review Studio, Failed-Page Retry & Lock** | [`04-seq-review-lock-retry.puml`](puml/04-seq-review-lock-retry.puml) | [`04-seq-review-lock-retry.svg`](images/svg/04-seq-review-lock-retry.svg) | [`04-seq-review-lock-retry.png`](images/png/04-seq-review-lock-retry.png) | Portrait / Square | `UC-04`, `UC-05`, `UC-06` |
| 05 | **Sequence — Export, Redaction, Verification & Download** | [`05-seq-export-redact-verify.puml`](puml/05-seq-export-redact-verify.puml) | [`05-seq-export-redact-verify.svg`](images/svg/05-seq-export-redact-verify.svg) | [`05-seq-export-redact-verify.png`](images/png/05-seq-export-redact-verify.png) | Landscape | `UC-07`, `UC-08` |
| 06 | **Sequence — Tombstone Delete & Retention Purge** | [`06-seq-delete-retention.puml`](puml/06-seq-delete-retention.puml) | [`06-seq-delete-retention.svg`](images/svg/06-seq-delete-retention.svg) | [`06-seq-delete-retention.png`](images/png/06-seq-delete-retention.png) | Landscape | `UC-09` |
| 07 | **Class Diagram (1/2) — Domain & Data Model** | [`07-class-domain-model.puml`](puml/07-class-domain-model.puml) | [`07-class-domain-model.svg`](images/svg/07-class-domain-model.svg) | [`07-class-domain-model.png`](images/png/07-class-domain-model.png) | Landscape | `UC-01`..`UC-10` |
| 08 | **Class Diagram (2/2) — Service, Worker & Engine Architecture** | [`08-class-service-engine.puml`](puml/08-class-service-engine.puml) | [`08-class-service-engine.svg`](images/svg/08-class-service-engine.svg) | [`08-class-service-engine.png`](images/png/08-class-service-engine.png) | Landscape | `UC-01`..`UC-10` |
| — | **Use Case Specifications (Markdown)** | [`use-case-specifications.md`](use-case-specifications.md) | — | — | Portrait | `UC-01`..`UC-10` |
| — | **Use Case Specifications (DOCX)** | [`use-case-specifications.docx`](use-case-specifications.docx) | — | — | Portrait | `UC-01`..`UC-10` |

---

## 3. Architecture Traceability Matrix

The table below maps the architectural UML blocks (`07`, `08`) and use cases (`UC-01`..`UC-10`) to their corresponding repository modules.

| Domain / Subsystem | Architectural UML Blocks / Entities | Mapped UCs | Repository Area |
| :--- | :--- | :--- | :--- |
| **API Gateway, Auth, CSRF, RBAC & Audit** | `ApiGateway`, `SecurityGuard`, `AuditLogger` | `UC-01`, `UC-02`, `UC-04`..`UC-10` | `app/main.py`, `app/api/routes/`, `app/security/` |
| **Core Application Services & Storage** | `ReviewService`, `ExportService`, `RetentionService`, `DocumentStore` | `UC-02`, `UC-04`..`UC-07`, `UC-09` | `app/services/`, `app/storage/local_store.py` |
| **Relational Domain Model (12 ORM Entities)** | `User`, `Session`, `LoginRateLimit`, `AuditLog`, `Document`, `DocumentPage`, `DetectedEntity`, `Job`, `ReviewRevision`, `ReviewRegion`, `ExportArtifact`, `VerificationReport` | `UC-01`..`UC-10` | `app/db/models.py`, `app/contracts/` |
| **Async Worker, Sandbox & Intake Gate** | `WorkerOrchestrator`, `SubprocessSandbox` | `UC-02`, `UC-03`, `UC-08`, `UC-09` | `app/worker/` |
| **3-Way Classification, OCR & Region Mapping** | `OcrExtractor` (`NATIVE` / `SCANNED_FLATTENED` / `MIXED`) | `UC-03` | `app/ocr/` |
| **Bilingual Hybrid ML Service (VI + EN)** | `BilingualMlService` (6 canonical groups, offset-only spans) | `UC-03`, `UC-08` | `app/ml_service/` |
| **Format-Preserving PyMuPDF Redaction Engine** | `RedactionEngine` (XObject decoupling, glyph/pixel removal, hidden-data purge) | `UC-08` | `app/redaction/` |
| **Independent Zero-PyMuPDF Verification (`VER-01`..`VER-06`)** | `VerificationRunner <<zero-PyMuPDF>>` (`pdfplumber`, `poppler-utils`, `pikepdf`/`qpdf`, residual PII rescan) | `UC-08` | `app/verification/` |

---

## 4. Explicitly Out of Scope

Per [docs/system-architecture.md](../system-architecture.md) and the MVP boundary, the following items are intentionally excluded from the UML models, Use Case Specifications (`UC-01`..`UC-10`), and MVP deliverables:

1. **Unbacked Frontend Mock Screens (`frontend/Dlp.jsx`, `frontend/Policy.jsx`):** Prototype UI views without MVP backend API contracts or domain entities.
2. **Unused `viewer` Role:** Only `reviewer` and `admin` roles exist in MVP authentication and RBAC enforcement.
3. **Automatic Handwriting & Signature OCR:** Handwritten notes and signatures are never auto-OCR'd; reviewers annotate them with manual bounding boxes (`MANUAL` regions) in `UC-04`.
4. **Non-PDF Input Formats:** `DOCX`, standalone raster images, and spreadsheets are excluded; only `application/pdf` (`%PDF-`) inputs are accepted.
5. **Password-Cracking / Encrypted PDF Decryption:** Password-protected or `/Encrypt` PDFs are rejected deterministically at intake (`PDF_ENCRYPTED`).
6. **In-PDF Visual Replacement Tags & Full-Page Rasterized PDFs:** Redactions always use format-preserving solid black boxes `(0, 0, 0)` keeping non-redacted native text selectable and searchable; replacement tags (e.g., `[EMAIL]`) and raster-only PDF output are excluded.

---

## 5. How to Re-Render Diagrams & Regenerate DOCX

### Option A: Local PlantUML CLI (Recommended Offline)

Ensure Java and PlantUML (with Graphviz `dot`) are installed, then run from the repository root:

```bash
# Render vector SVG diagrams
plantuml -tsvg -o ../images/svg docs/uml/puml/0*.puml

# Render high-resolution A4/slide-ready PNG diagrams
plantuml -tpng -o ../images/png docs/uml/puml/0*.puml
```

### Option B: Kroki HTTP Renderer (When Local Java/PlantUML Is Unavailable)

Because each diagram uses `!include _theme.puml`, inline `_theme.puml` before posting to a Kroki instance (local `http://localhost:8000` or `https://kroki.io`):

```bash
python3 - <<'PY'
import pathlib, subprocess

puml_dir = pathlib.Path("docs/uml/puml")
theme = (puml_dir / "_theme.puml").read_text(encoding="utf-8")

for src in sorted(puml_dir.glob("0*.puml")):
    body = src.read_text(encoding="utf-8").replace("!include _theme.puml", theme).encode("utf-8")
    for fmt, out_dir in (("svg", "docs/uml/images/svg"), ("png", "docs/uml/images/png")):
        out_path = pathlib.Path(out_dir, f"{src.stem}.{fmt}")
        subprocess.run(
            ["curl", "-sS", "--fail", "--max-time", "30", "-X", "POST",
             "-H", "Content-Type: text/plain; charset=utf-8",
             "--data-binary", "@-",
             f"https://kroki.io/plantuml/{fmt}",
             "-o", str(out_path)],
            input=body,
            check=True,
        )
        print(f"Rendered {out_path}")
PY
```

### Regenerating `use-case-specifications.docx`

Convert [`use-case-specifications.md`](use-case-specifications.md) deterministically into `use-case-specifications.docx` using `python-docx` (preserving the Summary Matrix and all 10 ten-row specification tables with `<br>` converted to clean line breaks inside each cell):

```bash
python3 - <<'PY'
import pathlib, re
from docx import Document
from docx.shared import Inches, Pt

md_path = pathlib.Path("docs/uml/use-case-specifications.md")
docx_path = pathlib.Path("docs/uml/use-case-specifications.docx")
doc = Document()

for section in doc.sections:
    section.top_margin = section.bottom_margin = Inches(0.75)
    section.left_margin = section.right_margin = Inches(0.75)

lines = md_path.read_text(encoding="utf-8").splitlines()
i = 0
while i < len(lines):
    line = lines[i].strip()
    if not line or line == "---":
        i += 1
        continue
    if line.startswith("# "):
        doc.add_heading(line[2:].strip(), level=0)
        i += 1
    elif line.startswith("## "):
        doc.add_heading(line[3:].strip(), level=1)
        i += 1
    elif line.startswith("|"):
        rows = []
        while i < len(lines) and lines[i].strip().startswith("|"):
            raw = lines[i].strip().strip("|")
            cells = [c.strip() for c in re.split(r"(?<!\\)\|", raw)]
            if not all(set(c) <= set("-: ") for c in cells):
                rows.append([c.replace(r"\|", "|") for c in cells])
            i += 1
        if rows:
            tbl = doc.add_table(rows=len(rows), cols=len(rows[0]))
            tbl.style = "Table Grid"
            for r_idx, row in enumerate(rows):
                for c_idx, val in enumerate(row):
                    cell = tbl.cell(r_idx, c_idx)
                    parts = [
                        re.sub(r"`([^`]+)`", r"\1",
                            re.sub(r"\*([^*]+)\*", r"\1",
                                re.sub(r"\*\*(.*?)\*\*", r"\1", p)
                            )
                        ).replace("&nbsp;", " ")
                        for p in val.split("<br>")
                    ]
                    cell.text = "\n".join(parts)
                    if r_idx == 0:
                        for p in cell.paragraphs:
                            for run in p.runs:
                                run.bold = True
            doc.add_paragraph("")
    else:
        p = doc.add_paragraph(re.sub(r"\*\*(.*?)\*\*", r"\1", line))
        p.paragraph_format.space_after = Pt(6)
        i += 1

doc.save(docx_path)
print(f"Generated {docx_path}")
PY
```
