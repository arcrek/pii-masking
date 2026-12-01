import { useRef, useState } from 'react'
import { statuses } from './fixtures'
import cover from './assets/queue-cover.png'

let uploadSequence = 0

function Actions({ doc, retry }) {
  const verified = doc.status === 'dlp_verified'
  const view = verified ? 'dlp' : 'studio'
  return (
    <div className="queue-actions">
      {doc.status === 'page_error' && (
        <button
          type="button"
          className="btn btn--secondary btn--sm"
          data-retry={doc.id}
          onClick={() => retry(doc)}
        >
          Thử lại trang {doc.errorPage}
        </button>
      )}
      <a className="btn btn--secondary btn--sm" data-open={view} href={'#' + view}>
        {verified ? 'Cổng DLP' : 'Mở Studio'}
      </a>
    </div>
  )
}

function Progress({ doc }) {
  return (
    <>
      <span className="mono">
        Trang {doc.processedPages}/{doc.totalPages}
      </span>
      <progress aria-label="Tiến độ OCR" data-state={doc.status} max={doc.totalPages} value={doc.processedPages} />
      {doc.errorReason && <small className="queue-error">{doc.errorReason}</small>}
    </>
  )
}

function Badge({ status }) {
  const { badge, label } = statuses[status]
  return <span className={'badge ' + badge}><i className="status-dot" aria-hidden="true" />{label}</span>
}

function QueueRow({ doc, retry }) {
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
        <Progress doc={doc} />
      </td>
      <td>
        <Badge status={doc.status} />
      </td>
      <td className="num mono">{size}</td>
      <td className="num">
        <Actions doc={doc} retry={retry} />
      </td>
    </tr>
  )
}

function QueueCard({ doc, retry }) {
  return (
    <article className="mobile-file">
      <div className="mobile-file-header">
        <div><strong>{doc.filename}</strong><small>{doc.uploader} · {doc.uploadedAt}</small></div>
        <Badge status={doc.status} />
      </div>
      <Progress doc={doc} />
      <Actions doc={doc} retry={retry} />
    </article>
  )
}

export default function Queue({
  documents,
  setDocuments,
  accepted,
  ttl,
  notify,
  search,
  setSearch,
  filter,
  setFilter,
}) {
  const input = useRef(null)
  const [dragging, setDragging] = useState(false)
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
  function add(file) {
    if (!file) return
    if (!/\.pdf$/i.test(file.name) || file.size > 50 * 1024 * 1024) {
      notify('Hãy chọn một tệp PDF có dung lượng tối đa 50 MB.')
      return
    }
    const document = {
      id: 'upload-' + ++uploadSequence,
      filename: file.name,
      uploader: 'Đỗ Minh Tấn (SE1)',
      uploadedAt: 'Vừa tải lên',
      pageType: 'NATIVE',
      processedPages: 1,
      totalPages: 1,
      fileSizeKb: Math.max(1, Math.round(file.size / 1024)),
      status: 'review_ready',
    }
    setDocuments((docs) => [document, ...docs])
    notify('Đã thêm "' + file.name + '" vào hàng đợi.')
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
              >
                <span aria-hidden="true">↑</span> Tải PDF lên
              </button>
              <small>hoặc kéo thả tệp vào đây · tối đa 50 MB</small>
            </div>
          </div>
          <div className="folio" aria-hidden="true">
            <span className="leaf back"></span>
            <span className="leaf middle"></span>
            <img className="leaf cover" width="690" height="876" alt="" src={cover} />
          </div>
        </header>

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
                  <QueueRow key={doc.id} doc={doc} retry={retry} />
                ))}
              </tbody>
            </table>
          </div>

          <div id="queueMobileCards" className="mobile-cards-list">
            {filtered.map((doc) => (
              <QueueCard key={doc.id} doc={doc} retry={retry} />
            ))}
          </div>
          {!filtered.length && <p role="status">Không có tài liệu phù hợp.</p>}
        </section>
      </div>
    </section>
  )
}
