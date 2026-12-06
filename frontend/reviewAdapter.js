import { MIN_RECT_H, MIN_RECT_W } from './regionHelpers.js'

export class AuthError extends Error {
  constructor(message = 'Phiên đăng nhập đã hết hạn hoặc bị thu hồi.') {
    super(message)
    this.name = 'AuthError'
    this.status = 401
  }
}

export class ForbiddenError extends Error {
  constructor(message = 'Không có quyền thực hiện hoặc thiếu mã chống giả mạo CSRF.') {
    super(message)
    this.name = 'ForbiddenError'
    this.status = 403
  }
}

export class ConflictError extends Error {
  constructor(message = 'Phiên bản tài liệu đã bị thay đổi bởi phiên khác. Vui lòng tải lại.') {
    super(message)
    this.name = 'ConflictError'
    this.status = 409
  }
}

export class ValidationError extends Error {
  constructor(message = 'Dữ liệu kiểm duyệt không hợp lệ.') {
    super(message)
    this.name = 'ValidationError'
    this.status = 422
  }
}

export function getAdapterMode() {
  const raw =
    typeof import.meta !== 'undefined' && import.meta.env
      ? import.meta.env.VITE_REVIEW_ADAPTER_MODE
      : undefined
  if (raw === 'http') return 'http'
  if (raw === 'mock' || raw === undefined || raw === '') return 'mock'
  return 'http'
}

export function isMockAdapterMode() {
  return getAdapterMode() === 'mock'
}

export function isAllowedPreviewUrl(url) {
  if (typeof url !== 'string' || !url.trim()) return false
  const trimmed = url.trim()
  // Block ASCII control characters (tabs/newlines/NUL) and backslashes that browsers normalize to external hosts
  if (/[\u0000-\u001f\u007f\\]/.test(trimmed)) return false
  if (trimmed.startsWith('data:')) {
    return /^data:image\/(png|jpeg|webp);base64,[a-z0-9+/=]+$/i.test(trimmed)
  }
  if (trimmed.startsWith('//')) return false
  if (!trimmed.startsWith('/') && !trimmed.startsWith('./') && !trimmed.startsWith('../')) {
    return false
  }
  try {
    return new URL(trimmed, 'http://localhost').origin === 'http://localhost'
  } catch {
    return false
  }
}

export function readCsrfToken(
  cookieString = typeof document !== 'undefined' ? document.cookie : '',
) {
  if (typeof cookieString !== 'string' || !cookieString) return null
  for (const part of cookieString.split(';')) {
    const idx = part.indexOf('=')
    if (idx === -1) continue
    const key = part.slice(0, idx).trim()
    if (key === 'csrf_token') {
      try {
        const value = decodeURIComponent(part.slice(idx + 1).trim())
        return value || null
      } catch {
        return null
      }
    }
  }
  return null
}

export function fromBackendRegionStatus(rawStatus, rawProvenance) {
  const upper = typeof rawStatus === 'string' ? rawStatus.trim().toUpperCase() : ''
  if (upper === 'MANUAL') {
    return { status: 'accepted', provenance: 'manual' }
  }
  const provenance = rawProvenance === 'manual' ? 'manual' : 'auto'
  if (upper === 'ACCEPTED') {
    return { status: 'accepted', provenance }
  }
  if (upper === 'REJECTED') {
    return { status: 'rejected', provenance }
  }
  // PROPOSED, PENDING, or any unrecognized status fails safe to pending review
  return { status: 'pending', provenance }
}

export function toBackendRegionStatus(region) {
  if (region?.provenance === 'manual') return 'MANUAL'
  if (region?.status === 'accepted') return 'ACCEPTED'
  if (region?.status === 'rejected') return 'REJECTED'
  return 'PROPOSED'
}

