# DATA-05: Adversarial Redaction Security Suite

- **Task ID**: `DATA-05`
- **Owner**: `CS2` — Hoang Thi Kieu Ly (Security Verification)
- **Reviewer**: `CS1` — Nguyen Quang Anh (Security Engineering)
- **Contributors**: `SE3` (Document/OCR), `SE4` (Data & PDF Engine)
- **Phase**: `Phase 2 / Phase 6 Security Verification`
- **Generator**: `engine/data/adversarial_suite_builder.py`

---

## 1. Overview & Security Guarantees

`evaluation/adversarial_suite/` provides a deterministic, **13-case synthetic adversarial PDF suite** designed to stress-test destructive PDF redaction (`RED-01`..`RED-07`) and independent leak verification (`VER-01`..`VER-03`, `QA-03`).

1. **Zero Real PII**: Every fixture uses strictly synthetic `SYNTHETIC-ADV*` sentinel tokens and test-only numbers (e.g., `900-00-XXXX` prefix).
2. **Reproducible Generation**: Regenerated deterministically via:
   ```bash
   python -m engine.data.adversarial_suite_builder --output-dir evaluation/adversarial_suite
   ```
3. **CORE-02 Visual Coordinates**: All `targets` and `preserved_regions` are defined in `visual_cropbox_top_left` PDF points (`1`-based page numbers), matching `RedactionTarget` (`VER-01`) and `RedactionRegionInput` (`RED-01`).

---

## 2. Suite Inventory (13/13 Adversarial Cases)

| ID | Filename | Attack Vector / Trap | Primary Checks |
| :--- | :--- | :--- | :--- |
| `ADV-01` | `ADV-01-shared-image-xobject.pdf` | Shared RGB Image XObject across Page 1 & Page 2 (redact Page 1 only) | `RED-04`, `VER-02`, `VER-04` |
| `ADV-02` | `ADV-02-shared-smask-png.pdf` | Shared RGBA Image XObject + indirect `/SMask` across 2 pages | `RED-04`, `VER-02`, `VER-04` |
| `ADV-03` | `ADV-03-same-page-dual-image.pdf` | Same Image XObject placed twice on Page 1 (redact 2nd placement only) | `RED-04`, `VER-02`, `VER-04` |
| `ADV-04` | `ADV-04-shared-resources-dict.pdf` | Shared indirect `/Resources` dictionary across Page 1 & Page 2 | `RED-04`, `VER-01`, `VER-04` |
| `ADV-05` | `ADV-05-nested-shared-form-xobject.pdf` | Nested (`/FmOuter` -> `/FmInner`) & shared Form XObject across 2 pages | `RED-04`, `VER-01`, `VER-03` |
| `ADV-06` | `ADV-06-invisible-3tr-ocr-layer.pdf` | Invisible `3 Tr` OCR layer (aligned + 2 pt shifted straddling edge) | `RED-04`, `VER-01`, `VER-02` |
| `ADV-07` | `ADV-07-ligatures-kerning-tj.pdf` | Unicode ligatures (`fi`/`fl`/`ffi`) and kerning-split `TJ` arrays | `RED-03`, `VER-01` |
| `ADV-08` | `ADV-08-tight-line-spacing.pdf` | Tight line spacing (`10 pt` font, `10.5 pt` leading; neighbors preserved) | `RED-02`, `RED-03`, `VER-01` |
| `ADV-09` | `ADV-09-cropbox-rotated-multipage.pdf` | Non-zero `/CropBox [50 50 562 742]` + `/Rotate` `90°`, `180°`, `270°` | `RED-01`, `RED-03`, `VER-01` |
| `ADV-10` | `ADV-10-full-hidden-data-payload.pdf` | Full hidden payload (`/Info`, XMP, `/AcroForm`, annots, `/EmbeddedFiles`, active JS/URI/Launch, `/Outlines`, `/Thumb`, `/PieceInfo`, `/StructTreeRoot`, hidden `/OCProperties`, `/DSS`, `/XFA`) | `RED-05`, `RED-06`, `VER-03` |
| `ADV-11` | `ADV-11-incremental-eof-history.pdf` | Multi-revision incremental save (`>= 2 %%EOF`) retaining Rev 1 secret | `RED-06`, `VER-03`, `qpdf` |
| `ADV-12` | `ADV-12-fake-black-overlay.pdf` | Fake black-box overlay negative self-test (must `FAIL` `VER-01`) | `VER-01`, `VER-02` |
| `ADV-13` | `ADV-13-vector-outlined-text-and-signature.pdf` | Fontless vector-outlined glyphs + straddling blue manual vector signature | `RED-03`, `RED-04`, `VER-02` |

> **Note:** `create_deep_nested_form_xobject_pdf(..., depth=12)` is also exported by `engine.data.adversarial_suite_builder` for fail-closed >10-level Form XObject nesting tests.

---

## 3. Directory Structure

```text
evaluation/adversarial_suite/
├── manifest.json
├── pdfs/
│   ├── ADV-01-shared-image-xobject.pdf
│   └── ... (13 PDFs total)
└── annotations/
    ├── ADV-01-shared-image-xobject.json
    └── ... (13 JSON specs total)
```

---

## 4. Verification

```bash
python -m pytest tests/test_data05_adversarial_suite.py -v
ruff check .
python3 scripts/check_secrets.py --path .
```
