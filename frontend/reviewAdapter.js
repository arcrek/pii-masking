import { MIN_RECT_H, MIN_RECT_W } from './regionHelpers.js'
import {
  AuthError,
  ConflictError,
  ForbiddenError,
  NotFoundError,
  PayloadTooLargeError,
  ValidationError,
  apiDownloadBlob,
  apiRequest,
  getApiMode,
  isMockMode,
  isSafeApiPath,
  readCsrfToken,
  resolveApiMode,
} from './apiClient.js'

export {
  AuthError,
  ConflictError,
  ForbiddenError,
  NotFoundError,
  PayloadTooLargeError,
  ValidationError,
  getApiMode,
  isMockMode,
  readCsrfToken,
  resolveApiMode,
}

export const getAdapterMode = getApiMode
export const isMockAdapterMode = isMockMode

const DOCUMENT_STATUS_MAP = {
  PENDING_INTAKE: 'processing',
  ANALYZED: 'review_ready',
  REDACTED: 'dlp_verified',
  REJECTED: 'page_error',
}

function assertSafeDocId(docId, label = 'tài liệu') {
  if (typeof docId !== 'string' || !docId.trim() || docId === '.' || docId === '..') {
    throw new ValidationError(`Mã định danh ${label} không hợp lệ.`)
  }
}

export function fromBackendDocumentStatus(rawStatus) {
  const upper = typeof rawStatus === 'string' ? rawStatus.trim().toUpperCase() : ''
  return DOCUMENT_STATUS_MAP[upper] ?? 'processing'
}

function normalizePageType(rawType) {
  const upper = typeof rawType === 'string' ? rawType.trim().toUpperCase() : ''
  if (upper === 'SCANNED_FLATTENED') return 'SCANNED'
  return upper || 'MIXED'
}

function parseStrictPositiveInt(rawValue) {
  if (typeof rawValue === 'number') {
    return Number.isSafeInteger(rawValue) && rawValue >= 1 ? rawValue : null
  }
  if (typeof rawValue === 'string') {
    const trimmed = rawValue.trim()
    if (!/^[1-9]\d*$/.test(trimmed)) return null
    const parsed = Number(trimmed)
    return Number.isSafeInteger(parsed) && parsed >= 1 ? parsed : null
  }
  return null
}

function normalizeOptionalId(rawId) {
  if (typeof rawId !== 'string') return null
  const trimmed = rawId.trim()
  return trimmed ? trimmed : null
}

