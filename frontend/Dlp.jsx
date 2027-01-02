import {
  deriveDlpSummaryRowStatuses,
  extractVerificationChecks,
  formatPageWarning,
  resolveEffectiveDlpStatus,
} from './dlpHelpers'

function renderApiRowBadge({ isLocked, exportJobActive, status }) {
  if (!isLocked) {
    return { className: 'badge badge--neutral', label: 'Chờ khóa' }
  }
  if (exportJobActive) {
    return { className: 'badge badge--neutral', label: 'Đang chạy' }
  }
  if (!status) {
    return { className: 'badge badge--neutral', label: 'Chờ kiểm định' }
  }
  if (status === 'PASS') {
    return { className: 'badge badge--success', label: 'Đạt' }
  }
  if (status === 'INCONCLUSIVE') {
    return { className: 'badge badge--danger', label: 'Chưa rõ' }
  }
  return { className: 'badge badge--danger', label: 'Chặn' }
}

function renderCheckBadge(status) {
  if (status === 'PASS') return { className: 'badge badge--success', label: 'Đạt (PASS)' }
  if (status === 'FAIL') return { className: 'badge badge--danger', label: 'Chặn (FAIL)' }
  return { className: 'badge badge--danger', label: 'Chưa rõ (INCONCLUSIVE)' }
}

