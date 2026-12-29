import { afterEach, beforeEach, describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  AuthError,
  ConflictError,
  ForbiddenError,
  NotFoundError,
  PayloadTooLargeError,
  RateLimitError,
  ValidationError,
  apiDownloadBlob,
  apiRequest,
  getApiMode,
  isMockMode,
  isSafeApiPath,
  readCsrfToken,
  resolveApiMode,
} from '../apiClient.js'
import { createAuthAdapter } from '../authAdapter.js'
import {
  regionMatchSignature,
  remapSelectedRegionId,
  remapSnapshotRegionsForCurrent,
  resolveTargetRegionId,
} from '../regionHelpers.js'
import {
  deriveDlpSummaryRowStatuses,
  extractVerificationChecks,
  formatPageWarning,
  normalizeVerificationStatus,
  resolveEffectiveDlpStatus,
} from '../dlpHelpers.js'
import {
  deleteReviewDocument,
  downloadDocumentExport,
  fromBackendDocumentStatus,
  fromBackendRegionStatus,
  getAdapterMode,
  getDocumentVerification,
  isMockAdapterMode,
  listDocumentExports,
  listDocumentJobs,
  listReviewDocuments,
  loadReviewDocument,
  normalizeQueueDocument,
  saveReviewDecisions,
  toBackendRegionStatus,
  triggerDocumentExport,
  uploadReviewDocument,
} from '../reviewAdapter.js'

const originalFetch = globalThis.fetch
const originalDocument = globalThis.document

let fetchCount = 0
let lastFetchCall = null
let nextFetchResponse = null

beforeEach(() => {
  fetchCount = 0
  lastFetchCall = null
  nextFetchResponse = { ok: true, status: 200, json: async () => ({}) }
  globalThis.document = { cookie: 'csrf_token=tok123' }
  globalThis.fetch = async (url, init) => {
    fetchCount += 1
    lastFetchCall = { url, init }
    return nextFetchResponse
  }
})

afterEach(() => {
  globalThis.fetch = originalFetch
  globalThis.document = originalDocument
})

describe('apiClient mode resolution and CSRF helpers', () => {
  it('resolves API and mock modes and fails closed in production when unset or blank', () => {
    assert.equal(resolveApiMode({ VITE_API_MODE: 'api' }, { isProd: false }), 'api')
    assert.equal(resolveApiMode({ VITE_API_MODE: 'http' }, { isProd: false }), 'api')
    assert.equal(resolveApiMode({ VITE_API_MODE: 'mock' }, { isProd: true }), 'mock')
    assert.equal(resolveApiMode({ VITE_API_MODE: '' }, { isProd: true }), 'api')
    assert.equal(resolveApiMode({}, { isProd: true }), 'api')
    assert.equal(resolveApiMode({ VITE_API_MODE: '   ' }, { isProd: false }), 'mock')
    assert.equal(
      resolveApiMode({ VITE_API_MODE: '', VITE_REVIEW_ADAPTER_MODE: 'http' }, { isProd: false }),
      'api',
    )
    assert.equal(
      resolveApiMode({ VITE_API_MODE: '', VITE_REVIEW_ADAPTER_MODE: 'mock' }, { isProd: true }),
      'mock',
    )
    assert.equal(resolveApiMode({ VITE_API_MODE: 'unexpected' }, { isProd: false }), 'api')

    // In plain Node ESM without Vite env injection, getApiMode fails closed to 'api'
    assert.equal(getApiMode(), 'api')
    assert.equal(isMockMode(), false)
    assert.equal(getAdapterMode(), 'api')
    assert.equal(isMockAdapterMode(), false)
  })

  it('validates CSRF cookie tokens strictly', () => {
    assert.equal(readCsrfToken('session=1; csrf_token=tok_ABC-123; x=2'), 'tok_ABC-123')
    assert.equal(readCsrfToken('csrf_token=bad%20space'), null)
    assert.equal(readCsrfToken('csrf_token=bad%0d%0aline'), null)
    assert.equal(readCsrfToken('csrf_token=%ZZinvalid'), null)
    assert.equal(readCsrfToken('csrf_token=' + 'a'.repeat(257)), null)
    assert.equal(readCsrfToken(''), null)
  })
})

