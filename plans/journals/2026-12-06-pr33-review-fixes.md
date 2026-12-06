# PR #33 Review Fixes & Contract Alignment

- **Date:** 2026-12-06
- **Branch:** `feat/studio-viewer-review-upgrade` (merged latest `origin/main` @ `c996e50`)

## Resolved Review Findings

1. **Critical #1 — Infinite `markPageViewed` loop & duplicate in-flight saves (`App.jsx`, `Studio.jsx`):** Stabilized `markPageViewed` via `useCallback` + `enqueueMutation` (`useCallback`), tracked `onMarkPageViewedRef`, and guarded with per-`(docId, pageNumber, revisionNo, reloadToken)` `attemptedViewKeyRef` so auto-marking fires at most once per page view until reload/retry.
2. **Critical #2 — CORE-02/CORE-03 region status contract mismatch (`reviewAdapter.js`):** Added explicit bidirectional mappers `fromBackendRegionStatus` / `toBackendRegionStatus` (`PROPOSED <-> pending`, `ACCEPTED <-> accepted`, `REJECTED <-> rejected`, `MANUAL <-> accepted + provenance:'manual'`, unrecognized fail-safe `'pending'`). Verified alignment against `app/contracts/api.py:11`.
3. **Critical #3 — HTTP startup `404` on hardcoded `DEFAULT_DOC_ID` (`App.jsx`):** Loaded `listReviewDocuments()` first, selected `DEFAULT_DOC_ID` when present or `list[0].id` fallback, and handled empty document lists cleanly.
4. **Important #4 — No-op edits superseding `LOCKED` (`PageViewerCanvas.jsx`, `App.jsx`):** Skipped `onUpdateRegionRects` when pointer up produces an identical rect (`rectsEqual`), and skipped no-op mutations in `setRegions`.
5. **Important #5 — Document switch async race conditions (`App.jsx`):** Added monotonic `loadSeqRef` and `activeDocIdRef` guards across `init`, `fetchAndActivateDoc`, `enqueueMutation`, `stepHistory`, `retryPage`, and `lock`.
6. **Important #6 — Preview URL allowlist bypass (`reviewAdapter.js`):** Rejected backslashes & ASCII control characters in `isAllowedPreviewUrl` and verified same-origin relative URLs with `new URL(trimmed, 'http://localhost').origin`.
7. **Important #7 — Stale closure delete & manual ID collision (`Studio.jsx`):** Switched manual delete in `keep()` to functional updater `(items) => items.filter(...)`, generated IDs via `crypto.randomUUID()`, and removed deprecated `conf`.
8. **Important #8 — Snake_case `locked_revision` & neutral DLP state (`reviewAdapter.js`, `App.jsx`, `Dlp.jsx`):** Normalized `locked_revision` fields/entities, guarded `updated.lockedRevision?.id`, and showed neutral `"Chờ khóa"` / unverified copy in `Dlp.jsx` when `!isLocked`.
9. **Important #9 & Suggestions:** Reconciled `plan.md` with an `Amendments` section, kept `PageViewerCanvas` mounted across draw-mode toggles, wired `#undoBtn`/`#redoBtn` toolbar buttons using `canUndo`/`canRedo`, removed unused `createInitialReviewState()` & deprecated `conf` fields in `sampleDocuments.js`, added empty-pages guard in `Studio.jsx`, and wrapped `decodeURIComponent` in `readCsrfToken` with `try/catch`.

## Verification

- `ALL_PR33_REVIEW_FIX_UNIT_CHECKS_PASSED` (Node ESM checks covering status mappers, URL guard, malformed CSRF token, snake_case `locked_revision`, `studioShortcuts.js`, `taxonomy.js`, `regionHelpers.js`, `sampleDocuments.js`).
- `VITE_REVIEW_ADAPTER_MODE=http npm --prefix frontend run build` (`422ms`) & `npm --prefix frontend run build` (`344ms`) exited `0`.
- `$env:PLAYWRIGHT_CHANNEL = 'chrome'; npm --prefix frontend run test:e2e -- --workers=1`: **38 passed (1.8m)** (`19 desktop` + `19 mobile`, `0` failed, `0` skipped); `PORT_4175_CLEAN`.
