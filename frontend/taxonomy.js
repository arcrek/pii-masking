export const CANONICAL_GROUPS = [
  {
    id: 'PERSON',
    label: 'Họ tên',
    stamp: 'Họ tên',
    color: '#865139',
    soft: 'rgba(134, 81, 57, 0.14)',
  },
  {
    id: 'EMAIL',
    label: 'Email',
    stamp: 'Email',
    color: '#2b5b84',
    soft: 'rgba(43, 91, 132, 0.14)',
  },
  {
    id: 'PHONE',
    label: 'Số điện thoại',
    stamp: 'SĐT',
    color: '#2e6f56',
    soft: 'rgba(46, 111, 86, 0.14)',
  },
  {
    id: 'ADDRESS',
    label: 'Địa chỉ',
    stamp: 'Địa chỉ',
    color: '#7a5a2b',
    soft: 'rgba(122, 90, 43, 0.14)',
  },
  {
    id: 'DATE',
    label: 'Ngày tháng',
    stamp: 'Ngày',
    color: '#5c4b8a',
    soft: 'rgba(92, 75, 138, 0.14)',
  },
  {
    id: 'ID_NUMBER',
    label: 'Mã số / Giấy tờ',
    stamp: 'Mã số',
    color: '#9c3b3b',
    soft: 'rgba(156, 59, 59, 0.14)',
  },
]

export const MANUAL_GROUP = {
  id: 'MANUAL',
  label: 'Vùng thủ công',
  stamp: 'Vùng thủ công',
  color: '#4d5c55',
  soft: 'rgba(77, 92, 85, 0.14)',
}

export const ALL_GROUPS = [...CANONICAL_GROUPS, MANUAL_GROUP]

export const GROUP_BY_ID = Object.fromEntries(ALL_GROUPS.map((g) => [g.id, g]))

export const SOURCE_LABELS = {
  model: 'AI',
  rule: 'Luật',
  hybrid: 'AI + Luật',
  manual: 'Thủ công',
}

const REASON_LABELS = {
  single_model_detection: 'Phát hiện đơn nguồn từ mô hình AI nhận diện ngữ cảnh',
  single_rule_detection: 'Khớp quy tắc định dạng & bộ kiểm tra hợp lệ (Rule/Regex)',
  hybrid_span_merged: 'Gộp vùng trùng khớp giữa mô hình AI và bộ quy tắc Luật',
  hybrid_agreement: 'AI và Luật cùng xác nhận trùng khớp vùng thông tin',
  rule_preferred_structured: 'Ưu tiên Luật cho dữ liệu có cấu trúc chặt (Email/SĐT/Ngày/Mã số)',
  model_preferred_contextual: 'Ưu tiên AI cho thực thể phụ thuộc ngữ cảnh (Họ tên/Địa chỉ)',
  manual_user_annotation: 'Vùng do người kiểm duyệt tự khoanh thủ công trên trang',
}

export function formatResolutionReason(reason) {
  if (!reason) return 'Chưa có thông tin giải thích nguồn từ máy chủ'
  return REASON_LABELS[reason] || String(reason)
}

export function formatUncalibratedScore(region) {
  if (!region) return ''
  if (region.provenance === 'manual' || region.source === 'manual') {
    return 'Khoanh thủ công'
  }
  if (region.score === null || region.score === undefined || region.score === '') {
    return 'Điểm tham khảo: — (chưa chuẩn hóa xác suất)'
  }
  const numericScore = Number(region.score)
  if (!Number.isFinite(numericScore)) {
    return 'Điểm tham khảo: — (chưa chuẩn hóa xác suất)'
  }
  return `Điểm tham khảo: ${numericScore.toFixed(2)} (chưa chuẩn hóa xác suất)`
}
