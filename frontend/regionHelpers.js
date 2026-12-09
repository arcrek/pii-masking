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

function normalizeSignatureRects(region) {
  const rects = Array.isArray(region?.visualRects)
    ? region.visualRects
    : Array.isArray(region?.rect)
      ? [region.rect]
      : []
  return rects
    .map((rect) =>
      Array.isArray(rect)
        ? rect.slice(0, 4).map((v) => roundPt(Number(v) || 0)).join(',')
        : '',
    )
    .filter(Boolean)
    .join(';')
}

/**
 * Deterministic signature used to correlate auto-detected regions across
 * backend UUID rotations until ReviewRegionDTO exposes a stable entity_id.
 */
export function regionMatchSignature(region) {
  if (!region || typeof region !== 'object') return ''
  if (region.entityId) return `entity:${region.entityId}`
  const provenance = region.provenance === 'manual' ? 'manual' : 'auto'
  const pageNumber = Number(region.pageNumber) || 0
  const canonicalGroup = String(region.canonicalGroup || '')
  return `${provenance}|${pageNumber}|${canonicalGroup}|${normalizeSignatureRects(region)}`
}

export function remapSelectedRegionId(selectedId, prevRegions, nextRegions) {
  if (selectedId == null) return null
  if (!Array.isArray(nextRegions) || nextRegions.length === 0) return null
  if (nextRegions.some((r) => r.id === selectedId)) return selectedId
  if (!Array.isArray(prevRegions)) return null

  const prevRegion = prevRegions.find((r) => r.id === selectedId)
  if (!prevRegion) return null
  const sig = regionMatchSignature(prevRegion)
  if (!sig) return null

  const prevMatches = prevRegions.filter((r) => regionMatchSignature(r) === sig)
  if (prevMatches.length !== 1) return null

  const matches = nextRegions.filter((r) => regionMatchSignature(r) === sig)
  return matches.length === 1 ? matches[0].id : null
}

export function resolveTargetRegionId(targetId, baseRegions, currentRegions) {
  if (targetId == null || !Array.isArray(currentRegions)) {
    return { ok: false, id: null }
  }
  if (currentRegions.some((r) => r.id === targetId)) {
    return { ok: true, id: targetId }
  }
  if (!Array.isArray(baseRegions)) {
    return { ok: false, id: null }
  }

  const baseRegion = baseRegions.find((r) => r.id === targetId)
  if (!baseRegion) return { ok: false, id: null }
  const sig = regionMatchSignature(baseRegion)
  if (!sig) return { ok: false, id: null }

  const baseMatches = baseRegions.filter((r) => regionMatchSignature(r) === sig)
  if (baseMatches.length !== 1) return { ok: false, id: null }

  const matches = currentRegions.filter((r) => regionMatchSignature(r) === sig)
  if (matches.length !== 1) return { ok: false, id: null }
  return { ok: true, id: matches[0].id }
}

export function remapSnapshotRegionsForCurrent(snapshotRegions, currentRegions) {
  if (!Array.isArray(snapshotRegions) || !Array.isArray(currentRegions)) {
    return { ok: false, regions: null }
  }

  const snapAuto = []
  const snapManual = []
  for (const region of snapshotRegions) {
    if (region?.provenance === 'manual') {
      snapManual.push({
        ...region,
        provenance: 'manual',
        status: 'accepted',
      })
    } else {
      snapAuto.push(region)
    }
  }

  const currentAuto = currentRegions.filter((r) => r?.provenance !== 'manual')
  if (snapAuto.length !== currentAuto.length) {
    return { ok: false, regions: null }
  }

  const currentBySig = new Map()
  for (const region of currentAuto) {
    const sig = regionMatchSignature(region)
    if (!sig || currentBySig.has(sig)) {
      return { ok: false, regions: null }
    }
    currentBySig.set(sig, region)
  }

  const seenSnapSigs = new Set()
  const remappedAuto = []
  for (const region of snapAuto) {
    const sig = regionMatchSignature(region)
    if (!sig || seenSnapSigs.has(sig)) {
      return { ok: false, regions: null }
    }
    const matched = currentBySig.get(sig)
    if (!matched) {
      return { ok: false, regions: null }
    }
    seenSnapSigs.add(sig)
    remappedAuto.push({
      ...region,
      id: matched.id,
    })
  }

  return { ok: true, regions: [...remappedAuto, ...snapManual] }
}
