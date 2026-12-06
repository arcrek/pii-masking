import { GROUP_BY_ID } from './taxonomy.js'

export const statusNames = {
  pending: 'Chờ duyệt',
  accepted: 'Đã ẩn',
  rejected: 'Giữ nguyên',
}

export const MIN_RECT_W = 12
export const MIN_RECT_H = 8

function roundPt(value) {
  return Math.round(value * 10) / 10
}

export function stampName(region, index) {
  const prefix = GROUP_BY_ID[region?.canonicalGroup]?.stamp || 'Vùng'
  return `${prefix} ${String(index + 1).padStart(2, '0')}`
}

export function normalizeRect(rect, visualWidth, visualHeight, { enforceMin = true } = {}) {
  if (!Array.isArray(rect) || rect.length !== 4) return null
  const nums = rect.map(Number)
  if (nums.some((n) => !Number.isFinite(n))) return null
  if (!Number.isFinite(visualWidth) || !Number.isFinite(visualHeight) || visualWidth <= 0 || visualHeight <= 0) {
    return null
  }
  const x0 = Math.max(0, Math.min(visualWidth, Math.min(nums[0], nums[2])))
  const x1 = Math.max(0, Math.min(visualWidth, Math.max(nums[0], nums[2])))
  const y0 = Math.max(0, Math.min(visualHeight, Math.min(nums[1], nums[3])))
  const y1 = Math.max(0, Math.min(visualHeight, Math.max(nums[1], nums[3])))
  if (enforceMin && (x1 - x0 < MIN_RECT_W || y1 - y0 < MIN_RECT_H)) {
    return null
  }
  return [roundPt(x0), roundPt(y0), roundPt(x1), roundPt(y1)]
}

export function clampResizedRect(anchorRect, handle, pointer, visualWidth, visualHeight) {
  if (!Array.isArray(anchorRect) || anchorRect.length !== 4 || !Array.isArray(pointer)) return null
  let [x0, y0, x1, y1] = anchorRect.map(Number)
  const px = Math.max(0, Math.min(visualWidth, Number(pointer[0])))
  const py = Math.max(0, Math.min(visualHeight, Number(pointer[1])))
  if (!Number.isFinite(px) || !Number.isFinite(py)) return null

  if (handle.includes('w')) x0 = Math.min(px, x1 - MIN_RECT_W)
  if (handle.includes('e')) x1 = Math.max(px, x0 + MIN_RECT_W)
  if (handle.includes('n')) y0 = Math.min(py, y1 - MIN_RECT_H)
  if (handle.includes('s')) y1 = Math.max(py, y0 + MIN_RECT_H)

  return normalizeRect([x0, y0, x1, y1], visualWidth, visualHeight, { enforceMin: true })
}

export function moveRect(rect, dx, dy, visualWidth, visualHeight) {
  if (!Array.isArray(rect) || rect.length !== 4) return null
  const [ox0, oy0, ox1, oy1] = rect.map(Number)
  const w = ox1 - ox0
  const h = oy1 - oy0
  const x0 = Math.max(0, Math.min(visualWidth - w, ox0 + dx))
  const y0 = Math.max(0, Math.min(visualHeight - h, oy0 + dy))
  return normalizeRect([x0, y0, x0 + w, y0 + h], visualWidth, visualHeight, { enforceMin: true })
}
