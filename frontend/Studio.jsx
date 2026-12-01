import { useEffect, useRef, useState } from 'react'
import ContractPage, { stampName, statusNames } from './ContractPage'

let manualSequence = 0

export default function Studio({
  entities,
  setEntities,
  selected,
  setSelected,
  stamp,
  setStamp,
  lock,
  notify,
}) {
  const [drawing, setDrawing] = useState(false)
  const [cursor, setCursor] = useState(null)
  const rows = useRef({})
  const hideButton = useRef(null)
  const keepButton = useRef(null)
  const index = entities.findIndex((item) => item.id === selected)
  const entity = entities[index]
  const manual = entity.id.startsWith('manual-')
  const hidden = entity.status === 'accepted'
  useEffect(() => {
    function escape(e) {
      if (e.key === 'Escape') setDrawing(false)
    }
    window.addEventListener('keydown', escape)
    return () => window.removeEventListener('keydown', escape)
  }, [])
  function selectField(id) {
    setSelected(id)
    rows.current[id]?.focus({ preventScroll: true })
  }
  function decide(status) {
    setEntities((items) => items.map((item) => (item.id === selected ? { ...item, status } : item)))
    const next = status === 'accepted' ? keepButton : hideButton
    requestAnimationFrame(() => next.current?.focus({ preventScroll: true }))
  }
  function keep() {
    if (manual) {
      const remaining = entities.filter((item) => item.id !== selected)
      setEntities(remaining)
      selectField(remaining[Math.min(index, remaining.length - 1)].id)
      notify('Đã xóa vùng khoanh tay.')
    } else {
      decide('rejected')
      if (hidden) notify('Đã bỏ che ' + entity.label.toLowerCase() + '.')
    }
  }
  function finish(box) {
    setDrawing(false)
    if (!box) return
    const id = 'manual-' + ++manualSequence
    setEntities((items) => [
      ...items,
      {
        id,
        label: 'Vùng thủ công',
        text: box.join(', ') + ' pt',
        box,
        conf: 100,
        source: 'MANUAL',
        status: 'accepted',
      },
    ])
    setSelected(id)
    notify('Đã ẩn vùng vừa khoanh.')
  }
  function acceptAll() {
    setEntities((items) => items.map((item) => ({ ...item, status: 'accepted' })))
    notify('Đã đánh dấu che toàn bộ thực thể trang 1.')
  }
  return (
    <section id="view-studio" className="view-section">
      <div className="studio-layout">
        <div className="studio-stage">
          <div className="studio-toolbar">
            <div className="toolbar-controls">
              <span className="mono toolbar-document">sample_contract.pdf · Trang 1 / 1</span>
              <label className="stamp-picker">
                Kiểu ẩn{' '}
                <select id="stampStyle" value={stamp} onChange={(e) => setStamp(e.target.value)}>
                  <option value="label">Nhãn thay thế</option>
                  <option value="weave">Vân giấy</option>
                </select>
              </label>
              <button
                aria-pressed={drawing}
                type="button"
                id="drawModeBtn"
                onClick={() => setDrawing(!drawing)}
                className="btn btn--secondary btn--sm"
              >
                {drawing ? 'Hủy khoanh vùng' : 'Khoanh vùng'}
              </button>
              <button
                type="button"
                id="acceptAllBtn"
                onClick={acceptAll}
                className="btn btn--secondary btn--sm"
              >
                Ẩn tất cả vùng
              </button>
            </div>

            <button
              type="button"
              id="lockRevisionBtn"
              onClick={lock}
              className="btn btn--primary btn--sm"
            >
              Khóa duyệt &amp; Chuyển sang DLP
            </button>
          </div>

          <div className="core02-hud">
            <span id="hudCursor" className="mono cursor-position">
              {cursor
                ? 'Vị trí trên trang · X ' + cursor[0] + ' / Y ' + cursor[1] + ' pt'
                : 'Chọn một vùng trên trang để xem và duyệt.'}
            </span>
            <span className="badge badge--neutral mono">Trang mẫu · 72 DPI</span>
          </div>

          <div className="studio-canvas-scroll">
            <div id="pdfSheet" className="pdf-sheet">
              <ContractPage
                key={drawing ? 'draw' : 'review'}
                {...{ entities, selected, stamp, drawing, finish, setCursor }}
                select={selectField}
              />
            </div>
          </div>
        </div>

        <aside className="studio-inspector" aria-label="Bảng quyết định PII">
          <div className="inspector-summary">
            <strong className="inspector-heading">Kiểm duyệt theo trường</strong>
            <div className="inspector-counters">
              <div className="counter-cell">
                <div id="cntPending" className="num count-pending">
                  {entities.filter((item) => item.status === 'pending').length}
                </div>
                <div className="counter-label">Chờ duyệt</div>
              </div>
              <div className="counter-cell">
                <div id="cntAccepted" className="num count-accepted">
                  {entities.filter((item) => item.status === 'accepted').length}
                </div>
                <div className="counter-label">Đã ẩn</div>
              </div>
              <div className="counter-cell">
                <div id="cntRejected" className="num count-rejected">
                  {entities.filter((item) => item.status === 'rejected').length}
                </div>
                <div className="counter-label">Giữ nguyên</div>
              </div>
            </div>
          </div>

          <section className="field-detail" aria-label="Chi tiết trường đang chọn">
            <h2 id="detailName">{entity.label}</h2>
            <p id="detailSource">
              {entity.conf}% · {entity.source} · {statusNames[entity.status]}
            </p>
            <div id="detailValue" className={hidden ? 'protected' : ''}>
              {hidden ? stampName(index) : entity.text}
            </div>
            <div className="field-actions">
              <button
                type="button"
                className="btn btn--primary"
                id="hideField"
                ref={hideButton}
                disabled={hidden}
                onClick={() => decide('accepted')}
              >
                Ẩn giá trị
              </button>
              <button
                type="button"
                className={hidden || manual ? 'btn btn--primary' : 'btn btn--secondary'}
                id="keepField"
                ref={keepButton}
                disabled={!manual && entity.status === 'rejected'}
                onClick={keep}
              >
                {manual ? 'Xóa vùng che' : hidden ? 'Bỏ che' : 'Giữ nguyên'}
              </button>
            </div>
          </section>
          <div id="entityList" aria-label="Các trường trên trang">
            {entities.map((item, i) => (
              <button
                type="button"
                key={item.id}
                ref={(node) => {
                  rows.current[item.id] = node
                }}
                className="field-line"
                aria-pressed={item.id === selected}
                onClick={() => selectField(item.id)}
              >
                <span>{String(i + 1).padStart(2, '0')}</span>
                <span>{item.label}</span>
                <span>{statusNames[item.status]}</span>
              </button>
            ))}
          </div>
        </aside>
      </div>
    </section>
  )
}
