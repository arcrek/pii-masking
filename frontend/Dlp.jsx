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

  const matchingExport = !isMockMode && isLocked
    ? exportsList.find(
        (item) => item.documentId === activeDocId && item.revisionNo === revision.revisionNo,
      ) || null
    : null
  const matchingVerification =
    !isMockMode &&
    verification &&
    isLocked &&
    verification.documentId === activeDocId &&
    verification.revisionNo === revision.revisionNo &&
    (!matchingExport || !verification.exportId || verification.exportId === matchingExport.exportId)
      ? verification
      : null
  const latestExportJob = !isMockMode
    ? jobs.find((job) => job.jobType === 'EXPORT') || null
    : null
  const exportJobActive = Boolean(
    latestExportJob && (latestExportJob.status === 'QUEUED' || latestExportJob.status === 'RUNNING'),
  )

  const apiEffectiveStatus = matchingExport
    ? matchingExport.verificationStatus
    : matchingVerification
      ? matchingVerification.overallStatus
      : null
  const effectivePass = isMockMode ? pass : apiEffectiveStatus === 'PASS'
  const canDownload = isMockMode
    ? Boolean(isLocked && effectivePass)
    : Boolean(isLocked && matchingExport && matchingExport.verificationStatus === 'PASS' && !exportJobActive && !dlpDownloading)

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
      ? Object.entries(matchingVerification.details)
      : []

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
              ? `Tác vụ xuất PDF thất bại: ${latestExportJob.errorMessage || 'Vui lòng thử tạo lại bản xuất.'}`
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

          {!isMockMode && verificationEntries.length > 0 && (
            <div id="dlpVerificationDetails" className="dlp-details-box">
              <strong>Chi tiết kiểm định máy chủ (không chứa raw PII):</strong>
              <ul>
                {verificationEntries.map(([key, value]) => (
                  <li key={key}>
                    <span className="mono">{key}:</span>{' '}
                    <span>{typeof value === 'object' ? JSON.stringify(value) : String(value)}</span>
                  </li>
                ))}
              </ul>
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
                          : matchingExport
                            ? 'badge badge--success'
                            : 'badge badge--neutral'
                      }
                    >
                      {isMockMode
                        ? isLocked
                          ? 'Đạt'
                          : 'Chờ khóa'
                        : !isLocked
                          ? 'Chờ khóa'
                          : matchingExport
                            ? 'Đã xuất'
                            : exportJobActive
                              ? 'Đang chạy'
                              : 'Chờ xuất'}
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
                          : matchingExport
                            ? 'badge badge--success'
                            : 'badge badge--neutral'
                      }
                    >
                      {isMockMode
                        ? isLocked
                          ? 'Đạt'
                          : 'Chờ khóa'
                        : !isLocked
                          ? 'Chờ khóa'
                          : matchingExport
                            ? 'Đã xuất'
                            : exportJobActive
                              ? 'Đang chạy'
                              : 'Chờ xuất'}
                    </span>
                  </td>
                </tr>
                <tr>
                  <td>3. Quét đối kháng Re-OCR 300 DPI sau xuất</td>
                  <td className="mono">CS2 / ML1 · DLP Verifier</td>
                  <td id="dlpRow3Badge" className="num">
                    <span
                      className={
                        !isLocked
                          ? 'badge badge--neutral'
                          : effectivePass
                            ? 'badge badge--success'
                            : !isMockMode && !apiEffectiveStatus
                              ? 'badge badge--neutral'
                              : 'badge badge--danger'
                      }
                    >
                      {!isLocked
                        ? 'Chờ khóa'
                        : effectivePass
                          ? 'Đạt'
                          : !isMockMode && !apiEffectiveStatus
                            ? 'Chờ kiểm định'
                            : apiEffectiveStatus === 'INCONCLUSIVE'
                              ? 'Chưa rõ'
                              : 'Chặn'}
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
