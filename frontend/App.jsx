import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react'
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
  NotFoundError,
  ValidationError,
  deleteReviewDocument,
  downloadDocumentExport,
  getDocumentVerification,
  isMockMode,
  listDocumentExports,
  listDocumentJobs,
  listReviewDocuments,
  loadReviewDocument,
  lockReviewRevision,
  retryFailedPage,
  saveReviewDecisions,
  triggerDocumentExport,
} from './reviewAdapter'
import { getCurrentUser, logout } from './authAdapter'
import { formatPageWarning } from './dlpHelpers'
import { readCsrfToken } from './apiClient'
import {
  remapSelectedRegionId,
  remapSnapshotRegionsForCurrent,
  resolveTargetRegionId,
} from './regionHelpers'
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

const ACTIVE_JOB_STATUSES = new Set(['QUEUED', 'RUNNING'])
const TERMINAL_JOB_STATUSES = new Set(['SUCCEEDED', 'FAILED', 'CANCELLED'])

function isDocumentNotFoundError(err) {
  return err instanceof NotFoundError && (!err.errorCode || err.errorCode === 'DOCUMENT_NOT_FOUND')
}

function detectFinishedJobTypes(oldJobs, nextJobs) {
  const finishedTypes = new Set()
  if (!Array.isArray(nextJobs) || nextJobs.length === 0) return finishedTypes

  const activeJobTypes = new Set(
    nextJobs
      .filter((job) => ACTIVE_JOB_STATUSES.has(job.status))
      .map((job) => job.jobType),
  )

  if (!Array.isArray(oldJobs) || oldJobs.length === 0) {
    if (activeJobTypes.size > 0) return finishedTypes
    const seenTypes = new Set()
    for (const job of nextJobs) {
      if (seenTypes.has(job.jobType)) continue
      seenTypes.add(job.jobType)
      if (TERMINAL_JOB_STATUSES.has(job.status)) {
        finishedTypes.add(job.jobType)
      }
    }
    return finishedTypes
  }

  const oldById = new Map(oldJobs.map((job) => [job.jobId, job]))
  for (const job of nextJobs) {
    if (!TERMINAL_JOB_STATUSES.has(job.status)) continue
    const prevJob = oldById.get(job.jobId)
    if (prevJob) {
      if (ACTIVE_JOB_STATUSES.has(prevJob.status)) {
        finishedTypes.add(job.jobType)
      }
    } else if (!activeJobTypes.has(job.jobType)) {
      finishedTypes.add(job.jobType)
    }
  }
  return finishedTypes
}

