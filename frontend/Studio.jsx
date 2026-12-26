import { useEffect, useRef, useState } from 'react'
import { formatPageWarning } from './dlpHelpers'
import EntitySidebar from './EntitySidebar'
import PageViewerCanvas from './PageViewerCanvas'
import {
  STUDIO_SHORTCUTS,
  findNextPendingRegionId,
  isShortcutBlockedByTarget,
} from './studioShortcuts'

function createManualRegionId() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `manual-${crypto.randomUUID()}`
  }
  return `manual-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
}

export default function Studio({
  doc,
  docList,
  activeDocId,
  onSelectDoc,
  entities,
  setEntities,
  selected,
  setSelected,
  stamp,
  setStamp,
  onMarkPageViewed,
  onRetryFailedPage,
  canUndo,
  canRedo,
  onUndo,
  onRedo,
  adapterError,
  onReloadLatest,
  reloadToken = 0,
  isMockMode,
  isSwitchingDoc = false,
  retryingPage = false,
  lock,
  notify,
}) {
  const [currentPage, setCurrentPage] = useState(1)
  const [zoom, setZoom] = useState(1)
  const [viewRotation, setViewRotation] = useState(0)
  const [drawing, setDrawing] = useState(false)
  const [cursor, setCursor] = useState(null)
  const [baseScale, setBaseScale] = useState(1)
  const [activeGroup, setActiveGroup] = useState('ALL')
  const scrollRef = useRef(null)
  const shortcutDialogRef = useRef(null)
  const shortcutHandlerRef = useRef(null)
  const onMarkPageViewedRef = useRef(onMarkPageViewed)
  onMarkPageViewedRef.current = onMarkPageViewed
  const attemptedViewKeyRef = useRef(null)
  const rows = useRef({})
  const hideButton = useRef(null)
  const keepButton = useRef(null)

  const pages = Array.isArray(doc.pages) ? doc.pages : []
  const pageCount = pages.length
  const safePageNumber = pageCount > 0 ? Math.max(1, Math.min(pageCount, currentPage)) : 1
  const page = pageCount > 0 ? pages[safePageNumber - 1] : null
  const pageRegions = page ? entities.filter((item) => item.pageNumber === page.pageNumber) : []
  const filteredRegions =
    activeGroup === 'ALL'
      ? entities
      : entities.filter((item) => item.canonicalGroup === activeGroup)

  const index = entities.findIndex((item) => item.id === selected)
  const entity = index >= 0 ? entities[index] : null
  const manual = Boolean(entity && entity.provenance === 'manual')
  const hidden = Boolean(entity && entity.status === 'accepted')
  const reviewedPages = doc.reviewedPages || {}
  const pageViewed = Boolean(page && reviewedPages[page.pageNumber])

  function toggleShortcutDialog() {
    const dialog = shortcutDialogRef.current
    if (!dialog) return
    if (dialog.open) dialog.close()
    else dialog.showModal()
  }

  useEffect(() => {
    attemptedViewKeyRef.current = null
    setCurrentPage(1)
    setZoom(1)
    setViewRotation(0)
    setDrawing(false)
    setCursor(null)
    setActiveGroup('ALL')
  }, [activeDocId])

  useEffect(() => {
    attemptedViewKeyRef.current = null
  }, [reloadToken])

  useEffect(() => {
    if (!doc || doc.id !== activeDocId || !page) return
    if (page.quality === 'FAILED' || pageViewed) return
    const attemptKey = `${doc.id}:${page.pageNumber}:${doc.revisionNo}:${reloadToken}`
    if (attemptedViewKeyRef.current === attemptKey) return
    attemptedViewKeyRef.current = attemptKey
    onMarkPageViewedRef.current?.(doc.id, page.pageNumber)
  }, [doc?.id, doc?.revisionNo, activeDocId, page?.pageNumber, page?.quality, pageViewed, reloadToken])

  useEffect(() => {
    function handleWindowKeyDown(event) {
      shortcutHandlerRef.current?.(event)
    }
    window.addEventListener('keydown', handleWindowKeyDown)
    return () => window.removeEventListener('keydown', handleWindowKeyDown)
  }, [])

  useEffect(() => {
    const el = scrollRef.current
    if (!el || !page) return
    function measure() {
      const style = getComputedStyle(el)
      const padX = parseFloat(style.paddingLeft) + parseFloat(style.paddingRight)
      const availW = Math.max(240, el.clientWidth - padX)
      const refWidth = viewRotation % 180 === 90 ? page.visualHeight : page.visualWidth
      setBaseScale(Math.min(1, availW / refWidth))
    }
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(measure)
    ro.observe(el)
    return () => ro.disconnect()
  }, [page?.visualWidth, page?.visualHeight, viewRotation])

  function selectField(id) {
    const target = entities.find((item) => item.id === id)
    if (target && target.pageNumber !== safePageNumber) {
      setCurrentPage(target.pageNumber)
    }
    setSelected(id)
    rows.current[id]?.focus({ preventScroll: true })
  }

  function handleSelectGroup(nextGroup) {
    setActiveGroup(nextGroup)
    const matching =
      nextGroup === 'ALL'
        ? entities
        : entities.filter((item) => item.canonicalGroup === nextGroup)
    if (matching.length === 0) {
      setSelected(null)
    } else if (!matching.some((item) => item.id === selected)) {
      selectField(matching[0].id)
    }
  }

  function decide(status, { autoAdvance = false } = {}) {
    if (isSwitchingDoc || !entity) return
    const offPageInvalidation =
      entity.pageNumber !== safePageNumber ? [entity.pageNumber] : []
    const nextId = autoAdvance
      ? findNextPendingRegionId(filteredRegions, entity.id, safePageNumber)
      : null
    setEntities(
      (items, resolvedId) =>
        items.map((item) => (item.id === resolvedId ? { ...item, status } : item)),
      {
        targetId: entity.id,
        baseRegions: entities,
        invalidatePages: offPageInvalidation,
        ...(nextId ? { nextSelected: nextId } : {}),
      },
    )
    if (nextId) {
      selectField(nextId)
      return
    }
    if (!autoAdvance) {
      const next = status === 'accepted' ? keepButton : hideButton
      requestAnimationFrame(() => next.current?.focus({ preventScroll: true }))
    }
  }

  function keep({ autoAdvance = false, allowManualDelete = true } = {}) {
    if (isSwitchingDoc || !entity) return
    if (manual) {
      if (!allowManualDelete) return
      const targetId = entity.id
      const remaining = entities.filter((item) => item.id !== targetId)
      const remainingOnPage = remaining.filter((item) => item.pageNumber === safePageNumber)
      const samePageIndex = pageRegions.findIndex((item) => item.id === targetId)
      const fallbackId =
        remainingOnPage.length > 0
          ? remainingOnPage[Math.min(Math.max(0, samePageIndex), remainingOnPage.length - 1)].id
          : null
      const offPageInvalidation =
        entity.pageNumber !== safePageNumber ? [entity.pageNumber] : []
      setEntities((items, resolvedId) => items.filter((item) => item.id !== resolvedId), {
        targetId,
        baseRegions: entities,
        nextSelected: fallbackId,
        notifyText: 'Đã xóa vùng khoanh tay.',
        invalidatePages: offPageInvalidation,
      })
    } else {
      const offPageInvalidation =
        entity.pageNumber !== safePageNumber ? [entity.pageNumber] : []
      const nextId = autoAdvance
        ? findNextPendingRegionId(filteredRegions, entity.id, safePageNumber)
        : null
      setEntities(
        (items, resolvedId) =>
          items.map((item) => (item.id === resolvedId ? { ...item, status: 'rejected' } : item)),
        {
          targetId: entity.id,
          baseRegions: entities,
          invalidatePages: offPageInvalidation,
          ...(nextId ? { nextSelected: nextId } : {}),
          notifyText: hidden ? 'Đã bỏ che ' + entity.label.toLowerCase() + '.' : undefined,
        },
      )
      if (nextId) {
        selectField(nextId)
        return
      }
      if (!autoAdvance) {
        requestAnimationFrame(() => hideButton.current?.focus({ preventScroll: true }))
      }
    }
  }

  function handleBulkGroupAction(groupId, nextStatus) {
    if (isSwitchingDoc) return
    setEntities(
      (items) =>
        items.map((item) => {
          const matchesGroup = groupId === 'ALL' || item.canonicalGroup === groupId
          if (!matchesGroup) return item
          if (nextStatus === 'rejected' && item.provenance === 'manual') return item
          return { ...item, status: nextStatus }
        }),
      {
        invalidateChangedPages: true,
        skipPageInvalidation: safePageNumber,
        notifyText:
          nextStatus === 'accepted'
            ? 'Đã đánh dấu ẩn các vùng thuộc nhóm đang lọc.'
            : 'Đã chuyển các vùng thuộc nhóm đang lọc về Giữ nguyên.',
      },
    )
  }

  function finish(box) {
    setDrawing(false)
    if (isSwitchingDoc || !box) return
    const id = createManualRegionId()
    setEntities(
      (items) => [
        ...items,
        {
          id,
          pageNumber: safePageNumber,
          label: 'Vùng thủ công',
          canonicalGroup: 'MANUAL',
          text: box.join(', ') + ' pt',
          visualRects: [box],
          score: 1,
          source: 'manual',
          provenance: 'manual',
          status: 'accepted',
          modelVersion: null,
          resolutionReason: 'manual_user_annotation',
        },
      ],
      {
        nextSelected: id,
        notifyText: 'Đã ẩn vùng vừa khoanh.',
      },
    )
  }

  function updateRegionRects(regionId, nextRects) {
    if (isSwitchingDoc) return
    setEntities(
      (items, resolvedId) =>
        items.map((item) =>
          item.id === resolvedId
            ? {
                ...item,
                visualRects: nextRects,
                text: nextRects[0] ? nextRects[0].join(', ') + ' pt' : item.text,
              }
            : item,
        ),
      {
        targetId: regionId,
        baseRegions: entities,
      },
    )
  }

  function acceptAll() {
    if (isSwitchingDoc) return
    setEntities(
      (items) =>
        items.map((item) =>
          item.pageNumber === safePageNumber ? { ...item, status: 'accepted' } : item,
        ),
      {
        notifyText: 'Đã đánh dấu che toàn bộ thực thể trang ' + safePageNumber + '.',
      },
    )
  }

  function goToPage(nextPage) {
    const clamped = Math.max(1, Math.min(pageCount, nextPage))
    if (clamped === safePageNumber) return
    setCurrentPage(clamped)
    setDrawing(false)
    setCursor(null)
    const onNextPage = entities.filter((item) => item.pageNumber === clamped)
    setSelected(onNextPage[0]?.id ?? null)
  }

  function changeZoom(delta) {
    setZoom((z) => Math.max(0.5, Math.min(3, Math.round((z + delta) * 100) / 100)))
  }

  function rotateView() {
    setViewRotation((r) => (r + 90) % 360)
  }

  shortcutHandlerRef.current = (event) => {
    if (event.key === '?' || (event.shiftKey && event.code === 'Slash')) {
      if (!event.ctrlKey && !event.metaKey && !event.altKey) {
        if (!isShortcutBlockedByTarget(event, { allowedOpenDialogId: 'shortcutHelpDialog' })) {
          event.preventDefault()
          if (!event.repeat) toggleShortcutDialog()
        }
      }
      return
    }

    if (event.key === 'Escape') {
      if (drawing) setDrawing(false)
      return
    }

    if (isShortcutBlockedByTarget(event)) return

    if (event.ctrlKey || event.metaKey) {
      if (event.altKey) return
      if (event.code === 'KeyZ' && !event.shiftKey) {
        event.preventDefault()
        if (!event.repeat) onUndo?.()
        return
      }
      if ((event.code === 'KeyY' && !event.shiftKey) || (event.code === 'KeyZ' && event.shiftKey)) {
        event.preventDefault()
        if (!event.repeat) onRedo?.()
      }
      return
    }

    if (event.altKey) return

    switch (event.code) {
      case 'KeyA':
        if (event.shiftKey) return
        event.preventDefault()
        if (!event.repeat && entity && entity.status !== 'accepted') {
          decide('accepted', { autoAdvance: true })
        }
        return
      case 'KeyX':
        if (event.shiftKey) return
        event.preventDefault()
        if (!event.repeat && entity && !manual && entity.status !== 'rejected') {
          keep({ autoAdvance: true, allowManualDelete: false })
        }
        return
      case 'Delete':
      case 'Backspace':
        if (event.shiftKey) return
        if (manual) {
          event.preventDefault()
          if (!event.repeat) keep({ allowManualDelete: true })
        }
        return
      case 'ArrowDown':
      case 'ArrowUp': {
        if (event.shiftKey) return
        event.preventDefault()
        if (filteredRegions.length === 0) return
        const curIdx = filteredRegions.findIndex((item) => item.id === selected)
        const delta = event.code === 'ArrowDown' ? 1 : -1
        const nextIdx =
          curIdx === -1
            ? 0
            : (curIdx + delta + filteredRegions.length) % filteredRegions.length
        selectField(filteredRegions[nextIdx].id)
        return
      }
      case 'KeyD':
        if (event.shiftKey) return
        event.preventDefault()
        if (!event.repeat) setDrawing((d) => !d)
        return
      case 'KeyR':
        if (event.shiftKey) return
        event.preventDefault()
        if (!event.repeat) rotateView()
        return
      case 'BracketLeft':
      case 'PageUp':
        if (event.shiftKey) return
        event.preventDefault()
        goToPage(safePageNumber - 1)
        return
      case 'BracketRight':
      case 'PageDown':
        if (event.shiftKey) return
        event.preventDefault()
        goToPage(safePageNumber + 1)
        return
      case 'Equal':
      case 'NumpadAdd':
        event.preventDefault()
        changeZoom(0.25)
        return
      case 'Minus':
      case 'NumpadSubtract':
        event.preventDefault()
        changeZoom(-0.25)
        return
      case 'Digit0':
      case 'Numpad0':
        if (event.shiftKey) return
        event.preventDefault()
        setZoom(1)
        return
      default:
        return
    }
  }

  const confirmedCount = pages.filter((p) => Boolean(reviewedPages[p.pageNumber])).length
  const failedPages = pages.filter((p) => p.quality === 'FAILED')
  const unreviewedPages = pages.filter((p) => !reviewedPages[p.pageNumber])
  const pendingRegions = entities.filter((item) => item.status === 'pending')
  const pendingPages = Array.from(new Set(pendingRegions.map((item) => item.pageNumber))).sort(
    (a, b) => a - b,
  )
  const canLock =
    !isSwitchingDoc &&
    pages.length > 0 &&
    failedPages.length === 0 &&
    unreviewedPages.length === 0 &&
    pendingRegions.length === 0

  let lockBlockerText = ''
  if (pages.length === 0) {
    lockBlockerText = 'Chưa thể khóa: Tài liệu chưa có trang được phân tích.'
  } else if (failedPages.length > 0) {
    lockBlockerText = `Chưa thể khóa: Trang ${failedPages.map((p) => p.pageNumber).join(', ')} đang lỗi phân tích.`
  } else if (pendingRegions.length > 0) {
    lockBlockerText = `Chưa thể khóa: Còn ${pendingRegions.length} vùng Chờ duyệt (trang ${pendingPages.join(', ')}).`
  } else if (unreviewedPages.length > 0) {
    lockBlockerText = `Chưa thể khóa: Cần mở xem trang ${unreviewedPages.map((p) => p.pageNumber).join(', ')}.`
  }

  if (!page) {
    return (
      <section id="view-studio" className="view-section">
        <div className="studio-layout">
          <div className="studio-stage">
            <div className="studio-toolbar">
              <div className="toolbar-controls">
                <select
                  id="sampleDocSelect"
                  aria-label="Chọn hồ sơ mẫu"
                  className="studio-doc-select"
                  value={activeDocId}
                  onChange={(e) => onSelectDoc(e.target.value)}
                >
                  {docList.map((item) => (
                    <option key={item.id} value={item.id}>
                      {item.title}
                    </option>
                  ))}
                </select>
              </div>
              <div className="lock-gate-box">
                <button
                  type="button"
                  id="lockRevisionBtn"
                  disabled={!canLock}
                  onClick={lock}
                  className="btn btn--primary btn--sm"
                  title={lockBlockerText || 'Khóa phiên bản duyệt hiện tại và chuyển sang Cổng DLP'}
                >
                  Khóa duyệt &amp; Chuyển sang DLP
                </button>
              </div>
            </div>
            <div id="pageReviewBar" className="page-review-bar">
              <span id="pageViewStatus" className="page-review-status">
                Chưa có trang được phân tích
              </span>
              <div className="page-review-meta">
                <span id="reviewedPagesCount" className="mono">
                  0 / 0 trang đã xem
                </span>
                {!canLock && (
                  <span id="lockGateReason" className="lock-gate-reason">
                    {lockBlockerText}
                  </span>
                )}
              </div>
            </div>
            {adapterError && (
              <div id="studioErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
                <span>{adapterError.message}</span>
                {adapterError.kind === 'conflict' && (
                  <button
                    type="button"
                    id="reloadLatestBtn"
                    className="btn btn--secondary btn--sm"
                    onClick={onReloadLatest}
                  >
                    Tải lại phiên bản mới nhất
                  </button>
                )}
              </div>
            )}
            <div className="studio-canvas-scroll">
              <p>Hồ sơ chưa có trang hiển thị.</p>
            </div>
          </div>
        </div>
      </section>
    )
  }

  const pageWarnings = Array.isArray(page.warnings) ? page.warnings : []
  const filteredPageWarnings = page.hasUntrustedOcrLayer
    ? pageWarnings.filter((w) => String(w || '').trim().toUpperCase() !== 'UNTRUSTED_INVISIBLE_OCR_LAYER')
    : pageWarnings
  const hasPageWarnings = pageWarnings.length > 0
  const showAttentionBanner =
    page.quality === 'NEEDS_ATTENTION' || page.hasUntrustedOcrLayer || hasPageWarnings
  const attentionPageNumbers = pages
    .filter(
      (p) =>
        p.quality === 'NEEDS_ATTENTION' ||
        p.quality === 'FAILED' ||
        p.hasUntrustedOcrLayer ||
        (Array.isArray(p.warnings) && p.warnings.length > 0),
    )
    .map((p) => p.pageNumber)
  const formattedPageError =
    formatPageWarning(pageWarnings[0]) ||
    `Trang ${safePageNumber} gặp lỗi phân tích và đang chặn khóa duyệt.`
  const showHandwritingReminder =
    page.quality !== 'FAILED' &&
    (page.classification !== 'NATIVE' || pageRegions.length === 0)

  return (
    <section id="view-studio" className="view-section">
      <div className="studio-layout">
        <div className="studio-stage">
          <div className="studio-toolbar">
            <div className="toolbar-controls">
              <select
                id="sampleDocSelect"
                aria-label="Chọn hồ sơ mẫu"
                className="studio-doc-select"
                value={activeDocId}
                onChange={(e) => onSelectDoc(e.target.value)}
              >
                {docList.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.title}
                  </option>
                ))}
              </select>

              <div className="studio-control-group" aria-label="Điều hướng trang">
                <button
                  type="button"
                  id="prevPageBtn"
                  className="btn btn--secondary btn--sm"
                  disabled={safePageNumber <= 1}
                  onClick={() => goToPage(safePageNumber - 1)}
                >
                  ‹ Trước <kbd className="kbd-hint studio-kbd">[</kbd>
                </button>
                <span id="pageIndicator" className="mono studio-control-readout">
                  Trang {safePageNumber} / {pageCount}
                </span>
                <button
                  type="button"
                  id="nextPageBtn"
                  className="btn btn--secondary btn--sm"
                  disabled={safePageNumber >= pageCount}
                  onClick={() => goToPage(safePageNumber + 1)}
                >
                  Sau › <kbd className="kbd-hint studio-kbd">]</kbd>
                </button>
              </div>

              <div className="studio-control-group" aria-label="Phóng to thu nhỏ">
                <button
                  type="button"
                  id="zoomOutBtn"
                  className="btn btn--secondary btn--sm"
                  disabled={zoom <= 0.5}
                  onClick={() => changeZoom(-0.25)}
                  aria-label="Thu nhỏ"
                >
                  −
                </button>
                <button
                  type="button"
                  id="zoomResetBtn"
                  className="btn btn--ghost btn--sm mono"
                  onClick={() => setZoom(1)}
                  title="Đặt lại 100%"
                >
                  <span id="zoomLevel">{Math.round(zoom * 100)}%</span>
                </button>
                <button
                  type="button"
                  id="zoomInBtn"
                  className="btn btn--secondary btn--sm"
                  disabled={zoom >= 3}
                  onClick={() => changeZoom(0.25)}
                  aria-label="Phóng to"
                >
                  +
                </button>
              </div>

              <button
                type="button"
                id="rotateViewBtn"
                onClick={rotateView}
                className="btn btn--secondary btn--sm"
                title="Chỉ xoay góc nhìn hiển thị trên màn hình, không làm đổi tọa độ lưu (Phím R)"
              >
                Xoay {viewRotation}° <kbd className="kbd-hint studio-kbd">R</kbd>
              </button>

              <label className="stamp-picker">
                Kiểu ẩn{' '}
                <select id="stampStyle" value={stamp} onChange={(e) => setStamp(e.target.value)}>
                  <option value="label">Nhãn thay thế</option>
                  <option value="weave">Vân giấy</option>
                </select>
              </label>

              <button
                aria-pressed={drawing}
                type="button"
                id="drawModeBtn"
                disabled={isSwitchingDoc}
                onClick={() => setDrawing(!drawing)}
                className="btn btn--secondary btn--sm"
              >
                {drawing ? 'Hủy khoanh vùng' : 'Khoanh vùng'}{' '}
                <kbd className="kbd-hint studio-kbd">{drawing ? 'Esc' : 'D'}</kbd>
              </button>
              <button
                type="button"
                id="acceptAllBtn"
                disabled={isSwitchingDoc}
                onClick={acceptAll}
                className="btn btn--secondary btn--sm"
              >
                Ẩn tất cả vùng
              </button>
              <div className="studio-control-group" aria-label="Hoàn tác và làm lại">
                <button
                  type="button"
                  id="undoBtn"
                  className="btn btn--secondary btn--sm"
                  disabled={isSwitchingDoc || !canUndo}
                  onClick={onUndo}
                  aria-label="Hoàn tác thao tác trước"
                  title="Hoàn tác (Ctrl+Z)"
                >
                  ↶ Hoàn tác <kbd className="kbd-hint studio-kbd">Ctrl+Z</kbd>
                </button>
                <button
                  type="button"
                  id="redoBtn"
                  className="btn btn--secondary btn--sm"
                  disabled={isSwitchingDoc || !canRedo}
                  onClick={onRedo}
                  aria-label="Làm lại thao tác"
                  title="Làm lại (Ctrl+Y)"
                >
                  ↷ Làm lại <kbd className="kbd-hint studio-kbd">Ctrl+Y</kbd>
                </button>
              </div>
              <button
                type="button"
                id="shortcutHelpBtn"
                onClick={toggleShortcutDialog}
                className="btn btn--ghost btn--sm"
                aria-label="Mở bảng tra cứu phím tắt"
              >
                Phím tắt <kbd className="kbd-hint studio-kbd">?</kbd>
              </button>
            </div>

            <div className="lock-gate-box">
              <button
                type="button"
                id="lockRevisionBtn"
                disabled={!canLock}
                onClick={lock}
                className="btn btn--primary btn--sm"
                title={lockBlockerText || 'Khóa phiên bản duyệt hiện tại và chuyển sang Cổng DLP'}
              >
                Khóa duyệt &amp; Chuyển sang DLP
              </button>
            </div>
          </div>

          <div className="core02-hud">
            <span id="hudCursor" className="mono cursor-position">
              {cursor
                ? 'Vị trí trên trang · X ' + cursor[0] + ' / Y ' + cursor[1] + ' pt'
                : 'Chọn một vùng trên trang để xem và duyệt.'}
            </span>
            <span className="badge badge--neutral mono">
              {doc.filename} · {Math.round(page.visualWidth)}×{Math.round(page.visualHeight)} pt ·{' '}
              {page.classification} · Phiên bản nháp #{doc.revisionNo}
            </span>
          </div>

          {adapterError && (
            <div id="studioErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
              <span>{adapterError.message}</span>
              {adapterError.kind === 'conflict' && (
                <button
                  type="button"
                  id="reloadLatestBtn"
                  className="btn btn--secondary btn--sm"
                  onClick={onReloadLatest}
                >
                  Tải lại phiên bản mới nhất
                </button>
              )}
            </div>
          )}

          {page.quality === 'FAILED' && (
            <div id="pageErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
              <span>{formattedPageError}</span>
              {Boolean(onRetryFailedPage) && (
                <button
                  type="button"
                  id="retryFailedPageBtn"
                  className="btn btn--secondary btn--sm"
                  disabled={isSwitchingDoc || retryingPage || doc.revisionStatus === 'LOCKED'}
                  onClick={() => onRetryFailedPage(page.pageNumber)}
                >
                  Thử lại phân tích trang
                </button>
              )}
            </div>
          )}

          {page.quality !== 'FAILED' && showAttentionBanner && (
            <div id="pageWarningBanner" className="page-warning-strip" role="note">
              {page.hasUntrustedOcrLayer && (
                <span>Cảnh báo lớp chữ OCR ẩn không đáng tin — hệ thống đã bỏ qua và cần kiểm tra kỹ.</span>
              )}
              {filteredPageWarnings.map((w, idx) => (
                <span key={idx}>{formatPageWarning(w)}</span>
              ))}
              {page.quality === 'NEEDS_ATTENTION' &&
                !page.hasUntrustedOcrLayer &&
                filteredPageWarnings.length === 0 && (
                  <span>
                    Trang có dấu hiệu chất lượng thấp hoặc chữ viết tay — vui lòng kiểm tra trực quan kỹ trước khi khóa duyệt.
                  </span>
                )}
            </div>
          )}

          {showHandwritingReminder && (
            <div id="handwritingReminderBanner" className="page-warning-strip page-warning-strip--info" role="note">
              <span>
                Nhắc kiểm tra trực quan: rà soát chữ viết tay, chữ ký và ảnh trước khi chuyển trang hoặc khóa duyệt.
              </span>
            </div>
          )}

          <div id="pageReviewBar" className="page-review-bar">
            <span
              id="pageViewStatus"
              className={
                page.quality === 'FAILED'
                  ? 'page-review-status page-review-status--error'
                  : 'page-review-status'
              }
            >
              {page.quality === 'FAILED'
                ? `Trang ${safePageNumber} lỗi phân tích — chưa thể ghi nhận`
                : Boolean(reviewedPages[page.pageNumber])
                  ? `Đã ghi nhận xem trang ${safePageNumber}`
                  : `Đang ghi nhận xem trang ${safePageNumber}...`}
            </span>
            <div className="page-review-meta">
              {attentionPageNumbers.length > 0 && (
                <span id="docAttentionPagesSummary" className="page-attention-pill">
                  Cần lưu ý: Trang {attentionPageNumbers.join(', ')}
                </span>
              )}
              <span id="reviewedPagesCount" className="mono">
                {confirmedCount} / {pageCount} trang đã xem
              </span>
              {!canLock && (
                <span id="lockGateReason" className="lock-gate-reason">
                  {lockBlockerText}
                </span>
              )}
            </div>
          </div>

          <div ref={scrollRef} className="studio-canvas-scroll">
            <div id="pdfSheet" className="pdf-sheet">
              <PageViewerCanvas
                key={`${activeDocId}-${page.pageNumber}`}
                page={page}
                regions={pageRegions}
                allRegions={entities}
                selected={selected}
                select={selectField}
                stamp={stamp}
                drawing={drawing}
                finish={finish}
                setCursor={setCursor}
                onUpdateRegionRects={updateRegionRects}
                zoom={zoom}
                viewRotation={viewRotation}
                baseScale={baseScale}
              />
            </div>
          </div>
        </div>

        <EntitySidebar
          entities={entities}
          pageCount={pageCount}
          selected={selected}
          activeGroup={activeGroup}
          reviewedPages={reviewedPages}
          onSelectGroup={handleSelectGroup}
          onSelectRegion={selectField}
          onDecideRegion={decide}
          onKeepOrDeleteRegion={() => keep()}
          onBulkGroupAction={handleBulkGroupAction}
          rowsRef={rows}
          hideButtonRef={hideButton}
          keepButtonRef={keepButton}
        />
      </div>

      <dialog
        ref={shortcutDialogRef}
        id="shortcutHelpDialog"
        className="app-dialog shortcut-dialog"
        aria-label="Bảng tra cứu phím tắt Studio"
      >
        <div className="shortcut-dialog__header">
          <strong>Phím tắt kiểm duyệt Studio</strong>
          <button
            type="button"
            id="closeShortcutHelpBtn"
            className="btn btn--secondary btn--sm"
            onClick={() => shortcutDialogRef.current?.close()}
          >
            Đóng <kbd className="kbd-hint">Esc</kbd>
          </button>
        </div>
        <div className="shortcut-dialog__body">
          {STUDIO_SHORTCUTS.map((group) => (
            <section key={group.group} className="shortcut-group">
              <h3>{group.group}</h3>
              <div className="shortcut-list">
                {group.items.map((item) => (
                  <div key={item.description} className="shortcut-row">
                    <span>{item.description}</span>
                    <span className="shortcut-keys">
                      {item.keys.map((key) => (
                        <kbd key={key} className="kbd-hint">
                          {key}
                        </kbd>
                      ))}
                    </span>
                  </div>
                ))}
              </div>
            </section>
          ))}
        </div>
      </dialog>
    </section>
  )
}