export function validateRegionsForSave(pages, regions) {
  const pageByNumber = new Map((pages || []).map((p) => [p.pageNumber, p]))
  for (const region of regions || []) {
    const page = pageByNumber.get(region.pageNumber)
    if (!page) {
      throw new ValidationError(`Vùng ${region.id} tham chiếu trang không tồn tại (${region.pageNumber}).`)
    }
    if (!Array.isArray(region.visualRects) || region.visualRects.length === 0) {
      throw new ValidationError(`Vùng ${region.id} thiếu danh sách khung tọa độ visualRects.`)
    }
    for (const rect of region.visualRects) {
      if (!Array.isArray(rect) || rect.length !== 4) {
        throw new ValidationError(`Khung tọa độ của vùng ${region.id} không đúng 4 phần tử.`)
      }
      const [x0, y0, x1, y1] = rect.map(Number)
      if ([x0, y0, x1, y1].some((n) => !Number.isFinite(n))) {
        throw new ValidationError(`Tọa độ vùng ${region.id} chứa giá trị không hợp lệ.`)
      }
      if (x0 < 0 || y0 < 0 || x1 > page.visualWidth || y1 > page.visualHeight) {
        throw new ValidationError(`Vùng ${region.id} vượt quá kích thước trang ${page.pageNumber}.`)
      }
      if (x0 >= x1 || y0 >= y1) {
        throw new ValidationError(`Vùng ${region.id} có tọa độ bị lật ngược (x0 >= x1 hoặc y0 >= y1).`)
      }
      const w = x1 - x0
      const h = y1 - y0
      const validSize =
        region.provenance === 'manual'
          ? w >= MIN_RECT_W && h >= MIN_RECT_H
          : Math.max(w, h) >= MIN_RECT_W && Math.min(w, h) >= MIN_RECT_H
      if (!validSize) {
        throw new ValidationError(`Vùng ${region.id} nhỏ hơn kích thước tối thiểu cho phép.`)
      }
    }
  }
}

function deepClone(value) {
  return JSON.parse(JSON.stringify(value))
}

let mockStorePromise = null

async function getMockStore() {
  if (!mockStorePromise) {
    mockStorePromise = import('./sampleDocuments.js').then(({ sampleDocuments, cloneDoc }) => {
      const store = new Map()
      for (const raw of sampleDocuments) {
        const doc = cloneDoc(raw)
        store.set(doc.id, {
          id: doc.id,
          title: doc.title,
          filename: doc.filename,
          pages: doc.pages,
          regions: doc.regions,
          reviewedPages: {},
          revisionNo: 1,
          revisionStatus: 'DRAFT',
          lockedRevision: null,
        })
      }
      return store
    })
  }
  return mockStorePromise
}

export function resetMockStore() {
  mockStorePromise = null
}

function normalizeRegion(r) {
  const { status, provenance } = fromBackendRegionStatus(r.status, r.provenance)
  return {
    id: r.id ?? r.region_id,
    pageNumber: r.pageNumber ?? r.page_number ?? 1,
    label: r.label ?? r.canonicalGroup ?? r.canonical_group ?? 'Vùng',
    canonicalGroup: r.canonicalGroup ?? r.canonical_group ?? 'MANUAL',
    text: r.text ?? null,
    visualRects: r.visualRects ?? r.visual_rects ?? [],
    score: r.score !== undefined && r.score !== null ? Number(r.score) : null,
    source: provenance === 'manual' ? 'manual' : (r.source ?? 'model'),
    provenance,
    status,
    modelVersion: r.modelVersion ?? r.model_version ?? null,
    resolutionReason: r.resolutionReason ?? r.resolution_reason ?? null,
  }
}

function normalizeLockedRevision(raw, fallbackDocId, fallbackFilename) {
  if (!raw || typeof raw !== 'object') return null
  const revisionNo = Number(raw.revisionNo ?? raw.revision_no ?? 1)
  const rawEntities = raw.entities ?? raw.regions
  return {
    id: raw.id ?? raw.revision_id ?? `rev_r${revisionNo}`,
    revisionNo,
    docId: raw.docId ?? raw.document_id ?? fallbackDocId,
    filename: raw.filename ?? fallbackFilename,
    status: raw.status ?? 'LOCKED',
    verificationStatus: raw.verificationStatus ?? raw.verification_status ?? 'INCONCLUSIVE',
    lockedAt: raw.lockedAt ?? raw.locked_at ?? null,
    entities: Array.isArray(rawEntities) ? rawEntities.map(normalizeRegion) : [],
  }
}

