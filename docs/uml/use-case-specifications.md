# Use Case Specifications — PII Detection & Secure PDF Redaction System (MVP)

This document defines Use Case Specifications (`UC-01` through `UC-10`) for the **PII Detection & Secure PDF Redaction System (MVP)**, aligned with UML 2.5 diagrams `01` through `08`. Persisted boxes use visual (rotated) top-left `CropBox` coordinates. All logs, audit trails, and reports enforce a strict zero-raw-PII and zero-secrets policy.

## Summary Matrix

| UC-ID | Use Case Name | Primary Actor | Secondary Actors | UML Relationship | Related Sequence Diagram |
| --- | --- | --- | --- | --- | --- |
| `UC-01` | Authenticate & Manage Session | `Reviewer`, `Admin` | None | — | `02-seq-auth-session` |
| `UC-02` | Upload & Intake Validate PDF | `Reviewer` | None | `<<include>>` `UC-03` | `03-seq-upload-analyze-ml` |
| `UC-03` | Classify Pages, OCR & Detect Bilingual PII | `Reviewer` *(via `UC-02` / `UC-05`)* | None | Included by `UC-02` | `03-seq-upload-analyze-ml` |
| `UC-04` | Review Detected PII & Draw Manual Boxes | `Reviewer` | None | Extended by `UC-05` | `04-seq-review-lock-retry` |
| `UC-05` | Retry Failed Page Analysis | `Reviewer` | None | `<<extend>>` on `UC-04` (`[page FAILED]`) | `04-seq-review-lock-retry` |
| `UC-06` | Lock Immutable Review Revision | `Reviewer` | None | — | `04-seq-review-lock-retry` |
| `UC-07` | Trigger Export & Download Verified PDF | `Reviewer` | None | `<<include>>` `UC-08` | `05-seq-export-redact-verify` |
| `UC-08` | Redact & Verify PDF | `Reviewer` *(via `UC-07`)* | None | Included by `UC-07` | `05-seq-export-redact-verify` |
| `UC-09` | Delete Document & Purge Expired Data | `Reviewer` | `Retention Scheduler` (`<<system timer>>`) | — | `06-seq-delete-retention` |
| `UC-10` | Monitor System Health & Metrics | `Admin` | None | — | — *(covered in `01` & `08`)* |

---

## UC-01: Authenticate & Manage Session

| Field | Content |
| --- | --- |
| **ID** | `UC-01` |
| **Name** | Authenticate & Manage Session |
| **Actor(s)** | `Reviewer` (primary), `Admin` (primary) |
| **Description** | Authenticates active users, issues revocable sessions, and revokes sessions on logout. |
| **Preconditions** | User holds an active `Reviewer` or `Admin` account from an allowed origin. |
| **Postconditions** | Login creates an audited revocable session; logout revokes it and clears cookies. |
| **Main Flow** | 1. Actor submits username and password.<br>2. System checks rate limits, verifies credentials, sets session and CSRF cookies, and audits login.<br>3. Actor logs out with CSRF token; System revokes session and clears cookies. |
| **Alternative Flows** | **A1 (Session Check):** Actor queries session → System returns active profile.<br>**A2 (Auth or CSRF Failure):** Bad credentials, lockout, expired session, or bad CSRF → System denies request *(recoverable)*. |
| **Special Requirements** | - Only `Reviewer` and `Admin` roles exist; sessions are revocable.<br>- Logs never store passwords, tokens, or secrets. |

---

## UC-02: Upload & Intake Validate PDF

| Field | Content |
| --- | --- |
| **ID** | `UC-02` |
| **Name** | Upload & Intake Validate PDF |
| **Actor(s)** | `Reviewer` (primary) |
| **Description** | Quarantines an uploaded PDF, validates structure in isolation, and promotes the original. |
| **Preconditions** | `Reviewer` holds a valid CSRF-protected session and the isolated worker is running. |
| **Postconditions** | Valid PDF becomes an immutable original; invalid PDF is marked rejected. |
| **Main Flow** | 1. Reviewer uploads a PDF with a CSRF token.<br>2. System checks size and header, writes quarantine, and queues analysis.<br>3. Isolated worker validates checksum, absence of encryption, page cap, and stream bounds.<br>4. Worker promotes the original, deletes quarantine, and invokes `UC-03` (`<<include>>`). |
| **Alternative Flows** | **A1 (Bad Upload):** File exceeds cap or lacks PDF header → System aborts upload *(recoverable)*.<br>**A2 (Rejected PDF):** Worker detects encryption, corruption, or bomb → System rejects PDF *(terminating)*. |
| **Special Requirements** | - Entry upload performs zero native PDF parsing.<br>- Promoted original PDFs remain immutable; encrypted PDFs are rejected. |

---

## UC-03: Classify Pages, OCR & Detect Bilingual PII