export default function Dlp({
  revision,
  activeDocId,
  isMockMode,
  pass,
  setPass,
  notify,
  exportsList = [],
  verification = null,
  jobs = [],
  dlpLoading = false,
  dlpExporting = false,
  dlpDownloading = false,
  dlpError = null,
  onTriggerExport,
  onDownloadExport,
  onRefreshDlp,
}) {
  const isCurrentDoc = Boolean(revision && revision.docId === activeDocId)
  const isSuperseded = Boolean(isCurrentDoc && revision.status === 'SUPERSEDED')
  const isLocked = Boolean(isCurrentDoc && revision.status === 'LOCKED')

  const matchingVerification =
    !isMockMode &&
    verification &&
    isLocked &&
    verification.documentId === activeDocId &&
    verification.revisionNo !== null &&
    verification.revisionNo === revision.revisionNo
      ? verification
      : null

  const matchingExport =
    !isMockMode && isLocked
      ? matchingVerification
        ? matchingVerification.exportId
          ? exportsList.find(
              (item) =>
                item.documentId === activeDocId &&
                item.revisionNo !== null &&
                item.revisionNo === revision.revisionNo &&
                item.exportId === matchingVerification.exportId,
            ) || null
          : null
        : exportsList.find(
            (item) =>
              item.documentId === activeDocId &&
              item.revisionNo !== null &&
              item.revisionNo === revision.revisionNo,
          ) || null
      : null

  const latestExportJob = !isMockMode
    ? jobs.find((job) => job.jobType === 'EXPORT') || null
    : null
  const exportJobActive = Boolean(
    latestExportJob && (latestExportJob.status === 'QUEUED' || latestExportJob.status === 'RUNNING'),
  )

  const apiEffectiveStatus = !isMockMode
    ? resolveEffectiveDlpStatus(matchingExport, matchingVerification)
    : null
  const verificationChecks = !isMockMode ? extractVerificationChecks(matchingVerification) : null
  const apiRowStatuses = !isMockMode
    ? deriveDlpSummaryRowStatuses({
        matchingExport,
        matchingVerification,
        effectiveStatus: apiEffectiveStatus,
        checks: verificationChecks,
      })
    : { row1: null, row2: null, row3: null }

  const effectivePass = isMockMode ? pass : apiEffectiveStatus === 'PASS'
  const canDownload = isMockMode
    ? Boolean(isLocked && effectivePass)
    : Boolean(
        isLocked &&
          matchingVerification &&
          matchingExport &&
          apiEffectiveStatus === 'PASS' &&
          matchingExport.verificationStatus === 'PASS' &&
          matchingVerification.overallStatus === 'PASS' &&
          Boolean(matchingVerification.exportId) &&
          matchingVerification.exportId === matchingExport.exportId &&
          !exportJobActive &&
          !dlpLoading &&
          !dlpDownloading,
      )

  function download() {
    if (!canDownload) return
    if (!isMockMode) {
      onDownloadExport?.(matchingExport)
      return
    }
    const acceptedEntities = revision.entities
      .filter((e) => e.status === 'accepted')
      .map(({ id, pageNumber, canonicalGroup, visualRects, score, source, status }) => ({
        id,
        pageNumber,
        canonicalGroup,
        visualRects,
        score,
        isCalibratedProbability: false,
        source,
        status,
      }))
    const payload = {
      contract: 'CORE-02 (72 DPI)',
      revision: revision.id,
      revisionNo: revision.revisionNo,
      docId: revision.docId,
      acceptedEntities,
      exportedAt: new Date().toISOString(),
    }
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' }),
    )
    const link = document.createElement('a')
    link.href = url
    link.download = 'pii_shield_redaction_manifest.json'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    notify('Đã tải xuống biên bản xác thực DLP.')
  }

  const verificationEntries =
    !isMockMode && matchingVerification?.details
      ? Object.entries(matchingVerification.details).filter(
          ([key, value]) => key !== 'checks' && (value === null || typeof value !== 'object'),
        )
      : []
  const row1Badge = !isMockMode
    ? renderApiRowBadge({ isLocked, exportJobActive, status: apiRowStatuses.row1 })
    : null
  const row2Badge = !isMockMode
    ? renderApiRowBadge({ isLocked, exportJobActive, status: apiRowStatuses.row2 })
    : null
  const row3Badge = !isMockMode
    ? renderApiRowBadge({ isLocked, exportJobActive, status: apiRowStatuses.row3 })
    : null
  const rawDetails = matchingVerification?.details || {}

  const apiBannerClass = !isLocked
    ? 'verdict'
    : apiEffectiveStatus === 'PASS'
      ? 'verdict pass'
      : apiEffectiveStatus === 'FAIL' || apiEffectiveStatus === 'INCONCLUSIVE'
        ? 'verdict fail'
        : 'verdict'

  const apiBannerText = !isLocked
    ? 'Chưa có kết quả kiểm định DLP hiệu lực cho hồ sơ hiện tại — hãy khóa duyệt tại Studio để xuất.'
    : exportJobActive
      ? `Đang chạy tác vụ xuất & kiểm định DLP (${latestExportJob.status})...`
      : apiEffectiveStatus === 'PASS'
        ? 'Kiểm định DLP từ máy chủ đạt chuẩn (PASS) cho bản khóa hiện tại. Bạn có thể tải PDF đã che (không khẳng định tuyệt đối 0 PII).'
        : apiEffectiveStatus === 'FAIL'
          ? 'Chặn tải xuống: Kiểm định DLP phát hiện dấu hiệu rò rỉ hoặc lỗi toàn vẹn (FAIL).'
          : apiEffectiveStatus === 'INCONCLUSIVE'
            ? 'Chặn tải xuống: Kết quả kiểm định chưa đủ căn cứ kết luận (INCONCLUSIVE — fail-closed).'
            : latestExportJob?.status === 'FAILED'
              ? `Tác vụ xuất PDF thất bại: ${formatPageWarning(latestExportJob.errorMessage) || 'Vui lòng thử tạo lại bản xuất.'}`
              : 'Bản ghi đã khóa — bấm "Tạo bản xuất PDF" để chạy redaction và kiểm định DLP.'

  return (
    <section id="view-dlp" className="view-section">
      <div className="page-container">
        <div className="page-header">
          <div>
            <h1 className="page-title">Cổng kiểm định an toàn DLP &amp; Xuất tệp</h1>
            <p className="page-desc">
              Đối soát độc lập luồng vector PDF, siêu dữ liệu ẩn và quét lại Re-OCR 300 DPI trước
              khi mở khóa tải xuống.
            </p>
          </div>

          <div className="dlp-header-actions">
            {!isMockMode && isLocked && (
              <button
                type="button"
                id="triggerExportBtn"
                disabled={dlpExporting || exportJobActive || dlpLoading}
                onClick={() => onTriggerExport?.()}
                className="btn btn--secondary"
              >
                {dlpExporting || exportJobActive ? 'Đang xuất PDF...' : 'Tạo bản xuất PDF'}
              </button>
            )}
            {!isMockMode && activeDocId && (
              <button
                type="button"
                id="refreshDlpBtn"
                disabled={dlpLoading}
                onClick={() => onRefreshDlp?.()}
                className="btn btn--ghost"
              >
                {dlpLoading ? 'Đang đồng bộ...' : 'Làm mới'}
              </button>
            )}
            <button
              type="button"
              id={isMockMode ? 'downloadManifestBtn' : 'downloadExportBtn'}
              disabled={!canDownload}
              onClick={download}
              className="btn btn--primary"
            >
              {isMockMode
                ? 'Tải biên bản đã che (.json)'
                : dlpDownloading
                  ? 'Đang tải PDF...'
                  : 'Tải PDF đã che'}
            </button>
          </div>
        </div>

        {!isMockMode && dlpError && (
          <div id="dlpErrorBanner" className="page-warning-strip page-warning-strip--danger" role="alert">
            <span>{dlpError}</span>
          </div>
        )}

        {!isCurrentDoc && (
          <div id="dlpNoRevisionBanner" className="verdict fail" role="status">
            Chưa có bản ghi được khóa cho hồ sơ hiện tại. Vui lòng hoàn tất duyệt hết vùng chờ và
            mở xem đủ các trang ở Studio trước khi xuất.
          </div>
        )}

        {isSuperseded && (
          <div id="dlpSupersededBanner" className="verdict fail" role="alert">
            Bản khóa cũ ({revision.id}) đã hết hiệu lực (SUPERSEDED) vì tài liệu có chỉnh sửa mới ở
            Studio. Hãy quay lại Studio để kiểm tra và khóa lại phiên bản mới.
          </div>
        )}

        <section className="panel verification-panel">
          <div className="verification-header">
            <div>
              <strong className="revision-title">
                Bản ghi niêm phong:{' '}
                <span id="dlpRevisionLabel" className="mono">
                  {isCurrentDoc ? revision.id : 'Chưa khóa'}
                </span>
              </strong>
              <p className="revision-description">
                {isMockMode
                  ? 'Mô phỏng kết quả kiểm định độc lập của nhóm CS2:'
                  : 'Kết quả kiểm định độc lập từ máy chủ DLP:'}
              </p>
            </div>
            {isMockMode && (
              <div className="verification-scenarios">
                <button
                  type="button"
                  id="dlpPassBtn"
                  onClick={() => setPass(true)}
                  aria-pressed={pass}
                  className={pass ? 'chip chip--active' : 'chip'}
                >
                  TH1: Đạt chuẩn DLP
                </button>
                <button
                  type="button"
                  id="dlpFailBtn"
                  onClick={() => setPass(false)}
                  aria-pressed={!pass}
                  className={!pass ? 'chip chip--active' : 'chip'}
                >
                  TH2: Phát hiện rò rỉ
                </button>
              </div>
            )}
          </div>

          <div
            id="dlpVerdictBanner"
            className={
              isMockMode
                ? !isLocked
                  ? 'verdict'
                  : effectivePass
                    ? 'verdict pass'
                    : 'verdict fail'
                : apiBannerClass
            }
          >
            {isMockMode
              ? !isLocked
                ? 'Chưa có kết quả kiểm định DLP hiệu lực cho hồ sơ hiện tại — hãy khóa duyệt tại Studio để chạy đối soát.'
                : effectivePass
                  ? 'Đã kiểm tra an toàn: 0 ký tự rò rỉ trên cả Vector Stream, XMP Metadata và Re-OCR 300 DPI.'
                  : 'Chặn xuất tệp: Phát hiện rò rỉ SĐT tại Trang 1 khi quét Re-OCR 300 DPI.'
              : apiBannerText}
          </div>

          {!isMockMode && matchingExport && (
            <div id="dlpExportMeta" className="dlp-export-meta mono">
              <span>Export ID: {matchingExport.exportId}</span>
              <span>Revision: #{matchingExport.revisionNo}</span>
              {matchingExport.sha256Checksum && (
                <span>SHA-256: {matchingExport.sha256Checksum.slice(0, 16)}…</span>
              )}
            </div>
          )}

          {!isMockMode && (Boolean(verificationChecks) || verificationEntries.length > 0) && (
            <div id="dlpVerificationDetails" className="dlp-details-box">
              <strong>Chi tiết kiểm định máy chủ (không chứa raw PII):</strong>
              {verificationChecks ? (
                <>
                  {(rawDetails.verifier_version || rawDetails.total_leak_count !== undefined) && (
                    <div className="dlp-checks-meta mono">
                      {rawDetails.verifier_version && (
                        <span>Verifier: {String(rawDetails.verifier_version)}</span>
                      )}
                      {rawDetails.total_leak_count !== undefined && (
                        <span>Tổng rò rỉ: {String(rawDetails.total_leak_count)}</span>
                      )}
                    </div>
                  )}
                  <table id="dlpVerificationChecks" className="data-table dlp-checks-table">
                    <thead>
                      <tr>
                        <th>Mã chốt</th>
                        <th>Hạng mục</th>
                        <th className="num">Trạng thái</th>
                        <th className="num">Số rò rỉ</th>
                        <th>Ghi chú</th>
                      </tr>
                    </thead>
                    <tbody>
                      {verificationChecks.map((check) => {
                        const badge = renderCheckBadge(check.status)
                        return (
                          <tr key={check.code} data-check-code={check.code}>
                            <td className="mono">{check.code}</td>
                            <td>{check.label}</td>
                            <td className="num">
                              <span className={badge.className}>{badge.label}</span>
                            </td>
                            <td className="num mono">{check.leakCount}</td>
                            <td>
                              {check.findings.length > 0 ? (
                                <ul className="dlp-findings-list">
                                  {check.findings.map((finding, idx) => (
                                    <li key={idx}>
                                      {finding.pageNumber ? `Trang ${finding.pageNumber}` : 'Tài liệu'}
                                      {finding.category ? ` · ${finding.category}` : ''}
                                      {finding.detail ? `: ${finding.detail}` : ''}
                                    </li>
                                  ))}
                                </ul>
                              ) : (
                                <span className="mono">
                                  {check.findingsCount > 0
                                    ? `${check.findingsCount} phát hiện`
                                    : 'Không phát hiện rò rỉ'}
                                </span>
                              )}
                            </td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </>
              ) : (
                <ul>
                  {verificationEntries.map(([key, value]) => (
                    <li key={key}>
                      <span className="mono">{key}:</span> <span>{String(value)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}

          <div className="table-wrap">
            <table className="data-table">
              <thead>
                <tr>
                  <th>Hạng mục kiểm định</th>
                  <th>Đơn vị thực thi</th>
                  <th className="num">Kết quả</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>1. Cắt bỏ luồng ký tự Vector PDF</td>
                  <td className="mono">SE4 · PyMuPDF Redactor</td>
                  <td className="num">
                    <span
                      className={
                        isMockMode
                          ? isLocked
                            ? 'badge badge--success'
                            : 'badge badge--neutral'
                          : row1Badge.className
                      }
                    >
                      {isMockMode
                        ? isLocked
                          ? 'Đạt'
                          : 'Chờ khóa'
                        : row1Badge.label}
                    </span>
                  </td>
                </tr>
                <tr>
                  <td>2. Dọn sạch Metadata, XMP &amp; Annotations</td>
                  <td className="mono">SE4 · Sanitizer</td>
                  <td className="num">
                    <span
                      className={
                        isMockMode
                          ? isLocked
                            ? 'badge badge--success'
                            : 'badge badge--neutral'
                          : row2Badge.className
                      }
                    >
                      {isMockMode
                        ? isLocked
                          ? 'Đạt'
                          : 'Chờ khóa'
                        : row2Badge.label}
                    </span>
                  </td>
                </tr>
                <tr>
                  <td>3. Quét đối kháng Re-OCR 300 DPI sau xuất</td>
                  <td className="mono">CS2 / ML1 · DLP Verifier</td>
                  <td id="dlpRow3Badge" className="num">
                    <span
                      className={
                        isMockMode
                          ? !isLocked
                            ? 'badge badge--neutral'
                            : effectivePass
                              ? 'badge badge--success'
                              : 'badge badge--danger'
                          : row3Badge.className
                      }
                    >
                      {isMockMode
                        ? !isLocked
                          ? 'Chờ khóa'
                          : effectivePass
                            ? 'Đạt'
                            : 'Chặn'
                        : row3Badge.label}
                    </span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>
      </div>
    </section>
  )
}
