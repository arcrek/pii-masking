export default function Dlp({ revision, pass, setPass, notify }) {
  function download() {
    if (!pass) return
    const acceptedEntities = revision.entities
      .filter((e) => e.status === 'accepted')
      .map(({ id, label, box, conf, source, status }) => ({ id, label, box, conf, source, status }))
    const payload = {
      contract: 'CORE-02 (72 DPI)',
      revision: revision.id,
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
            disabled={!pass}
            onClick={download}
            className="btn btn--primary"
          >
            Tải biên bản đã che (.json)
          </button>
        </div>

        <section className="panel verification-panel">
          <div className="verification-header">
            <div>
              <strong className="revision-title">
                Bản ghi niêm phong:{' '}
                <span id="dlpRevisionLabel" className="mono">
                  {revision.id}
                </span>
              </strong>
              <p className="revision-description">
                Mô phỏng kết quả kiểm định độc lập của nhóm CS2:
              </p>
            </div>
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
          </div>

          <div id="dlpVerdictBanner" className={pass ? 'verdict pass' : 'verdict fail'}>
            {pass
              ? 'Đã kiểm tra an toàn: 0 ký tự rò rỉ trên cả Vector Stream, XMP Metadata và Re-OCR 300 DPI.'
              : 'Chặn xuất tệp: Phát hiện rò rỉ SĐT tại Trang 1 khi quét Re-OCR 300 DPI.'}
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
                    <span className="badge badge--success">Đạt</span>
                  </td>
                </tr>
                <tr>
                  <td>2. Dọn sạch Metadata, XMP &amp; Annotations</td>
                  <td className="mono">SE4 · Sanitizer</td>
                  <td className="num">
                    <span className="badge badge--success">Đạt</span>
                  </td>
                </tr>
                <tr>
                  <td>3. Quét đối kháng Re-OCR 300 DPI sau xuất</td>
                  <td className="mono">CS2 · DLP Verifier</td>
                  <td id="dlpRow3Badge" className="num">
                    <span className={pass ? 'badge badge--success' : 'badge badge--danger'}>
                      {pass ? 'Đạt' : 'Chặn'}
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