describe('apiClient path guard, transport, and error sanitization', () => {
  it('rejects traversal, protocol-relative, backslash, control chars, and non-api paths before calling fetch', async () => {
    for (const badPath of [
      '/api/v1/../admin',
      '/api/v1/documents/%2e%2e/secret',
      '/api/v1/documents/.%2E/secret',
      '/api/v1/documents/..',
      '/api/v1/documents\\foo',
      '/api/v1/documents\nfoo',
      '/api/v1//documents',
      '//evil.com/api/v1/documents',
      'https://evil.com/api/v1/documents',
      '/login/',
    ]) {
      assert.equal(isSafeApiPath(badPath), false)
      await assert.rejects(() => apiRequest(badPath), ForbiddenError)
    }
    assert.equal(fetchCount, 0)
  })

  it('fails closed on mutating requests missing csrf_token even with lowercase method', async () => {
    globalThis.document.cookie = ''
    await assert.rejects(
      () => apiRequest('/api/v1/documents', { method: 'post', body: { a: 1 } }),
      ForbiddenError,
    )
    assert.equal(fetchCount, 0)
  })

  it('sends JSON with CSRF, redirect: error, credentials: include, and returns null on 204', async () => {
    nextFetchResponse = { ok: true, status: 204, json: async () => ({ ignored: true }) }
    const result = await apiRequest('/api/v1/documents', { method: 'patch', body: { ok: 1 } })
    assert.equal(result, null)
    assert.equal(fetchCount, 1)
    assert.equal(lastFetchCall.init.method, 'PATCH')
    assert.equal(lastFetchCall.init.redirect, 'error')
    assert.equal(lastFetchCall.init.credentials, 'include')
    assert.equal(lastFetchCall.init.headers['X-CSRF-Token'], 'tok123')
    assert.equal(lastFetchCall.init.headers['Content-Type'], 'application/json')
  })

  it('omits manual Content-Type for FormData and rejects simultaneous body and formData', async () => {
    const fd = new FormData()
    fd.append('file', new Blob(['%PDF-1.4']), 'sample.pdf')
    nextFetchResponse = { ok: true, status: 200, json: async () => ({ ok: true }) }

    await apiRequest('/api/v1/documents', { method: 'POST', formData: fd })
    assert.equal(lastFetchCall.init.headers['Content-Type'], undefined)
    assert.equal(lastFetchCall.init.body, fd)

    await assert.rejects(
      () => apiRequest('/api/v1/documents', { method: 'POST', body: {}, formData: fd }),
      ValidationError,
    )
  })

  it('sanitizes 403/409/413/422 errors and never reflects 401/5xx server messages', async () => {
    nextFetchResponse = { ok: false, status: 401, json: async () => ({ message: 'SECRET_STACK' }) }
    await assert.rejects(
      () => apiRequest('/api/v1/documents'),
      (err) => err instanceof AuthError && !err.message.includes('SECRET_STACK'),
    )

    nextFetchResponse = { ok: false, status: 502, json: async () => ({ message: 'DB_PASSWORD' }) }
    await assert.rejects(
      () => apiRequest('/api/v1/documents'),
      (err) => !(err instanceof AuthError) && !err.message.includes('DB_PASSWORD'),
    )

    nextFetchResponse = { ok: false, status: 403, json: async () => ({ message: '   ' }) }
    await assert.rejects(
      () => apiRequest('/api/v1/documents'),
      (err) => err instanceof ForbiddenError && err.message.length > 0,
    )

    nextFetchResponse = { ok: false, status: 409, json: async () => ({ message: 'Conflict\x00\n!' }) }
    await assert.rejects(
      () => apiRequest('/api/v1/documents'),
      (err) => err instanceof ConflictError && err.message === 'Conflict!',
    )

    const fd = new FormData()
    fd.append('file', new Blob(['%PDF-1.4']), 'big.pdf')
    nextFetchResponse = { ok: false, status: 413, json: async () => ({ message: 'x'.repeat(280) }) }
    await assert.rejects(
      () => apiRequest('/api/v1/documents', { method: 'POST', formData: fd }),
      (err) => err instanceof PayloadTooLargeError && err.message.length === 240,
    )

    nextFetchResponse = { ok: false, status: 422, json: async () => ({ message: 'PDF lỗi' }) }
    await assert.rejects(
      () => apiRequest('/api/v1/documents', { method: 'POST', formData: fd }),
      (err) => err instanceof ValidationError && err.message === 'PDF lỗi',
    )
  })
})

