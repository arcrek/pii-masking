import { afterEach, beforeEach, describe, it } from 'node:test'
import assert from 'node:assert/strict'
import {
  AuthError,
  ConflictError,
  ForbiddenError,
  PayloadTooLargeError,
  RateLimitError,
  ValidationError,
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
  fromBackendDocumentStatus,
  fromBackendRegionStatus,
  getAdapterMode,
  isMockAdapterMode,
  listReviewDocuments,
  loadReviewDocument,
  normalizeQueueDocument,
  toBackendRegionStatus,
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
