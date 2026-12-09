const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])
const MAX_ERROR_MESSAGE_LENGTH = 240

const DEFAULT_AUTH_MESSAGE = 'Phiên đăng nhập đã hết hạn hoặc bị thu hồi.'
const DEFAULT_FORBIDDEN_MESSAGE = 'Không có quyền thực hiện hoặc thiếu mã chống giả mạo CSRF.'
const DEFAULT_CONFLICT_MESSAGE = 'Phiên bản tài liệu đã bị thay đổi bởi phiên khác. Vui lòng tải lại.'
const DEFAULT_PAYLOAD_TOO_LARGE_MESSAGE = 'Tệp PDF vượt quá dung lượng tối đa máy chủ cho phép.'
const DEFAULT_VALIDATION_MESSAGE = 'Dữ liệu không hợp lệ.'
const DEFAULT_RATE_LIMIT_MESSAGE = 'Quá nhiều yêu cầu. Vui lòng thử lại sau ít phút.'

const ALLOWED_AUTH_ERROR_CODES = new Set([
  'INVALID_CREDENTIALS',
  'TOKEN_EXPIRED',
  'AUTHENTICATION_REQUIRED',
  'INVALID_TOKEN',
  'SESSION_REVOKED',
  'USER_INACTIVE',
  'UNAUTHORIZED',
])

export class AuthError extends Error {
  constructor(message = DEFAULT_AUTH_MESSAGE, { errorCode = null } = {}) {
    super(message)
    this.name = 'AuthError'
    this.status = 401
    this.errorCode = errorCode
  }
}

export class RateLimitError extends Error {
  constructor(message = DEFAULT_RATE_LIMIT_MESSAGE, { retryAfterSeconds = null } = {}) {
    super(message)
    this.name = 'RateLimitError'
    this.status = 429
    this.retryAfterSeconds = retryAfterSeconds
  }
}

export class ForbiddenError extends Error {
  constructor(message = DEFAULT_FORBIDDEN_MESSAGE) {
    super(message)
    this.name = 'ForbiddenError'
    this.status = 403
  }
}

export class ConflictError extends Error {
  constructor(message = DEFAULT_CONFLICT_MESSAGE) {
    super(message)
    this.name = 'ConflictError'
    this.status = 409
  }
}

export class PayloadTooLargeError extends Error {
  constructor(message = DEFAULT_PAYLOAD_TOO_LARGE_MESSAGE) {
    super(message)
    this.name = 'PayloadTooLargeError'
    this.status = 413
  }
}

export class ValidationError extends Error {
  constructor(message = DEFAULT_VALIDATION_MESSAGE) {
    super(message)
    this.name = 'ValidationError'
    this.status = 422
  }
}

/**
 * Pure mode resolver so unit tests can exercise every branch without relying on
 * Vite compile-time replacement. Fails closed to 'api' in production builds
 * whenever mode variables are unset or empty.
 */
export function resolveApiMode(env, { isProd = false } = {}) {
  const primary = typeof env?.VITE_API_MODE === 'string' ? env.VITE_API_MODE.trim() : ''
  const legacy =
    typeof env?.VITE_REVIEW_ADAPTER_MODE === 'string'
      ? env.VITE_REVIEW_ADAPTER_MODE.trim()
      : ''
  const raw = (primary || legacy).toLowerCase()
  if (raw === 'mock') return 'mock'
  if (raw === 'api' || raw === 'http') return 'api'
  if (raw === '') return isProd ? 'api' : 'mock'
  return 'api'
}

export function getApiMode() {
  if (typeof import.meta === 'undefined' || !import.meta.env) return 'api'
  // Keep direct import.meta.env property reads so Vite statically replaces and tree-shakes builds
  return resolveApiMode(
    {
      VITE_API_MODE: import.meta.env.VITE_API_MODE,
      VITE_REVIEW_ADAPTER_MODE: import.meta.env.VITE_REVIEW_ADAPTER_MODE,
    },
    { isProd: Boolean(import.meta.env.PROD) },
  )
}

export function isMockMode() {
  return getApiMode() === 'mock'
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
        if (!/^[\x21-\x7e]{1,256}$/.test(value)) return null
        return value
      } catch {
        return null
      }
    }
  }
  return null
}

