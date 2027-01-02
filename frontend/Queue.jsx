import { useEffect, useRef, useState } from 'react'
import { formatPageWarning } from './dlpHelpers'
import { statuses } from './fixtures'
import { AuthError, uploadReviewDocument } from './reviewAdapter'
import cover from './assets/queue-cover.png'

const MAX_UPLOAD_BYTES = 25 * 1024 * 1024

function Actions({
  doc,
  retry,
  onOpenDocument,
  onDeleteDocument,
  confirmDeleteId,
  setConfirmDeleteId,
  deletingDocId,
  isMockMode,
}) {
  const verified = doc.status === 'dlp_verified'
  const view = verified ? 'dlp' : 'studio'
  const isConfirming = confirmDeleteId === doc.id
  const isDeleting = deletingDocId === doc.id
  return (
    <div className="queue-actions">
      {isMockMode && doc.status === 'page_error' && (
        <button
          type="button"
          className="btn btn--secondary btn--sm"
          data-retry={doc.id}
          onClick={() => retry(doc)}
        >
          Thử lại trang {doc.errorPage}
        </button>
      )}
      <a
        className="btn btn--secondary btn--sm"
        data-open={view}
        href={'#' + view}
        onClick={() => onOpenDocument?.(doc)}
      >
        {verified ? 'Cổng DLP' : 'Mở Studio'}
      </a>
      {!isConfirming ? (
        <button
          type="button"
          className="btn btn--ghost btn--sm btn--danger-text"
          data-delete={doc.id}
          disabled={isDeleting}
          onClick={() => setConfirmDeleteId(doc.id)}
        >
          {isDeleting ? 'Đang xóa...' : 'Xóa'}
        </button>
      ) : (
        <span className="queue-delete-confirm" role="group" aria-label={`Xác nhận xóa ${doc.filename}`}>
          <button
            type="button"
            className="btn btn--danger btn--sm"
            data-confirm-delete={doc.id}
            disabled={isDeleting}
            onClick={() => onDeleteDocument?.(doc)}
          >
            {isDeleting ? 'Đang xóa...' : 'Xác nhận xóa'}
          </button>
          <button
            type="button"
            className="btn btn--ghost btn--sm"
            data-cancel-delete={doc.id}
            disabled={isDeleting}
            onClick={() => setConfirmDeleteId(null)}
          >
            Hủy
          </button>
        </span>
      )}
    </div>
  )
}

const JOB_TYPE_LABELS = {
  ANALYZE: 'Phân tích',
  PAGE_RETRY: 'Phân tích lại trang',
  EXPORT: 'Xuất DLP',
}

const JOB_STATUS_LABELS = {
  QUEUED: 'Đang xếp hàng',
  RUNNING: 'Đang chạy',
  SUCCEEDED: 'Hoàn tất',
  FAILED: 'Thất bại',
  CANCELLED: 'Đã hủy',
}

function formatQueueErrorText(doc, latestJob) {
  const raw = latestJob?.errorMessage || doc.errorReason || ''
  const formatted = formatPageWarning(raw)
  if (doc.errorPage != null) {
    if (!formatted) {
      return `Lỗi phân tích trang ${doc.errorPage} — mở Studio để thử lại.`
    }
    if (formatted.toLowerCase().startsWith(`trang ${doc.errorPage}`)) {
      return formatted
    }
    return `Trang ${doc.errorPage}: ${formatted}`
  }
  return formatted
}