function normalizeHttpDoc(payload) {
  const docId = payload.id ?? payload.document_id
  const pages = (payload.pages || []).map((p) => {
    if (!isAllowedPreviewUrl(p.previewUrl || p.preview_url || '')) {
      throw new ForbiddenError('Đường dẫn ảnh xem trước không thuộc nguồn an toàn cho phép.')
    }
    return {
      pageNumber: p.pageNumber ?? p.page_number,
      previewUrl: p.previewUrl ?? p.preview_url,
      visualWidth: Number(p.visualWidth ?? p.visual_width),
      visualHeight: Number(p.visualHeight ?? p.visual_height),
      rotationDeg: Number(p.rotationDeg ?? p.rotation_deg ?? 0),
      classification: p.classification || 'NATIVE',
      quality: p.quality || 'OK',
      hasUntrustedOcrLayer: Boolean(p.hasUntrustedOcrLayer ?? p.has_untrusted_ocr_layer),
      warnings: Array.isArray(p.warnings) ? [...p.warnings] : [],
    }
  })

  const regions = (payload.regions || []).map(normalizeRegion)
  const rawLocked = payload.lockedRevision ?? payload.locked_revision ?? null

  return {
    id: docId,
    title: payload.title ?? payload.filename,
    filename: payload.filename,
    pages,
    regions,
    reviewedPages: { ...(payload.reviewedPages ?? payload.reviewed_pages ?? {}) },
    revisionNo: Number(payload.revisionNo ?? payload.revision_no ?? 1),
    revisionStatus: payload.revisionStatus ?? payload.revision_status ?? 'DRAFT',
    lockedRevision: normalizeLockedRevision(rawLocked, docId, payload.filename),
  }
}

