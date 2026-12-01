import { useState } from 'react'

export default function Policy({ ttl, setTtl, switches, setSwitches, notify }) {
  const [draft, setDraft] = useState(String(ttl))
  function save() {
    const minutes = draft.trim() === '' ? 30 : Math.max(5, Math.min(240, Number(draft)))
    setTtl(minutes)
    setDraft(String(minutes))
    notify('Đã cập nhật thời hạn Zero-Retention thành ' + minutes + ' phút.')
  }
  function toggle(index) {
    setSwitches((items) => items.map((value, i) => (i === index ? !value : value)))
  }
  return (
    <section id="view-policy" className="view-section">
      <div className="page-container">
        <div className="page-header">
          <div>
            <h1 className="page-title">Chính sách PII &amp; Nhật ký Kiểm toán</h1>
            <p className="page-desc">
              Thiết lập quy tắc tự động duyệt, vòng đời Zero-Retention và theo dõi lịch sử thao tác
              phiên.
            </p>
          </div>
        </div>

        <section className="panel policy-panel">
          <div className="settings-section policy-settings">
            <div>
              <h2 className="policy-heading">Cấu hình bảo mật phiên</h2>
              <p className="policy-description">
                Áp dụng tức thì cho bảng Dashboard và cổng xuất DLP.
              </p>
            </div>

            <div className="policy-options">
              <div>
                <label htmlFor="ttlInput" className="retention-label">
                  Thời hạn tự hủy tệp tạm (phút)
                </label>
                <div className="retention-actions">
                  <input
                    id="ttlInput"
                    type="number"
                    min="5"
                    max="240"
                    value={draft}
                    onChange={(e) => setDraft(e.target.value)}
                    className="input mono retention-input"
                  />
                  <button
                    type="button"
                    id="savePolicyBtn"
                    onClick={save}
                    className="btn btn--primary"
                  >
                    Lưu chính sách
                  </button>
                </div>
              </div>

              <button
                type="button"
                role="switch"
                aria-checked={switches[0]}
                onClick={() => toggle(0)}
                className="switch-row"
                data-switch=""
              >
                <span>
                  <strong className="switch-title">
                    Tự động đánh dấu che CCCD 12 chữ số khớp Regex
                  </strong>
                  <span className="switch-description">
                    Giảm thao tác lặp lại cho hồ sơ căn cước rõ định dạng.
                  </span>
                </span>
                <span className="switch-track" aria-hidden="true">
                  <span className="switch-thumb"></span>
                </span>
              </button>

              <button
                type="button"
                role="switch"
                aria-checked={switches[1]}
                onClick={() => toggle(1)}
                className="switch-row"
                data-switch=""
              >
                <span>
                  <strong className="switch-title">
                    Khóa cứng nút xuất tệp nếu Re-OCR phát hiện rò rỉ
                  </strong>
                  <span className="switch-description">
                    Đảm bảo nguyên tắc hậu kiểm độc lập của nhóm CS2.
                  </span>
                </span>
                <span className="switch-track" aria-hidden="true">
                  <span className="switch-thumb"></span>
                </span>
              </button>
            </div>
          </div>
        </section>
      </div>
    </section>
  )
}