describe('reviewAdapter status mapping, normalization, and API transport delegation', () => {
  it('requires positive revision numbers on review and locked DTOs', async () => {
    const load = (payload) => {
      nextFetchResponse = { ok: true, status: 200, json: async () => payload }
      return loadReviewDocument('doc-1')
    }
    for (const key of ['revision_no', 'revisionNo']) {
      for (const value of [2, ' 2 ']) {
        const revision = { [key]: value }
        const doc = await load({ ...revision, revision_status: ' locked ', locked_revision: revision })
        assert.equal(doc.revisionStatus, 'LOCKED')
        assert.equal(doc.revisionNo, 2)
        assert.equal(doc.lockedRevision.revisionNo, 2)
      }
      for (const value of [undefined, null, 0, -1, 1.5, true, '', '01', '2x']) {
        const invalid = value === undefined ? {} : { [key]: value }
        await assert.rejects(() => load(invalid), ValidationError)
        await assert.rejects(() => load({ revision_no: 2, locked_revision: invalid }), ValidationError)
      }
    }
    assert.equal((await load({ revision_no: 1, locked_revision: null })).lockedRevision, null)
    const draft = await load({
      revisionNo: 3, revisionStatus: ' draft ', lockedRevision: { revisionNo: 2, status: 'SUPERSEDED' },
    })
    assert.equal(draft.revisionStatus, 'DRAFT')
    assert.equal(draft.lockedRevision.revisionNo, 2)
  })

  for (const [reason, payload] of [
    ['empty response', null],
    ['null locked snapshot', { revision_no: 2, revision_status: 'LOCKED', locked_revision: null }],
    ['missing locked snapshot', { revisionNo: 2, revisionStatus: 'locked' }],
    ['padded lock with stale snapshot', {
      revision_no: 2, revision_status: ' LOCKED ', locked_revision: { revision_no: 1 },
    }],
    ['draft with same revision', {
      revision_no: 2, revision_status: 'DRAFT', locked_revision: { revision_no: 2, status: 'SUPERSEDED' },
    }],
    ['draft with future revision', {
      revisionNo: 2, revisionStatus: 'draft', lockedRevision: { revisionNo: 3, status: 'SUPERSEDED' },
    }],
    ['unsafe number', { revision_no: Number.MAX_SAFE_INTEGER + 1 }],
    ['mismatched locked snapshot', {
      revision_no: 3,
      revision_status: 'LOCKED',
      locked_revision: { revision_no: 2 },
    }],
  ]) {
    it(`rejects an invalid review revision: ${reason}`, async () => {
      nextFetchResponse = { ok: true, status: 200, json: async () => payload }
      await assert.rejects(() => loadReviewDocument('doc-1'), {
        name: 'ValidationError',
        errorCode: 'INVALID_REVISION_NO',
      })
    })
  }

  it('maps region and document statuses safely', () => {
    assert.deepEqual(fromBackendRegionStatus('PROPOSED', 'auto'), {
      status: 'pending',
      provenance: 'auto',
    })
    assert.deepEqual(fromBackendRegionStatus('MANUAL', 'auto'), {
      status: 'accepted',
      provenance: 'manual',
    })
    assert.equal(toBackendRegionStatus({ status: 'accepted', provenance: 'manual' }), 'MANUAL')
    assert.equal(fromBackendDocumentStatus('PENDING_INTAKE'), 'processing')
    assert.equal(fromBackendDocumentStatus('ANALYZED'), 'review_ready')
    assert.equal(fromBackendDocumentStatus('REDACTED'), 'dlp_verified')
    assert.equal(fromBackendDocumentStatus('REJECTED'), 'page_error')
    assert.equal(fromBackendDocumentStatus('UNKNOWN'), 'processing')
  })

  it('normalizes queue fields and guards non-numeric file sizes against NaN', () => {
    const file = { name: 'fallback.pdf', size: 4096 }
    const invalidSizeDoc = normalizeQueueDocument(
      {
        document_id: 'doc-1',
        filename: 'a.pdf',
        file_size_bytes: 'not-a-number',
        file_size_kb: '',
        status: 'ANALYZED',
        page_count: 3,
      },
      file,
    )
    assert.equal(invalidSizeDoc.id, 'doc-1')
    assert.equal(invalidSizeDoc.title, 'a.pdf')
    assert.equal(invalidSizeDoc.fileSizeKb, 4)
    assert.equal(invalidSizeDoc.pageCount, 3)
    assert.equal(invalidSizeDoc.status, 'review_ready')
  })

  it('handles 204 null in listReviewDocuments, rejects dot docIds, and uploads via FormData', async () => {
    nextFetchResponse = { ok: true, status: 204, json: async () => null }
    assert.deepEqual(await listReviewDocuments(), [])

    await assert.rejects(() => loadReviewDocument('..'), ValidationError)
    await assert.rejects(() => loadReviewDocument('.'), ValidationError)
    assert.equal(fetchCount, 1)

    const mockFile = new File([new Uint8Array([0x25, 0x50, 0x44, 0x46])], 'upload.pdf', {
      type: 'application/pdf',
    })
    nextFetchResponse = {
      ok: true,
      status: 201,
      json: async () => ({
        document_id: 'doc-up',
        filename: 'upload.pdf',
        status: 'PENDING_INTAKE',
        file_size_bytes: 2048,
        total_pages: 2,
        job_id: 'job-1',
      }),
    }
    const created = await uploadReviewDocument(mockFile)
    assert.equal(lastFetchCall.url, '/api/v1/documents')
    assert.equal(lastFetchCall.init.method, 'POST')
    assert.equal(lastFetchCall.init.headers['X-CSRF-Token'], 'tok123')
    assert.equal(lastFetchCall.init.headers['Content-Type'], undefined)
    assert.ok(lastFetchCall.init.body instanceof FormData)
    assert.equal(created.id, 'doc-up')
    assert.equal(created.status, 'processing')
    assert.equal(created.fileSizeKb, 2)
  })
})