function Progress({ doc, latestJob }) {
  const jobLabel = latestJob ? JOB_STATUS_LABELS[latestJob.status] || latestJob.status : null
  const jobTypeLabel = latestJob ? JOB_TYPE_LABELS[latestJob.jobType] || latestJob.jobType : null
  const jobAttemptText =
    latestJob && Number.isFinite(latestJob.attempt)
      ? `${latestJob.attempt}/${latestJob.maxAttempts}`
      : null
  const queueErrorText = formatQueueErrorText(doc, latestJob)
  return (
    <>
      <span className="mono">
        Trang {doc.processedPages}/{doc.totalPages}
      </span>
      <progress aria-label="Tiến độ OCR" data-state={doc.status} max={doc.totalPages} value={doc.processedPages} />
      {latestJob && (
        <small
          className="queue-job-meta mono"
          data-job-type={latestJob.jobType}
          data-job-status={latestJob.status}
        >
          {jobTypeLabel}: {jobLabel}
          {jobAttemptText ? ` (${jobAttemptText})` : ''}
        </small>
      )}
      {queueErrorText && (
        <small
          className="queue-error"
          data-error-page={doc.errorPage != null ? doc.errorPage : undefined}
        >
          {queueErrorText}
        </small>
      )}
    </>
  )
}

function Badge({ status }) {
  const { badge, label } = statuses[status] || statuses.processing
  return <span className={'badge ' + badge}><i className="status-dot" aria-hidden="true" />{label}</span>
}

function QueueRow({
  doc,
  latestJob,
  retry,
  onOpenDocument,
  onDeleteDocument,
  confirmDeleteId,
  setConfirmDeleteId,
  deletingDocId,
  isMockMode,
}) {
  const size =
    doc.fileSizeKb >= 1024 ? (doc.fileSizeKb / 1024).toFixed(1) + ' MB' : doc.fileSizeKb + ' KB'
  return (
    <tr>
      <td>
        <strong>{doc.filename}</strong>
        <small>
          {doc.uploader} · {doc.uploadedAt}
        </small>
      </td>
      <td>
        <span className="badge badge--neutral mono">{doc.pageType}</span>
      </td>
      <td>
        <Progress doc={doc} latestJob={latestJob} />
      </td>
      <td>
        <Badge status={doc.status} />
      </td>
      <td className="num mono">{size}</td>
      <td className="num">
        <Actions
          doc={doc}
          retry={retry}
          onOpenDocument={onOpenDocument}
          onDeleteDocument={onDeleteDocument}
          confirmDeleteId={confirmDeleteId}
          setConfirmDeleteId={setConfirmDeleteId}
          deletingDocId={deletingDocId}
          isMockMode={isMockMode}
        />
      </td>
    </tr>
  )
}

function QueueCard({
  doc,
  latestJob,
  retry,
  onOpenDocument,
  onDeleteDocument,
  confirmDeleteId,
  setConfirmDeleteId,
  deletingDocId,
  isMockMode,
}) {
  return (
    <article className="mobile-file">
      <div className="mobile-file-header">
        <div><strong>{doc.filename}</strong><small>{doc.uploader} · {doc.uploadedAt}</small></div>
        <Badge status={doc.status} />
      </div>
      <Progress doc={doc} latestJob={latestJob} />
      <Actions
        doc={doc}
        retry={retry}
        onOpenDocument={onOpenDocument}
        onDeleteDocument={onDeleteDocument}
        confirmDeleteId={confirmDeleteId}
        setConfirmDeleteId={setConfirmDeleteId}
        deletingDocId={deletingDocId}
        isMockMode={isMockMode}
      />
    </article>
  )
}