export function normalizeQueueDocument(raw = {}, fallbackFile = null) {
  const processedPages = Math.max(
    0,
    Number(raw?.processedPages ?? raw?.processed_pages ?? 0) || 0,
  )
  const totalPages = Math.max(
    1,
    Number(raw?.totalPages ?? raw?.total_pages ?? raw?.pageCount ?? raw?.page_count ?? 1) || 1,
  )
  const rawKb = raw?.fileSizeKb ?? raw?.file_size_kb
  const rawBytes = raw?.file_size_bytes
  const fallbackKb = fallbackFile ? Math.max(1, Math.round(fallbackFile.size / 1024)) : 1
  const parsedKb =
    typeof rawKb === 'number' || (typeof rawKb === 'string' && rawKb.trim() !== '')
      ? Number(rawKb)
      : NaN
  const parsedBytes =
    typeof rawBytes === 'number' || (typeof rawBytes === 'string' && rawBytes.trim() !== '')
      ? Number(rawBytes)
      : NaN
  const fileSizeKb = Number.isFinite(parsedKb)
    ? Math.max(1, Math.round(parsedKb))
    : Number.isFinite(parsedBytes)
      ? Math.max(1, Math.round(parsedBytes / 1024))
      : fallbackKb
  const filename = String(raw?.filename ?? fallbackFile?.name ?? '')

  return {
    id: raw?.id ?? raw?.document_id,
    filename,
    title: String(raw?.title ?? (raw?.filename ?? fallbackFile?.name ?? '')),
    uploader: String(raw?.uploader ?? 'Tài khoản phiên hiện tại'),
    uploadedAt: raw?.uploadedAt ?? raw?.uploaded_at ?? raw?.created_at ?? 'Vừa tải lên',
    pageType: normalizePageType(raw?.pageType ?? raw?.page_type),
    processedPages,
    totalPages,
    pageCount: totalPages,
    fileSizeKb,
    status: fromBackendDocumentStatus(raw?.status),
    jobId: raw?.jobId ?? raw?.job_id ?? null,
    errorPage: raw?.errorPage ?? raw?.error_page ?? undefined,
    errorReason: raw?.errorReason ?? raw?.error_reason ?? undefined,
  }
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

let mockUploadSequence = 0

export function resetMockStore() {
  mockStorePromise = null
  mockUploadSequence = 0
}

function normalizeRegion(r) {
  const { status, provenance } = fromBackendRegionStatus(r.status, r.provenance)
  return {
    id: r.id ?? r.region_id,
    entityId: normalizeOptionalId(r.entityId ?? r.entity_id),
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

function invalidRevisionError() {
  return new ValidationError('Số phiên bản tài liệu không hợp lệ. Vui lòng tải lại tài liệu.', {
    errorCode: 'INVALID_REVISION_NO',
  })
}

function requireRevisionNo(raw) {
  const revisionNo = parseStrictPositiveInt(raw?.revisionNo ?? raw?.revision_no)
  if (revisionNo === null) throw invalidRevisionError()
  return revisionNo
}

function normalizeLockedRevision(raw, fallbackDocId, fallbackFilename, reviewNo, isLocked) {
  if (raw == null && !isLocked) return null
  const revisionNo = requireRevisionNo(raw)
  if (isLocked ? revisionNo !== reviewNo : revisionNo >= reviewNo) {
    throw invalidRevisionError()
  }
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
  const revisionNo = requireRevisionNo(payload)
  const revisionStatus = String(payload.revisionStatus ?? payload.revision_status ?? 'DRAFT')
    .trim()
    .toUpperCase()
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
    revisionNo,
    revisionStatus,
    lockedRevision: normalizeLockedRevision(
      rawLocked, docId, payload.filename, revisionNo, revisionStatus === 'LOCKED',
    ),
  }
}

export async function listReviewDocuments({ signal } = {}) {
  if (isMockMode()) {
    const store = await getMockStore()
    return Array.from(store.values()).map((doc) => ({
      id: doc.id,
      title: doc.title,
      filename: doc.filename,
      pageCount: doc.pages.length,
    }))
  }
  const data = await apiRequest('/api/v1/documents', { signal })
  const rawList = Array.isArray(data?.documents)
    ? data.documents
    : Array.isArray(data)
      ? data
      : []
  return rawList.map((doc) => normalizeQueueDocument(doc))
}

export async function uploadReviewDocument(file) {
  if (isMockMode()) {
    return {
      id: 'upload-' + ++mockUploadSequence,
      filename: file?.name ?? 'document.pdf',
      title: file?.name ?? 'document.pdf',
      uploader: 'Đỗ Minh Tấn (SE1)',
      uploadedAt: 'Vừa tải lên',
      pageType: 'NATIVE',
      processedPages: 1,
      totalPages: 1,
      pageCount: 1,
      fileSizeKb: Math.max(1, Math.round((file?.size || 1024) / 1024)),
      status: 'review_ready',
      jobId: null,
    }
  }
  const formData = new FormData()
  formData.append('file', file)
  const data = await apiRequest('/api/v1/documents', {
    method: 'POST',
    formData,
  })
  return normalizeQueueDocument(data, file)
}

export async function loadReviewDocument(docId) {
  assertSafeDocId(docId)
  if (isMockMode()) {
    const store = await getMockStore()
    const doc = store.get(docId)
    if (!doc) throw new ValidationError(`Không tìm thấy hồ sơ ${docId}.`)
    return deepClone(doc)
  }
  const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}/review`)
  return normalizeHttpDoc(data)
}

export async function saveReviewDecisions(docId, { expectedRevisionNo, regions, reviewedPages }) {
  assertSafeDocId(docId)
  if (isMockMode()) {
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
  const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}/review`, {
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
  assertSafeDocId(docId)
  if (isMockMode()) {
    const store = await getMockStore()
    const state = store.get(docId)
    if (!state) throw new ValidationError(`Không tìm thấy hồ sơ ${docId}.`)
    if (expectedRevisionNo !== state.revisionNo) {
      throw new ConflictError()
    }
    if (!Array.isArray(state.pages) || state.pages.length === 0) {
      throw new ValidationError('Chưa thể khóa: Tài liệu chưa có trang được phân tích.')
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
  const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}/review/lock`, {
    method: 'POST',
    body: { expected_revision_no: expectedRevisionNo },
  })
  return normalizeHttpDoc(data)
}

export async function retryFailedPage(docId, pageNumber) {
  assertSafeDocId(docId)
  if (isMockMode()) {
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
  const data = await apiRequest(
    `/api/v1/documents/${encodeURIComponent(docId)}/pages/${encodeURIComponent(pageNumber)}/retry`,
    { method: 'POST' },
  )
  return normalizeHttpDoc(data)
}

function normalizeJob(raw = {}) {
  return {
    jobId: raw?.jobId ?? raw?.job_id ?? '',
    documentId: raw?.documentId ?? raw?.document_id ?? '',
    jobType: String(raw?.jobType ?? raw?.job_type ?? 'ANALYZE').toUpperCase(),
    status: String(raw?.status ?? 'QUEUED').toUpperCase(),
    attempt: Number(raw?.attempt ?? 0),
    maxAttempts: Math.max(1, Number(raw?.maxAttempts ?? raw?.max_attempts ?? 1)),
    errorMessage: raw?.errorMessage ?? raw?.error_message ?? null,
    createdAt: raw?.createdAt ?? raw?.created_at ?? '',
    updatedAt: raw?.updatedAt ?? raw?.updated_at ?? '',
  }
}

function normalizeExportArtifact(raw = {}, docId = '') {
  const exportId = normalizeOptionalId(raw?.exportId ?? raw?.export_id) ?? ''
  const fallbackPath = `/api/v1/documents/${encodeURIComponent(docId)}/exports/${encodeURIComponent(exportId)}/download`
  const candidateUrl = raw?.downloadUrl ?? raw?.download_url
  return {
    exportId,
    documentId: raw?.documentId ?? raw?.document_id ?? docId,
    revisionNo: parseStrictPositiveInt(raw?.revisionNo ?? raw?.revision_no),
    downloadUrl:
      typeof candidateUrl === 'string' && isSafeApiPath(candidateUrl) ? candidateUrl : fallbackPath,
    sha256Checksum: raw?.sha256Checksum ?? raw?.sha256_checksum ?? '',
    verificationStatus: String(
      raw?.verificationStatus ?? raw?.verification_status ?? 'INCONCLUSIVE',
    ).toUpperCase(),
    createdAt: raw?.createdAt ?? raw?.created_at ?? '',
  }
}

function normalizeVerificationReport(raw) {
  if (!raw || typeof raw !== 'object') return null
  return {
    reportId: raw?.reportId ?? raw?.report_id ?? '',
    exportId: normalizeOptionalId(raw?.exportId ?? raw?.export_id),
    documentId: raw?.documentId ?? raw?.document_id ?? '',
    revisionNo: parseStrictPositiveInt(raw?.revisionNo ?? raw?.revision_no),
    overallStatus: String(raw?.overallStatus ?? raw?.overall_status ?? 'INCONCLUSIVE').toUpperCase(),
    details: raw?.details && typeof raw.details === 'object' ? { ...raw.details } : {},
    createdAt: raw?.createdAt ?? raw?.created_at ?? '',
  }
}

export async function listDocumentJobs(docId, { signal } = {}) {
  assertSafeDocId(docId)
  if (isMockMode()) return []
  const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}/jobs`, { signal })
  const rawJobs = Array.isArray(data?.jobs) ? data.jobs : Array.isArray(data) ? data : []
  return rawJobs.map(normalizeJob)
}

export async function triggerDocumentExport(docId, { revisionNo, idempotencyKey } = {}) {
  assertSafeDocId(docId)
  const numericRev = Number(revisionNo)
  if (!Number.isInteger(numericRev) || numericRev < 1) {
    throw new ValidationError('Số phiên bản khóa không hợp lệ để xuất tệp.')
  }
  const effectiveKey =
    typeof idempotencyKey === 'string' && idempotencyKey.trim()
      ? idempotencyKey.trim().slice(0, 128)
      : `export:${docId}:r${numericRev}`.slice(0, 128)
  if (isMockMode()) {
    return {
      jobId: `mock-export-${docId}-r${numericRev}`,
      documentId: docId,
      revisionNo: numericRev,
      status: 'SUCCEEDED',
      idempotencyKey: effectiveKey,
      reused: false,
    }
  }
  const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}/exports`, {
    method: 'POST',
    body: {
      revision_no: numericRev,
      idempotency_key: effectiveKey,
    },
  })
  return {
    jobId: data?.jobId ?? data?.job_id ?? '',
    documentId: data?.documentId ?? data?.document_id ?? docId,
    revisionNo: Number(data?.revisionNo ?? data?.revision_no ?? numericRev),
    status: String(data?.status ?? 'QUEUED').toUpperCase(),
    idempotencyKey: data?.idempotencyKey ?? data?.idempotency_key ?? effectiveKey,
    reused: Boolean(data?.reused),
  }
}

export async function listDocumentExports(docId, { signal } = {}) {
  assertSafeDocId(docId)
  if (isMockMode()) return []
  const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}/exports`, { signal })
  const rawExports = Array.isArray(data?.exports) ? data.exports : Array.isArray(data) ? data : []
  return rawExports.map((item) => normalizeExportArtifact(item, docId))
}