| Field | Content |
| --- | --- |
| **ID** | `UC-03` |
| **Name** | Classify Pages, OCR & Detect Bilingual PII |
| **Actor(s)** | `Reviewer` (primary, via `UC-02` / `UC-05`) |
| **Description** | Classifies pages, runs extraction or offline OCR, and proposes bilingual PII boxes. |
| **Preconditions** | Document passed intake under an active lease with offline OCR and inference ready. |
| **Postconditions** | Page metadata, preview PNGs, hashed entities, and an initial draft revision are saved. |
| **Main Flow** | 1. Worker classifies pages as native, scanned, or mixed and flags untrusted OCR.<br>2. Worker extracts native text, runs offline bilingual OCR, and renders preview PNGs.<br>3. Internal inference detects Vietnamese and English PII as character offsets only.<br>4. Worker maps offsets to `CropBox` boxes and saves hashed entities and draft regions. |
| **Alternative Flows** | **A1 (Zero PII):** Inference finds zero spans → System saves an empty draft requiring review.<br>**A2 (Page or Inference Error):** Extraction fails or inference times out → System marks failed or retries *(recoverable)*. |
| **Special Requirements** | - Entities map to 6 PII groups (`PERSON`, `EMAIL`, `PHONE`, `ADDRESS`, `DATE`, `ID_NUMBER`).<br>- Untrusted scanner OCR is ignored; handwriting is manual.<br>- Processing runs offline without storing raw PII. |

---

## UC-04: Review Detected PII & Draw Manual Boxes

| Field | Content |
| --- | --- |
| **ID** | `UC-04` |
| **Name** | Review Detected PII & Draw Manual Boxes |
| **Actor(s)** | `Reviewer` (primary) |
| **Description** | Lets the owner inspect safe previews, decide detected PII, and draw manual boxes. |
| **Preconditions** | `Reviewer` owns the analyzed document with no active analysis job. |
| **Postconditions** | Prior revision is superseded and a new audited draft saves regions and reviewed pages. |
| **Main Flow** | 1. Reviewer opens workspace; System verifies ownership and returns metadata and regions.<br>2. System serves safe server-rendered preview PNGs.<br>3. Reviewer decides proposed boxes, draws manual `CropBox` boxes, and marks pages reviewed.<br>4. Reviewer saves with expected revision; System validates bounds and creates a draft. |
| **Alternative Flows** | **A1 (Failed Page):** Page failed analysis → Reviewer triggers `UC-05` (`<<extend>>`) *(recoverable)*.<br>**A2 (Reopen Lock):** Reviewer edits a locked document → System supersedes lock into a draft.<br>**A3 (Conflict or Bounds):** Stale revision or bad bounds → System rejects save *(recoverable)*. |
| **Special Requirements** | - Untrusted PDFs never render in the browser (only safe server-rendered PNGs).<br>- Auto-detected box geometry is immutable; at most one draft revision is active. |

---

## UC-05: Retry Failed Page Analysis

| Field | Content |
| --- | --- |
| **ID** | `UC-05` |
| **Name** | Retry Failed Page Analysis |
| **Actor(s)** | `Reviewer` (primary) |
| **Description** | Extends review to re-analyze a failed page while keeping decisions on other pages. |
| **Preconditions** | `Reviewer` owns the active document with a failed page and no active analysis job. |
| **Postconditions** | Prior revision is superseded, a new draft resets page review, and retry is queued. |
| **Main Flow** | 1. During `UC-04`, Reviewer requests retry on a failed page with a CSRF token.<br>2. System verifies ownership, supersedes the revision into a reset draft, and queues retry.<br>3. Worker re-analyzes the page via `UC-03` and updates its preview and regions. |
| **Alternative Flows** | **A1 (Supersede Lock):** Latest revision was locked → System supersedes lock into a draft.<br>**A2 (Conflict or Failure):** Active job conflicts or retry fails again → System blocks lock *(recoverable)*. |
| **Special Requirements** | - Retrying a page always resets its reviewed status for mandatory re-inspection.<br>- Retrying atomically supersedes any prior draft or locked revision. |

---

## UC-06: Lock Immutable Review Revision

| Field | Content |
| --- | --- |
| **ID** | `UC-06` |
| **Name** | Lock Immutable Review Revision |
| **Actor(s)** | `Reviewer` (primary) |
| **Description** | Freezes a reviewed draft into an immutable locked revision eligible for export. |
| **Preconditions** | `Reviewer` owns the analyzed document with all pages reviewed and zero failed or proposed items. |
| **Postconditions** | Draft becomes an immutable locked revision recording user and timestamp. |
| **Main Flow** | 1. Reviewer requests lock with expected revision and CSRF token.<br>2. System verifies ownership, revision match, all pages reviewed, and zero failed or proposed items.<br>3. System locks the revision and records audit metadata. |
| **Alternative Flows** | **A1 (Idempotent Lock):** Revision is already locked → System returns current locked state.<br>**A2 (Unmet Gate or Conflict):** Unreviewed, failed, proposed, or stale state → System blocks lock *(recoverable)*. |
| **Special Requirements** | - Every page must be visually reviewed (even zero-PII documents), with zero failed pages or unresolved proposed regions.<br>- Locked revisions are immutable. |

---

## UC-07: Trigger Export & Download Verified PDF

