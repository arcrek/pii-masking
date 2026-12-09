import {
  apiRequest,
  AuthError,
  ForbiddenError,
  isMockMode,
  RateLimitError,
  ValidationError,
} from './apiClient.js'

export { AuthError, ForbiddenError, isMockMode, RateLimitError, ValidationError }

/**
 * Factory for authentication adapter so unit tests can exercise both mock and
 * API branches without relying on Vite compile-time environment injection.
 */
export function createAuthAdapter({ isMock = isMockMode, request = apiRequest } = {}) {
  return {
    async getCurrentUser() {
      if (isMock()) return null
      return request('/api/v1/auth/me', { method: 'GET' })
    },
    async login({ username, password }) {
      if (isMock()) {
        throw new ValidationError('Chế độ xem trước không hỗ trợ đăng nhập.')
      }
      return request('/api/v1/auth/login', {
        method: 'POST',
        body: { username, password },
      })
    },
    async logout() {
      if (isMock()) return null
      return request('/api/v1/auth/logout', { method: 'POST' })
    },
  }
}

const defaultAuthAdapter = createAuthAdapter()

export const getCurrentUser = defaultAuthAdapter.getCurrentUser
export const login = defaultAuthAdapter.login
export const logout = defaultAuthAdapter.logout
