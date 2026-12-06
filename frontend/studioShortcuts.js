export const MAX_HISTORY_STEPS = 30

export const STUDIO_SHORTCUTS = [
  {
    group: 'Duyệt vùng PII',
    items: [
      { keys: ['A'], description: 'Ẩn giá trị vùng đang chọn & nhảy sang vùng Chờ duyệt tiếp theo' },
      { keys: ['X'], description: 'Giữ nguyên / Bỏ che vùng AI & nhảy sang vùng Chờ duyệt tiếp theo' },
      { keys: ['↑', '↓'], description: 'Di chuyển chọn vùng trước / tiếp theo (tự nhảy trang nếu khác trang)' },
      { keys: ['Del'], description: 'Xóa vùng che thủ công (không xóa vùng AI)' },
    ],
  },
  {
    group: 'Khung xem & Khoanh tay',
    items: [
      { keys: ['D'], description: 'Bật / tắt chế độ Khoanh vùng thủ công' },
      { keys: ['Esc'], description: 'Hủy khoanh vùng hoặc đóng hộp thoại đang mở' },
      { keys: ['[', ']'], description: 'Chuyển Trang trước / Trang sau (hỗ trợ cả PgUp / PgDn)' },
      { keys: ['+', '-', '0'], description: 'Phóng to / Thu nhỏ / Đặt lại thu phóng 100%' },
      { keys: ['R'], description: 'Xoay góc nhìn hiển thị 90°' },
    ],
  },
  {
    group: 'Hoàn tác & Tra cứu',
    items: [
      { keys: ['Ctrl', 'Z'], description: 'Hoàn tác thao tác vừa sửa (tối đa 30 bước khi chưa Khóa duyệt)' },
      { keys: ['Ctrl', 'Y'], description: 'Làm lại thao tác vừa hoàn tác (hỗ trợ cả Ctrl+Shift+Z)' },
      { keys: ['?'], description: 'Mở / đóng bảng tra cứu phím tắt này' },
      { keys: ['Ctrl', 'K'], description: 'Mở bảng lệnh chuyển màn hình nhanh' },
    ],
  },
]

export function isShortcutBlockedByTarget(event, { allowedOpenDialogId = null } = {}) {
  if (!event) return true
  if (event.isComposing || event.keyCode === 229) return true

  if (typeof document !== 'undefined' && typeof document.querySelectorAll === 'function') {
    const openDialogs = document.querySelectorAll('dialog[open]')
    for (const dlg of openDialogs) {
      if (!allowedOpenDialogId || dlg.id !== allowedOpenDialogId) {
        return true
      }
    }
  }

  const target = event.target
  if (target && typeof target.closest === 'function') {
    if (target.closest('input, textarea, select, [contenteditable="true"], [contenteditable=""]')) {
      return true
    }
  }
  return false
}

export function findNextPendingRegionId(filtered, currentId, currentPage) {
  if (!Array.isArray(filtered) || filtered.length === 0) return null
  const currentIdx = filtered.findIndex((item) => item.id === currentId)
  const pendingCandidates = filtered.filter(
    (item) => item.id !== currentId && item.status === 'pending',
  )
  if (pendingCandidates.length === 0) return null

  const samePage = pendingCandidates.filter((item) => item.pageNumber === currentPage)
  if (samePage.length > 0) {
    if (currentIdx >= 0) {
      const afterSamePage = samePage.find(
        (item) => filtered.indexOf(item) > currentIdx,
      )
      if (afterSamePage) return afterSamePage.id
    }
    return samePage[0].id
  }

  const afterPage = pendingCandidates.find((item) => item.pageNumber > currentPage)
  if (afterPage) return afterPage.id
  return pendingCandidates[0].id
}
