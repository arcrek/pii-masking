# Studio Keyboard Shortcuts, Per-Document Undo/Redo & Auto Page-View Tracking

- **Date:** 2026-12-06
- **Scope:** Strictly inside `frontend/` (`studioShortcuts.js`, `App.jsx`, `Studio.jsx`, `EntitySidebar.jsx`, `Dlp.jsx`, `reviewAdapter.js`, `studio.css`, `tests/studio.spec.js`).

## Summary of Changes

1. **Auto Page-View Tracking (`App.jsx`, `Studio.jsx`, `reviewAdapter.js`, `Dlp.jsx`, `studio.css`)**
   - Replaced manual `#pageReviewedCheckbox` with automatic `markPageViewed(expectedDocId, pageNumber)` triggered when each non-`FAILED` page is visited in Studio (`recordHistory: false`).
   - Preserved current-page viewed status on bulk actions (`skipPageInvalidation`) while still resetting any other affected pages; Lock Gate continues blocking on unvisited pages, pending regions, or `FAILED` pages.

2. **Studio Keyboard Shortcuts & `?` Lookup (`studioShortcuts.js`, `Studio.jsx`, `EntitySidebar.jsx`, `studio.css`)**
   - Created `frontend/studioShortcuts.js` with `MAX_HISTORY_STEPS = 30`, static `STUDIO_SHORTCUTS`, `isShortcutBlockedByTarget` (blocks IME `isComposing`, form fields, and open `<dialog>` except allowed `#shortcutHelpDialog`), and `findNextPendingRegionId`.
   - Added physical-key (`event.code`) shortcuts in `Studio.jsx`:
     - `KeyA` / `KeyX` (accept / reject AI with auto-advance to next `pending`), `ArrowUp` / `ArrowDown` (cross-page selection), `Delete` / `Backspace` (manual regions only).
     - `KeyD` / `Escape` (toggle/cancel draw), `BracketLeft`/`BracketRight` + `PageUp`/`PageDown` (page prev/next), `Equal`/`Minus`/`Digit0` + Numpad (zoom 50%–300%/100%), `KeyR` (rotate view 90°).
     - `?` toggles `<dialog id="shortcutHelpDialog">` (`#shortcutHelpBtn` / `#closeShortcutHelpBtn`).
   - Added `.studio-kbd` `<kbd>` hints visible on desktop and hidden under `@media (max-width:767px)`.

3. **Per-Document `Ctrl+Z` / `Ctrl+Y` (`Ctrl+Shift+Z`) Undo/Redo (`App.jsx`)**
   - Recorded snapshots (`regions`, `reviewedPages`, `selected`) in `enqueueMutation` only when `recordHistory !== false` and pushed to `historyRef` after `saveReviewDecisions` succeeds.
   - Blocked & cleared undo/redo stacks upon `LOCKED` (`lock()`), document switch (`selectDoc()`), failed-page retry (`retryPage()`), and `AuthError`.

## Verification

- `node --input-type=module -` unit check on `studioShortcuts.js`: `STUDIO_SHORTCUTS_UNIT_OK`.
- `VITE_REVIEW_ADAPTER_MODE=http npm --prefix frontend run build`: exited `0` (`515ms`, 44 modules).
- `npm --prefix frontend run build`: exited `0` (`341ms`, 44 modules).
- `$env:PLAYWRIGHT_CHANNEL = 'chrome'; npm --prefix frontend run test:e2e -- --workers=1`: **36 passed (1.6m)** across `desktop` (`1440×900`) and `mobile` (`390×844`), 0 failed, 0 skipped.