describe('auth bootstrap CSRF exemption, 429 RateLimitError, and 401 allowlist', () => {
  it('exempts only JSON POST /api/v1/auth/login without query and fails closed on all other mutating calls', async () => {
    globalThis.document.cookie = ''
    nextFetchResponse = { ok: true, status: 200, json: async () => ({ user: { username: 'reviewer' } }) }

    const res = await apiRequest('/api/v1/auth/login', {
      method: 'POST',
      body: { username: 'reviewer', password: 'secret' },
    })
    assert.equal(res.user.username, 'reviewer')
    assert.equal(fetchCount, 1)
    assert.equal(lastFetchCall.init.headers['X-CSRF-Token'], undefined)

    const fd = new FormData()
    fd.append('username', 'reviewer')
    for (const [path, init] of [
      ['/api/v1/auth/login?x=1', { method: 'POST', body: { a: 1 } }],
      ['/api/v1/auth/login/', { method: 'POST', body: { a: 1 } }],
      ['/api/v1/auth/login', { method: 'POST' }],
      ['/api/v1/auth/login', { method: 'POST', formData: fd }],
      ['/api/v1/auth/logout', { method: 'POST' }],
      ['/api/v1/documents', { method: 'POST', body: { a: 1 } }],
      ['/api/v1/documents/1/review', { method: 'PATCH', body: { a: 1 } }],
      ['/api/v1/auth/login/extra', { method: 'POST', body: { a: 1 } }],
    ]) {
      await assert.rejects(() => apiRequest(path, init), ForbiddenError)
    }
    assert.equal(fetchCount, 1)
  })

  it('handles 429 RateLimitError with optional chaining on headers and clamps 1..86400', async () => {
    nextFetchResponse = {
      ok: false,
      status: 429,
      json: async () => ({ details: { retry_after_seconds: 42 } }),
    }
    await assert.rejects(
      () => apiRequest('/api/v1/auth/login', { method: 'POST', body: { username: 'u', password: 'p' } }),
      (err) => err instanceof RateLimitError && err.status === 429 && err.retryAfterSeconds === 42 && err.message.includes('42'),
    )

    nextFetchResponse = {
      ok: false,
      status: 429,
      headers: { get: (k) => (k.toLowerCase() === 'retry-after' ? '999999' : null) },
      json: async () => ({}),
    }
    await assert.rejects(
      () => apiRequest('/api/v1/auth/login', { method: 'POST', body: { username: 'u', password: 'p' } }),
      (err) => err instanceof RateLimitError && err.retryAfterSeconds === 86400,
    )

    nextFetchResponse = {
      ok: false,
      status: 429,
      json: async () => ({ message: 'RAW' }),
    }
    await assert.rejects(
      () => apiRequest('/api/v1/documents'),
      (err) => err instanceof RateLimitError && err.retryAfterSeconds === null,
    )
  })

  it('maps 401 error_code strictly by allowlist and login route without leaking server message', async () => {
    nextFetchResponse = {
      ok: false,
      status: 401,
      json: async () => ({ error_code: 'INVALID_CREDENTIALS', message: 'INTERNAL_SECRET_TRACE' }),
    }
    await assert.rejects(
      () => apiRequest('/api/v1/auth/login', { method: 'POST', body: { username: 'u', password: 'p' } }),
      (err) =>
        err instanceof AuthError &&
        err.errorCode === 'INVALID_CREDENTIALS' &&
        err.message === 'Tên đăng nhập hoặc mật khẩu không đúng.' &&
        !err.message.includes('INTERNAL_SECRET_TRACE'),
    )

    await assert.rejects(
      () => apiRequest('/api/v1/documents'),
      (err) =>
        err instanceof AuthError &&
        err.errorCode === 'INVALID_CREDENTIALS' &&
        err.message !== 'Tên đăng nhập hoặc mật khẩu không đúng.',
    )

    for (const code of ['TOKEN_EXPIRED', 'SESSION_REVOKED', 'USER_INACTIVE', 'UNAUTHORIZED', 'UNKNOWN_XYZ']) {
      nextFetchResponse = {
        ok: false,
        status: 401,
        json: async () => ({ error_code: code, message: 'INTERNAL_SECRET_TRACE' }),
      }
      await assert.rejects(
        () => apiRequest('/api/v1/auth/me'),
        (err) =>
          err instanceof AuthError &&
          !err.message.includes('INTERNAL_SECRET_TRACE') &&
          err.errorCode === (code === 'UNKNOWN_XYZ' ? null : code),
      )
    }
  })
})

describe('authAdapter factory in mock and api modes', () => {
  it('delegates to request in api mode and avoids network in mock mode', async () => {
    const calls = []
    const apiAuth = createAuthAdapter({
      isMock: () => false,
      request: async (path, init) => {
        calls.push({ path, init })
        return { ok: true }
      },
    })

    await apiAuth.getCurrentUser()
    await apiAuth.login({ username: 'reviewer', password: 'pw' })
    await apiAuth.logout()
    assert.deepEqual(calls, [
      { path: '/api/v1/auth/me', init: { method: 'GET' } },
      { path: '/api/v1/auth/login', init: { method: 'POST', body: { username: 'reviewer', password: 'pw' } } },
      { path: '/api/v1/auth/logout', init: { method: 'POST' } },
    ])

    const mockAuth = createAuthAdapter({
      isMock: () => true,
      request: async () => {
        throw new Error('should not call request in mock mode')
      },
    })
    assert.equal(await mockAuth.getCurrentUser(), null)
    assert.equal(await mockAuth.logout(), null)
    await assert.rejects(() => mockAuth.login({ username: 'a', password: 'b' }), ValidationError)
    assert.equal(fetchCount, 0)
  })
})