function Header({ view, documents, pending, white, toggleTheme, mockMode, currentUser, loggingOut, onLogout }) {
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
          {!mockMode && currentUser && (
            <>
              <span id="currentUserBadge" className="user-session-badge">
                {currentUser.username}
              </span>
              <button
                type="button"
                id="logoutBtn"
                className="btn btn--secondary btn--sm"
                disabled={loggingOut}
                onClick={onLogout}
              >
                {loggingOut ? 'Đang đăng xuất...' : 'Đăng xuất'}
              </button>
            </>
          )}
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
  const [currentUser, setCurrentUser] = useState(null)
  const [loggingOut, setLoggingOut] = useState(false)
  const [logoutError, setLogoutError] = useState(null)
  const [docsLoaded, setDocsLoaded] = useState(false)
  const [sessionSyncToken, setSessionSyncToken] = useState(0)
  const [reloadToken, setReloadToken] = useState(0)
  const [historyCounts, setHistoryCounts] = useState({ undo: 0, redo: 0 })
  const [jobsByDoc, setJobsByDoc] = useState({})
  const [pendingListRefresh, setPendingListRefresh] = useState(false)
  const [pendingRetryPollDocIds, setPendingRetryPollDocIds] = useState([])
  const [retryingPage, setRetryingPage] = useState(false)
  const [deletingDocId, setDeletingDocId] = useState(null)
  const [dlpExports, setDlpExports] = useState([])
  const [dlpVerification, setDlpVerification] = useState(null)
  const [dlpLoading, setDlpLoading] = useState(false)
  const [dlpExporting, setDlpExporting] = useState(false)
  const [dlpDownloading, setDlpDownloading] = useState(false)
  const [dlpError, setDlpError] = useState(null)

  const activeDocIdRef = useRef(DEFAULT_DOC_ID)
  const activeDocRef = useRef(null)
  const selectedByDocRef = useRef({})
  const loadSeqRef = useRef(0)
  const dlpSeqRef = useRef(0)
  const historyRef = useRef({ undo: [], redo: [] })
  const commitQueueRef = useRef(Promise.resolve())
  const authExpiredRef = useRef(false)
  const loggingOutRef = useRef(false)
  const sessionEpochRef = useRef(0)
  const currentUserRef = useRef(null)
  const jobsByDocRef = useRef({})
  const pollInFlightRef = useRef(null)
  const pollTokenSeqRef = useRef(0)
  const deletedDocIdsRef = useRef(new Set())
  const pendingAnalyzeRefreshDocIdsRef = useRef(new Set())
  const pendingExportRefreshDocIdsRef = useRef(new Set())
  const pendingAnalyzeErrorByDocRef = useRef(new Map())
  const pendingListRefreshRef = useRef(false)
  const pendingRetryPollDocIdsRef = useRef(new Set())
  const docListMutationSeqRef = useRef(0)
  const retryingPageRef = useRef(false)
  const mockMode = isMockMode()

  const updateJobsByDoc = useCallback((updater) => {
    const prev = jobsByDocRef.current
    const next = typeof updater === 'function' ? updater(prev) : updater
    if (next === prev) return prev
    jobsByDocRef.current = next
    setJobsByDoc(next)
    return next
  }, [])

  const setPendingListRefreshFlag = useCallback((flag) => {
    const next = Boolean(flag)
    if (pendingListRefreshRef.current === next) return
    pendingListRefreshRef.current = next
    setPendingListRefresh(next)
  }, [])

  const addPendingRetryPollDocId = useCallback((docId) => {
    if (!docId || deletedDocIdsRef.current.has(docId)) return
    if (pendingRetryPollDocIdsRef.current.has(docId)) return
    const nextSet = new Set(pendingRetryPollDocIdsRef.current)
    nextSet.add(docId)
    pendingRetryPollDocIdsRef.current = nextSet
    setPendingRetryPollDocIds(Array.from(nextSet))
  }, [])

  const removePendingRetryPollDocIds = useCallback((docIds) => {
    const toRemove = Array.isArray(docIds) ? docIds : [docIds]
    let changed = false
    const nextSet = new Set(pendingRetryPollDocIdsRef.current)
    for (const id of toRemove) {
      if (nextSet.delete(id)) changed = true
    }
    if (!changed) return
    pendingRetryPollDocIdsRef.current = nextSet
    setPendingRetryPollDocIds(Array.from(nextSet))
  }, [])

  const clearPendingRetryPollDocIds = useCallback(() => {
    if (pendingRetryPollDocIdsRef.current.size === 0) return
    pendingRetryPollDocIdsRef.current = new Set()
    setPendingRetryPollDocIds([])
  }, [])

  const abortActivePoll = useCallback(() => {
    const activePoll = pollInFlightRef.current
    pollInFlightRef.current = null
    activePoll?.controller?.abort()
  }, [])

  const queueFinishedJobRefreshes = useCallback((docId, finishedTypes, nextJobs = []) => {
    for (const jobType of finishedTypes) {
      if (jobType === 'EXPORT') {
        pendingExportRefreshDocIdsRef.current.add(docId)
      } else {
        pendingAnalyzeRefreshDocIdsRef.current.add(docId)
      }
    }
    const finishedAnalyzeJob = Array.isArray(nextJobs)
      ? nextJobs.find((job) => job.jobType !== 'EXPORT' && finishedTypes.has(job.jobType))
      : null
    if (finishedAnalyzeJob?.status === 'FAILED') {
      const formattedJobErr =
        formatPageWarning(finishedAnalyzeJob.errorMessage) ||
        'Tác vụ phân tích lại trang thất bại.'
      pendingAnalyzeErrorByDocRef.current.set(docId, formattedJobErr)
    } else if (finishedAnalyzeJob) {
      pendingAnalyzeErrorByDocRef.current.delete(docId)
    }
  }, [])

  useEffect(() => abortActivePoll, [abortActivePoll])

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

  function clearSessionPiiState({ markAuthExpired = true } = {}) {
    sessionEpochRef.current += 1
    authExpiredRef.current = markAuthExpired
    loadSeqRef.current += 1
    dlpSeqRef.current += 1
    docListMutationSeqRef.current += 1
    abortActivePoll()
    activeDocRef.current = null
    activeDocIdRef.current = ''
    selectedByDocRef.current = {}
    currentUserRef.current = null
    jobsByDocRef.current = {}
    deletedDocIdsRef.current = new Set()
    pendingAnalyzeRefreshDocIdsRef.current = new Set()
    pendingExportRefreshDocIdsRef.current = new Set()
    pendingAnalyzeErrorByDocRef.current = new Map()
    retryingPageRef.current = false
    clearPendingRetryPollDocIds()
    setPendingListRefreshFlag(false)
    clearHistory()
    setActiveDoc(null)
    setActiveDocId('')
    setDocList([])
    setDocuments([])
    setSelectedByDoc({})
    setJobsByDoc({})
    setRetryingPage(false)
    setDeletingDocId(null)
    setDlpExports([])
    setDlpVerification(null)
    setDlpLoading(false)
    setDlpExporting(false)
    setDlpDownloading(false)
    setDlpError(null)
    setCurrentUser(null)
    setSearch('')
    setMessage(null)
    setAdapterError(null)
    setDocsLoaded(false)
    setAuthExpired(markAuthExpired)
  }

  function syncActiveDoc(doc, { prevRegions = null } = {}) {
    activeDocRef.current = doc
    setActiveDoc(doc)
    if (doc) {
      setSelectedByDoc((prev) => {
        if (Object.hasOwn(prev, doc.id)) {
          let nextId = prev[doc.id]
          if (prevRegions) {
            nextId = remapSelectedRegionId(nextId, prevRegions, doc.regions)
          }
          if (nextId != null && !doc.regions.some((r) => r.id === nextId)) {
            nextId = doc.regions[0]?.id ?? null
          }
          if (nextId !== prev[doc.id]) {
            const next = { ...prev, [doc.id]: nextId }
            selectedByDocRef.current = next
            return next
          }
          selectedByDocRef.current = prev
          return prev
        }
        const next = { ...prev, [doc.id]: doc.regions[0]?.id ?? null }
        selectedByDocRef.current = next
        return next
      })
    }
  }

  function revokeDeletedDocState(docId) {
    docListMutationSeqRef.current += 1
    deletedDocIdsRef.current.add(docId)
    removePendingRetryPollDocIds([docId])
    pendingAnalyzeRefreshDocIdsRef.current.delete(docId)
    pendingExportRefreshDocIdsRef.current.delete(docId)
    pendingAnalyzeErrorByDocRef.current.delete(docId)
    setDocuments((docs) => docs.filter((item) => item.id !== docId))
    setDocList((list) => list.filter((item) => item.id !== docId))
    updateJobsByDoc((prev) => {
      if (!Object.hasOwn(prev, docId)) return prev
      const next = { ...prev }
      delete next[docId]
      return next
    })
    setSelectedByDoc((prev) => {
      if (!Object.hasOwn(prev, docId)) return prev
      const next = { ...prev }
      delete next[docId]
      selectedByDocRef.current = next
      return next
    })
    if (activeDocIdRef.current === docId || activeDocRef.current?.id === docId) {
      loadSeqRef.current += 1
      dlpSeqRef.current += 1
      activeDocRef.current = null
      activeDocIdRef.current = ''
      clearHistory()
      setActiveDoc(null)
      setActiveDocId('')
      setDlpExports([])
      setDlpVerification(null)
      setDlpError(null)
      setDlpLoading(false)
    }
  }

  function handleAdapterError(err, { docId = null } = {}) {
    if (err instanceof AuthError) {
      clearSessionPiiState({ markAuthExpired: true })
      setAdapterError({ kind: 'auth', message: err.message })
      return
    }
    if (authExpiredRef.current || loggingOutRef.current) return
    if (err instanceof NotFoundError) {
      if (docId && isDocumentNotFoundError(err)) {
        revokeDeletedDocState(docId)
      }
      setAdapterError({ kind: 'error', message: err.message })
      notify(err.message)
      return
    }
    if (err instanceof ConflictError) {
      if (
        err.errorCode === 'ANALYSIS_ALREADY_IN_PROGRESS' &&
        docId &&
        !mockMode &&
        !deletedDocIdsRef.current.has(docId)
      ) {
        addPendingRetryPollDocId(docId)
      }
      setAdapterError({ kind: 'conflict', message: err.message })
      notify(err.message)
      return
    }
    if (
      err instanceof ValidationError &&
      err.errorCode === 'INVALID_REVISION_NO' &&
      docId &&
      docId === activeDocIdRef.current
    ) {
      loadSeqRef.current += 1
      dlpSeqRef.current += 1
      clearHistory()
      syncActiveDoc(null)
      setDlpExports([])
      setDlpVerification(null)
      setDlpLoading(false)
      setDlpError(err.message)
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

  async function fetchAndActivateDoc(docId, { preservedErrorMessage = null } = {}) {
    if (!docId || authExpiredRef.current || loggingOutRef.current) return
    const seq = ++loadSeqRef.current
    const queuedEpoch = sessionEpochRef.current
    const prevRegions = activeDocRef.current?.id === docId ? activeDocRef.current.regions : null
    try {
      if (!preservedErrorMessage) {
        setAdapterError(null)
      }
      const loaded = await loadReviewDocument(docId)
      if (
        queuedEpoch !== sessionEpochRef.current ||
        authExpiredRef.current ||
        loggingOutRef.current ||
        seq !== loadSeqRef.current ||
        activeDocIdRef.current !== docId
      ) {
        return
      }
      clearHistory()
      syncActiveDoc(loaded, { prevRegions })
      if (preservedErrorMessage) {
        setAdapterError({ kind: 'error', message: preservedErrorMessage })
      }
      setDocsLoaded(true)
      setAuthExpired(false)
      setReloadToken((t) => t + 1)
    } catch (err) {
      if (
        queuedEpoch !== sessionEpochRef.current ||
        authExpiredRef.current ||
        loggingOutRef.current ||
        seq !== loadSeqRef.current ||
        activeDocIdRef.current !== docId
      ) {
        return
      }
      if (!(err instanceof AuthError)) {
        setDocsLoaded(true)
      }
      handleAdapterError(err, { docId })
    }
  }

  const refreshDlpState = useCallback(async (docId, { preserveError = false } = {}) => {
    if (
      mockMode ||
      !docId ||
      authExpiredRef.current ||
      loggingOutRef.current ||
      deletedDocIdsRef.current.has(docId)
    ) {
      return 'fatal'
    }
    const seq = ++dlpSeqRef.current
    const epoch = sessionEpochRef.current
    setDlpLoading(true)
    if (!preserveError) {
      setDlpError(null)
    }
    try {
      const [exportsList, verification, jobs] = await Promise.all([
        listDocumentExports(docId),
        getDocumentVerification(docId),
        listDocumentJobs(docId),
      ])
      if (
        epoch !== sessionEpochRef.current ||
        authExpiredRef.current ||
        loggingOutRef.current ||
        deletedDocIdsRef.current.has(docId)
      ) {
        return 'fatal'
      }
      if (seq !== dlpSeqRef.current || activeDocIdRef.current !== docId) {
        return 'stale'
      }
      setDlpExports(exportsList)
      setDlpVerification(verification)
      updateJobsByDoc((prev) => ({ ...prev, [docId]: jobs }))
      return 'ok'
    } catch (err) {
      if (
        epoch !== sessionEpochRef.current ||
        authExpiredRef.current ||
        loggingOutRef.current ||
        deletedDocIdsRef.current.has(docId)
      ) {
        return 'fatal'
      }
      if (err instanceof AuthError) {
        handleAdapterError(err, { docId })
        return 'fatal'
      }
      if (err instanceof NotFoundError) {
        const isDocNotFound = isDocumentNotFoundError(err)
        if (seq === dlpSeqRef.current && activeDocIdRef.current === docId) {
          if (!isDocNotFound) {
            setDlpExports([])
            setDlpVerification(null)
            setDlpError(err?.message || 'Không thể tải trạng thái xuất & kiểm định DLP.')
          }
          handleAdapterError(err, { docId })
        } else if (isDocNotFound) {
          revokeDeletedDocState(docId)
        }
        return 'fatal'
      }
      if (seq !== dlpSeqRef.current || activeDocIdRef.current !== docId) {
        return 'stale'
      }
      setDlpExports([])
      setDlpVerification(null)
      setDlpError(err?.message || 'Không thể tải trạng thái xuất & kiểm định DLP.')
      if (
        err instanceof ForbiddenError ||
        err instanceof ValidationError ||
        err instanceof ConflictError
      ) {
        return 'fatal'
      }
      return 'transient'
    } finally {
      if (epoch === sessionEpochRef.current && seq === dlpSeqRef.current) {
        setDlpLoading(false)
      }
    }
  }, [mockMode, updateJobsByDoc])

  function broadcastSessionEvent() {
    try {
      localStorage.setItem('pii-auth-session-event', String(Date.now()))
    } catch {
      // Best-effort cross-tab signal.
    }
  }

  async function handleLogout() {
    if (mockMode || loggingOutRef.current) return
    loadSeqRef.current += 1
    loggingOutRef.current = true
    setLoggingOut(true)
    setLogoutError(null)
    try {
      if (!readCsrfToken()) {
        await getCurrentUser()
      }
      try {
        await logout()
      } catch (err) {
        if (err instanceof ForbiddenError) {
          await getCurrentUser()
          await logout()
        } else {
          throw err
        }
      }
      clearSessionPiiState({ markAuthExpired: true })
      broadcastSessionEvent()
      window.location.replace('/login/?logged_out=1')
    } catch (err) {
      if (err instanceof AuthError) {
        clearSessionPiiState({ markAuthExpired: true })
        broadcastSessionEvent()
        window.location.replace('/login/?logged_out=1')
        return
      }
      clearSessionPiiState({ markAuthExpired: false })
      loggingOutRef.current = false
      setLoggingOut(false)
      setLogoutError('Chưa thể kết thúc phiên trên máy chủ — vui lòng thử đăng xuất lại.')
    }
  }

  useEffect(() => {
    if (mockMode) return
    function handlePageShow(event) {
      if (!event.persisted) return
      loggingOutRef.current = false
      setLoggingOut(false)
      clearSessionPiiState({ markAuthExpired: false })
      setLogoutError(null)
      if (Object.hasOwn(screens, location.hash.slice(1))) {
        setSessionSyncToken((n) => n + 1)
      }
    }
    function handleStorage(event) {
      if (event.key !== 'pii-auth-session-event') return
      if (!Object.hasOwn(screens, location.hash.slice(1))) return
      loggingOutRef.current = false
      setLoggingOut(false)
      clearSessionPiiState({ markAuthExpired: false })
      setLogoutError(null)
      setSessionSyncToken((n) => n + 1)
    }
    function handleVisibilityChange() {
      if (document.visibilityState !== 'visible') return
      if (authExpiredRef.current || loggingOutRef.current) return
      if (!Object.hasOwn(screens, location.hash.slice(1))) return
      const activeUser = currentUserRef.current
      if (!activeUser) return
      const checkEpoch = sessionEpochRef.current
      getCurrentUser()
        .then((user) => {
          if (checkEpoch !== sessionEpochRef.current || loggingOutRef.current) return
          if (!user || user.user_id !== activeUser.user_id) {
            clearSessionPiiState({ markAuthExpired: false })
            setLogoutError(null)
            setSessionSyncToken((n) => n + 1)
          }
        })
        .catch((err) => {
          if (checkEpoch !== sessionEpochRef.current || loggingOutRef.current) return
          if (err instanceof AuthError) {
            handleAdapterError(err)
          }
        })
    }
    window.addEventListener('pageshow', handlePageShow)
    window.addEventListener('storage', handleStorage)
    document.addEventListener('visibilitychange', handleVisibilityChange)
    return () => {
      window.removeEventListener('pageshow', handlePageShow)
      window.removeEventListener('storage', handleStorage)
      document.removeEventListener('visibilitychange', handleVisibilityChange)
    }
  }, [mockMode])

  useEffect(() => {
    if (!isWorkspaceView) {
      if (!mockMode) {
        clearSessionPiiState({ markAuthExpired: false })
        setLogoutError(null)
      }
      return
    }
    if (authExpiredRef.current || loggingOutRef.current) return
    let cancelled = false
    const initEpoch = sessionEpochRef.current
    async function init() {
      let initialId = null
      try {
        if (!isMockMode()) {
          setLogoutError(null)
          const user = await getCurrentUser()
          if (
            cancelled ||
            initEpoch !== sessionEpochRef.current ||
            authExpiredRef.current ||
            loggingOutRef.current
          ) {
            return
          }
          currentUserRef.current = user
          setCurrentUser(user)
        }
        let list
        let listSeq
        do {
          listSeq = docListMutationSeqRef.current
          list = await listReviewDocuments()
          if (
            cancelled ||
            initEpoch !== sessionEpochRef.current ||
            authExpiredRef.current ||
            loggingOutRef.current
          ) {
            return
          }
          // An upload or deletion may have completed while this list was in flight.
        } while (listSeq !== docListMutationSeqRef.current)
        list = list.filter((item) => !deletedDocIdsRef.current.has(item.id))
        docListMutationSeqRef.current += 1
        setDocList(list)
        if (!isMockMode()) {
          setDocuments(list)
        }
        initialId = list.find((d) => d.id === DEFAULT_DOC_ID)?.id ?? list[0]?.id ?? null
        activeDocIdRef.current = initialId || ''
        setActiveDocId(initialId || '')
        if (!initialId) {
          syncActiveDoc(null)
          setDocsLoaded(true)
          return
        }
        const loaded = await loadReviewDocument(initialId)
        if (
          cancelled ||
          initEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current
        ) {
          return
        }
        if (activeDocIdRef.current !== initialId) {
          if (activeDocIdRef.current === '') {
            setDocsLoaded(true)
          }
          return
        }
        syncActiveDoc(loaded)
        setDocsLoaded(true)
      } catch (err) {
        if (
          cancelled ||
          initEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current
        ) {
          return
        }
        if (!(err instanceof AuthError) && initialId && activeDocIdRef.current !== initialId) {
          if (activeDocIdRef.current === '') {
            setDocsLoaded(true)
          }
          return
        }
        if (!(err instanceof AuthError)) {
          setDocsLoaded(true)
        }
        handleAdapterError(err, { docId: initialId })
      }
    }
    init()
    return () => {
      cancelled = true
    }
  }, [isWorkspaceView, sessionSyncToken, mockMode])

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
    if (authExpiredRef.current || loggingOutRef.current || !created) return
    docListMutationSeqRef.current += 1
    deletedDocIdsRef.current.delete(created.id)
    setDocuments((docs) => [created, ...docs.filter((item) => item.id !== created.id)])
    if (!mockMode) {
      setDocList((list) => [created, ...list.filter((item) => item.id !== created.id)])
      addPendingRetryPollDocId(created.id)
    }
  }

  async function handleDeleteDocument(doc) {
    if (!doc?.id || authExpiredRef.current || loggingOutRef.current || deletingDocId) return
    const epoch = sessionEpochRef.current
    setDeletingDocId(doc.id)
    try {
      const result = await deleteReviewDocument(doc.id)
      if (epoch !== sessionEpochRef.current || authExpiredRef.current || loggingOutRef.current) {
        return
      }
      revokeDeletedDocState(doc.id)
      notify(
        mockMode
          ? `Đã xóa "${doc.filename}".`
          : `Đã xóa "${doc.filename}" (hủy ${result.cancelledJobs} tác vụ, dọn ${result.purgedFiles} tệp).`,
      )
    } catch (err) {
      if (epoch !== sessionEpochRef.current) return
      if (err instanceof NotFoundError) {
        revokeDeletedDocState(doc.id)
        notify(`Hồ sơ "${doc.filename}" đã được xóa hoặc hết hạn trước đó.`)
        return
      }
      handleAdapterError(err)
    } finally {
      if (epoch === sessionEpochRef.current) {
        setDeletingDocId(null)
      }
    }
  }

  async function handleTriggerExport() {
    const current = activeDocRef.current
    if (mockMode || !current || current.revisionStatus !== 'LOCKED' || dlpExporting) return
    const epoch = sessionEpochRef.current
    const docId = current.id
    setDlpExporting(true)
    setDlpError(null)
    try {
      const triggered = await triggerDocumentExport(docId, {
        revisionNo: current.revisionNo,
      })
      if (
        epoch !== sessionEpochRef.current ||
        authExpiredRef.current ||
        loggingOutRef.current ||
        deletedDocIdsRef.current.has(docId)
      ) {
        return
      }
      if (activeDocIdRef.current !== docId) {
        addPendingRetryPollDocId(docId)
        return
      }
      notify(
        triggered.reused
          ? `Đang dùng lại tác vụ xuất PDF hiện có (#${triggered.revisionNo}).`
          : `Đã xếp hàng tác vụ xuất PDF (#${triggered.revisionNo}).`,
      )
      const status = await refreshDlpState(docId)
      if (
        (status === 'transient' || status === 'stale') &&
        epoch === sessionEpochRef.current &&
        !authExpiredRef.current &&
        !loggingOutRef.current &&
        !deletedDocIdsRef.current.has(docId)
      ) {
        addPendingRetryPollDocId(docId)
      }
    } catch (err) {
      if (epoch !== sessionEpochRef.current || authExpiredRef.current || loggingOutRef.current) {
        return
      }
      if (err instanceof AuthError) {
        handleAdapterError(err, { docId })
        return
      }
      if (isDocumentNotFoundError(err)) {
        if (activeDocIdRef.current === docId) {
          handleAdapterError(err, { docId })
        } else {
          revokeDeletedDocState(docId)
        }
        return
      }
      if (activeDocIdRef.current !== docId) return
      const msg = err?.message || 'Không thể khởi tạo tác vụ xuất PDF.'
      setDlpError(msg)
      notify(msg)
      if (err instanceof ConflictError) {
        if (err.errorCode === 'ANALYSIS_ALREADY_IN_PROGRESS' && !deletedDocIdsRef.current.has(docId)) {
          addPendingRetryPollDocId(docId)
        }
        refreshDlpState(docId, { preserveError: true })
      }
    } finally {
      if (epoch === sessionEpochRef.current) {
        setDlpExporting(false)
      }
    }
  }

  async function handleDownloadExport(exportItem) {
    const current = activeDocRef.current
    if (mockMode || !current || !exportItem?.exportId || dlpDownloading) return
    const epoch = sessionEpochRef.current
    const docId = current.id
    setDlpDownloading(true)
    setDlpError(null)
    try {
      const { blob, filename } = await downloadDocumentExport(docId, exportItem.exportId)
      if (epoch !== sessionEpochRef.current || activeDocIdRef.current !== docId) return
      const objectUrl = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = objectUrl
      link.download = filename
      link.click()
      setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
      notify(`Đã tải xuống tệp PDF đã che (${filename}).`)
    } catch (err) {
      if (epoch !== sessionEpochRef.current || authExpiredRef.current || loggingOutRef.current) {
        return
      }
      if (err instanceof AuthError) {
        handleAdapterError(err, { docId })
        return
      }
      if (isDocumentNotFoundError(err)) {
        if (activeDocIdRef.current === docId) {
          handleAdapterError(err, { docId })
        } else {
          revokeDeletedDocState(docId)
        }
        return
      }
      if (activeDocIdRef.current !== docId) return
      const msg =
        err instanceof ConflictError
          ? err.message || 'Bị chặn tải xuống (fail-closed): Kiểm định DLP chưa đạt chuẩn PASS.'
          : err?.message || 'Không thể tải xuống tệp PDF đã che.'
      setDlpError(msg)
      notify(msg)
      refreshDlpState(docId, { preserveError: true })
    } finally {
      if (epoch === sessionEpochRef.current) {
        setDlpDownloading(false)
      }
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

  useEffect(() => {
    if (
      mockMode ||
      view !== 'dlp' ||
      !docsLoaded ||
      !activeDocId ||
      activeDoc?.id !== activeDocId ||
      authExpired ||
      loggingOut ||
      !currentUser
    ) {
      return
    }
    refreshDlpState(activeDocId)
  }, [mockMode, view, docsLoaded, activeDocId, activeDoc?.id, authExpired, loggingOut, currentUser, refreshDlpState])

  async function syncDocumentListAndFlushRefreshes({ epoch, signal } = {}) {
    const listSeq = docListMutationSeqRef.current
    try {
      const freshList = await listReviewDocuments({ signal })
      if (
        signal?.aborted ||
        epoch !== sessionEpochRef.current ||
        authExpiredRef.current ||
        loggingOutRef.current
      ) {
        return
      }
      if (listSeq !== docListMutationSeqRef.current) {
        setPendingListRefreshFlag(true)
        return
      }
      const safeList = freshList.filter((item) => !deletedDocIdsRef.current.has(item.id))
      setDocList(safeList)
      setDocuments(safeList)
      setPendingListRefreshFlag(false)
    } catch (err) {
      if (
        err?.name === 'AbortError' ||
        signal?.aborted ||
        epoch !== sessionEpochRef.current ||
        authExpiredRef.current ||
        loggingOutRef.current
      ) {
        return
      }
      if (err instanceof AuthError) {
        handleAdapterError(err)
        return
      }
      setPendingListRefreshFlag(true)
      return
    }
    if (
      signal?.aborted ||
      epoch !== sessionEpochRef.current ||
      authExpiredRef.current ||
      loggingOutRef.current
    ) {
      return
    }
    const pendingAnalyze = pendingAnalyzeRefreshDocIdsRef.current
    const pendingExport = pendingExportRefreshDocIdsRef.current
    pendingAnalyzeRefreshDocIdsRef.current = new Set()
    pendingExportRefreshDocIdsRef.current = new Set()
    const currentActiveDocId = activeDocIdRef.current
    if (currentActiveDocId && !deletedDocIdsRef.current.has(currentActiveDocId)) {
      if (pendingAnalyze.has(currentActiveDocId)) {
        const preservedErrorMessage =
          pendingAnalyzeErrorByDocRef.current.get(currentActiveDocId) || null
        pendingAnalyzeErrorByDocRef.current.delete(currentActiveDocId)
        fetchAndActivateDoc(currentActiveDocId, { preservedErrorMessage })
      }
      if (pendingExport.has(currentActiveDocId)) {
        refreshDlpState(currentActiveDocId)
      }
    }
  }

  const canPoll = !mockMode && isWorkspaceView && Boolean(currentUser) && !authExpired && !loggingOut

  const trackedPollKey = useMemo(() => {
    if (!canPoll) return ''
    const tracked = new Set()
    for (const doc of documents) {
      const docJobs = jobsByDoc[doc.id] || []
      const hasActiveJob = docJobs.some((j) => ACTIVE_JOB_STATUSES.has(j.status))
      const hasOnlyTerminalJobs = docJobs.length > 0 && !hasActiveJob
      if ((doc.status === 'processing' && !hasOnlyTerminalJobs) || hasActiveJob) {
        tracked.add(doc.id)
      }
    }
    if (view === 'dlp' && activeDocId) {
      const activeJobs = jobsByDoc[activeDocId] || []
      if (activeJobs.some((j) => ACTIVE_JOB_STATUSES.has(j.status))) {
        tracked.add(activeDocId)
      }
    }
    for (const pendingId of pendingRetryPollDocIds) {
      if (!deletedDocIdsRef.current.has(pendingId)) {
        tracked.add(pendingId)
      }
    }
    return Array.from(tracked).sort().join(',')
  }, [canPoll, documents, jobsByDoc, pendingRetryPollDocIds, view, activeDocId])

  useEffect(() => {
    if (!canPoll || (trackedPollKey === '' && !pendingListRefresh)) return

    let effectDisposed = false
    let timerId = null
    const pollEpoch = sessionEpochRef.current
    const pollIds = trackedPollKey ? trackedPollKey.split(',') : []

    async function pollOnce() {
      if (effectDisposed || document.visibilityState === 'hidden') return
      if (pollEpoch !== sessionEpochRef.current || authExpiredRef.current || loggingOutRef.current) {
        return
      }
      if (pollInFlightRef.current) return

      const token = ++pollTokenSeqRef.current
      const controller = new AbortController()
      pollInFlightRef.current = { token, controller }

      try {
        const updates =
          pollIds.length > 0
            ? await Promise.all(
                pollIds.map(async (docId) => {
                  try {
                    const nextJobs = await listDocumentJobs(docId, { signal: controller.signal })
                    return { docId, nextJobs, err: null }
                  } catch (err) {
                    return { docId, nextJobs: null, err }
                  }
                }),
              )
            : []
        if (
          controller.signal.aborted ||
          pollEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current
        ) {
          return
        }

        for (const { err } of updates) {
          if (err instanceof AuthError) {
            handleAdapterError(err)
            return
          }
        }

        const deletedDocIds = []
        const settledRetryPollIds = []
        for (const { docId, nextJobs, err } of updates) {
          if (deletedDocIdsRef.current.has(docId)) continue
          if (isDocumentNotFoundError(err)) {
            deletedDocIds.push(docId)
          } else if (
            nextJobs ||
            err instanceof ForbiddenError ||
            err instanceof ConflictError ||
            err instanceof ValidationError ||
            err instanceof NotFoundError
          ) {
            settledRetryPollIds.push(docId)
          }
        }
        const deletedSet = new Set(deletedDocIds)

        const prevMap = jobsByDocRef.current
        let nextMap = prevMap
        let jobsChanged = false
        let anyFinished = false

        for (const { docId, nextJobs } of updates) {
          if (!nextJobs) continue
          if (deletedDocIdsRef.current.has(docId) || deletedSet.has(docId)) continue
          const oldJobs = prevMap[docId] || []
          const finishedTypes = detectFinishedJobTypes(oldJobs, nextJobs)
          if (finishedTypes.size > 0) {
            anyFinished = true
            queueFinishedJobRefreshes(docId, finishedTypes, nextJobs)
          }
          if (!jobsChanged) {
            nextMap = { ...prevMap }
            jobsChanged = true
          }
          nextMap[docId] = nextJobs
        }
        if (jobsChanged) {
          updateJobsByDoc(nextMap)
        }

        if (settledRetryPollIds.length > 0) {
          removePendingRetryPollDocIds(settledRetryPollIds)
        }

        for (const docId of deletedDocIds) {
          revokeDeletedDocState(docId)
        }

        if (anyFinished || pendingListRefreshRef.current) {
          await syncDocumentListAndFlushRefreshes({ epoch: pollEpoch, signal: controller.signal })
        }
      } finally {
        if (pollInFlightRef.current?.token === token) {
          pollInFlightRef.current = null
        }
      }
    }

    function schedule() {
      if (effectDisposed) return
      timerId = setTimeout(run, 3500)
    }

    async function run() {
      timerId = null
      if (effectDisposed) return
      try {
        await pollOnce()
      } finally {
        if (!effectDisposed) {
          schedule()
        }
      }
    }

    schedule()
    return () => {
      effectDisposed = true
      if (timerId !== null) clearTimeout(timerId)
    }
  }, [canPoll, trackedPollKey, pendingListRefresh, refreshDlpState, updateJobsByDoc, queueFinishedJobRefreshes])

  function setSelected(regionId) {
    setSelectedByDoc((prev) => {
      const next = { ...prev, [activeDocId]: regionId }
      selectedByDocRef.current = next
      return next
    })
  }

  function selectDoc(nextDocId) {
    if (authExpiredRef.current || loggingOutRef.current) return
    clearHistory()
    dlpSeqRef.current += 1
    pendingAnalyzeErrorByDocRef.current.delete(nextDocId)
    setDlpExports([])
    setDlpVerification(null)
    setDlpError(null)
    setDlpLoading(false)
    activeDocIdRef.current = nextDocId
    setActiveDocId(nextDocId)
    fetchAndActivateDoc(nextDocId)
  }

  const enqueueMutation = useCallback((buildPatch, explicitDocId) => {
    const queuedDocId = explicitDocId ?? activeDocIdRef.current
    const queuedEpoch = sessionEpochRef.current
    if (!queuedDocId || authExpiredRef.current || loggingOutRef.current) {
      return commitQueueRef.current
    }
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        const current = activeDocRef.current
        if (
          !current ||
          queuedEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current ||
          current.id !== queuedDocId ||
          activeDocIdRef.current !== queuedDocId
        ) {
          return
        }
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
        if (
          queuedEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current ||
          activeDocIdRef.current !== queuedDocId
        ) {
          return
        }
        if (updated.revisionNo !== current.revisionNo + 1) {
          clearHistory()
        } else if (preSnapshot) {
          historyRef.current.undo = [
            ...historyRef.current.undo.slice(-(MAX_HISTORY_STEPS - 1)),
            preSnapshot,
          ]
          historyRef.current.redo = []
          syncHistoryCounts()
        }
        setAdapterError(null)
        syncActiveDoc(updated)
        setSelectedByDoc((prev) => {
          const nextSelected =
            patch.nextSelected !== undefined
              ? patch.nextSelected == null
                ? null
                : remapSelectedRegionId(patch.nextSelected, patch.regions, updated.regions)
              : remapSelectedRegionId(
                  selectedByDocRef.current[current.id],
                  patch.regions,
                  updated.regions,
                )
          const next = { ...prev, [current.id]: nextSelected }
          selectedByDocRef.current = next
          return next
        })
        if (wasLocked) {
          notify('Bản khóa cũ đã hết hiệu lực vì có chỉnh sửa mới — hãy khóa lại trước khi xuất.')
        } else if (patch.notifyText) {
          notify(patch.notifyText)
        }
      })
      .catch((err) => {
        if (queuedEpoch !== sessionEpochRef.current) return
        if (!(err instanceof AuthError) && activeDocIdRef.current !== queuedDocId) return
        handleAdapterError(err, { docId: queuedDocId })
      })
    return commitQueueRef.current
  }, [])

  function setRegions(updater, options = {}, explicitDocId) {
    return enqueueMutation((current) => {
      let resolvedTargetId = options.targetId
      if (options.targetId !== undefined) {
        const resolved = resolveTargetRegionId(
          options.targetId,
          options.baseRegions || current.regions,
          current.regions,
        )
        if (!resolved.ok) {
          notify('Vùng đã thay đổi do đồng bộ — vui lòng thao tác lại.')
          return null
        }
        resolvedTargetId = resolved.id
      }
      const nextRegions =
        typeof updater === 'function' ? updater(current.regions, resolvedTargetId) : updater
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
      let resolvedNextSelected = options.nextSelected
      if (
        resolvedNextSelected != null &&
        options.baseRegions &&
        !nextRegions.some((r) => r.id === resolvedNextSelected)
      ) {
        const nextResolved = resolveTargetRegionId(
          resolvedNextSelected,
          options.baseRegions,
          current.regions,
        )
        resolvedNextSelected =
          nextResolved.ok && nextRegions.some((r) => r.id === nextResolved.id)
            ? nextResolved.id
            : null
      }
      return {
        regions: nextRegions,
        reviewedPages: nextReviewedPages,
        notifyText: options.notifyText,
        nextSelected: resolvedNextSelected,
        recordHistory: options.recordHistory !== false,
      }
    }, explicitDocId)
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
      }, expectedDocId),
    [enqueueMutation],
  )

  function stepHistory(direction, explicitDocId) {
    const queuedDocId = explicitDocId ?? activeDocIdRef.current
    const queuedEpoch = sessionEpochRef.current
    if (!queuedDocId || authExpiredRef.current || loggingOutRef.current) {
      return commitQueueRef.current
    }
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        const current = activeDocRef.current
        if (
          !current ||
          current.revisionStatus === 'LOCKED' ||
          queuedEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current ||
          current.id !== queuedDocId ||
          activeDocIdRef.current !== queuedDocId
        ) {
          return
        }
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
        const remapped = remapSnapshotRegionsForCurrent(targetSnapshot.regions, current.regions)
        if (!remapped.ok) {
          clearHistory()
          notify('Lịch sử hoàn tác không còn khớp với phiên bản mới — vui lòng thao tác lại.')
          return
        }
        const updated = await saveReviewDecisions(current.id, {
          expectedRevisionNo: current.revisionNo,
          regions: remapped.regions,
          reviewedPages: targetSnapshot.reviewedPages,
        })
        if (
          queuedEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current ||
          activeDocIdRef.current !== queuedDocId
        ) {
          return
        }
        if (updated.revisionNo !== current.revisionNo + 1) {
          clearHistory()
        } else {
          historyRef.current[sourceKey] = sourceStack.slice(0, -1)
          historyRef.current[targetKey] = [
            ...historyRef.current[targetKey].slice(-(MAX_HISTORY_STEPS - 1)),
            currentSnapshot,
          ]
          syncHistoryCounts()
        }
        setAdapterError(null)
        syncActiveDoc(updated)
        const nextSelected =
          targetSnapshot.selected == null
            ? null
            : remapSelectedRegionId(targetSnapshot.selected, targetSnapshot.regions, updated.regions)
        setSelectedByDoc((prev) => {
          const next = { ...prev, [current.id]: nextSelected }
          selectedByDocRef.current = next
          return next
        })
        notify(
          direction === 'undo'
            ? 'Đã hoàn tác thao tác trước đó.'
            : 'Đã làm lại thao tác vừa hoàn tác.',
        )
      })
      .catch((err) => {
        if (queuedEpoch !== sessionEpochRef.current) return
        if (!(err instanceof AuthError) && activeDocIdRef.current !== queuedDocId) return
        handleAdapterError(err, { docId: queuedDocId })
      })
    return commitQueueRef.current
  }

  function undo(explicitDocId) {
    return stepHistory('undo', explicitDocId)
  }

  function redo(explicitDocId) {
    return stepHistory('redo', explicitDocId)
  }

  function retryPage(pageNumber, explicitDocId) {
    const queuedDocId = explicitDocId ?? activeDocIdRef.current
    const queuedEpoch = sessionEpochRef.current
    if (!queuedDocId || authExpiredRef.current || loggingOutRef.current || retryingPageRef.current) {
      return commitQueueRef.current
    }
    retryingPageRef.current = true
    setRetryingPage(true)
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        try {
          const current = activeDocRef.current
          if (
            !current ||
            queuedEpoch !== sessionEpochRef.current ||
            authExpiredRef.current ||
            loggingOutRef.current ||
            current.id !== queuedDocId ||
            activeDocIdRef.current !== queuedDocId
          ) {
            return
          }
          const prevRegions = current.regions
          const updated = await retryFailedPage(current.id, pageNumber)
          if (
            queuedEpoch !== sessionEpochRef.current ||
            authExpiredRef.current ||
            loggingOutRef.current
          ) {
            return
          }
          if (activeDocIdRef.current !== queuedDocId) {
            if (!mockMode && !deletedDocIdsRef.current.has(queuedDocId)) {
              addPendingRetryPollDocId(queuedDocId)
            }
            return
          }
          clearHistory()
          setAdapterError(null)
          syncActiveDoc(updated, { prevRegions })
          setReloadToken((t) => t + 1)
          if (!mockMode && !deletedDocIdsRef.current.has(updated.id)) {
            listDocumentJobs(updated.id)
              .then((jobs) => {
                if (
                  queuedEpoch !== sessionEpochRef.current ||
                  authExpiredRef.current ||
                  loggingOutRef.current ||
                  deletedDocIdsRef.current.has(updated.id)
                ) {
                  return
                }
                const oldJobs = jobsByDocRef.current[updated.id] || []
                updateJobsByDoc((prev) => ({ ...prev, [updated.id]: jobs }))
                removePendingRetryPollDocIds([updated.id])
                const finishedTypes = detectFinishedJobTypes(oldJobs, jobs)
                if (finishedTypes.size > 0) {
                  queueFinishedJobRefreshes(updated.id, finishedTypes, jobs)
                  syncDocumentListAndFlushRefreshes({ epoch: queuedEpoch })
                }
              })
              .catch((err) => {
                if (
                  queuedEpoch !== sessionEpochRef.current ||
                  authExpiredRef.current ||
                  loggingOutRef.current
                ) {
                  return
                }
                if (err instanceof AuthError || isDocumentNotFoundError(err)) {
                  handleAdapterError(err, { docId: updated.id })
                  return
                }
                if (deletedDocIdsRef.current.has(updated.id)) return
                if (
                  err instanceof ForbiddenError ||
                  err instanceof ValidationError ||
                  err instanceof ConflictError ||
                  err instanceof NotFoundError
                ) {
                  return
                }
                addPendingRetryPollDocId(updated.id)
              })
          }
          notify(
            mockMode
              ? `Đã phân tích lại trang ${pageNumber}. Vui lòng kiểm tra trực quan.`
              : `Đã xếp hàng tác vụ phân tích lại trang ${pageNumber} — hệ thống sẽ tự cập nhật tiến trình.`,
          )
        } finally {
          if (queuedEpoch === sessionEpochRef.current) {
            retryingPageRef.current = false
            setRetryingPage(false)
          }
        }
      })
      .catch((err) => {
        if (
          queuedEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current
        ) {
          return
        }
        if (!(err instanceof AuthError) && activeDocIdRef.current !== queuedDocId) return
        handleAdapterError(err, { docId: queuedDocId })
      })
    return commitQueueRef.current
  }

  function lock(explicitDocId) {
    const queuedDocId = explicitDocId ?? activeDocIdRef.current
    const queuedEpoch = sessionEpochRef.current
    if (!queuedDocId || authExpiredRef.current || loggingOutRef.current) {
      return commitQueueRef.current
    }
    commitQueueRef.current = commitQueueRef.current
      .catch(() => {})
      .then(async () => {
        const current = activeDocRef.current
        if (
          !current ||
          queuedEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current ||
          current.id !== queuedDocId ||
          activeDocIdRef.current !== queuedDocId
        ) {
          return
        }
        const updated = await lockReviewRevision(current.id, {
          expectedRevisionNo: current.revisionNo,
        })
        if (
          queuedEpoch !== sessionEpochRef.current ||
          authExpiredRef.current ||
          loggingOutRef.current ||
          activeDocIdRef.current !== queuedDocId
        ) {
          return
        }
        clearHistory()
        setAdapterError(null)
        syncActiveDoc(updated)
        location.hash = 'dlp'
        const revLabel = updated.lockedRevision?.id ?? `#${updated.revisionNo}`
        notify('Đã khóa bản ghi ' + revLabel + ' và chuyển sang Cổng DLP.')
        if (!mockMode) {
          refreshDlpState(updated.id)
        }
      })
      .catch((err) => {
        if (queuedEpoch !== sessionEpochRef.current) return
        if (!(err instanceof AuthError) && activeDocIdRef.current !== queuedDocId) return
        handleAdapterError(err, { docId: queuedDocId })
      })
    return commitQueueRef.current
  }

  const activeRegions = activeDoc?.regions || []
  const selected = selectedByDoc[activeDocId] ?? null
  const workspaceAllowed = mockMode || (Boolean(currentUser) && !authExpired && !loggingOut)

  if (!Object.hasOwn(screens, view)) return <Landing />
  return (
    <div className="app-shell">
      <div className="app-workspace">
        <Header
          {...{ view, white, mockMode, currentUser, loggingOut }}
          toggleTheme={() => setWhite(!white)}
          onLogout={handleLogout}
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
          {logoutError && (
            <div id="logoutErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
              <span>{logoutError}</span>
              <button
                type="button"
                id="retryLogoutBtn"
                className="btn btn--primary btn--sm"
                onClick={handleLogout}
              >
                Thử đăng xuất lại
              </button>
            </div>
          )}
          {!workspaceAllowed && !authExpired && !logoutError && (
            <section className="view-section" aria-busy={!adapterError}>
              <div className="page-container">
                {adapterError && (
                  <div id="authCheckErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
                    <span>{adapterError.message}</span>
                  </div>
                )}
                {!adapterError && <p>Đang xác thực phiên làm việc...</p>}
              </div>
            </section>
          )}
          {view === 'queue' && workspaceAllowed && (
            <Queue
              {...{ documents, jobsByDoc, search, setSearch, filter, setFilter, ttl, notify }}
              accepted={activeRegions.filter((item) => item.status === 'accepted').length}
              isMockMode={mockMode}
              deletingDocId={deletingDocId}
              onAuthExpired={handleAdapterError}
              onDocumentUploaded={handleDocumentUploaded}
              onRetryDocument={handleRetryQueueDocument}
              onOpenDocument={handleOpenQueueDocument}
              onDeleteDocument={handleDeleteDocument}
            />
          )}
          {view === 'studio' && workspaceAllowed && (
            activeDoc ? (
              <Studio
                doc={activeDoc}
                docList={docList}
                activeDocId={activeDocId}
                isSwitchingDoc={activeDoc.id !== activeDocId}
                onSelectDoc={selectDoc}
                entities={activeRegions}
                setEntities={(updater, options) => setRegions(updater, options, activeDoc.id)}
                selected={selected}
                setSelected={setSelected}
                stamp={stamp}
                setStamp={setStamp}
                onMarkPageViewed={markPageViewed}
                onRetryFailedPage={(pageNo) => retryPage(pageNo, activeDoc.id)}
                canUndo={historyCounts.undo > 0 && activeDoc.revisionStatus !== 'LOCKED'}
                canRedo={historyCounts.redo > 0 && activeDoc.revisionStatus !== 'LOCKED'}
                onUndo={() => undo(activeDoc.id)}
                onRedo={() => redo(activeDoc.id)}
                adapterError={adapterError}
                onReloadLatest={() => fetchAndActivateDoc(activeDocId)}
                reloadToken={reloadToken}
                isMockMode={mockMode}
                retryingPage={retryingPage}
                lock={() => lock(activeDoc.id)}
                notify={notify}
              />
            ) : (
              <section
                id="view-studio"
                className="view-section"
                aria-busy={!(docsLoaded && !activeDocId && docList.length === 0) && !adapterError}
              >
                <div className="page-container">
                  {adapterError && (
                    <div id="studioErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
                      <span>{adapterError.message}</span>
                      {activeDocId && (
                        <button
                          type="button"
                          id="reloadLatestBtn"
                          className="btn btn--secondary btn--sm"
                          onClick={() => fetchAndActivateDoc(activeDocId)}
                        >
                          Tải lại phiên bản mới nhất
                        </button>
                      )}
                    </div>
                  )}
                  {!adapterError && (
                    <p>
                      {docsLoaded && !activeDocId && docList.length === 0
                        ? 'Chưa có hồ sơ nào cần kiểm duyệt.'
                        : 'Đang tải hồ sơ kiểm duyệt...'}
                    </p>
                  )}
                </div>
              </section>
            )
          )}
          {view === 'dlp' && workspaceAllowed && (
            <Dlp
              revision={activeDoc?.lockedRevision || null}
              activeDocId={activeDocId}
              isMockMode={mockMode}
              pass={pass}
              setPass={setPass}
              notify={notify}
              exportsList={dlpExports}
              verification={dlpVerification}
              jobs={jobsByDoc[activeDocId] || []}
              dlpLoading={dlpLoading}
              dlpExporting={dlpExporting}
              dlpDownloading={dlpDownloading}
              dlpError={dlpError}
              onTriggerExport={handleTriggerExport}
              onDownloadExport={handleDownloadExport}
              onRefreshDlp={() => refreshDlpState(activeDocId)}
            />
          )}
          {view === 'policy' && workspaceAllowed && (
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
