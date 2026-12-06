export default function Dlp({ revision, activeDocId, isMockMode, pass, setPass, notify }) {
  const isCurrentDoc = Boolean(revision && revision.docId === activeDocId)
  const isSuperseded = Boolean(isCurrentDoc && revision.status === 'SUPERSEDED')
  const isLocked = Boolean(isCurrentDoc && revision.status === 'LOCKED')
  const effectivePass = isMockMode ? pass : revision?.verificationStatus === 'PASS'
  const canDownload = Boolean(isLocked && effectivePass)

  function download() {
    if (!canDownload) return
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

          <button
            type="button"
            id="downloadManifestBtn"
            disabled={!canDownload}
            onClick={download}
            className="btn btn--primary"
          >
            Tải biên bản đã che (.json)
          </button>
        </div>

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
            className={!isLocked ? 'verdict' : effectivePass ? 'verdict pass' : 'verdict fail'}
          >
            {!isLocked
              ? 'Chưa có kết quả kiểm định DLP hiệu lực cho hồ sơ hiện tại — hãy khóa duyệt tại Studio để chạy đối soát.'
              : effectivePass
                ? 'Đã kiểm tra an toàn: 0 ký tự rò rỉ trên cả Vector Stream, XMP Metadata và Re-OCR 300 DPI.'
                : isMockMode
                  ? 'Chặn xuất tệp: Phát hiện rò rỉ SĐT tại Trang 1 khi quét Re-OCR 300 DPI.'
                  : 'Chặn xuất tệp: Phiên bản chưa vượt qua kiểm định an toàn DLP từ máy chủ.'}
          </div>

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
                    <span className={isLocked ? 'badge badge--success' : 'badge badge--neutral'}>
                      {isLocked ? 'Đạt' : 'Chờ khóa'}
                    </span>
                  </td>
                </tr>
                <tr>
                  <td>2. Dọn sạch Metadata, XMP &amp; Annotations</td>
                  <td className="mono">SE4 · Sanitizer</td>
                  <td className="num">
                    <span className={isLocked ? 'badge badge--success' : 'badge badge--neutral'}>
                      {isLocked ? 'Đạt' : 'Chờ khóa'}
                    </span>
                  </td>
                </tr>
                <tr>
                  <td>3. Quét đối kháng Re-OCR 300 DPI sau xuất</td>
                  <td className="mono">CS2 · DLP Verifier</td>
                  <td id="dlpRow3Badge" className="num">
                    <span
                      className={
                        !isLocked
                          ? 'badge badge--neutral'
                          : effectivePass
                            ? 'badge badge--success'
                            : 'badge badge--danger'
                      }
                    >
                      {!isLocked ? 'Chờ khóa' : effectivePass ? 'Đạt' : 'Chặn'}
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