export function isSafeApiPath(path) {
  if (typeof path !== 'string' || !path.startsWith('/')) return false
  if (/[\u0000-\u001f\u007f\\]/.test(path)) return false
  if (path.includes('//')) return false

  // Inspect the raw path before WHATWG URL collapses dot or %2e segments
  const rawPathname = path.split(/[?#]/, 1)[0]
  if (!rawPathname.startsWith('/api/v1/')) return false
  const dotSegment = /(^|\/)\.\.?(\/|$)/
  if (dotSegment.test(rawPathname)) return false
  if (/(^|\/)(?:\.|%2e){1,2}(\/|$)/i.test(rawPathname)) return false

  let decodedRawPathname
  try {
    decodedRawPathname = decodeURIComponent(rawPathname)
  } catch {
    return false
  }
  if (/[\u0000-\u001f\u007f\\]/.test(decodedRawPathname) || decodedRawPathname.includes('//')) {
    return false
  }
  if (dotSegment.test(decodedRawPathname)) return false

  let parsed
  try {
    parsed = new URL(path, 'http://localhost')
  } catch {
    return false
  }
  if (parsed.origin !== 'http://localhost') return false
  if (!parsed.pathname.startsWith('/api/v1/')) return false
  return true
}

function sanitizeServerMessage(raw, fallback) {
  if (typeof raw !== 'string') return fallback
  const cleaned = raw.replace(/[\u0000-\u001f\u007f]/g, '').trim()
  if (!cleaned) return fallback
  return cleaned.slice(0, MAX_ERROR_MESSAGE_LENGTH)
}

function parseRetryAfterSeconds(raw) {
  if (raw === null || raw === undefined || raw === '') return null
  const num = Number(raw)
  if (!Number.isFinite(num) || num <= 0) return null
  return Math.max(1, Math.min(86400, Math.ceil(num)))
}

export async function apiRequest(path, { method = 'GET', body, formData } = {}) {
  if (!isSafeApiPath(path)) {
    throw new ForbiddenError('Đường dẫn API không hợp lệ.')
  }
  if (body !== undefined && formData !== undefined) {
    throw new ValidationError('Không thể gửi đồng thời body JSON và formData.')
  }

  const upperMethod = String(method || 'GET').trim().toUpperCase()
  const isLoginBootstrapRequest =
    upperMethod === 'POST' &&
    path === '/api/v1/auth/login' &&
    body !== undefined &&
    formData === undefined
  const headers = {}
  if (!SAFE_METHODS.has(upperMethod) && !isLoginBootstrapRequest) {
    const csrf = readCsrfToken()
    if (!csrf) {
      throw new ForbiddenError('Thiếu mã chống giả mạo CSRF. Vui lòng tải lại trang.')
    }
    headers['X-CSRF-Token'] = csrf
  }

  let payload
  if (formData !== undefined) {
    payload = formData
  } else if (body !== undefined) {
    headers['Content-Type'] = 'application/json'
    payload = JSON.stringify(body)
  }

  const res = await fetch(path, {
    method: upperMethod,
    credentials: 'include',
    redirect: 'error',
    headers,
    body: payload,
  })

  if (!res.ok) {
    const errPayload = res.status >= 500 ? null : await res.json().catch(() => null)
    if (res.status === 401) {
      const rawCode = typeof errPayload?.error_code === 'string' ? errPayload.error_code : null
      const allowedCode = rawCode && ALLOWED_AUTH_ERROR_CODES.has(rawCode) ? rawCode : null
      if (isLoginBootstrapRequest && allowedCode === 'INVALID_CREDENTIALS') {
        throw new AuthError('Tên đăng nhập hoặc mật khẩu không đúng.', {
          errorCode: 'INVALID_CREDENTIALS',
        })
      }
      throw new AuthError(DEFAULT_AUTH_MESSAGE, { errorCode: allowedCode })
    }
    if (res.status === 429) {
      const retryAfterSeconds =
        parseRetryAfterSeconds(errPayload?.details?.retry_after_seconds) ??
        parseRetryAfterSeconds(res.headers?.get?.('retry-after'))
      const message = retryAfterSeconds
        ? `Quá nhiều lần thử. Vui lòng thử lại sau ${retryAfterSeconds} giây.`
        : DEFAULT_RATE_LIMIT_MESSAGE
      throw new RateLimitError(message, { retryAfterSeconds })
    }
    const serverMsg = errPayload?.message
    if (res.status === 403) {
      throw new ForbiddenError(sanitizeServerMessage(serverMsg, DEFAULT_FORBIDDEN_MESSAGE))
    }
    if (res.status === 409) {
      throw new ConflictError(sanitizeServerMessage(serverMsg, DEFAULT_CONFLICT_MESSAGE))
    }
    if (res.status === 413) {
      throw new PayloadTooLargeError(
        sanitizeServerMessage(serverMsg, DEFAULT_PAYLOAD_TOO_LARGE_MESSAGE),
      )
    }
    if (res.status === 422) {
      throw new ValidationError(sanitizeServerMessage(serverMsg, DEFAULT_VALIDATION_MESSAGE))
    }
    throw new Error(`Yêu cầu API thất bại (${res.status}).`)
  }

  if (res.status === 204) return null
  return res.json()
}
