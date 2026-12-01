import { useEffect, useRef, useState } from 'react'
import { attachPaperMotion, readPreference } from './landing-motion'
import seal from './assets/seal.png'
import './landing-motion.css'

export default function Landing() {
  const landing = useRef(null)
  const [original, setOriginal] = useState(false)
  const [motion, setMotion] = useState(readPreference)
  useEffect(() => attachPaperMotion(landing.current, motion), [motion])
  useEffect(() => {
    const refresh = () => setMotion(readPreference())
    window.addEventListener('pageshow', refresh)
    return () => window.removeEventListener('pageshow', refresh)
  }, [])
  function toggleMotion() {
    setMotion(!motion)
    try {
      localStorage.setItem('pii-login-text-motion', motion ? 'off' : 'on')
    } catch {
      /* Storage may be unavailable in a private session. */
    }
  }
  return (
    <div ref={landing} id="lp" data-motion={motion ? 'on' : 'off'}>
      <div className="lp-daylight" aria-hidden="true"></div>
      <div className="lp-watermark" aria-hidden="true">
        <i></i>
      </div>
      <header className="lp-nav lp-width">
        <a href="#lp" className="lp-brand" aria-label="PII Shield, trang giới thiệu">
          <span className="brand-mark" aria-hidden="true">
            <i></i>
            <i></i>
            <i></i>
          </span>
          PII Shield
        </a>
        <nav aria-label="Trang giới thiệu">
          <a href="#quy-trinh">Quy trình</a>
          <a href="/login/">Đăng nhập</a>
          <a className="lp-nav-open" href="#queue">
            Mở ứng dụng <span aria-hidden="true">↗</span>
          </a>
        </nav>
      </header>
      <main>
        <section className="lp-hero lp-width" aria-labelledby="lp-title">
          <div className="lp-intro">
            <p className="lp-kicker">
              <i aria-hidden="true"></i> Studio kiểm duyệt PDF
            </p>
            <h1 id="lp-title">
              Chia sẻ tài liệu.
              <br />
              <em>
                Giữ riêng
                <br /> <span>danh tính.</span>
              </em>
            </h1>
            <p className="lp-lead">
              Tên, email, số giấy tờ — chọn thông tin cần ẩn ngay trên trang PDF. Giữ lại phần người
              đọc cần thấy.
            </p>
            <a className="lp-button" href="#studio">
              Trải nghiệm Studio <span aria-hidden="true">↗</span>
            </a>
          </div>
          <div className={original ? 'lp-demo original' : 'lp-demo'} id="lp-demo">
            <div className="lp-folder" aria-hidden="true"></div>
            <article className="lp-paper" aria-label="Hợp đồng minh họa">
              <div className="lp-filetop">
                <span>HỒ SƠ DỊCH VỤ</span>
                <span>01 / 01</span>
              </div>
              <img className="lp-seal" src={seal} alt="" />
              <h2>
                Thỏa thuận
                <br />
                dịch vụ
              </h2>
              <div className="lp-inklines" aria-hidden="true">
                <i></i>
                <i></i>
              </div>
              <dl>
                <div>
                  <dt>Bên A</dt>
                  <dd>{original ? 'An Nguyễn' : 'Người 01'}</dd>
                </div>
                <div>
                  <dt>Email</dt>
                  <dd>{original ? 'an@example.com' : 'Email 04'}</dd>
                </div>
              </dl>
              <div className="lp-paperfoot">
                <span>Hợp đồng mẫu</span>
                <span>PII Shield</span>
              </div>
            </article>
            <div className="lp-switch" role="group" aria-label="So sánh hai bản mẫu">
              <button
                type="button"
                data-sample="source"
                onClick={() => setOriginal(true)}
                aria-pressed={original}
              >
                Bản gốc
              </button>
              <button
                type="button"
                data-sample="masked"
                onClick={() => setOriginal(false)}
                aria-pressed={!original}
              >
                Đã ẩn
              </button>
            </div>
            <span className="lp-sr" id="lp-live" aria-live="polite">
              {original ? 'Đang hiển thị giá trị mẫu.' : 'Tên và email đã được thay bằng nhãn.'}
            </span>
          </div>
        </section>
        <section className="lp-workflow lp-width" id="quy-trinh" aria-labelledby="lp-work-title">
          <div className="lp-sectionhead">
            <p className="lp-kicker">
              <i aria-hidden="true"></i> Quy trình
            </p>
            <h2 id="lp-work-title">Một hồ sơ qua ba bước.</h2>
          </div>
          <div className="lp-steps">
            <a href="#queue">
              <span className="lp-fig lp-fig-stack" aria-hidden="true">
                <i></i>
                <i></i>
                <i></i>
              </span>
              <div>
                <h3>Tiếp nhận PDF</h3>
                <p>
                  Thêm tệp vào hàng đợi, lọc theo trạng thái và theo dõi tiến độ xử lý từng hồ sơ.
                </p>
              </div>
              <span className="lp-arrow" aria-hidden="true">
                ↗
              </span>
            </a>
            <a href="#studio">
              <span className="lp-fig lp-fig-mask" aria-hidden="true">
                <i></i>
                <i></i>
              </span>
              <div>
                <h3>Duyệt ngay trên trang</h3>
                <p>
                  Chọn trường hoặc khoanh vùng bằng tay. Dùng nhãn thay thế, phủ vân giấy hoặc bỏ
                  che từng vùng.
                </p>
              </div>
              <span className="lp-arrow" aria-hidden="true">
                ↗
              </span>
            </a>
            <a href="#dlp">
              <span className="lp-fig lp-fig-check" aria-hidden="true">
                ✓
              </span>
              <div>
                <h3>Kiểm tra bản xuất</h3>
                <p>
                  Thử tình huống đạt hoặc bị chặn tại cổng DLP. Xem bản ghi và tải biên bản JSON khi
                  kiểm tra đạt.
                </p>
              </div>
              <span className="lp-arrow" aria-hidden="true">
                ↗
              </span>
            </a>
          </div>
        </section>
        <section className="lp-last lp-width">
          <div>
            <h2>Đến lượt bạn thử.</h2>
            <p>Mở hợp đồng mẫu và thử ẩn trường đầu tiên.</p>
          </div>
          <a className="lp-button" href="#studio">
            Mở hợp đồng mẫu <span aria-hidden="true">↗</span>
          </a>
        </section>
      </main>
      <footer className="lp-foot lp-width">
        <strong>PII Shield</strong>
        <span>Bản trải nghiệm · Dữ liệu minh họa</span>
        <button
          type="button"
          id="lp-motion"
          aria-label="Chuyển động"
          onClick={toggleMotion}
          aria-pressed={motion}
        >
          Chuyển động · {motion ? 'Bật' : 'Tắt'}
        </button>
      </footer>
    </div>
  )
}