export async function getDocumentVerification(docId, { signal } = {}) {
  assertSafeDocId(docId)
  if (isMockMode()) return null
  try {
    const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}/verification`, {
      signal,
    })
    return normalizeVerificationReport(data)
  } catch (err) {
    if (err instanceof NotFoundError && err.errorCode === 'VERIFICATION_REPORT_NOT_FOUND') {
      return null
    }
    throw err
  }
}

export async function downloadDocumentExport(docId, artifactId, { signal } = {}) {
  assertSafeDocId(docId)
  assertSafeDocId(artifactId, 'bản xuất')
  return apiDownloadBlob(
    `/api/v1/documents/${encodeURIComponent(docId)}/exports/${encodeURIComponent(artifactId)}/download`,
    { signal },
  )
}

export async function deleteReviewDocument(docId) {
  assertSafeDocId(docId)
  if (isMockMode()) {
    const store = await getMockStore()
    store.delete(docId)
    return {
      documentId: docId,
      status: 'DELETED',
      deletedAt: new Date().toISOString(),
      cancelledJobs: 0,
      purgedFiles: 0,
    }
  }
  const data = await apiRequest(`/api/v1/documents/${encodeURIComponent(docId)}`, {
    method: 'DELETE',
  })
  return {
    documentId: data?.documentId ?? data?.document_id ?? docId,
    status: String(data?.status ?? 'DELETED').toUpperCase(),
    deletedAt: data?.deletedAt ?? data?.deleted_at ?? '',
    cancelledJobs: Math.max(0, Number(data?.cancelledJobs ?? data?.cancelled_jobs ?? 0) || 0),
    purgedFiles: Math.max(0, Number(data?.purgedFiles ?? data?.purged_files ?? 0) || 0),
  }
}