| Field | Content |
| --- | --- |
| **ID** | `UC-07` |
| **Name** | Trigger Export & Download Verified PDF |
| **Actor(s)** | `Reviewer` (primary) |
| **Description** | Queues export for a locked revision and streams the verified redacted PDF. |
| **Preconditions** | `Reviewer` owns the active document whose latest revision is locked without active analysis. |
| **Postconditions** | Trigger queues an audited export job; download streams the checksum-verified PDF. |
| **Main Flow** | 1. Reviewer triggers export for the locked revision with a CSRF token.<br>2. System verifies ownership and lock state and queues an audited idempotent export job.<br>3. Worker executes `UC-08` (`<<include>>`) to redact and verify the PDF.<br>4. Reviewer checks the PII-free report and downloads the checksum-verified PDF. |
| **Alternative Flows** | **A1 (Idempotent Trigger):** Matching export exists → System reuses the existing export job.<br>**A2 (Blocked Download):** Verification did not pass, lock changed, or checksum fails → System blocks download *(terminating)*. |
| **Special Requirements** | - Downloads fail closed unless independent verification passes on the current locked revision.<br>- Streaming uses one checksum-verified handle and a sanitized ASCII filename. |

---

## UC-08: Redact & Verify PDF

| Field | Content |
| --- | --- |
| **ID** | `UC-08` |
| **Name** | Redact & Verify PDF |
| **Actor(s)** | `Reviewer` (primary, via `UC-07`) |
| **Description** | Destructively redacts PDF content, strips hidden data, and runs six-check verification. |
| **Preconditions** | Worker holds an export lease for an active document with a verified original and locked revision. |
| **Postconditions** | On pass, the redacted PDF and PII-free report are published; otherwise output is discarded. |
| **Main Flow** | 1. Worker maps target `CropBox` boxes and decouples shared PDF objects.<br>2. Worker destructively removes glyphs, paths, pixels, untrusted OCR, and hidden metadata.<br>3. Zero-PyMuPDF verifier runs `VER-01` through `VER-06`, suppressing rejected regions.<br>4. On pass, worker publishes the redacted PDF and report. |
| **Alternative Flows** | **A1 (Zero Targets):** Locked revision has zero boxes → System still purges metadata and verifies.<br>**A2 (Residual PII):** `VER-06` finds new PII → System discards PDF and opens a draft *(recoverable)*.<br>**A3 (Fail or Delete):** Verification fails, is inconclusive, or document is deleted → System discards PDF *(terminating)*. |
| **Special Requirements** | - Independent verification (`VER-01` through `VER-06`) runs in a zero-PyMuPDF boundary.<br>- Redactions use format-preserving solid black boxes without rasterizing whole pages or inserting text tags.<br>- Reports store zero raw PII. |

---

## UC-09: Delete Document & Purge Expired Data

| Field | Content |
| --- | --- |
| **ID** | `UC-09` |
| **Name** | Delete Document & Purge Expired Data |
| **Actor(s)** | `Reviewer` (primary), `Retention Scheduler` (secondary) |
| **Description** | Erases document PII records and files on deletion or expiry while keeping PII-free audit logs. |
| **Preconditions** | `Reviewer` owns the active document, or `Retention Scheduler` selects expired documents. |
| **Postconditions** | Active jobs are cancelled, PII records and files are erased, and a tombstone and audit log remain. |
| **Main Flow** | 1. Reviewer requests deletion with CSRF token; System verifies ownership.<br>2. System locks the document, cancels active jobs, and scrubs job errors.<br>3. System deletes child records into a tombstone and audits deletion.<br>4. System removes all disk files without following symlinks. |
| **Alternative Flows** | **A1 (Retention Purge):** `Retention Scheduler` runs → System tombstones expired documents and prunes sessions.<br>**A2 (Worker Abort or Non-Owner):** Document is tombstoned or owned by another user → System aborts job or denies delete *(terminating)*. |
| **Special Requirements** | - Deletion erases all PII records and files while preserving a PII-free tombstone and audit log.<br>- Default retention is 7 days with symlink-safe file cleanup. |

---

## UC-10: Monitor System Health & Metrics

| Field | Content |
| --- | --- |
| **ID** | `UC-10` |
| **Name** | Monitor System Health & Metrics |
| **Actor(s)** | `Admin` (primary) |
| **Description** | Exposes health and readiness probes alongside `Admin`-restricted, PII-free operational metrics. |
| **Preconditions** | Service is running; operational metrics additionally require an active `Admin` session. |
| **Postconditions** | Health, readiness, or PII-free metrics and alerts are returned, and unauthorized access is audited. |
| **Main Flow** | 1. Admin requests operational metrics with an authenticated session.<br>2. System validates the active session and confirms the `Admin` role.<br>3. System aggregates job, document, and storage counts with alert states and returns PII-free metrics. |
| **Alternative Flows** | **A1 (Health Probes):** Orchestrator polls liveness or readiness → System checks process, schema, and models.<br>**A2 (Unready or Non-Admin):** Dependencies are unready or caller is non-admin → System fails closed and audits denial *(terminating)*. |
| **Special Requirements** | - Operational metrics are restricted to `Admin` and never expose filenames, usernames, document IDs, or raw PII.<br>- Readiness probes fail closed until database migrations and required models are ready. |