describe('regionHelpers UUID rotation remapping and fail-closed guards', () => {
  const autoA1 = {
    id: 'A1',
    pageNumber: 1,
    canonicalGroup: 'PERSON',
    provenance: 'auto',
    status: 'pending',
    visualRects: [[10, 20, 100, 40]],
  }
  const autoB9 = {
    ...autoA1,
    id: 'B9',
    status: 'accepted',
  }
  const manualTemp = {
    id: 'manual-uuid-temp',
    pageNumber: 1,
    canonicalGroup: 'MANUAL',
    provenance: 'manual',
    status: 'accepted',
    visualRects: [[200, 220, 300, 250]],
  }
  const manualServer = {
    ...manualTemp,
    id: 'srv-manual-99',
  }

  it('remaps selected region IDs, preserves explicit null, and returns null on duplicate signatures', () => {
    assert.equal(remapSelectedRegionId(null, [autoA1], [autoB9]), null)
    assert.equal(remapSelectedRegionId('A1', [autoA1], [autoB9]), 'B9')
    assert.equal(remapSelectedRegionId('manual-uuid-temp', [manualTemp], [manualServer]), 'srv-manual-99')

    const dup1 = { ...autoB9, id: 'B1' }
    const dup2 = { ...autoB9, id: 'B2' }
    assert.equal(regionMatchSignature(dup1), regionMatchSignature(dup2))
    assert.equal(remapSelectedRegionId('A1', [autoA1], [dup1, dup2]), null)

    const srcDup1 = { ...manualTemp, id: 'M1' }
    const srcDup2 = { ...manualTemp, id: 'M2' }
    assert.equal(remapSelectedRegionId('M1', [srcDup1, srcDup2], [manualServer]), null)
  })

  it('resolves queued target IDs and fails closed on ambiguous signatures', () => {
    assert.deepEqual(resolveTargetRegionId('A1', [autoA1], [autoB9]), { ok: true, id: 'B9' })
    const dup1 = { ...autoB9, id: 'B1' }
    const dup2 = { ...autoB9, id: 'B2' }
    assert.deepEqual(resolveTargetRegionId('A1', [autoA1], [dup1, dup2]), { ok: false, id: null })
    const srcDup1 = { ...manualTemp, id: 'M1' }
    const srcDup2 = { ...manualTemp, id: 'M2' }
    assert.deepEqual(resolveTargetRegionId('M1', [srcDup1, srcDup2], [manualServer]), {
      ok: false,
      id: null,
    })
    assert.deepEqual(resolveTargetRegionId('missing', [autoA1], [autoB9]), { ok: false, id: null })
  })

  it('remaps Undo/Redo snapshots uniquely and fails closed on duplicate auto-region signatures', () => {
    const ok = remapSnapshotRegionsForCurrent([autoA1, manualTemp], [autoB9])
    assert.equal(ok.ok, true)
    assert.equal(ok.regions[0].id, 'B9')
    assert.equal(ok.regions[0].status, 'pending')
    assert.equal(ok.regions[1].id, 'manual-uuid-temp')

    const dupA = { ...autoA1, id: 'A1' }
    const dupA2 = { ...autoA1, id: 'A2' }
    const dupB = { ...autoB9, id: 'B1' }
    const dupB2 = { ...autoB9, id: 'B2' }
    assert.deepEqual(remapSnapshotRegionsForCurrent([dupA, dupA2], [dupB, dupB2]), {
      ok: false,
      regions: null,
    })
  })
})

