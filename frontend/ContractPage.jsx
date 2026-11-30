import { useRef, useState } from 'react'

export const statusNames = { pending: 'Chờ duyệt', accepted: 'Đã ẩn', rejected: 'Giữ nguyên' }
const labels = ['Người', 'Mã số', 'Ngày', 'Email', 'SĐT', 'Địa chỉ', 'Chữ ký']
export function stampName(index) {
  return (labels[index] || 'Vùng') + ' ' + String(index + 1).padStart(2, '0')
}

function Field({ entity, index, active, stamp, select }) {
  const [x, y, right, bottom] = entity.box
  const width = right - x
  const height = bottom - y
  const hidden = entity.status === 'accepted'
  const woven = hidden && stamp === 'weave'
  const manual = entity.id.startsWith('manual-')
  const label = stampName(index)
  function keydown(event) {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault()
      select(entity.id)
    }
  }
  return (
    <g
      className="sheet-field"
      role="button"
      tabIndex={0}
      aria-pressed={active}
      aria-label={label + ', ' + statusNames[entity.status]}
      onClick={() => select(entity.id)}
      onKeyDown={keydown}
    >
      <rect
        x={x}
        y={y}
        width={width}
        height={height}
        rx="2"
        fill={woven ? 'url(#paperWeave)' : hidden ? '#e4ece3' : 'transparent'}
      />
      {hidden && !woven && (
        <rect x={x} y={y} width={Math.min(12, width)} height={height} fill="url(#paperWeave)" />
      )}
      {!woven && (hidden ? width >= 55 && height >= 12 : !manual) && (
        <text
          x={x + (hidden ? 16 : 2)}
          y={y + height / 2}
          dominantBaseline="central"
          fontSize={hidden ? 10 : 12}
          fill={hidden ? '#36554b' : '#242924'}
        >
          {hidden ? label : entity.text}
        </text>
      )}
      {entity.status === 'pending' && (
        <path d={`M${x} ${bottom}h${width}`} stroke="#a77749" strokeDasharray="2 2" />
      )}
      {(active || (!hidden && manual)) && (
        <rect
          x={x - 1}
          y={y - 1}
          width={width + 2}
          height={height + 2}
          rx="3"
          fill="none"
          stroke={active ? '#865139' : '#85877e'}
        />
      )}
    </g>
  )
}

function point(event) {
  const transform = event.currentTarget.getScreenCTM()
  if (!transform) return null
  const { x, y } = new DOMPoint(event.clientX, event.clientY).matrixTransform(transform.inverse())
  return [Math.max(0, Math.min(595, Math.round(x))), Math.max(0, Math.min(520, Math.round(y)))]
}

function PaperBackground() {
  return (
    <>
      <defs>
        <pattern id="paperWeave" patternUnits="userSpaceOnUse" width="18" height="12">
          <rect width="18" height="12" fill="#e1e9df" />
          <path
            d="M-9 6 Q-4 -1 0 6 T9 6 T18 6 T27 6 M-9 11 Q-4 4 0 11 T9 11 T18 11 T27 11"
            fill="none"
            stroke="#8baba0"
            strokeWidth=".85"
          />
        </pattern>
      </defs>
      <g fill="#343937" fontFamily="Segoe UI, Arial, sans-serif" fontSize="12">
        <text x="46" y="39" fontSize="11">
          CỘNG HÒA XÃ HỘI CHỦ NGHĨA VIỆT NAM
        </text>
        <text x="46" y="57" fill="#61635e">
          Độc lập – Tự do – Hạnh phúc
        </text>
        <path d="M46 73H549" stroke="#dbded6" />
        <text x="46" y="108" fontSize="20" fontWeight="600">
          Hợp đồng thỏa thuận dịch vụ
        </text>
        <text x="549" y="108" textAnchor="end">
          Số 01/2026
        </text>
        <text x="46" y="151">
          Bên A:
        </text>
        <text x="265" y="151">
          Chức vụ: Giám đốc
        </text>
        <text x="46" y="173">
          Số CCCD:
        </text>
        <text x="240" y="173">
          Ngày sinh:
        </text>
        <text x="46" y="195">
          Email:
        </text>
        <text x="265" y="195">
          Điện thoại:
        </text>
        <text x="46" y="217">
          Địa chỉ thường trú:
        </text>
        <text x="46" y="251">
          Bên B đồng ý cung cấp dịch vụ phân tích và che dữ liệu PII an toàn.
        </text>
        <text x="46" y="291" fontWeight="600">
          Đại diện bên A
        </text>
        <text x="335" y="291" fontWeight="600">
          Đại diện bên B
        </text>
        <text x="335" y="319">
          [Chữ ký tay: Tran B]
        </text>
        <path d="M46 460H549" stroke="#dbded6" />
        <text x="46" y="480" fill="#73766f" fontSize="10">
          Hợp đồng dịch vụ · 01/2026
        </text>
        <text x="549" y="480" fill="#73766f" textAnchor="end" fontSize="10">
          1 / 1
        </text>
      </g>
    </>
  )
}

export default function ContractPage({
  entities,
  selected,
  select,
  stamp,
  drawing,
  finish,
  setCursor,
}) {
  const start = useRef(null)
  const [box, setBox] = useState(null)
  function down(event) {
    if (!drawing || !event.isPrimary || event.button !== 0) return
    start.current = point(event)
    if (start.current) event.currentTarget.setPointerCapture(event.pointerId)
  }
  function bounds([x, y], [sx, sy]) {
    return [Math.min(x, sx), Math.min(y, sy), Math.max(x, sx), Math.max(y, sy)]
  }
  function move(event) {
    const pos = point(event)
    if (!pos || !event.isPrimary) return
    setCursor(pos)
    if (drawing && start.current) setBox(bounds(pos, start.current))
  }
  function up(event) {
    if (!drawing || !start.current || !event.isPrimary) return
    const end = point(event)
    const rect = end && bounds(end, start.current)
    start.current = null
    setBox(null)
    finish(rect && rect[2] - rect[0] >= 12 && rect[3] - rect[1] >= 8 ? rect : null)
  }
  return (
    <svg
      id="studioSvg"
      viewBox="0 0 595 520"
      role="group"
      className={drawing ? 'drawing' : ''}
      aria-label="Trang hợp đồng mẫu, chọn một trường để kiểm duyệt"
      onPointerDown={down}
      onPointerMove={move}
      onPointerUp={up}
      onPointerCancel={() => finish(null)}
    >
      <PaperBackground />
      <g id="fieldLayer">
        {entities.map((entity, index) => (
          <Field
            key={entity.id}
            entity={entity}
            index={index}
            active={entity.id === selected}
            stamp={stamp}
            select={(id) => {
              if (!drawing) select(id)
            }}
          />
        ))}
      </g>
      {drawing && box && (
        <rect
          x={box[0]}
          y={box[1]}
          width={box[2] - box[0]}
          height={box[3] - box[1]}
          fill="url(#paperWeave)"
          stroke="#865139"
          pointerEvents="none"
        />
      )}
    </svg>
  )
}
