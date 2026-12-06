import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import './view-layout.css'
import Landing from './Landing'
import Queue from './Queue'
import Studio from './Studio'
import Dlp from './Dlp'
import Policy from './Policy'
import { initialDocuments } from './fixtures'
import {
  AuthError,
  ConflictError,
  ForbiddenError,
  ValidationError,
  isMockMode,
  listReviewDocuments,
  loadReviewDocument,
  lockReviewRevision,
  retryFailedPage,
  saveReviewDecisions,
} from './reviewAdapter'
import { MAX_HISTORY_STEPS } from './studioShortcuts'

const DEFAULT_DOC_ID = 'sample-multipage-vn'

const screens = {
  queue: ['Hàng đợi', 'Mở Dashboard Hàng đợi tài liệu'],
  studio: ['Studio', 'Mở Studio kiểm duyệt PII (CORE-02)'],
  dlp: ['Cổng DLP', 'Mở Cổng kiểm định an toàn DLP'],
  policy: ['Chính sách & nhật ký', 'Mở Chính sách & Nhật ký RBAC'],
}

function subscribe(callback) {
  window.addEventListener('hashchange', callback)
  return () => window.removeEventListener('hashchange', callback)
}

function Header({ view, documents, pending, white, toggleTheme }) {
  const dialog = useRef(null)
  const [query, setQuery] = useState('')
  function open() {
    setQuery('')
    if (!dialog.current.open) dialog.current.showModal()
  }
  useEffect(() => {
    function shortcut(event) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        open()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  return (
    <>
      <header className="topbar">
        <a
          href="#lp"
          className="brand-lockup lp-app-home"
          aria-label="PII Shield, về trang giới thiệu"
        >
          <span className="brand-mark" aria-hidden="true">
            <i />
            <i />
            <i />
          </span>
          <span className="brand-title">PII Shield</span>
        </a>
        <nav className="main-nav" aria-label="Điều hướng chính">
          {Object.entries(screens).map(([id, [title]]) => (
            <button
              key={id}
              data-nav={id}
              type="button"
              onClick={() => {
                location.hash = id
              }}
              className={view === id ? 'nav-item--active' : ''}
              aria-current={view === id ? 'page' : undefined}
            >
              {title}{' '}
              {id === 'queue' && (
                <span id="navCountQueue" className="nav-count">
                  {documents}
                </span>
              )}
              {id === 'studio' && (
                <span id="navCountPending" className="nav-count">
                  {pending}
                </span>
              )}
            </button>
          ))}
        </nav>
        <div className="topbar__right">
          <button
            type="button"
            id="openCmdBtn"
            className="cmd-trigger"
            aria-label="Mở bảng lệnh nhanh"
            onClick={open}
          >
            <span className="hide-mobile">Lệnh nhanh</span>
            <kbd className="kbd-hint">Ctrl K</kbd>
          </button>
          <button
            type="button"
            id="themeToggleBtn"
            className="btn btn--ghost btn--sm theme-control"
            onClick={toggleTheme}
          >
            {white ? 'Nền giấy' : 'Nền trắng'}
          </button>
        </div>
      </header>
      <dialog ref={dialog} id="cmdDialog" className="app-dialog" aria-label="Bảng lệnh nhanh">
        <div className="command-search">
          <input
            id="cmdInput"
            className="input"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Nhập tên màn hình cần mở..."
            aria-label="Tìm kiếm lệnh"
          />
          <button
            type="button"
            id="closeCmdBtn"
            className="btn btn--secondary btn--sm"
            onClick={() => dialog.current.close()}
          >
            Đóng
          </button>
        </div>
        <div id="cmdList">
          {Object.entries(screens)
            .filter(([, [, label]]) => label.toLowerCase().includes(query.toLowerCase()))
            .map(([id, [, label]]) => (
              <button
                key={id}
                className="nav-item"
                type="button"
                onClick={() => {
                  dialog.current.close()
                  location.hash = id
                }}
              >
                {label}
              </button>
            ))}
        </div>
      </dialog>
    </>
  )
}

export default function App() {
  const view = useSyncExternalStore(subscribe, () => location.hash.slice(1))
  const isWorkspaceView = Object.hasOwn(screens, view)
  const [documents, setDocuments] = useState(() => (isMockMode() ? initialDocuments : []))
  const [docList, setDocList] = useState([])
  const [activeDocId, setActiveDocId] = useState(DEFAULT_DOC_ID)
  const [activeDoc, setActiveDoc] = useState(null)
  const [selectedByDoc, setSelectedByDoc] = useState({})
  const [stamp, setStamp] = useState('label')
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState('ALL')
  const [ttl, setTtl] = useState(30)
  const [switches, setSwitches] = useState([true, true])
  const [white, setWhite] = useState(false)
  const [pass, setPass] = useState(true)
  const [message, setMessage] = useState(null)
  const [adapterError, setAdapterError] = useState(null)
  const [authExpired, setAuthExpired] = useState(false)
  const [docsLoaded, setDocsLoaded] = useState(false)
  const [reloadToken, setReloadToken] = useState(0)
  const [historyCounts, setHistoryCounts] = useState({ undo: 0, redo: 0 })

  const activeDocIdRef = useRef(DEFAULT_DOC_ID)
  const activeDocRef = useRef(null)
  const selectedByDocRef = useRef({})
  const loadSeqRef = useRef(0)
  const historyRef = useRef({ undo: [], redo: [] })
  const commitQueueRef = useRef(Promise.resolve())
  const authExpiredRef = useRef(false)
  const mockMode = isMockMode()

  function syncHistoryCounts() {
    setHistoryCounts({
      undo: historyRef.current.undo.length,
      redo: historyRef.current.redo.length,
    })
  }

  function clearHistory() {
    historyRef.current = { undo: [], redo: [] }
    syncHistoryCounts()
  }

  function cloneRegions(regions) {
    return JSON.parse(JSON.stringify(regions))
  }

  function syncActiveDoc(doc) {
    activeDocRef.current = doc
    setActiveDoc(doc)
    if (doc) {
      setSelectedByDoc((prev) => {
        if (Object.hasOwn(prev, doc.id)) {
          selectedByDocRef.current = prev
          return prev
        }
        const next = { ...prev, [doc.id]: doc.regions[0]?.id ?? null }
        selectedByDocRef.current = next
        return next
      })
    }
  }

  function handleAdapterError(err) {
    if (err instanceof AuthError) {
      authExpiredRef.current = true
      loadSeqRef.current += 1
      activeDocRef.current = null
      activeDocIdRef.current = ''
      selectedByDocRef.current = {}
      clearHistory()
      setActiveDoc(null)
      setActiveDocId('')
      setDocList([])
      setDocuments([])
      setSelectedByDoc({})
      setMessage(null)
      setAuthExpired(true)
      setAdapterError({ kind: 'auth', message: err.message })
      return
    }
    if (authExpiredRef.current) return
    if (err instanceof ConflictError) {
      setAdapterError({ kind: 'conflict', message: err.message })
      notify(err.message)
      return
    }
    if (err instanceof ForbiddenError || err instanceof ValidationError) {
      setAdapterError({ kind: 'error', message: err.message })
      notify(err.message)
      return
    }
    const fallbackMsg = err?.message || 'Không thể đồng bộ dữ liệu kiểm duyệt.'
    setAdapterError({ kind: 'error', message: fallbackMsg })
    notify(fallbackMsg)
  }

  async function fetchAndActivateDoc(docId) {
    if (!docId || authExpiredRef.current) return
    const seq = ++loadSeqRef.current
    try {
      setAdapterError(null)
      const loaded = await loadReviewDocument(docId)
      if (authExpiredRef.current || seq !== loadSeqRef.current || activeDocIdRef.current !== docId) {
        return
      }
      syncActiveDoc(loaded)
      setAuthExpired(false)
      setReloadToken((t) => t + 1)
    } catch (err) {
      if (authExpiredRef.current || seq !== loadSeqRef.current || activeDocIdRef.current !== docId) {
        return
      }
      handleAdapterError(err)
    }
  }

  useEffect(() => {
    if (!isWorkspaceView || authExpiredRef.current) return
    let cancelled = false
    async function init() {
      try {
        const list = await listReviewDocuments()
        if (cancelled || authExpiredRef.current) return
        setDocList(list)
        if (!isMockMode()) {
          setDocuments(list)
        }
        const initialId =
          list.find((d) => d.id === DEFAULT_DOC_ID)?.id ?? list[0]?.id ?? null
        activeDocIdRef.current = initialId || ''
        setActiveDocId(initialId || '')
        if (!initialId) {
          syncActiveDoc(null)
          setDocsLoaded(true)
          return
        }
        const loaded = await loadReviewDocument(initialId)
        if (cancelled || authExpiredRef.current || activeDocIdRef.current !== initialId) return
        syncActiveDoc(loaded)
        setDocsLoaded(true)
      } catch (err) {
        if (!cancelled && !authExpiredRef.current) {
          setDocsLoaded(true)
          handleAdapterError(err)
        }
      }
    }
    init()
    return () => {
      cancelled = true
    }
  }, [isWorkspaceView])

  useEffect(() => {
    if (
      !mockMode &&
      view === 'studio' &&
      !authExpiredRef.current &&
      !activeDocRef.current &&
      !activeDocIdRef.current &&
      docList.length > 0
    ) {
      selectDoc(docList[0].id)
    }
  }, [view, docList, mockMode])

  useEffect(() => {
    if (view === 'quy-trinh') document.getElementById(view)?.scrollIntoView()
    else window.scrollTo(0, 0)
  }, [view])
  useEffect(() => {
    document.documentElement.dataset.theme = white ? 'white' : 'paper'
  }, [white])
  useEffect(() => {
    if (!message) return
    const timer = setTimeout(() => setMessage(null), 3600)
    return () => clearTimeout(timer)
  }, [message])

  function notify(text) {
    if (authExpiredRef.current) return
    setMessage({ text })
  }

  function handleDocumentUploaded(created) {
    if (authExpiredRef.current || !created) return
    setDocuments((docs) => [created, ...docs])
    if (!mockMode) {
      setDocList((list) => [created, ...list.filter((item) => item.id !== created.id)])
    }
  }

  function handleRetryQueueDocument(doc) {
    if (authExpiredRef.current || !mockMode || !doc) return
    const { errorPage, errorReason, ...rest } = doc
    setDocuments((docs) =>
      docs.map((item) =>
        item.id === doc.id
          ? { ...rest, status: 'review_ready', processedPages: doc.totalPages }
          : item,
      ),
    )
    notify('Đã căn chỉnh lại và hoàn tất OCR trang ' + errorPage + '.')
  }

  function handleOpenQueueDocument(doc) {
    if (authExpiredRef.current || mockMode || !doc?.id) return
    selectDoc(doc.id)
  }

  function setSelected(regionId) {
    setSelectedByDoc((prev) => {
      const next = { ...prev, [activeDocId]: regionId }
      selectedByDocRef.current = next
      return next
    })
  }

  function selectDoc(nextDocId) {
    if (authExpiredRef.current) return
    clearHistory()
    activeDocIdRef.current = nextDocId
    setActiveDocId(nextDocId)
    fetchAndActivateDoc(nextDocId)
  }

  const enqueueMutation = useCallback((buildPatch) => {
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        const current = activeDocRef.current
        if (!current || authExpiredRef.current) return
        const expectedDocId = current.id
        if (activeDocIdRef.current !== expectedDocId) return
        const patch = buildPatch(current)
        if (!patch) return
        const wasLocked = current.revisionStatus === 'LOCKED'
        const preSnapshot =
          patch.recordHistory !== false
            ? {
                docId: current.id,
                regions: cloneRegions(current.regions),
                reviewedPages: { ...(current.reviewedPages || {}) },
                selected: selectedByDocRef.current[current.id] ?? null,
              }
            : null
        const updated = await saveReviewDecisions(current.id, {
          expectedRevisionNo: current.revisionNo,
          regions: patch.regions,
          reviewedPages: patch.reviewedPages,
        })
        if (authExpiredRef.current || activeDocIdRef.current !== expectedDocId) return
        if (preSnapshot) {
          historyRef.current.undo = [
            ...historyRef.current.undo.slice(-(MAX_HISTORY_STEPS - 1)),
            preSnapshot,
          ]
          historyRef.current.redo = []
          syncHistoryCounts()
        }
        setAdapterError(null)
        syncActiveDoc(updated)
        if (patch.nextSelected !== undefined) {
          setSelectedByDoc((prev) => {
            const next = { ...prev, [current.id]: patch.nextSelected }
            selectedByDocRef.current = next
            return next
          })
        }
        if (wasLocked) {
          notify('Bản khóa cũ đã hết hiệu lực vì có chỉnh sửa mới — hãy khóa lại trước khi xuất.')
        } else if (patch.notifyText) {
          notify(patch.notifyText)
        }
      })
      .catch(handleAdapterError)
    return commitQueueRef.current
  }, [])

  function setRegions(updater, options = {}) {
    return enqueueMutation((current) => {
      const nextRegions =
        typeof updater === 'function' ? updater(current.regions) : updater
      const nextReviewedPages = { ...(current.reviewedPages || {}) }
      if (options.invalidateChangedPages) {
        const skipPage = options.skipPageInvalidation
        const prevById = new Map(current.regions.map((r) => [r.id, r]))
        const nextIds = new Set(nextRegions.map((r) => r.id))
        for (const region of nextRegions) {
          const prev = prevById.get(region.id)
          if ((!prev || prev.status !== region.status) && region.pageNumber !== skipPage) {
            nextReviewedPages[region.pageNumber] = false
          }
        }
        for (const prev of current.regions) {
          if (!nextIds.has(prev.id) && prev.pageNumber !== skipPage) {
            nextReviewedPages[prev.pageNumber] = false
          }
        }
      }
      if (Array.isArray(options.invalidatePages)) {
        for (const pageNo of options.invalidatePages) {
          nextReviewedPages[pageNo] = false
        }
      }
      if (
        JSON.stringify(nextRegions) === JSON.stringify(current.regions) &&
        JSON.stringify(nextReviewedPages) === JSON.stringify(current.reviewedPages || {})
      ) {
        return null
      }
      return {
        regions: nextRegions,
        reviewedPages: nextReviewedPages,
        notifyText: options.notifyText,
        nextSelected: options.nextSelected,
        recordHistory: options.recordHistory !== false,
      }
    })
  }

  const markPageViewed = useCallback(
    (expectedDocId, pageNumber) =>
      enqueueMutation((current) => {
        if (current.id !== expectedDocId) return null
        const targetPage = current.pages.find((p) => p.pageNumber === pageNumber)
        if (!targetPage || targetPage.quality === 'FAILED') return null
        if (current.reviewedPages?.[pageNumber]) return null
        return {
          regions: current.regions,
          reviewedPages: { ...(current.reviewedPages || {}), [pageNumber]: true },
          recordHistory: false,
        }
      }),
    [enqueueMutation],
  )

  function stepHistory(direction) {
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        const current = activeDocRef.current
        if (!current || current.revisionStatus === 'LOCKED' || authExpiredRef.current) return
        const expectedDocId = current.id
        if (activeDocIdRef.current !== expectedDocId) return
        const sourceKey = direction === 'undo' ? 'undo' : 'redo'
        const targetKey = direction === 'undo' ? 'redo' : 'undo'
        const sourceStack = historyRef.current[sourceKey]
        if (sourceStack.length === 0) return
        const targetSnapshot = sourceStack[sourceStack.length - 1]
        if (targetSnapshot.docId !== current.id) return

        const currentSnapshot = {
          docId: current.id,
          regions: cloneRegions(current.regions),
          reviewedPages: { ...(current.reviewedPages || {}) },
          selected: selectedByDocRef.current[current.id] ?? null,
        }
        const updated = await saveReviewDecisions(current.id, {
          expectedRevisionNo: current.revisionNo,
          regions: targetSnapshot.regions,
          reviewedPages: targetSnapshot.reviewedPages,
        })
        if (authExpiredRef.current || activeDocIdRef.current !== expectedDocId) return
        historyRef.current[sourceKey] = sourceStack.slice(0, -1)
        historyRef.current[targetKey] = [
          ...historyRef.current[targetKey].slice(-(MAX_HISTORY_STEPS - 1)),
          currentSnapshot,
        ]
        syncHistoryCounts()
        setAdapterError(null)
        syncActiveDoc(updated)
        setSelectedByDoc((prev) => {
          const next = { ...prev, [current.id]: targetSnapshot.selected }
          selectedByDocRef.current = next
          return next
        })
        notify(
          direction === 'undo'
            ? 'Đã hoàn tác thao tác trước đó.'
            : 'Đã làm lại thao tác vừa hoàn tác.',
        )
      })
      .catch(handleAdapterError)
    return commitQueueRef.current
  }

  function undo() {
    return stepHistory('undo')
  }

  function redo() {
    return stepHistory('redo')
  }

  function retryPage(pageNumber) {
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        const current = activeDocRef.current
        if (!current || authExpiredRef.current) return
        const expectedDocId = current.id
        if (activeDocIdRef.current !== expectedDocId) return
        const updated = await retryFailedPage(current.id, pageNumber)
        if (authExpiredRef.current || activeDocIdRef.current !== expectedDocId) return
        clearHistory()
        setAdapterError(null)
        syncActiveDoc(updated)
        setReloadToken((t) => t + 1)
        notify(`Đã phân tích lại trang ${pageNumber}. Vui lòng kiểm tra trực quan.`)
      })
      .catch(handleAdapterError)
    return commitQueueRef.current
  }

  function lock() {
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        const current = activeDocRef.current
        if (!current || authExpiredRef.current) return
        const expectedDocId = current.id
        if (activeDocIdRef.current !== expectedDocId) return
        const updated = await lockReviewRevision(current.id, {
          expectedRevisionNo: current.revisionNo,
        })
        if (authExpiredRef.current || activeDocIdRef.current !== expectedDocId) return
        clearHistory()
        setAdapterError(null)
        syncActiveDoc(updated)
        location.hash = 'dlp'
        const revLabel = updated.lockedRevision?.id ?? `#${updated.revisionNo}`
        notify('Đã khóa bản ghi ' + revLabel + ' và chuyển sang Cổng DLP.')
      })
      .catch(handleAdapterError)
    return commitQueueRef.current
  }

  const activeRegions = activeDoc?.regions || []
  const selected = selectedByDoc[activeDocId] ?? null

  if (!Object.hasOwn(screens, view)) return <Landing />
  return (
    <div className="app-shell">
      <div className="app-workspace">
        <Header
          {...{ view, white }}
          toggleTheme={() => setWhite(!white)}
          documents={documents.length}
          pending={activeRegions.filter((item) => item.status === 'pending').length}
        />
        <main id="main-content">
          {authExpired && (
            <div id="authExpiredBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
              <span>Phiên đăng nhập đã hết hạn hoặc bị thu hồi. Dữ liệu kiểm duyệt đã được xóa khỏi màn hình.</span>
              <a href="/login/" className="btn btn--primary btn--sm">
                Đăng nhập lại
              </a>
            </div>
          )}
          {view === 'queue' && !authExpired && (
            <Queue
              {...{ documents, search, setSearch, filter, setFilter, ttl, notify }}
              accepted={activeRegions.filter((item) => item.status === 'accepted').length}
              isMockMode={mockMode}
              onAuthExpired={handleAdapterError}
              onDocumentUploaded={handleDocumentUploaded}
              onRetryDocument={handleRetryQueueDocument}
              onOpenDocument={handleOpenQueueDocument}
            />
          )}
          {view === 'studio' && !authExpired && (
            activeDoc ? (
              <Studio
                doc={activeDoc}
                docList={docList}
                activeDocId={activeDocId}
                onSelectDoc={selectDoc}
                entities={activeRegions}
                setEntities={setRegions}
                selected={selected}
                setSelected={setSelected}
                stamp={stamp}
                setStamp={setStamp}
                onMarkPageViewed={markPageViewed}
                onRetryFailedPage={retryPage}
                canUndo={historyCounts.undo > 0 && activeDoc.revisionStatus !== 'LOCKED'}
                canRedo={historyCounts.redo > 0 && activeDoc.revisionStatus !== 'LOCKED'}
                onUndo={undo}
                onRedo={redo}
                adapterError={adapterError}
                onReloadLatest={() => fetchAndActivateDoc(activeDocId)}
                reloadToken={reloadToken}
                isMockMode={mockMode}
                lock={lock}
                notify={notify}
              />
            ) : (
              <section id="view-studio" className="view-section" aria-busy={!docsLoaded}>
                <div className="page-container">
                  {adapterError && (
                    <div id="studioErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
                      <span>{adapterError.message}</span>
                    </div>
                  )}
                  <p>
                    {docsLoaded
                      ? 'Chưa có hồ sơ nào cần kiểm duyệt.'
                      : 'Đang tải hồ sơ kiểm duyệt...'}
                  </p>
                </div>
              </section>
            )
          )}
          {view === 'dlp' && !authExpired && (
            <Dlp
              revision={activeDoc?.lockedRevision || null}
              activeDocId={activeDocId}
              isMockMode={mockMode}
              pass={pass}
              setPass={setPass}
              notify={notify}
            />
          )}
          {view === 'policy' && !authExpired && (
            <Policy {...{ ttl, setTtl, switches, setSwitches, notify }} />
          )}
        </main>
        <div id="toastRegion" className="toast-region" role="status" aria-live="polite">
          {message && <div className="toast-card">{message.text}</div>}
        </div>
      </div>
    </div>
  )
}