describe('PR #38 apiDownloadBlob and FE-04/FE-11/FE-12 adapter endpoints', () => {
  it('maps 404 NotFoundError with errorCode and downloads verified PDF blobs safely', async () => {
    nextFetchResponse = {
      ok: false,
      status: 404,
      json: async () => ({ error_code: 'DOCUMENT_NOT_FOUND', message: 'Doc gone' }),
    }
    await assert.rejects(
      () => apiRequest('/api/v1/documents/doc-1/jobs'),
      (err) => err instanceof NotFoundError && err.errorCode === 'DOCUMENT_NOT_FOUND',
    )

    nextFetchResponse = {
      ok: false,
      status: 409,
      json: async () => ({ error_code: 'VERIFICATION_NOT_PASSED', message: 'Chưa PASS' }),
    }
    await assert.rejects(
      () => apiDownloadBlob('/api/v1/documents/doc-1/exports/exp-1/download'),
      (err) => err instanceof ConflictError && err.errorCode === 'VERIFICATION_NOT_PASSED',
    )

    nextFetchResponse = {
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'text/html' }),
      blob: async () => new Blob(['<html></html>'], { type: 'text/html' }),
    }
    await assert.rejects(
      () => apiDownloadBlob('/api/v1/documents/doc-1/exports/exp-1/download'),
      (err) => err instanceof ValidationError,
    )

    nextFetchResponse = {
      ok: true,
      status: 200,
      headers: new Headers({
        'content-type': 'application/pdf',
        'content-disposition': 'attachment; filename="../secret/out.pdf"',
      }),
      blob: async () => new Blob(['%PDF-1.4'], { type: 'application/pdf' }),
    }
    const downloaded = await apiDownloadBlob('/api/v1/documents/doc-1/exports/exp-1/download')
    assert.equal(downloaded.filename, '.._secret_out.pdf')
    assert.equal(downloaded.contentType, 'application/pdf')
    assert.equal(await downloaded.blob.text(), '%PDF-1.4')
  })

  it('handles jobs, exports, verification (404 -> null), download, and CSRF delete', async () => {
    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        jobs: [
          {
            job_id: 'job-1',
            document_id: 'doc-1',
            job_type: 'analyze',
            status: 'running',
            attempt: 1,
            max_attempts: 3,
            error_message: null,
          },
        ],
      }),
    }
    const jobs = await listDocumentJobs('doc-1')
    assert.equal(jobs.length, 1)
    assert.equal(jobs[0].jobType, 'ANALYZE')
    assert.equal(jobs[0].status, 'RUNNING')
    assert.equal(jobs[0].maxAttempts, 3)

    nextFetchResponse = {
      ok: true,
      status: 202,
      json: async () => ({
        job_id: 'job-exp-1',
        document_id: 'doc-1',
        revision_no: 2,
        status: 'QUEUED',
        idempotency_key: 'export:doc-1:r2',
        reused: false,
      }),
    }
    const triggered = await triggerDocumentExport('doc-1', { revisionNo: 2 })
    assert.equal(lastFetchCall.init.method, 'POST')
    assert.equal(lastFetchCall.init.headers['X-CSRF-Token'], 'tok123')
    assert.equal(triggered.idempotencyKey, 'export:doc-1:r2')
    assert.equal(triggered.reused, false)

    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        exports: [
          {
            export_id: 'exp-1',
            document_id: 'doc-1',
            revision_no: 2,
            download_url: 'https://evil.example/steal',
            sha256_checksum: 'abc123',
            verification_status: 'pass',
            created_at: '2026-12-10T00:00:00Z',
          },
        ],
      }),
    }
    const exportsList = await listDocumentExports('doc-1')
    assert.equal(exportsList[0].verificationStatus, 'PASS')
    assert.equal(exportsList[0].downloadUrl, '/api/v1/documents/doc-1/exports/exp-1/download')

    nextFetchResponse = {
      ok: false,
      status: 404,
      json: async () => ({ error_code: 'VERIFICATION_REPORT_NOT_FOUND', message: 'Not yet' }),
    }
    const missingReport = await getDocumentVerification('doc-1')
    assert.equal(missingReport, null)

    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        report_id: 'rep-1',
        export_id: 'exp-1',
        document_id: 'doc-1',
        revision_no: 2,
        overall_status: 'PASS',
        details: { text_leaks: 0 },
        created_at: '2026-12-10T00:01:00Z',
      }),
    }
    const report = await getDocumentVerification('doc-1')
    assert.equal(report.overallStatus, 'PASS')
    assert.deepEqual(report.details, { text_leaks: 0 })

    nextFetchResponse = {
      ok: true,
      status: 200,
      headers: new Headers({
        'content-type': 'application/pdf; charset=utf-8',
        'content-disposition': 'attachment; filename="clean.pdf"',
      }),
      blob: async () => new Blob(['%PDF-1.7'], { type: 'application/pdf' }),
    }
    const pdf = await downloadDocumentExport('doc-1', 'exp-1')
    assert.equal(pdf.filename, 'clean.pdf')

    nextFetchResponse = {
      ok: true,
      status: 200,
      headers: new Headers({
        'content-type': 'application/pdf-fake',
        'content-disposition': 'attachment; filename="fake.pdf"',
      }),
      blob: async () => new Blob(['fake'], { type: 'application/pdf-fake' }),
    }
    await assert.rejects(() => downloadDocumentExport('doc-1', 'exp-1'), ValidationError)

    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        document_id: 'doc-1',
        status: 'DELETED',
        deleted_at: '2026-12-10T00:02:00Z',
        cancelled_jobs: 1,
        purged_files: 4,
      }),
    }
    const deleted = await deleteReviewDocument('doc-1')
    assert.equal(lastFetchCall.init.method, 'DELETE')
    assert.equal(lastFetchCall.init.headers['X-CSRF-Token'], 'tok123')
    assert.equal(deleted.cancelledJobs, 1)
    assert.equal(deleted.purgedFiles, 4)
  })
})