export default function Queue({
  documents,
  jobsByDoc = {},
  onDocumentUploaded,
  onRetryDocument,
  onOpenDocument,
  onDeleteDocument,
  deletingDocId = null,
  accepted,
  ttl,
  notify,
  search,
  setSearch,
  filter,
  setFilter,
  isMockMode = true,
  onAuthExpired,
}) {
  const input = useRef(null)
  const mountedRef = useRef(true)
  const uploadingRef = useRef(false)
  const [dragging, setDragging] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState(null)
  const [failedFile, setFailedFile] = useState(null)
  const [confirmDeleteId, setConfirmDeleteId] = useState(null)
  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])
  const query = search.trim().toLowerCase()
  const filtered = documents.filter(
    (doc) =>
      (filter === 'ALL' || doc.status === filter) &&
      [doc.filename, doc.uploader].some((text) => text.toLowerCase().includes(query)),
  )
  const ready = documents.filter((doc) => doc.status === 'review_ready').length
  const pagesDone = documents.reduce((sum, doc) => sum + doc.processedPages, 0)
  const pagesTotal = documents.reduce((sum, doc) => sum + doc.totalPages, 0)
  function retry(doc) {
    if (!isMockMode) return
    onRetryDocument?.(doc)
  }
  async function handleDelete(doc) {
    if (!doc?.id || !onDeleteDocument) return
    setConfirmDeleteId(null)
    await onDeleteDocument(doc)
  }
  async function add(file) {
    if (!file || uploadingRef.current) return
    if (!/\.pdf$/i.test(file.name) || file.size > MAX_UPLOAD_BYTES) {
      notify('Hãy chọn một tệp PDF có dung lượng tối đa 25 MB.')
      return
    }
    uploadingRef.current = true
    setUploading(true)
    setUploadError(null)
    setFailedFile(isMockMode ? null : file)
    try {
      const created = await uploadReviewDocument(file)
      if (!mountedRef.current) return
      setFailedFile(null)
      onDocumentUploaded?.(created)
      notify(
        isMockMode
          ? 'Đã thêm "' + file.name + '" vào hàng đợi.'
          : 'Đã tải lên "' + file.name + '" vào hàng đợi xử lý.',
      )
    } catch (err) {
      if (err instanceof AuthError) {
        if (mountedRef.current) setFailedFile(null)
        onAuthExpired?.(err)
        return
      }
      if (!mountedRef.current) return
      const msg = err?.message || 'Không thể tải tệp PDF lên máy chủ.'
      setUploadError(msg)
      notify(msg)
    } finally {
      uploadingRef.current = false
      if (mountedRef.current) {
        setUploading(false)
      }
    }
  }
  function chooseFile(e) {
    add(e.target.files[0])
    e.target.value = ''
  }
  function dragOver(e) {
    e.preventDefault()
    setDragging(true)
  }
  function dragLeave(e) {
    if (!e.currentTarget.contains(e.relatedTarget)) setDragging(false)
  }
  function drop(e) {
    e.preventDefault()
    setDragging(false)
    add(e.dataTransfer.files[0])
  }
  return (
    <section id="view-queue" className="view-section">
      <div className="page-container">
        <header
          id="dropzoneBox"
          className={dragging ? 'intake is-dragging' : 'intake'}
          onDragOver={dragOver}
          onDragLeave={dragLeave}
          onDrop={drop}
        >
          <div className="intake__copy">
            <h1 className="page-title">Hàng đợi tài liệu</h1>
            <p>Tiếp nhận PDF, theo dõi từng trang và chuyển hồ sơ sang Studio kiểm duyệt.</p>
            <div className="intake__actions">
              <input
                type="file"
                ref={input}
                id="pdfUploadInput"
                onChange={chooseFile}
                accept="application/pdf"
                hidden
              />
              <button
                type="button"
                id="uploadPrimaryBtn"
                onClick={() => input.current.click()}
                className="btn"
                disabled={uploading}
              >
                <span aria-hidden="true">↑</span> {uploading ? 'Đang tải lên...' : 'Tải PDF lên'}
              </button>
              <small>hoặc kéo thả tệp vào đây · tối đa 25 MB</small>
            </div>
          </div>
          <div className="folio" aria-hidden="true">
            <span className="leaf back"></span>
            <span className="leaf middle"></span>
            <img className="leaf cover" width="690" height="876" alt="" src={cover} />
          </div>
        </header>

        {uploadError && (
          <div
            id="queueUploadErrorBanner"
            className="page-warning-strip page-warning-strip--danger"
            role="alert"
          >
            <span>{uploadError}</span>
            {failedFile && (
              <button
                type="button"
                id="retryUploadBtn"
                className="btn btn--secondary btn--sm"
                disabled={uploading}
                onClick={() => add(failedFile)}
              >
                Thử lại tải lên
              </button>
            )}
          </div>
        )}

        <section className="kpi-grid" aria-label="Chỉ số tổng quan phiên làm việc">
          <div className="kpi-card kpi-card--primary">
            <span className="kpi-card__label">Đang chờ kiểm duyệt</span>
            <span id="kpiReadyDocs" className="kpi-card__value">
              {ready} tệp
            </span>
            <span id="kpiTotalDocsNote" className="kpi-card__delta">
              Trong tổng số {documents.length} tài liệu
            </span>
          </div>

          <div className="kpi-card">
            <span className="kpi-card__label">Vùng PII đã đánh dấu</span>
            <span id="kpiSealedCount" className="kpi-card__value">
              {accepted}
            </span>
            <span className="kpi-card__delta">Chuẩn tọa độ CORE-02 (72 DPI)</span>
          </div>

          <div className="kpi-card">
            <span className="kpi-card__label">Số trang đã bóc tách</span>
            <span id="kpiPageProgress" className="kpi-card__value">
              {pagesDone} / {pagesTotal}
            </span>
            <span className="kpi-card__delta">Gồm Native, Scanned và Mixed</span>
          </div>

          <div className="kpi-card">
            <span className="kpi-card__label">Thời hạn tự hủy phiên</span>
            <span id="kpiRetention" className="kpi-card__value">
              {ttl} phút
            </span>
            <span className="kpi-card__delta">Chính sách Zero-Retention bật</span>
          </div>
        </section>

        <section className="panel queue-panel" aria-label="Danh sách tài liệu và tiến trình xử lý">
          <div className="queue-tools">
            <h2 className="queue-title">Danh sách tài liệu</h2>
            <input
              id="queueSearchInput"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              type="search"
              className="input"
              placeholder="Lọc theo tên tệp hoặc người tải lên..."
              aria-label="Lọc theo tên tệp hoặc người tải lên"
            />
          </div>

          <div className="filter-bar">
            <div id="statusChips">
              {Object.entries({ ALL: { label: 'Tất cả' }, ...statuses }).map(
                ([status, { label }]) => (
                  <button
                    type="button"
                    key={status}
                    data-status={status}
                    aria-pressed={filter === status}
                    className={filter === status ? 'chip chip--active' : 'chip'}
                    onClick={() => setFilter(status)}
                  >
                    {label}
                  </button>
                ),
              )}
            </div>
          </div>

          <div className="table-wrap desktop-table-only">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Tài liệu / Người tải</th>
                  <th>Phân loại</th>
                  <th>Tiến độ OCR</th>
                  <th>Trạng thái</th>
                  <th className="num">Dung lượng</th>
                  <th className="num">Thao tác</th>
                </tr>
              </thead>
              <tbody id="queueTableBody">
                {filtered.map((doc) => (
                  <QueueRow
                    key={doc.id}
                    doc={doc}
                    latestJob={jobsByDoc?.[doc.id]?.[0] || null}
                    retry={retry}
                    onOpenDocument={onOpenDocument}
                    onDeleteDocument={handleDelete}
                    confirmDeleteId={confirmDeleteId}
                    setConfirmDeleteId={setConfirmDeleteId}
                    deletingDocId={deletingDocId}
                    isMockMode={isMockMode}
                  />
                ))}
              </tbody>
            </table>
          </div>

          <div id="queueMobileCards" className="mobile-cards-list">
            {filtered.map((doc) => (
              <QueueCard
                key={doc.id}
                doc={doc}
                latestJob={jobsByDoc?.[doc.id]?.[0] || null}
                retry={retry}
                onOpenDocument={onOpenDocument}
                onDeleteDocument={handleDelete}
                confirmDeleteId={confirmDeleteId}
                setConfirmDeleteId={setConfirmDeleteId}
                deletingDocId={deletingDocId}
                isMockMode={isMockMode}
              />
            ))}
          </div>
          {!filtered.length && <p role="status">Không có tài liệu phù hợp.</p>}
        </section>
      </div>
    </section>
  )
}