async function httpRequest(path, { method = 'GET', body } = {}) {
  if (typeof path !== 'string' || !path.startsWith('/api/v1/')) {
    throw new ForbiddenError('Chỉ cho phép gọi API cùng nguồn /api/v1/.')
  }
  const headers = { Accept: 'application/json' }
  const isMutating = method === 'POST' || method === 'PATCH' || method === 'DELETE'
  if (isMutating) {
    const csrf = readCsrfToken()
    if (!csrf) {
      throw new ForbiddenError('Thiếu cookie csrf_token khi gửi yêu cầu thay đổi dữ liệu.')
    }
    headers['X-CSRF-Token'] = csrf
    headers['Content-Type'] = 'application/json'
  }
  const res = await fetch(path, {
    method,
    credentials: 'include',
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  if (res.status === 401) throw new AuthError()
  if (res.status === 403) throw new ForbiddenError()
  if (res.status === 409) throw new ConflictError()
  if (res.status === 422) throw new ValidationError()
  if (!res.ok) {
    throw new Error(`Yêu cầu thất bại (${res.status}).`)
  }
  return res.json()
}

export async function listReviewDocuments() {
  if (isMockAdapterMode()) {
    const store = await getMockStore()
    return Array.from(store.values()).map((doc) => ({
      id: doc.id,
      title: doc.title,
      filename: doc.filename,
      pageCount: doc.pages.length,
    }))
  }
  const data = await httpRequest('/api/v1/documents')
  return (data.documents || data || []).map((doc) => ({
    id: doc.id ?? doc.document_id,
    title: doc.title ?? doc.filename,
    filename: doc.filename,
    pageCount: doc.pageCount ?? doc.page_count ?? 1,
  }))
}

export async function loadReviewDocument(docId) {
  if (isMockAdapterMode()) {
    const store = await getMockStore()
    const doc = store.get(docId)
    if (!doc) throw new ValidationError(`Không tìm thấy hồ sơ ${docId}.`)
    return deepClone(doc)
  }
  const data = await httpRequest(`/api/v1/documents/${encodeURIComponent(docId)}/review`)
  return normalizeHttpDoc(data)
}

export async function saveReviewDecisions(docId, { expectedRevisionNo, regions, reviewedPages }) {
  if (isMockAdapterMode()) {
    const store = await getMockStore()
    const state = store.get(docId)
    if (!state) throw new ValidationError(`Không tìm thấy hồ sơ ${docId}.`)
    if (expectedRevisionNo !== state.revisionNo) {
      throw new ConflictError()
    }
    validateRegionsForSave(state.pages, regions)
    if (state.revisionStatus === 'LOCKED' && state.lockedRevision) {
      state.lockedRevision = {
        ...state.lockedRevision,
        status: 'SUPERSEDED',
      }
    }
    state.revisionNo += 1
    state.revisionStatus = 'DRAFT'
    state.regions = deepClone(regions)
    state.reviewedPages = { ...(reviewedPages || {}) }
    return deepClone(state)
  }
  const data = await httpRequest(`/api/v1/documents/${encodeURIComponent(docId)}/review`, {
    method: 'PATCH',
    body: {
      expected_revision_no: expectedRevisionNo,
      reviewed_pages: reviewedPages,
      regions: (regions || []).map((r) => ({
        region_id: r.id,
        page_number: r.pageNumber,
        status: toBackendRegionStatus(r),
        canonical_group: r.canonicalGroup,
        visual_rects: r.visualRects,
      })),
    },
  })
  return normalizeHttpDoc(data)
}

export async function lockReviewRevision(docId, { expectedRevisionNo }) {
  if (isMockAdapterMode()) {
    const store = await getMockStore()
    const state = store.get(docId)
    if (!state) throw new ValidationError(`Không tìm thấy hồ sơ ${docId}.`)
    if (expectedRevisionNo !== state.revisionNo) {
      throw new ConflictError()
    }
    const failedPage = state.pages.find((p) => p.quality === 'FAILED')
    if (failedPage) {
      throw new ValidationError(`Không thể khóa: Trang ${failedPage.pageNumber} đang bị lỗi phân tích.`)
    }
    const unreviewedPage = state.pages.find((p) => !state.reviewedPages[p.pageNumber])
    if (unreviewedPage) {
      throw new ValidationError(`Không thể khóa: Trang ${unreviewedPage.pageNumber} chưa được mở xem trực quan.`)
    }
    const pendingCount = state.regions.filter((r) => r.status === 'pending').length
    if (pendingCount > 0) {
      throw new ValidationError(`Không thể khóa: Vẫn còn ${pendingCount} vùng đang chờ duyệt.`)
    }

    state.revisionStatus = 'LOCKED'
    state.lockedRevision = {
      id: `rev_${Date.now()}_r${state.revisionNo}`,
      revisionNo: state.revisionNo,
      docId: state.id,
      filename: state.filename,
      status: 'LOCKED',
      verificationStatus: 'PASS',
      lockedAt: new Date().toISOString(),
      entities: deepClone(state.regions),
    }
    return deepClone(state)
  }
  const data = await httpRequest(`/api/v1/documents/${encodeURIComponent(docId)}/review/lock`, {
    method: 'POST',
    body: { expected_revision_no: expectedRevisionNo },
  })
  return normalizeHttpDoc(data)
}

export async function retryFailedPage(docId, pageNumber) {
  if (isMockAdapterMode()) {
    const store = await getMockStore()
    const state = store.get(docId)
    if (!state) throw new ValidationError(`Không tìm thấy hồ sơ ${docId}.`)
    state.pages = state.pages.map((p) =>
      p.pageNumber === pageNumber
        ? {
            ...p,
            quality: 'OK',
            warnings: ['Trang đã được phân tích lại thành công — vui lòng kiểm tra trực quan.'],
          }
        : p,
    )
    state.reviewedPages = { ...state.reviewedPages, [pageNumber]: false }
    if (state.revisionStatus === 'LOCKED' && state.lockedRevision) {
      state.lockedRevision = { ...state.lockedRevision, status: 'SUPERSEDED' }
    }
    state.revisionNo += 1
    state.revisionStatus = 'DRAFT'
    return deepClone(state)
  }
  const data = await httpRequest(
    `/api/v1/documents/${encodeURIComponent(docId)}/pages/${encodeURIComponent(pageNumber)}/retry`,
    { method: 'POST' },
  )
  return normalizeHttpDoc(data)
}