describe('Issue #52 contract compatibility: reviewAdapter, regionHelpers(entityId) & dlpHelpers', () => {
  it('preserves entityId in memory for auto regions, strips entity_id on PATCH /review, normalizes SCANNED_FLATTENED, and parses strict revisionNo', async () => {
    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        document_id: 'doc-52',
        filename: 'hd.pdf',
        revision_no: 2,
        revision_status: 'DRAFT',
        reviewed_pages: { '1': true },
        pages: [
          {
            page_number: 1,
            preview_url: '/api/v1/documents/doc-52/pages/1/preview',
            visual_width: 595,
            visual_height: 842,
            rotation_deg: 0,
            classification: 'SCANNED',
            quality: 'OK',
            has_untrusted_ocr_layer: false,
            warnings: ['ML_DEGRADED_RULE_ONLY'],
          },
        ],
        regions: [
          {
            region_id: 'reg-auto-1',
            entity_id: 'ent-uuid-1',
            page_number: 1,
            label: 'Họ tên',
            canonical_group: 'PERSON',
            status: 'PROPOSED',
            provenance: 'auto',
            visual_rects: [[10, 20, 100, 40]],
          },
          {
            region_id: 'reg-man-1',
            page_number: 1,
            label: 'Thủ công',
            canonical_group: 'MANUAL',
            status: 'MANUAL',
            provenance: 'manual',
            visual_rects: [[10, 20, 100, 40]],
          },
        ],
      }),
    }

    const doc = await loadReviewDocument('doc-52')
    assert.equal(doc.regions[0].entityId, 'ent-uuid-1')
    assert.equal(doc.regions[1].entityId, null)

    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        document_id: 'doc-52',
        filename: 'hd.pdf',
        revision_no: 3,
        revision_status: 'DRAFT',
        reviewed_pages: { '1': true },
        pages: [],
        regions: [],
      }),
    }

    await saveReviewDecisions('doc-52', {
      expectedRevisionNo: 2,
      reviewedPages: { '1': true },
      regions: doc.regions,
    })
    const sentBody = JSON.parse(lastFetchCall.init.body)
    assert.equal(Object.hasOwn(sentBody.regions[0], 'entity_id'), false)
    assert.equal(Object.hasOwn(sentBody.regions[0], 'entityId'), false)

    const queueItem = normalizeQueueDocument({
      document_id: 'doc-52',
      filename: 'scan.pdf',
      page_type: 'SCANNED_FLATTENED',
      file_size_bytes: 2048,
      status: 'ANALYZED',
    })
    assert.equal(queueItem.pageType, 'SCANNED')

    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        exports: [
          {
            export_id: 'exp-bad-rev',
            document_id: 'doc-52',
            revision_no: 0,
            verification_status: 'PASS',
          },
          {
            export_id: 'exp-str-rev',
            document_id: 'doc-52',
            revision_no: 'abc',
            verification_status: 'PASS',
          },
        ],
      }),
    }
    const badExports = await listDocumentExports('doc-52')
    assert.equal(badExports[0].revisionNo, null)
    assert.equal(badExports[1].revisionNo, null)

    nextFetchResponse = {
      ok: true,
      status: 200,
      json: async () => ({
        report_id: 'rep-null-exp',
        export_id: null,
        document_id: 'doc-52',
        revision_no: null,
        overall_status: 'INCONCLUSIVE',
        details: {
          checks: {
            'VER-01': { check_code: 'VER-01', status: 'PASS', leak_count: 0, findings: [] },
          },
        },
      }),
    }
    const inconclusiveReport = await getDocumentVerification('doc-52')
    assert.equal(inconclusiveReport.exportId, null)
    assert.equal(inconclusiveReport.revisionNo, null)
    assert.equal(inconclusiveReport.overallStatus, 'INCONCLUSIVE')
    assert.ok(inconclusiveReport.details.checks['VER-01'])
  })

  it('disambiguates identical visualRects when entityId is present across UUID rotation', () => {
    const overlap1 = {
      id: 'old-1',
      entityId: 'ent-1',
      pageNumber: 1,
      canonicalGroup: 'PERSON',
      provenance: 'auto',
      status: 'pending',
      visualRects: [[10, 20, 100, 40]],
    }
    const overlap2 = {
      ...overlap1,
      id: 'old-2',
      entityId: 'ent-2',
    }
    const rotated1 = { ...overlap1, id: 'new-1', status: 'accepted' }
    const rotated2 = { ...overlap2, id: 'new-2' }

    assert.equal(remapSelectedRegionId('old-2', [overlap1, overlap2], [rotated1, rotated2]), 'new-2')
    assert.deepEqual(resolveTargetRegionId('old-1', [overlap1, overlap2], [rotated1, rotated2]), {
      ok: true,
      id: 'new-1',
    })
    const snap = remapSnapshotRegionsForCurrent([overlap1, overlap2], [rotated1, rotated2])
    assert.equal(snap.ok, true)
    assert.equal(snap.regions[0].id, 'new-1')
    assert.equal(snap.regions[1].id, 'new-2')
  })

  it('enforces fail-closed resolveEffectiveDlpStatus and extractVerificationChecks ordering', () => {
    assert.equal(resolveEffectiveDlpStatus(null, null), null)
    assert.equal(normalizeVerificationStatus('weird_status'), 'INCONCLUSIVE')

    const exp = { exportId: 'exp-1', verificationStatus: 'PASS' }
    const repPass = {
      exportId: 'exp-1',
      overallStatus: 'PASS',
      details: {
        checks: {
          'VER-SUBPROCESS': { status: 'PASS', leak_count: 0, findings: [] },
          'VER-06': { status: 'PASS', leak_count: 0, findings: [] },
          'VER-01': { status: 'PASS', leak_count: 0, findings: [] },
          'VER-04': { status: 'PASS', leak_count: 0, findings: [] },
          'VER-03': { status: 'PASS', leak_count: 0, findings: [] },
          'VER-02': { status: 'PASS', leak_count: 0, findings: [] },
          'VER-07': { status: 'PASS', leak_count: 0, findings: [] },
        },
      },
    }
    assert.equal(resolveEffectiveDlpStatus(exp, repPass), 'PASS')
    assert.deepEqual(
      extractVerificationChecks(repPass).map((c) => c.code),
      ['VER-01', 'VER-02', 'VER-03', 'VER-04', 'VER-06', 'VER-07', 'VER-SUBPROCESS'],
    )
    assert.equal(extractVerificationChecks({ details: {} }), null)

    // Mismatched or missing exportId must fail closed to INCONCLUSIVE even if overallStatus is PASS
    assert.equal(resolveEffectiveDlpStatus(exp, { ...repPass, exportId: 'exp-2' }), 'INCONCLUSIVE')
    assert.equal(resolveEffectiveDlpStatus(exp, { ...repPass, exportId: null }), 'INCONCLUSIVE')
    assert.equal(resolveEffectiveDlpStatus(exp, null), 'INCONCLUSIVE')
    assert.equal(resolveEffectiveDlpStatus(null, repPass), 'INCONCLUSIVE')

    assert.equal(
      resolveEffectiveDlpStatus(exp, { ...repPass, overallStatus: 'INCONCLUSIVE' }),
      'INCONCLUSIVE',
    )
    assert.equal(resolveEffectiveDlpStatus(exp, { ...repPass, overallStatus: 'FAIL' }), 'FAIL')
    assert.equal(
      resolveEffectiveDlpStatus(null, { exportId: null, overallStatus: 'INCONCLUSIVE' }),
      'INCONCLUSIVE',
    )

    // VER-07 FAIL inside checks forces overall effective status to FAIL
    const withVer07Fail = {
      ...repPass,
      details: {
        checks: {
          ...repPass.details.checks,
          'VER-07': { status: 'FAIL', leak_count: 1, findings: [{ page_number: 2, detail: 'Leak', raw: 'SECRET_PII' }] },
        },
      },
    }
    assert.equal(resolveEffectiveDlpStatus(exp, withVer07Fail), 'FAIL')
    const extractedFindings = extractVerificationChecks(withVer07Fail).find((c) => c.code === 'VER-07').findings
    assert.deepEqual(extractedFindings, [{ category: null, pageNumber: 2, detail: 'Leak' }])
  })

  it('derives unified fail-closed summary row statuses and formats OCR-08 warnings safely', () => {
    const exp = { exportId: 'exp-1', verificationStatus: 'PASS' }
    const repInconclusive = {
      exportId: null,
      overallStatus: 'INCONCLUSIVE',
      details: {
        checks: {
          'VER-01': { status: 'PASS' },
          'VER-03': { status: 'PASS' },
          'VER-02': { status: 'INCONCLUSIVE' },
        },
      },
    }
    const eff = resolveEffectiveDlpStatus(exp, repInconclusive)
    const rows = deriveDlpSummaryRowStatuses({
      matchingExport: null,
      matchingVerification: repInconclusive,
      effectiveStatus: eff,
      checks: extractVerificationChecks(repInconclusive),
    })
    assert.equal(eff, 'INCONCLUSIVE')
    assert.notEqual(rows.row1, 'PASS')
    assert.notEqual(rows.row2, 'PASS')
    assert.notEqual(rows.row3, 'PASS')

    const repVer07Fail = {
      exportId: 'exp-1',
      overallStatus: 'PASS',
      details: {
        checks: {
          'VER-01': { status: 'PASS' },
          'VER-03': { status: 'PASS' },
          'VER-07': { status: 'FAIL' },
        },
      },
    }
    const effFail = resolveEffectiveDlpStatus(exp, repVer07Fail)
    const rowsFail = deriveDlpSummaryRowStatuses({
      matchingExport: exp,
      matchingVerification: repVer07Fail,
      effectiveStatus: effFail,
      checks: extractVerificationChecks(repVer07Fail),
    })
    assert.equal(effFail, 'FAIL')
    assert.equal(rowsFail.row1, 'FAIL')
    assert.equal(rowsFail.row2, 'FAIL')
    assert.equal(rowsFail.row3, 'FAIL')

    assert.match(formatPageWarning('UNTRUSTED_INVISIBLE_OCR_LAYER'), /OCR ẩn/)
    assert.match(formatPageWarning('VECTOR_ONLY_NO_SELECTABLE_TEXT'), /vector/)
    assert.match(formatPageWarning('OCR_ENGINE_ERROR'), /OCR/)
    assert.match(formatPageWarning('OCR_TIMEOUT'), /Quá thời gian/)
    assert.match(formatPageWarning('ML_DEGRADED_RULE_ONLY'), /luật/)
    assert.match(formatPageWarning('VERIFICATION_FAILED'), /FAIL/)
    assert.match(formatPageWarning('VERIFICATION_INCONCLUSIVE'), /INCONCLUSIVE/)
    assert.match(formatPageWarning('EXPORT_SUPERSEDED'), /thay thế/)
    assert.match(formatPageWarning('PAGE_RETRY_SUPERSEDED'), /phân tích lại trang/)
    assert.match(formatPageWarning('JOB_LEASE_EXPIRED_MAX_ATTEMPTS'), /thử tối đa/)
    assert.match(formatPageWarning('REDACTION_ENGINE_UNAVAILABLE'), /che hủy PDF/)
    const unmapped = formatPageWarning('UNMAPPED_ENTITY_SPAN:Nguyen Van A 0912345678')
    assert.doesNotMatch(unmapped, /Nguyen Van A|0912345678/)
    assert.equal(formatPageWarning('\x1b[31mCustom\x07 warning\nline\x1b[0m'), 'Custom warning line')
  })
})
